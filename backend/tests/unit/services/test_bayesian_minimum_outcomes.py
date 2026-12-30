"""A conversion metric's Bayesian decision needs 10 of each outcome in every
variant (#2719).

``BayesianService.analyze`` decides through
``bayesian_service.proportion_decision``: ``CONTINUE`` with
``decision_reason`` ``too_little_data`` while any variant has fewer than
``MIN_OUTCOME_COUNT`` (10) users who converted or fewer than 10 who did not,
and ``should_stop`` is not called; otherwise ``should_stop``'s decision, with
``decision_reason`` None. This file holds that contract on named cases:

* 9 of an outcome continues, exactly 10 is ``should_stop``'s answer, on either
  outcome (rates near 0% and near 100%);
* both stopping rules wait for it (``STOP_WINNER``, and ``STOP_EQUIVALENT``
  under a ``rope``), for any prior and any number of variants, in either
  direction;
* every number of the analysis is the same with and without it: only
  ``decision`` and ``decision_reason`` move;
* the minimum is the proportion analysis's alone: a mean metric's answer and
  a ratio metric's (#2599) do not read it;
* the minimum is not configurable;
* the response schema takes the new value, and nothing else new.

The regression cases each read ``STOP_WINNER`` before #2719 (the same reads
decided with the minimum at 0, which is ``should_stop`` alone), at the API's
100,000 draws, and ``CONTINUE`` with ``too_little_data`` now. The A/A rates,
the power and the sweeps are ``stats_validation/test_bayesian_uneven_splits.py``.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import List, Sequence, Tuple

import pytest
from pydantic import ValidationError

from backend.app.schemas.bayesian import (
    BayesianConfig,
    BayesianDecision,
    BayesianResultsResponse,
)
from backend.app.services import bayesian_service
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.bayesian_service import (
    CONTROL_MEAN_ZERO,
    MIN_OUTCOME_COUNT,
    TOO_LITTLE_DATA,
    BayesianService,
    has_too_little_data,
    should_stop,
)
from backend.app.services.mean_arms import prepared_for_tests
from backend.app.services.ratio_analysis import (
    PreparedRatioArms,
    RatioEstimate,
    arm_estimates,
    ratio_arms_for_tests,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = pytest.mark.unit

CONTINUE = BayesianDecision.CONTINUE
STOP_WINNER = BayesianDecision.STOP_WINNER
STOP_EQUIVALENT = BayesianDecision.STOP_EQUIVALENT


def _obs(counts: Sequence[Tuple[int, int]]) -> List[dict]:
    return [{"conversions": c, "total": n} for c, n in counts]


def _analyze(counts, config=None, lower_is_better=False, **kwargs):
    return BayesianService(config).analyze(
        _obs(counts), lower_is_better=lower_is_better, **kwargs
    )


def _earlier(result: dict, config=None) -> BayesianDecision:
    """The same analysis decided by ``should_stop`` alone, as before #2719,
    from the probabilities and losses it computed."""
    return should_stop(
        result["posteriors"],
        config or BayesianConfig(),
        losses=result["expected_loss"],
        ptbb=result["probability_to_be_best"],
    )


def test_the_minimum_is_ten_of_each_outcome_and_its_reason_has_one_name():
    assert MIN_OUTCOME_COUNT == 10
    assert TOO_LITTLE_DATA == "too_little_data"


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ([(9, 300), (100, 9_700)], True),
        ([(10, 300), (100, 9_700)], False),
        ([(291, 300), (9_600, 9_700)], True),  # 9 who did not convert
        ([(290, 300), (9_600, 9_700)], False),
        ([(0, 0), (50, 5_000)], True),
        ([(10, 20), (10, 20), (9, 20)], True),
        ([(10, 20), (10, 20), (10, 20)], False),
        ([(12, 11)], True),  # more conversions than users: under on the other side
    ],
)
def test_the_minimum_counts_both_outcomes_in_every_variant(counts, expected):
    assert has_too_little_data(_obs(counts)) is expected


@pytest.mark.regression
def test_nine_conversions_continue_and_ten_decide():
    """9/300 against 100/9,700 read STOP_WINNER before #2719 and continue now;
    10/300 is the earlier answer, STOP_WINNER, with no reason."""
    nine = _analyze([(9, 300), (100, 9_700)])
    assert _earlier(nine) == STOP_WINNER
    assert (nine["decision"], nine["decision_reason"]) == (CONTINUE, TOO_LITTLE_DATA)
    ten = _analyze([(10, 300), (100, 9_700)])
    assert (ten["decision"], ten["decision_reason"]) == (STOP_WINNER, None)
    assert _earlier(ten) == STOP_WINNER


@pytest.mark.regression
def test_too_few_users_who_did_not_convert_continue_too():
    """10 of 10 against 990 of 990, a rate of 100% in both: the larger
    variant read STOP_WINNER from no one who did not convert. The shortfall
    is in non-conversions, so the reason cannot speak of conversions."""
    result = _analyze([(10, 10), (990, 990)])
    assert _earlier(result) == STOP_WINNER
    assert (result["decision"], result["decision_reason"]) == (
        CONTINUE,
        TOO_LITTLE_DATA,
    )


@pytest.mark.regression
def test_the_equivalence_rule_waits_for_the_minimum_too():
    """With a rope of +-0.01, zero against zero at 500 users each read
    STOP_EQUIVALENT; it continues. With 10 of each outcome the rope can still
    stop for equivalence."""
    config = BayesianConfig(rope=[-0.01, 0.01])
    zeros = _analyze([(0, 500), (0, 500)], config)
    before = should_stop(zeros["posteriors"], config, seed=zeros["seed"])
    assert before == STOP_EQUIVALENT
    assert (zeros["decision"], zeros["decision_reason"]) == (CONTINUE, TOO_LITTLE_DATA)
    wide = BayesianConfig(rope=[-0.05, 0.05])
    equal = _analyze([(500, 5_000), (500, 5_000)], wide)
    assert (equal["decision"], equal["decision_reason"]) == (STOP_EQUIVALENT, None)


@pytest.mark.parametrize(
    "prior", [(0.5, 0.5), (1.0, 1.0), (10.0, 10.0), (1_000.0, 1_000.0)]
)
@pytest.mark.parametrize(
    "counts",
    [[(0, 250), (0, 750)], [(0, 4_500), (0, 5_500)], [(0, 0), (50, 5_000)]],
    ids=["zeros 25/75", "zeros 45/55", "empty"],
)
def test_no_prior_decides_from_too_little_data(prior, counts):
    """The minimum counts data, not the prior's pseudo-counts: Beta(10, 10)
    read STOP_WINNER from zeros at 25/75, Beta(1,000, 1,000) at 45/55."""
    alpha, beta = prior
    config = BayesianConfig(alpha=alpha, beta=beta)
    for lower in (False, True):
        result = _analyze(counts, config, lower_is_better=lower)
        assert (result["decision"], result["decision_reason"]) == (
            CONTINUE,
            TOO_LITTLE_DATA,
        ), (prior, counts, lower)


def test_three_or_more_variants_continue_while_one_is_under():
    """An empty variant beside a 10% and a 1% one: CONTINUE, not a decision
    among the others."""
    for counts in (
        [(0, 0), (500, 5_000), (50, 5_000)],
        [(500, 5_000), (50, 5_000), (9, 5_000)],
        [(500, 5_000), (50, 5_000), (40, 5_000), (4_995, 5_000)],
    ):
        for lower in (False, True):
            result = _analyze(counts, lower_is_better=lower)
            assert (result["decision"], result["decision_reason"]) == (
                CONTINUE,
                TOO_LITTLE_DATA,
            ), (counts, lower)
    clear = _analyze([(500, 5_000), (50, 5_000), (40, 5_000)])
    assert (clear["decision"], clear["decision_reason"]) == (STOP_WINNER, None)


@pytest.mark.parametrize(
    ("counts", "lower"),
    [
        ([(0, 0), (50, 5_000)], False),
        ([(1, 10), (10, 990)], False),
        ([(1, 10), (10, 990)], True),
        ([(6, 60), (24, 60)], False),
        ([(120, 1_000), (150, 1_000)], False),
        ([(500, 5_000), (50, 5_000), (9, 5_000)], True),
    ],
)
def test_only_the_decision_and_its_reason_depend_on_the_minimum(
    counts, lower, monkeypatch
):
    """Every other key of the answer is byte for byte what the same call
    gives with the minimum at 0 (the earlier rule)."""
    now = _analyze(counts, lower_is_better=lower, seed=2719)
    monkeypatch.setattr(bayesian_service, "MIN_OUTCOME_COUNT", 0)
    before = _analyze(counts, lower_is_better=lower, seed=2719)
    moved = {"decision", "decision_reason"}
    assert {k: v for k, v in now.items() if k not in moved} == {
        k: v for k, v in before.items() if k not in moved
    }
    assert before["decision_reason"] is None
    if now["decision_reason"] is None:
        assert now["decision"] == before["decision"]
    else:
        assert now["decision"] == CONTINUE


def test_a_mean_metric_does_not_read_the_minimum(monkeypatch):
    """A revenue, count, duration or custom metric is decided by
    ``analyze_means``, which has its own minimum (2 users per variant) and
    does not read this one: with the minimum at 10**9 its answer is the same,
    and its decision_reason is never too_little_data. Here 2 of 12 control
    users have a value, and the decision is a stop."""
    prepared = prepared_for_tests(
        [
            (BinomialVariant("c", "control", True), 12, 2, [10.0, 12.0]),
            (
                BinomialVariant("t", "treatment", False),
                12,
                12,
                [
                    50.0,
                    52.0,
                    48.0,
                    51.0,
                    49.0,
                    50.0,
                    53.0,
                    47.0,
                    50.0,
                    51.0,
                    49.0,
                    50.0,
                ],
            ),
        ]
    )
    now = BayesianService().analyze_means(prepared, seed=2719)
    monkeypatch.setattr(bayesian_service, "MIN_OUTCOME_COUNT", 10**9)
    assert BayesianService().analyze_means(prepared, seed=2719) == now
    assert now["decision"] == STOP_WINNER
    assert now["decision_reason"] is None


def _ratio_arms(
    treatment_numerators: List[float], control_numerators: Sequence[float] = (1.0, 0.0)
) -> PreparedRatioArms:
    """Purchases per visit, 12 users an arm with one visit each: the
    purchases given, and none for the rest of the control's users."""
    control = list(control_numerators)
    control += [0.0] * (12 - len(control))
    return ratio_arms_for_tests(
        [
            (
                BinomialVariant("c", "control", True),
                12,
                sum(1 for x in control if x),
                control,
                [1.0] * 12,
            ),
            (
                BinomialVariant("t", "treatment", False),
                12,
                sum(1 for x in treatment_numerators if x),
                treatment_numerators,
                [1.0] * 12,
            ),
        ]
    )


