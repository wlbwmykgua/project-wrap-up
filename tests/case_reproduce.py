"""Read-only smoke and adversarial checks against isolated simulated materials."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "project-wrap-up/scripts"))
import reproduce as rp


class Preflight(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory(dir=HERE, prefix="simrepro-")
        self.addCleanup(self.sandbox.cleanup)
        self.root = Path(self.sandbox.name)

    def write(self, name, content="simulation"):
        f = self.root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
        return f

    def check(self, files, status, include=(), exclude=(), roots=None):
        if roots is None:
            roots = [self.root]
        with patch("os.scandir", side_effect=AssertionError("no enumeration")), patch(
            "socket.socket", side_effect=AssertionError("no network")
        ), patch("subprocess.Popen", side_effect=AssertionError("no subprocess")):
            report = rp.inspect_files(files, roots)
        self.assertEqual(report["status"], status, report)
        self.assertEqual(report["checked"] + report["skipped"], len(files))
        self.assertTrue(set(report) == {"status", "checked", "skipped", "findings"})
        self.assertNotIn(str(self.root), json.dumps(report, ensure_ascii=False))
        self.assertNotIn("PRIVATE_MARKER", json.dumps(report))
        for item in report["findings"]:
            self.assertTrue(set(item) <= {"level", "detail", "code", "file", "root"})
            self.assertTrue(item["level"] in ("note", "fix", "review"))
            self.assertRegex(item["code"], "^[a-z_]+$")
            self.assertNotRegex(item["detail"], r"[\\/]|[a-zA-Z]:")
            if "file" in item:
                self.assertIn(item["file"], range(len(files)))
        codes = {item["code"] for item in report["findings"]}
        self.assertTrue(set(include) <= codes, report)
        self.assertFalse(set(exclude) & codes, report)
        return report

    def test_docs(self):
        for files in (
            [],
            [self.write("报告.pdf"), self.write("演示.pptx")],
            [self.write("README.md", "请阅读论文 https://sample.invalid 和技术手册")],
        ):
            out = self.check(files, "unknown", ["not_applicable"])
            self.assertTrue(all(x["level"] == "note" for x in out["findings"]))

    def test_lock_is_not_execution(self):
        a = self.write("package.json", '{"dependencies":{"vite":"*"}}')
        b = self.write("package-lock.json", "PRIVATE_MARKER")
        self.check([a, b], "unknown", ["entry_unknown", "manifest", "lock"], ["entry"])
        self.check([self.write("README.md", "npm run dev")], "unknown", ["guide"])
        self.check(
            [self.write("package.json", '{"scripts":{"start":"node app.js"}}'), b],
            "missing",
            ["entry_missing"],
        )
        self.check([a, b, self.write("app.js", 'console.log("example")')], "ready", ["entry"])

    def test_inputs(self):
        p = self.write("main.py", 'import pandas as pd\nx=pd.read_csv("input.csv")')
        dep = self.write("requirements.txt", "pandas")
        self.check([p], "missing", ["dependency", "input_missing"])
        data = self.write("input.csv")
        self.check([p], "unknown", ["input_found", "dependency"])
        self.check([p, dep], "ready", ["entry", "manifest", "input_found"])
        self.check([p, dep], "unknown", ["input_unknown"], ["input_found"], roots=[])
        self.check([p, dep, data], "ready", ["input_found", "input"], roots=[])

    def test_no_execution(self):
        marker = self.root / "PRIVATE_MARKER"
        f = self.write("main.py", 'open("PRIVATE_MARKER","w").write("never")\nraise SystemExit()')
        self.check([f], "ready", ["entry"], ["input_missing"])
        self.assertFalse(marker.exists())

    def test_out_of_scope(self):
        f = self.write("main.py", 'open("../PRIVATE_MARKER.csv")')
        self.check([f], "unknown", ["input_unknown"], ["input_missing"])
        f = self.write(
            "main.py", 'from pathlib import Path\nPath("/data/PRIVATE_MARKER/data").read_text()'
        )
        self.check([f], "unknown", ["absolute"], ["input_missing"])
        f = self.write("main.py", 'open("D:/PRIVATE_MARKER/data.csv")')
        self.check([f], "unknown", ["absolute"])

    def test_ignore_unrelated_imports(self):
        f = self.write("web/main.py", 'import pandas\nprint("test")')
        g = self.write("api/requirements.txt", "pandas")
        self.check([f, g], "unknown", ["dependency"], roots=[f.parent, g.parent])
        self.check([f, g], "unknown", ["dependency"])
        self.check([f, self.write("requirements.txt", "pandas")], "ready", ["manifest"])

    def test_incomplete_or_guarded(self):
        f = self.write("main.py", 'if True:\n  open("optional.txt")')
        self.check([f], "unknown", ["input_unknown"], ["input_missing"])
        f = self.write("main.py", 'from pathlib import Path\nPath("missing.txt").read_text()')
        self.check([f], "missing", ["input_missing"])
        f = self.write("src/main.py", 'open("input.csv")')
        self.check([f], "unknown", ["input_unknown"], ["input_missing"])
        f = self.write("main.py", "open(path_variable)")
        self.check([f], "unknown", ["input_unknown"])

    def test_path_alias_and_config(self):
        f = self.write(
            "main.py",
            'DATA_PATH="/data/PRIVATE_MARKER"\nopen(DATA_PATH)\nos.environ["PRIVATE_MARKER"]',
        )
        self.check([f], "unknown", ["absolute", "config"])
        f = self.write("main.py", 'raw_file="data.csv"\nopen(raw_file)')
        self.check([f], "missing", ["input_missing"])
        self.check([self.root / "deleted.py"], "missing", ["file_missing"])

    def test_optional_or_generated(self):
        f = self.write("run.py", 'def example():\n  open("example.csv")\nprint("demo")')
        self.check([f], "unknown", ["input_unknown"], ["input_missing"])
        f = self.write("run.py", 'open("output.csv","w")\nopen("output.csv")')
        self.check([f], "unknown", ["input_unknown"], ["input_missing"])

    def test_private_names_do_not_block_normal_file(self):
        sensitive = [self.write("secret-" + str(i) + ".py") for i in range(12)]
        f = self.write("main.py", "print(1)")
        self.check(sensitive + [f], "unknown", ["entry", "limited"])

    def test_network_and_state(self):
        f = self.write(
            "main.py",
            """import requests, keyring, sqlite3, os
