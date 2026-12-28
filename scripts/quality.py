"""Bounded mechanical checks on named course deliverables. Never run or extract anything."""
from collections import defaultdict
import csv
from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
import posixpath
import re
import stat
import struct
from urllib.parse import unquote
from xml.etree import ElementTree as ET
import zipfile
import zlib

from engine import check, key, project, sensitive
from health import MB, OFFICE, allowed, readable
from inventory import folder_kind

MAX_FILES, MAX_FINDINGS = 48, 40
TEXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".ipynb"}
SCRIPT = re.compile(r"讲稿|讲演稿|演讲词|发言稿|口播稿|逐页讲解|speaker[ _-]?notes|(?:^|[-_ ])script(?:$|[-_ ])", re.I)
PAGE = re.compile(r"^(?:#{1,6}\s*)?(?:第\s*([1-9][0-9]{0,2})\s*[页张]|(?:slide|ppt|p)\s*([1-9][0-9]{0,2}))(?=$|[\s:：、|｜])", re.I)
TOTAL = {"合计", "总计", "总人数", "人数合计", "合计人数", "合计（人）", "总和", "total", "sum", "grand total"}
NONADDITIVE = re.compile(r"编号|序号|学号|日期|时间|单价|平均|占比|百分|折扣|权重|比例|率|%|％|\b(?:id|date|price|rate|avg|mean)\b", re.I)
NUMBER = re.compile(r"[+-]?[0-9]{1,9}(?:\.[0-9]{1,10})?")
NONFINITE = re.compile(r"(?:^|[\s,;=:(\[])[+-]?(?:nan|inf(?:inity)?)(?![ \t]+(?:count|数量|个数))(?=$|[\s,;\])])", re.I)


def mismatches(values):
    # Compare only plain numbers. Allow for independent rounding of decimal cells.
    if len(values) < 3 or not all(NUMBER.fullmatch(v) for v in values):
        return False
    nums = [Decimal(v) for v in values]
    tolerance = sum(Decimal(1).scaleb(n.as_tuple().exponent) for n in nums if n.as_tuple().exponent < 0) / 2
    return abs(sum(nums[:-1]) - nums[-1]) > tolerance


def table(rows, number, add):
    if len(rows) < 2 or not 2 <= len(rows[0]) <= 256 or any(len(r) != len(rows[0]) for r in rows):
        return
    head = [x.casefold() for x in rows[0]]
    if any(r[0].casefold() in TOTAL | {"小计", "subtotal"} for r in rows[1:-1]):
        return
    # For a contingency table report a single conflicting intersection when
    # all other margins and the grand total agree. Never change a source cell.
    if (head[-1] in TOTAL and rows[-1][0].casefold() in TOTAL and len(rows)>=4 and len(head)>=4
            and not any(NONADDITIVE.search(v) for v in head)
            and all(re.fullmatch(r"[0-9]{1,6}",n) for r in rows[1:] for n in r[1:])):
        matrix=[[int(n) for n in r[1:]] for r in rows[1:]]
        totals=matrix[-1]
        computed=[sum(col) for col in zip(*matrix[:-1])]
        diff=[i for i,(a,b) in enumerate(zip(totals,computed)) if a!=b]
        if len(diff)==1 and diff[0]!=len(totals)-1 and all(sum(r[:-1])==r[-1] for r in matrix[:-1]):
            j=diff[0]
            add("review","margin_conflict",
                f"表 {number} 第 {j+2} 列分项合计为 {computed[j]}，表内合计为 {totals[j]}。其他行列与总计相符，请对照原始记录。")
            return
    if head[-1] in TOTAL and not any(NONADDITIVE.search(v) for v in head[:-1]):
        label = re.fullmatch(r"类别|组别|分组|项目|姓名|名称|分类|group|name|item", head[0])
        for i, row in enumerate(rows[1:], 2):
            if not label and (not row[0] or NONFINITE.fullmatch(row[0]) or row[0].startswith(("=", "+", "-")) and not NUMBER.fullmatch(row[0])):
                continue
            values = row[1:] if label or not NUMBER.fullmatch(row[0]) else row
            if mismatches(values):
                add("review", "row_total", f"表 {number} 第 {i} 行末列与前面数值之和不符，请核对加总口径。")
    if rows[-1][0].casefold() in TOTAL:
        for j in range(1, len(head)):
            if not NONADDITIVE.search(head[j]) and mismatches([r[j] for r in rows[1:]]):
                add("review", "column_total", f"表 {number} 第 {j+1} 列末行与前面数值之和不符，请核对加总口径。")


