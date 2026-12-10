"""The Bayesian analysis of a mean metric compares the means (#2214).

``/bayesian`` and the results' ``bayesian_results`` block analysed every metric
with a Beta posterior over the share of users who sent its event.  A revenue,
count, duration or custom metric is now analysed by its mean per assigned
user, on the values ``/results`` reads (``mean_arms.prepare_mean_arms``):

* each variant's posterior is a Student-t with ``N - k`` degrees of freedom,
  centred on ``ybar_i`` with scale ``sqrt(s2p / n_i)``, ``s2p`` the per-user
  variance pooled over every variant: the posterior of a Normal model whose
  variance the variants share, under the reference prior;
* the probability to be best and the expected loss come from one matrix of
  draws, which share each draw of the variance across the variants;
* ``STOP_WINNER`` needs a probability to be best of at least 0.975 and an
  expected loss below ``loss_threshold`` times ``abs(ybar_c)``, the control's
  mean; the ROPE's bounds are multiplied by it too;
* when the control's mean is 0 the decision is ``CONTINUE``, with
  ``decision_reason`` ``control_mean_zero``.

The known answers are worked out from each dataset's definition with
``fractions`` and ``scipy.stats.t``: under the shared variance the difference
of two variants is ``delta + se * T``, ``T`` Student-t with ``N - k`` degrees
of freedom and ``se = sqrt(s2p (1/n_c + 1/n_t))``, so the treatment's
probability to be best is ``F(delta / se)`` and each expected loss is the
mean of a positive part.  The Monte Carlo answers agree within 4 of their
standard errors (or the stated tolerance where that has no second moment),
and are exact at the fixed seed.
"""

from __future__ import annotations

import math
from fractions import Fraction
from types import SimpleNamespace
from typing import List, Sequence, Tuple

import numpy as np
import pytest
from scipy import integrate
from scipy.stats import t as student_t

