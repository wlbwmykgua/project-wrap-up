"""Path policy, stable fingerprints, and private per-plan receipts."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import unicodedata

from inventory import fingerprint, folder_kind, PRIVATE

BLOCKED = {".git", ".svn", ".hg", ".codex", ".claude", ".agents", ".trash",
           ".ssh", ".gnupg", ".aws", ".config", ".github", ".gitignore",
           "agents.md", "claude.md", ".npmrc", ".netrc", "credentials.json",
           "id_rsa", "id_ed25519", ".gitmodules", ".gitattributes"}
DATA_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", ".next", ".nuxt", ".turbo", "dist", "build"}
EXPECTED_ERRORS = (ValueError, OSError, RuntimeError, subprocess.SubprocessError)


def check(ok, why):
    if not ok:
        raise ValueError(why)


def emit(data):
    print(json.dumps(data, ensure_ascii=False))


def cli(main):
    try:
        main()
    except EXPECTED_ERRORS as exc:
        emit({"error": str(exc)})
        raise SystemExit(2)


def key(name):
    return unicodedata.normalize("NFC", str(name)).casefold()


def project(path):
    given = Path(path).expanduser()
    check(not given.is_symlink(), "Specify the actual project path")
    root = given.resolve(strict=True)
    home = Path.home().resolve()
    protected = [home, home / "Desktop", home / "Documents", home / "Downloads",
                 home / "Documents/闲聊", home / "Library", home / "Documents/GitHub",
                 Path("/Users"), Path("/Volumes"), Path("/private/tmp")]
    check(root.is_dir() and root != root.parent and key(root) not in map(key, protected),
          "Choose one specific project")
    check(not any(key(p) in BLOCKED for p in root.parts), "Restricted project path")
    return root


def identity(path):
    st = path.lstat()
    return [st.st_dev, st.st_ino]


def exists(p):
    return os.path.lexists(p)


def sensitive(name, dependency=False):
    n = key(name)
    if not dependency and PRIVATE.search(n) and n != ".venv":
        return True
    return (n in BLOCKED or n in (".env", ".envrc") or n.startswith(".env.") or
            n.endswith((".p12", ".key", ".pem", ".keychain-db", ".pfx", ".kdbx")))


def safe(root, rel, mkdir=False):
    """Check every component, including the leaf. No symlinks even if they point inside."""
    check(isinstance(rel, str) and rel and all(ord(c) >= 32 for c in rel), "Invalid path")
    parts = rel.split("/")
    check(all(p not in ("", ".", "..") and not sensitive(p) for p in parts), "Unsafe path: " + rel)
    path = root
    device = root.stat().st_dev
    for i, part in enumerate(parts):
        path /= part
        if mkdir and i < len(parts)-1 and not exists(path):
            path.mkdir(mode=0o755)
        if exists(path):
            st = path.lstat()
            check(not stat.S_ISLNK(st.st_mode) and st.st_dev == device, "Link or mount: " + rel)
            if stat.S_ISDIR(st.st_mode):
                check(not exists(path / ".git"), "Nested repository: " + rel)
            else:
                check(i == len(parts)-1 and stat.S_ISREG(st.st_mode), "Not a regular file: " + rel)
    return path


def git_index(root):
    """Read the index only. Refuse ambiguous worktrees rather than treating them as untracked."""
    near = next((p for p in (root, *root.parents) if exists(p / ".git")), None)
    if near is None:
        return set()
    check(not (near / ".git").is_symlink(), "Git metadata is a link")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def paths(*args):
        result = subprocess.run(["/usr/bin/git", "-C", str(root), "-c", "core.fsmonitor=false",
                                 "-c", "core.hooksPath=/dev/null", *args, "-z", "--", "."],
                                env=env, timeout=25, check=True, stdin=subprocess.DEVNULL,
                                capture_output=True)
        return {key(os.fsdecode(n)) for n in result.stdout.split(b"\0") if n}
    tracked = paths("ls-files", "--cached") | paths(
        "diff", "--cached", "--relative", "--name-only", "--no-renames",
        "--no-ext-diff", "--no-textconv", "--diff-filter=D")
    # A trailing slash denotes a directory containing indexed files.
    return tracked | {str(p) + "/" for f in tracked for p in Path(f).parents}


def untracked(tracked, rel):
    name = key(rel)
    check(name not in tracked and not any(key(p) in tracked for p in Path(rel).parents)
          and (name + "/") not in tracked,
          "Tracked path: " + rel)


def snapshot(path, directory=False, *, relocatable=False, cleanup=None):
    """Digest contents, relative names and identities. Internal links are never followed."""
    base = path.lstat()
    digest = hashlib.sha256()
    count = total = 0

    dependency = key(path.name) in ("node_modules", "venv", ".venv")

    def visit(item, rel):
        nonlocal count, total
        st = item.lstat()
        check(st.st_dev == base.st_dev, "Volume boundary")
        digest.update(json.dumps([rel, st.st_mode, st.st_ino, st.st_mtime_ns]).encode()+b"\n")
        if stat.S_ISDIR(st.st_mode):
            check(directory, "Only individual files allowed here")
            if cleanup or relocatable:
                kind = folder_kind(item.name)
                if kind == "environment" or exists(item / "pyvenv.cfg"):
                    check(cleanup == "environment", "Nested environment needs separate review")
                if kind == "build_review":
                    check(cleanup in ("build", "environment"), "Nested build needs separate review")
            for child in sorted(item.iterdir()):
                # Disposable tools create their own .gitignore files (not project rules).
                local_ignore = (key(child.name) == ".gitignore" and
                                stat.S_ISREG(child.lstat().st_mode))
                if relocatable:
                    check(not local_ignore and key(child.name) not in DATA_DIRS,
                          "Cannot relocate an environment, build or Git rules")
                check(local_ignore or not sensitive(child.name, dependency),
                      "Protected content inside folder: " + child.name)
                visit(child, rel + "/" + child.name)
        elif stat.S_ISREG(st.st_mode):
            check(st.st_nlink == 1, "Hard-linked file: " + str(item))
            with os.fdopen(os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                check(fingerprint(os.fstat(f.fileno())) == fingerprint(st), "Changed before read")
                h = hashlib.sha256()
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
                digest.update(h.digest())
            total += st.st_size
            count += 1
        elif rel and stat.S_ISLNK(st.st_mode):
            check(not relocatable, "Linked directory contents cannot be relocated automatically")
            digest.update(os.fsencode(os.readlink(item))+b"\0")
            count += 1
        else:
            raise ValueError("Unsafe file type: " + str(item))
        check(fingerprint(st) == fingerprint(item.lstat()), "Changed during inspection: " + str(item))

    visit(path, "")
    return dict(identity=[base.st_dev, base.st_ino], digest=digest.hexdigest(),
                bytes=total, files=count, directory=stat.S_ISDIR(base.st_mode))


def matches(path, original):
    return (exists(path) and identity(path) == original["identity"]
            and snapshot(path, original["directory"]) == original)


def recheck(root, rel, previous):
    path = safe(root, rel)
    check(fingerprint(path.lstat()) == previous, "Source changed immediately before moving")
    return path


def state(root):
    default = Path.home() / "Library/Application Support/project-wrap-up"
    folder = Path(os.environ.get("PWU_STATE_DIR", default)).expanduser()
    check(folder.is_absolute() and not folder.is_symlink(), "Invalid receipt directory")
    folder = folder.resolve()
    check(root != folder and root not in folder.parents and folder not in root.parents,
          "Keep receipts outside the project")
    return folder


def private(folder):
    st = folder.lstat()
    check(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077,
          "Expected a private receipt directory: " + str(folder))


def save(root, plan):
    base = state(root)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(base)
    data = json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()
    run = hashlib.sha256(data).hexdigest()[:20]
    folder = base / run
    folder.mkdir(mode=0o700)
    with (folder / "plan.json").open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    (folder / "events.jsonl").touch(mode=0o600, exist_ok=False)
    return run


@contextlib.contextmanager
def opened(root, run, write=False):
    check(re.fullmatch("[0-9a-f]{20}", run), "Invalid plan ID")
    base = state(root)
    folder = base / run
    private(base)
    private(folder)
    file = folder / "plan.json"
    events = folder / "events.jsonl"
    check(not file.is_symlink() and not events.is_symlink(), "Invalid receipt")
    with events.open("r+" if write else "r") as f:
        fcntl.flock(f, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        data = file.read_bytes()
        check(hashlib.sha256(data).hexdigest()[:20] == run, "Plan has changed")
        plan = json.loads(data)
        check(str(root) == plan["root"] and identity(root) == plan["identity"], "Project mismatch")
        last = {}
        for line in f:
            check(line.endswith("\n"), "Interrupted log write. Inspect receipt manually.")
            row = json.loads(line)
            check(isinstance(row, dict) and isinstance(row.get("id"), int)
                  and 1 <= row["id"] <= len(plan["actions"])
                  and row.get("status") in {"pending", "done", "restoring", "restored"}
                  and isinstance(row.get("target"), str), "Invalid event record")
            last[row["id"]] = row

        def record(i, status, target):
            row = dict(id=i, status=status, target=str(target), time=time.time())
            f.seek(0, os.SEEK_END)
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())
            last[i] = row

        yield plan, last, record


def protected_errors(root, plan):
    errors = []
    for rel, original in plan["protect"].items():
        try:
            check(matches(safe(root, rel), original), "Missing or changed")
        except EXPECTED_ERRORS as exc:
            errors.append({"path": rel, "reason": str(exc)})
    return errors


def select(ids, valid):
    check(bool(re.fullmatch(r"\d{1,6}(-\d{1,6})?(,\d{1,6}(-\d{1,6})?)*", ids)),
          "Expected explicit IDs such as 2,4-7")
    items = set()
    for interval in ids.split(","):
        nums = list(map(int, interval.split("-")))
        check(nums[0] <= nums[-1] <= max(valid or {0}), "Invalid ID range")
        items.update(range(nums[0], nums[-1]+1))
    check(items and items <= valid, "IDs outside the allowed set")
    return items
