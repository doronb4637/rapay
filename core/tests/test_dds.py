"""
DDS connection tests.

Split by what each one needs, because RTI has two very different requirements:

  * Loading a DDS Interface, parsing a QoS XML and building `@idl.struct` types
    needs only the `rti.connextdds` package. Almost all of this file runs there.
  * Creating a DomainParticipant needs an RTI LICENSE. The one test that puts a
    live participant on a domain is gated behind `requires_license`, so this
    suite stays green on a machine without one instead of reporting a code
    failure for an environment problem.

Routing is exercised by driving `_dispatch_incoming` directly, and sends by
handing a connection a recording writer -- no network at all. Negative-case
Interfaces are written to `tmp_path` and loaded by path, through the same loader
a deployment uses.
"""
from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import logging
import subprocess
import sys
import textwrap
import threading
import types
from pathlib import Path

import pytest

pytest.importorskip("rti.connextdds", reason="RTI Connext Python API not installed")

import rti.connextdds as dds  # noqa: E402

import core.connections.dds as dds_module  # noqa: E402
from core.connections.config import ConnectionConfig, TransportProtocol  # noqa: E402
from core.connections.dds import DdsConnection  # noqa: E402
from core.connections.dds_config import (DEFAULT_DOMAIN_ID, DEFAULT_QOS_FILE,  # noqa: E402
                                         TopicDirection, load_dds_interface, resolve_unit)
from core.connections.handlers import UnitHandler, route  # noqa: E402
from core.DDS import DdsUnit, register_idl_folder  # noqa: E402
# The Interface first: it registers pyIdl/, whose rtiddsgen files import each other by bare name.
import core.DDS.Interfaces.example_interface  # noqa: E402, F401
import core.DDS.pyIdl.example_common as example_common  # noqa: E402
from core.DDS.pyIdl.example_topics import SensorReport, SourceId, Status, Track  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
#: Dotted, spelled like this file's own topic import: the two must be one module.
INTERFACE = "core.DDS.Interfaces.example_interface"
#: The tests' own QoS file. DEFAULT_QOS_FILE is the deployment's, so its
#: contents are not something a test may pin.
QOS_FILE = str(Path(__file__).resolve().parent / "qos_fixture.xml")

SENSOR, CONTROL = "SensorUnit", "ControlUnit"
#: Topic names are wire type names, and the example types pin `Example_PSM::...`.
TRACK, STATUS, REPORT = (cls.type_support.type_name for cls in (Track, Status, SensorReport))
SENSOR_CODE, CONTROL_CODE = 0x01, 0x02
#: Well outside the default range so a stray participant on the machine cannot
#: join a test's domain.
TEST_DOMAIN = 77

#: The imports every stand-in Interface starts with. Absolute, because a stand-in
#: in tmp_path has no generated `pyIdl/` sibling and must share this file's classes.
PREAMBLE = """\
from core.DDS import DdsUnit
from core.DDS.pyIdl.example_topics import Status, Track
"""

#: Three units, to have the cases two cannot express:
#:   * B hears Track from two publishers (A and C), but Status from A alone;
#:   * C is B's peer without publishing Status, and A's peer without
#:     subscribing Track.
THREE_UNITS = """\
A = DdsUnit(unitCode=0x0A, publish=(Track, Status))
B = DdsUnit(unitCode=0x0B, subscribe=(Track, Status))
C = DdsUnit(unitCode=0x0C, publish=(Track,), subscribe=(Status,))
"""

#: A topic type with no A_sourceID, for the cases where the sender cannot be
#: read off the sample.
NO_SOURCE_ID = """\
import rti.types as idl

@idl.struct
class Plain:
    x: idl.int32 = 0

"""


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def dds_config(unit: str = SENSOR, interface: str = INTERFACE, **overrides) -> dict:
    config = {"protocol": "dds", "unit": unit, "dds_interface": interface}
    config.update(overrides)
    return config


def build(unit: str = SENSOR, interface: str = INTERFACE, **overrides) -> DdsConnection:
    """A DdsConnection that was never started -- no participant, no license."""
    return DdsConnection(ConnectionConfig.from_json(dds_config(unit, interface, **overrides)))


def write_interface(tmp_path: Path, body: str, preamble: bool = True, types: str = "") -> str:
    """A stand-in for a generated Interface, written where a deployment's would
    be. `body` is dedented; the preamble is prepended unless the
    test is about the preamble itself, then `types` (extra type definitions)."""
    path = tmp_path / "dds_interface.py"
    path.write_text((PREAMBLE if preamble else "") + types + textwrap.dedent(body), encoding="utf-8")
    return str(path)


def sample_from(cls, source_code: int, **fields):
    sample = cls(**fields)
    sample.A_sourceID.A_systemId = source_code
    return sample


def spec_of(connection: DdsConnection, topic: str):
    spec = connection.config.dds.topic_named(topic)
    assert spec is not None, f"{connection.config.dds.unit} has no topic {topic}"
    return spec


def dispatch(connection: DdsConnection, unit_name: str, topic: str, sample) -> None:
    """Feed one sample through the framework's dispatch point, on the loop
    thread where a read loop would have called it."""
    async def fire() -> None:
        connection._dispatch_incoming(unit_name, topic, sample)
    connection._loop_thread.await_coroutine(fire())


