"""
CUPED of a revenue, count, duration or custom metric (#2214).

``mean_arms.prepare_cuped_mean_arms`` reads each assigned user's value
``y`` (0 for none) and their history ``x`` (0 for none), and sums them centred
on their means over every assigned user; ``cuped_mean_metric_result``
compares the arms on those sums with ``cuped_metric_result`` and adds the
centre back to each adjusted mean.  These tests feed it values in hand (the
readers replaced), so every number is known, and hold it to:

* statsmodels' ``y ~ C(arm) + x``: theta, the effect and both adjusted means
  to 1e-9, on zero-inflated revenue with a value covariate and with a count
  covariate at 3,000 users per arm; the standard error to 1e-9 against the
  per-arm residual variance it is, and within 3% of HC2; and an A/A run
  inside the binomial 99.9% band;
* the covariate by the covariate metric's type: a count metric's number of
  history events, a revenue, duration or custom metric's value total, any
  other metric's 1;
* no history is ``x`` 0, and the user stays in ``n``;
* the same answer for ``y + B`` and ``x + B`` with B up to 1e12, the means
  moving by B: sums of values near ``VALUE_BOUND`` keep their precision;
* on the shared dataset (``mean_metrics_harness``) under winsorization: the
  rows unadjusted on the capped values, with the object ``/results`` reads.

Every random number generator is seeded, and nothing here asserts a timing.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Dict, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import pytest
import statsmodels.formula.api as smf
from scipy.stats import binom

from backend.app.services import mean_arms
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.event_matching import CovariateHistory
from backend.app.services.mean_arms import (
    PreparedMeanArms,
    cuped_mean_metric_result,
    prepare_cuped_mean_arms,
    prepare_mean_arms,
    prepared_for_tests,
    winsorization_dict,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = pytest.mark.unit

CONTROL, TREATMENT = "control", "treatment"
EXPERIMENT = SimpleNamespace(id="e-cuped-mean", variance_reduction_config=None)


def _metric(metric_type: str, name: str = "Revenue") -> SimpleNamespace:
    return SimpleNamespace(
        id=f"m-{metric_type}",
        name=name,
        event_name="purchase",
        metric_type=metric_type,
        conversion_window_hours=None,
    )


def _users(name: str, n: int) -> list:
    return [f"{name}-{i:06d}" for i in range(n)]


def _prepare(
    monkeypatch: pytest.MonkeyPatch,
    ys: Dict[str, Sequence[float]],
    history: Optional[Dict[str, Tuple[int, float]]],
    *,
    covariate_type: str = "revenue",
    metric_type: str = "revenue",
    experiment: SimpleNamespace = EXPERIMENT,
) -> PreparedMeanArms:
    """``prepare_cuped_mean_arms`` on each arm's users' values ``ys`` (a user
    whose value is 0 has none), with ``history`` per user as
    ``(events, value)``."""
    assigned = {name: _users(name, len(values)) for name, values in ys.items()}
    values = {
        name: {u: float(v) for u, v in zip(assigned[name], ys[name]) if v != 0}
        for name in ys
    }

    def value_map(_db, experiment_id, variant_id, metric):
        assert experiment_id == experiment.id
        return values[variant_id]

    monkeypatch.setattr(mean_arms, "_value_map", value_map)
    counts = [
        {
            "variant_id": name,
            "variant_name": name,
            "is_control": name == CONTROL,
            "conversions": len(values[name]),
        }
        for name in ys
    ]
    return prepare_cuped_mean_arms(
        SimpleNamespace(db=None),
        experiment,
        _metric(metric_type),
        counts,
        assigned,
        history=(
            None
            if history is None
            else {u: CovariateHistory(e, v) for u, (e, v) in history.items()}
        ),
        covariate_metric=_metric(covariate_type, "History"),
    )


def _rows(prepared, *, adjust=True, level=0.95):
    return cuped_mean_metric_result(
        prepared, level, "none", metric=_metric("revenue"), adjust=adjust
    )


def _draw(rng, n, *, lift=0.0):
    """One arm of zero-inflated revenue (``harness.ZERO_INFLATED_REVENUE``)
    and its history: a buyer has history with probability 0.6, anyone else
    0.2; its value is half the user's own spend plus lognormal(2, 1), its
    events 1 plus Poisson(1 + spend / 20).  The treatment's spend is
    ``1 + lift`` times what it would have been; its history is not."""
    buyers, totals = harness.ZERO_INFLATED_REVENUE(rng, n)
    spend = np.zeros(n)
    spend[:buyers] = totals
    rng.shuffle(spend)
    has = rng.random(n) < np.where(spend > 0, 0.6, 0.2)
    events = np.where(has, 1 + rng.poisson(1 + spend / 20.0), 0)
    value = np.where(has, 0.5 * spend + rng.lognormal(2.0, 1.0, n), 0.0)
    return spend * (1.0 + lift), has, events, value


def _arms(rng, n_control, n_treatment, *, lift=0.2):
    drawn = {
        CONTROL: _draw(rng, n_control),
        TREATMENT: _draw(rng, n_treatment, lift=lift),
    }
    ys = {name: d[0] for name, d in drawn.items()}
    history = {}
    for name, (_, has, events, value) in drawn.items():
        for user, h, e, v in zip(_users(name, len(has)), has, events, value):
            if h:
                history[user] = (int(e), float(v))
    return drawn, ys, history


def _ols(drawn, covariate):
    """statsmodels' ``y ~ C(arm) + x`` on every user, the control as the base,
    with ``x`` the history's value total or its number of events."""
    frames = [
        pd.DataFrame(
            {
                "y": y,
                "x": (value if covariate == "value" else events).astype(float),
                "arm": name,
            }
        )
        for name, (y, _, events, value) in drawn.items()
    ]
    data = pd.concat(frames, ignore_index=True)
    return data, smf.ols("y ~ C(arm, Treatment('control')) + x", data=data)


