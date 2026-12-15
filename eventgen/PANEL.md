# The unit's panels: `Panels/*.xml`

GSim draws panels for each simulated unit, so a person can drive its state while it runs — move
the azimuth, switch the mode to SCAN, raise a fault. Changing a value changes what the unit sends
next: a periodic status message re-reads its variables on every tick, so no use case has to change.

The panels show the variables of the unit's `GlobalRegistry.xml` (see
[USE_CASES.md](USE_CASES.md#globalregistryxml--the-units-state)). They sit next to it, in
`config/<Unit>/Panels/`, one file per panel; for the full folder layout see [README.md](README.md).
GSim shows each panel as a tab, titled by its `name=` and placed by its `order=` (panels without one
come last, by file name).

Without a `Panels/` folder, GSim draws one control per `GlobalRegistry.xml` variable, chosen by type.
Write panel files to group, label and shape the controls:

```xml
<!-- Panels/Statuses.xml -->
<Panel name="Statuses" order="1">
    <Group title="Mode">
        <Dropdown var="mode"/>
        <Toggle   var="fault" label="Fault"/>
    </Group>
    <Group title="Antenna">
        <Slider  var="azimuth" min="0" max="360" step="0.5" units="deg"/>
        <Readout var="lastCommand"/>
    </Group>
</Panel>

<!-- Panels/Detections.xml -->
<Panel name="Detections" order="2">
    <Group title="Detection">
        <Struct var="detection"/>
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
| `<Struct>` | `struct` — one control per field of its ICD struct or message, nested | `var`, `label` |
| `<Readout>` | anything, read-only | `var`, `label`, `units` |

`<Struct>` needs no field list: the fields come from the ICD class the variable names
(`<Variable name="detection" type="struct" struct="Detection"/>`). Numbers become number boxes,
enums dropdowns, and a nested struct or bitfield an indented sub-box; arrays are shown, not edited.
A use case sends the whole thing with `<Send message="Detection"><Payload value="global.detection"/></Send>`.

The default panel uses `Dropdown`, `Toggle`, `Number`, `Text`, `Struct`, and `Readout` for dicts and lists.
`validate` checks that every `var` is declared in `GlobalRegistry.xml` and that its control fits
its type. The panel is only for people: the same use cases run headless in CI without it.

## Running a unit in GSim

In GSim, the folder button in the Connections panel adds a unit folder (the one holding
`connection.json`). GSim then runs it exactly as `python -m eventgen run` would: its traffic appears
in the console, its panels (as tabs) and its manual use cases (as buttons) appear
above the link overview, and Compose still sends any message by hand. GSim behaviours are off on it,
because its use cases are its behaviour. After editing its XML, Edit → **Save and reload**; a folder
that no longer loads is refused with every fault listed, and the running unit is left alone.
