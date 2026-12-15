"""
The legal field paths of a message class.

The binder checks every field a use case names against this. Nothing inside an
array is addressable; `unreachable_because` names the array that blocks a path.
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Iterator

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.IRS.bitfields import BitField
from core.IRS.buffers import BinaryWriter
from core.IRS.constants import Floats
from core.IRS.core import ArrayField, Structure
from core.IRS.fields import BaseField, EnumField, Field

from .payloads import _prepare

__all__ = ["Target", "message_targets", "field_at", "unreachable_because", "find_enums",
           "FormField", "form_fields", "StructLayout", "find_structs"]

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
    """One field object -> (kind, enum class)."""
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
        enum_map = type(field).__enum_map__
        for bit_name, _shift, _bits in type(field)._fields_:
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


@dataclass(frozen=True, slots=True)
class FormField:
    """One field of a struct or message, as a panel's `<Struct>` control draws it.

    `kind` is `int`, `float`, `enum` (with `choices`), `struct` (with `fields`;
    a bitfield is one too, one field per bit) or `readonly` (an array).
    `minimum` / `maximum` are a number field's `<Limit>` from `GlobalRegistry.xml`.
    """
    name: str
    kind: str
    choices: tuple[str, ...] = ()
    fields: tuple[FormField, ...] = ()
    minimum: float | None = None
    maximum: float | None = None


def form_fields(struct_class: type) -> tuple[FormField, ...]:
    """The fields of a `Structure` or `Message` class, nested, in wire order."""
    return tuple(_form_field(field) for field in struct_class._fields_)


def _form_field(field: BaseField) -> FormField:
    name = field._name
    if isinstance(field, ArrayField):
        return FormField(name, "readonly")
    if isinstance(field, BitField):
        enum_map = type(field).__enum_map__
        bits = []
        for bit_name, _shift, _bits in type(field)._fields_:
            bit_enum = enum_map.get(bit_name)
            bits.append(FormField(bit_name, "enum", tuple(m.name for m in bit_enum))
                        if bit_enum else FormField(bit_name, "int"))
        return FormField(name, "struct", fields=tuple(bits))
    if isinstance(field, Structure):
        return FormField(name, "struct", fields=form_fields(type(field)))
    if isinstance(field, EnumField):
        return FormField(name, "enum", tuple(member.name for member in field.enum_class))
    if isinstance(field, Field):
        return FormField(name, "float" if field.packer.format[-1] in Floats else "int")
    return FormField(name, "readonly")


@dataclass(frozen=True, slots=True)
class StructLayout:
    """The ICD struct or message a `type="struct"` global holds, as a `to_dict()`."""
    struct_class: type
    fields: tuple[FormField, ...]

    def default(self) -> dict[str, Any]:
        """Every field at IRS's own default (`fill()`)."""
        return self.struct_class().fill().to_dict()

    def normalize(self, value: dict[str, Any]) -> dict[str, Any]:
        """`value` built, filled and encoded once, then read back as a `to_dict()`.

        Raises:
            ValueError: IRS refuses it -- not an enum member, out of the field's range.
        """
        try:
            built = self.struct_class.from_dict(
                _prepare(self.struct_class._fields_, value)).fill()
            built.to_bytes(BinaryWriter())
        # What IRS raises for a bad value: an unknown enum name, a bad enum number, a range.
        except (KeyError, ValueError, struct.error) as exc:
            raise ValueError(f"{self.struct_class.__name__}: {exc}") from None
        return built.to_dict()


def find_structs(namespaces: Iterable[str], name: str) -> list[type]:
    """Every distinct `Structure` or `Message` class called `name` in these modules."""
    found: dict[int, type] = {}
    for namespace in namespaces:
        candidate = vars(sys.modules[namespace]).get(name)
        if isinstance(candidate, type) and issubclass(candidate, Structure):
            found[id(candidate)] = candidate
    return list(found.values())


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
