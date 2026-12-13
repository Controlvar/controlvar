"""The ShopLab traffic generator's ``checkout-returning`` scenario.

``traffic.py --scenario checkout-returning`` plants the checkout test a
variance-reduced analysis reads: a small lift for the one-page checkout,
returning shoppers who bought in the days before they began checkout, and a few
whale orders. A history plan writes those earlier purchases as ``exp: null``
``purchase`` lines; a live run sends none (live traffic carries no
``timestamp``) but carries the rates and the whales.

The analysis reads a shopper's history as a 1 or a 0: whether a ``purchase``,
tagged or not, happened in the 7 days before their checkout assignment. These
tests compute that from the plan themselves, and hold the plan at seed 1 to two
things together: the plain interval for one page minus standard crosses zero,
and the interval from an ordinary least squares fit of buying on the arm and
that history does not. Nothing here reaches a network or a database.
"""

from __future__ import annotations

import dataclasses
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

import numpy as np
import pytest
import statsmodels.api as sm

from backend.tests.unit.scripts import shoplab_journey as sj

pytestmark = [pytest.mark.unit]

traffic = sj.traffic
BASELINE = sj.BASELINE
SCENARIO = traffic._scenarios.SCENARIOS["checkout-returning"]
CHECKOUT = traffic.CHECKOUT_KEY
#: The analysis's history window: the 7 days before the assignment (the seed's
#: lookback for the checkout test). A purchase at the assignment is not history.
LOOKBACK = timedelta(days=7)
#: The 5% margins on 1.96: the plain interval crosses zero with room, and the
#: adjusted one leaves it with room.
PLAIN_AT_MOST = 1.96 / 1.05
ADJUSTED_AT_LEAST = 1.05 * 1.96
#: How far a plan's and a live run's per-arm rates may be apart: 3.29 standard
#: errors of their difference (two-sided 99.9%), with the rate pooled.
Z_BOUND = 3.29

# Seed 1, 14 days, 4,000 visitors: the pins.
END_SEED_1 = {"assign": 12099, "event": 43494, "history_only": 0}
#: Checkout arm -> (shoppers, buyers, returning shoppers, shoppers with history).
CHECKOUT_SEED_1 = {"standard": (251, 143, 114, 85), "one_page": (265, 171, 133, 86)}
#: Checkout arm -> {(bought, history): shoppers}.
TABLE_SEED_1 = {
    "standard": {
        (False, False): 97,
        (False, True): 11,
        (True, False): 69,
        (True, True): 74,
    },
    "one_page": {
        (False, False): 92,
        (False, True): 2,
        (True, False): 87,
        (True, True): 84,
    },
}
HISTORY_LINES_SEED_1 = 244
#: Pearson's r of (history, bought) over the 516 checkout shoppers.
CORRELATION_SEED_1 = 0.455017
WHALES_SEED_1 = 1
SKEWNESS_SEED_1 = 19.5775
#: One page minus standard: the plain difference and its standard error (|d| / SE
#: 1.758), the adjusted difference and its HC2 standard error (2.152).
PLAIN_SEED_1 = (0.075562, 0.042983)
ADJUSTED_SEED_1 = (0.082241, 0.038208)
#: Seeds 1-200 whose plain 95% interval covers the planted difference. The exact
#: binomial 99.9% band for n 200, p 0.95 is 179-198: P(X < 179) = 0.00048 and
#: P(X > 198) = 0.00040.
COVERING_SEEDS = 184
COVERAGE_BAND = (179, 198)
#: 4,000 live visitors at seed 1: checkout's whale orders.
LIVE_VISITORS = 4000
LIVE_WHALES_SEED_1 = 4


class Shopper(NamedTuple):
    """A checkout-assigned user, as the analysis sees them."""

    arm: str
    returning: bool
    bought: bool
    revenue: float
    history: bool


def _at(text: str) -> datetime:
    return datetime.strptime(text, sj.PLAN_TIME).replace(tzinfo=timezone.utc)