class RecordingWriter:
    """Stands in for a DataWriter: keeps what `write` was given."""

    def __init__(self) -> None:
        self.written: list = []

    def write(self, sample) -> None:
        self.written.append(sample)


def _license_available() -> bool:
    try:
        participant = dds.DomainParticipant(TEST_DOMAIN)
    except Exception:
        return False
    participant.close()
    return True


requires_license = pytest.mark.skipif(
    not _license_available(),
    reason="no RTI license: a DomainParticipant cannot be created in this environment",
)


# --------------------------------------------------------------------------- #
# DdsUnit
# --------------------------------------------------------------------------- #
def test_a_lone_class_is_a_one_element_tuple():
    """`publish=(Track)` has no trailing comma, so it is not a tuple -- a
    generator's punctuation must not be able to break the contract."""
    unit = DdsUnit(unitCode=1, publish=(Track), subscribe=Status)
    assert unit.publish == (Track,) and unit.subscribe == (Status,)


def test_any_iterable_of_topic_classes_is_accepted():
    assert DdsUnit(unitCode=1, publish=[Track, Status]).publish == (Track, Status)


def test_a_unit_is_immutable():
    unit = DdsUnit(unitCode=1, publish=(Track,))
    with pytest.raises(dataclasses.FrozenInstanceError):
        unit.unitCode = 2  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# Loading and resolving an Interface
# --------------------------------------------------------------------------- #
def test_each_unit_gets_its_own_view_of_the_example_interface():
    sensor = resolve_unit(INTERFACE, SENSOR)
    assert (sensor.unit_code, sensor.system) == (SENSOR_CODE, "ExampleSystem")
    assert sensor.peers == ((CONTROL, CONTROL_CODE),)
    track, status = sensor.topic_named(TRACK), sensor.topic_named(STATUS)
    assert (track.name, track.sample_type, track.direction) == (TRACK, Track, TopicDirection.PUBLISH)
    assert (track.publishers, track.subscribers) == ((), (CONTROL,))
    assert (status.name, status.direction, status.publishers) == (STATUS, TopicDirection.SUBSCRIBE, (CONTROL,))

    control = resolve_unit(INTERFACE, CONTROL)
    assert control.peers == ((SENSOR, SENSOR_CODE),)
    assert {spec.name: spec.direction for spec in control.topics} == {
        STATUS: TopicDirection.PUBLISH, TRACK: TopicDirection.SUBSCRIBE,
        REPORT: TopicDirection.SUBSCRIBE}


def generated_copy(tmp_path: Path, idl_folder: str = "pyIdl") -> Path:
    """The repo's generated Interface + pyIdl pair, copied as the generator lays
    it out (`pyIdl/` beside the Interface's folder) somewhere nothing imports.
    `idl_folder` renames the IDL folder, as the generator would in both places."""
    interfaces, idl = tmp_path / "ICD" / "Interfaces", tmp_path / "ICD" / idl_folder
    interfaces.mkdir(parents=True)
    idl.mkdir()
    source = (REPO_ROOT / "core" / "DDS" / "Interfaces" / "example_interface.py").read_text(encoding="utf-8")
    (interfaces / "example_interface.py").write_text(source.replace("..pyIdl", f"..{idl_folder}"), encoding="utf-8")
    for file in (REPO_ROOT / "core" / "DDS" / "pyIdl").glob("*.py"):
        (idl / file.name).write_text(file.read_text(encoding="utf-8"), encoding="utf-8")
    return interfaces / "example_interface.py"


def test_the_interface_classes_are_the_ones_application_code_imports():
    """Dotted, spelled like the application's import: its relative `..pyIdl`
    resolves through the real packages to the very classes imported here."""
    assert load_dds_interface(INTERFACE).Track is Track


@pytest.mark.usefixtures("fresh_idl_registry")
def test_a_path_only_interface_resolves_its_relative_topic_import(tmp_path):
    """gsim's case: nothing else imports the file, so it loads by path and its
    `..pyIdl` resolves to the generated sibling folder."""
    module = load_dds_interface(str(generated_copy(tmp_path)))
    assert module.Track.__module__.endswith(".ICD.pyIdl.example_topics")
    assert module.SensorUnit.publish[0] is module.Track
    assert sys.modules["example_common"].__name__.endswith(".ICD.pyIdl.example_common")


def test_rtiddsgen_bare_imports_are_the_package_modules():
    """`from example_common import *` inside pyIdl/ reaches the very module the
    application imports by package name, so there is one `SourceId`."""
    assert sys.modules["example_common"] is example_common
    assert example_common.__spec__.name == "core.DDS.pyIdl.example_common"
    assert type(Track().A_sourceID) is example_common.SourceId


