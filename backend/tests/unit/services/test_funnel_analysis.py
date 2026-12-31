"""A funnel metric's steps and statistics (#2599).

* **The steps count in order** (``event_matching.steps_reached``): a step
  before the one ahead of it does not count, a repeated step needs its own
  event, and events of one instant count in the steps' order whichever way
  they are read.
* **Each step against exposure** (``funnel_analysis.funnel_arms``): over every
  assigned user of the variant, never over those who did the step before.
* **One correction family** (M22): the p-values of every step and treatment
  are adjusted together. An experiment with a conversion metric and two
  funnels of six steps, one treatment, makes 13 tests, not 3.
* **Of the previous step** is a plain share: no p-value and no interval.
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from backend.app.schemas.results import MetricResult
from backend.app.services import funnel_analysis as funnel
from backend.app.services.event_matching import steps_reached
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    adjusted_p_values,
    binomial_metric_result,
)

pytestmark = pytest.mark.unit

STEPS = ("view_item", "add_to_cart", "purchase")


def _metric(**fields):
    return SimpleNamespace(
        **{
            "id": "0c5b5f6e-0000-4000-8000-000000000001",
            "name": "Checkout",
            "metric_type": "conversion",
            "is_primary": True,
            "lower_is_better": False,
            **fields,
        }
    )


@pytest.mark.regression
@pytest.mark.parametrize(
    "events,reached",
    [
        ([], 0),
        ([(1, "view_item")], 1),
        ([(1, "view_item"), (2, "add_to_cart"), (3, "purchase")], 3),
        # Read in any order: the instants decide.
        ([(3, "purchase"), (1, "view_item"), (2, "add_to_cart")], 3),
        # Step 3 before step 2, and never after it.
        ([(1, "view_item"), (2, "purchase"), (3, "add_to_cart")], 2),
        # Step 3 before step 2, and again after it.
        (
            [
                (1, "view_item"),
                (2, "purchase"),
                (3, "add_to_cart"),
                (4, "purchase"),
            ],
            3,
        ),
        # A step skipped: nothing after it counts.
        ([(1, "view_item"), (2, "purchase")], 1),
        ([(1, "add_to_cart"), (2, "purchase")], 0),
        # A step done twice is one step.
        ([(1, "view_item"), (2, "view_item"), (3, "view_item")], 1),
        # The first view is late, the first cart before it: the second counts.
        ([(1, "add_to_cart"), (2, "view_item"), (3, "add_to_cart")], 2),
    ],
)
def test_steps_count_in_order(events, reached):
    assert steps_reached(STEPS, events) == reached


def test_events_of_one_instant_count_in_the_steps_order_however_they_are_read():
    at_once = [(5, name) for name in STEPS]
    for events in itertools.permutations(at_once):
        assert steps_reached(STEPS, events) == 3
    # Beside others: a purchase before the instant does not count, one in it does.
    assert steps_reached(STEPS, [(4, "purchase"), *at_once[:2]]) == 2
    assert steps_reached(STEPS, [(4, "purchase"), *at_once]) == 3


def test_a_step_named_twice_needs_two_events():
    steps = ("view_item", "add_to_cart", "view_item")
    assert steps_reached(steps, [(1, "view_item"), (2, "add_to_cart")]) == 2
    assert steps_reached(steps, [(1, "view_item"), (1, "add_to_cart")]) == 2
    again = [(1, "view_item"), (1, "add_to_cart"), (1, "view_item")]
    assert steps_reached(steps, again) == 3


VARIANTS = [f"0c5b5f6e-0000-4000-8000-00000000000{n}" for n in range(4)]


def _arms(reached, users=1000, names=STEPS):
    """The funnel of ``reached`` (one tuple of counts per arm, control
    first), from users who each did some first steps."""
    counts, done = [], {}
    for index, arm in enumerate(reached):
        variant = VARIANTS[index]
        counts.append(
            {
                "variant_id": variant,
                "variant_name": "control" if index == 0 else f"treatment {index}",
                "is_control": index == 0,
                "sample_size": users,
            }
        )
        for user in range(arm[0]):
            done[(variant, f"u{user}")] = sum(1 for count in arm if count > user)
    return funnel.funnel_arms(names, done, counts)


#: 1,000 users in each arm: the documentation's example.
EXAMPLE = [(500, 150, 75), (500, 200, 90)]


def _tested(result):
    return [
        v
        for step in result["funnel_steps"]
        for v in step["variants"]
        if not v["is_control"]
    ]


@pytest.mark.regression
def test_each_step_is_a_share_of_every_assigned_user():
    """Every step is over the 1,000 assigned users, not over the users who
    did the step before; it is a conversion's result on the same counts, and
    the metric's own variants are the last step's."""
    metric = _metric()
    prepared = _arms(EXAMPLE)
    assert [arm.reached for arm in prepared.arms] == EXAMPLE
    result = funnel.funnel_metric_result(prepared, 0.05, "none", metric=metric)
    assert (result["metric_type"], result["analysis"]) == ("funnel", "funnel")
    assert [s["event_name"] for s in result["funnel_steps"]] == list(STEPS)
    assert [s["step"] for s in result["funnel_steps"]] == [1, 2, 3]
    for index, step in enumerate(result["funnel_steps"]):
        alone = binomial_metric_result(
            [(arm.variant, arm.n, arm.reached[index]) for arm in prepared.arms],
            0.05,
            "none",
            metric=metric,
        )
        for variant, expected in zip(step["variants"], alone["variants"]):
            share = variant.pop("share_of_previous_step")
            assert variant == expected
            assert variant["sample_size"] == 1000
            assert (share is None) == (index == 0)
    assert [v["mean"] for v in result["variants"]] == [0.075, 0.09]
    last = result["funnel_steps"][-1]["variants"]
    assert result["variants"] == last
    # The schema takes it, and every other metric's entry has the field null.
    answered = MetricResult.model_validate(result).model_dump()
    assert len(answered["funnel_steps"]) == 3
    plain = MetricResult.model_validate(alone).model_dump()
    assert plain["funnel_steps"] is None


@pytest.mark.regression
def test_the_share_of_the_previous_step_is_a_plain_share():
    """More users reach the cart and more buy, though a smaller share of
    those in the cart buys: 7.5% to 9.0% of assigned users, 50% to 45% of the
    step before. Only the first is compared."""
    result = funnel.funnel_metric_result(_arms(EXAMPLE), 0.05, "none", metric=_metric())
    shares = [
        [v["share_of_previous_step"] for v in step["variants"]]
        for step in result["funnel_steps"]
    ]
    assert shares == [[None, None], [0.3, 0.4], [0.5, 0.45]]
    (added,) = {
        key
        for step in result["funnel_steps"]
        for variant in step["variants"]
        for key in variant
        if "previous" in key
    }
    assert added == "share_of_previous_step"
    # Nobody did the step before: no share of it.
    empty = funnel.funnel_metric_result(
        _arms([(5, 0, 0), (5, 0, 0)]), 0.05, "none", metric=_metric()
    )
    assert [
        v["share_of_previous_step"] for v in empty["funnel_steps"][2]["variants"]
    ] == [None, None]
    assert empty["winning_variant_id"] is None


@pytest.mark.regression
@pytest.mark.parametrize("method", ["bonferroni", "benjamini_hochberg"])
def test_every_step_and_treatment_is_one_correction_family(method):
    """Two treatments and three steps are six tests: each adjusted p-value is
    the six's together, and the last step's is the metric's own."""
    reached = [(500, 150, 75), (520, 200, 90), (560, 190, 110)]
    plain = funnel.funnel_metric_result(_arms(reached), 0.05, "none", metric=_metric())
    result = funnel.funnel_metric_result(_arms(reached), 0.05, method, metric=_metric())
    p_values = [v["p_value"] for v in _tested(plain)]
    assert len(p_values) == 6
    expected = adjusted_p_values(p_values, method)
    assert [v["adjusted_p_value"] for v in _tested(result)] == expected
    assert [v["is_significant"] for v in _tested(result)] == [
        p < 0.05 for p in expected
    ]
    assert [v["adjusted_p_value"] for v in result["variants"][1:]] == expected[-2:]
    if method == "bonferroni":
        assert expected == pytest.approx([min(1.0, 6 * p) for p in p_values])
    # A treatment significant alone and not with its family's six does not win.
    assert plain["variants"][2]["p_value"] < 0.05
    assert result["has_significant_result"] == any(
        v["is_significant"] for v in result["variants"]
    )


