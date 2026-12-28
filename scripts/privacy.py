"""Classify existing filename signals. No file access or permission decisions."""
from collections import Counter
import re

from inventory import PRIVATE

LABELS = {"identity": "个人身份信息", "technical_cache": "技术缓存误报（疑似）", "credential": "潜在凭据风险"}
# Keep the same detection boundary as v2.3. Classification must not relax it.
IDENTITY = re.compile(r"@|\d{10,}|简历|身份证|学号|手机号|护照")
CREDENTIAL = re.compile(r"[?=&]|(?:^|[ ._-])(?:sk-|gh[pousr]_|github_pat_|eyJ|AKIA)|[a-zA-Z0-9]{32,}")
PERSONAL = re.compile(IDENTITY.pattern + "|" + CREDENTIAL.pattern)

MODEL = re.compile(r"(?:bge|bert|roberta|llama|transformers?|tokenizer|embeddings?)(?:[-_ .].*)?")
TOKENS = re.compile(r"(?:(?:train|test|input|query|corpus)[_-])?tokens\.(?:npz|npy)")
DIGEST = re.compile(r"[0-9a-f]{32,64}")


def private(rel):
    return any(PRIVATE.search(part) or PERSONAL.search(part)
               for part in rel.replace("\\", "/").split("/"))


def cache_marker(parts):
    """Only discount the exact cache component. Every other component is still tested."""
    names = [p.casefold() for p in parts]
    leaf = names[-1]
    if (len(names) >= 3 and TOKENS.fullmatch(leaf)
            and any(p in ("cache", "caches", "缓存") for p in names[-3:-1])
            and any(MODEL.fullmatch(p) for p in names[-3:-1])):
        return len(parts)-1, "model_tokens"
    # pip wheel caches use hash shards followed by a digest directory.
    if (len(names) >= 7 and names[-7:-5] == ["pip", "wheels"]
            and all(re.fullmatch(r"[0-9a-f]{2}", p) for p in names[-5:-2])
            and DIGEST.fullmatch(names[-2]) and not names[-2].isdigit()):
        # Other filenames here still need independent review. The pip
        # digest must not mask a personal identifier in a child name.
        known = leaf == "origin.json" or leaf.endswith(".whl")
        return len(parts)-2, "pip_wheel" if known else None
    return None, None


def classify(rel):
    """One reason per flagged path. Unexplained strings require review, never clearance."""
    parts = rel.replace("\\", "/").rstrip("/").split("/")
    marker, cache = cache_marker(parts)
    remaining = [p for i, p in enumerate(parts) if i != marker]
    if any(PRIVATE.search(p) for p in remaining):
        if any(re.search(r"(?:^|[._ -])auth(?:[._ -]|$)", p, re.I) for p in remaining):
            return "credential", "authentication"
        if any(re.search(r"(?:^|[._ -])env(?:[._ -]|$)", p, re.I) for p in remaining):
            return "credential", "environment"
        return "credential", "credential_keyword"
    if any(CREDENTIAL.search(p) for p in remaining):
        return "credential", "opaque_or_token_like"
    if any(IDENTITY.search(p) for p in remaining):
        numbered = any(re.search(r"\d{10,}", p) for p in remaining)
        return "identity", "numbered_path" if numbered else "personal_marker"
    if cache:
        return "technical_cache", cache
    return "credential", "unclassified_name"


class Privacy:
    def __init__(self):
        self.local = {kind: Counter() for kind in LABELS}
        self.archives = Counter()

    def record(self, rel):
        kind, reason = classify(rel)
        self.local[kind][reason] += 1

    def counts(self):
        return {k: sum(v.values()) for k, v in self.local.items()}

    def data(self):
        return dict(labels=LABELS, name_signals_only=True, counts=self.counts(),
                    reasons=self.local, archive_counts={k: self.archives[k] for k in LABELS})

    def report(self, add):
        # Warning counts measure groups. The per-category counts measure files.
        for kind, n in self.counts().items():
            if n:
                level = "ignore" if kind == "technical_cache" else "review"
                add("privacy", "issue", "name_signals_only", category=kind, candidates=n,
                    decision=(level, "privacy_" + kind))
        add("privacy", "unverified", "content_not_audited")
