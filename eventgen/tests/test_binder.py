"""
What the loader and binder refuse, and why each refusal earns its place.

Most of these are faults present in the configuration this project started from.
They would each have failed at run time, one message at a time, several frames from
the file that caused them -- so every one of them is a load error here instead.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from eventgen.core_gateway.registry import LinkMessages
from eventgen.core_gateway.link import Peer
from eventgen.errors import ConfigError
from eventgen.usecase.binder import Binder
from eventgen.usecase.loader import load_use_case

from .conftest import DTU_UNIT, TIFUL_UNIT


@pytest.fixture()
def peer(tiful_interface) -> Peer:
    """The DTU peer as Tiful sees it: we send as 0x01, DTU sends as 0x02."""
    return Peer(name="DTU", unit_code=DTU_UNIT, namespaces=tiful_interface.namespaces,
                messages=LinkMessages("DTU", TIFUL_UNIT, DTU_UNIT,
                                      tiful_interface))


def bind(peer: Peer, tmp_path: Path, xml: str, globals_=None) -> list[str]:
    """Bind one use case and return the messages of every fault found."""
    path = tmp_path / "Case.xml"
    path.write_text(xml.strip(), encoding="utf-8")
    binder = Binder(peer, globals_ or {})
    try:
        binder.bind(load_use_case(path))
    except ConfigError as immediate:
        return [str(immediate)]
    return [str(error) for error in binder.errors]


def case(body: str, variables: str = "", trigger: str = '<Trigger manual="true"/>') -> str:
    return f"""
<UseCase name="Case">
    {trigger}
    <VariablesDefinition>{variables}</VariablesDefinition>
    <Sequence>{body}</Sequence>
</UseCase>
"""


""" The faults in the original sample configuration """
def test_a_field_the_icd_does_not_have_is_named_with_the_ones_it_does(peer, tmp_path):
    """Every use case in the sample set addressed `status` on `GeneralFlag`. The ICD
    calls it `value`, so all of them would have failed at run time."""
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload><status value="1"/></Payload></Send>'))

    assert len(errors) == 1
    assert "GeneralFlag has no such field" in errors[0]
    assert "Flag, value" in errors[0]


def test_a_message_the_icd_never_registers_is_refused(peer, tmp_path):
    """`Status.xml` sent `unitStatus` at 0x0067, which is not a route on either unit."""
    errors = bind(peer, tmp_path, case('<Send message="unitStatus"/>'))

    assert any("no message named 'unitStatus'" in error for error in errors)
    assert any("GeneralFlag" in error for error in errors)      # what does exist


def test_naming_a_message_in_the_wrong_direction_is_refused(peer, tmp_path):
    """`SetGeneralFlag` is something DTU sends us, not something we send."""
    errors = bind(peer, tmp_path, case('<Send message="SetGeneralFlag"/>'))

    assert any("can send" in error for error in errors)


def test_one_opcode_resolves_both_ways_by_direction(peer, tmp_path):
    """The other half of the same rule: 0x0012 carries GeneralFlag outbound and
    SetGeneralFlag inbound, and both are legal in their own direction."""
    assert bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload><value value="1"/></Payload></Send>'
        '<Receive message="SetGeneralFlag"><value set="local.x"/></Receive>',
        variables='<Variable name="x" type="int"/>')) == []


""" Variables """
def test_an_undeclared_local_is_refused(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '<value value="local.nope"/></Payload></Send>'))

    assert any("local.nope: not in <VariablesDefinition>" in e for e in errors)


def test_an_undeclared_global_is_refused(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '<value value="global.nope"/></Payload></Send>'))

    assert any("global.nope: not in GlobalRegistry.xml" in e for e in errors)


def test_a_declared_global_is_accepted(peer, tmp_path):
    assert bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '<value value="global.unitStatus"/></Payload></Send>'),
        globals_={"unitStatus": 1}) == []


def test_trigger_scope_needs_a_triggering_message(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Log text="${trigger.Flag}"/>'))

    assert any("has no triggering message" in e for e in errors)


def test_trigger_scope_is_checked_against_the_triggering_layout(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Log text="${trigger.nope}"/>',
        trigger='<Trigger message="GetGeneralFlag"/>'))

    assert any("GetGeneralFlag has no such field" in e for e in errors)


""" Enums, arrays and operators """
def test_a_value_that_names_no_enum_member_is_refused(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '<Flag value="PURPLE"/></Payload></Send>'))

    assert any("not a member of E_Flag" in e and "OFF, INITIALIZING, ON" in e
               for e in errors)


def test_a_numeric_enum_value_is_converted_to_its_member_name(peer, tmp_path):
    """`to_dict()` spells enums as names, so 2 has to become "ON" to ever compare."""
    path = tmp_path / "Case.xml"
    path.write_text(case(
        '<Receive message="SetGeneralFlag"><Flag match="2"/></Receive>').strip(),
        encoding="utf-8")
    binder = Binder(peer, {})

    bound = binder.bind(load_use_case(path))

    assert binder.errors == []
    assert bound.sequence[0].fields[0].match.value == "ON"


def test_nothing_inside_an_array_can_be_addressed(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="ArrayOfAreas"><Payload>'
        '<Field name="Areas.fr" value="1"/></Payload></Send>'))

    assert any("'Areas' is an array" in e for e in errors)


def test_ordering_an_enum_is_refused_where_it_is_written(peer, tmp_path):
    """`>=` on an enum compares a member name to a number and is never true."""
    errors = bind(peer, tmp_path, case(
        '<If expression="trigger.Flag >= 1"><Then/></If>',
        trigger='<Trigger message="GetGeneralFlag"/>'))

    assert any("is never true" in e for e in errors)


""" Attribute misuse """
def test_a_payload_field_may_not_assert_or_bind(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '<value set="local.x"/></Payload></Send>',
        variables='<Variable name="x" type="int"/>'))

    assert any("only takes value=" in e for e in errors)


def test_a_received_field_may_not_assign(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Receive message="SetGeneralFlag"><value value="1"/></Receive>'))

    assert any("value= assigns, which a received message cannot" in e for e in errors)


def test_a_field_element_with_no_attribute_is_refused(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload><value/></Payload></Send>'))

    assert any("says nothing" in e for e in errors)


""" Structure """
def test_a_use_case_with_no_trigger_is_refused(peer, tmp_path):
    path = tmp_path / "Case.xml"
    path.write_text("<UseCase name='x'><Sequence/></UseCase>", encoding="utf-8")

    with pytest.raises(ConfigError, match="no <Trigger>"):
        load_use_case(path)


def test_a_trigger_naming_two_kinds_is_refused(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        "", trigger='<Trigger message="GetGeneralFlag" onConnect="true"/>'))

    assert any("must name exactly one" in e for e in errors)


def test_an_unknown_action_element_names_the_known_ones(peer, tmp_path):
    errors = bind(peer, tmp_path, case('<Blork/>'))

    assert any("<Blork> is not an action" in e and "Send" in e for e in errors)


""" Every fault at once, not just the first """
def test_all_faults_in_one_file_are_collected(peer, tmp_path):
    errors = bind(peer, tmp_path, case(
        '<Send message="GeneralFlag"><Payload>'
        '  <status value="1"/>'
        '  <Flag value="PURPLE"/>'
        '</Payload></Send>'
        '<Send message="alsoNotAMessage"/>'))

    assert len(errors) >= 3, errors