def shoppers_of(records: list[dict]) -> dict[str, Shopper]:
    """Each checkout-assigned user: their arm and ``returning``, whether a purchase
    tagged with the checkout test came after (and its value), and whether a purchase,
    tagged or not, happened in the 7 days before their checkout assignment."""
    assigned: dict[str, tuple[str, datetime, bool]] = {}
    for r in records:
        if r["kind"] == "assign" and r["exp"] == CHECKOUT:
            assigned[r["user"]] = (
                r["variant"],
                _at(r["at"]),
                r["context"]["returning"],
            )
    purchases: dict[str, list[tuple[datetime, Any, float]]] = defaultdict(list)
    for r in records:
        if r["kind"] == "event" and r["name"] == "purchase" and r["user"] in assigned:
            purchases[r["user"]].append((_at(r["at"]), r["exp"], r["value"]))
    shoppers = {}
    for user, (arm, at, returning) in assigned.items():
        tagged = [value for _, exp, value in purchases[user] if exp == CHECKOUT]
        history = any(at - LOOKBACK <= when < at for when, _, _ in purchases[user])
        shoppers[user] = Shopper(
            arm, returning, bool(tagged), math.fsum(tagged), history
        )
    return shoppers


def correlation(pairs: list[tuple[bool, bool]]) -> float:
    """Pearson's r of two 1/0 columns, from whole-number counts."""
    n = len(pairs)
    sx = sum(x for x, _ in pairs)
    sy = sum(y for _, y in pairs)
    sxy = sum(x and y for x, y in pairs)
    return (n * sxy - sx * sy) / math.sqrt((n * sx - sx * sx) * (n * sy - sy * sy))


def skewness(values: list[float]) -> float:
    """The population skewness, m3 / m2 ** 1.5."""
    mean = math.fsum(values) / len(values)
    m2 = math.fsum((v - mean) ** 2 for v in values) / len(values)
    m3 = math.fsum((v - mean) ** 3 for v in values) / len(values)
    return m3 / m2**1.5


def whale_value(scenario: Any = SCENARIO) -> float:
    return round(scenario.order_value_median * scenario.whale_multiple, 2)


def plain(shoppers: dict[str, Shopper]) -> tuple[Any, float]:
    """``reference.welch`` for one page minus standard on buying (1 or 0), and the
    standard error it uses."""
    control = [float(s.bought) for s in shoppers.values() if s.arm == "standard"]
    treatment = [float(s.bought) for s in shoppers.values() if s.arm == "one_page"]
    se = math.sqrt(
        statistics.variance(treatment) / len(treatment)
        + statistics.variance(control) / len(control)
    )
    return sj.reference.welch(control, treatment, 0.95), se


def ols(shoppers: dict[str, Shopper], with_history: bool = True) -> tuple[float, float]:
    """The arm's coefficient and its HC2 standard error, from statsmodels' ordinary
    least squares of buying on [1, arm] (and history): arm 1 is one page. HC2 for
    [1, arm] alone is the Welch standard error, so the two pins share one scale."""
    y = np.array([float(s.bought) for s in shoppers.values()])
    columns = [[float(s.arm == "one_page") for s in shoppers.values()]]
    if with_history:
        columns.append([float(s.history) for s in shoppers.values()])
    fit = sm.OLS(y, sm.add_constant(np.column_stack(columns))).fit(cov_type="HC2")
    return float(fit.params[1]), float(fit.bse[1])


def seed_1_numbers(records: list[dict]) -> dict[str, Any]:
    """Everything the seed-1 pins hold, from the plan's records."""
    shoppers = shoppers_of(records)
    arms: dict[str, tuple[int, int, int, int]] = {}
    tables: dict[str, dict[tuple[bool, bool], int]] = {}
    for arm in ("standard", "one_page"):
        mine = [s for s in shoppers.values() if s.arm == arm]
        arms[arm] = (
            len(mine),
            sum(s.bought for s in mine),
            sum(s.returning for s in mine),
            sum(s.history for s in mine),
        )
        counts = Counter((s.bought, s.history) for s in mine)
        tables[arm] = {key: counts[key] for key in sorted(counts)}
    welch, se = plain(shoppers)
    adjusted = ols(shoppers)
    whale = whale_value()
    return {
        "end": records[-1]["counts"],
        "checkout": arms,
        "tables": tables,
        "history_lines": sum(
            1 for r in records if r["kind"] == "event" and r["exp"] is None
        ),
        "correlation": round(
            correlation([(s.history, s.bought) for s in shoppers.values()]), 6
        ),
        "whales": sum(1 for s in shoppers.values() if s.revenue == whale),
        "skewness": round(skewness([s.revenue for s in shoppers.values()]), 4),
        "plain": (round(welch.absolute_difference, 6), round(se, 6)),
        "adjusted": (round(adjusted[0], 6), round(adjusted[1], 6)),
    }


