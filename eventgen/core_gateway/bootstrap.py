"""
Puts the repo root, not `core/`, on `sys.path` so `import core` works.

Every module in this package imports it first (marked `# noqa: F401`), so an
import sorter cannot move it below a `core` import.
"""

import sys
from pathlib import Path

#: <repo-root>/core -- eventgen/ is a sibling of core/, so two parents up from here.
CORE_ROOT = Path(__file__).resolve().parent.parent.parent / "core"
REPO_ROOT = CORE_ROOT.parent


def ensure_core_importable() -> Path:
    """Put the repo root on `sys.path` once. Returns `CORE_ROOT`, for diagnostics."""
    if not CORE_ROOT.is_dir():
        raise RuntimeError(
            f"core package not found at {CORE_ROOT}. eventgen expects to live "
            f"beside it, as <repo-root>/eventgen next to <repo-root>/core."
        )
    repo_root_str = str(REPO_ROOT)
    if repo_root_str not in sys.path:
        sys.path.insert(0, repo_root_str)
    return CORE_ROOT


ensure_core_importable()