def test_a_topic_import_before_any_interface_fails_loudly():
    """The one ordering rule: nothing registered pyIdl/ yet, so its bare import
    fails rather than resolving somewhere else."""
    result = subprocess.run([sys.executable, "-c", "import core.DDS.pyIdl.example_topics"],
                            cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "No module named 'example_common'" in result.stderr


@pytest.mark.usefixtures("fresh_idl_registry")
def test_a_renamed_idl_folder_needs_no_change_in_core(tmp_path):
    module = load_dds_interface(str(generated_copy(tmp_path, idl_folder="TopicTypes")))
    assert module.Track.__module__.endswith(".ICD.TopicTypes.example_topics")
    assert sys.modules["example_common"].__name__.endswith(".ICD.TopicTypes.example_common")


@pytest.mark.usefixtures("fresh_idl_registry")
def test_one_idl_folder_under_two_package_names_is_refused(tmp_path, monkeypatch):
    """Imported dotted by the application and path-loaded by a config: two
    copies of every topic class, so the second registration raises."""
    path = generated_copy(tmp_path)
    (path.parent / "second_interface.py").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        importlib.import_module("ICD.Interfaces.example_interface")
        with pytest.raises(ImportError, match="already imported as 'ICD.pyIdl'"):
            load_dds_interface(str(path.parent / "second_interface.py"))
    finally:
        for name in [name for name in sys.modules if name == "ICD" or name.startswith("ICD.")]:
            del sys.modules[name]


@pytest.mark.usefixtures("fresh_idl_registry")
def test_two_idl_folders_sharing_a_file_name_are_refused(tmp_path):
    """rtiddsgen's bare `example_common` could only mean one of them."""
    register_idl_folder("..pyIdl", "core.DDS.Interfaces")
    with pytest.raises(ImportError, match=r"both have \[.*'example_common.py', 'example_topics.py'\]"):
        load_dds_interface(str(generated_copy(tmp_path)))


@pytest.mark.usefixtures("fresh_idl_registry")
def test_one_file_is_one_module_object(tmp_path):
    """Loading the same file again -- however its path is spelled -- must not
    mint a second module."""
    path = generated_copy(tmp_path)
    spelled_differently = str(path.parent / ".." / "Interfaces" / path.name)
    assert load_dds_interface(str(path)) is load_dds_interface(spelled_differently)


def test_a_path_to_a_file_the_application_imported_is_refused():
    """The trap the dotted rule closes: one file under two names is two copies
    of every topic class. Refused, naming the dotted name to use instead."""
    path = REPO_ROOT / "core" / "DDS" / "Interfaces" / "example_interface.py"
    load_dds_interface(INTERFACE)
    with pytest.raises(ImportError, match=f"already imported as '{INTERFACE}'"):
        load_dds_interface(str(path))


def test_an_unknown_unit_lists_the_ones_that_exist():
    with pytest.raises(ValueError) as excinfo:
        resolve_unit(INTERFACE, "Nobody")
    assert SENSOR in str(excinfo.value) and CONTROL in str(excinfo.value)


def test_a_pinned_type_name_is_the_topic_name(tmp_path):
    """IDL modules flatten into the class name (`P_Radar_PSM_Track`) but stay
    scoped in the pinned type name, which is what peers name the topic by."""
    path = write_interface(tmp_path, """\
        import rti.types as idl

        @idl.struct(type_annotations=[idl.type_name("P_Radar_PSM::Track")])
        class P_Radar_PSM_Track:
            x: idl.int32 = 0

        A = DdsUnit(unitCode=1, publish=(P_Radar_PSM_Track,))
        B = DdsUnit(unitCode=2, subscribe=(P_Radar_PSM_Track,))
        """)
    a = resolve_unit(path, "A")
    (spec,) = a.topics
    assert spec.name == "P_Radar_PSM::Track"
    assert a.topic_for(spec.sample_type) is spec and a.topic_for("P_Radar_PSM::Track") is spec


def test_a_missing_interface_file_is_named(tmp_path):
    with pytest.raises(FileNotFoundError, match="DDS Interface not found"):
        load_dds_interface(str(tmp_path / "nowhere.py"))


def test_publishing_and_subscribing_one_topic_is_both(tmp_path):
    path = write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Track,), subscribe=(Track,))
        B = DdsUnit(unitCode=2, publish=(Track,), subscribe=(Track,))
        """)
    (spec,) = resolve_unit(path, "A").topics
    assert spec.direction is TopicDirection.BOTH
    assert (spec.publishers, spec.subscribers) == (("B",), ("B",))


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def test_a_dds_config_is_one_unit_of_an_interface():
    config = ConnectionConfig.from_json(dds_config())
    assert config.protocol is TransportProtocol.DDS
    assert (config.side, config.ip, config.local_ip) == (None, None, None)
    assert config.unitCode == SENSOR_CODE
    assert list(config.connections) == [CONTROL]
    assert config.connections[CONTROL].unitCode == CONTROL_CODE
    assert config.dds.unit == SENSOR


def test_unit_id_is_accepted_for_unit():
    config = ConnectionConfig.from_json({"protocol": "dds", "unit_id": CONTROL, "dds_interface": INTERFACE})
    assert config.unitCode == CONTROL_CODE


@pytest.mark.parametrize("missing", ["unit", "dds_interface"])
def test_unit_and_interface_are_required(missing):
    config = dds_config()
    del config[missing]
    with pytest.raises(ValueError, match="protocol 'dds' needs"):
        ConnectionConfig.from_json(config)


@pytest.mark.parametrize("key, value", [
    ("side", "publisher"), ("ip", "0.0.0.0"), ("local_ip", "0.0.0.0"), ("unitCode", 22),
    ("connections", {"Peer": {"port": 0, "unitCode": 7}}), ("topics", []),
    ("idl_modules", ["x"]), ("idl_file", "x.py"), ("Structures", ["x"]),
    ("echo_opcode", 5), ("EchoInterval", 1.0),
])
def test_socket_and_hand_routed_keys_are_refused(key, value):
    """A DDS node has no socket to describe, and its routing is the Interface's
    to say: each of these is refused with the reason, never silently ignored."""
    with pytest.raises(ValueError, match="protocol 'dds' does not accept") as excinfo:
        ConnectionConfig.from_json(dds_config(**{key: value}))
    assert repr(key) in str(excinfo.value)


def test_topics_are_refused_on_socket_protocols_too():
    config = {"protocol": "tcp", "side": "server", "ip": "127.0.0.1", "unitCode": 1,
              "connections": {"Peer": {"port": 5000, "unitCode": 2}}, "topics": []}
    with pytest.raises(ValueError, match="only DDS has topics"):
        ConnectionConfig.from_json(config)


def test_domain_and_qos_file_default_to_the_constants():
    config = ConnectionConfig.from_json(dds_config())
    assert config.dds.domain_id == DEFAULT_DOMAIN_ID
    assert config.dds.qos_file == DEFAULT_QOS_FILE
    assert DEFAULT_QOS_FILE.is_absolute() and DEFAULT_QOS_FILE.is_file()
    assert config.dds.qos_profile is None


def test_domain_and_qos_file_can_still_be_overridden():
    config = ConnectionConfig.from_json(dds_config(domain_id=TEST_DOMAIN, qos_file=QOS_FILE,
                                                   qos_profile="MyLib::Reliable"))
    assert (config.dds.domain_id, config.dds.qos_profile) == (TEST_DOMAIN, "MyLib::Reliable")
    assert config.dds.qos_file == Path(QOS_FILE).resolve()
    assert {endpoint.port for endpoint in config.connections.values()} == {TEST_DOMAIN}, \
        "a DDS endpoint's port is its domain"


@pytest.mark.parametrize("bad", [-1, "7", True, 1.5])
def test_a_bad_domain_id_is_refused(bad):
    with pytest.raises(ValueError, match="domain_id"):
        ConnectionConfig.from_json(dds_config(domain_id=bad))


def test_a_missing_qos_file_fails_at_load():
    with pytest.raises(FileNotFoundError, match="qos_file"):
        ConnectionConfig.from_json(dds_config(qos_file="core/DDS/Configuration/does_not_exist.xml"))


def test_an_unknown_qos_profile_fails_at_create_naming_the_files_profiles():
    with pytest.raises(ValueError) as excinfo:
        build(qos_file=QOS_FILE, qos_profile="MyLib::Nope")
    message = str(excinfo.value)
    assert "MyLib::Nope" in message and "MyLib::Reliable" in message
    assert "BuiltinQosLib::" not in message, "RTI's built-in profiles would bury the file's own"


def test_a_builtin_qos_profile_is_accepted():
    build(qos_file=QOS_FILE, qos_profile="BuiltinQosLib::Generic.StrictReliable")


# --------------------------------------------------------------------------- #
# Capabilities: the union of this unit's topic directions
# --------------------------------------------------------------------------- #
def test_capabilities_follow_the_interface(tmp_path):
    """A subscribe-only unit must not advertise itself as a sender -- that is
    what stops CompositeUnit picking it as one."""
    assert (build(SENSOR).can_send, build(SENSOR).can_receive) == (True, True)
    path = write_interface(tmp_path, THREE_UNITS)
    assert (build("A", path).can_send, build("A", path).can_receive) == (True, False)
    assert (build("B", path).can_send, build("B", path).can_receive) == (False, True)


# --------------------------------------------------------------------------- #
# QoS: topic filters, with and without a named profile
# --------------------------------------------------------------------------- #
def test_topic_filter_is_honored_and_the_profile_only_lookup_is_not():
    """
    The regression this pins: `datawriter_qos_from_profile(profile)` takes no
    topic name, so it cannot evaluate a `topic_filter` and hands every topic the
    profile's baseline. Only the topic-aware accessor sees the override.
    """
    provider = dds.QosProvider(QOS_FILE)
    assert provider.set_topic_datawriter_qos("MyLib::Reliable", "Status").history.depth == 37
    assert provider.set_topic_datawriter_qos("MyLib::Reliable", "Track").history.depth == 10
    assert provider.datawriter_qos_from_profile("MyLib::Reliable").history.depth == 10


@pytest.mark.parametrize("profile", [None, "MyLib::Reliable"])
def test_entity_qos_honors_topic_filters_with_or_without_a_profile(profile):
    """With no profile named, the file's default profile is used -- through the
    topic-aware `get_topic_*_qos`, not the filter-blind `.datawriter_qos`."""
    overrides = {} if profile is None else {"qos_profile": profile}
    connection = build(SENSOR, qos_file=QOS_FILE, **overrides)
    assert connection._qos_for("datawriter", "Status").history.depth == 37
    assert connection._qos_for("datawriter", "Track").history.depth == 10


# --------------------------------------------------------------------------- #
# Selectors: topics, not opcodes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("selector", [Track, Track(), TRACK])
def test_a_topic_is_selected_by_class_sample_or_name(selector):
    assert build()._message_key(selector) == TRACK


def test_an_opcode_is_refused_with_the_reason():
    with pytest.raises(TypeError, match="DDS has no opcodes"):
        build()._message_key(0x12)


@pytest.mark.parametrize("selector", ["Nope", SourceId])
def test_an_unknown_topic_lists_the_units_topics(selector):
    with pytest.raises(ValueError) as excinfo:
        build()._message_key(selector)
    assert "Track" in str(excinfo.value) and "Status" in str(excinfo.value)


def test_a_second_copy_of_a_topic_class_shows_both_modules():
    """The trap a path-loaded module sets: same class name, different object.
    The error names both modules, which is what gives it away."""
    source = REPO_ROOT / "core" / "DDS" / "pyIdl" / "example_topics.py"
    spec = importlib.util.spec_from_file_location("_second_copy_of_example_topics", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        with pytest.raises(ValueError, match="_second_copy_of_example_topics.Track.*example_topics.Track"):
            build()._message_key(module.Track)
        with pytest.raises(ValueError, match="_second_copy_of_example_topics.Track"):
            build().send_message(module.Track())
    finally:
        sys.modules.pop("_second_copy_of_example_topics", None)


# --------------------------------------------------------------------------- #
# Inbound: who sent it
# --------------------------------------------------------------------------- #
class FakeReader:
    """Stands in for a DataReader: `take_data_async` yields the given samples."""

    def __init__(self, *samples) -> None:
        self.samples = samples

    async def take_data_async(self):
        for sample in self.samples:
            yield sample


def read(connection: DdsConnection, topic: str, *samples) -> None:
    """Run the real read loop over `samples`, on the loop thread."""
    connection._loop_thread.await_coroutine(connection._read_loop(spec_of(connection, topic), FakeReader(*samples)))


def collect(connection: DdsConnection, cls, unit_name: str) -> list:
    """Register a callback on (unit_name, cls) and return the list it fills."""
    received: list = []
    connection.handle_on_receive(cls, received.append, unit_name=unit_name)
    return received


def settle(received: list, count: int) -> list:
    """Callbacks run on executor threads: wait until `count` arrived."""
    for _ in range(100):
        if len(received) >= count:
            break
        threading.Event().wait(0.02)
    return received


def test_a_sole_publisher_gets_the_sample_whatever_the_source_id_says():
    """An Interface unit is a side, not a real unit: a code it does not
    define (here 0x99) must not cost the sample."""
    control = build(CONTROL)
    received = collect(control, Track, SENSOR)
    read(control, TRACK, *(sample_from(Track, code, track_id=code) for code in (0, SENSOR_CODE, CONTROL_CODE, 0x99)))
    assert [m.track_id for m in settle(received, 4)] == [0, SENSOR_CODE, CONTROL_CODE, 0x99]


def test_a_sample_without_source_id_reaches_the_sole_publishers_route(tmp_path):
    b = build("B", write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Plain,))
        B = DdsUnit(unitCode=2, subscribe=(Plain,))
        """, types=NO_SOURCE_ID))
    plain = spec_of(b, "Plain").sample_type
    received = collect(b, plain, "A")
    read(b, "Plain", plain(x=4))
    assert [m.x for m in settle(received, 1)] == [4]


