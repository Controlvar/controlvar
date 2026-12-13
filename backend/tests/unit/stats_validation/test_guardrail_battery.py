"""A guardrail's check holds its error rate when read every 15 or 5 minutes
for 14 days, and finds a harm (#2218).

``guardrail_check.decide`` calls a treatment breached when the always-valid
interval of its difference from the control lies wholly beyond the margin on
the worse side.  Each cell below generates 2,000 experiments, each read at
``LOOKS`` evenly spaced looks over 14 days (1,344: a 15-minute tick) or
``LOOKS_EVERY_5_MINUTES`` (4,032), and runs the real code at every look until
the path has breached in each direction it is read:

* a conversion metric: ``SequentialTestingService.compare_conversion_arms``
  on the cumulative users and converted users, then ``decide``;
* a mean metric: ``sequential_testing_service._mean_msprt`` on each arm's
  cumulative ``(n, sum, sum of squares)``, the function
  ``compare_mean_arms`` calls on each arm's sums
  (``test_guardrail_check.py`` holds that composition), then ``decide``.

Each look's users are added so that each arm ends with exactly its stated
users: after look ``k`` of ``K`` an arm of ``N`` users has ``N * k // K``.
The newest event is always ``now``.  A mean metric's values are
``test_false_winner_unequal_split``'s revenue: a user buys with probability
0.05, orders again with probability 0.3, each order lognormal(3, 1).  A harm
multiplies the treatment's values (or its conversion rate) by ``1 + effect``.

A/A cells are read both ways on the same path, at ``max_harm_percent`` 0 (a
larger margin only breaches less) and ``min_users`` 100, the lowest allowed:
"on lower" counts the paths breached at some look with higher better (the
interval's upper bound below 0), "on higher" those breached with lower better
(the lower bound above 0).  The bands, from Binomial(2,000, .):

* A/A: at most 73 paths in each direction (the 99.9% point at 0.025) and at
  most 131 either way (at 0.05);
* a true harm of exactly the margin (-2% against ``max_harm_percent`` 2):
  at most 73 paths breached;
* power: at least the 0.1% point of Binomial(2,000, p), p measured with this
  module at seeds 1 to 10 (20,000 paths), and within the two-sample 99.9%
  band of the count measured by the plan's own simulation.

Measured at this module's seed, paths breached on lower / on higher / either
way, against planted defects (one-way cells count on lower only):

================================================  ============  =============
cell                                              this check    planted
================================================  ============  =============
A/A means, 20,000 per arm                         19 / 29 / 48  786 / 777 (a)
A/A conversions 5%, 20,000 per arm                19 / 20 / 39  814 / 794 (a)
A/A conversions 5%, treatment 10% of 200,000      24 / 24 / 48  106 / 12 (b)
A/A conversions 1%, treatment 50% of 200,000      29 / 34 / 63
A/A means, treatment 10% of 20,000                0 / 8 / 8
A/A conversions 1%, 10% of 20,000, 4,032 looks    0 / 5 / 5     1 / 53 (c)
means, true -2%, margin 2%, min 1,000             20            1,839 (d)
power: means -20%, margin 2%, min 1,000           1,104         0 (c)
power: conversions -10%, 10% of 200,000, min 1k   1,291         1,158 (b)
================================================  ============  =============

(a) a one-sided fixed-horizon z-test at each look; (b) the Agresti-Caffo
interval of the difference in proportions (``compute_always_valid_ci``) in
place of the pooled one; (c) the mixing variance 0.001 in the metric's own
unit, not times the pooled variance; (d) a breach called on the difference
itself, not on the interval.

The draws come from one ``numpy`` Generator per cell with a committed seed,
so every count is the same on every run.  Each test asserts its band before
its exact counts: a change in numpy's random stream reads as an exact
mismatch with the band holding, a change in the method as the band failing.
The exact counts were measured on macOS arm64.  Each cell is one test, and
nothing is computed when the module is imported.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Tuple

import numpy as np
import pytest
from scipy.stats import binom, norm

from backend.app.services import guardrail_check
from backend.app.services import sequential_testing_service as sequential_module
from backend.app.services.sequential_testing_service import (
    ArmComparison,
    SequentialTestingService,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = [pytest.mark.unit]

SEED = 2218
PATHS = 2_000
#: 14 days of looks at a 15-minute tick, and at a 5-minute one.
LOOKS = 1_344
LOOKS_EVERY_5_MINUTES = 4_032
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)

BUYER_SHARE = 0.05
REPEAT = 0.3
MU = 3.0
SIGMA = 1.0

#: At most this many A/A paths breach in one direction.
MAX_ONE_SIDED = int(binom.ppf(0.999, PATHS, 0.025))
#: At most this many A/A paths breach either way.
MAX_EITHER = int(binom.ppf(0.999, PATHS, 0.05))

CONTROL = BinomialVariant("control", "Control", True)
TREATMENT = BinomialVariant("treatment", "Treatment", False)

MEANS = "means"
CONVERSIONS = "conversions"


@dataclass(frozen=True)
class Cell:
    """A cell: its metric, the users of the control and the treatment at the
    last look, the control's conversion rate, the treatment's effect, the
    guardrail, the looks, whether it is read both ways, and its stream."""

    stream: int
    metric: str
    control: int
    treatment: int
    rate: float = 0.0
    effect: float = 0.0
    max_harm_percent: float = 0.0
    min_users: int = guardrail_check.MIN_USERS_MIN
    looks: int = LOOKS
    both_ways: bool = True


CELLS: Dict[str, Cell] = {
    "aa_means_1_1": Cell(1, MEANS, 20_000, 20_000),
    "aa_conversions_1_1_at_5": Cell(2, CONVERSIONS, 20_000, 20_000, rate=0.05),
    "aa_conversions_10_percent_at_5": Cell(3, CONVERSIONS, 180_000, 20_000, rate=0.05),
    "aa_conversions_50_percent_at_1": Cell(4, CONVERSIONS, 100_000, 100_000, rate=0.01),
    "aa_means_10_percent": Cell(5, MEANS, 18_000, 2_000),
    "aa_conversions_10_percent_at_1_every_5_minutes": Cell(
        6, CONVERSIONS, 18_000, 2_000, rate=0.01, looks=LOOKS_EVERY_5_MINUTES
    ),
    "harm_at_the_margin": Cell(
        7,
        MEANS,
        20_000,
        20_000,
        effect=-0.02,
        max_harm_percent=2.0,
        min_users=1_000,
        both_ways=False,
    ),
    "power_means_harm_20": Cell(
        8,
        MEANS,
        20_000,
        20_000,
        effect=-0.20,
        max_harm_percent=2.0,
        min_users=1_000,
        both_ways=False,
    ),
    "power_conversions_10_percent_harm_10": Cell(
        9,
        CONVERSIONS,
        180_000,
        20_000,
        rate=0.05,
        effect=-0.10,
        max_harm_percent=0.0,
        min_users=1_000,
        both_ways=False,
    ),
}
AA_CELLS = [name for name in CELLS if name.startswith("aa_")]
POWER_CELLS = [name for name in CELLS if name.startswith("power_")]

#: (on lower, on higher, either), as measured at ``SEED``.
EXACT: Dict[str, Tuple[int, int, int]] = {
    "aa_means_1_1": (19, 29, 48),
    "aa_conversions_1_1_at_5": (19, 20, 39),
    "aa_conversions_10_percent_at_5": (24, 24, 48),
    "aa_conversions_50_percent_at_1": (29, 34, 63),
    "aa_means_10_percent": (0, 8, 8),
    "aa_conversions_10_percent_at_1_every_5_minutes": (0, 5, 5),
    "harm_at_the_margin": (20, 0, 20),
    "power_means_harm_20": (1_104, 0, 1_104),
    "power_conversions_10_percent_harm_10": (1_291, 0, 1_291),
}

#: Power, measured with ``run_cell`` at seeds 1 to 10 (20,000 paths in all).
POWER_MEASURED = {
    "power_means_harm_20": 11_010 / 20_000,
    "power_conversions_10_percent_harm_10": 12_987 / 20_000,
}
#: The plan's own simulation, at 2,000 paths: the means harm at a 5-minute
#: tick, the conversions harm at a 15-minute one.
POWER_PLANNED = {
    "power_means_harm_20": 1_106,
    "power_conversions_10_percent_harm_10": 1_267,
}


@dataclass(frozen=True)
class CellResult:
    #: Users of the control and the treatment at the last look.
    final_users: Tuple[int, int]
    #: Looks that were read, and those of them the check measured.
    looks_read: int
    looks_measured: int
    on_lower: int
    on_higher: int
    either: int


def users_after_each_look(users: int, looks: int) -> np.ndarray:
    """An arm's users after each look: ``users * k // looks`` after look
    ``k``, so the last look has every user."""
    return users * np.arange(1, looks + 1, dtype=np.int64) // looks


def _steps(users: int, looks: int) -> np.ndarray:
    return np.diff(users_after_each_look(users, looks), prepend=0)


def _value_sums(
    rng: np.random.Generator, steps: np.ndarray, scale: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Each path's cumulative sum of values and of squared values at each
    look, with ``steps[k]`` new users at look ``k``."""
    looks = len(steps)
    buyers = rng.binomial(steps, BUYER_SHARE, size=(PATHS, looks))
    total_buyers = int(buyers.sum())
    orders = rng.geometric(1.0 - REPEAT, size=total_buyers)
    values = rng.lognormal(MU, SIGMA, size=int(orders.sum())) * scale
    owner = np.repeat(np.arange(total_buyers), orders)
    totals = np.bincount(owner, weights=values, minlength=total_buyers)
    cell = np.repeat(np.arange(PATHS * looks), buyers.ravel())
    sums = np.bincount(cell, weights=totals, minlength=PATHS * looks)
    squares = np.bincount(cell, weights=totals**2, minlength=PATHS * looks)
    return (
        np.cumsum(sums.reshape(PATHS, looks), axis=1),
        np.cumsum(squares.reshape(PATHS, looks), axis=1),
    )


