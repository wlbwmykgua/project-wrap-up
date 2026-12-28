"""Check a fixed plan against disk, including interrupted operations. Never writes."""
import argparse
from pathlib import Path
from collections import Counter
from bundle import bundled_target
from choices import progress
from engine import (EXPECTED_ERRORS, check, cli, emit, exists, matches, opened, project,
                    protected_errors, safe, state)


def destination(root, row, event, bundle=None):
    if row["op"] == "move":
        return safe(root, row["dst"])
    if bundle:
        return bundled_target(root, bundle, row)
    p = Path(event["target"])
    check(p.is_absolute() and p.parent.resolve() == p.parent and
          (p.parent == Path.home() / ".Trash" or
           (p.parent.parent.name == ".Trashes" and p.parent.name.isdigit())),
          "Verify Trash path manually")
    return p


def inspect(root, row, event, bundle=None):
    src = safe(root, row["src"])
    before = row["before"]
    if not event:
        if not matches(src, before):
            return "source_changed"
        if row["op"] == "move" and exists(safe(root, row["dst"])):
            return "conflict"
        return "planned"
    target = destination(root, row, event, bundle)
    if exists(src):
        if not matches(src, before) or exists(target):
            return "conflict"
        return "restored" if event["status"] == "restored" else "at_source"
    if matches(target, before):
        return "done" if event["status"] == "done" else "interrupted_at_target"
    return "missing_or_changed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root")
    parser.add_argument("run")
    parser.add_argument("--brief", action="store_true")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    tick = progress(args.progress)
    root = project(args.root)
    with opened(root, args.run) as (plan, last, _):
        errors = protected_errors(root, plan)
        results = []
        bundle = args.run if plan.get("version") == 2 else None
        for row in plan["actions"]:
            tick(row["id"], len(plan["actions"]), "verify")
            i = row["id"]
            r = dict(id=i, op=row["op"], src=row["src"])
            try:
                r["status"] = inspect(root, row, last.get(i), bundle)
            except EXPECTED_ERRORS as exc:
                r.update(status="error", reason=str(exc))
            results.append(r)
        emit(dict(run=args.run, protected_count=len(plan["protect"]),
                  protected_errors=errors, counts=Counter(r["op"]+"_"+r["status"] for r in results),
                  results=([r for r in results if r["status"] not in {"done","restored","planned"}]
                           if args.brief else results), receipt=str(state(root) / args.run)))
        if errors or any(r["status"] not in {"done", "restored", "planned"} for r in results):
            raise SystemExit(1)


if __name__ == "__main__":
    cli(main)
