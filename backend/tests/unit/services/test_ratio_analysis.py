"""A ratio metric's statistics, at their edges (#2599).

The reference, the coverage and the error batteries are in
``backend/tests/unit/stats_validation`` (``test_ratio_delta_reference.py``,
``test_ratio_known_answer.py``, ``test_ratio_false_winners.py``). Here:

* an arm whose denominator total is 0 has no ratio, and nothing is compared;
  an arm with fewer than 2 users has a ratio and no interval;
* the winner follows the metric's direction;
* the p-value is a function of the users' rows, not of the order they were
  read in, and a total within rounding of 0 counts as 0;
* only ``PreparedRatioArms`` are taken;
* the sequential analysis measures nothing without a ratio in each arm, and
  its sequence excludes 0 exactly when it can stop;
* the Bayesian analysis is Normal(R, se**2) per arm, with the thresholds a
  fraction of the control's ratio; an arm with no spread (a standard error
  of 0) measures nothing, and a release before reads a ratio as a count of
  zero, from which its Bayesian analysis measures nothing at any split;
* the decision reads a ratio lead in its own unit (``ratio``), never as a
  share.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.schemas.bayesian import BayesianConfig, BayesianDecision
from backend.app.services import decision as dec
from backend.app.services.bayesian_service import (
    CONTROL_MEAN_ZERO,
    BayesianService,
    _analyze_mean_sums,
)
from backend.app.services.ratio_analysis import (
    PreparedRatioArms,
    RatioArmSums,
    arm_estimates,
    listed_pairs,
    ratio_arms_for_tests,
    ratio_metric_result,
)
from backend.app.services.sequential_testing_service import (
    SequentialTestingService,
    _ratio_msprt,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = pytest.mark.unit

METRIC = SimpleNamespace(
    id=str(uuid.uuid4()), name="Revenue per order", is_primary=True
)
CONTROL = BinomialVariant(str(uuid.uuid4()), "control", True)
TREATMENT = BinomialVariant(str(uuid.uuid4()), "treatment", False)


def _arms(rng, n_c=400, n_t=400, scale=1.0):
    rows = []
    for variant, n, s in ((CONTROL, n_c, 1.0), (TREATMENT, n_t, scale)):
        buyers = n // 4
        orders = rng.integers(1, 4, size=buyers).astype(float)
        revenue = np.array([rng.lognormal(3, 0.6, int(k)).sum() * s for k in orders])
        rows.append((variant, n, buyers, revenue, orders))
    return rows


def test_an_arm_with_no_denominator_has_no_ratio_and_nothing_is_compared():
    rows = [
        (CONTROL, 50, 0, [], []),
        (TREATMENT, 50, 3, [10.0, 20.0, 5.0], [1.0, 2.0, 1.0]),
    ]
    result = ratio_metric_result(
        ratio_arms_for_tests(rows), 0.05, "none", metric=METRIC
    )
    control, treatment = result["variants"]
    assert (control["mean"], control["confidence_interval"]) == (0.0, (0.0, 0.0))
    assert control["denominator_total"] == 0.0 and control["std_dev"] is None
    assert treatment["mean"] == pytest.approx(35.0 / 4)
    assert treatment["p_value"] is None and treatment["absolute_difference"] is None
    assert not result["has_significant_result"]
    assert result["winning_variant_id"] is None


def test_an_arm_of_one_user_has_a_ratio_and_no_interval():
    rows = [(CONTROL, 1, 1, [4.0], [2.0]), (TREATMENT, 10, 2, [3.0, 1.0], [1.0, 1.0])]
    result = ratio_metric_result(
        ratio_arms_for_tests(rows), 0.05, "none", metric=METRIC
    )
    control, treatment = result["variants"]
    assert control["mean"] == 2.0 and control["confidence_interval"] == (2.0, 2.0)
    assert treatment["p_value"] is None


@pytest.mark.parametrize("lower_is_better", [False, True])
def test_the_winner_follows_the_metric_s_direction(lower_is_better):
    rng = np.random.default_rng(7)
    rows = _arms(rng, 4_000, 4_000, scale=0.5 if lower_is_better else 2.0)
    metric = SimpleNamespace(**vars(METRIC), lower_is_better=lower_is_better)
    result = ratio_metric_result(
        ratio_arms_for_tests(rows), 0.05, "none", metric=metric
    )
    (treatment,) = [v for v in result["variants"] if not v["is_control"]]
    assert treatment["is_significant"]
    assert result["winning_variant_id"] == treatment["variant_id"]
    assert result["lower_is_better"] is lower_is_better
    # The other way round, the same data names no winner.
    flipped = SimpleNamespace(**vars(METRIC), lower_is_better=not lower_is_better)
    other = ratio_metric_result(
        ratio_arms_for_tests(rows), 0.05, "none", metric=flipped
    )
    assert other["winning_variant_id"] is None


def test_the_p_value_does_not_depend_on_the_order_the_rows_were_read_in():
    rng = np.random.default_rng(11)
    rows = _arms(rng)
    shuffled = []
    for variant, n, converted, x, y in rows:
        order = rng.permutation(len(x))
        shuffled.append((variant, n, converted, x[order], y[order]))
    first = ratio_metric_result(ratio_arms_for_tests(rows), 0.05, "none", metric=METRIC)
    second = ratio_metric_result(
        ratio_arms_for_tests(shuffled), 0.05, "none", metric=METRIC
    )
    p_first = [v["p_value"] for v in first["variants"]]
    assert p_first == [v["p_value"] for v in second["variants"]]
    assert p_first[1] is not None


def test_a_total_within_rounding_of_zero_is_not_listed():
    (control, treatment) = listed_pairs(
        [([1e3, -1e-13, 0.0], [1.0, 0.0, 0.0]), ([5.0], [1e-15])]
    )
    assert control[0].tolist() == [1e3] and control[1].tolist() == [1.0]
    assert treatment[0].tolist() == [5.0] and treatment[1].tolist() == [0.0]


def test_only_the_prepared_arms_are_taken():
    with pytest.raises(TypeError):
        ratio_metric_result(
            [(CONTROL, 1, 1, [1.0], [1.0])], 0.05, "none", metric=METRIC
        )
    with pytest.raises(ValueError):
        ratio_metric_result(
            ratio_arms_for_tests([(TREATMENT, 2, 1, [1.0], [1.0])]),
            0.05,
            "none",
            metric=METRIC,
        )


def test_the_sequential_test_measures_nothing_without_a_ratio_in_each_arm():
    some = RatioArmSums(100, 50.0, 20.0, 400.0, 30.0, 90.0)
    for control, treatment in (
        (RatioArmSums(100, 0.0, 0.0, 0.0, 0.0, 0.0), some),
        (some, RatioArmSums(1, 5.0, 1.0, 25.0, 1.0, 5.0)),
    ):
        msprt, sequence = _ratio_msprt(
            control, treatment, tau_squared=0.001, alpha=0.05
        )
        assert (msprt.lambda_ratio, msprt.can_stop, sequence) == (1.0, False, None)
    with pytest.raises(TypeError):
        SequentialTestingService().run_ratio_sequential_analysis([], {})


def test_the_sequence_excludes_zero_exactly_when_the_test_can_stop():
    rng = np.random.default_rng(13)
    for scale in (1.0, 1.05, 1.5, 3.0):
        rows = _arms(rng, 3_000, 3_000, scale=scale)
        prepared = ratio_arms_for_tests(rows)
        analysis = SequentialTestingService().run_ratio_sequential_analysis(
            prepared, {"alpha": 0.05}
        )
        sequence = analysis.confidence_sequence
        excludes = sequence.lower > 0 or sequence.upper < 0
        assert excludes == analysis.msprt_result.can_stop, scale


def test_the_bayesian_analysis_is_normal_with_thresholds_of_the_control_s_ratio():
    rng = np.random.default_rng(17)
    prepared = ratio_arms_for_tests(_arms(rng, 5_000, 5_000, scale=1.5))
    estimates = arm_estimates(prepared)
    analysis = BayesianService(BayesianConfig()).analyze_ratios(
        estimates, [True, False], n_samples=20_000, seed=1
    )
    assert [p["family"] for p in analysis["posteriors"]] == ["normal", "normal"]
    assert [p["mu"] for p in analysis["posteriors"]] == [e.ratio for e in estimates]
    assert [p["sigma"] for p in analysis["posteriors"]] == [e.se for e in estimates]
    assert analysis["probability_to_be_best"][1] > 0.975
    assert analysis["decision"] == BayesianDecision.STOP_WINNER
    # A control ratio of 0 decides nothing; an arm with no ratio measures
    # nothing.
    zero = estimates[0]._replace(ratio=0.0)
    still = BayesianService().analyze_ratios(
        [zero, estimates[1]], [True, False], seed=1
    )
    assert (still["decision"], still["decision_reason"]) == (
        BayesianDecision.CONTINUE,
        CONTROL_MEAN_ZERO,
    )
    none = estimates[0]._replace(ratio=None, se=None)
    empty = BayesianService().analyze_ratios([none, estimates[1]], [True, False])
    assert (empty["posteriors"], empty["decision"]) == ([], None)


def _no_refund_yet() -> PreparedRatioArms:
    """Refunds per order, 400 users an arm, 100 of them with orders (189 in
    each arm): 33 refunds in the control, none yet in the treatment, so
    every treatment user's refunds are 0 times their orders, a ratio of 0
    with no spread."""
    orders = [2.0] * 89 + [1.0] * 11
    refunds = [1.0] * 33 + [0.0] * 67
    return ratio_arms_for_tests(
        [
            (CONTROL, 400, 33, refunds, orders),
            (TREATMENT, 400, 0, [0.0] * 100, orders),
        ]
    )


@pytest.mark.regression
@pytest.mark.parametrize("rope", [None, [-0.05, 0.05]])
@pytest.mark.parametrize("lower_is_better", [False, True])
def test_an_arm_with_no_spread_measures_nothing(rope, lower_is_better):
    """An arm whose standard error is 0 (here no user in it has sent the
    numerator's event yet) would have a point mass for its posterior: credible
    bounds of NaN, which the stable ``/bayesian`` answered as null where its
    schema requires numbers, and a decision taken from it (control 33/189
    against treatment 0/189 read STOP_WINNER). As for a mean with no spread,
    nothing is measured: no posterior, no decision, and the route's answer
    carries no variant and no null bound."""
    from backend.app.services.analysis_service import AnalysisService

    prepared = _no_refund_yet()
    estimates = arm_estimates(prepared)
    assert estimates[0].ratio == 33 / 189 and estimates[0].se > 0
    assert (estimates[1].ratio, estimates[1].se) == (0.0, 0.0)
    config = BayesianConfig(rope=rope)
    analysis = BayesianService(config).analyze_ratios(
        estimates, [True, False], seed=1, lower_is_better=lower_is_better
    )
    assert (analysis["posteriors"], analysis["credible_intervals"]) == ([], [])
    assert (analysis["decision"], analysis["seed"]) == (None, None)

    service = AnalysisService(db=None)
    service._ratio_arms = lambda experiment, metric, at: prepared
    experiment = SimpleNamespace(
        id=uuid.uuid4(),
        variants=[
            SimpleNamespace(name="control", is_control=True),
            SimpleNamespace(name="treatment", is_control=False),
        ],
        bayesian_config=config.model_dump(),
    )
    metric = SimpleNamespace(
        id=uuid.uuid4(), name="Refunds per order", lower_is_better=lower_is_better
    )
    # As sent: a NaN bound is serialised as null.
    answer = json.loads(
        service._compute_bayesian_ratio_results(experiment, metric).model_dump_json()
    )
    bounds = [
        answer_variant["posterior"][end]
        for answer_variant in answer["variant_results"]
        for end in ("credible_interval_lower", "credible_interval_upper")
    ]
    assert all(isinstance(bound, float) for bound in bounds), answer
    assert (answer["decision"], answer["variant_results"]) == (None, []), answer


@pytest.mark.regression
@pytest.mark.parametrize("users", [(50, 50), (3, 97), (1, 99), (10, 990), (990, 10)])
@pytest.mark.parametrize("rope", [None, [-0.5, 0.5]])
def test_a_ratio_read_as_a_count_of_zero_has_no_posterior_at_any_split(users, rope):
    """How a release before #2599 reads a ratio: by its stored label, as a
    count of the placeholder no event can carry, so 0 for every user. Its
    mean path (``_analyze_mean_sums``, this one's: nothing in it changed
    since) measures nothing with no spread, at any split and with a ROPE:
    no posterior and no decision, where a conversion's zeros can read
    STOP_WINNER at an uneven split."""
    analysis = _analyze_mean_sums(
        [(n, 0.0, 0.0) for n in users], 0, BayesianConfig(rope=rope), seed=1
    )
    assert (analysis["posteriors"], analysis["decision"]) == ([], None), users


def test_a_ratio_lead_is_decided_in_its_own_unit():
    """The decision reads a ratio lead's interval as it is, in its unit
    (``ratio``), never as points of a share; an absolute target above 1 is
    readable."""
    rng = np.random.default_rng(19)
    lead = ratio_metric_result(
        ratio_arms_for_tests(_arms(rng, 4_000, 4_000, scale=1.4)),
        0.05,
        "none",
        metric=METRIC,
    )
    criteria = dec.parse_criteria(
        {"target_effect": {"kind": "absolute", "value": 2.0}, "min_runtime_days": 0},
        proportion_lead=False,
    )
    decision = dec.decide(
        dec.DecisionInputs(
            criteria=criteria,
            status="active",
            start_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
            end_date=None,
            now=datetime(2026, 12, 20, tzinfo=timezone.utc),
            total_users=8_000,
            metrics=[lead],
            sample_size_adequate=True,
            minimum_sample_size=100,
            srm={"p_value": 0.5, "warning": False},
            guardrails=[],
        )
    )
    (effect,) = [r for r in decision.reasons if r["code"] == dec.EFFECT]
    (treatment,) = [v for v in lead["variants"] if not v["is_control"]]
    assert effect["unit"] == dec.RATIO
    assert effect["interval"] == tuple(treatment["absolute_difference_ci"])
    assert "points" not in effect["sentence"], effect["sentence"]
    assert decision.verdict == dec.SHIP_VARIANT, decision.sentence
    assert isinstance(PreparedRatioArms(()), PreparedRatioArms)
