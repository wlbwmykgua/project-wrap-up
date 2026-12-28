"""Read-only relationships between explicitly selected local artifacts. No project execution."""
from collections import Counter, defaultdict
import hashlib
import io
from itertools import combinations
import os
from pathlib import Path
import plistlib
import re
import stat
import struct
import unicodedata
from xml.parsers.expat import ExpatError
import zipfile
import zlib

from engine import check, key, project
from health import allowed, readable

MB = 1024 ** 2
MAX_FILE, TOTAL, EXPANDED = 64 * MB, 256 * MB, 96 * MB
MAX_FILES, MAX_ROOTS, MAX_REPORTS = 128, 16, 40
INVALID = (OSError, ValueError, RuntimeError, OverflowError, EOFError, LookupError, TypeError,
           struct.error, ExpatError, plistlib.InvalidFileException, zipfile.BadZipFile, zlib.error)


def permitted(path):
    """Do not follow directories to hidden, unregistered or installed material."""
    parts = path.parts[2:] if path.parts[1:2] == ("private",) else path.parts[1:]
    check(path.is_absolute() and parts and allowed("/".join(parts))
          and all(not p.startswith(".") and key(p) != "applications" for p in parts), "Scope")
    for d in reversed(path.parents):
        check(stat.S_ISDIR(d.lstat().st_mode), "Linked parent")
    return path.lstat()


def read(path, limit):
    with readable(path.parent, path.name, limit) as f:
        data = f.read(limit + 1)
        check(len(data) <= limit, "Size")
    return data


def archive(data, budget):
    # Bound the central directory before ZipFile allocates entry objects. ZIP64,
    # split archives, links, ambiguous names and restricted members are out of scope.
    e = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    check(e >= 0 and data[max(0, e-20):e-16] != b"PK\x06\x07", "ZIP64")
    disk, cdisk, local, count, size, offset, comment = struct.unpack_from("<4H2LH", data, e+4)
    check(disk == cdisk == 0 and 0 < count == local <= 256 and size <= 256*1024
          and e + 22 + comment == len(data) and offset + size == e, "Directory")
    result, seen = {}, set()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        check(len(z.infolist()) == count, "Entries")
        for info in z.infolist():
            name = unicodedata.normalize("NFC", info.filename.rstrip("/"))
            parts = name.split("/")
            mode = stat.S_IFMT(info.external_attr >> 16)
            check(info.orig_filename == info.filename and len(name) <= 1024 and allowed(name)
                  and all(p and not p.startswith(".") for p in parts)
                  and "\\" not in name and ":" not in name and key(name) not in seen
                  and not info.flag_bits & 1 and mode in (0, stat.S_IFDIR, stat.S_IFREG), "Member")
            seen.add(key(name))
            if info.is_dir():
                continue
            check(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                  and info.file_size <= min(32*MB, budget["expand"], max(MB, 200*info.compress_size)),
                  "Expansion")
            budget["expand"] -= info.file_size
            with z.open(info) as stream:
                h = hashlib.sha256()
                total = 0
                for block in iter(lambda: stream.read(MB), b""):
                    total += len(block)
                    check(total <= info.file_size, "Content size")
                    h.update(block)
                check(total == info.file_size, "Short member")
                result[name] = h.digest()
    return result


def without_wrapper(members):
    heads = {n.partition("/")[0] for n in members}
    if len(heads) == 1 and all("/" in n for n in members):
        return {n.partition("/")[2]:v for n,v in members.items()}
    return members


def zip_findings(packages, files, names, add):
    originals = defaultdict(list)
    for leaf, items in names.items():
        for j in items:
            originals[files[j], Path(leaf).suffix].append(j)
    for i, contents in packages.items():
        by_leaf = defaultdict(list)
        for path, digest in contents.items():
            by_leaf[key(Path(path).name)].append(digest)
        frequencies = Counter(contents.values())
        for leaf, matches in by_leaf.items():
            if len(matches) == 1 and len(names.get(leaf, [])) == 1:
                j = names[leaf][0]
                if matches[0] == files[j]:
                    add("note", "zip_match", "压缩包中唯一同名文件与包外文件字节一致", file=i, peer=j)
                else:
                    add("review", "zip_diff", "压缩包中唯一同名文件与包外文件字节不同，核对交付版本", file=i, peer=j)
            if len(matches) == 1 and frequencies[matches[0]] == 1:
                candidates = originals.get((matches[0], Path(leaf).suffix), [])
                if len(candidates) == 1 and candidates[0] not in names.get(leaf, ()) and matches[0] != hashlib.sha256(b"").digest():
                    add("note", "zip_other_name", "包内文件与包外文件名称不同，扩展名和字节摘要一致",
                        file=i, peer=candidates[0])
    for i, j in combinations(packages, 2):
        a, b = packages[i], packages[j]
        if not a or not b or files[i] == files[j]:
            continue
        if sorted(a.values()) == sorted(b.values()):
            add("note", "zip_payload", "两包内的文件内容逐一相同，路径或封装可能不同", file=i, peer=j)
            continue
        common = a.keys() & b.keys()
        scope = "两包"
        if not common:
            a, b = without_wrapper(a), without_wrapper(b)
            common = a.keys() & b.keys()
            scope = "忽略单一外层目录后，两包"
        equal = sum(a[n] == b[n] for n in common)
        if a.keys() == b.keys() or (equal >= 1 and len(common) * 4 >= 3 * max(len(a), len(b))):
            add("review", "zip_delta", f"{scope}有 {len(common)} 个相同文件路径，其中 {equal} 个内容相同，包内文件有差异",
                file=i, peer=j)