def test_our_own_writes_are_not_filtered(tmp_path):
    a = build("A", write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Track,), subscribe=(Track,))
        B = DdsUnit(unitCode=2, publish=(Track,), subscribe=(Track,))
        """))
    received = collect(a, Track, "B")
    read(a, TRACK, sample_from(Track, 1, track_id=6))
    assert [m.track_id for m in settle(received, 1)] == [6]


def test_one_subscription_hears_every_publisher_of_a_topic_once(tmp_path):
    b = build("B", write_interface(tmp_path, THREE_UNITS))
    received: list = []
    b.handle_on_receive(Track, received.append)  # A and C both publish Track
    read(b, TRACK, sample_from(Track, 0x0A, track_id=8), sample_from(Track, 0x0C, track_id=9))
    assert [m.track_id for m in settle(received, 2)] == [8, 9]
    threading.Event().wait(0.1)
    assert len(received) == 2, "each sample is dispatched once, not once per publisher"


def test_naming_any_publisher_lands_on_the_topics_one_route(tmp_path):
    b = build("B", write_interface(tmp_path, THREE_UNITS))
    received = collect(b, Track, "C")
    read(b, TRACK, sample_from(Track, 0x0A, track_id=8))
    assert [m.track_id for m in settle(received, 1)] == [8], "a side name does not filter by sender"
    with pytest.raises(RuntimeError):
        b.handle_on_receive(Track, received.append, unit_name="A")


# --------------------------------------------------------------------------- #
# Receiving through the public API
# --------------------------------------------------------------------------- #
def test_a_callback_registered_by_class_gets_the_topics_samples():
    control = build(CONTROL)
    received: list = []
    done = threading.Event()
    control.handle_on_receive(Track, lambda message: (received.append(message), done.set()))
    dispatch(control, SENSOR, TRACK, sample_from(Track, SENSOR_CODE, track_id=41))
    assert done.wait(5), "the callback registered for Track never fired"
    assert received[0].track_id == 41


def test_receive_message_by_class_returns_the_sample(receive_in_background):
    control = build(CONTROL)
    background = receive_in_background(control, Track, None, 5.0)
    threading.Event().wait(0.3)  # subscribe-or-drop: let the subscription arm
    dispatch(control, SENSOR, TRACK, sample_from(Track, SENSOR_CODE, track_id=7))
    background.join()
    assert background.result.track_id == 7


def test_route_decorator_takes_a_topic_class(manager):
    received: list = []
    done = threading.Event()

    class SensorHandler(UnitHandler):
        unitCode = SENSOR_CODE

        @route(Track)
        def on_track(self, message):
            received.append(message)
            done.set()

    control = manager.create("control", dds_config(CONTROL), handler_class=SensorHandler)
    dispatch(control, SENSOR, TRACK, sample_from(Track, SENSOR_CODE, track_id=5))
    assert done.wait(5) and received[0].track_id == 5


def test_subscribing_to_a_topic_the_unit_only_publishes_fails_loudly():
    with pytest.raises(ValueError, match=f"does not subscribe '{STATUS}'"):
        build(CONTROL).handle_on_receive(Status, lambda message: None)


def test_subscribing_for_a_unit_that_does_not_publish_the_topic_fails_loudly(tmp_path):
    b = build("B", write_interface(tmp_path, THREE_UNITS))
    with pytest.raises(ValueError, match=f"'C' does not publish '{STATUS}'"):
        b.handle_on_receive(Status, lambda message: None, unit_name="C")


def test_unit_name_is_never_required_to_subscribe(tmp_path):
    b = build("B", write_interface(tmp_path, THREE_UNITS))
    b.handle_on_receive(Status, lambda message: None)  # only A publishes Status
    b.handle_on_receive(Track, lambda message: None)  # A and C both publish Track


def test_a_topic_no_peer_publishes_cannot_be_subscribed(tmp_path):
    a = build("A", write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Track,), subscribe=(Track,))
        B = DdsUnit(unitCode=2, subscribe=(Track,))
        """))
    with pytest.raises(ValueError, match="no peer publishes"):
        a.handle_on_receive(Track, lambda message: None)


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #
def test_a_sample_is_sent_on_its_classs_topic_exactly_as_given():
    sensor = build(SENSOR)
    sensor._writers[TRACK] = writer = RecordingWriter()
    sample = Track(track_id=3)
    sensor.send_message(sample)
    assert writer.written == [sample]
    source_id = sample.A_sourceID
    assert (source_id.A_platformId, source_id.A_systemId, source_id.A_moduleId) == (0, 0, 0), \
        "core never stamps A_sourceID"


