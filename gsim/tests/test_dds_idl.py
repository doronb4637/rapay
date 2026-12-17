"""
DDS connections made from pyIdl files (`dds_idl`) instead of an Interface,
through the same API routes the connection modal and Messages panel call.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from gsim.api.app import create_app
from gsim.core_gateway import runtime as runtime_module
from gsim.core_gateway.runtime import GSimRuntime

# Dotted, as core's own tests load them: one process may name a pyIdl folder one way only.
IDL = "core.DDS.pyIdl.Radar_PSM"
OTHER_IDL = "core.DDS.pyIdl.Navigation_PSM"
STATUS = "C_Radar_Status"
STATUS_LABEL = "Radar_Status"  # how GSim displays it: `routekey.topic_label`


def wait_for(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture()
def client(monkeypatch):
    runtime = GSimRuntime()
    monkeypatch.setattr(runtime_module, "_runtime", runtime)
    try:
        yield TestClient(create_app())
    finally:
        runtime.shutdown()


def create(client, name, use_topics, idl=(IDL,), autostart=False, **extra):
    return client.post("/api/connections", json={
        "name": name, "protocol": "dds", "dds_idl": list(idl),
        "use_topics": use_topics, "autostart": autostart, **extra,
    })


def test_topics_lists_every_c_class_of_every_file(client):
    body = client.get("/api/dds/topics", params={"idl": [IDL, OTHER_IDL]}).json()
    names = [topic["name"] for topic in body["topics"]]
    assert STATUS in names and "C_Navigation_Resource" in names
    assert all(name.startswith("C_") for name in names)
    assert body["system"] == "Radar_PSM+Navigation_PSM"
    files = {topic["name"]: topic["file"] for topic in body["topics"]}
    assert files[STATUS] == "Radar_PSM" and files["C_Navigation_Resource"] == "Navigation_PSM"


def test_topics_of_a_missing_file_is_404(client):
    response = client.get("/api/dds/topics", params={"idl": ["nowhere/Missing_PSM.py"]})
    assert response.status_code == 404


def test_an_idl_connection_has_one_any_peer_and_saves_use_topics(client):
    assert create(client, "Idl", {STATUS: "both"}).status_code == 201
    connection = client.get("/api/connections/Idl").json()
    assert connection["config"] == {
        "protocol": "dds", "dds_idl": [IDL], "use_topics": {STATUS: "both"},
        "auto_attributes": {"stamp_time": True,
                            "source_id": {"A_platformId": 0, "A_systemId": 0, "A_moduleId": 0}}}
    assert connection["peers"] == [{"name": "any", "unit_code": 0}]
    assert [row["name"] for row in client.get("/api/connections/Idl/messages",
                                              params={"unit_name": "any"}).json()] == [STATUS_LABEL]
    incoming = client.get("/api/connections/Idl/incoming").json()
    assert [(row["unit_name"], row["name"]) for row in incoming] == [("any", STATUS_LABEL)]


@pytest.mark.parametrize("body, reason", [
    ({"dds_idl": [IDL], "use_topics": {}}, "at least one topic"),
    ({"dds_idl": [IDL], "use_topics": {STATUS: "both"}, "dds_interface": "x.py"}, "one or the other"),
    ({"dds_idl": ["  "], "use_topics": {STATUS: "both"}}, "names no pyIdl file"),
    ({"dds_interface": "x.py", "unit": "U", "use_topics": {STATUS: "both"}}, "use_topics needs dds_idl"),
])
def test_a_bad_idl_config_is_refused(client, body, reason):
    response = client.post("/api/connections", json={"name": "Bad", "protocol": "dds", **body})
    assert response.status_code == 422
    assert reason in response.text


@pytest.mark.slow
def test_a_sample_sent_by_one_idl_connection_is_received_by_another(client):
    assert create(client, "Sub", {STATUS: "subscribe"}, autostart=True).status_code == 201
    assert create(client, "Pub", {STATUS: "publish"}, autostart=True).status_code == 201
    assert wait_for(lambda: client.get("/api/connections/Pub").json()["running"])
    assert client.get("/api/connections/Pub").json()["active_units"] == ["any"]

    def received():
        return client.get("/api/connections/Sub/logs/received").json()

    deadline = time.monotonic() + 10
    while not received() and time.monotonic() < deadline:
        response = client.post("/api/connections/Pub/send", json={
            "unit_name": "any", "op_code": _type_name(client), "payload": {}})
        assert response.status_code == 200, response.text
        time.sleep(0.3)
    entry = received()[0]
    assert entry["unit_name"] == "Sub"  # DDS names no sender: the row names its receiver
    assert entry["peer_name"] == "any"
    assert entry["namespace"] == f"idl:{IDL}"
    schema = client.get(f"/api/schema/{entry['unit_code']}/{entry['op_code']}",
                        params={"namespace": entry["namespace"]})
    assert schema.status_code == 200, schema.text
    assert schema.json()["name"] == STATUS_LABEL


def _type_name(client) -> str:
    rows = client.get("/api/connections/Pub/messages", params={"unit_name": "any"}).json()
    return rows[0]["op_code"]


def test_a_derived_topic_shows_and_sends_its_base_fields():
    from gsim.core_gateway import dds

    classes = dds.resolve_idl(["core.DDS.pyIdl.Tactical_Sensor_PSM"]).idl_classes
    optronics = next(cls for cls in classes if cls.__name__ == "C_Detection_Optronics")
    names = [node["name"] for node in dds.describe_topic(optronics, 0, "test")["fields"]]
    # C_Detection's fields come first, then C_Detection_Optronics's own.
    assert names[0] == "A_sourceID" and "A_priority" in names
    assert names[-1] == "A_detectionVideoAccuracy"
    prepared = dds.prepare_sample(optronics, "test", {"A_priority": 7, "A_opticalErrorRadius": 1.5})
    assert prepared.payload["A_priority"] == 7 and prepared.payload["A_opticalErrorRadius"] == 1.5


@pytest.mark.slow
def test_a_blank_time_of_data_generation_is_stamped_on_every_send(client):
    assert create(client, "Pub", {STATUS: "publish"}, autostart=True).status_code == 201
    assert wait_for(lambda: client.get("/api/connections/Pub").json()["running"])
    sender = runtime_module.get_runtime().sender("Pub", "any", _type_name(client), {})
    first = sender.fire().payload["A_timeOfDataGeneration"]
    assert abs(first["A_seconds"] - time.time()) < 5
    second = sender.fire().payload["A_timeOfDataGeneration"]
    assert (second["A_seconds"], second["A_nanoseconds"]) > (first["A_seconds"], first["A_nanoseconds"])
    assert sender.message.A_timeOfDataGeneration.A_nanoseconds == second["A_nanoseconds"]

    given = {"A_timeOfDataGeneration": {"A_seconds": 5, "A_nanoseconds": 7}}
    sent = client.post("/api/connections/Pub/send", json={
        "unit_name": "any", "op_code": _type_name(client), "payload": given}).json()
    assert sent["payload"]["A_timeOfDataGeneration"] == given["A_timeOfDataGeneration"]


SOURCE = {"A_platformId": 70000, "A_systemId": -3, "A_moduleId": 9}


def test_auto_attributes_are_saved_but_never_reach_core(client):
    # Core refuses a DDS key it does not read, so a 201 means it never saw this one.
    response = create(client, "Pub", {STATUS: "publish"},
                      auto_attributes={"stamp_time": False, "source_id": SOURCE})
    assert response.status_code == 201, response.text
    assert response.json()["config"]["auto_attributes"] == {"stamp_time": False, "source_id": SOURCE}
    imported = client.post("/api/connections/import", json={
        "name": "Copy", "config": response.json()["config"], "autostart": False})
    assert imported.status_code == 201, imported.text


def test_a_new_dds_connection_stamps_time_by_default(client):
    assert create(client, "Pub", {STATUS: "publish"}).json()["config"]["auto_attributes"] == {
        "stamp_time": True, "source_id": {"A_platformId": 0, "A_systemId": 0, "A_moduleId": 0}}


@pytest.mark.parametrize("source_id", [{"A_systemId": 1 << 15}, {"A_platformId": "x"}, {"A_other": 1}])
def test_a_bad_default_source_id_is_refused(client, source_id):
    assert create(client, "Pub", {STATUS: "publish"},
                  auto_attributes={"source_id": source_id}).status_code == 422


def test_auto_attributes_fill_a_blank_source_id_and_can_turn_time_off(client):
    assert create(client, "Pub", {STATUS: "publish"}, autostart=True,
                  auto_attributes={"stamp_time": False, "source_id": SOURCE}).status_code == 201
    assert wait_for(lambda: client.get("/api/connections/Pub").json()["running"])
    sender = runtime_module.get_runtime().sender("Pub", "any", _type_name(client), {})
    sent = sender.fire().payload
    assert sent["A_sourceID"] == SOURCE
    assert sender.message.A_sourceID.A_platformId == 70000
    assert sent["A_timeOfDataGeneration"] == {"A_seconds": 0, "A_nanoseconds": 0}

    own = {"A_platformId": 1, "A_systemId": 0, "A_moduleId": 0}
    sent = client.post("/api/connections/Pub/send", json={
        "unit_name": "any", "op_code": _type_name(client), "payload": {"A_sourceID": own}}).json()
    assert sent["payload"]["A_sourceID"] == own


def test_a_char_sequence_string_is_a_bounded_text_field():
    from gsim.core_gateway import dds

    classes = dds.resolve_idl(["core.DDS.pyIdl.Tactical_Sensor_PSM"]).idl_classes
    spec = next(cls for cls in classes if cls.__name__ == "C_Tactical_Sensor_Specification")
    fields = {node["name"]: node for node in dds.describe_topic(spec, 0, "test")["fields"]}
    item = fields["A_detectorTypesSupport"]["item"]
    assert item == {"name": "item", "kind": "string", "dtype": "String", "chars": True, "max_length": 20}
    prepared = dds.prepare_sample(spec, "test", {"A_detectorTypesSupport": ["IR", "", "Radar"]})
    assert prepared.payload["A_detectorTypesSupport"] == ["IR", "", "Radar"]
    with pytest.raises(ValueError, match="21 characters exceed the bound 20"):
        dds.prepare_sample(spec, "test", {"A_detectorTypesSupport": ["x" * 21]})
