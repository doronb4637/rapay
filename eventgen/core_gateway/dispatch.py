"""
The one place inbound messages enter eventgen, and the one rule that orders them.

**Exactly one `handle_on_receive` per `(peer, opcode)`, installed for EVERY route
the peer can send** -- not only the routes some use case waits for. Core drops a
message on an unowned route silently: no log, no counter, no exception
(`core/connections/base.py:434-436`). Registering eagerly is the only way "the peer
sent something nothing handles" is visible at all.

It is also the only arrangement core permits. A route has one owner -- a parked
`receive_message()` future XOR a standing callback, never both, and only ONE
concurrent waiter (`core/connections/_routes.py:85-97`, `:124-134`). Two use cases
waiting on one message, or a use case waiting on a message that also triggers one,
would be a `RuntimeError` at registration. So eventgen never calls
`receive_message`; it owns the callback and fans out itself.

**The precedence rule: a waiting `<Receive>` beats a trigger.** It is settled
synchronously, here, on the callback thread -- `Inbox.push` evaluates a blocked
run's `match` predicate inline and reports whether it claimed. By the time the loop
below finishes, the arrival is either claimed or provably will not be, so the
decision to instantiate a use case instead rests on a fact rather than on a race
between a notify and a thread start.

**Nothing here may block.** The callback runs on the loop's default
`ThreadPoolExecutor`, shared process-wide by every connection in the process
(`base.py:549`), and `_deliver` creates a task per message with no backpressure
(`base.py:467`). A scenario step run here would starve every other link. So this
module pushes, decides, hands off, and returns.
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
        """Register one callback per route the peer may send. Returns how many.

        Tracked by its own flag rather than by whether the link is running: a start
        that fails partway leaves the handlers registered, and re-registering on the
        retry is refused by core (`route ... already has an on-receive callback`) --
        which would turn the everyday start-client-before-server flow into an error.
        """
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
        """Re-register the callbacks core dropped for one peer; returns how many.

        An echo timeout makes core forget a peer's receive callbacks
        (`RouteTable.drop_unit`) while keeping its on-connect callback, so the
        runtime calls this when the peer comes back. A route whose callback is still
        registered is left alone: replacing it would open a gap in which an arriving
        message has no owner and core drops it without a word.
        """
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
        """Core's callback signature is `callback(message)` with no route context
        (`_routes.py:32`), so the peer and opcode are closed over per registration.
        This closure is the only place the peer's configured NAME is available."""
        def on_message(message: object) -> None:
            try:
                arrival = self.deliver(peer, route, message)
                if self.observer is not None:
                    self.observer(arrival, route)
            except Exception:
                # An exception here would be logged and swallowed by core anyway
                # (`base.py:552-555`); log it where the context still exists.
                logger.exception("%s: dispatch failed for %s", peer.name, route)
        return on_message

    """ Delivery """
    def deliver(self, peer: Peer, route: Route, message: object) -> Arrival:
        """One inbound message: offer to waiters, else trigger, else count it."""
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

        # 3. Neither. Core would have dropped this without a word; say so instead.
        self.unhandled += 1
        logger.warning("%s: nothing handles %s -- no <Receive> waiting and no "
                       "<Trigger> declared", self.link.unit_name, arrival)
        return arrival

    """ Waiter registry -- mutated by run threads, read by the callback thread """
    def register(self, peer_name: str, op_code: int, inbox: Inbox) -> None:
        with self._lock:
            self._inboxes[(peer_name, op_code)].append(inbox)

    def unregister(self, peer_name: str, op_code: int, inbox: Inbox) -> None:
        with self._lock:
            waiting = self._inboxes.get((peer_name, op_code))
            if waiting and inbox in waiting:
                waiting.remove(inbox)

    def _waiting(self, peer_name: str, op_code: int) -> list[Inbox]:
        """A snapshot: a run may register or retire while we are iterating."""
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
