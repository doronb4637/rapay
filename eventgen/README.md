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

## A use case

```xml
<UseCase name="Verify Flag Round Trip">
    <Trigger manual="true"/>

    <VariablesDefinition>
        <Variable name="changedFlag"  type="enum" value="ON"/>
        <Variable name="returned"     type="int"/>          <!-- no value = unset -->
        <Variable name="targetStatus" type="int"  value="0"/>
    </VariablesDefinition>

    <Sequence>
        <Send message="GetGeneralFlag">
            <Payload><Flag value="local.changedFlag"/></Payload>
        </Send>

        <Receive message="GeneralFlag" timeout="3000">
            <Flag  match="local.changedFlag"/>   <!-- is this reply mine? -->
            <value set="local.returned"/>        <!-- remember it -->
        </Receive>

        <If expression="local.returned >= 1">
            <Then><Set target="local.targetStatus" value="1"/></Then>
            <Else><Set target="local.targetStatus" value="0"/></Else>
        </If>

        <Send message="SetGeneralFlag">
            <Payload>
                <Flag  value="local.changedFlag"/>
                <value value="local.targetStatus"/>
            </Payload>
        </Send>

        <Receive message="GeneralFlag" timeout="2000">
            <Flag  match="local.changedFlag"/>
            <value assert="local.targetStatus"/>  <!-- must be right, or this run FAILS -->
        </Receive>

        <Terminate status="PASSED"/>
    </Sequence>
</UseCase>
```

### `<Trigger>` — what starts it

| | |
| --- | --- |
| `<Trigger message="ChangeStatus"/>` | the peer sent that message |
| `<Trigger onConnect="true"/>` | the link came up (fires again on reconnect) |
| `<Trigger manual="true"/>` | only when asked, and in `--standalone` order |

A message trigger also takes `concurrency="single|restart|parallel"` and, for `parallel`, `limit="N"`.
`single` (the default) drops a new trigger while one run is still going.

Two use cases cannot trigger on the same message — that is a load error naming both files.

### Actions

| element | required | optional |
| --- | --- | --- |
| `<Send>` | `message` | `periodic` (ms), `payload` (JSON file), `opcode`, `id` |
| `<Receive>` | `message` | `timeout` (ms, default 3000), `shared`, `opcode`, `id` |
| `<Process>` | — | `id` — asserts or binds fields of the triggering message |
| `<If>` | `expression` | contains `<Then>` and/or `<Else>` |
| `<Set>` | `target`, `value` | `id` |
| `<Wait>` | `duration` (ms) | `id` |
| `<StopPeriodic>` | `message` | `opcode`, `id` |
| `<Log>` | `text` | `id` — `${local.x}` is substituted |
| `<Terminate>` | — | `status` (default `PASSED`), `id` |

`<Send periodic="200">` starts a background loop that keeps running after the use case ends, sending
every 200 ms and **re-reading every value on each tick**. Stop it with `<StopPeriodic>`; it also stops
itself if the link drops, and restarting it replaces the old loop rather than doubling the rate.

### Fields

The element is the field's name, nested for structures and bitfields:

```xml
<Header><Id set="local.id"/></Header>
```

| attribute | in | does |
| --- | --- | --- |
| `value` | `<Payload>` | puts a value in the message you are sending |
| `match` | `<Receive>` `<Process>` | decides whether an arriving message is the one you want. **No match means keep waiting** — the message stays available to other use cases |
| `assert` | `<Receive>` `<Process>` | must be equal, or the run **fails**: the peer broke the spec |
| `set` | `<Receive>` `<Process>` | stores the field in a variable |

`match` and `set` can go on the same element. Use `match` for "which message", `assert` for "and it
had better say this" — they are deliberately different, because a reply you were not waiting for and a
peer that is misbehaving are not the same problem.

If a field name is not in the ICD, `validate` says so and lists the ones that are.
Nothing inside an array can be addressed — `Areas.fr` cannot mean one of 35 elements.

### Values

- `local.x` — this run's own variables, from `<VariablesDefinition>`
- `global.y` — the unit's state, shared by every peer's use cases, from `GlobalRegistry.xml`
- `trigger.Field` — a field of the message that started this use case, readable anywhere
- anything else is a literal: `ON`, `1`, `0x12`
- `global.flagStatus[local.which]` — index a dict variable, with a variable as the key
- `'quote it'` to force literal text

