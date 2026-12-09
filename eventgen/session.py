"""
A config directory -> a runnable unit. This is where the layout is decided.

    config/
    +- Tiful/                    the simulated unit
       +- connection.json        core connection config (core/configs/connection.schema.json)
       +- DTU/                   one directory per peer; the name MUST match a
          |                      connections[] key, or loading fails naming the real ones
          +- GlobalRegistry.xml  that link's shared state
          +- *.xml               use cases, each declaring its own <Trigger>
          +- payloads/*.json     optional pre-canned <Send payload="..."> bodies

`connection.json` is the piece the original specification had nowhere to put: there
was no place for IP, port, protocol or `Structures`. Rather than inventing a format
it reuses core's, which already has a published JSON Schema.

**Every fault is collected, not raised on the first.** `eventgen validate` exists to
show everything wrong with a configuration in one pass, so `load_unit` gathers errors
from the loader, the binder and the trigger index and raises them together.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .core_gateway.link import Link, LinkSpec, read_connection_config
from .engine.runtime import LinkRuntime
from .engine.state import GlobalRegistry
from .errors import ConfigError, ConfigErrors
from .usecase import model
from .usecase.binder import Binder
from .usecase.loader import load_global_registry, load_use_case

logger = logging.getLogger("eventgen.session")

CONNECTION_FILE = "connection.json"
REGISTRY_FILE = "GlobalRegistry.xml"
PAYLOAD_DIR = "payloads"

#: Files in a peer directory that are configuration rather than use cases.
_RESERVED = frozenset({REGISTRY_FILE.lower()})


@dataclass
class UnitConfig:
    """Everything one simulated unit's directory says, parsed but not connected."""
    name: str
    root: Path
    connection: dict
    use_cases: list[model.UseCase] = field(default_factory=list)
    globals_by_peer: dict[str, GlobalRegistry] = field(default_factory=dict)
    payload_dirs: dict[str, Path] = field(default_factory=dict)
    spec: LinkSpec | None = None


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
    unit = UnitConfig(name=unit_name, root=root, connection=connection, spec=spec)

    errors: list[ConfigError] = []
    peer_dirs = [child for child in sorted(root.iterdir()) if child.is_dir()]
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
        unit.globals_by_peer[peer.name] = GlobalRegistry(
            load_global_registry(peer_dir / REGISTRY_FILE))
        if (peer_dir / PAYLOAD_DIR).is_dir():
            unit.payload_dirs[peer.name] = peer_dir / PAYLOAD_DIR

        binder = Binder(peer, unit.globals_by_peer[peer.name].snapshot())
        for path in sorted(peer_dir.glob("*.xml")):
            if path.name.lower() in _RESERVED:
                continue
            try:
                unit.use_cases.append(binder.bind(load_use_case(path)))
            except ConfigError as bad:
                errors.append(bad)
        errors.extend(binder.errors)

    if errors:
        raise ConfigErrors(errors)
    return unit


def build_runtime(unit: UnitConfig, manager) -> LinkRuntime:
    """A live runtime for an already-validated unit. Opens no socket until start()."""
    link = Link(unit.name, unit.connection, manager,
                source=f"{unit.name}/{CONNECTION_FILE}")
    runtime = LinkRuntime(link, unit.globals_by_peer, unit.payload_dirs)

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
