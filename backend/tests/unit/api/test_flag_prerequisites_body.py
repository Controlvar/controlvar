"""The body of ``PUT /feature-flags/{id}/prerequisites`` and the checks on
each entry (#2014), with no database.

* The body: at most ten entries, by the schema itself (the graph check does
  not count them); each entry exactly one of ``{"key", "is": "on"}`` and
  ``{"key", "value"}``; a flag key's characters; nothing else.
* Each entry against its flag (``entry_errors``): listed twice, no such flag,
  the flag itself; a boolean flag only ``is: "on"``; a value of the flag's
  type, never its off value, and one it serves while on somewhere: its on
  value, a split's value or a rule's own value, in any environment.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.app.api.v1.endpoints.flag_prerequisites import (
    NOT_A_KEY,
    ONE_OF,
    FlagPrerequisitesUpdate,
)
from backend.app.core.flag_prerequisites import MAX_PREREQUISITES, ON, VALUE
from backend.app.services import flag_prerequisite_writes as writes
from backend.app.services.flag_prerequisite_writes import SentPrerequisite

pytestmark = [pytest.mark.unit]


def _errors(body):
    with pytest.raises(ValidationError) as refused:
        FlagPrerequisitesUpdate.model_validate(body)
    return [(e["loc"], e["type"], e["msg"]) for e in refused.value.errors()]


# --- the body -----------------------------------------------------------------


def test_ten_entries_are_the_most_the_body_takes():
    ten = [{"key": f"k{i}", "is": "on"} for i in range(MAX_PREREQUISITES)]
    assert (
        len(
            FlagPrerequisitesUpdate.model_validate({"prerequisites": ten}).prerequisites
        )
        == 10
    )
    eleven = ten + [{"key": "k10", "is": "on"}]
    assert [e[:2] for e in _errors({"prerequisites": eleven})] == [
        (("prerequisites",), "too_long")
    ]


@pytest.mark.parametrize(
    "entry",
    [{"key": "a", "is": "on", "value": "x"}, {"key": "a"}],
    ids=["both", "neither"],
)
def test_an_entry_is_exactly_one_of_is_and_value(entry):
    errors = _errors({"prerequisites": [entry]})
    assert len(errors) == 1
    assert errors[0][0] == ("prerequisites", 0)
    assert ONE_OF in errors[0][2]


@pytest.mark.parametrize("sent", [None, "off", "true", True])
def test_is_takes_only_on(sent):
    errors = _errors({"prerequisites": [{"key": "a", "is": sent}]})
    assert [e[:2] for e in errors] == [(("prerequisites", 0, "is"), "literal_error")]


def test_a_value_entry_and_an_on_entry_are_told_apart():
    body = FlagPrerequisitesUpdate.model_validate(
        {"prerequisites": [{"key": "a", "is": "on"}, {"key": "b", "value": None}]}
    )
    first, second = body.prerequisites
    assert "is_" in first.model_fields_set and "value" not in first.model_fields_set
    assert "value" in second.model_fields_set and "is_" not in second.model_fields_set


@pytest.mark.parametrize("key", ["A", "a b", "-a", "a\n", "a\u0000", "a\ud800", ""])
def test_a_key_is_a_flag_key(key):
    """Refused at the key, before any query: an empty key and an unpaired
    surrogate by the string's own checks, the rest by a flag key's."""
    errors = _errors({"prerequisites": [{"key": key, "is": "on"}]})
    assert [e[0] for e in errors] == [("prerequisites", 0, "key")]
    assert key in ("", "a\ud800") or NOT_A_KEY in errors[0][2]


@pytest.mark.parametrize(
    "body",
    [
        {"prerequisites": [], "environment": "staging"},
        {"prerequisites": [{"key": "a", "is": "on", "environment": "staging"}]},
        {"prerequisites": [{"key": "a", "is_": "on"}]},
        {},
    ],
)
def test_nothing_else_is_taken(body):
    assert _errors(body)


# --- each entry against its flag ----------------------------------------------


def _flag(key, value_type="boolean", on=None, off=None, split=None, rules=None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        key=key,
        status="ACTIVE",
        value_type=value_type,
        on_value=on,
        off_value=off,
        split=split,
        targeting_rules=rules,
        rollout_percentage=100,
    )


def _side_row(flag, environment, split=None, rules=None):
    return SimpleNamespace(
        feature_flag_id=flag.id,
        environment=environment,
        is_active=True,
        rollout_percentage=100,
        targeting_rules=rules,
        split=split,
    )


DEPENDENT = _flag("dependent")
GATE = _flag("gate")
PLAN = _flag("plan", "string", on="pro", off="free")
TARGETS = {flag.key: flag for flag in (DEPENDENT, GATE, PLAN)}


def _check(*sent, targets=TARGETS, side_rows=None):
    return writes.entry_errors(DEPENDENT, list(sent), targets, side_rows or {})


def test_keys_are_checked_in_order_each_at_its_place():
    assert _check(
        SentPrerequisite("gate", ON),
        SentPrerequisite("gate", ON),
        SentPrerequisite("nobody", ON),
        SentPrerequisite("dependent", ON),
    ) == [
        (("prerequisites", 1, "key"), "listed_twice", writes.LISTED_TWICE),
        (("prerequisites", 2, "key"), "unknown_flag", writes.NO_SUCH_FLAG),
        (("prerequisites", 3, "key"), "prerequisite_itself", writes.ITSELF_REFUSED),
    ]


def test_no_sentence_repeats_a_key():
    sentences = [
        writes.LISTED_TWICE,
        writes.NO_SUCH_FLAG,
        writes.ITSELF_REFUSED,
        writes.BOOLEAN_TAKES_ON,
        writes.OFF_VALUE_REFUSED,
        writes.NOT_SERVED,
    ]
    for sentence in sentences:
        assert "gate" not in sentence and "plan" not in sentence


@pytest.mark.regression
def test_a_boolean_flag_takes_only_on():
    assert _check(SentPrerequisite("gate", VALUE, True)) == [
        (("prerequisites", 0, "value"), "boolean_prerequisite", writes.BOOLEAN_TAKES_ON)
    ]
    assert _check(SentPrerequisite("gate", ON)) == []


@pytest.mark.regression
def test_the_off_value_is_never_accepted():
    """A flag that is off serves its off value: requiring it would turn the
    dependent on whenever the required flag is off."""
    assert _check(SentPrerequisite("plan", VALUE, "free")) == [
        (("prerequisites", 0, "value"), "off_value", writes.OFF_VALUE_REFUSED)
    ]


def test_a_value_of_another_type_is_refused_with_the_value_rules():
    ((place, kind, message),) = _check(SentPrerequisite("plan", VALUE, 3))
    assert place == ("prerequisites", 0, "value")
    assert kind == "value_type_mismatch"
    assert message == "value must be a string, because value_type is string"


def test_a_value_it_does_not_serve_is_refused():
    assert _check(SentPrerequisite("plan", VALUE, "enterprise")) == [
        (("prerequisites", 0, "value"), "value_not_served", writes.NOT_SERVED)
    ]


def test_its_on_value_a_split_value_and_a_rule_value_in_any_environment_are_served():
    plan = _flag(
        "plan",
        "string",
        on="pro",
        off="free",
        rules={"value": "vip", "groups": [{"conditions": []}]},
    )
    staging = _side_row(
        plan,
        "staging",
        split=[
            {"value": "team", "weight": 50},
            {"value": "solo", "weight": 25},
            {"value": "pro", "weight": 25},
        ],
    )
    development = _side_row(
        plan, "development", rules={"rules": [{"id": "r", "value": "beta"}]}
    )
    targets = {**TARGETS, "plan": plan}
    side_rows = {plan.id: [staging, development]}
    for value in ("pro", "vip", "team", "solo", "beta"):
        assert (
            _check(
                SentPrerequisite("plan", VALUE, value),
                targets=targets,
                side_rows=side_rows,
            )
            == []
        ), value
    assert _check(
        SentPrerequisite("plan", VALUE, "enterprise"),
        targets=targets,
        side_rows=side_rows,
    ) == [(("prerequisites", 0, "value"), "value_not_served", writes.NOT_SERVED)]


def test_a_number_value_is_compared_as_a_number():
    level = _flag("level", "number", on=3, off=0)
    targets = {**TARGETS, "level": level}
    assert _check(SentPrerequisite("level", VALUE, 3.0), targets=targets) == []
    assert _check(SentPrerequisite("level", VALUE, 0.0), targets=targets)[0][1] == (
        "off_value"
    )


def test_the_dashboard_does_not_show_prerequisites_yet():
    """No dashboard source names the routes; the generated OpenAPI fixture
    under ``src/tests/fixtures`` is the only file that does. The page that
    shows them removes this test and the limitations row it holds."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[4] / "frontend" / "src"
    if not src.is_dir():
        pytest.skip("this tree has no frontend/src")
    fixtures = src / "tests" / "fixtures"
    callers = sorted(
        str(path.relative_to(src))
        for path in src.rglob("*")
        if path.is_file()
        and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".json"}
        and fixtures not in path.parents
        and "/prerequisites" in path.read_text(encoding="utf-8", errors="replace")
    )
    assert callers == []
