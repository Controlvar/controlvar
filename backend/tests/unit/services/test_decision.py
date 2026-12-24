"""
The verdict for an experiment with decision criteria (#2598):
``backend/app/services/decision.py``'s ``decide`` and how
``AnalysisService.get_experiment_results`` applies it.

Fixture A is a 50/50 A/B experiment on a conversion metric: control 1,000 of
10,000, treatment 1,300 of 10,000 (+3.00 points, interval +2.12 to +3.88
points at 95%), started 2026-11-01T00:00Z, a 7-day minimum, read on
2026-11-09T00:00Z unless a test says otherwise. Its metric result is the
real ``binomial_metric_result``.

The service-level tests replace only the database, as
``test_ended_experiment_recommendation.py`` does (its experiment, counts and
fake session are reused): the session answers the experiment and each
variant's assignment count, and the guardrails are given directly.
"""

from __future__ import annotations

import itertools
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from sqlalchemy.exc import OperationalError

from backend.app.models.experiment import ExperimentStatus
from backend.app.schemas.results import DecisionBlock, ExperimentSummary
from backend.app.services import analysis_service as analysis_module
from backend.app.services import decision as decision_module
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.decision import (
    FAILED_REASON,
    SEQUENTIAL_FIRST_ONLY,
    UNREADABLE_REASON,
    Criteria,
    CriteriaUnreadable,
    DecisionInputs,
    GuardrailState,
    SequentialInterval,
    Target,
    decide,
    elapsed_days,
    parse_criteria,
)
from backend.app.services.experiment_guardrails import reading_of
from backend.app.services.guardrail_check import check_conversion_arms
from backend.app.services.srm_service import compute_srm
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)
from backend.tests.unit.services import (
    test_binomial_metric_result_characterisation as characterisation,
)
from backend.tests.unit.services import test_ended_experiment_recommendation as ended

pytestmark = pytest.mark.unit

#: The verdicts in short.
LABEL = {
    "SHIP_VARIANT": "ship",
    "KEEP_CONTROL": "keep",
    "CONTINUE_TESTING": "not_yet",
    "INCONCLUSIVE": "inconclusive",
}

START = datetime(2026, 11, 1, tzinfo=timezone.utc)
READ_AT = datetime(2026, 11, 9, tzinfo=timezone.utc)
CONTROL = "a0000000-0000-4000-8000-000000000001"
TREATMENT = "a0000000-0000-4000-8000-000000000002"
SECOND = "a0000000-0000-4000-8000-000000000003"
METRIC = "a0000000-0000-4000-8000-000000000009"
GUARDED = "a0000000-0000-4000-8000-00000000000a"


def _metric(**fields: Any) -> SimpleNamespace:
    values = {
        "id": METRIC,
        "name": "Purchase",
        "event_name": "purchase",
        "metric_type": "conversion",
        "is_primary": True,
        "minimum_sample_size": 100,
        "lower_is_better": False,
    }
    values.update(fields)
    return SimpleNamespace(**values)


def fixture_a(
    control: Tuple[int, int] = (10000, 1000),
    treatment: Tuple[int, int] = (10000, 1300),
) -> Dict[str, Any]:
    """Fixture A's metric result: (users, converted) per arm."""
    return binomial_metric_result(
        [
            (BinomialVariant(CONTROL, "control", True), *control),
            (BinomialVariant(TREATMENT, "video_hero", False), *treatment),
        ],
        0.05,
        "benjamini_hochberg",
        metric=_metric(),
    )


def _inputs(**overrides: Any) -> DecisionInputs:
    values: Dict[str, Any] = {
        "criteria": Criteria(target=None, min_runtime_days=7),
        "status": "active",
        "start_date": START,
        "end_date": None,
        "now": READ_AT,
        "total_users": 20000,
        "metrics": [fixture_a()],
        "sample_size_adequate": True,
        "minimum_sample_size": 100,
        "srm": {"p_value": 0.5, "warning": False},
    }
    values.update(overrides)
    return DecisionInputs(**values)


def _absolute(value: float, days: int = 7) -> Criteria:
    return Criteria(target=Target("absolute", value), min_runtime_days=days)


def _deciding(decision: Any) -> Dict[str, Any]:
    return decision.reasons[decision.deciding_reason]


# --- the target -------------------------------------------------------------------------


def test_a_treatment_above_the_target_ships():
    """Target +0.5 points; the treatment is +3.00 points and significant."""
    decision = decide(_inputs(criteria=_absolute(0.005)))
    assert LABEL[decision.verdict] == "ship"
    assert decision.variant_id == TREATMENT
    reason = _deciding(decision)
    assert (reason["code"], reason["status"]) == ("effect", "met")
    assert reason["required"] == 0.005
    assert (
        decision.sentence
        == reason["sentence"]
        == (
            "video_hero reaches the target: +3.00 points (interval +2.12 to +3.88 "
            "points), significant, against the target of +0.50 points."
        )
    )


