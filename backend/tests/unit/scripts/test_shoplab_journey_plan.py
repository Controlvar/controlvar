"""The ShopLab traffic generator's scenarios, rhythm and history plans.

``demo/shoplab/simulator/scenarios.py`` states what a journey run plants, ``rhythm.py``
when its visitors arrive, and ``traffic.py --scenario NAME --backfill-days N --plan-out
FILE`` writes a history plan: visitors on a fixed calendar whose day 0 is a Monday, each
walking the same funnel as live traffic, each arm the documented assignment hash's.
These tests hold the plan to its format, to the seed's catalogue, to its own
determinism and to the effect it plants. Nothing here reaches a network or a database.
"""

from __future__ import annotations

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

from backend.tests.unit.scripts import shoplab_journey as sj

pytestmark = [pytest.mark.unit]

traffic = sj.traffic
BASELINE = sj.BASELINE
Rhythm = traffic._rhythm.Rhythm
DAY = 86400

#: Arrivals of the baseline plan at seed 1 over 14 days: the total, and the sha256 of
#: the per-hour counts (336 of them, comma-joined).
ARRIVALS_SEED_1 = 3945
ARRIVALS_PER_HOUR_SHA256 = (
    "8fee1d507495c676589a18d2046064b60279d55c677e7c18b4ca4c370ecc43fa"
)
#: The baseline plan at seed 1 over 14 days: per arm (assigned users, users with the
#: arm's primary-metric event), per experiment and event name the event lines, and the
#: end counts.
ARMS_SEED_1 = {
    ("shoplab_checkout_flow", "one_page"): (259, 171),
    ("shoplab_checkout_flow", "standard"): (248, 150),
    ("shoplab_hero_banner", "control"): (1888, 209),
    ("shoplab_hero_banner", "video_hero"): (1973, 302),
    ("shoplab_pdp_buy_button", "control"): (925, 70),
    ("shoplab_pdp_buy_button", "green_add"): (972, 114),
    ("shoplab_pdp_buy_button", "green_buy_now"): (971, 99),
    ("shoplab_pdp_buy_button", "orange_buy_now"): (993, 94),
    ("shoplab_plp_sort", "ml_personalized"): (1231, 354),
    ("shoplab_plp_sort", "price_low_high"): (1260, 232),
    ("shoplab_plp_sort", "relevance"): (1370, 328),
}
NAMES_PER_EXPERIMENT_SEED_1 = {
    "page_view": 11324,
    "hero_cta_click": 511,
    "product_click": 914,
    "add_to_cart": 377,
    "begin_checkout": 507,
    "purchase": 321,
}
CHECKOUT_NAMES_SEED_1 = {"page_view": 507, "begin_checkout": 507, "purchase": 321}
END_SEED_1 = {"assign": 12090, "event": 43197, "history_only": 0}
#: Seeds 1-200 of the baseline plan whose 95% interval for checkout's one_page minus
#: standard (``ground_truth.reference.welch`` on each assigned user's purchase, 1 or 0)
#: covers the planted difference. The exact binomial 99.9% band for n 200, p 0.95 is
#: 179-198: P(X < 179) = 0.00048 and P(X > 198) = 0.00040.
COVERING_SEEDS = 186
COVERAGE_BAND = (179, 198)


@pytest.fixture(scope="module")
def plan_1() -> list[dict]:
    return sj.plan_lines(sj.plan_text())


# ---------------------------------------------------------------------------
# Scenarios and the rhythm
# ---------------------------------------------------------------------------