def markdown(lines, add):
    block, n, fence = [], 0, None
    for line in lines + [""]:
        token = line.lstrip()[:3]
        if token in {"```", "~~~"}:
            fence = None if token == fence else token if not fence else fence
        if not fence and len(line) <= 16384 and "|" in line and r"\|" not in line and "`" not in line:
            check(len(block) < 10000 and line.count("|") <= 257, "Table limit")
            block.append([x.strip() for x in line.strip().removeprefix("|").removesuffix("|").split("|")])
        else:
            if len(block) > 2 and all(re.fullmatch(r":?-{3,}:?", x) for x in block[1]):
                n += 1
                table(block[:1] + block[2:], n, add)
            block = []


def notebook(text, add):
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        add("fix", "notebook_json", "Notebook 文件不能解析为 JSON，请检查是否损坏或截断。")
        return
    check(isinstance(data, dict) and isinstance(data.get("cells"), list), "Notebook format")
    inspected = 0
    for i, cell in enumerate(data["cells"], 1):
        check(isinstance(cell, dict), "Cell")
        if cell.get("cell_type") != "code":
            continue
        for out in cell.get("outputs", []):
            check(isinstance(out, dict), "Output")
            if out.get("output_type") == "error":
                add("review", "notebook_error", f"第 {i} 个单元格保留了报错输出，请确认是否为预期演示。")
                inspected += 1
                continue
            value = out.get("text") if out.get("output_type") == "stream" else out.get("data", {}).get("text/plain")
            if isinstance(value, list) and all(isinstance(s, str) for s in value):
                value = "".join(value)
            if isinstance(value, str):
                inspected += 1
                if NONFINITE.search(value):
                    add("review", "notebook_nonfinite", f"第 {i} 个单元格已保存的文本输出含 NaN 或无穷值标记，请核对缺失值处理。")
    if not inspected:
        add("note", "notebook_no_output", "没有可核对的已保存文本输出，未执行 Notebook。")


def text_check(ext, raw, add):
    text = raw.decode("utf-8-sig")
    check("\x00" not in text, "Binary")
    if ext == ".ipynb":
        notebook(text, add)
    elif ext in {".csv", ".tsv"}:
        rows, size = [], 0
        for row in csv.reader(StringIO(text), delimiter="," if ext == ".csv" else "\t", strict=True):
            size += len(row)
            check(len(rows) < 30000 and size <= 120000 and len(row) <= 256, "Table limit")
            rows.append([x.strip() for x in row])
        if not rows or not rows[0] or any(len(r) != len(rows[0]) for r in rows):
            add("note", "table_shape", "表格为空或各行列数不同，未推断合计关系。")
        else:
            table(rows, 1, add)
    else:
        check(text.count("\n")+text.count("\r") <= 100000, "Line limit")
        lines = text.splitlines()
        if ext != ".txt":
            markdown(lines, add)
        return lines


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def words(node):
    return "".join(e.text or "" for e in node.iter() if tag(e) == "t").strip()


def sheet_rows(sheet, shared):
    rows = []
    for i, row in enumerate(sheet.findall("./{*}sheetData/{*}row"), 1):
        if i > 10000 or row.get("r", str(i)) != str(i):
            return None
        values = []
        for j, cell in enumerate(row.findall("{*}c")):
            # Only contiguous, uncomplicated tables beginning in A1.
            if j >= 26 or cell.get("r", "") != chr(65+j)+str(i) or cell.find("{*}f") is not None:
                return None
            value = cell.findtext("{*}v", "").strip()
            kind = cell.get("t", "n")
            if kind == "s":
                check(value.isdecimal() and int(value) < len(shared), "String index")
                value = shared[int(value)]
            elif kind == "inlineStr":
                value = words(cell)
            elif kind != "n":
                return None
            values.append(value)
        rows.append(values)
    if not rows or not rows[0] or any(len(r) != len(rows[0]) for r in rows):
        return None
    return rows