def test_a_treatment_below_the_target_keeps_the_control_with_its_reason():
    """Target +6 points: the interval's best end, +3.88 points, is below it."""
    decision = decide(_inputs(criteria=_absolute(0.06)))
    assert LABEL[decision.verdict] == "keep"
    assert decision.variant_id is None
    reason = _deciding(decision)
    assert (reason["code"], reason["status"]) == ("effect", "not_met")
    assert reason["missing"] == (
        "the target of +6.00 points at the interval's best end, which is +3.88 points"
    )
    assert decision.sentence == (
        "video_hero is below the target: +3.00 points (interval +2.12 to +3.88 "
        "points); even the best end of the interval, +3.88 points, falls short "
        "of the target of +6.00 points."
    )


def test_an_interval_across_the_target_is_not_decided_yet():
    """Target +3.5 points: inside the interval, above the point estimate."""
    decision = decide(_inputs(criteria=_absolute(0.035)))
    assert LABEL[decision.verdict] == "not_yet"
    reason = _deciding(decision)
    assert (reason["code"], reason["status"]) == ("effect", "not_met")
    assert reason["missing"] == "the interval still includes the target"


def test_a_relative_target_is_a_fraction_of_the_control():
    """+30% against a +25% target ships; against +45% (above the interval's
    +40.5%) keeps."""
    ship = decide(_inputs(criteria=Criteria(Target("relative", 0.25), 7)))
    assert LABEL[ship.verdict] == "ship"
    assert _deciding(ship)["unit"] == "relative"
    keep = decide(_inputs(criteria=Criteria(Target("relative", 0.45), 7)))
    assert LABEL[keep.verdict] == "keep"


def test_a_lower_is_better_target_is_a_fall():
    """A refund rate that falls 3 points against a 1-point target ships, and
    ``required`` is the fall, below 0."""
    refund = binomial_metric_result(
        [
            (BinomialVariant(CONTROL, "control", True), 10000, 1300),
            (BinomialVariant(TREATMENT, "video_hero", False), 10000, 1000),
        ],
        0.05,
        "benjamini_hochberg",
        metric=_metric(name="Refund", lower_is_better=True),
    )
    decision = decide(_inputs(metrics=[refund], criteria=_absolute(0.01)))
    assert LABEL[decision.verdict] == "ship"
    assert _deciding(decision)["required"] == -0.01
    keep = decide(_inputs(metrics=[refund], criteria=_absolute(0.05)))
    assert LABEL[keep.verdict] == "keep"


# --- the runtime ------------------------------------------------------------------------


@pytest.fixture(params=["UTC", "America/Los_Angeles"])
def zone(request, monkeypatch):
    """The process's local time zone, for the days-left cases: a naive start
    is UTC whatever it is."""
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("naive", [False, True], ids=["aware", "naive"])
@pytest.mark.parametrize(
    "now, missing",
    [
        (datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc), "4 more days"),
        (datetime(2026, 11, 7, 23, 59, 59, tzinfo=timezone.utc), "1 more day"),
        (datetime(2026, 11, 8, 0, 0, tzinfo=timezone.utc), None),
    ],
    ids=["11-04T12:00Z", "11-07T23:59:59Z", "11-08T00:00Z"],
)
def test_the_days_left_are_exact(zone, naive, now, missing):
    start = START.replace(tzinfo=None) if naive else START
    decision = decide(_inputs(criteria=_absolute(0.005), start_date=start, now=now))
    runtime = next(r for r in decision.reasons if r["code"] == "runtime")
    if missing is None:
        assert runtime["status"] == "met", runtime
        assert LABEL[decision.verdict] == "ship"
        return
    assert LABEL[decision.verdict] == "not_yet"
    assert runtime["status"] == "not_met"
    assert runtime["missing"] == missing
    assert runtime["ready_at"] == datetime(2026, 11, 8, tzinfo=timezone.utc)
    assert decision.sentence.endswith(f"{missing}, from 2026-11-08 00:00 UTC.")


def test_an_ended_experiment_never_says_more_days():
    """Completed on day 3 of 7: INCONCLUSIVE, "ran 3 of 7 days"."""
    decision = decide(
        _inputs(
            criteria=_absolute(0.005),
            status="completed",
            end_date=datetime(2026, 11, 4, tzinfo=timezone.utc),
        )
    )
    assert LABEL[decision.verdict] == "inconclusive"
    reason = _deciding(decision)
    assert (reason["code"], reason["missing"]) == ("runtime", "ran 3 of 7 days")
    assert (
        decision.sentence == "Runtime: this experiment ran 3 of 7 days before it ended."
    )
    assert not any("more day" in (r["missing"] or "") for r in decision.reasons)


