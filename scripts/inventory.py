"""Read-only, metadata-only inventory. Classifications are leads, not actions."""
import argparse
from collections import Counter, defaultdict
import heapq
from itertools import chain
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import unicodedata

KINDS = {
    "cache": {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
              ".cache", ".nyc_output", ".turbo"},
    "environment": {"node_modules", ".venv", "venv", ".conda", "site-packages",
                    "vendor", ".yarn", ".pnpm-store", ".tox", "__pypackages__"},
    "build_review": {"build", "dist", "target", ".next", ".nuxt", "coverage"},
    "temporary_review": {"tmp", "temp", "scratch", "临时文件"},
}
PRIVATE = re.compile(
    r"(^|[._ -])(id_(rsa|ed25519|dsa|ecdsa)|envrc|passwd|netrc|npmrc|pypirc|kube|gpg|"
    r"auth|ssh|aws|gnupg|env|credentials?|secrets?|passwords?|tokens?|api[_-]?key|"
    r"private[_-]?key|cookies?|keychain|private|pem|der|pfx|p12|key|ovpn|kdbx|"
    r"keyring|access[_-]?key|gpg|pgp|cert|crt|ppk|passphrase|htpasswd|"
    r"keystore|jks|mobileprovision)([._ -]|$)|密钥|密码|私钥|隐私", re.I)
LIMIT = 12


def command(description, run):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("root", type=Path)
    parser.add_argument("--all", action="store_true", help="Show all results instead of samples")
    parser.add_argument("--progress", action="store_true", help="Report progress on stderr")
    args = parser.parse_args()
    try:
        path = args.root.expanduser()
        if path.is_symlink():
            raise ValueError("Supply the real project directory, not a symbolic link")
        root = path.resolve(strict=True)
        if (not root.is_dir() or root.parent == root or root == Path.home().resolve()
                or root in (Path.home() / "Documents", Path.home() / "Desktop",
                            Path.home() / "Documents/闲聊", Path.home() / "Documents/GitHub")
                or any(p.casefold() in {".git", ".trash", ".ssh", ".gnupg", ".aws"} for p in root.parts)):
            raise ValueError("Expected a specific project directory")
        scan = Scan(root, args.all, args.progress)
        scan.report("扫描", force=True)
        result = run(scan)
        scan.report("完成", force=True)
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(2)
    stream = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    print(stream.encode("utf-8", "backslashreplace").decode("utf-8"))


def folder_kind(name):
    return next((k for k, names in KINDS.items() if name.casefold() in names), None)


def fingerprint(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink)