def office(f, ext, budget, add):
    # Check central metadata first. Never extract media, attachments, macros or embedded files.
    # Refuse oversized central directories before zipfile builds the member list.
    size = f.seek(0, 2)
    f.seek(max(0, size - 65557))
    tail = f.read(65557)
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or len(tail)-end < 22:
        raise zipfile.BadZipFile("Missing end record")
    count, directory_size = struct.unpack_from("<HI", tail, end+10)
    check(count <= 4000 and directory_size <= 2*MB
          and not (end >= 20 and tail[end-20:end-16] == b"PK\x06\x07"), "Directory limit")
    with zipfile.ZipFile(f) as z:
        members = z.infolist()
        check(len(members) <= 4000, "Members")
        names = set()
        for item in members:
            name = item.filename
            check(len(name) <= 1024 and name == item.orig_filename and allowed(name)
                  and "\\" not in name and all(p not in ("", ".", "..") for p in name.rstrip("/").split("/"))
                  and not stat.S_ISLNK(item.external_attr >> 16) and not item.flag_bits & 1, "Restricted")
            names.add(key(name))
        check(len(names) == len(members), "Ambiguous")
        names = set(z.namelist())
        remaining = 16 * MB

        def xml(name):
            nonlocal remaining
            item = z.getinfo(name)
            check(item.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                  and item.file_size <= min(4*MB, remaining, budget[1]), "XML limit")
            remaining -= item.file_size
            budget[1] -= item.file_size
            text = z.read(item).decode("utf-8-sig")
            check("\x00" not in text and "<!DOCTYPE" not in text and "<!ENTITY" not in text and text.count("<") <= 100000, "XML")
            return ET.fromstring(text)

        main = OFFICE[ext]
        expected = {".docx": "document", ".xlsx": "workbook", ".pptx": "presentation"}[ext]
        if main not in names or "[Content_Types].xml" not in names:
            add("fix", "office_main", "Office 压缩包缺少内容类型清单或主文档部件。")
            return
        doc = xml(main)
        if tag(doc) != expected or tag(xml("[Content_Types].xml")) != "Types":
            add("fix", "office_xml_root", "Office 主部件或内容类型清单的 XML 根元素与文件类型不符。")
            return
        folder = posixpath.dirname(main)
        links, other, targets = 0, 0, {}
        for name in sorted(n for n in names if n.endswith(".rels")):
            for rel in xml(name):
                if tag(rel) != "Relationship":
                    continue
                if rel.get("TargetMode", "").casefold() == "external":
                    if rel.get("Type", "").endswith("/hyperlink"):
                        links += 1
                    else:
                        other += 1
                elif name == folder + "/_rels/" + posixpath.basename(main) + ".rels":
                    target = unquote(rel.get("Target", ""))
                    targets[rel.get("Id")] = posixpath.normpath(posixpath.join(folder, target)).lstrip("/")
        if links:
            add("note", "office_hyperlink", f"有 {links} 条外部超链接关系，未联网验证目标。")
        if other:
            add("review", "office_external", f"有 {other} 条非超链接的外部关系，请确认换机或离线使用是否依赖原资源。")
        if ext == ".docx":
            body = doc.find("{*}body")
            if body is None:
                add("fix", "office_body", "Word 主文档缺少正文结构。")
                return
            for i, tbl in enumerate(body.findall("{*}tbl"), 1):
                tr = tbl.findall("{*}tr")
                # Headings can contain Word fields. Only use rendered labels and
                # literal data, never field instructions or formula cells.
                if any(tag(e) in {"gridSpan", "vMerge", "tbl"} for r in tr for e in r.iter()):
                    continue
                if any(tag(e) in {"instrText", "fldSimple", "fldChar"} for r in tr[1:] for e in r.iter()):
                    continue
                table([[words(c) for c in r.findall("{*}tc")] for r in tr], i, add)
            return [words(p) for p in body.findall("{*}p")]
        ppt = ext == ".pptx"
        nodes = doc.findall("./{*}sldIdLst/{*}sldId" if ppt else "./{*}sheets/{*}sheet")
        if not nodes:
            add("review", "office_empty", "主文档没有列出幻灯片或工作表，请确认是否为空稿。")
            return
        shared = [words(s) for s in xml("xl/sharedStrings.xml")] if not ppt and "xl/sharedStrings.xml" in names else []
        incomplete = 0
        for i, node in enumerate(nodes, 1):
            rid = next((v for k, v in node.attrib.items() if k.endswith("}id")), None)
            part = targets.get(rid)
            if not rid or not part or part not in names:
                add("fix", "office_missing_part", f"主文档第 {i} 项未能对应到包内的幻灯片或工作表部件。")
                return
            if not ppt:
                if not part.startswith("xl/worksheets/") or not part.endswith(".xml"):
                    incomplete += 1
                    continue
                rows = sheet_rows(xml(part), shared)
                if rows is None:
                    incomplete += 1
                else:
                    table(rows, i, add)
        if incomplete:
            add("note", "sheet_limited", f"有 {incomplete} 张工作表布局复杂或含公式，未自动核算。")
        if ppt:
            return len(nodes)


