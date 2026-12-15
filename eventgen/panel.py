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
    <Group title="Mode">
        <Dropdown var="mode"/>
        <Toggle   var="fault" label="Fault"/>
    </Group>
    <Group title="Detection">
        <Struct var="detection"/>
    </Group>
</Panel>
```

Every control names a variable of the unit's `GlobalRegistry.xml`, and must fit its
declared type (`_FITS`). `<Struct>` draws a `type="struct"` variable as one control per
field of its ICD struct or message, nested. A unit with no `Panels/` folder gets
`default_panels`: one control per variable, chosen by type, so a state file alone
already gives a usable simulator.

Errors are collected, like the rest of the configuration, so one `eventgen validate`
reports every fault in every panel.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .core_gateway.schema import FormField
from .engine.state import GlobalRegistry
from .errors import ConfigError, ConfigErrors

PANELS_DIR = "Panels"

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
    `Struct`, `Readout`); every kind but `Readout` writes through
    `GlobalRegistry.set_external`. `choices` is the ICD enum's member names, for a
    `Dropdown` and an enum `Readout`. `fields` is the ICD struct's fields, for a
    `Struct`. `minimum` / `maximum` are set only on a `Slider`; `step` and `units`
    are optional.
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


@dataclass(frozen=True, slots=True)
class Group:
    """A titled box of controls, drawn in file order."""
    title: str
    controls: tuple[Control, ...]


@dataclass(frozen=True, slots=True)
class Panel:
    """One named panel of a unit: a tab in the host."""
    name: str
    groups: tuple[Group, ...]


def default_panels(registry: GlobalRegistry) -> tuple[Panel, ...]:
    """One `State` panel with a control per variable, chosen by its declared type."""
    controls = tuple(_made(_DEFAULT_CONTROL[declared], name, name, registry)
                     for name, declared in registry.types.items())
    return (Panel("State", (Group("State", controls),) if controls else ()),)


def load_panels(folder: Path, registry: GlobalRegistry) -> tuple[Panel, ...]:
    """Parse and check every `Panels/*.xml` against the unit's state, in tab order.

    Raises:
        ConfigErrors: every fault found -- invalid XML, a missing or repeated
            `name=`, unknown elements, a variable that is not declared, a control
            that does not fit its variable's type, a `Slider` without a numeric
            `min` < `max`.
    """
    errors: list[ConfigError] = []
    loaded: list[tuple[float, str, Panel]] = []
    for path in sorted(folder.glob("*.xml")):
        try:
            order, panel = _load_panel(path, registry)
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


def _load_panel(path: Path, registry: GlobalRegistry) -> tuple[float, Panel]:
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
    raw_order = root.get("order")
    try:
        order = float(raw_order) if raw_order is not None else float("inf")
    except ValueError:
        raise ConfigError(f"order={raw_order!r} is not a number", source) from None

    errors: list[ConfigError] = []
    groups: list[Group] = []
    for group in root:
        if group.tag != "Group":
            errors.append(ConfigError(f"<{group.tag}> is not allowed in <Panel> -- "
                                      f"put controls inside a <Group title=...>", source))
            continue
        title = group.get("title") or ""
        controls = []
        for element in group:
            try:
                controls.append(_control(element, registry, title, source))
            except ConfigError as bad:
                errors.append(bad)
        groups.append(Group(title, tuple(controls)))

    if errors:
        raise ConfigErrors(errors)
    return order, Panel(name, tuple(groups))


def _control(element: ET.Element, registry: GlobalRegistry, group: str,
             source: str) -> Control:
    """One control element, checked against its variable."""
    where = f"<Group title={group!r}> <{element.tag}>"
    fits = _FITS.get(element.tag)
    if fits is None:
        raise ConfigError(f"{where}: not a control -- use one of {', '.join(_FITS)}",
                          source)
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

    minimum = maximum = step = None
    if element.tag == "Slider":
        minimum = _number(element, "min", where, source)
        maximum = _number(element, "max", where, source)
        if minimum is None or maximum is None or minimum >= maximum:
            raise ConfigError(f"{where} var={var!r}: a <Slider> needs numeric min= and "
                              f"max=, with min below max", source)
        step = _number(element, "step", where, source)
    return _made(element.tag, var, element.get("label") or var, registry,
                 minimum=minimum, maximum=maximum, step=step,
                 units=element.get("units") or "")


def _made(kind: str, var: str, label: str, registry: GlobalRegistry, **extra) -> Control:
    """A control for `var`, with its enum choices or struct fields from the registry."""
    layout = registry.structs.get(var)
    return Control(kind=kind, var=var, label=label, type=registry.types[var],
                   choices=registry.choices.get(var, ()),
                   fields=layout.fields if layout is not None else (), **extra)


def _number(element: ET.Element, attribute: str, where: str, source: str) -> float | None:
    raw = element.get(attribute)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{where}: {attribute}={raw!r} is not a number", source) from None
