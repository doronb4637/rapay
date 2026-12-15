# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`eventgen` (Event Generator): an asynchronous, XML-driven state and scenario execution engine for
unit simulation over TCP / UDP / Multicast. Simulation engineers describe stateful messaging
protocols, validation rules, branching scenarios and periodic loops entirely in XML, with no Python
and no knowledge of the transport layer. It is an application (run as `python -m eventgen`), not a
library, and it is not in the `rapay-core` wheel.

Two operating modes, independent of whether the simulated unit is a network server or client:

- **Reactive** — waits for inbound traffic. An arriving message either satisfies a `<Receive>` in a
  running use case or instantiates one. `onConnect` use cases fire on link establishment.
- **Standalone** — an autonomous driver, and the **test-runner mode**: it runs every `manual` use
  case in order, aggregates pass/fail, writes JSON or JUnit-XML and exits non-zero on failure.

## The one rule that matters more than any other in this package

**`core/` is never modified.** No edits, no monkey-patches, no reaching into private attributes to
"just fix" something. If a change to `core` would genuinely be the better fix, that is a conversation
to have with the user first, not a decision to make unilaterally. This is the repo-wide rule; see
`gsim/CLAUDE.md` for the four times it has been used, each with explicit authorisation.

`eventgen` has not needed it once. Everything it needs from `core` it gets by importing and wrapping.
Enforced structurally by `eventgen/core_gateway/`, and checkable mechanically before any commit:

```bash
# Nothing outside core_gateway may import core
grep -rn "^from core\|^import core\|^from IRS\|^import IRS" eventgen --include=*.py | grep -v core_gateway
# must print nothing except eventgen/tests/ (which legitimately drives core directly)

# core itself must be untouched
git status --porcelain core   # must print nothing
```

`eventgen` must never import `gsim`. The arrow points the other way: GSim hosts Event Gen in-process
(`gsim/core_gateway/units.py`) and imports it, so anything here that GSim uses is a public surface
(see section 9). One file is still duplicated from gsim; see "The two copies".

```bash
grep -rn "^from gsim\|^import gsim" eventgen --include=*.py   # must print nothing
```

## Commands

```bash
# Load everything, resolve every message name, field and variable. No sockets. START HERE.
.venv/Scripts/python.exe -m eventgen validate --config eventgen/examples/config

# The routing table ROUTING_MAP.xml used to hold, derived rather than maintained
.venv/Scripts/python.exe -m eventgen show-routes --config eventgen/examples/config --unit Tiful
.venv/Scripts/python.exe -m eventgen list-usecases --config eventgen/examples/config --unit DTU

# Reactive: serve until interrupted
.venv/Scripts/python.exe -m eventgen run --config eventgen/examples/config --unit Tiful

# Standalone: run every manual use case, exit non-zero if any failed
.venv/Scripts/python.exe -m eventgen run --config eventgen/examples/config --unit DTU \
    --standalone --report out.xml

# Tests. `pytest` from the repo root runs core's suite and this one.
.venv/Scripts/python.exe -m pytest eventgen/tests
```

To see the whole thing work, run `--unit Tiful` in one shell and `--unit DTU --standalone` in another.

## Layout

