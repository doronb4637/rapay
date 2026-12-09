"""
`Panel.xml`: every control names a declared variable and fits its type, and a unit
without one still gets a usable panel.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from eventgen.engine.state import GlobalRegistry
from eventgen.errors import ConfigError, ConfigErrors
from eventgen.panel import default_panel, load_panel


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


def panel_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "Panel.xml"
    path.write_text(f"<Panel>{body}</Panel>", encoding="utf-8")
    return path


def test_controls_are_read_in_order_with_their_variable_details(tmp_path, registry):
    panel = load_panel(panel_file(tmp_path, """
        <Group title="Mode">
            <Dropdown var="mode"/>
            <Toggle   var="fault" label="Fault"/>
        </Group>
        <Group title="Antenna">
            <Slider  var="azimuth" min="0" max="360" step="0.5" units="deg"/>
            <Readout var="flags"/>
        </Group>"""), registry)

    assert panel.source == "Panel.xml"
    assert [group.title for group in panel.groups] == ["Mode", "Antenna"]
    dropdown, toggle = panel.groups[0].controls
    slider, readout = panel.groups[1].controls
    assert (dropdown.kind, dropdown.choices, dropdown.label) == \
        ("Dropdown", ("STANDBY", "OPERATION", "SCAN"), "mode")
    assert (toggle.kind, toggle.label) == ("Toggle", "Fault")
    assert (slider.minimum, slider.maximum, slider.step, slider.units) == (0, 360, 0.5, "deg")
    assert (readout.kind, readout.type) == ("Readout", "dict")


def test_every_fault_in_the_file_is_reported_at_once(tmp_path, registry):
    with pytest.raises(ConfigErrors) as caught:
        load_panel(panel_file(tmp_path, """
            <Group title="G">
                <Slider var="mode" min="0" max="1"/>
                <Toggle var="azimth"/>
                <Slider var="azimuth" min="10" max="5"/>
                <Knob   var="azimuth"/>
                <Dropdown/>
            </Group>
            <Slider var="azimuth" min="0" max="1"/>"""), registry)

    messages = [str(error) for error in caught.value.errors]
    assert len(messages) == 6
    assert "<Slider> cannot show a variable of type enum -- use Dropdown or Readout" \
        in messages[0]
    assert "var='azimth': not in GlobalRegistry.xml -- declared: azimuth, fault" in messages[1]
    assert "needs numeric min= and max=, with min below max" in messages[2]
    assert "<Knob>: not a control" in messages[3]
    assert "has no var=" in messages[4]
    assert "<Slider> is not allowed in <Panel>" in messages[5]


def test_a_wrong_root_element_is_refused(tmp_path, registry):
    path = tmp_path / "Panel.xml"
    path.write_text("<Pannel/>", encoding="utf-8")

    with pytest.raises(ConfigError, match="root element must be <Panel>"):
        load_panel(path, registry)


def test_the_default_panel_has_one_control_per_variable_by_type(registry):
    panel = default_panel(registry)

    assert panel.source == "default"
    assert [(control.var, control.kind) for control in panel.groups[0].controls] == [
        ("mode", "Dropdown"), ("azimuth", "Number"), ("fault", "Toggle"),
        ("label", "Text"), ("flags", "Readout")]
    assert panel.groups[0].controls[0].choices == ("STANDBY", "OPERATION", "SCAN")


def test_a_unit_with_no_state_has_an_empty_default_panel():
    assert default_panel(GlobalRegistry()).groups == ()
