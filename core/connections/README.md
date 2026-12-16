# connection_framework

A modular, JSON-configured connection management system for TCP, UDP,
Multicast and RTI Connext DDS, targeting Python 3.10.

## Layout

```
connection_framework/
  config.py      ConnectionConfig: JSON -> typed config, unit<->port mapping
  framing.py      (UnitCode,OpCode,DataLength) little-endian struct pack/unpack
  base.py         _EventLoopThread (sync/async bridge) + Connection ABC
                  + subscribe-or-drop delivery + per-unit state + echo handling
  tcp.py          TcpConnection
  udp.py          UdpConnection
  multicast.py    MulticastConnection (direction derived from config.side)
  dds.py          DdsConnection (RTI Connext; native payloads, no framing, topic routing)
  dds_config.py   DDS Interface / pyIdl loading + one unit's view of it, DDS defaults (no rti import)
  composite.py    CompositeUnit -- combines direction-limited connections into one Unit
  handlers.py     UnitHandler/route -- class-based sugar over handle_on_receive
  manager.py      ConnectionManager -- factory + centralized absolute-shutdown
```

## 0. What this package does not own

Transports, routing and lifecycle live here. The payload codec and the
project's generic helpers do not, and are imported from their own packages:

- **`IRS`** -- `@Definition` messages encode themselves (`to_bytes`);
  `irs_parser.Interface` is one link's units and layouts, and `irs_parser.parse`
  decodes with the class a route was claimed with.
- **`tools.general`** -- `extract_opcode` / `validated_opcode` normalise every
  opcode entering the framework (`Connection._message_key`, and
  `config._as_opcode`); `validated_unitcode` does the same for both kinds of
  unit code in `config._as_unit_code`; `import_modules` loads a config's
  `Structures` files in `config.load_interfaces` (called from
  `Connection.__init__`, so every connection has its interfaces however it was
  built), and `resolve_module_name` names the module each one loads as.
- **`tools.file_functions.read_unit_config`** -- turns a unit configuration
  *name* into its JSON, so `mgr.create("radar", "TcpServer")` reads
  `config/Units/TcpServer.json` and this package never builds a config path
  itself.

The division with `tools` is deliberate and consistent: `tools` says what an
opcode or unit code is *written as* (so `99` and `"0x63"` are the same value
project-wide), `framing.py` says what it has to *fit into*. Coercion is theirs;
the uint16/uint8 range checks stay here.

## 1. The sync/async boundary

Everything runs on **one** background thread that owns **one** asyncio event
loop for the whole process (`base._EventLoopThread`, a lazily-created
singleton). All actual socket I/O happens as coroutines on that loop; the
public API (`Connection.start/stop/send_message/receive_message`) is plain,
blocking, synchronous Python that marshals each call onto the loop thread
with `asyncio.run_coroutine_threadsafe(...).result(timeout=...)`. The caller
never imports `asyncio`. See the previous revision's notes for the full
rationale and the `asyncio.Queue`-binding subtlety this design already
accounts for.

## 2. Message framing

`framing.py` pre-compiles the header format once at import time via
`struct.Struct("<BHH")` (little-endian: uint8 UnitCode, uint16 OpCode, uint16
DataLength) rather than re-parsing the format string on every call.
`MessageHeader` is a frozen, `slots=True` dataclass. `pack_message` /
`unpack_message` (renamed from `pack_frame`/`unpack_frame`) and `IRSDataError`
(renamed from `FramingError`) round out the module. `FramedConnection` (in
`base.py`) mixes this framing into `TcpConnection`, `UdpConnection` and
`MulticastConnection`; `DdsConnection` never touches this module.

## 2a. IRS payload parsing

The header stays this framework's business -- TCP needs `DataLength` to find
message boundaries at all -- and everything after it belongs to the `IRS`
package. There is no global registry: every message class carries its own route
(`@Definition(unitCode=..., opCode=...)`), and every link has its own
`Interface` (§3a).

```python
connection.send_message(Track(track_id=7, heading=90))          # opcode from @Definition
track = connection.receive_message(TrackAck, timeout=3)          # -> a TrackAck object
track = connection.receive_message(0x3C, timeout=3)              # same, resolved via the link
```

- **Outbound** (`send_message`, `periodic_sending`): the message must be a
  `@Definition`'d IRS message instance -- bytes and dicts are a `TypeError`.
  It goes out under its own opcode, encoded by its own `to_bytes()`; nothing is
  looked up, and the message and the link's `Interface` are trusted, not
  re-checked. `periodic_sending` encodes once, when the schedule is created.
- **Inbound** (`receive_message`, `handle_on_receive`, `@route`): the selector
  is the message class or its opcode. It is resolved once, at subscribe time,
  against the unit's `Interface` under the **sender's** code, and the route
  stores the resulting class beside its owner. `_dispatch_incoming` parses with
  that class *after* finding the owner, so a message nobody subscribed to is
  dropped without paying to parse it.
- **Both directions re-raise codec failures as `IRSDataError`**, naming the
  class that failed.
- **Failure is per-message, never per-connection.** On receive that
  `IRSDataError` is caught one level up, logged, and that single message is
  discarded; the read loop keeps running and a parked `receive_message()` keeps
  waiting for a valid one.

`DdsConnection` keeps `Connection`'s pass-through hooks: its payloads are typed
DDS samples.

## 3. Unit routing: our code vs their code

There are two kinds of unit code in a config, and telling them apart is the
whole point:

```json
"unitCode": 3,
"connections": {
  "RadarUnit":   {"port": 5000, "unitCode": 7},
  "TrackerUnit": {"port": 5001, "unitCode": 8}
}
```

The **top-level `"unitCode"` is our own** -- who this process is on the wire.
It is **required** (`ConnectionConfig.from_json` raises `ValueError` without
it, because there is no sane default for "who am I"), range-checked as a uint8,
and it is the value stamped into the header of every message we send -- and the
`unitCode` every message we send must be `@Definition`'d with. A peer reading our message learns who sent
it; stamping the *destination's* code there would tell them only what they
already knew.

Each **`"connections"[name]["unitCode"]` is theirs** -- the remote unit's
identity. That is what every routing table keys on, and what selects that unit's
layouts in its link `Interface` when decoding something it sent us.

So in a correctly configured pair, one side's own `unitCode` equals the code
the other side lists for it, and the same number is used to encode a message
and to parse it: the sender's. Inbound routing itself still comes from the
transport (which socket or port a message arrived on) rather than from the
header, so a mislabelled header cannot misroute anything.

It is **required** -- `ConnectionConfig.from_json` raises `ValueError` if it's
missing or empty, and there is no "default"/anonymous-unit fallback. There is
no separate port list to keep in sync with it. Each unit's `unitCode` is
required and always range-checked and collision-checked, because two units
sharing a code would collapse into one routing slot; ports must be unique for
the same reason. Lookups: `config.connections[name]` (the `UnitEndpoint`),
`unit_names`, `unit_codes`, `unit_for_code(code)`.

`ConnectionConfig` is a `frozen=True, slots=True` dataclass: a live
`Connection` caches state derived from it (unit codes, echo settings) and
hands it to read loops on the event-loop thread, so mutating it afterwards
would leave those caches describing a configuration that no longer exists.

## 3a. Structures: every link names its interface

`Structures` names the IRS structures file(s) a link speaks -- a Python dotted
name (`"Radar.radar_link"`) or a real filesystem path to a `.py` file kept
anywhere, either way named by `tools.general.resolve_module_name`. Use the
dotted name when the application imports the file too (see §9, *Class
identity*: the rule is the same for structures files). It is
**mandatory** on tcp/udp/multicast: a unit that ends up with no list is a
`ValueError` at load, since without a global registry it could neither send
nor receive. It can be set at two levels:

```json
"unitCode": 22,
"connections": {
  "RadarUnit":   {"port": 2000, "unitCode": 7, "Structures": ["Radar.radar_link"]},
  "TrackerUnit": {"port": 2001, "unitCode": 8, "Structures": ["Tracker.tracker_link"]}
}
```

- Each **`connections[name]["Structures"]`** is that one link's list.
- A **connection-level** `"Structures"` (top-level, beside `"unitCode"`) is
  only legal with exactly one configured unit, or on multicast (one sender
  fanning out to many receivers over a single shared IRS); otherwise
  `ConnectionConfig.from_json` raises `ValueError`.

