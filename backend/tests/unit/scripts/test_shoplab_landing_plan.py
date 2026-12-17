"""The ShopLab traffic generator's ``landing-newsletter`` scenario.

``traffic.py --scenario landing-newsletter --seed N --backfill-days 14 --plan-out
FILE`` writes a history plan for a landing page test: one experiment,
``shoplab_landing_page``, whose control and redesign split visitors 50/50, and
one event, ``newsletter_signup``, at 8% and 14%. Each visitor is assigned as they
arrive, as the landing page's server assigns them, and a visitor who signs up does
so as their visit ends. The plan holds only that experiment's lines; the
storefront's scenarios, plans and four-experiment refusal are as they were.
Nothing here reaches a network or a database.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import random
import re
from collections import Counter
from datetime import datetime, timezone

import pytest

from backend.tests.unit.scripts import shoplab_journey as sj

pytestmark = [pytest.mark.unit]

traffic = sj.traffic
scenarios = traffic._scenarios
BASELINE = scenarios.BASELINE
LANDING = scenarios.SCENARIOS["landing-newsletter"]
KEY = "shoplab_landing_page"
METRIC = "newsletter_signup"
ARMS = ("control", "redesign")
DAY = 86400

# Seed 1, 14 days: the pins.
ARRIVALS_SEED_1 = 4363
HELD_OUT_SEED_1 = 77
CUT_SEED_1 = 0
#: Arm -> (assigned visitors, visitors who signed up).
ARMS_SEED_1 = {"control": (2129, 147), "redesign": (2157, 266)}
#: The sample ratio check's chi-square p-value over the assigned visitors, and over
#: the visitors who signed up, each against 50/50.
WHOLE_SRM_P_SEED_1 = 0.6688747862256981
SIGNERS_SRM_P_SEED_1 = 4.752703546862932e-09
#: Seeds 1-200: how many have both arms at least 2,000 assigned, the whole check's p
#: at least 0.001, the signers' below 0.001, and all three; the smallest arm.
FLOOR = 2000
BOTH_ARMS_AT_FLOOR = 200
WHOLE_PASSES = 200
SIGNERS_FIRE = 199
ALL_THREE = 199
SMALLEST_ARM = 2030
#: Seeds 1-200 whose Welch 95% interval for redesign minus control covers the
#: planted 0.06. The exact binomial 99.9% band for n 200, p 0.95 is 179-198:
#: P(X < 179) = 0.00048 and P(X > 198) = 0.00040.
COVERING_SEEDS = 187
COVERAGE_BAND = (179, 198)
#: sha256 of the storefront plans at seed 1, 14 days, made at sj.MADE_AT, measured
#: before the landing scenario existed: it moves neither.
STOREFRONT_PLAN_SHA256 = {
    "baseline": "e32299b90ee8cd6d91ad9c818e29f6874996bdf0de35ad3443b8f360a2089584",
    "checkout-returning": "37d8a14b6f9ee3caebdf5aebc3041cbb7007406676fecb8aa60e8817a843daa9",
}
ID = re.compile(r"^shoplab-p1-(\d{6})$")


def _at(text: str) -> datetime:
    return datetime.strptime(text, sj.PLAN_TIME).replace(tzinfo=timezone.utc)


def _seconds(text: str) -> int:
    return int(_at(text).timestamp())


def tally(records) -> tuple[dict[str, str], set[str]]:
    """Each assigned user's arm, and the users with the metric's event."""
    arms: dict[str, str] = {}
    signed: set[str] = set()
    for record in records:
        if record["kind"] == "assign":
            arms[record["user"]] = record["variant"]
        elif record["kind"] == "event":
            signed.add(record["user"])
    return arms, signed


def per_arm(arms: dict[str, str], signed: set[str]) -> dict[str, tuple[int, int]]:
    return {
        arm: (
            sum(1 for v in arms.values() if v == arm),
            sum(1 for u in signed if arms[u] == arm),
        )
        for arm in ARMS
    }


def held_out(user: str, scenario=LANDING) -> bool:
    return sj.holdout.held_out(user, scenario.holdout_salt, scenario.holdout_percentage)


@pytest.fixture(scope="module")
def text_1() -> str:
    return sj.plan_text(LANDING)


@pytest.fixture(scope="module")
def plan_1(text_1) -> list[dict]:
    return sj.plan_lines(text_1)


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


def test_the_landing_scenario_states_every_value_it_plants_and_is_listed_third():
    assert list(scenarios.SCENARIOS) == [
        "baseline",
        "checkout-returning",
        "landing-newsletter",
    ]
    assert isinstance(LANDING, scenarios.LandingScenario)
    assert not isinstance(LANDING, scenarios.Scenario)
    assert LANDING.name == "landing-newsletter"
    assert LANDING.experiment == KEY
    assert LANDING.allocations == (("control", 50), ("redesign", 50))
    assert LANDING.metric == METRIC
    assert dict(LANDING.arm_rates) == {"control": 0.08, "redesign": 0.14}
    assert LANDING.rhythm == scenarios.Rhythm()
    assert (LANDING.history_visitors, LANDING.history_days) == (4400, 14)
    assert (LANDING.holdout_salt, LANDING.holdout_percentage) == (
        BASELINE.holdout_salt,
        BASELINE.holdout_percentage,
    )
    assert LANDING.visit_seconds == (5, 300)


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"experiment": ""}, "the experiment has a key"),
        ({"experiment": "shoplab_hero_banner"}, "is a storefront experiment"),
        ({"experiment": "shoplab_checkout_flow"}, "is a storefront experiment"),
        (
            {"allocations": (("control", 100),), "arm_rates": {"control": 0.1}},
            "two variants or more",
        ),
        (
            {"allocations": (("control", 50), ("control", 50))},
            "names a variant twice",
        ),
        ({"allocations": (("control", 50.0), ("redesign", 50))}, "are whole"),
        ({"allocations": (("control", 60), ("redesign", 50))}, "add up to 110"),
        (
            {"arm_rates": {"control": 0.08, "redesign": 0.14, "video": 0.1}},
            "has no arm",
        ),
        ({"arm_rates": {"control": 0.08}}, "no rate for"),
        ({"arm_rates": {"control": 0.08, "redesign": 1.4}}, "outside [0, 1]"),
        ({"arm_rates": {"control": -0.1, "redesign": 0.14}}, "outside [0, 1]"),
        ({"metric": ""}, "the metric has an event name"),
        ({"metric": "exposure"}, "is an exposure"),
        ({"metric": "experiment_exposure"}, "is an exposure"),
        ({"history_visitors": 0}, "history volume"),
        ({"history_days": 0}, "history volume"),
        ({"rhythm": None}, "rhythm.Rhythm"),
        ({"holdout_salt": ""}, "holdout"),
        ({"holdout_percentage": 101}, "holdout"),
        ({"visit_seconds": (0, 300)}, "whole seconds"),
        ({"visit_seconds": (300, 5)}, "whole seconds"),
        ({"visit_seconds": (5.0, 300)}, "whole seconds"),
    ],
)
def test_a_landing_scenario_that_plants_an_impossible_value_is_refused(change, needle):
    with pytest.raises(
        ValueError, match=needle.replace("[", r"\[").replace("]", r"\]")
    ):
        dataclasses.replace(LANDING, **change)


def _without(mapping, key):
    return {k: v for k, v in mapping.items() if k != key}


@pytest.mark.parametrize(
    "allocations,arm_rates",
    [
        (
            {**BASELINE.allocations, KEY: (("control", 50), ("redesign", 50))},
            {**BASELINE.arm_rates, KEY: {"control": 0.08, "redesign": 0.14}},
        ),
        (
            _without(BASELINE.allocations, traffic.CHECKOUT_KEY),
            _without(BASELINE.arm_rates, traffic.CHECKOUT_KEY),
        ),
    ],
    ids=["a-fifth-experiment", "one-removed"],
)
def test_a_storefront_scenario_still_refuses_any_set_but_its_four_experiments(
    allocations, arm_rates
):
    with pytest.raises(ValueError, match="the experiments are"):
        dataclasses.replace(BASELINE, allocations=allocations, arm_rates=arm_rates)


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def test_the_plan_holds_only_the_landing_experiments_assigns_and_signups(plan_1):
    assert sj.plan_problems(plan_1) == []
    assert plan_1[0]["scenario"] == "landing-newsletter"
    body = plan_1[1:-1]
    kinds = Counter(r["kind"] for r in body)
    assert set(kinds) == {"assign", "event"}, kinds
    assert plan_1[-1]["counts"] == {**kinds, "history_only": 0}
    for record in body:
        assert record["exp"] == KEY, record
        if record["kind"] == "assign":
            assert record["context"] == {}, record
        else:
            assert (record["name"], record["value"]) == (METRIC, None), record


def test_visitors_are_named_by_seed_and_arrival_and_assigned_as_they_arrive(plan_1):
    """Ids are ``shoplab-p1-<n>`` in arrival order; a visitor's assign is at their
    arrival and their signup, when they sign up, 5-300 s after it; no held-out visitor
    has a line; every arm is the documented hash's."""
    arrivals = traffic.history_arrivals(LANDING, 1, 14)
    numbers: list[int] = []
    assigned: dict[str, int] = {}
    for record in plan_1[1:-1]:
        match = ID.match(record["user"])
        assert match, record["user"]
        n = int(match.group(1))
        if record["kind"] == "assign":
            numbers.append(n)
            assert _seconds(record["at"]) == arrivals[n - 1], record
            assert not held_out(record["user"]), record["user"]
            assert record["variant"] == sj.hashing.variant_for(
                record["user"], KEY, LANDING.allocations
            ), record
            assigned[record["user"]] = n
        else:
            visit = _seconds(record["at"]) - arrivals[assigned[record["user"]] - 1]
            assert 5 <= visit <= 300, (record, visit)
    assert numbers == sorted(set(numbers)), "visitors out of arrival order"
    signers = [r["user"] for r in plan_1 if r["kind"] == "event"]
    assert len(signers) == len(set(signers)), "a visitor signed up twice"


