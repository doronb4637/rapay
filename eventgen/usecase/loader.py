"""
XML -> the model. Structure only; message names are resolved by `binder.py`.

Actions are ELEMENTS (`<Send>`, `<Receive>`, `<If>`) rather than
`<Step action="send">`, and a field is named by its own element
(`<Flag match="local.changedFlag"/>`) rather than by a `name=` attribute on a
generic `<Field>`. Both make the file shorter to read and let the XSD carry each
action's own required attributes.

Field names are data-dependent, so no schema can check them -- but the message class
can, and `binder.py` does. `<Field name="Header.Id" .../>` stays accepted as an
explicit spelling for the same thing, which is also the escape hatch if a field name
ever collides with a structural element.

`ElementTree` is the stdlib parser and the repo has no XML dependency; keeping it
that way is deliberate.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable

from ..errors import ConfigError
from ..engine.state import UNSET, GlobalRegistry
from . import model
from .expr import parse_expression, parse_value, references_in

#: Elements inside `<Sequence>` that are actions rather than field containers.
_STEPS = ("Send", "Receive", "Process", "If", "Set", "Wait", "StopPeriodic",
          "Log", "Terminate")

_TRUE = frozenset({"true", "1", "yes", "on"})


""" Entry points """
def load_use_case(path: Path) -> model.UseCase:
    """One `*.xml` use case file."""
    source = path.name
    root = _parse(path)
    if root.tag != "UseCase":
        raise ConfigError(f"root element is <{root.tag}>, expected <UseCase>", source)

    name = root.get("name") or path.stem
    sequence_element = root.find("Sequence")
    if sequence_element is None:
        raise ConfigError("no <Sequence> -- a use case with no steps does nothing",
                          source)

    variables = tuple(_variables(root.find("VariablesDefinition"), source))
    for variable in variables:
        if variable.limits:
            raise ConfigError(f"local.{variable.name}: min=, max= and <Limit> belong on a "
                              f"GlobalRegistry.xml variable, which a panel writes", source)
    return model.UseCase(
        name=name,
        trigger=_trigger(root, source),
        variables=variables,
        sequence=tuple(_steps(sequence_element, source)),
        source=source,
    )


def load_global_registry(path: Path) -> GlobalRegistry:
    """`GlobalRegistry.xml` -> the unit's state: starting values and declared types."""
    if not path.exists():
        return GlobalRegistry()
    variables = list(_variables(_parse(path), path.name))
    names = [variable.name for variable in variables]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        # Built into dicts below, where a second declaration would silently win.
        raise ConfigError(f"declared more than once: {', '.join(repeated)}", path.name)
    return GlobalRegistry({variable.name: materialise(variable) for variable in variables},
                          {variable.name: variable.type for variable in variables},
                          {variable.name: variable.enum for variable in variables
                           if variable.enum is not None},
                          {variable.name: variable.struct for variable in variables
                           if variable.struct is not None},
                          {".".join(filter(None, (variable.name, path))): (low, high)
                           for variable in variables for path, low, high in variable.limits})


def _parse(path: Path) -> ET.Element:
    try:
        return ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ConfigError(f"is not valid XML: {exc}", path.name) from None
    except OSError as exc:
        raise ConfigError(f"could not be read: {exc}", path.name) from None


""" Trigger """
def _trigger(root: ET.Element, source: str) -> model.Trigger:
    element = root.find("Trigger")
    if element is None:
        raise ConfigError(
            "no <Trigger> -- say what starts this use case: "
            '<Trigger message="X"/>, <Trigger onConnect="true"/> or '
            '<Trigger manual="true"/>', source)

    message = element.get("message")
    on_connect = _flag(element, "onConnect")
    manual = _flag(element, "manual")
    given = [name for name, value in
             (("message", bool(message)), ("onConnect", on_connect),
              ("manual", manual)) if value]
    if len(given) != 1:
        raise ConfigError(
            f"<Trigger> names {len(given)} of message/onConnect/manual "
            f"({', '.join(given) or 'none'}) -- it must name exactly one", source)

    concurrency = (element.get("concurrency") or "single").strip().lower()
    if concurrency not in model.CONCURRENCY:
        raise ConfigError(
            f"concurrency={concurrency!r} is not one of {', '.join(model.CONCURRENCY)}",
            source)
    return model.Trigger(
        message=message, on_connect=on_connect, manual=manual,
        concurrency=concurrency,
        limit=_int(element, "limit", 1, source),
        peer=element.get("peer"),
        op_code=_opcode(element, source),
    )


