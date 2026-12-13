"""The sample-size plan of a revenue, count, duration or custom metric is for
its mean per assigned user (#2214).

``GET /results/{id}/sample-size`` planned every metric as the share of users
who sent its event.  For a metric ``/results`` analyses as a mean it now plans
a two-sample z-test on the mean per assigned user (``analysed_as`` ``mean``):
``PowerCalculatorService._sample_size_means``, the Power Calculator's mean
plan, for a difference of ``mde`` times the baseline mean's size.  The
baseline is the control's mean and standard deviation over every assigned
user, users with no value counted as 0, read by ``prepare_mean_arms`` as
``/results`` reads them, or ``baseline_mean`` and ``baseline_std_dev`` when
sent.

The datasets are ``mean_metrics_harness``'s, with no database.  The expected
numbers come from ``mean_metrics_harness.reference`` (exact fractions) and
statsmodels, never from product code.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from scipy.stats import norm
from statsmodels.stats.power import NormalIndPower, TTestIndPower

from backend.app.api import deps
from backend.app.api.v1.endpoints import results as results_module
from backend.app.core.finite_json import FINITE_NUMBER_MESSAGE, FINITE_NUMBER_TYPE
from backend.app.main import app
from backend.app.models.experiment import MetricType
from backend.app.models.user import User, UserRole
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.mean_arms import control_mean_and_std_dev, prepared_for_tests
from backend.app.services.power_calculator_service import (
    PowerCalculatorService,
    compute_power_means,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

CONTROL = harness.CONTROL_ID
ALPHA = 0.05
POWER = 0.80


def _session(monkeypatch, **metric_fields):
    """The harness dataset as a session, its readers installed."""
    session = harness.ViewsSession(harness.experiment())
    for name, value in metric_fields.items():
        setattr(session.experiment.metric_definitions[0], name, value)
    harness.install(session, monkeypatch)
    return session


def _control_values(monkeypatch, values):
    """The control's per-user values read as ``values`` (the treatment's are
    the dataset's)."""
    original = AnalysisService.value_totals

    def value_totals(self, experiment_id, variant_id, events):
        if str(variant_id) == CONTROL:
            return list(values)
        return original(self, experiment_id, variant_id, events)

    monkeypatch.setattr(AnalysisService, "value_totals", value_totals)


def _plan(session, **params):
    plan = harness.sample_size_plan(session, **params)
    assert session.unexpected == [], session.unexpected
    return plan