def _ratio_estimates(
    treatment_numerators: List[float], control_numerators: Sequence[float] = (1.0, 0.0)
) -> List[RatioEstimate]:
    return arm_estimates(_ratio_arms(treatment_numerators, control_numerators))


@pytest.mark.parametrize("minimum", [0, 10**9])
def test_a_ratio_metric_does_not_read_the_minimum(minimum, monkeypatch):
    """A ratio metric (#2599) is decided by ``analyze_ratios``, from each
    arm's ratio and standard error: with the minimum at 0 or at 10**9 its
    whole answer is the same. Here 1 of 12 control users has an event of the
    numerator, and the decision is a stop, with no reason."""
    estimates = _ratio_estimates([5.0, 6.0, 5.0, 4.0] * 3)

    def answer():
        return BayesianService().analyze_ratios(estimates, [True, False], seed=2719)

    now = answer()
    assert (now["decision"], now["decision_reason"]) == (STOP_WINNER, None)
    monkeypatch.setattr(bayesian_service, "MIN_OUTCOME_COUNT", minimum)
    assert answer() == now


def test_the_service_returns_a_ratio_s_stop_below_the_minimum():
    """The same at the analysis service, which answers ``/bayesian``: 1 of 12
    control users has an event of the numerator, and the response is
    ``STOP_WINNER`` with no reason, as the engine decided it."""
    prepared = _ratio_arms([5.0, 6.0, 5.0, 4.0] * 3)
    assert prepared.arms[0].converted == 1 < MIN_OUTCOME_COUNT
    service = AnalysisService(db=None)
    service._ratio_arms = lambda experiment, metric, at: prepared
    experiment = SimpleNamespace(
        id=uuid.UUID(int=2719),
        variants=[
            SimpleNamespace(name="control", is_control=True),
            SimpleNamespace(name="treatment", is_control=False),
        ],
        bayesian_config=None,
    )
    metric = SimpleNamespace(
        id=uuid.UUID(int=1), name="Purchases per visit", lower_is_better=False
    )
    answer = service._compute_bayesian_ratio_results(experiment, metric)
    assert (answer.analysis, answer.decision, answer.decision_reason) == (
        "ratio",
        STOP_WINNER,
        None,
    )
    assert [v.variant_key for v in answer.variant_results] == ["control", "treatment"]