def test_the_scenarios_are_baseline_and_checkout_returning_and_the_constants_are_baselines():
    assert list(traffic._scenarios.SCENARIOS) == [
        "baseline",
        "checkout-returning",
        "landing-newsletter",
    ]
    rates = BASELINE.arm_rates
    old = {
        "HERO_CTA_RATE": dict(rates[traffic.HERO_KEY]),
        "PLP_CLICK_RATE": dict(rates[traffic.PLP_KEY]),
        "PDP_ADD_RATE": dict(rates[traffic.PDP_KEY]),
        "CHECKOUT_PURCHASE_RATE": dict(rates[traffic.CHECKOUT_KEY]),
        "SEARCH_CLICK_RATE": dict(BASELINE.search_click),
        "VARIANTS": {key: dict(arms) for key, arms in BASELINE.allocations.items()},
    }
    for name, value in old.items():
        constant = getattr(traffic, name)
        assert type(constant) is dict and list(constant.items()) == list(
            value.items()
        ), name
    assert list(traffic.VARIANTS) == list(traffic.EXPERIMENT_KEYS)
    assert traffic.HERO_PURCHASE_AFTER_CLICK == BASELINE.hero_purchase_after_click
    assert traffic.ADD_TO_CART_AFTER_CLICK == BASELINE.add_to_cart_after_click
    assert traffic.DIRECT_PDP_RATE == BASELINE.direct_pdp
    assert traffic.ORDER_VALUE_MEDIAN == BASELINE.order_value_median
    assert traffic.ORDER_VALUE_SIGMA == BASELINE.order_value_sigma
    assert tuple(BASELINE.flag_rollouts) == traffic.FLAG_KEYS
    assert BASELINE.rhythm == Rhythm()


def test_a_scenarios_funnel_at_baseline_is_the_default_walks_funnel_exactly():
    funnel = traffic.Funnel.from_scenario(BASELINE)
    assert funnel == traffic.DEFAULT_FUNNEL
    for name in ("boost_click", "boost_noclick", "add_norm", "hero_quick_checkout"):
        assert repr(getattr(funnel, name)) == repr(
            getattr(traffic, "_" + name.upper())
        ), name
    assert [p.purchase_shift for p in funnel.personas] == [
        p.purchase_shift for p in traffic.PERSONAS
    ]


def _seeded_flags() -> dict:
    from backend.scripts import seed_shoplab

    class Session:
        def __init__(self) -> None:
            self.added: list = []

        def query(self, *args):
            return self

        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return None

        def add(self, obj) -> None:
            self.added.append(obj)

        def add_all(self, objs) -> None:
            self.added.extend(objs)

        def flush(self) -> None:
            pass

        def commit(self) -> None:
            pass

    session = Session()
    flags = seed_shoplab.seed_feature_flags(session, SimpleNamespace(id=uuid.uuid4()))
    return {key: flag.rollout_percentage for key, flag in flags.items()}