def _reference_control():
    """The control's mean and standard deviation (ddof 1) by hand."""
    reference = harness.reference()
    return (
        float(reference.means[CONTROL]),
        math.sqrt(float(reference.variances[CONTROL])),
    )


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_a_mean_metric_is_planned_on_its_mean_and_spread_per_user(monkeypatch):
    """On ``SHARE_IS_NOT_THE_MEAN`` the control's mean is 5.0 and its standard
    deviation 15.33 over its 2,000 users, zeros counted.  The share-of-users
    plan answered ``analysed_as`` ``conversion`` from the 10% buyers.

    The plan is ``_sample_size_means``, whose z_alpha is as in the power
    guide's The Formula: it leaves out a significant result in the wrong
    direction, so a two-sided solver can give one user fewer.  It is
    statsmodels' ``NormalIndPower`` one-sided at alpha / 2 to 1e-8, so its
    ceiling is exactly that one's, at every MDE.  The two-sided
    ``NormalIndPower`` also counts the wrong direction, 0.15 users at the
    default 5% (59,052.96 against 59,053.10), so its ceiling is one less
    there; at 10% both give 14,764.  ``TTestIndPower`` (14,765 at 10%) is a
    t-test, which this plan is not."""
    mean, std_dev = _reference_control()
    assert (mean, round(std_dev, 6)) == (5.0, 15.333544)
    effect = 0.05 * mean / std_dev
    one_sided = NormalIndPower().solve_power(
        effect_size=effect, alpha=ALPHA / 2, power=POWER, alternative="larger"
    )
    two_sided = NormalIndPower().solve_power(
        effect_size=effect, alpha=ALPHA, power=POWER, alternative="two-sided"
    )
    session = _session(monkeypatch)

    plan = _plan(session)
    assert plan.required_sample_size_per_variant == math.ceil(one_sided) == 59054
    assert math.ceil(two_sided) == 59053
    assert one_sided - two_sided == pytest.approx(0.1446, abs=1e-3)
    assert plan.analysed_as == "mean"
    assert plan.baseline_rate is None
    assert (plan.baseline_mean, plan.baseline_users) == (5.0, 2000)
    assert plan.baseline_std_dev == pytest.approx(std_dev, rel=1e-12)
    assert (plan.baseline_source, plan.mde, plan.mde_source) == (
        "observed",
        0.05,
        "default",
    )
    assert plan.mde_absolute == 0.25
    assert plan.unavailable_reason is None
    assert plan.achieved_power == pytest.approx(
        NormalIndPower().power(
            effect_size=effect, nobs1=2000, alpha=ALPHA / 2, alternative="larger"
        ),
        rel=1e-9,
    )
    assert plan.current_sample_size_per_variant == 2000
    assert plan.is_adequate is False

    wider = _plan(session, mde=0.1)
    effect = 0.1 * mean / std_dev
    assert wider.required_sample_size_per_variant == 14764
    assert wider.required_sample_size_per_variant == math.ceil(
        NormalIndPower().solve_power(
            effect_size=effect, alpha=ALPHA, power=POWER, alternative="two-sided"
        )
    )
    assert (
        math.ceil(
            TTestIndPower().solve_power(
                effect_size=effect, alpha=ALPHA, power=POWER, alternative="two-sided"
            )
        )
        == 14765
    )


def test_a_sent_baseline_mean_and_standard_deviation_are_planned_from(monkeypatch):
    """12.40 per user with a standard deviation of 58.20, the Sample Size
    tab's example: 5% plans 12.40 -> 13.02.  Nothing about the control is
    reported, as for a sent conversion rate."""
    plan = _plan(_session(monkeypatch), baseline_mean=12.4, baseline_std_dev=58.2)
    effect = 0.05 * 12.4 / 58.2
    assert plan.analysed_as == "mean"
    assert (plan.baseline_mean, plan.baseline_std_dev) == (12.4, 58.2)
    assert (plan.baseline_source, plan.baseline_users) == ("request", None)
    assert plan.mde_absolute == pytest.approx(0.62, rel=1e-12)
    assert plan.required_sample_size_per_variant == math.ceil(
        NormalIndPower().solve_power(
            effect_size=effect, alpha=ALPHA / 2, power=POWER, alternative="larger"
        )
    )


def test_a_negative_baseline_mean_plans_a_change_of_its_size(monkeypatch):
    """A metric that is mostly refunds can have a negative mean: the change
    planned for is the MDE times its size, as for the same positive mean."""
    session = _session(monkeypatch)
    negative = _plan(session, baseline_mean=-12.4, baseline_std_dev=58.2)
    positive = _plan(session, baseline_mean=12.4, baseline_std_dev=58.2)
    assert negative.required_sample_size_per_variant == (
        positive.required_sample_size_per_variant
    )
    assert negative.mde_absolute == positive.mde_absolute


@pytest.mark.parametrize(
    "metric_type", [MetricType.COUNT, MetricType.DURATION, MetricType.CUSTOM]
)
def test_every_mean_type_is_planned_as_a_mean(monkeypatch, metric_type):
    """A count metric's value is each user's number of events (every buyer 1
    here), the others' the total of their values, as ``/results`` reads them."""
    plan = _plan(_session(monkeypatch, metric_type=metric_type))
    assert plan.analysed_as == "mean"
    if metric_type == MetricType.COUNT:
        # 200 of 2,000 users with 1 event: mean 0.1, variance 0.09 * 2000 / 1999.
        assert plan.baseline_mean == pytest.approx(0.1, rel=1e-12)
        assert plan.baseline_std_dev == pytest.approx(
            math.sqrt(0.09 * 2000 / 1999), rel=1e-12
        )
    else:
        assert plan.baseline_mean == 5.0