@pytest.fixture(scope="module")
def text_1() -> str:
    return sj.plan_text(SCENARIO)


@pytest.fixture(scope="module")
def plan_1(text_1) -> list[dict]:
    return sj.plan_lines(text_1)


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


def test_the_scenario_states_every_value_it_plants():
    assert SCENARIO.name == "checkout-returning"
    assert dict(SCENARIO.arm_rates[CHECKOUT]) == {"standard": 0.595, "one_page": 0.66}
    for key in (traffic.HERO_KEY, traffic.PLP_KEY, traffic.PDP_KEY):
        assert SCENARIO.arm_rates[key] == BASELINE.arm_rates[key], key
    assert (SCENARIO.history_visitors, SCENARIO.history_days) == (4000, 14)
    assert dict(SCENARIO.returning_history) == {
        "standard": (0.95, 0.24),
        "one_page": (0.904, 0.194),
    }
    assert SCENARIO.history_window == (1.0, 6.5)
    assert SCENARIO.history_orders == (0.7, 0.2, 0.1)
    assert (SCENARIO.whale_share, SCENARIO.whale_multiple) == (0.005, 50.0)
    assert SCENARIO.rhythm == BASELINE.rhythm
    assert dict(SCENARIO.allocations) == dict(BASELINE.allocations)


def test_the_history_share_is_the_same_in_both_arms():
    """P(history) = P(buy) x P(history | buy) + (1 - P(buy)) x P(history | not), at
    each arm's rate, is equal within 1e-3; and the two probabilities are as far apart in
    both arms, so a persona's purchase shift, the same in both arms, moves both shares
    alike."""
    rates = SCENARIO.arm_rates[CHECKOUT]
    share = {
        arm: if_buy * rates[arm] + if_not * (1 - rates[arm])
        for arm, (if_buy, if_not) in SCENARIO.returning_history.items()
    }
    assert abs(share["one_page"] - share["standard"]) <= 1e-3, share
    gaps = {arm: round(a - b, 12) for arm, (a, b) in SCENARIO.returning_history.items()}
    assert gaps["one_page"] == gaps["standard"], gaps


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"whale_share": 0.01, "whale_multiple": 10.0}, "20-50"),
        ({"whale_share": 1.5, "whale_multiple": 30.0}, "outside [0, 1]"),
        ({"returning_history": {"standard": (0.9, 0.2)}}, "each checkout arm"),
        (
            {"returning_history": {"standard": (0.9, 0.2), "two_page": (0.9, 0.2)}},
            "each checkout arm",
        ),
        (
            {"returning_history": {"standard": (0.9, 0.2), "one_page": (1.1, 0.2)}},
            "outside [0, 1]",
        ),
        ({"history_window": (0.5, 6.5)}, "between 1 and 7 days"),
        ({"history_window": (1.0, 8.0)}, "between 1 and 7 days"),
        ({"history_window": (3.0, 2.0)}, "between 1 and 7 days"),
        ({"history_orders": ()}, "weights"),
        ({"history_orders": (0.0, 0.0)}, "above 0"),
    ],
)
def test_a_scenario_with_impossible_history_or_whales_is_refused(change, needle):
    with pytest.raises(
        ValueError, match=needle.replace("[", r"\[").replace("]", r"\]")
    ):
        dataclasses.replace(SCENARIO, **change)


# ---------------------------------------------------------------------------
# Without the scenario nothing moves
# ---------------------------------------------------------------------------


