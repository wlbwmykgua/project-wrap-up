"""One recoverable same-volume macOS Trash folder per confirmed selection."""
import datetime
import json
import os
from pathlib import Path
import re
import tempfile

from engine import (EXPECTED_ERRORS, check, exists, fingerprint, identity, matches,
                    private, protected_errors, recheck, safe, state, untracked)
from mac_files import move_exclusive, trash
from impact import analyze


def name(root, run):
    # A run-specific name also locates the package after a crash during trashItemAtURL.
    label = re.sub(r"[^\w.-]", "_", root.name)[:32].lstrip(".") or "项目"
    return label + "_清理_" + run


def trash_dir():
    d = Path.home() / ".Trash"
    check(d.resolve(strict=True) == d and d.is_dir(), "Cannot access local macOS Trash")
    return d


def metadata(folder, filename, info):
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".receipt-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(info, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        move_exclusive(temp, folder / filename)
    finally:
        Path(temp).unlink(missing_ok=True)


def read_meta(folder, filename):
    p = folder / filename
    check(not p.is_symlink() and p.is_file(), "Missing or unsafe bundle receipt")
    return json.loads(p.read_text(encoding="utf-8"))


def part(row):
    return row["group"] + "/" + row["src"]


def locate(root, run):
    """Only accept the recorded package inode at the two expected locations."""
    folder = state(root) / run
    private(folder)
    info = read_meta(folder, "bundle.json")
    stage = folder / info["name"]
    check(info["name"] == name(root, run), "Unexpected bundle name")
    if exists(stage) and identity(stage) == info["identity"]:
        private(stage)
        return stage
    parent = trash_dir()
    path = parent / stage.name
    if exists(folder / "delivered.json"):
        path = Path(read_meta(folder, "delivered.json")["path"])
    check(path.parent == parent and not path.is_symlink(), "Unexpected Trash path")
    if exists(path):
        check(identity(path) == info["identity"], "Trash package replaced")
        private(path)
    return path


def bundled_target(root, run, row):
    parent = locate(root, run)
    # A full successful restore can remove the now-empty package.
    if not exists(parent):
        return parent / part(row)
    return safe(parent, part(row))


def prune(root, run, rows):
    """Remove empty scaffolding only. Never recurse into an unrecorded child."""
    parent = locate(root, run)
    if not exists(parent):
        return
    for row in rows:
        try:
            child = safe(parent, part(row)).parent
            while child != parent:
                if exists(child):
                    child.rmdir()
                child = child.parent
        except EXPECTED_ERRORS:
            continue
    try:
        parent.rmdir()
    except OSError:
        pass


def plan_batch(root, rows, tracked, last, progress):
    pending, reports = [], []
    for j, row in enumerate(rows, 1):
        progress(j, len(rows), "preflight")
        result = dict(id=row["id"], src=row["src"])
        reports.append(result)
        try:
            check(row["id"] not in last, "Already recorded")
            untracked(tracked, row["src"])
            src = safe(root, row["src"])
            check(matches(src, row["before"]), "Source changed since preview")
            pending.append((row, result))
        except EXPECTED_ERRORS as exc:
            result.update(status="skipped", reason=str(exc))
    return pending, reports


def check_unused(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise ValueError("Trash path occupied")


def check_references(root, selected):
    risks = analyze(root, [r for r, _ in selected], cleanup=True)
    check(not risks["affected"], "Retained Markdown links to cleanup IDs: " + str(risks["affected"][:25]))


def send(root, run, plan, rows, tracked, last, record, progress, answer):
    folder = state(root) / run
    check(not exists(folder / "bundle.json"), "Selection already processed. Inspect receipt.")
    valid, results = plan_batch(root, rows, tracked, last, progress)
    if "option" in plan and len(valid) != len(rows):
        # A changed set no longer matches the one the user picked.
        for _, result in valid:
            result.update(status="skipped", reason="Selection changed. Review the batch again.")
        return results
    if not valid:
        return results
    check_references(root, valid)
    parent = trash_dir()
    check(root.stat().st_dev == folder.stat().st_dev == parent.stat().st_dev,
          "Bundled cleanup requires the same volume as the private receipt and home Trash")
    stage = folder / name(root, run)
    expected = parent / stage.name
    check_unused(expected)
    stage.mkdir(mode=0o700)
    ident = identity(stage)
    metadata(folder, "bundle.json", dict(name=stage.name, identity=ident, answer=answer,
             requested=[r["id"] for r in rows], date=datetime.date.today().isoformat()))
    moved = []
    try:
        for j, (row, result) in enumerate(valid, 1):
            progress(j, len(valid), "stage")
            src = safe(root, row["src"])
            before = fingerprint(src.lstat())
            check(matches(src, row["before"]), "Source changed during cleanup")
            dst = safe(stage, part(row), mkdir=True)
            record(row["id"], "pending", expected / part(row))
            check(identity(stage) == ident, "Staging directory changed")
            move_exclusive(recheck(root, row["src"], before), dst)
            moved.append((row, result))
        # The first staged files may have been edited while processing a long batch.
        check(identity(stage) == ident, "Package location changed")
        for j, (row, _) in enumerate(moved, 1):
            progress(j, len(moved), "check_bundle")
            check(matches(safe(stage, part(row)), row["before"]), "Staged content changed")
        check_references(root, moved)
        check(not protected_errors(root, plan), "Protected content changed during staging")
        check_unused(expected)
        actual = trash(stage)
        check(actual.parent == parent and identity(actual) == ident, "Inspect Trash manually")
        metadata(folder, "delivered.json", {"path": str(actual)})
        for row, result in moved:
            target = safe(actual, part(row))
            check(identity(target) == row["before"]["identity"], "Verify Trash manually")
            record(row["id"], "done", target)
            result.update(status="done", bytes=row["before"]["bytes"], target=str(target))
    except (Exception, KeyboardInterrupt) as error:
        # Roll back only if the bundle is still in staging. Once in Trash, keep the
        # recorded paths available to verify/restore, including after an interruption.
        staged = exists(stage) and identity(stage) == ident
        for row, result in reversed(moved):
            if not staged or result.get("status") == "done":
                continue
            try:
                dst = safe(stage, part(row))
                src = safe(root, row["src"])
                check(not exists(src) and matches(dst, row["before"]), "Inspect staged files")
                move_exclusive(dst, src)
                record(row["id"], "restored", dst)
                result.update(status="rolled_back")
            except EXPECTED_ERRORS as exc:
                result.update(status="pending", reason=str(exc), staging=str(stage))
        for row, result in valid:
            if "status" not in result:
                result.update(status="pending" if row["id"] in last else "skipped")
            if result["status"] != "done":
                result.setdefault("reason", str(error) or "Interrupted")
        if staged:
            prune(root, run, [x for x, _ in valid])
    return results
