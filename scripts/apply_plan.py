"""Prepare a fixed manifest from stdin, organize files, or trash a confirmed subset."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from engine import (DATA_DIRS, EXPECTED_ERRORS, check, cli, emit, exists, fingerprint, git_index,
                    identity, key, matches, opened, project, protected_errors, recheck, safe,
                    save, select, snapshot, state, untracked)
from mac_files import move_exclusive
from choices import approval, brief, progress, LABEL
from bundle import send
from impact import analyze
from inventory import folder_kind


def prepare(root, doc, tick=progress(False)):
    check(isinstance(doc, dict) and set(doc) <= {"actions", "protect", "mode"}, "Bad manifest")
    mode = doc.get("mode", "standard")
    check(mode in ("light","standard","deep"), "Unknown organization mode")
    actions, protect = doc.get("actions", []), doc.get("protect", [])
    check(isinstance(actions, list) and isinstance(protect, list) and (actions or protect),
          "Supply actions and/or protected file paths")
    tracked = git_index(root) if actions else set()
    plan = dict(version=2, mode=mode, root=str(root), identity=identity(root), created_ns=time.time_ns(),
                actions=[], protect={})
    used = set()
    ancestors = set()

    def reserve(rel, source=False):
        p = safe(root, rel)
        k = key(rel)
        parents = {key(x) for x in Path(rel).parents}
        check(k not in used and k not in ancestors and not used.intersection(parents),
              "Repeated or overlapping path: " + rel)
        used.add(k)
        ancestors.update(parents)
        if source:
            untracked(tracked, rel)
        return p

    for rel in protect:
        plan["protect"][rel] = snapshot(reserve(rel))
    for i, row in enumerate(actions, 1):
        tick(i, len(actions), "prepare")
        check(isinstance(row, dict), "Expected an action object")
        op, why = row.get("op"), row.get("why")
        check(op in ("move", "trash") and isinstance(why, str) and why.strip(), "Missing op or reason")
        required = {"src", "op", "why", "dst" if op == "move" else "group"}
        if op == "move" and "unit" in row:
            required.add("unit")
        check(set(row) == required, "Expected fields: " + str(sorted(required)))
        src = reserve(row["src"], source=True)
        if op == "move":
            if src.is_dir():
                check(mode != "light" and row.get("unit") == "independent",
                      "Directory moves require a reviewed independent unit in standard/deep mode")
                check(not any(key(p) in DATA_DIRS for p in Path(row["src"]).parts),
                      "Do not relocate caches or environments")
            else:
                check("unit" not in row, "unit is for whole directories only")
            dest = reserve(row["dst"], source=True)
            check(not exists(dest), "Destination exists: " + row["dst"])
            check(not any(key(n) in DATA_DIRS for n in Path(row["dst"]).parts[:-1]),
                  "Do not archive inside cache/dependency folders")
        else:
            group = row["group"]
            check(group in LABEL,
                  "Unknown cleanup group")
            if src.is_dir():
                name = key(src.name)
                check(name in DATA_DIRS, "Select individual files in mixed folders")
            parts = {key(n) for n in Path(row["src"]).parts}
            if any(folder_kind(p) == "environment" for p in parts):
                check(group == "environment", "Separate dependency files")
            elif any(folder_kind(p) == "build_review" for p in parts):
                check(group == "build", "Separate build files")
        before = snapshot(src, src.is_dir(), relocatable=(op == "move"),
                          cleanup=row.get("group"))
        plan["actions"].append(dict(row, id=i, before=before))
    return plan


def describe(plan, run=None):
    return dict(run=run, mode=plan.get("mode","legacy"), root=plan["root"], protected=list(plan["protect"]),
                option=plan.get("option"),
                actions=[{**{k: v for k, v in a.items() if k != "before"},
                          "bytes": a["before"]["bytes"], "files": a["before"]["files"]}
                         for a in plan["actions"]])


def proposal(root, plan, args, describe_plan):
    """Bind one displayed option to a reproducible, read-only preview across turns."""
    plan["option"] = args.option
    frozen = {k:v for k,v in plan.items() if k != "created_ns"}
    token = hashlib.sha256(json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    saving = args.command == "prepare"
    if saving:
        check(args.expect == token, "Option, manifest or files changed since preview. Review the new scope.")
        if args.only is not None:
            ids = select(args.only, {r["id"] for r in plan["actions"]})
            kept = [r for r in plan["actions"] if r["id"] in ids]
            plan["actions"] = [dict(r, preview_id=r["id"], id=i) for i, r in enumerate(kept, 1)]
        plan["preview"] = token
    rows = plan["actions"]
    moves = [r for r in rows if r["op"] == "move"]
    trash = [r for r in rows if r["op"] == "trash"]
    risks = {}
    if moves:
        risks["move"] = analyze(root, moves)
    if trash:
        risks["trash"] = analyze(root, trash, cleanup=True)
    if saving:
        check(not risks.get("trash", {}).get("affected"), "Retained Markdown links to selection. Review scope.")
        check(plan["mode"] == "deep" or not risks.get("move", {}).get("affected"),
              "References require review. Choose an independent scope.")
    result = describe_plan(plan, save(root, plan) if saving else None)
    result.update(preview=token, impact=risks)
    emit(result)


def apply(root, run, op, approved, answer, tick, short, reviewed):
    with opened(root, run, write=True) as (plan, last, record):
        allowed = {a["id"] for a in plan["actions"] if a["op"] == op}
        requested = approval(plan, answer, approved) if op == "trash" else allowed
        if op == "trash":
            check(not any(event["status"] in ("pending", "restoring") for event in last.values()),
                  "Resolve interrupted operations before cleanup")
            if "option" in plan:
                for row in plan["actions"]:
                    if row["op"] == "move":
                        check(last.get(row["id"], {}).get("status") == "done"
                              and not exists(safe(root, row["src"]))
                              and matches(safe(root, row["dst"]), row["before"]),
                              "Complete and verify the selected archives before cleanup")
        problems = protected_errors(root, plan)
        check(not problems, "Protected files changed: " + str(problems))
        tracked = git_index(root)
        rows = [row for row in plan["actions"] if row["id"] in requested]
        if op == "trash":
            results = send(root, run, plan, rows, tracked, last, record, tick, answer)
            rows = []
        else:
            results = []
            pending = [r for r in rows if r["id"] not in last]
            risks = analyze(root, pending)
            if plan.get("mode") == "deep":
                check(reviewed, "Deep relocation requires --reviewed after dependency review")
            else:
                check(not risks["affected"], "Review affected IDs with impact.py: " + str(risks["affected"][:25]))
        for idx, row in enumerate(rows, 1):
            tick(idx, len(rows), "move")
            i = row["id"]
            result = dict(id=i, src=row["src"])
            results.append(result)
            if i in last:
                result.update(status="skipped", reason="Already recorded: " + last[i]["status"])
                continue
            try:
                untracked(tracked, row["src"])
                src = safe(root, row["src"])
                untracked(tracked, row["dst"])
                target = safe(root, row["dst"])
                check(not exists(target), "Destination conflict")
                previous = fingerprint(src.lstat())
                check(matches(src, row["before"]), "Source changed since preview")
                record(i, "pending", target)
                target = safe(root, row["dst"], mkdir=True)
                move_exclusive(recheck(root, row["src"], previous), target)
                check(not exists(src) and matches(target, row["before"]), "Verify manually")
                record(i, "done", target)
                result.update(status="done", target=str(target), bytes=row["before"]["bytes"])
            except EXPECTED_ERRORS as exc:
                result.update(status="pending" if i in last else "skipped", reason=str(exc))
                if i in last:
                    break
        failed = [r for r in results if r["status"] != "done"]
        emit(dict(run=run, results=failed if short else results,
                  done=len(results)-len(failed), failed=len(failed),
                  bytes=sum(r.get("bytes",0) for r in results), receipt=str(state(root) / run)))
        if any(r["status"] != "done" for r in results):
            raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "prepare", "show", "move", "trash"):
        sub = commands.add_parser(name)
        sub.add_argument("root")
        sub.add_argument("--brief", action="store_true")
        sub.add_argument("--progress", action="store_true")
        if name in ("preview", "prepare"):
            sub.add_argument("--option", choices=["A", "B", "C"], required=True,
                             help="Project option displayed in chat, not a legacy cleanup preset")
        else:
            sub.add_argument("run")
        if name == "prepare":
            sub.add_argument("--expect", required=True, help="Digest from the displayed read-only preview")
            sub.add_argument("--only", help="Narrow to explicitly selected original IDs and recheck")
        if name == "move":
            sub.add_argument("--reviewed", action="store_true", help="Deep mode only, after checking references")
        if name == "trash":
            sub.add_argument("--answer", choices=["A","B","C","CUSTOM"], required=True)
            sub.add_argument("--confirmed", required=True, help="Explicitly approved IDs, e.g. 2,5-8")
    args = parser.parse_args()
    root = project(args.root)
    describe_plan = brief if args.brief else describe
    tick = progress(args.progress)
    if args.command in ("preview", "prepare"):
        plan = prepare(root, json.load(sys.stdin), tick)
        proposal(root, plan, args, describe_plan)
    elif args.command == "show":
        with opened(root, args.run) as (plan, _, __):
            emit(describe_plan(plan, args.run))
    else:
        apply(root, args.run, args.command, getattr(args, "confirmed", None),
              getattr(args, "answer", None), tick, args.brief, getattr(args, "reviewed", False))


if __name__ == "__main__":
    cli(main)
