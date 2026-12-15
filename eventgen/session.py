"""
A config directory -> a runnable unit. This is where the layout is decided.

    config/
    +- Tiful/                    the simulated unit
       +- connection.json        core connection config (core/configs/connection.schema.json)
       +- GlobalRegistry.xml     the unit's state, shared by the use cases of every peer
       +- Panels/*.xml           optional: how a host draws the state, one file per panel (see panel.py)
       +- DTU/                   one directory per peer; the name MUST match a
          |                      connections[] key, or loading fails naming the real ones
          +- *.xml               use cases, each declaring its own <Trigger>
          +- payloads/*.json     optional pre-canned <Send payload="..."> bodies

`connection.json` is the piece the original specification had nowhere to put: there
was no place for IP, port, protocol or `Structures`. Rather than inventing a format
it reuses core's, which already has a published JSON Schema.

`GlobalRegistry.xml` sits beside it, not in a peer directory, because a physical
unit has ONE mode, angle or fault state no matter how many peers it talks to.

**Every fault is collected, not raised on the first.** `eventgen validate` exists to
show everything wrong with a configuration in one pass, so `load_unit` gathers errors
from the loader, the binder and the trigger index and raises them together.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .core_gateway.link import Link, LinkSpec, read_connection_config
from .core_gateway.schema import StructLayout, find_enums, find_structs, form_fields
from .engine.runtime import LinkRuntime
from .engine.state import UNSET, GlobalRegistry
from .errors import ConfigError, ConfigErrors
from .panel import PANELS_DIR, Panel, default_panels, load_panels
from .usecase import model
from .usecase.binder import Binder
from .usecase.loader import load_global_registry, load_use_case

logger = logging.getLogger("eventgen.session")

CONNECTION_FILE = "connection.json"
REGISTRY_FILE = "GlobalRegistry.xml"
PAYLOAD_DIR = "payloads"


@dataclass
class UnitConfig:
    """Everything one simulated unit's directory says, parsed but not connected."""
    name: str
    root: Path
    connection: dict
    use_cases: list[model.UseCase] = field(default_factory=list)
    globals: GlobalRegistry = field(default_factory=GlobalRegistry)
    payload_dirs: dict[str, Path] = field(default_factory=dict)
    spec: LinkSpec | None = None
    panels: tuple[Panel, ...] = ()


def discover_units(config_root: Path) -> list[str]:
    """Every simulated unit under a config root -- a directory with a connection.json."""
    if not config_root.is_dir():
        raise ConfigError(f"no config directory at {config_root}")
    return sorted(child.name for child in config_root.iterdir()
                  if child.is_dir() and (child / CONNECTION_FILE).is_file())


def load_unit(config_root: Path, unit_name: str) -> UnitConfig:
    """Parse and bind one unit, with no sockets opened.

    Raises `ConfigErrors` carrying every fault found, so a single run of `validate`
    is enough to fix a configuration rather than one round trip per mistake.
    """
    root = config_root / unit_name
    if not root.is_dir():
        known = ", ".join(discover_units(config_root)) or "(none)"
        raise ConfigError(f"no unit directory at {root} -- found: {known}")

    connection = read_connection_config(root / CONNECTION_FILE)
    spec = LinkSpec(unit_name, connection, source=f"{unit_name}/{CONNECTION_FILE}")
    unit = UnitConfig(name=unit_name, root=root, connection=connection, spec=spec,
                      globals=load_global_registry(root / REGISTRY_FILE))

    errors: list[ConfigError] = _resolve_enums(unit.globals, spec)
    errors.extend(_resolve_structs(unit.globals, spec))
    errors.extend(_check_limits(unit.globals, spec))

    peer_dirs = [child for child in sorted(root.iterdir())
                 if child.is_dir() and child.name != PANELS_DIR]
    if not peer_dirs:
        errors.append(ConfigError(
            f"{root} has no peer directories -- expected one per configured peer: "
            f"{', '.join(sorted(spec.peers)) or '(none)'}", unit_name))

    for peer_dir in peer_dirs:
        try:
            peer = spec.peer(peer_dir.name)
        except ConfigError as unknown:
            errors.append(unknown)
            continue
        if (peer_dir / PAYLOAD_DIR).is_dir():
            unit.payload_dirs[peer.name] = peer_dir / PAYLOAD_DIR

        binder = Binder(peer, unit.globals.snapshot(), unit.globals.choices)
        for path in sorted(peer_dir.glob("*.xml")):
            if path.name.lower() == REGISTRY_FILE.lower():
                # The old per-peer layout: refused, or its variables would silently vanish.
                errors.append(ConfigError(
                    f"{REGISTRY_FILE} belongs in the unit directory {root.name}/, "
                    f"not in a peer directory -- move it up one level", str(path)))
                continue
            try:
                unit.use_cases.append(binder.bind(load_use_case(path)))
            except ConfigError as bad:
                errors.append(bad)
        errors.extend(binder.errors)

    manual = tuple(use_case.name for use_case in unit.use_cases if use_case.trigger.manual)
    try:
        unit.panels = (load_panels(root / PANELS_DIR, unit.globals, manual)
                       if (root / PANELS_DIR).is_dir() else default_panels(unit.globals))
    except ConfigErrors as bad_panel:
        errors.extend(bad_panel.errors)
    except ConfigError as bad_panel:
        errors.append(bad_panel)

    if errors:
        raise ConfigErrors(errors)
    return unit


