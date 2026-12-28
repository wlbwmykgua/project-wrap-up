import os, sys, tempfile, subprocess, json, copy, stat
from pathlib import Path

if (
    __name__ != "__main__"
    or not (Path(__file__).resolve().parent / "project-wrap-up" / "scripts").is_dir()
):
    raise RuntimeError("Use tests/run.py for isolated CLI tests")
BASE = Path(__file__).resolve().parent
S = BASE / "project-wrap-up/scripts"
wd = Path(tempfile.mkdtemp(dir=BASE, prefix="sandbox-"))
state = wd / "state"
environ = {
    **os.environ,
    "PWU_STATE_DIR": str(state),
    "HOME": str(wd),
    "PYTHONDONTWRITEBYTECODE": "1",
}


def call(*args, doc=None, ok=True, tool="catalog"):
    p = subprocess.run(
        [sys.executable, "-B", str(S / (tool + ".py")), *args],
        cwd=wd,
        env=environ,
        input=json.dumps(doc, ensure_ascii=False),
        capture_output=True,
        text=True,
    )
    assert (p.returncode == 0) == ok, (args, p.stdout[:580], p.stderr[:380])
    return json.loads(p.stdout)


def fails(doc):
    call("preview", doc=doc, ok=False)


a, b, c = [wd / name for name in ("示例 A", "示例 B", "示例 C")]
for root in [a, b, c]:
    root.mkdir()
doc = a / "收尾.md"
doc.write_text(
    "[成果](../示例%20B/work%20file.md)\n[脚本](../示例%20C/tool.py)\n[网页](https://example.invalid/a)"
)
f = b / "work file.md"
f.write_text("[旧文件](gone.md)")
g = c / "tool.py"
g.write_text("raise RuntimeError()")
x = dict(
    id="01",
    group="A 组",
    title="网站原型",
    kind="软件",
    status="已归档",
    result="本地原型",
    next="先核对主分支",
    guide=str(doc),
    roots=[str(b), str(c), str(b)],
    links=[dict(label="示例", path=str(f))],
    refs=[str(g)],
)
y = dict(
    id="02",
    group="B 组",
    title='研究 <script> & "项目"',
    kind="课程",
    status="待复核",
    result="课程演示",
    next="检查数据",
    guide=str(doc),
    roots=[],
    links=[dict(label="脚本", path=str(g))],
)
data = {"projects": [x, y]}
pre = call("preview", doc=data)
assert pre["audit"]["counts"] == {"checked": 2, "cross_directory": 2, "external_or_anchor": 1}, pre
t = call("triage", doc={"items": [dict(id="01", root=p) for p in x["roots"]]})
assert t["roots"] == 2 and t["projects"] == 1 and t["totals"]["warning_counts"]["review"] == 1, t
assert not state.exists()
for bad in [".env", "my-secret.txt", "a.key", "../bad"]:
    test = copy.deepcopy(data)
    test["projects"][0]["links"][0]["path"] = str(b / bad)
    fails(test)
link = b / "alias.md"
link.symlink_to(f)
fails({"projects": [dict(x, refs=[str(link)])]})
fails({"projects": [x, x]})
fails({"projects": [x, dict(y, roots=[str(c)])]})
d = doc.read_text()
doc.write_text(
    d + "\n[未登记](../示例%20B/alias.md)\n[越界](../elsewhere)\n[远程](file:///tmp/other)"
)
assert call("preview", doc=data)["audit"]["counts"]["review"] == 3
call("save", "--expect", pre["preview"], doc=data, ok=False)
doc.write_text(d)
link.unlink()
pre = call("preview", doc=data)
out = call("save", "--expect", pre["preview"], doc=data)
assert out["projects"] == 2 and out["saved"]
assert (
    call("list", "--query", "研究")["projects"] == 1
    and call("list", "--group", "B 组")["projects"] == 1
)
assert len(call("export", "--id", "01")["projects"][0]["roots"]) == 2
assert call("audit")["changed"] == {}
plan = {"actions": [dict(op="trash", src=f.name, group="duplicate", why="模拟清理")]}
assert call("preview", str(b), "--option", "A", "--brief", tool="apply_plan", doc=plan)["impact"][
    "trash"
]["affected"] == [1]
assert call("receipts")["items"] == []
assert call("preview", doc=data)["updated"] == []
html = state / "catalog/index.html"
assert "<script> &" not in html.read_text() and "&lt;script&gt;" in html.read_text()
assert all(not (q.stat().st_mode & 0o077) for q in (state / "catalog").iterdir())
r = call("scan")
assert r["roots"] == 2 and r["recorded"] == 0
r2 = call("scan", "--expect", r["preview"])
assert r2["recorded"] == 2, r2
r = call("scan")
assert r["totals"]["status"] == {"unchanged": 2}, r
f.write_text("# 新版")
assert call("audit")["changed"]["01"]["modified"] == 1
call("scan", "--expect", r["preview"], ok=False)
r = call("scan")
assert r["totals"]["status"]["changed"] == 1, r
g.rename(c / "move.py")
assert call("audit")["counts"]["review"] == 1
(c / "move.py").rename(g)
p = call("preview", doc={"projects": [dict(x, next="新事项")]})
call("save", "--expect", p["preview"], doc={"projects": [dict(x, next="新事项")]})
assert len(call("list")["items"]) == 2
old = html.read_bytes()
html.write_text("手改")
q = call("preview", doc=data)
call("save", "--expect", q["preview"], doc=data, ok=False)
assert html.read_text() == "手改"
html.write_bytes(old)
special = b / "\x04deck.pptx"
special.write_text("mock")
doc.write_text(d + "\n[deck](../示例%20B/%04deck.pptx)")
item = dict(x, links=x["links"] + [dict(label="PPT", path=str(special))])
spec = dict(projects=[item, y])
new = call("preview", doc=spec)
call("save", "--expect", new["preview"], doc=spec)
assert "%04deck.pptx" in html.read_text() and "\x04" not in html.read_text()
assert call("audit")["counts"]["checked"] == 3
fails({"projects": [dict(item, title="bad\x04title")]})
fails({"projects": [dict(item, links=[dict(label="test", path=str(b / "new\nline"))])]})
print("PASS catalogue")
