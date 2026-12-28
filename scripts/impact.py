"""Preview common path dependencies affected by a relocation or cleanup. Never rewrite source text."""
import argparse
from pathlib import Path
from posixpath import normpath, join, relpath, dirname
import re
from urllib.parse import quote, unquote, urlsplit

from engine import cli, emit, key, opened, project, select, state, exists
from health import LINK, allowed, readable, MB, SKIP
from inventory import Scan, folder_kind

DOCS = {".md", ".markdown"}
CODE = {".sh", ".js", ".cjs", ".mjs", ".ts", ".py", ".tex", ".r", ".toml",
        ".json", ".yaml", ".yml", ".ipynb", ".css", ".html", ".csv"}
LITERAL = re.compile(r"""['"]([^"'\n]{1,300})['"]""")


def analyze(root, moves, *, cleanup=False):
    # Directory mappings are disjoint by construction in prepare().
    lookup = {key(r["src"]): r for r in moves}
    issues, counts, affected = [], {}, set()
    remaining = 48 * MB
    scan = Scan(root, False)

    def translate(path):
        parts = path.split("/")
        for i in range(1, len(parts)+1):
            row = lookup.get(key("/".join(parts[:i])))
            if row:
                return (path if cleanup else join(row["dst"], *parts[i:])), row["id"]
        return path, None

    def add(kind, ids, rel, n, **kw):
        counts[kind] = counts.get(kind, 0) + 1
        ids = sorted(set(i for i in ids if i is not None))
        affected.update(ids)
        if len(issues) < 25:
            issues.append(dict(kind=kind, ids=ids, path=rel, line=n, **kw))

    if moves:
        folder = state(root) / "catalog"
        if exists(folder):
            from catalog import paths, read_db
            projects, _ = read_db(folder)
            for ref in projects.values():
                assessment=ref.get("assessment",{})
                locked={ref["roots"][i] for v in assessment.get("facts",{}).get("versions",[])
                        for i in [v.get("root")] if v.get("role")=="frozen" and type(i)==int and 0<=i<len(ref["roots"])}
                if assessment.get("phase")=="frozen":
                    locked.update(ref["roots"])
                for row in moves:
                    src=root/row['src']
                    if any(Path(x)==src or Path(x) in src.parents or src in Path(x).parents for x in locked):
                        add('frozen_project',[row['id']],ref['id'],0)
                for target in paths(ref) | {Path(ref["guide"])}:
                    if root in target.parents:
                        _, hit = translate(target.relative_to(root).as_posix())
                        if hit:
                            add("catalog_target", [hit], ref["id"], 0)
        for doc, fp in scan.walk(skip_environment=True):
            suffix = Path(doc).suffix.casefold()
            if cleanup and (suffix not in DOCS or translate(doc)[1] is not None):
                continue
            if suffix not in DOCS | CODE or not allowed(doc) or fp[-1] > 1:
                continue
            if any(folder_kind(p) == "cache" for p in Path(doc).parts[:-1]):
                continue
            if fp[2] > MB or fp[2] > remaining:
                scan.skipped["text_budget"] += 1
                continue
            remaining -= fp[2]
            try:
                with readable(root, doc, MB) as f:
                    text = f.read(MB+1).decode("utf-8-sig")
            except SKIP:
                scan.skipped["unreadable"] += 1
                continue
            after, source = translate(doc)
            markdown = suffix in DOCS
            fence = None
            for n, line in enumerate(text.splitlines(), 1):
                marker = line.lstrip()[:3]
                if markdown and marker in ("~~~","\x60\x60\x60"):
                    if not fence or fence == marker:
                        fence = None if fence else marker
                    continue
                if fence:
                    continue
                for m in (LINK if markdown else LITERAL).finditer(line):
                    try:
                        u = urlsplit(m[1].strip("<>"))
                        ref = unquote(u.path)
                    except ValueError:
                        continue
                    if u.scheme or u.netloc or not ref or ref.startswith(("/", "~")):
                        continue
                    if not markdown and "/" not in ref and "." not in ref and key(ref) not in lookup:
                        continue
                    candidate = normpath(join(dirname(doc),ref))
                    if candidate == ".." or candidate.startswith("../"):
                        if source:
                            add("external_dependency", [source], doc, n)
                        continue
                    target, dest = translate(candidate)
                    if cleanup:
                        if dest:
                            add("retained_markdown_link", [dest], doc, n)
                        continue
                    if not markdown:
                        _, from_root = translate(normpath(ref))
                        if from_root != dest and from_root:
                            add("root_literal", [source,from_root], doc, n)
                    if not (source or dest) or key(normpath(join(dirname(after),ref))) == key(target):
                        continue
                    suggestion = {}
                    if markdown and allowed(target):
                        suggestion["suggested_path"] = quote(relpath(target,dirname(after) or "."))
                    add("markdown_link" if markdown else "code_literal", [source,dest],
                        doc, n, **suggestion)
    return dict(counts=counts, affected=sorted(affected), samples=issues,
                skipped=scan.skipped, errors=len(scan.errors),
                limits=("Only common relative Markdown links." if cleanup else
                        "Only common relative Markdown links and quoted paths. Inspect dynamic references separately."))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root")
    p.add_argument("run")
    p.add_argument("--cleanup", action="store_true", help="Check retained Markdown references to Trash candidates")
    p.add_argument("--ids", help="Restrict review to the selected action IDs")
    args = p.parse_args()
    root = project(args.root)
    with opened(root, args.run) as (plan, last, _):
        op = "trash" if args.cleanup else "move"
        rows = [a for a in plan["actions"] if a["op"] == op and a["id"] not in last]
        if args.ids:
            ids = select(args.ids, {a["id"] for a in rows})
            rows = [a for a in rows if a["id"] in ids]
        emit(analyze(root, rows, cleanup=args.cleanup))


if __name__ == "__main__":
    cli(main)
