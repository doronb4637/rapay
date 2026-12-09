"""
Name -> route resolution, and the two ways it must refuse.

These are the cases that decide the shape of `<Send>` / `<Receive>`, which is why
they are written before the XML loader exists: a name is not a unique key, and a
name plus a direction usually is.
"""
from __future__ import annotations

import pytest

from eventgen.core_gateway.registry import Interface, LinkMessages, MessageIndex
from eventgen.errors import AmbiguousMessage, MessageNotFound

from .conftest import DTU_UNIT, TIFUL_UNIT


@pytest.fixture()
def tiful_to_dtu(tiful_interface) -> LinkMessages:
    """The link as TIFUL sees it: we are 0x01, the peer is 0x02."""
    return LinkMessages("DTU", TIFUL_UNIT, DTU_UNIT, tiful_interface)


""" One opcode, two directions -- the case a flat name->opcode map cannot express """
def test_one_opcode_carries_a_different_message_each_way(tiful_to_dtu):
    """`GeneralFlag` (unit 0x01) and `SetGeneralFlag` (unit 0x02) share 0x0012."""
    outbound = tiful_to_dtu.send.resolve("GeneralFlag")
    inbound = tiful_to_dtu.receive.resolve("SetGeneralFlag")

    assert outbound.op_code == inbound.op_code == 0x0012
    assert outbound.unit_code == TIFUL_UNIT
    assert inbound.unit_code == DTU_UNIT
    assert outbound.message_class is not inbound.message_class


def test_direction_is_load_bearing(tiful_to_dtu):
    """A message the peer sends is not resolvable as one we send, and vice versa."""
    with pytest.raises(MessageNotFound, match="can send"):
        tiful_to_dtu.send.resolve("SetGeneralFlag")
    with pytest.raises(MessageNotFound, match="can receive"):
        tiful_to_dtu.receive.resolve("GeneralFlag")


def test_message_names_are_case_insensitive(tiful_to_dtu):
    """The spec requires it; the sample config spells them four different ways."""
    for spelling in ("GeneralFlag", "generalflag", "GENERALFLAG", "  GeneralFlag  "):
        assert tiful_to_dtu.send.resolve(spelling).op_code == 0x0012


""" Ambiguity -- one name on two opcodes under one unit code """
@pytest.fixture()
def two_texts() -> Interface:
    """A link merging two structures files that each define a `Text` for unit 1,
    on opcodes 10 and 11. Each file is valid on its own; only the link is ambiguous."""
    first, second = type("Text", (), {}), type("Text", (), {})
    return Interface(("a.first", "b.second"), {(1, 0x000A): first, (1, 0x000B): second})


def test_a_name_on_two_opcodes_refuses_to_guess(two_texts):
    """Picking whichever dict insertion won is the silent-drift failure this whole
    module exists to prevent, so the name alone is not answerable."""
    index = MessageIndex(1, two_texts, "send", "Peer")

    with pytest.raises(AmbiguousMessage) as caught:
        index.resolve("Text")

    message = str(caught.value)
    assert "0x000A" in message and "0x000B" in message      # both candidates named
    assert 'opcode="0x000A"' in message                      # and how to fix it


def test_an_explicit_opcode_resolves_the_ambiguity(two_texts):
    index = MessageIndex(1, two_texts, "send", "Peer")

    assert index.resolve("Text", op_code=0x000B).op_code == 0x000B
    assert index.resolve("Text", op_code=0x000A).op_code == 0x000A


def test_an_explicit_opcode_the_name_does_not_have_is_refused(two_texts):
    index = MessageIndex(1, two_texts, "send", "Peer")

    with pytest.raises(MessageNotFound, match="not on opcode 0x00FF"):
        index.resolve("Text", op_code=0x00FF)


""" Unknown names fail at load, naming what IS available """
def test_unknown_name_lists_the_known_ones(tiful_to_dtu):
    with pytest.raises(MessageNotFound) as caught:
        tiful_to_dtu.send.resolve("unitStatus", source="Status.xml")

    message = str(caught.value)
    assert "Status.xml" in message           # where the mistake is
    assert "GeneralFlag" in message          # what could have been meant


def test_the_sample_configs_opcode_map_is_provably_wrong(tiful_to_dtu):
    """The drift that motivated deriving this index instead of hand-writing it.

    `OPCODE_MAP.xml` claims getGeneralFlag=0x0001; IRS registers `GetGeneralFlag`
    at 0x0011, and 0x0001 on our unit is `ArrayOfAreas` -- so the hand-written map
    does not merely miss, it collides with a real and different message.
    """
    assert tiful_to_dtu.receive.resolve("GetGeneralFlag").op_code == 0x0011
    assert tiful_to_dtu.send.by_opcode(0x0001).name == "ArrayOfAreas"


""" Introspection, for `show-routes` """
def test_routes_are_listed_in_opcode_order(tiful_to_dtu):
    op_codes = [route.op_code for route in tiful_to_dtu.send.routes()]

    assert op_codes == sorted(op_codes)
    assert 0x0012 in op_codes
