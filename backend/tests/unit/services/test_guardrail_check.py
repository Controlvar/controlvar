"""A guardrail's check: each step, each refusal, and its composition (#2218).

``guardrail_check.decide`` goes through its steps in order and the first that
holds decides (the order is in its module docstring).  Each reason has its
own fixture here, and each adjacent pair of steps has one where both hold,
so moving a step reads as the wrong reason.  ``check_mean_arms`` and
``check_conversion_arms`` are ``decide`` on ``compare_mean_arms`` and
``compare_conversion_arms`` at ``ALPHA`` and ``TAU_SQUARED``, and each
comparison is ``_mean_msprt`` on the two arms' sums; the composition tests
hold that, so the battery in ``test_guardrail_battery.py``, which calls
``_mean_msprt`` and ``decide``, measures the code that runs.
"""

from __future__ import annotations

import dataclasses
import math
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Sequence

import numpy as np
import pytest

from backend.app.services import guardrail_check as g
from backend.app.services import sequential_testing_service as sequential_module
from backend.app.services.mean_arms import (
    PreparedMeanArms,
    mean_arm_sums,
    prepared_for_tests,
)
from backend.app.services.sequential_testing_service import (
    ArmComparison,
    ConfidenceSequence,
    SequentialTestingService,
)
from backend.app.services.sufficient_stats_analysis import BinomialVariant

pytestmark = [pytest.mark.unit]

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
CONTROL = BinomialVariant("c", "Control", True)
TREATMENT = BinomialVariant("t", "Treatment", False)
SECOND = BinomialVariant("t2", "Second", False)

#: The widths of the columns a check is stored in.
STATE_WIDTH = 20
REASON_WIDTH = 32
ALERTED_WIDTH = 64


def _guardrail(**changes):
    keywords = {
        "lower_is_better": False,
        "max_harm_percent": 10.0,
        "min_users": 100,
        "newest_event_at": NOW,
        "now": NOW,
    }
    keywords.update(changes)
    return keywords