@pytest.mark.parametrize(
    "fields, observed, status",
    [
        # Archived on day 3 with its end recorded, read on day 30.
        (
            {
                "status": "archived",
                "end_date": datetime(2026, 11, 4, tzinfo=timezone.utc),
                "now": datetime(2026, 12, 1, tzinfo=timezone.utc),
            },
            3,
            "not_met",
        ),
        # A start in the future (#974) counts 0 days.
        ({"start_date": datetime(2026, 11, 20, tzinfo=timezone.utc)}, 0, "not_met"),
        # Paused on day 2 and read on day 8: paused days count.
        ({"status": "paused"}, 8, "met"),
        # No user assigned: not met, whatever the days.
        ({"total_users": 0}, 8, "not_met"),
        # Archived with no end date: how long it ran is not known.
        ({"status": "archived", "end_date": None}, 8, "not_met"),
    ],
    ids=["archived-day-3", "future-start", "paused", "no-users", "archived-no-end"],
)
def test_the_runtime_rows(fields, observed, status):
    decision = decide(_inputs(criteria=_absolute(0.005), **fields))
    runtime = next(r for r in decision.reasons if r["code"] == "runtime")
    assert (runtime["observed"], runtime["status"]) == (float(observed), status)
    if status == "not_met":
        assert decision.verdict != "SHIP_VARIANT"


def test_the_ended_runtime_clause_is_only_for_a_minimum_above_0():
    """Archived with no end date: with a 0-day minimum the runtime is met and
    the winner ships, as it does without criteria."""
    decision = decide(
        _inputs(criteria=Criteria(None, 0), status="archived", end_date=None)
    )
    assert LABEL[decision.verdict] == "ship"


def test_elapsed_days_are_whole_calendar_days():
    end = START + timedelta(days=6, hours=23, minutes=59)
    assert elapsed_days(START, end, READ_AT) == 6
    assert elapsed_days(START, None, START - timedelta(days=1)) == 0
    assert elapsed_days(None, None, READ_AT) == 0


# --- guardrails -------------------------------------------------------------------------


def _guardrail_from_counts(state: Optional[str] = None) -> GuardrailState:
    """A guardrail on checkout errors, lower is better: 500 of 10,000 in the
    control against 800 of 10,000, checked by the real check at 10%."""
    if state == "never":
        return GuardrailState(
            metric_id=GUARDED,
            metric_name="Checkout errors",
            state="not_measured",
            reason="not_checked_yet",
            max_harm_percent=10.0,
            min_users=1000,
            checked_at=None,
        )
    check = check_conversion_arms(
        [
            (BinomialVariant(CONTROL, "control", True), 10000, 500),
            (BinomialVariant(TREATMENT, "video_hero", False), 10000, 800),
        ],
        lower_is_better=True,
        max_harm_percent=10.0,
        min_users=1000,
        newest_event_at=READ_AT,
        now=READ_AT,
    )
    return GuardrailState(
        metric_id=GUARDED,
        metric_name="Checkout errors",
        state=check.state,
        reason=check.reason,
        max_harm_percent=10.0,
        min_users=1000,
        checked_at=READ_AT - timedelta(minutes=10),
        reading=reading_of(check, READ_AT),
    )


def test_a_breached_guardrail_keeps_the_control_to_roll_back():
    guardrail = _guardrail_from_counts()
    assert guardrail.state == "breached"
    decision = decide(_inputs(criteria=_absolute(0.005), guardrails=[guardrail]))
    assert LABEL[decision.verdict] == "keep"
    reason = _deciding(decision)
    assert (reason["code"], reason["status"]) == ("guardrail", "not_met")
    assert reason["checked_at"] == READ_AT - timedelta(minutes=10)
    assert decision.sentence.startswith(
        "Keep control (roll back): the guardrail on Checkout errors is breached: "
        "video_hero is worse than the control (+60.0%) by more than the 10% it "
        "allows."
    )


def test_a_guardrail_never_checked_is_not_met():
    decision = decide(
        _inputs(criteria=_absolute(0.005), guardrails=[_guardrail_from_counts("never")])
    )
    assert LABEL[decision.verdict] == "not_yet"
    reason = _deciding(decision)
    assert (reason["code"], reason["status"]) == ("guardrail", "not_met")
    assert reason["sentence"] == (
        "Guardrail on Checkout errors: not measured yet (it has not been checked yet)."
    )


def test_guardrails_that_cannot_be_read_count_as_not_measured():
    decision = decide(_inputs(criteria=_absolute(0.005), guardrails=None))
    assert LABEL[decision.verdict] == "not_yet"
    assert _deciding(decision)["missing"] == "a reading of the guardrails"


# --- a sample-ratio check that was not made ---------------------------------------------

#: The sentence of a sample-ratio check that was not made while users are
#: assigned.
NOT_CHECKED = (
    "Sample ratio: not checked, so no variant is shipped: the check could not "
    "be computed, or fewer than two variants have a traffic allocation above 0."
)


