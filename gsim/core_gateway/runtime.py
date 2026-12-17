"""
GSim's own connection registry, message logs, and the thread bridge that gets
`core`'s callbacks out to the UI.

Three things about `core` drive this design:

1. **`Connection`'s public API is blocking and synchronous** -- `send_message`,
   `start`, `close` each marshal onto core's single background event loop and
   block the caller (`base._EventLoopThread.await_coroutine`). They must never
   be awaited from the FastAPI event loop. Every route that touches this module
   is therefore declared `def`, not `async def`, so Starlette runs it in its
   threadpool.

2. **Inbound callbacks arrive on executor threads.** `Connection._run_callback`
   invokes handlers via `run_in_executor(...)`, so a callback body runs on an
   arbitrary worker thread with no event loop. Publishing to WebSocket clients
   therefore hops threads through `loop.call_soon_threadsafe`.

3. **GSim owns the registry, `ConnectionManager` is used as a factory.** Core's
   manager has `create`/`get`/`shutdown_all` but no per-connection removal, and
   `_connections` is private. Rather than reach into it, GSim keeps its own
   record dict as the UI's source of truth and lets the manager keep its entry
   as an exit-time safety net -- `Connection.close()` is documented idempotent,
   so `shutdown_all()` double-closing an already-deleted connection is a no-op.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from . import bootstrap  # noqa: F401

from core.connections.manager import ConnectionManager

from . import dds as dds_topics
from . import registry as message_registry
from .behaviours import BehaviourEngine
from .filters import FilterSet
from .payloads import Prepared, prepare_message
from .registry import Interface
from .routekey import route_label
from .units import UnitHost, load_unit_dir
from eventgen.core_gateway.timing import wall_time

logger = logging.getLogger("gsim.runtime")

#: Per-connection ring buffers. Bounded so a chatty link cannot grow without
#: limit; the UI streams live events and only re-reads these on (re)connect.
LOG_LIMIT = 2000

#: How long `start()` waits, on the caller's own thread, before giving up on a
#: synchronous answer and letting the connect attempt finish in the
#: background -- see `start()`'s docstring for why this exists at all.
#: `core.connections.base._startup_all` now retries a refused TCP connect
#: forever, one attempt per second, so `Connection.start()` can legitimately
#: block for as long as the peer stays down. Anything under that 1s retry
#: interval is safe: it can never straddle a second attempt, so it changes
#: nothing about the ordinary case (a peer that is already listening settles
#: in milliseconds) while capping how long a single click can visibly stall.
CONNECT_GRACE_SECONDS = 0.5

#: The GSim-only config key of a DDS connection's auto attributes
#: (`api.models.AutoAttributes`). Kept in the saved config, never handed to core.
AUTO_ATTRIBUTES = "auto_attributes"

#: EVERY message is published. A 1kHz route is genuinely ~1000 events a second
#: per direction, and the console has to be able to show that a 1ms schedule is
#: really firing at 1ms -- a sampled feed makes consecutive rows read as the
#: sampling period, which is indistinguishable from the scheduler being slow.
#: What keeps that affordable is BATCHING, not dropping: `api/routes/events.py`
#: coalesces whatever piled up during one WebSocket write into a single frame,
#: so the frame rate falls out of how fast the client drains rather than a
#: constant, and no entry is ever lost on the way.
#:
#: The one thing that CAN suppress a message is a user-configured received
#: filter (`filters.py`), and it is the opposite of sampling rather than a
#: variant of it: authored per message, and every drop counted and reconcilable
#: against what arrived.


@dataclass
class LogEntry:
    seq: int
    direction: str          # "sent" | "received"
    connection_name: str    # which GSim connection owns this entry (the console is global)
    unit_name: str          # OUR name when sent, the SENDER's configured name when received (DDS: ours)
    peer_name: str          # the other end: the destination peer when sent, the sender when received
    unit_code: int          # the sending unit's code -- ours on send, theirs on receive
    op_code: int | str      # an IRS opcode, or a DDS topic name
    message_name: str
    payload: dict[str, Any] | None
    error: str | None
    timestamp: float
    #: Which structures module this entry's layout came from. Carried so the
    #: Inspector can re-fetch the schema for the SAME layout it was decoded
    #: with -- (unit_code, op_code) alone is ambiguous once two modules define
    #: it, which is the whole reason namespaces exist.
    namespace: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "direction": self.direction,
            "connection_name": self.connection_name,
            "unit_name": self.unit_name,
            "peer_name": self.peer_name,
            "unit_code": self.unit_code,
            "namespace": self.namespace,
            "op_code": self.op_code,
            "op_code_hex": route_label(self.op_code),
            "message_name": self.message_name,
            "payload": self.payload,
            "error": self.error,
            "timestamp": self.timestamp,
            # What the log line renders as: "[name]: [message]"
            "label": f"{self.unit_name}: {self.message_name}",
        }


class EventBus:
    """Fan-out from any thread to any number of asyncio consumers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[Any, Any]] = []   # (asyncio.loop, asyncio.Queue)

    def subscribe(self, loop, queue) -> None:
        with self._lock:
            self._subscribers.append((loop, queue))

    def unsubscribe(self, queue) -> None:
        with self._lock:
            self._subscribers = [(l, q) for l, q in self._subscribers if q is not queue]

    def publish(self, event: dict[str, Any]) -> None:
        """Safe to call from core's executor threads, its loop thread, or the
        API threadpool. Never raises into the caller: a dead subscriber must
        not take down a read loop."""
        with self._lock:
            targets = list(self._subscribers)
        for loop, queue in targets:
            try:
                loop.call_soon_threadsafe(self._offer, queue, event)
            except RuntimeError:
                # Loop already closed (client went away mid-publish).
                self.unsubscribe(queue)

    @staticmethod
    def _offer(queue, event: dict[str, Any]) -> None:
        """Enqueue one event, dropping it if the subscriber is behind.

        Runs ON the subscriber's loop, not in the publisher -- `put_nowait` was
        passed straight to `call_soon_threadsafe` before, so its `QueueFull`
        surfaced as an 'Exception in callback' traceback on uvicorn's loop for
        every event after the queue filled, rather than anywhere the publisher
        could see. A full queue only means the browser is not draining as fast
        as we publish, which a fast behaviour can genuinely cause; dropping is
        the correct response and has to be quiet to be useful. Nothing is lost
        permanently -- the ring buffers are the record, and a client re-syncs
        from the snapshot + `GET /api/logs/{direction}` backfill.
        """
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass


