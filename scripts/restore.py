"""Preview or reverse recorded moves and Trash operations, without overwriting anything."""
import argparse
from engine import (EXPECTED_ERRORS, check, cli, emit, exists, fingerprint, git_index, matches, opened,
                    project, safe, select, untracked)
from mac_files import move_exclusive
from verify import destination, inspect
from bundle import prune
from choices import progress
from collections import Counter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root")
    parser.add_argument("run")
    parser.add_argument("--ids", help="IDs to restore, e.g. 2,4-6")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--brief", action="store_true")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    tick = progress(args.progress)
    root = project(args.root)
    with opened(root, args.run, write=args.execute) as (plan, last, record):
        ids = select(args.ids, set(last)) if args.ids else set(last)
        results = []
        tracked = git_index(root)
        bundle = args.run if plan.get("version") == 2 else None
        clean = []
        for row in reversed(plan["actions"]):
            i = row["id"]
            if i not in ids:
                continue
            result = dict(id=i, original=row["src"])
            results.append(result)
            tick(len(results), len(ids), "restore")
            try:
                status = inspect(root, row, last[i], bundle)
                if status in ("restored", "at_source"):
                    if status == "at_source" and args.execute and last[i]["status"] in ("pending","restoring"):
                        record(i, "restored", last[i]["target"])
                        status = "restored"
                        if bundle and row["op"] == "trash":
                            clean.append(row)
                    result.update(status=status)
                    continue
                check(status in ("done", "interrupted_at_target"), status)
                target = destination(root, row, last[i], bundle)
                untracked(tracked, row["src"])
                if row["op"] == "move":
                    untracked(tracked, row["dst"])
                result.update(status="would_restore", current=str(target))
                if args.execute:
                    previous = fingerprint(target.lstat())
                    original = safe(root, row["src"], mkdir=True)
                    check(not exists(original), "Original path occupied")
                    record(i, "restoring", target)
                    check(destination(root, row, last[i], bundle) == target and
                          fingerprint(target.lstat()) == previous, "Changed before restore")
                    move_exclusive(target, original)
                    check(matches(original, row["before"]), "Check original manually")
                    record(i, "restored", target)
                    result.update(status="restored")
                    if bundle and row["op"] == "trash":
                        clean.append(row)
            except EXPECTED_ERRORS as exc:
                result.update(status="skipped", reason=str(exc))
        if clean:
            prune(root, bundle, clean)
        emit(dict(run=args.run, counts=Counter(r["status"] for r in results),
                  results=[r for r in results if r["status"]=="skipped"] if args.brief else results))
        if any(r["status"] == "skipped" for r in results):
            raise SystemExit(1)


if __name__ == "__main__":
    cli(main)