def inspect_files(files, roots, *, exact=()):
    """Return bounded, path-free findings. File indexes refer to the original input list."""
    exact = set(exact)
    allowed_roots = []
    for path in roots[:64]:
        try:
            root = project(path)
            if root == path and not sensitive(root.name):
                allowed_roots.append(root)
        except (OSError, ValueError, RuntimeError):
            pass
    allowed_roots.sort(key=lambda p: -len(p.parts))
    groups = defaultdict(lambda: [[], []])
    levels = {k: [] for k in ("fix", "review", "note")}
    counts = dict.fromkeys(levels, 0)
    checked, budget, seen = 0, [128*MB, 64*MB], set()

    def report(index, level, code, detail):
        counts[level] += 1
        if len(levels[level]) < MAX_FINDINGS:
            levels[level].append(dict(file=index, level=level, code=code, detail=detail))

    first_skip, skipped = None, 0
    for i, path in enumerate(files):
        def add(level, code, detail):
            report(i, level, code, detail)
        root = next((p for p in allowed_roots if p in path.parents), None)
        standalone = root is None and path in exact
        if standalone:
            root = path.parent
        ext = path.suffix.casefold()
        script = bool(ext in {".docx", ".txt", ".md", ".markdown"} and SCRIPT.search(path.stem))
        if not root or path in seen or (ext not in TEXT and ext not in OFFICE) or (ext == ".txt" and not script):
            first_skip = i if first_skip is None else first_skip
            skipped += 1
            continue
        if len(seen) >= MAX_FILES:
            add("note", "file_limit", f"超出上限的 {len(files)-i} 个文件未检查。")
            break
        seen.add(path)
        deck = ext == ".pptx"
        result = None
        try:
            if standalone:
                # Only validate ancestors. No listing, sibling lookup or inferred project.
                check(path.is_absolute() and ".." not in path.parts and allowed(path.as_posix())
                      and not any(parent.is_symlink() for parent in reversed(path.parents)), "Unsafe exact path")
            rel = path.relative_to(root)
            scope = path if standalone else rel
            check(not any(folder_kind(p) in {"cache", "environment"} for p in scope.parts[:-1]), "Excluded")
            with readable(root, rel.as_posix(), min(budget[0], (48 if ext in OFFICE else 6)*MB)) as f:
                size = f.seek(0, 2)
                f.seek(0)
                budget[0] -= size
                if not size:
                    add("fix", "empty_file", "文件为零字节，请核对导出结果。")
                elif ext in OFFICE:
                    result = office(f, ext, budget, add)
                else:
                    result = text_check(ext, f.read(size), add)
            checked += 1
        except (zipfile.BadZipFile, ET.ParseError, zlib.error, EOFError, struct.error):
            result = None
            add("review", "office_unreadable", "Office 压缩包或 XML 无法解析，请核对导出、加密或文件损坏情况。")
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, csv.Error, OverflowError):
            result = None
            first_skip = i if first_skip is None else first_skip
            skipped += 1
        if (deck or script) and not standalone:
            if script and result:
                result = [int(m[1] or m[2]) for line in result if (m := PAGE.match(line.strip().replace("**", "").strip("【】")))]
            groups[root][int(script)].append((i, result))

    if skipped:
        report(first_skip, "note", "not_checked",
               f"含本项共 {skipped} 个文件因重复、格式、范围、读取限制或预算未完成核验。")
    for decks, scripts in groups.values():
        if not scripts:
            continue
        i, pages = scripts[0]
        if len(decks) != 1 or len(scripts) != 1 or not decks[0][1] or pages is None:
            report(i, "note", "page_unverified", "未能唯一确定同项目的演示文稿与讲稿，未核对页码。")
            continue
        if len(pages) < 2 or pages != list(range(1, len(pages)+1)):
            report(i, "note", "page_unverified", "未识别到从第一页开始的连续讲稿标题，未推断页数差异。")
        elif len(pages) != decks[0][1]:
            n = decks[0][1]
            report(i, "review" if len(pages) > n else "note", "page_mismatch",
                   f"讲稿连续标题至第 {len(pages)} 页，演示文稿列出 {n} 页，请核对封面、隐藏页及附录。")
    rows = sum(levels.values(), [])[:MAX_FINDINGS]
    total = sum(counts.values())
    return dict(checked=checked, skipped=len(files)-checked, findings=rows, counts=counts,
                total=total, omitted=total-len(rows),
                limitations="仅核对显式合计、已保存文本输出、选定结构与页码，独立材料不配对，不验证正文事实、公式、显示效果、复现或外链可用性。")
