"""
The entire surface area of eventgen's dependency on `core`.

Everything above this package -- `eventgen/usecase/`, `eventgen/engine/`,
`eventgen/session.py`, `eventgen/__main__.py` -- talks only to the names re-exported
here and never imports `connections`, `IRS` or `tools` directly. That is what makes
the isolation grep in `eventgen/CLAUDE.md` meaningful rather than aspirational:

    grep -rn "^from core\\|^import core\\|^from IRS\\|^import IRS" eventgen --include=*.py \\
        | grep -v core_gateway
    # must print nothing except eventgen/tests/, which drives core directly on purpose

`bootstrap` is imported first and by every module in here, because it is what puts the
repo root on `sys.path` so `import core...` resolves at all.

Module responsibilities:

  bootstrap   repo root on sys.path (must precede every `core` import)
  registry    per-(peer, direction) message NAME -> route; what replaces OPCODE_MAP.xml
  schema      message class -> the legal field paths, and why an array ends the walk
  payloads    a <Payload> -> a built IRS message
  fieldpath   dotted-path resolve/assign, the operator table, the enum rule
  timing      sleep_until / high_resolution_clock / wall_time
  link        LinkSpec (parsed, no sockets) and Link (live)
  dispatch    the ONE handle_on_receive per (peer, opcode)
"""
from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.connections import ConnectionManager, Unit

from .dispatch import Dispatcher, TriggerSink
from .fieldpath import (
    ABSENT, EQUALITY_OPERATORS, OPERATORS, Comparison, assign_path, resolve_path,
)
from .link import Link, LinkSpec, Peer, read_connection_config
from .payloads import build_message
from .registry import (
    IRSAmbiguousError, IRSDataError, IRSNotFoundError, LinkMessages, MessageIndex, Route,
)
from .schema import Target, field_at, message_targets, unreachable_because
from .timing import TIMER_TICK_SECONDS, high_resolution_clock, sleep_until, wall_time

__all__ = [
    # core, re-exported so nothing above this package imports it
    "ConnectionManager", "Unit",
    # links
    "Link", "LinkSpec", "Peer", "read_connection_config",
    # messages
    "LinkMessages", "MessageIndex", "Route", "build_message",
    "Target", "field_at", "message_targets", "unreachable_because",
    # values
    "ABSENT", "OPERATORS", "EQUALITY_OPERATORS", "Comparison",
    "resolve_path", "assign_path",
    # delivery and pacing
    "Dispatcher", "TriggerSink",
    "sleep_until", "high_resolution_clock", "wall_time", "TIMER_TICK_SECONDS",
    # core's own error types, so the layers above can catch them without importing core
    "IRSAmbiguousError", "IRSDataError", "IRSNotFoundError",
]
