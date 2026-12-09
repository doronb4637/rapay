"""
Building an encodable message from a `<Payload>`, and the three things IRS
cannot decide for us.

Every expectation here was checked against the real encoder, not read off a
docstring -- `core`'s IRS layer has produced several surprises that looked
plausible-but-wrong on paper, one of which is asserted below.
"""
from __future__ import annotations

import pytest

from eventgen.core_gateway.payloads import build_message
from eventgen.core_gateway.registry import LinkMessages
from eventgen.core_gateway.schema import message_targets

from .conftest import DTU_UNIT, TIFUL_UNIT


@pytest.fixture()
def tiful(tiful_namespace: str) -> LinkMessages:
    return LinkMessages("DTU", TIFUL_UNIT, DTU_UNIT, [tiful_namespace])


def test_an_enum_accepts_its_member_name(tiful):
    route = tiful.send.resolve("GeneralFlag")

    message = build_message(route, {"Flag": "ON", "value": 3})

    assert message.to_bytes() == b"\x02\x03"
    assert message.to_dict() == {"Flag": "ON", "value": 3}


def test_an_enum_accepts_its_numeric_value_too(tiful):
    route = tiful.send.resolve("GeneralFlag")

    assert build_message(route, {"Flag": 2, "value": 0}).to_dict()["Flag"] == "ON"


def test_the_constructor_path_is_the_one_that_does_not_work(tiful):
    """Pinned deliberately. `Message(Flag="ON")` stores the STRING and only fails
    inside `struct.pack`, four frames from the mistake -- which is why nothing here
    ever builds a message that way. If this ever starts passing, IRS changed."""
    route = tiful.send.resolve("GeneralFlag")

    with pytest.raises(Exception):
        route.message_class(Flag="ON", value=0).to_bytes()


def test_an_omitted_field_is_filled_not_rejected(tiful):
    route = tiful.send.resolve("GeneralFlag")

    assert build_message(route, {}).to_dict() == {"Flag": "OFF", "value": 0}


def test_a_blank_is_treated_as_absent(tiful):
    """An XML author writing value="" means "leave it", not "pack an empty string"."""
    route = tiful.send.resolve("GeneralFlag")

    assert build_message(route, {"Flag": "", "value": ""}).to_bytes() == b"\x00\x00"


""" Arrays -- the two rules IRS cannot apply for us """
def test_a_counted_arrays_length_is_derived_from_the_list(tiful):
    """`ArrayField.to_bytes` never writes the count, and a disagreement is silent
    wire corruption rather than an error."""
    route = tiful.send.resolve("ArrayOfAreas")

    message = build_message(route, {"Len": 99, "Areas": [{"fr": "TRUE"}, {}, {}]})

    assert message.to_dict()["Len"] == 3        # 99 discarded, list wins
    assert len(message.to_dict()["Areas"]) == 3


def test_an_omitted_counted_array_counts_zero(tiful):
    route = tiful.send.resolve("ArrayOfAreas")

    assert build_message(route, {}).to_dict()["Len"] == 0


def test_a_fixed_array_is_padded_and_truncated(tiful):
    """`StructMessage.datas` is `[Data, 9]`; core rejects any other length."""
    route = tiful.send.resolve("StructMessage")

    short = build_message(route, {"datas": [{"num1": 1}]})
    long = build_message(route, {"datas": [{"num1": n} for n in range(20)]})

    assert len(short.to_dict()["datas"]) == 9
    assert len(long.to_dict()["datas"]) == 9
    assert len(short.to_bytes()) == len(long.to_bytes())    # same frame either way
    assert short.to_dict()["datas"][0]["num1"] == 1
    assert long.to_dict()["datas"][8]["num1"] == 8          # truncated, not sampled


def test_a_padded_element_is_a_fresh_instance_not_a_shared_one(tiful):
    """A fixed array filled with N references to one object is a process-wide bug:
    editing one element would change every message of that type built afterwards."""
    route = tiful.send.resolve("StructMessage")

    message = build_message(route, {"datas": [{"num1": 7}]})
    rows = message.to_dict()["datas"]

    assert rows[0]["num1"] == 7
    assert rows[1]["num1"] == 0        # not 7


""" Bitfields """
def test_bitfield_bits_are_set_by_name(tiful):
    route = tiful.send.resolve("ArrayOfAreas")

    message = build_message(route, {"Areas": [{"fr": "TRUE", "bl": "TEST"}]})
    area = message.to_dict()["Areas"][0]

    assert area == {"fr": "TRUE", "fl": "FALSE", "br": "FALSE", "bl": "TEST"}


""" What the sample config gets wrong, stated as a test """
def test_generalflag_has_no_status_field(tiful):
    """Every use case in the shipped sample config reads or writes `status` on this
    message. The ICD calls it `value`, so all of them would fail at run time --
    which is what the loader's field validation exists to catch at load instead."""
    route = tiful.send.resolve("GeneralFlag")

    assert set(message_targets(route.message_class)) == {"Flag", "value"}