A structures file names no units. It writes each sender's unit code inline in
`@Definition`, and may declare pairs (units that speak another unit's IRS):

```python
from IRS import *

#: 0x03 has no layouts of its own; it sends and receives 0x02's messages.
PAIRS = {0x03: 0x02}

@Definition(unitCode=0x01, opCode=0x0012)
class GeneralFlag(Message):
    Flag: E_Flag
    value: int = Byte
```

Unit names live only in the config: `"DTU": {"unitCode": 2}` is what names
0x02 "DTU". When the connection is built, `config.load_interfaces` imports each
unit's files into that unit's `Interface` (several files are merged; two giving
one route different layouts raise `IRSAmbiguousError`). A file's `PAIRS` covers
only that file's layouts, so another file on the same link may give the pair
code messages of its own.

`Connection.interface_for(unit_name)` returns a link's `Interface`. A message
*class* passed as a selector is trusted; only its unit code is checked.

## 4. opcode: mandatory on send, subscription key on receive

Every message now carries an `opcode`, and the API is:

```python
connection.send_message(data: Message, unit_name: str | None = None) -> None
connection.receive_message(opcode: int | type[Message], unit_name: str | None = None,
                            timeout: float | int | None = None,
                            trigger_function: Callable[[], Any] | None = None) -> IrsMessage
connection.handle_on_receive(opcode: int | type[Message], callback_func: Callable[[Message], Any],
                             unit_name: str | None = None) -> None
connection.stop_on_receive(opcode: int, unit_name: str | None = None) -> bool
```

Every message declares what kind of message it is: on a framed link a send's
opcode comes from the message's `@Definition`. On receive, `opcode` is an int, a `"0x.."` string, or the
`@Definition`'d message class itself. `unit_name` stays
optional wherever exactly one unit is connected (auto-resolved from
`config.connections`); otherwise it's required and validated, with strict
unit filtering: a `receive_message()` call only ever returns a message
matching **both** the requested `opcode` and the resolved `unit_name`.

On DDS the same parameter is the **topic** -- its class, a sample of it, or its
name -- and it is optional on `send_message`, since a sample names its own topic
through its class. There are no opcodes on a DDS link; see §9.

## 5. Subscribe-or-drop message filtering

The system does **not** buffer incoming messages indefinitely. `Connection`
keeps `self._subscriptions: dict[(unit_code, opcode), asyncio.Future]`.
Calling `receive_message(opcode, unit_name)` is what "subscribes" the
connection -- it registers a future under that exact key and blocks until
either a matching message arrives or the timeout fires.

Two properties of that key matter:

- It is keyed by the numeric **`unit_code`**, not the unit name. The code is
  what actually travels in the wire header, so routing on it means the
  subscription table and the bytes on the wire can never disagree. Names are
  resolved to codes once, at construction, and `Connection._build_unit_codes`
  rejects a config where two units would collapse onto the same code.
- It holds **one future**, not a list. A given route has at most one
  subscriber at a time; a second concurrent `receive_message()` for the same
  route raises `RuntimeError` rather than silently stranding the first caller.

Every subclass's read loop / datagram callback now calls a single method,
`self._dispatch_incoming(unit_name, opcode, payload)`, instead of pushing
onto a general queue. That method:

1. Consumes echoes first (see below).
2. Otherwise, hands the message to whoever owns that route: a parked
   `receive_message()` future if one is in flight, else a standing
   `handle_on_receive()` callback. **If neither exists, the message is
   discarded immediately** -- it is never queued on the chance some future
   call might ask for it later.

### 5a. `trigger_function`: closing the request/response race

Under subscribe-or-drop, "send a request, then wait for the reply" is a race:
if the reply arrives before the `receive_message()` call registers, it is
dropped and gone. Passing the soliciting call as `trigger_function` removes
the race -- `receive_message` arms the subscription **first**, then runs the
trigger, then blocks:

```python
unit, reply = asker.receive_message(
    REPLY_OPCODE, timeout=3,
    trigger_function=lambda: asker.send_message(b"ping", REQUEST_OPCODE),
)
```

The trigger runs in the caller's own thread, so it may freely use this
connection's sync API; if it raises, the subscription is released and the
exception propagates unchanged.

### 5b. `handle_on_receive`: standing callbacks

Where `receive_message` subscribes, takes one message and unsubscribes,
`handle_on_receive(opcode, callback_func, unit_name)` registers
`callback_func(payload)` permanently for that route until `stop_on_receive()`
or `close()`.

Callbacks run **on an executor thread, never on the event loop**. That is not
an optimization: user callbacks may block, and one that called back into the
sync API from the loop thread would deadlock -- that call marshals onto the
loop thread and waits for it, but the loop thread is what's running the
callback. An exception inside a callback is logged, not propagated into the
read loop.

A route is either polled or handled, **never both**: registering a callback
over an in-flight `receive_message` (or vice versa) raises `RuntimeError`
rather than silently deciding which one wins.

Without a trigger or a callback, a receiver must already be polling (its
`receive_message()` call already in flight) at the moment a message arrives,
exactly like a real "active subscription" model -- see `test_framework.py`'s
`_receive_in_background` helper, which starts the blocking receive on a
background thread and gives it a moment to register before the sender fires.

## 5c. Per-unit connection state, and waiting on it

`Connection` tracks which units currently have a *live peer* in
`self._active_units`. This is deliberately not the same thing as
`config.unit_names`, which only says what was configured; a unit is
"connected" here when the protocol layer says it has somewhere real to send.
Each protocol reports that transition at the only moment it can actually know
it:

| protocol | connected when | disconnected when |
| --- | --- | --- |
| TCP server | `_on_client` accepts a peer | that peer's read loop ends |
| TCP client | `open_connection` succeeds | its read loop ends |
| UDP client | `_do_start` -- `remote_addr` is known up front | unit disconnect |
| UDP server | the first inbound datagram (`_remember_peer`) | unit disconnect |
| Multicast | `_do_start` -- group joined | unit disconnect |
| DDS | every topic shared with the unit is matched by discovery (`_refresh_peers`) | a shared topic loses a match (peer closed / lease expired) |

`_mark_unit_connected()` / `_mark_unit_disconnected()` are idempotent, run on
the loop thread, and are the single trigger for the echo lifecycle (§6) and
for on-connect handlers (§5e).

```python
connection.wait_for_connected_units(target: int | str | list[str],
                                    timeout: float | int | None = None) -> bool
connection.active_units   # -> set[str], a snapshot
```

`target` may be a count (`2`), one unit name (`"RadarUnit"`), or a list of
names. The call blocks the caller's thread and returns `True` once the
condition holds, `False` if `timeout` expires first; it returns immediately if
the condition is already satisfied.

There is no polling anywhere in this path. Every state change calls
`_notify_state_change()`, which *swaps in* a fresh `asyncio.Event` rather than
setting-and-clearing one. That detail is what makes concurrent waiters safe: a
waiter parked on the old event is woken by it, and no waiter can consume
another's wake-up by clearing the shared event first.

Targets that could never be met -- an unknown unit name, or a count larger
than the number of configured units -- raise `ValueError` immediately, in the
caller's own thread, rather than becoming a wait that quietly expires.
`CompositeUnit` forwards the call to each member in turn against one shared
deadline, so a composite is "connected" only once both of its directions are.

On DDS, `wait_for_connected_units` raises `NotImplementedError`; use
`wait_for_subscribers` to avoid losing the first samples. A DDS unit still
reads as connected (`active_units`, `on_connect`) once discovery has matched
its topics. That is
counted, not identified: a topic's writer must have matched as many readers as
the Interface lists subscribers (its reader, as many writers as publishers),
because DDS endpoints carry no unit name. A topic shared with two peers
therefore holds both back until both are up. With BEST_EFFORT QoS our writer
matching a reader does not guarantee the reverse match yet; RELIABLE closes it.

## 5d. Class-based handlers (`UnitHandler`)

`handlers.py` is declarative sugar over §5b: instead of calling
`handle_on_receive()` by hand for every opcode a unit answers, subclass
`UnitHandler`, set `unitCode` to the *peer's* configured code (§3's
"theirs" code), and tag each handling method with `@route(opCode=...)`:

```python
class TestHandler(UnitHandler):
    unitCode = 0x01

    @route(opCode=0xFFFF)
    def handle_message(self, message):
        self.unitConnection.send_message(reply, REPLY_OPCODE)

manager.create("unit_name", config_data, handler_class=TestHandler)
```

`@route` just tags the method with its opcode; `UnitHandler.__init_subclass__`
builds the real `dict[opcode, method_name]` once, at class-definition time, by
walking the MRO -- so a subclass overriding and re-tagging a route method
replaces it, and two methods claiming the same opcode is a `TypeError` right
there, before any config is involved.

`ConnectionManager.create(..., handler_class=...)` /
`create_composite(..., handler_class=...)` install the handler immediately
after building the `Connection`/`CompositeUnit`, before it's registered with
the manager, so a bad `unitCode` or route fails atomically like any other
load-time config error.

The one thing worth knowing: installing a class handler does **nothing but**
call `unit.handle_on_receive(opcode, bound_method, unit_name=...)` once per
route -- an ordinary §5b callback, not a new dispatch path. It gets every
existing rule for free: mutual exclusion with a live `receive_message()` on
the same route, executor-thread execution (so a route method calls
`self.unitConnection.send_message(...)` synchronously, no `async`/`await`),
eager resolution against the link's `Interface`, and exceptions logged and swallowed rather than
killing the read loop.

## 5e. Sending on connect: `handle_on_connect`

```python
connection.handle_on_connect(callback_func: Callable[[str], Any], unit_name: str | None = None) -> None
connection.stop_on_connect(unit_name: str | None = None) -> bool
```

The connect-time counterpart to `handle_on_receive` (§5b) -- a standing
callback, invoked the moment `unit_name` (or the sole connected unit, if
omitted) gains a usable peer per the §5c table. There is no opcode: a connect
event isn't a message, so this is keyed by unit alone in
`self._connect_callbacks: dict[unit_name, callback]`, registered/removed
through the loop thread the same way `_callbacks` is.

The callback receives the unit's name and runs on an executor thread, never
the event loop -- exactly like an on-receive callback, for exactly the same
reason (§5b): it is free to call `send_message` to greet the peer the instant
it connects, and running it inline on the loop thread that scheduled it would
deadlock that call. A unit already carrying a callback must be released with
`stop_on_connect()` first, the same exclusive-slot rule `handle_on_receive`
enforces for a route. Registering it before `start()` -- the normal order,
since a unit can't be connected before the connection has started -- means
nothing is missed; registering it on an already-connected unit does not fire
retroactively, only on that unit's *next* transition into connected.

`CompositeUnit.handle_on_connect` forwards to its receive-capable member --
the same member `handle_on_receive` and `install_handler` (via
`_config_unit_codes`) already treat as canonical for resolving a composite's
unit names, so this doesn't introduce a second answer to "which member owns
this unit."