def test_send_before_start_says_so():
    with pytest.raises(ConnectionError, match="start"):
        build(SENSOR).send_message(Track())


def test_send_refuses_raw_bytes():
    with pytest.raises(TypeError, match="typed samples, not bytes"):
        build(SENSOR).send_message(b"raw")


def test_send_on_a_topic_the_unit_only_subscribes_is_refused():
    with pytest.raises(ValueError, match=f"does not publish '{STATUS}'"):
        build(SENSOR).send_message(Status())


def test_periodic_sending_is_keyed_by_topic():
    sensor = build(SENSOR)
    sensor._writers[TRACK] = writer = RecordingWriter()
    sensor.periodic_sending(Track(track_id=3), 0.02)
    deadline = threading.Event()
    for _ in range(100):
        if len(writer.written) >= 2:
            break
        deadline.wait(0.02)
    assert sensor.stop_periodic(Track) is True, "stop_periodic(Track) must find the schedule"
    assert len(writer.written) >= 2


def test_a_named_destination_is_checked():
    sensor = build(SENSOR)
    sensor._writers[TRACK] = writer = RecordingWriter()
    sensor.send_message(Track(), unit_name=CONTROL)
    assert len(writer.written) == 1
    with pytest.raises(ValueError, match="does not subscribe"):
        sensor.send_message(Track(), unit_name="NoSuchUnit")


