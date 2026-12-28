"""Compare diagnostic metadata. Only record() can write a baseline, never a cleanup plan."""
import argparse
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from engine import check, exists, identity, private as private_dir, project, state
from health import arguments, collect, diagnostic_cli
from inventory import Scan, git_status
from privacy import LABELS as PRIVACY, classify, private
from priorities import LABELS as LEVELS

SCHEMA = 1
MAX_FILES, MAX_WARNINGS, MAX_BYTES = 100_000, 4096, 16 * 1024**2
DECISIONS = ("verified", "retained", "pending")
STATES = (*DECISIONS, "new", "recheck", "resolved")
AREAS = {"links", "archive_links", "archive", "privacy", "version", "entry",
         "deliverable", "delivery", "scope", "reproduction", "submission", "recovery"}


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def digest(*parts):
    return hashlib.sha256(encode(parts)).hexdigest()[:32]


def defaults(root):
    parser = argparse.ArgumentParser()
    arguments(parser)
    return parser.parse_args(["--", str(root)])


def validate(data):
    """Restrict cached fields even when a manually edited file has a valid checksum."""
    def number(n):
        return type(n) is int and n >= 0

    def code(s):
        return isinstance(s, str) and re.fullmatch("[a-f0-9]{32}", s)

    for field in ("tree", "context", "git", "rules"):
        check(code(data[field]), "Invalid digest")
    check(len(data["files"]) <= MAX_FILES and number(data["total"]), "Invalid inventory")
    check(all(code(k) and code(v) for k, v in data["files"].items()), "Invalid fingerprint")
    check(len(data["issues"]) <= MAX_WARNINGS and type(data["limited"]) is bool
          and type(data["cacheable"]) is bool, "Invalid checks")
    counts = dict.fromkeys(LEVELS, 0)
    for key, item in data["issues"].items():
        evidence, level, area, category, decision = item
        check(code(key) and code(evidence) and level in LEVELS and area in AREAS and
              (category is None or category in PRIVACY) and decision in DECISIONS, "Invalid issue")
        counts[level] += 1
    for field, keys in (("warning_counts", LEVELS), ("privacy_counts", PRIVACY),
                        ("archive_privacy_counts", PRIVACY), ("unverified", AREAS)):
        values = data["summary"][field]
        check(set(values) <= set(keys) and all(number(n) for n in values.values()), "Invalid totals")
    check(counts == data["summary"]["warning_counts"], "Incomplete issue list")


def load(root):
    path = state(root) / "history" / (digest(str(root)) + ".json")
    for directory in (path.parent.parent, path.parent):
        if not exists(directory):
            return path, None
        private_dir(directory)
    if not exists(path):
        return path, None
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
          and st.st_size <= MAX_BYTES and not st.st_mode & 0o077, "Unsafe baseline")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        check(os.path.samestat(st, os.fstat(fd)), "Changed baseline")
        envelope = json.loads(f.read(MAX_BYTES + 1))
    data = envelope["data"]
    check(envelope["schema"] == SCHEMA and envelope["checksum"] == digest(data)
          and data["project"] == digest(str(root)), "Incompatible baseline")
    validate(data)
    return path, data


def save(root, path, old, data):
    validate(data)
    blob = encode(dict(schema=SCHEMA, data=data, checksum=digest(data)))
    check(len(blob) <= MAX_BYTES, "Baseline too large")
    for directory in (path.parent.parent, path.parent):
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        private_dir(directory)
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        check(load(root) == (path, old), "Stale baseline")
        temp = "." + secrets.token_hex(16)
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(temp, dir_fd=directory)
            raise
    finally:
        os.close(directory)


