"""Group approved project plans without merging their file or recovery boundaries."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys

import apply_plan
import bundle
import restore
import verify
from choices import brief, progress, ranges
from engine import (EXPECTED_ERRORS, identity, check, cli, emit, exists, key, opened, private, project,
                    protected_errors, state)


def digest(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def capture(func, *args, argv=None):
    """Use existing single-run CLI checks and JSON results in this single-threaded CLI."""
    previous = sys.argv
    output = io.StringIO()
    try:
        if argv is not None:
            sys.argv = [func.__module__, *argv]
        with redirect_stdout(output):
            func(*args)
    except SystemExit as exc:
        if exc.code != 1:
            raise
    finally:
        sys.argv = previous
    return json.loads(output.getvalue())


def items_of(doc, history=False):
    fields = {"items"} if history else {"items", "option"}
    check(isinstance(doc, dict) and set(doc) == fields, "Expected " + str(sorted(fields)))
    rows = doc["items"]
    check(isinstance(rows, list) and (rows or history), "Supply project items")
    seen = set()
    for row in rows:
        check(isinstance(row, dict) and set(row) == {"id", "root", "run" if history else "plan"},
              "Expected id, root and " + ("run" if history else "plan"))
        check(isinstance(row["id"], str) and re.fullmatch(r"[\w.-]{1,80}", row["id"]),
              "Use short project IDs")
        check(isinstance(row["root"], str) and Path(row["root"]).is_absolute(), "Absolute root required")
        if history:
            run = row["run"]
            check(isinstance(run, str) and re.fullmatch("[0-9a-f]{20}", run) and run not in seen,
                  "Invalid or repeated run")
            seen.add(run)
    return rows


def totals(rows):
    result = dict(projects=len({r["id"] for r in rows}), roots=len({r["root"] for r in rows}),
                  runs=len(rows))
    for attr in ("groups", "stats"):
        groups = {}
        for row in rows:
            for group, values in row.get(attr, {}).items():
                groups.setdefault(group, Counter()).update({k: values[k] for k in ("actions","files","bytes")})
        if groups:
            result[attr] = groups
    counts = Counter()
    for row in rows:
        counts.update(row.get("counts", {}))
    if counts:
        result["counts"] = counts
    return result


def receipt_path(batch):
    check(re.fullmatch("[0-9a-f]{20}", batch), "Invalid batch ID")
    default = Path.home() / "Library/Application Support/project-wrap-up"
    folder = Path(os.environ.get("PWU_STATE_DIR", default)).expanduser()
    check(folder.is_absolute() and not folder.is_symlink(), "Invalid receipt directory")
    return folder.resolve() / ("batch-" + batch + ".json")


def read_batch(batch):
    path = receipt_path(batch)
    private(path.parent)
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
          and not st.st_mode & 0o077, "Expected a private batch receipt")
    doc = bundle.read_meta(path.parent, path.name)
    check(isinstance(doc, dict), "Invalid batch receipt")
    checksum = doc.pop("checksum", None)
    check(checksum == digest(doc) and doc["preview"][:20] == batch, "Batch receipt changed")
    original = [dict(r, run=None) for r in doc["items"]]
    check(doc["preview"] == digest(dict(input=doc["input"], items=original))
          and all(r["option"] == doc["option"] for r in original), "Invalid batch scope")
    return doc


def cross_check(plans):
    """Check Markdown references between independent roots. Never follow link targets."""
    from catalog import LINK
    from urllib.parse import urlsplit, unquote
    from health import allowed, readable, MB, SKIP
    from inventory import Scan
    blocked={}
    if len(plans)<2:
        return blocked
    sources = {key(root/a["src"]): (root,a["id"]) for root,plan in plans for a in plan["actions"]}
    for root, plan in plans:
        check(identity(root)==plan["identity"], "Project identity changed")
        budget = 48*MB
        for rel,fp in Scan(root,False).walk(skip_environment=True):
            if (Path(rel).suffix.lower() not in {".md",".markdown"} or not allowed(rel)
                    or fp[2]>min(budget,MB) or fp[-1]>1):
                continue
            budget -= fp[2]
            try:
                with readable(root, rel, MB) as f:
                    body=f.read(MB+1).decode("utf-8-sig")
            except SKIP:
                continue
            for m in LINK.finditer(body):
                try:
                    u=urlsplit(m[1].strip("<>"))
                    name=unquote(u.path,errors="strict")
                except ValueError:
                    continue
                if not name or u.scheme or u.netloc or os.path.isabs(name):
                    continue
                dest=Path(os.path.abspath((root/rel).parent/name))
                for path in (dest,*dest.parents):
                    hit=sources.get(key(path))
                    if hit and hit[0]!=root:
                        blocked[str(hit[0])]="Cross-project link to action "+str(hit[1])
    return blocked


def prepare(args):
    doc = json.load(sys.stdin)
    rows = items_of(doc)
    option = doc["option"]
    check(option in ("A", "B", "C"), "Unknown batch option")
    saving = args.command == "prepare"
    if saving:
        check(args.answer == option and re.fullmatch("[0-9a-f]{64}", args.expect),
              "Use the approved option and original preview digest")
        old = args.expect[:20]
        if exists(receipt_path(old)):
            prior = read_batch(old)
            check(prior["preview"] == args.expect and prior["input"] == digest(doc)
                  and prior["option"] == option, "Batch scope changed")
            return dict(batch=old, reused=True, **prior)
    plans, summaries, roots = [], [], set()
    for item in rows:
        root = project(item["root"])
        canonical = Path(key(root))
        check(all(p != canonical and p not in canonical.parents and canonical not in p.parents
                  for p in roots), "Repeated or overlapping project roots")
        roots.add(canonical)
        state(root)  # Validate placement without creating a receipt directory.
        plan = apply_plan.prepare(root, item["plan"], progress(args.progress))
        view = capture(apply_plan.proposal, root, plan, argparse.Namespace(command="preview", option=option), brief)
        view["id"] = item["id"]
        plans.append((root, plan))
        summaries.append(view)
    check(not cross_check(plans), "Cross-project reference. Keep referenced items in place.")
    token = digest(dict(input=digest(doc), items=summaries))
    batch = token[:20]
    result = dict(preview=token, option=option, items=summaries, totals=totals(summaries))
    if not saving:
        return dict(batch=batch, **result)
    check(args.expect == token, "Batch, impact or files changed. Review the affected scope.")
    for row in summaries:
        risks = row["impact"]
        check(not risks.get("trash", {}).get("affected"), "Retained links in " + row["id"])
        check(row["mode"] == "deep" or not risks.get("move", {}).get("affected"),
              "Review dependencies in " + row["id"])
    for (root, plan), row in zip(plans, summaries):
        opts = argparse.Namespace(command="prepare", option=option, expect=row["preview"], only=None)
        child = capture(apply_plan.proposal, root, plan, opts, brief)
        check(child["impact"] == row["impact"], "Impact changed during preparation")
        row["run"] = child["run"]
    # Publish once, only after every independent receipt exists. No file action before this.
    path = receipt_path(batch)
    result.update(input=digest(doc))
    bundle.metadata(path.parent, path.name, dict(checksum=digest(result), **result))
    return dict(batch=batch, reused=False, **result)


def row_info(row):
    return {k: row[k] for k in ("id", "root", "run")}


def inspect_item(row):
    """Reconcile actual locations, including events interrupted before or after a rename."""
    root = project(row["root"])
    run = row["run"]
    details, stats = [], {}
    with opened(root, run) as (plan, last, _):
        if "preview" in row:
            frozen = {k:v for k,v in plan.items() if k not in ("created_ns", "preview")}
            check(plan.get("preview") == row["preview"] and plan.get("option") == row["option"]
                  and digest(frozen) == row["preview"]
                  and brief(plan, run)["trash_ids"] == row["trash_ids"], "Run does not match batch")
        problems = protected_errors(root, plan)
        package = run if plan.get("version") == 2 else None
        for action in plan["actions"]:
            i, op = action["id"], action["op"]
            record = dict(id=i, op=op)
            try:
                record["status"] = verify.inspect(root, action, last.get(i), package)
            except EXPECTED_ERRORS as exc:
                record.update(status="error", reason=str(exc))
            if i in last:
                record["event"] = last[i]["status"]
            details.append(record)
            before = action["before"]
            stats.setdefault(op+"_"+record["status"], Counter()).update(
                actions=1, files=before["files"], bytes=before["bytes"])
        bad = [d for d in details if d["status"] not in ("planned", "done", "restored")]
        ids = {k:ranges(d["id"] for d in details if d["op"]+"_"+d["status"] == k) for k in stats}
        result = dict(**row_info(row), counts={k:v["actions"] for k,v in stats.items()}, stats=stats, ids=ids,
                      protected_errors=problems, results=bad, ok=not (problems or bad))
        if package and exists(state(root) / run / "bundle.json") and "trash_planned" in stats:
            result.update(ok=False, warning="Interrupted package. Inspect before any further cleanup.")
        return result, details


def operate(row, args):
    report, details = inspect_item(row)
    if args.command == "status":
        return report
    if row["root"] in args.blocked:
        return dict(report,ok=False,error=args.blocked[row["root"]])
    op = args.command
    targets = [d for d in details if d["op"] == op]
    if not report["ok"] or not targets:
        return report
    pending = [d for d in targets if d["status"] == "planned"]
    if not pending:
        return dict(report, skipped="Already recorded")
    check(not any(d["status"] == "restored" for d in details), "Restored items require a fresh review")
    if op == "trash":
        check(len(pending) == len(targets), "Partial cleanup requires manual inspection")
        check(all(d["status"] == "done" for d in details if d["op"] == "move"),
              "Verify the selected moves first")
    # apply skips already recorded moves. Verify final state even when it returned skipped rows.
    result = capture(apply_plan.apply, project(row["root"]), row["run"], op, row["trash_ids"],
                     args.answer, progress(args.progress), True, getattr(args, "reviewed", False))
    report, after = inspect_item(row)
    report["applied"] = result["done"]
    if any(d["op"] == op and d["status"] != "done" for d in after):
        report.update(ok=False, failed=result["results"])
    # bundle.send reports Ctrl-C as a rollback result after cleaning up the current stage.
    if any(r.get("reason") == "Interrupted" for r in result["results"]):
        report.update(ok=False, interrupted=True)
    return report


def recover(row, args, ids=None):
    # Restrict restore.py to the exact events shown, even if another action finishes later.
    committing = ids is not None
    if not committing:
        _, details = inspect_item(row)
        ids = ranges(d["id"] for d in details if "event" in d and
                     (args.all_actions or d["op"] == "trash") and d["status"] != "restored")
    if not ids:
        return dict(**row_info(row), ids="", counts={}, results=[], ok=True)
    argv = [row["root"], row["run"], "--ids", ids]
    if args.progress:
        argv.append("--progress")
    if committing:
        argv.append("--execute")
    view = capture(restore.main, argv=argv)
    blocked = [d for d in view["results"] if d["status"] == "skipped"]
    return dict(**row_info(row), ids=ids, counts=view["counts"], results=blocked,
                scope=digest(view["results"]), ok=not blocked)


def process(args):
    if args.batch == "-":
        check(args.command in ("status", "restore"), "Existing run lists are only for status or recovery")
        rows = items_of(json.load(sys.stdin), history=True)
    else:
        doc = read_batch(args.batch)
        if args.command in ("move", "trash"):
            check(args.answer == doc["option"], "Use the selected option")
            plans=[]
            args.blocked={}
            for item in doc["items"]:
                try:
                    root=project(item["root"])
                    with opened(root,item["run"]) as (plan,last,_):
                        plans.append((root,dict(plan,actions=[a for a in plan["actions"]
                                      if a["id"] not in last and a["op"]==args.command
                                      and (not args.id or item["id"] in args.id)])))
                except EXPECTED_ERRORS as exc:
                    args.blocked[item["root"]]=str(exc)
            args.blocked.update(cross_check(plans))
        rows = doc["items"]
    if args.id:
        check(set(args.id) <= {r["id"] for r in rows}, "Unknown project ID")
        rows = [r for r in rows if r["id"] in args.id]

    def collect(func):
        results = []
        stopped = False
        for item in rows:
            if stopped:
                results.append(dict(**row_info(item), ok=False, error="Not attempted after interruption"))
                continue
            try:
                results.append(func(item))
                stopped = results[-1].get("interrupted", False)
            except EXPECTED_ERRORS as exc:
                results.append(dict(**row_info(item), ok=False, error=str(exc)))
        return dict(batch=args.batch, items=results, totals=totals(results),
                    ok=all(r["ok"] for r in results))

    if args.command != "restore":
        return collect(lambda row: operate(row, args))
    rows = list(reversed(rows))
    preview = collect(lambda row: recover(row, args))
    token = digest(dict(selection=preview, all_actions=args.all_actions))
    if not args.execute:
        return dict(preview=token, **preview)
    check(rows and preview["ok"] and args.expect == token, "Check conflicts and preview recovery again")
    chosen = {r["run"]:r["ids"] for r in preview["items"]}
    return collect(lambda row: recover(row, args, chosen[row["run"]]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "prepare", "status", "move", "trash", "restore"):
        sub = commands.add_parser(name)
        sub.add_argument("--progress", action="store_true")
        if name not in ("preview", "prepare"):
            sub.add_argument("batch", help="Batch ID, or - for existing receipts on stdin (status/restore)")
            sub.add_argument("--id", action="append", help="Project ID, repeat to include more")
        if name in ("prepare", "move", "trash"):
            sub.add_argument("--answer", choices=["A","B","C"], required=True)
        if name in ("prepare", "restore"):
            sub.add_argument("--expect", required=name == "prepare")
        if name == "move":
            sub.add_argument("--reviewed", action="store_true")
        if name == "restore":
            sub.add_argument("--all-actions", action="store_true", help="Also reverse archive moves")
            sub.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    result = prepare(args) if args.command in ("prepare", "preview") else process(args)
    emit(result)
    if not result.get("ok", True):
        raise SystemExit(1)


if __name__ == "__main__":
    cli(main)