def test_unknown_dds_config_keys_are_refused():
    with pytest.raises(ValueError, match="no setting"):
        ConnectionConfig.from_json(dds_config(domainID=3))

def test_a_header_block_is_refused_with_the_reason():
    """Core never reads the sender off a sample; a config that still tries to
    say where it is must not believe it is in force."""
    with pytest.raises(ValueError, match="reads A_sourceID itself"):
        ConnectionConfig.from_json(dds_config(header={"field": "header"}))


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #
def test_read_loops_stop_before_the_participant_closes():
    """The one teardown ordering RTI cannot do for us: a read loop's
    ReadCondition sits on rti.asyncio's process-wide WaitSet, and cancelling the
    loop is what detaches it -- so loops first, participant second."""
    connection = build(CONTROL)
    order: list = []

    class FakeParticipant:
        def close(self) -> None:
            order.append(("participant.close", all(task.done() for task in tasks)))

    async def read_loop() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            order.append("read loop stopped")

    async def scenario() -> None:
        tasks.append(connection._track(read_loop()))
        connection._read_tasks.extend(tasks)
        connection._participant = FakeParticipant()
        await asyncio.sleep(0)  # let the loop start waiting
        await connection._close_entities()

    tasks: list = []
    connection._loop_thread.await_coroutine(scenario())
    assert order == ["read loop stopped", ("participant.close", True)]
    assert connection._participant is None and connection._read_tasks == []