""" Variables """
def _variables(parent: ET.Element | None, source: str) -> Iterable[model.VariableDef]:
    if parent is None:
        return
    for element in parent.findall("Variable"):
        name = element.get("name")
        if not name:
            raise ConfigError("a <Variable> has no name", source)
        declared = (element.get("type") or "string").strip().lower()
        # An enum's readable spelling wins over its numeric one: `to_dict()` gives
        # member NAMES, so `repr="INITIALIZING"` is the value that will ever compare
        # equal to anything off the wire.
        raw = element.get("repr") if declared == "enum" and element.get("repr") \
            else element.get("value")
        # `of=` types the ENTRIES of a dict or list. Without it an entry's value is
        # inferred, because `<Pair key="ON" value="2"/>` plainly means the number 2
        # and defaulting it to the string "2" is a bug the author cannot see: it
        # reaches `struct.pack` several frames later as "required argument is not an
        # integer".
        of = (element.get("of") or "").strip().lower() or None
        yield model.VariableDef(
            name=name, type=declared, raw=raw,
            pairs=tuple(_pairs(element, source, of)),
            items=tuple(_items(element, source, of)),
            enum=(element.get("enum") or "").strip() or None,
            struct=(element.get("struct") or "").strip() or None,
            limits=tuple(_limits(element, name, source)),
        )


def _limits(element: ET.Element, name: str,
            source: str) -> Iterable[tuple[str, float | None, float | None]]:
    """`min=`/`max=` on the variable, then one `<Limit field=... min max>` per struct field."""
    if element.get("min") is not None or element.get("max") is not None:
        yield "", _decimal(element, "min", source), _decimal(element, "max", source)
    for limit in element.findall("Limit"):
        field = (limit.get("field") or "").strip()
        if not field:
            raise ConfigError(f"global.{name}: a <Limit> needs field= naming a field of "
                              f"its struct, e.g. field=\"source.North\"", source)
        yield field, _decimal(limit, "min", source), _decimal(limit, "max", source)


def _decimal(element: ET.Element, attribute: str, source: str) -> float | None:
    raw = element.get(attribute)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(
            f"<{element.tag}> {attribute}={raw!r} is not a number", source) from None


def _pairs(element: ET.Element, source: str,
           of: str | None = None) -> Iterable[tuple[str, Any]]:
    for pair in element.findall("Pair"):
        key = pair.get("key")
        if key is None:
            raise ConfigError("a <Pair> has no key", source)
        yield key, _nested(pair, source, of)


def _items(element: ET.Element, source: str,
           of: str | None = None) -> Iterable[Any]:
    for item in element.findall("Item"):
        yield _nested(item, source, of)


def _nested(element: ET.Element, source: str, of: str | None = None) -> Any:
    """A `<Pair>` / `<Item>` value, which may itself hold a dict or a list."""
    declared = (element.get("type") or "").strip().lower() or of
    if element.findall("Pair"):
        return {key: value for key, value in _pairs(element, source, of)}
    if element.findall("Item"):
        return [value for value in _items(element, source, of)]
    raw = element.get("repr") if declared == "enum" and element.get("repr") \
        else element.get("value")
    if declared:
        return _coerce(raw, declared, source)
    return UNSET if raw is None else _infer(raw.strip())


def _infer(text: str) -> Any:
    """An untyped entry value: a number if it plainly is one, else the text.

    Only reached for a `<Pair>` / `<Item>` carrying neither its own `type=` nor the
    variable's `of=`. Defaulting these to strings was a real bug: a registry written
    as `<Pair key="ON" value="2"/>` plainly means the number 2, and the string "2"
    reaches `struct.pack` several frames later as "required argument is not an
    integer", pointing nowhere near the file that caused it.

    Enum member names and dictionary keys stay strings, which is what `to_dict()`
    produces and therefore the only thing that compares equal to traffic.
    """
    try:
        return int(text, 0)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def materialise(variable: model.VariableDef) -> Any:
    """A declared variable's starting value."""
    if variable.type == "dict":
        return dict(variable.pairs)
    if variable.type == "list":
        return list(variable.items)
    if variable.is_unset or variable.type == "struct":
        # A struct starts at its ICD defaults, filled in by `session.load_unit`.
        return UNSET
    return _coerce(variable.raw, variable.type, None)


def coerce_scalar(raw: str | None, declared: str,
                  source: str | None = None) -> Any:
    """A raw attribute string, typed by a DECLARED type rather than by guesswork.

    Used by the binder for `<Set value="1"/>`, which has no field to be typed
    against -- the declared type of the variable being written is what settles it.
    Without this the literal stays a string and reaches `struct.pack`, which fails
    with `required argument is not an integer` several frames from the mistake.
    """
    return _coerce(raw, declared, source)


def _coerce(raw: str | None, declared: str, source: str | None) -> Any:
    if raw is None:
        return UNSET
    text = raw.strip()
    try:
        if declared in ("int", "integer"):
            return int(text, 0)
        if declared in ("float", "double"):
            return float(text)
        if declared in ("bool", "boolean"):
            return text.lower() in _TRUE
        if declared == "enum":
            # A member NAME if that is what was written; an int only if it plainly
            # is one, because `to_dict()` compares against names.
            return int(text, 0) if text.lower().startswith("0x") or text.isdigit() else text
    except ValueError:
        raise ConfigError(f"{text!r} is not a valid {declared}", source) from None
    return text


""" Steps """
def _steps(parent: ET.Element, source: str) -> Iterable[model.Step]:
    for element in parent:
        if element.tag not in _STEPS:
            raise ConfigError(
                f"<{element.tag}> is not an action -- known: {', '.join(_STEPS)}",
                source)
        yield _step(element, source)


