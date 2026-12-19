"""Stop: once per turn, rebuild gsim/web and run the fast pytest suite if their files changed; failures go back to Claude."""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOOKS = ROOT / ".claude" / "hooks"
PYTHON = ROOT / ".venv3.10" / "Scripts" / "python.exe"


def run(marker, command, label):
    """Run `command` if `marker` exists; return its tail on failure."""
    flag = HOOKS / marker
    if not flag.exists():
        return None
    flag.unlink()  # Cleared first so a failure is reported once, never looped on.
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, errors="replace", shell=isinstance(command, str))
    if result.returncode == 0:
        return None
    tail = "\n".join((result.stdout + result.stderr).splitlines()[-50:])
    return f"{label} failed:\n{tail}"


failures = [
    run(".web-dirty", "npm --prefix gsim/web run build", "gsim/web build"),
    run(".py-dirty", [str(PYTHON), "-m", "pytest", "-q", "-m", "not slow", "-p", "no:cacheprovider"], "pytest (not slow)"),
]
failures = [failure for failure in failures if failure]
if failures:
    print("\n\n".join(failures), file=sys.stderr)
    sys.exit(2)