```
eventgen/
  __main__.py            CLI: run | validate | show-routes | list-usecases
  session.py             a config directory -> a runnable unit; the layout lives here
  panel.py               Panels/*.xml -> the named panels a host draws; never read by the engine
  errors.py              ConfigError (process-fatal, collected) vs RunError (fails one run)

  core_gateway/          THE ONLY PACKAGE THAT IMPORTS core
    bootstrap.py           repo root on sys.path; imported first by every sibling
    registry.py            per-(peer, direction) message NAME -> route; replaces OPCODE_MAP.xml
    schema.py              message class -> the legal field paths
    payloads.py            a <Payload> -> a built IRS message           [_prepare shared with gsim's]
    fieldpath.py           path resolve/assign, operator table, the enum rule  [copy of gsim's]
    timing.py              sleep_until / high_resolution_clock / wall_time     [GSim imports this one]
    link.py                LinkSpec (parsed, no sockets) and Link (live)
    dispatch.py            the ONE handle_on_receive per (peer, opcode)

  usecase/               XML -> model. No execution.
    model.py               frozen dataclasses: UseCase, Trigger, Send, Receive, If, ...
    loader.py              XML -> model, structure only
    binder.py              resolves names against IRS and refuses what does not fit
    expr.py                references, subscripts, and a restricted expression AST
    eventgen.xsd           editor autocomplete only; the binder is the enforcing layer

  engine/
    runtime.py             one unit running: dispatcher, scheduler, admission, runs
    arrivals.py            one inbound message + the claim that decides who handles it
    inbox.py               one run's bounded buffer and its place to wait
    runner.py              the step interpreter, on the run's own thread
    scheduler.py           periodic sends: absolute deadlines, per-tick re-evaluation
    state.py               global (per unit) / local (per run) / trigger scopes
    report.py              run outcomes, timelines, JSON + JUnit-XML

  examples/config/       a corrected Tiful <-> DTU sample set
  tests/
```

### What this package uses from `core`

| import | used for |
| --- | --- |
| `core.connections.ConnectionManager` / `Unit` / `ConnectionConfig` | `link.py` — the factory, and the parsed config the `Unit` Protocol does not expose |
| `core.IRS.irs_parser.Interface` (+ its error types) | `registry.py` — the name index, read-only, one per link |
| `core.IRS.core.{ArrayField, Structure}`, `IRS.bitfields.BitField`, `IRS.fields.{Field, EnumField, BaseField}` | `schema.py`, `payloads.py` — introspecting `Message._fields_` |
| `core.connections.config.load_interfaces` | `link.py` — each peer's `Interface`, built exactly as a `Connection` builds it, with no sockets |

All four are confined to `core_gateway/`. Nothing in `usecase/` or `engine/` imports `core`.

## Configuration

```
config/
+- Tiful/                    the simulated unit
   +- connection.json        a core connection config (core/configs/connection.schema.json)
   +- GlobalRegistry.xml     the unit's state, shared by every peer; refused inside a peer dir
   +- Panels/*.xml           optional; how a host draws that state, one tab per file (default: one control per variable)
   +- DTU/                   one directory per peer; the name MUST match a connections[] key
      +- *.xml               use cases, each declaring its own <Trigger>
      +- payloads/*.json     optional pre-canned <Send payload="..."> bodies
```

`connection.json` is the piece the original specification had nowhere to put — there was no place for
IP, port, protocol or `Structures`. It reuses core's existing published schema rather than inventing
a format.

### Two files the original design had, and why they are gone

**`OPCODE_MAP.xml` is derived, not written.** The hand-maintained map in the configuration this
project started from had drifted from the ICD on *every* entry: it claimed `getGeneralFlag` was
`0x0001` where `core/IRS/Structures/Tiful/tiful_to_dtu.py` registers `GetGeneralFlag` at `0x0011`,
and `0x0001` on that unit is really `ArrayOfAreas` — so it did not merely miss, it collided with a
real and different message. `unitStatus`, `changeStatus` and `TC_numAndConf` were not registered at
all. IRS owns `(unitCode, opCode) -> message class`; a second copy drifts.

It could not simply be corrected either, because a flat `name -> opCode` map is **structurally
lossy**: `GeneralFlag` (unit `0x01`) and `SetGeneralFlag` (unit `0x02`) share opcode `0x0012` in
opposite directions, and `core/IRS/Structures/Test/test_messages.py` registers one class `Text` on 22
routes including `(1, 10)` *and* `(1, 11)`. `registry.py` therefore holds one index per
`(peer, direction)`, and a name matching several opcodes **raises at load** naming every candidate,
with `opcode="0x..."` as the explicit escape hatch.