A misspelt scope is an error, not a literal. `locl.changedFlag` would otherwise silently match nothing
for ever.

**Enums are written by member name.** `Flag value="ON"`, not `Flag value="2"` — that is how they arrive
off the wire, so a number would never compare equal. A number is accepted and converted for you, and a
name that is not a member is rejected with the list of ones that are.

### Expressions

`<If expression="...">` takes comparisons (`==` `!=` `<` `<=` `>` `>=`) joined with `and`, `or`, `not`
and parentheses:

```xml
<If expression="local.returned >= 1 and global.unitStatus == 1">
```

Enums only support `==` and `!=`; ordering one compares a name to a number and is refused at load.

### Variables

```xml
<Variable name="count"  type="int"   value="0"/>
<Variable name="label"  type="string" value="alert"/>
<Variable name="flag"   type="enum"  value="ON"/>
<Variable name="ready"  type="bool"  value="true"/>
<Variable name="unset"  type="int"/>                      <!-- reading it is an error -->

<Variable name="flagStatus" type="dict">
    <Pair key="OFF" value="0"/>                           <!-- 0, the number -->
    <Pair key="ON"  value="2"/>
</Variable>

<Variable name="names" type="list" of="string">           <!-- `of` types the entries -->
    <Item value="alpha"/>
    <Item value="beta"/>
</Variable>
```

The same syntax fills `GlobalRegistry.xml`, with `<GlobalRegistry>` as the root element, with
one addition: **an `enum` variable there must name its ICD enum**, so its values come from the ICD
and cannot drift from it:

```xml
<Variable name="mode" type="enum" enum="E_Mode" value="STANDBY"/>
```

`validate` then checks the starting value, and every `<Set target="global.mode" value="..."/>`,
against that enum's members, and GSim offers exactly those members in the mode dropdown.

## The unit's panel: `Panel.xml`

GSim draws a panel for each simulated unit, so a person can drive its state while it runs — move
the azimuth, switch the mode to SCAN, raise a fault. Changing a value changes what the unit sends
next: a periodic status message re-reads its variables on every tick, so no use case has to change.

Without a `Panel.xml`, GSim draws one control per `GlobalRegistry.xml` variable, chosen by type.
Write one to group, label and shape the controls:

```xml
<Panel>
    <Group title="Mode">
        <Dropdown var="mode"/>
        <Toggle   var="fault" label="Fault"/>
    </Group>
    <Group title="Antenna">
        <Slider  var="azimuth" min="0" max="360" step="0.5" units="deg"/>
        <Readout var="lastCommand"/>
    </Group>
</Panel>
```

| control | shows a variable of type | attributes |
| --- | --- | --- |
| `<Dropdown>` | `enum` — its ICD members | `var`, `label` |
| `<Toggle>` | `bool` | `var`, `label` |
| `<Slider>` | `int`, `float` | `var`, `label`, `min`, `max` (required), `step`, `units` |
| `<Number>` | `int`, `float` | `var`, `label`, `units` |
| `<Text>` | `string` | `var`, `label` |
| `<Readout>` | anything, read-only | `var`, `label`, `units` |

The default panel uses `Dropdown`, `Toggle`, `Number`, `Text`, and `Readout` for dicts and lists.
`validate` checks that every `var` is declared in `GlobalRegistry.xml` and that its control fits
its type. The panel is only for people: the same use cases run headless in CI without it.

### Running a unit in GSim

In GSim, the folder button in the Connections panel adds a unit folder (the one holding
`connection.json`). GSim then runs it exactly as `python -m eventgen run` would: its traffic appears
in the console, its panel and its manual use cases (as buttons, with each run's step timeline) appear
above the link overview, and Compose still sends any message by hand. GSim behaviours are off on it,
because its use cases are its behaviour. After editing its XML, Edit → **Save and reload**; a folder
that no longer loads is refused with every fault listed, and the running unit is left alone.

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

## Editor support

Point your editor at the schema for autocomplete and inline errors while typing:

```xml
<UseCase name="..."
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:noNamespaceSchemaLocation="../../../eventgen/usecase/eventgen.xsd">
```

The schema cannot check field names — those come from your ICD — so keep running `validate`, which can.

## Design notes

`CLAUDE.md` in this directory explains the architecture and, more usefully, *why* each part is the way
it is: how a message is routed to the right use case, why the engine owns its own scheduler instead of
using the framework's, and what it does about the things the framework does not report.
