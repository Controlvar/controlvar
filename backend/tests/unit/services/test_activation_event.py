"""The activation event's rules that need no database (#2599).

Which experiments have one, what a metric's events carry, who refuses, which
of the two sample-ratio checks is shown, what the decision's sentences call
the users, and which events of a metric it may not be. The counts are
``backend/tests/integration/api/test_activation_results.py``'s.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.models.experiment import Experiment, Metric, MetricType
from backend.app.services import results_batch
from backend.app.services import srm_service as srm
from backend.app.services.decision import DecisionInputs, decide, parse_criteria
from backend.app.services.event_matching import (
    MetricEvents,
    activation_event,
    funnel_events,
    metric_events,
    ratio_events,
    refuse_activation,
    windowed,
)
from backend.app.services.metric_definition import every_event
from backend.app.services.metric_kinds import MetricKindRefused

pytestmark = [pytest.mark.unit]


def _experiment(event="cart_view", **fields) -> Experiment:
    return Experiment(name="e", activation_event_name=event, **fields)


def _metric(experiment, **fields) -> Metric:
    return Metric(
        **{
            "name": "Purchase",
            "event_name": "purchase",
            "metric_type": MetricType.CONVERSION,
            "experiment": experiment,
            **fields,
        }
    )


def test_an_experiment_has_one_only_when_it_names_an_event():
    assert activation_event(_experiment()) == "cart_view"
    for none in (_experiment(None), _experiment(""), None, MagicMock()):
        assert activation_event(none) is None


def test_every_read_of_a_metric_carries_it_but_a_guardrail_s():
    experiment = _experiment()
    metric = _metric(experiment)
    assert metric_events(metric) == MetricEvents(
        "purchase", None, activation="cart_view"
    )
    assert windowed(metric_events(metric))
    assert metric_events(metric, all_assigned=True) == MetricEvents("purchase", None)
    ratio = _metric(
        experiment,
        kind="ratio",
        definition={
            "numerator": {"event_name": "paid", "value": "sum"},
            "denominator": {"event_name": "order", "value": "count"},
        },
    )
    funnel = _metric(experiment, kind="funnel", definition={"steps": ["a", "b"]})
    sides = ratio_events(ratio)
    for events in ((sides.numerator, sides.denominator), funnel_events(funnel)):
        assert [e.activation for e in events] == ["cart_view", "cart_view"]
    # Without one nothing moves: a metric with no window is not windowed.
    plain = metric_events(_metric(_experiment(None)))
    assert plain == MetricEvents("purchase", None) and not windowed(plain)


def test_a_metric_with_no_event_is_refused_only_under_an_activation_event():
    assert metric_events(_metric(_experiment(None), event_name="")) is None
    with pytest.raises(MetricKindRefused) as refused:
        metric_events(_metric(_experiment(), event_name=""))
    assert refused.value.unavailable_reason == "activation_event_not_applied"


def test_a_view_that_does_not_apply_it_refuses():
    assert refuse_activation(_experiment(None)) is None
    assert refuse_activation(None) is None
    with pytest.raises(MetricKindRefused) as refused:
        refuse_activation(_experiment())
    assert refused.value.unavailable_reason == "activation_event_not_applied"
    assert "count the users who sent the event" in str(refused.value)


def test_the_batched_export_computes_it_alone():
    """The batched counts are of assigned users: such an experiment is never
    read with them."""
    assert results_batch.computed_alone(_experiment())
    assert not results_batch.computed_alone(_experiment(None))
    reader = object.__new__(results_batch._BatchedAnalysisService)
    with pytest.raises(results_batch.WindowNotBatched, match="activation event"):
        reader._experiment_totals(_experiment())


# --- the sample-ratio check -----------------------------------------------------------

EVEN = srm.compute_srm({"a": 1000, "b": 1000}, {"a": 50, "b": 50})
UNEVEN = srm.compute_srm({"a": 500, "b": 650}, {"a": 50, "b": 50})


@pytest.mark.parametrize(
    "assigned, activated, population, warning",
    [
        (EVEN, EVEN, "activated", False),
        (EVEN, UNEVEN, "activated", True),
        (UNEVEN, EVEN, "assigned", True),
        (UNEVEN, UNEVEN, "assigned", True),
        (EVEN, None, "assigned", False),
        (UNEVEN, None, "assigned", True),
    ],
)
def test_the_check_shown_warns_when_either_does(
    assigned, activated, population, warning
):
    shown = srm.shown_srm(assigned, activated)
    assert (shown.population, shown.warning) == (population, warning)


def test_no_check_is_shown_when_neither_is_defined():
    assert srm.shown_srm(None, None) is None


def test_the_check_without_an_activation_event_has_no_population():
    assert "population" not in EVEN.to_dict()
    assert srm.mismatch_reason(UNEVEN.to_dict()) == (
        srm.SRM_RECOMMENDATION_REASON.format(p_value=UNEVEN.p_value)
    )
    activated = srm.shown_srm(EVEN, UNEVEN).to_dict()
    assert srm.mismatch_reason(activated).startswith(
        "Sample-ratio mismatch among the activated users"
    )


# --- the decision's sentences ---------------------------------------------------------


def _sentences(check, activated, users=2000):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    decision = decide(
        DecisionInputs(
            criteria=parse_criteria(
                {"target_effect": None, "min_runtime_days": 7}, proportion_lead=True
            ),
            status="active",
            start_date=now - timedelta(days=1),
            end_date=None,
            now=now,
            total_users=users,
            srm=check,
            metrics=[
                {
                    "metric_id": "m",
                    "metric_name": "Purchase",
                    "analysis": "proportion",
                    "winning_variant_id": None,
                    "variants": [
                        {
                            "variant_id": v,
                            "variant_name": v,
                            "is_control": v == "a",
                            "sample_size": users // 2,
                        }
                        for v in ("a", "b")
                    ],
                }
            ],
            sample_size_adequate=False,
            minimum_sample_size=5000,
            guardrails=[],
            activated=activated,
        )
    )
    return {reason["code"]: reason["sentence"] for reason in decision.reasons}


def test_the_decision_names_the_users_it_counts():
    counted = _sentences(srm.shown_srm(EVEN, EVEN).to_dict(), True)
    assert counted["sample_ratio"].startswith(
        "Sample ratio: the splits of the assigned and of the activated users match"
    )
    assert counted["sample_size"].startswith("Enough activated users: a 1,000 of 5,000")
    everybody = _sentences(EVEN.to_dict(), False)
    assert everybody["sample_ratio"].startswith(
        "Sample ratio: the assignment split matches"
    )
    assert everybody["sample_size"].startswith("Enough users: a 1,000 of 5,000")
    assert "activation event" in _sentences(None, True, users=0)["runtime"]
    assert "assigned yet" in _sentences(None, False, users=0)["runtime"]


# --- the events a metric counts ---------------------------------------------------------


@pytest.mark.parametrize(
    "metric, events",
    [
        ({"metric_type": "conversion", "event_name": "purchase"}, ("purchase",)),
        (
            {
                "metric_type": "conversion",
                "event_name": "reserved::metric:1",
                "definition": {"event_name": "purchase"},
            },
            ("purchase",),
        ),
        (
            {
                "metric_type": "count",
                "kind": "ratio",
                "event_name": "reserved::metric:1",
                "definition": {
                    "numerator": {"event_name": "paid", "value": "sum"},
                    "denominator": {"event_name": "order", "value": "count"},
                },
            },
            ("paid", "order"),
        ),
        # As a request sends it: the public type, no kind.
        (
            {
                "metric_type": "funnel",
                "event_name": "cart",
                "definition": {"steps": ["cart", "pay", "cart"]},
            },
            ("cart", "pay"),
        ),
        # A lost definition counts nothing.
        ({"metric_type": "conversion", "event_name": "reserved::metric:1"}, ()),
    ],
)
def test_every_event_of_a_metric(metric, events):
    assert every_event(SimpleNamespace(**metric)) == events