def test_baseline_is_the_seeds_catalogue():
    """The rates and allocations, the order value, the flags' rollout and the history
    volume are the seed's; the holdout is the demo holdout StreamPulse's seed makes."""
    from backend.scripts import seed_shoplab, seed_streampulse

    rates = seed_shoplab.RATES
    allocations = {
        spec["key"]: tuple(
            (v["name"], v["traffic_allocation"]) for v in spec["variants"]
        )
        for spec in seed_shoplab.EXPERIMENTS
    }
    assert dict(BASELINE.allocations) == allocations
    metrics = traffic._scenarios.ARM_METRICS
    for key, table in BASELINE.arm_rates.items():
        assert dict(table) == rates[key][metrics[key]], key
    assert (
        BASELINE.hero_purchase_after_click
        == rates[traffic.HERO_KEY]["purchase_after_click"]
    )
    assert (
        BASELINE.add_to_cart_after_click
        == rates[traffic.PLP_KEY]["add_to_cart_after_click"]
    )
    assert (BASELINE.order_value_median, BASELINE.order_value_sigma) == (
        seed_shoplab.ORDER_VALUE_MEDIAN,
        seed_shoplab.ORDER_VALUE_SIGMA,
    )
    assert (BASELINE.history_visitors, BASELINE.history_days) == (
        seed_shoplab.DEFAULT_HISTORY_USERS,
        seed_shoplab.HISTORY_DAYS,
    )
    assert dict(BASELINE.flag_rollouts) == _seeded_flags()
    assert (BASELINE.holdout_salt, BASELINE.holdout_percentage) == (
        seed_streampulse.DEMO_HOLDOUT_SALT,
        seed_streampulse.HOLDOUT_PERCENTAGE,
    )
    bandits = [
        spec["key"]
        for spec in seed_shoplab.EXPERIMENTS
        if spec["optimization_type"] != "fixed"
    ]
    assert list(traffic.BANDIT_KEYS) == bandits


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"hero_purchase_after_click": 1.2}, "outside [0, 1]"),
        (
            {
                "arm_rates": {
                    **BASELINE.arm_rates,
                    traffic.HERO_KEY: {"control": 0.1, "video_hero": -0.1},
                }
            },
            "outside [0, 1]",
        ),
        (
            {
                "arm_rates": {
                    **BASELINE.arm_rates,
                    traffic.HERO_KEY: {"control": 0.1, "video": 0.2},
                }
            },
            "has no arm",
        ),
        (
            {"arm_rates": {**BASELINE.arm_rates, traffic.HERO_KEY: {"control": 0.1}}},
            "no rate for",
        ),
        (
            {
                "allocations": {
                    **BASELINE.allocations,
                    traffic.HERO_KEY: (("control", 60), ("video_hero", 50)),
                }
            },
            "add up to 110",
        ),
        (
            {"exclusion_group": (traffic.HERO_KEY, traffic.PDP_KEY)},
            "no exclusion group",
        ),
        ({"holdout_percentage": 101}, "holdout"),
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
        ({"hours": (1.0,) * 23}, "24 factors"),
        ({"hours": (2.0,) + (1.0,) * 23}, "average"),
        ({"weekdays": (1.0,) * 6 + (0.5,)}, "average"),
        ({"bursts": ((0, 7200, 2.0), (3600, 9000, 2.0))}, "overlap"),
        ({"bursts": ((3600, 3600, 2.0),)}, "start < end"),
        ({"bursts": ((0, 3600, 0.0),)}, "above 0"),
    ],
)
def test_a_rhythm_that_does_not_average_one_or_overlaps_is_refused(kwargs, needle):
    with pytest.raises(ValueError, match=needle):
        Rhythm(**kwargs)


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
    arrivals = traffic.history_arrivals(BASELINE, 1, 14)
    assert arrivals == sorted(arrivals)
    assert start <= arrivals[0] and arrivals[-1] < start + 14 * DAY
    assert all(isinstance(at, int) for at in arrivals)


def test_arrivals_per_hour_over_14_days_are_pinned():
    start = int(traffic.PLAN_DAY0.timestamp())
    arrivals = traffic.history_arrivals(BASELINE, 1, 14)
    counts = _per_hour(arrivals, start, 14 * 24)
    digest = hashlib.sha256(",".join(map(str, counts)).encode()).hexdigest()
    assert (len(arrivals), digest) == (ARRIVALS_SEED_1, ARRIVALS_PER_HOUR_SHA256), (
        f"{len(arrivals)} arrivals, per-hour digest {digest}; the first day: {counts[:24]}"
    )
    assert traffic.history_arrivals(BASELINE, 2, 14) != arrivals


#: Weekdays 1.1, Saturday 0.7, Sunday 0.8; flat hours.
WEEKLY = Rhythm(weekdays=(1.1, 1.1, 1.1, 1.1, 1.1, 0.7, 0.8))


