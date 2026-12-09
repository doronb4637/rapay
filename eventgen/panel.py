"""
`Panel.xml` -> how a host (GSim) draws one unit's controls. The engine never reads it.

Behaviour and presentation are kept apart on purpose: use cases say what the unit
does, the panel says how a person sees and drives its state. A tester can rearrange
the panel without touching a use case, and the same use cases run headless in CI
where no panel exists.

```xml
<Panel>
    <Group title="Mode">
        <Dropdown var="mode"/>
        <Toggle   var="fault" label="Fault"/>
    </Group>
    <Group title="Antenna">
        <Slider  var="azimuth" min="0" max="360" step="0.5" units="deg"/>
        <Readout var="lastCommand"/>
    </Group>
</Panel>
```

Every control names a variable of the unit's `GlobalRegistry.xml`, and must fit its
declared type (`_FITS`). A unit with no `Panel.xml` gets `default_panel`: one control
per variable, chosen by type, so a state file alone already gives a usable simulator.

Errors are collected, like the rest of the configuration, so one `eventgen validate`
reports every fault in the file.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .engine.state import GlobalRegistry
from .errors import ConfigError, ConfigErrors

PANEL_FILE = "Panel.xml"

#: Control element -> the declared variable types it can show. `Readout` is
#: read-only, so it fits anything, a dict or a list included.
_FITS: dict[str, tuple[str, ...]] = {
    "Dropdown": ("enum",),
    "Toggle": ("bool",),
    "Slider": ("int", "float"),
    "Number": ("int", "float"),
    "Text": ("string",),
    "Readout": ("int", "float", "bool", "string", "enum", "dict", "list"),
}

#: Declared type -> the control `default_panel` gives it.
_DEFAULT_CONTROL = {"enum": "Dropdown", "bool": "Toggle", "int": "Number",
                    "float": "Number", "string": "Text", "dict": "Readout",
                    "list": "Readout"}


@dataclass(frozen=True, slots=True)
class Control:
    """One control, already checked against the variable it drives.

    `kind` is the element name (`Dropdown`, `Toggle`, `Slider`, `Number`, `Text`,
    `Readout`); every kind but `Readout` writes through `GlobalRegistry.set_external`.
    `choices` is the ICD enum's member names, for a `Dropdown` and an enum `Readout`.
    `minimum` / `maximum` are set only on a `Slider`; `step` and `units` are optional.
    """
    kind: str
    var: str
    label: str
    type: str
    choices: tuple[str, ...] = ()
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
    """A unit's whole panel. `source` is `Panel.xml`, or `"default"` when generated."""
    groups: tuple[Group, ...]
    source: str


def default_panel(registry: GlobalRegistry) -> Panel:
    """One `State` group with a control per variable, chosen by its declared type."""
    controls = tuple(
        Control(kind=_DEFAULT_CONTROL[declared], var=name, label=name, type=declared,
                choices=registry.choices.get(name, ()))
        for name, declared in registry.types.items())
    return Panel(groups=(Group("State", controls),) if controls else (), source="default")


def load_panel(path: Path, registry: GlobalRegistry) -> Panel:
    """Parse and check `Panel.xml` against the unit's state.

    Raises:
        ConfigErrors: every fault found -- unknown elements, a variable that is not
            declared, a control that does not fit its variable's type, a `Slider`
            without a numeric `min` < `max`.
    """
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ConfigError(f"is not valid XML: {exc}", PANEL_FILE) from None
    if root.tag != "Panel":
        raise ConfigError(f"the root element must be <Panel>, not <{root.tag}>", PANEL_FILE)

    errors: list[ConfigError] = []
    groups: list[Group] = []
    for group in root:
        if group.tag != "Group":
            errors.append(ConfigError(f"<{group.tag}> is not allowed in <Panel> -- "
                                      f"put controls inside a <Group title=...>", PANEL_FILE))
            continue
        title = group.get("title") or ""
        controls = []
        for element in group:
            try:
                controls.append(_control(element, registry, title))
            except ConfigError as bad:
                errors.append(bad)
        groups.append(Group(title, tuple(controls)))

    if errors:
        raise ConfigErrors(errors)
    return Panel(groups=tuple(groups), source=PANEL_FILE)


def _control(element: ET.Element, registry: GlobalRegistry, group: str) -> Control:
    """One control element, checked against its variable."""
    where = f"<Group title={group!r}> <{element.tag}>"
    fits = _FITS.get(element.tag)
    if fits is None:
        raise ConfigError(f"{where}: not a control -- use one of {', '.join(_FITS)}",
                          PANEL_FILE)
    var = element.get("var")
    if not var:
        raise ConfigError(f"{where}: has no var= naming the variable it shows", PANEL_FILE)
    declared = registry.types.get(var)
    if declared is None:
        raise ConfigError(f"{where} var={var!r}: not in GlobalRegistry.xml -- declared: "
                          f"{', '.join(sorted(registry.types)) or '(none)'}", PANEL_FILE)
    if declared not in fits:
        suits = [kind for kind, types in _FITS.items() if declared in types]
        raise ConfigError(f"{where} var={var!r}: <{element.tag}> cannot show a "
                          f"variable of type {declared} -- use {' or '.join(suits)}",
                          PANEL_FILE)

    minimum = maximum = step = None
    if element.tag == "Slider":
        minimum, maximum = _number(element, "min", where), _number(element, "max", where)
        if minimum is None or maximum is None or minimum >= maximum:
            raise ConfigError(f"{where} var={var!r}: a <Slider> needs numeric min= and "
                              f"max=, with min below max", PANEL_FILE)
        step = _number(element, "step", where)
    return Control(kind=element.tag, var=var, label=element.get("label") or var,
                   type=declared, choices=registry.choices.get(var, ()),
                   minimum=minimum, maximum=maximum, step=step,
                   units=element.get("units") or "")


def _number(element: ET.Element, attribute: str, where: str) -> float | None:
    raw = element.get(attribute)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{where}: {attribute}={raw!r} is not a number", PANEL_FILE) from None
