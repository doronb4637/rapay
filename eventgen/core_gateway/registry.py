"""
A read-only, per-link view of the IRS registry: message NAME -> route.

This is the file that replaces `OPCODE_MAP.xml`. The hand-written map had already
drifted from the ICD on every entry (`getGeneralFlag` mapped to `0x0001`, where
`core/IRS/Structures/Tiful/tiful_to_dtu.py` registers `GetGeneralFlag` at `0x0011`
and `0x0001` on that unit is really `ArrayOfAreas`), so the name index is DERIVED
from `IRS.irs_parser.list_routes` instead -- there is one source of truth for
`(unitCode, opCode) -> message class`, and it is the structures file.

Two things make this more than a dict comprehension:

**Direction.** Our own unit code and the peer's are different, and a route resolves
against whichever applies: ours when we SEND, theirs when we RECEIVE
(`connections/CLAUDE.md` 3). One opcode routinely carries two different messages in
the two directions -- `GeneralFlag` (unit `0x01`) and `SetGeneralFlag` (unit `0x02`)
both sit on `0x0012` -- so a single flat index cannot express the link at all.
`LinkMessages` holds one index per direction.

**Ambiguity.** A name is NOT a unique key even within one unit code:
`core/IRS/Structures/Test/test_messages.py` registers one class `Text` on 22 routes,
`(1, 10)` and `(1, 11)` among them. Resolving such a name silently picks whichever
dict insertion won, so `resolve()` raises and names every candidate opcode, and the
use case says which it meant with an explicit `opcode=`.

Everything here goes through `irs_parser`, never the registry dicts: a structures
file describes ONE link, so which layout answers a route depends on which module the
link declared, and duplicating that lookup order is how eventgen would end up
executing against a different message than core would actually parse.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from core.IRS.irs_parser import (
    IRSAmbiguousError,
    IRSDataError,
    IRSNotFoundError,
    list_routes,
)

from ..errors import AmbiguousMessage, MessageNotFound

#: Re-exported so the layers above can catch what core raises without importing
#: core themselves -- nothing outside `core_gateway` reaches into IRS directly.
__all__ = [
    "Route", "MessageIndex", "LinkMessages",
    "IRSAmbiguousError", "IRSDataError", "IRSNotFoundError",
]


@dataclass(frozen=True, slots=True)
class Route:
    """One message layout, resolved for one link in one direction."""
    name: str                       # the IRS class name, as declared
    unit_code: int                  # ours when sending, the peer's when receiving
    op_code: int
    message_class: type
    defined_in: str                 # the structures module that registered it
    namespaces: tuple[str, ...]     # the link's scope, handed to irs_to_bytes/parse_irs

    def __str__(self) -> str:
        return f"{self.name} (unit=0x{self.unit_code:02X}, op=0x{self.op_code:04X})"


class MessageIndex:
    """Every message one unit code may carry, within one namespace scope.

    `direction` and `link` are carried only so an error can say which side of which
    link it is talking about -- a bare "unknown message" is useless in a process
    holding four links open.
    """

    def __init__(self, unit_code: int, namespaces: Sequence[str] | None,
                 direction: str, link: str) -> None:
        self.unit_code = unit_code
        self.namespaces: tuple[str, ...] = tuple(namespaces or ())
        self.direction = direction
        self.link = link

        by_name: dict[str, list[Route]] = {}
        by_opcode: dict[int, Route] = {}
        # An empty scope means UNSCOPED -- every registered module -- which is what
        # a link declaring no `Structures` gets, exactly as in core.
        for op_code, message_class, namespace in list_routes(
                unit_code, self.namespaces or None):
            route = Route(
                name=message_class.__name__,
                unit_code=unit_code,
                op_code=op_code,
                message_class=message_class,
                defined_in=namespace,
                namespaces=self.namespaces,
            )
            # Two namespaces registering the SAME class on one opcode is not a
            # conflict, just the same route seen twice; keep the first. Two
            # DIFFERENT classes on one opcode is core's own IRSAmbiguousError,
            # raised at resolution rather than pre-empted here.
            existing = by_opcode.get(op_code)
            if existing is not None and existing.message_class is message_class:
                continue
            by_opcode.setdefault(op_code, route)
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
        """A structures file loaded by PATH registers under a synthetic namespace
        mirroring the whole directory tree (`irs_structures.C__.Projects...`), which
        buries the one part a reader needs. Keep the tail."""
        return [".".join(name.split(".")[-2:]) for name in self.namespaces]

    @staticmethod
    def _opcodes(routes: Sequence[Route]) -> str:
        return ", ".join(f"0x{route.op_code:04X}" for route in routes)


class LinkMessages:
    """Both directions of one link: what we may send, what the peer may send.

    `send` is indexed by OUR unit code because `irs_to_bytes` is called with it (the
    receiver needs to know who sent the message); `receive` is indexed by the PEER's,
    because `parse_irs` selects the layout by the sender's code.
    """

    def __init__(self, link: str, own_unit_code: int, peer_unit_code: int,
                 namespaces: Sequence[str] | None) -> None:
        self.link = link
        self.own_unit_code = own_unit_code
        self.peer_unit_code = peer_unit_code
        self.send = MessageIndex(own_unit_code, namespaces, "send", link)
        self.receive = MessageIndex(peer_unit_code, namespaces, "receive", link)