@pytest.mark.regression
def test_the_steps_are_in_the_multiple_test_family():
    """A conversion and two funnels of six steps, one treatment: 13 tests
    are counted, 1 and 6 and 6, where the metrics alone are 3. Bonferroni's
    factor on each p-value is its metric's count."""
    names = tuple(f"step_{n}" for n in range(1, 7))
    # Far enough apart that no adjusted p-value is capped at 1.
    reached = [(600, 500, 400, 300, 200, 100), (700, 600, 500, 400, 300, 200)]
    metric = _metric()
    prepared = _arms(reached, names=names)
    factors = []

    def count(variants):
        # One the correction left out has no adjusted p-value.
        for variant in variants:
            if variant["adjusted_p_value"] is not None:
                factors.append(
                    round(variant["adjusted_p_value"] / variant["p_value"], 6)
                )

    for _ in range(2):
        result = funnel.funnel_metric_result(
            prepared, 0.05, "bonferroni", metric=metric
        )
        count(_tested(result))
    arms = [
        (BinomialVariant("c", "control", True), 1000, 100),
        (BinomialVariant("t", "treatment", False), 1000, 140),
    ]
    plain = binomial_metric_result(arms, 0.05, "bonferroni", metric=metric)
    count(plain["variants"][1:])
    assert len(factors) == 13, f"tests counted {len(factors)} != 13"
    assert factors == [6.0] * 12 + [1.0], factors


