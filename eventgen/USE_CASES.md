# Writing use cases

A use case is one XML file in a peer's directory (`config/<Unit>/<Peer>/`). It says what starts it
and what the unit then sends, expects and asserts. For the folder layout and the commands, see
[README.md](README.md); for the panel a person uses to drive the unit's state, see
[PANEL.md](PANEL.md).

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

## `<Trigger>` — what starts it

| | |
| --- | --- |
| `<Trigger message="ChangeStatus"/>` | the peer sent that message |
| `<Trigger onConnect="true"/>` | the link came up (fires again on reconnect) |
| `<Trigger manual="true"/>` | only when asked, and in `--standalone` order |

A message trigger also takes `concurrency="single|restart|parallel"` and, for `parallel`, `limit="N"`.
`single` (the default) drops a new trigger while one run is still going.

Two use cases cannot trigger on the same message — that is a load error naming both files.

## Actions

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

## Fields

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

## Values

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

## Expressions

`<If expression="...">` takes comparisons (`==` `!=` `<` `<=` `>` `>=`) joined with `and`, `or`, `not`
and parentheses:

```xml
<If expression="local.returned >= 1 and global.unitStatus == 1">
```

Enums only support `==` and `!=`; ordering one compares a name to a number and is refused at load.

## Variables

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

### `GlobalRegistry.xml` — the unit's state

The same syntax fills `GlobalRegistry.xml`, with `<GlobalRegistry>` as the root element, with
one addition: **an `enum` variable there must name its ICD enum**, so its values come from the ICD
and cannot drift from it:

```xml
<Variable name="mode" type="enum" enum="E_Mode" value="STANDBY"/>
```

`validate` then checks the starting value, and every `<Set target="global.mode" value="..."/>`,
against that enum's members, and GSim offers exactly those members in the mode dropdown.

A `struct` variable holds a whole ICD struct or message, named by `struct=`. It starts with every
field at its ICD default, and a panel's `<Struct>` control edits it field by field:

```xml
<Variable name="detection" type="struct" struct="Detection"/>
```

`<Payload value="global.detection"/>` sends it as the whole message; field elements inside the
`<Payload>` still override single fields. Its fields read as `global.detection.source.North`.

A panel can be held to a narrower range than the field's type allows. `min=`/`max=` go on an
`int` or `float` variable; a struct variable takes one `<Limit>` per number field, by its dotted
path:

```xml
<Variable name="azimuth"   type="float" value="0" min="0" max="360"/>
<Variable name="detection" type="struct" struct="Detection">
    <Limit field="distance"     min="0" max="10000"/>
    <Limit field="source.North" min="0" max="10000"/>
</Variable>
```

Either bound may be left out. GSim shows the range next to the box and refuses a value outside it;
`validate` checks that each `<Limit>` names a number field and that a starting value fits. A use
case's own `<Set>` is not limited.

## Editor support

Point your editor at the schema for autocomplete and inline errors while typing:

```xml
<UseCase name="..."
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:noNamespaceSchemaLocation="../../../eventgen/usecase/eventgen.xsd">
```

The schema cannot check field names — those come from your ICD — so keep running `validate`, which can.
