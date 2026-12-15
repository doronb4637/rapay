"""
`Panels/*.xml`: every control names a declared variable and fits its type, panels are
named tabs in `order=` with rows of groups, a `<UseCase>` names a manual use case,
limits reach the controls, and a unit without the folder still gets a usable panel.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from eventgen.core_gateway.schema import FormField
from eventgen.engine.state import GlobalRegistry
from eventgen.errors import ConfigErrors
from eventgen.panel import USE_CASES_TAB, default_panels, load_panels


@pytest.fixture()
def registry() -> GlobalRegistry:
    state = GlobalRegistry(
        {"mode": "STANDBY", "azimuth": 0.0, "fault": False, "label": "radar",
         "flags": {"ON": 2}},
        {"mode": "enum", "azimuth": "float", "fault": "bool", "label": "string",
         "flags": "dict"},
        {"mode": "E_Mode"})
    state.choices["mode"] = ("STANDBY", "OPERATION", "SCAN")
    return state


def panel_file(folder: Path, file: str, body: str, attributes: str = 'name="Main"') -> Path:
    folder.mkdir(exist_ok=True)
    path = folder / file
    path.write_text(f"<Panel {attributes}>{body}</Panel>", encoding="utf-8")
    return folder


def test_controls_are_read_in_order_with_their_variable_details(tmp_path, registry):
    folder = panel_file(tmp_path / "Panels", "Main.xml", """
        <Group title="Mode">
            <Dropdown var="mode"/>
            <Toggle   var="fault" label="Fault"/>
        </Group>
        <Group title="Antenna">
            <Slider  var="azimuth" min="0" max="360" step="0.5" units="deg"/>
            <Readout var="flags"/>
        </Group>""")

    (panel,) = load_panels(folder, registry)
    assert panel.name == "Main"
    assert [[group.title for group in row] for row in panel.rows] == [["Mode"], ["Antenna"]]
    dropdown, toggle = panel.rows[0][0].controls
    slider, readout = panel.rows[1][0].controls
    assert (dropdown.kind, dropdown.choices, dropdown.label) == \
        ("Dropdown", ("STANDBY", "OPERATION", "SCAN"), "mode")
    assert (toggle.kind, toggle.label) == ("Toggle", "Fault")
    assert (slider.minimum, slider.maximum, slider.step, slider.units) == (0, 360, 0.5, "deg")
    assert (readout.kind, readout.type) == ("Readout", "dict")


def test_panels_are_tabs_in_order_then_by_file_name(tmp_path, registry):
    folder = tmp_path / "Panels"
    panel_file(folder, "a.xml", "", 'name="Unordered"')
    panel_file(folder, "b.xml", "", 'name="Detections" order="2"')
    panel_file(folder, "c.xml", "", 'name="Statuses" order="1"')

    assert [panel.name for panel in load_panels(folder, registry)] == \
        ["Statuses", "Detections", "Unordered"]


def test_every_fault_in_every_panel_is_reported_at_once(tmp_path, registry):
    folder = tmp_path / "Panels"
    panel_file(folder, "one.xml", """
        <Group title="G">
            <Slider var="mode" min="0" max="1"/>
            <Toggle var="azimth"/>
            <Slider var="azimuth" min="10" max="5"/>
            <Knob   var="azimuth"/>
            <Dropdown/>
            <UseCase name="Nope"/>
        </Group>
        <Slider var="azimuth" min="0" max="1"/>
        <Row><Toggle var="fault"/></Row>""")
    panel_file(folder, "two.xml", "", 'name="Two" order="x"')
    (folder / "three.xml").write_text("<Pannel name='P'/>", encoding="utf-8")
    panel_file(folder, "four.xml", "", "")
    panel_file(folder, "five.xml", "", 'name="Twice"')
    panel_file(folder, "six.xml", "", 'name="Twice"')
    panel_file(folder, "seven.xml", "", f'name="{USE_CASES_TAB.lower()}"')

    with pytest.raises(ConfigErrors) as caught:
        load_panels(folder, registry)

    messages = [str(error) for error in caught.value.errors]
    assert len(messages) == 13
    assert "Panels/four.xml" in messages[0] and "needs a name=" in messages[0]
    assert "<Slider> cannot show a variable of type enum -- use Dropdown or Readout" \
        in messages[1]
    assert "var='azimth': not in GlobalRegistry.xml -- declared: azimuth, fault" in messages[2]
    assert "needs numeric min= and max=, with min below max" in messages[3]
    assert "<Knob>: not a control" in messages[4]
    assert "has no var=" in messages[5]
    assert "name='Nope': not a manual use case of this unit -- have: (none)" in messages[6]
    assert "<Slider> is not allowed in <Panel>" in messages[7]
    assert "a <Row> holds one or more <Group>s" in messages[8]
    assert "Panels/seven.xml" in messages[9] and "the tab GSim adds itself" in messages[9]
    assert "root element must be <Panel>" in messages[10]
    assert "order='x' is not a number" in messages[11]
    assert 'two panels are named "Twice"' in messages[12]


def test_a_struct_control_carries_its_struct_fields(tmp_path, registry):
    registry.types["point"] = "struct"
    fields = (FormField("North", "int"), FormField("East", "int"))
    registry.structs["point"] = type("Layout", (), {"fields": fields})()
    folder = panel_file(tmp_path / "Panels", "Main.xml",
                        '<Group title="G"><Struct var="point"/><Struct var="mode"/></Group>')

    with pytest.raises(ConfigErrors) as caught:
        load_panels(folder, registry)
    assert "<Struct> cannot show a variable of type enum" in str(caught.value.errors[0])

    folder = panel_file(folder, "Main.xml", '<Group title="G"><Struct var="point"/></Group>')
    (control,) = load_panels(folder, registry)[0].rows[0][0].controls
    assert (control.kind, control.type, control.fields) == ("Struct", "struct", fields)


def test_the_groups_of_a_row_sit_side_by_side(tmp_path, registry):
    folder = panel_file(tmp_path / "Panels", "Main.xml", """
        <Row>
            <Group title="Left"><Toggle var="fault"/></Group>
            <Group title="Right"><Text var="label"/></Group>
        </Row>
        <Group title="Below"><Number var="azimuth"/></Group>""")

    (panel,) = load_panels(folder, registry)
    assert [[group.title for group in row] for row in panel.rows] == \
        [["Left", "Right"], ["Below"]]


def test_a_use_case_control_names_a_manual_use_case(tmp_path, registry):
    folder = panel_file(tmp_path / "Panels", "Main.xml", """
        <Group title="G">
            <UseCase name="send detection" label="Send"/>
            <UseCase name="Ask Flag"/>
        </Group>""")

    send, ask = load_panels(folder, registry, ("Send Detection", "Ask Flag"))[0].rows[0][0].controls
    assert (send.kind, send.use_case, send.label, send.var) == \
        ("UseCase", "Send Detection", "Send", "")
    assert (ask.use_case, ask.label) == ("Ask Flag", "Ask Flag")


def test_limits_reach_number_controls_and_struct_fields(tmp_path, registry):
    registry.limits["azimuth"] = (0.0, 360.0)
    registry.limits["point.North"] = (0.0, 10000.0)
    registry.types["point"] = "struct"
    inner = (FormField("North", "int"), FormField("East", "int"))
    registry.structs["point"] = type("Layout", (), {"fields": (FormField("at", "struct", fields=inner),)})()
    folder = panel_file(tmp_path / "Panels", "Main.xml", """
        <Group title="G">
            <Number var="azimuth"/>
            <Slider var="azimuth"/>
            <Slider var="azimuth" max="90"/>
            <Struct var="point"/>
        </Group>""")
    registry.limits["point.at.North"] = registry.limits.pop("point.North")

    number, slider, narrowed, struct = load_panels(folder, registry)[0].rows[0][0].controls
    assert (number.minimum, number.maximum) == (0, 360)
    assert (slider.minimum, slider.maximum) == (0, 360)
    assert (narrowed.minimum, narrowed.maximum) == (0, 90)
    north, east = struct.fields[0].fields
    assert (north.minimum, north.maximum, east.minimum) == (0, 10000, None)


def test_the_default_panel_has_one_control_per_variable_by_type(registry):
    (panel,) = default_panels(registry)

    assert panel.name == "State"
    assert [(control.var, control.kind) for control in panel.rows[0][0].controls] == [
        ("mode", "Dropdown"), ("azimuth", "Number"), ("fault", "Toggle"),
        ("label", "Text"), ("flags", "Readout")]
    assert panel.rows[0][0].controls[0].choices == ("STANDBY", "OPERATION", "SCAN")


def test_a_unit_with_no_state_has_an_empty_default_panel():
    assert default_panels(GlobalRegistry())[0].rows == ()
