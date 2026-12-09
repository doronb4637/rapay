"""
One run's view of the inbound stream: a bounded buffer plus a place to wait.

This is where "a running use case's `<Receive>` beats a trigger" is actually
decided, and the mechanism is deliberately synchronous:

**A blocked `take()` registers its predicate on the inbox, and `push()` evaluates
it inline, on the dispatcher thread.** So by the time the dispatcher has offered an
arrival to every waiting inbox, the claim has either happened or provably will not
-- and the decision to fire a trigger instead is made on a settled fact rather than
on a race between a notify and a thread start.

Evaluating a run's predicate from another thread is safe precisely because the run
is BLOCKED while it is registered: it cannot be mutating the variables the
predicate closes over.

Two more properties fall out of the buffer:

* **The `<Send>` -> `<Receive>` race is closed.** A reply that arrives before the
  `<Receive>` step is reached is buffered, and `take()` scans the buffer before it
  waits. `receive_message`'s `trigger_function` solves the same problem in core,
  but it cannot be reached from XML where send and receive are separate steps.
* **A buffered arrival is re-tested as variables bind.** A `match` referencing
  `local.x` cannot be evaluated before `local.x` exists, so an arrival rejected at
  push time stays in the buffer and is offered again to the next `take()`.

The buffer is bounded and every loss is counted: an instrument may lose signal a
human asked it to lose, while saying how much.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable

from .arrivals import Arrival

logger = logging.getLogger("eventgen.inbox")

#: Arrivals held per run awaiting a `<Receive>`. A use case correlating against a
#: chatty route needs depth; a runaway peer must not grow it without bound.
DEFAULT_CAPACITY = 256

#: `True` if this arrival is the one the waiting step asked for.
Predicate = Callable[[Arrival], bool]


class Inbox:
    """The arrivals one run may claim, and the counters that reconcile them."""

    def __init__(self, owner: str, capacity: int = DEFAULT_CAPACITY,
                 claiming: bool = True) -> None:
        self.owner = owner
        #: `<Receive shared="true">` observes without consuming: it matches and
        #: returns the arrival but never claims it, so the run that the message is
        #: really for -- or the trigger -- still gets it. An observer that claimed
        #: would silently swallow traffic it was only meant to watch.
        self.claiming = claiming
        self._capacity = capacity
        self._cond = threading.Condition()
        self._buffer: deque[Arrival] = deque()
        self._pending: Predicate | None = None   # set only while a take() is blocked
        self._matched: Arrival | None = None     # claimed for us by push()
        self._closed = False
        #: Observers do not consume, so nothing removes an arrival from their view.
        #: Highest sequence already returned, so a repeated `shared` <Receive> moves
        #: forward instead of re-matching the same message for ever. O(1) and
        #: bounded, at the cost of skipping an arrival delivered out of sequence --
        #: callback bodies run on a pool and may finish out of order
        #: (`core/connections/base.py:549`).
        self._observed_through = 0

        """ Counters -- received == claimed + dropped_overflow + still buffered
            + taken by another run. Every departure is accounted for. """
        self.received = 0
        self.claimed = 0
        self.dropped_overflow = 0
        self.predicate_errors = 0

    """ Dispatcher side -- must never block """
    def push(self, arrival: Arrival) -> bool:
        """Offer `arrival` to this inbox. True if it was claimed here and now."""
        with self._cond:
            if self._closed:
                return False
            self.received += 1

            # A blocked take() gets first refusal, settled synchronously.
            if self._pending is not None and self._matched is None:
                if self._test(self._pending, arrival) and self._acquire(arrival):
                    self._matched = arrival
                    self._cond.notify_all()
                    return self.claiming

            # Not wanted right now. Buffer it: a later take() may want it once its
            # variables are bound, and a step not yet reached certainly will.
            if len(self._buffer) >= self._capacity:
                self._buffer.popleft()
                self.dropped_overflow += 1
            self._buffer.append(arrival)
            self._cond.notify_all()
            return False

    """ Run side -- blocks the run's own thread, never core's """
    def take(self, predicate: Predicate, timeout: float) -> Arrival | None:
        """The first unclaimed arrival satisfying `predicate`, or None on timeout."""
        deadline = time.perf_counter() + timeout
        with self._cond:
            # Scan first: the answer may already be sitting in the buffer.
            already_here = self._scan(predicate)
            if already_here is not None:
                return already_here

            self._pending = predicate
            try:
                while True:
                    if self._matched is not None:
                        matched, self._matched = self._matched, None
                        return matched
                    if self._closed:
                        return None
                    remaining = deadline - time.perf_counter()
                    if remaining <= 0:
                        return None
                    self._cond.wait(remaining)
            finally:
                self._pending = None

    def close(self) -> None:
        """Release anyone waiting and refuse further arrivals."""
        with self._cond:
            self._closed = True
            self._buffer.clear()
            self._cond.notify_all()

    """ Introspection """
    @property
    def buffered(self) -> int:
        with self._cond:
            return len(self._buffer)

    def counters(self) -> dict[str, int]:
        with self._cond:
            return {
                "received": self.received,
                "claimed": self.claimed,
                "dropped_overflow": self.dropped_overflow,
                "predicate_errors": self.predicate_errors,
                "buffered": len(self._buffer),
            }

    """ Internals -- all called with self._cond held """
    def _scan(self, predicate: Predicate) -> Arrival | None:
        """Oldest-first, claiming the first fit and dropping what others took."""
        survivors: deque[Arrival] = deque()
        found: Arrival | None = None
        for arrival in self._buffer:
            if found is None and not arrival.claimed and self._test(predicate, arrival):
                if self._acquire(arrival):
                    found = arrival
                    if self.claiming:
                        continue                # consumed -- drop our copy
            if not arrival.claimed:
                survivors.append(arrival)   # claimed by another run -> drop our copy
        self._buffer = survivors
        return found

    def _acquire(self, arrival: Arrival) -> bool:
        """Take the arrival if we consume, or merely accept it if we observe."""
        if not self.claiming:
            if arrival.seq <= self._observed_through:
                return False                     # already shown to this observer
            self._observed_through = arrival.seq
            self.claimed += 1
            return True
        if not arrival.claim(self.owner):
            return False
        self.claimed += 1
        return True

    def _test(self, predicate: Predicate, arrival: Arrival) -> bool:
        """A predicate that raises must not take out the dispatcher thread.

        The loader validates every field path against the real message class, so
        reaching this is a bug rather than a typo -- but it would surface on a core
        executor thread shared by every link in the process. Count it, log it once
        with a traceback, and let the step time out: the counter is what tells the
        difference between a bad predicate and a dead link.
        """
        try:
            return bool(predicate(arrival))
        except Exception:
            self.predicate_errors += 1
            logger.exception("%s: match predicate raised on %s", self.owner, arrival)
            return False
