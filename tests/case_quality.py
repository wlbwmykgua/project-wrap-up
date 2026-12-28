"""Isolated synthetic files only. No Office app or notebook runtime."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "project-wrap-up" / "scripts"))
import quality

TYPES = {"[Content_Types].xml": '<Types xmlns="urn:types"/>'}
BAD = "FAKE-PRIVATE-PAYLOAD-NEVER-EMIT"
FAKE_ID = "12" * 6
REL = 'xmlns:r="urn:relationships"'


class Quality(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE, prefix="quality-case-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "course"
        self.root.mkdir()
        ctx = patch.dict(os.environ, PWU_STATE_DIR=str(self.base / "state"), HOME=str(self.base))
        ctx.start()
        self.addCleanup(ctx.stop)

    def put(self, name, text):
        path = self.root / name
        path.write_text(text)
        return path

    def archive(self, name, parts):
        file = self.root / name
        with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as z:
            for path, content in {**TYPES, **parts}.items():
                z.writestr(path, content)
        return file

    def ppt(self, name="slides.pptx", pages=2, broken=False):
        parts = {}
        ids, rels = "", ""
        for i in range(1, pages + 1):
            ids += f'<p:sldId id="{255+i}" r:id="rId{i}"/>'
            rels += f'<Relationship Id="rId{i}" Target="slides/slide{2*i}.xml" Type="urn:slide"/>'
            if i < pages or not broken:
                parts[f"ppt/slides/slide{2*i}.xml"] = "<sld/>"
        parts["ppt/presentation.xml"] = (
            f'<p:presentation xmlns:p="urn:p" {REL}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>'
        )
        parts["ppt/_rels/presentation.xml.rels"] = f"<Relationships>{rels}</Relationships>"
        # Orphaned slides are not part of the presentation order.
        parts["ppt/slides/slide99.xml"] = "<sld/>"
        return self.archive(name, parts)

    def inspect(self, *files, roots=None, exact=()):
        before = [(p.stat().st_size, p.stat().st_mtime_ns) for p in files if p.is_file()]
        report = quality.inspect_files(
            list(files), roots if roots is not None else [self.root], exact=exact
        )
        self.assertEqual(report["checked"] + report["skipped"], len(files))
        self.assertEqual(report["total"], sum(report["counts"].values()))
        self.assertEqual(report["total"], len(report["findings"]) + report["omitted"])
        for row in report["findings"]:
            self.assertIn(row["level"], ("fix", "review", "note"))
            self.assertIn(row["file"], range(len(files)))
        output = json.dumps(report, ensure_ascii=False)
        for private in (BAD, str(self.base), "example.invalid", FAKE_ID):
            self.assertNotIn(private, output)
        self.assertEqual(
            before, [(p.stat().st_size, p.stat().st_mtime_ns) for p in files if p.is_file()]
        )
        self.assertFalse((self.base / "state").exists())
        self.result = report
        return [row["code"] for row in report["findings"]]

    def test_clean_and_ambiguous(self):
        paths = [
            self.put("data.csv", "类别,A,B,合计\n1,1,2,3\n2,4,5,9\n合计,5,7,12"),
            self.put("price.tsv", "名称\t单价\t数量\t合计\na\t5\t2\t10"),
            self.put("round.csv", "A,B,Total\n0.33,0.33,0.67"),
            self.put("ids.csv", f"学号,分数,合计\n{FAKE_ID},4,4"),
            self.put("sample.csv", "A,B,合计\n1,=A2,5\n2,,7"),
            self.put("not-a-sum.csv", "甲,乙,丙\n1,2,8"),
        ]
        self.assertFalse(self.inspect(*paths))

    def test_table(self):
        a = self.put("data.csv", "姓名,A,B,合计\n" + BAD + ",2,3,8\n乙,4,5,9")
        b = self.put("rows.tsv", "类别\t额度\n甲\t1\n乙\t1\n总计\t4")
        c = self.put("report.md", "|类别|A|B|合计|\n|---|---|---|---|\n|甲|1|1|3|\n")
        self.assertEqual(self.inspect(a, b, c), ["row_total", "column_total", "row_total"])
        self.assertEqual([f["file"] for f in self.result["findings"]], [0, 1, 2])
        self.assertIn("第 2 行", self.result["findings"][0]["detail"])

    def test_nb(self):
        marker = self.base / "must-not-start"
        cells = [
            dict(
                cell_type="code",
                source=[f'open({str(marker)!r},"w")', "NaN"],
                outputs=[
                    dict(output_type="stream", text=[BAD + "\n", "loss: NaN\n"]),
                    dict(output_type="error", evalue=BAD),
                ],
            ),
            dict(cell_type="markdown", source=["NaN"]),
            dict(
                cell_type="code",
                outputs=[dict(output_type="execute_result", data={"text/plain": ["[1, -inf]"]})],
            ),
        ]
        a = self.put("results.ipynb", json.dumps({"cells": cells}))
        self.assertEqual(
            self.inspect(a), ["notebook_nonfinite", "notebook_error", "notebook_nonfinite"]
        )
        self.assertFalse(marker.exists())
        cells[0]["outputs"] = [dict(output_type="stream", text="NaN count = 0\nNANOTECH\n")]
        cells.pop()
        a.write_text(json.dumps({"cells": cells}))
        self.assertFalse(self.inspect(a))
        b = self.put("empty.ipynb", '{"cells":[]}')
        c = self.put("bad.ipynb", '{"cells":')
        self.assertEqual(self.inspect(b, c), ["notebook_json", "notebook_no_output"])

    def test_ppt(self):
        deck = self.ppt()
        script = self.put("逐页讲稿.md", "# 第 1 页 开场\n## 第 2 页 正文\n## 第 3 页 收尾")
        self.assertEqual(self.inspect(deck, script), ["page_mismatch"])
        self.assertEqual(self.result["counts"]["review"], 1)
        self.assertEqual(self.result["findings"][0]["file"], 1)
        script.write_text("P1: 开场\nP2: 结尾")
        self.assertFalse(self.inspect(deck, script))
        script.write_text("P1: 开场\nP8: 结尾")
        self.assertEqual(self.inspect(deck, script), ["page_unverified"])
        other = self.ppt("old.pptx", 3)
        self.assertEqual(self.inspect(deck, other, script), ["page_unverified"])

    def test_missing_parts(self):
        a = self.ppt(broken=True)
        b = self.archive("incomplete.docx", {})
        c = self.put("bad.xlsx", "irrelevant")
        self.assertEqual(
            self.inspect(a, b, c), ["office_missing_part", "office_main", "office_unreadable"]
        )
        self.assertEqual(self.result["skipped"], 1)

    def test_heading_field(self):
        def row(cells):
            return "<tr>" + "".join("<tc>" + v + "</tc>" for v in cells) + "</tr>"

        def val(x):
            return "<t>" + str(x) + "</t>"

        field = "<instrText>" + BAD + "</instrText>"
        head = row([val("组别"), field + val("左"), field + val("右"), val("总人数")])
        data = "".join(
            row([val(n) for n in a])
            for a in [("甲", 3, 4, 7), ("乙", 5, 6, 11), ("总人数", 8, 9, 18)]
        )
        for j, content in enumerate([data, data.replace(val(9), field + val(9))]):
            xml = "<document><body><tbl>" + head + content + "</tbl></body></document>"
            file = self.archive(str(j) + ".docx", {"word/document.xml": xml})
            self.assertEqual(self.inspect(file), ["margin_conflict"] if not j else [])

    def test_docx(self):
        def paragraph(t):
            return f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"

        def row(values):
            return (
                "<w:tr>" + "".join("<w:tc>" + paragraph(v) + "</w:tc>" for v in values) + "</w:tr>"
            )

        script = "".join(paragraph(f"第 {i} 页 " + BAD) for i in range(1, 4))
        body = script + "<w:tbl>" + row(["甲", "乙", "合计"]) + row(["1", "2", "4"]) + "</w:tbl>"
        doc = f'<w:document xmlns:w="urn:w"><w:body>{body}</w:body></w:document>'
        urls = f'<Relationships><Relationship Type="foo/hyperlink" Target="https://example.invalid/{BAD}" TargetMode="External"/><Relationship Type="foo/image" Target="file:///{BAD}" TargetMode="External"/></Relationships>'
        file = self.archive(
            "演讲稿.docx", {"word/document.xml": doc, "word/_rels/document.xml.rels": urls}
        )
        self.assertCountEqual(
            self.inspect(file, self.ppt()),
            ["office_external", "office_hyperlink", "row_total", "page_mismatch"],
        )

    def test_xlsx(self):
        headers = '<row r="1"><c r="A1" t="inlineStr"><is><t>甲</t></is></c><c r="B1" t="inlineStr"><is><t>乙</t></is></c><c r="C1" t="s"><v>0</v></c></row>'

        def body(formula=""):
            row = f'<row r="2"><c r="A2"><v>2</v></c><c r="B2"><v>4</v></c><c r="C2">{formula}<v>7</v></c></row>'
            return f'<worksheet xmlns="urn:sheet"><sheetData>{headers}{row}</sheetData></worksheet>'

        parts = {
            "xl/workbook.xml": f'<workbook {REL}><sheets><sheet r:id="r1"/><sheet r:id="r2"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="r1" Target="/xl/worksheets/s1.xml"/><Relationship Id="r2" Target="worksheets/s2.xml"/></Relationships>',
            "xl/sharedStrings.xml": "<sst><si><t>合计</t></si></sst>",
            "xl/worksheets/s1.xml": body(),
            "xl/worksheets/s2.xml": body(f"<f>{BAD}</f>"),
        }
        self.assertEqual(
            self.inspect(self.archive("data.xlsx", parts)), ["row_total", "sheet_limited"]
        )

    def test_limits(self):
        a = self.put("many.csv", "A,B,合计\n" + "1,1,8\n" * 200)
        b = self.put("empty.csv", "")
        self.inspect(a, b)
        self.assertEqual(self.result["findings"][0]["code"], "empty_file")
        self.assertEqual(self.result["total"], 201)
        self.assertEqual(self.result["omitted"], 201 - quality.MAX_FINDINGS)
        with patch.object(quality, "MAX_FILES", 1):
            self.inspect(a, b)
            self.assertEqual(self.result["skipped"], 1)
            self.assertEqual(self.result["counts"]["note"], 1)

    def test_restricted(self):
        outside = self.base / "outside.csv"
        outside.write_text(BAD)
        link = self.root / "linked.csv"
        link.symlink_to(outside)
        hard = self.root / "shared.csv"
        os.link(outside, hard)
        blocked = self.put("credentials.csv", BAD)
        sub = self.root / "cached"
        sub.mkdir()
        self.put("cached/ignored.csv", "A,B,合计\n1,1,8")
        files = [
            outside,
            link,
            hard,
            blocked,
            sub,
            self.put("original.pdf", BAD),
            self.put(f"{FAKE_ID}.csv", BAD),
        ]
        self.inspect(*files)
        self.assertEqual(self.result["skipped"], len(files))
        self.assertEqual(self.result["counts"]["review"], 0)
        self.assertFalse(self.inspect())

    def test_hostile_xml(self):
        part = '<!DOCTYPE doc [<!ENTITY a SYSTEM "file:///nonexistent">]><document><body>&a;</body></document>'
        a = self.archive("draft.docx", {"word/document.xml": part})
        b = self.archive(
            "bundle.docx",
            {"word/document.xml": "<document><body/></document>", "../escape.xml": BAD},
        )
        c = self.archive("huge.docx", {"word/document.xml": "0" * (4 * 1024**2 + 1)})
        self.inspect(a, b, c)
        self.assertEqual(self.result["skipped"], 3)
        self.assertFalse((self.base / "escape.xml").exists())

    def test_archive_directory_budget(self):
        path = self.ppt()
        data = bytearray(path.read_bytes())
        pos = data.rfind(b"PK\x05\x06")
        data[pos + 10 : pos + 12] = b"\xff\xff"
        path.write_bytes(data)
        with patch.object(
            quality.zipfile, "ZipFile", side_effect=AssertionError("Unexpected open")
        ):
            self.assertEqual(self.inspect(path), ["not_checked"])

    def test_exact_files(self):
        a = self.put("standalone.csv", "A,B,合计\n1,2,9")
        b = self.put("script.txt", "P1\nP2\nP3")
        c = self.ppt()
        unknown = self.put("peer.csv", "A,B,合计\n2,3,7")
        with patch.object(
            os, "scandir", side_effect=AssertionError("directory listed")
        ), patch.object(os, "listdir", side_effect=AssertionError("directory listed")):
            self.assertEqual(
                self.inspect(a, b, c, unknown, roots=[], exact={a, b, c}),
                ["row_total", "not_checked"],
            )
        self.assertEqual(self.result["checked"], 3)
        self.assertEqual(self.result["skipped"], 1)
        self.assertEqual(self.inspect(b, c, exact={b, c}), ["page_mismatch"])

    def test_exact_restrictions(self):
        item = self.put("single.csv", "A,B,合计\n1,2,9")
        alias = self.root / "alias.csv"
        alias.symlink_to(item)
        parent = self.base / "shortcut"
        parent.symlink_to(self.root, target_is_directory=True)
        hard = self.root / "hard.csv"
        os.link(item, hard)
        blocked = self.put("secret.csv", BAD)
        private = self.root / "credentials"
        private.mkdir()
        hidden = self.put("credentials/file.csv", BAD)
        files = [
            alias,
            hard,
            parent / item.name,
            blocked,
            hidden,
            Path("relative.csv"),
            self.root / ".." / "outside.csv",
        ]
        self.assertEqual(self.inspect(*files, roots=[], exact=set(files)), ["not_checked"])
        self.assertEqual(self.result["skipped"], len(files))

    def test_many_unrelated(self):
        unrelated = [self.root / f"extra{i}.py" for i in range(70)]
        a = self.put("sample.csv", "A,B,合计\n1,1,9")
        self.assertEqual(self.inspect(*unrelated, a), ["row_total", "not_checked"])
        self.assertEqual(self.result["findings"][0]["file"], 70)
        self.assertEqual(self.result["checked"], 1)
        self.assertEqual(self.result["skipped"], 70)

    def test_unrelated_project(self):
        project = self.base / "another"
        project.mkdir()
        script = project / "讲稿.txt"
        script.write_text("P1\nP2\nP3\n")
        self.assertEqual(
            self.inspect(self.ppt(), script, roots=[self.root, project]), ["page_unverified"]
        )


if __name__ == "__main__":
    unittest.main()
