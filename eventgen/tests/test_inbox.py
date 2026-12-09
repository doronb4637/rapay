"""
The claim protocol: who gets an inbound message when more than one run wants it.

These are pure unit tests against a synthetic dispatcher -- no sockets, no XML.
They are written before anything is built on top because both failure modes are
silent: a lost claim makes a use case hang (which reads as a peer bug), and a
duplicated one makes the simulated unit answer twice (which is only visible on the
far side of the link).
"""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from eventgen.engine.arrivals import Arrival, next_seq
from eventgen.engine.inbox import Inbox


class FakeMessage:
    """Stands in for an IRS message: all `match` ever needs is `to_dict()`."""

    def __init__(self, **fields: Any) -> None:
        self._fields = fields

    def to_dict(self) -> dict[str, Any]:
        return dict(self._fields)


def arrival(**fields: Any) -> Arrival:
    return Arrival(seq=next_seq(), peer="DTU", op_code=0x0012,
                   message=FakeMessage(**fields), received_at=time.perf_counter(),
                   name="GeneralFlag")


def flag_is(expected: str):
    """The predicate a `<Flag match="..."/>` compiles to."""
    return lambda incoming: incoming.payload.get("Flag") == expected


def wait_until(condition, timeout: float = 2.0) -> bool:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if condition():
            return True
        time.sleep(0.001)
    return False


""" The Send -> Receive race """
def test_a_reply_that_arrived_before_the_receive_step_is_still_matched():
    """The race `receive_message`'s `trigger_function` closes in core, and that
    XML cannot reach because <Send> and <Receive> are separate steps."""
    inbox = Inbox("run-1")
    inbox.push(arrival(Flag="alert"))          # reply lands first

    got = inbox.take(flag_is("alert"), timeout=0.1)

    assert got is not None and got.payload["Flag"] == "alert"
    assert inbox.claimed == 1


def test_an_arrival_rejected_at_push_is_re_tested_once_variables_bind():
    """A `match` on `local.x` cannot be evaluated before `local.x` exists, so a
    non-matching arrival is buffered rather than discarded."""
    inbox = Inbox("run-1")
    blocked = threading.Thread(
        target=lambda: inbox.take(flag_is("system"), timeout=0.05), daemon=True)
    blocked.start()
    assert wait_until(lambda: inbox._pending is not None)

    inbox.push(arrival(Flag="alert"))          # rejected by the armed predicate
    blocked.join(timeout=1)

    assert inbox.claimed == 0
    assert inbox.buffered == 1                 # kept, not dropped
    assert inbox.take(flag_is("alert"), timeout=0.1) is not None


""" Correlation: two runs, two keys """
def test_two_runs_with_different_keys_each_get_their_own_reply():
    """First-armed-FIFO would give run A run B's reply and hang B."""
    alert, system = Inbox("run-alert"), Inbox("run-system")
    both = (alert, system)

    for reply in (arrival(Flag="system"), arrival(Flag="alert")):   # deliberately reversed
        for inbox in both:
            inbox.push(reply)

    got_alert = alert.take(flag_is("alert"), timeout=0.1)
    got_system = system.take(flag_is("system"), timeout=0.1)

    assert got_alert.payload["Flag"] == "alert"
    assert got_system.payload["Flag"] == "system"
    assert got_alert is not got_system


def test_one_arrival_is_claimed_exactly_once():
    """Broadcast-without-claim is what makes a simulated unit answer twice."""
    first, second = Inbox("run-1"), Inbox("run-2")
    reply = arrival(Flag="alert")

    first.push(reply)
    second.push(reply)

    assert first.take(flag_is("alert"), timeout=0.1) is reply
    assert second.take(flag_is("alert"), timeout=0.05) is None
    assert reply.claimed_by == "run-1"
    assert (first.claimed, second.claimed) == (1, 0)