def test_saturdays_bring_the_configured_share_of_a_weekday():
    start = int(traffic.PLAN_DAY0.timestamp())
    saturday = start + 5 * DAY + 3600
    wednesday = start + 2 * DAY + 3600
    assert WEEKLY.factor(saturday, start) / WEEKLY.factor(
        wednesday, start
    ) == pytest.approx(0.7 / 1.1, abs=1e-12)
    # 0.05 visitors a second over eight weeks: about 24,000 Saturday arrivals.
    scenario = dataclasses.replace(
        BASELINE, rhythm=WEEKLY, history_visitors=60480, history_days=14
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
    assert rhythm.peak() == pytest.approx(1.1 * 3.0)
    scenario = dataclasses.replace(
        BASELINE, rhythm=rhythm, history_visitors=241920, history_days=14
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
# The plan: determinism, format, holdout and arms
# ---------------------------------------------------------------------------


def test_a_plan_built_twice_or_with_its_visitors_in_reverse_order_is_byte_identical():
    first = sj.plan_text()
    assert sj.first_difference(first, sj.plan_text()) is None
    reverse = sj.plan_text(order=lambda numbers: reversed(numbers))
    assert sj.first_difference(first, reverse) is None
    assert sj.first_difference(first, sj.plan_text(seed=2)) is not None


def test_plans_made_at_two_times_differ_only_in_when_they_were_made():
    one = sj.plan_text(made_at=datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc))
    two = sj.plan_text(
        made_at=datetime(2027, 6, 3, 1, 2, 3, 456789, tzinfo=timezone.utc)
    )
    head_one, rest_one = one.split("\n", 1)
    head_two, rest_two = two.split("\n", 1)
    assert json.loads(head_one)["generated_at"] == "2026-11-29T14:00:00+00:00"
    assert json.loads(head_two)["generated_at"] == "2027-06-03T01:02:03+00:00"
    assert {**json.loads(head_one), "generated_at": None} == {
        **json.loads(head_two),
        "generated_at": None,
    }
    assert sj.first_difference(rest_one, rest_two) is None


def test_the_plan_at_seed_1_is_pinned(plan_1):
    start = plan_1[0]
    assert start == {
        "v": 1,
        "kind": "start",
        "app": "shoplab",
        "scenario": "baseline",
        "seed": 1,
        "generated_at": "2026-11-29T14:00:00+00:00",
        "day0": "2026-01-05",
        "days": 14,
    }
    assert plan_1[-1]["counts"] == END_SEED_1
    assert sj.plan_arm_rates(plan_1) == ARMS_SEED_1
    names = Counter((r["exp"], r["name"]) for r in plan_1 if r["kind"] == "event")
    expected = {
        (key, name): count
        for key in (traffic.HERO_KEY, traffic.PLP_KEY, traffic.PDP_KEY)
        for name, count in NAMES_PER_EXPERIMENT_SEED_1.items()
    }
    expected.update(
        {
            (traffic.CHECKOUT_KEY, name): count
            for name, count in CHECKOUT_NAMES_SEED_1.items()
        }
    )
    assert dict(names) == expected


def test_every_rule_of_the_plan_format_holds_on_the_whole_baseline_plan(plan_1):
    assert sj.plan_problems(plan_1) == []


def test_the_plan_rules_find_a_broken_plan(plan_1):
    """The checker above is not vacuous: each defect it is given, it names."""
    first_event = next(i for i, r in enumerate(plan_1) if r["kind"] == "event")
    last_assign = max(i for i, r in enumerate(plan_1) if r["kind"] == "assign")
    assigned_at = datetime.strptime(plan_1[1]["at"], sj.PLAN_TIME)
    broken = [dict(r) for r in plan_1]
    broken[first_event]["at"] = (assigned_at - timedelta(seconds=1)).strftime(
        sj.PLAN_TIME
    )
    broken[last_assign]["at"] = broken[last_assign]["at"].replace("+00:00", "Z")
    broken[2]["extra"] = 1
    broken[3]["at"] = "2026-01-19T00:00:00+00:00"
    broken[-1] = {**broken[-1], "counts": {"assign": 0, "event": 0, "history_only": 0}}
    found = "\n".join(sj.plan_problems(broken))
    for needle in (
        "before its assign",
        "is not YYYY-MM-DD",
        "keys",
        "not before day0 + days",
        "disagree",
    ):
        assert needle in found, (needle, found)
    tuesday = sj.plan_problems(
        [
            {**plan_1[0], "day0": "2026-01-06"},
            {
                **plan_1[-1],
                "counts": dict.fromkeys(("assign", "event", "history_only"), 0),
            },
        ]
    )
    assert tuesday == ["day0 2026-01-06 is not a Monday"]


def test_no_plan_user_is_held_out_and_every_held_out_arrival_is_left_out(plan_1):
    users = list(dict.fromkeys(r["user"] for r in plan_1 if r["kind"] == "assign"))
    assert not [
        u
        for u in users
        if sj.holdout.held_out(u, BASELINE.holdout_salt, BASELINE.holdout_percentage)
    ]
    arrivals = traffic.history_arrivals(BASELINE, 1, 14)
    candidates = [
        traffic.journey_user_id("h", 1, n) for n in range(1, len(arrivals) + 1)
    ]
    held = [
        u
        for u in candidates
        if sj.holdout.held_out(u, BASELINE.holdout_salt, BASELINE.holdout_percentage)
    ]
    assert 0 < len(held) < 0.05 * len(candidates)
    planned = set(users)
    late = [u for u in candidates if u not in held and u not in planned]
    # Only visits that would run past day 14 are left out besides the held-out users.
    assert len(late) < 5, late
    assert users == [u for u in candidates if u not in held and u not in late]


def test_every_plan_arm_is_the_documented_hash_and_every_assign_carries_its_context(
    plan_1,
):
    for record in plan_1:
        if record["kind"] != "assign":
            continue
        arms = BASELINE.allocations[record["exp"]]
        assert record["variant"] == sj.hashing.variant_for(
            record["user"], record["exp"], arms
        ), record
        assert set(record["context"]) == {"device", "country", "returning", "persona"}


def test_the_plan_names_its_users_by_seed_and_number_and_leaves_out_flag_bodies(plan_1):
    users = list(dict.fromkeys(r["user"] for r in plan_1 if r["kind"] == "assign"))
    assert users[0] == "shoplab-h1-000001"
    numbers = [int(u.rsplit("-", 1)[1]) for u in users]
    assert numbers == sorted(numbers) and all(
        u.startswith("shoplab-h1-") for u in users
    )
    names = {r["name"] for r in plan_1 if r["kind"] == "event"}
    assert "search" not in names and all(
        r["exp"] for r in plan_1 if r["kind"] == "event"
    )


def test_the_planted_checkout_difference_is_recovered_at_the_pinned_rate_over_200_seeds():
    """Seeds 1-200: the reference interval for one_page minus standard covers the
    planted difference in exactly COVERING_SEEDS seeds, inside the exact binomial
    99.9% band for a 95% interval."""
    rates = BASELINE.arm_rates[traffic.CHECKOUT_KEY]
    planted = rates["one_page"] - rates["standard"]
    covered = 0
    for seed in range(1, 201):
        arms: dict[str, str] = {}
        bought: set[str] = set()
        for record in traffic.plan_records(BASELINE, seed, 14, sj.MADE_AT):
            if record.get("exp") != traffic.CHECKOUT_KEY:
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
        f"{covered} of 200 seeds cover {planted:.2f}, pinned {COVERING_SEEDS}"
    )


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