@pytest.mark.parametrize(
    "fields, verdict",
    [
        ({}, "not_yet"),
        (
            {
                "status": "completed",
                "end_date": datetime(2026, 11, 8, 12, tzinfo=timezone.utc),
            },
            "inconclusive",
        ),
    ],
    ids=["active", "completed"],
)
def test_a_sample_ratio_not_checked_with_users_assigned_holds_the_verdict(
    fields, verdict
):
    """No check (it raised, or fewer than two variants have an allocation
    above 0) with 20,000 users assigned and every other reason met: not a
    ship. Pending, decided by the sample ratio: continue while it runs, and
    once it has ended what an ended experiment with users answers."""
    decision = decide(_inputs(criteria=_absolute(0.005), srm=None, **fields))
    assert LABEL[decision.verdict] == verdict
    assert decision.deciding_reason == 0
    reason = _deciding(decision)
    assert (reason["code"], reason["status"], reason["missing"]) == (
        "sample_ratio",
        "not_assessed",
        "a sample-ratio check",
    )
    assert decision.sentence == reason["sentence"] == NOT_CHECKED
    assert [r["status"] for r in decision.reasons[1:]] == ["met", "met", "met"]
    assert decision.variant_id is None


def test_a_sample_ratio_not_checked_with_no_user_is_the_runtime_s():
    """With no user assigned there is nothing to check yet: the runtime
    decides, as before."""
    decision = decide(_inputs(criteria=_absolute(0.005), srm=None, total_users=0))
    assert LABEL[decision.verdict] == "not_yet"
    assert _deciding(decision)["code"] == "runtime"
    assert _deciding(decision)["missing"] == "an assigned user"
    assert decision.reasons[0]["sentence"] == (
        "Sample ratio: not checked yet (no user is assigned)."
    )


def test_a_breached_guardrail_keeps_the_control_without_a_sample_ratio_check():
    """Keeping the control needs no sample-ratio check: the breach decides."""
    decision = decide(
        _inputs(
            criteria=_absolute(0.005), srm=None, guardrails=[_guardrail_from_counts()]
        )
    )
    assert LABEL[decision.verdict] == "keep"
    assert _deciding(decision)["code"] == "guardrail"


def test_every_treatment_below_the_target_keeps_without_a_sample_ratio_check():
    decision = decide(_inputs(criteria=_absolute(0.06), srm=None))
    assert LABEL[decision.verdict] == "keep"
    assert _deciding(decision)["code"] == "effect"


# --- every combination ------------------------------------------------------------------

#: The effect's three standings against a +1-point target: (point, interval,
#: significant).
EFFECTS = {
    "reaches": (0.03, (0.02, 0.04), True),
    "below": (0.002, (-0.001, 0.005), False),
    "open": (0.008, (0.001, 0.015), True),
}
GUARDS = ("no_breach", "breached", "not_measured")
#: The sample-ratio check: passed, failed, or not made (users are assigned in
#: every combination).
SAMPLE_RATIOS = ("passes", "fails", "not_checked")


def _oracle(srm, guard, runtime_met, size_met, effect, has_ended) -> str:
    """The rules of ``decide``, written out again from its docstring."""
    pending = "inconclusive" if has_ended else "not_yet"
    if srm == "fails":
        return "inconclusive"
    if guard == "breached":
        return "keep"
    if not runtime_met:
        return pending
    if effect == "below":
        return "keep"
    if srm == "not_checked":
        return pending
    if not size_met:
        return pending
    if guard == "not_measured":
        return pending
    if effect == "reaches":
        return "ship"
    return pending


def _combination(srm, guard, runtime_met, size_met, effect, has_ended):
    point, interval, significant = EFFECTS[effect]
    users = 5000 if size_met else 50
    lead = {
        "metric_id": METRIC,
        "metric_name": "Purchase",
        "lower_is_better": False,
        "winning_variant_id": TREATMENT if significant and point > 0 else None,
        "variants": [
            {
                "variant_id": CONTROL,
                "variant_name": "control",
                "is_control": True,
                "sample_size": users,
                "mean": 0.1,
            },
            {
                "variant_id": TREATMENT,
                "variant_name": "video_hero",
                "is_control": False,
                "sample_size": users,
                "mean": 0.1 + point,
                "absolute_difference": point,
                "absolute_difference_ci": interval,
                "relative_improvement_pct": point / 0.1 * 100,
                "is_significant": significant,
            },
        ],
    }
    start = READ_AT - timedelta(days=10 if runtime_met else 3)
    return _inputs(
        criteria=_absolute(0.01),
        status="completed" if has_ended else "active",
        start_date=start,
        end_date=READ_AT - timedelta(hours=1) if has_ended else None,
        total_users=2 * users,
        metrics=[lead],
        sample_size_adequate=size_met,
        srm={
            "passes": {"p_value": 0.5, "warning": False},
            "fails": {"p_value": 1e-6, "warning": True},
            "not_checked": None,
        }[srm],
        guardrails=[
            GuardrailState(
                metric_id=GUARDED,
                metric_name="Checkout errors",
                state=guard,
                reason="not_checked_yet" if guard == "not_measured" else None,
                max_harm_percent=10.0,
                min_users=1000,
                checked_at=READ_AT,
            )
        ],
    )


COMBINATIONS = list(
    itertools.product(
        SAMPLE_RATIOS,
        GUARDS,
        (True, False),
        (True, False),
        tuple(EFFECTS),
        (False, True),
    )
)