@dataclass
class ConnectionRecord:
    #: The connection's name IS its identity -- there is no separate opaque id.
    #: Every route addresses it (`/api/connections/{name}/...`), `_conn_records`
    #: is keyed by it, and log entries and behaviours reference it. That is what
    #: makes a URL readable by hand; the cost is that names must be unique
    #: (enforced in `create`) and URL-safe (enforced in `api/models.py`), and
    #: that renaming is a change of identity -- see `replace`.
    name: str
    config: dict[str, Any]
    unit: Any                       # core Connection | CompositeUnit
    running: bool = False
    sent: deque = field(default_factory=lambda: deque(maxlen=LOG_LIMIT))
    received: deque = field(default_factory=lambda: deque(maxlen=LOG_LIMIT))
    #: Why this connection is not running, when an automatic start failed.
    #: A TCP client created before its server exists is the ordinary case --
    #: the config is perfectly valid, the peer simply is not listening yet --
    #: so `create()` keeps the connection and records the reason here instead
    #: of failing the request and throwing the config away.
    start_error: str | None = None
    #: Whether this connection's `handle_on_receive` callbacks are currently
    #: registered with core. Tracked separately from `running` because the two
    #: genuinely diverge: `start()` installs the handlers BEFORE `unit.start()`
    #: (a peer can have data waiting the instant the transport opens), so a
    #: start that fails to connect leaves handlers installed while `running`
    #: stays False. Using `running` as the guard meant the next start attempt
    #: registered every route a second time, and core rightly refuses that --
    #: "route ... already has an on-receive callback" -- which surfaced as a
    #: 500 on the one workflow this is most likely to happen in: bring up a TCP
    #: client before its server, then start it once the server is up.
    handlers_installed: bool = False
    #: True from the moment `start()` is asked for until `unit.start()` actually
    #: returns -- success or failure. Distinct from `running`, which only ever
    #: means "actually started": `Connection._startup_all` (core/connections/
    #: base.py) now retries a refused connect forever, one attempt per second,
    #: so that gap can be arbitrarily long, and the UI has to say so rather
    #: than sit on the *previous* state (gray) until it resolves. See
    #: `GSimRuntime.start()`.
    connecting: bool = False
    #: Bumped every time `start()` begins a new attempt, and again by `stop()`.
    #: A background attempt that finishes after being superseded -- the user
    #: clicked Stop while it was mid-retry, or Start again, or deleted the
    #: connection outright -- compares its own captured value against the
    #: live one and, if they differ, walks away instead of overwriting
    #: whatever happened since. See `GSimRuntime._finish_start`.
    start_token: int = 0
    #: Set when this connection is a unit folder run by Event Gen (see `units.py`):
    #: its use cases own every receive route, so GSim installs no handlers on it.
    host: UnitHost | None = None

    @property
    def parsed(self) -> Any:
        """Core's parsed `ConnectionConfig`, or None for a `CompositeUnit`.

        Read rather than the raw dict wherever core derives something: a DDS
        config names neither its own unit code nor its peers -- core reads both
        out of the DDS Interface."""
        return getattr(self.unit, "config", None)

    @property
    def dds(self) -> Any:
        """The resolved `DdsUnitConfig` of a DDS connection, else None."""
        return getattr(self.parsed, "dds", None)

    @property
    def is_idl(self) -> bool:
        """A `dds_idl` connection: no unit code, no peers, routes keyed by None."""
        return self.dds is not None and dds_topics.is_idl(self.dds)

    @property
    def own_unit_code(self) -> int:
        if self.parsed is None:
            return self.config["unitCode"]
        # The UI and the schema routes take an int; an IDL unit has no code.
        return 0 if self.is_idl else self.parsed.unitCode

    def peers(self) -> dict[str, int]:
        """Configured peer name -> that peer's unit code. This mapping is what
        lets a received message be labelled with the SENDER's defined name.
        An IDL connection has one pseudo-peer, `dds.IDL_PEER`."""
        if self.is_idl:
            return {dds_topics.IDL_PEER: 0}
        if self.parsed is None:
            connections = self.config.get("connections", {})
            return {name: connected_unit["unitCode"] for name, connected_unit in connections.items()}
        return {name: endpoint.unitCode for name, endpoint in self.parsed.connections.items()}

    def interface_for(self, unit_name: str | None) -> Interface:
        """The IRS interface of ONE link, straight from core's connection -- the
        very object it parses and sends with, so the two cannot disagree.

        `None` merges every peer's link, for views that list the whole
        connection; two links giving one route different layouts raise
        `IRSAmbiguousError` there rather than one quietly winning.
        """
        if unit_name is not None:
            if unit_name not in self.peers():
                raise KeyError(f"unknown connected unit {unit_name!r}; known: {sorted(self.peers())}")
            return self.unit.interface_for(unit_name)
        return Interface.merge(*(self.unit.interface_for(name) for name in self.peers()))

    # -- the protocol seam ---------------------------------------------------
    # Routes and the send path ask the record, never IRS or DDS directly, so
    # neither has to know which protocol a connection speaks. For IRS a route
    # key is an int opcode; for DDS it is the topic name.
    def core_unit(self, unit_name: str | None) -> str | None:
        """The `unit_name` core takes: None for an IDL connection's pseudo-peer."""
        return None if self.is_idl else unit_name

    def parse_route(self, raw: int | str) -> int | str:
        """A route key as it arrives over HTTP (a path segment is always text)."""
        if self.dds is not None:
            return str(raw)
        try:
            return int(raw)
        except ValueError:
            raise KeyError(f"{self.name!r} is not DDS; an opCode is a number, got {raw!r}") from None

    def outgoing(self, unit_name: str | None) -> list[dict[str, Any]]:
        """Every message this connection may SEND to `unit_name` (to anyone
        when None)."""
        if self.dds is not None:
            return dds_topics.outgoing(self.dds, unit_name)
        return message_registry.list_messages(self.own_unit_code, self.interface_for(unit_name))

    def incoming(self, unit_name: str) -> list[dict[str, Any]]:
        """Every message `unit_name` can send US, keyed by ITS unit code --
        the code an IRS frame is decoded under."""
        peer_code = self.peers()[unit_name]
        if self.dds is not None:
            return dds_topics.incoming(self.dds, unit_name, peer_code)
        return message_registry.list_messages(peer_code, self.interface_for(unit_name))

    def outgoing_schema(self, op_code: int | str, unit_name: str | None) -> dict[str, Any]:
        """The form schema for one message we send."""
        if self.dds is not None:
            spec = self._topic(op_code)
            return dds_topics.describe_topic(spec.sample_type, self.own_unit_code,
                                             dds_topics.namespace(self.dds))
        return message_registry.message_schema(self.own_unit_code, op_code, self.interface_for(unit_name))

    def incoming_schema(self, op_code: int | str, unit_name: str) -> dict[str, Any]:
        """The form schema for one message `unit_name` sends us."""
        peer_code = self.peers()[unit_name]
        if self.dds is not None:
            spec = self._topic(op_code)
            return dds_topics.describe_topic(spec.sample_type, peer_code, dds_topics.namespace(self.dds))
        return message_registry.message_schema(peer_code, op_code, self.interface_for(unit_name))

    def prepare(self, unit_name: str, op_code: int | str, payload: dict[str, Any] | None) -> Prepared:
        """A form payload -> a message ready for `send_message`."""
        if self.dds is not None:
            spec = self._topic(op_code)
            return dds_topics.prepare_sample(spec.sample_type, dds_topics.namespace(self.dds), payload)
        # Scoped by the DESTINATION: our own unit code is the same for every
        # peer, so it alone cannot say which link's layout this opcode means.
        return prepare_message(self.own_unit_code, op_code, self.interface_for(unit_name), payload)

    def remote_endpoints(self) -> list[dict[str, Any]]:
        """Each topic of this running DDS connection with its remote publisher and
        subscriber counts. Raises `ConnectionError` when it is not running."""
        return dds_topics.remote_endpoints(self.unit.participant, self.dds)

    def _topic(self, op_code: int | str) -> Any:
        spec = self.dds.topic_named(str(op_code))
        if spec is None:
            raise KeyError(f"unit {self.dds.unit!r} has no topic {op_code!r}; "
                           f"its topics are {self.dds.topic_names}")
        return spec

    def open_transport(self) -> None:
        """Start the transport, retrying a refused connect (core's own loop). A unit
        folder's runtime installs its Event Gen handlers first."""
        if self.host is not None:
            self.host.runtime.start(retry=True)
        else:
            self.unit.start(True)

    def close_transport(self) -> None:
        """Close the transport. A unit folder's runtime also stops its periodic sends
        and runs, and releases its handlers so a later start can install them again."""
        if self.host is not None:
            self.host.runtime.stop()
        else:
            self.unit.close()

    def as_dict(self) -> dict[str, Any]:
        # A unit folder's config is only `{"unit_dir": ...}`; its link is in connection.json.
        link = self.host.connection if self.host is not None else self.config
        return {
            "name": self.name,
            "running": self.running,
            "connecting": self.connecting,
            "protocol": link.get("protocol"),
            "side": link.get("side"),
            "unit_dir": None if self.host is None else str(self.host.unit_dir),
            "unit_code": self.own_unit_code,
            "peers": [
                {"name": name, "unit_code": code} for name, code in self.peers().items()
            ],
            # DDS publishes whether or not a reader has matched, so the UI treats every
            # peer as ready once running instead of waiting out discovery.
            "active_units": sorted(self.peers()) if link.get("protocol") == "dds" and self.running
            else sorted(getattr(self.unit, "active_units", set()) or set()),
            "config": self.config,
            "start_error": self.start_error,
            "dds": None if self.dds is None else {
                "unit": self.dds.unit,
                "system": self.dds.system,
                "interface": self.dds.interface,
                "domain_id": self.dds.domain_id,
            },
        }