class SnapshotScan(Scan):
    """Digest all inventory metadata. No file reads beyond the ordinary checks."""
    def __init__(self, root, progress=False):
        super().__init__(root, False, progress)
        self.files = {}
        self.salt = digest(str(root))
        self.tree = hashlib.sha256()
        self.groups = {category: hashlib.sha256() for category in PRIVACY}
        self.revision = None
        self.on_directory = lambda path, fp: self.tree.update(encode((path, fp)))
        self.on_revision = self.set_revision

    def set_revision(self, value):
        self.revision = digest(value.hex())

    def walk(self):
        for rel, fp in super().walk():
            tag, value = digest(self.salt, rel), digest(fp)
            pair = (tag + value).encode()
            self.tree.update(pair)
            if len(self.files) < MAX_FILES:
                self.files[tag] = value
            if not self.environment and private(rel):
                self.groups[classify(rel)[0]].update(pair)
            yield rel, fp

    def metadata(self, args, git):
        rules = hashlib.sha256()
        for name in ("history", "health", "inventory", "engine", "privacy",
                     "priorities", "delivery", "audience"):
            rules.update(Path(__file__).with_name(name + ".py").read_bytes())
        return dict(project=self.salt, files=self.files, total=self.visited,
                    tree=digest(self.tree.hexdigest(), self.skipped, len(self.errors), len(self.hardlinks)),
                    context=digest(identity(self.root), args.audience or "local", args.scope,
                                   args.deliverable, args.entry, args.compare),
                    git=digest(git["status"], git.get("branch"), self.revision),
                    rules=rules.hexdigest()[:32])

    def evidence(self, rel):
        return self.files.get(digest(self.salt, rel), self.tree.hexdigest())


def inspect(scan, args, meta, matched):
    issues, repeats = {}, Counter()

    def observe(rel, row, marker):
        if len(issues) >= MAX_WARNINGS:
            return
        area, category = row["area"], row.get("category")
        # A version mismatch disappears only when the same archive/workfile pair
        # matches. Ambiguous filenames can otherwise silently end automatic pairing.
        reason = None if area == "version" else row["reason"]
        base = digest(scan.salt, area, reason, rel, marker, category)
        repeats[base] += 1
        key = digest(base, repeats[base])
        if row["status"] == "pass":
            matched.add(key)
            return
        source = scan.groups[category].hexdigest() if category else scan.evidence(rel)
        related = scan.evidence(marker[1]) if area == "version" and marker else None
        # Evidence for packaged copies and upstream media can span multiple files.
        if area == "links" and row["basis"] in {"verified_package_copy", "verified_rerun_copy",
                                                "frozen_upstream_media", "package_target_unconfirmed"}:
            related = meta["tree"]
        evidence = digest(source, related, row, meta["context"], meta["git"], meta["rules"])
        issues[key] = [evidence, row["priority"], area, category, "pending"]
        row["warning_id"] = key

    health = collect(scan.root, args, observe=observe)
    unverified = {k: c["unverified"] for k, c in health["counts"].items() if c.get("unverified")}
    # Ordinary exclusions (.git and dependencies) stay visible as unverified. A fixed
    # sampling budget permits reuse of the same limited totals, never a clean bill.
    limited, cacheable = False, True
    for row in health["checks"]:
        if row["status"] != "unverified":
            continue
        reason = row["reason"]
        if reason == "excluded_or_unreadable":
            if not (row.get("errors") or row.get("excluded") or
                    set(row.get("skipped", {})) - {"git", "environment"}):
                continue
        if row["area"] == "scope" or reason in {
                "markdown_skipped", "unsupported_restricted_or_limit", "unsupported_or_restricted_target",
                "restricted_or_unsupported", "outside_eligible_inventory", "workfile_not_read"}:
            limited = True
            if not reason.endswith("_limit") or reason == "unsupported_restricted_or_limit":
                cacheable = False
    summary = dict(warning_counts=health["warnings"]["counts"], unverified=unverified,
                   privacy_counts=health["privacy"]["counts"],
                   archive_privacy_counts=health["privacy"]["archive_counts"])
    meta.update(issues=issues, summary=summary, limited=limited, cacheable=cacheable)
    return health


def changes(old, data):
    if not old or old["tree"] == data["tree"]:
        return dict(added=0, removed=0, modified=0)
    if max(old["total"], data["total"]) > MAX_FILES:
        return dict(added=None, removed=None, modified=None)
    a, b = old["files"], data["files"]
    return dict(added=len(b.keys() - a.keys()), removed=len(a.keys() - b.keys()),
                modified=sum(a[k] != b[k] for k in a.keys() & b.keys()))