def _converted(rng: np.random.Generator, steps: np.ndarray, rate: float) -> np.ndarray:
    """Each path's cumulative converted users at each look."""
    return np.cumsum(rng.binomial(steps, rate, size=(PATHS, len(steps))), axis=1)


def run_cell(name: str, seed: int = SEED) -> CellResult:
    cell = CELLS[name]
    rng = np.random.default_rng([seed, cell.stream])
    users_c = users_after_each_look(cell.control, cell.looks)
    users_t = users_after_each_look(cell.treatment, cell.looks)
    steps_c = _steps(cell.control, cell.looks)
    steps_t = _steps(cell.treatment, cell.looks)
    if cell.metric == MEANS:
        sums_c, squares_c = _value_sums(rng, steps_c, 1.0)
        sums_t, squares_t = _value_sums(rng, steps_t, 1.0 + cell.effect)
    else:
        converted_c = _converted(rng, steps_c, cell.rate)
        converted_t = _converted(rng, steps_t, cell.rate * (1.0 + cell.effect))
    n_c, n_t = users_c.tolist(), users_t.tolist()
    service = SequentialTestingService()
    directions: List[bool] = [False, True] if cell.both_ways else [False]
    guardrail = {
        "max_harm_percent": cell.max_harm_percent,
        "min_users": cell.min_users,
        "newest_event_at": NOW,
        "now": NOW,
    }
    looks_read = looks_measured = on_lower = on_higher = either = 0
    for i in range(PATHS):
        if cell.metric == MEANS:
            path = list(
                zip(
                    n_c,
                    sums_c[i].tolist(),
                    squares_c[i].tolist(),
                    n_t,
                    sums_t[i].tolist(),
                    squares_t[i].tolist(),
                )
            )
        else:
            path = list(zip(n_c, converted_c[i].tolist(), n_t, converted_t[i].tolist()))
        open_ways = list(directions)
        for look in path:
            if cell.metric == MEANS:
                control = (look[0], look[1], look[2])
                treatment = (look[3], look[4], look[5])
                _, interval = sequential_module._mean_msprt(
                    control,
                    treatment,
                    tau_squared=guardrail_check.TAU_SQUARED,
                    alpha=guardrail_check.ALPHA,
                )
                comparisons = (ArmComparison(TREATMENT, control, treatment, interval),)
            else:
                comparisons = service.compare_conversion_arms(
                    ((CONTROL, look[0], look[1]), (TREATMENT, look[2], look[3])),
                    tau_squared=guardrail_check.TAU_SQUARED,
                    alpha=guardrail_check.ALPHA,
                )
            looks_read += 1
            measured = False
            for lower_is_better in list(open_ways):
                check = guardrail_check.decide(
                    comparisons, lower_is_better=lower_is_better, **guardrail
                )
                measured |= check.state != guardrail_check.NOT_MEASURED
                if check.state == guardrail_check.BREACHED:
                    open_ways.remove(lower_is_better)
            looks_measured += measured
            if not open_ways:
                break
        breached_lower = False not in open_ways
        breached_higher = cell.both_ways and True not in open_ways
        on_lower += breached_lower
        on_higher += breached_higher
        either += breached_lower or breached_higher
    return CellResult(
        (n_c[-1], n_t[-1]), looks_read, looks_measured, on_lower, on_higher, either
    )


