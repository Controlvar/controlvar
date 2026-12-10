"""The StreamPulse traffic generator's scenarios, rhythm, adoption curve and history plans.

``demo/streampulse/simulator/scenarios.py`` states what a journey run plants,
``rhythm.py`` (ShopLab's file, byte for byte) when its devices arrive, and ``traffic.py
--scenario NAME --backfill-days N --plan-out FILE --exclusion-group GROUP`` writes a
history plan: devices on a fixed calendar whose day 0 is a Monday, each walking the same
session as live traffic, each arm the documented assignment hash's, the profile screen's
two experiments divided by the documented exclusion rule. These tests hold the plan to
its format, to the seed's catalogue, to its own determinism and to the effect it plants.
Nothing here reaches a network or a database.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.tests.unit.scripts import streampulse_journey as sj

pytestmark = [pytest.mark.unit]

traffic = sj.traffic
scenarios = traffic._scenarios
BASELINE = sj.BASELINE
ADOPTION = sj.ADOPTION
Rhythm = traffic._rhythm.Rhythm
DAY = 86400
PUSH = traffic.PUSH_KEY
ONBOARDING = traffic.ONBOARDING_KEY

#: Arrivals of the baseline plan at seed 1 over 7 days: the total, and the sha256 of the
#: per-hour counts (168 of them, comma-joined).
ARRIVALS_SEED_1 = 2959
ARRIVALS_PER_HOUR_SHA256 = (
    "0c531ba778bc73005e038e2d4a948ccce501e861fa041713ab5bc7f15fe4b8ca"
)
#: The baseline plan at seed 1 over 7 days with ``sj.GROUP``: per arm (assigned devices,
#: devices with the arm's primary-metric event), per experiment and event name the event
#: lines, and the end counts.
ARMS_SEED_1 = {
    ("streampulse_onboarding_steps", "five_step"): (1399, 805),
    ("streampulse_onboarding_steps", "three_step"): (1492, 1019),
    ("streampulse_profile_badges", "badges"): (724, 92),
    ("streampulse_profile_badges", "control"): (697, 23),
    ("streampulse_push_frequency", "daily"): (1448, 309),
    ("streampulse_push_frequency", "three_weekly"): (1443, 337),
    ("streampulse_upsell_modal", "control"): (1417, 34),
    ("streampulse_upsell_modal", "value_modal"): (1474, 41),
    ("streampulse_wrapped", "control"): (719, 0),
    ("streampulse_wrapped", "wrapped_2026"): (751, 322),
}
NAMES_SEED_1 = {
    ("streampulse_onboarding_steps", "first_play"): 1429,
    ("streampulse_onboarding_steps", "onboarding_complete"): 1824,
    ("streampulse_onboarding_steps", "screen_view"): 2891,
    ("streampulse_profile_badges", "badge_tap"): 115,
    ("streampulse_profile_badges", "screen_view"): 737,
    ("streampulse_push_frequency", "app_uninstall"): 39,
    ("streampulse_push_frequency", "notification_open"): 646,
    ("streampulse_push_frequency", "screen_view"): 646,
    ("streampulse_upsell_modal", "screen_view"): 878,
    ("streampulse_upsell_modal", "subscribe"): 75,
    ("streampulse_wrapped", "screen_view"): 913,
    ("streampulse_wrapped", "share"): 36,
    ("streampulse_wrapped", "wrapped_view"): 322,
}
END_SEED_1 = {"assign": 11564, "event": 10551, "history_only": 0}
#: The adoption plan at seed 1 over 15 days: per day since the release (day 0), the
#: devices that arrived and those of them on 3.2.1.
ADOPTION_PER_DAY_SEED_1 = [
    (416, 1),
    (463, 7),
    (405, 17),
    (402, 26),
    (402, 66),
    (399, 141),
    (404, 242),
    (445, 325),
    (385, 283),
    (432, 323),
    (423, 336),
    (406, 323),
    (436, 356),
    (423, 340),
    (453, 382),
]
#: Seeds 1-200 of the baseline plan whose 95% interval for push frequency's
#: three_weekly minus daily notification_open (``ground_truth.reference.welch`` on each
#: assigned device's open, 1 or 0) covers the planted difference. The exact binomial
#: 99.9% band for n 200, p 0.95 is 179-198: P(X < 179) = 0.00048 and P(X > 198) =
#: 0.00040.
COVERING_SEEDS = 192
COVERAGE_BAND = (179, 198)


@pytest.fixture(scope="module")
def plan_1() -> list[dict]:
    return sj.plan_lines(sj.plan_text())


# ---------------------------------------------------------------------------
# The files, the scenarios and the seed's catalogue
# ---------------------------------------------------------------------------


def test_the_rhythm_file_is_shoplabs_byte_for_byte():
    shoplab = sj.REPO_ROOT / "demo" / "shoplab" / "simulator" / "rhythm.py"
    assert (sj.SIMULATOR / "rhythm.py").read_bytes() == shoplab.read_bytes()


@pytest.mark.parametrize("name", ["rhythm.py", "scenarios.py"])
def test_the_new_generator_files_import_only_the_standard_library(name):
    tree = ast.parse((sj.SIMULATOR / name).read_text(encoding="utf-8"))
    imported = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imported.add(node.module.split(".")[0])
    assert imported - {"__future__"} <= set(sys.stdlib_module_names), imported


def test_the_scenarios_are_baseline_and_adoption_and_the_constants_are_baselines():
    assert list(scenarios.SCENARIOS) == ["baseline", "adoption"]
    rates = BASELINE.arm_rates
    old = {
        "NOTIFICATION_OPEN_RATE": rates[PUSH]["notification_open"],
        "APP_UNINSTALL_RATE": rates[PUSH]["app_uninstall"],
        "WRAPPED_VIEW_RATE": rates[traffic.WRAPPED_KEY]["wrapped_view"],
        "SHARE_RATE_OF_VIEWERS": rates[traffic.WRAPPED_KEY]["share"],
        "BADGE_TAP_RATE": rates[traffic.BADGES_KEY]["badge_tap"],
        "ONBOARDING_COMPLETE_RATE": rates[ONBOARDING]["onboarding_complete"],
        "FIRST_PLAY_RATE": rates[ONBOARDING]["first_play"],
        "SUBSCRIBE_RATE": rates[traffic.UPSELL_KEY]["subscribe"],
    }
    for name, value in old.items():
        constant = getattr(traffic, name)
        assert type(constant) is dict and list(constant.items()) == list(
            value.items()
        ), name
    assert (
        traffic.PLAYER_VISIT_RATE,
        traffic.SEARCH_VISIT_RATE,
        traffic.PROFILE_VISIT_RATE,
        traffic.PAYMENTS_VISIT_RATE,
        traffic.SUBSCRIPTION_PRICE,
    ) == (0.75, 0.35, 0.50, 0.30, 9.99)
    assert {
        key: [(v, 50) for v in variants] for key, variants in traffic.VARIANTS.items()
    } == {key: list(arms) for key, arms in BASELINE.allocations.items()}
    assert dict(scenarios.ARM_METRICS) == traffic.PRIMARY_METRIC
    assert scenarios.FLAG_KEYS == traffic.FLAG_KEYS

    def values(walk: object) -> list:
        return [
            (f.name, dict(v) if hasattr(v, "items") else v)
            for f in dataclasses.fields(walk)
            for v in [getattr(walk, f.name)]
        ]

    assert values(traffic.Walk.from_scenario(BASELINE)) == values(
        traffic.Walk.current()
    )
    assert BASELINE.rhythm == Rhythm() and BASELINE.adoption is None
    assert dataclasses.replace(
        ADOPTION, name="baseline", summary="", adoption=None
    ) == (dataclasses.replace(BASELINE, summary=""))


def test_baseline_is_the_seeds_catalogue():
    """The rates, allocations, flags, exclusion group, holdout and history volume are
    the seed's, and every experiment splits by the hash (none is a bandit)."""
    from backend.scripts import seed_streampulse as seed
    from backend.tests.unit.scripts.demo_golden import NAMESPACE, _RecordingSession

    assert {
        k: {e: dict(t) for e, t in v.items()} for k, v in BASELINE.arm_rates.items()
    } == (seed.RATES)
    allocations = {
        spec["key"]: tuple(
            (v["name"], v["traffic_allocation"]) for v in spec["variants"]
        )
        for spec in seed.EXPERIMENTS
    }
    assert dict(BASELINE.allocations) == allocations
    assert BASELINE.exclusion_group == tuple(
        spec["key"] for spec in seed.EXPERIMENTS if spec["meg"]
    )
    admin = SimpleNamespace(id=uuid.uuid5(NAMESPACE, "streampulse-journey:admin"))
    session = _RecordingSession("streampulse-journey")
    group = seed.seed_mutual_exclusion_group(session, admin)
    assert BASELINE.exclusion_traffic_allocation == group.traffic_allocation
    group.id = uuid.uuid5(NAMESPACE, "streampulse-journey:group")
    experiments = seed.seed_experiments(
        _RecordingSession("streampulse-journey"), admin, group
    )
    assert {e.optimization_type for e in experiments.values()} == {"fixed"}
    assert (BASELINE.holdout_salt, BASELINE.holdout_percentage) == (
        seed.DEMO_HOLDOUT_SALT,
        seed.HOLDOUT_PERCENTAGE,
    )
    assert (BASELINE.history_devices, BASELINE.history_days) == (
        seed.DEFAULT_HISTORY_USERS,
        seed.HISTORY_DAYS,
    )
    flags = {spec["key"]: spec for spec in seed.FLAGS}
    assert tuple(flags) == traffic.FLAG_KEYS
    for key, spec in flags.items():
        assert BASELINE.flag_rollouts[key] == spec["rollout_percentage"], key
        groups = (spec["targeting_rules"] or {}).get("groups", [])
        assert len(groups) <= 1 and all(g["logical_operator"] == "AND" for g in groups)
        conditions = tuple(
            (c["attribute"], c["operator"], c["value"])
            for g in groups
            for c in g["conditions"]
        )
        assert BASELINE.flag_rules.get(key, ()) == conditions, key


