"""A ratio metric's interval is the per-arm delta-method reference (#2599).

``/results`` reports a ratio metric (``ratio_analysis.ratio_metric_result``)
as each arm's ratio of totals, ``R = sum(x) / sum(y)`` over every assigned
user, with the per-arm delta-method interval. This holds it to an
independent reference on seeded per-user rows, computed with numpy in the
influence form: each user's linearised value is ``(x_i - R * y_i) / ybar``
(``ybar = sum(y) / n``), and the arm's standard error is their sample
standard deviation **with ddof 1** over ``sqrt(n)``. The arm's interval is
``R +/- z * se``, the difference's ``R_t - R_c +/- z * sqrt(se_t**2 +
se_c**2)``, ``z`` the normal 0.975 quantile.

The rows are built so that the shortcuts give other numbers: 20% of the
users have no event at all (no denominator, and they stay in ``n``), and a
user with more orders spends less on each, so the mean of the users' own
ratios is not the ratio of the totals. Every number must agree with the
reference within 1e-9 relative: the point estimates, each arm's standard
error (``std_dev / sqrt(sample_size)``) and interval ends, and the
difference's interval ends.

Measured with three plants in ``ratio_analysis``: the covariance term
dropped from the residual (``sum((x - xbar)**2) + R**2 sum((y - ybar)**2)``)
moves the control's standard error by 7.1e-01 relative; the mean of the
users' own ratios in place of the ratio of totals moves the point estimate
(``15.33 != 12.96``); ddof 0 in place of 1 moves the standard error by
1.0e-04 relative at 5,000 users. Each is far outside 1e-9.
"""

from __future__ import annotations

import math
import uuid
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.services.ratio_analysis import (
    ratio_arms_for_tests,
    ratio_metric_result,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2599_0002
USERS = 5_000
#: The share of users with no event: no numerator and no denominator.
NO_EVENT = 0.20
Z = 1.959963984540054
TOLERANCE = 1e-9


def _arm(rng: np.random.Generator, scale: float):
    """Every user's ``(x, y)``: 20% with neither; the rest with 1 + a
    Poisson(1.5) number of orders, each worth lognormal(3 - 0.3 * (orders -
    1), 0.5) times ``scale``."""
    active = rng.random(USERS) >= NO_EVENT
    orders = np.where(active, 1 + rng.poisson(1.5, USERS), 0).astype(float)
    x = np.zeros(USERS)
    for i in np.flatnonzero(active):
        k = int(orders[i])
        x[i] = scale * rng.lognormal(3.0 - 0.3 * (k - 1), 0.5, k).sum()
    return x, orders


def _reference(x: np.ndarray, y: np.ndarray):
    """``(R, se)`` in the influence form, numpy, ddof 1."""
    ratio = x.sum() / y.sum()
    influence = (x - ratio * y) / y.mean()
    return ratio, influence.std(ddof=1) / math.sqrt(x.size)


def _relative(got: float, want: float) -> float:
    return abs(got - want) / max(abs(want), 1e-300)


@pytest.fixture(scope="module")
def world():
    rng = np.random.default_rng(SEED)
    control = _arm(rng, 1.0)
    treatment = _arm(rng, 1.1)
    ids = [str(uuid.uuid5(uuid.UUID(int=SEED), role)) for role in ("m", "c", "t")]
    rows = []
    for (x, y), variant in zip(
        (control, treatment),
        (BinomialVariant(ids[1], "control", True), BinomialVariant(ids[2], "t", False)),
    ):
        listed = (x != 0.0) | (y != 0.0)
        rows.append((variant, USERS, int(listed.sum()), x[listed], y[listed]))
    metric = SimpleNamespace(id=ids[0], name="Revenue per order", is_primary=True)
    result = ratio_metric_result(
        ratio_arms_for_tests(rows), 0.05, "none", metric=metric
    )
    return control, treatment, result


def test_the_rows_are_not_the_shortcuts_answer(world):
    """The fixture can tell the methods apart: the mean of the users' own
    ratios is not the ratio of the totals, and a fifth of the users have no
    denominator."""
    (x, y), _, _ = world
    with_orders = y > 0
    own_ratios = float(np.mean(x[with_orders] / y[with_orders]))
    assert abs(own_ratios - x.sum() / y.sum()) > 1.0, own_ratios
    assert 0.18 < float(np.mean(~with_orders)) < 0.22


def test_each_arm_is_the_delta_method_reference(world):
    """Each arm's ratio, standard error and interval ends equal the
    influence-form reference within 1e-9 relative (ddof 1)."""
    control, treatment, result = world
    for (x, y), variant in zip((control, treatment), result["variants"]):
        ratio, se = _reference(x, y)
        assert variant["sample_size"] == USERS
        assert _relative(variant["mean"], ratio) <= TOLERANCE, (
            f"{variant['variant_name']}: ratio {variant['mean']!r} != {ratio!r}"
        )
        got_se = variant["std_dev"] / math.sqrt(variant["sample_size"])
        assert _relative(got_se, se) <= TOLERANCE, (
            f"{variant['variant_name']}: SE rel {_relative(got_se, se):.1e}"
        )
        low, high = variant["confidence_interval"]
        assert _relative(low, ratio - Z * se) <= TOLERANCE
        assert _relative(high, ratio + Z * se) <= TOLERANCE
        assert variant["numerator_total"] == pytest.approx(x.sum(), rel=1e-12)
        assert variant["denominator_total"] == y.sum()


def test_the_difference_interval_is_the_reference(world):
    """The treatment's difference and its interval's ends equal the
    reference within 1e-9 relative; the relative change's interval holds 0
    exactly when the difference's does."""
    control, treatment, result = world
    (ratio_c, se_c), (ratio_t, se_t) = _reference(*control), _reference(*treatment)
    difference = ratio_t - ratio_c
    half = Z * math.sqrt(se_c**2 + se_t**2)
    (variant,) = [v for v in result["variants"] if not v["is_control"]]
    assert _relative(variant["absolute_difference"], difference) <= TOLERANCE
    low, high = variant["absolute_difference_ci"]
    assert _relative(low, difference - half) <= TOLERANCE, (
        f"lower end rel {_relative(low, difference - half):.1e}"
    )
    assert _relative(high, difference + half) <= TOLERANCE, (
        f"upper end rel {_relative(high, difference + half):.1e}"
    )
    assert variant["relative_improvement_pct"] == pytest.approx(
        difference / ratio_c * 100.0, rel=1e-9
    )
    rel_low, rel_high = variant["relative_improvement_pct_ci"]
    assert (rel_low <= 0.0 <= rel_high) == (low <= 0.0 <= high)
    assert variant["statistical_test_used"] == "permutation_ratio_test"
    assert variant["incremental_impact"] is None
