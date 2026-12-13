"""
The whole engine, end to end: XML on disk -> real TCP sockets -> a passing run.

Two units talk to each other over loopback, both driven by eventgen:

  DTU   asks   -> GetGeneralFlag (unit 0x02, op 0x0011)
  Tiful answers-> GeneralFlag    (unit 0x01, op 0x0012)

Note that `GeneralFlag` and `SetGeneralFlag` share opcode 0x0012 in opposite
directions, so this exercise would be unresolvable through a flat name -> opcode map.

The concurrency test at the bottom is the one that matters most. Two runs wait on the
same route with different correlation keys; if the claim protocol is wrong the
failure is silent -- either one run eats the other's reply (a hang that looks like a
peer bug) or both answer one request (visible only on the far side of the link).
"""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from eventgen.core_gateway import bootstrap  # noqa: F401  -- before any `core` import
from eventgen.core_gateway.link import Link
from eventgen.engine.runtime import LinkRuntime
from eventgen.errors import ConfigError, ConfigErrors
from eventgen.usecase.binder import Binder
from eventgen.usecase.loader import load_global_registry, load_use_case

from core.connections import ConnectionManager

from .conftest import DTU_UNIT, TIFUL_STRUCTURES, TIFUL_UNIT



def wait_for(condition, timeout: float = 5.0) -> bool:
    """The responder's run is asynchronous -- it is started on its own thread by the
    trigger, so it finishes recording slightly after the reply it sent arrives."""
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def config_for(own: int, peer_name: str, peer_code: int, port: int, side: str) -> dict:
    return {
        "protocol": "tcp", "side": side,
        "ip": "127.0.0.1", "local_ip": "127.0.0.1", "unitCode": own,
        "connections": {peer_name: {"port": port, "unitCode": peer_code,
                                    "Structures": [TIFUL_STRUCTURES]}},
    }


def build(unit_name: str, config: dict, peer_name: str, manager: ConnectionManager,
          directory: Path, files: dict[str, str],
          registry_xml: str | None = None) -> LinkRuntime:
    """Write the XML, load it, bind it, and wire up a runtime -- the real path."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text.strip(), encoding="utf-8")
    if registry_xml:
        (directory / "GlobalRegistry.xml").write_text(registry_xml.strip(),
                                                      encoding="utf-8")

    link = Link(unit_name, config, manager)
    globals_ = load_global_registry(directory / "GlobalRegistry.xml")
    runtime = LinkRuntime(link, globals_, {peer_name: directory})

    binder = Binder(link.peer(peer_name), globals_.snapshot())
    bound = [binder.bind(load_use_case(directory / name)) for name in files]
    if binder.errors:
        raise ConfigErrors(binder.errors)
    for use_case in bound:
        runtime.add(use_case)
    return runtime


ANSWER_FLAG = """
<UseCase name="Answer Flag Query">
    <Trigger message="GetGeneralFlag" concurrency="parallel" limit="4"/>
    <VariablesDefinition>
        <Variable name="asked" type="enum"/>
    </VariablesDefinition>
    <Sequence>
        <Process><Flag set="local.asked"/></Process>
        <Send message="GeneralFlag">
            <Payload>
                <Flag value="local.asked"/>
                <value value="global.unitStatus"/>
            </Payload>
        </Send>
        <Terminate status="PASSED"/>
    </Sequence>
</UseCase>
"""

REGISTRY = """
<GlobalRegistry>
    <Variable name="unitStatus" type="int" value="7"/>
</GlobalRegistry>
"""


def ask_for(flag: str) -> str:
    return f"""
<UseCase name="Ask {flag}">
    <Trigger manual="true"/>
    <VariablesDefinition>
        <Variable name="want" type="enum" value="{flag}"/>
        <Variable name="got" type="int"/>
    </VariablesDefinition>
    <Sequence>
        <Send message="GetGeneralFlag">
            <Payload><Flag value="local.want"/></Payload>
        </Send>
        <Receive message="GeneralFlag" timeout="5000">
            <Flag  match="local.want"/>
            <value set="local.got"/>
        </Receive>
        <If expression="local.got >= 1">
            <Then><Log text="status ${{local.got}} for ${{local.want}}"/></Then>
            <Else><Terminate status="FAILED"/></Else>
        </If>
        <Terminate status="PASSED"/>
    </Sequence>
