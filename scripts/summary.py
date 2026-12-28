"""Create or update a checksummed Markdown summary or a validated local README index."""
import argparse
import codecs
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import quote, unquote, urlsplit

from engine import check, cli, emit, exists, fingerprint, project, safe
from mac_files import copy_extras, move_exclusive

MARKER = re.compile(r"<!--\s*/?\s*project-wrap-up\b", re.I)
SECTION = re.compile(
    r"^<!-- project-wrap-up:(nav:|)start sha256=([a-f0-9]{64}) -->(\r?\n)"
    r"(.*?)^<!-- project-wrap-up:\1end -->(?=\r?$)", re.M | re.S)


def digest(data):
    return hashlib.sha256(data).hexdigest()


ANCHOR = '<a id="project-wrap-up-summary"></a>'
NAV = "nav:"


def sections(text):
    check("\x00" not in text, "Not a text file")
    matches = list(SECTION.finditer(text))
    found = {m[1]: m for m in matches}
    check(len(found) == len(matches) and len(MARKER.findall(text)) == len(matches) * 2,
          "Malformed or repeated project-wrap-up markers. Preserve original and review.")
    for section in matches:
        check(digest(section[4].encode()) == section[2],
              "Managed section changed by hand. Preserve original and review.")
    return found


def top_offset(text):
    """Keep YAML/TOML front matter, initial heading and original whitespace intact."""
    lines = text.splitlines(keepends=True)
    i = 0
    if lines and lines[0].strip() in ("---", "+++"):
        ends = {"---", "..."} if lines[0].strip() == "---" else {"+++"}
        i = next((k+1 for k in range(1, len(lines)) if lines[k].rstrip() in ends), 0)
        check(i, "Unclosed front matter. Inspect document manually.")
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].startswith("# "):
        i += 1
    elif i+1 < len(lines) and re.fullmatch(r"=+", lines[i+1].strip()):
        i += 2
    return sum(map(len, lines[:i]))


def render(old, body, new, top=False, kind=""):
    text = old.decode("utf-8-sig")
    section = sections(text).get(kind)
    nl = section[3] if section else ("\r\n" if "\r\n" in text else "\n")
    if not kind and (top or (section and section[4].startswith(ANCHOR))):
        check(ANCHOR not in body and text.count(ANCHOR) == int(bool(section and section[4].startswith(ANCHOR))),
              "Reserved anchor already in use")
        body = ANCHOR + "\n\n" + body
    payload = body.replace("\n", nl) + nl
    block = ("<!-- project-wrap-up:" + kind + "start sha256=" + digest(payload.encode()) + " -->" +
             nl + payload + "<!-- project-wrap-up:" + kind + "end -->")
    if section:
        before, after = text[:section.start()], text[section.end():]
        status = "updated"
    else:
        before, after = text, nl
        status = "created" if new else ("inserted" if top else "appended")
    if top:
        offset = top_offset(text)
        check(not section or offset <= section.start(), "Managed block intersects front matter")
        if not section or before[offset:].strip():
            # Migrate a previous trailing managed section without moving any author content.
            remaining = before + after if section else text
            before, after = remaining[:offset], remaining[offset:]
            after = nl * (2 if after else 1) + after
    if before and not before.endswith(nl * 2) and (not section or len(before) != section.start()):
        before += nl if before.endswith(nl) else nl * 2
    prefix = codecs.BOM_UTF8 if old.startswith(codecs.BOM_UTF8) else b""
    result = prefix + (before + block + after).encode()
    sections(result.decode("utf-8-sig"))
    return result, "unchanged" if result == old else status


def navigation(root, rel, summary, items, note):
    check(Path(rel).name.lower() == "readme.md" and Path(summary).suffix.lower() == ".md",
          "Use README.md and a separate Markdown summary")
    check(len(items) <= 6, "Keep at most six key artifacts")
    doc = safe(root, rel)
    check(doc.is_file() or (not exists(doc) and doc.parent == root),
          "Only a root README may be created for navigation")
    links = []
    for item in ["详细总结=" + summary, *items]:
        label, sep, dest = item.partition("=")
        check(sep and re.fullmatch(r"[^\[\]<>\r\n\\]{1,60}", label) and label.strip(), "Expected label=path")
        target = safe(root, dest)
        check(target.exists() and (not exists(doc) or not target.samefile(doc)), "Invalid or missing target: " + dest)
        url = quote(os.path.relpath(target, doc.parent))
        if not links:
            check(target.is_file() and target.lstat().st_nlink == 1, "Expected a single summary file")
            with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                content = f.read().decode("utf-8-sig")
            check(content.strip(), "Empty summary document")
            current = sections(content).get("")
            if current and current[4].startswith(ANCHOR):
                check(content.count(ANCHOR) == 1, "Ambiguous summary anchor")
                url += "#project-wrap-up-summary"
            elif current:
                check(not content[:current.start()].strip(), "Use --top to anchor an embedded summary first")
        links.append(f"[{label}]({url})")
    check(len(note) <= 180 and not re.search(r"[\r\n<>\[\]]", note), "Use a short plain-text status")
    return "**最新成果**" + ("　" + note if note else "") + "\n\n" + " · ".join(links)