def test_the_combinations_are_counted_exactly():
    assert len(COMBINATIONS) == 3 * 3 * 2 * 2 * 3 * 2 == 216


@pytest.mark.parametrize("combination", COMBINATIONS)
def test_the_verdict_and_its_reasons_agree(combination):
    """Ship only when every reason is met; otherwise at least one reason is
    not met and says what is missing; and the verdict is the rules'."""
    decision = decide(_combination(*combination))
    verdict = LABEL[decision.verdict]
    unmet = [r for r in decision.reasons if r["status"] != "met"]
    if verdict == "ship":
        assert unmet == [], (verdict, unmet)
    else:
        assert [r for r in unmet if r["missing"]], f"{verdict} with no unmet reason"
        assert _deciding(decision)["status"] != "met", _deciding(decision)
    assert verdict == _oracle(*combination), combination
    assert decision.sentence == _deciding(decision)["sentence"]


# --- sequential testing -----------------------------------------------------------------

#: An 11.69% control rate, for the relative target.
CONTROL_RATE = 0.1169


def _sequential_lead(order=(CONTROL, TREATMENT)) -> Dict[str, Any]:
    """A lead metric whose fixed-horizon interval says ship for any target up
    to +6 points: the sequential cases must not read it."""
    names = {CONTROL: "control", TREATMENT: "video_hero", SECOND: "dark_hero"}
    variants = []
    for variant_id in order:
        row: Dict[str, Any] = {
            "variant_id": variant_id,
            "variant_name": names[variant_id],
            "is_control": variant_id == CONTROL,
            "sample_size": 2000,
            "mean": CONTROL_RATE,
        }
        if variant_id != CONTROL:
            row.update(
                absolute_difference=0.06,
                absolute_difference_ci=(0.05, 0.07),
                relative_improvement_pct=51.3,
                relative_improvement_pct_ci=(42.0, 60.0),
                is_significant=True,
            )
        variants.append(row)
    return {
        "metric_id": METRIC,
        "metric_name": "Purchase",
        "lower_is_better": False,
        "winning_variant_id": TREATMENT,
        "variants": variants,
    }


def _sequential(
    interval: Tuple[float, float],
    point: float,
    criteria: Criteria,
    order=(CONTROL, TREATMENT),
    **fields: Any,
) -> Any:
    return decide(
        _inputs(
            criteria=criteria,
            metrics=[_sequential_lead(order)],
            total_users=2000 * len(order),
            sequential=True,
            interval=SequentialInterval(TREATMENT, interval[0], interval[1], point),
            **fields,
        )
    )


NO_TARGET = Criteria(None, 7)


@pytest.mark.parametrize(
    "interval, point, criteria, expected",
    [
        ((0.0038, 0.0695), 0.0367, Criteria(Target("relative", 0.25), 7), "ship"),
        ((-0.0041, 0.0061), 0.001, _absolute(0.03), "keep"),
        ((-0.0438, -0.0162), -0.03, _absolute(0.03), "keep"),
        ((-0.0096, 0.0116), 0.001, _absolute(0.03), "keep"),
        ((0.0098, 0.0402), 0.025, _absolute(0.03), "not_yet"),
        ((-0.01, 0.02), 0.005, NO_TARGET, "not_yet"),
        ((0.01, 0.03), 0.02, NO_TARGET, "ship"),
        ((-0.03, -0.01), -0.02, NO_TARGET, "keep"),
    ],
    ids=[
        "relative-target-ship",
        "below-target-across-0",
        "worse-side-with-target",
        "wholly-below-target",
        "across-the-target",
        "across-0-no-target",
        "above-0-no-target",
        "below-0-no-target",
    ],
)
def test_the_sequential_effect(interval, point, criteria, expected):
    decision = _sequential(interval, point, criteria)
    assert LABEL[decision.verdict] == expected
    effect = next(r for r in decision.reasons if r["code"] == "effect")
    assert effect["interval"] == interval
    assert effect["interval_source"] == "always_valid"


def test_a_relative_target_is_the_control_mean_times_it():
    """0.25 of an 11.69% control rate is 2.92 points, which the point
    estimate, 3.67, reaches."""
    decision = _sequential(
        (0.0038, 0.0695), 0.0367, Criteria(Target("relative", 0.25), 7)
    )
    assert _deciding(decision)["required"] == pytest.approx(0.25 * CONTROL_RATE)


def test_a_second_treatment_is_not_assessed():
    """A/B/n: only the first treatment is compared; ``dark_hero`` comes after
    the control here, and ``video_hero`` is the one the sequence is for."""
    order = (TREATMENT, CONTROL, SECOND)
    decision = _sequential((0.01, 0.03), 0.02, NO_TARGET, order=order)
    effects = {r["variant_id"]: r for r in decision.reasons if r["code"] == "effect"}
    assert effects[SECOND]["status"] == "not_assessed"
    assert effects[SECOND]["sentence"] == f"dark_hero: {SEQUENTIAL_FIRST_ONLY}"
    assert effects[TREATMENT]["status"] == "met"
    assert LABEL[decision.verdict] == "ship"
    assert decision.variant_id == TREATMENT


