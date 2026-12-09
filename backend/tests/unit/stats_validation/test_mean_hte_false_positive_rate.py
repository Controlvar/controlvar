"""How often the heterogeneous-effects banner fires on a revenue metric, with
and without a real difference between segments (#2214).

A breakdown of a revenue, count, duration or custom metric sets
``has_heterogeneous_effects`` (the banner) from
``DimensionalAnalysisService.detect_mean_hte``: Cochran's Q over the first
treatment's per-segment differences of means, each weighted by one over
Welch's variance of it, on the segments ``mean_hte_tested`` admits (at least
``MEAN_HTE_MIN_USERS_WITH_VALUE`` users with a value in each arm), at the
experiment's alpha.

Each shape here is 2,000 seeded tables of zero-inflated, right-skewed
revenue (``mean_metrics_harness.ZERO_INFLATED_REVENUE``: a user buys with
probability 0.05, orders again with probability 0.3, each order
lognormal(3, 1)): ``numpy.random.default_rng(SEED)``, each table's segments
in order, the control's arm drawn before the treatment's.  Every table goes
through the product's path, ``prepared_for_tests``, ``welch_arms`` and
``mean_heterogeneity_test``, so the counts are the product's.  Each count is
pinned exactly, after a band a change in the method would leave: a band
alone misses a plant that moves a count a little, an exact pin alone reads a
numpy change as a method change.

Measured at this seed and draw order (flagged of 2,000 at alpha .05):

* five nulls the floor tests: the same effect in every segment, equal arms
  (4 x 2,000 and 8 x 1,000 users per arm: 89 and 89), mixed sizes (85), a
  75/25 split (93), and a 20% lift in every segment at that split (102);
* a 75/25 split that flips between segments (1,800 against 600, then 600
  against 1,800): the corner where Welch's variance of a small, skewed arm
  makes the test mildly liberal (5.8% at 20,000 tables at lognormal sigma
  1; 131 of these 2,000), which 131 would fail on honest seeds; its bound is
  derived from that rate, and holds at sigma 1 only;
* a null below the floor (4 x 200 users per arm, about 10 buyers): never
  tested, the documented "too little data to tell" false;
* a heterogeneity (a 50% lift in two of four segments of 8,000 per arm):
  found in 1,860 tables (93%).

The eight shapes take about 8 s together.

Bands: the 99.9% upper limit of Binomial(2,000, .05) is 131; the corner's,
150, is the 99.9% upper limit of Binomial(2,000, .0582).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Dict, List, NamedTuple, Optional, Tuple

import numpy as np
import pytest
from scipy import stats

from backend.app.services.dimensional_analysis_service import (
    MEAN_HTE_MIN_USERS_WITH_VALUE,
    mean_heterogeneity_test,
)
from backend.app.services.mean_arms import prepared_for_tests, welch_arms
from backend.app.services.sufficient_stats_analysis import BinomialVariant
from backend.tests.unit.services.mean_metrics_harness import ZERO_INFLATED_REVENUE

pytestmark = pytest.mark.unit

SIMS = 2_000
SEED = 2214
ALPHA = 0.05
#: The 99.9% upper limit of Binomial(SIMS, ALPHA).
BAND = int(stats.binom.ppf(0.999, SIMS, ALPHA))
#: The 99.9% upper limit of Binomial(SIMS, .0582), the flipping split's rate
#: at 20,000 tables (1,163 flagged).
CORNER_BOUND = int(stats.binom.ppf(0.999, SIMS, 0.0582))

CONTROL = BinomialVariant("control", "control", True)
TREATMENT = BinomialVariant("treatment", "treatment", False)


class Shape(NamedTuple):
    """Users per segment in each arm, and each segment's multiplier on the
    treatment's values (1.0: the same distribution as the control's)."""

    control_users: Tuple[int, ...]
    treatment_users: Tuple[int, ...]
    lift: Tuple[float, ...]


SHAPES: Dict[str, Shape] = {
    "equal_4x2000": Shape((2000,) * 4, (2000,) * 4, (1.0,) * 4),
    "equal_8x1000": Shape((1000,) * 8, (1000,) * 8, (1.0,) * 8),
    "mixed_sizes": Shape((4000, 1000, 300, 100), (4000, 1000, 300, 100), (1.0,) * 4),
    "split_75_25": Shape((1800,) * 4, (600,) * 4, (1.0,) * 4),
    "lift_everywhere_75_25": Shape((1800,) * 4, (600,) * 4, (1.2,) * 4),
    "split_flips_75_25": Shape(
        (1800, 600, 1800, 600), (600, 1800, 600, 1800), (1.0,) * 4
    ),
    "under_floor_4x200": Shape((200,) * 4, (200,) * 4, (1.0,) * 4),
    "heterogeneous_4x8000": Shape((8000,) * 4, (8000,) * 4, (1.5, 1.5, 1.0, 1.0)),
}

#: (flagged at .05, tables with at least two tested segments).
NULL_PINS: Dict[str, Tuple[int, int]] = {
    "equal_4x2000": (89, 2000),
    "equal_8x1000": (89, 2000),
    "mixed_sizes": (85, 2000),
    "split_75_25": (93, 2000),
    "lift_everywhere_75_25": (102, 2000),
}
CORNER_PIN = (131, 2000)
HETEROGENEOUS_PIN = 1860


def _segment(rng: np.random.Generator, users: int, lift: float = 1.0):
    _, totals = ZERO_INFLATED_REVENUE(rng, users)
    return [value * lift for value in totals]


@lru_cache(maxsize=None)
def _p_values(name: str) -> Tuple[Optional[float], ...]:
    """Each table's p-value, None when fewer than two segments are tested."""
    shape = SHAPES[name]
    rng = np.random.default_rng(SEED)
    out: List[Optional[float]] = []
    for _ in range(SIMS):
        segments = []
        for control_users, treatment_users, lift in zip(
            shape.control_users, shape.treatment_users, shape.lift
        ):
            control = _segment(rng, control_users)
            treatment = _segment(rng, treatment_users, lift)
            segments.append(
                welch_arms(
                    prepared_for_tests(
                        [
                            (CONTROL, control_users, len(control), control),
                            (TREATMENT, treatment_users, len(treatment), treatment),
                        ]
                    ),
                    ALPHA,
                )
            )
        result = mean_heterogeneity_test(segments)
        out.append(None if result is None else result[2])
    return tuple(out)


