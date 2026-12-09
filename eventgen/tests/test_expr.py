"""
Value references and conditions: what parses, what resolves, and what is refused.

The refusals matter most. A scope typo silently becoming a literal string is the
failure the whole reference/literal distinction exists to prevent, and `eval()`
would have made every use case file arbitrary code in the simulator's process.
"""
from __future__ import annotations

import pytest

from eventgen.engine.state import GlobalRegistry, Scopes
from eventgen.errors import ConfigError, RunError
from eventgen.usecase.expr import (
    Literal, Reference, interpolate, parse_expression, parse_value, references_in,
)


@pytest.fixture()
def scopes() -> Scopes:
    return Scopes(
        GlobalRegistry({"unitStatus": 1,
                        "flagStatus": {"alert": 0, "system": 1, "critical": 2}}),
        {"changedFlag": "alert", "count": 3},
    )


""" Telling a reference from a literal """
def test_a_scoped_prefix_makes_a_reference():
    assert parse_value("local.changedFlag") == Reference("local", ("changedFlag",))
    assert parse_value("global.unitStatus") == Reference("global", ("unitStatus",))


def test_anything_unscoped_is_a_literal():
    assert parse_value("alert") == Literal("alert")
    assert parse_value("1") == Literal("1")
    assert parse_value("") == Literal("")


def test_a_dotted_name_that_is_not_a_scope_is_refused_not_silently_literal():
    """`locl.changedFlag` would otherwise compare against the literal string and
    never match anything, for the life of the run."""
    with pytest.raises(ConfigError) as caught:
        parse_value("locl.changedFlag")

    message = str(caught.value)
    assert "scope 'locl', which does not exist" in message
    assert "local, global, trigger" in message          # what does exist


def test_quoting_forces_the_literal_reading():
    """The escape hatch for the refusal above, and for a value with spaces."""
    assert parse_value("'locl.changedFlag'") == Literal("locl.changedFlag")
    assert parse_value('"two words"') == Literal("two words")


def test_a_quoted_scope_is_text_not_a_reference():
    assert parse_value("'local.changedFlag'") == Literal("local.changedFlag")


""" Resolution """
def test_a_reference_resolves_from_its_scope(scopes):
    assert parse_value("local.changedFlag").resolve(scopes) == "alert"
    assert parse_value("global.unitStatus").resolve(scopes) == 1


def test_a_subscript_indexes_a_dict_variable(scopes):
    """`global.flagStatus[local.RequestedFlag]` is in the real sample config."""
    reference = parse_value("global.flagStatus[local.changedFlag]")

    assert reference.resolve(scopes) == 0
    assert str(reference) == "global.flagStatus[local.changedFlag]"


def test_a_literal_subscript_works_too(scopes):
    assert parse_value("global.flagStatus[system]").resolve(scopes) == 1


def test_an_unknown_local_fails_loudly_at_run_time(scopes):
    with pytest.raises(RunError, match="no local variable named 'missing'"):
        parse_value("local.missing").resolve(scopes)


def test_an_unknown_key_lists_the_real_ones(scopes):
    with pytest.raises(RunError, match=r"has \['alert', 'critical', 'system'\]"):
        parse_value("global.flagStatus[nope]").resolve(scopes)


""" Expressions """
@pytest.mark.parametrize("text,expected", [
    ("local.count >= 1", True),
    ("local.count > 3", False),
    ("local.count == 3", True),
    ("local.changedFlag == alert", True),
    ("local.changedFlag != alert", False),
    ("global.unitStatus < 5", True),
    ("global.flagStatus[system] == 1", True),
])
def test_comparisons(text, expected, scopes):
    assert parse_expression(text).evaluate(scopes) is expected


@pytest.mark.parametrize("text,expected", [
    ("local.count == 3 and global.unitStatus == 1", True),
    ("local.count == 9 and global.unitStatus == 1", False),
    ("local.count == 9 or global.unitStatus == 1", True),
    ("not local.count == 9", True),
    ("(local.count == 9 or global.unitStatus == 1) and local.count > 0", True),
])
def test_boolean_combinations(text, expected, scopes):
    assert parse_expression(text).evaluate(scopes) is expected


def test_a_quoted_literal_keeps_its_spaces(scopes):
    scopes.locals["label"] = "two words"

    assert parse_expression('local.label == "two words"').evaluate(scopes) is True


def test_hex_numbers_parse(scopes):
    scopes.locals["code"] = 18

    assert parse_expression("local.code == 0x12").evaluate(scopes) is True


""" Refusals -- all at parse time, before anything runs """
@pytest.mark.parametrize("text", [
    "",
    "local.count",                       # no operator
    "local.count =~ 1",                  # not an operator we have
    "local.count >",                     # ends early
    "(local.count == 1",                 # unclosed paren
    "__import__('os').system('x') == 1", # the reason this is not eval()
    "local.count == 1)",                 # trailing junk
])
def test_malformed_expressions_are_config_errors(text):
    with pytest.raises(ConfigError):
        parse_expression(text)


def test_an_unsupported_operator_names_the_ones_that_exist():
    with pytest.raises(ConfigError, match="known: !=, <, <=, ==, >, >="):
        parse_expression("local.count =~ 1")


def test_ordering_a_string_against_a_number_is_false_not_a_crash(scopes):
    """Enum values arrive as member-name strings; `>=` on one must not raise on a
    core executor thread. The loader rejects this at load -- this is the backstop."""
    assert parse_expression("local.changedFlag >= 1").evaluate(scopes) is False


""" Interpolation, for <Log> """
def test_text_interpolation(scopes):
    assert interpolate("flag=${local.changedFlag} status=${global.unitStatus}",
                       scopes) == "flag=alert status=1"


def test_interpolation_references_are_discoverable_for_validation():
    found = references_in("a=${local.x} b=${global.y} c=plain")

    assert [str(reference) for reference in found] == ["local.x", "global.y"]
