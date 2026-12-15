"""
One use case run: the step interpreter, on its own thread.

**Never on core's thread.** Every inbound message reaches eventgen on the loop's
default `ThreadPoolExecutor`, shared process-wide by every connection
(`core/connections/base.py:549`). A `<Receive>` blocking there would starve every
other link in the process, so the dispatcher only ever enqueues and a run gets its
own daemon thread.

**Its inbox is armed before its thread exists.** `Runner.arm()` is called on the
dispatcher thread, synchronously, and the triggering arrival is injected there --
otherwise a fast peer's follow-up lands in the gap between "trigger fired" and "run
thread started" and the use case times out intermittently, which is the same race
the buffer exists to close on the `<Send>` -> `<Receive>` side.

**Stop is signalled, never joined.** Abort may be called from the dispatcher while
this run is inside `send_message`, blocked on core's loop; joining there would
deadlock the thread the send is waiting on.
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from typing import Any, Callable, Iterable, Sequence

from ..core_gateway.fieldpath import ABSENT, resolve_path
from ..core_gateway.payloads import build_message
from ..core_gateway.registry import Route
from ..errors import AssertionFailed, ReceiveTimeout, RunError
from ..usecase import model
from ..usecase.expr import Reference, Value, interpolate
from .arrivals import Arrival
from .inbox import Inbox
from .report import RunReport, StepRecord
from .state import Scopes

logger = logging.getLogger("eventgen.runner")

#: A `<Terminate>` unwinds to the top of the sequence rather than returning through
#: every nested `<If>`; this is the signal it raises.
class _Terminated(Exception):
    def __init__(self, status: str) -> None:
        self.status = status
        super().__init__(status)


class Runner:
    """Executes one `UseCase` against one peer."""

    def __init__(self, use_case: model.UseCase, scopes: Scopes, sender: "Sender",
                 run_id: str, trigger: Arrival | None = None,
                 capacity: int | None = None) -> None:
        self.use_case = use_case
        self.scopes = scopes
        self.sender = sender
        self.run_id = run_id
        self.trigger = trigger
        self.stop = threading.Event()
        self.inbox = Inbox(run_id, **({"capacity": capacity} if capacity else {}))
        self.report = RunReport(run_id=run_id, use_case=use_case.name,
                                peer=use_case.peer, source=use_case.source)
        self._armed: list[tuple[str, int]] = []

    """ Arming -- on the dispatcher thread, before the run thread starts """
    def arm(self, register: Callable[[str, int, Inbox], None]) -> None:
        """Register this run's inbox for every route its `<Receive>`s may want."""
        for peer_name, op_code in self.use_case.inbound_interest:
            register(peer_name, op_code, self.inbox)
            self._armed.append((peer_name, op_code))
        if self.trigger is not None:
            self.scopes.trigger = self.trigger

    def disarm(self, unregister: Callable[[str, int, Inbox], None]) -> None:
        for peer_name, op_code in self._armed:
            unregister(peer_name, op_code, self.inbox)
        self._armed.clear()
        self.inbox.close()

    """ Execution """
    def run(self) -> RunReport:
        self.report.started_at = time.perf_counter()
        try:
            self._execute(self.use_case.sequence)
            self.report.finish("PASSED")
        except _Terminated as stopped:
            self.report.finish(stopped.status)
        except (RunError, AssertionFailed, ReceiveTimeout) as failure:
            self.report.finish("FAILED", str(failure))
            logger.error("%s: %s", self.run_id, failure)
        except Exception as unexpected:            # never kill the engine
            self.report.finish("ERROR", f"{type(unexpected).__name__}: {unexpected}")
            logger.exception("%s: unexpected failure", self.run_id)
        self.report.counters = self.inbox.counters()
        return self.report

    def _execute(self, sequence: Sequence[model.Step]) -> None:
        for step in sequence:
            if self.stop.is_set():
                raise _Terminated("ABORTED")
            self._step(step)

    def _step(self, step: model.Step) -> None:
        record = StepRecord(step_id=step.id or type(step).__name__.lower(),
                            action=type(step).__name__, at=time.perf_counter())
        # Recorded BEFORE it runs, so an `<If>` appears above the steps it contains.
        # Appending on completion put every nested step ahead of its parent, which
        # is exactly backwards for reading a failure.
        self.report.steps.append(record)
        try:
            self._dispatch(step)
        except _Terminated:
            # Control flow, not a fault: `<Terminate>` unwinds out of nested
            # `<If>` blocks, and recording it as a failed step would make every
            # deliberately-ended run read as broken.
            record.finish(None)
            raise
        except Exception as failure:
            record.finish(str(failure))
            raise
        record.finish(None)

    def _dispatch(self, step: model.Step) -> None:
        if isinstance(step, model.Send):
            return self._send(step)
        if isinstance(step, model.Receive):
            return self._receive(step)
        if isinstance(step, model.Process):
            return self._process(step)
        if isinstance(step, model.If):
            return self._branch(step)
        if isinstance(step, model.Set):
            return self._assign(step)
        if isinstance(step, model.Wait):
            return self._wait(step)
        if isinstance(step, model.StopPeriodic):
            return self.sender.stop_periodic(step.route)
        if isinstance(step, model.Log):
            logger.info("%s: %s", self.run_id, interpolate(step.text, self.scopes))
            return None
        if isinstance(step, model.Terminate):
            raise _Terminated(step.status)
        raise RunError(f"no handler for step {type(step).__name__}")

    """ Steps """
    def _send(self, step: model.Send) -> None:
        route = self._route(step.route, step.message)
        if step.is_periodic:
            # Detached: the loop outlives this step and this run, keyed by route so a
            # second start replaces rather than doubling the rate.
            self.sender.start_periodic(route, step, self.scopes)
            return
        self.sender.send(route, build_message(route, self._payload(step, route)))

    def _payload(self, step: model.Send, route: Route) -> dict[str, Any]:
        values: dict[str, Any] = dict(self.sender.payload_file(step.payload_file))
        values.update(whole_payload(step, self.scopes))
        for spec in step.fields:
            if spec.value is None:
                continue
            _write(values, spec.path, spec.value.resolve(self.scopes))
        return values

    def _receive(self, step: model.Receive) -> None:
        route = self._route(step.route, step.message)
        matchers = [(spec.path, spec.match) for spec in step.fields
                    if spec.match is not None]

        def wanted(arrival: Arrival) -> bool:
            return all(_read(arrival.payload, path) == value.resolve(self.scopes)
                       for path, value in matchers)

        timeout = max(step.timeout_ms, 0) / 1000.0
        arrival = self.inbox.take(wanted, timeout)
        if arrival is None:
            raise ReceiveTimeout(
                f"{step.id or 'receive'}: no {route.name} from "
                f"{self.use_case.peer} within {step.timeout_ms}ms"
                + (f" matching {self._describe(matchers)}" if matchers else ""))
        self._apply(step.fields, arrival.payload, route, step.id or "receive")

    def _process(self, step: model.Process) -> None:
        if self.trigger is None:
            raise RunError(
                "<Process> needs a triggering message, and this run has none -- "
                "it is only usable in a use case started by <Trigger message=...>")
        self._apply(step.fields, self.trigger.payload, None, step.id or "process")

    def _branch(self, step: model.If) -> None:
        taken = step.expression.evaluate(self.scopes)
        self._execute(step.then if taken else step.otherwise)

    def _assign(self, step: model.Set) -> None:
        target = step.target
        index = None if target.index is None else target.index.resolve(self.scopes)
        self.scopes.assign(target.scope, target.parts, index,
                           step.value.resolve(self.scopes), str(target))

    def _wait(self, step: model.Wait) -> None:
        # `stop.wait` rather than `sleep`, so an abort does not have to outlast it.
        if self.stop.wait(max(step.duration_ms, 0) / 1000.0):
            raise _Terminated("ABORTED")

    """ Field application: assert, then bind """
    def _apply(self, specs: Iterable[model.FieldSpec], payload: dict[str, Any],
               route: Route | None, where: str) -> None:
        for spec in specs:
            if spec.expect is not None:
                expected = spec.expect.resolve(self.scopes)
                actual = _read(payload, spec.path)
                if actual != expected:
                    raise AssertionFailed(
                        f"{where}: expected {spec.name} == {expected!r}, "
                        f"got {actual!r}")
            if spec.target is not None:
                value = _read(payload, spec.path)
                if value is ABSENT:
                    raise RunError(f"{where}: {spec.name} is not in the message")
                index = (None if spec.target.index is None
                         else spec.target.index.resolve(self.scopes))
                self.scopes.assign(spec.target.scope, spec.target.parts, index,
                                   value, str(spec.target))

    """ Helpers """
    def _route(self, route: Route | None, name: str) -> Route:
        if route is None:
            raise RunError(
                f"{name!r} was never bound to a route -- the use case was executed "
                f"without being bound (a loader bug, not a config one)")
        return route

    def _describe(self, matchers: list[tuple[tuple[str, ...], Value]]) -> str:
        return ", ".join(f"{'.'.join(path)}={value.resolve(self.scopes)!r}"
                         for path, value in matchers)


def _read(payload: dict[str, Any], path: tuple[str, ...]) -> Any:
    return resolve_path(payload, path)


def whole_payload(step: model.Send, scopes: Scopes) -> dict[str, Any]:
    """`<Payload value="global.x"/>`, copied so field elements never write into the global."""
    if step.payload_value is None:
        return {}
    value = step.payload_value.resolve(scopes)
    if not isinstance(value, dict):
        raise RunError(f"<Payload value={step.payload_value}> is {type(value).__name__}, "
                       f"not a struct or message")
    return copy.deepcopy(value)


def _write(values: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """Nested `<Payload>` elements build a nested dict for `from_dict`."""
    cursor = values
    for part in path[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[path[-1]] = value


class Sender:
    """What a run needs from the outside world, and nothing more.

    A narrow port rather than the `Link` itself: it is what lets the interpreter be
    tested with no sockets, and it is the seam a periodic scheduler plugs into.
    """

    def send(self, route: Route, message: Any) -> None: ...
    def start_periodic(self, route: Route, step: model.Send, scopes: Scopes) -> None: ...
    def stop_periodic(self, route: Route | None) -> None: ...
    def payload_file(self, name: str | None) -> dict[str, Any]: ...
