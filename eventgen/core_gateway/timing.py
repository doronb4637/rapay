"""
Precise pacing on Windows, where ordinary waits round up to the 15.6 ms timer tick.

`sleep_until` waits for an absolute deadline, `high_resolution_clock` raises the
process's timer precision while held (refcounted), and `wall_time` is a time of day
at `perf_counter` resolution. GSim imports this copy; there must be only one.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator

#: Handed back from `stop.wait()` this far out from the deadline, so a wait which
#: returns a full timer tick late still lands *before* it. Must stay comfortably
#: above 15.6 ms for that to hold.
COARSE_SLACK_SECONDS = 0.020

#: `time.sleep` overshoots its request by up to ~1.4 ms. Stopping this far short and
#: spinning the remainder is what keeps the overshoot off the deadline.
SLEEP_SLACK_SECONDS = 0.002

#: Below this, `Event.wait` is not merely imprecise but useless -- it IS the Windows
#: timer tick. Callers use it to decide whether a schedule needs the fast clock.
TIMER_TICK_SECONDS = 0.0156

#: Held while `high_resolution_clock()` is in scope. 5 ms (the default) means a
#: CPU-bound thread can hold the GIL straight through a 1 ms deadline.
FAST_SWITCH_INTERVAL = 0.001

#: Wall clock anchored to `perf_counter` once, at import. See `wall_time()`.
_ANCHOR_WALL = time.time()
_ANCHOR_PERF = time.perf_counter()


def wall_time() -> float:
    """`time.time()` at `perf_counter` resolution, and monotonic. Plain
    `time.time()` on Windows moves in 15.6 ms steps."""
    return _ANCHOR_WALL + (time.perf_counter() - _ANCHOR_PERF)


def sleep_until(deadline: float, stop: threading.Event | None = None) -> bool:
    """Block until `time.perf_counter()` reaches `deadline`, an ABSOLUTE instant,
    so a periodic loop's own work never stretches its period.

    `stop` is waited on for all but the last `COARSE_SLACK_SECONDS`, so a long wait
    ends at once when it is set. Returns True if `stop` was set."""
    remaining = deadline - time.perf_counter()
    if stop is not None and remaining > COARSE_SLACK_SECONDS:
        if stop.wait(remaining - COARSE_SLACK_SECONDS):
            return True

    remaining = deadline - time.perf_counter()
    if remaining > SLEEP_SLACK_SECONDS:
        time.sleep(remaining - SLEEP_SLACK_SECONDS)

    while time.perf_counter() < deadline:
        time.sleep(0)   # yield the GIL: a bare spin starves core's loop thread

    return bool(stop is not None and stop.is_set())


class _HighResolutionClock:
    """Refcount around the two process-wide knobs, so N concurrent fast schedules
    acquire once and the last one out restores what was there."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._depth = 0
        self._previous_switch_interval: float | None = None
        # Absent off Windows, and `WinDLL` itself can fail in a stripped
        # environment. Either way the spin in `sleep_until` still works; only the
        # OS-wide tick stays coarse, which affects everything EXCEPT us.
        self._winmm = None
        if sys.platform == "win32":
            try:
                self._winmm = ctypes.WinDLL("winmm")
            except OSError:
                self._winmm = None

    def acquire(self) -> None:
        with self._lock:
            self._depth += 1
            if self._depth > 1:
                return
            if self._winmm is not None:
                self._winmm.timeBeginPeriod(1)
            self._previous_switch_interval = sys.getswitchinterval()
            sys.setswitchinterval(FAST_SWITCH_INTERVAL)

    def release(self) -> None:
        with self._lock:
            self._depth -= 1
            if self._depth > 0:
                return
            self._depth = 0
            if self._winmm is not None:
                self._winmm.timeEndPeriod(1)
            if self._previous_switch_interval is not None:
                sys.setswitchinterval(self._previous_switch_interval)
                self._previous_switch_interval = None


_CLOCK = _HighResolutionClock()


@contextmanager
def high_resolution_clock() -> Iterator[None]:
    """While held: the Windows timer tick drops to 1 ms (`timeBeginPeriod(1)`,
    system-wide) and the GIL switch interval to 1 ms. Refcounted, so nesting and
    concurrent holders are safe; hold it only while a fast schedule runs."""
    _CLOCK.acquire()
    try:
        yield
    finally:
        _CLOCK.release()