def test_a_plan_is_written_from_the_command_line_and_sends_nothing(
    tmp_path, monkeypatch
):
    def no_key(*args):
        raise AssertionError("a history plan reads no API key")

    monkeypatch.setattr(traffic, "read_api_key_file", no_key)
    out = tmp_path / "plan.jsonl"
    argv = [
        "--scenario",
        "baseline",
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
    head, rest = out.read_text(encoding="utf-8").split("\n", 1)
    assert json.loads(head)["generated_at"] == "2026-03-02T09:00:00+00:00"
    assert sj.first_difference(rest, sj.plan_text().split("\n", 1)[1]) is None
    assert "12090 assignments" in printed


@pytest.mark.parametrize(
    "extra,needle",
    [
        (["--backfill-days", "14"], "go together"),
        (["--plan-out", "PLAN"], "go together"),
        (["--backfill-days", "0", "--plan-out", "PLAN"], "at least 1"),
        (["--backfill-days", "14", "--plan-out", "PLAN", "--rate", "2"], "--rate"),
        (
            ["--backfill-days", "14", "--plan-out", "PLAN", "--max-visitors", "5"],
            "--max-visitors",
        ),
        (["--backfill-days", "14", "--plan-out", "PLAN", "--ledger", "L"], "--ledger"),
        (
            ["--backfill-days", "14", "--plan-out", "PLAN", "--clock-speed", "2"],
            "--clock-speed",
        ),
        (
            ["--backfill-days", "14", "--plan-out", "PLAN", "--duration", "5"],
            "--duration",
        ),
    ],
)
def test_a_plan_with_a_missing_or_live_only_option_is_refused(extra, needle, tmp_path):
    argv = ["--scenario", "baseline", "--seed", "1"] + [
        str(tmp_path / a) if a in ("PLAN", "L") else a for a in extra
    ]
    code, _, err, api = sj.run(argv)
    assert code == 2 and needle in err, err
    assert not list(tmp_path.iterdir()) and api.made_with == []


def test_a_plan_without_the_ground_truth_library_is_refused_naming_its_path(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(traffic, "GROUND_TRUTH_ROOT", tmp_path / "nowhere")
    argv = [
        "--scenario",
        "baseline",
        "--seed",
        "1",
        "--backfill-days",
        "1",
        "--plan-out",
        str(tmp_path / "p"),
    ]
    code, _, err, _ = sj.run(argv)
    assert code == 2 and str(tmp_path / "nowhere" / "ground_truth") in err, err
    assert not (tmp_path / "p").exists()


# ---------------------------------------------------------------------------
# What a run imports
# ---------------------------------------------------------------------------

IMPORTS = r"""
import importlib.util, io, json, sys
repo, mode = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("imports_probe_traffic", repo + "/demo/shoplab/simulator/traffic.py")
traffic = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = traffic
spec.loader.exec_module(traffic)

class Api:
    def assign(self, key, user, context):
        return {"variant_name": traffic.VARIANTS[key].__iter__().__next__(), "assigned": True, "reason": "assigned"}
    def evaluate_flag(self, key, user):
        return {"enabled": True}
    def batch(self, events):
        return {"success_count": len(events), "failure_count": 0}

common = ["--api-url", "http://127.0.0.1:58289", "--api-key", "journey-placeholder-key"]
if mode == "default":
    argv = common + ["--seed", "1", "--max-visitors", "3", "--rate", "1000"]
elif mode == "journey":
    argv = common + ["--scenario", "baseline", "--seed", "1", "--max-visitors", "3"]
else:
    argv = ["--scenario", "baseline", "--seed", "1", "--backfill-days", "1", "--plan-out", sys.argv[3]]
code = traffic.main(argv, client_factory=lambda *a: Api(), sleep=lambda s: None, out=io.StringIO())
tests = sorted(
    name for name, module in sys.modules.items()
    if (getattr(module, "__file__", None) or "").startswith(repo + "/tests/")
)
print("IMPORTS " + json.dumps({"code": code, "tests": tests, "bare": [n for n in ("scenarios", "rhythm") if n in sys.modules],
      "siblings": [n for n in ("shoplab_scenarios", "shoplab_rhythm") if n in sys.modules]}))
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


def test_a_default_or_live_journey_run_imports_nothing_from_tests_and_no_bare_sibling_name():
    for mode in ("default", "journey"):
        seen = _imports(mode)
        assert seen["code"] == 0, (mode, seen)
        assert seen["tests"] == [], (mode, seen)
        assert seen["bare"] == [] and seen["siblings"] == [
            "shoplab_scenarios",
            "shoplab_rhythm",
        ], (mode, seen)


def test_a_plan_run_imports_the_ground_truth_library(tmp_path):
    """The positive control for the test above: the probe does see a module of tests/."""
    seen = _imports("plan", str(tmp_path / "plan.jsonl"))
    assert seen["code"] == 0
    assert {
        "ground_truth.hashing",
        "ground_truth.holdout",
        "ground_truth.ledger",
    } <= set(seen["tests"])
    assert seen["bare"] == []


def test_the_plan_time_format_is_whole_seconds_utc():
    assert (
        traffic._plan_time(int(traffic.PLAN_DAY0.timestamp()) + 3661)
        == "2026-01-05T01:01:01+00:00"
    )
    moment = datetime(2026, 1, 5, 1, 1, 1, 999999, tzinfo=timezone(timedelta(hours=2)))
    assert traffic._plan_time(moment) == "2026-01-04T23:01:01+00:00"
    assert json.loads(traffic.plan_line({"b": 1, "a": None})) == {"a": None, "b": 1}
    assert traffic.plan_line({"b": 1, "a": None}) == '{"a":null,"b":1}'