def validate_links(root, path, body):
    """Validate inline relative Markdown file references only, without fetching URLs."""
    count = 0
    for link in re.findall(r"\]\((<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))*)\)", body):
        url = urlsplit(link.strip().strip("<>"))
        if url.scheme in ("https", "http", "mailto") or (url.fragment and not url.path and not url.netloc):
            continue
        local = unquote(url.path, errors="strict")
        check(local and not url.scheme and not url.netloc and not local.startswith("/") and "\\" not in local,
              "Expected project-relative Markdown link: " + link)
        target = path.parent
        for part in local.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                check(target != root, "Link leaves project: " + link)
                check(target == path.parent or target.is_dir(), "Not a directory: " + link)
                target = target.parent
            else:
                target = safe(root, (target / part).relative_to(root).as_posix())
                check(target.exists(), "Broken local link: " + link)
        count += 1
    return count


def write(root, rel, expected, body, top=False, kind="", check_links=False):
    check(Path(rel).suffix.lower() == ".md", "Expected a Markdown (.md) target")
    check(expected == "new" or re.fullmatch("[0-9a-f]{64}", expected), "Expected new or SHA-256")
    check(body.strip() and "\x00" not in body and not MARKER.search(body),
          "Expected non-empty Markdown without management markers")
    for part in (root.name, *Path(rel).parts[:-1]):
        folder = re.sub(r"^\d+[-_ ]*", "", part.casefold())
        check(folder not in {"node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                             "最终交付", "正式交付", "课程课件", "课件", "待提交", "交付包", "deliverables"},
              "Choose a non-delivery document location")
    new = expected == "new"
    path = safe(root, rel)
    count = validate_links(root, path, body) if check_links else None
    check(new != exists(path), "Target already exists or no longer exists")
    previous = b""
    if not new:
        info = path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Not a single regular file")
        check(info.st_uid == os.getuid() and info.st_mode & stat.S_IWUSR,
              "Expected a writable file owned by the current user")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            check(fingerprint(info) == fingerprint(os.fstat(f.fileno())), "File changed before read")
            previous = f.read()
        check(digest(previous) == expected, "Stale SHA-256. Review current content before updating.")
    result, status = render(previous, body, new, top, kind)
    if result != previous:
        safe(root, rel, mkdir=new)
        # Same-directory temp keeps publication atomic. Recheck the source immediately before it.
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".wrap-up-")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as temp:
                temp.write(result)
                temp.flush()
                if not new:
                    if info.st_gid != os.fstat(temp.fileno()).st_gid:
                        os.fchown(temp.fileno(), -1, info.st_gid)
                    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
                        check(fingerprint(os.fstat(src.fileno())) == fingerprint(info), "Source changed")
                        copy_extras(src.fileno(), temp.fileno())
                    os.fchmod(temp.fileno(), info.st_mode & 0o777)
                os.fsync(temp.fileno())
            safe(root, rel)
            if new:
                move_exclusive(temporary, path)
            else:
                with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), "r+b") as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    check(fingerprint(info) == fingerprint(os.fstat(f.fileno())) and
                          digest(f.read()) == expected and fingerprint(info) == fingerprint(path.lstat()),
                          "Concurrent change. Original left untouched.")
                    os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    check(safe(root, rel).read_bytes() == result, "Target differs on re-read. Inspect before retrying.")
    output = {"path": rel, "status": status, "sha256": digest(result), "bytes": len(result)}
    if count is not None:
        output["local_links"] = count
    emit(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root")
    parser.add_argument("rel")
    parser.add_argument("--expect", required=True, help="new or current file SHA-256")
    parser.add_argument("--top", action="store_true", help="Place the summary after metadata and title")
    parser.add_argument("--nav", metavar="SUMMARY", help="Index an existing project-relative summary from README")
    parser.add_argument("--item", action="append", default=[], metavar="LABEL=PATH", help="Artifact, relative to root")
    parser.add_argument("--note", default="", help="Plain-text status in the index")
    parser.add_argument("--check-links", action="store_true", help="Check inline relative links in supplied Markdown")
    args = parser.parse_args()
    root = project(args.root)
    if args.nav is not None:
        body = navigation(root, args.rel, args.nav, args.item, args.note)
        write(root, args.rel, args.expect.lower(), body, True, NAV, True)
    else:
        check(not args.item and not args.note, "--item and --note require --nav")
        body = sys.stdin.buffer.read().decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        write(root, args.rel, args.expect.lower(), body.strip("\n"), args.top, "", args.check_links)


if __name__ == "__main__":
    cli(main)