def test_a_plan_built_twice_or_in_reverse_order_is_byte_identical(text_1):
    assert sj.first_difference(text_1, sj.plan_text(LANDING)) is None
    reverse = sj.plan_text(LANDING, order=lambda numbers: reversed(numbers))
    assert sj.first_difference(text_1, reverse) is None
    assert sj.first_difference(text_1, sj.plan_text(LANDING, seed=2)) is not None


def test_plans_made_at_two_times_differ_only_in_when_they_were_made(text_1):
    other = sj.plan_text(
        LANDING, made_at=datetime(2027, 6, 3, 1, 2, 3, 456789, tzinfo=timezone.utc)
    )
    head_one, rest_one = text_1.split("\n", 1)
    head_two, rest_two = other.split("\n", 1)
    assert json.loads(head_two)["generated_at"] == "2027-06-03T01:02:03+00:00"
    assert {**json.loads(head_one), "generated_at": None} == {
        **json.loads(head_two),
        "generated_at": None,
    }
    assert sj.first_difference(rest_one, rest_two) is None


def test_the_plan_at_seed_1_is_pinned(plan_1):
    arrivals = traffic.history_arrivals(LANDING, 1, 14)
    users = [traffic.journey_user_id("p", 1, n) for n in range(1, len(arrivals) + 1)]
    arms, signed = tally(plan_1)
    held = sum(held_out(u) for u in users)
    assert (len(arrivals), held, len(users) - held - len(arms)) == (
        ARRIVALS_SEED_1,
        HELD_OUT_SEED_1,
        CUT_SEED_1,
    )
    counts = per_arm(arms, signed)
    assert counts == ARMS_SEED_1, counts
    assert min(n for n, _ in counts.values()) >= FLOOR
    whole = sj.reference.srm_p([counts[a][0] for a in ARMS], [50, 50])
    signers = sj.reference.srm_p([counts[a][1] for a in ARMS], [50, 50])
    assert whole == pytest.approx(WHOLE_SRM_P_SEED_1, rel=1e-9)
    assert signers == pytest.approx(SIGNERS_SRM_P_SEED_1, rel=1e-9)


