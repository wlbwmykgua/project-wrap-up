"""Read-only duplicate hints. No on-disk hash cache, no file-removal decisions."""
from collections import Counter, defaultdict
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
from inventory import Scan, command, fingerprint

HEAD = 4096


@contextmanager
def verified(scan, rel, expected):
    """Refuse replaced paths, links or newly created nested checkouts."""
    fd = os.open(scan.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = Path(rel).parts
        for name in parts[:-1]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            try:
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise OSError("Nested repository detected")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=fd), "rb", buffering=0) as f:
            if fingerprint(os.fstat(f.fileno())) != expected:
                raise OSError("File changed before reading")
            yield f
            if (fingerprint(os.fstat(f.fileno())) != expected or
                    fingerprint(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)) != expected):
                raise OSError("File changed while reading")
    finally:
        os.close(fd)


def duplicates(scan: Scan):
    by_size = defaultdict(list)
    for rel, fp in scan.walk(dedup=True):
        if fp[2] > 0:
            by_size[fp[2]].append((rel, fp))
        else:
            scan.skipped["empty"] += 1
    # Unexamined aliases may be private or outside the project.
    aliases = Counter(primary for primary, _ in scan.hardlinks)
    stats = dict(prefix_reads=0, full_hashes=0, reused_prefixes=0)
    groups = []
    scan.report("查重", force=True)
    for size, rows in by_size.items():
        candidates = [(rel, fp) for rel, fp in rows if 1 + aliases[rel] == fp[-1]]
        if len(candidates) != len(rows):
            scan.skipped["unexamined_hardlink"] += len(rows) - len(candidates)
        if len(candidates) < 2:
            continue
        prefixes, complete = defaultdict(list), defaultdict(list)
        for rel, fp in candidates:
            try:
                with verified(scan, rel, fp) as f:
                    block = f.read(min(size, HEAD))
                    if len(block) != min(size, HEAD):
                        raise OSError("Short prefix read")
                sha = hashlib.sha256(block)
                stats["prefix_reads"] += 1
                scan.bytes_read += len(block)
                scan.report("查重")
                if size <= HEAD:
                    # The prefix is the full digest. Never re-open small files for hashing.
                    complete[sha.hexdigest()].append(rel)
                    stats["full_hashes"] += 1
                else:
                    prefixes[sha.digest()].append((rel, fp, sha))
            except OSError as exc:
                scan.errors.append({"path": rel, "reason": str(exc)})
        for subset in prefixes.values():
            if len(subset) < 2:
                continue
            for rel, fp, sha in subset:
                try:
                    # Reuse in-memory state only after rechecking all metadata, including ctime.
                    with verified(scan, rel, fp) as f:
                        f.seek(HEAD)
                        for block in iter(lambda: f.read(1024 * 1024), b""):
                            sha.update(block)
                            scan.bytes_read += len(block)
                            scan.report("查重")
                        if f.tell() != size:
                            raise OSError("Short file read")
                    stats["reused_prefixes"] += 1
                    stats["full_hashes"] += 1
                    complete[sha.hexdigest()].append(rel)
                except OSError as exc:
                    scan.errors.append({"path": rel, "reason": str(exc)})
        for sha, paths in complete.items():
            if len(paths) > 1:
                groups.append(dict(sha256=sha, bytes=size, count=len(paths), paths=paths[:scan.limit]))
    groups.sort(key=lambda g: -g["bytes"] * (g["count"] - 1))
    return dict(scan.common(), group_count=len(groups), groups=groups[:scan.limit],
                hash_stats=dict(stats, bytes_read=scan.bytes_read))


if __name__ == "__main__":
    command(__doc__, duplicates)