@dataclass(frozen=True)
class PreparedSend:
    """One resolved route plus its built IRS message, ready to fire N times.

    Built by `GSimRuntime.sender()`. Holding the built message across ticks is
    safe because nothing mutates it -- `Connection._encode` only calls
    `to_bytes()` on it (~6us), and the log payload is its `to_dict()` captured
    at build time. When a per-tick mutator is eventually added (a counter, a
    timestamp -- the extensibility `behaviours.py` was built around), mutating
    THIS message in place before `fire()` is precisely the seam it wants; the
    log payload would then be re-derived per tick and nothing else changes.

    It holds the `ConnectionRecord`, not the connection's name, so a tick does
    no dictionary lookup and cannot be re-pointed at a connection that was
    deleted and recreated under the same name. Its validity window is the
    caller's to manage -- for a behaviour, that is exactly its worker's
    lifetime, since `_sync` tears the worker down on stop, edit and delete.
    """
    runtime: GSimRuntime
    record: ConnectionRecord
    unit_name: str
    op_code: int | str
    message: Any
    message_name: str
    namespace: str | None
    payload: dict[str, Any]
    stamp_time: bool = False

    def fire(self) -> LogEntry:
        """Send it and log it. `_log` filters only RECEIVED messages, so a sent
        entry is never `None`. With `stamp_time`, `A_timeOfDataGeneration` is set
        to the current time on every fire."""
        payload = self.payload
        if self.stamp_time:
            now = wall_time()
            stamp = self.message.A_timeOfDataGeneration
            stamp.A_seconds = int(now)
            stamp.A_nanoseconds = int((now - int(now)) * 1e9)
            payload = {**payload, "A_timeOfDataGeneration": {
                "A_seconds": stamp.A_seconds, "A_nanoseconds": stamp.A_nanoseconds}}
        self.record.unit.send_message(self.message, self.record.core_unit(self.unit_name))
        return self.runtime._log(  # type: ignore[return-value]
            self.record, "sent", self.record.name, self.record.own_unit_code,
            self.op_code, self.message_name, payload, None,
            namespace=self.namespace, peer_name=self.unit_name,
        )


