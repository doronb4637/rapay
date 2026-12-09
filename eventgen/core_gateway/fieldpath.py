"""
Addressing one field inside a decoded message, and comparing it to a value.

**Ported from `gsim/core_gateway/fieldpath.py`.** eventgen may not import gsim (that
would be a new dependency edge in the repo graph), so this is a deliberate second
copy: a change to one is a change to both. The right long-term home is
`core/tools/`, which is a `core` change and needs asking first.

Three features ask the same question of the same shape, and this is the one place
that answers it:

  * a `<Receive>` deciding whether an arrival is the one it is waiting for (`match`)
  * an `assert` deciding whether the peer honoured the spec
  * an `<If expression="...">` branching on a value

Paths address the shape `to_dict()` actually produces, which was read out of the
codec rather than assumed (`core/IRS/fields.py`, `core.py`, `bitfields.py`):

    Field       -> the raw number                      full operator set
    EnumField   -> the MEMBER NAME string ("ON")       equality only
    Structure   -> a nested dict                       descend by path
    BitField    -> a nested dict of its BITS           bits are addressable
    ArrayField  -> a list                              not addressable, see below

**A path may not cross an array.** `Areas.fr` cannot name one of 35 elements, and
silently taking the first would be a lie the user could not see -- so `resolve_path`
refuses to index into a list and returns `ABSENT`. `schema.field_targets` is the
other half of that rule: it never offers such a path in the first place, so the
loader can reject one before the engine ever runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

#: "The field this path names is not in the payload." Distinct from `None`, which
#: is a legitimate decoded value (an enum with no `0` member).
ABSENT = object()


def _numeric(left: Any, right: Any) -> bool:
    """Are both sides orderable as numbers? Enum values arrive as member-name
    strings, so `<` on them would compare alphabetically and mean nothing."""
    return (isinstance(left, (int, float)) and not isinstance(left, bool)
            and isinstance(right, (int, float)) and not isinstance(right, bool))


#: Operator -> comparison. Ordering operators refuse non-numeric operands rather
#: than raising: a `match` predicate is evaluated on core's executor thread, and an
#: exception there would take out the decode path for the whole process over a typo.
OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "==": lambda left, right: left == right,
    "!=": lambda left, right: left != right,
    "<": lambda left, right: _numeric(left, right) and left < right,
    "<=": lambda left, right: _numeric(left, right) and left <= right,
    ">": lambda left, right: _numeric(left, right) and left > right,
    ">=": lambda left, right: _numeric(left, right) and left >= right,
}

#: The operators that mean anything against a member-name string. Enforced by the
#: loader, so a nonsense comparison fails where it is written rather than silently
#: never matching for the life of the run.
EQUALITY_OPERATORS: tuple[str, ...] = ("==", "!=")


def resolve_path(payload: Any, parts: tuple[str, ...]) -> Any:
    """Walk a dotted path into a `to_dict()` payload, or `ABSENT`."""
    cursor: Any = payload
    for part in parts:
        if not isinstance(cursor, dict) or part not in cursor:
            return ABSENT
        cursor = cursor[part]
    return cursor


def assign_path(payload: dict[str, Any], parts: tuple[str, ...], value: Any) -> None:
    """Write `value` at a dotted path, creating intermediate dicts as needed.

    A segment that already holds a non-dict is REPLACED by a dict rather than
    raising: the loader validates every target against the real schema before it can
    be stored, so reaching that branch means schema and payload already disagree,
    and raising here would do it on a thread that cannot report it usefully.
    """
    cursor: Any = payload
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


@dataclass(frozen=True)
class Comparison:
    """`<path> <op> <value>` against one decoded payload.

    `parts` is pre-split because this runs on the hot path -- once per inbound
    message per armed inbox, up to ~1000/s -- and should do no string work there.
    """
    path: str
    op: str
    value: Any
    parts: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parts", tuple(self.path.split(".")))

    def matches(self, payload: Any) -> bool:
        """An absent path never matches -- including under `!=`, which would
        otherwise report "not equal" for a field that is not there at all and make
        a typo look like a working condition."""
        current = resolve_path(payload, self.parts)
        if current is ABSENT:
            return False
        return OPERATORS[self.op](current, self.value)