def test_an_ended_a_b_n_sequential_experiment_is_inconclusive():
    order = (TREATMENT, CONTROL, SECOND)
    decision = _sequential(
        (-0.01, 0.02),
        0.005,
        NO_TARGET,
        order=order,
        status="completed",
        end_date=READ_AT - timedelta(hours=1),
    )
    assert LABEL[decision.verdict] == "inconclusive"


def test_with_no_sequence_the_effect_is_not_assessed():
    decision = decide(
        _inputs(
            criteria=_absolute(0.005),
            metrics=[_sequential_lead()],
            sequential=True,
            interval=None,
        )
    )
    assert LABEL[decision.verdict] == "not_yet"
    assert _deciding(decision)["status"] == "not_assessed"


# --- parsing the stored criteria -------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, None),
        ({"target_effect": None, "min_runtime_days": 7}, Criteria(None, 7)),
        (
            {"target_effect": {"kind": "absolute", "value": 1}, "min_runtime_days": 0},
            Criteria(Target("absolute", 1.0), 0),
        ),
        (
            {
                "target_effect": {"kind": "relative", "value": 10},
                "min_runtime_days": 365,
            },
            Criteria(Target("relative", 10.0), 365),
        ),
    ],
)
def test_criteria_that_read(raw, expected):
    assert parse_criteria(raw, proportion_lead=True) == expected


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "7",
        {"min_runtime_days": 7},
        {"target_effect": None},
        {"target_effect": None, "min_runtime_days": 7, "extra": 1},
        {"target_effect": None, "min_runtime_days": True},
        {"target_effect": None, "min_runtime_days": 7.0},
        {"target_effect": None, "min_runtime_days": -1},
        {"target_effect": None, "min_runtime_days": 366},
        {"target_effect": {"kind": "absolute"}, "min_runtime_days": 7},
        {"target_effect": {"kind": "other", "value": 0.1}, "min_runtime_days": 7},
        {"target_effect": {"kind": "absolute", "value": True}, "min_runtime_days": 7},
        {"target_effect": {"kind": "absolute", "value": 0}, "min_runtime_days": 7},
        {"target_effect": {"kind": "absolute", "value": -0.1}, "min_runtime_days": 7},
        {
            "target_effect": {"kind": "absolute", "value": float("nan")},
            "min_runtime_days": 7,
        },
        {
            "target_effect": {"kind": "absolute", "value": float("inf")},
            "min_runtime_days": 7,
        },
        {"target_effect": {"kind": "relative", "value": 10.5}, "min_runtime_days": 7},
        {"target_effect": {"kind": "absolute", "value": 1.5}, "min_runtime_days": 7},
        {
            "target_effect": {"kind": "absolute", "value": 0.1, "x": 1},
            "min_runtime_days": 7,
        },
    ],
)
def test_criteria_that_do_not_read(raw):
    with pytest.raises(CriteriaUnreadable):
        parse_criteria(raw, proportion_lead=True)


def test_an_absolute_target_above_1_reads_for_a_mean():
    raw = {"target_effect": {"kind": "absolute", "value": 25.0}, "min_runtime_days": 7}
    assert parse_criteria(raw, proportion_lead=False) == _absolute(25.0)


# --- the service --------------------------------------------------------------------------------------

#: 10,000 and 8,500 on a 50/50 allocation, the treatment converting more.
UNEVEN_SHIP = ended._counts((10000, 1000), (8500, 1300))
NO_TARGET_0 = {"target_effect": None, "min_runtime_days": 0}


def _run(
    monkeypatch: pytest.MonkeyPatch,
    status: ExperimentStatus,
    counts: Any,
    metric: Optional[str] = "purchase",
    criteria: Any = None,
    guardrails: Any = (),
    end_date: Any = "default",
    srm_checked: bool = True,
) -> Dict[str, Any]:
    """``get_experiment_results`` as the export calls it. With
    ``srm_checked`` False the sample-ratio check answers None, as it does
    when it raises."""
    experiment = ended._experiment(status, metric)
    if end_date != "default":
        experiment.end_date = end_date
    if criteria is not None:
        experiment.decision_criteria = criteria
    monkeypatch.setattr(
        analysis_module,
        "count_converting_users",
        lambda _db, _id, variant_id, _events: counts.converted[str(variant_id)],
    )
    monkeypatch.setattr(
        AnalysisService,
        "_experiment_totals",
        lambda self, _experiment: (sum(counts.units.values()), 0, 0),
    )
    monkeypatch.setattr(
        AnalysisService,
        "_sample_ratio_check",
        lambda self, the_experiment: (
            ended._srm(the_experiment, counts) if srm_checked else None
        ),
    )

    def rows(self, _experiment):
        if isinstance(guardrails, Exception):
            raise guardrails
        return list(guardrails)

    monkeypatch.setattr(AnalysisService, "_guardrail_rows", rows)
    service = AnalysisService(characterisation._FakeSession(experiment, counts))
    return service.get_experiment_results(experiment.id, include_bayesian=False)


