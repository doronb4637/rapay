"""
Put the repo root on `sys.path` so `import core...` resolves, and nothing else.

Modelled on `gsim/core_gateway/bootstrap.py`, and for the same reason: `core` is
an ordinary package rooted at the REPO ROOT (`core/__init__.py`), and its own
internal imports are absolute through it (`from core.IRS.irs_parser import ...`).
So it is the repo root that has to be importable, **not** `core/` itself --
putting `core/` on the path as well is what gives the process two `IRS` module
objects, a failure that is silent rather than an ImportError (see
`core/IRS/_alias.py`).

Every other module in this package imports this one first, with a `# noqa: F401`
marker, so the ordering cannot be lost to an import sorter.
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