def test_a_copy_claimed_by_another_run_is_dropped_from_our_buffer():
    first, second = Inbox("run-1"), Inbox("run-2")
    reply = arrival(Flag="alert")
    first.push(reply)
    second.push(reply)

    first.take(flag_is("alert"), timeout=0.1)
    second.take(flag_is("alert"), timeout=0.01)

    assert second.buffered == 0


""" The determinism that makes "Receive beats trigger" a rule, not a race """
def test_a_blocked_take_is_claimed_on_the_pushing_thread():
    """`push` returning True is what lets the dispatcher decide, synchronously and
    before it moves on, that no trigger should fire for this message."""
    inbox = Inbox("run-1")
    result: list[Arrival | None] = []
    waiter = threading.Thread(
        target=lambda: result.append(inbox.take(flag_is("alert"), timeout=2.0)),
        daemon=True)
    waiter.start()
    assert wait_until(lambda: inbox._pending is not None)

    reply = arrival(Flag="alert")
    claimed_here = inbox.push(reply)           # settled on THIS thread

    assert claimed_here is True
    assert reply.claimed_by == "run-1"
    waiter.join(timeout=1)
    assert result == [reply]


def test_push_reports_no_claim_when_nothing_is_waiting():
    """The dispatcher reads this as 'nobody wanted it' and fires the trigger."""
    assert Inbox("run-1").push(arrival(Flag="alert")) is False


""" Bounded loss, and the counters that reconcile it """
def test_overflow_is_bounded_and_every_loss_is_counted():
    inbox = Inbox("run-1", capacity=8)

    for _ in range(500):
        inbox.push(arrival(Flag="noise"))

    counters = inbox.counters()
    assert counters["received"] == 500
    assert counters["buffered"] == 8
    assert counters["claimed"] + counters["dropped_overflow"] + counters["buffered"] == 500


def test_a_flood_never_starves_a_matching_reply():
    inbox = Inbox("run-1", capacity=8)
    inbox.push(arrival(Flag="alert"))
    for _ in range(4):
        inbox.push(arrival(Flag="noise"))

    assert inbox.take(flag_is("alert"), timeout=0.1) is not None


""" Failure modes """
def test_timeout_returns_none_rather_than_raising():
    started = time.perf_counter()

    assert Inbox("run-1").take(flag_is("alert"), timeout=0.05) is None
    assert time.perf_counter() - started >= 0.04


def test_a_raising_predicate_is_counted_not_propagated():
    """It would otherwise surface on a core executor thread shared by every link."""
    inbox = Inbox("run-1")

    def broken(_: Arrival) -> bool:
        raise KeyError("Header.Id")

    inbox.push(arrival(Flag="alert"))
    assert inbox.take(broken, timeout=0.02) is None
    assert inbox.counters()["predicate_errors"] >= 1


def test_close_releases_a_blocked_take():
    inbox = Inbox("run-1")
    result: list[Arrival | None] = []
    waiter = threading.Thread(
        target=lambda: result.append(inbox.take(flag_is("alert"), timeout=30.0)),
        daemon=True)
    waiter.start()
    assert wait_until(lambda: inbox._pending is not None)

    inbox.close()
    waiter.join(timeout=1)

    assert result == [None]
    assert inbox.push(arrival(Flag="alert")) is False


""" Concurrency """
@pytest.mark.parametrize("runs", [2, 8])
def test_concurrent_runs_never_double_claim(runs: int):
    inboxes = [Inbox(f"run-{n}") for n in range(runs)]
    replies = [arrival(Flag="alert") for _ in range(50)]
    for reply in replies:
        for inbox in inboxes:
            inbox.push(reply)

    taken: list[Arrival] = []
    lock = threading.Lock()

    def drain(inbox: Inbox) -> None:
        while (got := inbox.take(flag_is("alert"), timeout=0.02)) is not None:
            with lock:
                taken.append(got)

    threads = [threading.Thread(target=drain, args=(inbox,)) for inbox in inboxes]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(taken) == len(set(id(reply) for reply in taken)) == 50
