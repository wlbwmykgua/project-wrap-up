"""Read-only local evidence, never a submission, reproducibility or release verdict."""
import argparse
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote, urlsplit
import zipfile
import zlib

from audience import advice
from delivery import discover, inactive, source
from engine import EXPECTED_ERRORS, check, key, project, safe, sensitive
from inventory import Scan, fingerprint, folder_kind
from privacy import PERSONAL, Privacy, classify as privacy_class, private
from priorities import Priorities, proof_index, text_id

MB = 1024**2
MARKDOWN = {".md", ".markdown"}
MAX_DOCS = 128
OFFICE = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml",
          ".xlsx": "xl/workbook.xml"}
ARCHIVES = set(OFFICE) | {".zip"}
ENTRY = {"main.py", "run.py", "app.py", "aggregate.py", "makefile", "package.json",
         "pyproject.toml", "requirements.txt", "readme.md", "复现说明.md", "dockerfile"}
LINK = re.compile(r'(?:\]\(\s*|^\s{0,3}\[[^\]]+\]:\s*)(<[^>]*>|[^\s)]+)')
SKIP = (OSError, RuntimeError, ValueError, OverflowError)


def allowed(rel):
    return not private(rel) and not any(sensitive(p) for p in rel.split("/"))


def explicit_file(rel):
    # Course delivery folders may bear a student number. Still suppress the path in JSON.
    return allowed(rel) or (not private(Path(rel).name)
                            and all(not sensitive(p) and not PERSONAL.search(re.sub(
                                r"(?<!\d)\d{10,14}(?!\d)", "", p)) for p in rel.split("/")))


def numbered_parent(rel):
    """Narrow exception for a single 10–14 digit identifier in a directory only."""
    dirs = Path(rel).parent.as_posix()
    number = r"(?<![A-Za-z0-9])[0-9]{10,14}(?![A-Za-z0-9])"
    return (len(re.findall(number, dirs)) == 1
            and not any(part.startswith(".") for part in Path(rel).parts)
            and explicit_file(rel) and not private(re.sub(number, "", dirs)))


@contextmanager
def readable(root, rel, limit):
    """No output of file contents. Decline links, including hard-link aliases."""
    check(explicit_file(rel), "Restricted")
    path = safe(root, rel)
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= limit, "Unsupported")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        before = fingerprint(st)
        check(fingerprint(os.fstat(f.fileno())) == before, "Changed")
        yield f
        check(before == fingerprint(os.fstat(f.fileno())) == fingerprint(path.lstat()), "Changed")


def references(text, *, roles=False):
    """Yield one local reference per occurrence, keeping raw targets out of reports."""
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        prefix = line.lstrip()[:3]
        if prefix in ("```", "~~~"):
            if not fence or prefix == fence:
                fence = None if fence else prefix
            continue
        if fence:
            continue
        line = re.sub(r"`[^`]*`", "", line)
        for m in LINK.finditer(line):
            try:
                url = urlsplit(m[1].strip("<>"))
                if url.scheme or url.netloc or not url.path:
                    continue
                ref = unquote(url.path, errors="strict")
                check(not ref.startswith(("/", "~")) and "\\" not in ref and len(ref) <= 4096, "External")
                check(all(ord(c) >= 32 for c in ref), "Invalid")
                opening = line.rfind("[", max(0, m.start()-256), m.start())
                image = line[m.start()] == "]" and opening > 0 and line[opening-1] == "!"
                if roles:
                    label = line[opening+1:m.start()] if opening >= 0 and m[0].startswith("]") else ""
                    yield n, ref, label
                else:
                    yield n, ref, image
            except SKIP:
                yield n, None, False


def resolve(rel, ref, root=None):
    check(ref, "Unsupported reference")
    parts = list(Path(rel).parent.parts)
    for part in Path(ref).parts:
        if part == "..":
            check(parts, "Outside")
            parts.pop()
        else:
            parts.append(part)
            if root is not None:
                safe(root, "/".join(parts))
    return "/".join(parts)