def _step(element: ET.Element, source: str) -> model.Step:
    tag = element.tag
    step_id = element.get("id") or ""

    if tag == "Send":
        payload = element.find("Payload")
        payload_value = payload.get("value") if payload is not None else None
        return model.Send(
            message=_required(element, "message", source),
            fields=tuple(_fields(element.find("Payload") or element, source)),
            op_code=_opcode(element, source),
            periodic_ms=_optional_int(element, "periodic", source),
            payload_file=element.get("payload"),
            payload_value=parse_value(payload_value, source) if payload_value else None,
            id=step_id)

    if tag == "Receive":
        return model.Receive(
            message=_required(element, "message", source),
            fields=tuple(_fields(element, source)),
            op_code=_opcode(element, source),
            timeout_ms=_int(element, "timeout", 3000, source),
            shared=_flag(element, "shared"),
            id=step_id)

    if tag == "Process":
        return model.Process(fields=tuple(_fields(element, source)), id=step_id)

    if tag == "If":
        expression = _required(element, "expression", source)
        return model.If(
            expression=parse_expression(expression, source),
            then=tuple(_steps(element.find("Then"), source))
            if element.find("Then") is not None else (),
            otherwise=tuple(_steps(element.find("Else"), source))
            if element.find("Else") is not None else (),
            id=step_id, shown_as=expression)

    if tag == "Set":
        target = parse_value(_required(element, "target", source), source)
        if not hasattr(target, "scope"):
            raise ConfigError(
                f"<Set target={target}> must name a variable "
                f"(local.x or global.y), not a literal", source)
        return model.Set(target=target,
                         value=parse_value(_required(element, "value", source), source),
                         id=step_id)

    if tag == "Wait":
        return model.Wait(duration_ms=_int(element, "duration", 0, source), id=step_id)

    if tag == "StopPeriodic":
        return model.StopPeriodic(message=_required(element, "message", source),
                                  op_code=_opcode(element, source), id=step_id)

    if tag == "Log":
        text = _required(element, "text", source)
        references_in(text, source)            # fail here on a bad ${...}
        return model.Log(text=text, id=step_id)

    return model.Terminate(status=element.get("status") or "PASSED", id=step_id)


""" Fields """
def _fields(parent: ET.Element | None, source: str) -> Iterable[model.FieldSpec]:
    """Field elements, named by their own tag and nested for structs and bitfields."""
    if parent is None:
        return
    for element in parent:
        if element.tag == "Payload":
            continue                        # handled by the caller
        yield from _field(element, (), source)


def _field(element: ET.Element, prefix: tuple[str, ...],
           source: str) -> Iterable[model.FieldSpec]:
    if element.tag == "Field":
        # The explicit spelling: <Field name="Header.Id" set="local.x"/>
        named = element.get("name") or element.get("source")
        if not named:
            raise ConfigError("<Field> needs a name= (or source=)", source)
        path = prefix + tuple(named.split("."))
    else:
        path = prefix + (element.tag,)

    children = [child for child in element]
    spec = _spec(element, path, source)
    if children:
        if spec is not None:
            raise ConfigError(
                f"<{element.tag}> has both an attribute and nested fields -- a "
                f"struct is addressed through its members, not as a whole", source)
        for child in children:
            yield from _field(child, path, source)
        return
    if spec is None:
        raise ConfigError(
            f"<{element.tag}> says nothing -- give it value=, match=, assert= or set=",
            source)
    yield spec


def _spec(element: ET.Element, path: tuple[str, ...],
          source: str) -> model.FieldSpec | None:
    value = element.get("value")
    match = element.get("match")
    expect = element.get("assert")
    target = element.get("set")
    if all(attribute is None for attribute in (value, match, expect, target)):
        return None

    parsed_target = None
    if target is not None:
        parsed_target = parse_value(target, source)
        if not hasattr(parsed_target, "scope"):
            raise ConfigError(
                f"set={target!r} must name a variable (local.x or global.y)", source)

    return model.FieldSpec(
        path=path,
        value=None if value is None else parse_value(value, source),
        match=None if match is None else parse_value(match, source),
        expect=None if expect is None else parse_value(expect, source),
        target=parsed_target,
    )


""" Attribute helpers """
def _required(element: ET.Element, attribute: str, source: str) -> str:
    found = element.get(attribute)
    if not found:
        raise ConfigError(f"<{element.tag}> needs {attribute}=", source)
    return found


def _flag(element: ET.Element, attribute: str) -> bool:
    return (element.get(attribute) or "").strip().lower() in _TRUE


def _int(element: ET.Element, attribute: str, default: int, source: str) -> int:
    found = _optional_int(element, attribute, source)
    return default if found is None else found


def _optional_int(element: ET.Element, attribute: str, source: str) -> int | None:
    raw = element.get(attribute)
    if raw is None:
        return None
    try:
        return int(raw.strip(), 0)
    except ValueError:
        raise ConfigError(
            f"<{element.tag}> {attribute}={raw!r} is not a number", source) from None


def _opcode(element: ET.Element, source: str) -> int | None:
    """The escape hatch for a message name registered on several opcodes."""
    return _optional_int(element, "opcode", source)
