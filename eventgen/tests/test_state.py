"""
The unit's state as a host sees it: typed writes from outside, and a callback for
every change, whichever thread made it.
"""
from __future__ import annotations

import pytest

from eventgen.engine.state import GlobalRegistry


@pytest.fixture()
def registry() -> GlobalRegistry:
    return GlobalRegistry(
        {"mode": "STANDBY", "azimuth": 0.0, "count": 0, "fault": False,
         "label": "radar", "flagStatus": {"ON": 2}},
        {"mode": "enum", "azimuth": "float", "count": "int", "fault": "bool",
         "label": "string", "flagStatus": "dict"})


def test_a_value_of_the_declared_type_is_set(registry):
    registry.set_external("mode", "SCAN")
    registry.set_external("fault", True)
    registry.set_external("label", "spare")

    assert (registry.get("mode"), registry.get("fault"), registry.get("label")) == \
        ("SCAN", True, "spare")


def test_an_int_is_accepted_for_a_float_and_stored_as_one(registry):
    registry.set_external("azimuth", 90)

    assert registry.get("azimuth") == 90.0 and isinstance(registry.get("azimuth"), float)


@pytest.mark.parametrize("name, value", [
    ("count", "5"),          # text from a UI field is not a number yet
    ("count", True),         # bool is an int subclass; a toggle on a number is a bug
    ("azimuth", False),
    ("fault", 1),
    ("label", 3),
])
def test_a_value_of_the_wrong_type_is_refused(registry, name, value):
    with pytest.raises(TypeError, match=f"global.{name} is declared"):
        registry.set_external(name, value)


def test_an_undeclared_name_is_refused_with_the_declared_ones(registry):
    with pytest.raises(KeyError, match="declared: azimuth, count"):
        registry.set_external("azimth", 1.0)


def test_a_dict_variable_has_no_single_value_to_set(registry):
    with pytest.raises(TypeError, match="only int, float, bool, string, enum and struct"):
        registry.set_external("flagStatus", {"ON": 1})


def test_every_change_is_reported_whoever_made_it(registry):
    changes: list = []
    registry.on_change = lambda name, value: changes.append((name, value))

    registry.set_external("count", 3)          # a host
    registry.set("mode", "SCAN")               # a use case's <Set>
    registry.set_in("flagStatus", "OFF", 0)    # a use case's <Set target="...[key]">

    assert changes == [("count", 3), ("mode", "SCAN"), ("flagStatus", {"ON": 2, "OFF": 0})]


def test_a_reported_dict_is_a_copy(registry):
    """A listener keeping the dict must not see it change under it later."""
    changes: list = []
    registry.on_change = lambda name, value: changes.append(value)

    registry.set_in("flagStatus", "OFF", 0)
    registry.set_in("flagStatus", "OFF", 1)

    assert changes[0] == {"ON": 2, "OFF": 0}


def test_an_enum_must_be_one_of_its_icd_members(registry):
    registry.enums["mode"] = "E_Mode"
    registry.choices["mode"] = ("STANDBY", "SCAN")

    registry.set_external("mode", "SCAN")
    with pytest.raises(ValueError, match="'SCN' is not a member of E_Mode -- has STANDBY, SCAN"):
        registry.set_external("mode", "SCN")
    with pytest.raises(TypeError, match="declared enum"):
        registry.set_external("mode", 1)       # numbers never equal a decoded member name