def numeric(text):
    if isinstance(text, str) and re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){0,3}", text):
        return (tuple(map(int, text.split("."))) + (0,0,0))[:4]


def app_info(data, path):
    meta = plistlib.loads(data)
    check(isinstance(meta, dict), "Property list")
    ident = meta.get("CFBundleIdentifier", "")
    if not isinstance(ident, str) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", ident):
        ident = None
    labels = {key(s.strip()) for s in (meta.get("CFBundleName"), meta.get("CFBundleDisplayName"))
              if isinstance(s, str) and s.strip() and "$" not in s}
    package = any(key(p).endswith(".app") for p in path.parts[:-1])
    return (ident, numeric(meta.get("CFBundleShortVersionString")),
            numeric(meta.get("CFBundleVersion")), labels, package)


def documented(data):
    lines = data.decode("utf-8-sig").strip().splitlines()[:20]
    claims, label = set(), None
    for pos, line in enumerate(lines):
        line = line.strip()
        if len(line) > 512:
            continue
        if line.startswith(("```", "~~~")):
            break
        m = re.fullmatch(r"#*\s*(?:当前版本|版本号|current version|version)\s*[:：=]?\s*v?(\d+(?:\.\d+){1,3})", line, re.I)
        if m:
            claims.add(numeric(m[1]))
        elif pos == 0:
            title = re.fullmatch(r"#*\s*([^#]{1,96}?)\s+[vV]?(\d+(?:\.\d+){1,3})", line)
            if title:
                label = key(title[1].strip())
                claims.add(numeric(title[2]))
    if len(claims) == 1 and None not in claims:
        return label, claims.pop()


def app_findings(apps, docs, paths, add):
    for i, j in combinations(apps, 2):
        a, b = apps[i], apps[j]
        if not a[0] or a[0] != b[0]:
            continue
        scope = "应用包与包外配置" if a[4] != b[4] else "两份应用配置"
        if a[1] and b[1] and a[1] != b[1]:
            add("review", "app_version", scope+"使用相同标识，短版本号不同", file=i, peer=j)
        elif a[2] and b[2] and a[2] != b[2]:
            add("review", "app_build", scope+"使用相同标识，构建号不同", file=i, peer=j)
    for i, claim in docs.items():
        if not claim:
            continue
        label, version = claim
        adjacent = [j for j, a in apps.items() if paths[i].parent == paths[j].parent and
                    (not label or label in a[3])]
        if len(adjacent) != 1:
            continue
        j = adjacent[0]
        if apps[j][1] and version < apps[j][1]:
            add("review", "guide_older", "说明中的版本号低于同目录应用配置，核对说明是否仍适用", file=i, peer=j)


def index_entries(raw, requested):
    """Compare raw bytes only with ordinary stage-zero entries, never with a commit."""
    magic, version, count = struct.unpack_from(">4sII", raw)
    check(magic == b"DIRC" and version in (2, 3) and count <= 20000, "Index format")
    h = hashlib.sha1 if hashlib.sha1(raw[:-20]).digest() == raw[-20:] else hashlib.sha256
    width = h().digest_size
    check(h(raw[:-width]).digest() == raw[-width:], "Index checksum")
    pos, entries = 12, {}
    for _ in range(count):
        mode, = struct.unpack_from(">I", raw, pos+24)
        oid = raw[pos+40:pos+40+width]
        flags, = struct.unpack_from(">H", raw, pos+40+width)
        start = pos + 42 + width + (2 if flags & 0x4000 else 0)
        end = raw.index(b"\0", start)
        check(end < len(raw)-width and (flags & 4095) == min(4095, end-start), "Index path")
        name = raw[start:end]
        if name in requested and not flags & 0x7000 and stat.S_ISREG(mode):
            entries[requested[name]] = (h, oid)
        pos += (end+1-pos+7) // 8 * 8
    return entries