from backend.app.models.experiment import MetricType
from backend.app.schemas.bayesian import BayesianConfig, BayesianDecision
from backend.app.services import bayesian_service
from backend.app.services.analysis_service import BAYESIAN_N_SAMPLES, AnalysisService
from backend.app.services.bayesian_service import CONTROL_MEAN_ZERO, BayesianService
from backend.app.services.mean_arms import (
    PreparedMeanArms,
    mean_arm_sums,
    prepared_for_tests,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

#: Agreement asked of a double against an exact answer.
REL = 1e-12
#: Monte Carlo draws per variant in the service tests below.
DRAWS = 100_000
SEED = 2214

CONTROL = BinomialVariant("c", "Control", True)
TREATMENT = BinomialVariant("t", "Treatment", False)

#: ``SHARE_IS_NOT_THE_MEAN``'s per-user variance pooled over both arms.
F1_POOLED = Fraction(632150, 1999)
#: Its degrees of freedom: 4,000 users in 2 variants.
F1_DF = 3998


def _values(spends: Sequence[Tuple[float, int]]) -> List[float]:
    return [value for value, count in spends for _ in range(count)]


def _f1(scale: float = 1.0) -> PreparedMeanArms:
    """``SHARE_IS_NOT_THE_MEAN``'s arms: 2,000 users each, 100 buyers at each
    of two spends, means 5.0 and 6.5 (times ``scale``)."""
    control = _values([(40.0 * scale, 100), (60.0 * scale, 100)])
    treatment = _values([(52.0 * scale, 100), (78.0 * scale, 100)])
    return prepared_for_tests(
        [
            (CONTROL, 2000, len(control), control),
            (TREATMENT, 2000, len(treatment), treatment),
        ]
    )


def _unit_variance_arms(n: int, gap: float) -> PreparedMeanArms:
    """Two arms of ``n`` users each, every user with a value, each arm's
    variance (ddof 1) exactly 1 and so the pooled one too; the treatment's
    mean is ``gap`` above the control's 10."""
    base = np.arange(n, dtype=float)
    base = (base - base.mean()) / base.std(ddof=1)
    control = [float(v) for v in 10.0 + base]
    treatment = [float(v) for v in 10.0 + gap + base]
    return prepared_for_tests([(CONTROL, n, n, control), (TREATMENT, n, n, treatment)])


def _positive_part(m: float, nu: float, se: float) -> Tuple[float, float]:
    """E[X+] and E[(X+)**2] for X = se * (m + T), T ~ Student-t(nu)."""
    first = se * (
        m * student_t.cdf(m, nu) + (nu + m * m) / (nu - 1) * student_t.pdf(m, nu)
    )
    second = (
        se
        * se
        * integrate.quad(lambda x: (m + x) ** 2 * student_t.pdf(x, nu), -m, np.inf)[0]
    )
    return first, second


def _within_monte_carlo(value: float, first: float, second: float) -> bool:
    """``value``, the mean of ``DRAWS`` draws, within 4 standard errors of
    ``first``, the exact mean (``second`` the exact second moment)."""
    se = math.sqrt(max(second - first * first, 0.0) / DRAWS)
    return abs(value - first) <= 4 * se


def _analyze(prepared, config=None, **kwargs):
    return BayesianService(config).analyze_means(
        prepared, n_samples=DRAWS, seed=SEED, **kwargs
    )


def test_two_arms_get_student_t_posteriors_with_the_pooled_variance():
    """Means 5.0 and 6.5; each scale is sqrt(s2p / 2,000) with s2p pooled,
    with 3,998 degrees of freedom; the credible interval is the Student-t's
    equal-tailed 95%."""
    analysis = _analyze(_f1())
    sigma = math.sqrt(float(F1_POOLED / 2000))
    q = student_t.ppf(0.975, F1_DF)
    for posterior, interval, mean in zip(
        analysis["posteriors"], analysis["credible_intervals"], (5.0, 6.5)
    ):
        assert posterior["family"] == "student_t"
        assert posterior["df"] == F1_DF
        assert posterior["mu"] == mean
        assert posterior["sigma"] == pytest.approx(sigma, rel=REL)
        assert interval[0] == pytest.approx(mean - q * sigma, rel=REL)
        assert interval[1] == pytest.approx(mean + q * sigma, rel=REL)


def test_the_probability_to_be_best_and_the_losses_are_the_posteriors():
    """The treatment is best with probability F_3998(1.5 / se) = 0.99616;
    the control's expected loss is E[(theta_t - theta_c)+], the treatment's
    E[(theta_c - theta_t)+]."""
    analysis = _analyze(_f1())
    se = math.sqrt(float(F1_POOLED / 1000))
    m = 1.5 / se
    p_best = student_t.cdf(m, F1_DF)
    assert p_best == pytest.approx(0.99616, abs=5e-6)
    ptbb = analysis["probability_to_be_best"]
    assert ptbb[0] + ptbb[1] == pytest.approx(1.0, abs=1e-12)
    assert _within_monte_carlo(ptbb[1], p_best, p_best)
    loss_c, loss_t = analysis["expected_loss"]
    assert _within_monte_carlo(loss_c, *_positive_part(m, F1_DF, se))
    assert _within_monte_carlo(loss_t, *_positive_part(-m, F1_DF, se))
    assert analysis["decision"] == BayesianDecision.STOP_WINNER
    assert analysis["decision_reason"] is None


@pytest.mark.regression
def test_the_probability_to_be_best_at_two_users_each_is_the_student_ts():
    """Two users per variant (2 degrees of freedom), the treatment one
    standard error ahead: it is best with probability F_2(1) = 0.7887.  A
    Normal posterior gives Phi(1) = 0.8413; a Student-t drawn independently
    for each variant, 0.756."""
    analysis = _analyze(_unit_variance_arms(2, 1.0))
    assert [p["df"] for p in analysis["posteriors"]] == [2, 2]
    assert student_t.cdf(1.0, 2) == pytest.approx(0.78868, abs=5e-6)
    assert analysis["probability_to_be_best"][1] == pytest.approx(
        student_t.cdf(1.0, 2), abs=0.005
    )


@pytest.mark.regression
def test_the_credible_interval_at_two_degrees_of_freedom_is_the_student_ts():
    """At 2 degrees of freedom the 95% interval is the mean +/- 4.303 scales,
    where a Normal's is +/- 1.960."""
    analysis = _analyze(_unit_variance_arms(2, 1.0))
    q = student_t.ppf(0.975, 2)
    assert q == pytest.approx(4.303, abs=5e-4)
    for posterior, (lower, upper) in zip(
        analysis["posteriors"], analysis["credible_intervals"]
    ):
        mu, sigma = posterior["mu"], posterior["sigma"]
        assert lower == pytest.approx(mu - q * sigma, rel=REL)
        assert upper == pytest.approx(mu + q * sigma, rel=REL)


@pytest.mark.regression
def test_the_expected_loss_at_eight_degrees_of_freedom_is_the_student_ts():
    """Five users per variant (8 degrees of freedom), the treatment one
    standard error ahead: its expected loss is se [(8 + 1) / 7 f_8(1) -
    (1 - F_8(1))] = 0.07548, within 2%.  A Normal posterior gives 0.0527."""
    se = math.sqrt(2 / 5)
    analysis = _analyze(_unit_variance_arms(5, se))
    expected = se * (9 / 7 * student_t.pdf(1.0, 8) - (1 - student_t.cdf(1.0, 8)))
    assert expected == pytest.approx(0.07548, abs=5e-6)
    assert analysis["expected_loss"][1] == pytest.approx(expected, rel=0.02)


def test_the_fingerprint_names_the_degrees_of_freedom():
    """A seedless call keys its stream on the posteriors, the degrees of
    freedom included: two sets that differ only in them draw different
    streams."""
    few = [{"family": "student_t", "mu": 5.0, "sigma": 0.5, "df": 4}] * 2
    many = [{"family": "student_t", "mu": 5.0, "sigma": 0.5, "df": 400}] * 2
    assert bayesian_service.posterior_fingerprint(few) == (
        "student_t:5:0.5:4;student_t:5:0.5:4"
    )
    assert bayesian_service.posterior_fingerprint(
        few
    ) != bayesian_service.posterior_fingerprint(many)
    assert bayesian_service.resolve_seed(None, 100, few) != (
        bayesian_service.resolve_seed(None, 100, many)
    )


def test_an_uneven_split_reads_the_pooled_variance():
    """The same spends and shares at 600 and 5,400 users: each sigma is
    sqrt(s2p / n_i), not each arm's own sqrt(s2_i / n_i)."""
    control = _values([(40.0, 30), (60.0, 30)])
    treatment = _values([(52.0, 270), (78.0, 270)])
    prepared = prepared_for_tests(
        [(CONTROL, 600, 60, control), (TREATMENT, 5400, 540, treatment)]
    )

    def ss(n, values):
        total = sum(Fraction(v) for v in values)
        return sum(Fraction(v) ** 2 for v in values) - total * total / n

    pooled = (ss(600, control) + ss(5400, treatment)) / (600 + 5400 - 2)
    analysis = _analyze(prepared)
    sigmas = [p["sigma"] for p in analysis["posteriors"]]
    assert sigmas[0] == pytest.approx(math.sqrt(float(pooled / 600)), rel=REL)
    assert sigmas[1] == pytest.approx(math.sqrt(float(pooled / 5400)), rel=REL)
    # The dataset tells the two variances apart.
    own = math.sqrt(float(ss(600, control) / 599 / 600))
    assert abs(sigmas[0] - own) > 0.1


def test_three_arms_pool_the_variance_over_every_arm():
    arms = [
        (CONTROL, 40, 4, [10.0, 20.0, 30.0, 40.0]),
        (TREATMENT, 30, 3, [15.0, 25.0, 35.0]),
        (BinomialVariant("u", "Other", False), 50, 2, [100.0, 1.0]),
    ]

    def ss(n, values):
        total = sum(Fraction(v) for v in values)
        return sum(Fraction(v) ** 2 for v in values) - total * total / n

    pooled = sum(ss(n, values) for _, n, _, values in arms) / (40 + 30 + 50 - 3)
    analysis = _analyze(prepared_for_tests(arms))
    for posterior, (_, n, _, values) in zip(analysis["posteriors"], arms):
        assert posterior["mu"] == pytest.approx(sum(values) / n, rel=REL)
        assert posterior["sigma"] == pytest.approx(
            math.sqrt(float(pooled / n)), rel=REL
        )
    assert len(analysis["probability_to_be_best"]) == 3


def test_the_entry_is_the_pure_function_of_each_arms_sums():
    """``analyze_means`` reads each arm's (n, sum, sum of squares) and its
    control, and nothing else."""
    prepared = _f1()
    sums = [mean_arm_sums(arm[1], arm[3]) for arm in prepared.arms]
    assert bayesian_service._analyze_mean_sums(
        sums, 0, BayesianConfig(), DRAWS, SEED
    ) == _analyze(prepared)


def test_the_answer_is_the_same_in_any_unit():
    """The loss threshold is a fraction of the control's mean, so values 100
    times larger give the same decision: on F1 the treatment's expected loss
    is about 0.0007 (0.07 at 100 times), below 0.001 x 5.0 (x 500)."""
    one = _analyze(_f1())
    hundred = _analyze(_f1(100.0))
    assert hundred["probability_to_be_best"] == one["probability_to_be_best"]
    assert hundred["decision"] == one["decision"] == BayesianDecision.STOP_WINNER
    for big, small in zip(hundred["expected_loss"], one["expected_loss"]):
        assert big == pytest.approx(100 * small, rel=1e-9)
    assert hundred["expected_loss"][1] > BayesianConfig().loss_threshold


def test_the_stored_loss_threshold_is_a_fraction_of_the_control_mean():
    """0.0001 x 5.0 = 0.0005 is below the treatment's loss (about 0.0007):
    the same data then continue."""
    analysis = _analyze(_f1(), BayesianConfig(loss_threshold=0.0001))
    assert analysis["decision"] == BayesianDecision.CONTINUE
    assert 0.0005 < analysis["expected_loss"][1] < 0.005


@pytest.mark.parametrize("scale", [1.0, 100.0])
def test_the_rope_is_a_fraction_of_the_control_mean(scale):
    """Two arms of 20,000 users with the same values: their difference is
    well inside +/-5% of the control's mean, in any unit."""
    values = _values([(4.0 * scale, 5000), (6.0 * scale, 5000)])
    prepared = prepared_for_tests(
        [
            (CONTROL, 20_000, 10_000, values),
            (TREATMENT, 20_000, 10_000, values),
        ]
    )
    analysis = _analyze(prepared, BayesianConfig(rope=[-0.05, 0.05]))
    assert analysis["decision"] == BayesianDecision.STOP_EQUIVALENT
    assert analysis["decision_reason"] is None


def test_lower_is_better_reads_the_same_draws_negated():
    higher = _analyze(_f1())
    lower = _analyze(_f1(), lower_is_better=True)
    assert lower["probability_to_be_best"] == list(
        reversed(higher["probability_to_be_best"])
    )
    assert lower["posteriors"] == higher["posteriors"]
    # The control (5.0) is the lower mean: it leads, by a clear margin.
    assert lower["decision"] == BayesianDecision.STOP_WINNER
    assert lower["probability_to_be_best"][0] > 0.99


@pytest.mark.parametrize(
    "control",
    [
        pytest.param((CONTROL, 50, 0, []), id="no_control_values"),
        pytest.param((CONTROL, 50, 2, [5.0, -5.0]), id="values_that_add_up_to_0"),
    ],
)
@pytest.mark.parametrize(
    "config",
    [BayesianConfig(), BayesianConfig(rope=[-0.5, 0.5])],
    ids=["default", "with_a_rope"],
)
def test_a_control_mean_of_0_continues_and_says_why(control, config):
    """The thresholds are fractions of 0, so no rule can fire, however clear
    the treatment's lead: the decision is CONTINUE with the reason, and the
    posteriors are still reported."""
    treatment = (TREATMENT, 50, 50, [100.0, 101.0] * 25)
    analysis = _analyze(prepared_for_tests([control, treatment]), config)
    assert analysis["posteriors"][0]["mu"] == 0.0
    assert analysis["probability_to_be_best"][1] > 0.999
    assert analysis["decision"] == BayesianDecision.CONTINUE
    assert analysis["decision_reason"] == CONTROL_MEAN_ZERO == "control_mean_zero"


@pytest.mark.parametrize(
    "arms",
    [
        pytest.param(
            [(CONTROL, 1, 1, [5.0]), (TREATMENT, 50, 2, [1.0, 9.0])],
            id="one_control_user",
        ),
        pytest.param(
            [(CONTROL, 50, 2, [1.0, 9.0]), (TREATMENT, 1, 1, [5.0])],
            id="one_treatment_user",
        ),
        pytest.param([(CONTROL, 50, 0, []), (TREATMENT, 40, 0, [])], id="no_values"),
        pytest.param(
            [(CONTROL, 3, 3, [2.0, 2.0, 2.0]), (TREATMENT, 2, 2, [7.0, 7.0])],
            id="no_variance",
        ),
        pytest.param([(CONTROL, 50, 2, [1.0, 9.0])], id="no_treatment"),
    ],
)
def test_nothing_is_measured_below_two_users_or_without_variance(arms):
    analysis = _analyze(prepared_for_tests(arms))
    assert analysis["posteriors"] == analysis["probability_to_be_best"] == []
    assert analysis["expected_loss"] == analysis["credible_intervals"] == []
    assert analysis["decision"] is None
    assert analysis["decision_reason"] is None
    assert (analysis["seed"], analysis["n_samples"]) == (None, None)


def _same_value(variant: BinomialVariant, n: int, value: float):
    """An arm of ``n`` users who all have ``value``."""
    if value == 0.0:
        return (variant, n, 0, [])
    return (variant, n, n, [value] * n)


@pytest.mark.regression
@pytest.mark.parametrize(
    "control, treatment",
    [
        pytest.param((5, 0.1), (5, 0.1), id="0.1_in_both"),
        pytest.param((5, 9.99), (6, 9.99), id="9.99_in_both"),
        pytest.param((10, 12.34), (21, 12.34), id="12.34_in_both"),
        pytest.param((5, 0.1), (5, 0.0), id="0.1_against_0"),
        pytest.param((6, 9.99), (6, 19.99), id="9.99_against_19.99"),
        pytest.param((7, 1.1), (15, 2.2), id="1.1_against_2.2"),
    ],
)
def test_nothing_is_measured_when_each_arm_has_one_value(control, treatment):
    """Values with no exact binary form.  Rounding left each arm's sum of
    squared deviations a little off 0, so a variance was measured: posteriors
    a billionth wide, and for two different values a winner."""
    analysis = _analyze(
        prepared_for_tests(
            [_same_value(CONTROL, *control), _same_value(TREATMENT, *treatment)]
        )
    )
    assert analysis["posteriors"] == analysis["probability_to_be_best"] == []
    assert analysis["decision"] is None


@pytest.mark.regression
def test_an_arm_with_one_value_leaves_the_other_arms_spread_measured():
    """What rounding leaves is set to 0 in each arm, on that arm's scale: 10
    users at 999,999.91 leave a residue of about 0.002, which would widen
    the posteriors; set to 0, the variance is the treatment's alone, 10 users
    at 0 and 1: s2p = 2.5 / 18."""
    prepared = prepared_for_tests(
        [(CONTROL, 10, 10, [999999.91] * 10), (TREATMENT, 10, 10, [0.0, 1.0] * 5)]
    )
    analysis = _analyze(prepared)
    sigma = math.sqrt(2.5 / 18 / 10)
    assert [p["sigma"] for p in analysis["posteriors"]] == [
        pytest.approx(sigma, rel=1e-9),
        pytest.approx(sigma, rel=1e-9),
    ]
    assert analysis["decision"] == BayesianDecision.STOP_WINNER


@pytest.mark.parametrize(
    "raw",
    [[], [(CONTROL, 2, 1, [1.0])], {"arms": ()}, SimpleNamespace(arms=())],
    ids=["list", "rows", "dict", "object_with_arms"],
)
def test_only_the_arms_prepare_mean_arms_read_are_taken(raw):
    with pytest.raises(TypeError, match="PreparedMeanArms"):
        BayesianService().analyze_means(raw)


def test_arms_without_a_control_are_refused():
    prepared = prepared_for_tests(
        [
            (TREATMENT, 10, 1, [1.0]),
            (BinomialVariant("u", "Other", False), 10, 1, [2.0]),
        ]
    )
    with pytest.raises(ValueError, match="control"):
        BayesianService().analyze_means(prepared)


def test_a_seedless_call_is_keyed_by_the_posteriors():
    """As for a Beta posterior: the same data draw the same stream, other
    data another one."""
    first = BayesianService().analyze_means(_f1(), n_samples=2_000)
    again = BayesianService().analyze_means(_f1(), n_samples=2_000)
    other = BayesianService().analyze_means(_f1(2.0), n_samples=2_000)
    assert first == again
    assert first["seed"] != other["seed"]


def test_a_beta_posterior_keeps_its_fingerprint():
    """The seedless stream of a conversion's posteriors is unchanged."""
    posteriors = [{"alpha": 11.0, "beta": 91.0}, {"alpha": 21.0, "beta": 81.0}]
    assert bayesian_service.posterior_fingerprint(posteriors) == "11:91;21:81"


# ---------------------------------------------------------------------------
# Through the route (the results' Bayesian block and /bayesian)
# ---------------------------------------------------------------------------


def _route(monkeypatch, metric_type=MetricType.REVENUE, **config):
    session = harness.ViewsSession(harness.experiment())
    exp = session.experiment
    exp.metric_definitions[0].metric_type = metric_type
    exp.bayesian_config = config
    harness.install(session, monkeypatch)
    response = AnalysisService(session).compute_bayesian_results(
        exp, as_of=harness.AS_OF
    )
    assert session.unexpected == [], session.unexpected
    return response, exp


@pytest.mark.regression
def test_the_route_compares_the_means_of_a_revenue_metric(monkeypatch):
    """Both arms have the same share of buyers (0.10) and the means 5.0 and
    6.5: the treatment is best with probability F_3998(1.5 / se) = 0.99616,
    not about one half, and it is the winner."""
    response, exp = _route(monkeypatch)
    control, treatment = response.variant_results
    p_best = student_t.cdf(1.5 / math.sqrt(float(F1_POOLED / 1000)), F1_DF)
    assert _within_monte_carlo(treatment.probability_to_be_best, p_best, p_best)
    # Exact at the route's fixed seed (the experiment, the day, 100,000).
    assert treatment.probability_to_be_best == 0.99619
    assert (control.posterior.mean, treatment.posterior.mean) == (5.0, 6.5)
    for row in (control, treatment):
        assert row.posterior.family == "student_t"
        assert (row.posterior.alpha, row.posterior.beta) == (None, None)
    assert response.analysis == "mean"
    assert str(response.metric_id) == harness.METRIC_ID
    assert response.decision == BayesianDecision.STOP_WINNER
    assert response.decision_reason is None
    assert response.n_samples == BAYESIAN_N_SAMPLES
    assert exp.bayesian_decision == "STOP_WINNER"


@pytest.mark.regression
def test_the_route_reads_a_lower_is_better_mean_in_its_direction(monkeypatch):
    """The same data with the metric lower-is-better: the control's 5.0 is
    the better mean, best in the same 99.6% of the draws, and the winner."""
    session = harness.ViewsSession(harness.experiment())
    exp = session.experiment
    exp.metric_definitions[0].lower_is_better = True
    harness.install(session, monkeypatch)
    response = AnalysisService(session).compute_bayesian_results(
        exp, as_of=harness.AS_OF
    )
    assert session.unexpected == [], session.unexpected
    higher, _ = _route(monkeypatch)
    control, treatment = response.variant_results
    assert control.probability_to_be_best == (
        higher.variant_results[1].probability_to_be_best
    )
    assert control.probability_to_be_best > 0.99 > treatment.probability_to_be_best
    assert response.decision == BayesianDecision.STOP_WINNER
    assert [r.posterior.mean for r in response.variant_results] == [5.0, 6.5]


def test_the_route_does_not_read_the_prior_for_a_mean(monkeypatch):
    default, _ = _route(monkeypatch)
    other, _ = _route(monkeypatch, alpha=50.0, beta=2.0)
    assert other.model_dump() == default.model_dump()


def test_the_route_reads_the_stored_loss_threshold_as_a_fraction(monkeypatch):
    response, exp = _route(monkeypatch, loss_threshold=0.0001)
    assert response.decision == BayesianDecision.CONTINUE
    assert exp.bayesian_decision == "CONTINUE"


def test_a_count_metric_is_compared_by_its_number_of_events(monkeypatch):
    """A count metric's value is the user's number of events (1 for each
    buyer here), so both means are 0.1: no winner."""
    response, _ = _route(monkeypatch, MetricType.COUNT)
    assert response.analysis == "mean"
    assert [r.posterior.mean for r in response.variant_results] == [0.1, 0.1]
    assert response.decision == BayesianDecision.CONTINUE


def test_a_conversion_metric_keeps_its_beta_analysis(monkeypatch):
    """The same dataset with a conversion primary: 200 of 2,000 in each arm,
    the same numbers as ``BayesianService.analyze`` gives them."""
    response, exp = _route(monkeypatch, MetricType.CONVERSION)
    expected = BayesianService().analyze(
        [{"conversions": 200, "total": 2000}] * 2,
        n_samples=BAYESIAN_N_SAMPLES,
        seed=response.seed,
    )
    assert response.analysis == "proportion"
    assert str(response.metric_id) == harness.METRIC_ID
    assert response.decision_reason is None
    assert response.decision == expected["decision"]
    for row, posterior, p, loss in zip(
        response.variant_results,
        expected["posteriors"],
        expected["probability_to_be_best"],
        expected["expected_loss"],
    ):
        assert row.posterior.family == "beta"
        assert (row.posterior.alpha, row.posterior.beta) == (
            posterior["alpha"],
            posterior["beta"],
        )
        assert (row.probability_to_be_best, row.expected_loss) == (p, loss)


def test_a_mean_metric_without_a_control_variant_measures_nothing(monkeypatch):
    session = harness.ViewsSession(harness.experiment())
    exp = session.experiment
    for variant in exp.variants:
        variant.is_control = False
    harness.install(session, monkeypatch)
    response = AnalysisService(session).compute_bayesian_results(
        exp, as_of=harness.AS_OF
    )
    assert session.unexpected == [], session.unexpected
    assert response.is_enabled is True
    assert response.analysis == "mean"
    assert (response.variant_results, response.decision) == ([], None)
    assert exp.bayesian_decision is None
