"""The global holdout's always-valid interval keeps its error rate in each
direction when read often, at every split a holdout can have (#2515).

``GET /api/v1/holdout/{holdout_id}/results`` (beta) reports
``always_valid_ci_lower`` and ``always_valid_ci_upper``: a confidence sequence
for the rest's conversion rate minus the holdout's, which stays valid however
often you check (``holdout_results.always_valid_interval``).  A holdout is the
small arm by design: ``holdout_percentage`` is 1 to 20, so every holdout is a
split of 4:1 to 99:1.  Until #2515 the interval used the Agresti-Caffo
variance alone, which falls with the small arm's rate: read 1,344 times
(every 15 minutes for two weeks) at 9:1, null holdouts excluded 0 with the
holdout lower far more often than alpha allows, the defect #2513 fixed in the
sequential analysis.  Since #2515 it uses that analysis's variance
(``SequentialTestingService.difference_variance``): the larger of the
Agresti-Caffo and the pooled variance.

Each cell simulates 2,000 holdouts with the arrivals of
``test_sequential_many_looks.py`` (its ``_cumulative_counts``; the holdout is
the small arm, the rest the large one).  Each is read at every look through
``always_valid_interval`` itself, wherever the route answers: both groups at
``MIN_USERS_PER_GROUP`` or more and at least one conversion between them.  A
path counts once, the first time its interval leaves out 0: "lower" when the
holdout is lower (the interval is above 0), "higher" when it is higher.

The bands, from Binomial(2,000, .), as ``test_sequential_many_looks.py`` draws
them:

* A/A: at most 73 paths in either direction (the 99.9% point at alpha / 2).
* Power, a holdout at 10% against the rest at 11.5%: at least
  ``binom.ppf(0.001, 2000, c / 2000)`` paths with the rest higher, where c is
  the lowest count the larger variance gave over eight streams of that design
  (``LOWEST_OF_EIGHT_STREAMS``), so a change in numpy's stream re-pins the
  exact count and does not trip the floor.

Measured at the pinned streams (lower / higher, of 2,000).  The other two
columns were each measured once, with that variance planted in
``always_valid_interval``:

=============================  =============  ===========  ===========
cell                           Agresti-Caffo  pooled       the larger
=============================  =============  ===========  ===========
A/A 9:1, 10%, 20,000 users     81 / 7         15 / 33      15 / 7
A/A 9:1, 2%, 20,000 users      145 / 3        6 / 48       6 / 3
A/A 19:1, 0.5%, 40,000 users   65 / 0         0 / 87       0 / 0
A/A 99:1, 10%, 200,000 users   95 / 10        15 / 44      15 / 10
10% against 11.5%, 9:1         710 / 0                     488 / 0
10% against 11.5%, 4:1         1,093 / 0                   970 / 0
10% against 11.5%, 1:1         1,463 / 1                   1,463 / 1
=============================  =============  ===========  ===========

The first row is the issue's cell: without the minimum of 100 users per
group, Agresti-Caffo alone gives 112 "lower" there, a case the route never
serves.  Pooled alone passes it, so the 19:1 cell, where it fails, is required.
Fewer paths find the rest higher at 9:1 and 4:1 than before: part of what
Agresti-Caffo alone found there was its over-eager exclusions when the
holdout read low.

The draws come from one ``numpy`` Generator per cell with a committed seed and
stream, so every count is the same on every run.  Each test asserts its band
before its exact counts: a change in numpy's random stream (a numpy bump) or
in floating point on another platform reads as an exact mismatch with the
band holding, and a change in the method as the band failing.  Re-pin the
exact counts, never the bands or the floors: moving one is a change to the
plan, not a fix.  The exact counts were measured on macOS arm64 with numpy
1.26.4.

The random count sets check the formula itself at counts the route serves,
against an interval written out below with the variance in exact arithmetic.
That oracle calls nothing in the service: a change to the shared variance or
to the half-width turns it red, because the holdout reports no engine version
that would show the move.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Dict, List, Tuple

import numpy as np
import pytest
from scipy.stats import binom

from backend.app.services.holdout_results import (
    MIN_USERS_PER_GROUP,
    always_valid_interval,
    compare,
)
from backend.app.services.sequential_testing_service import SequentialTestingService
from backend.tests.unit.stats_validation import test_sequential_many_looks as many

pytestmark = [pytest.mark.unit]

PATHS = many.PATHS
LOOKS = 1_344
#: The holdout's level and mixing variance, written out (``ALPHA`` and
#: ``TAU_SQUARED`` in ``holdout_results``), so a change there is seen here.
ALPHA = 0.05
TAU_SQUARED = 0.001

#: At most this many A/A paths leave out 0 in one direction.
MAX_ONE_SIDED = int(binom.ppf(0.999, PATHS, ALPHA / 2))


@dataclass(frozen=True)
class HoldoutCell:
    """One simulated design.  ``seed`` and ``stream`` are the cell's own
    random stream, so adding or reordering cells never changes another's
    draws."""

    seed: int
    stream: int
    users: int
    holdout_share: float
    p_holdout: float
    p_rest: float


CELLS: Dict[str, HoldoutCell] = {
    # The issue's cell: the stream of test_sequential_many_looks.py's
    # aa_9to1_small_treatment, the holdout as its small arm.
    "aa_9to1_10pct": HoldoutCell(2513, 0, 20_000, 0.10, 0.10, 0.10),
    "aa_9to1_2pct": HoldoutCell(2515, 21, 20_000, 0.10, 0.02, 0.02),
    "aa_19to1_0_5pct_40k_users": HoldoutCell(2515, 25, 40_000, 0.05, 0.005, 0.005),
    "aa_99to1_10pct_200k_users": HoldoutCell(2515, 26, 200_000, 0.01, 0.10, 0.10),
    "power_9to1": HoldoutCell(2515, 31, 20_000, 0.10, 0.10, 0.115),
    "power_4to1": HoldoutCell(2515, 32, 20_000, 0.20, 0.10, 0.115),
    # No holdout can be 1:1 (holdout_percentage is 1 to 20): this cell holds
    # the function at an even split, where the two variances are close.
    "power_1to1": HoldoutCell(2515, 33, 20_000, 0.50, 0.10, 0.115),
}

#: (lower, higher), as measured at each cell's seed and stream.
EXACT: Dict[str, Tuple[int, int]] = {
    "aa_9to1_10pct": (15, 7),
    "aa_9to1_2pct": (6, 3),
    "aa_19to1_0_5pct_40k_users": (0, 0),
    "aa_99to1_10pct_200k_users": (15, 10),
    "power_9to1": (488, 0),
    "power_4to1": (970, 0),
    "power_1to1": (1_463, 1),
}

#: The lowest "lower" count the larger variance gave for each power design
#: over seed 2515, streams 30 to 37 (the pinned stream among them).  9:1:
#: 455, 488, 491, 477, 479, 472, 504, 475.  4:1: 957, 927, 970, 913, 938,
#: 938, 959, 956.  1:1: 1,464, 1,435, 1,434, 1,463, 1,434, 1,440, 1,452,
#: 1,459.  Measurements, not bands: re-measure them over the same streams
#: (after a numpy bump, say), never edit them to make a test pass.
LOWEST_OF_EIGHT_STREAMS: Dict[str, int] = {
    "power_9to1": 455,
    "power_4to1": 913,
    "power_1to1": 1_434,
}

#: The power floors: a band, frozen like the A/A one.
POWER_FLOOR: Dict[str, int] = {
    name: int(binom.ppf(0.001, PATHS, lowest / PATHS))
    for name, lowest in LOWEST_OF_EIGHT_STREAMS.items()
}


@dataclass(frozen=True)
class CellResult:
    paths: int
    reads: int
    lower: int
    higher: int


def _cumulative(name: str) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Each path's (holdout users, holdout conversions, rest users, rest
    conversions) at each look, cumulatively."""
    cell = CELLS[name]
    arms = many.Cell(
        stream=cell.stream,
        users=cell.users,
        looks=LOOKS,
        small_share=cell.holdout_share,
        p_control=cell.p_rest,
        p_treatment=cell.p_holdout,
        small_arm="treatment",
    )
    x_r, n_r, x_h, n_h = many._cumulative_counts(
        arms, np.random.default_rng([cell.seed, cell.stream])
    )
    return n_h, x_h, n_r, x_r


