from pathlib import Path

if (
    __name__ != "__main__"
    or not (Path(__file__).resolve().parent / "project-wrap-up" / "scripts").is_dir()
):
    raise RuntimeError("Use tests/run.py for isolated CLI tests")
import json, tempfile, os, sys, subprocess, hashlib, copy, fcntl

here = Path(__file__).resolve().parent
work = Path(tempfile.mkdtemp(dir=here, prefix="play30-"))
tools = here / "project-wrap-up/scripts"
state = work / "private"
docs = work / "projects"
docs.mkdir()
env = {**os.environ, "PWU_STATE_DIR": str(state), "HOME": str(work), "PYTHONDONTWRITEBYTECODE": "1"}


def call(*args, tool="library", data=None, stop=False):
    p = subprocess.run(
        [sys.executable, "-B", tools / (tool + ".py"), *args],
        cwd=work,
        env=env,
        text=True,
        capture_output=True,
        input=json.dumps(data) if data != None else None,
    )
    assert stop == (p.returncode != 0), (args, p.stdout[:280], p.stderr[-260:])
    return json.loads(p.stdout)


def snap(root):
    return {
        p.relative_to(root).as_posix(): (
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in root.rglob("*")
        if p.is_file() and not p.is_symlink()
    }


def read():
    return json.loads((state / "catalog/projects.json").read_text())["projects"]


guide = docs / "交接清单.md"
targets = []
manual = {}
items = []
phases = {}
for n in range(1, 42):
    i = f"t{n:02}"
    folder = docs / ("工程" + i)
    folder.mkdir()
    file = folder / "说明.md"
    file.write_text("仅限本地的演示 " + i)
    (folder / ".env").write_text("SYNTHETIC_PRIVATE_TEST")
    (folder / "other.py").write_text("raise Exception('not executable')")
    if n == 1 or n == 3:
        web = folder / "web"
        web.mkdir()
        (web / "package.json").write_text(json.dumps(dict(scripts={"dev": "vite"})))
        (web / "package-lock.json").write_text("{}")
        (web / "index.html").write_text("<html><body>项目</body></html>")
    if n == 5:
        (folder / "index.html").write_text('<html><script src="not_here.js"></script></html>')
    if n == 8:
        (folder / "报告.csv").write_text("项目,甲,乙,合计\n数量,10,7,15")
    if n == 6:
        (folder / "package.json").write_text('{"scripts":{"dev":"echo SYNTHETIC_PRIVATE_TEST"}}')
    if n == 7:
        (folder / "main.py").symlink_to(folder / ".env")
    roots = [] if n > 31 else [str(folder)]
    if n <= 9:
        alt = folder.parent / ("另一版本" + i)
        alt.mkdir()
        (alt / "README.md").write_text("独立工作本")
        roots.append(str(alt))
    title = {
        1: "绿谷空间",
        2: "物流优化",
        3: "星云工具",
        4: "第二课堂",
        5: "系统原型",
        6: "数据看板",
        7: "评测实验",
        8: "分类统计",
    }.get(n, "实践项目" + str(n))
    targets.append("[公开说明](" + folder.name + "/" + file.name + ")")
    status = "开发留档" if n <= 10 else "待复核" if n == 11 else "本地归档"
    items.append(
        dict(
            id=i,
            title=title,
            group="A · 大二下" if n % 2 else "B · 大一上",
            kind="网站" if n in (1, 3, 5, 6) else "课程报告",
            status=status,
            result="阶段记录与说明材料",
            next="先阅读说明",
            guide=str(guide),
            links=[dict(label="交接说明", path=str(file))],
            roots=roots,
        )
    )
    if n < 10:
        manual[i] = dict(
            tech=["Python"] if n % 2 == 0 else ["JavaScript"],
            topic=["机器学习", "数据分析"] if n % 2 == 0 else ["可视化", "人工智能"],
            aliases=["花园"] if n == 1 else [],
            steps=["核对现有任务", "先用本地样例预览"],
            reuse=[
                dict(
                    name="图表筛选" if n % 2 else "样本分组",
                    scope="用于可视化或统计教学",
                    limit="核对原始数据权限",
                    link=0,
                )
            ],
            experience=dict(
                background="校内项目",
                problem="拆解需求",
                methods="分组测量",
                limits="未核验现场",
                questions=["如何验证？"],
                links=[0],
            ),
        )
manual["t02"]["experience"]["team"] = dict(basis="record", link=0, detail="团队合作")
phases["t03"] = {"phase": "frozen", "phase_basis": "user"}
phases["t01"] = {"versions": [dict(role="frozen", root=1, detail="早期原稿", basis="guide")]}
guide.write_text("\n".join(targets))
assert call("report")["count"] == 0 and not state.exists()
before = snap(docs)
a = call("preview", tool="catalog", data={"projects": items})
call("save", "--expect", a["preview"], tool="catalog", data={"projects": items})
assert len(call("preview", "--brief")["errors"]) == 41
b = call("preview", "--facts-stdin", tool="assessment", data=phases)
call("apply", "--expect", b["preview"], "--facts-stdin", tool="assessment", data=phases)
old = read()
prior = snap(state)


def preview(d=manual):
    return call("preview", "--facts-stdin", data=d)


q = preview()
assert q["checked"] == 41 and len(q["updated"]) == 41, q["errors"]
r = q["results"]
assert not r["t03"]["handoff"]["entries"] and "resume" not in r["t03"]["modes"]
assert "review" in r["t05"]["modes"] and "review" in r["t08"]["modes"]
assert r["t01"]["handoff"]["entries"][0]["command"] == "npm run dev"
assert (
    r["t01"]["experience"]["personal"] == "待核实" and "团队合作" in r["t02"]["experience"]["team"]
)
assert not r["t32"]["tech"] and not r["t32"]["handoff"]["entries"]
assert "SYNTHETIC_PRIVATE_TEST" not in json.dumps(q) and str(work) not in json.dumps(q)
assert prior == snap(state) and before == snap(docs)
for field, value in [
    ("personal", "个人完成"),
    ("team", dict(link=4, basis="user", detail="队友分工")),
    ("metrics", dict(link=0, basis="user", detail="提高七成")),
    ("background", "another@example.invalid"),
    ("ai", "推测"),
    ("methods", "/tmp/unknown"),
]:
    bad = copy.deepcopy(manual["t02"])
    bad["experience"][field] = value
    out = call("preview", "--id", "t02", "--facts-stdin", data={"t02": bad})
    assert not out["preview"] and set(out["errors"]) == {"t02"}
call("preview", "--id", "t01", "--facts-stdin", data=manual, stop=True)


def save(token, fail=False):
    return call("apply", "--expect", token, "--facts-stdin", "--brief", data=manual, stop=fail)


save("invalid", True)
with open(state / "catalog/.lock", "r+") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    save(q["preview"], True)
assert prior == snap(state)
assert save(q["preview"])["saved"]
save(q["preview"], True)
baseline = snap(state)
assert not call("preview", "--brief")["updated"]
assert {i: {k: v for k, v in x.items() if k != "library"} for i, x in read().items()} == old
assert call("report")["count"] == 41
assert call("resume", "--id", "t03")["state"] == "frozen"
assert call("resume", "--id", "t01")["checked"]
assert call("resume", "--id", "t05")["state"] == "blocked"
assert call("resume", "--id", "t37")["handoff"]["entries"] == []
assert call("details", "--id", "t01")["experience"]["metrics"] == "待核实"
assert call("find", "--query", "我想继续做之前的绿谷空间")["items"][0]["id"] == "t01"
assert call("find", "--query", "花园")["items"][0]["id"] == "t01"
assert call("find", "--like", "t01", "--mode", "reuse")["items"]
assert call("find", "--semester", "大一上", "--topic", "机器学习", "--tech", "Python")["shown"] == 4
assert call("find", "--query", "不存在的主题")["shown"] == 0
assert call("export", "--id", "t02")["t02"] == manual["t02"]
assert snap(state) == baseline and before == snap(docs)
one = copy.deepcopy(manual["t01"])
one["steps"] = ["先阅读说明并检查版本"]
p = call("preview", "--id", "t01", "--facts-stdin", data={"t01": one})
assert p["updated"] == ["t01"]
assert call("apply", "--id", "t01", "--expect", p["preview"], "--facts-stdin", data={"t01": one})[
    "saved"
]
original = read()
assert not call("preview", tool="catalog", data={"projects": items})["updated"]
alter = docs / "工程t01/web/package.json"
alter.write_text('{"scripts":{"dev":"echo SYNTHETIC_PRIVATE_TEST"}}')
assert call("resume", "--id", "t01")["state"] == "recheck"
details = call("details", "--id", "t01")
assert not details["live_checked"] and not any(e["command"] for e in details["handoff"]["entries"])
assert not call("preview", "--id", "t01")["preview"]
changed = dict(items[1], title="变更后的主题")
p = call("preview", tool="catalog", data={"projects": [changed]})
call("save", "--expect", p["preview"], tool="catalog", data={"projects": [changed]})
assert read()["t02"]["library"]["stale"]
assert not call("details", "--id", "t02")["experience"]
assert call("preview", "--id", "t02")["errors"]
x = call(
    "preview",
    "--id",
    "t04",
    "--facts-stdin",
    data={"t04": {"phase": "paused", "phase_basis": "guide"}},
    tool="assessment",
)
call(
    "apply",
    "--id",
    "t04",
    "--expect",
    x["preview"],
    "--facts-stdin",
    data={"t04": {"phase": "paused", "phase_basis": "guide"}},
    tool="assessment",
)
assert read()["t04"]["library"]["stale"]
assert original["t05"] == read()["t05"]
view = state / "catalog/index.html"
view.write_text("User edited")
old = snap(state)
x = call("preview", "--id", "t05")
call("apply", "--id", "t05", "--expect", x["preview"], stop=True)
assert snap(state) == old
print(
    "PASS 41 profiles, 10 exact, 9 multi, privacy, locking, stale, selective, overlays, simulated user edit"
)