def local(root, rel, ref):
    try:
        target = resolve(rel, ref, root)
        (root / target).lstat()
        return "pass", "local_target_exists", target
    except FileNotFoundError:
        return "issue", "missing_local_target", None
    except SKIP:
        return "unverified", "unsupported_or_restricted_target", None


def links(root, rel):
    with readable(root, rel, MB) as f:
        text = f.read(MB + 1).decode("utf-8-sig")
    for n, ref, _ in references(text):
        status, reason, _ = local(root, rel, ref)
        yield status, reason, n


def read_documents(root, docs, report):
    # Read explicit inputs and the actual homepage before optional documentation.
    rank = report.rank
    indexes = {d for d in docs if source(d)}
    rank.active.update(key(d) for d in indexes)

    def order(rel):
        return (key(rel) not in rank.declared, rel not in indexes, not rank.primary(rel), rel.count("/"),
                key(Path(rel).stem) != "readme", rel)
    ordered = sorted(set(docs), key=order)
    # Traverse declared and other known entry points first. Only then visit their
    # links, followed by ordinary documents. A long README must not hide an entry.
    queue = deque(rel for rel in ordered if rank.primary(rel))
    pending = {rel: None for rel in ordered if not rank.primary(rel)}
    contents = {}
    remaining = 32 * MB
    attempts = 0
    while (queue or pending) and attempts < MAX_DOCS:
        if queue:
            item = queue.popleft()
        else:
            item = next(iter(pending))
            del pending[item]
        attempts += 1
        try:
            with readable(root, item, min(MB, remaining)) as f:
                data = f.read(MB+1)
            remaining -= len(data)
            text = data.decode("utf-8-sig")
        except SKIP:
            report.add("links", "unverified", "markdown_skipped", item)
            continue
        contents[item] = ((len(data), hashlib.sha256(data).hexdigest()), text)
        if rank.primary(item):
            for _, ref, label in references(text, roles=True):
                # Historical citations alone do not turn snapshots into active guides.
                if not ref or Path(ref).suffix.lower() not in MARKDOWN | set(OFFICE):
                    continue
                historical = re.search(r"历史|阶段记录|归档|备份|旧版|历次|原仓库|上游|存档|upstream|archive", label, re.I)
                operational = re.search(r"入口|复现|核验|使用|交付|当前|定稿|运行|reproduce|quickstart|guide", label, re.I)
                if historical and not operational:
                    continue
                status, _, target = local(root, item, ref)
                if status != "pass":
                    continue
                rank.active.add(key(target))
                if target in pending:
                    del pending[target]
                    queue.append(target)
    if pending or queue:
        report.add("scope", "unverified", "markdown_limit", omitted=len(pending)+len(queue))
    return contents


def check_documents(root, contents, report):
    for rel, (raw, text) in contents.items():
        normalized = text_id(text)
        def original_ok(original, ref):
            doc = contents.get(original)
            return (doc and doc[0] == raw and local(root, original, ref)[0] == "pass")
        for line, ref, image in references(text):
            status, reason, _ = local(root, rel, ref)
            decision = None
            if status == "issue":
                decision = report.rank.link(rel, raw, normalized, ref, image, original_ok)
            report.add("links", status, reason, rel, decision=decision, line=line, marker=ref)
    report.empty("links", "no_recognized_local_targets")


def check_members(rel, docs, hashes, report):
    # ZIP lookup uses member paths, never the filesystem or paths adjacent to the ZIP.
    names = set(hashes)
    for name in hashes:
        folder = name.rpartition("/")[0]
        while folder and folder not in names:
            names.add(folder)
            folder = folder.rpartition("/")[0]
    for member, data in docs.items():
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            report.add("archive_links", "unverified", "markdown_skipped", rel, member=member[:160])
            continue
        good = set()
        for line, ref, _ in references(text):
            try:
                dest = resolve(member, ref)
                ok = not dest or dest in names
                if ok:
                    good.add(ref)
                status, reason = ("pass", "archive_target_exists") if ok else ("issue", "missing_archive_target")
            except SKIP:
                status, reason = "unverified", "unsupported_or_restricted_target"
            report.add("archive_links", status, reason, rel, member=member[:160], line=line,
                       marker=(member, ref))
        if report.rank.primary(rel):
            report.rank.packages[text_id(text), member].append(good)