def run_cell(name: str) -> CellResult:
    n_h, x_h, n_r, x_r = _cumulative(name)
    answered = (
        (n_h >= MIN_USERS_PER_GROUP) & (n_r >= MIN_USERS_PER_GROUP) & ((x_h + x_r) > 0)
    )
    reads = lower = higher = 0
    for i in range(PATHS):
        if not answered[i].any():
            continue
        # The counts are cumulative, so once the route answers it answers at
        # every later look.
        first = int(np.argmax(answered[i]))
        nh, xh = n_h[i].tolist(), x_h[i].tolist()
        nr, xr = n_r[i].tolist(), x_r[i].tolist()
        for k in range(first, LOOKS):
            low, high = always_valid_interval(nh[k], xh[k], nr[k], xr[k])
            reads += 1
            if low > 0.0:
                lower += 1
                break
            if high < 0.0:
                higher += 1
                break
    return CellResult(PATHS, reads, lower, higher)


@lru_cache(maxsize=None)
def result(name: str) -> CellResult:
    return run_cell(name)


def _exact(name: str, measured: CellResult) -> None:
    got = (measured.lower, measured.higher)
    assert got == EXACT[name], f"{name}: measured {got}, pinned {EXACT[name]}"


def test_the_bands_are_the_binomial_quantiles():
    assert MAX_ONE_SIDED == 73
    assert POWER_FLOOR == {"power_9to1": 398, "power_4to1": 844, "power_1to1": 1_371}


