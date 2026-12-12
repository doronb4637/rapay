"""
Periodic sends: cadence, per-tick re-evaluation, replacement, and retirement.

The per-tick test is the one that justifies not using core's `periodic_sending` at
all: core encodes the payload once at schedule time, so a `<Send periodic>` whose
value is `global.x` would transmit the first value for ever.
"""
from __future__ import annotations

import statistics
import threading
import time

import pytest

from eventgen.core_gateway.registry import LinkMessages
from eventgen.engine.scheduler import Scheduler
from eventgen.engine.state import GlobalRegistry, Scopes
from eventgen.usecase import model
from eventgen.usecase.expr import parse_value

from .conftest import DTU_UNIT, TIFUL_UNIT


@pytest.fixture()
def route(tiful_interface):
    return LinkMessages("DTU", TIFUL_UNIT, DTU_UNIT,
                        tiful_interface).send.resolve("GeneralFlag")


def periodic(interval_ms: int) -> model.Send:
    return model.Send(
        message="GeneralFlag", periodic_ms=interval_ms,
        fields=(model.FieldSpec(path=("Flag",), value=parse_value("ON")),
                model.FieldSpec(path=("value",),
                                value=parse_value("global.unitStatus"))))


class Recorder:
    """Captures every transmission with the instant it happened."""

    def __init__(self) -> None:
        self.at: list[float] = []
        self.values: list[int] = []
        self.lock = threading.Lock()

    def __call__(self, peer, route, message) -> None:
        with self.lock:
            self.at.append(time.perf_counter())
            self.values.append(message.to_dict()["value"])

    def gaps_ms(self) -> list[float]:
        with self.lock:
            return [(b - a) * 1000 for a, b in zip(self.at, self.at[1:])]


@pytest.mark.slow
def test_a_200ms_loop_holds_its_cadence(route):
    """Absolute deadlines, not sleep-after-work: the latter drifts by the cost of
    each encode and send."""
    recorder = Recorder()
    scheduler = Scheduler(recorder)
    scopes = Scopes(GlobalRegistry({"unitStatus": 1}))

    schedule = scheduler.start(route, periodic(200), scopes, "DTU")
    time.sleep(1.3)
    scheduler.stop(route, "DTU")

    gaps = recorder.gaps_ms()
    assert len(gaps) >= 4, f"only {len(recorder.at)} sends in 1.3s"
    assert 190 <= statistics.median(gaps) <= 210, gaps
    assert schedule.missed_ticks == 0
    assert schedule.errors == 0


@pytest.mark.slow
def test_every_tick_re_reads_the_payload(route):
    """The reason core's `periodic_sending` is unusable here: it encodes once."""
    recorder = Recorder()
    scheduler = Scheduler(recorder)
    registry = GlobalRegistry({"unitStatus": 1})

    scheduler.start(route, periodic(20), Scopes(registry), "DTU")
    time.sleep(0.15)
    registry.set("unitStatus", 9)
    time.sleep(0.15)
    scheduler.stop(route, "DTU")

    assert 1 in recorder.values
    assert 9 in recorder.values, "the value never changed on the wire"
    assert recorder.values.index(1) < recorder.values.index(9)


@pytest.mark.slow
def test_restarting_replaces_rather_than_doubling_the_rate(route):
    """Re-running a use case that starts a heartbeat must not double its rate --
    a fault that looks exactly like the peer misbehaving."""
    recorder = Recorder()
    scheduler = Scheduler(recorder)
    scopes = Scopes(GlobalRegistry({"unitStatus": 1}))

    first = scheduler.start(route, periodic(50), scopes, "DTU")
    time.sleep(0.12)
    second = scheduler.start(route, periodic(50), scopes, "DTU")
    time.sleep(0.3)
    scheduler.stop(route, "DTU")

    assert first is not second
    assert len(scheduler.active()) == 0
    gaps = recorder.gaps_ms()
    # A stacked second loop would halve the median gap to ~25ms.
    assert statistics.median(gaps) >= 40, gaps


@pytest.mark.slow
def test_a_connection_error_retires_the_loop_instead_of_failing_per_tick(route):
    """There is no disconnect watcher: the send is the thing that reliably knows the
    link is gone, the same rule core's own echo sender uses."""
    calls = []

    def dead(peer, route, message):
        calls.append(1)
        raise ConnectionError("No active TCP peer for unit 'DTU'")

    scheduler = Scheduler(dead)
    schedule = scheduler.start(route, periodic(20),
                               Scopes(GlobalRegistry({"unitStatus": 1})), "DTU")
    time.sleep(0.2)

    assert len(calls) == 1, "it kept trying after the link was provably gone"
    assert schedule.retired
    assert "No active TCP peer" in schedule.last_error
    assert len(scheduler.active()) == 0


@pytest.mark.slow
def test_a_transient_error_is_counted_and_the_loop_survives(route):
    """A peer not yet connected is transient; one bad tick must not end a schedule."""
    def flaky(peer, route, message):
        raise ValueError("not ready")

    scheduler = Scheduler(flaky)
    schedule = scheduler.start(route, periodic(20),
                               Scopes(GlobalRegistry({"unitStatus": 1})), "DTU")
    time.sleep(0.2)
    scheduler.stop(route, "DTU")

    assert schedule.errors >= 3
    assert schedule.sent == 0
    assert not schedule.retired


@pytest.mark.slow
def test_stop_all_leaves_nothing_running(route):
    scheduler = Scheduler(Recorder())
    scopes = Scopes(GlobalRegistry({"unitStatus": 1}))
    scheduler.start(route, periodic(50), scopes, "DTU")

    scheduler.stop_all()
    time.sleep(0.15)

    assert scheduler.active() == []