</UseCase>
"""


@pytest.fixture()
def manager():
    mgr = ConnectionManager()
    try:
        yield mgr
    finally:
        mgr.shutdown_all(timeout=5)


@pytest.fixture()
def pair(manager, tmp_path, tiful_interface):
    """Tiful answering, DTU asking, both live on loopback."""
    port = free_port()
    responder = build(
        "Tiful", config_for(TIFUL_UNIT, "DTU", DTU_UNIT, port, "server"), "DTU",
        manager, tmp_path / "Tiful" / "DTU", {"AnswerFlag.xml": ANSWER_FLAG},
        registry_xml=REGISTRY)
    driver = build(
        "DTU", config_for(DTU_UNIT, "Tiful", TIFUL_UNIT, port, "client"), "Tiful",
        manager, tmp_path / "DTU" / "Tiful",
        {"AskOn.xml": ask_for("ON"), "AskInit.xml": ask_for("INITIALIZING")})

    responder.start()
    driver.start()
    assert driver.link.connected_peers(["Tiful"], timeout=5)
    try:
        yield responder, driver
    finally:
        driver.stop()
        responder.stop()


""" One exchange, all the way through """
@pytest.mark.slow
def test_a_request_response_use_case_passes(pair):
    responder, driver = pair

    report = driver.run_manual("Ask ON")

    assert report.status == "PASSED", report.timeline()
    # Chronological, parent before the steps it contains.
    assert [step.action for step in report.steps] == [
        "Send", "Receive", "If", "Log", "Terminate"]
    assert all(step.ok for step in report.steps)


@pytest.mark.slow
def test_the_responder_ran_and_read_its_trigger(pair):
    responder, driver = pair

    driver.run_manual("Ask ON")

    assert responder.dispatcher.counters()["triggered"] == 1
    assert wait_for(lambda: len(responder.results.runs) == 1)
    assert responder.results.runs[0].status == "PASSED",         responder.results.runs[0].timeline()


@pytest.mark.slow
def test_a_value_read_from_the_global_registry_travels(pair):
    """The responder answers with `global.unitStatus` (7), and the driver's
    `<If local.got >= 1>` takes the Then branch on it."""
    responder, driver = pair

    report = driver.run_manual("Ask ON")

    assert report.status == "PASSED", report.timeline()


""" The claim protocol, over real sockets """
@pytest.mark.slow
def test_two_concurrent_runs_each_get_their_own_correlated_reply(pair):
    responder, driver = pair
    reports = {}

    def ask(name: str) -> None:
        reports[name] = driver.run_manual(name)

    threads = [threading.Thread(target=ask, args=(name,))
               for name in ("Ask ON", "Ask INITIALIZING")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert set(reports) == {"Ask ON", "Ask INITIALIZING"}
    for name, report in reports.items():
        assert report.status == "PASSED", f"{name}:\n{report.timeline()}"

    # Two requests in, two answers out -- neither run answered twice.
    assert responder.dispatcher.counters()["triggered"] == 2
    assert wait_for(lambda: len(responder.results.runs) == 2)
    assert all(run.passed for run in responder.results.runs)


@pytest.mark.slow
def test_nothing_is_left_armed_after_a_run(pair):
    responder, driver = pair

    driver.run_manual("Ask ON")

    assert driver.counters()["active_runs"] == 0
    assert not any(driver.dispatcher._waiting("Tiful", op)
                   for op in (0x0011, 0x0012))


@pytest.mark.slow
def test_an_unmatched_reply_times_out_and_fails_the_run_not_the_engine(pair, tmp_path):
    """A `match` that can never hold: the run fails, the engine keeps serving."""
    responder, driver = pair
    impossible = build(
        "DTU2", config_for(DTU_UNIT, "Tiful", TIFUL_UNIT, 1, "client"), "Tiful",
        ConnectionManager(), tmp_path / "never", {"Never.xml": """
<UseCase name="Never">
    <Trigger manual="true"/>
    <VariablesDefinition><Variable name="want" type="enum" value="OFF"/></VariablesDefinition>
    <Sequence>
        <Receive message="GeneralFlag" timeout="150">
            <Flag match="local.want"/>
        </Receive>
    </Sequence>