def test_without_criteria_the_summary_has_no_decision(monkeypatch):
    """Not even a null: the dict is the one the results computed before."""
    output = _run(monkeypatch, ExperimentStatus.ACTIVE, ended.SHIP)
    assert "decision" not in output["summary"]
    assert "sequential_testing" not in output


def test_a_failed_sample_ratio_check_is_inconclusive_with_every_criterion_met(
    monkeypatch,
):
    srm = compute_srm(UNEVEN_SHIP.units, {ended._CONTROL: 50, ended._TREATMENT: 50})
    assert srm.warning is True
    output = _run(
        monkeypatch,
        ExperimentStatus.ACTIVE,
        UNEVEN_SHIP,
        criteria={
            "target_effect": {"kind": "absolute", "value": 0.005},
            "min_runtime_days": 7,
        },
    )
    summary = output["summary"]
    reasons = summary["decision"]["reasons"]
    assert [r["status"] for r in reasons if r["code"] != "sample_ratio"] == [
        "met",
        "met",
        "met",
    ]
    assert LABEL[summary["recommendation"]] == "inconclusive"
    assert summary["decision"]["verdict"] == summary["recommendation"]
    assert summary["has_winner"] is True


#: Fixture A's counts: 1,000 of 10,000 against 1,300 of 10,000.
FIXTURE_A = ended._counts((10000, 1000), (10000, 1300))


@pytest.mark.parametrize(
    "value, verdict",
    [(0.005, "SHIP_VARIANT"), (0.06, "KEEP_CONTROL"), (0.035, "CONTINUE_TESTING")],
    ids=["above", "below", "across"],
)
def test_the_service_writes_the_verdict_and_not_the_engine_s(
    monkeypatch, value, verdict
):
    """Fixture A through the results: without criteria the engine ships the
    treatment; with a target the summary's recommendation, its reason and the
    decision's verdict are the target's, and the winner fields stay the
    engine's."""
    engine = _run(monkeypatch, ExperimentStatus.ACTIVE, FIXTURE_A)["summary"]
    assert engine["recommendation"] == "SHIP_VARIANT"
    summary = _run(
        monkeypatch,
        ExperimentStatus.ACTIVE,
        FIXTURE_A,
        criteria={
            "target_effect": {"kind": "absolute", "value": value},
            "min_runtime_days": 7,
        },
    )["summary"]
    decision = summary["decision"]
    assert summary["recommendation"] == decision["verdict"] == verdict
    deciding = decision["reasons"][decision["deciding_reason"]]
    assert summary["recommendation_reason"] == deciding["sentence"]
    assert deciding["code"] == "effect"
    assert (summary["has_winner"], summary["winning_variant_id"]) == (
        engine["has_winner"],
        engine["winning_variant_id"],
    )


def test_with_no_sample_ratio_check_the_service_does_not_ship(monkeypatch):
    """Fixture A with a check that answers None: without criteria the engine
    ships the treatment (the check fails open); with a +0.5-point target,
    every other reason met, the results continue."""
    engine = _run(monkeypatch, ExperimentStatus.ACTIVE, FIXTURE_A, srm_checked=False)
    assert engine["srm"] is None
    assert engine["summary"]["recommendation"] == "SHIP_VARIANT"
    output = _run(
        monkeypatch,
        ExperimentStatus.ACTIVE,
        FIXTURE_A,
        criteria={
            "target_effect": {"kind": "absolute", "value": 0.005},
            "min_runtime_days": 7,
        },
        srm_checked=False,
    )
    summary = output["summary"]
    decision = summary["decision"]
    assert summary["recommendation"] == decision["verdict"] == "CONTINUE_TESTING"
    assert decision["deciding_reason"] == 0
    assert decision["variant_id"] is None
    assert summary["recommendation_reason"] == NOT_CHECKED
    assert [r["status"] for r in decision["reasons"]] == [
        "not_assessed",
        "met",
        "met",
        "met",
    ]
    assert (summary["has_winner"], summary["winning_variant_id"]) == (
        engine["summary"]["has_winner"],
        engine["summary"]["winning_variant_id"],
    )


_STATUSES = list(ExperimentStatus)
_COUNTS = {
    "none": ended.NONE,
    "flat": ended.FLAT,
    "uneven": ended.UNEVEN,
    "below-up": ended.BELOW_MINIMUM_UP,
    "below-down": ended.BELOW_MINIMUM_DOWN,
    "ship": ended.SHIP,
    "keep": ended.KEEP,
}