def archive(root, rel, budget, docs, doc_budget, signals):
    """Only stored and DEFLATE members. Never extract or recurse into archives."""
    expected = OFFICE.get(Path(rel).suffix.lower())
    hashes = {}
    with readable(root, rel, 96*MB) as f, zipfile.ZipFile(f) as z:
        rows = z.infolist()
        size = sum(r.file_size for r in rows)
        check(len(rows) <= 4000 and size <= min(192*MB, budget[0]), "Budget")
        budget[0] -= size
        # Scan bounded member names only. Even a likely cache hit blocks
        # all member reads. A separate structural fault must still be reported.
        names = set()
        unsafe = restricted = False
        for r in rows:
            name = r.filename
            check(len(name) <= 4096, "Unusually long archive member")
            parts = name.rstrip("/").split("/")
            check(len(parts) <= 128, "Unusually deep archive member")
            if private(name):
                signals[privacy_class(name)[0]] += 1
            if (not all(p not in ("", ".", "..") for p in parts) or "\\" in name
                    or key(name) in names or stat.S_ISLNK(r.external_attr >> 16)
                    or r.orig_filename != name):
                unsafe = True
            names.add(key(name))
            if not allowed(name) or r.flag_bits & 1 or r.compress_type not in (0, 8):
                restricted = True
        if unsafe:
            return "issue", "unsafe_or_ambiguous_archive_members", {}
        if signals:
            return "issue", "private_name_in_archive_no_content_read", {}
        check(not restricted, "Restricted or encrypted")
        for r in sorted(rows, key=lambda m: (key(Path(m.filename).stem) != "readme", m.filename.count("/"))):
            h = hashlib.sha256()
            capture = (not expected and not r.is_dir() and Path(r.filename).suffix.lower() in MARKDOWN)
            if capture:
                if r.file_size > min(MB, doc_budget[0]) or doc_budget[1] <= 0:
                    doc_budget[2] += 1
                    capture = False
                else:
                    doc_budget[0] -= r.file_size
                    doc_budget[1] -= 1
                    docs[r.filename] = bytearray()
            with z.open(r) as member:
                for chunk in iter(lambda: member.read(MB), b""):
                    h.update(chunk)
                    if capture:
                        docs[r.filename].extend(chunk)
            if not r.is_dir():
                hashes[r.filename] = h.digest()
    if not hashes or (expected and not {expected, "[Content_Types].xml"} <= set(hashes)):
        return "issue", "empty_or_missing_main_parts", {}
    return "pass", "archive_crc_and_main_parts" if expected else "archive_crc", hashes


class Report:
    def __init__(self, declared, observe=None):
        self.observe = observe
        self.counts = Counter()
        self.rows = []
        self.rank = Priorities(declared)

    def add(self, area, status, reason, rel="", decision=None, *, marker=None, **info):
        self.counts[area, status] += 1
        if self.observe and area == "version" and status == "pass":
            self.observe(rel, {"area": area, "status": status}, marker)
        sample = self.counts[area, status] <= 4
        if not sample and status != "issue":
            return
        row = dict(area=area, status=status, reason=reason, **info)
        if rel and private(rel):
            row.pop("member", None)
            row.pop("workfile", None)
        elif rel and not Path(rel).is_absolute():
            row["path"] = rel[:180]
        if status == "issue":
            self.rank.record(area, row, decision or self.rank.general(area, rel, reason))
            if self.observe:
                self.observe(rel, row, marker)
        if sample:
            self.rows.append(row)

    def empty(self, area, reason):
        if not any(a == area for a, _ in self.counts):
            self.add(area, "unverified", reason)

    def data(self):
        totals = defaultdict(dict)
        for (area, status), value in self.counts.items():
            totals[area][status] = value
        return dict(counts=dict(totals), checks=self.rows, warnings=self.rank.data())


