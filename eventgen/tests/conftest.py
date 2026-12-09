"""
Shared fixtures. Importing a structures file IS the registration, so the modules
every test resolves names against are imported once, here, through the same
`tools.general.import_modules` the connection layer uses -- resolving them any
other way would key `IRS.REGISTRY` under a different namespace than the real
load path does, and the tests would then pass against a registry no running
connection ever sees.
"""
from __future__ import annotations

import pytest

from eventgen.core_gateway import bootstrap  # noqa: F401  -- before any `core` import

from core.tools.general import import_modules

#: Both peers of the Tiful <-> DTU link, and the transport suite's own layouts.
#: Derived from `bootstrap.CORE_ROOT`, never written out: a relative path would
#: depend on pytest's working directory and an absolute one on whose machine it is.
_STRUCTURES = bootstrap.CORE_ROOT / "IRS" / "Structures"
TIFUL_STRUCTURES = str(_STRUCTURES / "Tiful" / "tiful_to_dtu.py")
TEST_STRUCTURES = str(_STRUCTURES / "Test" / "test_messages.py")

TIFUL_UNIT = 0x01
DTU_UNIT = 0x02


@pytest.fixture(scope="session")
def tiful_namespace() -> str:
    """The namespace `tiful_to_dtu.py` registers under."""
    return import_modules(TIFUL_STRUCTURES)[0]


@pytest.fixture(scope="session")
def test_namespace() -> str:
    """The namespace `test_messages.py` registers under."""
    return import_modules(TEST_STRUCTURES)[0]
