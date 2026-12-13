"""``reference.newcombe_interval`` and ``reference.wilson_interval``: the
interval ``GET /api/v1/results/{id}`` gives a proportion's difference,
against a second implementation.

The copy is written from the results page (Newcombe's interval built from
each variant's Wilson score interval, at the response's confidence level)
with the standard library only. Here it is held to statsmodels'
``confint_proportions_2indep(..., method="newcomb")`` and
``proportion_confint(..., method="wilson")`` to 1e-12, on generated counts
(0 and every user included) and on ShopLab's seed-1 checkout, and to one
Wilson interval worked by hand. ``reference.compare`` still leaves a
proportion's interval None.

This file imports the library directly, not through ``library.py`` (which
also imports the docs runner): nothing here is checked against another copy
of the same formula written for this repository.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest
from statsmodels.stats.proportion import confint_proportions_2indep, proportion_confint

LIBRARY_ROOT = Path(__file__).resolve().parents[4] / "tests" / "ground_truth"
if str(LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(LIBRARY_ROOT))

from ground_truth import reference

pytestmark = pytest.mark.unit

#: ShopLab's seed-1 checkout: (users, buyers) per arm, the plan's pins.
STANDARD = (251, 143)
ONE_PAGE = (265, 171)
LEVELS = (0.8, 0.9, 0.95, 0.99)


def _statsmodels(control, treatment, level):
    """statsmodels' interval of the treatment's share minus the control's."""
    (n_c, x_c), (n_t, x_t) = control, treatment
    low, high = confint_proportions_2indep(
        x_t, n_t, x_c, n_c, method="newcomb", compare="diff", alpha=1 - level
    )
    return float(low), float(high)


def _cases(seed: int, count: int) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """(control, treatment) counts: random sizes, and shares at 0, at every
    user and anywhere between, so the edges of both arms come up."""
    rng = random.Random(seed)
    cases = []
    for _ in range(count):
        arms = []
        for _ in range(2):
            n = rng.choice([1, 2, 3, rng.randint(4, 60), rng.randint(61, 20_000)])
            x = rng.choice([0, n, rng.randint(0, n)])
            arms.append((n, x))
        cases.append((arms[0], arms[1]))
    return cases


@pytest.mark.parametrize("level", LEVELS)
def test_newcombe_equals_statsmodels_on_generated_counts(level):
    cases = _cases(seed=round(level * 100), count=500)
    edges = {x in (0, n) for arm in cases for n, x in arm}
    assert edges == {True, False}, "the cases miss the edges"
    worst = []
    for control, treatment in cases:
        mine = reference.newcombe_interval(*control, *treatment, level)
        theirs = _statsmodels(control, treatment, level)
        gap = max(abs(a - b) for a, b in zip(mine, theirs))
        if gap > 1e-12:
            worst.append((control, treatment, mine, theirs))
    assert worst == [], worst[:3]


def test_newcombe_at_shoplab_s_seed_1_checkout():
    mine = reference.newcombe_interval(*STANDARD, *ONE_PAGE, 0.95)
    theirs = _statsmodels(STANDARD, ONE_PAGE, 0.95)
    assert mine == pytest.approx(theirs, abs=1e-12)
    assert [round(end, 6) for end in mine] == [-0.008619, 0.158428]
    # The interval goes with Fisher's p, which compare gives, and is not
    # centred on the difference.
    (comparison,) = reference.compare(
        {
            "standard": [1.0] * 143 + [0.0] * 108,
            "one_page": [1.0] * 171 + [0.0] * 94,
        },
        "proportion",
        "benjamini_hochberg",
        0.95,
    )
    assert round(comparison.p_value, 6) == 0.086694
    assert comparison.absolute_difference_ci is None
    middle = (mine[0] + mine[1]) / 2
    assert abs(middle - comparison.absolute_difference) > 1e-4


@pytest.mark.parametrize("level", LEVELS)
def test_wilson_equals_statsmodels_on_generated_counts(level):
    worst = []
    for control, treatment in _cases(seed=7 + round(level * 100), count=300):
        for n, x in (control, treatment):
            share, low, high = reference.wilson_interval(x, n, level)
            theirs = proportion_confint(x, n, alpha=1 - level, method="wilson")
            assert share == x / n
            if max(abs(low - theirs[0]), abs(high - theirs[1])) > 1e-12:
                worst.append((x, n, (low, high), theirs))
    assert worst == [], worst[:3]


def test_a_wilson_interval_worked_by_hand():
    """3 of 10 at 95%: p = 0.3, n = 10, z = 1.959963984540054.

    z^2 = 3.841458820694125; 1 + z^2 / n = 1.384145882069413;
    centre = (0.3 + z^2 / 20) / 1.384145882069413
           = 0.4920729410347062 / 1.384145882069413 = 0.355506559972578;
    p (1 - p) / n + z^2 / 4n^2 = 0.021 + 0.009603647051735 = 0.030603647051735,
    whose square root is 0.174938980938313;
    half = z / 1.384145882069413 * 0.174938980938313
         = 1.416009692280228 * 0.174938980938313 = 0.247715292566277;
    so (0.355506559972578 - 0.247715292566277, + ) = (0.107791267406301,
    0.603221852538855), the (0.108, 0.603) the textbooks print.
    """
    share, low, high = reference.wilson_interval(3, 10, 0.95)
    assert share == 0.3
    assert low == pytest.approx(0.107791267406301, abs=1e-12)
    assert high == pytest.approx(0.603221852538855, abs=1e-12)


@pytest.mark.parametrize(
    "args,message",
    [
        ((0, 0, 0.95), "a share needs a user"),
        ((11, 10, 0.95), "converted from 0 to users"),
        ((-1, 10, 0.95), "converted from 0 to users"),
        ((3.0, 10, 0.95), "whole numbers"),
        ((3, 10, 1.0), "strictly between 0 and 1"),
        ((3, 10, 95), "strictly between 0 and 1"),
    ],
)
def test_wilson_refuses_what_no_share_can_be(args, message):
    with pytest.raises(ValueError, match=message):
        reference.wilson_interval(*args)


def test_newcombe_refuses_an_arm_with_no_user():
    with pytest.raises(ValueError, match="a share needs a user"):
        reference.newcombe_interval(0, 0, 10, 3, 0.95)