def test_a_conversion_metric_is_still_planned_as_a_conversion(monkeypatch):
    plan = _plan(_session(monkeypatch, metric_type=MetricType.CONVERSION))
    assert plan.analysed_as == "conversion"
    assert (plan.baseline_mean, plan.baseline_std_dev) == (None, None)
    assert plan.baseline_rate == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# Nothing to plan from
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    "values",
    [
        pytest.param([], id="no-control-value"),
        pytest.param([25.0, -25.0], id="refunds-add-up-to-0"),
    ],
)
def test_a_control_mean_of_zero_gives_control_mean_zero(monkeypatch, values):
    """No effect is relative to a mean of 0: a control with no value yet, and
    one whose purchases and refunds add up to 0, give no plan and the reason,
    with 200."""
    session = _session(monkeypatch)
    _control_values(monkeypatch, values)
    plan = _plan(session)
    assert plan.unavailable_reason == "control_mean_zero"
    assert plan.required_sample_size_per_variant is None
    assert plan.achieved_power is None
    assert (plan.baseline_mean, plan.baseline_std_dev, plan.baseline_source) == (
        None,
        None,
        None,
    )
    assert plan.baseline_users == 2000
    assert plan.analysed_as == "mean"


@pytest.mark.parametrize(
    "value",
    [pytest.param(7.0, id="7"), pytest.param(0.1, id="0.1-inexact")],
)
def test_a_control_whose_values_do_not_vary_gives_control_std_dev_zero(
    monkeypatch, value
):
    """Every control user with the same value: no spread to plan from.  0.1
    has no exact binary form, and its rounding residue is still 0
    (``mean_arms.WITHIN_ROUNDING``)."""
    session = _session(monkeypatch)
    _control_values(monkeypatch, [value] * harness.USERS_PER_ARM)
    plan = _plan(session)
    assert plan.unavailable_reason == "control_std_dev_zero"
    assert plan.required_sample_size_per_variant is None
    assert plan.baseline_mean is None


@pytest.mark.regression
def test_one_control_user_gives_control_std_dev_zero(monkeypatch):
    """One control user so far: one value has no spread to plan from, even
    when it is not 0."""
    control = harness.SHARE_IS_NOT_THE_MEAN[0]
    one = harness.DatasetUser(
        control.user_id, control.variant_id, control.assigned_at, "web", 40.0
    )
    treatment = [
        u for u in harness.SHARE_IS_NOT_THE_MEAN if u.variant_id == harness.TREATMENT_ID
    ]
    monkeypatch.setattr(harness, "SHARE_IS_NOT_THE_MEAN", tuple([one] + treatment))
    plan = _plan(_session(monkeypatch))
    assert (plan.baseline_users, plan.unavailable_reason) == (1, "control_std_dev_zero")
    assert plan.required_sample_size_per_variant is None


def test_a_control_with_no_users_gives_no_control_data(monkeypatch):
    """The control's id has no assignment: nothing is read for it."""
    session = _session(monkeypatch)
    monkeypatch.setattr(
        session.experiment.variants[0], "id", "ffffffff-0000-4000-8000-0000000000aa"
    )
    plan = _plan(session)
    assert plan.unavailable_reason == "no_control_data"
    assert plan.analysed_as == "mean"
    assert plan.baseline_users is None