def analyse(scan, args, git, *, fresh=True):
    """diagnose supplies its completed inventory and always receives live, detailed checks."""
    root = scan.root
    try:
        path, old = load(root)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        path, old = None, None
    data = scan.metadata(args, git)
    stable = bool(old and all(data[key] == old[key] for key in ("context", "rules", "tree", "git")))
    uncertain = bool(scan.errors or git["status"] == "not_checked")
    reuse = stable and not fresh and not uncertain and old["cacheable"]
    health, matched = None, set()
    if reuse:
        data.update(issues={k: v.copy() for k, v in old["issues"].items()},
                    summary=old["summary"], limited=old["limited"], cacheable=True)
    else:
        health = inspect(scan, args, data, matched)
    summary = data["summary"]
    omitted = sum(summary["warning_counts"].values()) - len(data["issues"])
    partial = uncertain or data["limited"] or omitted or scan.visited > MAX_FILES
    previous = old["issues"] if old else {}
    rows, counts = [], dict.fromkeys(STATES, 0)

    def add(key, item, status, observed):
        counts[status] += 1
        rows.append(dict(id=key, priority=item[1], area=item[2], category=item[3],
                         status=status, observed=observed))

    for key, item in data["issues"].items():
        if key not in previous:
            status = "new" if path else "pending"
        elif previous[key][0] != item[0] or uncertain:
            status = "recheck"
        else:
            item[4] = status = previous[key][4]
        add(key, item, status, True)
    missing = previous.keys() - data["issues"].keys()
    blocked = 0
    for key in sorted(missing):
        area = previous[key][2]
        gap = (partial or old["context"] != data["context"] or old["rules"] != data["rules"]
               or (area == "version" and key not in matched)
               or (area == "archive_links" and health["counts"]["archive"].get("issue")))
        blocked += int(bool(gap))
        add(key, previous[key], "recheck" if gap else "resolved", False)
    counts["pending"] += omitted
    status = "unchanged" if stable and previous == data["issues"] else "changed" if old else "first"
    # Do not forget prior findings if a limited run cannot account for them.
    token = digest(old, data) if path and not omitted and not scan.errors and not blocked else None
    report = dict(status="unavailable" if path is None else "partial" if partial or blocked else status,
                  has_baseline=bool(old), token=token, total_files=scan.visited, files=changes(old, data),
                  git_changed=old["git"] != data["git"] if old and not uncertain else None,
                  git_status=git["status"], audience=args.audience or "local", scope=args.scope,
                  reused=reuse, skipped=dict(scan.skipped), errors=len(scan.errors),
                  counts=counts, warnings=rows, omitted_warnings=omitted,
                  unconfirmed_absences=blocked,
                  untracked_files=scan.visited-len(data["files"]),
                  **{k: summary[k] for k in ("warning_counts", "privacy_counts",
                                             "archive_privacy_counts", "unverified")})
    return report, health, (path, old, data)


def run(root, args, fresh):
    root = project(root)
    args = args or defaults(root)
    scan = SnapshotScan(root, getattr(args, "progress", False))
    for _ in scan.walk():
        pass
    return analyse(scan, args, git_status(scan), fresh=fresh)


def compare(root, args=None):
    return run(root, args, False)[0]


def record(root, token, decisions=None, args=None):
    report, _, (path, old, data) = run(root, args, True)
    check(token and report["token"] == token, "Stale or unavailable diagnostic")
    decisions = {} if decisions is None else decisions
    check(isinstance(decisions, dict), "Expected decisions by warning ID")
    for key, decision in decisions.items():
        check(key in data["issues"] and decision in DECISIONS, "Unknown issue or decision")
        data["issues"][key][4] = decision
    save(project(root), path, old, data)
    return dict(saved=True, total_files=data["total"], counts=dict(Counter(v[4] for v in data["issues"].values())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("compare", "record"))
    arguments(parser)
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--expect", metavar="TOKEN")
    parser.add_argument("--decisions-stdin", action="store_true")
    args = parser.parse_args()
    if args.action == "compare":
        check(not args.expect and not args.decisions_stdin, "Unexpected record option")
        result = compare(args.root, args)
    else:
        check(args.expect, "Missing --expect")
        decisions = json.loads(sys.stdin.read(512*1024)) if args.decisions_stdin else None
        result = record(args.root, args.expect, decisions, args)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    diagnostic_cli(main)
