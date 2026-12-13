"""
One simulated unit's connection, and what each peer on it may send and receive.

`LinkSpec` is the parsed config plus each peer's message index, with no sockets
(enough for `validate` and `show-routes`). `Link` adds the live core `Unit`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.connections import ConnectionConfig, ConnectionManager, Unit
from core.connections.config import load_interfaces

from ..errors import ConfigError
from .registry import LinkMessages

__all__ = ["Peer", "LinkSpec", "Link", "read_connection_config"]


def read_connection_config(path: Path) -> dict[str, Any]:
    """A core connection config, read from an explicit path.

    Deliberately not `tools.file_functions.read_unit_config`: that resolves against
    a PROJECT_ROOT computed from whichever file first imported it, which is not a
    property to hang a user-supplied config directory on.
    """
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise ConfigError(
            f"no connection.json at {path} -- every simulated unit needs one, "
            f"in the schema at core/configs/connection.schema.json", str(path)) from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"is not valid JSON: {exc}", str(path)) from None


@dataclass(frozen=True, slots=True)
class Peer:
    """One connected unit, and the messages the link may carry to and from it."""
    name: str
    unit_code: int
    namespaces: tuple[str, ...]
    messages: LinkMessages

    def __str__(self) -> str:
        return f"{self.name} (unit=0x{self.unit_code:02X})"


class LinkSpec:
    """A parsed connection plus its per-peer message indexes. No sockets."""

    def __init__(self, unit_name: str, config_data: dict[str, Any],
                 source: str | None = None) -> None:
        self.unit_name = unit_name
        self.config_data = config_data
        self.source = source or f"{unit_name}/connection.json"

        try:
            self.config: ConnectionConfig = ConnectionConfig.from_json(config_data)
        except ValueError as exc:
            raise ConfigError(str(exc), self.source) from None

        self._reject_unsupported_protocol()
        self.own_unit_code: int = self.config.unitCode
        interfaces = self._load_interfaces()
        self.peers: dict[str, Peer] = {
            name: Peer(
                name=name,
                unit_code=endpoint.unitCode,
                namespaces=interfaces[name].namespaces,
                messages=LinkMessages(name, self.own_unit_code,
                                      endpoint.unitCode, interfaces[name]),
            )
            for name, endpoint in self._endpoints().items()
        }

    """ Lookup """
    def peer(self, name: str) -> Peer:
        """The peer a config directory names, or a ConfigError listing the real ones."""
        found = self.peers.get(name)
        if found is not None:
            return found
        known = ", ".join(sorted(self.peers)) or "(none configured)"
        raise ConfigError(
            f"no peer named {name!r} in {self.source} -- "
            f"a peer directory must match a connections[] key exactly. known: {known}",
            name)

    """ Internals """
    def _reject_unsupported_protocol(self) -> None:
        """Refuse DDS at load with the real reason (eventgen/CLAUDE.md 6a). Unrefused,
        every step would fail as "no message named 'X'", which reads like a bad path."""
        protocol = str(getattr(self.config.protocol, "value", self.config.protocol))
        if protocol.lower() == "dds":
            raise ConfigError(
                "protocol 'dds' is not supported yet. A DDS payload is a typed "
                "@idl.struct sample rather than an IRS message, so <Payload>, match, "
                "assert and set have nothing to address. Use tcp, udp or multicast.",
                self.source)

    def _endpoints(self) -> dict[str, Any]:
        """`connections[name] -> UnitEndpoint` (`core/connections/config.py:633`)."""
        return self.config.connections

    def _load_interfaces(self) -> dict[str, Any]:
        """`{peer name: Interface}`, via core's own loader, so a `.py` path and a
        dotted name resolve exactly as they do for a real connection. Any failure
        (missing file, two files giving one route two layouts) is a ConfigError
        naming connection.json rather than a traceback from inside core."""
        try:
            return load_interfaces(self.config)
        except Exception as exc:
            raise ConfigError(f"could not load structures: {exc}", self.source) from None


class Link(LinkSpec):
    """A `LinkSpec` with a live connection behind it."""

    def __init__(self, unit_name: str, config_data: dict[str, Any],
                 manager: ConnectionManager, source: str | None = None,
                 connection_name: str | None = None) -> None:
        super().__init__(unit_name, config_data, source)
        # `create` builds the Connection but opens nothing -- `start()` binds. A host
        # passes its own `connection_name`: the manager refuses a name it has seen.
        self.unit: Unit = manager.create(connection_name or unit_name, config_data)

    def start(self, retry: bool = False) -> None:
        self.unit.start(retry=retry)

    def close(self, timeout: float | int | None = 5.0) -> None:
        self.unit.close(timeout=timeout)

    @property
    def active_peers(self) -> set[str]:
        return self.unit.active_units

    def connected_peers(self, names: Sequence[str], timeout: float | None = None) -> bool:
        return self.unit.wait_for_connected_units(list(names), timeout=timeout)