def repositories(paths, roots, add):
    repos, indexed = {}, {}
    for k, root in enumerate(roots[:MAX_ROOTS]):
        try:
            check(stat.S_ISDIR(permitted(root).st_mode) and project(root) == root, "Root")
            git = root / ".git"
            try:
                info = git.lstat()
            except FileNotFoundError:
                continue
            check(stat.S_ISDIR(info.st_mode), "External metadata")
            head = read(git / "HEAD", 1024).strip()
            branch = head if head.startswith(b"ref: refs/heads/") else None
            check(branch or re.fullmatch(b"[0-9a-f]{40}|[0-9a-f]{64}", head), "Reference")
            selected = {os.fsencode(p.relative_to(root)):i for i, p in paths.items() if root in p.parents}
            repos[k] = (branch, selected)
            if selected:
                try:
                    raw = read(git / "index", 4*MB)
                except FileNotFoundError:
                    continue
                indexed.update(index_entries(raw, selected))
        except INVALID:
            add("note", "git_limited", "本地仓库元数据受限或格式不支持，版本关系未完全核验", root=k)
    return repos, indexed


def inspect_files(files, roots):
    """All findings use input positions. No names, paths, versions, IDs or snippets leave here."""
    findings, paths, seen, counts = [], {}, set(), Counter()
    def add(level, code, detail, **ids):
        counts[level] += 1
        if counts[level] <= MAX_REPORTS:
            findings.append(dict(level=level, code=code, detail=detail, **ids))

    if len(roots) > MAX_ROOTS:
        add("note", "git_limit", "仓库数量超过本次上限，超出部分的分支和暂存区未检查")
    for i, p in enumerate(files[:MAX_FILES]):
        try:
            st = permitted(p)
            check(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= MAX_FILE, "File")
            ident = (st.st_dev, st.st_ino)
            if ident not in seen:
                paths[i] = p
                seen.add(ident)
        except INVALID:
            continue
    repos, indexed = repositories(paths, roots, add)
    hashes, first, packages, apps, docs = {}, {}, {}, {}, {}
    names = defaultdict(list)
    budget = dict(expand=EXPANDED, raw=TOTAL, archives=12)
    for i, path in paths.items():
        try:
            size = path.lstat().st_size
            check(size <= min(MAX_FILE, budget["raw"]), "Budget")
            budget["raw"] -= size
            data = read(path, size)
            check(len(data) == size, "Changed")
            name = key(path.name)
            if name.endswith(".zip"):
                check(budget["archives"] > 0, "Archive count")
                budget["archives"] -= 1
                packages[i] = archive(data, budget)
            elif name == "info.plist" or name.endswith("-info.plist"):
                check(size <= MB, "Metadata budget")
                apps[i] = app_info(data, path)
            elif key(path.stem) in ("readme","使用说明","说明","安装说明","交接清单") and size <= MB:
                docs[i] = documented(data)
            if i in indexed:
                algorithm, oid = indexed[i]
                h = algorithm(b"blob %d\0" % size)
                h.update(data)
                if h.digest() != oid:
                    add("review", "git_index_diff", "工作文件原始字节与暂存区不同，需排除换行或过滤差异", file=i)
            digest = hashes[i] = hashlib.sha256(data).digest()
            if size and digest in first:
                add("note", "same_bytes", "两份文件的字节摘要相同，分别核对保留用途", file=i, peer=first[digest])
            first.setdefault(digest, i)
            if i not in packages:
                names[name].append(i)
        except INVALID:
            continue
        finally:
            data = None

    for k, m in combinations(repos, 2):
        branch, left = repos[k]
        other, right = repos[m]
        shared = sorted(p for p in left.keys() & right.keys() if left[p] in hashes and right[p] in hashes)
        if shared and branch and other and branch != other:
            add("note", "git_branch", "两个本地仓库的分支名不同，未比较提交先后", root=k, other_root=m)
        for rel in shared:
            i, j = left[rel], right[rel]
            if hashes[i] != hashes[j]:
                add("review", "git_path_diff", "两个仓库同相对路径的工作文件字节不同，未判断提交或发布状态", file=i, peer=j)
    app_findings(apps, docs, paths, add)
    zip_findings(packages, hashes, names, add)
    findings.sort(key=lambda r: r["level"] == "note")
    findings = findings[:MAX_REPORTS]
    return dict(checked=len(hashes), skipped=len(files)-len(hashes), findings=findings,
                counts=dict(counts), omitted=sum(counts.values())-len(findings))