</UseCase>
"""})

    report = impossible.execute(next(iter(impossible._manual.values())))

    assert report.status == "FAILED"
    assert "within 150ms" in report.error
    assert "matching Flag='OFF'" in report.error


""" Hosting API -- what GSim drives a running unit through """
@pytest.mark.slow
def test_a_value_set_from_outside_is_what_the_unit_sends_next(pair):
    """The slider case: no use case changes, only the state, and the reply follows."""
    responder, driver = pair
    heard: list = []
    driver.on_traffic = heard.append

    responder.globals.set_external("unitStatus", 9)
    report = driver.run_manual("Ask ON")

    assert report.status == "PASSED", report.timeline()
    replies = [event for event in heard if event.direction == "received"]
    assert [(event.name, event.payload["value"]) for event in replies] == [("GeneralFlag", 9)]


@pytest.mark.slow
def test_traffic_is_reported_in_both_directions(pair):
    responder, driver = pair
    heard: list = []
    responder.on_traffic = heard.append

    driver.run_manual("Ask ON")

    assert wait_for(lambda: len(heard) == 2)
    received, sent = heard
    assert (received.direction, received.peer, received.name, received.op_code) == \
        ("received", "DTU", "GetGeneralFlag", 0x0011)
    assert (sent.direction, sent.name, sent.payload["Flag"]) == ("sent", "GeneralFlag", "ON")
    assert received.at <= sent.at


@pytest.mark.slow
def test_a_manual_run_started_from_outside_reports_when_it_finishes(pair):
    _responder, driver = pair
    finished = threading.Event()
    reports: list = []

    def on_finished(report):
        reports.append(report)
        finished.set()

    driver.on_run_finished = on_finished

    assert driver.manual_use_cases() == ["Ask ON", "Ask INITIALIZING"]
    assert driver.start_manual("ask on") is True       # names match case-insensitively
    assert finished.wait(timeout=5)
    assert (reports[0].use_case, reports[0].status) == ("Ask ON", "PASSED")


def test_an_unknown_manual_use_case_names_the_real_ones(manager, tmp_path):
    driver = build(
        "DTU", config_for(DTU_UNIT, "Tiful", TIFUL_UNIT, free_port(), "client"), "Tiful",
        manager, tmp_path, {"AskOn.xml": ask_for("ON")})

    with pytest.raises(ConfigError, match="have: Ask ON"):
        driver.start_manual("Ask OFF")


def test_two_use_cases_with_one_name_is_a_load_error_naming_both(manager, tmp_path):
    with pytest.raises(ConfigError, match="'AskOn.xml' and 'AskOnAgain.xml' are named"):
        build("DTU", config_for(DTU_UNIT, "Tiful", TIFUL_UNIT, free_port(), "client"),
              "Tiful", manager, tmp_path,
              {"AskOn.xml": ask_for("ON"), "AskOnAgain.xml": ask_for("ON")})


@pytest.mark.slow
def test_a_stopped_unit_starts_again_with_its_handlers(pair):
    """A host stops and restarts a unit; core keeps callbacks across close(), so stop
    must release them or the second start is refused as a duplicate registration."""
    responder, driver = pair
    driver.stop()
    driver.start()
    assert driver.link.connected_peers(["Tiful"], timeout=10)

    report = driver.run_manual("Ask ON")

    assert report.status == "PASSED", report.timeline()


@pytest.mark.slow
def test_traffic_names_the_sending_unit_and_the_layout(pair):
    responder, driver = pair
    heard: list = []
    driver.on_traffic = heard.append

    driver.run_manual("Ask ON")

    assert wait_for(lambda: len(heard) == 2)
    sent, received = heard
    assert (sent.unit_code, received.unit_code) == (DTU_UNIT, TIFUL_UNIT)
    assert sent.namespace == received.namespace
    assert sent.namespace.endswith("tiful_to_dtu")


@pytest.mark.slow
def test_a_peer_back_from_an_echo_timeout_is_still_answered(manager, tmp_path):
    """Core drops a peer's receive callbacks when it times out on echo, and keeps only
    its on-connect callback; the runtime must restore them there, or every message
    from the reconnected peer is dropped without a word."""
    port = free_port()
    server = config_for(TIFUL_UNIT, "DTU", DTU_UNIT, port, "server")
    # Only the server expects echoes, so the client times out on every interval.
    server["connections"]["DTU"].update({"echo_opcode": 6, "EchoInterval": 0.2, "EchoTimeout": 1})
    responder = build("Tiful", server, "DTU", manager, tmp_path / "Tiful" / "DTU",
                      {"AnswerFlag.xml": ANSWER_FLAG}, registry_xml=REGISTRY)
    driver = build("DTU", config_for(DTU_UNIT, "Tiful", TIFUL_UNIT, port, "client"), "Tiful",
                   manager, tmp_path / "DTU" / "Tiful", {"AskOn.xml": ask_for("ON")})
    # The reconnect is over in milliseconds, so wait on the restore itself, and ask
    # straight after it: the next echo timeout is a second away.
    restored = threading.Event()
    restore = responder.dispatcher.restore

    def spy(peer_name: str) -> int:
        count = restore(peer_name)
        if count:
            restored.set()
        return count

    responder.dispatcher.restore = spy
    responder.start()
    driver.start(retry=True)        # retry is what dials back in after the server drops it
    try:
        assert restored.wait(timeout=5)
        assert wait_for(lambda: "Tiful" in driver.link.active_peers)

        report = driver.run_manual("Ask ON")

        assert report.status == "PASSED", report.timeline()
    finally:
        driver.stop()
        responder.stop()