**Declarative form:** `handlers.py`'s `@on_connect` is `@route`'s counterpart
for this event -- tag one `UnitHandler` method, no opcode (a handler already
answers for exactly one peer, so there's only one connect event to tag):

```python
class TestHandler(UnitHandler):
    unitCode = 0x01

    @on_connect
    def greet(self, unit_name: str) -> None:
        self.unitConnection.send_message(hello, HELLO_OPCODE)
```

Two `@on_connect`-tagged methods on one handler is a `TypeError` at
class-definition time, same spirit as two `@route` methods claiming one
opcode. `install_handler` wires the tagged method in via an ordinary
`unit.handle_on_connect(bound_method, unit_name=...)` call -- no new
mechanism, same as §5d's routes.

## 6. The echo lifecycle

Parsed and validated once by `config.EchoSettings`:

| key | meaning | default |
| --- | --- | --- |
| `echo_opcode` | one opcode for **both** directions | -- |
| `recv_echo_opcode` / `send_echo_opcode` | distinct inbound/outbound opcodes | -- |
| `EchoInterval` | seconds between outbound echoes | `1.0` |
| `EchoTimeout` | seconds of silence before the unit is dropped | `5.0` |

`EchoInterval`/`EchoTimeout` are also accepted as `echo_interval`/
`echo_timeout`. The feature stays inactive for a unit unless both of that
unit's opcodes resolve. `EchoTimeout` must exceed `EchoInterval`, or the link
would be declared dead before the next echo was even due -- that's a
config-time `ValueError`, naming the unit when it came from a unit block.

### 6-i. Hierarchical echo config: connection default, per-unit override

Echo is a property of a *link*, not of a process. A connection multiplexing
several units may be talking to peers that heartbeat on different opcodes, at
different rates -- or to one peer that heartbeats and one that doesn't. So
every key in the table above is accepted at **both** levels: in `extra`, where
it is the shared default, and inside an individual unit's dict in
`connections`, where it overrides that default for that unit alone.

```json
"unitCode": 3,
"connections": {
  "RadarUnit":   {"port": 5000, "unitCode": 7, "echo_opcode": 10},
  "TrackerUnit": {"port": 5001, "unitCode": 8},
  "SilentUnit":  {"port": 5002, "unitCode": 9, "echo_opcode": null}
},
"echo_opcode": 99,
"EchoInterval": 1.0,
"EchoTimeout": 5.0
```

RadarUnit heartbeats on opcode 10; TrackerUnit falls back to the
connection-wide 99; SilentUnit opts out entirely. All three share the 1.0s /
5.0s timings, because only the opcode was overridden.

`EchoSettings.resolve(unit_spec, extra)` merges the two levels, at two
different granularities, and the difference is the whole point:

- The three **opcode** keys resolve as a **group**. A unit that names any of
  them is describing its entire heartbeat, so the connection-level opcodes drop
  out completely rather than half-applying. Merging them key-by-key would let a
  unit configured `{"echo_opcode": 10}` sit under a global
  `{"recv_echo_opcode": 99}` and end up *receiving* on 99 while *sending* on
  10 -- a link neither peer ever configured, and one that would look like a
  working config right up until the watchdog fired.
- `EchoInterval` / `EchoTimeout` resolve **individually**,
  because each is independently meaningful: a unit overriding only its timeout
  still wants the shared interval. The `timeout > interval` check then runs on
  whatever the merge produced, so an override can't quietly create the
  dead-before-due config the check exists to prevent.

Absent at both levels, echo simply stays off for that unit -- the same "absent
means disabled" rule as before, applied per unit instead of per connection. An
explicit `null` is the deliberate opt-out: it overrides the inherited value
like any other value would, and an absent opcode disables the heartbeat.

Resolution happens once, in `ConnectionConfig.from_json`, and the result is
stored on `UnitEndpoint.echo` (read via `config.echo_for(unit)` or
`config.unit_echoes`). Doing it at load time rather than when a peer connects
preserves the invariant the rest of the framework relies on: a malformed echo
key is a `ValueError` while the config is being read, never a heartbeat that
silently never starts on a link that looks up. `Connection` caches the whole
mapping as `self._unit_echo` and reads one unit's settings through
`self._echo_for(unit_name)` -- on the connect path, and in
`_dispatch_incoming`, which is why an opcode that is a heartbeat on one unit
remains an ordinary application message on the unit next to it. `self._echo`
stays the connection-level block, serving as the fallback for any unit the
config never named.

Three pieces, all per-unit and all armed **when that unit's peer actually
connects** -- not by `start()`. `start()` only means "the transport is up": a
TCP server that is listening has no peer yet, and echoing at one produces
nothing but a failed send every interval, followed by a watchdog "timeout" on a
link that was never up in the first place. Tying the echo to
`_mark_unit_connected` (§5c) instead means each unit's heartbeat begins when it
has somewhere to go, stops the moment the peer drops, and starts again by
itself when the peer returns -- with no reconnection special case anywhere:

1. **Periodic sender** -- transmits the echo opcode every `EchoInterval`
   seconds for as long as the unit stays connected, whether or not anything
   was received. Only started on connections that `can_send`. This is the sole
   owner of the outbound direction. It re-checks `_active_units` each tick, so
   a peer lost between ticks costs at most one no-op wake-up rather than a
   failed send.
2. **Consumption** -- `_dispatch_incoming` intercepts any inbound message
   whose opcode equals `recv_echo_opcode` *before* the subscribe-or-drop
   check runs. It refreshes that unit's liveness timestamp and goes no
   further: never visible to any `receive_message()` caller, even one
   subscribed to that exact opcode, and **no reply is sent**. Replying would
   duplicate what the periodic sender already does on its own schedule, and
   with a single shared `echo_opcode` it would have both peers answering each
   other's answers without end.
3. **Watchdog** -- if no echo arrives from a unit within `EchoTimeout`, that
   unit is disconnected: its periodic senders are cancelled, any parked
   `receive_message()` for it fails with `ConnectionError` instead of sitting
   out its full timeout, its standing callbacks are dropped, and
   `_do_disconnect_unit()` retires its transport: TCP closes the peer socket,
   UDP and Multicast keep theirs open so the unit's next datagram brings it
   back. Other units on the same connection are untouched. Only started on connections that
   `can_receive`.

A unit that goes down has its echo tasks cancelled and its liveness entry
cleared, and `_last_echo_at` is seeded from the moment the peer appears rather
than from `start()` -- otherwise a unit that connected late would be measured
against a clock that had been running since before it existed.

An echo send that raises `ConnectionError` retires the unit immediately instead
of logging a warning and trying again next tick: that error means the link is
provably gone, so there is nothing to retry. It goes through the same
`_disconnect_unit` as the watchdog, so parked receives and periodic senders
for the unit are released too. Any *other* exception keeps the original behaviour: log
it, keep trying, and let the watchdog be the thing that gives up.

The watchdog sleeps until each unit's *deadline* (`last echo + EchoTimeout`)
rather than polling on a fixed tick. Waking earlier only to find the deadline
hasn't passed is wasted work, and waking on a fixed `EchoTimeout` tick would
push worst-case detection out to nearly 2x the timeout (an echo landing just
before a tick resets the clock, but the next check is still a full timeout
away). Sleeping to the deadline wakes at most once per timeout period *and*
detects the death at the deadline itself -- the test suite observes the
disconnect at exactly `EchoTimeout`.

## 6a. Periodic sending

```python
connection.periodic_sending(data: Message, interval: int | float,
                            unit_name: str | None = None) -> None
connection.stop_periodic(opcode: int, unit_name: str | None = None) -> bool
```

`data` comes first, then `interval`. `periodic_sending` behaves exactly like
`send_message` but keeps sending in the background every `interval` seconds.

Tasks are tracked in `self._periodic_tasks`, keyed by the same
`(unit_code, opcode)` route key as subscriptions. Calling it twice for one
route **replaces** the sender -- the old task is cancelled and awaited before
the new one is stored, so two senders can never overlap and quietly double
the rate. A send that fails is logged and retried next tick rather than
killing a schedule the caller believes is still running. `stop_periodic`
returns whether anything was actually running. Both are forwarded by
`CompositeUnit` to its send-capable member.

## 7. The Composite Connection Challenge

`CompositeUnit` (`composite.py`) combines several direction-limited
connections into one logical Unit via composition, not monkey-patching. Every
`Connection` exposes `can_send` / `can_receive` flags; `MulticastConnection`
now derives these **entirely from `config.side`**:

```
Side.SENDER   -> send-only
Side.RECEIVER -> receive-only
anything else -> duplex
```

(There is no `mode`/`duplex` key in `config.extra` for multicast any more --
`UdpConnection` still supports its own `mode` extra flag, which is how the
sandboxed test below stands in for a real send-only Multicast link.)

`CompositeUnit.__init__` picks the one send-capable and one receive-capable
member from its `members` list and raises immediately if that's ambiguous or
impossible. `send_message`/`receive_message` on the composite simply
delegate to the right member, forwarding the same `opcode`/`unit_name`/
`timeout` signature as a plain `Connection`.

```python
beacon = mgr.create_composite("BeaconUnit", {
  "transport": {"protocol": "multicast", "side": "sender", ...},
  "receive": {"protocol": "udp", "side": "server", "mode": "receive_only", ...},
})
beacon.start()
beacon.send_message(Beacon(...))
unit, payload = beacon.receive_message(opcode=21)
beacon.close()
```

> **Sandbox note:** `test_framework.py`'s composite demo uses two directional
> **UDP** links because this execution sandbox's network namespace has no
> multicast routing (confirmed independently with raw sockets). `multicast.py`
> is a complete, working implementation -- swap the `"transport"` member's
> `"protocol"` to `"multicast"` and its `"side"` to `"sender"` (and the peer's
> to `"receiver"`) on a network that supports multicast, and nothing else in
> the calling code changes.

## 8. Lifecycle: absolute teardown

`Connection.close()` closes every socket/transport (`_do_stop()`), then
cancels and `await`s every tracked background task, and finally fails any
`receive_message()` still parked with `ConnectionError`; a
`wait_for_connected_units()` parked across it returns False. Standing
on-receive/on-connect registrations are kept, so a restarted connection keeps
its handlers. A `start()` that fails part-way closes whatever it had opened. Every async task the framework starts -- read loops, in-flight echo
replies, periodic echo senders, echo watchdogs, and `periodic_sending`
schedules -- goes through `self._track()`, so a single sweep over
`self._tasks` covers all of them; `_periodic_tasks` and `_echo_tasks` hold
the *same* Task objects and are only cleared of their stale entries.
`ConnectionManager.shutdown_all()` does this for every managed connection in
reverse creation order, tolerating individual failures. One real Python
<=3.12 bug is documented and fixed in `tcp.py`:
`asyncio.Server.wait_closed()` blocks until every accepted connection has
*also* finished, so peer writers must be closed **before** awaiting it.

Two further details concern events that are *normal* for a network link but
used to be reported as failures:

- `TcpConnection._read_loop` catches `OSError` on its own, before the catch-all
  `except Exception`. A peer that vanishes rather than closing politely -- an
  RST (`WinError 64`/`10054`), a killed process, an interface dropping -- is
  logged at INFO exactly like a graceful close. `logger.exception` and its
  traceback stay reserved for things that genuinely should not happen, so a
  traceback in the log remains a real signal.
- `_EventLoopThread` installs a loop exception handler that demotes exactly one
  artifact to DEBUG. `_ProactorBasePipeTransport._call_connection_lost` calls
  `sock.shutdown()` on a socket whose peer is already gone; CPython guards that
  call for `ConnectionResetError` only, so on Windows an RST makes asyncio
  report an unhandled `OSError` *after* the transport is already dead -- there
  is nothing to act on and nothing is lost. The match is deliberately narrow
  (that callback, an `OSError`, one of four Windows codes); every other
  context, including any other `OSError`, is passed to
  `loop.default_exception_handler` unchanged.

## 9. DDS: one unit of a DDS Interface

`dds.py` is the one protocol here that is not socket-based. A DDS node is not
configured with sockets and hand-written routes but as **one unit of a DDS
Interface** -- the generated Python module that is the system contract:

```python
# GENERATED from the system XML -- reference: core/DDS/Interfaces/Radar_PSM.py
from core.DDS import DdsUnit, register_idl_folder
register_idl_folder("..pyIdl", __package__)  # rtiddsgen bare imports; see core/DDS/CLAUDE.md
from ..pyIdl.topics import Status, Track     # generated sibling, relative

SYSTEM = "ExampleSystem"

SensorUnit = DdsUnit(unitCode=0x01, publish=(Track,), subscribe=(Status,))
ControlUnit = DdsUnit(unitCode=0x02, publish=(Status,), subscribe=(Track,))
```

```json
{"protocol": "dds", "unit": "SensorUnit", "dds_interface": "ICD.Interfaces.dds_interface"}
```

Name it dotted when application code imports the topic classes, by path when
it does not (gsim) -- see *Class identity* below.

Two naming rules keep the Interface that small: a unit's name is the variable
its `DdsUnit` is bound to, and a topic's name is its class's wire type name
(the class name, unless pinned with `idl.type_name` -- `P_Radar_PSM::Track`). From
the config's `unit`, `dds_config.resolve_unit` derives -- at load, so a broken
contract fails `create()` -- this unit's code, its peers (every unit that
publishes what it subscribes or subscribes what it publishes) and its topics.
`side`, `ip` and `local_ip` are `None`. A config naming any of them, or
`unitCode` / `connections` / `topics` / `idl_modules` / `Structures` / `header`
/ an echo key, is refused with the reason -- each is either a socket concept,
fixed by the ICD, or now the Interface's to say.