def _spread(n: int, low: float, high: float) -> List[float]:
    """``n`` users, half at ``low`` and half at ``high``."""
    return [low] * (n // 2) + [high] * (n - n // 2)


def _arms(*arms) -> PreparedMeanArms:
    return prepared_for_tests(
        [(variant, n, len(values), list(values)) for variant, n, values in arms]
    )


def _mean_check(prepared: PreparedMeanArms, **changes) -> g.GuardrailCheck:
    return g.check_mean_arms(prepared, **_guardrail(**changes))


def _comparison(
    variant=TREATMENT,
    control=(100, 1000.0, 20000.0),
    treatment=(100, 1000.0, 20000.0),
    lower=-1.0,
    upper=1.0,
    interval=True,
) -> ArmComparison:
    cs = (
        ConfidenceSequence(lower, upper, upper - lower, control[0] + treatment[0])
        if interval
        else None
    )
    return ArmComparison(variant, control, treatment, cs)


def _reason(check: g.GuardrailCheck):
    return (check.state, check.reason)


# ---------------------------------------------------------------------------
# Each reason
# ---------------------------------------------------------------------------

#: Users with values that vary, in both arms: measured.
VARIED = _arms(
    (CONTROL, 1000, _spread(1000, 1.0, 3.0)),
    (TREATMENT, 1000, _spread(1000, 1.0, 3.0)),
)


def test_a_metric_with_no_events_reads_no_recent_events():
    no_events = _arms((CONTROL, 1000, []), (TREATMENT, 1000, []))
    check = _mean_check(no_events, newest_event_at=None, min_users=1000)
    assert _reason(check) == (g.NOT_MEASURED, g.NO_RECENT_EVENTS)


def test_events_older_than_a_day_read_no_recent_events():
    check = _mean_check(VARIED, newest_event_at=NOW - timedelta(hours=25))
    assert _reason(check) == (g.NOT_MEASURED, g.NO_RECENT_EVENTS)


def test_events_exactly_a_day_old_are_recent():
    check = _mean_check(VARIED, newest_event_at=NOW - g.RECENT_EVENTS)
    assert _reason(check) == (g.NO_BREACH, None)


def test_one_user_short_of_the_minimum_reads_too_few_users():
    prepared = _arms(
        (CONTROL, 100, _spread(100, 1.0, 3.0)),
        (TREATMENT, 99, _spread(99, 1.0, 3.0)),
    )
    assert _reason(_mean_check(prepared)) == (g.NOT_MEASURED, g.TOO_FEW_USERS)
    control_short = _arms(
        (CONTROL, 99, _spread(99, 1.0, 3.0)),
        (TREATMENT, 100, _spread(100, 1.0, 3.0)),
    )
    assert _reason(_mean_check(control_short)) == (g.NOT_MEASURED, g.TOO_FEW_USERS)
    at_the_minimum = _arms(
        (CONTROL, 100, _spread(100, 1.0, 3.0)),
        (TREATMENT, 100, _spread(100, 1.0, 3.0)),
    )
    assert _reason(_mean_check(at_the_minimum)) == (g.NO_BREACH, None)


def test_an_empty_arm_reads_no_comparison_group():
    empty_treatment = _arms(
        (CONTROL, 1000, _spread(1000, 1.0, 3.0)), (TREATMENT, 0, [])
    )
    assert _reason(_mean_check(empty_treatment)) == (
        g.NOT_MEASURED,
        g.NO_COMPARISON_GROUP,
    )
    empty_control = _arms((CONTROL, 0, []), (TREATMENT, 1000, _spread(1000, 1.0, 3.0)))
    assert _reason(_mean_check(empty_control)) == (
        g.NOT_MEASURED,
        g.NO_COMPARISON_GROUP,
    )


def test_no_treatment_reads_no_comparison_group():
    control_only = _arms((CONTROL, 1000, _spread(1000, 1.0, 3.0)))
    check = _mean_check(control_only)
    assert _reason(check) == (g.NOT_MEASURED, g.NO_COMPARISON_GROUP)
    assert check == g.GuardrailCheck(
        g.NOT_MEASURED, g.NO_COMPARISON_GROUP, None, None, None, ()
    )


def test_a_control_mean_of_zero_reads_control_is_zero():
    prepared = _arms((CONTROL, 1000, []), (TREATMENT, 1000, _spread(1000, 1.0, 3.0)))
    assert _reason(_mean_check(prepared)) == (g.NOT_MEASURED, g.CONTROL_IS_ZERO)


def test_every_user_at_the_arms_mean_reads_no_variance():
    prepared = _arms((CONTROL, 1000, [2.0] * 1000), (TREATMENT, 1000, [3.0] * 1000))
    assert _reason(_mean_check(prepared)) == (g.NOT_MEASURED, g.NO_VARIANCE)


def test_decide_returns_five_reasons_and_leaves_three_to_its_callers():
    assert set(g.REASONS) - {
        g.NO_COMPARISON_GROUP,
        g.TOO_FEW_USERS,
        g.NO_RECENT_EVENTS,
        g.CONTROL_IS_ZERO,
        g.NO_VARIANCE,
    } == {g.NOT_CHECKED_YET, g.EVALUATED_LOCALLY, g.CHECK_FAILED}


# ---------------------------------------------------------------------------
# The order: each adjacent pair of steps, both holding
# ---------------------------------------------------------------------------


def test_an_empty_arm_comes_before_too_few_users():
    prepared = _arms((CONTROL, 50, _spread(50, 1.0, 3.0)), (TREATMENT, 0, []))
    assert _reason(_mean_check(prepared)) == (g.NOT_MEASURED, g.NO_COMPARISON_GROUP)


def test_too_few_users_comes_before_no_recent_events():
    prepared = _arms(
        (CONTROL, 50, _spread(50, 1.0, 3.0)),
        (TREATMENT, 50, _spread(50, 1.0, 3.0)),
    )
    check = _mean_check(prepared, newest_event_at=None)
    assert _reason(check) == (g.NOT_MEASURED, g.TOO_FEW_USERS)


def test_no_recent_events_comes_before_control_is_zero():
    prepared = _arms((CONTROL, 1000, []), (TREATMENT, 1000, _spread(1000, 1.0, 3.0)))
    check = _mean_check(prepared, newest_event_at=NOW - timedelta(hours=25))
    assert _reason(check) == (g.NOT_MEASURED, g.NO_RECENT_EVENTS)


def test_control_is_zero_comes_before_no_variance():
    prepared = _arms((CONTROL, 1000, []), (TREATMENT, 1000, [5.0] * 1000))
    assert _reason(_mean_check(prepared)) == (g.NOT_MEASURED, g.CONTROL_IS_ZERO)


def test_no_variance_comes_before_a_breach():
    breached = _comparison(lower=50.0, upper=60.0)
    unmeasured = _comparison(variant=SECOND, interval=False)
    check = g.decide([breached, unmeasured], **_guardrail(lower_is_better=True))
    assert _reason(check) == (g.NOT_MEASURED, g.NO_VARIANCE)
    assert _reason(g.decide([breached], **_guardrail(lower_is_better=True))) == (
        g.BREACHED,
        None,
    )


# ---------------------------------------------------------------------------
# The breach
# ---------------------------------------------------------------------------

LOWER = _spread(1000, 1.0, 3.0)
HIGHER = _spread(1000, 3.0, 5.0)


@pytest.mark.parametrize(
    ("treatment_values", "lower_is_better", "expected"),
    [
        (HIGHER, True, g.BREACHED),
        (HIGHER, False, g.NO_BREACH),
        (LOWER, True, g.NO_BREACH),
        (LOWER, False, g.BREACHED),
    ],
)
def test_the_worse_side_is_the_metrics_own(treatment_values, lower_is_better, expected):
    middle = _spread(1000, 2.0, 4.0)
    prepared = _arms((CONTROL, 1000, middle), (TREATMENT, 1000, treatment_values))
    check = _mean_check(prepared, lower_is_better=lower_is_better)
    assert _reason(check) == (expected, None)
    assert check.treatments[0].breached is (expected == g.BREACHED)


#: Control mean 10 (100 users summing to 1,000) and a margin of 50%: 5.0
#: exactly.
TEN = (100, 1000.0, 20000.0)


def test_a_harm_of_exactly_the_margin_is_not_a_breach():
    at_upper = _comparison(control=TEN, lower=5.0, upper=7.0)
    past_upper = _comparison(control=TEN, lower=math.nextafter(5.0, 6.0), upper=7.0)
    at_lower = _comparison(control=TEN, lower=-7.0, upper=-5.0)
    past_lower = _comparison(control=TEN, lower=-7.0, upper=math.nextafter(-5.0, -6.0))
    half = {"max_harm_percent": 50.0}
    for comparison, lower_is_better, expected in (
        (at_upper, True, g.NO_BREACH),
        (past_upper, True, g.BREACHED),
        (at_lower, False, g.NO_BREACH),
        (past_lower, False, g.BREACHED),
    ):
        check = g.decide(
            [comparison], **_guardrail(lower_is_better=lower_is_better, **half)
        )
        assert check.margin == 5.0
        assert _reason(check) == (expected, None), (comparison, lower_is_better)


def test_the_margin_is_a_share_of_the_controls_absolute_mean():
    negative = (100, -1000.0, 20000.0)
    treatment = (100, 1000.0, 20000.0)
    comparison = _comparison(control=negative, treatment=treatment, lower=5.5, upper=9)
    check = g.decide(
        [comparison], **_guardrail(lower_is_better=True, max_harm_percent=50.0)
    )
    assert (check.margin, check.control_mean) == (5.0, -10.0)
    assert _reason(check) == (g.BREACHED, None)
    assert check.treatments[0].relative_difference_percent == 200.0
    wider = g.decide(
        [_comparison(control=TEN, treatment=(100, 2000.0, 50000.0), lower=7, upper=9)],
        **_guardrail(lower_is_better=True, max_harm_percent=50.0),
    )
    assert (wider.margin, _reason(wider)) == (5.0, (g.BREACHED, None))


def test_a_harm_in_the_second_treatment_alone_is_a_breach():
    middle = _spread(1000, 2.0, 4.0)
    prepared = _arms(
        (CONTROL, 1000, middle),
        (TREATMENT, 1000, middle),
        (SECOND, 1000, LOWER),
    )
    check = _mean_check(prepared)
    assert _reason(check) == (g.BREACHED, None)
    assert [t.variant_name for t in check.treatments] == ["Treatment", "Second"]
    assert [t.breached for t in check.treatments] == [False, True]


def test_a_conversion_harm_is_a_breach():
    arms = [(CONTROL, 10_000, 1_000), (TREATMENT, 10_000, 700)]
    check = g.check_conversion_arms(arms, **_guardrail())
    assert _reason(check) == (g.BREACHED, None)
    assert check.control_mean == 0.1
    assert check.treatments[0].mean == 0.07
    same = [(CONTROL, 10_000, 1_000), (TREATMENT, 10_000, 1_000)]
    assert _reason(g.check_conversion_arms(same, **_guardrail())) == (
        g.NO_BREACH,
        None,
    )


# ---------------------------------------------------------------------------
# What a check holds
# ---------------------------------------------------------------------------


def test_a_check_holds_exactly_these_fields():
    assert [f.name for f in dataclasses.fields(g.GuardrailCheck)] == [
        "state",
        "reason",
        "margin",
        "control_users",
        "control_mean",
        "treatments",
        "control_largest_user_share",
    ]
    assert g.TreatmentReading._fields == (
        "variant_name",
        "users",
        "mean",
        "difference",
        "lower",
        "upper",
        "relative_difference_percent",
        "breached",
        "largest_user_share",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        g.GuardrailCheck(g.NO_BREACH, None, 0.0, 1, 1.0, ()).state = g.BREACHED


def test_a_field_is_set_once_the_step_that_needs_it_is_reached():
    empty = g.decide(
        [_comparison(treatment=(0, 0.0, 0.0))],
        **_guardrail(),
    )
    assert empty == g.GuardrailCheck(
        g.NOT_MEASURED,
        g.NO_COMPARISON_GROUP,
        None,
        100,
        None,
        (g.TreatmentReading("Treatment", 0, None, None, None, None, None, None),),
    )
    few = g.decide([_comparison(control=TEN)], **_guardrail(min_users=1000))
    assert few == g.GuardrailCheck(
        g.NOT_MEASURED,
        g.TOO_FEW_USERS,
        None,
        100,
        10.0,
        (g.TreatmentReading("Treatment", 100, 10.0, 0.0, None, None, None, None),),
    )
    no_interval = g.decide([_comparison(control=TEN, interval=False)], **_guardrail())
    assert no_interval.treatments == (
        g.TreatmentReading("Treatment", 100, 10.0, 0.0, None, None, 0.0, None),
    )
    assert no_interval.margin is None
    measured = g.decide([_comparison(control=TEN)], **_guardrail())
    assert measured == g.GuardrailCheck(
        g.NO_BREACH,
        None,
        1.0,
        100,
        10.0,
        (g.TreatmentReading("Treatment", 100, 10.0, 0.0, -1.0, 1.0, 0.0, False),),
    )


def test_the_names_fit_their_columns():
    assert g.STATES == ("not_measured", "no_breach", "breached")
    assert g.REASONS == (
        "not_checked_yet",
        "too_few_users",
        "evaluated_locally",
        "no_recent_events",
        "no_comparison_group",
        "control_is_zero",
        "no_variance",
        "check_failed",
    )
    for state in g.STATES:
        assert len(state) <= STATE_WIDTH, state
    for reason in g.REASONS:
        assert len(reason) <= REASON_WIDTH, reason
        assert len(f"{g.NOT_MEASURED}:{reason}") <= ALERTED_WIDTH, reason


def test_the_constants():
    assert (g.ALPHA, g.TAU_SQUARED, g.RECENT_EVENTS) == (
        0.05,
        0.001,
        timedelta(hours=24),
    )
    assert (g.MAX_HARM_PERCENT_MIN, g.MAX_HARM_PERCENT_MAX) == (0.0, 100.0)
    assert (g.MIN_USERS_MIN, g.MIN_USERS_MAX, g.MIN_USERS_DEFAULT) == (
        100,
        1_000_000,
        1000,
    )


# ---------------------------------------------------------------------------
# The ranges
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [0, 0.0, 2.5, 100, 100.0])
def test_max_harm_percent_in_range(value):
    assert g.check_max_harm_percent(value) == float(value)
    g.decide([_comparison()], **_guardrail(max_harm_percent=value))


@pytest.mark.parametrize(
    "value",
    [
        math.nextafter(0.0, -1.0),
        -1,
        math.nextafter(100.0, 101.0),
        101,
        math.nan,
        math.inf,
        -math.inf,
        True,
        False,
        "2",
        None,
    ],
)
def test_max_harm_percent_out_of_range(value):
    with pytest.raises(ValueError, match=r"max_harm_percent must be .* from 0 to 100"):
        g.check_max_harm_percent(value)
    with pytest.raises(ValueError, match="max_harm_percent"):
        g.decide([_comparison()], **_guardrail(max_harm_percent=value))


@pytest.mark.parametrize("value", [100, 1000, 1_000_000])
def test_min_users_in_range(value):
    assert g.check_min_users(value) == value
    g.decide([_comparison()], **_guardrail(min_users=value))


@pytest.mark.parametrize(
    "value", [99, 0, -100, 1_000_001, True, False, 1000.0, 100.5, "1000", None]
)
def test_min_users_out_of_range(value):
    with pytest.raises(
        ValueError, match="min_users must be an integer from 100 to 1,000,000"
    ):
        g.check_min_users(value)
    with pytest.raises(ValueError, match="min_users"):
        g.decide([_comparison()], **_guardrail(min_users=value))


# ---------------------------------------------------------------------------
# The other refusals
# ---------------------------------------------------------------------------


def test_naive_times_are_refused():
    naive = datetime(2026, 12, 1, 12)
    with pytest.raises(ValueError, match="now must be a timezone-aware datetime"):
        g.decide([_comparison()], **_guardrail(now=naive))
    with pytest.raises(
        ValueError, match="newest_event_at must be a timezone-aware datetime"
    ):
        g.decide([_comparison()], **_guardrail(newest_event_at=naive))


def test_comparisons_against_two_controls_are_refused():
    other = _comparison(variant=SECOND, control=(100, 900.0, 20000.0))
    with pytest.raises(ValueError, match="against one control"):
        g.decide([_comparison(), other], **_guardrail())


@pytest.mark.parametrize(
    "not_arms",
    [None, (), [(CONTROL, 10, 1, [1.0])], VARIED.arms],
)
def test_the_mean_entries_take_only_prepared_arms(not_arms):
    with pytest.raises(TypeError, match="takes the PreparedMeanArms"):
        SequentialTestingService().compare_mean_arms(
            not_arms, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
        )
    with pytest.raises(TypeError, match="check_mean_arms takes the PreparedMeanArms"):
        g.check_mean_arms(not_arms, **_guardrail())


def test_the_mean_entry_needs_exactly_one_control():
    no_control = _arms((TREATMENT, 100, [1.0]), (SECOND, 100, [2.0]))
    two_controls = _arms(
        (CONTROL, 100, [1.0]),
        (BinomialVariant("other", "Other control", True), 100, [2.0]),
    )
    for prepared, count in ((no_control, 0), (two_controls, 2)):
        with pytest.raises(ValueError, match=f"exactly one variant .* not {count}"):
            SequentialTestingService().compare_mean_arms(
                prepared, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
            )


@pytest.mark.parametrize(
    ("arms", "message"),
    [
        ([(CONTROL, True, 0), (TREATMENT, 10, 1)], "users must be an integer"),
        ([(CONTROL, 10, False), (TREATMENT, 10, 1)], "converted must be an integer"),
        ([(CONTROL, 10.0, 1), (TREATMENT, 10, 1)], "users must be an integer"),
        ([(CONTROL, 10, 1), (TREATMENT, 10, 2.5)], "converted must be an integer"),
        ([(CONTROL, 10, 1), (TREATMENT, "10", 1)], "users must be an integer"),
        ([(CONTROL, -1, 0), (TREATMENT, 10, 1)], "users must not be negative"),
        ([(CONTROL, 10, -1), (TREATMENT, 10, 1)], "converted must not be negative"),
        ([(CONTROL, 10, 11), (TREATMENT, 10, 1)], r"converted \(11\) must not be"),
        ([(TREATMENT, 10, 1), (SECOND, 10, 1)], "exactly one variant .* not 0"),
        ([(CONTROL, 10, 1), (CONTROL, 10, 1)], "exactly one variant .* not 2"),
    ],
)
def test_the_conversion_entry_takes_only_counts(arms, message):
    with pytest.raises(ValueError, match=message):
        SequentialTestingService().compare_conversion_arms(
            arms, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
        )
    with pytest.raises(ValueError, match=message):
        g.check_conversion_arms(arms, **_guardrail())


def test_the_conversion_entry_takes_numpy_integers():
    arms = [(CONTROL, np.int64(1000), np.int64(100)), (TREATMENT, 1000, 100)]
    (comparison,) = SequentialTestingService().compare_conversion_arms(
        arms, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
    )
    assert comparison.control == (1000, 100.0, 100.0)
    assert type(comparison.control[0]) is int


# ---------------------------------------------------------------------------
# Composition: the entries are _mean_msprt on the arms' sums, the checks are
# decide on the entries
# ---------------------------------------------------------------------------


def _generated(seed: int, n: int) -> List[float]:
    rng = np.random.default_rng(seed)
    buyers = rng.random(n) < 0.3
    return [float(v) for v in rng.lognormal(3.0, 1.0, size=n)[buyers]]


def _expected(control, treatments: Iterable) -> List[ArmComparison]:
    expected = []
    for variant, sums in treatments:
        _, interval = sequential_module._mean_msprt(
            control, sums, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
        )
        expected.append(ArmComparison(variant, control, sums, interval))
    return expected


def _same(got: Sequence[ArmComparison], expected: Sequence[ArmComparison]) -> None:
    assert len(got) == len(expected)
    for g_, e in zip(got, expected):
        assert g_.variant is e.variant
        assert g_.control == e.control
        assert g_.treatment == e.treatment
        assert g_.interval == e.interval
        assert g_.interval is not None


def test_the_mean_entry_is_the_pure_function_on_each_arms_sums():
    arms = [
        (TREATMENT, 900, _generated(1, 900)),
        (CONTROL, 1000, _generated(2, 1000)),
        (SECOND, 1100, _generated(3, 1100)),
    ]
    prepared = _arms(*arms)
    got = SequentialTestingService().compare_mean_arms(
        prepared, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
    )
    control = mean_arm_sums(1000, arms[1][2])
    _same(
        got,
        _expected(
            control,
            [
                (TREATMENT, mean_arm_sums(900, arms[0][2])),
                (SECOND, mean_arm_sums(1100, arms[2][2])),
            ],
        ),
    )
    check = _mean_check(prepared)
    # decide's check, with each arm's largest single user's share added.
    decided = g.decide(got, **_guardrail())
    assert check == g.GuardrailCheck(
        *dataclasses.astuple(decided)[:5],
        tuple(
            g.TreatmentReading(*t[:8], largest_user_share=g.largest_user_share(values))
            for t, values in zip(decided.treatments, (arms[0][2], arms[2][2]))
        ),
        control_largest_user_share=g.largest_user_share(arms[1][2]),
    )
    assert check.control_largest_user_share is not None
    assert check.state != g.NOT_MEASURED


@pytest.mark.parametrize(
    "values, share",
    [
        ([], None),
        ([0.0, 0.0], None),
        ([2.0, 1.0, 1.0], 0.5),
        ([-3.0, 1.0], 0.75),
        ([5.0], 1.0),
        ([float("inf"), 1.0], None),
    ],
)
def test_the_largest_user_share_is_the_largest_value_over_the_sum(values, share):
    """max |value| / sum |value|, None when there is none to divide."""
    assert g.largest_user_share(values) == share


def test_each_mean_arm_carries_its_largest_user_share_and_a_conversion_none():
    one_heavy = [1.0] * 999 + [1000.0]
    prepared = _arms(
        (CONTROL, 1000, _spread(1000, 1.0, 3.0)), (TREATMENT, 1000, one_heavy)
    )
    check = _mean_check(prepared)
    assert check.control_largest_user_share == pytest.approx(3.0 / 2000.0)
    (treatment,) = check.treatments
    assert treatment.largest_user_share == pytest.approx(1000.0 / 1999.0)
    conversion = g.check_conversion_arms(
        [(CONTROL, 1000, 50), (TREATMENT, 1000, 60)], **_guardrail()
    )
    assert conversion.control_largest_user_share is None
    assert [t.largest_user_share for t in conversion.treatments] == [None]


def test_the_conversion_entry_is_the_pure_function_on_zeros_and_ones():
    arms = [(TREATMENT, 9000, 470), (CONTROL, 1000, 52), (SECOND, 4000, 190)]
    got = SequentialTestingService().compare_conversion_arms(
        arms, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
    )
    _same(
        got,
        _expected(
            (1000, 52.0, 52.0),
            [(TREATMENT, (9000, 470.0, 470.0)), (SECOND, (4000, 190.0, 190.0))],
        ),
    )
    as_values = _arms(
        (TREATMENT, 9000, [1.0] * 470),
        (CONTROL, 1000, [1.0] * 52),
        (SECOND, 4000, [1.0] * 190),
    )
    as_means = SequentialTestingService().compare_mean_arms(
        as_values, tau_squared=g.TAU_SQUARED, alpha=g.ALPHA
    )
    assert got == as_means
    for lower_is_better in (False, True):
        guardrail = _guardrail(lower_is_better=lower_is_better, max_harm_percent=0.0)
        check = g.check_conversion_arms(arms, **guardrail)
        assert check == g.decide(got, **guardrail)
        assert check.state != g.NOT_MEASURED


def test_the_entries_use_the_checks_alpha_and_mixing_variance(monkeypatch):
    seen = []
    real = sequential_module._mean_msprt

    def recording(control, treatment, *, tau_squared, alpha):
        seen.append((tau_squared, alpha))
        return real(control, treatment, tau_squared=tau_squared, alpha=alpha)

    monkeypatch.setattr(sequential_module, "_mean_msprt", recording)
    g.check_mean_arms(VARIED, **_guardrail())
    g.check_conversion_arms([(CONTROL, 100, 5), (TREATMENT, 100, 6)], **_guardrail())
    assert seen == [(0.001, 0.05), (0.001, 0.05)]
