"""
One simulated unit, running: link, dispatcher, scheduler, and the runs in flight.

Admission control is on **runs**, not threads. A run blocked in a 30 s `<Receive>`
occupies a thread doing nothing, so a pool sized for CPU would deadlock the moment
one use case waited on another. Instead each admitted run gets its own daemon thread
and the gate is a count -- per trigger (`single` / `restart` / `parallel(n)`) and
globally (`MAX_ACTIVE_RUNS`), with an explicit refusal and a counter rather than a
silent queue.

The trigger sink runs on core's shared executor thread, so it does exactly two
things: arm the new run's inbox (synchronously, injecting the triggering arrival) and
start a thread. Never a step.

**Hosting it (GSim).** `session.load_unit` + `build_runtime` give a `LinkRuntime`;
`start()` / `stop()` run it. While it runs, a host reads and drives it through:

* `globals` -- the unit's state: `snapshot()`, `set_external(name, value)`, and
  `globals.on_change(name, value)` for every change, whoever made it;
* `on_traffic(TrafficEvent)` -- every message sent or received, periodic sends included;
* `on_run_finished(RunReport)` -- every use case run, passed or not;
* `manual_use_cases()` and `start_manual(name)` -- the use cases a person starts.

Every callback runs on an engine thread (core's executor, a run's thread, the
scheduler's) and must return quickly: hand the event to your own queue or loop.
"""
from __future__ import annotations

import itertools
import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..core_gateway.dispatch import Dispatcher
from ..core_gateway.link import Link, Peer
from ..core_gateway.registry import Route
from ..core_gateway.timing import wall_time
from ..errors import ConfigError, RunError
from ..usecase import model
from .arrivals import Arrival
from .report import Results, RunReport
from .runner import Runner
from .scheduler import Scheduler
from .state import GlobalRegistry, Scopes

logger = logging.getLogger("eventgen.runtime")

#: Runs in flight across one unit. A peer flooding a triggering route must refuse
#: loudly rather than fork threads until the process dies.
MAX_ACTIVE_RUNS = 64


@dataclass(frozen=True, slots=True)
class TrafficEvent:
    """One message on the wire, as a host's traffic log shows it."""
    direction: str                  # "sent" or "received"
    peer: str                       # the connections[] name of the other side
    name: str                       # the IRS message class name
    unit_code: int                  # the SENDING unit's code: ours on send, the peer's on receive
    op_code: int
    namespace: str                  # the structures module the message class is defined in
    payload: dict[str, Any]         # `to_dict()`: enums as member names
    at: float                       # wall-clock seconds, sub-millisecond resolution


