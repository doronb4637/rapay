"""
The unit directory layout: one `GlobalRegistry.xml` per UNIT, shared by every peer.

A physical unit has one mode however many peers it talks to, so a value one peer's
use case writes must be what another peer's use case reads.
"""
from __future__ import annotations

import json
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


def write_unit(root: Path, registry_dir: str | None = "") -> Path:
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
        (unit / registry_dir / "GlobalRegistry.xml").write_text(REGISTRY.strip(),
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
