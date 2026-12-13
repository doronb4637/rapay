"""
Shared fixtures. Each structures file is loaded through the same
`tools.general.import_modules` the connection layer uses and turned into the
`Interface` a link would hold -- loading it any other way would give a second
module object, and the tests would pass against classes no connection ever sees.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from eventgen.core_gateway import bootstrap  # noqa: F401  -- before any `core` import

from core.IRS.irs_parser import Interface
from core.tools.general import import_modules

#: Both peers of the Tiful <-> DTU link, from the tests' own frozen copy of the ICD.
#: Derived from this file, never written out: a relative path would depend on
#: pytest's working directory and an absolute one on whose machine it is.
TIFUL_STRUCTURES = str(Path(__file__).resolve().parent / "icd" / "tiful_to_dtu.py")

TIFUL_UNIT = 0x01
DTU_UNIT = 0x02


@pytest.fixture(scope="session")
def tiful_interface() -> Interface:
    """The Tiful <-> DTU link's `Interface`, as `tiful_to_dtu.py` defines it."""
    return Interface.from_module(import_modules(TIFUL_STRUCTURES)[0])

