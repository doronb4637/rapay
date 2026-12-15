"""
`Panels/*.xml` -> how a host (GSim) draws one unit's controls. The engine never reads them.

Behaviour and presentation are kept apart on purpose: use cases say what the unit
does, the panels say how a person sees and drives its state. A tester can rearrange
a panel without touching a use case, and the same use cases run headless in CI
where no panel exists.

A unit has one file per panel in `config/<Unit>/Panels/`; a host shows each as a
tab, named by `name=` and ordered by `order=` (then by file name):

```xml
<Panel name="Statuses" order="1">
    <Row>
        <Group title="Mode">
            <Dropdown var="mode"/>
            <Toggle   var="fault" label="Fault"/>
        </Group>
        <Group title="Detection">
            <Struct var="detection"/>
            <UseCase name="Send Detection" label="Send"/>
        </Group>
    </Row>
    <Group title="Below, full width"> ... </Group>
</Panel>
```

A `<Group>` takes the panel's whole width; the groups of a `<Row>` share it, side by
side. Every control names a variable of the unit's `GlobalRegistry.xml`, and must fit
its declared type (`_FITS`); `<UseCase>` is the exception, a button naming a manual use
case. `<Struct>` draws a `type="struct"` variable as one control per field of its ICD
struct or message, nested. A number control, and a struct's number fields, carry the
variable's `min=`/`max=` and `<Limit>`s. A unit with no `Panels/` folder gets
`default_panels`: one control per variable, chosen by type, so a state file alone
already gives a usable simulator. A host adds its own last tab, `USE_CASES_TAB`, with
every manual use case, so no panel may take that name.

Errors are collected, like the rest of the configuration, so one `eventgen validate`
reports every fault in every panel.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path

from .core_gateway.schema import FormField
from .engine.state import GlobalRegistry
from .errors import ConfigError, ConfigErrors

PANELS_DIR = "Panels"
#: The tab a host adds after every panel, listing all manual use cases. Reserved.
USE_CASES_TAB = "Use Cases"

#: Control element -> the declared variable types it can show. `Readout` is
#: read-only, so it fits anything, a dict or a list included.
_FITS: dict[str, tuple[str, ...]] = {
    "Dropdown": ("enum",),
    "Toggle": ("bool",),
    "Slider": ("int", "float"),
    "Number": ("int", "float"),
    "Text": ("string",),
    "Struct": ("struct",),
    "Readout": ("int", "float", "bool", "string", "enum", "struct", "dict", "list"),
}

#: Declared type -> the control `default_panels` gives it.
_DEFAULT_CONTROL = {"enum": "Dropdown", "bool": "Toggle", "int": "Number",
                    "float": "Number", "string": "Text", "struct": "Struct",
                    "dict": "Readout", "list": "Readout"}


@dataclass(frozen=True, slots=True)
class Control:
    """One control, already checked against the variable it drives.

    `kind` is the element name (`Dropdown`, `Toggle`, `Slider`, `Number`, `Text`,
    `Struct`, `Readout`, `UseCase`). `Readout` only shows its variable; `UseCase`
    has none (`var` and `type` are empty) and starts the manual use case `use_case`;
    every other kind writes through `GlobalRegistry.set_external`. `choices` is the
    ICD enum's member names, for a `Dropdown` and an enum `Readout`. `fields` is the
    ICD struct's fields, for a `Struct`, each number field with its `<Limit>`.
    `minimum` / `maximum` are a number variable's `min=`/`max=` (always set on a
    `Slider`, which may narrow them); `step` and `units` are optional.
    """
    kind: str
    var: str
    label: str
    type: str
    choices: tuple[str, ...] = ()
    fields: tuple[FormField, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    units: str = ""
    use_case: str = ""


@dataclass(frozen=True, slots=True)
class Group:
    """A titled box of controls, drawn in file order."""
    title: str
    controls: tuple[Control, ...]


@dataclass(frozen=True, slots=True)
class Panel:
    """One named panel of a unit: a tab in the host. Each row is drawn as equal
    columns, one per group; a lone `<Group>` is a row of one."""
    name: str
    rows: tuple[tuple[Group, ...], ...]


def default_panels(registry: GlobalRegistry) -> tuple[Panel, ...]:
    """One `State` panel with a control per variable, chosen by its declared type."""
    controls = tuple(_made(_DEFAULT_CONTROL[declared], name, name, registry)
                     for name, declared in registry.types.items())
    return (Panel("State", ((Group("State", controls),),) if controls else ()),)


def load_panels(folder: Path, registry: GlobalRegistry,
                manual: tuple[str, ...] = ()) -> tuple[Panel, ...]:
    """Parse and check every `Panels/*.xml` against the unit's state, in tab order.

    `manual` is the names of the unit's manual use cases, which `<UseCase>` buttons
    may start.

    Raises:
        ConfigErrors: every fault found -- invalid XML, a missing, repeated or
            reserved `name=`, unknown elements, a variable that is not declared, a
            control that does not fit its variable's type, a `Slider` without a
            numeric `min` < `max`, a `<UseCase>` naming no manual use case.
    """
    errors: list[ConfigError] = []
    loaded: list[tuple[float, str, Panel]] = []
    for path in sorted(folder.glob("*.xml")):
        try:
            order, panel = _load_panel(path, registry, manual)
        except ConfigErrors as bad:
            errors.extend(bad.errors)
            continue
        except ConfigError as bad:
            errors.append(bad)
            continue
        loaded.append((order, path.name, panel))

    names = [panel.name for _order, _file, panel in loaded]
    for name in sorted({name for name in names if names.count(name) > 1}):
        errors.append(ConfigError(f'two panels are named "{name}"', PANELS_DIR))
    if errors:
        raise ConfigErrors(errors)
    return tuple(panel for _order, _file, panel in sorted(loaded, key=lambda e: e[:2]))


def _load_panel(path: Path, registry: GlobalRegistry,
                manual: tuple[str, ...]) -> tuple[float, Panel]:
    """One panel file, and its `order=` (unordered panels sort last)."""
    source = f"{PANELS_DIR}/{path.name}"
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ConfigError(f"is not valid XML: {exc}", source) from None
    if root.tag != "Panel":
        raise ConfigError(f"the root element must be <Panel>, not <{root.tag}>", source)
    name = (root.get("name") or "").strip()
    if not name:
        raise ConfigError('<Panel> needs a name=, shown on its tab', source)
    if name.lower() == USE_CASES_TAB.lower():
        raise ConfigError(f'name="{name}" is the tab GSim adds itself, listing every '
                          f'manual use case -- pick another name', source)
    raw_order = root.get("order")
    try:
        order = float(raw_order) if raw_order is not None else float("inf")
    except ValueError:
        raise ConfigError(f"order={raw_order!r} is not a number", source) from None

    errors: list[ConfigError] = []
    rows: list[tuple[Group, ...]] = []
    for child in root:
        if child.tag == "Group":
            rows.append((_group(child, registry, manual, source, errors),))
        elif child.tag == "Row":
            if not len(child) or any(group.tag != "Group" for group in child):
                errors.append(ConfigError("a <Row> holds one or more <Group>s, "
                                          "and nothing else", source))
                continue
            rows.append(tuple(_group(group, registry, manual, source, errors)
                              for group in child))
        else:
            errors.append(ConfigError(f"<{child.tag}> is not allowed in <Panel> -- "
                                      f"put controls inside a <Group title=...>, and "
                                      f"groups side by side inside a <Row>", source))

    if errors:
        raise ConfigErrors(errors)
    return order, Panel(name, tuple(rows))


def _group(element: ET.Element, registry: GlobalRegistry, manual: tuple[str, ...],
           source: str, errors: list[ConfigError]) -> Group:
    """One `<Group>`; a faulty control is added to `errors` and left out."""
    title = element.get("title") or ""
    controls = []
    for child in element:
        try:
            controls.append(_control(child, registry, manual, title, source))
        except ConfigError as bad:
            errors.append(bad)
    return Group(title, tuple(controls))


def _control(element: ET.Element, registry: GlobalRegistry, manual: tuple[str, ...],
             group: str, source: str) -> Control:
    """One control element, checked against its variable or use case."""
    where = f"<Group title={group!r}> <{element.tag}>"
    if element.tag == "UseCase":
        wanted = element.get("name") or ""
        found = next((name for name in manual if name.lower() == wanted.lower()), None)
        if found is None:
            raise ConfigError(f"{where} name={wanted!r}: not a manual use case of this "
                              f"unit -- have: {', '.join(manual) or '(none)'}", source)
        return Control(kind="UseCase", var="", label=element.get("label") or found,
                       type="", use_case=found)
    fits = _FITS.get(element.tag)
    if fits is None:
        raise ConfigError(f"{where}: not a control -- use one of "
                          f"{', '.join(_FITS)}, UseCase", source)
    var = element.get("var")
    if not var:
        raise ConfigError(f"{where}: has no var= naming the variable it shows", source)
    declared = registry.types.get(var)
    if declared is None:
        raise ConfigError(f"{where} var={var!r}: not in GlobalRegistry.xml -- declared: "
                          f"{', '.join(sorted(registry.types)) or '(none)'}", source)
    if declared not in fits:
        suits = [kind for kind, types in _FITS.items() if declared in types]
        raise ConfigError(f"{where} var={var!r}: <{element.tag}> cannot show a "
                          f"variable of type {declared} -- use {' or '.join(suits)}",
                          source)

    minimum, maximum = registry.limits.get(var, (None, None))
    step = None
    if element.tag == "Slider":
        # A slider's own range may narrow the variable's; without one it uses it.
        minimum = _number(element, "min", where, source) if "min" in element.attrib else minimum
        maximum = _number(element, "max", where, source) if "max" in element.attrib else maximum
        if minimum is None or maximum is None or minimum >= maximum:
            raise ConfigError(f"{where} var={var!r}: a <Slider> needs numeric min= and "
                              f"max=, with min below max -- on the slider or on its "
                              f"variable", source)
        step = _number(element, "step", where, source)
    return _made(element.tag, var, element.get("label") or var, registry,
                 minimum=minimum, maximum=maximum, step=step,
                 units=element.get("units") or "")


def _made(kind: str, var: str, label: str, registry: GlobalRegistry, **extra) -> Control:
    """A control for `var`, with its enum choices, struct fields and limits from the registry."""
    layout = registry.structs.get(var)
    minimum, maximum = registry.limits.get(var, (None, None))
    extra.setdefault("minimum", minimum)
    extra.setdefault("maximum", maximum)
    return Control(kind=kind, var=var, label=label, type=registry.types[var],
                   choices=registry.choices.get(var, ()),
                   fields=_limited(layout.fields, var, registry) if layout else (), **extra)


def _limited(fields: tuple[FormField, ...], prefix: str,
             registry: GlobalRegistry) -> tuple[FormField, ...]:
    """A struct's fields with each number field's `<Limit>` filled in, nested."""
    limited = []
    for field in fields:
        path = f"{prefix}.{field.name}"
        if field.kind == "struct":
            field = replace(field, fields=_limited(field.fields, path, registry))
        elif path in registry.limits:
            low, high = registry.limits[path]
            field = replace(field, minimum=low, maximum=high)
        limited.append(field)
    return tuple(limited)


def _number(element: ET.Element, attribute: str, where: str, source: str) -> float | None:
    raw = element.get(attribute)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{where}: {attribute}={raw!r} is not a number", source) from None