**`ROUTING_MAP.xml` moved into the use cases.** Each declares its own `<Trigger>`, and the engine
indexes them at load. Two use cases claiming one message is a load error naming both files — the same
collision safety the central table gave, enforced by code instead of by the convention that a file be
named after its message, a convention the original sample broke twice. The sample also contained a
dangling entry naming a file that did not exist, and a whole peer directory with no routing map at all
whose use cases were therefore unreachable; neither is expressible now. `eventgen show-routes` prints
the derived table for auditing.

## Architecture

### 1. The isolation boundary: `core_gateway`

`bootstrap.py` puts the **repo root** on `sys.path`, not `core/` — `core` is an ordinary package rooted
there and putting `core/` on the path as well is what gives a process two `IRS` module objects, a
failure that is silent rather than an `ImportError` (`core/IRS/_alias.py`). Every module in the package
imports it first with a `# noqa: F401` marker so an import sorter cannot lose the ordering.

### 2. One dispatcher, never `receive_message`

Exactly one `handle_on_receive` per `(peer, opcode)`, installed for **every** route the peer can send.
Core drops a message on an unowned route silently — no log, no counter, no exception
(`core/connections/base.py:434-436`). A host's traffic view (`on_traffic`, GSim's console) sees only
what the dispatcher receives, and the host cannot add its own callback because a route has one owner,
so registering eagerly is the only way every message reaches it. A message nothing in eventgen handles
is normal traffic: it is counted (`unhandled`), not logged.

It is also the only arrangement core permits. A route has one owner: a parked `receive_message()`
future XOR a standing callback, and only **one** concurrent waiter (`core/connections/_routes.py:85-97`,
`:124-134`). Two use cases waiting on one message, or a use case waiting on a message that also
triggers one, would be a `RuntimeError` at registration.

Handlers install **before** `unit.start()` (a peer can have data waiting the instant the socket opens)
and are tracked by their own flag, not by whether the link is running — guarding on `running`
re-registers on a retry and core correctly refuses, which would break the everyday
start-the-client-before-the-server flow.

### 3. A waiting `<Receive>` beats a trigger, and it is settled synchronously

`handle_on_receive`'s own docstring warns that a slow callback may run concurrently with itself, and
delivery goes through `run_in_executor(None, ...)` (`base.py:549`) — so **two messages on one route can
reach the engine out of wire order**. A `<Receive>` therefore can never mean "the next message on route
R"; it must be `match`-driven.

A blocked `take()` registers its predicate on its inbox, and `Inbox.push` evaluates it **inline, on the
dispatcher thread**, reporting whether it claimed. By the time the dispatcher has offered an arrival to
every waiting inbox, the claim has either happened or provably will not — so the decision to fire a
trigger instead rests on a settled fact, not on a race between a notify and a thread start. Evaluating
a run's predicate from another thread is safe precisely because the run is BLOCKED while it is
registered, so it cannot be mutating the variables the predicate closes over.

**The claim is on the shared `Arrival`, not on a per-inbox copy**, and both alternatives are wrong:

- broadcast without a claim makes two concurrent runs both answer one request — the simulated unit
  replies twice, and the evidence is on the far side of the link;
- first-armed-FIFO makes run A consume run B's correlated reply, so B hangs to its timeout and reads
  as a peer bug, and correlation ends up depending on arm order, which is what `match` exists to own.

Two more properties fall out of the buffer: a reply that arrives **before** the `<Receive>` step is
reached is still matched (the race `receive_message`'s `trigger_function` closes in core, and that XML
cannot reach because send and receive are separate steps), and an arrival rejected at push time is
re-tested by the next `take()` once its variables are bound.

Every inbox carries `received / claimed / dropped_overflow / predicate_errors` and they reconcile.
`predicate_errors` is what distinguishes a bad `match` from a dead link.

### 4. Threading: admission on runs, not threads

The receive callback runs on the loop's **default `ThreadPoolExecutor`, shared process-wide by every
connection**. A step blocking there would starve every other link. So the dispatcher pushes, decides,
enqueues and returns; it never executes a step.

Admission is a count, not a pool. A run blocked in a 30 s `<Receive>` occupies a thread doing nothing,
so a pool sized for CPU would deadlock the moment one use case waited on another. Each admitted run
gets its own daemon thread; the gate is per-trigger (`single` / `restart` / `parallel(n)`) plus a global
`MAX_ACTIVE_RUNS`, with an explicit refusal and a counter rather than a silent queue.

