"""
Where a variable lives: `global` per unit, `local` per run, `trigger` read-only.

`global` is the simulated unit's state, shared by the use cases of every peer and
mutated from several run threads at once, so it is lock-guarded. It is per UNIT
because a physical unit has one mode, angle or fault state however many peers it
talks to; `GlobalRegistry.xml` therefore sits beside `connection.json`.

Code outside the engine (GSim's unit panel) reads it with `snapshot()`, writes it
with `set_external()` -- the only path that type-checks, because a value typed into
a UI is external input -- and hears every change through `on_change`.

`trigger` is the message that started the run, exposed as an ordinary scope so any
step can read it. That is what makes `<Process>` optional rather than boilerplate:
it is needed only to ASSERT the trigger or hoist a field of it into `global`.
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Callable

from ..core_gateway.fieldpath import ABSENT, resolve_path
from ..errors import RunError
from .arrivals import Arrival

#: An `<Variable>` declared with no `value`. Distinct from `None`, which IRS uses
#: for a legitimately unset enum with no `0` member.
UNSET = object()


#: Python types a value from outside may have, per declared variable type. `bool`
#: is excluded from the numbers explicitly: it is an `int` subclass, and a toggle
#: wired to a numeric variable is a caller bug, not a 1.
_EXTERNAL_TYPES: dict[str, tuple[type, ...]] = {
    "int": (int,), "float": (int, float), "bool": (bool,),
    "string": (str,), "enum": (str,), "struct": (dict,),
}


class GlobalRegistry:
    """One unit's shared, persistent variables -- its state, across every peer."""

    def __init__(self, initial: dict[str, Any] | None = None,
                 types: dict[str, str] | None = None,
                 enums: dict[str, str] | None = None,
                 struct_names: dict[str, str] | None = None,
                 limits: dict[str, tuple[float | None, float | None]] | None = None) -> None:
        self._lock = threading.RLock()
        self._values: dict[str, Any] = dict(initial or {})
        #: Each variable's declared type from `GlobalRegistry.xml`; checks `set_external`.
        self.types: dict[str, str] = dict(types or {})
        #: `enum` variable -> the ICD enum it names (`enum="E_Flag"`).
        self.enums: dict[str, str] = dict(enums or {})
        #: `struct` variable -> the ICD struct or message it names (`struct="S_Point"`).
        self.struct_names: dict[str, str] = dict(struct_names or {})
        #: `enum` variable -> that ICD enum's member names, filled in by `load_unit`
        #: once the structures are loaded. A dropdown's choices.
        self.choices: dict[str, tuple[str, ...]] = {}
        #: `struct` variable -> its ICD struct or message (`schema.StructLayout`),
        #: filled in by `load_unit`. Checks `set_external`; a `<Struct>` control's fields.
        self.structs: dict[str, Any] = {}
        #: `(min, max)` an outside write must fall in, either may be None. Keyed by
        #: path: `"speed"` for a number variable, `"detection.distance"` for a struct field.
        self.limits: dict[str, tuple[float | None, float | None]] = dict(limits or {})
        #: Called with `(name, new value)` after every change, from whichever thread
        #: made it (a run, the scheduler, or the caller of `set_external`). Outside
        #: the lock, so it may read the registry; it must return quickly.
        self.on_change: Callable[[str, Any], None] | None = None

    def get(self, name: str) -> Any:
        with self._lock:
            if name not in self._values:
                raise RunError(f"no global variable named {name!r}")
            return self._values[name]

    def set(self, name: str, value: Any) -> None:
        with self._lock:
            self._values[name] = value
        self._changed(name)

    def set_in(self, name: str, key: Any, value: Any) -> None:
        """`global.flagStatus[alert] = 1` -- read-modify-write under one lock."""
        with self._lock:
            container = self._values.get(name)
            if not isinstance(container, dict):
                raise RunError(
                    f"global.{name} is {type(container).__name__}, not a dict, "
                    f"so it cannot be indexed")
            container[key] = value
        self._changed(name)

    def set_external(self, name: str, value: Any) -> None:
        """Set a variable from outside the engine -- a slider, a dropdown, a script.

        The value must already be the variable's declared type: `int`, `float` (an
        int is accepted), `bool`, `string`, for `enum` a member NAME of its ICD
        enum -- names, because that is how every message spells an enum -- and for
        `struct` a dict shaped like its struct's `to_dict()`, which is stored
        complete (missing fields at their defaults). A number, or a struct field,
        must also fall inside its `min=`/`max=` (`limits`). Use cases
        see it from their next read on; a periodic send picks it up on its next tick.

        Raises:
            KeyError: no variable of that name is declared in `GlobalRegistry.xml`.
            TypeError: the value is the wrong type, or the variable is a dict or
                list, which have no single value to set.
            ValueError: an enum value that is not a member of its ICD enum, a
                struct value IRS cannot encode, or a number outside its limits.
        """
        if name not in self.types:
            raise KeyError(f"no global variable named {name!r} -- declared: "
                           f"{', '.join(sorted(self.types)) or '(none)'}")
        declared = self.types[name]
        allowed = _EXTERNAL_TYPES.get(declared)
        if allowed is None:
            raise TypeError(f"global.{name} is a {declared}; only int, float, bool, "
                            f"string, enum and struct variables can be set from outside")
        bool_for_number = isinstance(value, bool) and bool not in allowed
        if bool_for_number or not isinstance(value, allowed):
            raise TypeError(f"global.{name} is declared {declared}; got "
                            f"{type(value).__name__} {value!r}")
        members = self.choices.get(name)
        if members is not None and value not in members:
            raise ValueError(f"global.{name}: {value!r} is not a member of "
                             f"{self.enums[name]} -- has {', '.join(members)}")
        if declared == "struct":
            value = self.structs[name].normalize(value)
        self._check_limits(name, value)
        self.set(name, float(value) if declared == "float" else value)

    def _check_limits(self, name: str, value: Any) -> None:
        for path, (low, high) in self.limits.items():
            if path != name and not path.startswith(f"{name}."):
                continue
            number = resolve_path(value, tuple(path.split(".")[1:]))
            if (low is not None and number < low) or (high is not None and number > high):
                raise ValueError(f"global.{path}: {number} is outside "
                                 f"{_shown(low)}..{_shown(high)}")

    def _changed(self, name: str) -> None:
        if self.on_change is not None:
            # A copy, so a listener holding a dict cannot race a later `set_in`.
            self.on_change(name, copy.deepcopy(self.get(name)))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._values)

    def __contains__(self, name: str) -> bool:
        with self._lock:
            return name in self._values


def _shown(bound: float | None) -> str:
    """A limit as written: `10000`, not `10000.0`; an open end as nothing."""
    return "" if bound is None else f"{bound:g}"


class Scopes:
    """One run's view: its own locals, the unit's globals, its trigger message."""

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
