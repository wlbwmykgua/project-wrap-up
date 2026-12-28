"""Run all synthetic checks in an ephemeral workspace with a simulated Trash."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"

# Batch cases install their own constrained move/trash mock before loading the CLI.
# For every other test the native adapter is unavailable, even from child processes.
BLOCK_NATIVE = """
def unavailable(*args, **kwargs):
    raise AssertionError("Native file operations are disabled during tests")

move_exclusive = trash = copy_extras = unavailable
"""


def run(root):
    scripts = root / "project-wrap-up" / "scripts"
    scripts.mkdir(parents=True)
    for file in SCRIPTS.iterdir():
        if file.suffix in {".py", ".html"} and file.name != "mac_files.py":
            shutil.copyfile(file, scripts / file.name)
    (scripts / "mac_files.py").write_text(BLOCK_NATIVE)

    cases = sorted(TESTS.glob("case_*.py"))
    scenarios = sorted(TESTS.glob("scenario_*.py"))
    if not cases or not scenarios:
        raise RuntimeError("Missing test modules")
    for file in cases + scenarios:
        shutil.copyfile(file, root / file.name)

    home = root / "home"
    home.mkdir()
    env = {
        "PATH": os.defpath,
        "HOME": str(home),
        "TMPDIR": str(root),
        "PWU_STATE_DIR": str(root / "state"),
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
    }

    def check(*argv):
        subprocess.run(
            [sys.executable, "-B", "-s", *argv],
            check=True,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
        )

    check("-m", "unittest", "-q", *(file.stem for file in cases))
    for script in scenarios:
        check(script.name)
    print(f"Passed {len(scenarios)} end-to-end scenarios.")


if __name__ == "__main__":
    if not os.access("/usr/bin/git", os.X_OK):
        raise SystemExit("Local Git is required at /usr/bin/git.")
    # On macOS, TMPDIR typically resolves under /private/var. Exact-file
    # checks intentionally reject "private" anywhere in a path. Give the
    # fixtures an ordinary parent without bypassing any production guard.
    parent = None
    if sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches"
        parent = cache if cache.is_dir() else Path.home()
    with tempfile.TemporaryDirectory(dir=parent, prefix="pwu-checks-") as sandbox:
        run(Path(sandbox).resolve())