def test_a_failed_start_closes_what_it_created(monkeypatch):
    closed: list = []

    class FakeParticipant:
        implicit_publisher = implicit_subscriber = None

        def __init__(self, *args) -> None:
            pass

        def close(self) -> None:
            closed.append(True)

    def failing_topic(*args, **kwargs):
        raise RuntimeError("topic creation failed")

    monkeypatch.setattr(dds_module.dds, "DomainParticipant", FakeParticipant)
    monkeypatch.setattr(dds_module.dds, "Topic", failing_topic)
    live_before = dds_module._live_connections
    connection = build(CONTROL)
    with pytest.raises(RuntimeError, match="topic creation failed"):
        connection.start()
    assert closed == [True], "the participant created before the failure must be closed"
    assert connection._participant is None and not connection._counted_live
    assert dds_module._live_connections == live_before


# --------------------------------------------------------------------------- #
# Live domain (needs an RTI license)
# --------------------------------------------------------------------------- #
@requires_license
def test_two_units_talk_over_a_real_domain(manager):
    """
    The end-to-end proof: each unit gets exactly the entities the Interface
    gives it, and samples flow both ways, attributed to the sole publisher.

    This is what fails if `rti.asyncio` stops being imported (no
    `take_data_async`) -- which none of the offline tests above can catch.
    """
    sensor = manager.create("sensor", dds_config(SENSOR, domain_id=TEST_DOMAIN, qos_file=QOS_FILE))
    control = manager.create("control", dds_config(CONTROL, domain_id=TEST_DOMAIN, qos_file=QOS_FILE))
    control.start()
    sensor.start()
    assert (set(sensor._writers), set(sensor._readers)) == ({TRACK, REPORT}, {STATUS})
    assert (set(control._writers), set(control._readers)) == ({STATUS}, {TRACK, REPORT})

    # TRANSIENT_LOCAL durability in the profile means a sample published before
    # discovery completes is still delivered, so no sleep is load-bearing here.
    track = control.receive_message(
        Track, timeout=15,
        trigger_function=lambda: sensor.send_message(Track(track_id=99, x=1.5)))
    assert track.track_id == 99 and track.x == 1.5

    status = sensor.receive_message(
        Status, timeout=15,
        trigger_function=lambda: control.send_message(Status(healthy=False, message="degraded")))
    assert status.message == "degraded"


# --------------------------------------------------------------------------- #
# Connected peers: discovery matches, counted per topic
# --------------------------------------------------------------------------- #
class MatchedEndpoint:
    """Stands in for a DataWriter/DataReader: only its matched count is read."""

    def __init__(self, count: int = 0) -> None:
        status = types.SimpleNamespace(current_count=count)
        self.publication_matched_status = self.subscription_matched_status = status

    def set(self, count: int) -> None:
        self.publication_matched_status.current_count = count


def with_endpoints(connection: DdsConnection, writers: dict, readers: dict) -> DdsConnection:
    """Install fake entities keyed by topic class, as a started connection would have."""
    connection._participant = object()  # "started", without a domain
    name = lambda cls: connection.config.dds.topic_for(cls).name  # noqa: E731
    connection._writers.update({name(cls): endpoint for cls, endpoint in writers.items()})
    connection._readers.update({name(cls): endpoint for cls, endpoint in readers.items()})
    return connection


def refresh(connection: DdsConnection) -> set:
    async def fire() -> None:
        connection._refresh_peers()
    connection._loop_thread.await_coroutine(fire())
    return connection.active_units


def test_a_peer_is_connected_only_once_every_shared_topic_is_matched():
    track, report, status = MatchedEndpoint(), MatchedEndpoint(), MatchedEndpoint()
    sensor = with_endpoints(build(SENSOR), {Track: track, SensorReport: report}, {Status: status})
    assert refresh(sensor) == set()
    track.set(1)
    status.set(1)
    assert refresh(sensor) == set(), "SensorReport is not matched yet"
    report.set(1)
    assert refresh(sensor) == {CONTROL}


def test_a_lost_match_disconnects_the_peer():
    track, report, status = MatchedEndpoint(1), MatchedEndpoint(1), MatchedEndpoint(1)
    sensor = with_endpoints(build(SENSOR), {Track: track, SensorReport: report}, {Status: status})
    assert refresh(sensor) == {CONTROL}
    status.set(0)
    assert refresh(sensor) == set()


def test_a_topic_with_two_publishers_needs_both(tmp_path):
    """Counted, not identified: B's Track reader waits for A and C alike."""
    b = build("B", write_interface(tmp_path, THREE_UNITS))
    track, status = MatchedEndpoint(1), MatchedEndpoint(1)
    with_endpoints(b, {}, {Track: track, Status: status})
    assert refresh(b) == set(), "one Track writer matched, two are listed"
    track.set(2)
    assert refresh(b) == {"A", "C"}