Optional keys override deployment defaults that are constants in
`dds_config`: `domain_id` (`DEFAULT_DOMAIN_ID`), `qos_file` (`DEFAULT_QOS_FILE`,
an absolute path to `core/DDS/Configuration/UNIVERSAL_QOS.xml`) and
`qos_profile` (default: the file's `is_default_qos` profile). The RTI license is
`core/rti_license.dat` (`DEFAULT_LICENSE_FILE`), exported as `RTI_LICENSE_FILE`
before RTI is imported unless the environment already sets it.

**Entities follow the Interface, and nothing else**: a DataWriter per topic the
unit publishes, a DataReader per topic it subscribes. `@idl.struct` has no
"this is a topic" marker; a struct is a topic only because a `DdsUnit` lists
it, so the nested `A_sourceID` struct never gets an entity.

**Routes are keyed by topic, not opcode.** DDS puts the topic on the wire, so
the route key is `(unit_code, topic_name)`, and callers name a topic by its
class, a sample of it, or its name -- wherever the framed protocols take an
opcode:

```python
unit.send_message(Track(track_id=1))              # topic from the sample's class
status = unit.receive_message(Status, timeout=5)  # topic from the class
unit.handle_on_receive(Status, on_status)          # or @route(Status) in a UnitHandler
```

`unit_name` may be left out whenever exactly one peer is at the other end of
the topic. An int is refused: DDS has no opcodes.

**A topic is not a unit.** A DataReader serves every publisher of its topic at
once, so the sending unit is read off the SAMPLE: always
`A_sourceID.A_systemId`, the sender's unit code (`A_sourceID` is the ICD's
fixed `A_platformId: int32, A_systemId: int16, A_moduleId: int16` struct),
falling back to the Interface when it lists exactly one publisher. A unit never
receives its own samples, even on a topic it both publishes and subscribes: its
participant ignores itself. A topic with several publishers must carry
`A_sourceID`; the Interface is trusted, so
check this offline with `core/tools/validate_interface.py`. A sample from a peer the
Interface does not list as publishing that topic is warned about once and
dropped.