@pytest.mark.parametrize(
    "change,needle",
    [
        (
            {
                "arm_rates": {
                    **BASELINE.arm_rates,
                    PUSH: {
                        "notification_open": {"daily": 1.2, "three_weekly": 0.2},
                        "app_uninstall": BASELINE.arm_rates[PUSH]["app_uninstall"],
                    },
                }
            },
            "outside [0, 1]",
        ),
        ({"search_visit": -0.1}, "outside [0, 1]"),
        (
            {
                "arm_rates": {
                    **BASELINE.arm_rates,
                    traffic.UPSELL_KEY: {"subscribe": {"control": 0.1, "modal": 0.2}},
                }
            },
            "has no arm",
        ),
        (
            {
                "arm_rates": {
                    **BASELINE.arm_rates,
                    traffic.UPSELL_KEY: {"subscribe": {"control": 0.1}},
                }
            },
            "no subscribe rate for",
        ),
        (
            {
                "allocations": {
                    **BASELINE.allocations,
                    PUSH: (("daily", 60), ("three_weekly", 50)),
                }
            },
            "add up to 110",
        ),
        (
            {"exclusion_group": (traffic.WRAPPED_KEY, "streampulse_nope")},
            "exclusion group",
        ),
        ({"exclusion_traffic_allocation": 1.5}, "traffic allocation"),
        ({"holdout_percentage": 101}, "holdout"),
        (
            {"flag_rules": {traffic.PLAYER_FLAG: (("employee", "contains", True),)}},
            "operator",
        ),
        (
            {"flag_rollouts": {**BASELINE.flag_rollouts, traffic.PLAYER_FLAG: 101}},
            "0-100",
        ),
    ],
)
def test_a_scenario_that_plants_an_impossible_value_is_refused(change, needle):
    with pytest.raises(
        ValueError, match=needle.replace("[", r"\[").replace("]", r"\]")
    ):
        dataclasses.replace(BASELINE, **change)