def test_publishing_and_subscribing_a_topic_counts_our_own_match(tmp_path):
    a = build("A", write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Track,), subscribe=(Track,))
        B = DdsUnit(unitCode=2, publish=(Track,), subscribe=(Track,))
        """))
    writer, reader = MatchedEndpoint(1), MatchedEndpoint(1)
    with_endpoints(a, {Track: writer}, {Track: reader})
    assert refresh(a) == set(), "a match of one is only our own writer and reader"
    writer.set(2)
    reader.set(2)
    assert refresh(a) == {"B"}


def test_wait_for_subscribers_needs_a_match_on_every_listed_topic():
    track, report = MatchedEndpoint(1), MatchedEndpoint(0)
    sensor = with_endpoints(build(SENSOR), {Track: track, SensorReport: report}, {Status: MatchedEndpoint()})
    sensor.wait_for_subscribers([Track], timeout=1)
    with pytest.raises(TimeoutError):
        sensor.wait_for_subscribers([Track, REPORT], timeout=0.2)

    result: list = []

    def wait() -> None:
        sensor.wait_for_subscribers([Track, SensorReport()], timeout=10)
        result.append(True)

    waiter = threading.Thread(target=wait)
    waiter.start()
    threading.Event().wait(0.2)  # let the waiter park before the match arrives
    report.set(1)
    refresh(sensor)  # what a match listener does
    waiter.join(timeout=10)
    assert result == [True], "a match change wakes the waiter even though no unit connects"


def test_wait_for_subscribers_does_not_count_our_own_reader(tmp_path):
    a = build("A", write_interface(tmp_path, """\
        A = DdsUnit(unitCode=1, publish=(Track,), subscribe=(Track,))
        B = DdsUnit(unitCode=2, subscribe=(Track,))
        """))
    writer = MatchedEndpoint(1)
    with_endpoints(a, {Track: writer}, {Track: MatchedEndpoint(1)})
    with pytest.raises(TimeoutError):   # the one match is our own reader
        a.wait_for_subscribers([Track], timeout=0.2)
    writer.set(2)
    a.wait_for_subscribers([Track], timeout=1)


def test_wait_for_subscribers_refuses_a_topic_this_unit_does_not_publish():
    with pytest.raises(ValueError, match="does not publish"):
        build(SENSOR).wait_for_subscribers([Status], timeout=1)
    with pytest.raises(TypeError):
        build(SENSOR).wait_for_subscribers([0x10], timeout=1)


@requires_license
def test_wait_for_subscribers_waits_for_discovery(manager):
    sensor = manager.create("sensor", dds_config(SENSOR, domain_id=TEST_DOMAIN, qos_file=QOS_FILE))
    sensor.start()
    with pytest.raises(TimeoutError):   # no subscriber is up yet
        sensor.wait_for_subscribers([Track], timeout=1)
    manager.create("control", dds_config(CONTROL, domain_id=TEST_DOMAIN, qos_file=QOS_FILE)).start()
    sensor.wait_for_subscribers([Track, SensorReport], timeout=15)


def test_a_peer_is_not_connected_before_start():
    assert build(SENSOR).active_units == set()


@requires_license
def test_wait_for_connected_units_waits_for_discovery(manager):
    sensor = manager.create("sensor", dds_config(SENSOR, domain_id=TEST_DOMAIN, qos_file=QOS_FILE))
    control = manager.create("control", dds_config(CONTROL, domain_id=TEST_DOMAIN, qos_file=QOS_FILE))
    sensor.start()
    assert sensor.wait_for_connected_units(CONTROL, timeout=1) is False, "no peer is up yet"
    control.start()
    assert sensor.wait_for_connected_units(CONTROL, timeout=15) is True
    assert control.wait_for_connected_units(SENSOR, timeout=15) is True
    control.close()
    assert sensor.wait_for_connected_units(0, timeout=1) is True
    for _ in range(150):
        if not sensor.active_units:
            break
        threading.Event().wait(0.1)
    assert sensor.active_units == set(), "a peer that closes is unmatched and disconnected"


@requires_license
def test_a_process_that_never_closes_its_connection_still_exits():
    """rti.asyncio parks a thread-pool worker in a DDS wait only close() ends, and
    Python joins that worker before `atexit` runs. Core closes from a threading
    exit hook instead, which runs first, so the process ends."""
    config = dds_config(SENSOR, domain_id=TEST_DOMAIN, qos_file=QOS_FILE)
    script = ("from core.connections.manager import ConnectionManager\n"
              f"ConnectionManager().create('sensor', {config!r}).start()\n")
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr


@requires_license
def test_a_close_that_fails_at_exit_is_reported_and_the_process_still_exits():
    """The teardown fails before rti.asyncio's waiter is cancelled, so the worker
    stays parked. The raising close must end the exit hooks, skipping the join on
    that worker; swallowing the error instead would hang here."""
    config = dds_config(SENSOR, domain_id=TEST_DOMAIN, qos_file=QOS_FILE)
    script = textwrap.dedent(f"""
        from core.connections.manager import ConnectionManager
        unit = ConnectionManager().create('sensor', {config!r})
        unit.start()
        async def failing_stop():
            raise RuntimeError("simulated teardown failure")
        unit._do_stop = failing_stop
    """)
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT,
                            capture_output=True, text=True, timeout=30)
    assert "RuntimeError: simulated teardown failure" in result.stderr