def test_a_baseline_plan_has_no_history_and_baseline_plants_no_whale():
    assert BASELINE.whale_share == 0 and dict(BASELINE.returning_history) == {}
    assert traffic.DEFAULT_FUNNEL.whale_share == 0
    records = sj.plan_lines(sj.plan_text(BASELINE, days=3))
    events = [r for r in records if r["kind"] == "event"]
    history = [r for r in events if r["exp"] is None]
    assert events and not history, f"a baseline plan has {len(history)} exp: null lines"
    assert records[-1]["counts"]["history_only"] == 0


def test_history_comes_from_its_own_stream_so_the_walk_is_the_same_without_it(plan_1):
    """The plan without returning history is the plan with it, less its ``exp: null``
    lines: the history draws nothing from the walk."""
    bare = sj.plan_lines(
        sj.plan_text(dataclasses.replace(SCENARIO, returning_history={}))
    )
    walked = [r for r in plan_1 if not (r["kind"] == "event" and r["exp"] is None)]
    assert walked[:-1] == bare[:-1]
    assert (
        bare[-1]["counts"]["event"]
        + sum(1 for r in plan_1 if r["kind"] == "event" and r["exp"] is None)
        == plan_1[-1]["counts"]["event"]
    )


# ---------------------------------------------------------------------------
# The plan's format and determinism
# ---------------------------------------------------------------------------


def history_problems(records: list[dict]) -> list[str]:
    """Every ``exp: null`` line that is not a returning checkout shopper's purchase
    inside the scenario's window before their checkout assignment, and every user whose
    lines are out of time order."""
    found = []
    checkout = {
        r["user"]: (_at(r["at"]), r["context"]["returning"])
        for r in records
        if r["kind"] == "assign" and r["exp"] == CHECKOUT
    }
    low, high = (timedelta(days=d) for d in SCENARIO.history_window)
    for number, r in enumerate(records, 1):
        if r["kind"] != "event" or r["exp"] is not None:
            continue
        if r["name"] != "purchase":
            found.append(f"line {number}: history named {r['name']!r}")
        if r["user"] not in checkout:
            found.append(f"line {number}: history for a user with no checkout assign")
            continue
        assigned, returning = checkout[r["user"]]
        if returning is not True:
            found.append(f"line {number}: history for a shopper who is not returning")
        if not low <= assigned - _at(r["at"]) <= high:
            found.append(
                f"line {number}: history {assigned - _at(r['at'])} before its assign"
            )
        if not (isinstance(r["value"], float) and r["value"] > 0):
            found.append(f"line {number}: history value {r['value']!r}")
    by_user: dict[str, list[datetime]] = defaultdict(list)
    for r in records:
        if r["kind"] in ("assign", "event"):
            by_user[r["user"]].append(_at(r["at"]))
    found += [
        f"{u}: lines out of time order" for u, t in by_user.items() if t != sorted(t)
    ]
    return found


def test_every_plan_rule_holds_and_each_history_purchase_is_in_its_window(plan_1):
    assert sj.plan_problems(plan_1) == []
    assert plan_1[0]["scenario"] == "checkout-returning"
    assert plan_1[-1]["counts"]["history_only"] == 0
    assert any(r["kind"] == "event" and r["exp"] is None for r in plan_1)
    assert history_problems(plan_1) == []
    stop = _at(plan_1[0]["day0"] + "T00:00:00+00:00") + timedelta(days=14)
    assert all(_at(r["at"]) < stop for r in plan_1 if "at" in r)


def test_the_history_rules_find_history_out_of_its_window(plan_1):
    """The window check is not vacuous: history at its assignment, or eight days
    before it, is named."""
    first = next(
        i for i, r in enumerate(plan_1) if r["kind"] == "event" and r["exp"] is None
    )
    user = plan_1[first]["user"]
    assigned = next(
        r["at"]
        for r in plan_1
        if r["kind"] == "assign" and r["exp"] == CHECKOUT and r["user"] == user
    )
    for moved, needle in (
        (_at(assigned), "0:00:00 before its assign"),
        (_at(assigned) - timedelta(days=8), "8 days, 0:00:00 before its assign"),
    ):
        broken = [dict(r) for r in plan_1]
        broken[first]["at"] = moved.strftime(sj.PLAN_TIME)
        found = "\n".join(history_problems(broken))
        assert needle in found, found