@pytest.mark.regression
@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("aa_")])
def test_null_holdouts_exclude_0_within_alpha_in_each_direction(name):
    measured = result(name)
    assert measured.paths == PATHS and measured.reads > PATHS, (name, measured)
    assert measured.lower <= MAX_ONE_SIDED, (name, measured)
    assert measured.higher <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


@pytest.mark.parametrize("name", sorted(POWER_FLOOR))
def test_power_where_the_rest_is_higher_is_kept(name):
    measured = result(name)
    assert measured.lower >= POWER_FLOOR[name], (name, measured, POWER_FLOOR[name])
    _exact(name, measured)


# ---------------------------------------------------------------------------
# The formula, at the counts the route serves
# ---------------------------------------------------------------------------

#: Random count sets shaped like a holdout: a holdout percentage of 1 to 20,
#: 100 to 99,999 users in the holdout and the rest in proportion (within
#: 10%), the rest's rate low (0.01% to 10%) or anywhere in [0, 1], the
#: holdout's near it.  Sets with no conversion are dropped: the route answers
#: ``no_events`` for them.
RANDOM_SETS = 100_000
#: ``compare()`` runs Fisher's exact test, so it is driven on the first sets only.
COMPARE_SETS = 1_000
#: Absolute tolerance on each endpoint against the written-out interval: the
#: variance is exact there, so the two differ in the last bits of a float.
TOLERANCE = 1e-12

Counts = Tuple[int, int, int, int]


@lru_cache(maxsize=None)
def _random_count_sets() -> Tuple[Counts, ...]:
    """(holdout users, holdout conversions, rest users, rest conversions)."""
    rng = np.random.default_rng([2515, 100])
    size = RANDOM_SETS
    percentage = rng.integers(1, 21, size)
    users_h = np.floor(10 ** rng.uniform(2, 5, size)).astype(np.int64)
    users_r = np.round(
        users_h * (100 - percentage) / percentage * rng.uniform(0.9, 1.1, size)
    ).astype(np.int64)
    low = rng.random(size) < 0.5
    rate_r = np.where(low, 10 ** rng.uniform(-4, -1, size), rng.uniform(0, 1, size))
    rate_h = np.clip(rate_r * np.exp(rng.normal(0, 0.3, size)), 0, 1)
    conversions_h = rng.binomial(users_h, rate_h)
    conversions_r = rng.binomial(users_r, rate_r)
    keep = (conversions_h + conversions_r) > 0
    return tuple(
        zip(
            users_h[keep].tolist(),
            conversions_h[keep].tolist(),
            users_r[keep].tolist(),
            conversions_r[keep].tolist(),
        )
    )


def _variance(n_h: int, x_h: int, n_r: int, x_r: int) -> Fraction:
    """V of the rest's rate minus the holdout's, in exact arithmetic: the
    larger of the plus-four variance (one conversion and one non-conversion
    added to each group) and the pooled variance.  Both groups have at least
    100 users here, as the route requires."""
    p_h = Fraction(x_h + 1, n_h + 2)
    p_r = Fraction(x_r + 1, n_r + 2)
    plus_four = p_h * (1 - p_h) / (n_h + 2) + p_r * (1 - p_r) / (n_r + 2)
    squares = Fraction(x_h * (n_h - x_h), n_h) + Fraction(x_r * (n_r - x_r), n_r)
    pooled = squares / (n_h + n_r - 2) * (Fraction(1, n_h) + Fraction(1, n_r))
    return max(plus_four, pooled)