@pytest.mark.regression
@pytest.mark.parametrize("method", ["bonferroni", "benjamini_hochberg"])
def test_the_correction_can_change_a_two_variant_funnel_s_decision(method):
    """One treatment, three steps, 1,000 users in each arm, 75 against 102 at
    the last step: significant with no correction, and not with one, because
    the steps are corrected together."""
    prepared = _arms([(500, 150, 75), (500, 160, 102)])
    alone = funnel.funnel_metric_result(prepared, 0.05, "none", metric=_metric())
    assert alone["variants"][1]["p_value"] < 0.05
    assert alone["winning_variant_id"] == VARIANTS[1]
    corrected = funnel.funnel_metric_result(prepared, 0.05, method, metric=_metric())
    (treatment,) = corrected["variants"][1:]
    assert treatment["p_value"] == alone["variants"][1]["p_value"]
    assert treatment["adjusted_p_value"] > 0.05
    # The interval, which no correction changes, still excludes 0.
    assert treatment["absolute_difference_ci"][0] > 0
    assert treatment["is_significant"] is False
    assert corrected["winning_variant_id"] is None


@pytest.mark.regression
def test_the_winner_is_the_last_step_s():
    """An early step's significant change names no winner: the metric's own
    result is its last step's. A lower-is-better funnel's winner lowers it."""
    early = funnel.funnel_metric_result(
        _arms([(500, 100, 50), (700, 101, 50)]), 0.05, "none", metric=_metric()
    )
    assert early["funnel_steps"][0]["variants"][1]["is_significant"] is True
    assert early["has_significant_result"] is False
    assert early["winning_variant_id"] is None
    late = [(500, 200, 60), (500, 200, 120)]
    won = funnel.funnel_metric_result(_arms(late), 0.05, "none", metric=_metric())
    assert won["winning_variant_id"] == VARIANTS[1]
    lower = funnel.funnel_metric_result(
        _arms(late), 0.05, "none", metric=_metric(lower_is_better=True)
    )
    assert lower["has_significant_result"] is True
    assert lower["winning_variant_id"] is None
    fewer = funnel.funnel_metric_result(
        _arms(late[::-1]), 0.05, "none", metric=_metric(lower_is_better=True)
    )
    assert fewer["winning_variant_id"] == VARIANTS[1]
