"""
`<Send periodic="200">`: a detached loop that holds its cadence.

**Core's `periodic_sending` cannot be used**, for three reasons, and the first alone
settles it:

1. **It encodes the payload ONCE, at schedule time** (`connections/CLAUDE.md` 2a).
   The whole point of `<status value="global.unitStatus"/>` inside a periodic send is
   that the value is re-read every tick. Through core's scheduler the first value
   would be transmitted for ever.
2. It sends via `_do_send` directly on core's event loop, so nothing eventgen logs or
   counts would ever see its own periodic traffic.
3. It is keyed by route in core's own table, so two runs periodic on one route
   would collide inside core rather than being resolved here.

**Absolute deadlines, and overruns skip rather than burst.** Pacing with
`sleep(interval)` after the work makes the real period `interval + work`. Aiming at
successive absolute deadlines absorbs the work. When a tick is missed entirely the
loop realigns to the next deadline and counts it -- a catch-up burst would
misrepresent the traffic pattern the schedule exists to reproduce.

**A loop stops itself when the link drops.** There is no disconnect watcher: core has
no `handle_on_disconnect`, and polling `active_units` produces no edge at all on DDS
or echo-less UDP. The send is the thing that reliably knows, so a `ConnectionError`
retires the loop on the spot -- the same rule core's own echo sender uses ("the link
is provably gone"). Without it a 200 ms loop books five failures a second for ever.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core_gateway.payloads import build_message
from ..core_gateway.registry import Route
from ..core_gateway.timing import TIMER_TICK_SECONDS, high_resolution_clock, sleep_until
from ..usecase import model
from .runner import whole_payload
from .state import Scopes

logger = logging.getLogger("eventgen.scheduler")

#: `(peer name, opcode)` -- the same key core routes on, so "replace, never stack"
#: means the same thing here as there.
ScheduleKey = tuple[str, int]


@dataclass
class Schedule:
    """One running periodic send."""
    key: ScheduleKey
    route: Route
    step: model.Send
    scopes: Scopes
    interval: float
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    """ Counters """
    sent: int = 0
    missed_ticks: int = 0
    errors: int = 0
    last_error: str | None = None
    retired: bool = False

    @property
    def is_fast(self) -> bool:
        """Below the Windows timer tick, so it needs the high-resolution clock."""
        return self.interval < TIMER_TICK_SECONDS * 2


class Scheduler:
    """Every periodic send on one link. Keyed by route; a restart replaces."""

    def __init__(self, send: Callable[[str, Route, Any], None]) -> None:
        """`send(peer, route, message)` transmits one tick to the named peer."""
        self._send = send
        self._schedules: dict[ScheduleKey, Schedule] = {}
        self._lock = threading.Lock()

    """ Control """
    def start(self, route: Route, step: model.Send, scopes: Scopes,
              peer: str) -> Schedule:
        """Begin (or replace) the loop for this route.

        Replacing rather than stacking is why the key is the route: re-running a use
        case that starts a heartbeat must not double the transmission rate, which is
        a fault that looks like the peer misbehaving.
        """
        key = (peer, route.op_code)
        interval = max(step.periodic_ms or 0, 1) / 1000.0
        schedule = Schedule(key=key, route=route, step=step, scopes=scopes,
                            interval=interval)
        with self._lock:
            existing = self._schedules.get(key)
            if existing is not None:
                existing.stop.set()          # signalled, never joined
                logger.info("replacing periodic %s on %s", route.name, peer)
            self._schedules[key] = schedule

        schedule.thread = threading.Thread(
            target=self._pace, args=(schedule,), daemon=True,
            name=f"eventgen-periodic-{peer}-{route.name}")
        schedule.thread.start()
        return schedule

    def stop(self, route: Route, peer: str) -> bool:
        with self._lock:
            schedule = self._schedules.pop((peer, route.op_code), None)
        if schedule is None:
            return False
        schedule.stop.set()
        return True

    def stop_all(self) -> None:
        with self._lock:
            schedules = list(self._schedules.values())
            self._schedules.clear()
        for schedule in schedules:
            schedule.stop.set()

    def stop_peer(self, peer: str) -> int:
        """Every loop aimed at one peer -- what a disconnect retires."""
        with self._lock:
            keys = [key for key in self._schedules if key[0] == peer]
            schedules = [self._schedules.pop(key) for key in keys]
        for schedule in schedules:
            schedule.stop.set()
        return len(schedules)

    """ The loop """
    def _pace(self, schedule: Schedule) -> None:
        clock = high_resolution_clock() if schedule.is_fast else _nothing()
        with clock:
            deadline = time.perf_counter() + schedule.interval
            while not schedule.stop.is_set():
                if sleep_until(deadline, schedule.stop):
                    break
                if not self._tick(schedule):
                    break

                # Realign. A tick missed entirely is counted and skipped, never
                # made up: bursting would misreport the cadence.
                now = time.perf_counter()
                deadline += schedule.interval
                if deadline < now:
                    behind = int((now - deadline) / schedule.interval) + 1
                    schedule.missed_ticks += behind
                    deadline += behind * schedule.interval
        self._retire(schedule)

    def _tick(self, schedule: Schedule) -> bool:
        """One transmission. False means the loop should retire."""
        try:
            # Rebuilt EVERY tick: that is the whole reason core's scheduler is
            # unusable here, and it is what makes `global.unitStatus` live.
            values = _payload(schedule)
            message = build_message(schedule.route, values)
            self._send(schedule.key[0], schedule.route, message)
        except ConnectionError as gone:
            # The link is provably down. Retire rather than booking a failure per
            # tick for the rest of the session.
            schedule.last_error = str(gone)
            logger.info("periodic %s on %s retired: %s",
                        schedule.route.name, schedule.key[0], gone)
            return False
        except Exception as failure:
            # Transient (a peer not yet connected, a value briefly out of range).
            # Count it and try the next tick; never kill a schedule for one error.
            schedule.errors += 1
            schedule.last_error = f"{type(failure).__name__}: {failure}"
            if schedule.errors == 1 or schedule.errors % 100 == 0:
                logger.warning("periodic %s on %s failed (%d): %s",
                               schedule.route.name, schedule.key[0],
                               schedule.errors, failure)
            return True
        if not schedule.stop.is_set():
            schedule.sent += 1
        return True

    def _retire(self, schedule: Schedule) -> None:
        schedule.retired = True
        with self._lock:
            if self._schedules.get(schedule.key) is schedule:
                del self._schedules[schedule.key]

    """ Introspection """
    def active(self) -> list[Schedule]:
        with self._lock:
            return list(self._schedules.values())

    def counters(self) -> dict[str, dict[str, Any]]:
        return {
            f"{peer}/{route_op:#06x}": {
                "message": schedule.route.name,
                "interval_ms": round(schedule.interval * 1000, 3),
                "sent": schedule.sent,
                "missed_ticks": schedule.missed_ticks,
                "errors": schedule.errors,
                "last_error": schedule.last_error,
            }
            for (peer, route_op), schedule in
            [(key, value) for key, value in self._schedules.items()]
        }


def _payload(schedule: Schedule) -> dict[str, Any]:
    """This tick's values, re-resolved from the live scopes."""
    values = whole_payload(schedule.step, schedule.scopes)
    for spec in schedule.step.fields:
        if spec.value is None:
            continue
        cursor = values
        for part in spec.path[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[spec.path[-1]] = spec.value.resolve(schedule.scopes)
    return values


class _nothing:
    """A context manager that does nothing, for a schedule slow enough not to need
    the process-wide clock knobs."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: object) -> bool:
        return False
