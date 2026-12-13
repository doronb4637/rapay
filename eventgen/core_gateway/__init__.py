"""
The only package in eventgen that imports `core`. The rest of eventgen reaches
`core` only through this package's modules, and each of them imports `bootstrap` first.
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