class Scan:
    def __init__(self, root, full, progress=False):
        self.root, self.limit = root, None if full else LIMIT
        self.skipped = Counter()
        self.errors = []
        self.hardlinks = []
        self.progress, self.next_update = progress, 0
        self.visited = self.bytes_read = 0
        self.environments = {}
        self.environment = None
        self.on_directory = self.on_revision = None

    def report(self, phase, force=False):
        if self.progress and (force or time.monotonic() >= self.next_update):
            self.next_update = time.monotonic() + 2
            print(f"{phase}　已盘点 {self.visited} 个文件，查重读取 {self.bytes_read} 字节",
                  file=sys.stderr, flush=True)

    def common(self):
        return {"root": str(self.root), "skipped": self.skipped,
                "errors": self.errors[:self.limit], "error_count": len(self.errors),
                "hardlinks": self.hardlinks[:self.limit], "hardlink_count": len(self.hardlinks)}

    def walk(self, dedup=False, *, skip_environment=False):
        """Traverse a single volume, never descending links, repositories or metadata."""
        device = self.root.stat().st_dev
        seen = {}
        def error(exc):
            self.errors.append({"path": str(exc.filename), "reason": str(exc.strerror)})

        if dedup and (PRIVATE.search(self.root.name) or folder_kind(self.root.name) == "environment"):
            raise ValueError("Refusing to hash a private or dependency root")
        for directory, dirs, files, fd in os.fwalk(self.root, onerror=error, follow_symlinks=False):
            if self.on_directory is not None:
                self.on_directory(directory, fingerprint(os.fstat(fd)))
            parts = Path(directory).relative_to(self.root).parts
            if parts and any(n.casefold() == ".git" for n in chain(dirs, files)):
                dirs.clear()
                self.skipped["nested_repo"] += 1
                continue
            offset = "/".join(parts)
            prefix = offset + "/" if offset else ""
            self.environment = next((p for p in ("/".join(parts[:i]) for i in range(1, len(parts)+1))
                                     if p in self.environments), None)
            # pkg/ can also be source code. Only fold it when distribution metadata exists.
            if parts and not self.environment and ("pyvenv.cfg" in files or (
                    parts[-1] in {"pkg", "refpkg"} and
                    any(n.endswith((".dist-info", ".egg-info")) for n in dirs))):
                if dedup or skip_environment:
                    dirs.clear()
                    self.skipped["environment"] += 1
                    continue
                self.environment = offset
                self.environments[offset] = None
            descend = []
            dirs.sort()
            files.sort()
            for name in chain(dirs, files):
                rel = prefix + name
                if name.casefold() == ".git":
                    self.skipped["git"] += 1
                    continue
                if dedup and PRIVATE.search(name):
                    self.skipped["private"] += 1
                    continue
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except OSError as exc:
                    self.errors.append({"path": rel, "reason": str(exc.strerror)})
                    continue
                if stat.S_ISLNK(st.st_mode):
                    self.skipped["symlink"] += 1
                elif st.st_dev != device:
                    self.skipped["other_volume"] += 1
                elif stat.S_ISDIR(st.st_mode):
                    if not self.environment and folder_kind(name) == "environment":
                        if dedup or skip_environment:
                            self.skipped["environment"] += 1
                            continue
                        locks = {"node_modules": ("package-lock.json", "pnpm-lock.yaml", "yarn.lock"),
                                 ".venv": ("poetry.lock", "uv.lock", "Pipfile.lock"),
                                 "venv": ("poetry.lock", "uv.lock", "Pipfile.lock")}
                        self.environments[rel] = None
                        for lock in locks.get(name.casefold(), ()):
                            try:
                                if lock in files and stat.S_ISREG(os.stat(
                                        lock, dir_fd=fd, follow_symlinks=False).st_mode):
                                    self.environments[rel] = prefix + lock
                                    break
                            except OSError:
                                continue
                    descend.append(name)
                elif stat.S_ISREG(st.st_mode):
                    if st.st_nlink > 1:
                        if st.st_ino in seen:
                            self.hardlinks.append([seen[st.st_ino], rel])
                            continue
                        seen[st.st_ino] = rel
                    self.visited += 1
                    if not self.visited % 256:
                        self.report("扫描")
                    yield rel, fingerprint(st)
                else:
                    self.skipped["special"] += 1
            dirs[:] = descend