TERM = "C(arm, Treatment('control'))[T.treatment]"


# ---------------------------------------------------------------------------
# Against OLS
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("covariate", ["value", "count"])
def test_theta_the_effect_and_the_means_are_ols(monkeypatch, covariate):
    """3,000 and 3,600 users of zero-inflated revenue with a 20% lift, the
    history read as a revenue metric's value total or a count metric's number
    of events."""
    rng = np.random.default_rng(2214_7 if covariate == "value" else 2214_8)
    drawn, ys, history = _arms(rng, 3000, 3600)

    prepared = _prepare(
        monkeypatch,
        ys,
        history,
        covariate_type="revenue" if covariate == "value" else "count",
    )
    [row] = _rows(prepared)

    data, model = _ols(drawn, covariate)
    fit = model.fit()
    hc2 = model.fit(cov_type="HC2")
    x_mean = float(data["x"].mean())
    control_mean = fit.params["Intercept"] + fit.params["x"] * x_mean
    assert row["theta"] == pytest.approx(fit.params["x"], rel=1e-9)
    assert abs(row["theta"]) > 0.05
    assert row["adjusted_effect"] == pytest.approx(fit.params[TERM], rel=1e-9)
    assert row["adjusted_control_mean"] == pytest.approx(control_mean, rel=1e-9)
    assert row["adjusted_treatment_mean"] == pytest.approx(
        control_mean + fit.params[TERM], rel=1e-9
    )
    # The standard error is each arm's residual variance about the pooled
    # slope over its size (``cuped_metric_result``), worked out here from the
    # raw rows: that formula is the gate, with the A/A band below.  It treats
    # the pooled slope as known.  Under unequal variances the slope's error
    # moves with the arms' means, which HC2 counts and this does not, so the
    # two differ by an amount that shrinks as 1/sqrt(n): on these two draws
    # under 1%, on other draws of zero-inflated revenue at 3,000 per arm by
    # several percent.  HC2 is a sanity band here, not a pin.
    residual = {
        name: y - row["theta"] * (value if covariate == "value" else events)
        for name, (y, _, events, value) in drawn.items()
    }
    se = math.sqrt(sum(np.var(r, ddof=1) / len(r) for r in residual.values()))
    assert row["adjusted_se"] == pytest.approx(se, rel=1e-9)
    assert row["adjusted_se"] == pytest.approx(hc2.bse[TERM], rel=3e-2)
    assert row["unadjusted_effect"] == pytest.approx(
        drawn[TREATMENT][0].mean() - drawn[CONTROL][0].mean(), rel=1e-9
    )
    assert row["variance_reduction_pct"] > 1.0