class LinkRuntime:
    """Everything one link needs to execute use cases against its peers."""

    def __init__(self, link: Link,
                 globals_: GlobalRegistry | None = None,
                 payload_dirs: dict[str, Path] | None = None,
                 max_active_runs: int = MAX_ACTIVE_RUNS) -> None:
        self.link = link
        #: The unit's state: ONE registry shared by the use cases of every peer.
        self.globals = globals_ if globals_ is not None else GlobalRegistry()
        self.payload_dirs = dict(payload_dirs or {})
        self.max_active_runs = max_active_runs
        self.results = Results()
        #: Host callbacks; see the module docstring for the threading rule.
        self.on_traffic: Callable[[TrafficEvent], None] | None = None
        self.on_run_finished: Callable[[RunReport], None] | None = None

        self.dispatcher = Dispatcher(link, trigger_sink=self._on_trigger,
                                     observer=self._observe_arrival)
        self.scheduler = Scheduler(self._send_now)

        self._by_message: dict[tuple[str, int], model.UseCase] = {}
        self._by_connect: dict[str, list[model.UseCase]] = {}
        self._manual: dict[str, model.UseCase] = {}
        self._active: dict[str, Runner] = {}
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._connect_installed = False
        self._payloads: dict[tuple[str, str], dict[str, Any]] = {}

        """ Counters """
        self.refused_busy = 0
        self.refused_at_capacity = 0

    """ Registration """
    def add(self, use_case: model.UseCase) -> None:
        """Index one bound use case by its trigger.

        Two use cases on one message is a ConfigError naming both files -- the
        collision safety a central ROUTING_MAP gave, enforced here by code instead of
        by the convention that a file be named after its message.
        """
        trigger = use_case.trigger
        if trigger.kind == "message":
            if trigger.route is None:
                raise ConfigError(
                    f"trigger message {trigger.message!r} was never bound", use_case.source)
            key = (use_case.peer, trigger.route.op_code)
            clash = self._by_message.get(key)
            if clash is not None:
                raise ConfigError(
                    f"both {clash.source!r} and {use_case.source!r} trigger on "
                    f"{trigger.message!r} from {use_case.peer} -- one message starts "
                    f"one use case", use_case.source)
            self._by_message[key] = use_case
        elif trigger.kind == "connect":
            self._by_connect.setdefault(use_case.peer, []).append(use_case)
        else:
            self._manual[use_case.name.lower()] = use_case

    """ Lifecycle """
    def start(self, retry: bool = False) -> None:
        """Handlers first, then the transport: a peer can have data waiting the
        instant the socket opens. Safe to call again after `stop()`.

        `retry` is core's own unbounded, uncancellable connect retry
        (`core/connections/base.py:270-281`): it blocks until the peer appears, and
        `close()` is a no-op for the whole of that wait because `_started` is still
        False. Off by default for exactly that reason.
        """
        self.dispatcher.install()
        self._install_connect_handlers()
        self.link.start(retry=retry)

    def stop(self, timeout: float = 5.0) -> None:
        """Schedules before the transport, so no tick fires into a link being torn
        down and books a failure per tick for the duration of the teardown.

        Releases every handler afterwards: core's `close()` keeps them, and the next
        `start()` registering them again would be refused as a duplicate.
        """
        self.scheduler.stop_all()
        with self._lock:
            runners = list(self._active.values())
        for runner in runners:
            runner.stop.set()
        self.link.close(timeout=timeout)
        self.dispatcher.uninstall()
        if self._connect_installed:
            for peer_name in self.link.peers:
                self.link.unit.stop_on_connect(peer_name)
            self._connect_installed = False

    def _install_connect_handlers(self) -> None:
        """Core allows one on-connect callback per unit, so this owns it and fans out.

        Installed for EVERY peer, not only those with `onConnect` use cases: an echo
        timeout makes core drop the peer's receive callbacks but keep this one, and
        `_on_connect` is where they are restored.

        It does NOT fire retroactively (`connections/CLAUDE.md` 5c), so a peer already
        live at arm time is fired here -- without that, arming a handshake on a running
        link does nothing until the peer happens to reconnect, which reads as the
        feature being broken on first use.
        """
        if self._connect_installed:
            return
        self._connect_installed = True
        already_live = self.link.active_peers
        for peer_name in self.link.peers:
            self.link.unit.handle_on_connect(
                self._on_connect, unit_name=peer_name)
            if peer_name in already_live:
                self._on_connect(peer_name)

    """ Triggers """
    def _on_trigger(self, arrival: Arrival, peer: Peer, route: Route) -> bool:
        """Called on core's executor thread. Arms and starts; never executes."""
        use_case = self._by_message.get((peer.name, route.op_code))
        if use_case is None:
            return False
        if not arrival.claim(f"trigger:{use_case.name}"):
            return False            # a waiting <Receive> got there first
        return self.start_run(use_case, trigger=arrival) is not None

    def _on_connect(self, peer_name: str) -> None:
        self.dispatcher.restore(peer_name)
        for use_case in self._by_connect.get(peer_name, ()):
            self.start_run(use_case)

    def manual_use_cases(self) -> list[str]:
        """Names of the use cases with `<Trigger manual="true"/>`, in load order --
        the ones a person (or standalone mode) starts."""
        return [use_case.name for use_case in self._manual.values()]

    def run_manual(self, name: str) -> RunReport | None:
        """Standalone mode: run one use case to completion, in the caller's thread."""
        return self.execute(self._manual_named(name))

    def start_manual(self, name: str) -> bool:
        """Start a manual use case on its own thread and return at once.

        Its outcome arrives through `on_run_finished`. Returns False when admission
        refused it (already running under `single`, or at `MAX_ACTIVE_RUNS`).

        Raises:
            ConfigError: no manual use case has that name (case-insensitive).
        """
        return self.start_run(self._manual_named(name)) is not None

    def _manual_named(self, name: str) -> model.UseCase:
        use_case = self._manual.get(name.lower())
        if use_case is None:
            raise ConfigError(f"no manual use case named {name!r} -- have: "
                              f"{', '.join(self.manual_use_cases()) or '(none)'}")
        return use_case

    """ Admission and execution """
    def start_run(self, use_case: model.UseCase,
                  trigger: Arrival | None = None) -> Runner | None:
        runner = self._admit(use_case, trigger)
        if runner is None:
            return None
        thread = threading.Thread(
            target=self._finish, args=(runner,), daemon=True,
            name=f"eventgen-run-{use_case.name}-{runner.run_id}")
        thread.start()
        return runner

    def execute(self, use_case: model.UseCase,
                trigger: Arrival | None = None) -> RunReport | None:
        """Synchronous: admit, run, retire. Used by standalone mode and tests."""
        runner = self._admit(use_case, trigger)
        return None if runner is None else self._finish(runner)

    def _admit(self, use_case: model.UseCase,
               trigger: Arrival | None) -> Runner | None:
        """The gate. Refusals are counted and logged, never silently queued."""
        with self._lock:
            if len(self._active) >= self.max_active_runs:
                self.refused_at_capacity += 1
                logger.error("%s refused: %d runs already active (cap %d)",
                             use_case.name, len(self._active), self.max_active_runs)
                return None

            running = [r for r in self._active.values()
                       if r.use_case.name == use_case.name]
            policy = use_case.trigger.concurrency
            if running and policy == "single":
                self.refused_busy += 1
                logger.info("%s already running; this trigger is dropped (single)",
                            use_case.name)
                return None
            if running and policy == "restart":
                for stale in running:
                    stale.stop.set()
            if running and policy == "parallel" and len(running) >= use_case.trigger.limit:
                self.refused_busy += 1
                logger.info("%s at its parallel limit of %d", use_case.name,
                            use_case.trigger.limit)
                return None

            run_id = f"{use_case.name}#{next(self._ids)}"
            runner = Runner(
                use_case=use_case,
                scopes=Scopes(self.globals,
                              _initial_locals(use_case), trigger),
                sender=_LinkSender(self, use_case.peer),
                run_id=run_id, trigger=trigger)
            self._active[run_id] = runner

        # Armed OUTSIDE the admission lock but still on the calling (dispatcher)
        # thread, before any step runs -- so a reply that arrives while the run's
        # thread is still starting is buffered rather than lost.
        runner.arm(self.dispatcher.register)
        return runner

    def _finish(self, runner: Runner) -> RunReport:
        try:
            report = runner.run()
        finally:
            runner.disarm(self.dispatcher.unregister)
            with self._lock:
                self._active.pop(runner.run_id, None)
        self.results.add(report)
        logger.info("%s", report.timeline())
        if self.on_run_finished is not None:
            self.on_run_finished(report)
        return report

    """ Sending """
    def _send_now(self, route: Route, message: Any) -> None:
        peer = self._peer_for(route)
        self.link.unit.send_message(message, unit_name=peer)
        self._observe_sent(peer, route, message)

    """ Traffic -- only built when a host listens """
    def _observe_sent(self, peer: str, route: Route, message: Any) -> None:
        if self.on_traffic is not None:
            self.on_traffic(TrafficEvent("sent", peer, route.name, route.unit_code,
                                         route.op_code, route.defined_in,
                                         message.to_dict(), wall_time()))

    def _observe_arrival(self, arrival: Arrival, route: Route) -> None:
        if self.on_traffic is not None:
            self.on_traffic(TrafficEvent("received", arrival.peer, arrival.name,
                                         route.unit_code, arrival.op_code, route.defined_in,
                                         arrival.payload, wall_time()))

    def _peer_for(self, route: Route) -> str:
        peer = self.link.peer_by_unit_code(route.unit_code)
        if peer is not None:
            return peer.name
        # An outbound route carries OUR unit code, so it matches no peer; with one
        # peer configured there is no ambiguity to resolve.
        if len(self.link.peers) == 1:
            return next(iter(self.link.peers))
        raise RunError(f"cannot tell which peer {route} is for")

    def payload_file(self, peer: str, name: str | None) -> dict[str, Any]:
        """A pre-canned `<Send payload="...">` body, read once and cached."""
        if not name:
            return {}
        cached = self._payloads.get((peer, name))
        if cached is not None:
            return cached
        directory = self.payload_dirs.get(peer)
        if directory is None:
            raise RunError(f"no payload directory for peer {peer!r}, cannot read {name!r}")
        path = directory / name
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise RunError(f"no payload file at {path}") from None
        except json.JSONDecodeError as bad:
            raise RunError(f"{path} is not valid JSON: {bad}") from None
        self._payloads[(peer, name)] = loaded
        return loaded

    """ Introspection """
    def counters(self) -> dict[str, Any]:
        with self._lock:
            active = len(self._active)
        return {
            "dispatch": self.dispatcher.counters(),
            "active_runs": active,
            "refused_busy": self.refused_busy,
            "refused_at_capacity": self.refused_at_capacity,
            "periodic": self.scheduler.counters(),
        }


class _LinkSender:
    """The `Sender` port, bound to one runtime and one peer."""

    def __init__(self, runtime: LinkRuntime, peer: str) -> None:
        self.runtime = runtime
        self.peer = peer

    def send(self, route: Route, message: Any) -> None:
        self.runtime.link.unit.send_message(message, unit_name=self.peer)
        self.runtime._observe_sent(self.peer, route, message)

    def start_periodic(self, route: Route, step: model.Send, scopes: Scopes) -> None:
        self.runtime.scheduler.start(route, step, scopes, self.peer)

    def stop_periodic(self, route: Route | None) -> None:
        if route is not None:
            self.runtime.scheduler.stop(route, self.peer)

    def payload_file(self, name: str | None) -> dict[str, Any]:
        return self.runtime.payload_file(self.peer, name)


def _initial_locals(use_case: model.UseCase) -> dict[str, Any]:
    """`<VariablesDefinition>` -> a fresh dict per run.

    Fresh per run, not shared: two concurrent runs of one use case correlating on
    different values is the case the whole claim protocol exists for, and sharing
    locals would break it in a way no test of a single run would reveal.
    """
    from ..usecase.loader import materialise      # local: loader imports the model
    return {variable.name: materialise(variable) for variable in use_case.variables}
