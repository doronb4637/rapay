"""
Where a variable lives: `global` per link, `local` per run, `trigger` read-only.

`global` is shared by every use case on one link and mutated from several run
threads at once, so it is lock-guarded. It is per LINK -- the directory it is
configured in -- rather than per simulated unit: the sample config calls it
"unit-wide persistent state" but files it under the peer, and the peer is the
honest scope. Cross-peer state would be a separate `unit.` scope, which nothing
has needed yet.

`trigger` is the message that started the run, exposed as an ordinary scope so any
step can read it. That is what makes `<Process>` optional rather than boilerplate:
it is needed only to ASSERT the trigger or hoist a field of it into `global`.
"""
from __future__ import annotations

import threading
from typing import Any

from ..core_gateway.fieldpath import ABSENT, resolve_path
from ..errors import RunError
from .arrivals import Arrival

#: An `<Variable>` declared with no `value`. Distinct from `None`, which IRS uses
#: for a legitimately unset enum with no `0` member.
UNSET = object()


class GlobalRegistry:
    """One link's shared, persistent variables."""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._lock = threading.RLock()
        self._values: dict[str, Any] = dict(initial or {})

    def get(self, name: str) -> Any:
        with self._lock:
            if name not in self._values:
                raise RunError(f"no global variable named {name!r}")
            return self._values[name]

    def set(self, name: str, value: Any) -> None:
        with self._lock:
            self._values[name] = value

    def set_in(self, name: str, key: Any, value: Any) -> None:
        """`global.flagStatus[alert] = 1` -- read-modify-write under one lock."""
        with self._lock:
            container = self._values.get(name)
            if not isinstance(container, dict):
                raise RunError(
                    f"global.{name} is {type(container).__name__}, not a dict, "
                    f"so it cannot be indexed")
            container[key] = value

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._values)

    def __contains__(self, name: str) -> bool:
        with self._lock:
            return name in self._values


class Scopes:
    """One run's view: its own locals, the link's globals, its trigger message."""

    def __init__(self, globals_: GlobalRegistry, locals_: dict[str, Any] | None = None,
                 trigger: Arrival | None = None) -> None:
        self.globals = globals_
        self.locals: dict[str, Any] = dict(locals_ or {})
        self.trigger = trigger

    """ Reading """
    def lookup(self, scope: str, parts: tuple[str, ...], shown_as: str) -> Any:
        if scope == "local":
            return self._local(parts, shown_as)
        if scope == "global":
            return self._global(parts, shown_as)
        if scope == "trigger":
            return self._trigger(parts, shown_as)
        raise RunError(f"unknown scope in {shown_as}")

    def _local(self, parts: tuple[str, ...], shown_as: str) -> Any:
        name, rest = parts[0], parts[1:]
        if name not in self.locals:
            raise RunError(f"{shown_as}: no local variable named {name!r}")
        return self._descend(self.locals[name], rest, shown_as)

    def _global(self, parts: tuple[str, ...], shown_as: str) -> Any:
        return self._descend(self.globals.get(parts[0]), parts[1:], shown_as)

    def _trigger(self, parts: tuple[str, ...], shown_as: str) -> Any:
        if self.trigger is None:
            raise RunError(
                f"{shown_as}: this use case has no triggering message -- "
                f"`trigger.` is only readable in one started by <Trigger message=...>")
        found = resolve_path(self.trigger.payload, parts)
        if found is ABSENT:
            raise RunError(
                f"{shown_as}: {self.trigger.name} has no field "
                f"{'.'.join(parts)!r}")
        return found

    @staticmethod
    def _descend(value: Any, parts: tuple[str, ...], shown_as: str) -> Any:
        for part in parts:
            if not isinstance(value, dict) or part not in value:
                raise RunError(f"{shown_as}: {part!r} is not a member of it")
            value = value[part]
        return value

    def subscript(self, container: Any, key: Any, shown_as: str) -> Any:
        """`global.flagStatus[local.RequestedFlag]`.

        Dictionary keys are enum member NAMES -- `<Pair key="alert" .../>` -- and an
        index resolved from a message field arrives as one too, because `to_dict()`
        spells enums that way. So a numeric key is tried as a string as well before
        giving up, rather than failing on a difference the author cannot see.
        """
        if isinstance(container, dict):
            if key in container:
                return container[key]
            if str(key) in container:
                return container[str(key)]
            raise RunError(
                f"{shown_as}: no key {key!r} -- has {sorted(container)}")
        if isinstance(container, (list, tuple)):
            try:
                return container[int(key)]
            except (ValueError, TypeError, IndexError):
                raise RunError(f"{shown_as}: {key!r} is not a valid index") from None
        raise RunError(f"{shown_as}: {type(container).__name__} cannot be indexed")

    """ Writing -- only `local` and `global` are writable """
    def assign(self, scope: str, parts: tuple[str, ...], index: Any, value: Any,
               shown_as: str) -> None:
        if scope == "trigger":
            raise RunError(f"{shown_as}: the trigger message is read-only")
        if len(parts) != 1 and index is None:
            raise RunError(
                f"{shown_as}: only a whole variable or one of its keys may be "
                f"assigned, not a nested path")
        name = parts[0]
        if scope == "global":
            if index is None:
                self.globals.set(name, value)
            else:
                self.globals.set_in(name, index, value)
            return
        if scope != "local":
            raise RunError(f"{shown_as}: unknown scope")
        if index is None:
            self.locals[name] = value
            return
        container = self.locals.get(name)
        if not isinstance(container, dict):
            raise RunError(f"{shown_as}: local.{name} is not a dict")
        container[index] = value
