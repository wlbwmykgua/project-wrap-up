"""Classify individual findings using project roles and independently checked targets."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import PurePosixPath as P
import re

from engine import key

LABELS = {"fix": "需要修复", "review": "建议检查", "ignore": "可以忽略"}
DELIVERY = {"最终交付", "正式交付", "交付包", "定稿", "deliverables", "final", "release"}
STAGING = {"修改区", "打包区", "打包工作区", "打包暂存", "临时打包", "staging", "stage",
           "tmp", "temp", "package_staging", "packaging", "临时目录"}
HISTORY = re.compile(r"历史|历次版本|版本记录|归档|备份|旧稿|旧版|草稿|^(?:archive[s]?|backup|old|drafts?)$", re.I)
GUIDE = re.compile(r"^(?:复现(?:说明|指南|入口|步骤)?|重现说明|reproduc(?:e|ibility|tion)|quickstart|getting[-_]started)$", re.I)
UPSTREAM = re.compile(r"(^|[-_])(?:upstream|third[-_]?party|vendored|vendor|第三方|上游快照)($|[-_])", re.I)
COPY = re.compile(r"(^|[-_])(?:reproduction|rerun|复现副本|校验副本)$", re.I)


def part(x):
    return re.sub(r"^\d+[-_ ]+", "", key(x))


def important(rel, declared):
    """An explicit role always wins, including files inside a staging tree."""
    path = P(rel)
    dirs = [part(p) for p in path.parts[:-1]]
    name = key(path.stem)
    if key(rel) in declared or any(d in DELIVERY for d in dirs):
        return True
    if not dirs and name in {"readme", "index", "项目首页", "项目总结", "项目导航", "项目入口"}:
        return True
    if any(HISTORY.search(d) for d in dirs):
        return False
    if GUIDE.fullmatch(name) or (name == "readme" and dirs and GUIDE.fullmatch(dirs[-1])):
        return True
    return name in {"项目总结", "提交清单与交接", "项目交接", "项目交接说明"}


def text_id(text):
    return hashlib.sha256(text.replace("\r\n", "\n").replace("\r", "\n").encode()).digest()


def proof_index(paths, read):
    """Only compare hashes. Never open paths supplied by a manifest."""
    frozen, copies = defaultdict(set), defaultdict(set)
    for path in sorted(paths)[:24]:
        try:
            doc = json.loads(read(path))
            if not isinstance(doc, dict):
                continue
            for field in ("original_files", "protected_files", "files"):
                entries = doc.get(field)
                if isinstance(entries, dict):
                    for rel, row in entries.items():
                        if isinstance(row, dict) and type(row.get("bytes")) is int and isinstance(row.get("sha256"), str):
                            frozen[rel].add((row["bytes"], row["sha256"]))
            rows = doc.get("file_comparisons")
            if doc.get("passed") is True and isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict) or row.get("identical") is not True:
                        continue
                    name, digest = row.get("file"), row.get("original_sha256")
                    if isinstance(name, str) and isinstance(digest, str) and digest == row.get("rerun_sha256"):
                        copies[str(P(path).parent / name)].add(digest)
        except (OSError, ValueError, RuntimeError, RecursionError, OverflowError):
            continue
    return frozen, copies


def snapshot_asset(ref, image):
    bits = P(ref)
    if bits.is_absolute() or ".." in bits.parts or len(bits.parts) < 2:
        return False
    if image and key(bits.parts[0]) in {"assets", "images", "figures", "docs"}:
        return key(bits.suffix) in {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp"}
    return (key(bits.parts[0]) in {"docs", "slides"} and key(bits.suffix) == ".pdf"
            and bool(re.search("slide|intro|poster|overview|演示|介绍|簡介|简介", bits.stem, re.I)))


class Priorities:
    def __init__(self, declared):
        self.declared = {key(s) for s in declared}
        self.active = set()
        self.delivery = None
        self.historical = set()
        self.packages = defaultdict(list)
        self.frozen, self.copies = {}, {}
        self.counts = dict.fromkeys(LABELS, 0)
        self.areas = defaultdict(Counter)
        self.reasons = defaultdict(Counter)
        self.examples = {k: [] for k in LABELS}

    def primary(self, rel):
        name = key(rel)
        if name.endswith(".zip"):
            if self.delivery is not None:
                return rel in self.delivery
            if name in self.historical:
                return False
        return name in self.active or important(rel, self.declared)

    def general(self, area, rel, reason):
        if area in {"deliverable", "entry"}:
            return "fix", "required_file"
        if area in {"archive", "archive_links"} and self.primary(rel):
            if reason != "private_name_in_archive_no_content_read":
                return "fix", "delivery_archive"
        if area == "version" and reason == "missing_selected_member" and self.primary(rel):
            return "fix", "required_member"
        return "review", {"delivery":"conflicting_delivery_links", "privacy":"name_signal", "version":"check_versions",
                          "archive_links":"unconfirmed_archive"}.get(area, "confirm_context")

    def link(self, rel, raw_digest, normalized, ref, image, original_ok):
        if self.primary(rel):
            return "fix", "active_document"
        path = P(rel)
        dirs = path.parts[:-1]
        # A loose packaging fragment can only be excused by an identical delivered
        # document whose relative target was checked inside its archive.
        for i, folder in enumerate(dirs):
            if part(folder) not in STAGING:
                continue
            names = (rel, "/".join(path.parts[i+1:]))
            evidence = [s for name in names for s in self.packages.get((normalized, name), ())]
            if evidence:
                if all(ref in eligible for eligible in evidence):
                    return "ignore", "verified_package_copy"
                return "review", "package_target_unconfirmed"
        if dirs and COPY.search(dirs[-1]):
            original = str(path.parent.parent / path.name)
            if (self.copies.get(original) == {raw_digest[1]} and original_ok(original, ref)):
                return "ignore", "verified_rerun_copy"
            return "review", "unconfirmed_rerun"
        if any(UPSTREAM.search(d) for d in dirs):
            if (key(path.stem) == "readme" and self.frozen.get(rel) == {raw_digest}
                    and snapshot_asset(ref, image)):
                return "ignore", "frozen_upstream_media"
            return "review", "unconfirmed_upstream_resource"
        if any(HISTORY.search(d) for d in path.parts):
            return "review", "historical_document"
        return "review", "confirm_context"

    def record(self, area, row, decision):
        level, why = decision
        self.counts[level] += 1
        self.areas[area][level] += 1
        self.reasons[level][why] += 1
        row.update(priority=level, basis=why)
        examples = self.examples[level]
        if len(examples) < 4:
            examples.append(row)
        elif self.reasons[level][why] == 1:
            # Keep different explanations visible even after many repeats.
            for i in range(len(examples)-1, 0, -1):
                if any(prev["basis"] == examples[i]["basis"] for prev in examples[:i]):
                    examples[i] = row
                    break

    def data(self):
        return dict(labels=LABELS, counts=self.counts, by_area=dict(self.areas),
                    reasons=dict(self.reasons), samples=self.examples)
