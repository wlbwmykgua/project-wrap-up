from pathlib import Path
import tempfile, os, sys, unittest

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / "project-wrap-up/scripts"))
import assessment, quality, relations


class BoundaryCases(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(dir=here, prefix="edge-")
        self.addCleanup(self.t.cleanup)
        self.root = Path(self.t.name)
        self.row = dict(
            roots=[str(self.root)], root_ids=[assessment.identity(self.root)], links=[], refs=[]
        )

    def test_zip_two_versions(self):
        notes = []
        names = {"演示手改.pptx": [1], "演示初版.pptx": [2]}
        for digest, codes in [(b"a", ["zip_diff", "zip_other_name"]), (b"b", ["zip_match"])]:
            notes.clear()
            relations.zip_findings(
                {0: {"演示手改.pptx": digest}},
                {0: b"z", 1: b"b", 2: b"a"},
                names,
                lambda *a, **k: notes.append((a[1], k["peer"])),
            )
            self.assertEqual([n[0] for n in notes], codes)
            self.assertEqual(notes[0][1], 1)
            if digest == b"a":
                self.assertEqual(notes[-1][1], 2)

    def test_doc_scope(self):
        (self.root / "报告.md").write_text("演示说明")
        self.assertEqual(assessment.assess(self.row)["reproduction"], "unknown")
        self.assertEqual(
            assessment.assess(self.row, {"document_only": "guide"})["reproduction"], "na"
        )
        (self.root / "main.py").write_text("print(123)")
        self.assertRaises(ValueError, assessment.assess, self.row, {"document_only": "guide"})

    def test_margins(self):
        out = []
        tab = [
            ["", "A", "B", "总人数"],
            ["A", "3", "4", "7"],
            ["B", "5", "6", "11"],
            ["总人数", "8", "9", "18"],
        ]
        quality.table(tab, 3, lambda *a: out.append(a))
        self.assertEqual(len(out), 1)
        self.assertTrue(all(n in out[0][2] for n in ("10", "9", "表 3", "第 3 列")))
        out.clear()
        tab[-1][-2] = "10"
        quality.table(tab, 3, lambda *a: out.append(a))
        self.assertFalse(out)

    def test_front_end(self):
        app = self.root / "app"
        app.mkdir()
        (self.root / "package.json").write_text('{"scripts":{"dev":"node app.js"}}')
        (self.root / "app.js").write_text('console.log("demo")')
        (app / "DemoApp.tsx").write_text('const a="https://example.invalid/wasm";')
        (app / "useLocalState.ts").write_text("localStorage.getItem('hello');")
        (app / "chat-auth.ts").write_text("auth")
        self.assertNotIn(app / "chat-auth.ts", assessment.inputs(self.row)[0])
        report = assessment.assess(self.row)
        self.assertEqual(report["reproduction"], "unknown")
        self.assertTrue(
            {"network", "storage"}
            <= {r["code"] for r in report["sections"]["reproduce"]["findings"]}
        )

    def test_unread_script(self):
        (self.root / "index.html").write_text('<html><script src="assets/a.js"></script></html>')
        (self.root / "assets").mkdir()
        (self.root / "assets/a.js").write_text("localStorage.getItem('hello')")
        self.assertEqual(assessment.assess(self.row)["reproduction"], "unknown")

    def test_no_readme_proof(self):
        (self.root / "README.md").write_text("项目状态：已完成")
        self.assertEqual(assessment.assess(self.row)["submission"], "unknown")
        self.assertRaises(
            ValueError,
            assessment.assess,
            self.row,
            {"submission": {"state": "submitted", "basis": "guide", "detail": "README 已注明"}},
        )


if __name__ == "__main__":
    unittest.main()