@pytest.mark.parametrize(
    "kwargs,needle",
    [
        ({"knots": ((0, 0.0), (1, 0.5), (2, 0.4))}, "shares rise"),
        ({"knots": ((0, 0.0), (1, 0.5), (1, 0.6))}, "days rise"),
        ({"knots": ((1, 0.0), (2, 0.5))}, "start at"),
        ({"knots": ((0, 0.0), (1, 1.2))}, "at most 1"),
        ({"previous": "3.2.1"}, "different previous"),
        ({"release": -1}, "at or after"),
    ],
)
def test_an_adoption_curve_that_is_not_a_rising_share_is_refused(kwargs, needle):
    with pytest.raises(ValueError, match=needle):
        dataclasses.replace(scenarios.ADOPTION_3_2_1, **kwargs)


def test_the_adoption_curve_reads_its_knots_both_ways():
    curve = scenarios.ADOPTION_3_2_1
    assert curve.share(0) == 0.0 and curve.share(7) == 0.70 and curve.share(14) == 0.85
    assert curve.share(10.5) == pytest.approx(0.775)
    assert curve.share(1000) == 0.99
    assert curve.lag(0.0) == 0.0 and curve.lag(0.85) == 14.0
    assert curve.lag(0.775) == pytest.approx(10.5)
    assert curve.lag(0.99) is None and curve.lag(0.999) is None
    for draw in (0.003, 0.2, 0.61, 0.9):
        assert curve.share(curve.lag(draw)) == pytest.approx(draw)


