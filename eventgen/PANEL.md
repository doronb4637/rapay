# The unit's panel: `Panel.xml`

GSim draws a panel for each simulated unit, so a person can drive its state while it runs — move
the azimuth, switch the mode to SCAN, raise a fault. Changing a value changes what the unit sends
next: a periodic status message re-reads its variables on every tick, so no use case has to change.

The panel shows the variables of the unit's `GlobalRegistry.xml` (see
[USE_CASES.md](USE_CASES.md#globalregistryxml--the-units-state)). `Panel.xml` sits next to it, in
`config/<Unit>/`; for the full folder layout see [README.md](README.md).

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

## Running a unit in GSim

In GSim, the folder button in the Connections panel adds a unit folder (the one holding
`connection.json`). GSim then runs it exactly as `python -m eventgen run` would: its traffic appears
in the console, its panel and its manual use cases (as buttons, with each run's step timeline) appear
above the link overview, and Compose still sends any message by hand. GSim behaviours are off on it,
because its use cases are its behaviour. After editing its XML, Edit → **Save and reload**; a folder
that no longer loads is refused with every fault listed, and the running unit is left alone.
