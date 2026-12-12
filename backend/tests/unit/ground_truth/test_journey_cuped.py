"""The ground-truth library's CUPED copy (``ground_truth.cuped``) against two
other implementations, and the journey checker's reading of a history plan
for it.

* statsmodels: an ordinary least squares fit of ``Y ~ arm + X`` (one 0/1
  column per arm but the control's, and the intercept) on the users one by
  one. ``theta`` is its ``X`` coefficient and each adjusted effect its arm's
  coefficient, to 1e-12. The standard errors are the documented formula
  computed from statsmodels' own residuals: with a column per arm the fit's
  residuals are each user's ``y - mean(y) - theta (x - mean(x))`` within
  their arm, so each arm's residual sample variance (numpy, ``ddof=1``)
  over its size, summed over control and treatment, is the adjusted
  variance; the same from the fit of ``Y ~ arm`` alone is the unadjusted one.
* The docs runner's CUPED oracles (``docs_runner/oracles.py``, ``cuped_*``,
  imported read-only), which assume every converting user with history is
  among the first chosen: ``both = min(history, converted)``. Every function
  is held to them on generated cases built that way. ShopLab's seed 1 is not
  such a case (74 standard shoppers with both, against min(85, 143)), so it
  is held to statsmodels and to the numbers the product gave at that state.

Generated cases use a fixed seed. No network, no database, no product code.
"""

from __future__ import annotations

import math
import random
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest
import statsmodels.api as sm

from backend.tests.unit.ground_truth.library import cuped, journey
from backend.tests.unit.scripts import shoplab_journey as sj

REPO_ROOT = Path(__file__).resolve().parents[4]
RUNNER_ROOT = REPO_ROOT / "tests" / "acceptance" / "docs"
if str(RUNNER_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNNER_ROOT))

from docs_runner import oracles

pytestmark = pytest.mark.unit

SCENARIO = sj.traffic._scenarios.SCENARIOS["checkout-returning"]
CHECKOUT = sj.traffic.CHECKOUT_KEY
#: What the product's CUPED route gave at seed 1's frozen state, rounded as
#: the plan for the checkout journey records them.
SEED_1 = {
    "theta": (0.473112, 6),
    "adjusted_effect": (0.082241, 6),
    "adjusted_se": (0.038246, 6),
    "adjusted_ci_lower": (0.007279, 6),
    "adjusted_ci_upper": (0.157202, 6),
    "adjusted_p_value": (0.031532, 6),
    "variance_reduction_pct": (20.827, 4),
    "covariate_coverage_pct": (33.1395, 4),
    "unadjusted_effect": (0.075562, 6),
}


@pytest.fixture(scope="module")
def seed_1_rows() -> list[tuple[str, int, int]]:
    plan = journey.plan_experiment(
        sj.plan_text(SCENARIO).splitlines(),
        CHECKOUT,
        expect={"app": "shoplab", "scenario": SCENARIO.name, "seed": 1, "days": 14},
    )
    return plan.cuped_rows("purchase", "purchase", 7)


def _generated(seed: int, arms: int) -> list[tuple[str, int, int]]:
    """Users of *arms* arms with their own sizes, shares with history and
    rates for users with and without it."""
    rng = random.Random(seed)
    rows = []
    for index in range(arms):
        arm = "control" if index == 0 else f"treatment-{index}"
        n = rng.randint(20, 600)
        share = rng.uniform(0.05, 0.9)
        with_history, without = rng.uniform(0.2, 0.95), rng.uniform(0.02, 0.6)
        for _ in range(n):
            x = int(rng.random() < share)
            y = int(rng.random() < (with_history if x else without))
            rows.append((arm, x, y))
    return rows


CASES = [(seed, 2) for seed in range(1, 21)] + [(seed, 3) for seed in range(21, 31)]


def _fit(
    rows: Sequence[tuple[str, int, int]], with_history: bool, control: str = "control"
):
    """statsmodels OLS of y on the intercept, a 0/1 column per arm but
    *control*'s (in sorted order), and x when *with_history*."""
    arms = sorted({arm for arm, _, _ in rows} - {control})
    columns = [np.ones(len(rows))]
    columns += [np.array([float(a == arm) for a, _, _ in rows]) for arm in arms]
    if with_history:
        columns.append(np.array([float(x) for _, x, _ in rows]))
    y = np.array([float(v) for _, _, v in rows])
    return sm.OLS(y, np.column_stack(columns)).fit(), arms


def _variance(fit, rows, control: str, treatment: str) -> float:
    """Each arm's residual sample variance over its size, control and treatment."""
    labels = np.array([arm for arm, _, _ in rows])
    total = 0.0
    for arm in (control, treatment):
        part = fit.resid[labels == arm]
        total += float(np.var(part, ddof=1)) / len(part)
    return total


@pytest.mark.parametrize("seed,arms", CASES)
def test_theta_and_each_effect_are_the_ols_coefficients(seed, arms):
    rows = _generated(seed, arms)
    fit, treatments = _fit(rows, with_history=True)
    assert abs(cuped.theta(rows) - fit.params[-1]) <= 1e-12
    for position, treatment in enumerate(treatments, 1):
        found = cuped.compare(rows, "control", treatment, 0.95)
        assert abs(found.theta - fit.params[-1]) <= 1e-12
        assert abs(found.adjusted_effect - fit.params[position]) <= 1e-12