Stop is **signalled via `threading.Event`, never joined** — abort may be called from the dispatcher
while a run is inside `send_message`, blocked on core's loop.

### 5. Periodic sends: core's `periodic_sending` is unusable here

Three reasons, and the first alone settles it:

1. **It encodes the payload once, at schedule time** (`connections/CLAUDE.md` §2a). The whole point of
   `<value value="global.unitStatus"/>` inside a periodic send is that it is re-read every tick.
2. It sends via `_do_send` on core's own loop, so nothing eventgen logs, counts or reports would ever
   see its own periodic traffic.
3. It is keyed by route in core's table, so two runs periodic on one route collide inside core.

`scheduler.py` paces against **absolute deadlines** (sleeping `interval` after the work makes the real
period `interval + work`) and an overrun **skips and realigns**, counting `missed_ticks` — a catch-up
burst would misrepresent the traffic pattern the schedule exists to reproduce. Schedules are keyed by
`(peer, opcode)` and a restart **replaces**, so re-running a use case cannot double a heartbeat rate.

### 6. Disconnect is reactive: there is no watcher thread

Core has no `handle_on_disconnect`, and polling `active_units` produces no disconnect edge at all on
DDS or on echo-less UDP/multicast — `_do_start` marks every unit connected and nothing ever retires it
(`dds.py:546`, `:613-624`). The send is the thing that reliably knows, so a `ConnectionError` retires
the loop on the spot, the same rule core's own echo sender uses ("the link is provably gone"). Without
it a 200 ms loop books five failures a second for ever. A run blocked in `<Receive>` simply times out.

`onConnect` triggers use `handle_on_connect`, which core allows once per unit, so the runtime owns it
and fans out. It **does not fire retroactively** (`connections/CLAUDE.md` §5c), so a peer already in
`active_units` at arm time is fired explicitly — without that, arming a handshake on a running link
does nothing until the peer happens to reconnect, which reads as the feature being broken on first use.

An **echo timeout** makes core forget that peer's receive callbacks (`RouteTable.drop_unit`) while
keeping its on-connect callback, so the runtime registers one on-connect callback for **every** peer
and `Dispatcher.restore` re-registers the dropped routes there. Routes still registered are skipped:
replacing a live callback would open a gap in which an arriving message has no owner. Without this, a
peer back from an echo timeout reads as connected while everything it sends is silently dropped.

### 6a. DDS is refused at load, and no port is abstracted for it yet

`LinkSpec._reject_unsupported_protocol` raises on `protocol: "dds"` with the reason. Without it, DDS
registers no IRS routes at all, so every step in every file would fail with "no message named 'X' ...
known: (none registered)" — which reads like a broken `Structures` path rather than an unsupported
transport.

A `Payload` port with an IRS implementation and a DDS stub was considered and deliberately **not**
built: one implementation behind an interface is the speculative abstraction this repo's conventions
warn against. The seam exists anyway and is two functions wide — `payloads.build_message` on the way
out and `Arrival.payload` on the way in are the only places the IRS shape is assumed. When DDS is
wanted, those are what gain an adapter.

The part to get right then is the enum representation, because it is a real asymmetry rather than a
detail: IRS's `to_dict()` yields the member NAME (`"ON"`), while `dataclasses.asdict()` on an
`@idl.struct`'s `IntEnum` yields the enum itself, which compares equal to an int. An adapter must
normalise to names, or `<Flag match="ON"/>` would mean two different things on the two transports —
exactly the drift `fieldpath.py` exists to prevent, reintroduced across a transport boundary.

### 7. Two scopes of failure

The specification's "zero silent errors" and "halt immediately" conflate two different things, and
collapsing them is how a flaky peer takes down a simulator:

- **`ConfigError` — process-fatal.** Unknown message name, unknown field, undeclared variable, bad
  operator, duplicate trigger, a peer directory matching no `connections[]` key. `ConfigErrors` carries
  **every** fault found so one `validate` fixes a configuration rather than one round trip per mistake.
