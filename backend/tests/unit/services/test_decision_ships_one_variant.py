"""
A decision ships one variant (#2598): with several treatments, ``decide``
reads ``SHIP_VARIANT`` once every check of the variant it ships is met, the
other treatments' effects as they are.

The user guide says so ("Recommendation Meanings"), and the MCP server's
``get_experiment_results`` description tells an assistant to recommend only
the variant the verdict ships. Two experiments with three arms:

* fixed horizon, a target of +5%: control 1,000 of 10,000, ``t1`` 1,300 and
  ``t2`` 1,000. ``t1`` ships while ``t2``'s effect is not met;
* sequential testing, no target: the first treatment's always-valid sequence
  excludes 0 on the improvement side, so it ships while the other two are not
  assessed ("Sequential testing compares the control with the first treatment
  only.").

A verdict that waited for every listed check, the other treatments' effects
included, would never ship either.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.app.services.decision import (
    Criteria,
    DecisionInputs,
    SequentialInterval,
    Target,
    decide,
)
from backend.app.services.srm_service import compute_srm
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)

pytestmark = pytest.mark.unit

CONTROL = "d0000000-0000-4000-8000-000000000001"
T1 = "d0000000-0000-4000-8000-000000000002"
T2 = "d0000000-0000-4000-8000-000000000003"
T3 = "d0000000-0000-4000-8000-000000000004"
METRIC = SimpleNamespace(
    id="d0000000-0000-4000-8000-000000000009",
    name="Purchase",
    event_name="purchase",
    metric_type="conversion",
    is_primary=True,
    minimum_sample_size=100,
    lower_is_better=False,
)
START = datetime(2026, 11, 2, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


def _inputs(arms: List[tuple], criteria: Criteria, **extra: Any) -> DecisionInputs:
    """Inputs for arms of (id, name, is_control, users, bought), 14 days in."""
    result = binomial_metric_result(
        [
            (BinomialVariant(i, name, ctl), users, bought)
            for i, name, ctl, users, bought in arms
        ],
        0.05,
        "benjamini_hochberg",
        metric=METRIC,
    )
    srm = compute_srm(
        {i: users for i, _, _, users, _ in arms}, {i: 1 for i, *_ in arms}
    )
    return DecisionInputs(
        criteria=criteria,
        status="active",
        start_date=START,
        end_date=None,
        now=NOW,
        total_users=sum(users for *_, users, _ in arms),
        metrics=[result],
        sample_size_adequate=True,
        minimum_sample_size=100,
        srm=srm.to_dict(),
        **extra,
    )


def _effects(decision: Any) -> Dict[str, str]:
    return {
        r["variant_id"]: r["status"] for r in decision.reasons if r["code"] == "effect"
    }


def _others(decision: Any) -> List[str]:
    return [r["status"] for r in decision.reasons if r["code"] != "effect"]


def test_a_fixed_horizon_decision_ships_t1_while_t2_is_not_met():
    decision = decide(
        _inputs(
            [
                (CONTROL, "control", True, 10000, 1000),
                (T1, "t1", False, 10000, 1300),
                (T2, "t2", False, 10000, 1000),
            ],
            Criteria(target=Target("relative", 0.05), min_runtime_days=7),
        )
    )
    assert (decision.verdict, decision.variant_id) == ("SHIP_VARIANT", T1)
    assert _effects(decision) == {T1: "met", T2: "not_met"}
    assert set(_others(decision)) == {"met"}
    assert decision.reasons[decision.deciding_reason]["variant_id"] == T1


def test_a_sequential_decision_ships_the_first_treatment_while_the_others_are_not_assessed():
    decision = decide(
        _inputs(
            [
                (CONTROL, "control", True, 4000, 400),
                (T1, "t1", False, 4000, 520),
                (T2, "t2", False, 4000, 410),
                (T3, "t3", False, 4000, 405),
            ],
            Criteria(target=None, min_runtime_days=7),
            sequential=True,
            interval=SequentialInterval(
                variant_id=T1, lower=0.01, upper=0.05, point=0.03
            ),
        )
    )
    assert (decision.verdict, decision.variant_id) == ("SHIP_VARIANT", T1)
    assert _effects(decision) == {T1: "met", T2: "not_assessed", T3: "not_assessed"}
    assert set(_others(decision)) == {"met"}