def test_an_observed_baseline_too_small_for_a_size_gives_effect_too_small(
    monkeypatch,
):
    """A mean of 5e-304 with a spread of 3e-152: the square of the difference
    planned for underflows to 0, so there is no finite size.  Observed, it is
    a reason (200), as for a conversion rate, and the baseline is reported."""
    session = _session(monkeypatch)
    _control_values(monkeypatch, [1e-150, -1e-150, 1e-300])
    plan = _plan(session)
    assert plan.unavailable_reason == "effect_too_small"
    assert plan.required_sample_size_per_variant is None
    assert plan.baseline_mean == pytest.approx(5e-304, rel=1e-12)
    assert plan.baseline_source == "observed"


# ---------------------------------------------------------------------------
# The statistic takes only the arms prepare_mean_arms reads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "not_arms",
    [
        pytest.param(SimpleNamespace(arms=()), id="namespace"),
        pytest.param({"arms": ()}, id="dict"),
        pytest.param(None, id="none"),
    ],
)
def test_the_control_moments_take_only_the_prepared_arms(not_arms):
    with pytest.raises(TypeError):
        control_mean_and_std_dev(not_arms)


def test_the_control_moments_are_over_every_assigned_user():
    """Two values over 4 users: the other two are 0."""
    control = BinomialVariant(CONTROL, "Control", True)
    n, mean, std_dev = control_mean_and_std_dev(
        prepared_for_tests([(control, 4, 2, [10.0, 30.0])])
    )
    assert (n, mean) == (4, 10.0)
    assert std_dev == pytest.approx(math.sqrt((0 + 400 + 100 + 100) / 3), rel=1e-12)


def test_the_power_is_the_exact_inverse_of_the_mean_plan():
    """At the planned size the power is at least the target, one user fewer
    it is below it."""
    for delta, std, alpha, power in (
        (0.25, 15.3335, 0.05, 0.8),
        (2.25, 12.0, 0.01, 0.9),
        (1e-3, 2.0, 0.025, 0.95),
    ):
        n = PowerCalculatorService._sample_size_means(
            0.0, delta, std, alpha, power, True
        )
        assert compute_power_means(n, delta, std, alpha, True) >= power
        assert compute_power_means(n - 1, delta, std, alpha, True) < power
        z = math.sqrt(n) * delta / (std * math.sqrt(2)) - norm.ppf(1 - alpha / 2)
        assert compute_power_means(n, delta, std, alpha, True) == norm.cdf(z)
    assert compute_power_means(0, 1.0, 1.0, 0.05, True) == 0.0


# ---------------------------------------------------------------------------
# The 422s
# ---------------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    """The routes on the harness dataset, signed in as an analyst."""
    user = MagicMock(spec=User)
    user.id = 1
    user.username = "analyst"
    user.email = "analyst@example.com"
    user.role = UserRole.ANALYST
    user.is_active = True
    user.is_superuser = False
    user.hashed_password = "hashed"
    holder = SimpleNamespace(session=_session(monkeypatch))

    app.dependency_overrides[deps.get_current_active_user] = lambda: user
    app.dependency_overrides[deps.get_current_user] = lambda: user
    app.dependency_overrides[deps.require_experiment_read] = lambda: None
    app.dependency_overrides[deps.get_db] = lambda: holder.session
    try:
        test_client = TestClient(app, raise_server_exceptions=False)
        test_client.holder = holder
        yield test_client
    finally:
        app.dependency_overrides = {}


URL = f"/api/v1/results/{harness.EXPERIMENT_ID}/sample-size"


def _refused(client, **params):
    response = client.get(URL, params=params)
    assert response.status_code == 422, response.text
    return response.json()["detail"]


@pytest.mark.regression
def test_one_of_the_two_alone_answers_422(client):
    assert _refused(client, baseline_mean=12.4) == (
        results_module.MEAN_BASELINE_PAIR_MESSAGE
    )
    assert _refused(client, baseline_std_dev=58.2) == (
        results_module.MEAN_BASELINE_PAIR_MESSAGE
    )