@pytest.mark.parametrize("control", [50.0, -50.0])
def test_a_ratio_s_thresholds_are_fractions_of_the_control_s_ratio(control):
    """``loss_threshold`` and each bound of ``rope`` are multiplied by the
    absolute value of the control's ratio: at 50 against 53 the expected loss
    is above the stored 0.001 and below 0.001 * 50, a stop."""

    def answer(difference, se, **config):
        arms = [
            RatioEstimate(1_000, ratio * 1_000, 1_000.0, ratio, se)
            for ratio in (control, control + difference)
        ]
        return BayesianService(BayesianConfig(**config)).analyze_ratios(
            arms, [True, False], seed=2719
        )

    lead = answer(3.0, 1.0)
    assert 0.001 < lead["expected_loss"][1] < 0.001 * 50
    assert lead["decision"] == STOP_WINNER
    assert answer(3.0, 1.0, loss_threshold=0.0001)["decision"] == CONTINUE
    # A difference of 0.1 is outside +-0.02 and inside +-0.02 * 50.
    assert answer(0.1, 0.1, rope=[-0.02, 0.02])["decision"] == STOP_EQUIVALENT
    assert answer(0.1, 0.1, rope=[-0.001, 0.001])["decision"] == CONTINUE


@pytest.mark.parametrize("family", ["beta", "normal", "gamma"])
def test_a_ratio_s_posterior_is_normal_whatever_the_stored_prior(family):
    estimates = _ratio_estimates([5.0, 6.0, 5.0, 4.0] * 3)
    config = BayesianConfig(prior_family=family, alpha=40.0, beta=2.0)
    answer = BayesianService(config).analyze_ratios(estimates, [True, False], seed=2719)
    assert answer == BayesianService().analyze_ratios(
        estimates, [True, False], seed=2719
    )
    assert [p["family"] for p in answer["posteriors"]] == ["normal", "normal"]