def _written_out(n_h: int, x_h: int, n_r: int, x_r: int) -> Tuple[float, float]:
    """The interval: the observed difference plus or minus the normal-mixture
    half-width, sqrt(V (V + tau^2) / tau^2 (2 ln(1/alpha) + ln((V + tau^2) /
    V))), clipped to [-1, 1]."""
    v = float(_variance(n_h, x_h, n_r, x_r))
    half = math.sqrt(
        v
        * (v + TAU_SQUARED)
        / TAU_SQUARED
        * (2 * math.log(1 / ALPHA) + math.log((v + TAU_SQUARED) / v))
    )
    d = float(Fraction(x_r, n_r) - Fraction(x_h, n_h))
    return max(-1.0, d - half), min(1.0, d + half)


def _off(got: Tuple[float, float], expected: Tuple[float, float]) -> bool:
    return (
        abs(got[0] - expected[0]) > TOLERANCE or abs(got[1] - expected[1]) > TOLERANCE
    )


@pytest.mark.regression
def test_the_interval_is_the_written_out_one_on_every_set():
    sets = _random_count_sets()
    mismatched: List[tuple] = []
    for counts in sets:
        expected = _written_out(*counts)
        try:
            got = always_valid_interval(*counts)
        except (ArithmeticError, ValueError) as error:
            mismatched.append((counts, repr(error)))
            continue
        if _off(got, expected):
            mismatched.append((counts, got, expected))
    assert len(sets) > 95_000
    assert mismatched == [], (len(mismatched), mismatched[:3])


def test_compare_serves_the_written_out_interval():
    mismatched: List[tuple] = []
    for counts in _random_count_sets()[:COMPARE_SETS]:
        expected = _written_out(*counts)
        difference = compare(*counts)
        got = (difference["always_valid_ci_lower"], difference["always_valid_ci_upper"])
        if _off(got, expected):
            mismatched.append((counts, got, expected))
    assert mismatched == [], (len(mismatched), mismatched[:3])


def _interval_before_2515(
    n_h: int, x_h: int, n_r: int, x_r: int
) -> Tuple[float, float]:
    """The interval as it was: the plus-four variance alone, written out in the
    service's own order of operations, so that where it is the larger the two
    variances are the same float."""
    p_h = (x_h + 1) / (n_h + 2)
    p_r = (x_r + 1) / (n_r + 2)
    v = p_h * (1 - p_h) / (n_h + 2) + p_r * (1 - p_r) / (n_r + 2)
    d = x_r / n_r - x_h / n_h
    half = SequentialTestingService.confidence_sequence_half_width(
        v, TAU_SQUARED, ALPHA
    )
    return max(-1.0, d - half), min(1.0, d + half)


def test_the_interval_holds_the_one_before_it():
    """V is never below the plus-four variance and the half-width rises with
    V, so the interval only widens: no holdout leaves out 0 where it did not
    before, and some that did no longer do."""
    outside, no_longer = [], 0
    for counts in _random_count_sets():
        low, high = always_valid_interval(*counts)
        before_low, before_high = _interval_before_2515(*counts)
        if low > before_low or high < before_high:
            outside.append((counts, (low, high), (before_low, before_high)))
        no_longer += (before_low > 0.0 or before_high < 0.0) and low <= 0.0 <= high
    assert outside == [], (len(outside), outside[:3])
    assert no_longer > 100, no_longer


@pytest.mark.regression
def test_the_interval_is_the_sequential_analysis_confidence_sequence():
    """Bit for bit the confidence sequence ``/sequential`` reports for a
    conversion metric, the holdout as the control, at alpha 0.05 and
    tau^2 0.001."""
    service = SequentialTestingService()
    differ = []
    for n_h, x_h, n_r, x_r in _random_count_sets():
        sequence = service.compute_always_valid_ci(
            control_successes=x_h,
            control_total=n_h,
            treatment_successes=x_r,
            treatment_total=n_r,
            alpha=ALPHA,
            tau_squared=TAU_SQUARED,
        )
        got = always_valid_interval(n_h, x_h, n_r, x_r)
        if got != (sequence.lower, sequence.upper):
            differ.append(((n_h, x_h, n_r, x_r), got, sequence))
    assert differ == [], (len(differ), differ[:3])


def test_at_an_even_split_the_interval_is_as_wide_as_before():
    """At 1:1 the two variances are close, so the final interval of the 1:1
    power cell is on average at most 0.1% wider than before."""
    n_h, x_h, n_r, x_r = (a[:, -1].tolist() for a in _cumulative("power_1to1"))
    now = before = 0.0
    for counts in zip(n_h, x_h, n_r, x_r):
        low, high = always_valid_interval(*counts)
        before_low, before_high = _interval_before_2515(*counts)
        now += high - low
        before += before_high - before_low
    assert before <= now <= 1.001 * before, (now / before, now, before)