@pytest.mark.parametrize("seed,arms", CASES)
def test_the_standard_errors_are_the_formula_on_the_ols_residuals(seed, arms):
    rows = _generated(seed, arms)
    adjusted, treatments = _fit(rows, with_history=True)
    plain, _ = _fit(rows, with_history=False)
    for treatment in treatments:
        found = cuped.compare(rows, "control", treatment, 0.95)
        want = math.sqrt(_variance(adjusted, rows, "control", treatment))
        assert abs(found.adjusted_se - want) <= 1e-12
        want_plain = math.sqrt(_variance(plain, rows, "control", treatment))
        assert abs(found.unadjusted_se - want_plain) <= 1e-12
        reduction = 100 * (1 - (want / want_plain) ** 2)
        assert found.variance_reduction_pct == pytest.approx(reduction, abs=1e-9)


def test_seed_1_is_the_ols_fit_and_the_product_s_numbers(seed_1_rows):
    fit, arms = _fit(seed_1_rows, with_history=True, control="standard")
    plain, _ = _fit(seed_1_rows, with_history=False, control="standard")
    assert arms == ["one_page"]
    found = cuped.compare(seed_1_rows, "standard", "one_page", 0.95)
    assert abs(found.theta - fit.params[-1]) <= 1e-12
    assert abs(found.adjusted_effect - fit.params[1]) <= 1e-12
    se = math.sqrt(_variance(fit, seed_1_rows, "standard", "one_page"))
    assert abs(found.adjusted_se - se) <= 1e-12
    se_plain = math.sqrt(_variance(plain, seed_1_rows, "standard", "one_page"))
    assert abs(found.unadjusted_se - se_plain) <= 1e-12
    assert (found.control_sample_size, found.treatment_sample_size) == (251, 265)
    for name, (value, places) in SEED_1.items():
        assert round(getattr(found, name), places) == value, name
    # Not the oracle's special case: 74 standard shoppers have both, and
    # min(history, bought) is 85.
    standard = [(x, y) for arm, x, y in seed_1_rows if arm == "standard"]
    both = sum(1 for x, y in standard if x and y)
    history, bought = sum(x for x, _ in standard), sum(y for _, y in standard)
    assert (both, history, bought) == (74, 85, 143)


def _special_case(counts: tuple[int, ...]) -> list[tuple[str, int, int]]:
    """Rows as the oracles assume them: of each arm's users, the first
    ``converted`` convert and the first ``history`` have history."""
    rows = []
    for arm, (users, converted, history) in (
        ("control", counts[:3]),
        ("treatment", counts[3:]),
    ):
        rows += [(arm, int(i < history), int(i < converted)) for i in range(users)]
    return rows


def _special_cases() -> list[tuple[int, ...]]:
    rng = random.Random(2381)
    cases = [
        (5, 2, 1, 5, 3, 3),
        (256, 40, 80, 256, 56, 48),
        (300, 30, 10, 200, 40, 150),
    ]
    while len(cases) < 40:
        counts = []
        for _ in range(2):
            users = rng.randint(4, 900)
            counts += [users, rng.randint(1, users - 1), rng.randint(0, users)]
        try:
            oracles.cuped_adjusted_p(*counts)
        except ValueError:
            continue
        cases.append(tuple(counts))
    return cases


ORACLE = {
    "theta": oracles.cuped_theta,
    "adjusted_effect": oracles.cuped_adjusted_effect,
    "unadjusted_effect": oracles.cuped_unadjusted_effect,
    "adjusted_se": oracles.cuped_adjusted_se,
    "unadjusted_se": oracles.cuped_unadjusted_se,
    "adjusted_p_value": oracles.cuped_adjusted_p,
    "variance_reduction_pct": oracles.cuped_variance_reduction_pct,
    "covariate_coverage_pct": oracles.cuped_coverage_pct,
}


@pytest.mark.parametrize("counts", _special_cases())
@pytest.mark.parametrize("level", [0.9, 0.95, 0.99])
def test_every_number_is_the_oracle_s_at_its_special_case(counts, level):
    found = cuped.compare(_special_case(counts), "control", "treatment", level)
    want = {name: oracle(*counts) for name, oracle in ORACLE.items()}
    for variant in ("control", "treatment"):
        want[f"adjusted_{variant}_mean"] = oracles.cuped_adjusted_mean(
            *counts, variant=variant
        )
    for bound in ("lower", "upper"):
        want[f"adjusted_ci_{bound}"] = oracles.cuped_adjusted_interval(
            *counts, confidence_level=level, bound=bound
        )
    for name, value in want.items():
        assert getattr(found, name) == pytest.approx(value, rel=1e-12, abs=1e-12), name


@pytest.mark.parametrize(
    "rows,reason",
    [
        ([("c", 1, 1), ("t", 0, 0), ("t", 1, 1)], "fewer_than_2_units"),
        ([("c", 0, 0), ("c", 1, 0), ("t", 0, 0), ("t", 1, 0)], "no_variation"),
        (
            [("c", 0, 0), ("c", 1, 1), ("t", 0, 0), ("t", 1, 1)],
            "no_residual_variation",
        ),
    ],
)
def test_a_comparison_the_page_lists_with_a_reason_is_refused(rows, reason):
    with pytest.raises(cuped.CupedRefused) as refused:
        cuped.compare(rows, "c", "t", 0.95)
    assert refused.value.reason == reason


def test_with_no_history_nothing_is_adjusted():
    rows = [(a, 0, y) for a, _, y in _generated(5, 2)]
    found = cuped.compare(rows, "control", "treatment-1", 0.95)
    assert found.theta == 0.0
    assert found.variance_reduction_pct == 0.0
    assert found.adjusted_effect == found.unadjusted_effect
    assert found.adjusted_se == found.unadjusted_se
    assert found.covariate_coverage_pct == 0.0