def test_a_ratio_under_its_own_minimum_still_measures_nothing():
    """An arm with no spread (nobody in it has an event of the numerator), one
    user, or a denominator total of 0 (no ratio) measures nothing: no variant,
    no decision, and no ``too_little_data``, which is a conversion metric's
    reason."""
    control, treatment = _ratio_estimates([5.0, 6.0, 5.0, 4.0] * 3)
    no_spread = _ratio_estimates([0.0] * 12)[1]
    assert (no_spread.ratio, no_spread.se) == (0.0, 0.0)
    one_user = treatment._replace(se=None)
    no_denominator = treatment._replace(ratio=None, se=None)
    for arm in (no_spread, one_user, no_denominator):
        result = BayesianService().analyze_ratios([control, arm], [True, False])
        assert (
            result["posteriors"],
            result["decision"],
            result["decision_reason"],
        ) == (
            [],
            None,
            None,
        )


def test_a_ratio_whose_control_is_0_keeps_its_own_reason():
    """A control ratio of 0 continues with ``control_mean_zero``, as before:
    a refund offsets a purchase, so the ratio is 0 with a spread."""
    estimates = _ratio_estimates([5.0, 6.0, 5.0, 4.0] * 3, (1.0, -1.0))
    assert estimates[0].ratio == 0.0 and estimates[0].se > 0.0
    result = BayesianService().analyze_ratios(estimates, [True, False], seed=2719)
    assert (result["decision"], result["decision_reason"]) == (
        CONTINUE,
        CONTROL_MEAN_ZERO,
    )


