from pathlib import Path

if (
    __name__ != "__main__"
    or not (Path(__file__).resolve().parent / "project-wrap-up" / "scripts").is_dir()
):
    raise RuntimeError("Use tests/run.py for isolated CLI tests")
import os, sys, subprocess, json, tempfile, zipfile

here = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(dir=here, prefix="catalog-scale-") as d:
    wd = Path(d)
    s = here / "project-wrap-up/scripts"
    env = {
        **os.environ,
        "HOME": d,
        "PWU_STATE_DIR": str(wd / "state"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def run(tool, *args, input=None):
        r = subprocess.run(
            [sys.executable, "-B", s / (tool + ".py"), *args],
            env=env,
            cwd=wd,
            text=True,
            capture_output=True,
            input=json.dumps(input),
        )
        assert r.returncode == 0, (tool, args, r.stderr[:120], r.stdout[:160])
        return json.loads(r.stdout)

    doc = wd / "group.md"
    rows = []
    targets = []
    batch = []
    for n in range(1, 42):
        roots = []
        for j in range((2 if n % 6 == 0 or n == 7 else 1) if n > 6 else 0):
            folder = wd / f"工程{n}-{j}"
            folder.mkdir()
            roots.append(str(folder))
            batch.append(dict(id=f"p{n}", root=str(folder)))
            (folder / "README.md").write_text("[最终交付 ZIP](final.zip)")
            with zipfile.ZipFile(folder / "final.zip", "w") as z:
                z.writestr("result.txt", "ok")
        artifact = wd / f"成果{n}.md"
        artifact.write_text("test")
        targets.append(f"[成果]({artifact.name})")
        rows.append(
            dict(
                id=f"p{n}",
                title=f"项目 {n}",
                group=f"组{n%4}",
                kind="作业",
                status="留存",
                result="演示稿",
                next="复核",
                guide=str(doc),
                links=[dict(label="打开", path=str(artifact))],
                roots=roots,
            )
        )
    doc.write_text("\n".join(targets))
    r = run("catalog", "triage", input=dict(items=batch))
    assert r["roots"] == 41 and r["projects"] == 35
    assert not (wd / "state").exists()
    p = run("catalog", "preview", input=dict(projects=rows))
    assert p["projects"] == 41 and p["audit"]["counts"] == {"checked": 41}
    run("catalog", "save", "--expect", p["preview"], input=dict(projects=rows))
    x = run("catalog", "scan")
    x = run("catalog", "scan", "--expect", x["preview"])
    assert x["recorded"] == 41
    (Path(batch[0]["root"]) / "a.txt").write_text("changed")
    (wd / "成果2.md").write_text("仅登记成果")
    x = run("catalog", "scan")
    assert x["totals"]["status"]["unchanged"] == 40 and x["totals"]["status"]["changed"] == 1
    assert [r["id"] for r in x["items"] if r["targets"]] == ["p2"]
    r = Path(batch[-1]["root"])
    (r / ".env").write_text("simulation")
    a = run("diagnose", r)
    b = run(
        "diagnose", r, "--audience", "public", "--scope", "delivery", "--deliverable", "final.zip"
    )
    assert (
        a["health"]["privacy"]["counts"]["credential"] == 1
        and b["history"]["audience"] == "public"
        and b["history"]["scope"] == "delivery"
    )
    assert b["health"]["privacy"]["advice"]["audience"] == "public"
    print(
        "PASS 41 sample projects, 6 exact-file only, 35 with 41 roots, detect one directory plus one artifact, archive + privacy scope"
    )