def _resolve_enums(registry: GlobalRegistry, spec: LinkSpec) -> list[ConfigError]:
    """Give every `enum` global its ICD enum's member names, in `registry.choices`.

    An enum global must name its enum (`enum="E_Flag"`): a dropdown needs the
    choices, and a starting value or `<Set>` literal that is not a member would be
    sent, and never compare equal to anything, without a word.
    """
    errors: list[ConfigError] = []
    source = f"{spec.unit_name}/{REGISTRY_FILE}"
    namespaces = [namespace for peer in spec.peers.values() for namespace in peer.namespaces]
    for name, declared in registry.types.items():
        enum_name = registry.enums.get(name)
        if declared != "enum":
            if enum_name is not None:
                errors.append(ConfigError(f"global.{name}: enum= only applies to "
                                          f'type="enum", not {declared}', source))
            continue
        if enum_name is None:
            errors.append(ConfigError(f"global.{name}: an enum variable must name its "
                                      f'ICD enum, e.g. enum="E_Mode"', source))
            continue
        found = find_enums(namespaces, enum_name)
        if len(found) != 1:
            problem = "no enum" if not found else f"{len(found)} different enums"
            errors.append(ConfigError(f"global.{name}: {problem} named {enum_name!r} in "
                                      f"this unit's structures", source))
            continue
        members = tuple(member.name for member in found[0])
        registry.choices[name] = members
        start = registry.get(name)
        if start is not UNSET and start not in members:
            errors.append(ConfigError(f"global.{name}: {start!r} is not a member of "
                                      f"{enum_name} -- has {', '.join(members)}", source))
    return errors


def _resolve_structs(registry: GlobalRegistry, spec: LinkSpec) -> list[ConfigError]:
    """Give every `struct` global its ICD struct or message, and start it at its defaults.

    A struct global must name its struct (`struct="S_Point"`, or a message name): a
    `<Struct>` control draws its fields, and `set_external` encodes every write through it.
    """
    errors: list[ConfigError] = []
    source = f"{spec.unit_name}/{REGISTRY_FILE}"
    namespaces = [namespace for peer in spec.peers.values() for namespace in peer.namespaces]
    for name, declared in registry.types.items():
        struct_name = registry.struct_names.get(name)
        if declared != "struct":
            if struct_name is not None:
                errors.append(ConfigError(f"global.{name}: struct= only applies to "
                                          f'type="struct", not {declared}', source))
            continue
        if struct_name is None:
            errors.append(ConfigError(f"global.{name}: a struct variable must name its ICD "
                                      f'struct or message, e.g. struct="S_Point"', source))
            continue
        found = find_structs(namespaces, struct_name)
        if len(found) != 1:
            problem = "no struct or message" if not found else f"{len(found)} different classes"
            errors.append(ConfigError(f"global.{name}: {problem} named {struct_name!r} in "
                                      f"this unit's structures", source))
            continue
        layout = StructLayout(found[0], form_fields(found[0]))
        registry.structs[name] = layout
        registry.set(name, layout.default())
    return errors


