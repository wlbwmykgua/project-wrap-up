"""Offline only. Never import the real mac_files module."""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "project-wrap-up" / "scripts"))
mac = types.ModuleType("mac_files")


def move(source, target):
    source, target = Path(source), Path(target)
    area = Path(os.environ["SIMULATED_AREA"])
    assert area.parent == HERE and area.name.startswith("batchtest-")
    assert area in source.resolve().parents and area in target.resolve().parents
    assert not os.path.lexists(target)
    source.rename(target)


def trash(source):
    target = Path.home() / ".Trash" / source.name
    move(source, target)
    return target


mac.move_exclusive = move
mac.trash = trash
sys.modules["mac_files"] = mac
import batch
import engine
import bundle
import apply_plan


class Batches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=HERE, prefix="batchtest-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / "private"
        fake = patch.dict(
            os.environ,
            HOME=str(self.base),
            PWU_STATE_DIR=str(self.state),
            SIMULATED_AREA=str(self.base),
        )
        fake.start()
        self.addCleanup(fake.stop)
        self.trash = self.base / ".Trash"
        self.trash.mkdir()
        self.a, self.b, self.c = [self.base / name for name in ("项目一", "模拟项目二", "third")]
        self.doc = dict(option="A", items=[])
        for root, pid in zip((self.a, self.b, self.c), ("caseA", "caseB", "caseB")):
            root.mkdir()
            for name in ("draft.txt", "cache.txt", "keep.txt"):
                (root / name).write_text(name + "1")
            plan = dict(
                protect=["keep.txt"],
                actions=[
                    dict(op="move", src="draft.txt", dst="archive/draft.txt", why="独立原稿"),
                    dict(op="trash", src="cache.txt", group="temporary", why="可再生"),
                ],
            )
            self.doc["items"].append(dict(id=pid, root=str(root), plan=plan))

    def runcli(self, *args, doc=None, code=0):
        stream = io.StringIO()
        actual = 0
        with patch.object(sys, "argv", ["batch.py", *args]), patch.object(
            sys, "stdin", io.StringIO(json.dumps(doc))
        ), contextlib.redirect_stdout(stream):
            try:
                engine.cli(batch.main)
            except SystemExit as ended:
                actual = ended.code
        self.assertEqual(actual, code, (args, stream.getvalue()))
        return json.loads(stream.getvalue())

    def prepare(self):
        self.preview = self.runcli("preview", doc=self.doc)
        self.batch = self.preview["batch"]
        self.args = ["prepare", "--answer", "A", "--expect", self.preview["preview"]]
        self.info = self.runcli(*self.args, doc=self.doc)
        self.assertEqual(self.batch, self.info["batch"])
        self.a_run = self.info["items"][0]["run"]
        self.history = dict(items=[batch.row_info(r) for r in self.info["items"]])

    def command(self, op, *extra, code=0):
        return self.runcli(op, self.batch, "--answer", "A", *extra, code=code)

    def recover(self, *extra, history=None):
        args = ["restore", "-" if history else self.batch, *extra]
        pre = self.runcli(*args, doc=history)
        return self.runcli(*args, "--expect", pre["preview"], "--execute", doc=history)

    def test_cross_links(self):
        note = self.a / "refs.md"
        note.write_text("[keep](../模拟项目二/cache.txt)")
        self.runcli("preview", doc=self.doc, code=2)
        note.write_text("ok")
        self.prepare()
        self.command("move")
        note.write_text("[keep](../模拟项目二/cache.txt)")
        result = self.command("trash", code=1)
        self.assertTrue(result["items"][0]["ok"])
        self.assertFalse(result["items"][1]["ok"])
        self.assertTrue((self.b / "cache.txt").is_file())
        self.assertFalse((self.c / "cache.txt").exists())

    def test_gate(self):
        pre = self.runcli("preview", doc=self.doc)
        self.assertEqual(pre, self.runcli("preview", doc=self.doc))
        self.assertEqual(pre["totals"]["projects"], 2)
        self.assertEqual(pre["totals"]["groups"]["temporary"]["files"], 3)
        changed = copy.deepcopy(self.doc)
        changed["items"][0]["plan"]["actions"][0]["why"] = "changed"
        for approval, doc in [("B", self.doc), ("A", changed)]:
            self.runcli(
                "prepare", "--answer", approval, "--expect", pre["preview"], doc=doc, code=2
            )
        (self.c / "cache.txt").write_text("new contents")
        self.runcli("prepare", "--answer", "A", "--expect", pre["preview"], doc=self.doc, code=2)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.trash.iterdir()), [])

    def test_overlap_and_link(self):
        (self.a / "sub").mkdir()
        for root in (self.a, self.a / "sub"):
            self.doc["items"][1]["root"] = str(root)
            self.runcli("preview", doc=self.doc, code=2)
        self.doc["items"][1]["root"] = str(self.b)
        (self.c / "README.md").write_text("[retain](cache.txt)")
        pre = self.runcli("preview", doc=self.doc)
        self.runcli("prepare", "--answer", "A", "--expect", pre["preview"], doc=self.doc, code=2)
        self.assertFalse(self.state.exists())

    def test_execution_and_recovery(self):
        self.prepare()
        self.runcli("move", self.batch, "--answer", "C", code=2)
        self.command("trash", code=1)
        self.command("move")
        self.command("trash")
        self.assertTrue(self.runcli(*self.args, doc=self.doc)["reused"])
        self.assertEqual(len(list(self.trash.iterdir())), 3)
        status = self.runcli("status", self.batch)
        self.assertEqual(status["totals"]["stats"]["trash_done"]["files"], 3)
        self.assertEqual(self.runcli("status", "-", doc=self.history)["items"], status["items"])
        self.runcli("trash", "-", "--answer", "A", doc=self.history, code=2)
        self.command("move")
        self.command("trash")
        self.assertEqual(self.runcli("status", self.batch), status)
        token = self.runcli("restore", self.batch, "--id", "caseB")["preview"]
        for extra in ([], ["--id", "caseB", "--all-actions"], ["--id", "caseA"]):
            self.runcli("restore", self.batch, "--expect", token, "--execute", *extra, code=2)
        self.assertEqual(len(list(self.trash.iterdir())), 3)
        self.recover("--id", "caseB")
        self.assertTrue((self.b / "cache.txt").exists() and (self.c / "cache.txt").exists())
        self.assertFalse((self.a / "cache.txt").exists())
        self.recover(history=self.history)
        self.assertTrue((self.a / "cache.txt").exists())
        self.assertFalse((self.a / "draft.txt").exists())
        self.command("trash")
        self.assertEqual(list(self.trash.iterdir()), [])
        self.recover("--all-actions")
        for root in (self.a, self.b, self.c):
            self.assertTrue((root / "draft.txt").exists())
        self.assertEqual(
            self.runcli("status", self.batch)["totals"]["stats"]["move_restored"]["actions"], 3
        )

    def test_resume_protection(self):
        self.prepare()
        self.command("move")
        self.command("trash", "--id", "caseA")
        event = self.state / self.a_run / "events.jsonl"
        old = event.read_bytes()
        (self.b / "keep.txt").write_text("edited")
        (self.c / "README.md").write_text("[retain](cache.txt)")
        self.command("trash", code=1)
        self.assertEqual(event.read_bytes(), old)
        self.assertTrue((self.b / "cache.txt").exists() and (self.c / "cache.txt").exists())
        (self.c / "README.md").write_text("")
        self.command("trash", code=1)
        self.assertEqual(event.read_bytes(), old)
        self.assertTrue((self.b / "cache.txt").exists())
        self.assertFalse((self.c / "cache.txt").exists())

    def test_interrupted_trash(self):
        self.prepare()
        self.command("move")
        self.command("trash", "--id", "caseA")
        events = self.state / self.a_run / "events.jsonl"
        rows = events.read_text().splitlines(True)
        events.write_text("".join(rows[:-1]))
        before = events.read_bytes()
        self.command("trash", code=1)
        self.assertEqual(before, events.read_bytes())
        self.assertEqual(
            self.runcli("status", self.batch, code=1)["items"][0]["counts"][
                "trash_interrupted_at_target"
            ],
            1,
        )
        self.recover("--id", "caseA")
        self.assertTrue((self.a / "cache.txt").exists())
        self.command("trash")
        self.assertTrue((self.a / "cache.txt").exists())

    def test_partial_archive(self):
        (self.a / "other.txt").write_text("other")
        self.doc["items"][0]["plan"]["actions"].append(
            dict(op="move", src="other.txt", dst="archive/other.txt", why="draft")
        )
        self.prepare()
        with engine.opened(self.a, self.a_run, write=True) as (p, _, record):
            dst = self.a / "archive/draft.txt"
            dst.parent.mkdir()
            record(1, "pending", dst)
            move(self.a / "draft.txt", dst)
            record(1, "done", dst)
        result = self.command("move")
        self.assertEqual(result["items"][0]["applied"], 1)
        self.command("trash")
        self.assertEqual(
            len((self.state / self.a_run / "events.jsonl").read_text().splitlines()), 6
        )

    def test_old_receipt(self):
        plan = apply_plan.prepare(self.a, self.doc["items"][0]["plan"])
        plan.update(version=1)
        run = engine.save(self.a, plan)
        with engine.opened(self.a, run, write=True) as (p, _, record):
            dest = self.trash / "legacy"
            record(2, "pending", dest)
            move(self.a / "cache.txt", dest)
            record(2, "done", dest)
        old = dict(items=[dict(id="old", root=str(self.a), run=run)])
        self.runcli("status", "-", doc=old)
        self.recover(history=old)
        self.assertTrue((self.a / "cache.txt").is_file())
        old["items"].append(old["items"][0].copy())
        self.runcli("status", "-", doc=old, code=2)

    def test_conflict_and_receipt(self):
        self.prepare()
        self.command("move")
        self.command("trash")
        before = self.runcli("restore", self.batch)
        (self.a / "cache.txt").write_text("new")
        self.runcli("restore", self.batch, code=1)
        self.runcli("restore", self.batch, "--expect", before["preview"], "--execute", code=2)
        self.assertEqual((self.a / "cache.txt").read_text(), "new")
        self.assertEqual(len(list(self.trash.iterdir())), 3)
        path = batch.receipt_path(self.batch)
        data = json.loads(path.read_bytes())
        data["items"][0]["run"] = data["items"][1]["run"]
        path.write_text(json.dumps(data))
        self.runcli("status", self.batch, code=2)

    def test_rollback_no_replay(self):
        self.prepare()
        self.command("move")
        with patch.object(bundle, "trash", side_effect=OSError("simulated handoff failure")):
            self.command("trash", "--id", "caseA", code=1)
        eventpath = self.state / self.a_run / "events.jsonl"
        events = eventpath.read_bytes()
        self.assertTrue((self.a / "cache.txt").exists())
        self.assertEqual(len(list(self.trash.iterdir())), 0)
        result = self.command("trash")
        self.assertEqual(result["totals"]["counts"]["trash_restored"], 1)
        self.assertEqual(eventpath.read_bytes(), events)
        self.assertEqual(len(list(self.trash.iterdir())), 2)

    def test_at_source_needs_review(self):
        self.prepare()
        with engine.opened(self.a, self.a_run, write=True) as (_, __, record):
            record(1, "pending", self.a / "archive/draft.txt")
        self.command("move", code=1)
        self.command("trash", code=1)
        self.assertTrue((self.a / "draft.txt").exists())
        self.assertTrue((self.a / "cache.txt").exists())
        self.recover("--all-actions", "--id", "caseA")
        self.command("move", "--id", "caseA")
        self.command("trash", "--id", "caseA", code=1)
        self.assertTrue((self.a / "draft.txt").exists())
        self.assertTrue((self.a / "cache.txt").exists())

    def test_interrupt_stops_next_roots(self):
        self.prepare()
        self.command("move")
        with patch.object(bundle, "trash", side_effect=KeyboardInterrupt()) as adapter:
            result = self.command("trash", code=1)
        self.assertEqual(adapter.call_count, 1)
        self.assertTrue(result["items"][0]["interrupted"])
        for item in result["items"][1:]:
            self.assertIn("Not attempted", item["error"])
        self.assertEqual(len(list(self.trash.iterdir())), 0)
        self.assertEqual(self.runcli("status", self.batch)["totals"]["counts"]["trash_planned"], 2)
        self.command("trash")
        self.assertEqual(len(list(self.trash.iterdir())), 2)

    def test_ambiguous_history(self):
        self.assertEqual(self.runcli("status", "-", doc=dict(items=[]))["totals"]["runs"], 0)
        self.prepare()
        self.runcli("status", self.batch, "--id", "else", code=2)
        self.runcli("status", "../outside", code=2)
        self.history["items"][0]["root"] = str(self.b)
        report = self.runcli("status", "-", doc=self.history, code=1)
        self.assertIn("error", report["items"][0])
        self.assertTrue(report["items"][1]["ok"])
        self.runcli("status", "-", "--id", "caseB", doc=self.history)

    def test_source_change_and_replaced_root(self):
        self.prepare()
        (self.b / "cache.txt").write_text("newer")
        self.c.rename(self.base / "moved")
        self.c.mkdir()
        result = self.command("move", code=1)
        self.assertTrue(result["items"][0]["ok"])
        self.assertFalse(result["items"][1]["ok"])
        self.assertFalse(result["items"][2]["ok"])
        self.assertEqual((self.b / "draft.txt").read_text(), "draft.txt1")
        self.assertEqual((self.b / "cache.txt").read_text(), "newer")
        self.assertEqual(list(self.c.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
