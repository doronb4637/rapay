"""
The unit directory layout: one `GlobalRegistry.xml` per UNIT, shared by every peer.

A physical unit has one mode however many peers it talks to, so a value one peer's
use case writes must be what another peer's use case reads.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from eventgen.errors import ConfigErrors
from eventgen.session import build_runtime, load_unit

from core.connections import ConnectionManager

from .conftest import TIFUL_STRUCTURES, TIFUL_UNIT

REGISTRY = """
<GlobalRegistry>
    <Variable name="mode" type="int" value="0"/>
</GlobalRegistry>
"""

WRITER = """
<UseCase name="Writer">
    <Trigger manual="true"/>
    <Sequence><Set target="global.mode" value="5"/></Sequence>
</UseCase>
"""

READER = """
<UseCase name="Reader">
    <Trigger manual="true"/>
    <Sequence>
        <If expression="global.mode == 5">
            <Else><Terminate status="FAILED"/></Else>
        </If>
    </Sequence>
</UseCase>
"""


def write_unit(root: Path, registry_dir: str | None = "", registry: str = REGISTRY) -> Path:
    """Tiful with two peers: DTU (0x02) and DTU2 (0x03, paired to speak as 0x02)."""
    unit = root / "Tiful"
    (unit / "DTU").mkdir(parents=True)
    (unit / "DTU2").mkdir()
    (unit / "connection.json").write_text(json.dumps({
        "protocol": "tcp", "side": "server", "ip": "127.0.0.1", "local_ip": "127.0.0.1",
        "unitCode": TIFUL_UNIT,
        "connections": {
            "DTU": {"port": 15311, "unitCode": 0x02, "Structures": [TIFUL_STRUCTURES]},
            "DTU2": {"port": 15312, "unitCode": 0x03, "Structures": [TIFUL_STRUCTURES]},
        },
    }), encoding="utf-8")
    (unit / "DTU" / "Writer.xml").write_text(WRITER.strip(), encoding="utf-8")
    (unit / "DTU2" / "Reader.xml").write_text(READER.strip(), encoding="utf-8")
    if registry_dir is not None:
        (unit / registry_dir / "GlobalRegistry.xml").write_text(registry.strip(),
                                                                encoding="utf-8")
    return root


def test_both_peers_bind_against_the_unit_registry(tmp_path):
    unit = load_unit(write_unit(tmp_path), "Tiful")

    assert sorted(use_case.peer for use_case in unit.use_cases) == ["DTU", "DTU2"]
    assert unit.globals.get("mode") == 0


def test_a_value_one_peer_writes_is_what_another_peer_reads(tmp_path):
    unit = load_unit(write_unit(tmp_path), "Tiful")
    manager = ConnectionManager()
    try:
        runtime = build_runtime(unit, manager)     # no socket opened: never started

        writer, reader = runtime.run_manual("Writer"), runtime.run_manual("Reader")

        assert writer is not None and writer.status == "PASSED"
        assert reader is not None and reader.status == "PASSED"
        assert runtime.globals.get("mode") == 5
    finally:
        manager.shutdown_all()


def test_a_registry_left_in_a_peer_directory_is_refused(tmp_path):
    """The old layout. Skipping it silently would make every `global.` it declared
    vanish, which surfaces as unrelated "not in GlobalRegistry.xml" errors."""
    with pytest.raises(ConfigErrors) as caught:
        load_unit(write_unit(tmp_path, registry_dir="DTU"), "Tiful")

    assert any("belongs in the unit directory Tiful/" in str(error)
               for error in caught.value.errors)


""" Enum variables take their values from the ICD """
FLAG_REGISTRY = """
<GlobalRegistry>
    <Variable name="mode" type="int" value="0"/>
    <Variable name="flag" type="enum" enum="E_Flag" value="ON"/>
