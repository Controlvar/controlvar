"""The Bayesian analysis of a mean metric calls few false winners, at uneven
splits and with few users, and has power (#2214).

A revenue, count, duration or custom metric is analysed by
``BayesianService.analyze_means``: each variant's posterior is a Student-t
with ``N - k`` degrees of freedom centred on ``ybar_i`` with scale
``sqrt(s2p / n_i)``, ``s2p`` the per-user variance pooled over every variant,
its draws sharing each draw of the variance across the variants; and
``STOP_WINNER`` needs a probability to be best of at least 0.975 and an
expected loss below ``loss_threshold`` (0.001) times ``abs(ybar_c)``
(``bayesian_service._analyze_mean_sums``, which ``test_bayesian_means.py`` holds
the entry to).

Each cell simulates 2,000 experiments and reads each once, as the decision
assumes (``docs/api/bayesian.md``), on zero-inflated, right-skewed revenue
(``test_false_winner_unequal_split``'s: a user buys with probability 0.05,
orders again with probability 0.3, each order lognormal(3, 1)), or, in the
two cells with few users, on values from normal(100, 10) (a coefficient of
variation of 0.1, where the variance is estimated from almost nothing).  A
sim is a winner for the treatment ("up") or the control ("down") when its
decision is ``STOP_WINNER``, by the leading variant.  A lift multiplies the
treatment's values.

The bands, from Binomial(2,000, .):

* A/A at 5,000/5,000, 20,000/20,000, 600/5,400, 5,400/600 and 6,000/54,000,
  and with 2 and 5 users per variant: at most 131 winners (the 99.9% point at
  0.05), and at most 73 for either variant (the 99.9% point at 0.025);
* power at a 10% lift with 20,000 and 40,000 users per arm and a 20% lift with
  5,000: at least the 0.1% point of Binomial(2,000, p), p measured with this
  module at seeds 1 to 10 (0.27255, 0.484 and 0.2047: 5,451, 9,680 and 4,094
  of 20,000 sims called the treatment the winner; floors 484, 899 and 355),
  and within the two-sample 99.9% band of the counts the plan's own
  simulation measured (553, 963 and 395 of 2,000);
* the 10% lift at 20,000 per arm with every value 100 times larger calls
  exactly the winners it calls at 1 times: the loss threshold is a fraction
  of the control's mean, so the decision does not depend on the unit.

Measured at this module's seed (winners up / down), against a Normal
posterior (no shared chi-squared draw, planted in ``_draw_mean_samples``),
against each variant's own variance (``s2_i / n_i``, planted in
``_mean_posteriors``) and against a loss threshold read as 0.001 in the
metric's own unit (planted in ``_relative_to_control``):

=============================  =========  =========  ==============  ==============
cell                           this       Normal     each arm's own  absolute 0.001
=============================  =========  =========  ==============  ==============
A/A 5,000/5,000                42 / 46    43 / 45    43 / 45         21 / 16
A/A 20,000/20,000              51 / 45    51 / 45    51 / 44         38 / 33
A/A 600/5,400                  1 / 50     1 / 50     95 / 3          2 / 20
A/A 5,400/600                  31 / 3     32 / 3     0 / 123         18 / 0
A/A 6,000/54,000               48 / 47    48 / 47    99 / 26         28 / 27
A/A 2/2 users, normal values   15 / 14    204 / 197  16 / 13         0 / 0
A/A 5/5 users, normal values   51 / 54    87 / 85    51 / 55         3 / 4
10% lift, 20,000 per arm       488 / 2    486 / 2    490 / 2         366 / 2
10% lift, 40,000 per arm       980 / 0    981 / 0    981 / 0         936 / 0
20% lift, 5,000 per arm        402 / 1    404 / 1    407 / 1         268 / 0
10% lift, 20,000, x100 values  488 / 2    486 / 2    490 / 2         33 / 0
=============================  =========  =========  ==============  ==============

The Normal posterior ignores that the variance is estimated: with 2 users
per variant it calls 401 winners in 2,000 A/A experiments, with 5 users 172.
Each variant's own variance calls the larger variant the winner of an A/A
experiment at an uneven split more often than 73 times in 2,000: in the
small variant a sample's mean and its spread rise and fall together, so a
variant that drew few buyers also looks precise.  The absolute threshold
passes every A/A cell and fails on power, and at 100 times the unit it
calls 33 winners where the relative one calls 488.  A Student-t drawn
independently for each variant passes every cell here (29 and 111 in the
two small cells); ``test_bayesian_means.py``'s probability to be best at 2
users per variant is what tells it apart.  At this module's seed the 10%
lift at 20,000 per arm reads low (488, against 529 to 557 at seeds 1 to
10), 4 above its floor.

The draws come from one ``numpy`` Generator per cell with a committed seed,
and each analysis from its own committed seed, so every count is the same on
every run.  Each test asserts its band before its exact counts: a change in
numpy's random stream reads as an exact mismatch with the band holding, a
change in the method as the band failing.  Each analysis draws 20,000 Monte
Carlo samples per variant, not the API's 100,000, to keep the directory's
wall time down, as ``test_bayesian_stop_winner.py`` does.  The exact counts
were measured on macOS arm64.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Tuple

import numpy as np
import pytest
from scipy.stats import binom, norm

from backend.app.schemas.bayesian import BayesianConfig, BayesianDecision
from backend.app.services import bayesian_service
from backend.app.services.mean_arms import mean_arm_sums
from backend.tests.unit.stats_validation.test_false_winner_unequal_split import (
    Normal,
    Revenue,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

SEED = 2214
SIMS = 2_000
MC_SAMPLES = 20_000
ALPHA = 0.05

#: At most this many of 2,000 A/A sims call a winner.
MAX_EITHER = int(binom.ppf(0.999, SIMS, ALPHA))
#: At most this many A/A sims call a winner for one variant.
MAX_ONE_SIDED = int(binom.ppf(0.999, SIMS, ALPHA / 2))


@dataclass(frozen=True)
class Cell:
    """Users of the control and the treatment, the treatment's lift, and the
    unit of every value (``scale``); ``stream`` names the cell whose draws it
    reuses (its own name when None).  ``values`` is ``"revenue"`` (the
    zero-inflated revenue) or ``"normal"`` (every user a value from
    normal(100, 10): a coefficient of variation of 0.1)."""

    control: int
    treatment: int
    lift: float = 0.0
    scale: float = 1.0
    stream: str = ""
    values: str = "revenue"


CELLS: Dict[str, Cell] = {
    "aa_5000_5000": Cell(5_000, 5_000),
    "aa_20000_20000": Cell(20_000, 20_000),
    "aa_600_5400": Cell(600, 5_400),
    "aa_5400_600": Cell(5_400, 600),
    "aa_6000_54000": Cell(6_000, 54_000),
    "power10_20000": Cell(20_000, 20_000, 0.1),
    "power10_40000": Cell(40_000, 40_000, 0.1),
    "power20_5000": Cell(5_000, 5_000, 0.2),
    "power10_20000_x100": Cell(20_000, 20_000, 0.1, 100.0, "power10_20000"),
    "aa_normal_2_2": Cell(2, 2, values="normal"),
    "aa_normal_5_5": Cell(5, 5, values="normal"),
}

#: (up, down), as measured at ``SEED``.
EXACT: Dict[str, Tuple[int, int]] = {
    "aa_5000_5000": (42, 46),
    "aa_20000_20000": (51, 45),
    "aa_600_5400": (1, 50),
    "aa_5400_600": (31, 3),
    "aa_6000_54000": (48, 47),
    "power10_20000": (488, 2),
    "power10_40000": (980, 0),
    "power20_5000": (402, 1),
    "power10_20000_x100": (488, 2),
    "aa_normal_2_2": (15, 14),
    "aa_normal_5_5": (51, 54),
}

#: Power, measured with ``run_cell`` at seeds 1 to 10 (20,000 sims in all).
POWER_MEASURED = {
    "power10_20000": 5_451 / 20_000,
    "power10_40000": 9_680 / 20_000,
    "power20_5000": 4_094 / 20_000,
}
#: The plan's battery, on its own code, at 2,000 sims.
POWER_PLANNED = {"power10_20000": 553, "power10_40000": 963, "power20_5000": 395}


@dataclass(frozen=True)
class CellResult:
    sims: int
    up: int
    down: int


def run_cell(name: str, seed: int = SEED) -> CellResult:
    cell = CELLS[name]
    stream = cell.stream or name
    index = list(CELLS).index(stream)
    # One stream per cell, so adding a cell never changes another's draws.
    rng = np.random.default_rng([seed, index])
    if cell.values == "normal":
        control_revenue = treatment_revenue = Normal(100.0)
    else:
        control_revenue = Revenue(value_scale=cell.scale)
        treatment_revenue = Revenue(value_scale=cell.scale * (1.0 + cell.lift))
    config = BayesianConfig()
    up = down = 0
    for i in range(SIMS):
        arms = []
        for n, revenue in (
            (cell.control, control_revenue),
            (cell.treatment, treatment_revenue),
        ):
            _, values = revenue(rng, n)
            arms.append(mean_arm_sums(n, values))
        analysis = bayesian_service._analyze_mean_sums(
            arms,
            0,
            config,
            n_samples=MC_SAMPLES,
            seed=(seed * 100 + index) * 10_000 + i,
        )
        if analysis["decision"] == BayesianDecision.STOP_WINNER:
            ptbb = analysis["probability_to_be_best"]
            if ptbb[1] > ptbb[0]:
                up += 1
            else:
                down += 1
    return CellResult(SIMS, up, down)


@lru_cache(maxsize=None)
def result(name: str) -> CellResult:
    return run_cell(name)


def _exact(name: str, measured: CellResult) -> None:
    got = (measured.up, measured.down)
    assert got == EXACT[name], f"{name}: measured {got}, pinned {EXACT[name]}"


def test_the_bounds_are_the_binomial_quantiles():
    assert (MAX_EITHER, MAX_ONE_SIDED) == (131, 73)
    assert {
        name: int(binom.ppf(0.001, SIMS, p)) for name, p in POWER_MEASURED.items()
    } == {"power10_20000": 484, "power10_40000": 899, "power20_5000": 355}
    assert bayesian_service.PROB_BEST_THRESHOLD == 0.975


@pytest.mark.parametrize("name", [n for n in CELLS if n.startswith("aa_")])
def test_aa_experiments_call_few_winners_for_either_variant(name):
    measured = result(name)
    assert measured.sims == SIMS
    assert measured.up + measured.down <= MAX_EITHER, (name, measured)
    assert measured.up <= MAX_ONE_SIDED, (name, measured)
    assert measured.down <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


def _two_sample_band(p_a: float, p_b: float) -> float:
    """Half-width of the 99.9% band of the difference of two Binomial(2,000)
    counts, under a common p."""
    p = (p_a + p_b) / 2
    return float(norm.ppf(0.9995)) * math.sqrt(2 * SIMS * p * (1 - p))


@pytest.mark.parametrize("name", sorted(POWER_PLANNED))
def test_a_lift_is_found_as_often_as_measured(name):
    measured = result(name)
    floor = int(binom.ppf(0.001, SIMS, POWER_MEASURED[name]))
    assert measured.up >= floor, (name, measured.up, floor)
    planned = POWER_PLANNED[name]
    band = _two_sample_band(measured.up / SIMS, planned / SIMS)
    assert abs(measured.up - planned) <= band, (name, measured.up, planned, band)
    assert measured.down <= MAX_ONE_SIDED, (name, measured)
    _exact(name, measured)


def test_the_winners_do_not_depend_on_the_unit():
    """Every value 100 times larger, the same draws: the same winners."""
    hundred = result("power10_20000_x100")
    one = result("power10_20000")
    assert (hundred.up, hundred.down) == (one.up, one.down)
    _exact("power10_20000_x100", hundred)