### Without an Interface: `dds_idl`

A node may skip the Interface and name only the generated pyIdl topic file, or
a list of them. Its topics are those files' `C_*` classes, and it uses only the ones it picks --
in config, in code before `start()`, or both (directions only widen: a topic
subscribed and published is `both`):

```python
config = {"protocol": "dds", "dds_idl": "core.DDS.pyIdl.Radar_PSM",   # or a list of files
          "use_topics": {"C_Radar_Status": "subscribe"}}   # optional
radar = manager.create_dds("radar", config)                # typed DdsConnection
radar.publish(C_Radar_System_Target_Cmd)                   # a class, or a list of them
radar.subscribe([C_Unified_Radar_Status])
radar.start()
```

- `dds_idl` and `dds_interface` are exclusive; `use_topics` needs `dds_idl`.
  A `use_topics` name two files both define is refused; pick that class in code.
- `create_dds` is `create` typed as `DdsConnection` (so `publish`, `subscribe`
  and `wait_for_subscribers` are visible to the IDE); it refuses other protocols.
- `wait_for_subscribers` takes one topic or several.
  `unit` is optional (a name for logs, default the file's name).
- The file's folder is registered for rtiddsgen's bare imports before it is
  loaded, and the dotted/path naming rules below apply to it as to an Interface.
- No unit code and no peers: no unit ever connects, so `on_connect` never
  fires; wait with `wait_for_subscribers`. A topic's one route is
  `(None, topic_name)` and `unit_name` is never given.
- `publish()`/`subscribe()` raise after `start()` and on an Interface unit;
  `start()` with no topics picked raises. The connection's live topics are its
  own (`_dds`); `config.dds` keeps the configured ones.

### Class identity

The Interface imports the topic classes, and application code builds samples
from them, so both must hold the SAME class objects. One file imported two ways
-- once by the application's `import`, once by the config's path -- is two
modules and two copies of every class. So a generated file (DDS Interface or
IRS structures file) is named one way only:

- **rapay as a library** -- the application imports the file itself, so the
  config names it **dotted, spelled exactly like that import**, and its root
  folder is on `sys.path` (running the script from that folder does it):

  ```python
  from ICD.Interfaces.dds_interface import Track      # app's own import
  config = {"protocol": "dds", "unit": "SensorUnit",
            "dds_interface": "ICD.Interfaces.dds_interface"}  # same spelling
  ```

- **gsim** -- nothing but gsim loads the file, so it is named **by path** and
  imported under a synthetic `irs_structures.*` name.

Either way the generated file's relative imports (`..pyIdl`) resolve. A path
load of a file already imported under a real name raises `ImportError` naming
the dotted name to use; an import made *after* the path load cannot be caught,
but a topic class from that second copy raises an error naming both modules.

### QoS

One universal QoS XML of named profiles; per-topic settings live *inside* a
profile as `topic_filter` attributes. Only the topic-aware accessors read them:

```
set_topic_*_qos(profile, topic)   # a named qos_profile
get_topic_*_qos(topic)            # the file's default profile
```

The profile-only accessors (`datawriter_qos_from_profile(profile)`,
`.datawriter_qos`) take no topic and so **cannot see a filter** -- they hand
every topic the baseline and never say so, which is why `dds.py` does not use
them for topics, writers or readers. Nothing applies until a QoS object is
passed to an entity's **constructor**, and writer/reader QoS is what RxO
matching compares: mismatch it and the pair never connects, with no error and
no data.

### Lifecycle

`participant.close()` closes every topic, writer and reader the participant
contains, so teardown is that one call -- after the read loops are cancelled.
The order is the one thing RTI cannot do for us: each loop's ReadCondition sits
on `rti.asyncio`'s process-wide WaitSet, and cancelling the loop is what
detaches it. A start that fails part-way closes what it had created.

### Everything else that differs

- **Two silent failures remain DDS's own**: the type NAME (the class name,
  unless pinned with `@idl.struct(type_annotations=[idl.type_name(...)])`;
  the topic name follows it) and EXTENSIBILITY must match the peer's IDL. `rtiddsspy -domainId <N>` shows what
  a peer actually advertises.
