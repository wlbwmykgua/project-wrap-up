"""Find a current local delivery ZIP. Document hints never grant filesystem access."""
from collections import defaultdict
from pathlib import PurePosixPath as Path
import re
from urllib.parse import unquote, urlsplit

from engine import key
from priorities import STAGING, UPSTREAM, part

HOME = {"readme", "index", "首页", "首頁", "项目首页", "项目总结", "项目导航", "项目入口", "專案首頁", "專案總結"}
HANDOFF = re.compile(
    r"(?:(?:项目|專案)?(?:提交|交付|交接)(?:清单|清單|说明|說明)?(?:与交接|與交接)?|"
    r"(?:handoff|handover|delivery|submission)(?:[-_ ](?:list|checklist))?)$", re.I)
OLD = re.compile(
    r"历史|歷史|历次|归档|歸檔|存档|存檔|备份|備份|旧[版稿包]|舊[版稿包]|"
    r"草稿|初稿|修[订訂]前|早期|当时|當時|过期|過期|作废|作廢|废弃|廢棄|"
    r"未定稿|非正[式版]|非最[终終]|非[终終]稿|非定稿|非交付|勿用|暂存|暫存|不(?:是|作|随|要|再|用|提交|交付)|"
    r"参考用|示例|样例|範例|备选|備選|上游|第三方|"
    r"(?<![a-z])(?:archive[sd]?|backup|drafts?|old|previous|obsolete|deprecated|history|historical|"
    r"examples?|sample|upstream|not|superseded)(?![a-z])", re.I)
FINAL = re.compile(
    r"定稿|终稿|終稿|最[终終]|正式|交付包|提交包|交付材料|交付文件|提交材料|提交清[单單]|"
    r"已提交|当前成果|最新成果|交付成果|交付清[单單]|(?:^|\s)交付$|"
    r"(?<![a-z])(?:final|deliverables?|release|submission|submitted)(?![a-z])", re.I)
INLINE = re.compile(r"(?<![!\\])\[([^\[\]\n]{1,256})\]\(\s*(<[^>\n]{1,4096}>|[^\s()]{1,4096})\s*\)")
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def inactive(rel):
    path = Path(rel)
    return (bool(OLD.search(rel)) or any(part(d) in STAGING or UPSTREAM.search(d)
                                        for d in path.parts[:-1]))


def source(rel):
    path = Path(rel)
    if len(path.parts) == 1 and key(path.stem) in HOME:
        return "home"
    if HANDOFF.fullmatch(part(path.stem)) and not inactive(rel):
        return "handoff"
    return None


def prose(text):
    """Only ordinary Markdown links, never examples, HTML comments or quotations."""
    fence = None
    comment = False
    headings = {}
    front = None
    latest = False
    for n, line in enumerate(text.splitlines(), 1):
        if n == 1 and line.strip() in ("---", "+++"):
            front = line.strip()
            continue
        if front:
            if line.strip() == front:
                front = None
            continue
        if fence:
            close = line.strip()
            if close.startswith(fence) and not close.strip(fence[0]):
                fence = None
            continue
        if comment or "<!--" in line:
            comment = line.rfind("<!--") > line.rfind("-->") if "-->" in line else True
            continue
        mark = FENCE.match(line)
        if mark:
            fence = mark[1]
            continue
        if line.startswith(("    ", "\t")) or line.lstrip().startswith(">"):
            continue
        # Skip compound or ambiguous inline code. Stripping just the outer
        # backticks can make a literal example look like a live link.
        if "``" in line or line.count("`") % 2:
            continue
        line = re.sub(r"`[^`]*`", " ", line)
        title = HEADING.match(line)
        if title:
            depth = len(title[1])
            headings = {i: v for i, v in headings.items() if i < depth}
            headings[depth] = title[2][:512]
        if line.startswith("**最新成果**"):
            latest = True
        elif line.strip():
            if "](" in line:
                yield n, line, " ".join(headings.values()) + (" 最新成果" if latest else "")
            latest = False


def discover(contents, resolve, rank, declared):
    """Require one unambiguous current target. Keep only source kinds and line numbers for output."""
    direct = {p for p in declared if p.lower().endswith(".zip")}
    if direct:
        rank.delivery = direct
        return None, dict(mode="explicit", count=len(direct))
    hints = defaultdict(dict)
    strong = set()
    for rel, (_, text) in contents.items():
        role = source(rel)
        if not role:
            continue
        for n, line, heading in prose(text):
            previous = 0
            for m in INLINE.finditer(line):
                prefix = line[max(previous, m.start()-100):m.start()]
                previous = m.end()
                try:
                    url = urlsplit(m[2].strip("<>"))
                    if url.scheme or url.netloc or url.query:
                        continue
                    ref = unquote(url.path, errors="strict")
                    if (not ref.lower().endswith(".zip") or ref.startswith(("/", "~"))
                            or "\\" in ref or any(ord(c) < 32 for c in ref)):
                        continue
                    # Permit ../ at the start of a handoff link. Never collapse a
                    # named intermediate component (it could be a link or mount).
                    parts = Path(ref).parts
                    if ".." in parts[parts.count(".."):]:
                        continue
                    target = resolve(rel, ref)
                except ValueError:
                    continue
                # A former delivery section remains historical through all its subheadings.
                context = prefix + m[1]
                suffix = re.split(r"[|·。；;，,\[]", line[m.end():m.end()+64], 1)[0]
                if OLD.search(heading) or OLD.search(context) or OLD.search(suffix) or inactive(target):
                    rank.historical.add(key(target))
                    continue
                hints[target].setdefault(role, n)
                if FINAL.search(heading) or FINAL.search(context):
                    strong.add(target)
    candidates = strong | {p for p, by in hints.items() if len(by) == 2}
    if not candidates:
        return None, dict(mode="none", count=0)
    rank.delivery = set()  # Never fall back to another ZIP after a conflict or failed check.
    if len(candidates) != 1:
        return None, dict(mode="conflict", count=len(candidates))
    target, = candidates
    sources = [dict(kind=role, line=n) for role, n in sorted(hints[target].items())]
    return target, dict(mode="automatic", count=1, sources=sources)
