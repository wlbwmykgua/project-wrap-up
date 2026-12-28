"""Synthetic, local-only handoff tests. No Git process or project execution."""

import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "project-wrap-up/scripts"))
import reentry as r
import assessment

SECRET = "NeverEmitThisSample"


def index(name, body):
    digest = hashlib.sha1(b"blob %d\0" % len(body) + body).digest()
    row = (
        struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, len(body))
        + digest
        + struct.pack(">H", len(name))
        + name
        + b"\0"
    )
    chunk = struct.pack(">4sII", b"DIRC", 2, 1) + row + b"\0" * ((8 - len(row) % 8) % 8)
    return chunk + hashlib.sha1(chunk).digest()


class Reentry(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(dir=HERE, prefix="handoff-")
        self.addCleanup(t.cleanup)
        self.work = Path(t.name)
        self.root = self.work / "course"
        self.root.mkdir()
        home = patch.dict(os.environ, HOME=str(self.work), PWU_STATE_DIR=str(self.work / "state"))
        home.start()
        self.addCleanup(home.stop)

    def file(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode())
        return p

    def pkg(self, script="vite", folder="web", **kw):
        return self.file(
            folder + "/package.json", json.dumps(dict(name=SECRET, scripts={"dev": script}, **kw))
        )

    def run_check(self, files=None, roots=None, assessment_row=None, root_ids=None):
        if roots is None:
            roots = [self.root]
        row = {
            "roots": list(map(str, roots)),
            "root_ids": root_ids or list(map(r.identity, roots)),
            "refs": [],
            "links": [],
            "assessment": assessment_row or {},
        }
        if files is None:
            files, roots, *_ = assessment.inputs(row)
        with patch("subprocess.run", side_effect=AssertionError), patch(
            "subprocess.Popen", side_effect=AssertionError
        ):
            report = r.inspect(row, files, roots)
        self.assertEqual(set(report), {"git", "entries", "cautions"})
        text = json.dumps(report, ensure_ascii=False)
        for s in (SECRET, str(self.root), "http:", "192.168."):
            self.assertNotIn(s, text)
        self.commands = [x["command"] for x in report["entries"] if x["command"]]
        self.assertTrue(all(el["location"] in (".", "web") for el in report["entries"]))
        return report

    def test_web(self):
        self.pkg("vite --host 127.0.0.1 --port 5173")
        self.file("web/package-lock.json", "{}")
        self.file("web/index.html", "<html></html>")
        report = self.run_check()
        self.assertEqual(self.commands, ["npm run dev"])
        self.assertEqual(report["entries"][0]["location"], "web")
        self.assertTrue(any("未执行" in s for s in report["cautions"]))

    def test_strict_port(self):
        self.file("web/package-lock.json", "{}")
        for script in (
            "vite --host 127.0.0.1 --port 5242 --strictPort",
            "vite dev --host=localhost --strictPort --port=65535",
        ):
            self.pkg(script)
            report = self.run_check()
            self.assertEqual(self.commands, ["npm run dev"])
            self.assertNotIn("5242", str(report))
            self.assertNotIn("localhost", str(report))
            self.assertNotIn("strictPort", str(report))

    def test_rejected_flags(self):
        valid = "vite --host 127.0.0.1 --port 5242 --strictPort"
        for script in [
            valid.replace("5242", port) for port in ("0", "-1", "65536", "99999", "1.5")
        ] + [
            valid.replace("127.0.0.1", "0.0.0.0"),
            valid.replace("vite", "next dev"),
            valid + " --host localhost",
            valid + " --port 3000",
            valid + " --strictPort",
            valid + "; echo " + SECRET,
            valid + " && " + SECRET,
            "vite --strictPort",
            "vite --port 99999",
        ]:
            self.pkg(script)
            self.run_check()
            self.assertEqual(self.commands, [], script)
        for hook in ("predev", "postdev"):
            self.file("web/package.json", json.dumps({"scripts": {"dev": valid, hook: SECRET}}))
            self.run_check()
            self.assertEqual(self.commands, [])

    def test_manager(self):
        self.pkg("next dev", packageManager="pnpm@9.3.1")
        self.run_check()
        self.assertEqual(self.commands, ["pnpm run dev"])
        self.file("web/package-lock.json", "{}")
        self.run_check()
        self.assertEqual(self.commands, [])

    def test_manifest_hazards(self):
        for script in (
            "vite --host 0.0.0.0",
            "vite && " + SECRET,
            "vite\n" + SECRET,
            "node app.js",
            "vite --host 192.168.1.1",
            1,
            {},
        ):
            self.pkg(script)
            self.run_check()
            self.assertEqual(self.commands, [])
        for body in (
            '{"scripts":{"predev":"' + SECRET + '","dev":"vite"}}',
            '{"scripts":{},"scripts":{"dev":"vite"}}',
            "[",
            "[" * 1100 + "]" * 1100,
            " " * 300000,
        ):
            self.file("web/package.json", body)
            self.run_check()
            self.assertEqual(self.commands, [])

    def test_direct(self):
        self.pkg("node app.js", ".")
        self.file("app.js", 'throw new Error("' + SECRET + '")')
        self.run_check()
        self.assertEqual(self.commands, ["npm run dev"])

    def test_specific_file_no_escalation(self):
        f = self.pkg()
        with patch("os.scandir", side_effect=AssertionError), patch.object(
            r, "inspect_one", side_effect=AssertionError
        ):
            out = self.run_check(files=[f], roots=[])
        self.assertEqual(out["entries"], [])
        self.assertEqual(out["git"], [])
        with patch.object(r, "inspect_one", side_effect=AssertionError):
            self.assertFalse(self.run_check([self.file("doc.md", "demo")])["entries"])

    def test_nested_repository_and_links(self):
        outside = self.work / "outside"
        outside.mkdir()
        unsafe = outside / "package.json"
        unsafe.write_text('{"scripts":{"dev":"vite"}}')
        (self.root / "web").symlink_to(outside, target_is_directory=True)
        with patch.object(r, "inspect_one", side_effect=AssertionError):
            self.assertEqual(self.run_check([self.root / "web/package.json"])["entries"], [])
        (self.root / "web").unlink()
        p = self.pkg()
        self.file("web/.git", "gitdir: " + SECRET)
        self.assertEqual(self.run_check([p])["entries"], [])
        q = self.root / "main.py"
        os.link(unsafe, q)
        self.assertEqual(self.run_check([q])["entries"], [])

    def test_stale_root_and_freeze(self):
        f = self.pkg()
        self.assertFalse(self.run_check([f], root_ids=[[1, 0]])["entries"])
        for a in (
            {"stale": True},
            {"phase": "frozen"},
            {"quality": "fix"},
            {"reproduction": "missing"},
            {"reproduction": "na"},
            {"facts": {"versions": [{"role": "frozen", "root": 0}]}},
        ):
            self.run_check(assessment_row=a)
            self.assertFalse(self.commands)

    def test_partial_freeze(self):
        self.pkg()
        other = self.work / "branch"
        other.mkdir()
        (other / "main.py").write_text(
            'if __name__ == "__main__":\n raise RuntimeError("' + SECRET + '")'
        )
        row = {"facts": {"versions": [{"role": "frozen", "root": 0}]}}
        result = self.run_check(roots=[self.root, other], assessment_row=row)
        self.assertEqual(self.commands, ["python3 main.py"])
        self.assertEqual(result["entries"][0]["root"], 1)
        self.assertTrue(any("多个" in msg for msg in result["cautions"]))

    def test_nonexecutables(self):
        self.file("index.html", "<html/>")
        self.file("sample.blend", "asset")
        self.file("analysis.ipynb", "{}")
        self.file("UI.swift", "asset")
        out = self.run_check()
        self.assertEqual(len(out["entries"]), 4)
        self.assertFalse(self.commands)

    def test_git(self):
        head = self.file(".git/HEAD", "ref: refs/heads/" + SECRET + "\n")
        self.file(".git/config", "[core]\n fsmonitor = " + SECRET)
        self.file(".git/hooks/pre-commit", SECRET)
        body = b"print(123)"
        main = self.file("main.py", body)
        self.file(".git/index", index(b"main.py", body))

        def stamps():
            return {
                str(p): (p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                for p in self.root.rglob("*")
            }

        original = stamps()
        out = self.run_check()
        self.assertIn("相同", out["git"][0])
        self.assertTrue(any("未跟踪" in s for s in out["cautions"]))
        self.assertEqual(stamps(), original)
        main.write_text("new")
        self.assertIn("不同", self.run_check()["git"][0])
        head.unlink()
        head.symlink_to(main)
        self.assertIn("受限", self.run_check()["git"][0])

    def test_git_pointer(self):
        self.file(".git", "gitdir: " + SECRET)
        self.assertIn("受限", self.run_check()["git"][0])


if __name__ == "__main__":
    unittest.main()