requests.get("https://PRIVATE_MARKER.invalid")
keyring.get_password("a", "b")
sqlite3.connect("database")
os.getenv("PRIVATE_MARKER_API_KEY")
model.from_pretrained("PRIVATE_MARKER")""",
        )
        self.check([f], "unknown", ["keychain", "database", "network", "model", "config"])
        f = self.write(
            "main.js",
            """// localStorage.getItem("example")
const v = indexedDB.open("PRIVATE_MARKER");
fetch("https://PRIVATE_MARKER.invalid")
const b=process.env.PRIVATE_MARKER
""",
        )
        self.check([f], "unknown", ["network", "storage", "config"])
        f = self.write("main.swift", "let query = SecItemCopyMatching(q,nil)")
        self.check([f], "unknown", ["keychain"])
        f = self.write(
            "main.js", '// localStorage.getItem("x")\nconsole.log("https://example.invalid")'
        )
        self.check([f], "ready", ["entry"], ["storage", "network"])

    def test_html(self):
        f = self.write("index.html", '<html><a href="https://example.invalid">link</a></html>')
        self.check([f], "ready", ["entry"], ["network"])
        f = self.write("index.html", '<html><script src="missing.js"></script></html>')
        self.check([f], "missing", ["input_missing"])
        f = self.write(
            "index.html", '<html><script>localStorage.getItem("PRIVATE_MARKER")</script></html>'
        )
        self.check([f], "unknown", ["storage"])
        f = self.write("index.html", '<script src="https://cdn.invalid/PRIVATE_MARKER"></script>')
        self.check([f], "unknown", ["network"])

    def test_notebook(self):
        f = self.write(
            "demo.ipynb",
            json.dumps(
                {
                    "cells": [
                        {"cell_type": "markdown", "source": 'open("missing.csv")'},
                        {
                            "cell_type": "code",
                            "source": ['print("demo")'],
                            "outputs": ['open("missing.csv")'],
                        },
                    ]
                }
            ),
        )
        self.check([f], "ready", ["entry"], ["input_missing"])

    def test_3d(self):
        self.check([self.write("scene.blend")], "unknown", ["asset", "asset_only"])
        self.check([self.write("model.glb")], "unknown", ["asset", "asset_only"])
        self.check([self.write("mesh.stl")], "unknown", (), ["asset"])
        f = self.write(
            "scene.gltf", '{"buffers":[{"uri":"missing.bin"}],"images":[{"uri":"data:fake"}]}'
        )
        self.check([f], "missing", ["asset_ref", "asset_missing"])
        self.write("missing.bin")
        self.check([f], "unknown", ["asset_ref", "input_found"], ["asset_missing"])
        f = self.write("scene.mtl", "map_Kd tex.jpg")
        self.check([f], "missing", ["asset_missing"])
        f = self.write("scene.obj", "mtllib example.mtl")
        self.check([f], "missing", ["asset_missing"])

    def test_restricted(self):
        paths = [
            self.write(name, 'print("PRIVATE_MARKER")')
            for name in (
                "creDentials.py",
                ".env.py",
                "oauth.py",
                "private/main.py",
                "node_modules/main.js",
                "api_key.py",
                "token/main.py",
                "vault/main.py",
                "passWord.py",
            )
        ]
        f = self.write("real.py", 'print("PRIVATE_MARKER")')
        hard = self.root / "hard.py"
        os.link(f, hard)
        sym = self.root / "sym.py"
        sym.symlink_to(f)
        link = self.root / "link"
        link.symlink_to(f.parent, target_is_directory=True)
        fifo = self.root / "pipe.py"
        os.mkfifo(fifo)
        with patch("os.fdopen", side_effect=AssertionError("no body reads")):
            out = self.check(
                paths + [hard, sym, link / "real.py", fifo], "unknown", ["limited"], ["entry"]
            )
            self.assertEqual(out["checked"], 0)

    def test_data_and_locks_metadata_only(self):
        files = [
            self.write(name, "PRIVATE_MARKER")
            for name in (
                "uv.lock",
                "requirements.txt",
                "sample.db",
                "model.pt",
                "input.csv",
                "main.blend",
            )
        ]
        with patch("os.fdopen", side_effect=AssertionError("no body reads")):
            self.check(
                files, "unknown", ["lock", "manifest", "database", "model", "asset", "input"]
            )

    def test_limits(self):
        self.check([self.write("main.py", "x" * (1 + rp.MAX_FILE))], "unknown", ["limited"])
        self.check(
            [self.write("main.py", 'print("x")')] * (1 + rp.MAX_FILES), "unknown", ["limited"]
        )
        files = [self.write("main.py", 'print("a")')]
        with patch.object(rp, "MAX_BYTES", 2):
            self.check(files, "unknown", ["limited"])
        with patch.object(rp, "MAX_REFS", 0):
            self.check(
                [self.write("main.py", 'open("x")')], "unknown", ["limited"], ["input_missing"]
            )

    def test_malformed(self):
        for file in ("package.json", "x.gltf", "broken.ipynb", "main.py"):
            self.check([self.write(file, "{{")], "unknown", ["limited"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
