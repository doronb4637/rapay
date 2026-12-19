"""
RTI Connext DDS connection.

A DDS node is configured as ONE UNIT of a DDS Interface -- the generated module
that is the system contract (`core/DDS/interface.py`, `dds_config.py`) -- and
everything else follows from that:

  * Entities. A DataWriter for each topic the unit publishes, a DataReader for
    each topic it subscribes, and nothing else. A topic's name is its type's
    wire name (`P_Radar_PSM::Track`).
  * Routing. DDS puts the topic, not an opcode, on the wire, so routes here are
    keyed by TOPIC NAME. Wherever the framed protocols take an opcode, callers
    name a topic by its class, a sample of it, or its name:

        unit.send_message(Track(track_id=1))        # every subscriber of Track
        status = unit.receive_message(Status, timeout=5)
        unit.handle_on_receive(Status, on_status)   # or @route(Status) on a UnitHandler

  * Senders. An Interface unit is a SIDE of the conversation, not a real unit,
    and its unitCode does not identify whoever is on the wire. So a topic has
    ONE receive route whatever side published it: one subscription hears every
    publisher, and core never reads the payload to attribute, filter or stamp a
    sample. Who really sent it is the application's to read off the sample
    (`A_sourceID`).
  * Connected peers. A peer unit is connected once DDS discovery has matched
    every topic it shares with this unit (see `_refresh_peers`).
    `wait_for_connected_units` is not supported; use `wait_for_subscribers`.
  * Lifecycle. `participant.close()` closes every topic, writer and reader the
    participant contains. The one ordering that is ours to get right is
    stopping the read loops before it (see `_close_entities`).

Payloads are native: no (UnitCode,OpCode,DataLength) header, no IRS codec
(the base `_encode` / `_decode` pass through), and `_do_send` takes a typed
sample rather than bytes.

IDL mode. With no Interface, a node names only the generated pyIdl file
(`dds_idl`). Its topics are the file's `C_*` classes it picks, in config
(`use_topics`) or in code before `start()`:

    radar = manager.create("radar", {"protocol": "dds", "dds_idl": "core.DDS.pyIdl.Radar_PSM"})
    radar.subscribe([C_Radar_Status, C_Unified_Radar_Status])
    radar.publish(C_Radar_System_Target_Cmd)
    radar.start()

It has no peers, so no unit ever connects (use `wait_for_subscribers`), and a
topic's one route is keyed `(None, topic name)`: `unit_name` is never given.

Configuration -- only `unit` and `dds_interface` (or `dds_idl` alone) are required:

    {
      "protocol": "dds",
      "unit": "SensorUnit",
      "dds_interface": "C:/ICD/generated/dds_interface.py",
      "domain_id": 0,                     # default dds_config.DEFAULT_DOMAIN_ID
      "qos_file": ".../UNIVERSAL_QOS.xml",  # default dds_config.DEFAULT_QOS_FILE
      "qos_profile": "MyLib::Reliable"    # default: the file's is_default_qos profile
    }

The RTI license is `core/rti_license.dat` (dds_config.DEFAULT_LICENSE_FILE),
unless RTI_LICENSE_FILE is already set in the environment.

QoS answers HOW, from one universal file of named profiles. Per-topic settings
live inside a profile as `topic_filter` attributes, which is why every entity
QoS lookup passes the topic name (`_qos_for`).

Requires `rti.connextdds` (Connext 6.1+). Without it, importing this module
raises ImportError and connections/__init__.py skips registering "dds".
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable, Iterable

from .dds_config import DEFAULT_LICENSE_FILE, DdsUnitConfig, TopicDirection, TopicSpec, add_topics

# Before RTI is imported, so the license is found whatever the working directory.
if DEFAULT_LICENSE_FILE.is_file():
    os.environ.setdefault("RTI_LICENSE_FILE", str(DEFAULT_LICENSE_FILE))

import rti.connextdds as dds  # type: ignore  # noqa: E402  # raises ImportError if not installed
# Load-bearing despite looking unused: importing it monkey-patches `take_data_async`
# onto dds.DataReader, which `_read_loop` needs.
import rti.asyncio as rti_asyncio  # type: ignore  # noqa: E402

from ._routes import MessageKey, RouteKey, UnitName  # noqa: E402
from .base import Connection, OpCode  # noqa: E402
from .config import ConnectionConfig  # noqa: E402

logger = logging.getLogger("connmgr.dds")

#: `rti.asyncio`'s waitset dispatcher is a PROCESS-wide singleton, and
#: `rti.asyncio.close()` tears it down for everyone. With two DdsConnections
#: live, one stopping must not blind the other, so the last one out closes it.
_live_connections = 0


class _WriterMatchListener(dds.NoOpDataWriterListener):
    """Hands every publication-matched change to the loop thread; RTI calls
    listeners on its own threads."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        super().__init__()
        self._on_change = on_change

    def on_publication_matched(self, writer: Any, status: Any) -> None:
        self._on_change()


