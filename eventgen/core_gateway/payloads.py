"""
A `<Payload>` -> a real IRS message, ready to encode.

**Adapted from `gsim/core_gateway/payloads.py`**, which discovered these rules by
running the encoder rather than reading it. eventgen may not import gsim, so this
is a second copy; a change to one is a change to both.

**IRS's own `fill()` owns absence.** Every field nobody set gets its safe default at
any depth, recursively, from the field objects themselves. What is left here is only
what IRS neither can nor should decide:

1. **Blanks.** `<Flag value=""/>` is not "unset" to anything in IRS -- it reaches
   `struct.pack` and raises `required argument is not an integer`. Dropping it lets
   `fill()` treat the field as absent, which is what the author meant.

2. **Fixed-array size.** A `[Data, 9]` given 3 items is a short frame, and
   `ArrayField.to_bytes` rejects it outright. Pad and truncate instead.

3. **Counted-array lengths.** `ArrayField.to_bytes` never writes the count and
   `from_bytes` reads exactly `getattr(instance, count_field)` items, so a
   disagreement raises nothing on send -- the receiver simply mis-parses. The count
   is therefore DERIVED from the list, never taken from the XML. It cannot be fixed
   in IRS: `to_bytes(writer, value)` has no access to the sibling that holds it.

**Always `from_dict(...).fill()`, never the constructor.** Verified against the real
encoder: `GetGeneralFlag(Flag="ON")` stores the member-NAME string and only fails
four frames later inside `struct.pack`, while `from_dict({"Flag": "ON"})` resolves it
to the member. The constructor path looks equivalent and is not.

An enum with no `0` member is left explicitly unset (`None`) rather than guessed at;
`fill()` produces that and `EnumField.to_bytes` writes it as `0`.
"""
from __future__ import annotations

from typing import Any

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.IRS.bitfields import BitField
from core.IRS.core import ArrayField, Structure

from ..errors import RunError
from .registry import Route

__all__ = ["build_message"]


def build_message(route: Route, values: dict[str, Any] | None) -> Any:
    """One encodable IRS message for `route`, from a nested name -> value dict."""
    try:
        prepared = _prepare(route.message_class._fields_, values)
        return route.message_class.from_dict(prepared).fill()
    except RunError:
        raise
    except Exception as exc:
        raise RunError(f"could not build {route}: {exc}") from exc


def _blank(value: Any) -> Any:
    """`None` for anything left empty, so `fill()` owns it."""
    return None if value is None or value == "" else value


def _prepare(fields: tuple, data: dict[str, Any] | None) -> dict[str, Any]:
    """Walks `_fields_` -- the IRS field objects, not any schema of ours."""
    data = data or {}
    out: dict[str, Any] = {}

    for field in fields:
        value = _blank(data.get(field._name))
        if value is None:
            continue                       # absent -> fill() owns it
        out[field._name] = _prepare_value(field, value)

    # Second pass: a counted array's length lives in a SIBLING field, so it can only
    # be reconciled once every sibling has been walked. Always derived from the list
    # -- an array the payload omitted counts 0, whatever the payload said.
    for field in fields:
        if isinstance(field, ArrayField) and isinstance(field.length, str):
            out[field.length] = len(out.get(field._name, ()))

    return out


def _prepare_value(field: Any, value: Any) -> Any:
    """One field's value, which may itself be a struct / bitfield / array."""
    if isinstance(field, BitField):
        source = value if isinstance(value, dict) else {}
        # Absent and blank bits are dropped: `BitField.from_dict` starts from a
        # zeroed instance and assigns only what it is given.
        return {bit: val for bit, val in source.items() if _blank(val) is not None}

    if isinstance(field, Structure):
        return _prepare(type(field)._fields_, value if isinstance(value, dict) else {})

    if isinstance(field, ArrayField):
        items = list(value) if isinstance(value, (list, tuple)) else []
        if isinstance(field.length, int):
            items = items[:field.length]
            items += [None] * (field.length - len(items))
        prepared = []
        for item in items:
            # A blank ELEMENT needs the filler too, not just a missing one: an
            # element is a value in a list, so `fill()` has no absent slot to see.
            item = _blank(item)
            prepared.append(_prepare_value(
                field.baseType, _filler(field.baseType) if item is None else item))
        return prepared

    return value


def _filler(base_type: Any) -> Any:
    """One element for a fixed-length array the payload left short."""
    if isinstance(base_type, (Structure, BitField)):
        # An empty dict builds an empty instance, which `fill()` then completes --
        # rather than duplicating IRS's defaults for the element's own fields here.
        return {}
    return base_type.fill()