def arguments(p):
    p.add_argument("root")
    p.add_argument("--audience", choices=("local", "public"),
                   help="Advice only. Default to local archiving unless public sharing is intended.")
    p.add_argument("--scope", choices=("project", "delivery"), default="project",
                   help="Privacy advice for the project tree or just the detached deliverables.")
    p.add_argument("--deliverable", action="append", default=[], metavar="REL")
    p.add_argument("--entry", action="append", default=[], metavar="REL")
    p.add_argument("--compare", nargs=3, action="append", default=[], metavar=("ZIP","MEMBER","WORKFILE"))


def collect(root, args, *, observe=None):
    declared = args.deliverable + args.entry
    report = Report(declared, observe)
    add = report.add
    scan = Scan(root, False)
    byname = defaultdict(list)
    archives, docs, entries, manifests = [], [], [], []
    # Only pre-screened, single-link files seen by this bounded inventory are eligible.
    numbered = set()
    privacy = Privacy()
    requested = set(args.deliverable)
    seen, verified, inspected = set(), set(), {}
    skipped = 0
    examined = 0
    for rel, fp in scan.walk(skip_environment=True):
        path = Path(rel)
        if any(folder_kind(part) in ("environment", "cache") for part in path.parts[:-1]):
            continue
        if examined >= 30000:
            add("scope", "unverified", "file_limit")
            break
        examined += 1
        if rel in requested:
            seen.add(rel)
        if private(rel):
            privacy.record(rel)
            if path.suffix.lower() == ".zip" and fp[-1] == 1 and numbered_parent(rel):
                numbered.add(rel)
            continue
        if not allowed(rel) or fp[-1] > 1:
            skipped += 1
            continue
        byname[key(path.name)].append(rel)
        if path.suffix.lower() in ARCHIVES:
            archives.append(rel)
        if path.suffix.lower() in MARKDOWN:
            docs.append(rel)
        if (path.suffix.lower() == ".json" and fp[2] <= MB and
                re.search(r"baseline|preservation_state|reproducibility", path.name, re.I)):
            manifests.append(rel)
        if key(path.name) in ENTRY or path.suffix.lower() == ".ipynb":
            entries.append(rel)
    if scan.errors or skipped or scan.skipped:
        add("scope", "unverified", "excluded_or_unreadable", excluded=skipped,
            errors=len(scan.errors), skipped=dict(scan.skipped))
    privacy.report(add)
    for area, required in (("deliverable", args.deliverable), ("entry", args.entry)):
        for rel in required:
            try:
                check(explicit_file(rel), "Restricted")
                st = safe(root, rel).lstat()
                check(st.st_nlink == 1 and stat.S_ISREG(st.st_mode), "Unsupported")
                if area == "deliverable" and st.st_size:
                    verified.add(rel)
                if Path(rel).suffix.lower() in MARKDOWN and rel not in docs:
                    docs.append(rel)
                add(area, "pass" if st.st_size else "issue",
                    "nonempty_file_only" if st.st_size else "empty_file", rel)
            except FileNotFoundError:
                add(area, "issue", "missing_required_file", rel)
            except SKIP:
                add(area, "unverified", "restricted_or_unsupported")
    report.empty("deliverable", "required_list_not_specified")
    for rel in sorted(entries)[:4]:
        if rel not in args.entry:
            add("entry", "unverified", "possible_entry_not_run", rel)
    add("reproduction", "unverified", "no_project_code_executed")
    report.empty("entry", "no_recognized_entry")

    def read_manifest(rel):
        with readable(root, rel, MB) as f:
            return f.read(MB+1)
    report.rank.frozen, report.rank.copies = proof_index(manifests, read_manifest)
    if len(manifests) > 24:
        add("scope", "unverified", "manifest_limit")
    contents = read_documents(root, docs, report)
    rank = report.rank
    rank.historical.update(key(p) for p in archives if inactive(p))
    target, delivery = discover(contents, resolve, rank, declared)
    if delivery["mode"] == "conflict":
        add("delivery", "issue", "conflicting_delivery_links", candidates=delivery["count"])
    selected = []
    if target:
        if target in numbered or target in archives:
            selected.append(target)
            rank.delivery.add(target)
            delivery["archive"] = "unverified"
        else:
            # Missing targets are reported by the link check. Never substitute a backup.
            delivery["mode"] = "unavailable"
            add("delivery", "unverified", "outside_eligible_inventory")
    explicit = defaultdict(list)
    for name, member, work in args.compare:
        explicit[name].append((member, work))
    priority = [r for r in declared if Path(r).suffix.lower() in ARCHIVES]
    queue = list(dict.fromkeys(priority + list(explicit) + selected +
                               sorted(archives, key=lambda name: (not report.rank.primary(name), name))))
    if len(queue) > 12:
        add("scope", "unverified", "archive_limit")
    budget = [384*MB]
    doc_budget = [16*MB, MAX_DOCS, 0]  # bytes, members, omissions
    for rel in queue[:12]:
        signals = Counter()
        try:
            check(Path(rel).suffix.lower() in ARCHIVES, "Unsupported archive type")
            packed_docs = {}
            status, reason, hashes = archive(root, rel, budget, packed_docs, doc_budget, signals)
        except (zipfile.BadZipFile, EOFError, zlib.error):
            status, reason, hashes = "issue", "invalid_archive_or_crc", {}
        except SKIP:
            status, reason, hashes = "unverified", "unsupported_restricted_or_limit", {}
        inspected[rel] = status, signals
        if signals:
            privacy.archives.update(signals)
        details = {"privacy_counts": dict(signals)} if signals else {}
        add("archive", status, reason, rel, **details)
        if rel == target:
            delivery.update(archive=status, **details)
        if not hashes:
            continue
        before = report.counts.copy() if rel == target else None
        check_members(rel, packed_docs, hashes, report)
        if rel == target:
            delivery["links"] = {state: n for (area, state), n in (report.counts-before).items()
                                 if area == "archive_links"}
        pairs = explicit.get(rel)
        if not pairs and not (rel == target and rel in numbered) and Path(rel).suffix.lower() == ".zip":
            pairs = []
            for member in hashes:
                options = byname[key(Path(member).name)]
                if len(options) == 1 and options[0] != rel:
                    pairs.append((member, options[0]))
        for member, work in pairs or []:
            try:
                if member not in hashes:
                    add("version", "issue", "missing_selected_member", rel, marker=(member, work))
                    continue
                with readable(root, work, min(96*MB, budget[0])) as f:
                    digest = hashlib.sha256()
                    for block in iter(lambda: f.read(MB), b""):
                        budget[0] -= len(block)
                        digest.update(block)
                same = digest.digest() == hashes[member]
                add("version", "pass" if same else "issue",
                    "sha256_same" if same else "sha256_differs", rel,
                    member=member[:160], workfile=None if private(work) else work[:160],
                    inferred=rel not in explicit, marker=(member, work))
            except FileNotFoundError:
                add("version", "issue", "missing_workfile", rel, marker=(member, work))
            except SKIP:
                add("version", "unverified", "workfile_not_read", rel)
    if doc_budget[2]:
        add("scope", "unverified", "archive_markdown_limit", omitted=doc_budget[2])
    check_documents(root, contents, report)
    report.empty("archive", "no_archive")
    report.empty("version", "no_comparable_pair")
    add("submission", "unverified", "receipt_required")
    add("recovery", "unverified", "verify_run_and_preview_restore_separately")
    # Apply the intended audience only after all file reads and raw checks.
    details = privacy.data()
    details["advice"] = advice(args, privacy, selected, seen, verified, inspected,
                               ARCHIVES, bool(report.counts["scope", "unverified"]))
    return dict(report.data(), delivery=delivery, privacy=details)


def diagnostic_cli(main):
    # Filesystem exceptions can contain a private path. Keep diagnostic errors path-free.
    try:
        main()
    except EXPECTED_ERRORS as exc:
        print(json.dumps({"error": "check_project_or_access", "type": type(exc).__name__}))
        raise SystemExit(2)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    arguments(p)
    args = p.parse_args()
    print(json.dumps(collect(project(args.root), args), ensure_ascii=False)
          .encode("utf-8", "backslashreplace").decode("utf-8"))


if __name__ == "__main__":
    diagnostic_cli(main)
