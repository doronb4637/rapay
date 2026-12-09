"""
Sub-millisecond pacing on Windows, behind two names.

**Ported from `gsim/core_gateway/timing.py`.** eventgen may not import gsim, so this
is a deliberate second copy: a change to one is a change to both. Note that
`high_resolution_clock` holds two PROCESS-wide knobs, so two copies in one process
would fight over the refcount -- fine while eventgen and gsim are separate
processes, and the reason promoting this into `core/tools/` is the right long-term
fix (a `core` change, so it needs asking first).

This module exists because of one measured fact: **`threading.Event.wait` and
`asyncio.sleep` cannot go below the Windows system timer tick.** Both end up in
`WaitForSingleObjectEx`, whose timeout is rounded up to the current tick -- 15.6 ms
by default. Asking either for 1 ms gets you 15.3 ms and 15.5 ms respectively, and it
does not matter what you are sleeping between.

`time.sleep` is the stdlib's one exception. Since CPython 3.11 it uses a
high-resolution waitable timer rather than the tick, so it is unaffected -- but it
still overshoots by up to ~1.4 ms. `sleep_until` therefore sleeps most of the way
and closes the last couple of milliseconds with a yielding spin.

The spin yields with `time.sleep(0)` rather than looping on `perf_counter()` alone.
That is not politeness: a bare Python loop holds the GIL for a whole switch interval
at a time, which would starve the very thread every send marshals onto -- core's
event loop thread.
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
    """`time.time()`, but with sub-millisecond resolution.

    `time.time()` on Windows is `GetSystemTimeAsFileTime`, whose granularity is the
    same system timer tick this module is about -- `time.get_clock_info('time')`
    reports 0.015625 outright. A perfectly paced 1 ms loop logged with it still reads
    as 16 ms steps, so a timing fix looks like it did nothing. Anchoring one
    wall-clock reading to `perf_counter` and adding the monotonic delta keeps a real
    time of day at `perf_counter`'s resolution, and makes consecutive readings
    monotonic into the bargain -- which raw `time.time()`, being adjustable, is not.
    """
    return _ANCHOR_WALL + (time.perf_counter() - _ANCHOR_PERF)


def sleep_until(deadline: float, stop: threading.Event | None = None) -> bool:
    """Block until `time.perf_counter()` reaches `deadline`.

    `deadline` is an ABSOLUTE instant in `perf_counter` space, not a duration. That
    is the point: pacing with `sleep(interval)` after the work makes the real period
    `interval + work`, which at 200 ms of tick and 1 ms of encode is a drift that
    accumulates. Aiming at successive absolute deadlines absorbs the work instead.

    `stop` makes a long wait cancellable: it is waited on for everything except the
    last `COARSE_SLACK_SECONDS`, so a 60 s schedule still tears down instantly.
    Returns True if `stop` was set (the caller should give up).
    """
    remaining = deadline - time.perf_counter()
    if stop is not None and remaining > COARSE_SLACK_SECONDS:
        if stop.wait(remaining - COARSE_SLACK_SECONDS):
            return True

    remaining = deadline - time.perf_counter()
    if remaining > SLEEP_SLACK_SECONDS:
        time.sleep(remaining - SLEEP_SLACK_SECONDS)

    while time.perf_counter() < deadline:
        time.sleep(0)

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
    """Raise the process's timing precision for as long as this is held.

    Two knobs, both process-wide, both refcounted so nesting and concurrent holders
    are safe:

    * `timeBeginPeriod(1)` -- takes the Windows timer tick from 15.6 ms to 1 ms.
      `sleep_until` does not need it (its spin already beats the tick), but
      everything else in the process does: core's asyncio timers, the echo watchdog,
      and every `Event.wait`. It is a SYSTEM setting while held, which is why it is
      scoped to an actually-running fast schedule rather than taken for the life of
      the process.
    * `sys.setswitchinterval(0.001)` -- caps how long another thread can hold the GIL
      against us. Trades throughput for latency, which is the right way round here.
    """
    _CLOCK.acquire()
    try:
        yield
    finally:
        _CLOCK.release()