@pytest.mark.parametrize("metric", ["purchase", "refund", None])
@pytest.mark.parametrize("counts", sorted(_COUNTS))
@pytest.mark.parametrize("status", _STATUSES, ids=[s.value for s in _STATUSES])
def test_no_target_and_no_minimum_is_today_s_verdict(
    monkeypatch, status, counts, metric
):
    """With criteria of no target and 0 days, no guardrail and no sequential
    testing, the verdict is the one the results give without criteria, on
    every ended and sample-ratio case of
    ``test_ended_experiment_recommendation.py`` and every status; the winner
    fields are not changed. The sample-ratio check is made in every case
    with a user assigned, so the one input where the two differ, a check not
    made while users are assigned, is not among them (the test above holds
    that one)."""
    answer = _run(monkeypatch, status, _COUNTS[counts], metric)
    today = answer["summary"]
    assert (answer["srm"] is None) == (today["total_users"] == 0)
    decided = _run(monkeypatch, status, _COUNTS[counts], metric, NO_TARGET_0)["summary"]
    assert decided["recommendation"] == today["recommendation"], (
        f"{status.value}-{counts}-{metric}: {decided['recommendation']} != "
        f"{today['recommendation']}"
    )
    assert (decided["has_winner"], decided["winning_variant_id"]) == (
        today["has_winner"],
        today["winning_variant_id"],
    )
    assert decided["decision"]["verdict"] == decided["recommendation"]


def test_an_archived_winner_with_no_end_date_ships_with_and_without_criteria(
    monkeypatch,
):
    today = _run(monkeypatch, ExperimentStatus.ARCHIVED, ended.SHIP, end_date=None)
    decided = _run(
        monkeypatch,
        ExperimentStatus.ARCHIVED,
        ended.SHIP,
        "purchase",
        NO_TARGET_0,
        end_date=None,
    )
    assert today["summary"]["recommendation"] == "SHIP_VARIANT"
    assert decided["summary"]["recommendation"] == "SHIP_VARIANT"


@pytest.mark.parametrize(
    "raw",
    [
        {"target_effect": None},
        {"target_effect": {"kind": "absolute", "value": 2}, "min_runtime_days": 7},
        "not an object",
    ],
)
def test_criteria_that_cannot_be_read_are_inconclusive(monkeypatch, raw):
    summary = _run(monkeypatch, ExperimentStatus.ACTIVE, ended.SHIP, criteria=raw)[
        "summary"
    ]
    assert (summary["recommendation"], summary["recommendation_reason"]) == (
        "INCONCLUSIVE",
        UNREADABLE_REASON,
    )
    block = summary["decision"]
    assert (block["criteria"], block["reasons"], block["deciding_reason"]) == (
        None,
        [],
        None,
    )


def test_criteria_on_a_bandit_are_inconclusive(monkeypatch):
    experiment_type = ended._experiment

    def bandit(status, metric="purchase"):
        experiment = experiment_type(status, metric)
        experiment.optimization_type = "thompson_sampling"
        return experiment

    monkeypatch.setattr(ended, "_experiment", bandit)
    summary = _run(
        monkeypatch, ExperimentStatus.ACTIVE, ended.SHIP, criteria=NO_TARGET_0
    )["summary"]
    assert summary["recommendation_reason"] == UNREADABLE_REASON


def test_a_decision_that_raises_is_inconclusive(monkeypatch):
    def broken(_inputs):
        raise ZeroDivisionError

    monkeypatch.setattr(analysis_module, "decide", broken)
    summary = _run(
        monkeypatch, ExperimentStatus.ACTIVE, ended.SHIP, criteria=NO_TARGET_0
    )["summary"]
    assert (summary["recommendation"], summary["recommendation_reason"]) == (
        "INCONCLUSIVE",
        FAILED_REASON,
    )
    assert summary["decision"]["criteria"] == NO_TARGET_0


def test_a_guardrail_read_that_fails_is_not_measured(monkeypatch):
    failure = OperationalError("SELECT", {}, Exception("gone"))
    summary = _run(
        monkeypatch,
        ExperimentStatus.ACTIVE,
        ended.SHIP,
        criteria=NO_TARGET_0,
        guardrails=failure,
    )["summary"]
    assert summary["recommendation"] == "CONTINUE_TESTING"
    reason = summary["decision"]["reasons"][summary["decision"]["deciding_reason"]]
    assert (reason["code"], reason["missing"]) == (
        "guardrail",
        "a reading of the guardrails",
    )


def test_the_block_is_what_the_schema_answers(monkeypatch):
    summary = _run(
        monkeypatch,
        ExperimentStatus.ACTIVE,
        ended.SHIP,
        criteria={
            "target_effect": {"kind": "absolute", "value": 0.005},
            "min_runtime_days": 7,
        },
    )["summary"]
    block = DecisionBlock.model_validate(summary["decision"])
    assert block.verdict.value == summary["recommendation"] == "SHIP_VARIANT"
    assert str(block.variant_id) == ended._TREATMENT
    answered = ExperimentSummary.model_validate(summary).model_dump(mode="json")
    assert answered["decision"]["reasons"][-1]["code"] == "effect"
    assert (
        ExperimentSummary.model_validate(
            {k: v for k, v in summary.items() if k != "decision"}
        ).decision
        is None
    )


def test_the_module_names_its_rules_in_order():
    """The rule list in the module docstring is the one ``decide`` runs."""
    doc = decision_module.__doc__
    for number in range(1, 10):
        assert f"\n{number}. " in doc, number
    assert "\n10. " not in doc
