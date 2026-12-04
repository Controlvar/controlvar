"""The sequential analysis of a mean metric holds alpha at uneven splits, and
has power (#2214).

A revenue, count, duration or custom metric is compared by
``SequentialTestingService.run_mean_sequential_analysis``: the mSPRT on the
difference in the mean per assigned user, from each arm's (n, sum, sum of
squares) (``sequential_testing_service._mean_msprt``, which
``test_sequential_means.py`` holds the entry to), with

* ``V = s2p * (1 / n_c + 1 / n_t)``, ``s2p`` the per-user variance pooled
  over both arms, and
* the mixing variance ``tau_squared * s2p``, ``tau_squared`` at its default
  0.001.

Each cell simulates 2,000 experiments read 20 times, at evenly spaced looks,
on zero-inflated, right-skewed revenue (``test_false_winner_unequal_split``'s:
a user buys with probability 0.05, orders again with probability 0.3, each
order lognormal(3, 1)), and runs the statistic at every look.  The split is
the users of the control and the treatment at the last look.  A path stops
the first time ``can_stop`` is true, "up" when the interval is above 0 and
"down" when below; a path misses when, at any look, its interval leaves out
the true difference.  A lift multiplies the treatment's values, so a 50% lift
also multiplies their variance by 2.25.

The bands, from Binomial(2,000, .):

* A/A at 600/5,400, 5,400/600, 6,000/54,000, 3,000/3,000 and 20,000/20,000:
  at most 131 paths stop (the 99.9% point at 0.05), and at most 73 in either
  direction (the 99.9% point at 0.025);
* a 20% and a 50% lift at both uneven splits: at most 131 paths miss;
* power at a 10% lift with 50,000 users per arm and a 20% lift with 20,000:
  at least the 0.1% point of Binomial(2,000, p) (452 and 757), p measured
  with this module at seeds 1 to 10 (0.2556 and 0.4122: 5,112 and 8,244 of
  20,000 paths stopped up), and within the two-sample 99.9% band of the counts
  the plan's own simulation measured (498 and 850 of 2,000).

Measured at this module's seed, against each arm's own variance
(``s2_c / n_c + s2_t / n_t``, planted in ``_mean_msprt``), which is the same
as the pooled one at an even split:

==========================  ===============  ===============
cell                        pooled V (this)  each arm's own V
==========================  ===============  ===============
A/A 600/5,400, up / down    0 / 0            193 / 0
A/A 5,400/600, up / down    0 / 0            0 / 175
A/A 6,000/54,000, up / down 2 / 20           115 / 1
A/A 3,000/3,000, up / down  2 / 0            2 / 0
A/A 20,000/20,000           7 / 12           7 / 12
20% lift at 5,400/600, miss 2                284
50% lift at 5,400/600, miss 6                310
10% lift, 50,000 per arm    500 up           500 up
20% lift, 20,000 per arm    816 up           816 up
==========================  ===============  ===============

Each arm's own variance stops A/A experiments for the larger arm: in the
small arm a sample's mean and its spread rise and fall together, so an arm
that drew few buyers also looks precise.  The mixing variance read as 0.001
in the metric's own unit, not times ``s2p``, stops none of the A/A paths and
none of the 4,000 power paths (0 against the floors 452 and 757).

The draws come from one ``numpy`` Generator per cell with a committed seed,
so every count is the same on every run.  Each test asserts its band before
its exact counts: a change in numpy's random stream reads as an exact
mismatch with the band holding, a change in the method as the band failing.
The exact counts were measured on macOS arm64.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Tuple

import numpy as np
import pytest
from scipy.stats import binom, norm

from backend.app.services import sequential_testing_service as sequential_module

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2214
PATHS = 2_000
LOOKS = 20
ALPHA = 0.05
TAU_SQUARED = 0.001

BUYER_SHARE = 0.05
REPEAT = 0.3
MU = 3.0
SIGMA = 1.0
#: The mean per user: P(buy) x E[orders] x E[order value].
MEAN_PER_USER = BUYER_SHARE / (1.0 - REPEAT) * math.exp(MU + SIGMA**2 / 2)

#: At most this many of 2,000 A/A paths stop, and miss the truth.
MAX_EITHER = int(binom.ppf(0.999, PATHS, ALPHA))
#: At most this many A/A paths stop in one direction.
MAX_ONE_SIDED = int(binom.ppf(0.999, PATHS, ALPHA / 2))


@dataclass(frozen=True)
class Cell:
    """Users of the control and the treatment at the last look, and the
    treatment's lift."""

    control: int
    treatment: int
    lift: float = 0.0


CELLS: Dict[str, Cell] = {
    "aa_600_5400": Cell(600, 5_400),
    "aa_5400_600": Cell(5_400, 600),
    "aa_6000_54000": Cell(6_000, 54_000),
    "aa_3000_3000": Cell(3_000, 3_000),
    "aa_20000_20000": Cell(20_000, 20_000),
    "lift20_600_5400": Cell(600, 5_400, 0.2),
    "lift20_5400_600": Cell(5_400, 600, 0.2),
    "lift50_600_5400": Cell(600, 5_400, 0.5),
    "lift50_5400_600": Cell(5_400, 600, 0.5),
    "power10_50000": Cell(50_000, 50_000, 0.1),
    "power20_20000": Cell(20_000, 20_000, 0.2),
}