def _check_limits(registry: GlobalRegistry, spec: LinkSpec) -> list[ConfigError]:
    """Every `min=`/`max=` and `<Limit>` names a number, with min not above max.

    `min=`/`max=` go on an `int` or `float` variable, whose starting value must fit;
    a `<Limit field=...>` on a `struct` variable, naming one of its numeric fields.
    """
    errors: list[ConfigError] = []
    source = f"{spec.unit_name}/{REGISTRY_FILE}"
    for path, (low, high) in registry.limits.items():
        name, _, field_path = path.partition(".")
        declared = registry.types[name]
        if low is not None and high is not None and low > high:
            errors.append(ConfigError(f"global.{path}: min={low:g} is above max={high:g}",
                                      source))
        if not field_path:
            if declared not in ("int", "float"):
                errors.append(ConfigError(f"global.{name}: min= and max= only apply to an "
                                          f"int or float variable, not {declared}", source))
                continue
            start = registry.get(name)
            if start is not UNSET and ((low is not None and start < low)
                                       or (high is not None and start > high)):
                errors.append(ConfigError(f"global.{name}: the starting value {start} is "
                                          f"outside its min= and max=", source))
            continue
        if declared != "struct":
            errors.append(ConfigError(f"global.{name}: <Limit> only applies to a struct "
                                      f"variable, not {declared} -- use min= and max=", source))
            continue
        layout = registry.structs.get(name)
        if layout is None:
            continue  # its struct= did not resolve, already reported
        numeric = list(_numeric_paths(layout.fields))
        if field_path not in numeric:
            errors.append(ConfigError(f"global.{name}: <Limit field={field_path!r}> is not "
                                      f"a number field of {registry.struct_names[name]} -- "
                                      f"has {', '.join(numeric) or '(none)'}", source))
    return errors


def _numeric_paths(fields, prefix: str = ""):
    """The dotted path of every int or float field, nested structs included."""
    for field in fields:
        if field.kind == "struct":
            yield from _numeric_paths(field.fields, f"{prefix}{field.name}.")
        elif field.kind in ("int", "float"):
            yield f"{prefix}{field.name}"


def build_runtime(unit: UnitConfig, manager, connection_name: str | None = None) -> LinkRuntime:
    """A live runtime for an already-validated unit. Opens no socket until start().

    `connection_name` is the key the connection is registered under in `manager`
    (default: the unit's name). A host that loads one unit more than once -- GSim
    reloading a unit folder -- passes a fresh one each time, because a
    `ConnectionManager` refuses any name it has ever seen.
    """
    link = Link(unit.name, unit.connection, manager,
                source=f"{unit.name}/{CONNECTION_FILE}", connection_name=connection_name)
    runtime = LinkRuntime(link, unit.globals, unit.payload_dirs)

    errors: list[ConfigError] = []
    for use_case in unit.use_cases:
        try:
            runtime.add(use_case)          # where a duplicate trigger is caught
        except ConfigError as clash:
            errors.append(clash)
    if errors:
        raise ConfigErrors(errors)
    return runtime


def routing_table(unit: UnitConfig) -> list[tuple[str, str, str, str]]:
    """`(peer, trigger, use case, file)` -- what ROUTING_MAP.xml used to hold.

    Derived rather than maintained, so it cannot go stale, name a file that does not
    exist, or leave a use case unreachable. `eventgen show-routes` prints it.
    """
    rows = []
    for use_case in unit.use_cases:
        trigger = use_case.trigger
        if trigger.kind == "message" and trigger.route is not None:
            described = f"on {trigger.message} (0x{trigger.route.op_code:04X})"
        else:
            described = str(trigger)
        rows.append((use_case.peer, described, use_case.name, use_case.source))
    return sorted(rows)
