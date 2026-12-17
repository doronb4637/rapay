"""PostToolUse: syntax-check edited .py files, check import boundaries, and flag what the Stop hook must rebuild/retest."""
import json
import pathlib
import py_compile
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOOKS = ROOT / ".claude" / "hooks"

# (folder, pattern) pairs copied from the import-boundary greps in CLAUDE.md.
BOUNDARIES = [
    ("core/IRS", re.compile(r"^(from|import) core\.(annotations|connections|tools)", re.M)),
    ("core/IRS/Structures", re.compile(r"core\.IRS")),
    ("core/DDS", re.compile(r"^(from|import) core\.(annotations|connections|tools|IRS)", re.M)),
]

event = json.load(sys.stdin)
raw = event.get("tool_input", {}).get("file_path", "")
if not raw:
    sys.exit(0)
path = pathlib.Path(raw).resolve()
try:
    rel = path.relative_to(ROOT).as_posix()
except ValueError:
    sys.exit(0)

if rel.startswith("gsim/web/") and not re.search(r"/(ui_dist|node_modules)/", rel):
    (HOOKS / ".web-dirty").touch()

if path.suffix != ".py":
    sys.exit(0)

if rel.startswith(("core/", "gsim/", "eventgen/")):
    (HOOKS / ".py-dirty").touch()

problems = []
try:
    py_compile.compile(str(path), doraise=True)
except py_compile.PyCompileError as error:
    problems.append(f"Syntax error:\n{error.msg}")

if rel.startswith(("core/IRS/", "core/DDS/")):
    for folder, pattern in BOUNDARIES:
        for file in (ROOT / folder).rglob("*.py"):
            text = file.read_text(encoding="utf-8", errors="replace")
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"Import boundary ({folder}): {file.relative_to(ROOT).as_posix()}:{line}")

if problems:
    print("\n".join(problems), file=sys.stderr)
    sys.exit(2)
