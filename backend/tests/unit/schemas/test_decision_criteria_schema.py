"""The request schema of ``decision_criteria`` and the verdict's reader agree
(#2598).

``backend/app/schemas/decision_criteria.py`` holds a request's criteria to
bounds it writes out, because it cannot import ``decision.py``, which reads
stored criteria with ``parse_criteria``. Here the two sets of bounds and keys
are held equal, and every value the schema takes is shown to be one the
reader reads: what a create or an update stores, the results can decide from
(the one bound that needs the lead metric is the route's, and it calls
``parse_criteria`` itself). The route's rule is checked too, without a
database: a bandit, and an absolute target above 1 for a conversion lead.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter, ValidationError

from backend.app.api.v1.endpoints import experiments as endpoint
from backend.app.schemas import decision_criteria as schema
from backend.app.schemas.experiment import ExperimentCreate, ExperimentUpdate
from backend.app.services import decision

pytestmark = [pytest.mark.unit]

#: Values the schema takes; each is read back by ``parse_criteria``.
TAKEN = [
    {},
    {"min_runtime_days": 0},
    {"min_runtime_days": 365},
    {"target_effect": None},
    {"target_effect": {"kind": "relative", "value": 1e-9}},
    {"target_effect": {"kind": "relative", "value": 10}},
    {"target_effect": {"kind": "absolute", "value": 1}},
    {"target_effect": {"kind": "absolute", "value": 1e9}, "min_runtime_days": 30},
]

#: Values the schema refuses, each with the error type at its place.
REFUSED = [
    ({"min_runtime_days": True}, "int_type"),
    ({"min_runtime_days": 7.0}, "int_type"),
    ({"min_runtime_days": "7"}, "int_type"),
    ({"min_runtime_days": -1}, "greater_than_equal"),
    ({"min_runtime_days": 366}, "less_than_equal"),
    ({"target_effect": {"kind": "relative", "value": True}}, "float_type"),
    ({"target_effect": {"kind": "relative", "value": "0.05"}}, "float_type"),
    ({"target_effect": {"kind": "relative", "value": float("nan")}}, "finite_number"),
    ({"target_effect": {"kind": "absolute", "value": float("inf")}}, "finite_number"),
    ({"target_effect": {"kind": "absolute", "value": float("-inf")}}, "finite_number"),
    ({"target_effect": {"kind": "relative", "value": 0}}, "greater_than"),
    ({"target_effect": {"kind": "relative", "value": -0.05}}, "greater_than"),
    ({"target_effect": {"kind": "relative", "value": 10.01}}, "less_than_equal"),
    ({"target_effect": {"kind": "absolute", "value": 1e9 + 1}}, "less_than_equal"),
    ({"target_effect": {"kind": "ratio", "value": 0.05}}, "literal_error"),
    ({"target_effect": {"kind": "relative"}}, "missing"),
    ({"target_effect": {"kind": "relative", "value": 0.05, "x": 1}}, "extra_forbidden"),
    ({"min_runtime_days": 7, "target": 0.05}, "extra_forbidden"),
    (True, "model_type"),
    ([], "model_type"),
]


def test_the_bounds_and_keys_are_the_readers():
    assert schema.MAX_RUNTIME_DAYS == decision.MAX_RUNTIME_DAYS
    assert schema.MAX_RELATIVE_TARGET == decision.MAX_RELATIVE_TARGET
    assert schema.MAX_ABSOLUTE_TARGET == decision.MAX_ABSOLUTE_TARGET
    assert (
        schema.MAX_ABSOLUTE_PROPORTION_TARGET == decision.MAX_ABSOLUTE_PROPORTION_TARGET
    )
    assert set(schema.DecisionCriteria.model_fields) == decision.CRITERIA_KEYS
    assert set(schema.TargetEffect.model_fields) == decision.TARGET_KEYS


def test_the_defaults_are_no_target_and_seven_days():
    assert schema.default_criteria() == {"target_effect": None, "min_runtime_days": 7}
    assert schema.DecisionCriteriaDefaults(
        **schema.default_criteria()
    ).model_dump() == (schema.default_criteria())


@pytest.mark.regression
@pytest.mark.parametrize("sent", TAKEN, ids=[str(t) for t in TAKEN])
def test_what_the_schema_takes_the_reader_reads(sent):
    """Through both requests, as the service stores it (every key, with its
    default): ``parse_criteria`` reads it back unchanged, with a conversion
    lead unless the target is absolute and above 1 (which the route allows
    only with a mean lead)."""
    for model in (ExperimentCreate, ExperimentUpdate):
        field = TypeAdapter(model.model_fields["decision_criteria"].annotation)
        stored = field.validate_python(sent).model_dump(mode="json")
        assert set(stored) == decision.CRITERIA_KEYS, model.__name__
        target = stored["target_effect"] or {}
        proportion = not (target.get("kind") == "absolute" and target["value"] > 1)
        parsed = decision.parse_criteria(stored, proportion_lead=proportion)
        assert parsed.as_dict() == stored, model.__name__


@pytest.mark.regression
@pytest.mark.parametrize(
    "sent, error_type", REFUSED, ids=[f"{s}-{t}" for s, t in REFUSED]
)
def test_what_the_schema_refuses_answers_422_inside_the_criteria(sent, error_type):
    for model in (ExperimentCreate, ExperimentUpdate):
        with pytest.raises(ValidationError) as raised:
            model.model_validate({"decision_criteria": sent})
        found = [
            e["type"]
            for e in raised.value.errors()
            if e["loc"][:1] == ("decision_criteria",)
        ]
        assert found == [error_type], (model.__name__, raised.value.errors())


def _metric(metric_type: str, name: str = "Lead", primary: bool = True):
    return SimpleNamespace(name=name, metric_type=metric_type, is_primary=primary)


ABSOLUTE = {"target_effect": {"kind": "absolute", "value": 1.5}, "min_runtime_days": 7}


@pytest.mark.regression
@pytest.mark.parametrize("bandit", ["ucb1", "thompson_sampling", "epsilon_greedy"])
def test_the_route_refuses_criteria_on_a_bandit(bandit):
    assert (
        endpoint._criteria_problem(dict(schema.default_criteria()), bandit, [])
        == endpoint.DECISION_CRITERIA_ON_BANDIT
    )
    for fixed in ("fixed", None):
        assert endpoint._criteria_problem(schema.default_criteria(), fixed, []) is None


@pytest.mark.regression
def test_the_route_holds_an_absolute_target_to_the_lead_metric():
    """The lead is the primary metric, else the first by name; only a
    conversion lead holds an absolute target to 1."""
    problem = endpoint._criteria_problem
    for_the_lead = endpoint.DECISION_CRITERIA_FOR_THE_LEAD
    assert problem(ABSOLUTE, "fixed", [_metric("conversion")]) == for_the_lead
    for mean in ("revenue", "count", "duration", "custom"):
        assert problem(ABSOLUTE, "fixed", [_metric(mean)]) is None, mean
    primary_conversion = [
        _metric("revenue", "A", primary=False),
        _metric("conversion", "Z", primary=True),
    ]
    assert problem(ABSOLUTE, "fixed", primary_conversion) == for_the_lead
    first_by_name = [
        _metric("conversion", "b", primary=False),
        _metric("revenue", "a", primary=False),
    ]
    assert problem(ABSOLUTE, "fixed", first_by_name) is None
    assert problem(ABSOLUTE, "fixed", []) is None, "no metric yet: no lead"
    at_one = {**ABSOLUTE, "target_effect": {"kind": "absolute", "value": 1.0}}
    assert problem(at_one, "fixed", [_metric("conversion")]) is None