def _counts(name: str) -> Tuple[int, int]:
    p_values = _p_values(name)
    tested = [p for p in p_values if p is not None]
    return sum(p < ALPHA for p in tested), len(tested)


def test_the_floor_and_the_bands():
    assert MEAN_HTE_MIN_USERS_WITH_VALUE == 20
    assert (BAND, CORNER_BOUND) == (131, 150)


@pytest.mark.parametrize("name", sorted(NULL_PINS))
def test_a_null_is_flagged_at_most_alpha(name):
    flagged, tested = _counts(name)
    assert flagged <= BAND, f"{name}: {flagged} of {tested} tested tables"
    assert tested >= 1900, f"{name}: {tested} of {SIMS} tested"
    assert (flagged, tested) == NULL_PINS[name]


def test_a_split_that_flips_between_segments_stays_below_its_bound():
    """1,800 against 600, then 600 against 1,800: the smaller arm's skewed
    mean and its variance move together, which Welch's variance passes on to
    Q; the test is mildly liberal there, and the bound is derived from the
    rate at 20,000 tables, not from this count."""
    flagged, tested = _counts("split_flips_75_25")
    assert flagged <= CORNER_BOUND, f"{flagged} of {tested}"
    assert (flagged, tested) == CORNER_PIN


def test_a_shape_below_the_floor_is_never_tested():
    """About 10 buyers per arm and segment: never two segments with 20 users
    with a value in both arms, so never flagged."""
    assert _counts("under_floor_4x200") == (0, 0)


def test_a_heterogeneity_is_found():
    """A 50% lift in two of four segments of 8,000 users per arm, none in
    the other two: flagged in at least 80% of tables (the platform's default
    power); 93% at this seed."""
    flagged, tested = _counts("heterogeneous_4x8000")
    assert tested == SIMS
    assert flagged >= 0.80 * SIMS, flagged
    assert flagged == HETEROGENEOUS_PIN