def test_an_aa_run_is_inside_the_binomial_band(monkeypatch):
    """1,000 A/A runs of 1,000 users per arm, history read by value: the
    false positives at 0.05 are inside the binomial 99.9% band."""
    rng = np.random.default_rng(22147)
    runs = 1000
    false_positives = 0
    for _ in range(runs):
        _, ys, history = _arms(rng, 1000, 1000, lift=0.0)
        [row] = _rows(_prepare(monkeypatch, ys, history))
        false_positives += row["is_significant"]
    low, high = binom.ppf(0.0005, runs, 0.05), binom.ppf(0.9995, runs, 0.05)
    assert low <= false_positives <= high, (false_positives, low, high)


# ---------------------------------------------------------------------------
# The covariate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "covariate_type, expected",
    [
        ("count", [3.0, 2.0, 0.0, 0.0]),
        ("revenue", [30.0, 7.5, 0.0, 0.0]),
        ("duration", [30.0, 7.5, 0.0, 0.0]),
        ("custom", [30.0, 7.5, 0.0, 0.0]),
        ("conversion", [1.0, 1.0, 0.0, 0.0]),
    ],
)
def test_the_covariate_is_read_by_the_covariate_metrics_type(
    monkeypatch, covariate_type, expected
):
    """Per user (control's first two, the treatment's first two): history of
    3 events worth 30, of 2 worth 7.5, none, none.  Each arm's sums are those
    of that x, centred on its mean over the four users."""
    ys = {CONTROL: [10.0, 0.0], TREATMENT: [4.0, 2.0]}
    history = {"control-000000": (3, 30.0), "control-000001": (2, 7.5)}

    prepared = _prepare(monkeypatch, ys, history, covariate_type=covariate_type)

    x = np.array(expected)
    centre = math.fsum(expected) / 4
    assert prepared.cuped.x_centre == centre
    control, treatment = prepared.cuped.arms
    assert control[3] == pytest.approx(math.fsum(x[:2] - centre), abs=1e-12)
    assert control[5] == pytest.approx(math.fsum((x[:2] - centre) ** 2), rel=1e-15)
    assert treatment[3] == pytest.approx(math.fsum(x[2:] - centre), abs=1e-12)
    assert prepared.cuped.with_history == (2, 0)


@pytest.mark.regression
def test_a_user_with_no_history_is_x_zero_and_stays_in_n(monkeypatch):
    """Five users per arm, history for two of the control's only: every arm
    keeps its 5 users, and the sums are those of x 0 for the other eight."""
    ys = {CONTROL: [5.0, 0.0, 7.0, 0.0, 1.0], TREATMENT: [6.0, 2.0, 0.0, 0.0, 9.0]}
    history = {"control-000000": (1, 4.0), "control-000002": (2, 6.0)}

    prepared = _prepare(monkeypatch, ys, history)

    x = {CONTROL: [4.0, 0.0, 6.0, 0.0, 0.0], TREATMENT: [0.0] * 5}
    y = ys
    x_centre = 10.0 / 10
    y_centre = 30.0 / 10
    assert (prepared.cuped.x_centre, prepared.cuped.y_centre) == (x_centre, y_centre)
    for (variant, n, sy, sx, syy, sxx, sxy), name in zip(
        prepared.cuped.arms, (CONTROL, TREATMENT)
    ):
        xs = [v - x_centre for v in x[name]]
        yc = [v - y_centre for v in y[name]]
        assert (variant.id, n) == (name, 5)
        assert (sy, sx) == (math.fsum(yc), math.fsum(xs))
        assert syy == math.fsum(v * v for v in yc)
        assert sxx == math.fsum(v * v for v in xs)
        assert sxy == math.fsum(a * b for a, b in zip(yc, xs))
    assert [n for _, n, _, _ in prepared.arms] == [5, 5]
    [row] = _rows(prepared)
    assert (row["control_sample_size"], row["treatment_sample_size"]) == (5, 5)


