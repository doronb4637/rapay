"""
Dispatcher: the single entry point for every inbound message.

It registers one `handle_on_receive` per `(peer, opcode)` for every route a peer
can send, not only the routes a use case uses.

Each message goes first to a use case waiting for it in a `<Receive>`, and only
if none takes it, to a use case it triggers.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from typing import Callable, Protocol

from . import bootstrap  # noqa: F401  -- must precede every `core` import

from ..engine.arrivals import Arrival, next_seq
from ..engine.inbox import Inbox
from .link import Link, Peer
from .registry import Route

logger = logging.getLogger("eventgen.dispatch")

#: `(peer name, opcode)`.
RouteKey = tuple[str, int]


class TriggerSink(Protocol):
    """What the dispatcher hands an unclaimed arrival to.

    MUST return immediately -- admission and queueing only, never a use case step.
    True if a run was actually started, for the counters.
    """

    def __call__(self, arrival: Arrival, peer: Peer, route: Route) -> bool: ...


#: Told about every arrival AFTER it has been routed, so a slow or failing observer
#: can never change who handles a message. Same thread rules as the sink.
Observer = Callable[[Arrival, Route], None]


class Dispatcher:
    """Owns every inbound callback on one link, and routes what arrives."""

    def __init__(self, link: Link, trigger_sink: TriggerSink | None = None,
                 observer: Observer | None = None) -> None:
        self.link = link
        self.trigger_sink = trigger_sink
        self.observer = observer
        self._inboxes: dict[RouteKey, list[Inbox]] = defaultdict(list)
        self._lock = threading.Lock()
        self._installed = False

        """ Counters. `received == claimed_by_run + triggered + unhandled`. """
        self.received = 0
        self.claimed_by_run = 0
        self.triggered = 0
        self.unhandled = 0

    """ Installation -- before unit.start(), once per start """
    def install(self) -> int:
        """Register one callback per route each peer may send; returns how many.
        Calling it again does nothing."""
        if self._installed:
            return 0
        installed = 0
        for peer in self.link.peers.values():
            for route in peer.messages.receive.routes():
                self.link.unit.handle_on_receive(
                    route.op_code, self._callback_for(peer, route),
                    unit_name=peer.name)
                installed += 1
        self._installed = True
        logger.info("%s: %d inbound routes registered across %d peer(s)",
                    self.link.unit_name, installed, len(self.link.peers))
        return installed

    def restore(self, peer_name: str) -> int:
        """Re-register the callbacks core dropped for a peer after an echo timeout;
        returns how many. Routes still registered are skipped."""
        if not self._installed:
            return 0
        peer = self.link.peers[peer_name]
        restored = 0
        for route in peer.messages.receive.routes():
            try:
                self.link.unit.handle_on_receive(
                    route.op_code, self._callback_for(peer, route), unit_name=peer.name)
            except RuntimeError:
                continue            # core's "route already has an on-receive callback"
            restored += 1
        if restored:
            logger.info("%s: %s reconnected; restored %d receive callbacks core dropped "
                        "when it timed out on echo", self.link.unit_name, peer_name, restored)
        return restored

    def uninstall(self) -> None:
        """Release every callback `install` registered, so a later `install` (a
        restart) is not refused as a duplicate. Core's `close()` keeps them."""
        if not self._installed:
            return
        for peer in self.link.peers.values():
            for route in peer.messages.receive.routes():
                self.link.unit.stop_on_receive(route.op_code, peer.name)
        self._installed = False

    def _callback_for(self, peer: Peer, route: Route) -> Callable[[object], None]:
        """The callback for one route. Core passes only the message, so the peer
        and route are bound here. Core logs anything it raises, with peer and opcode."""
        def on_message(message: object) -> None:
            arrival = self.deliver(peer, route, message)
            if self.observer is not None:
                self.observer(arrival, route)
        return on_message

    """ Delivery """
    def deliver(self, peer: Peer, route: Route, message: object) -> Arrival:
        """Route one received message: a waiting `<Receive>` first, else a trigger,
        else count it as unhandled."""
        arrival = Arrival(seq=next_seq(), peer=peer.name, op_code=route.op_code,
                          message=message, received_at=time.perf_counter(),
                          name=route.name)
        self.received += 1

        # 1. Every run waiting on this route gets first refusal, settled inline.
        for inbox in self._waiting(peer.name, route.op_code):
            if inbox.push(arrival):
                self.claimed_by_run += 1
                return arrival

        # 2. Nobody was waiting for it. Does it start a use case?
        if not arrival.claimed and self.trigger_sink is not None:
            if self.trigger_sink(arrival, peer, route):
                self.triggered += 1
                return arrival

        # 3. Neither: normal for traffic only a host (GSim) shows, so count, don't log.
        self.unhandled += 1
        return arrival

    """ Waiter registry -- mutated by run threads, read by the callback thread """
    def register(self, peer_name: str, op_code: int, inbox: Inbox) -> None:
        """Add a run's inbox to the waiters on `(peer, opcode)`."""
        with self._lock:
            self._inboxes[(peer_name, op_code)].append(inbox)

    def unregister(self, peer_name: str, op_code: int, inbox: Inbox) -> None:
        """Remove a run's inbox from the waiters on `(peer, opcode)`."""
        with self._lock:
            waiting = self._inboxes.get((peer_name, op_code))
            if waiting and inbox in waiting:
                waiting.remove(inbox)

    def _waiting(self, peer_name: str, op_code: int) -> list[Inbox]:
        """A copy of the inboxes waiting on `(peer, opcode)`, so the caller can loop
        over it without the lock."""
        with self._lock:
            return list(self._inboxes.get((peer_name, op_code), ()))

    """ Introspection """
    def counters(self) -> dict[str, int]:
        return {
            "received": self.received,
            "claimed_by_run": self.claimed_by_run,
            "triggered": self.triggered,
            "unhandled": self.unhandled,
        }