class _ReaderMatchListener(dds.NoOpDataReaderListener):
    """`_WriterMatchListener` for subscription-matched changes."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        super().__init__()
        self._on_change = on_change

    def on_subscription_matched(self, reader: Any, status: Any) -> None:
        self._on_change()


class DdsConnection(Connection):
    """
    One DomainParticipant on one domain, with a DataWriter / DataReader for
    exactly the topics this unit's DdsUnit publishes / subscribes.

    A peer unit is connected once discovery has matched every topic it shares
    with us -- counted, not identified: a topic is matched when its writer has
    at least as many matched readers as the Interface lists subscribers (and its
    reader as many writers as publishers). DDS endpoints carry no unit name, so
    a topic shared with A and B holds both back until both are up. A peer that
    leaves (liveliness lease expiry) drops the count and disconnects the unit;
    rematching fires `on_connect` again.

    With BEST_EFFORT, our writer matching a reader does not mean that reader
    has matched our writer yet (discovery is asymmetric); RELIABLE closes it.
    """

    def __init__(self, config: ConnectionConfig) -> None:
        if config.dds is None:
            raise ValueError(
                "DdsConnection needs a protocol 'dds' config -- ConnectionConfig.from_json of "
                "{'protocol': 'dds', 'unit': ..., 'dds_interface': ...} -- but config.dds is None")
        super().__init__(config)
        self._dds: DdsUnitConfig = config.dds
        self._participant: dds.DomainParticipant | None = None
        # Keyed by TOPIC name: a topic's entities serve every peer that speaks it.
        self._writers: dict[str, Any] = {}
        self._readers: dict[str, Any] = {}
        #: Kept apart from `_tasks`: these must stop BEFORE the participant closes (see `_close_entities`).
        self._read_tasks: list[asyncio.Task[None]] = []
        self._counted_live = False
        if self._is_idl:
            # IDL mode has no units: every topic's one route is keyed (None, topic).
            self._unit_codes[None] = None
        self._match_listeners = (_WriterMatchListener(self._wake_refresh_peers),
                                 _ReaderMatchListener(self._wake_refresh_peers))

        # In the caller's thread, so a bad QoS file/profile fails create(), not start().
        self._qos_provider: dds.QosProvider = self._load_qos_provider()

        logger.info(
            "DDS unit %s (unitCode %s) of %s: publishes %s, subscribes %s; peers %s; "
            "domain %d; QoS %s [%s]",
            self._dds.unit, self._dds.unit_code, self._dds.system,
            [spec.name for spec in self._dds.topics if spec.publishes],
            [spec.name for spec in self._dds.topics if spec.subscribes],
            [name for name, _code in self._dds.peers], self._dds.domain_id,
            self._dds.qos_file.name, self._dds.qos_profile or "default profile")

    @property
    def participant(self) -> dds.DomainParticipant:
        """
        The live `DomainParticipant` this unit joined the domain with, for DDS
        work this class does not wrap. Everything core created hangs off it:

            radar.participant.implicit_publisher.find_datawriter_by_topic_name("P_Radar_PSM::C_Radar_Status")
            radar.participant.implicit_subscriber.find_datareader_by_topic_name(...)
            radar.participant.publication_reader    # every remote DataWriter discovery has seen
            radar.participant.subscription_reader   # every remote DataReader discovery has seen

        The two builtin discovery readers hold everything discovered since
        `start()`, whenever you first read them. The participant ignores
        itself, so this unit's own writers and readers never appear in them.

        The connection owns it: do not close it or the entities core created.
        A new participant is made on every `start()`. Raises `ConnectionError`
        before `start()` and after `close()`.
        """
        if self._participant is None:
            raise ConnectionError(f"DDS unit {self._dds.unit} is not started: start() it first")
        return self._participant

    @property
    def _is_idl(self) -> bool:
        """Whether this unit was configured by a pyIdl file (`dds_idl`), not an Interface."""
        return self._dds.idl_classes is not None

    # Direction is per topic: the union keeps a subscribe-only unit from being
    # handed to `CompositeUnit` as a sender.
    @property
    def can_send(self) -> bool:
        return any(spec.publishes for spec in self._dds.topics)

    @property
    def can_receive(self) -> bool:
        return any(spec.subscribes for spec in self._dds.topics)

    # ------------------------------------------------------------------ #
    # IDL mode: picking topics in code
    # ------------------------------------------------------------------ #
    def publish(self, topics: type | Iterable[type]) -> None:
        """
        Publish `topics` -- one `C_*` class of the `dds_idl` file, or several --
        on top of whatever `use_topics` and earlier calls picked. A topic already
        subscribed becomes BOTH.

        IDL mode only, and only before `start()`: the entities are created then.

            radar.publish(C_Radar_System_Target_Cmd)
            radar.publish([C_Radar_System_Target_Cmd, C_Radar_System_MissionDef_Cmd])

        Raises `RuntimeError` on an Interface-configured connection or after
        `start()`, and `ValueError` for a class that is not a `C_*` class of the
        `dds_idl` file.
        """
        self._add_topics(topics, TopicDirection.PUBLISH)

    def subscribe(self, topics: type | Iterable[type]) -> None:
        """
        Subscribe `topics` -- one `C_*` class of the `dds_idl` file, or several --
        on top of whatever `use_topics` and earlier calls picked. A topic already
        published becomes BOTH. Samples are then read with `receive_message` /
        `handle_on_receive`, as on any connection.

        IDL mode only, and only before `start()`: the entities are created then.

            radar.subscribe(C_Radar_Status)
            radar.subscribe([C_Radar_Status, C_Unified_Radar_Status])

        Raises `RuntimeError` on an Interface-configured connection or after
        `start()`, and `ValueError` for a class that is not a `C_*` class of the
        `dds_idl` file.
        """
        self._add_topics(topics, TopicDirection.SUBSCRIBE)

    def _add_topics(self, topics: type | Iterable[type], direction: TopicDirection) -> None:
        """Widen this unit's topics; `config.dds` keeps the configured ones."""
        if not self._is_idl:
            raise RuntimeError(
                f"DDS unit {self._dds.unit}'s topics come from its DDS Interface "
                f"{self._dds.interface!r}; publish()/subscribe() are for a 'dds_idl' config")
        if self._started:
            raise RuntimeError(
                f"DDS unit {self._dds.unit} is already started: call publish()/subscribe() before start()")
        self._dds = add_topics(self._dds, (topics,) if isinstance(topics, type) else topics, direction)

    # ------------------------------------------------------------------ #
    # QoS
    # ------------------------------------------------------------------ #
    def _load_qos_provider(self) -> dds.QosProvider:
        """
        Parse the QoS file. Nothing is applied yet: a profile only takes effect
        when it is pulled out and handed to an entity's constructor (`_qos_for`).
        A named profile is checked here so a typo fails at load.
        """
        provider = dds.QosProvider(str(self._dds.qos_file))
        profile = self._dds.qos_profile
        if profile is not None:
            try:
                provider.participant_qos_from_profile(profile)
            except Exception as exc:  # noqa: BLE001 - surfaced with the file and the profiles it has
                raise ValueError(
                    f"config['qos_profile'] = {profile!r} is not a profile in {self._dds.qos_file}; "
                    f"it defines {self._profiles_in(provider)}, besides RTI's Builtin* "
                    f"libraries") from exc
        return provider

    @staticmethod
    def _profiles_in(provider: dds.QosProvider) -> list[str]:
        """The file's own profiles -- RTI's ~130 built-in ones would bury them."""
        try:
            return [f"{library}::{profile}" for library in provider.qos_profile_libraries
                    if not library.startswith("Builtin")
                    for profile in provider.qos_profiles(library)]
        except Exception:  # noqa: BLE001 - only ever used to word an error
            return []

    #: Per entity kind: the (profile, topic) accessor and the (topic)-only one for the default
    #: profile. The profile-only accessors take no topic, so they ignore `topic_filter`s.
    _QOS_ACCESSORS: dict[str, tuple[str, str]] = {
        "topic": ("set_topic_name_qos", "get_topic_name_qos"),
        "datawriter": ("set_topic_datawriter_qos", "get_topic_datawriter_qos"),
        "datareader": ("set_topic_datareader_qos", "get_topic_datareader_qos"),
    }

    def _qos_for(self, entity: str, topic_name: str) -> Any:
        """
        One entity kind's QoS for one topic. Applied at CONSTRUCTION: QoS is
        largely immutable once an entity exists, and writer/reader QoS is what
        RxO matching compares -- mismatch it and the pair never connects, with
        no error, just silence.
        """
        with_profile, default_profile = self._QOS_ACCESSORS[entity]
        profile = self._dds.qos_profile
        if profile:
            return getattr(self._qos_provider, with_profile)(profile, topic_name)
        return getattr(self._qos_provider, default_profile)(topic_name)

    def _participant_qos(self) -> Any:
        profile = self._dds.qos_profile
        if profile:
            return self._qos_provider.participant_qos_from_profile(profile)
        return self._qos_provider.participant_qos

    # ------------------------------------------------------------------ #
    # Routing: topics, not opcodes
    # ------------------------------------------------------------------ #
    def _message_key(self, topic_id: OpCode) -> MessageKey:
        """A topic class, a sample of it, or its name -> the topic name."""
        return self._dds.topic_for(topic_id).name

    def _send_key(self, data: Any) -> MessageKey:
        """A sample names its own topic."""
        if isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(
                f"DDS publishes typed samples, not bytes: build an instance of one of "
                f"{self._dds.topic_names}")
        spec = self._dds.topic_for(data)
        if not spec.publishes:
            raise ValueError(
                f"{self._dds.unit} does not publish {spec.name!r} (it only subscribes it)")
        return spec.name

    def _send_unit(self, unit_name: str | None, key: MessageKey) -> UnitName | None:
        """None -- every subscriber of the topic -- unless the caller names one,
        which must then subscribe it. A named destination is only checked:
        A_sourceID has no destination field, and DDS delivers to every
        subscriber regardless."""
        if unit_name is None:
            return None
        spec = self._dds.topic_for(key)
        if unit_name not in spec.subscribers:
            raise ValueError(
                f"{unit_name!r} does not subscribe {spec.name!r} in the DDS Interface; its "
                f"subscribers are {list(spec.subscribers)}")
        return unit_name

    @staticmethod
    def _speakers(spec: TopicSpec) -> tuple[str, ...]:
        """The peers at the other end of `spec` from this unit."""
        if spec.direction is TopicDirection.SUBSCRIBE:
            return spec.publishers
        if spec.direction is TopicDirection.PUBLISH:
            return spec.subscribers
        return tuple(dict.fromkeys((*spec.publishers, *spec.subscribers)))

    def _resolve_route(self, unit_name: str | None, key: MessageKey) -> tuple[UnitName, RouteKey]:
        """
        One route per TOPIC, whichever side published the sample. Interface
        units are sides, not real senders, so every publisher of a topic shares
        the route keyed by its first-listed one, and one subscription hears them
        all. `unit_name` is optional; a name given must publish the topic. IDL
        mode has no units: the route is `(None, topic)` and no name is accepted.

        A topic this unit does not subscribe is refused here, or the route would
        block forever.
        """
        spec = self._dds.topic_for(key)
        if not spec.subscribes:
            raise ValueError(
                f"{self._dds.unit} does not subscribe {spec.name!r} (it only publishes it), so "
                f"nothing could ever arrive on this route")
        if self._is_idl:
            if unit_name is not None:
                raise ValueError(
                    f"DDS unit {self._dds.unit} has no units (it is configured by 'dds_idl'): "
                    f"leave unit_name out, got {unit_name!r}")
            return None, (None, spec.name)
        if unit_name is not None and unit_name not in spec.publishers:
            raise ValueError(
                f"{unit_name!r} does not publish {spec.name!r} in the DDS Interface; its "
                f"publishers are {list(spec.publishers)}")
        return super()._resolve_route(spec.publishers[0], key)

    def _route_class(self, unit_name: UnitName, selector: OpCode, route_key: RouteKey) -> None:
        """Samples arrive typed, so there is no class to parse with; `_resolve_route`
        has already refused a route that could never deliver."""
        return None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def _do_start(self) -> None:
        global _live_connections
        if not self._dds.topics:
            raise ValueError(
                f"DDS unit {self._dds.unit} has no topics: name them in 'use_topics' or call "
                f"publish()/subscribe() before start()")
        # Participant QoS (transports, discovery peers) can only be set at construction.
        self._participant = dds.DomainParticipant(self._dds.domain_id, self._participant_qos())
        # Looked up at once so later lookups see all discovery since start (see `participant`).
        self._participant.publication_reader, self._participant.subscription_reader
        # A topic we both publish and subscribe must not hand us back our own samples.
        self._participant.ignore_participant(self._participant.instance_handle)
        for spec in self._dds.topics:
            self._create_entities(self._participant, spec)
        _live_connections += 1
        self._counted_live = True
        logger.info(
            "DDS unit %s joined domain %d: %d writer(s) %s, %d reader(s) %s",
            self._dds.unit, self._dds.domain_id, len(self._writers), list(self._writers),
            len(self._readers), list(self._readers))
        # Units sharing no topic connect now; the rest as their match listeners fire.
        self._refresh_peers()

    def _wake_refresh_peers(self) -> None:
        """Called on an RTI thread by a match listener."""
        self._loop_thread.loop.call_soon_threadsafe(self._refresh_peers)

    def _topic_matched(self, spec: TopicSpec) -> bool:
        """Whether `spec`'s writer and reader each have every match the Interface implies.
        Our own writer never matches our own reader (`ignore_participant` in `_do_start`)."""
        writer, reader = self._writers.get(spec.name), self._readers.get(spec.name)
        writer_needs = len(spec.subscribers)
        if writer is not None and writer.publication_matched_status.current_count < writer_needs:
            return False
        reader_needs = len(spec.publishers)
        return reader is None or reader.subscription_matched_status.current_count >= reader_needs

    def _refresh_peers(self) -> None:
        """Mark each peer unit connected iff every topic it shares with us is matched."""
        if self._participant is None:
            return  # a listener call that raced close()
        matched = {spec.name: self._topic_matched(spec) for spec in self._dds.topics}
        for unit in self.config.unit_names:
            if all(matched[spec.name] for spec in self._dds.topics if unit in self._speakers(spec)):
                self._mark_unit_connected(unit)
            else:
                self._mark_unit_disconnected(unit)
        # A match change that flips no unit must still wake `wait_for_subscribers`.
        self._notify_state_change()

    def wait_for_connected_units(self, target: Any, timeout: float | int | None = None) -> bool:
        """Not supported on DDS: raises `NotImplementedError`. Use `wait_for_subscribers`."""
        raise NotImplementedError("wait_for_connected_units is not supported on a DDS connection; use wait_for_subscribers")

    def wait_for_subscribers(self, topics: type | str | Iterable[type | str],
                             timeout: float | int | None = None) -> None:
        """
        Block until every topic in `topics` has at least one remote subscriber
        matched to this unit's DataWriter. Raises `TimeoutError` on timeout.

        `topics` is one topic or several, each named by its class, a sample of
        it, or its name:

            radar.wait_for_subscribers(C_Radar_Status, timeout=10)
            radar.wait_for_subscribers([C_Radar_Status, C_Unified_Radar_Status], timeout=10)

        Raises `ValueError` for a topic this unit does not publish, `TypeError`
        for an int selector.
        """
        if isinstance(topics, (type, str)) or not isinstance(topics, Iterable):
            topics = (topics,)
        names: list[str] = []
        for topic in topics:
            spec = self._dds.topic_for(topic)
            if not spec.publishes:
                raise ValueError(
                    f"{self._dds.unit} does not publish {spec.name!r}, so it "
                    f"has no DataWriter to be subscribed")
            names.append(spec.name)

        def all_subscribed() -> bool:
            for name in names:
                writer = self._writers.get(name)
                if writer is None or writer.publication_matched_status.current_count < 1:
                    return False
            return True

        wait_timeout = timeout + 1 if timeout is not None else None
        met: bool = self._loop_thread.await_coroutine(
            self._wait_for_units(all_subscribed, timeout), timeout=wait_timeout)
        if not met:
            raise TimeoutError(f"Topics {topics!r} weren't subscribed in time")

    def _create_entities(self, participant: dds.DomainParticipant, spec: TopicSpec) -> None:
        """
        One topic's entities. Creating the Topic is what registers the type with
        the participant: remote units match on (topic name, type name, QoS), so
        this is where a Python class becomes half of a wire contract.
        """
        topic = dds.Topic(participant, spec.name, spec.sample_type, qos=self._qos_for("topic", spec.name))
        writer_listener, reader_listener = self._match_listeners
        # Listeners go in at construction, so no match made before set_listener is missed.
        if spec.publishes:
            self._writers[spec.name] = dds.DataWriter(
                participant.implicit_publisher, topic, self._qos_for("datawriter", spec.name),
                writer_listener, dds.StatusMask.PUBLICATION_MATCHED)
            logger.info("DDS unit %s: DataWriter on %r", self._dds.unit, spec.name)
        if spec.subscribes:
            reader = dds.DataReader(
                participant.implicit_subscriber, topic, self._qos_for("datareader", spec.name),
                reader_listener, dds.StatusMask.SUBSCRIPTION_MATCHED)
            self._readers[spec.name] = reader
            self._read_tasks.append(self._track(self._read_loop(spec, reader)))
            logger.info("DDS unit %s: DataReader on %r", self._dds.unit, spec.name)

    async def _read_loop(self, spec: TopicSpec, reader: Any) -> None:
        """
        Feed every inbound sample on `spec` into `_dispatch_incoming`, keyed by
        topic and tagged with its sender. `take_data_async` yields valid samples
        only, and its waitset dispatcher is created on first use, which must
        happen on the shared loop thread.
        """
        try:
            async for sample in reader.take_data_async():
                try:
                    # The topic's one route is keyed by its first publisher (see `_resolve_route`).
                    self._dispatch_incoming(None if self._is_idl else spec.publishers[0], spec.name, sample)
                except Exception:
                    # One bad sample must not stop the topic.
                    logger.exception("DDS topic %s: dropping a sample that could not be routed", spec.name)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("DDS read loop failed for topic %s", spec.name)

    async def _do_send(self, unit_name: UnitName | None, sample: Any, opcode: MessageKey) -> None:
        """Publish one sample on topic `opcode`, to every subscriber."""
        writer = self._writers.get(opcode)
        if writer is None:
            raise ConnectionError(f"topic {opcode!r} has no DataWriter yet: start() the connection first")
        writer.write(sample)

    async def _do_disconnect_unit(self, unit_name: str) -> None:
        """
        Nothing to close for one unit.

        A DDS reader/writer belongs to a TOPIC and serves every unit speaking
        it, so closing entities here would cut off the other units too. Echo is
        refused on DDS configs, so nothing triggers this in practice.
        """
        logger.debug(
            "DDS unit %s marked disconnected; topic entities are shared and stay open", unit_name)

    async def _close_entities(self) -> None:
        """
        Stop the read loops, THEN close the participant: cancelling a loop is what
        detaches its ReadCondition from `rti.asyncio`'s process-wide WaitSet, and
        closing the reader first would leave that WaitSet holding a dead entity's
        condition. `participant.close()` then closes everything else.
        """
        tasks, self._read_tasks = self._read_tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        participant, self._participant = self._participant, None
        if participant is not None:
            participant.close()
        self._writers.clear()
        self._readers.clear()

    async def _do_stop(self) -> None:
        global _live_connections
        writers, readers = len(self._writers), len(self._readers)
        await self._close_entities()
        logger.info(
            "DDS unit %s left domain %d (%d writer(s), %d reader(s) closed)",
            self._dds.unit, self._dds.domain_id, writers, readers)
        if self._counted_live:
            self._counted_live = False
            _live_connections = max(0, _live_connections - 1)
            if _live_connections == 0:
                # Shared with every other DdsConnection in this process, so only
                # the last one may tear it down.
                await rti_asyncio.close()