def _read_as_stated(name: str, measured: CellResult) -> None:
    cell = CELLS[name]
    assert measured.final_users == (cell.control, cell.treatment), (name, measured)
    assert measured.looks_measured > 0, (name, measured)


def _exact(name: str, measured: CellResult) -> None:
    got = (measured.on_lower, measured.on_higher, measured.either)
    assert got == EXACT[name], f"{name}: measured {got}, pinned {EXACT[name]}"


@pytest.mark.parametrize("name", AA_CELLS)
def test_aa_breaches_stay_within_alpha_in_each_direction(name):
    measured = run_cell(name)
    _read_as_stated(name, measured)
    assert measured.on_lower <= MAX_ONE_SIDED, (name, measured)
    assert measured.on_higher <= MAX_ONE_SIDED, (name, measured)
    assert measured.either <= MAX_EITHER, (name, measured)
    _exact(name, measured)


def test_a_harm_of_exactly_the_margin_breaches_within_half_of_alpha():
    name = "harm_at_the_margin"
    measured = run_cell(name)
    _read_as_stated(name, measured)
    assert measured.on_lower <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


def _two_sample_band(p_a: float, p_b: float) -> float:
    """Half-width of the 99.9% band of the difference of two Binomial(2,000)
    counts, under a common p."""
    p = (p_a + p_b) / 2
    return float(norm.ppf(0.9995)) * math.sqrt(2 * PATHS * p * (1 - p))


@pytest.mark.parametrize("name", POWER_CELLS)
def test_a_harm_is_found_as_often_as_measured(name):
    measured = run_cell(name)
    _read_as_stated(name, measured)
    floor = int(binom.ppf(0.001, PATHS, POWER_MEASURED[name]))
    assert measured.on_lower >= floor, (name, measured.on_lower, floor)
    planned = POWER_PLANNED[name]
    band = _two_sample_band(measured.on_lower / PATHS, planned / PATHS)
    assert abs(measured.on_lower - planned) <= band, (
        name,
        measured.on_lower,
        planned,
        band,
    )
    _exact(name, measured)