def git_status(scan):
    """A workspace can contain several projects. Limit status to the requested subtree."""
    near = next((d for d in (scan.root, *scan.root.parents) if os.path.lexists(d / ".git")), None)
    if near is None:
        return {"status":"no_local_repo"}
    meta = near / ".git"
    if meta.is_symlink() or not meta.is_dir():
        return {"status": "not_checked" if os.path.lexists(meta) else "no_local_repo"}
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    def git(*args):
        return subprocess.run(["/usr/bin/git", "--no-pager", "-C", str(scan.root),
                               "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                               "-c", "core.untrackedCache=false", *args],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=10, env=env, check=True).stdout
    try:
        if (meta / "config").is_symlink() or os.path.lexists(meta / "commondir"):
            return {"status": "not_checked"}
        keys = git("config", "--local", "--no-includes", "--name-only", "--list").lower()
        if any(k.startswith((b"filter.", b"include", b"core.worktree", b"extensions."))
               for k in keys.splitlines()):
            return {"status": "not_checked"}
        rows = git("status", "--porcelain=v1", "-z", "-b", "--no-renames",
                   "--ignore-submodules=all", "-unormal", "--", ".")
        branch, _, changes = rows.partition(b"\0")
        # Always keep Git output compact. Counts refer to porcelain rows, not file totals.
        counts, sample = Counter(), []
        for item in re.finditer(rb"([^\x00]{2}) [^\x00]*\x00", changes):
            counts[item[1].decode("ascii", "replace")] += 1
            if len(sample) < 5:
                name = item[0][3:-1].decode("utf-8", "replace")
                if not any(PRIVATE.search(p) or folder_kind(p) == "environment" for p in name.split("/")):
                    sample.append(item[0][:-1].decode("utf-8", "replace"))
        if getattr(scan, "on_revision", None) is not None:
            # --revs-only returns an empty line for an unborn branch.
            scan.on_revision(git("rev-parse", "--revs-only", "HEAD").strip())
        return {"status": "checked", "parent_repo": near != scan.root, "branch": branch.decode("utf-8", "replace"),
                "changes": changes.count(b"\0"), "counts": counts, "sample": sample}
    except (OSError, subprocess.SubprocessError):
        return {"status": "not_checked"}


def classify(rel):
    parts = Path(rel).parts
    for i, name in enumerate(parts[:-1]):
        kind = folder_kind(name)
        if kind:
            return kind, str(Path(*parts[:i + 1]))
    name = parts[-1].casefold()
    if name.endswith((".pyc", ".pyo")) or name == ".ds_store":
        return "cache", rel
    if name.endswith((".tmp", ".log", ".bak")) or name.startswith("~$"):
        return "temporary_review", rel
    return None


COST_BASIS = {
    "original": "原始数据、原稿或素材目录，来源可能不可重建",
    "paid_risk": "调用、响应或计费记录，重建可能再次付费且结果不同",
    "high_compute": "嵌入、向量、检查点或权重，重算可能昂贵或缺少来源",
    "download": "项目下载缓存，或同目录存在锁文件的依赖。需核对网络、来源与本地改动",
    "low_compute": "常见可再生缓存。清理前仍需确认源文件与环境可用",
    "uncertain": "仅凭现有路径和元数据无法确定重建成本，保留待核",
}


def cost(rel):
    parts = rel.casefold().split("/")
    folders, name = set(parts[:-1]), parts[-1]
    stem, ext = os.path.splitext(name)
    if stem in {"calls", "api_calls", "api_responses", "responses", "paid_calls", "调用记录"} and (
            ext in {".jsonl", ".json", ".csv", ".log", ".ndjson"}):
        return "paid_risk"
    if folders & {"raw", "originals", "raw_data", "原始数据", "原始素材", "原稿", "手改稿"}:
        return "original"
    if ext in {".safetensors", ".ckpt", ".gguf"} or (
            ext in {".npz", ".npy", ".pth", ".pt", ".bin", ".onnx"} and
            (folders & {"checkpoints", "embeddings", "weights", "model", "models"} or
             stem in {"embeddings", "vectors", "weights", "checkpoint", "neighbors", "tokens"})):
        return "high_compute"
    if "/pip/http-v2/" in ("/" + rel.casefold()) or "_cacache" in folders:
        return "download"
    if (ext in {".pyc", ".pyo"} and "__pycache__" in folders) or name == ".ds_store":
        return "low_compute"
    return "uncertain"


def inventory(scan, observe=None):
    # Each distinct inode contributes once to total bytes and exactly one cost group.
    entries, candidates, largest = [], {}, []
    costs, names = {}, {}
    files = total = 0
    for rel, fp in scan.walk():
        size = fp[2]
        total += size
        files += 1
        env = scan.environment
        if observe and not env:
            observe(rel)
        if scan.limit is None:
            entries.append({"path": rel, "bytes": size})
        if not env or scan.limit is None:
            heapq.heappush(largest, (size, rel))
            if len(largest) > LIMIT:
                heapq.heappop(largest)
            name = unicodedata.normalize("NFC", os.path.basename(rel).casefold())
            paths = names.setdefault(name, [])
            if scan.limit is None or len(paths) < scan.limit:
                paths.append(rel)
        hint = ("environment", env) if env else classify(rel)
        if hint:
            kind, path = hint
            if path not in candidates:
                item = candidates[path] = {"path": path, "kind": kind, "files": 0, "bytes": 0}
                if env and scan.environments[env]:
                    item["lockfile"] = scan.environments[env]
            item = candidates[path]
            item["files"] += 1
            item["bytes"] += size
        band = ("download" if scan.environments[env] else "uncertain") if env else cost(rel)
        if band not in costs:
            costs[band] = dict(kind=band, basis=COST_BASIS[band], files=0, bytes=0, examples=[])
        bucket = costs[band]
        bucket["files"] += 1
        bucket["bytes"] += size
        if len(bucket["examples"]) < 3 and (env or rel) not in bucket["examples"]:
            bucket["examples"].append(env or rel)
    repeated = [v for v in names.values() if len(v) > 1]
    result = dict(scan.common(), git=git_status(scan), files=files, bytes=total,
                  largest=[dict(path=p, bytes=b) for b, p in sorted(largest, reverse=True)],
                  candidates=sorted(candidates.values(), key=lambda x: -x["bytes"])[:scan.limit],
                  candidate_count=len(candidates), same_name_count=len(repeated),
                  same_names=repeated[:scan.limit],
                  cost_note="按元数据推测，仅供复核。每个文件只计一次逻辑大小，不能视为可释放空间。",
                  cost_groups=sorted(costs.values(), key=lambda g: -g["bytes"]))
    if scan.limit is None:
        result["entries"] = entries
    return result


if __name__ == "__main__":
    command(__doc__, inventory)
