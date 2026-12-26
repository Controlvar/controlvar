"""GD-5 for a ratio metric: its interval recovers the known difference at the
stated rate, and where it does not, the shortfall is held as measured
(#2599).

A ratio is revenue per order: each user buys with probability 0.05, orders
again after each order with probability 0.3, and each order is worth
lognormal(3, 1), so each arm's true ratio is the mean order value,
``exp(3.5)``, times the arm's scale. Non-buyers have no denominator and stay
in ``n``. Each battery simulates 2,000 experiments and computes each with the
server's own functions (``ratio_arm_sums``, ``ratio_estimate`` and
``ratio_difference``: the per-arm delta-method interval ``/results``
reports), at 0.95, and counts the experiments whose difference interval
contains the true difference.

* **Even split**, 3,000 users per arm, the treatment +20%: the interval
  covers the truth in 1,868 to 1,932 of the 2,000 (95% plus or minus 3.29
  standard deviations of Binomial(2,000, 0.95)). Measured: 1,902. With the
  standard error halved it covers 1,304, and with it times 0.9, 1,840.
* **Uneven split**, 18,000 control and 2,000 treatment users, the treatment
  +50%: held as measured, 1,857, below the band. The misses fall mostly
  above the upper end (129 against 14 below), the side the decision's keep
  rule reads ("the upper end below the target"), so a variant truly at its
  target reads KEEP about 7% of the time instead of 2.5%: this seed's 129 of
  2,000 is a favourable draw, and at seeds 2599 and 1 to 8 the misses above
  are 127 to 162 (140 on average, 7.0%; covered 1,818 to 1,859). A mean's Welch
  interval behaves alike at uneven splits
  (``test_golden_interval_coverage.py``). This is a known limit of the
  delta-method interval, not a defect, and these are the counts for the
  limitations page to cite.

One ``numpy`` Generator per battery with a committed seed: each test asserts
its band (or its side of it) before the exact count, so a change of numpy's
stream reads as an exact mismatch with the band holding.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from backend.app.services.ratio_analysis import (
    ratio_arm_sums,
    ratio_difference,
    ratio_estimate,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2599
RUNS = 2_000
Z = 1.959963984540054
#: The true ratio of an arm at scale 1: the mean of lognormal(3, 1).
TRUE_RATIO = math.exp(3.0 + 0.5)
LOW, HIGH = 1868, 1932
#: (covered, truth above the upper end, truth below the lower end).
EVEN_MEASURED = (1902, 60, 38)
UNEVEN_MEASURED = (1857, 129, 14)


def _draw(rng: np.random.Generator, users: int, scale: float):
    """The listed users' ``(x, y)`` of one arm: each buyer's revenue and
    orders."""
    buyers = int(rng.binomial(users, 0.05))
    orders = rng.geometric(0.7, size=buyers)
    values = rng.lognormal(3.0, 1.0, size=int(orders.sum())) * scale
    owner = np.repeat(np.arange(buyers), orders)
    revenue = np.bincount(owner, weights=values, minlength=buyers)
    return revenue, orders.astype(float)


def coverage(control_users: int, treatment_users: int, lift: float, seed: int):
    """``(covered, above, below)`` of the difference's interval over RUNS
    experiments."""
    rng = np.random.default_rng(seed)
    truth = TRUE_RATIO * lift - TRUE_RATIO
    covered = above = below = 0
    for _ in range(RUNS):
        control = ratio_estimate(
            ratio_arm_sums(control_users, *_draw(rng, control_users, 1.0))
        )
        treatment = ratio_estimate(
            ratio_arm_sums(treatment_users, *_draw(rng, treatment_users, lift))
        )
        low, high = ratio_difference(treatment, control, Z)["absolute_difference_ci"]
        if low <= truth <= high:
            covered += 1
        elif truth > high:
            above += 1
        else:
            below += 1
    return covered, above, below


def test_an_even_split_recovers_the_known_difference_at_the_stated_rate():
    measured = coverage(3_000, 3_000, 1.2, SEED)
    assert LOW <= measured[0] <= HIGH, measured
    assert measured == EVEN_MEASURED, measured


def test_an_uneven_split_misses_above_as_measured():
    """18,000/2,000 at +50%: below the band, the misses mostly above the
    upper end, held exactly as measured (the limitations page's numbers)."""
    measured = coverage(18_000, 2_000, 1.5, SEED)
    assert measured[0] < LOW, measured
    assert measured[1] > 4 * measured[2], measured
    assert measured == UNEVEN_MEASURED, measured
