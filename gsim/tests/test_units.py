"""
Unit-folder connections: GSim hosting Event Gen (`gsim/core_gateway/units.py`).

Runs the example Tiful <-> DTU pair from `eventgen/examples/config`, copied so each
test gets its own free port, through the same API routes the UI calls. The copy gets
its own manual DTU use case, so the tests do not depend on which ones the example has.
"""
from __future__ import annotations

import json
import shutil
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gsim.api.app import create_app
from gsim.core_gateway import runtime as runtime_module
from gsim.core_gateway.runtime import GSimRuntime

EXAMPLES = Path(__file__).resolve().parents[2] / "eventgen" / "examples" / "config"

#: Answered by the example Tiful's `FlagQuery.xml`.
ASK_FLAG = """
<UseCase name="Ask Flag">
    <Trigger manual="true"/>
    <Sequence>
        <Send message="GetGeneralFlag"><Payload><Flag value="C"/></Payload></Send>
        <Receive message="GeneralFlag" timeout="3000"><Flag match="C"/></Receive>
        <Terminate status="PASSED"/>
    </Sequence>
</UseCase>
"""


def wait_for(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture()
def units(tmp_path) -> Path:
    """Both example units, on a port nothing else is using."""
    port = free_port()
    for unit, peer in (("Tiful", "DTU"), ("DTU", "Tiful")):
        shutil.copytree(EXAMPLES / unit, tmp_path / unit)
        path = tmp_path / unit / "connection.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["connections"][peer]["port"] = port
        path.write_text(json.dumps(config), encoding="utf-8")
    (tmp_path / "DTU" / "Tiful" / "AskFlag.xml").write_text(ASK_FLAG.strip(), encoding="utf-8")
    return tmp_path


@pytest.fixture()
def gsim(monkeypatch):
    """The API over a fresh runtime, and every event it publishes."""
    runtime = GSimRuntime()
    monkeypatch.setattr(runtime_module, "_runtime", runtime)
    events: list[dict] = []

    class Inline:       # a subscriber "loop" that delivers on the publishing thread
        def call_soon_threadsafe(self, deliver, queue, event):
            deliver(queue, event)

    class Collect:
        def put_nowait(self, event):
            events.append(event)

    runtime.events.subscribe(Inline(), Collect())
    try:
        yield TestClient(create_app()), runtime, events
    finally:
        runtime.shutdown()


def add_pair(client, units: Path) -> None:
    for name in ("Tiful", "DTU"):
        response = client.post("/api/connections/unit",
                               json={"name": name, "unit_dir": str(units / name)})
        assert response.status_code == 201, response.text


@pytest.mark.slow
def test_a_manual_use_case_runs_against_the_other_unit_and_reports(gsim, units):
    client, runtime, events = gsim
    add_pair(client, units)
    assert wait_for(lambda: "Tiful" in runtime.get("DTU").unit.active_units)

    view = client.get("/api/units/DTU").json()
    assert view["manual"] == ["Ask Flag", "Send Detection"]
    assert client.post("/api/units/DTU/runs/Ask Flag").status_code == 202

    def ask_flag_reports():     # DTU's onConnect use case reports runs too
        return [e["report"] for e in events if e["type"] == "unit.run"
                and e["connection_name"] == "DTU" and e["report"]["use_case"] == "Ask Flag"]

    assert wait_for(ask_flag_reports)
    report = ask_flag_reports()[0]
    assert report["status"] == "PASSED", report


@pytest.mark.slow
def test_event_gen_traffic_lands_in_the_console_with_both_names(gsim, units):
    client, runtime, _events = gsim
    add_pair(client, units)
    assert wait_for(lambda: "Tiful" in runtime.get("DTU").unit.active_units)

    # Tiful's FlagQuery.xml answers with a GeneralFlag.
    assert client.post("/api/units/DTU/runs/Ask Flag").status_code == 202
    assert wait_for(lambda: any(e["message_name"] == "GeneralFlag"
                                for e in runtime.all_logs("received")))
    sent = next(e for e in runtime.all_logs("sent") if e["message_name"] == "GeneralFlag")
    received = next(e for e in runtime.all_logs("received") if e["message_name"] == "GeneralFlag")
    assert (sent["connection_name"], sent["unit_name"], sent["peer_name"]) == ("Tiful", "Tiful", "DTU")
    assert (received["connection_name"], received["unit_name"]) == ("DTU", "Tiful")
    assert sent["unit_code"] == received["unit_code"] == 0x01
    assert received["namespace"] and received["namespace"].endswith("tiful_to_dtu")


def test_a_panel_write_is_typed_and_broadcast(gsim, units):
    client, _runtime, events = gsim
    add_pair(client, units)

    assert client.put("/api/units/Tiful/state/unitStatus", json={"value": 3}).status_code == 204
    assert {"type": "unit.state", "connection_name": "Tiful", "name": "unitStatus",
            "value": 3} in events
    assert client.get("/api/units/Tiful").json()["state"]["unitStatus"] == 3

    wrong_type = client.put("/api/units/Tiful/state/unitStatus", json={"value": "high"})
    assert wrong_type.status_code == 400
    assert "declared int" in wrong_type.json()["detail"]
    assert client.put("/api/units/Tiful/state/nope", json={"value": 1}).status_code == 404


def test_the_panels_come_from_the_panels_folder(gsim, units):
    client, _runtime, _events = gsim
    add_pair(client, units)

    (panel,) = client.get("/api/units/Tiful").json()["panels"]
    assert panel["name"] == "Status"
    slider = panel["rows"][0][0]["controls"][0]
    assert (slider["kind"], slider["var"], slider["maximum"]) == ("Slider", "unitStatus", 3)

    panels = client.get("/api/units/DTU").json()["panels"]
    assert [panel["name"] for panel in panels] == ["Statuses", "Detections"]
    assert [[group["title"] for group in row] for row in panels[0]["rows"]] == \
        [["DTU Status", "Tiful"]]
    detection, send = panels[1]["rows"][0][0]["controls"]
    assert detection["kind"] == "Struct"
    assert [field["name"] for field in detection["fields"]] == \
        ["source", "type", "onTarget", "distance", "seniority"]
    assert [field["name"] for field in detection["fields"][0]["fields"]] == \
        ["North", "East", "Altitude"]
    assert (detection["fields"][3]["minimum"], detection["fields"][3]["maximum"]) == (0, 10000)
    assert (send["kind"], send["use_case"], send["label"]) == ("UseCase", "Send Detection", "Send")


def test_a_struct_write_is_checked_and_stored_whole(gsim, units):
    client, _runtime, _events = gsim
    add_pair(client, units)

    written = {"source": {"North": 10}, "type": "CAR"}
    assert client.put("/api/units/DTU/state/detection", json={"value": written}).status_code == 204
    state = client.get("/api/units/DTU").json()["state"]["detection"]
    assert state["source"] == {"North": 10, "East": 0, "Altitude": 0}
    assert (state["type"], state["onTarget"]) == ("CAR", "FALSE")

    bad = client.put("/api/units/DTU/state/detection", json={"value": {"type": "TRUCK"}})
    assert bad.status_code == 400 and "Detection" in bad.json()["detail"]

    too_far = client.put("/api/units/DTU/state/detection",
                         json={"value": {"source": {"North": 20000}}})
    assert too_far.status_code == 400
    assert too_far.json()["detail"] == "global.detection.source.North: 20000 is outside 0..10000"
    assert client.get("/api/units/DTU").json()["state"]["detection"]["source"]["North"] == 10


def test_a_unit_that_does_not_load_lists_its_faults(gsim, units):
    client, _runtime, _events = gsim
    (units / "Tiful" / "GlobalRegistry.xml").write_text(
        '<GlobalRegistry><Variable name="unitStatus" type="int" value="x"/></GlobalRegistry>',
        encoding="utf-8")

    response = client.post("/api/connections/unit",
                           json={"name": "Tiful", "unit_dir": str(units / "Tiful")})

    assert response.status_code == 400
    assert "does not load" in response.json()["detail"]


def test_a_reload_that_no_longer_loads_keeps_the_running_unit(gsim, units):
    client, runtime, _events = gsim
    add_pair(client, units)
    (units / "Tiful" / "Panels" / "Status.xml").write_text("<NotAPanel/>", encoding="utf-8")

    response = client.put("/api/connections/Tiful/unit",
                          json={"name": "Tiful", "unit_dir": str(units / "Tiful")})

    assert response.status_code == 400
    assert runtime.get("Tiful").host is not None


@pytest.mark.slow
def test_stop_then_start_reinstalls_event_gen_handlers(gsim, units):
    client, runtime, _events = gsim
    add_pair(client, units)
    assert wait_for(lambda: "Tiful" in runtime.get("DTU").unit.active_units)

    assert client.post("/api/connections/Tiful/stop").status_code == 200
    started = client.post("/api/connections/Tiful/start")
    assert started.status_code == 200, started.text
    assert wait_for(lambda: "Tiful" in runtime.get("DTU").unit.active_units, timeout=10)

    finished = threading.Event()
    runtime.get("DTU").host.runtime.on_run_finished = lambda report: finished.set()
    assert client.post("/api/units/DTU/runs/Ask Flag").status_code == 202
    assert finished.wait(timeout=5)


def test_gsim_behaviours_are_refused_on_a_unit_folder(gsim, units):
    client, _runtime, _events = gsim
    add_pair(client, units)

    response = client.put("/api/connections/DTU/behaviours",
                          json={"unit_name": "Tiful", "op_code": 0x12, "payload": {}})

    assert response.status_code == 409
    assert "use cases are its behaviour" in response.json()["detail"]


def test_save_and_load_round_trips_the_folder(gsim, units):
    client, _runtime, _events = gsim
    add_pair(client, units)
    saved = client.get("/api/connections/Tiful").json()
    assert saved["config"] == {"unit_dir": str(units / "Tiful")}
    client.delete("/api/connections/Tiful")

    loaded = client.post("/api/connections/import",
                         json={"name": "Tiful", "config": saved["config"], "autostart": False})

    assert loaded.status_code == 201, loaded.text
    assert loaded.json()["unit_dir"] == str(units / "Tiful")


@pytest.mark.slow
def test_a_manual_connection_still_receives_after_an_echo_timeout(gsim, units):
    """Core drops a peer's receive callbacks on an echo timeout and keeps only its
    on-connect callback, which is where GSim restores them."""
    client, runtime, _events = gsim
    # The reconnect is over in milliseconds, so wait on the restore itself, and send
    # straight after it: the next echo timeout is a second away.
    restored = threading.Event()
    install = runtime._install_peer_receive_handlers

    def spy(record, unit_name, restoring=False):
        count = install(record, unit_name, restoring)
        if restoring and count:
            restored.set()
        return count

    runtime._install_peer_receive_handlers = spy
    port = json.loads((units / "DTU" / "connection.json").read_text())["connections"]["Tiful"]["port"]
    # The DTU folder does not echo, so this Tiful drops it every second and it reconnects.
    config = {"protocol": "tcp", "side": "server", "ip": "0.0.0.0", "local_ip": "127.0.0.1",
              "unitCode": 1, "connections": {"DTU": {
                  "port": port, "unitCode": 2, "Structures": ["core/IRS/Structures/Tiful/tiful_to_dtu.py"],
                  "echo_opcode": 6, "EchoInterval": 0.2, "EchoTimeout": 1}}}
    assert client.post("/api/connections/import",
                       json={"name": "Tiful", "config": config}).status_code == 201
    dtu = json.loads((units / "DTU" / "connection.json").read_text())
    dtu["connections"]["Tiful"].pop("echo_opcode", None)
    dtu["connections"]["Tiful"].pop("EchoInterval", None)
    dtu["connections"]["Tiful"].pop("EchoTimeout", None)
    (units / "DTU" / "connection.json").write_text(json.dumps(dtu), encoding="utf-8")
    assert client.post("/api/connections/unit",
                       json={"name": "DTU", "unit_dir": str(units / "DTU")}).status_code == 201

    assert restored.wait(timeout=5)
    assert wait_for(lambda: "Tiful" in runtime.get("DTU").unit.active_units)

    runtime.send("DTU", "Tiful", 0x11, {})

    assert wait_for(lambda: any(e["connection_name"] == "Tiful" and e["message_name"] == "GetGeneralFlag"
                                for e in runtime.all_logs("received")))