@pytest.mark.regression
@pytest.mark.parametrize("metric_type", [MetricType.CONVERSION, None])
def test_the_two_on_a_metric_that_is_not_a_mean_answer_422(client, metric_type):
    """A conversion primary metric, and an experiment with no metric."""
    experiment = client.holder.session.experiment
    if metric_type is None:
        experiment.metric_definitions = []
    else:
        experiment.metric_definitions[0].metric_type = metric_type
    assert _refused(client, baseline_mean=12.4, baseline_std_dev=58.2) == (
        results_module.MEAN_BASELINE_NEEDS_MEAN_METRIC_MESSAGE
    )


@pytest.mark.regression
def test_a_conversion_rate_on_a_mean_metric_answers_422(client):
    assert _refused(client, baseline_conversion_rate=0.12) == (
        results_module.CONVERSION_BASELINE_ON_A_MEAN_MESSAGE
    )


@pytest.mark.regression
@pytest.mark.parametrize("zero", ["0", "-0.0", "0e5"])
def test_a_baseline_mean_of_zero_answers_422(client, zero):
    assert _refused(client, baseline_mean=zero, baseline_std_dev=58.2) == (
        results_module.MEAN_BASELINE_ZERO_MESSAGE
    )


@pytest.mark.parametrize(
    "baseline_mean, baseline_std_dev",
    [
        pytest.param(1e-300, 1.0, id="difference-underflows"),
        pytest.param(1.0, 1e300, id="variance-overflows"),
        pytest.param(1e300, 1e-300, id="size-underflows"),
    ],
)
def test_a_sent_baseline_with_no_finite_size_answers_422(
    client, baseline_mean, baseline_std_dev
):
    assert _refused(
        client, baseline_mean=baseline_mean, baseline_std_dev=baseline_std_dev
    ) == (results_module.MEAN_SAMPLE_SIZE_NOT_FINITE_MESSAGE)


@pytest.mark.regression
@pytest.mark.parametrize("parameter", ["baseline_mean", "baseline_std_dev"])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e400", "-1e400"])
def test_a_value_that_is_not_a_finite_number_answers_422(client, parameter, value):
    """Refused before the handler runs, at the parameter, with the text every
    number parameter of the API answers (#1742); the other parameter is sent
    as a valid number."""
    params = {"baseline_mean": 12.4, "baseline_std_dev": 58.2, parameter: value}
    detail = _refused(client, **params)
    assert isinstance(detail, list), f"answered by the handler, not refused: {detail}"
    (error,) = detail
    assert error["loc"] == ["query", parameter]
    assert (error["type"], error["msg"]) == (FINITE_NUMBER_TYPE, FINITE_NUMBER_MESSAGE)


@pytest.mark.parametrize("std_dev", ["0", "-1", "-58.2"])
def test_a_standard_deviation_that_is_not_above_zero_answers_422(client, std_dev):
    (error,) = _refused(client, baseline_mean=12.4, baseline_std_dev=std_dev)
    assert (error["loc"], error["type"]) == (
        ["query", "baseline_std_dev"],
        "greater_than",
    )


def test_each_sentence_is_its_own_and_fixed():
    """Five different sentences, each a constant, so none repeats a value
    sent or names an id."""
    sentences = [
        results_module.MEAN_BASELINE_PAIR_MESSAGE,
        results_module.MEAN_BASELINE_NEEDS_MEAN_METRIC_MESSAGE,
        results_module.CONVERSION_BASELINE_ON_A_MEAN_MESSAGE,
        results_module.MEAN_BASELINE_ZERO_MESSAGE,
        results_module.MEAN_SAMPLE_SIZE_NOT_FINITE_MESSAGE,
    ]
    assert len(set(sentences)) == len(sentences)
    for sentence in sentences:
        assert "{" not in sentence and "%" not in sentence, sentence


def test_a_valid_request_answers_200(client):
    response = client.get(URL, params={"baseline_mean": 12.4, "baseline_std_dev": 58.2})
    assert response.status_code == 200, response.text
    assert response.json()["analysed_as"] == "mean"