def test_over_200_seeds_each_arm_has_2000_and_the_signups_are_recovered():
    """Seeds 1-200: the counts of seeds whose arms both reach FLOOR, whose sample ratio
    check over the assigned passes (p at least 0.001) and over the signers fires, the
    smallest arm, and the seeds whose Welch 95% interval for redesign minus control
    covers the planted 0.06, inside the exact binomial 99.9% band."""
    planted = LANDING.arm_rates["redesign"] - LANDING.arm_rates["control"]
    found = Counter()
    smallest = None
    for seed in range(1, 201):
        arms, signed = tally(traffic.plan_records(LANDING, seed, 14, sj.MADE_AT))
        counts = per_arm(arms, signed)
        low_arm = min(n for n, _ in counts.values())
        smallest = low_arm if smallest is None else min(smallest, low_arm)
        whole = sj.reference.srm_p([counts[a][0] for a in ARMS], [50, 50])
        signers = sj.reference.srm_p([counts[a][1] for a in ARMS], [50, 50])
        floor, passes, fires = low_arm >= FLOOR, whole >= 0.001, signers < 0.001
        found["floor"] += floor
        found["whole"] += passes
        found["signers"] += fires
        found["all"] += floor and passes and fires
        control = [float(u in signed) for u, v in arms.items() if v == "control"]
        treatment = [float(u in signed) for u, v in arms.items() if v == "redesign"]
        low, high = sj.reference.welch(control, treatment, 0.95).absolute_difference_ci
        found["covered"] += low <= planted <= high
    assert COVERAGE_BAND[0] <= COVERING_SEEDS <= COVERAGE_BAND[1]
    assert dict(found) == {
        "floor": BOTH_ARMS_AT_FLOOR,
        "whole": WHOLE_PASSES,
        "signers": SIGNERS_FIRE,
        "all": ALL_THREE,
        "covered": COVERING_SEEDS,
    }
    assert smallest == SMALLEST_ARM


