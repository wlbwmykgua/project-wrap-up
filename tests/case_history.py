"""Test metadata snapshots in disposable local fixtures only."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "project-wrap-up" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import history
import health
import diagnose


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="histcase-", dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "state"
        settings = patch.dict(
            os.environ,
            PWU_STATE_DIR=str(self.state),
            HOME=str(self.base),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        settings.start()
        self.addCleanup(settings.stop)
        self.root = self.base / "project"
        self.root.mkdir()
        self.note = self.root / "README.md"
        self.note.write_text("[see](missing1.md)\n")
        self.args = history.defaults(self.root)

    def compare(self):
        return history.compare(self.root, self.args)

    def save(self, decision=None):
        info = self.compare()
        decisions = (
            {w["id"]: decision for w in info["warnings"] if w["observed"]} if decision else None
        )
        return history.record(self.root, info["token"], decisions, self.args)

    def test_readonly_reuse(self):
        first = history.compare(self.root)
        live = diagnose.examine(self.root, self.args)
        self.assertEqual(live["history"], first)
        self.assertFalse(self.state.exists())
        self.assertFalse(first["has_baseline"])
        self.assertEqual(first["counts"]["new"], 1)
        self.assertEqual(
            live["health"]["warnings"]["samples"]["fix"][0]["warning_id"],
            first["warnings"][0]["id"],
        )
        history.record(self.root, first["token"])
        path = next((self.state / "history").iterdir())
        before = path.stat()
        with patch.object(
            history, "collect", side_effect=AssertionError("unexpected content read")
        ):
            again = history.compare(self.root)
        self.assertTrue(again["reused"])
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(again["counts"]["pending"], 1)
        self.assertEqual(before.st_mtime_ns, path.stat().st_mtime_ns)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(again["token"], diagnose.examine(self.root, self.args)["history"]["token"])
        self.save("retained")
        self.assertEqual(self.compare()["counts"]["retained"], 1)
        self.assertEqual(self.compare()["warning_counts"]["fix"], 1)

    def test_change(self):
        stale = self.compare()
        self.save("verified")
        with self.assertRaises(ValueError):
            history.record(self.root, stale["token"])
        (self.root / "unrelated.txt").write_text("random")
        info = self.compare()
        self.assertEqual(info["files"]["added"], 1)
        self.assertEqual(info["counts"]["verified"], 1)
        self.assertFalse(info["reused"])
        self.save()
        (self.root / "unrelated.txt").unlink()
        (self.root / "other.txt").write_text("more")
        old = self.note.stat()
        self.note.write_text("[See](missing1.md)\n")
        os.utime(self.note, ns=(old.st_atime_ns, old.st_mtime_ns))
        info = self.compare()
        self.assertEqual(info["files"], {"modified": 1, "added": 1, "removed": 1})
        self.assertEqual(info["counts"]["recheck"], 1)
        self.note.write_text("[See](missing2.md)\n")
        with self.assertRaises(ValueError):
            history.record(self.root, info["token"])
        info = self.compare()
        self.assertEqual(info["counts"]["new"], 1)
        self.assertEqual(info["counts"]["resolved"], 1)
        self.assertEqual(info["warning_counts"]["fix"], 1)
        with self.assertRaises(ValueError):
            history.record(self.root, info["token"], {stale["warnings"][0]["id"]: "retained"})
        with self.assertRaises(ValueError):
            history.record(self.root, info["token"], {info["warnings"][0]["id"]: "cleared"})
        self.save("verified")
        (self.root / "missing2.md").touch()
        self.assertEqual(self.compare()["counts"]["resolved"], 1)
        self.save()
        self.assertEqual(self.compare()["counts"]["resolved"], 0)

    def test_multiple(self):
        self.note.write_text(
            "[same](gone.md) " * 31 + "\n" + "\n".join(f"[ref]({i}.md)" for i in range(70))
        )
        info = self.compare()
        self.assertEqual(info["counts"]["new"], 101)
        self.assertEqual(len({w["id"] for w in info["warnings"]}), 101)
        self.save("retained")
        self.assertEqual(self.compare()["counts"]["retained"], 101)
        self.assertEqual(
            diagnose.examine(self.root, self.args)["history"]["counts"]["retained"], 101
        )
        with patch.object(history, "MAX_WARNINGS", 15):
            other = self.base / "other"
            other.mkdir()
            (other / "README.md").write_text(self.note.read_text())
            too_many = history.compare(other)
            self.assertEqual(too_many["omitted_warnings"], 86)
            self.assertEqual(too_many["counts"]["pending"], 86)
            self.assertIsNone(too_many["token"])
            self.assertEqual(too_many["status"], "partial")

    def test_opaque(self):
        source = self.root / "auth-confidential-material.txt"
        source.write_text("fictional-value-123")
        self.note.write_text("do not capture this text")
        member = "abc@fake.invalid"
        with zipfile.ZipFile(self.root / "release.zip", "w") as z:
            z.writestr(member, "fictitious")
        self.save("retained")
        info = self.compare()
        self.assertEqual(info["privacy_counts"]["credential"], 1)
        self.assertEqual(info["archive_privacy_counts"]["identity"], 1)
        self.assertEqual(info["counts"]["retained"], 2)
        state = next((self.state / "history").iterdir()).read_text()
        for value in (
            str(self.root),
            source.name,
            "fictional-value-123",
            "do not capture",
            member,
            "release.zip",
            "README.md",
        ):
            self.assertNotIn(value, state)
            self.assertNotIn(value, json.dumps(info))
        source.rename(self.root / "auth-elsewhere.txt")
        self.assertEqual(self.compare()["counts"]["recheck"], 1)
        self.save("verified")
        self.args.audience = "public"
        info = self.compare()
        self.assertFalse(info["reused"])
        self.assertEqual(info["counts"]["recheck"], 2)
        self.assertEqual(info["audience"], "public")
        self.save("verified")
        self.args.scope = "delivery"
        self.args.deliverable = ["release.zip"]
        self.assertEqual(self.compare()["counts"]["recheck"], 2)
        self.assertFalse(self.compare()["reused"])

    def test_zip_pair(self):
        work = self.root / "data.txt"
        work.write_text("source v2")
        with zipfile.ZipFile(self.root / "release.zip", "w") as z:
            z.writestr("data.txt", "source v1")
        self.save("verified")
        self.assertEqual(self.compare()["counts"]["verified"], 2)
        work.write_text("source v3")
        self.assertEqual(self.compare()["counts"]["recheck"], 1)
        self.assertEqual(self.compare()["counts"]["verified"], 1)

    def test_unverifiable_archive_or_pair(self):
        archive = self.root / "bundle.zip"
        work = self.root / "data.txt"
        work.write_text("second")

        def pack(private=False):
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("data.txt", "first")
                z.writestr("internal.md", "[x](missing.txt)")
                if private:
                    z.writestr(".env", "fixture")

        pack()
        self.save("retained")
        duplicate = self.root / "more" / "data.txt"
        duplicate.parent.mkdir()
        duplicate.write_text("another")
        info = self.compare()
        self.assertEqual(info["unconfirmed_absences"], 1)
        self.assertEqual(info["counts"]["resolved"], 0)
        duplicate.unlink()
        work.write_text("first")
        self.assertEqual(self.compare()["counts"]["resolved"], 1)
        pack(True)
        info = self.compare()
        self.assertEqual(info["counts"]["resolved"], 0)
        self.assertEqual(info["unconfirmed_absences"], 2)
        self.assertIsNone(info["token"])

    def test_limits_directory_symlink(self):
        self.note.write_text("[x](a/b/c)")
        (self.root / "a" / "b").mkdir(parents=True)
        self.save("verified")
        (self.root / "a" / "b" / "c").mkdir()
        self.assertEqual(self.compare()["counts"]["resolved"], 1)
        with patch.object(health, "MAX_DOCS", 0):
            partial = self.compare()
            self.assertEqual(partial["status"], "partial")
            self.assertEqual(partial["counts"]["resolved"], 0)
            self.assertEqual(partial["counts"]["recheck"], 1)
        self.note.unlink()
        self.note.symlink_to(self.base / "outside")
        info = self.compare()
        self.assertEqual(info["status"], "partial")
        self.assertEqual(info["counts"]["resolved"], 0)
        self.assertEqual(info["skipped"]["symlink"], 1)
        self.assertGreater(info["unverified"]["scope"], 0)

    def test_maxfiles(self):
        with patch.object(history, "MAX_FILES", 2):
            for i in range(9):
                (self.root / f"{i}.dat").touch()
            self.save()
            info = self.compare()
            self.assertEqual(info["status"], "partial")
            self.assertTrue(info["reused"])
            self.assertEqual(info["untracked_files"], 8)
            self.note.write_text("[c](elsewhere)")
            info = self.compare()
            self.assertIsNone(info["files"]["added"])
            self.assertFalse(info["reused"])

    def test_invalid_directory(self):
        self.state.mkdir(mode=0o700)
        (self.state / "history").symlink_to(self.base / "invalid", target_is_directory=True)
        invalid = self.compare()
        self.assertEqual(invalid["status"], "unavailable")
        self.assertIsNone(invalid["token"])
        with self.assertRaises(ValueError):
            history.record(self.root, "invalid")
        self.assertFalse((self.base / "invalid").exists())
        with patch.dict(os.environ, PWU_STATE_DIR=str(self.root / "bad-state")):
            self.assertEqual(self.compare()["status"], "unavailable")
            self.assertFalse((self.root / "bad-state").exists())

    def test_corrupt(self):
        self.save()
        path = next((self.state / "history").iterdir())
        path.write_text("bad-data")
        info = self.compare()
        self.assertEqual(info["status"], "unavailable")
        self.assertEqual(info["warning_counts"]["fix"], 1)
        self.assertIsNone(info["token"])
        with self.assertRaises(ValueError):
            history.record(self.root, "invalid")
        self.assertEqual(path.read_text(), "bad-data")
        path.unlink()
        path.symlink_to(self.note)
        self.assertEqual(self.compare()["status"], "unavailable")

    def test_git(self):
        def git(*args):
            subprocess.run(
                [
                    "/usr/bin/git",
                    "-C",
                    str(self.root),
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=fixture@example.invalid",
                    *args,
                ],
                check=True,
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )

        git("init", "-q")
        git("add", "README.md")
        git("commit", "-qm", "one")
        self.save("retained")
        self.assertTrue(self.compare()["reused"])
        self.assertFalse(self.compare()["git_changed"])
        git("commit", "-qm", "two", "--allow-empty")
        self.assertTrue(self.compare()["git_changed"])
        self.assertEqual(self.compare()["counts"]["recheck"], 1)
        self.save("retained")
        git("checkout", "-qb", "alternate")
        self.assertTrue(self.compare()["git_changed"])
        self.assertEqual(self.compare()["counts"]["recheck"], 1)
        self.assertNotIn("alternate", next((self.state / "history").iterdir()).read_text())

    def test_budget_reuse(self):
        for i in range(140):
            (self.root / f"note{i}.md").write_text(f"[ref](missing-{i}.txt)")
        for i in range(960):
            (self.root / f"data{i}.csv").touch()
        first = self.compare()
        self.assertEqual(first["total_files"], 1101)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["counts"]["new"], health.MAX_DOCS)
        self.assertGreater(first["unverified"]["scope"], 0)
        self.save("retained")
        with patch.object(history, "collect", side_effect=AssertionError("read again")):
            again = self.compare()
        self.assertTrue(again["reused"])
        self.assertEqual(again["status"], "partial")
        self.assertEqual(again["counts"]["retained"], health.MAX_DOCS)
        self.note.unlink()
        later = self.compare()
        self.assertGreater(later["unconfirmed_absences"], 0)
        self.assertIsNone(later["token"])
        self.assertEqual(later["counts"]["resolved"], 0)

    def test_state_race_and_aliases(self):
        self.save()
        info = self.compare()
        key = info["warnings"][0]["id"]
        history.record(self.root, info["token"], {key: "retained"})
        with self.assertRaises(ValueError):
            history.record(self.root, info["token"], {key: "verified"})
        self.assertEqual(self.compare()["counts"]["retained"], 1)
        path = next((self.state / "history").iterdir())
        alias = self.base / "alias"
        os.link(path, alias)
        self.assertIsNone(self.compare()["token"])
        alias.unlink()
        path.chmod(0o644)
        self.assertEqual(self.compare()["status"], "unavailable")
        path.chmod(0o600)
        with patch.dict(os.environ, PWU_STATE_DIR=str(self.base / "alt")):
            self.assertFalse(self.compare()["has_baseline"])
            self.assertFalse((self.base / "alt").exists())

    def test_git_unborn(self):
        subprocess.run(
            ["/usr/bin/git", "-C", str(self.root), "init", "-q"],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(self.compare()["git_status"], "checked")
        self.save()
        self.assertTrue(self.compare()["reused"])

    def test_cli(self):
        def cli(tool, *args, data=None):
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / tool), *args],
                input=data,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            return json.loads(result.stdout)

        info = cli("diagnose.py", str(self.root))["history"]
        self.assertFalse(self.state.exists())
        data = json.dumps({info["warnings"][0]["id"]: "retained"})
        saved = cli(
            "history.py",
            "record",
            str(self.root),
            "--expect",
            info["token"],
            "--decisions-stdin",
            data=data,
        )
        self.assertTrue(saved["saved"])
        self.assertEqual(cli("history.py", "compare", str(self.root))["counts"]["retained"], 1)


if __name__ == "__main__":
    unittest.main()