- **`RunError` — fails that run.** Timeout, `assert` mismatch, a payload IRS refuses. Logged with a
  full step timeline; reactive mode keeps serving every other link, standalone aggregates and exits
  non-zero.

### 8. `match` / `assert` / `set` / `value` are four different things

| attribute | where | meaning | on failure |
| --- | --- | --- | --- |
| `value` | `<Payload>` | assign | encode error, run fails |
| `match` | `<Receive>` `<Process>` | correlate: is this arrival mine? | **keep waiting**; the arrival stays available to other runs |
| `assert` | `<Receive>` `<Process>` | must equal | **run FAILS** — the peer violated the spec |
| `set` | `<Receive>` `<Process>` | bind into a variable | run fails if absent |

Separating `match` from `assert` is the point. The original `<Field source="Flag" value="..."/>` could
express only one of them, which makes a correlation miss indistinguishable from a protocol violation.

### 9. Hosting: how GSim drives a running unit

A host holds the `LinkRuntime` that `session.load_unit` + `build_runtime` give it. The whole surface
is listed in `engine/runtime.py`'s module docstring: `globals` (`snapshot`, `set_external`,
`on_change`), `on_traffic`, `on_run_finished`, `manual_use_cases`, `start_manual`. Plain callback
attributes, one listener each, because there is one host.

- **Every callback runs on an engine thread** — core's executor for arrivals, a run's thread, the
  scheduler's — and must return quickly. The arrival observer fires only after the message has been
  routed, so a slow or failing host can never change which run claims it.
- **`set_external` is the only typed write.** A value from a UI is external input, so it is checked
  against the variable's declared type; `<Set>` inside a use case was already typed by the binder.
- `on_change` fires for every write, including a use case's `<Set>`, so a panel never goes stale.
- **An `enum` global names its ICD enum** (`enum="E_Flag"`); `session._resolve_enums` finds it in
  the unit's structures modules (`schema.find_enums`) and fills `registry.choices`. Those choices
  check the starting value, `<Set>` literals (binder) and `set_external`, and are the dropdown's
  options. Values are member NAMES throughout, because that is how `to_dict()` spells an enum.
- `UnitConfig.panels` is `Panels/*.xml` checked against the registry and the manual use cases
  (`<UseCase>` buttons), or `panel.default_panels`. A panel is rows of groups. GSim adds its own last
  tab, `panel.USE_CASES_TAB`, so that name is reserved.
- **Limits are on the variable** (`min=`/`max=`, or `<Limit field=...>` on a struct), kept in
  `registry.limits` by dotted path. Only `set_external` enforces them; a use case's `<Set>` is not
  limited. Panels copy them onto `Control.minimum/maximum` and each struct `FormField`.
- **A `struct` global names its ICD struct or message** (`struct="Detection"`);
  `session._resolve_structs` stores a `schema.StructLayout` in `registry.structs`. Its value is a
  `to_dict()`; `set_external` builds, fills and encodes every write through IRS before storing it.