def test_the_minimum_is_not_configurable():
    """``bayesian_config`` has no field for it, and a key that looks like one
    is ignored, as every unknown key is."""
    assert "min_outcome_count" not in BayesianConfig.model_fields
    stored = {"min_outcome_count": 0}  # as a stored bayesian_config is read
    config = BayesianConfig(**stored)
    assert not hasattr(config, "min_outcome_count")
    result = _analyze([(0, 0), (50, 5_000)], config)
    assert result["decision_reason"] == TOO_LITTLE_DATA


def test_the_response_takes_too_little_data_and_nothing_else_new():
    for reason in ("too_little_data", "control_mean_zero", None):
        assert (
            BayesianResultsResponse(
                is_enabled=True, decision_reason=reason
            ).decision_reason
            == reason
        )
    with pytest.raises(ValidationError):
        BayesianResultsResponse(is_enabled=True, decision_reason="too_few_conversions")
    description = BayesianResultsResponse.model_fields["decision_reason"].description
    assert description.startswith("Why decision is CONTINUE whatever the data show.")
    for words in (
        "fewer than 10 users who converted or fewer than 10 users who did not",
        "STOP_WINNER",
        "STOP_EQUIVALENT",
    ):
        assert words in description


#: Each read STOP_WINNER before #2719 at the API's 100,000 draws, and reads
#: CONTINUE with too_little_data now: (variants as (conversions, users),
#: lower_is_better).
REGRESSION_CASES = {
    "empty against 50 of 5,000": ([(0, 0), (50, 5_000)], False),
    "empty against 10 of 1,000": ([(0, 0), (10, 1_000)], False),
    "50 of 5,000 against empty, lower is better": ([(50, 5_000), (0, 0)], True),
    "empty, 50 of 5,000 and 55 of 5,000": ([(0, 0), (50, 5_000), (55, 5_000)], False),
    "no conversions, 10 against 990 users": ([(0, 10), (0, 990)], False),
    "no conversions, 990 against 10 users": ([(0, 990), (0, 10)], False),
    "no conversions, 3 against 297 users": ([(0, 3), (0, 297)], False),
    "no conversions, 1 against 99 users": ([(0, 1), (0, 99)], False),
    "no conversions, 40 against 1,960 users": ([(0, 40), (0, 1_960)], False),
    "no conversions, 20 against 980 users, lower is better": (
        [(0, 20), (0, 980)],
        True,
    ),
    "1 of 10 against 10 of 990": ([(1, 10), (10, 990)], False),
    "1 of 10 against 10 of 990, lower is better": ([(1, 10), (10, 990)], True),
    "10 of 10 against 990 of 990": ([(10, 10), (990, 990)], False),
}


@pytest.mark.regression
@pytest.mark.parametrize("name", list(REGRESSION_CASES))
def test_the_issues_cases_no_longer_stop(name):
    counts, lower = REGRESSION_CASES[name]
    result = _analyze(counts, lower_is_better=lower)
    assert result["n_samples"] == 100_000
    assert _earlier(result) == STOP_WINNER, name
    assert (result["decision"], result["decision_reason"]) == (
        CONTINUE,
        TOO_LITTLE_DATA,
    )


@pytest.mark.parametrize(
    "counts", [[(0, 30), (0, 970)], [(0, 500), (0, 500)]], ids=["30/970", "500/500"]
)
def test_zeros_that_never_stopped_still_continue(counts):
    result = _analyze(counts)
    assert _earlier(result) == CONTINUE
    assert (result["decision"], result["decision_reason"]) == (
        CONTINUE,
        TOO_LITTLE_DATA,
    )