class GSimRuntime:
    """Process-wide singleton holding every GSim connection."""

    #: How often to resample per-unit connectivity. See `_watch_unit_state`.
    STATE_POLL_SECONDS = 0.5

    def __init__(self) -> None:
        self._manager = ConnectionManager()
        self._conn_records: dict[str, ConnectionRecord] = {}
        self._lock = threading.RLock()
        self._seq = itertools.count(1)
        #: Suffixes the name each connection is registered under in core's
        #: manager. The manager has no removal, so it refuses a name it has
        #: ever seen -- which is every edit (delete + recreate under the same
        #: name) and every delete-then-recreate. GSim's own name stays the
        #: identity; the manager's key is only for `shutdown_all()`.
        self._manager_keys = itertools.count(1)
        self.events = EventBus()
        # Scheduled sending. Given `self.send` -- the same call the manual send
        # button makes -- so every tick lands in the console as an ordinary
        # entry; see behaviours.py's docstring for why core's own
        # `periodic_sending` is not used here.
        self.behaviours = BehaviourEngine(
            sender=self.sender,
            is_connection_running=self._is_connection_running,
            publish=self.events.publish,
            is_unit_connected=self._is_unit_connected,
        )
        # Received-message filters. Consulted at the top of `_log` and nowhere
        # else -- see `filters.py` for why suppression here is compatible with
        # the "every message is published" rule the send path keeps.
        self.filters = FilterSet(publish=self.events.publish)
        self._watcher = threading.Thread(
            target=self._watch_unit_state, name="gsim-unit-state", daemon=True
        )
        self._watcher.start()

    def _is_unit_connected(self, connection_name: str, unit_name: str) -> bool:
        """Does ONE peer have a usable link right now?

        Read straight off core's own `active_units` rather than from any state
        GSim caches, so it cannot disagree with what actually drives the echo
        lifecycle. Used to fire an `on_connect` behaviour armed against a peer
        that is already up -- core's `handle_on_connect` deliberately does not
        fire retroactively.
        """
        with self._lock:
            record = self._conn_records.get(connection_name)
        if record is None or not record.running:
            return False
        try:
            return unit_name in (getattr(record.unit, "active_units", None) or set())
        except Exception:       # noqa: BLE001 - a torn-down unit reads as "no"
            return False

    def _is_connection_running(self, connection_name: str) -> bool:
        """Unknown connection reads as "not running" rather than raising -- the
        behaviour engine polls this during teardown races."""
        with self._lock:
            record = self._conn_records.get(connection_name)
        return bool(record and record.running)

    def _watch_unit_state(self) -> None:
        """Publish `connection.state` whenever a connection's set of live peers
        changes.

        Core signals this internally -- `_mark_unit_connected` /
        `_mark_unit_disconnected` fire `_notify_state_change()` -- but that is
        an `asyncio.Event` on core's own loop with no public subscription hook;
        the only public surface is the `active_units` property. Without this,
        GSim would only ever learn about connectivity at the moments it happens
        to call `refresh()` (create/start/stop/delete), so a peer that connects
        *after* start -- a TCP client dialling in, a UDP server's first inbound
        datagram, an echo-timeout drop -- would leave the sidebar showing stale
        "offline" dots until the user toggled the connection off and on.

        Polling a public property is deliberate: subscribing to core's private
        `_state_event` would mean reaching into its internals, which is the one
        thing this package must not do.
        """
        previous: dict[str, set[str]] = {}
        while True:
            time.sleep(self.STATE_POLL_SECONDS)
            with self._lock:
                connection_records = list(self._conn_records.values())
            existing_conn = set()
            for conn_record in connection_records:
                existing_conn.add(conn_record.name)
                try:
                    record_active_unit = set(conn_record.unit.active_units)
                except Exception:  # a torn-down unit must not kill the watcher
                    continue
                if previous.get(conn_record.name) != record_active_unit:
                    previous[conn_record.name] = record_active_unit
                    self._publish_state(conn_record)
            # Pop the id of a deleted connection config.
            for deleted_conn in set(previous) - existing_conn:
                previous.pop(deleted_conn, None)

    # -- queries ---------------------------------------------------------
    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [conn_record.as_dict() for conn_record in self._conn_records.values()]

    def get(self, connection_name: str) -> ConnectionRecord:
        with self._lock:
            record = self._conn_records.get(connection_name)
        if record is None:
            raise KeyError(f"no connection named {connection_name!r}")
        return record

    def logs(self, connection_name: str, direction: str) -> list[dict[str, Any]]:
        record = self.get(connection_name)
        source = record.sent if direction == "sent" else record.received
        return [entry.as_dict() for entry in source]

    def all_logs(self, direction: str) -> list[dict[str, Any]]:
        """Every connection's log for one direction, in global order.

        The console is deliberately process-wide: a send and the matching
        receive are logged against DIFFERENT connections (the sender and the
        recipient), so a per-connection view can only ever show half of any
        exchange. Ordered by `seq` -- a single counter shared by every record,
        which wall-clock timestamps could not be (entries originate on
        different threads).
        """
        with self._lock:
            conn_records = list(self._conn_records.values())
        entries = [
            entry
            for record in conn_records
            for entry in (record.sent if direction == "sent" else record.received)
        ]
        entries.sort(key=lambda entry: entry.seq)
        return [entry.as_dict() for entry in entries]

    def clear_logs(self, direction: str) -> int:
        """Empty every connection's ring buffer for ONE direction, and tell
        every client to do the same.

        Server-side rather than a client-only view filter, because these deques
        are what `GET /api/logs/{direction}` backfills from: clearing only the
        browser's copy would put every entry straight back on the next refresh
        or WebSocket reconnect. Publishing the event is what keeps a second
        open client from continuing to show what was just cleared.

        The `seq` counter is deliberately NOT reset -- it orders entries across
        threads and connections, and restarting it would make surviving entries
        in the *other* pane sort against new ones incorrectly.
        """
        with self._lock:
            conn_records = list(self._conn_records.values())
        cleared = 0
        for record in conn_records:
            buffer = record.sent if direction == "sent" else record.received
            cleared += len(buffer)
            buffer.clear()
        if direction == "received":
            # Load-bearing. A link streaming one constant value leaves every
            # "log on change" filter holding a matching baseline, so without
            # this the freshly cleared pane sits empty indefinitely and the
            # filter looks like it broke the console. Clear means start the
            # record over, and a record whose first entry is suppressed is not
            # a record.
            self.filters.forget()
        self.events.publish({"type": "logs.cleared", "direction": direction})
        return cleared

    # -- lifecycle -------------------------------------------------------
    def create(self, name: str, config: dict[str, Any], autostart: bool = True) -> ConnectionRecord:
        """Build a connection through core's factory and register it under `name`.

        `ConnectionManager.create()` validates the config, imports the
        `Structures` modules (each populating its own namespace) and instantiates
        the protocol class -- all of it raising `ValueError` at this point
        rather than at first I/O, which is what lets the modal report a bad
        config inline.

        The name must be free. It is the identifier every route, log entry and
        behaviour uses, so a duplicate would not merely be confusing -- the
        second connection would take over the first's URLs and silently inherit
        its behaviours. Rejected here rather than in the request model because
        only the runtime knows what already exists.
        """
        with self._lock:
            if name in self._conn_records:
                raise ValueError(
                    f"a connection named {name!r} already exists; names identify "
                    f"connections and must be unique")

        manager_key = f"{name}#{next(self._manager_keys)}"
        if "unit_dir" in config:
            host = UnitHost(config["unit_dir"], manager_key, self._manager)
            record = ConnectionRecord(name=name, config=config,
                                      unit=host.runtime.link.unit, host=host)
            self._attach_host(record)
        else:
            # Core refuses keys it does not read for DDS.
            core_config = {key: value for key, value in config.items() if key != AUTO_ATTRIBUTES}
            unit = self._manager.create(manager_key, core_config)
            record = ConnectionRecord(name=name, config=config, unit=unit)
        with self._lock:
            self._conn_records[name] = record
        connection_name = name

        # NOT installed here -- see `start()`. Nothing can arrive before the
        # connection actually starts, so there's no need to register early,
        # and `start()` is what has to (re-)install them anyway.
        if autostart:
            # `start()` no longer raises for a connect that is merely SLOW --
            # see its docstring -- so there is nothing left for this to catch
            # under the ordinary "peer not listening yet" case. It stays as a
            # backstop for a failure before the connect attempt is even
            # dispatched (e.g. `_install_receive_handlers` raising), so a bad
            # request still gets an inline reason instead of a bare 500.
            try:
                self.start(connection_name)
            except OSError as exc:
                record.start_error = str(exc)
                record.running = False
                record.connecting = False
                self._publish_state(record)
        else:
            self._publish_state(record)
        return record

    def start(self, connection_name: str) -> ConnectionRecord:
        """Starts the connection, (re-)installing its receive handlers first.

        `stop()` releases every handler, so each start registers the full set
        again. Callbacks core drops when a peer times out on echo are restored
        sooner, when that peer reconnects (`_make_connect_callback`).

        Installed before `unit.start()`, matching the ordering `create()`
        always used: a reconnecting peer can have data waiting the instant
        the transport opens, so the handler has to exist first.

        Guarded by `record.handlers_installed` -- NOT by `record.running` --
        because `unit.start()` is idempotent (a no-op if already started) but
        `handle_on_receive` is not: registering a route while its first
        registration is still live raises. The two flags diverge whenever a
        start fails after the handlers are in place, which is the everyday
        "TCP client started before its server" case; see the field's own note.

        `unit.start()` itself now has NO upper bound on how long it can block:
        `Connection._startup_all` (core/connections/base.py) retries a refused
        TCP connect forever, one attempt per second, until a peer answers.
        Calling it straight from an API request thread would therefore hang
        that request for as long as the peer stays down -- proven empirically,
        not assumed: a client created against a closed port left the request
        unanswered past a 6s timeout. Running it on a background thread and
        waiting only `CONNECT_GRACE_SECONDS` for it is what keeps the ordinary
        case (a peer that is already listening) exactly as synchronous as
        before -- the caller gets the settled record back immediately -- while
        a genuinely absent peer degrades to `record.connecting=True` and a
        later `connection.state` broadcast once it either connects or a
        non-retryable error ends the attempt. See `_finish_start`.
        """
        record = self.get(connection_name)
        if record.host is None and not record.handlers_installed:
            self._install_handlers(record)
            record.handlers_installed = True
        with self._lock:
            if record.connecting:
                # Already trying. `unit.start()` has its own `_started` guard
                # against a second call once truly started, but NOT while the
                # first call is still retrying (`_started` only flips at the
                # end of `_startup_all`) -- so calling it again here would race
                # a second retry loop against the first rather than no-op.
                return record
            record.connecting = True
            record.start_error = None   # a fresh attempt clears the old excuse
            record.start_token += 1
            token = record.start_token
        self._publish_state(record)     # dot -> pending, even if this settles slowly
        settled = threading.Event()
        threading.Thread(
            target=self._finish_start, args=(record, token, settled),
            name=f"gsim-connect-{connection_name}", daemon=True,
        ).start()
        # Block the CALLING thread up to CONNECT_GRACE_SECONDS for the attempt
        # to settle, so the ordinary case -- a peer already listening -- still
        # answers its HTTP request with the real outcome instead of a
        # provisional 'connecting'. `record` is already up to date by the time
        # this returns either way, since `_finish_start` mutates it directly
        # rather than a copy; a timeout just means the caller sees it mid-flight.
        settled.wait(CONNECT_GRACE_SECONDS)
        return record

    def _finish_start(self, record: ConnectionRecord, token: int, settled: threading.Event) -> None:
        """Run the (possibly long) blocking `unit.start()` off the API thread,
        then apply its outcome IF nothing superseded it while it ran.

        `record.start_token` is the supersession check: `stop()`, a second
        `start()`, or `delete()` each bump it, so a `token` captured before
        they ran no longer matches. That is deliberately the only thing this
        checks -- it does not try to cancel the retry loop itself, because
        core exposes no way to (`Connection.close()` is a no-op while
        `_started` is still False, i.e. for exactly as long as a connect is
        being retried). If the user asked to stop mid-retry and the peer then
        answers anyway, this notices on completion and closes it for real --
        `_started` is true by then, so `close()` is no longer a no-op.
        """
        try:
            record.open_transport()
        except Exception as exc:
            with self._lock:
                stale = record.start_token != token
                if not stale:
                    record.connecting = False
                    record.running = False
                    record.start_error = str(exc)
            settled.set()
            if not stale:
                self._publish_state(record)
            return

        with self._lock:
            stale = record.start_token != token
            if not stale:
                record.connecting = False
                record.running = True
                record.start_error = None
        settled.set()
        if stale:
            try:
                record.close_transport()
            except Exception:
                logger.exception(
                    "error closing %r after a connect that outlived its own stop", record.name)
            return
        # Whatever the peer did while the transport was down is unknown, so a
        # "log on change" filter must not measure the first arrival against a
        # baseline from before the gap -- see `FilterSet.forget`.
        self.filters.forget(record.name)
        # Resumes any behaviour configured on this connection -- see
        # `BehaviourEngine._sync`: "enabled AND connection running" is one
        # condition, so start/stop need no separate resume bookkeeping. Held
        # off until the connection is genuinely up, same as before this
        # change: a schedule firing into a connect attempt that has not yet
        # succeeded would just book the identical error every tick.
        self.behaviours.sync_connection(record.name)
        self._publish_state(record)

    def stop(self, connection_name: str) -> ConnectionRecord:
        record = self.get(connection_name)
        # Behaviours are paused BEFORE the transport goes down, matching
        # `delete()` -- a worker firing into a connection being torn down logs
        # a spurious failure for every tick in the gap. Closing first made that
        # gap real: at the old 16ms floor it cost a stray error or two, but a
        # 1ms schedule books ~1800 of them, which then sit on the behaviour as
        # `last_error` after a perfectly ordinary stop. `_sync` reads
        # `is_connection_running`, so `running` has to be false before the call.
        with self._lock:
            record.running = False
            record.connecting = False
            # Invalidates any attempt still retrying in `_finish_start` --
            # see its docstring for what happens when one finishes anyway.
            record.start_token += 1
        self.behaviours.sync_connection(connection_name)
        # A no-op if a connect attempt is still retrying underneath (core's
        # `_started` is only set once `_startup_all` returns) -- that is not
        # a bug here, it is the one thing `stop()` cannot do anything about
        # until that attempt itself finishes; see `_finish_start`.
        record.close_transport()
        # `close()` keeps standing callbacks; left in place, the next start's
        # registration would be refused as a duplicate.
        if record.handlers_installed:
            self._remove_handlers(record)
            record.handlers_installed = False
        self._publish_state(record)
        return record

    def delete(self, connection_name: str) -> None:
        """Close the connection and drop GSim's record. Core's manager keeps
        its own (now inert) entry -- harmless, because `close()` is idempotent,
        so its eventual `shutdown_all()` is a no-op on this one."""
        record = self.get(connection_name)
        # Invalidates a connect attempt still retrying in `_finish_start` --
        # it still holds this exact `record` object (deleting only drops it
        # from `_conn_records`), so when it eventually finishes it will find
        # itself superseded and close what it just opened instead of
        # resurrecting a connection this call just removed.
        with self._lock:
            record.start_token += 1
        # Before closing: a worker mid-tick would otherwise send into a
        # connection being torn down and log a spurious failure.
        self.behaviours.remove_connection(connection_name)
        # An edit is a delete (see `replace`), so this drops filters on an edit
        # too -- deliberate, and the same rule behaviours follow: an edit can
        # rename or remove the very peer a filter targets.
        self.filters.remove_connection(connection_name)
        try:
            record.close_transport()
        finally:
            with self._lock:
                self._conn_records.pop(connection_name, None)
            self.events.publish({"type": "connection.deleted", "connection_name": connection_name})

    def replace(self, connection_name: str, name: str, config: dict[str, Any]) -> ConnectionRecord:
        """'Edit' = delete + recreate. `ConnectionConfig` is `frozen=True` by
        design (a live `Connection` caches state derived from it), so there is
        no in-place mutation path and none should be invented.

        An edit MAY rename, and because the name is the identity that is a
        change of identity: the connection is addressed at a new URL afterwards,
        and (as with any edit) its logs and behaviours do not survive -- `delete`
        drops both. Callers holding the old name must follow the returned record.

        Renaming ONTO another connection's name is refused before anything is
        torn down, so a rejected edit cannot leave the original deleted.

        The POSITION is restored. `_conn_records` is an ordinary dict and the
        sidebar renders it in insertion order, so a plain delete-then-create
        re-inserts the rebuilt connection at the END -- editing the top entry
        visibly dropped it to the bottom of the list. Reinserting it where it
        was keeps "edit" from looking like "move".
        """
        with self._lock:
            order = list(self._conn_records)
            if name != connection_name and name in self._conn_records:
                raise ValueError(
                    f"a connection named {name!r} already exists; names identify "
                    f"connections and must be unique")
        position = order.index(connection_name) if connection_name in order else len(order)
        if "unit_dir" in config:
            # A unit's XML is hand-edited between reloads; one that no longer loads
            # must leave the running connection alone, so it is checked before teardown.
            load_unit_dir(config["unit_dir"])

        was_running = self.get(connection_name).running
        self.delete(connection_name)
        record = self.create(name, config, autostart=was_running)

        with self._lock:
            # `create` appended it; rebuild the mapping with it back in place.
            # Cheap -- there are a handful of connections, and doing it here
            # keeps every reader (list(), the snapshot, all_logs()) ordered
            # without any of them needing to know an edit happened.
            rebuilt = {key: value for key, value in self._conn_records.items() if key != name}
            items = list(rebuilt.items())
            items.insert(position, (name, record))
            self._conn_records.clear()
            self._conn_records.update(items)
        return record

    def shutdown(self) -> None:
        self.behaviours.shutdown()      # stop the workers before their targets vanish
        self.filters.shutdown()
        with self._lock:
            hosts = [record.host for record in self._conn_records.values() if record.host]
        for host in hosts:
            host.runtime.stop()         # periodic sends and runs, before their link goes
        self._manager.shutdown_all()
        with self._lock:
            self._conn_records.clear()

    # -- messaging -------------------------------------------------------
    def sender(self, connection_name: str, unit_name: str, op_code: int | str,
               payload: dict[str, Any]) -> PreparedSend:
        """Resolve a route and build its message ONCE, for firing repeatedly.

        This exists because `prepare_message` costs ~160us for a 35-element
        `ArrayOfAreas` (route lookup + `from_dict` + `fill()` + `to_dict()`),
        which is a sixth of the entire budget for a 1 ms behaviour -- spent
        re-deriving a payload that, for `periodic`, cannot have changed. A
        behaviour worker builds one of these when it starts and fires it every
        tick; the manual send path builds one and fires it once.

        Deliberately the only new entry point: `send()` below is now written in
        terms of it, so a scheduled tick and the Send button still travel
        exactly ONE code path. That identity is the whole reason
        `behaviours.py` drives its own schedules instead of using core's
        `periodic_sending` -- it must not be quietly given up for speed.

        Raises the same things `send()` always did (`KeyError` for an unknown
        connection or unresolvable route, `IRSAmbiguousError`, `ValueError`),
        and raises them at BUILD time, so a schedule that could never produce a
        valid message fails when it is configured rather than once per tick.
        """
        record = self.get(connection_name)
        prepared = record.prepare(unit_name, op_code, payload)
        message, sent_payload = prepared.message, prepared.payload
        auto = record.config.get(AUTO_ATTRIBUTES, {})
        # A blank (all-zero) A_sourceID takes the connection's default source id.
        source_id = auto.get("source_id")
        own_id = getattr(message, "A_sourceID", None)
        if source_id and own_id is not None and not (
                own_id.A_platformId or own_id.A_systemId or own_id.A_moduleId):
            own_id.A_platformId = source_id["A_platformId"]
            own_id.A_systemId = source_id["A_systemId"]
            own_id.A_moduleId = source_id["A_moduleId"]
            sent_payload = {**sent_payload, "A_sourceID": {
                "A_platformId": own_id.A_platformId, "A_systemId": own_id.A_systemId,
                "A_moduleId": own_id.A_moduleId}}
        # A time stamp left at 0,0 means "now", filled on every fire, unless the connection turned it off.
        stamp = getattr(message, "A_timeOfDataGeneration", None)
        return PreparedSend(
            runtime=self, record=record, unit_name=unit_name, op_code=op_code,
            message=message, message_name=prepared.name,
            namespace=prepared.namespace, payload=sent_payload,
            stamp_time=auto.get("stamp_time", True) and stamp is not None
            and stamp.A_seconds == 0 and stamp.A_nanoseconds == 0,
        )

    def send(self, connection_name: str, unit_name: str, op_code: int | str,
             payload: dict[str, Any]) -> dict[str, Any]:
        """Normalise, encode, send, and log it.

        The payload is built into a real IRS message here rather than handed to
        core as a dict: core only sends `@Definition` message instances (or
        bytes), encoding each with its own `to_bytes()`.

        What is logged is the message's own `to_dict()`, which is why a sent entry
        spells enums as member names exactly as a received one always has.
        """
        return self.sender(connection_name, unit_name, op_code, payload).fire().as_dict()

    # -- unit folders ----------------------------------------------------
    def unit_view(self, connection_name: str) -> dict[str, Any]:
        """The unit panel of one unit-folder connection (`UnitHost.view`)."""
        return self._host(connection_name).view()

    def set_unit_state(self, connection_name: str, variable: str, value: Any) -> None:
        """Write one global of a unit, as its panel does. The change reaches every
        client as a `unit.state` event, the same as a use case's own `<Set>`.

        Raises `KeyError` for an undeclared variable, `TypeError` for a value of the
        wrong type, `ValueError` for a name that is not a member of its enum."""
        self._host(connection_name).runtime.globals.set_external(variable, value)

    def run_use_case(self, connection_name: str, use_case: str) -> bool:
        """Start a manual use case; its report arrives as a `unit.run` event. False
        when Event Gen's admission refused it (already running, or at capacity).

        Raises `KeyError` for a use case the unit does not have as manual."""
        return self._host(connection_name).run(use_case)

    def _host(self, connection_name: str) -> UnitHost:
        record = self.get(connection_name)
        if record.host is None:
            raise LookupError(f"{connection_name!r} is not a unit folder connection")
        return record.host

    def _attach_host(self, record: ConnectionRecord) -> None:
        """Route a unit's traffic, state changes and finished runs into GSim.

        All three run on Event Gen's threads (core's executor, a run's thread, the
        scheduler's); `_log` and `publish` only append and hand off, so they return
        at once, as Event Gen requires.
        """
        host = record.host

        def on_traffic(event) -> None:
            sent = event.direction == "sent"
            self._log(record, event.direction, record.name if sent else event.peer,
                      event.unit_code, event.op_code, event.name, event.payload, None,
                      namespace=event.namespace, peer_name=event.peer)

        def on_change(variable: str, value: Any) -> None:
            self.events.publish({"type": "unit.state", "connection_name": record.name,
                                 "name": variable, "value": value})

        def on_run_finished(report) -> None:
            self.events.publish({"type": "unit.run", "connection_name": record.name,
                                 "report": report.as_dict()})

        host.runtime.on_traffic = on_traffic
        host.runtime.globals.on_change = on_change
        host.runtime.on_run_finished = on_run_finished

    # -- internals -------------------------------------------------------
    def _install_handlers(self, record: ConnectionRecord) -> None:
        """Register everything this connection needs core to call us back on:
        one receive callback per (peer, opcode), and one connect callback per
        peer.

        The connect half exists for `on_connect` behaviours, and to restore the
        receive callbacks core drops when a peer times out on echo (see
        `_make_connect_callback`). It is registered here rather than by the
        behaviour engine because core allows exactly one on-connect callback per
        unit (`core/connections/CLAUDE.md` 5c) -- GSim owns it once and fans out to
        however many behaviours are watching, the same arrangement the receive
        callbacks already use.
        """
        # An IDL connection has no units, so nothing ever connects.
        for unit_name in ({} if record.is_idl else record.peers()):
            record.unit.handle_on_connect(
                self._make_connect_callback(record, unit_name), unit_name=unit_name)
        self._install_receive_handlers(record)

    def _remove_handlers(self, record: ConnectionRecord) -> None:
        """Release everything `_install_handlers` registered. Callbacks core
        already dropped are skipped by core's `stop_on_*`."""
        for unit_name in record.peers():
            if not record.is_idl:
                record.unit.stop_on_connect(unit_name)
            for summary in record.incoming(unit_name):
                record.unit.stop_on_receive(summary["op_code"], record.core_unit(unit_name))

    def _make_connect_callback(self, record: ConnectionRecord,
                               unit_name: str) -> Callable[[str], None]:
        def _on_connect(_unit: str) -> None:
            # Runs on a core executor thread. Must not raise: core logs and
            # swallows, but a failed handshake with no explanation is worse.
            try:
                # An echo timeout makes core forget this peer's receive callbacks
                # (`RouteTable.drop_unit`) but keep this one, so the peer that
                # comes back would otherwise be received into nothing.
                restored = self._install_peer_receive_handlers(record, unit_name, restoring=True)
                if restored:
                    logger.info("%s: %s reconnected; restored %d receive callbacks core "
                                "dropped when it timed out on echo", record.name, unit_name, restored)
                self.behaviours.on_unit_connected(record.name, unit_name)
            except Exception:   # noqa: BLE001
                logger.exception("on-connect behaviours for %s/%s raised",
                                 record.name, unit_name)
        return _on_connect

    def _install_receive_handlers(self, record: ConnectionRecord) -> None:
        """Register one standing callback per (peer, opcode) that peer may send.

        The opcode set comes from THAT PEER's link interface, keyed by the
        peer's unit code -- the same one core resolves the opcode against in
        `handle_on_receive` -- so every route registered here is one core will
        accept.

        `unit_name` is closed over rather than passed by core: callbacks are
        invoked as `callback(message)` with no route context, and it is exactly
        the sender's *configured* name the Received log must display.
        """
        for unit_name in record.peers():
            self._install_peer_receive_handlers(record, unit_name)

    def _install_peer_receive_handlers(self, record: ConnectionRecord, unit_name: str,
                                       restoring: bool = False) -> int:
        """Register one peer's receive callbacks; returns how many were registered.

        `restoring` (on reconnect) skips a route that still has its callback: core
        drops them only on an echo timeout, and replacing a live one would open a
        gap in which an arriving message has no owner and is silently dropped.
        """
        peer_code = record.peers()[unit_name]
        registered = 0
        for summary in record.incoming(unit_name):
            op_code = summary["op_code"]
            try:
                record.unit.handle_on_receive(
                    op_code,
                    self._make_receive_callback(
                        record, unit_name, peer_code, op_code, summary["name"],
                        summary.get("namespace"),
                    ),
                    unit_name=record.core_unit(unit_name),
                )
            except RuntimeError:
                # Core's "route already has an on-receive callback".
                if not restoring:
                    raise
                continue
            registered += 1
        return registered

    def _make_receive_callback(self, record: ConnectionRecord, unit_name: str, peer_code: int,
                               op_code: int | str, message_name: str,
                               namespace: str | None = None) -> Callable[[Any], None]:
        is_dds = record.dds is not None

        def _on_message(message: Any) -> None:
            # Runs on a core executor thread. Must not raise: core logs and
            # swallows, but a clean log entry is more useful than a traceback.
            try:
                if is_dds:
                    payload = dds_topics.sample_to_dict(message)
                else:
                    payload = message.to_dict()
                error = None
            except Exception as exc:  # noqa: BLE001
                payload, error = None, f"{type(exc).__name__}: {exc}"
            # Behaviours see the message BEFORE the log does, and regardless of
            # what a Received filter decides about it. Filters govern what the
            # console shows; behaviours govern how this simulated unit acts, and
            # a muted log line must never silently stop a handshake reply.
            if error is None:
                self.behaviours.on_message(record.name, unit_name, op_code, payload)
            self._log(record, "received", unit_name, peer_code, op_code, message_name,
                      payload, error, namespace=namespace)
        return _on_message

    def _log(self, record: ConnectionRecord, direction: str, unit_name: str, unit_code: int,
             op_code: int | str, message_name: str, payload: dict[str, Any] | None,
             error: str | None, namespace: str | None = None,
             peer_name: str | None = None) -> LogEntry | None:
        """Record one message and stream it. `None` if a filter rejected it.

        `peer_name` is the destination of a sent message; a received one's peer
        is its sender, `unit_name`, so it is left out.

        Every SENT message, unconditionally -- only the received direction can
        be filtered, so the send path may treat the return as non-optional.

        There was briefly a per-route rate limit here, and it was a mistake
        worth recording: capping the stream at 60Hz made consecutive console
        rows land ~16.7ms apart, which is exactly what the ORIGINAL scheduling
        bug looked like. The console is the instrument this whole area is
        diagnosed with, and an instrument that reports the sampling period
        instead of the signal is worse than a slow one. Volume is handled by
        batching in `api/routes/events.py`, where it costs no fidelity.

        The one exception is a RECEIVED message a user-configured filter
        rejects, which returns `None` -- and it is the opposite of that mistake
        rather than a repeat of it, because it is authored per message and
        every drop is counted (`filters.py`). Checked HERE, before
        `next(self._seq)`: a dropped message must not burn a sequence number,
        since the console reads a `seq` gap as loss and this is not loss. A
        message that failed to DECODE is never filtered -- an error is exactly
        what the pane exists to show, and no rule could have been written
        against a payload that does not exist.
        """
        if (direction == "received" and error is None
                and not self.filters.admits(record.name, unit_name, op_code, payload)):
            return None
        # DDS names no sender, so a received row names the connection that received it.
        shown = record.name if direction == "received" and record.dds is not None else unit_name
        entry = LogEntry(
            seq=next(self._seq),
            direction=direction,
            connection_name=record.name,
            unit_name=shown,
            peer_name=peer_name or unit_name,
            unit_code=unit_code,
            op_code=op_code,
            message_name=message_name,
            payload=payload,
            error=error,
            timestamp=wall_time(),
            namespace=namespace,
        )
        (record.sent if direction == "sent" else record.received).append(entry)
        self.events.publish({"type": f"message.{direction}", "entry": entry.as_dict()})
        return entry

    def _publish_state(self, record: ConnectionRecord) -> None:
        self.events.publish({"type": "connection.state", "connection": record.as_dict()})


_runtime: GSimRuntime | None = None


def get_runtime() -> GSimRuntime:
    global _runtime
    if _runtime is None:
        _runtime = GSimRuntime()
    return _runtime
