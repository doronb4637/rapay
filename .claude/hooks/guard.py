"""PreToolUse: refuse edits to generated DDS files and shell commands that run a bare Python."""
import json
import re
import sys

GENERATED = ("/core/DDS/pyIdl/", "/core/DDS/Interfaces/")
# A bare interpreter at command position (start, after ; & | ( or env assignments); venv paths have a / before them.
BARE_PYTHON = re.compile(r"(^|[;&|(\n])\s*([A-Za-z_]+=\S*\s+)*(python3?|py)(\.exe)?(\s|$)")

event = json.load(sys.stdin)
tool_input = event.get("tool_input", {})

path = (tool_input.get("file_path") or tool_input.get("notebook_path") or "").replace("\\", "/")
if any(folder in path for folder in GENERATED):
    print(f"Blocked: {path} is generated (pyIdl / DDS Interfaces) and dropped in unchanged. Regenerate it instead.", file=sys.stderr)
    sys.exit(2)

if BARE_PYTHON.search(tool_input.get("command", "")):
    print("Blocked: bare `python`. Use .venv3.10/Scripts/python.exe (or .venv/Scripts/python.exe).", file=sys.stderr)
    sys.exit(2)