def test_a_plan_built_twice_or_in_reverse_order_is_byte_identical(text_1):
    assert sj.first_difference(text_1, sj.plan_text(SCENARIO)) is None
    reverse = sj.plan_text(SCENARIO, order=lambda numbers: reversed(numbers))
    assert sj.first_difference(text_1, reverse) is None
    assert sj.first_difference(text_1, sj.plan_text(SCENARIO, seed=2)) is not None


def test_plans_made_at_two_times_differ_only_in_when_they_were_made(text_1):
    other = sj.plan_text(
        SCENARIO, made_at=datetime(2027, 6, 3, 1, 2, 3, 456789, tzinfo=timezone.utc)
    )
    head_one, rest_one = text_1.split("\n", 1)
    head_two, rest_two = other.split("\n", 1)
    assert json.loads(head_two)["generated_at"] == "2027-06-03T01:02:03+00:00"
    assert {**json.loads(head_one), "generated_at": None} == {
        **json.loads(head_two),
        "generated_at": None,
    }
    assert sj.first_difference(rest_one, rest_two) is None


def test_a_plan_is_written_from_the_command_line_with_the_scenarios_name(tmp_path):
    out = tmp_path / "plan.jsonl"
    argv = [
        "--scenario",
        "checkout-returning",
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
    assert sj.first_difference(rest, sj.plan_text(SCENARIO).split("\n", 1)[1]) is None
    assert "scenario checkout-returning" in printed


# ---------------------------------------------------------------------------
# What the plan plants, at seed 1
# ---------------------------------------------------------------------------


def test_the_plan_at_seed_1_is_pinned(plan_1):
    numbers = seed_1_numbers(plan_1)
    assert numbers["checkout"] == CHECKOUT_SEED_1, numbers["checkout"]
    assert numbers["tables"] == TABLE_SEED_1, numbers["tables"]
    assert numbers["history_lines"] == HISTORY_LINES_SEED_1
    assert numbers["end"] == END_SEED_1


def test_history_follows_buying_as_the_analysis_reads_it(plan_1):
    """The history is a returning shopper's alone, and it goes with buying: the
    correlation between having it and buying, over checkout shoppers, is pinned."""
    numbers = seed_1_numbers(plan_1)
    shoppers = shoppers_of(plan_1)
    assert not [s for s in shoppers.values() if s.history and not s.returning]
    assert numbers["correlation"] == CORRELATION_SEED_1
    assert CORRELATION_SEED_1 > 0.3


def test_whale_orders_make_revenue_per_checkout_shopper_skewed(plan_1):
    numbers = seed_1_numbers(plan_1)
    assert numbers["skewness"] == SKEWNESS_SEED_1 >= 10
    assert numbers["whales"] == WHALES_SEED_1 > 0


def test_the_plain_interval_crosses_zero_and_the_history_adjusted_one_does_not(
    plan_1,
):
    """At seed 1, one page minus standard: ``reference.welch``'s interval crosses zero,
    with |difference| / SE at most 1.96 / 1.05; statsmodels' least squares of buying
    on [1, arm, history], with HC2 standard errors, gives an arm coefficient at least
    1.05 x 1.96 of its standard error away from zero."""
    shoppers = shoppers_of(plan_1)
    welch, se = plain(shoppers)
    low, high = welch.absolute_difference_ci
    assert low < 0 < high, (low, high)
    assert abs(welch.absolute_difference) / se <= PLAIN_AT_MOST
    # HC2 for [1, arm] alone is the Welch standard error: one scale for both pins.
    alone = ols(shoppers, with_history=False)
    assert alone[0] == pytest.approx(welch.absolute_difference, abs=1e-12)
    assert alone[1] == pytest.approx(se, rel=1e-9)
    adjusted, adjusted_se = ols(shoppers)
    assert abs(adjusted) / adjusted_se >= ADJUSTED_AT_LEAST
    numbers = seed_1_numbers(plan_1)
    assert numbers["plain"] == PLAIN_SEED_1
    assert numbers["adjusted"] == ADJUSTED_SEED_1


def test_the_planted_checkout_difference_is_recovered_at_the_pinned_rate_over_200_seeds():
    """Seeds 1-200: the plain interval for one page minus standard covers the planted
    difference in exactly COVERING_SEEDS seeds, inside the exact binomial 99.9% band
    for a 95% interval."""
    rates = SCENARIO.arm_rates[CHECKOUT]
    planted = rates["one_page"] - rates["standard"]
    covered = 0
    for seed in range(1, 201):
        arms: dict[str, str] = {}
        bought: set[str] = set()
        for record in traffic.plan_records(SCENARIO, seed, 14, sj.MADE_AT):
            if record.get("exp") != CHECKOUT:
                continue
            if record["kind"] == "assign":
                arms[record["user"]] = record["variant"]
            elif record["name"] == "purchase":
                bought.add(record["user"])
        control = [float(u in bought) for u, v in arms.items() if v == "standard"]
        treatment = [float(u in bought) for u, v in arms.items() if v == "one_page"]
        low, high = sj.reference.welch(control, treatment, 0.95).absolute_difference_ci
        covered += low <= planted <= high
    assert COVERAGE_BAND[0] <= COVERING_SEEDS <= COVERAGE_BAND[1]
    assert covered == COVERING_SEEDS, (
        f"{covered} of 200 seeds cover {planted:.3f}, pinned {COVERING_SEEDS}"
    )


# ---------------------------------------------------------------------------
# Live traffic
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live_api() -> sj.FakeApi:
    argv = [
        "--scenario",
        "checkout-returning",
        "--seed",
        "1",
        "--api-url",
        sj.API_URL,
        "--api-key",
        sj.APP_KEY,
        "--max-visitors",
        str(LIVE_VISITORS),
    ]
    code, out, err, api = sj.run(argv, api=sj.FakeApi(scenario=SCENARIO))
    assert code == 0, err
    assert len(api.users()) == LIVE_VISITORS and "scenario=checkout-returning" in out
    for where in (out, err):
        assert sj.APP_KEY not in where and sj.APP_KEY[:4] not in where
    return api


def test_plan_and_live_traffic_convert_alike_per_arm(plan_1, live_api):
    """Each arm's primary-metric rate in the seed-1 plan and in the live run are within
    Z_BOUND standard errors of each other: one walk, the scenario's rates."""
    planned = sj.plan_arm_rates(plan_1)
    assigns = {
        (args[1], args[0]) for _, kind, args in live_api.calls if kind == "assign"
    }
    variants = {
        pair: sj.hashing.variant_for(pair[0], pair[1], SCENARIO.allocations[pair[1]])
        for pair in assigns
    }
    metrics = traffic._scenarios.ARM_METRICS
    converted = {
        (e["user_id"], e["experiment_key"])
        for e in live_api.bodies()
        if "experiment_key" in e and e["event_name"] == metrics[e["experiment_key"]]
    }
    live = sj.arm_rates(variants, converted)
    assert set(live) == set(planned)
    gaps = {}
    for arm, (n1, k1) in planned.items():
        n2, k2 = live[arm]
        pooled = (k1 + k2) / (n1 + n2)
        error = (pooled * (1 - pooled) * (1 / n1 + 1 / n2)) ** 0.5
        gaps[arm] = round(abs(k1 / n1 - k2 / n2) / error, 2)
    assert max(gaps.values()) <= Z_BOUND, gaps


def test_live_traffic_has_whales_and_no_history_and_no_timestamp(live_api):
    bodies = live_api.bodies()
    purchases = [b for b in bodies if b["event_name"] == "purchase"]
    assert purchases and all("experiment_key" in b for b in purchases)
    whales = [
        b
        for b in purchases
        if b["experiment_key"] == CHECKOUT and b["value"] == whale_value()
    ]
    assert len(whales) == LIVE_WHALES_SEED_1 > 0
    stamped = [b for b in bodies if "timestamp" in b]
    assert not stamped, f"{len(stamped)} live bodies carry a timestamp"
    assigns = [args for _, kind, args in live_api.calls if kind == "assign"]
    assert assigns and not [a for a in assigns if "timestamp" in a[2]]
