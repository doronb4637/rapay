# Event Generator

An XML-driven state and scenario execution engine for unit simulation over TCP, UDP and Multicast.
You describe what a simulated unit says, expects and asserts in XML; the engine handles the sockets,
the message encoding, the threading and the timing.

```bash
# check a configuration without opening a socket -- start here, always
python -m eventgen validate --config config

# see what starts each use case
python -m eventgen show-routes --config config --unit Tiful

# reactive: answer the peer until you stop it
python -m eventgen run --config config --unit Tiful

# standalone: run every manual use case, then exit non-zero if any failed
python -m eventgen run --config config --unit DTU --standalone --report results.xml
```

A working two-unit example lives in `examples/config/`. Run `--unit Tiful` in one shell and
`--unit DTU --standalone` in another to watch a full exchange.

## How a configuration is laid out

```
config/
└── Tiful/                       the unit you are simulating
    ├── connection.json          transport: protocol, IP, ports, unit codes, Structures
    ├── GlobalRegistry.xml       the unit's state, shared by the use cases of every peer
    ├── Panel.xml                optional: how GSim draws that state (sliders, dropdowns...)
    └── DTU/                     one directory per peer, named exactly as in connection.json
        ├── AnswerFlagQuery.xml  a use case
        ├── Heartbeat.xml
        └── payloads/            optional pre-canned JSON bodies
```

`connection.json` is an ordinary core connection config — the schema is
`core/configs/connection.schema.json`, and its `Structures` entry names the `.py` file that defines
your messages (the ICD).

**There is no opcode map and no routing table.** Message names come from the ICD, and each use case
says what starts it. If a name is ambiguous or a field does not exist, `validate` tells you before
anything runs.

## Writing a unit

- [USE_CASES.md](USE_CASES.md) — the use case XML: triggers, actions, fields, values, expressions,
  variables, `GlobalRegistry.xml`, and editor support.
- [PANEL.md](PANEL.md) — `Panel.xml`, the controls GSim draws for the unit's state, and running a
  unit folder inside GSim.

## When something goes wrong

`validate` reports every fault in one pass, naming the file, the step, and what would have been valid:

```
4 configuration error(s):
  [1] Broken.xml <Send>: no message named 'unitStatus' that unit 0x01 can send on link 'DTU'
      [structures: Tiful.tiful_to_dtu] -- known: ArrayOfAreas, GeneralFlag, StructMessage
  [2] Broken.xml: <Send> status: GeneralFlag has no such field -- it has Flag, value
  [3] Broken.xml: <Send> Flag: 'PURPLE' is not a member of E_Flag -- has OFF, INITIALIZING, ON
  [4] Broken.xml: <Log> local.neverDeclared: not in <VariablesDefinition> -- declared: (none)
```

A configuration fault stops the engine before it starts. A run-time fault (a timeout, a failed
`assert`, a value the ICD refuses) fails only that run, with a step-by-step timeline:

```
Never Arrives [Never Arrives#1] -> FAILED
  FAIL Receive   receive   203.87ms  no GeneralFlag from Tiful within 200ms matching Flag='INITIALIZING'
```

In reactive mode the engine keeps serving everything else. In `--standalone` it collects the results,
writes them to `--report` (`.json` or JUnit `.xml`) and exits non-zero, so it works as a CI gate.

## Design notes

`CLAUDE.md` in this directory explains the architecture and, more usefully, *why* each part is the way
it is: how a message is routed to the right use case, why the engine owns its own scheduler instead of
using the framework's, and what it does about the things the framework does not report.