</GlobalRegistry>
"""


def test_an_enum_variable_gets_its_icd_members_as_choices(tmp_path):
    unit = load_unit(write_unit(tmp_path, registry=FLAG_REGISTRY), "Tiful")

    assert unit.globals.choices == {"flag": ("OFF", "INITIALIZING", "ON")}
    assert unit.panel is not None and unit.panel.source == "default"
    assert [(c.var, c.kind, c.choices) for c in unit.panel.groups[0].controls] == [
        ("mode", "Number", ()), ("flag", "Dropdown", ("OFF", "INITIALIZING", "ON"))]


def test_enum_faults_in_the_registry_are_all_reported(tmp_path):
    registry = """
<GlobalRegistry>
    <Variable name="mode"    type="int"  enum="E_Flag" value="0"/>
    <Variable name="noName"  type="enum" value="ON"/>
    <Variable name="unknown" type="enum" enum="E_Nope" value="ON"/>
    <Variable name="typo"    type="enum" enum="E_Flag" value="ONN"/>
</GlobalRegistry>
"""
    with pytest.raises(ConfigErrors) as caught:
        load_unit(write_unit(tmp_path, registry=registry), "Tiful")

    messages = "\n".join(str(error) for error in caught.value.errors)
    assert 'global.mode: enum= only applies to type="enum", not int' in messages
    assert "global.noName: an enum variable must name its ICD enum" in messages
    assert "global.unknown: no enum named 'E_Nope' in this unit's structures" in messages
    assert "global.typo: 'ONN' is not a member of E_Flag -- has OFF, INITIALIZING, ON" \
        in messages
    assert "Tiful/GlobalRegistry.xml" in messages


def test_a_set_of_an_enum_global_to_a_non_member_is_refused(tmp_path):
    root = write_unit(tmp_path, registry=FLAG_REGISTRY)
    (root / "Tiful" / "DTU" / "Writer.xml").write_text("""
<UseCase name="Writer">
    <Trigger manual="true"/>
    <Sequence><Set target="global.flag" value="ONN"/></Sequence>
</UseCase>""".strip(), encoding="utf-8")

    with pytest.raises(ConfigErrors, match="'ONN' is not a member of its enum"):
        load_unit(root, "Tiful")


""" Panel.xml """
def test_a_panel_file_is_loaded_and_its_faults_fail_validation(tmp_path):
    root = write_unit(tmp_path, registry=FLAG_REGISTRY)
    (root / "Tiful" / "Panel.xml").write_text(
        '<Panel><Group title="S"><Dropdown var="flag"/></Group></Panel>', encoding="utf-8")

    unit = load_unit(root, "Tiful")
    assert unit.panel is not None and unit.panel.source == "Panel.xml"

    (root / "Tiful" / "Panel.xml").write_text(
        '<Panel><Group title="S"><Toggle var="flag"/></Group></Panel>', encoding="utf-8")
    with pytest.raises(ConfigErrors, match="<Toggle> cannot show a variable of type enum"):
        load_unit(root, "Tiful")



HEARTBEAT = """
<UseCase name="Heartbeat">
    <Trigger manual="true"/>
    <Sequence>
        <Send message="GeneralFlag" periodic="20">
            <Payload><Flag value="ON"/><value value="global.mode"/></Payload>
        </Send>
    </Sequence>
</UseCase>
"""


@pytest.mark.slow
def test_a_periodic_send_goes_to_its_own_peer_when_the_unit_has_several(tmp_path, monkeypatch):
    """An outbound route carries the unit's OWN code, so it cannot say which peer
    it is for; the peer has to come from the use case's directory."""
    root = write_unit(tmp_path)
    (root / "Tiful" / "DTU2" / "Heartbeat.xml").write_text(HEARTBEAT.strip(),
                                                           encoding="utf-8")
    runtime = build_runtime(load_unit(root, "Tiful"), ConnectionManager())
    sent_to = []
    monkeypatch.setattr(runtime.link.unit, "send_message",
                        lambda message, unit_name: sent_to.append(unit_name))

    runtime.run_manual("Heartbeat")
    time.sleep(0.15)
    [schedule] = runtime.scheduler.active()
    runtime.scheduler.stop_all()

    assert schedule.errors == 0, schedule.last_error
    assert sent_to and set(sent_to) == {"DTU2"}
