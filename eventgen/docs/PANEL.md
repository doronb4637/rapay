# The unit's panels: `Panels/*.xml`

GSim draws panels for each simulated unit, so a person can drive its state while it runs — move
the azimuth, switch the mode to SCAN, raise a fault. Changing a value changes what the unit sends
next: a periodic status message re-reads its variables on every tick, so no use case has to change.

The panels show the variables of the unit's `GlobalRegistry.xml` (see
[USE_CASES.md](USE_CASES.md#globalregistryxml--the-units-state)). They sit next to it, in
`config/<Unit>/Panels/`, one file per panel; for the full folder layout see [README.md](README.md).
GSim shows each panel as a tab, titled by its `name=` and placed by its `order=` (panels without one
come last, by file name). After them GSim always adds a **Use Cases** tab with a button for every
manual use case, so no panel may be named "Use Cases".

Without a `Panels/` folder, GSim draws one control per `GlobalRegistry.xml` variable, chosen by type.
Write panel files to group, label and shape the controls:

```xml
<!-- Panels/Statuses.xml -->
<Panel name="Statuses" order="1">
    <Row>
        <Group title="Mode">
            <Dropdown var="mode"/>
            <Toggle   var="fault" label="Fault"/>
        </Group>
        <Group title="Antenna">
            <Slider  var="azimuth" step="0.5" units="deg"/>
            <Readout var="lastCommand"/>
        </Group>
    </Row>
</Panel>

<!-- Panels/Detections.xml -->
<Panel name="Detections" order="2">
    <Group title="Detection">
        <Struct  var="detection"/>
        <UseCase name="Send Detection" label="Send"/>
    </Group>
</Panel>
```

A `<Group>` takes the panel's full width. Put groups in a `<Row>` to set them side by side, in equal
columns; rows and lone groups stack top to bottom in file order.

| control | shows a variable of type | attributes |
| --- | --- | --- |
| `<Dropdown>` | `enum` — its ICD members | `var`, `label` |
| `<Toggle>` | `bool` | `var`, `label` |
| `<Slider>` | `int`, `float` | `var`, `label`, `min`, `max` (default: the variable's), `step`, `units` |
| `<Number>` | `int`, `float` — shows the variable's `min=`/`max=` | `var`, `label`, `units` |
| `<Text>` | `string` | `var`, `label` |
| `<Struct>` | `struct` — one control per field of its ICD struct or message, nested | `var`, `label` |
| `<Readout>` | anything, read-only | `var`, `label`, `units` |
| `<UseCase>` | no variable: a button that starts a manual use case | `name`, `label` |

`<Struct>` needs no field list: the fields come from the ICD class the variable names
(`<Variable name="detection" type="struct" struct="Detection"/>`). Numbers become number boxes,
enums dropdowns, and a nested struct or bitfield an indented sub-box; arrays are shown, not edited.
A use case sends the whole thing with `<Send message="Detection"><Payload value="global.detection"/></Send>`.

Limits belong to the variable, not the control, so they hold for a `<Number>`, a `<Slider>` and each
field of a `<Struct>` alike, and the server refuses a write outside them whichever control sent it:
`min=`/`max=` on a number variable, `<Limit field="source.North" min="0" max="10000"/>` inside a
struct variable (see [USE_CASES.md](USE_CASES.md#globalregistryxml--the-units-state)).

The default panel uses `Dropdown`, `Toggle`, `Number`, `Text`, `Struct`, and `Readout` for dicts and lists.
`validate` checks that every `var` is declared in `GlobalRegistry.xml` and that its control fits
its type, and that every `<UseCase name=...>` is a manual use case of the unit. The panel is only for people: the same use cases run headless in CI without it.

## Running a unit in GSim

In GSim, the folder button in the Connections panel adds a unit folder (the one holding
`connection.json`). GSim then runs it exactly as `python -m eventgen run` would: its traffic appears
in the console, its panels (as tabs, then the Use Cases tab) appear
above the link overview, and Compose still sends any message by hand. GSim behaviours are off on it,
because its use cases are its behaviour. After editing its XML, Edit → **Save and reload**; a folder
that no longer loads is refused with every fault listed, and the running unit is left alone.