#: (up, down, missed, looks where can_stop and the interval disagree), as
#: measured at ``SEED``.
EXACT: Dict[str, Tuple[int, int, int, int]] = {
    "aa_600_5400": (0, 0, 0, 0),
    "aa_5400_600": (0, 0, 0, 0),
    "aa_6000_54000": (2, 20, 22, 0),
    "aa_3000_3000": (2, 0, 2, 0),
    "aa_20000_20000": (7, 12, 19, 0),
    "lift20_600_5400": (0, 0, 0, 0),
    "lift20_5400_600": (7, 0, 2, 0),
    "lift50_600_5400": (0, 0, 0, 0),
    "lift50_5400_600": (64, 0, 6, 0),
    "power10_50000": (500, 1, 27, 0),
    "power20_20000": (816, 0, 32, 0),
}

#: Power, measured with ``run_cell`` at seeds 1 to 10 (20,000 paths in all).
POWER_MEASURED = {"power10_50000": 5_112 / 20_000, "power20_20000": 8_244 / 20_000}
#: The plan's battery, on its own code, at 2,000 paths.
POWER_PLANNED = {"power10_50000": 498, "power20_20000": 850}


@dataclass(frozen=True)
class CellResult:
    paths: int
    looks: int
    up: int
    down: int
    missed: int
    identity_violations: int


def _cumulative_sums(
    rng: np.random.Generator, users_per_look: int, scale: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Each path's sum of values and of squared values at each look, over
    ``users_per_look`` new users per look."""
    buyers = rng.binomial(users_per_look, BUYER_SHARE, size=(PATHS, LOOKS))
    total_buyers = int(buyers.sum())
    orders = rng.geometric(1.0 - REPEAT, size=total_buyers)
    values = rng.lognormal(MU, SIGMA, size=int(orders.sum())) * scale
    owner = np.repeat(np.arange(total_buyers), orders)
    totals = np.bincount(owner, weights=values, minlength=total_buyers)
    cell = np.repeat(np.arange(PATHS * LOOKS), buyers.ravel())
    sums = np.bincount(cell, weights=totals, minlength=PATHS * LOOKS)
    squares = np.bincount(cell, weights=totals**2, minlength=PATHS * LOOKS)
    return (
        np.cumsum(sums.reshape(PATHS, LOOKS), axis=1),
        np.cumsum(squares.reshape(PATHS, LOOKS), axis=1),
    )


def run_cell(name: str, seed: int = SEED) -> CellResult:
    cell = CELLS[name]
    # One stream per cell, so adding a cell never changes another's draws.
    rng = np.random.default_rng([seed, list(CELLS).index(name)])
    step_c, step_t = cell.control // LOOKS, cell.treatment // LOOKS
    sums_c, squares_c = _cumulative_sums(rng, step_c, 1.0)
    sums_t, squares_t = _cumulative_sums(rng, step_t, 1.0 + cell.lift)
    truth = cell.lift * MEAN_PER_USER
    up = down = missed = looks = violations = 0
    for i in range(PATHS):
        stopped = 0
        miss = False
        for k in range(LOOKS):
            msprt, cs = sequential_module._mean_msprt(
                (step_c * (k + 1), float(sums_c[i, k]), float(squares_c[i, k])),
                (step_t * (k + 1), float(sums_t[i, k]), float(squares_t[i, k])),
                tau_squared=TAU_SQUARED,
                alpha=ALPHA,
            )
            looks += 1
            if cs is None:
                violations += msprt.can_stop
                continue
            if msprt.can_stop != (not (cs.lower <= 0.0 <= cs.upper)):
                violations += 1
            if msprt.can_stop and not stopped:
                stopped = 1 if cs.lower > 0.0 else -1
            miss |= not (cs.lower <= truth <= cs.upper)
        up += stopped == 1
        down += stopped == -1
        missed += miss
    return CellResult(PATHS, looks, up, down, missed, violations)


@lru_cache(maxsize=None)
def result(name: str) -> CellResult:
    return run_cell(name)


def _exact(name: str, measured: CellResult) -> None:
    got = (measured.up, measured.down, measured.missed, measured.identity_violations)
    assert got == EXACT[name], f"{name}: measured {got}, pinned {EXACT[name]}"


@pytest.mark.parametrize("name", sorted(CELLS))
def test_every_path_is_read_at_every_look(name):
    measured = result(name)
    assert (measured.paths, measured.looks) == (PATHS, PATHS * LOOKS)
    assert measured.identity_violations == 0, name


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("aa_")])
def test_aa_experiments_stop_within_alpha_in_each_direction(name):
    measured = result(name)
    assert measured.up + measured.down <= MAX_EITHER, (name, measured)
    assert measured.up <= MAX_ONE_SIDED, (name, measured)
    assert measured.down <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("lift")])
def test_the_interval_holds_the_true_difference_at_uneven_splits(name):
    measured = result(name)
    assert measured.missed <= MAX_EITHER, (name, measured)
    _exact(name, measured)


def _two_sample_band(p_a: float, p_b: float) -> float:
    """Half-width of the 99.9% band of the difference of two Binomial(2,000)
    counts, under a common p."""
    p = (p_a + p_b) / 2
    return float(norm.ppf(0.9995)) * math.sqrt(2 * PATHS * p * (1 - p))


@pytest.mark.parametrize("name", sorted(POWER_MEASURED))
def test_a_lift_is_found_as_often_as_measured(name):
    measured = result(name)
    floor = int(binom.ppf(0.001, PATHS, POWER_MEASURED[name]))
    assert measured.up >= floor, (name, measured.up, floor)
    planned = POWER_PLANNED[name]
    band = _two_sample_band(measured.up / PATHS, planned / PATHS)
    assert abs(measured.up - planned) <= band, (name, measured.up, planned, band)
    _exact(name, measured)
