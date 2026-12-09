"""
A unit folder hosted in GSim: Event Gen's runtime behind an ordinary GSim connection.

A unit folder (`connection.json`, `GlobalRegistry.xml`, optional `Panel.xml`, one
directory of use cases per peer) is loaded by `eventgen.session` exactly as
`python -m eventgen run` loads it. The core connection it builds is the record's
`unit`, so the sidebar, Messages, Compose and the console treat it like any other
connection. Three things differ, all decided in `runtime.py`:

* **Event Gen owns every receive route.** Core allows one owner per route, and the
  use cases need all of them, so GSim installs no receive or connect handlers on a
  unit connection; traffic reaches the console through `LinkRuntime.on_traffic`.
* **GSim behaviours are refused** on it: the unit's behaviour is its use cases.
* **Start and stop go through the `LinkRuntime`**, which installs and releases the
  Event Gen handlers around the transport.

This module is the only one in GSim that imports `eventgen` (besides `timing`, which
GSim shares with it so one process holds one copy of the process-wide clock knobs).
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Any

from eventgen.engine.state import UNSET
from eventgen.errors import ConfigError
from eventgen.session import UnitConfig, build_runtime, load_unit

#: Finished runs kept per unit for the panel. The console holds the traffic; this
#: is only the pass/fail list, so a short window is enough.
RUN_HISTORY = 50


def load_unit_dir(unit_dir: str) -> UnitConfig:
    """Parse and check a unit folder, opening nothing.

    Raises:
        ValueError: the folder does not load. The message lists every fault Event
            Gen found, the same list `python -m eventgen validate` prints.
    """
    path = Path(unit_dir)
    try:
        return load_unit(path.parent, path.name)
    except ConfigError as exc:
        raise ValueError(f"unit folder {path} does not load:\n{exc}") from None


class UnitHost:
    """One unit folder, loaded, bound to a core connection, and not yet started.

    Built by `GSimRuntime.create` for a config of the form `{"unit_dir": path}`.
    `connection_key` is the name the connection is registered under in core's
    `ConnectionManager`, which refuses any name it has seen, so it must be fresh.

    Raises:
        ValueError: the folder does not load (see `load_unit_dir`).
    """

    def __init__(self, unit_dir: str, connection_key: str, manager: Any) -> None:
        self.unit_dir = Path(unit_dir)
        self.config = load_unit_dir(unit_dir)
        try:
            self.runtime = build_runtime(self.config, manager, connection_key)
        except ConfigError as exc:
            raise ValueError(f"unit folder {self.unit_dir} does not load:\n{exc}") from None
        self.runs: deque[dict[str, Any]] = deque(maxlen=RUN_HISTORY)

    @property
    def connection(self) -> dict[str, Any]:
        """The unit's `connection.json`, for the sidebar's protocol and side."""
        return self.config.connection

    def view(self) -> dict[str, Any]:
        """Everything the unit panel draws: controls, current state, the manual use
        cases it can start, and the latest finished runs (newest last)."""
        state = self.runtime.globals.snapshot()
        return {
            "unit_dir": str(self.unit_dir),
            "panel": asdict(self.config.panel),
            # A variable declared without a starting value has none yet.
            "state": {name: None if value is UNSET else value for name, value in state.items()},
            "manual": self.runtime.manual_use_cases(),
            "runs": list(self.runs),
        }

    def run(self, use_case: str) -> bool:
        """Start a manual use case on its own thread (`LinkRuntime.start_manual`).

        Raises:
            KeyError: the unit has no manual use case of that name.
        """
        try:
            return self.runtime.start_manual(use_case)
        except ConfigError as exc:
            raise KeyError(str(exc)) from None