def test_the_arms_hold_each_arms_users_and_values(monkeypatch):
    ys = {CONTROL: [5.0, 0.0, 7.0], TREATMENT: [0.0, 2.0]}
    prepared = _prepare(monkeypatch, ys, None)
    assert [
        (variant.id, n, converted, sorted(values))
        for variant, n, converted, values in prepared.arms
    ] == [(CONTROL, 3, 2, [5.0, 7.0]), (TREATMENT, 2, 1, [2.0])]
    assert prepared.cuped.with_history == (0, 0)
    assert prepared.cuped.x_centre == 0.0


# ---------------------------------------------------------------------------
# Precision: the same answer for values near VALUE_BOUND
# ---------------------------------------------------------------------------


def _shifted(rng_seed: int, shift: float):
    """2,000 and 2,500 users, every one with a value and a history: integers
    in [-1,000, 1,000] plus ``shift``, the history's correlated with the
    value."""
    rng = np.random.default_rng(rng_seed)
    ys, history = {}, {}
    for name, n, lift in ((CONTROL, 2000, 0), (TREATMENT, 2500, 37)):
        x = rng.integers(-1000, 1001, n)
        y = np.clip(x // 2 + rng.integers(-500, 501, n) + lift, -1000, 1000)
        ys[name] = [float(v) + shift for v in y]
        for user, value in zip(_users(name, n), x):
            history[user] = (1, float(value) + shift)
    return ys, history


@pytest.mark.regression
@pytest.mark.parametrize("shift", [1e6, 1e9, 1e11, 1e12])
def test_values_near_the_bound_give_the_same_answer(monkeypatch, shift):
    """Adding ``shift`` to every user's value and history changes nothing but
    the two means, which move by it (to two units in its last place)."""
    [base] = _rows(_prepare(monkeypatch, *_shifted(7, 0.0)))
    [moved] = _rows(_prepare(monkeypatch, *_shifted(7, shift)))

    assert base["unavailable_reason"] is None
    assert moved["unavailable_reason"] is None
    for key in (
        "theta",
        "adjusted_effect",
        "adjusted_se",
        "unadjusted_effect",
        "unadjusted_se",
        "variance_reduction_pct",
    ):
        assert moved[key] == pytest.approx(base[key], rel=1e-12), key
    assert abs(base["theta"]) > 0.1
    for key in ("adjusted_control_mean", "adjusted_treatment_mean"):
        assert abs((moved[key] - shift) - base[key]) <= 2 * math.ulp(shift), key


# ---------------------------------------------------------------------------
# History after the assignment never reaches the covariate
# ---------------------------------------------------------------------------


class _Rows:
    """A session whose one statement answers ``rows``: ``covariate_history``
    applies each user's window to them in Python."""

    def __init__(self, rows):
        self._rows = rows

    def query(self, *_columns):
        return self

    def filter(self, *_criteria):
        return self

    def all(self):
        return self._rows


LOOKBACK_DAYS = 7


def _arms_with_late_history(rng, n, lift):
    """Both arms' spend and their history as event rows.  Before the
    assignment: each user with history sends 1 to 3 events worth a share of
    their spend, received then.  After it, inside a week, only the
    treatment's buyers send more, worth twice their spend: half received
    after the assignment, half by a client whose clock is ahead (dated after
    the assignment, received before it)."""
    assigned = datetime(2026, 9, 20, 15, 0, 0)
    ys, rows, assigned_at = {}, [], {}
    for name in (CONTROL, TREATMENT):
        spend, has, events, value = _draw(rng, n)
        ys[name] = spend * (1.0 + (lift if name == TREATMENT else 0.0))
        for i, user in enumerate(_users(name, n)):
            assigned_at[user] = assigned
            if has[i]:
                for k in range(min(int(events[i]), 3)):
                    before = assigned - timedelta(days=1, minutes=k)
                    rows.append((user, before.isoformat(), before, float(value[i]) / 3))
            if name == TREATMENT and ys[name][i] > 0:
                after = assigned + timedelta(hours=2 + i % 48)
                received = after if i % 2 else assigned - timedelta(minutes=1)
                rows.append((user, after.isoformat(), received, 2.0 * ys[name][i]))
    return ys, rows, assigned_at


def _late_history_errors(monkeypatch, runs, seed):
    from backend.app.services.event_matching import covariate_history

    rng = np.random.default_rng(seed)
    lift = 0.2
    truth = lift * 2.366  # 0.2 x the mean spend per user, 0.05 x 47.3
    errors = []
    for _ in range(runs):
        ys, rows, assigned_at = _arms_with_late_history(rng, 2000, lift)
        found, _ = covariate_history(
            _Rows(rows), assigned_at, "purchase", LOOKBACK_DAYS
        )
        history = {u: (h.events, h.value) for u, h in found.items()}
        [row] = _rows(_prepare(monkeypatch, ys, history))
        errors.append(row["adjusted_effect"] - truth)
    return float(np.median(errors)), truth


@pytest.mark.regression
def test_history_after_the_assignment_never_shrinks_the_effect(monkeypatch):
    """200 runs of zero-inflated revenue with a 20% lift, whose treatment
    buyers also send the covariate's event after their assignment: the
    median error of the adjusted effect is within 20% of the effect."""
    median, truth = _late_history_errors(monkeypatch, 200, 22149)
    assert abs(median) < 0.2 * truth, (median, truth)


def test_the_statistic_takes_only_the_arms_cuped_reads(monkeypatch):
    with pytest.raises(TypeError, match="prepare_cuped_mean_arms"):
        cuped_mean_metric_result(
            [(BinomialVariant("c", "c", True), 2, 0.0, 0.0, 0.0, 0.0, 0.0)],
            0.95,
            "none",
            metric=_metric("revenue"),
        )
    plain = prepared_for_tests([(BinomialVariant("c", "c", True), 2, 1, [1.0])])
    with pytest.raises(ValueError, match="not read by prepare_cuped_mean_arms"):
        cuped_mean_metric_result(plain, 0.95, "none", metric=_metric("revenue"))


def test_what_prepare_cuped_mean_arms_refuses(monkeypatch):
    with pytest.raises(TypeError, match="not analysed as a mean"):
        _prepare(
            monkeypatch,
            {CONTROL: [1.0], TREATMENT: [2.0]},
            None,
            metric_type="conversion",
        )
    with pytest.raises(ValueError, match="No variant is the control"):
        prepare_cuped_mean_arms(
            SimpleNamespace(db=None),
            EXPERIMENT,
            _metric("revenue"),
            [
                {
                    "variant_id": "t",
                    "variant_name": "t",
                    "is_control": False,
                    "conversions": 0,
                }
            ],
            {"t": []},
        )
    with pytest.raises(ValueError, match="covariate metric"):
        prepare_cuped_mean_arms(
            SimpleNamespace(db=None),
            EXPERIMENT,
            _metric("revenue"),
            [
                {
                    "variant_id": "c",
                    "variant_name": "c",
                    "is_control": True,
                    "conversions": 0,
                }
            ],
            {"c": []},
            history={},
        )
    from backend.app.services.results_batch import _BatchedAnalysisService

    batched = _BatchedAnalysisService.__new__(_BatchedAnalysisService)
    with pytest.raises(ValueError, match="no user ids"):
        prepare_cuped_mean_arms(
            batched,
            EXPERIMENT,
            _metric("revenue"),
            [
                {
                    "variant_id": "c",
                    "variant_name": "c",
                    "is_control": True,
                    "conversions": 0,
                }
            ],
            {"c": []},
        )


# ---------------------------------------------------------------------------
# The shared dataset: none, cuped and winsorization
# ---------------------------------------------------------------------------


def _harness_object(monkeypatch, method: str) -> Optional[dict]:
    """The ``winsorization`` object ``/results`` reads on the dataset storing
    ``method``: ``prepare_mean_arms`` through the route's own readers."""
    session = harness.ViewsSession(harness.experiment())
    session.experiment.variance_reduction_config = {
        "method": method,
        "winsorization_percentile": 95.0,
    }
    harness.install(session, monkeypatch)
    exp = session.experiment
    counts = AnalysisService(session).calculate_metric_results(
        exp, exp.metric_definitions[0]
    )["variant_results"]
    prepared = prepare_mean_arms(
        AnalysisService(session), exp, exp.metric_definitions[0], counts
    )
    return winsorization_dict(prepared.winsorization)


@pytest.mark.regression
def test_none_compares_the_means_unadjusted(monkeypatch):
    """The means 5.0 and 6.5 (the share of buyers is 0.10 in both arms): the
    difference exactly 1.5, theta 0, every assigned user counted."""
    [row] = harness.run_cuped("none", monkeypatch)["metrics"]

    assert row["unavailable_reason"] is None
    assert (row["adjusted_control_mean"], row["adjusted_treatment_mean"]) == (5.0, 6.5)
    assert row["adjusted_effect"] == row["unadjusted_effect"] == 1.5
    assert (row["theta"], row["variance_reduction_pct"]) == (0.0, 0.0)
    assert (row["control_sample_size"], row["treatment_sample_size"]) == (2000, 2000)
    assert row["covariate_coverage_pct"] is None
    assert (row["analysis"], row["winsorization"], row["method"]) == (
        "mean",
        None,
        "none",
    )


def test_cuped_adjusts_the_means_for_the_history(monkeypatch):
    """History in the same fifth of users of each arm (``harness.history_of``):
    the difference stays 1.5, its standard error narrows."""
    [none] = harness.run_cuped("none", monkeypatch)["metrics"]
    [row] = harness.run_cuped("cuped", monkeypatch)["metrics"]

    assert row["adjusted_effect"] == pytest.approx(1.5, rel=1e-12)
    assert row["theta"] > 1.0
    assert row["adjusted_se"] < none["adjusted_se"]
    assert row["variance_reduction_pct"] > 50.0
    assert row["covariate_coverage_pct"] == 20.0
    assert (row["covariate_event_name"], row["method"]) == ("purchase", "cuped")
    assert row["winsorization"] is None


@pytest.mark.regression
def test_winsorization_compares_the_capped_values_unadjusted(monkeypatch):
    """At p95 each total above 52.4 is capped: 100 users in each arm, the
    means 4.62 and 5.22, theta 0; the object is the one ``/results`` reads."""
    [row] = harness.run_cuped("winsorization", monkeypatch)["metrics"]

    assert row["adjusted_control_mean"] == pytest.approx(4.62, rel=1e-12)
    assert row["adjusted_treatment_mean"] == pytest.approx(5.22, rel=1e-12)
    assert row["adjusted_effect"] == pytest.approx(0.6, rel=1e-12)
    assert row["adjusted_effect"] == row["unadjusted_effect"]
    assert row["theta"] == 0.0
    assert row["method"] == "winsorization"
    assert row["winsorization"]["cap"] == pytest.approx(52.4, rel=1e-12)
    assert [v["clipped_users"] for v in row["winsorization"]["variants"]] == [100, 100]
    assert row["winsorization"] == _harness_object(monkeypatch, "winsorization")


@pytest.mark.regression
def test_a_reason_row_under_winsorization_carries_the_object(monkeypatch):
    """No control: the mean metric's row says fewer_than_2_users with no cap
    and no variant; under none or cuped there is no object."""
    for method, expected in (
        (
            "winsorization",
            {
                "applied": False,
                "percentile": 95.0,
                "cap": None,
                "reason": "fewer_than_2_users",
                "variants": [],
            },
        ),
        ("none", None),
        ("cuped", None),
    ):
        session = harness.ViewsSession(harness.experiment())
        session.experiment.variants = [
            v for v in session.experiment.variants if not v.is_control
        ]
        session.experiment.variance_reduction_config = {
            "method": method,
            "winsorization_percentile": 95.0,
        }
        harness.install_cuped(session, monkeypatch)
        from backend.app.api.v1.endpoints import results as results_module

        body = results_module.get_cuped_results_data(
            session.experiment.id, session
        ).model_dump(mode="json")
        [row] = body["metrics"]
        assert row["unavailable_reason"] == "no_control_variant", method
        assert row["analysis"] == "mean"
        assert row["winsorization"] == expected, method