- **Echo is refused at config load.** It transmits raw bytes, which a
  DataWriter cannot accept; LIVELINESS QoS is the mechanism that belongs there.
- **`_do_send` takes a typed sample, not bytes**, checks that the destination
  subscribes the topic, and stamps our unit code into `A_sourceID.A_systemId`
  (a value the caller set is never overwritten).
- **`rti.asyncio` must stay imported.** `DataReader.take_data_async` does not
  exist until that import monkey-patches it on.

## Verified

`test_framework.py` exercises, end-to-end over real loopback sockets:

- TCP: multi-port server + client, header framing, mandatory `opcode`,
  multi-unit routing, bidirectional round trip, absolute teardown.
- UDP: single implicit unit (`unit_name` optional, `opcode` still required).
- CompositeUnit: send-only + receive-only links combined into one Unit,
  direction enforcement, absolute teardown of both members.
- Subscribe-or-drop filtering: a message sent before anyone is subscribed is
  confirmed dropped, not delivered to a later `receive_message()` call.
- Echo consumption: an inbound echo refreshes liveness, never reaches the
  application via `receive_message()`, and triggers no reply.
- `trigger_function`: a request/response round trip completes in a single
  `receive_message()` call with no background thread and no sleep-before-send;
  a trigger that raises propagates unchanged and releases the route.
- `handle_on_receive`: a standing callback answers repeated requests, calls
  back into the sync API from its executor thread without deadlocking, and is
  removed by `stop_on_receive()`; polling and handling one route at once is
  rejected.
- Periodic echo with a single shared `echo_opcode`: both peers stay alive
  across ~5 intervals, and the measured send count proves no echo storm.
- `EchoTimeout`: a unit whose peer never answers is disconnected
  automatically, and subsequent sends on it are refused.
- `periodic_sending` / `stop_periodic`: repeated delivery, task *replacement*
  on a repeat call for the same route, and confirmed silence after stopping.
- One subscriber per route: a second concurrent `receive_message()` for the
  same `(unit_code, opcode)` is rejected with `RuntimeError`.
- Class-based handlers (`UnitHandler`/`@route`): `ConnectionManager.create(...,
  handler_class=...)` installs a class's routed methods as ordinary
  `handle_on_receive` callbacks and answers a request end-to-end; a
  class-routed opcode refuses a competing `receive_message()` exactly like a
  hand-registered callback would, while an unrelated opcode on the same
  connection is unaffected; a `handler_class.unitCode` matching no configured
  unit fails `create()` atomically, before the connection is registered with
  the manager.
- Hierarchical echo config: per-unit opcodes override the connection-level
  ones, units without any inherit them, `null` opts a unit out, and the
  timing keys stay shared through all of it; a unit's opcode keys replace the
  global set as a group rather than half of it; a merge that violates
  `EchoTimeout > EchoInterval` fails at load naming the unit. Behaviourally:
  two units on one TCP server heartbeat on their own opcodes, and one opcode
  is consumed as an echo on one unit while being delivered as application
  data on the other.
- Echo lifecycle vs. real peer state: a two-unit TCP server sends no echo and
  drops no unit while nothing is connected, arms unit1's echo alone when
  unit1's client connects (unit2 stays independently disarmed), holds the link
  up past `EchoTimeout` on that heartbeat, stops echoing when the peer closes,
  and resumes automatically on reconnect.
- `wait_for_connected_units`: `int`/`str`/`list[str]` targets, `False` on
  timeout, `ValueError` on impossible targets, and a waiter parked before the
  final unit connects is released the moment it does.
- IRS parsing: an application object survives a round trip as an object, a
  payload the parser rejects is logged and dropped while the connection keeps
  working, and `handle_on_receive`/`periodic_sending` use the same codec.

Run it with `python3 test_framework.py`.