# ---------------------------------------------------------------------------
# Arrivals
# ---------------------------------------------------------------------------


def _per_hour(arrivals: list[int], start: int, hours: int) -> list[int]:
    counts = Counter((at - start) // 3600 for at in arrivals)
    return [counts.get(hour, 0) for hour in range(hours)]


def test_the_plan_calendar_starts_on_a_monday_and_every_arrival_is_inside_it():
    start = int(traffic.PLAN_DAY0.timestamp())
    assert traffic.PLAN_DAY0.weekday() == 0
    assert (
        traffic._rhythm.weekday_of(start) == 0 and traffic._rhythm.hour_of(start) == 0
    )
    arrivals = traffic.history_arrivals(BASELINE, 1, 7)
    assert arrivals == sorted(arrivals)
    assert start <= arrivals[0] and arrivals[-1] < start + 7 * DAY


def test_arrivals_per_hour_over_7_days_are_pinned():
    start = int(traffic.PLAN_DAY0.timestamp())
    arrivals = traffic.history_arrivals(BASELINE, 1, 7)
    counts = _per_hour(arrivals, start, 7 * 24)
    digest = hashlib.sha256(",".join(map(str, counts)).encode()).hexdigest()
    assert (len(arrivals), digest) == (ARRIVALS_SEED_1, ARRIVALS_PER_HOUR_SHA256), (
        f"{len(arrivals)} arrivals, per-hour digest {digest}; the first day: {counts[:24]}"
    )
    assert traffic.history_arrivals(BASELINE, 2, 7) != arrivals


#: Weekdays 1.1, Saturday 0.7, Sunday 0.8; flat hours.
WEEKLY = Rhythm(weekdays=(1.1, 1.1, 1.1, 1.1, 1.1, 0.7, 0.8))


def test_saturdays_bring_the_configured_share_of_a_weekday():
    start = int(traffic.PLAN_DAY0.timestamp())
    # 0.05 devices a second over eight weeks: about 24,000 Saturday arrivals.
    scenario = dataclasses.replace(
        BASELINE, rhythm=WEEKLY, history_devices=30240, history_days=7
    )
    arrivals = traffic.history_arrivals(scenario, 1, 56)
    per_day = Counter((at - start) // DAY for at in arrivals)
    saturdays = [per_day[d] for d in range(56) if d % 7 == 5]
    weekdays = [per_day[d] for d in range(56) if d % 7 < 5]
    ratio = (sum(saturdays) / len(saturdays)) / (sum(weekdays) / len(weekdays))
    assert ratio == pytest.approx(0.7 / 1.1, rel=0.03), (
        f"Saturday/weekday {ratio:.3f}, configured {0.7 / 1.1:.3f}"
    )


def test_a_burst_multiplies_its_window_by_its_multiplier():
    start = int(traffic.PLAN_DAY0.timestamp())
    # Day 9 (a Wednesday) 10:00-14:00 at three times the rate; day 2 is the Wednesday before.
    burst = (9 * DAY + 10 * 3600, 9 * DAY + 14 * 3600, 3.0)
    rhythm = Rhythm(weekdays=WEEKLY.weekdays, bursts=(burst,))
    scenario = dataclasses.replace(
        BASELINE, rhythm=rhythm, history_devices=120960, history_days=7
    )
    arrivals = traffic.history_arrivals(scenario, 1, 14)
    in_burst = sum(start + burst[0] <= at < start + burst[1] for at in arrivals)
    week_before = sum(
        start + burst[0] - 7 * DAY <= at < start + burst[1] - 7 * DAY for at in arrivals
    )
    assert in_burst / week_before == pytest.approx(3.0, rel=0.08), (
        in_burst,
        week_before,
    )


# ---------------------------------------------------------------------------
# The plan: determinism, format, holdout, arms and the exclusion group
# ---------------------------------------------------------------------------


def test_a_plan_built_twice_or_with_its_devices_in_reverse_order_is_byte_identical():
    first = sj.plan_text()
    assert sj.first_difference(first, sj.plan_text()) is None
    reverse = sj.plan_text(order=lambda numbers: reversed(numbers))
    assert sj.first_difference(first, reverse) is None
    assert sj.first_difference(first, sj.plan_text(seed=2)) is not None


def test_plans_made_at_two_times_differ_only_in_when_they_were_made():
    one = sj.plan_text(made_at=datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc))
    two = sj.plan_text(
        made_at=datetime(2027, 6, 3, 1, 2, 3, 456789, tzinfo=timezone.utc)
    )
    head_one, rest_one = one.split("\n", 1)
    head_two, rest_two = two.split("\n", 1)
    assert json.loads(head_one)["generated_at"] == "2026-11-29T16:00:00+00:00"
    assert json.loads(head_two)["generated_at"] == "2027-06-03T01:02:03+00:00"
    assert {**json.loads(head_one), "generated_at": None} == {
        **json.loads(head_two),
        "generated_at": None,
    }
    assert sj.first_difference(rest_one, rest_two) is None


def test_the_plan_at_seed_1_is_pinned(plan_1):
    assert plan_1[0] == {
        "v": 1,
        "kind": "start",
        "app": "streampulse",
        "scenario": "baseline",
        "seed": 1,
        "generated_at": "2026-11-29T16:00:00+00:00",
        "day0": "2026-01-05",
        "days": 7,
    }
    assert plan_1[-1]["counts"] == END_SEED_1
    assert sj.plan_arm_rates(plan_1) == ARMS_SEED_1
    names = Counter((r["exp"], r["name"]) for r in plan_1 if r["kind"] == "event")
    assert dict(names) == NAMES_SEED_1


def test_every_rule_of_the_plan_format_holds_on_the_whole_baseline_plan(plan_1):
    assert sj.plan_problems(plan_1) == []
    stop = (traffic.PLAN_DAY0 + timedelta(days=7)).strftime(sj.PLAN_TIME)
    assert max(r["at"] for r in plan_1 if "at" in r) < stop


def test_each_devices_lines_are_in_time_order_and_its_assigns_open_its_session(plan_1):
    by_user: dict[str, list[dict]] = {}
    for record in plan_1[1:-1]:
        by_user.setdefault(record["user"], []).append(record)
    for user, records in by_user.items():
        times = [r["at"] for r in records]
        assert times == sorted(times), user
        assigns = [r for r in records if r["kind"] == "assign"]
        assert assigns and records[: len(assigns)] == assigns, user
        assert {r["at"] for r in assigns} == {records[0]["at"]}, user


def test_no_plan_device_is_held_out_and_every_held_out_arrival_is_left_out(plan_1):
    users = list(dict.fromkeys(r["user"] for r in plan_1 if r["kind"] == "assign"))
    held = BASELINE.holdout_salt, BASELINE.holdout_percentage
    assert not [u for u in users if sj.holdout.held_out(u, *held)]
    arrivals = traffic.history_arrivals(BASELINE, 1, 7)
    candidates = [
        traffic.journey_device_id("h", 1, n) for n in range(1, len(arrivals) + 1)
    ]
    out = [u for u in candidates if sj.holdout.held_out(u, *held)]
    assert 0 < len(out) < 0.05 * len(candidates)
    planned = set(users)
    late = [u for u in candidates if u not in out and u not in planned]
    # Only sessions that would run past day 7 are left out besides the held-out devices.
    assert len(late) < 5, late
    assert users == [u for u in candidates if u not in out and u not in late]
    assert users[0] == "streampulse-h1-000001"


def test_every_arm_is_the_documented_hash_and_every_assign_carries_the_devices_context(
    plan_1,
):
    for record in plan_1:
        if record["kind"] != "assign":
            continue
        arms = BASELINE.allocations[record["exp"]]
        assert record["variant"] == sj.hashing.variant_for(
            record["user"], record["exp"], arms
        )
        assert record["context"]["device_id"] == record["user"]
        assert set(record["context"]) == {
            "app_version",
            "device_id",
            "device_model",
            "employee",
            "os",
            "os_version",
            "region",
            "tier",
        }


def test_each_profile_assign_is_the_exclusion_groups_choice_and_no_device_has_both(
    plan_1,
):
    profile = {traffic.WRAPPED_KEY, traffic.BADGES_KEY}
    ids = sj.GROUP["experiments"]
    joined: dict[str, set[str]] = {}
    for record in plan_1:
        if record["kind"] == "assign" and record["exp"] in profile:
            joined.setdefault(record["user"], set()).add(record["exp"])
    users = {r["user"] for r in plan_1 if r["kind"] == "assign"}
    assert joined and all(len(keys) == 1 for keys in joined.values())
    for user in users:
        chosen = sj.exclusion.choose(user, sj.GROUP["id"], 1.0, list(ids.values()))
        assert joined.get(user) == {k for k, v in ids.items() if v == chosen}, user
    events = {(r["user"], r["exp"]) for r in plan_1 if r["kind"] == "event"}
    assert {(u, e) for u, e in events if e in profile} <= {
        (u, k) for u, keys in joined.items() for k in keys
    }


def test_another_stacks_exclusion_group_leaves_every_onboarding_and_push_line_as_it_was(
    plan_1,
):
    other = sj.plan_lines(sj.plan_text(group_data=sj.OTHER_GROUP))

    def lines(records: list[dict], keys: tuple[str, ...]) -> list[str]:
        return [traffic.plan_line(r) for r in records if r.get("exp") in keys]

    for keys in ((ONBOARDING,), (PUSH,)):
        assert lines(plan_1, keys) == lines(other, keys), keys
    # The profile screen is what the group decides, so its lines do move.
    profile = (traffic.WRAPPED_KEY, traffic.BADGES_KEY)
    assert lines(plan_1, profile) != lines(other, profile)


def test_the_adoption_curve_moves_devices_to_3_2_1_day_by_day_and_changes_nothing_else():
    adoption = sj.plan_lines(sj.plan_text(scenario=ADOPTION, days=15))
    baseline = sj.plan_lines(sj.plan_text(days=15))
    start = int(traffic.PLAN_DAY0.timestamp())
    first: dict[str, dict] = {}
    for record in adoption:
        if record["kind"] == "assign":
            first.setdefault(record["user"], record)
    per_day: list[list[int]] = [[0, 0] for _ in range(15)]
    for record in first.values():
        at = datetime.strptime(record["at"], sj.PLAN_TIME).replace(tzinfo=timezone.utc)
        day = (int(at.timestamp()) - start) // DAY
        per_day[day][0] += 1
        per_day[day][1] += record["context"]["app_version"] == "3.2.1"
    assert [tuple(d) for d in per_day] == ADOPTION_PER_DAY_SEED_1
    # Before its upgrade a device that drew 3.2.1 runs 3.2.0, so day 0 is 3.1.0 and
    # 3.2.0 but for the devices that upgraded that day.
    day0 = Counter(
        r["context"]["app_version"] for r in first.values() if r["at"] < "2026-01-06"
    )
    assert set(day0) == {"3.1.0", "3.2.0", "3.2.1"} and day0["3.2.1"] == 1
    assert len(adoption) == len(baseline)
    for one, two in zip(adoption, baseline):
        if one["kind"] == "assign":
            assert {**one["context"], "app_version": None} == {
                **two["context"],
                "app_version": None,
            }
            assert {**one, "context": None} == {**two, "context": None}
        elif one["kind"] == "start":
            assert {**one, "scenario": None} == {**two, "scenario": None}
        else:
            assert one == two
    versions = Counter(
        r["context"]["app_version"] for r in baseline if r["kind"] == "assign"
    )
    assert set(versions) == {"3.1.0", "3.2.0", "3.2.1"}


def test_the_planted_push_difference_is_recovered_at_the_pinned_rate_over_200_seeds():
    """Seeds 1-200: the reference interval for three_weekly minus daily covers the
    planted difference in exactly COVERING_SEEDS seeds, inside the exact binomial 99.9%
    band for a 95% interval."""
    rates = BASELINE.arm_rates[PUSH]["notification_open"]
    planted = rates["three_weekly"] - rates["daily"]
    group = sj.group()
    covered = 0
    for seed in range(1, 201):
        arms: dict[str, str] = {}
        opened: set[str] = set()
        for record in traffic.plan_records(BASELINE, seed, 7, sj.MADE_AT, group):
            if record.get("exp") != PUSH:
                continue
            if record["kind"] == "assign":
                arms[record["user"]] = record["variant"]
            elif record["name"] == "notification_open":
                opened.add(record["user"])
        control = [float(u in opened) for u, v in arms.items() if v == "daily"]
        treatment = [float(u in opened) for u, v in arms.items() if v == "three_weekly"]
        low, high = sj.reference.welch(control, treatment, 0.95).absolute_difference_ci
        covered += low <= planted <= high
    assert COVERAGE_BAND[0] <= COVERING_SEEDS <= COVERAGE_BAND[1]
    assert covered == COVERING_SEEDS, (
        f"{covered} of 200 seeds cover {planted:.2f}, pinned {COVERING_SEEDS}"
    )


def test_every_body_a_session_can_send_has_a_slot_on_its_clock():
    walk = traffic.Walk.from_scenario(BASELINE)
    every_on = {
        key: {"enabled": True, "reason": "rollout"} for key in traffic.FLAG_KEYS
    }
    seen: set[tuple] = set()
    for n in range(3000):
        device_id = traffic.journey_device_id("h", 9, n)
        rng = traffic.random.Random(device_id)
        device = traffic.random_device(rng, device_id)
        answers = {
            key: {
                "variant_name": arms[n % 2][0],
                "assigned": True,
                "reason": "assigned",
                "configuration": {},
            }
            for key, arms in BASELINE.allocations.items()
        }
        plan = traffic.simulate_session(rng, device, every_on, answers, walk=walk)
        slots = traffic.body_slots(plan.events)
        assert slots == sorted(set(slots)), slots
        seen.update(traffic.SESSION_SLOTS[s] for s in slots)
    assert seen == set(traffic.SESSION_SLOTS)
    with pytest.raises(ValueError, match="no slot"):
        traffic.body_slots(
            [
                {"event_name": "share", "metadata": {}},
                {"event_name": "first_play", "metadata": {}},
            ]
        )


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


def _plan_argv(tmp_path, *extra: str, group: object = sj.GROUP) -> list[str]:
    argv = [
        "--scenario",
        "baseline",
        "--seed",
        "1",
        "--backfill-days",
        "7",
        "--plan-out",
        str(tmp_path / "plan.jsonl"),
    ]
    if group is not None:
        argv += [
            "--exclusion-group",
            str(sj.write_group(tmp_path / "group.json", group)),
        ]
    return argv + list(extra)


def test_a_plan_is_written_from_the_command_line_and_sends_nothing(
    tmp_path, monkeypatch
):
    def no_key(*args):
        raise AssertionError("a history plan reads no API key")

    monkeypatch.setattr(traffic, "read_api_key_file", no_key)
    code, printed, err, api = sj.run(_plan_argv(tmp_path))
    assert code == 0, err
    assert api.made_with == [] and api.calls == []
    head, rest = (tmp_path / "plan.jsonl").read_text(encoding="utf-8").split("\n", 1)
    assert json.loads(head)["generated_at"] == "2026-03-02T09:00:00+00:00"
    assert sj.first_difference(rest, sj.plan_text().split("\n", 1)[1]) is None
    assert "11564 assignments" in printed


@pytest.mark.parametrize(
    "extra,group,needle",
    [
        ([], None, "needs --exclusion-group"),
        (
            [],
            {**sj.GROUP, "experiments": {traffic.WRAPPED_KEY: "x"}},
            "the group's active experiments only",
        ),
        (
            [],
            {
                **sj.GROUP,
                "experiments": {**sj.GROUP["experiments"], traffic.PUSH_KEY: "y"},
            },
            "the group's active experiments only",
        ),
        ([], {**sj.GROUP, "traffic_allocation": 0.5}, "traffic_allocation is 0.5"),
        ([], {**sj.GROUP, "name": "streampulse-profile"}, "is not one object"),
        ([], {**sj.GROUP, "id": 7}, "is not one object"),
        ([], {**sj.GROUP, "traffic_allocation": True}, "is not one object"),
        ([], [sj.GROUP], "is not one object"),
        (
            [],
            {
                **sj.GROUP,
                "experiments": {traffic.WRAPPED_KEY: "z", traffic.BADGES_KEY: "z"},
            },
            "one id",
        ),
        (["--rate", "2"], sj.GROUP, "--rate"),
        (["--max-ticks", "5"], sj.GROUP, "--max-ticks"),
        (["--ledger", "L"], sj.GROUP, "--ledger"),
        (["--clock-speed", "2"], sj.GROUP, "--clock-speed"),
        (["--duration", "5"], sj.GROUP, "--duration"),
        (["--devices", "5"], sj.GROUP, "--devices"),
        (["--incident", "android12"], sj.GROUP, "--incident"),
    ],
)
def test_a_plan_with_a_missing_wrong_or_live_only_option_is_refused(
    extra, group, needle, tmp_path
):
    argv = _plan_argv(
        tmp_path, *[str(tmp_path / a) if a == "L" else a for a in extra], group=group
    )
    code, _, err, api = sj.run(argv)
    assert code == 2 and needle in err, err
    assert not (tmp_path / "plan.jsonl").exists() and api.made_with == []


@pytest.mark.parametrize(
    "argv,needle",
    [
        (["--backfill-days", "7"], "go together"),
        (["--plan-out", "P"], "go together"),
        (["--backfill-days", "0", "--plan-out", "P"], "at least 1"),
    ],
)
def test_a_plan_without_both_its_options_is_refused(argv, needle, tmp_path):
    code, _, err, _ = sj.run(
        ["--scenario", "baseline", "--seed", "1"]
        + [str(tmp_path / a) if a == "P" else a for a in argv]
    )
    assert code == 2 and needle in err, err


def test_an_unreadable_exclusion_group_file_is_refused_naming_it(tmp_path):
    argv = _plan_argv(tmp_path, group=None) + [
        "--exclusion-group",
        str(tmp_path / "absent.json"),
    ]
    code, _, err, _ = sj.run(argv)
    assert code == 2 and str(tmp_path / "absent.json") in err, err
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    argv = _plan_argv(tmp_path, group=None) + [
        "--exclusion-group",
        str(tmp_path / "bad.json"),
    ]
    code, _, err, _ = sj.run(argv)
    assert code == 2 and "is not JSON" in err, err


def test_a_plan_without_the_ground_truth_library_is_refused_naming_its_path(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(traffic, "GROUND_TRUTH_ROOT", tmp_path / "nowhere")
    code, _, err, _ = sj.run(_plan_argv(tmp_path))
    assert code == 2 and str(tmp_path / "nowhere" / "ground_truth") in err, err
    assert not (tmp_path / "plan.jsonl").exists()


# ---------------------------------------------------------------------------
# What a run imports
# ---------------------------------------------------------------------------

IMPORTS = r"""
import importlib.util, io, json, sys
repo, mode = sys.argv[1], sys.argv[2]

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, repo + path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

shoplab = load("imports_probe_shoplab_traffic", "/demo/shoplab/simulator/traffic.py")
traffic = load("imports_probe_streampulse_traffic", "/demo/streampulse/simulator/traffic.py")

class Api:
    def assign(self, key, user, context):
        return {"variant_name": next(iter(traffic.VARIANTS[key])), "assigned": True, "reason": "assigned"}
    def evaluate_flag(self, key, user, context):
        return {"enabled": True, "reason": "rollout"}
    def batch(self, events):
        return {"success_count": len(events), "failure_count": 0}

common = ["--api-url", "http://127.0.0.1:58359", "--api-key", "journey-placeholder-key"]
if mode == "default":
    argv = common + ["--seed", "1", "--max-ticks", "3", "--rate", "1000", "--no-probe"]
elif mode == "journey":
    argv = common + ["--scenario", "adoption", "--seed", "1", "--max-ticks", "3"]
else:
    argv = ["--scenario", "baseline", "--seed", "1", "--backfill-days", "1", "--plan-out", sys.argv[3], "--exclusion-group", sys.argv[4]]
code = traffic.main(argv, client_factory=lambda *a, **k: Api(), sleep=lambda s: None, out=io.StringIO())
tests = sorted(
    name for name, module in sys.modules.items()
    if (getattr(module, "__file__", None) or "").startswith(repo + "/tests/")
)
files = {n: sys.modules[n].__file__[len(repo):] for n in ("streampulse_scenarios", "streampulse_rhythm", "shoplab_scenarios", "shoplab_rhythm") if n in sys.modules}
print("IMPORTS " + json.dumps({"code": code, "tests": tests, "bare": [n for n in ("scenarios", "rhythm") if n in sys.modules],
      "files": files, "scenarios": list(traffic._scenarios.SCENARIOS)}))
"""


def _imports(mode: str, *extra: str) -> dict:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            IMPORTS,
            str(sj.REPO_ROOT.resolve()),
            mode,
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("IMPORTS ")]
    assert result.returncode == 0 and len(lines) == 1, (
        result.stdout[-2000:] + result.stderr[-2000:]
    )
    return json.loads(lines[0][len("IMPORTS ") :])


SIBLINGS = {
    "streampulse_scenarios": "/demo/streampulse/simulator/scenarios.py",
    "streampulse_rhythm": "/demo/streampulse/simulator/rhythm.py",
    "shoplab_scenarios": "/demo/shoplab/simulator/scenarios.py",
    "shoplab_rhythm": "/demo/shoplab/simulator/rhythm.py",
}


def test_beside_shoplabs_generator_a_default_or_journey_run_imports_nothing_from_tests_and_no_bare_sibling():
    for mode in ("default", "journey"):
        seen = _imports(mode)
        assert seen["code"] == 0, (mode, seen)
        assert seen["tests"] == [], (mode, seen)
        assert seen["bare"] == [] and seen["files"] == SIBLINGS, (mode, seen)
        assert seen["scenarios"] == ["baseline", "adoption"], (mode, seen)


def test_a_plan_run_imports_the_ground_truth_library(tmp_path):
    """The positive control for the test above: the probe does see a module of tests/."""
    group = sj.write_group(tmp_path / "group.json")
    seen = _imports("plan", str(tmp_path / "plan.jsonl"), str(group))
    assert seen["code"] == 0
    assert {
        "ground_truth.exclusion",
        "ground_truth.hashing",
        "ground_truth.holdout",
        "ground_truth.ledger",
    } <= set(seen["tests"])
    assert seen["bare"] == []
