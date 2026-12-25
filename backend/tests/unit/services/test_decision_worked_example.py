"""
The worked example of decision criteria (#2598), through ``decide``.

The user guide's "Decision criteria" section walks one experiment through
three moments, and these tests are where its numbers come from. A 50/50 A/B
experiment on a conversion metric, ``Purchase``, started on Monday
2026-11-02T00:00Z, with a target of +5% (relative) and a 7-day minimum. Both
arms convert at the same rates at every moment, 12% for ``control`` and 13%
for ``one_page`` (+8.3%), so only the users and the clock move:

1. 2026-11-05T12:00Z, 3,000 users in each arm (360 and 390 bought): the
   runtime is 3 of 7 days, so the experiment continues, and the interval
   still includes the target;
2. 2026-11-09T00:00Z, 7,000 in each (840 and 910): the runtime is met, and
   the interval still includes the target (and 0), so it continues;
3. 2026-11-16T00:00Z, 14,000 in each (1,680 and 1,820): significant, with
   its point estimate above the target, so ``one_page`` ships.

And one contrast at the third moment: had ``one_page`` bought 1,640 (11.7%),
even the best end of its interval falls short of the target, and the control
is kept.

The metric result is the real ``binomial_metric_result``, the sample-ratio
check the real ``compute_srm``, so a change to either that moves a number the
guide quotes fails here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, Tuple

import pytest

from backend.app.services.decision import Criteria, DecisionInputs, Target, decide
from backend.app.services.srm_service import compute_srm
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)

pytestmark = pytest.mark.unit

CONTROL = "b0000000-0000-4000-8000-000000000001"
ONE_PAGE = "b0000000-0000-4000-8000-000000000002"
PURCHASE = SimpleNamespace(
    id="b0000000-0000-4000-8000-000000000009",
    name="Purchase",
    event_name="purchase",
    metric_type="conversion",
    is_primary=True,
    minimum_sample_size=100,
    lower_is_better=False,
)
START = datetime(2026, 11, 2, tzinfo=timezone.utc)
#: A target of +5% (relative to the control) and a 7-day minimum.
CRITERIA = Criteria(target=Target("relative", 0.05), min_runtime_days=7)


def _decide(now: datetime, control: Tuple[int, int], one_page: Tuple[int, int]) -> Any:
    """``decide`` for the example at ``now``: (users, bought) per arm."""
    result = binomial_metric_result(
        [
            (BinomialVariant(CONTROL, "control", True), *control),
            (BinomialVariant(ONE_PAGE, "one_page", False), *one_page),
        ],
        0.05,
        "benjamini_hochberg",
        metric=PURCHASE,
    )
    srm = compute_srm(
        {CONTROL: control[0], ONE_PAGE: one_page[0]}, {CONTROL: 50, ONE_PAGE: 50}
    )
    return decide(
        DecisionInputs(
            criteria=CRITERIA,
            status="active",
            start_date=START,
            end_date=None,
            now=now,
            total_users=control[0] + one_page[0],
            metrics=[result],
            sample_size_adequate=min(control[0], one_page[0]) >= 100,
            minimum_sample_size=100,
            srm=srm.to_dict(),
        )
    )


def _sentences(decision: Any) -> Dict[str, str]:
    return {reason["code"]: reason["sentence"] for reason in decision.reasons}


def test_day_3_continues_with_4_days_left():
    """Moment 1: the runtime decides, whatever the interval says."""
    decision = _decide(
        datetime(2026, 11, 5, 12, tzinfo=timezone.utc), (3000, 360), (3000, 390)
    )
    assert decision.verdict == "CONTINUE_TESTING"
    assert decision.reasons[decision.deciding_reason]["code"] == "runtime"
    assert decision.sentence == (
        "Runtime: 3 of 7 days; 4 more days, from 2026-11-09 00:00 UTC."
    )
    assert _sentences(decision)["effect"] == (
        "one_page is not decided: +8.3% (interval -5.2 to +23.9%); the interval "
        "still includes the target."
    )


def test_day_7_continues_while_the_interval_includes_the_target():
    """Moment 2: every other check is met; the effect is not decided."""
    decision = _decide(
        datetime(2026, 11, 9, tzinfo=timezone.utc), (7000, 840), (7000, 910)
    )
    assert decision.verdict == "CONTINUE_TESTING"
    assert [r["status"] for r in decision.reasons] == [
        "met",
        "met",
        "met",
        "not_met",
    ]
    assert _sentences(decision)["runtime"] == (
        "Runtime: 7 days, at least the 7 days needed."
    )
    assert decision.sentence == (
        "one_page is not decided: +8.3% (interval -0.8 to +18.3%); the interval "
        "still includes the target."
    )


def test_day_14_ships_one_page():
    """Moment 3: significant, and the point estimate is above the target."""
    decision = _decide(
        datetime(2026, 11, 16, tzinfo=timezone.utc), (14000, 1680), (14000, 1820)
    )
    assert (decision.verdict, decision.variant_id) == ("SHIP_VARIANT", ONE_PAGE)
    assert all(r["status"] == "met" for r in decision.reasons)
    assert decision.sentence == (
        "one_page reaches the target: +8.3% (interval +1.8 to +15.3%), "
        "significant, against the target of +5.0%."
    )


@pytest.mark.parametrize("users", [15000, 60000])
def test_a_true_lift_exactly_at_the_target_ships_about_half_the_time(users):
    """Why the guide says to set the target below the lift you expect.

    2,000 simulated experiments, each ``users`` an arm (15,000 is 80% power
    for the 1-point lift at 5%; 60,000 is four times as many), the control
    converting at 10% and ``one_page`` at 11%, exactly the +1-point
    (absolute) target. A treatment ships only when its point estimate reaches
    the target, which an unbiased estimate does half the time, however many
    users there are; it is kept when the best end of its interval falls
    short, about 2.5% of the time at 15,000; the rest continue. Seeded, so
    the counts are the same on every run.
    """
    numpy = pytest.importorskip("numpy")
    rng = numpy.random.default_rng(2598)
    criteria = Criteria(target=Target("absolute", 0.01), min_runtime_days=7)
    verdicts: Dict[str, int] = {}
    for _ in range(2000):
        control = (users, int(rng.binomial(users, 0.10)))
        one_page = (users, int(rng.binomial(users, 0.11)))
        result = binomial_metric_result(
            [
                (BinomialVariant(CONTROL, "control", True), *control),
                (BinomialVariant(ONE_PAGE, "one_page", False), *one_page),
            ],
            0.05,
            "benjamini_hochberg",
            metric=PURCHASE,
        )
        decision = decide(
            DecisionInputs(
                criteria=criteria,
                status="active",
                start_date=START,
                end_date=None,
                now=datetime(2026, 11, 16, tzinfo=timezone.utc),
                total_users=2 * users,
                metrics=[result],
                sample_size_adequate=True,
                minimum_sample_size=100,
                srm={"p_value": 1.0, "warning": False},
            )
        )
        verdicts[decision.verdict] = verdicts.get(decision.verdict, 0) + 1
    assert set(verdicts) <= {"SHIP_VARIANT", "KEEP_CONTROL", "CONTINUE_TESTING"}
    assert 920 <= verdicts["SHIP_VARIANT"] <= 1080, verdicts
    assert verdicts.get("KEEP_CONTROL", 0) <= 90, verdicts


def test_day_14_keeps_the_control_when_the_best_end_falls_short():
    """The contrast: 1,640 of 14,000 (11.7%) against the control's 12%."""
    decision = _decide(
        datetime(2026, 11, 16, tzinfo=timezone.utc), (14000, 1680), (14000, 1640)
    )
    assert (decision.verdict, decision.variant_id) == ("KEEP_CONTROL", None)
    assert decision.sentence == (
        "one_page is below the target: -2.4% (interval -8.4 to +4.1%); even the "
        "best end of the interval, +4.1%, falls short of the target of +5.0%."
    )
