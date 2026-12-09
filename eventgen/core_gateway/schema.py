"""
What a message class actually contains -- the legal set of field paths.

The loader validates every `match` / `assert` / `set` / payload field name against
this, which is stronger than the XSD can be: field names are data-dependent, so the
schema has to permit any element there, and the only thing that knows `GeneralFlag`
has `Flag` and `value` (and NOT `status`, which every use case in the sample config
addresses) is the message class itself.

The `isinstance` ladder mirrors `gsim/core_gateway/schema.py`'s `describe_field`,
including its order: `ArrayField` first, then `BitField`, then `Structure`, then
`EnumField`, then `Field` -- because `Structure` and `BitField` are both `BaseField`
subclasses and would swallow the later branches.

**Nothing inside an array is addressable.** A dotted path cannot name one of 35
elements, and silently taking the first would be a lie the author could not see.
The array itself is a legal target (comparing a whole list is a meaningful
question); its contents are not, and `unreachable_because` says so by name.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Iterator

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.IRS.bitfields import BitField
from core.IRS.core import ArrayField, Structure
from core.IRS.fields import BaseField, EnumField, Field

__all__ = ["Target", "message_targets", "field_at", "unreachable_because", "find_enums"]

#: Kinds that carry a single decoded value, so a `match` / `assert` / `<If>` can put
#: one on the side of an operator. A struct, a whole bitfield or an array cannot.
_COMPARABLE = frozenset({"scalar", "enum"})


@dataclass(frozen=True, slots=True)
class Target:
    """One addressable field of one message."""
    path: str
    kind: str                       # scalar | enum | struct | bitfield | array | unsupported
    enum_class: type | None = None
    comparable: bool = False        # may sit beside an operator

    @property
    def is_enum(self) -> bool:
        return self.kind == "enum"

    def enum_names(self) -> tuple[str, ...]:
        if self.enum_class is None:
            return ()
        return tuple(member.name for member in self.enum_class)


def _kind_of(field: BaseField) -> tuple[str, type | None]:
    """One field object -> (kind, enum class). Ladder order is load-bearing."""
    if isinstance(field, ArrayField):
        return "array", None
    if isinstance(field, BitField):
        return "bitfield", None
    if isinstance(field, Structure):
        return "struct", None
    if isinstance(field, EnumField):
        return "enum", field.enum_class
    if isinstance(field, Field):
        return "scalar", None
    return "unsupported", None


def _walk(field: BaseField, path: str) -> Iterator[Target]:
    kind, enum_class = _kind_of(field)
    yield Target(path=path, kind=kind, enum_class=enum_class,
                 comparable=kind in _COMPARABLE)

    if kind == "struct":
        for sub in type(field)._fields_:
            yield from _walk(sub, f"{path}.{sub._name}")
        return

    if kind == "bitfield":
        # `BitField.to_dict` emits one key per BIT, enum bits as member names, so
        # `Area.fr` resolves even though the bitfield itself is one packed integer.
        enum_map = getattr(type(field), "__enum_map__", {}) or {}
        for entry in getattr(type(field), "_fields_", ()):
            bit_name = entry[0] if isinstance(entry, tuple) else entry
            bit_enum = enum_map.get(bit_name)
            yield Target(path=f"{path}.{bit_name}",
                         kind="enum" if bit_enum else "scalar",
                         enum_class=bit_enum, comparable=True)
        return

    # An array stops the walk. See the module docstring.


def message_targets(message_class: type) -> dict[str, Target]:
    """Every path a `match` / `assert` / `set` may name on this message."""
    targets: dict[str, Target] = {}
    for field in message_class._fields_:
        for target in _walk(field, field._name):
            targets.setdefault(target.path, target)
    return targets


def unreachable_because(message_class: type, path: str) -> str | None:
    """The enclosing array that makes `path` unaddressable, if that is why.

    Turns "unknown field Areas.fr" into "Areas is an array; nothing inside one can
    be addressed" -- the difference between a typo and a rule of the language.
    """
    targets = message_targets(message_class)
    parts = path.split(".")
    for depth in range(1, len(parts)):
        prefix = ".".join(parts[:depth])
        found = targets.get(prefix)
        if found is not None and found.kind == "array":
            return prefix
    return None


def field_at(message_class: type, parts: tuple[str, ...]) -> BaseField | None:
    """The field object a nested `<Payload>` element tree names, or None.

    Payload elements nest (`<Header><Id value="1"/></Header>`), so this walks the
    real `_fields_` rather than a flattened path set -- and it DOES descend into an
    array's item type, because a payload legitimately builds array elements.
    """
    current: Any = message_class
    for name in parts:
        fields = getattr(current, "_fields_", None)
        if fields is None:
            fields = getattr(type(current), "_fields_", None)
        if not fields:
            return None
        found = next((f for f in fields
                      if isinstance(f, BaseField) and f._name == name), None)
        if found is None:
            return None
        current = found.baseType if isinstance(found, ArrayField) else found
    return current if isinstance(current, BaseField) else None


def find_enums(namespaces: Iterable[str], name: str) -> list[type[Enum]]:
    """Every distinct `Enum` class called `name` in these loaded structures modules.

    A `GlobalRegistry.xml` variable names its ICD enum (`enum="E_Flag"`) so a
    dropdown's choices come from the ICD and cannot drift from it. One class
    imported into several modules counts once; two different classes with one name
    are returned separately so the caller can refuse to guess.
    """
    found: dict[int, type[Enum]] = {}
    for namespace in namespaces:
        candidate = vars(sys.modules[namespace]).get(name)
        if isinstance(candidate, type) and issubclass(candidate, Enum):
            found[id(candidate)] = candidate
    return list(found.values())
