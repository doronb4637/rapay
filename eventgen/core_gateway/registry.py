"""
Message name -> route for one link, built from the link's IRS `Interface`.

There is one index per direction: what we send (our unit code) and what the peer
sends (its unit code). A name that matches several opcodes raises until the use
case picks one with `opcode=`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.IRS.irs_parser import (
    Interface,
    IRSAmbiguousError,
    IRSDataError,
    IRSNotFoundError,
)

from ..errors import AmbiguousMessage, MessageNotFound

#: Re-exported so the layers above can catch what core raises without importing
#: core themselves -- nothing outside `core_gateway` reaches into IRS directly.
__all__ = [
    "Interface", "Route", "MessageIndex", "LinkMessages",
    "IRSAmbiguousError", "IRSDataError", "IRSNotFoundError",
]


@dataclass(frozen=True, slots=True)
class Route:
    """One message layout, resolved for one link in one direction."""
    name: str                       # the IRS class name, as declared
    unit_code: int                  # ours when sending, the peer's when receiving
    op_code: int
    message_class: type
    defined_in: str                 # the structures module the class is defined in
    namespaces: tuple[str, ...]     # the link's structures modules, for messages

    def __str__(self) -> str:
        return f"{self.name} (unit=0x{self.unit_code:02X}, op=0x{self.op_code:04X})"


class MessageIndex:
    """Every message one unit code may carry on one link.

    `direction` and `link` are carried only so an error can say which side of which
    link it is talking about -- a bare "unknown message" is useless in a process
    holding four links open.
    """

    def __init__(self, unit_code: int, interface: Interface,
                 direction: str, link: str) -> None:
        self.unit_code = unit_code
        self.namespaces: tuple[str, ...] = interface.namespaces
        self.direction = direction
        self.link = link

        by_name: dict[str, list[Route]] = {}
        by_opcode: dict[int, Route] = {}
        for op_code, message_class in interface.routes(unit_code):
            route = Route(
                name=message_class.__name__,
                unit_code=unit_code,
                op_code=op_code,
                message_class=message_class,
                defined_in=message_class.__module__,
                namespaces=self.namespaces,
            )
            by_opcode[op_code] = route
            by_name.setdefault(route.name.lower(), []).append(route)

        self._by_name = {name: tuple(routes) for name, routes in by_name.items()}
        self._by_opcode = by_opcode

    """ Lookup """
    def resolve(self, name: str, op_code: int | None = None,
                source: str | None = None) -> Route:
        """The route `name` means on this link, in this direction.

        Message names match case-insensitively, as the spec requires. FIELD names
        do not, because they are Python attributes on the message class.
        """
        candidates = self._by_name.get(name.strip().lower())
        if not candidates:
            known = ", ".join(self.names()) or "(none registered)"
            raise MessageNotFound(
                f"no message named {name!r} that {self._who()} -- known: {known}",
                source)

        if op_code is not None:
            for route in candidates:
                if route.op_code == op_code:
                    return route
            raise MessageNotFound(
                f"{name!r} {self._who()}, but not on opcode 0x{op_code:04X} -- "
                f"it is registered on {self._opcodes(candidates)}",
                source)

        if len(candidates) > 1:
            hint = f'opcode="0x{candidates[0].op_code:04X}"'
            raise AmbiguousMessage(
                f"{name!r} {self._who()} on {len(candidates)} opcodes "
                f"({self._opcodes(candidates)}); say which one with {hint}",
                source)
        return candidates[0]

    def by_opcode(self, op_code: int) -> Route | None:
        """The route an arriving opcode names -- for the dispatcher, logs and reports."""
        return self._by_opcode.get(op_code)

    def names(self) -> list[str]:
        return sorted(routes[0].name for routes in self._by_name.values())

    def routes(self) -> list[Route]:
        return sorted(self._by_opcode.values(), key=lambda route: route.op_code)

    """ Diagnostics """
    def _who(self) -> str:
        scope = f" [structures: {', '.join(self._short_namespaces())}]" \
            if self.namespaces else ""
        return (f"unit 0x{self.unit_code:02X} can {self.direction} "
                f"on link {self.link!r}{scope}")

    def _short_namespaces(self) -> list[str]:
        """A structures file loaded by PATH is imported under a synthetic namespace
        mirroring the whole directory tree (`irs_structures.C__.Projects...`), which
        buries the one part a reader needs. Keep the tail."""
        return [".".join(name.split(".")[-2:]) for name in self.namespaces]

    @staticmethod
    def _opcodes(routes: Sequence[Route]) -> str:
        return ", ".join(f"0x{route.op_code:04X}" for route in routes)


class LinkMessages:
    """Both directions of one link: what we may send, what the peer may send.

    `send` is indexed by OUR unit code because a message is encoded with it (the
    receiver needs to know who sent the message); `receive` is indexed by the PEER's,
    because core selects the layout by the sender's code.
    """

    def __init__(self, link: str, own_unit_code: int, peer_unit_code: int,
                 interface: Interface) -> None:
        self.link = link
        self.own_unit_code = own_unit_code
        self.peer_unit_code = peer_unit_code
        self.send = MessageIndex(own_unit_code, interface, "send", link)
        self.receive = MessageIndex(peer_unit_code, interface, "receive", link)