- **A host stops and starts a unit more than once.** `LinkRuntime.stop()` releases the dispatcher's
  receive callbacks and the on-connect callbacks (core's `close()` keeps them), so the next `start()`
  can register them again instead of being refused as a duplicate.
- `build_runtime(unit, manager, connection_name)`: a host loading one folder twice (a reload) passes a
  fresh `connection_name`, because a `ConnectionManager` refuses any name it has seen.
- A `TrafficEvent` carries the sending unit's code and the structures module the message class is
  defined in (`Route.defined_in`), which is what GSim's console and Inspector key a schema on.

## Conventions

Same as the rest of the repo: fail loudly at the point of the mistake, comments explain the *why* only
where the logic is non-obvious, no speculative abstraction, no `@beartype` decorators, Python 3.10
syntax ceiling, `from __future__ import annotations` with PEP 604 unions, frozen slotted dataclasses
for value objects, `#:` attribute comments, `logger = logging.getLogger("eventgen.<module>")` at module
scope. Wire-protocol identifiers keep their camelCase spelling (`unitCode`, `opCode`).

Two additions specific to this package:

- **Every fact this file states about `core`'s behaviour was verified by running real code against it.**
  That is not a formality — it already caught one claim in `core/IRS/claude.md` that is wrong in
  practice: `Message(Flag="ON")` via the CONSTRUCTOR stores the member-name string and fails four
  frames later inside `struct.pack`, while `from_dict({"Flag": "ON"})` resolves it correctly. Every
  message is therefore built with `from_dict(...).fill()`, and `test_payloads.py` pins the broken path
  so a change in IRS shows up as a test failure rather than as corrupt frames.
- **`usecase/binder.py` is where eventgen is allowed to be stricter than `core`.** If a requirement
  needs core to accept something it rejects, that is the "ask first" case at the top of this file.

### The two copies

`core_gateway/fieldpath.py` is duplicated from `gsim/core_gateway/` because eventgen may not import
gsim. **A change to one is a change to both.** It holds no state, so two copies in one process are
harmless. The `_prepare` helpers in `core_gateway/payloads.py` match gsim's the same way (the
entry functions differ); a bug fixed in one is fixed in both.

`core_gateway/timing.py` is no longer a copy: GSim imports it from here. `high_resolution_clock` holds
two *process-wide* knobs behind a refcount, and with GSim hosting Event Gen in one process two copies
would each restore the switch interval the other still needs. Moving it (and `fieldpath.py`) into
`core/tools/` remains the cleaner home — a `core` change, so it needs asking first.

What `timing.py` works around, measured on Windows:

- `threading.Event.wait` and `asyncio.sleep` round up to the system timer tick (15.6 ms by default):
  both end in `WaitForSingleObjectEx`. Asking either for 1 ms gives about 15 ms.
- `time.sleep` uses a high-resolution timer instead, but overshoots by up to ~1.4 ms, so
  `sleep_until` sleeps most of the way and spins the last couple of milliseconds.
- The spin yields with `time.sleep(0)`: a bare loop holds the GIL for a whole switch interval and
  starves core's event-loop thread, which every send goes through.
- `time.time()` has the same 15.6 ms granularity, so a perfect 1 ms loop logged with it reads as
  16 ms steps; `wall_time` anchors it to `perf_counter`.
- `timeBeginPeriod(1)` is system-wide while held, so `high_resolution_clock` is taken only while a
  fast schedule runs, never for the life of the process.

### Things worth knowing before changing the engine

- **`Message.to_dict()` is the shape every path addresses**: a scalar is a number, an **enum is its
  member NAME string** (`"ON"`, so `Flag == 2` silently never matches), a struct and a bitfield are both
  nested dicts (so `Area.fr` resolves), an array is a list. Read out of the codec, not assumed.
- **Nothing inside an array is addressable.** `Areas.fr` cannot name one of 35 elements.
  `schema.unreachable_because` turns that into an error naming the enclosing array.
- **A counted array's length is derived from the list, never taken from the XML.**
  `ArrayField.to_bytes` never writes the count and `from_bytes` reads exactly `getattr(instance,
  count_field)`, so a disagreement is silent wire corruption. A fixed array is padded and truncated,
  because core rejects any other length outright.
- **An untyped `<Pair value="0"/>` is inferred as the number 0**, not the string. Defaulting these to
  strings was a real bug: it reached `struct.pack` as "required argument is not an integer", pointing
  nowhere near the file. `of=` on the `<Variable>` is the explicit override.
- **`<Set value="1"/>` is typed from the DECLARED type of the variable it writes**, because there is no
  field to type it against. Same failure mode as above if it is not.
- **`expression` is parsed into a restricted AST at load. Never `eval()`** — a use case file is user
  configuration, and `eval` would make every one of them arbitrary code in the simulator's process.
- **A scope typo is refused, not treated as a literal.** `locl.changedFlag` would otherwise compare
  against the literal string and never match anything, for ever. Quote a value to force literal text.
