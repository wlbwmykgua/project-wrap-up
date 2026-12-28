"""2.8 end to end update, simulated only."""

import tempfile, json, subprocess, os, sys, hashlib, zipfile, copy
from pathlib import Path

if (
    __name__ != "__main__"
    or not (Path(__file__).resolve().parent / "project-wrap-up" / "scripts").is_dir()
):
    raise RuntimeError("Use tests/run.py for isolated CLI tests")
HOME = Path(__file__).resolve().parent
S = HOME / "project-wrap-up/scripts"
wd = Path(tempfile.mkdtemp(dir=HOME, prefix="life28-"))
state = wd / "records"
env = {**os.environ, "PWU_STATE_DIR": str(state), "HOME": str(wd), "PYTHONDONTWRITEBYTECODE": "1"}


def run(op, *args, data=None, tool="assessment", fail=False):
    r = subprocess.run(
        [sys.executable, "-B", S / (tool + ".py"), op, *args],
        cwd=wd,
        env=env,
        text=True,
        capture_output=True,
        input=json.dumps(data, ensure_ascii=False) if data is not None else None,
    )
    assert fail == (r.returncode != 0), (op, args, r.returncode, r.stdout[:250], r.stderr[-280:])
    return json.loads(r.stdout)


def snap(root):
    return {
        str(f.relative_to(root)): (f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
        for f in root.rglob("*")
        if f.is_file() and not f.is_symlink()
    }


docs = wd / "projects"
docs.mkdir()
guide = docs / "summary.md"
items = []
facts = {}
lines = []
phases = ["持续维护", "阶段完成", "正式归档", "暂时搁置", "历史冻结", "待确认"]
for i in range(1, 42):
    project = docs / f"样本{i:02}"
    project.mkdir()
    phase = phases[(i - 1) % 6]
    doc = project / "README.md"
    doc.write_text("项目状态：" + phase + "\n\n# " + str(i))
    (project / "run.py").write_text("raise RuntimeError('DO NOT RUN')\n")
    (project / "old.txt").write_text("simulated old")
    (project / ".env").write_text("simulation:DO_NOT_SHOW")
    if i == 1:
        (project / "numbers.csv").write_text("项目,甲,乙,合计\nA,4,6,9\n")
        (project / "results.ipynb").write_text(
            json.dumps(
                {
                    "cells": [
                        {
                            "cell_type": "code",
                            "source": ["pass"],
                            "outputs": [{"output_type": "stream", "text": ["NaN"]}],
                        }
                    ]
                }
            )
        )
    if i == 3:
        (project / "one.txt").symlink_to(project / ".env")
    if i == 7:
        (project / "index.html").write_text('<!doctype html><img src="offline_missing.png">')
    if i == 6:
        (project / "README.md").write_text("状态：历史冻结\n状态：维护中")
    lines.append(f"[doc]({project.name}/README.md)")
    items.append(
        dict(
            id=f"p{i:02}",
            title="项目" + str(i),
            kind="课程" if i % 2 == 0 else "软件",
            group="第" + str(i % 3) + "组",
            status="原型留档" if i == 2 else "待复核",
            result="资料",
            next="保留证据",
            guide=str(guide),
            links=[dict(label="说明", path=str(doc))],
            roots=[str(project)] if i <= 30 else [],
            refs=[],
        )
    )
guide.write_text("\n".join(lines))
project = docs / "样本01"
facts["p01"] = {
    "phase": "active",
    "phase_basis": "user",
    "versions": [{"role": "branch", "detail": "保留两个分支", "basis": "guide", "root": 0}],
    "notes": [dict(area="quality", basis="guide", level="review", detail="核查原始记录")],
}
facts["p04"] = {"submission": dict(state="submitted", basis="receipt", detail="模拟回执已核实")}
facts["p05"] = {"phase": "frozen", "phase_basis": "user"}
facts["p02"] = {
    "verified_run": {
        "date": "2025-01-01",
        "actual": True,
        "environment": "Linux 测试机",
        "link": 0,
        "result": "运行输出通过核对",
    }
}
allrows = {"projects": items}
before = snap(docs)
assert run("one", project)["phase"] == "active"
assert run("one", docs / "样本06")["phase"] == "unknown"
assert not state.exists()
token = run("preview", data=allrows, tool="catalog")["preview"]
run("save", "--expect", token, tool="catalog", data=allrows)
before_index = snap(state)


def prev():
    return run("preview", "--facts-stdin", data=facts)


p = prev()
assert p["checked"] == 41 and not p["errors"], p["errors"]
assert p["results"]["p05"]["phase"] == "frozen"
assert p["results"]["p02"]["reproduction"] == "verified"
assert p["results"]["p04"]["submission"] == "submitted"
assert p["results"]["p01"]["quality"] in ("fix", "review")
assert p["results"]["p07"]["reproduction"] == "missing", p["results"]["p07"]
assert p["results"]["p34"]["files"] == 1
assert p["results"]["p01"]["submission"] == "unknown"
assert snap(state) == before_index
assert "DO_NOT_SHOW" not in json.dumps(p)
bad = copy.deepcopy(facts)
bad["p04"]["submission"]["basis"] = "guide"
assert run("preview", "--facts-stdin", data=bad)["errors"].keys() == {"p04"}
bad["p04"] = {
    "notes": [dict(area="quality", level="fix", detail="fixture@example.invalid", basis="guide")]
}
assert run("preview", "--facts-stdin", data=bad)["preview"] == None
run("apply", "--expect", "wrong", "--facts-stdin", data=facts, fail=True)
assert snap(state) == before_index
save = run("apply", "--expect", p["preview"], "--brief", "--facts-stdin", data=facts)
assert len(save["updated"]) == 41
assert snap(docs) == before
assert not run("preview", "--brief")["updated"]
assert not run("preview", tool="catalog", data=allrows)["updated"]
assert run("list", "--query", "历史冻结", tool="catalog")["projects"] >= 1
assert run("preview", "--id", "p05", data=None)["checked"] == 1
saved = snap(state)
v = run("preview", "--id", "p01")
run("apply", "--id", "p01", "--expect", v["preview"])
assert snap(state) == saved
plan = {"actions": [{"op": "trash", "src": "old.txt", "group": "temporary", "why": "simulation"}]}
preview = run("preview", docs / "样本05", "--option", "A", "--brief", tool="apply_plan", data=plan)
assert preview["impact"]["trash"]["counts"]["frozen_project"] == 1
assert "历史冻结" in (state / "catalog/index.html").read_text()
new = docs / "样本02" / "run.py"
new.write_text("changed = True")
assert run("preview", "--id", "p02")["errors"]
run("apply", "--id", "p01", "--expect", p["preview"], fail=True)
new = docs / "样本05" / "README.md"
new.write_text("changes")
assert run("preview", "--id", "p05")["errors"]
updated = {"projects": [items[4]]}
pre = run("preview", tool="catalog", data=updated)
run("save", "--expect", pre["preview"], tool="catalog", data=updated)
assert "记录有变" in (state / "catalog/index.html").read_text()
assert run("preview", "--id", "p05")["errors"]
print("PASS 41, stale, single, privacy, locked, existing facts, no-index drift")
