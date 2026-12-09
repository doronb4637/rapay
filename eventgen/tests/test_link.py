"""
`LinkSpec` / `Link` against real config and, at the end, real loopback sockets.

The last test is stage 0's whole point: one `handle_on_receive` per `(peer, opcode)`
for every route the peer can send, installed before `start()`, with nothing else
touching core. If that registers without a `RouteTable` RuntimeError and messages
arrive, the dispatcher design is buildable.
"""
from __future__ import annotations

import socket
import threading

import pytest

from eventgen.core_gateway import bootstrap
from eventgen.core_gateway.link import Link, LinkSpec
from eventgen.errors import ConfigError

from core.connections import ConnectionManager

from .conftest import DTU_UNIT, TIFUL_UNIT

#: An absolute path, so the loader's own path handling is what is under test here
#: rather than whatever directory pytest happened to start in.
TIFUL_PY = str(bootstrap.CORE_ROOT / "IRS" / "Structures" / "Tiful" / "tiful_to_dtu.py")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def tiful_config(port: int, side: str = "server") -> dict:
    """Tiful (0x01) talking to DTU (0x02)."""
    return {
        "protocol": "tcp", "side": side,
        "ip": "127.0.0.1", "local_ip": "127.0.0.1",
        "unitCode": TIFUL_UNIT,
        "connections": {"DTU": {"port": port, "unitCode": DTU_UNIT,
                                "Structures": [TIFUL_PY]}},
    }


def dtu_config(port: int, side: str = "client") -> dict:
    """The same link seen from the other end: DTU (0x02) talking to Tiful (0x01)."""
    return {
        "protocol": "tcp", "side": side,
        "ip": "127.0.0.1", "local_ip": "127.0.0.1",
        "unitCode": DTU_UNIT,
        "connections": {"Tiful": {"port": port, "unitCode": TIFUL_UNIT,
                                  "Structures": [TIFUL_PY]}},
    }


@pytest.fixture()
def manager():
    """Absolute teardown, so one failing test cannot leak a live socket."""
    mgr = ConnectionManager()
    try:
        yield mgr
    finally:
        mgr.shutdown_all(timeout=5)


""" Parsing, with no sockets involved """
def test_a_spec_builds_both_message_indexes_per_peer():
    spec = LinkSpec("Tiful", tiful_config(15100))
    dtu = spec.peer("DTU")

    assert spec.own_unit_code == TIFUL_UNIT
    assert dtu.unit_code == DTU_UNIT
    assert dtu.messages.send.resolve("GeneralFlag").op_code == 0x0012
    assert dtu.messages.receive.resolve("GetGeneralFlag").op_code == 0x0011


def test_the_peer_directory_must_name_a_configured_connection():
    """A `config/Tiful/DTU/` folder with no `connections["DTU"]` is the mistake
    this catches -- silently simulating nothing is the alternative."""
    spec = LinkSpec("Tiful", tiful_config(15100))

    with pytest.raises(ConfigError) as caught:
        spec.peer("Radar")

    assert "known: DTU" in str(caught.value)


def test_structures_are_scoped_to_the_peer_that_declared_them():
    spec = LinkSpec("Tiful", tiful_config(15100))

    assert spec.peer("DTU").namespaces        # not unscoped
    assert spec.peer("DTU").messages.send.namespaces == spec.peer("DTU").namespaces


def test_a_bad_connection_config_fails_as_a_ConfigError_not_a_ValueError():
    """Everything a load can reject has to arrive in one currency, so `validate`
    can collect them all rather than dying on the first."""
    broken = tiful_config(15100)
    del broken["unitCode"]

    with pytest.raises(ConfigError):
        LinkSpec("Tiful", broken)


def test_unresolvable_structures_name_the_config_that_asked_for_it():
    broken = tiful_config(15100)
    broken["connections"]["DTU"]["Structures"] = ["not/a/real/file.py"]

    with pytest.raises(ConfigError, match="could not load structures"):
        LinkSpec("Tiful", broken)


""" The real thing: two links over loopback """
@pytest.mark.slow
def test_every_route_registers_and_a_message_arrives(manager):
    port = free_port()
    server = Link("Tiful", tiful_config(port), manager)
    client = Link("DTU", dtu_config(port), manager)

    # One callback per route the peer may send -- eagerly, for EVERY route, so a
    # message nobody handles is visible rather than dropped silently by core.
    received: list[object] = []
    arrived = threading.Event()

    def remember(message):
        received.append(message)
        arrived.set()

    for route in server.peer("DTU").messages.receive.routes():
        server.unit.handle_on_receive(route.op_code, remember, unit_name="DTU")

    server.start()
    client.start()
    assert client.connected_peers(["Tiful"], timeout=5)

    # `from_dict(...).fill()`, never the constructor: `GetGeneralFlag(Flag="ON")`
    # stores the member-name STRING and only fails at `to_bytes`, four frames away
    # ("required argument is not an integer"). Verified, not inferred -- and it is
    # why `payloads.py` builds every message this way.
    outgoing = client.peer("Tiful").messages.send.resolve("GetGeneralFlag")
    client.unit.send_message(
        outgoing.message_class.from_dict({"Flag": "ON"}).fill(),
        outgoing.op_code, unit_name="Tiful")

    assert arrived.wait(timeout=5), "no message reached the eager handler"
    assert received[0].to_dict()["Flag"] == "ON"


@pytest.mark.slow
def test_installing_a_route_twice_is_refused_by_core(manager):
    """Why `handlers_installed` has to be tracked apart from `running`: a retry
    that re-registers is a 500 on the everyday start-client-before-server flow."""
    server = Link("Tiful", tiful_config(free_port()), manager)
    route = server.peer("DTU").messages.receive.routes()[0]

    server.unit.handle_on_receive(route.op_code, lambda _: None, unit_name="DTU")

    with pytest.raises(RuntimeError, match="already has an on-receive callback"):
        server.unit.handle_on_receive(route.op_code, lambda _: None, unit_name="DTU")


""" Transports eventgen does not support yet """
def test_a_dds_config_is_refused_at_load_with_the_reason():
    """Left to itself DDS produces "no message named 'X' ... known: (none
    registered)" for every step, which reads like a broken structures path rather
    than an unsupported transport."""
    dds = {
        "protocol": "dds", "side": "subscriber", "ip": "0.0.0.0",
        "unitCode": TIFUL_UNIT,
        "connections": {"DTU": {"port": 77, "unitCode": DTU_UNIT}},
        "topics": [{"topic": "T", "type": "Track", "direction": "subscribe"}],
    }

    with pytest.raises(ConfigError) as caught:
        LinkSpec("Tiful", dds)

    message = str(caught.value)
    assert "not supported yet" in message
    assert "tcp, udp or multicast" in message