@pytest.mark.parametrize(
    "scenario",
    [LANDING, dataclasses.replace(LANDING, visit_seconds=(600, 7200))],
    ids=["as-planted", "long-visits"],
)
def test_a_visit_that_would_end_after_the_plan_writes_nothing_in_either_arm(scenario):
    """On a 1-day plan a visitor has lines exactly when the holdout lets them in and
    their arrival plus their visit is before the plan's end, recomputed from their
    own streams; with long visits, visitors of both arms who would not sign up are
    cut, so the cut does not read the arm or the signup."""
    arrivals = traffic.history_arrivals(scenario, 1, 1)
    end = int(traffic.PLAN_DAY0.timestamp()) + DAY
    arms, _ = tally(traffic.plan_records(scenario, 1, 1, sj.MADE_AT))
    cut = Counter()
    for n, arrival in enumerate(arrivals, 1):
        user = traffic.journey_user_id("p", 1, n)
        visit = random.Random(f"1:{user}:clock").randint(*scenario.visit_seconds)
        expected = not held_out(user, scenario) and arrival + visit < end
        assert (user in arms) == expected, (user, arrival, visit)
        if not expected and not held_out(user, scenario):
            arm = sj.hashing.variant_for(user, KEY, scenario.allocations)
            signs = random.Random(f"1:{user}").random() < scenario.arm_rates[arm]
            cut[arm, signs] += 1
    if scenario.visit_seconds == (600, 7200):
        assert {(arm, False) for arm in ARMS} <= set(cut), cut


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


def test_the_command_line_writes_the_plan_and_prints_its_counts(tmp_path, text_1):
    out = tmp_path / "plan.jsonl"
    argv = [
        "--scenario",
        "landing-newsletter",
        "--seed",
        "1",
        "--backfill-days",
        "14",
        "--plan-out",
        str(out),
    ]
    code, printed, err, api = sj.run(argv)
    assert code == 0, err
    assert api.made_with == [] and api.calls == []
    rest = out.read_text(encoding="utf-8").split("\n", 1)[1]
    assert sj.first_difference(rest, text_1.split("\n", 1)[1]) is None
    assigned = sum(n for n, _ in ARMS_SEED_1.values())
    signed = sum(k for _, k in ARMS_SEED_1.values())
    assert f"{assigned} assignments and {signed} events" in printed
    assert "scenario landing-newsletter, seed 1, 14 days" in printed


def test_the_landing_scenario_has_no_live_mode():
    argv = sj.live_argv()
    argv[argv.index("baseline")] = "landing-newsletter"
    code, out, err, api = sj.run(argv)
    assert code == 2
    assert (
        "scenario landing-newsletter has no live mode: its visitors come through"
        " ShopLab's landing page; write a history plan with --backfill-days and"
        " --plan-out"
    ) in err
    assert api.made_with == [] and api.calls == []
    assert sj.APP_KEY not in out + err


# ---------------------------------------------------------------------------
# The storefront is as it was
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(STOREFRONT_PLAN_SHA256))
def test_the_storefront_plans_are_byte_identical(name):
    text = sj.plan_text(scenarios.SCENARIOS[name])
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert digest == STOREFRONT_PLAN_SHA256[name]
