"""The journey answer-key format (``ground_truth.journey``): what a key must say
to be loaded at all, and how a moment is judged.

A key that could pass while asserting nothing is refused when it is loaded:
each refusal below plants one such key. Judging prints PASS or FAIL per row
with the field that differs, then "N of N assertions"; nothing judged fails; a
profile the journey does not apply to fails unless the key gives the reason,
and then it is counted apart; a daily moment whose live tail spans two UTC
dates fails every row rather than judge it. ``flag_answer`` and
``plan_adoption`` are held to small cases here, and to the version-gated
rollout's key in ``test_journey_rollout_key.py``. No product code, no network.

A sample ratio check (``srm``) and a saved segment's results (``segment``) are
computed from the plan: the whole check counts every assigned user, the list's
counts its members who are assigned and nobody else, a warning is a p-value
below 0.001, and a key that says anything but INCONCLUSIVE under a warning
fails whatever the server says. The p-values are held to a chi-square written
here from ``erfc``.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import math
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, hashing, journey

pytestmark = pytest.mark.unit

KEY_PATH = LIBRARY_ROOT / "journeys" / "version-gated-rollout.toml"
FLAG = "streampulse_player_v2"


def small_key() -> dict[str, Any]:
    """A key with one moment read from the server and one from the plan."""
    return {
        "journey": "a-small-journey",
        "app": "streampulse",
        "title": "A small journey",
        "flag": "a-flag",
        "applies_to": ["core", "full"],
        "features": ["rules", "curve"],
        "planted": {
            "scenario": "adoption",
            "seed": 1,
            "days": 2,
            "version": "3.2.1",
            "previous": "3.2.0",
            "release": 0,
            "knots": [[0, 0.0], [1, 0.5]],
        },
        "moment": [
            {
                "name": "start",
                "source": "api",
                "row": [
                    {
                        "id": "start.flag",
                        "kind": "flag",
                        "feature": "rules",
                        "tolerance": "exact",
                        "status": "active",
                        "rollout_percentage": 5,
                        "rules": [[["employee", "equals", True]]],
                    },
                    {
                        "id": "start.tester",
                        "kind": "evaluate",
                        "feature": "rules",
                        "tolerance": "exact",
                        "user": "tester",
                        "context": {"employee": True},
                        "enabled": True,
                        "reason": "targeting_rule",
                    },
                ],
            },
            {
                "name": "plan",
                "source": "plan",
                "row": [
                    {
                        "id": "plan.day-0",
                        "kind": "plan_share",
                        "feature": "curve",
                        "tolerance": "exact",
                        "day": 0,
                        "arrived": 2,
                        "on_version": 0,
                    }
                ],
            },
        ],
    }


def _flag_row(key: dict[str, Any]) -> dict[str, Any]:
    return key["moment"][0]["row"][0]


def _eval_row(key: dict[str, Any]) -> dict[str, Any]:
    return key["moment"][0]["row"][1]


def _set(path: Callable[[dict], dict], name: str, value: Any) -> Callable[[dict], None]:
    def change(key: dict) -> None:
        path(key)[name] = value

    return change


def _drop(path: Callable[[dict], dict], name: str) -> Callable[[dict], None]:
    def change(key: dict) -> None:
        del path(key)[name]

    return change


def _top(key: dict) -> dict:
    return key


def _planted(key: dict) -> dict:
    return key["planted"]


def _first_moment(key: dict) -> dict:
    return key["moment"][0]


def _plan_row(key: dict) -> dict:
    return key["moment"][1]["row"][0]


def _not_applicable_core(key: dict) -> None:
    key["applies_to"] = ["full"]
    key["not_applicable"] = {"core": "  "}


def _not_applicable_applied(key: dict) -> None:
    key["not_applicable"] = {"core": "a reason"}


def _duplicate_id(key: dict) -> None:
    _eval_row(key)["id"] = "start.flag"


def _duplicate_moment(key: dict) -> None:
    key["moment"][1]["name"] = "start"


def _plan_share_in_api(key: dict) -> None:
    key["moment"][0]["row"].append(copy.deepcopy(_plan_row(key)) | {"id": "start.p"})


REFUSALS = [
    (
        "unknown top field",
        _set(_top, "owner", "x"),
        "the key has unknown field 'owner'",
    ),
    ("unknown planted field", _set(_planted, "note", 1), "[planted] has unknown field"),
    (
        "unknown moment field",
        _set(_first_moment, "when", "now"),
        "moment 'start' has unknown field 'when'",
    ),
    (
        "unknown row field",
        _set(_flag_row, "colour", "red"),
        "row 'start.flag' has unknown field 'colour'",
    ),
    ("no moments", _set(_top, "moment", []), "the key has no moments"),
    (
        "a moment with no rows",
        _set(_first_moment, "row", []),
        "moment 'start' has no rows",
    ),
    (
        "a moment with no row list",
        _drop(_first_moment, "row"),
        "moment 'start' has no rows",
    ),
    (
        "a declared feature no row asserts",
        _set(_top, "features", ["rules", "curve", "resume"]),
        "feature 'resume' is declared but no row asserts it",
    ),
    (
        "a row asserting an undeclared feature",
        _set(_eval_row, "feature", "other"),
        "asserts feature 'other', which the key does not declare",
    ),
    ("a row with no tolerance", _drop(_flag_row, "tolerance"), "has no tolerance"),
    (
        "a tolerance that is not exact",
        _set(_flag_row, "tolerance", "0.01"),
        "tolerance '0.01' is not one of exact",
    ),
    ("duplicate row ids", _duplicate_id, "row id 'start.flag' appears twice"),
    ("duplicate moments", _duplicate_moment, "moment 'start' appears twice"),
    ("an unknown kind", _set(_flag_row, "kind", "metric"), "unknown kind 'metric'"),
    (
        "a reason outside the three",
        _set(_eval_row, "reason", "error"),
        "reason 'error' is not one of targeting_rule, rollout, inactive",
    ),
    (
        "a plan row in a moment read from the server",
        _plan_share_in_api,
        "a 'plan_share' row cannot be read from a 'api' moment",
    ),
    (
        "a kind's field missing",
        _drop(_flag_row, "rollout_percentage"),
        "lacks 'rollout_percentage'",
    ),
    (
        "a percentage that is true",
        _set(_flag_row, "rollout_percentage", True),
        "'rollout_percentage' is not what it must be",
    ),
    (
        "rules that are not groups of conditions",
        _set(_flag_row, "rules", [["employee", "equals", True]]),
        "'rules' is not what it must be",
    ),
    ("a journey that is a number", _set(_top, "journey", "5"), "never a number"),
    (
        "a journey that is a numbered name",
        _set(_top, "journey", "j5"),
        "never a number",
    ),
    ("a plan moment and nothing planted", _drop(_top, "planted"), "plants nothing"),
    ("a reason that is blank", _not_applicable_core, "gives 'core' no reason"),
    ("not applicable where it applies", _not_applicable_applied, "which it applies to"),
    ("an unknown profile", _set(_top, "applies_to", ["edge"]), "applies_to lists"),
    (
        "a daily plan moment",
        lambda key: key["moment"][1].__setitem__("daily", True),
        "only a moment read from the server is daily",
    ),
    (
        "a settle time beyond the bound",
        _set(_first_moment, "settle_seconds", 601),
        "'settle_seconds' is whole seconds from 0 to 600",
    ),
    (
        "a negative settle time",
        _set(_first_moment, "settle_seconds", -1),
        "'settle_seconds' is whole seconds from 0 to 600",
    ),
    (
        "a settling plan moment",
        lambda key: key["moment"][1].__setitem__("settle_seconds", 30),
        "only a moment read from the server settles",
    ),
    (
        "a settling moment with no schedule row",
        _set(_first_moment, "settle_seconds", 30),
        "has no schedule row to wait for",
    ),
    (
        "a plan day outside the plan",
        _set(_plan_row, "day", 2),
        "is not a day of the plan",
    ),
]


def test_the_small_key_loads():
    key = journey.parse(small_key())
    assert [m.name for m in key.moments] == ["start", "plan"]
    assert key.plan_start() == {
        "app": "streampulse",
        "scenario": "adoption",
        "seed": 1,
        "days": 2,
    }


@pytest.mark.parametrize(
    "change,message", [r[1:] for r in REFUSALS], ids=[r[0] for r in REFUSALS]
)
def test_a_key_that_could_assert_nothing_is_refused(change, message):
    key = small_key()
    change(key)
    with pytest.raises(journey.JourneyRefused) as refused:
        journey.parse(key)
    assert message in str(refused.value)


def test_a_key_that_is_not_toml_is_refused():
    with pytest.raises(journey.JourneyRefused, match="the key is not TOML"):
        journey.loads("journey = ")


def test_the_shipped_key_loads():
    key = journey.load(KEY_PATH)
    assert key.journey == "version-gated-rollout"
    assert [m.name for m in key.moments] == [
        "internal-5",
        "quarter",
        "rolled-back",
        "fixed-build",
        "half",
        "complete",
        "plan",
    ]
    assert [len(m.rows) for m in key.moments] == [9, 8, 9, 9, 9, 9, 15]
    assert {r.tolerance for m in key.moments for r in m.rows} == {"exact"}
    # Only the first moment waits, for the rollout scheduler's first tick.
    assert [m.settle_seconds for m in key.moments] == [150, 0, 0, 0, 0, 0, 0]


# ---------------------------------------------------------------------------
# Judging
# ---------------------------------------------------------------------------


def honest(moment: journey.Moment) -> dict[str, dict[str, Any]]:
    """What a server that agrees with every row answers."""
    return {
        row.id: {name: row.fields[name] for name in journey.JUDGED[row.kind]}
        for row in moment.rows
    }


@pytest.fixture(scope="module")
def shipped() -> journey.Key:
    return journey.load(KEY_PATH)


def test_every_row_passing_is_n_of_n(shipped):
    moment = shipped.moment("internal-5")
    report = journey.judge(shipped, moment, honest(moment), profile="core")
    assert report.exit_code == 0
    assert report.lines[-2:] == ["9 of 9 assertions passed", "PASS"]
    assert all(line.startswith("PASS ") for line in report.lines[1:-2])


def test_a_row_that_differs_fails_naming_its_field(shipped):
    moment = shipped.moment("internal-5")
    observed = honest(moment)
    observed["internal-5.flag"]["rollout_percentage"] = 25
    observed["internal-5.schedule"] = journey.Unread(
        "GET /api/v1/rollout-schedules/ answered 429"
    )
    report = journey.judge(shipped, moment, observed, profile="full")
    assert report.exit_code == 1
    assert "FAIL internal-5.flag: rollout_percentage expected 5, got 25" in report.lines
    assert (
        "FAIL internal-5.schedule: GET /api/v1/rollout-schedules/ answered 429"
        in report.lines
    )
    assert report.lines[-2:] == ["7 of 9 assertions passed", "FAIL"]


def test_a_row_never_read_fails(shipped):
    moment = shipped.moment("quarter")
    report = journey.judge(shipped, moment, {}, profile="core")
    assert report.exit_code == 1
    assert report.lines[-2:] == ["0 of 8 assertions passed", "FAIL"]
    assert "FAIL quarter.flag: not read" in report.lines


def test_true_is_never_one(shipped):
    moment = shipped.moment("internal-5")
    observed = honest(moment)
    observed["internal-5.sp-internal-tester"]["enabled"] = 1
    report = journey.judge(shipped, moment, observed, profile="core")
    assert report.exit_code == 1
    assert (
        "FAIL internal-5.sp-internal-tester: enabled expected true, got 1"
        in report.lines
    )


def test_nothing_judged_fails(shipped):
    empty = dataclasses.replace(shipped.moment("internal-5"), rows=())
    report = journey.judge(shipped, empty, {}, profile="core")
    assert report.exit_code == 1
    assert report.lines[-1] == "FAIL: no assertion was judged"


def test_a_profile_it_does_not_apply_to_is_counted_apart_with_its_reason():
    data = small_key()
    data["applies_to"] = ["full"]
    data["not_applicable"] = {"core": "split URLs are a module of the full profile"}
    key = journey.parse(data)
    moment = key.moment("start")
    report = journey.judge(key, moment, {}, profile="core")
    assert report.exit_code == 0
    assert report.not_applicable and report.verdicts == []
    assert report.lines[1:] == [
        "NOT APPLICABLE on core: split URLs are a module of the full profile",
        "0 of 0 assertions; not applicable, counted apart",
    ]
    judged = journey.judge(key, moment, honest(moment), profile="full")
    assert judged.exit_code == 0 and not judged.not_applicable


def test_a_profile_it_does_not_apply_to_without_a_reason_fails():
    data = small_key()
    data["applies_to"] = ["full"]
    key = journey.parse(data)
    report = journey.judge(key, key.moment("start"), {}, profile="core")
    assert report.exit_code == 1
    assert report.lines[-1] == (
        "FAIL: the journey does not apply to core and gives no reason"
    )


def _daily_key() -> journey.Key:
    data = small_key()
    data["moment"][0]["daily"] = True
    return journey.parse(data)


@pytest.mark.parametrize(
    "started,ended",
    [
        ("2026-11-29T23:59:30+00:00", "2026-11-30T00:00:30+00:00"),
        # One date in California, two in UTC.
        ("2026-11-29T15:59:30-08:00", "2026-11-29T16:00:30-08:00"),
    ],
)
def test_a_daily_moment_whose_tail_spans_two_utc_dates_fails_every_row(started, ended):
    key = _daily_key()
    moment = key.moment("start")
    tail = (datetime.fromisoformat(started), datetime.fromisoformat(ended))
    report = journey.judge(key, moment, honest(moment), profile="core", tail=tail)
    assert report.exit_code == 1
    assert [v.problems for v in report.verdicts] == [(journey.DAILY_SPLIT,)] * 2
    assert (
        "FAIL start.flag: the live tail spans two UTC dates; daily rows not judged"
        in report.lines
    )


def test_a_daily_moment_whose_tail_is_one_utc_date_is_judged():
    key = _daily_key()
    moment = key.moment("start")
    tail = (
        datetime.fromisoformat("2026-11-29T23:58:00+00:00"),
        datetime.fromisoformat("2026-11-29T23:59:30+00:00"),
    )
    report = journey.judge(key, moment, honest(moment), profile="core", tail=tail)
    assert report.exit_code == 0
    assert report.lines[-2:] == ["2 of 2 assertions passed", "PASS"]


def test_a_daily_moment_needs_its_tail():
    key = _daily_key()
    with pytest.raises(journey.JourneyRefused, match="needs the live tail"):
        journey.judge(key, key.moment("start"), {}, profile="core")


# ---------------------------------------------------------------------------
# flag_answer, normalise_rules, plan_adoption
# ---------------------------------------------------------------------------


def test_a_matched_rule_decides_with_its_own_percentage():
    user = "sp-galaxy-s10-us-premium"
    assert hashing.flag_bucket(user, FLAG) == 5
    assert journey.flag_answer(user, FLAG, 0, [100]) == (True, "targeting_rule")
    assert journey.flag_answer(user, FLAG, 100, [0]) == (False, "targeting_rule")
    # The first matched rule decides.
    assert journey.flag_answer(user, FLAG, 100, [5, 100]) == (False, "targeting_rule")


def test_the_global_percentage_serves_buckets_below_it():
    user = "sp-galaxy-s10-us-premium"  # bucket 5
    assert journey.flag_answer(user, FLAG, 5, []) == (False, "rollout")
    assert journey.flag_answer(user, FLAG, 6, []) == (True, "rollout")
    assert journey.flag_answer(user, FLAG, 0, []) == (False, "rollout")
    assert journey.flag_answer(user, FLAG, 100, []) == (True, "rollout")


EMPLOYEE = {
    "id": "grp-employees",
    "logical_operator": "AND",
    "conditions": [
        {"id": "c1", "attribute": "employee", "operator": "equals", "value": True}
    ],
}
FIXED = {
    "id": "grp-fixed-build",
    "logical_operator": "AND",
    "conditions": [
        {
            "id": "c2",
            "attribute": "app_version",
            "operator": "semver_gte",
            "value": "3.2.1",
        }
    ],
}


@pytest.mark.parametrize(
    "stored,rules",
    [
        (None, []),
        ({}, []),
        ({"logical_operator": "OR", "groups": []}, []),
        (
            {"logical_operator": "OR", "groups": [EMPLOYEE, FIXED]},
            [[["employee", "equals", True]], [["app_version", "semver_gte", "3.2.1"]]],
        ),
        (
            {"logical_operator": "AND", "groups": [EMPLOYEE, FIXED]},
            "groups joined by 'AND', not OR",
        ),
        (
            {"logical_operator": "OR", "groups": [EMPLOYEE], "rollout_percentage": 50},
            "rules with their own percentage 50",
        ),
        (
            {
                "logical_operator": "OR",
                "groups": [
                    {
                        "logical_operator": "OR",
                        "conditions": EMPLOYEE["conditions"] + FIXED["conditions"],
                    }
                ],
            },
            "conditions joined by 'OR', not AND",
        ),
        (
            {
                "logical_operator": "OR",
                "groups": [
                    {
                        "logical_operator": "AND",
                        "conditions": EMPLOYEE["conditions"] + FIXED["conditions"],
                    }
                ],
            },
            [[["employee", "equals", True], ["app_version", "semver_gte", "3.2.1"]]],
        ),
        ([{"type": "context"}], "rules in another shape than groups of conditions"),
    ],
)
def test_stored_rules_read_as_groups_of_conditions(stored, rules):
    assert journey.normalise_rules(stored) == rules


SCHEDULE = "6f1c2b3a-4d5e-4f60-8a71-b2c3d4e5f607"
OTHER_SCHEDULE = "0a1b2c3d-4e5f-4a6b-9c7d-8e9f0a1b2c3d"


def _rollback(paused: list[str], at: str = "2026-11-29T11:00:00") -> dict[str, Any]:
    after = {
        "previous_percentage": 25,
        "new_percentage": 5,
        "deactivated": False,
        "paused_schedules": paused,
    }
    return {
        "action_type": "safety_rollback",
        "timestamp": at,
        "new_value": json.dumps(after),
    }


@pytest.mark.parametrize(
    "paused,observed",
    [
        ([SCHEDULE], True),
        ([], False),
        ([OTHER_SCHEDULE], [OTHER_SCHEDULE]),
        ([SCHEDULE, OTHER_SCHEDULE], [SCHEDULE, OTHER_SCHEDULE]),
    ],
)
def test_the_rollback_paused_the_schedule_only_when_it_paused_exactly_that_one(
    paused, observed
):
    newest = journey.observe_audit([_rollback(paused)], SCHEDULE)
    assert journey.same(newest["paused_schedule"], observed)


def test_the_newest_rollback_is_read_by_its_time_not_its_place():
    entries = [
        _rollback([SCHEDULE], at="2026-11-29T11:00:00.250000"),
        _rollback([], at="2026-11-20T10:00:00"),
        {"action_type": "update", "timestamp": "2026-11-30T09:00:00"},
    ]
    assert journey.observe_audit(entries[::-1], SCHEDULE)["paused_schedule"] is True
    assert isinstance(journey.observe_audit(entries[2:], SCHEDULE), journey.Unread)


def _plan(
    *records: dict[str, Any],
    start: dict[str, Any] | None = None,
    counts: dict[str, int] | None = None,
) -> list[str]:
    head = {
        "v": 1,
        "kind": "start",
        "app": "streampulse",
        "scenario": "adoption",
        "seed": 1,
        "generated_at": "2026-11-29T16:00:00+00:00",
        "day0": "2026-01-05",
        "days": 2,
        **(start or {}),
    }
    assigns = sum(r["kind"] == "assign" for r in records)
    end = {
        "v": 1,
        "kind": "end",
        "counts": counts or {"assign": assigns, "event": 0, "history_only": 0},
    }
    return [json.dumps(r) for r in (head, *records, end)]


def _assign(user: str, at: str, version: str, exp: str = "e1") -> dict[str, Any]:
    return {
        "v": 1,
        "kind": "assign",
        "user": user,
        "exp": exp,
        "variant": "a",
        "at": at,
        "context": {"app_version": version},
    }


EXPECT = {"app": "streampulse", "scenario": "adoption", "seed": 1, "days": 2}


def test_each_device_counts_once_on_the_day_of_its_first_assign():
    lines = _plan(
        _assign("a", "2026-01-05T08:00:00+00:00", "3.2.0"),
        _assign("a", "2026-01-05T08:00:00+00:00", "3.2.0", exp="e2"),
        _assign("a", "2026-01-06T09:00:00+00:00", "3.2.1"),
        _assign("b", "2026-01-06T23:59:59+00:00", "3.2.1"),
    )
    assert journey.plan_adoption(lines, "3.2.1", expect=EXPECT) == [
        (0, 1, 0),
        (1, 1, 1),
    ]


@pytest.mark.parametrize(
    "lines,message",
    [
        (_plan(start={"app": "shoplab"}), "start line says app 'shoplab'"),
        (_plan(start={"scenario": "baseline"}), "start line says scenario 'baseline'"),
        (_plan(start={"seed": 2}), "start line says seed 2"),
        (_plan(start={"days": 7}), "start line says days 7"),
        (_plan()[1:], "the plan has no start line"),
        (_plan()[:-1], "the plan has no end line"),
        (
            _plan(
                _assign("a", "2026-01-05T08:00:00+00:00", "3.2.0"), counts={"assign": 2}
            ),
            "does not count its assign lines",
        ),
        (
            _plan(_assign("a", "2026-01-07T00:00:00+00:00", "3.2.0")),
            "outside the plan's days",
        ),
        (
            _plan(_assign("a", "2026-01-05T08:00:00", "3.2.0")),
            "has no time zone",
        ),
        (["not json"], "plan line 1 is not JSON"),
    ],
)
def test_a_plan_of_another_run_or_cut_short_is_refused(lines, message):
    with pytest.raises(journey.JourneyRefused) as refused:
        journey.plan_adoption(lines, "3.2.1", expect=EXPECT)
    assert message in str(refused.value)


def test_the_start_line_a_plan_must_have_is_always_named():
    """No default: a caller that forgets the key's start line is an error,
    never a plan of any run read as this one's; ``{}`` says so on purpose."""
    lines = _plan(start={"scenario": "baseline"})
    with pytest.raises(TypeError):
        journey.plan_adoption(lines, "3.2.1")
    assert journey.plan_adoption(lines, "3.2.1", expect={}) == [(0, 0, 0), (1, 0, 0)]


# ---------------------------------------------------------------------------
# A key that reads an experiment: results and cuped rows
# ---------------------------------------------------------------------------


def experiment_key() -> dict[str, Any]:
    """A key with one moment holding a results row and a cuped row."""
    return {
        "journey": "a-checkout",
        "app": "shoplab",
        "title": "A checkout",
        "experiment": {
            "key": "checkout",
            "search": "Checkout",
            "confidence_level": 0.95,
            "correction_method": "benjamini_hochberg",
        },
        "applies_to": ["core", "full"],
        "features": ["results", "variance reduction"],
        "planted": {"scenario": "checkout-returning", "seed": 1, "days": 2},
        "moment": [
            {
                "name": "frozen",
                "source": "api",
                "row": [
                    {
                        "id": "frozen.purchase",
                        "kind": "results",
                        "feature": "results",
                        "tolerance": 1e-9,
                        "metric": "Purchase",
                        "event": "purchase",
                        "metric_type": "conversion",
                        "control": "a",
                        "treatment": "b",
                    },
                    {
                        "id": "frozen.cuped",
                        "kind": "cuped",
                        "feature": "variance reduction",
                        "tolerance": "exact",
                        "metric": "Purchase",
                        "event": "purchase",
                        "covariate_event": "purchase",
                        "lookback_days": 7,
                        "control": "a",
                        "treatment": "b",
                    },
                ],
            }
        ],
    }


def _results_row(key: dict) -> dict:
    return key["moment"][0]["row"][0]


def _cuped_row(key: dict) -> dict:
    return key["moment"][0]["row"][1]


def _experiment(key: dict) -> dict:
    return key["experiment"]


def _with_flag(key: dict) -> None:
    key["flag"] = "a-flag"


def _a_flag_row(key: dict) -> None:
    key["moment"][0]["row"].append(copy.deepcopy(_flag_row(small_key())))


def _duplicate_experiment_id(key: dict) -> None:
    _cuped_row(key)["id"] = "frozen.purchase"


EXPERIMENT_REFUSALS = [
    ("experiment and flag", _with_flag, "exactly one of 'flag' and 'experiment'"),
    (
        "neither experiment nor flag",
        _drop(_top, "experiment"),
        "it names neither",
    ),
    (
        "a 1e-3 tolerance",
        _set(_results_row, "tolerance", 1e-3),
        "tolerance 0.001 is 'exact' or a number above 0 and at most 1e-06",
    ),
    (
        "a zero tolerance",
        _set(_cuped_row, "tolerance", 0.0),
        "is 'exact' or a number above 0",
    ),
    (
        "a tolerance that is true",
        _set(_cuped_row, "tolerance", True),
        "is 'exact' or a number above 0",
    ),
    (
        "a computed row with no tolerance",
        _drop(_results_row, "tolerance"),
        "no tolerance",
    ),
    (
        "an unknown field in a results row",
        _set(_results_row, "expected", 0.08),
        "row 'frozen.purchase' has unknown field 'expected'",
    ),
    (
        "an unknown field in [experiment]",
        _set(_experiment, "id", "e1"),
        "[experiment] has unknown field 'id'",
    ),
    ("no rows", _set(_first_moment, "row", []), "moment 'frozen' has no rows"),
    (
        "a declared feature no row asserts",
        _set(_top, "features", ["results", "variance reduction", "srm"]),
        "feature 'srm' is declared but no row asserts it",
    ),
    (
        "duplicate row ids",
        _duplicate_experiment_id,
        "row id 'frozen.purchase' appears twice",
    ),
    ("a flag row in an experiment's key", _a_flag_row, "a 'flag' row needs a 'flag'"),
    (
        "an unknown metric type",
        _set(_results_row, "metric_type", "duration"),
        "metric_type 'duration' is not one of conversion, revenue, count",
    ),
    (
        "a lookback of no days",
        _set(_cuped_row, "lookback_days", 0),
        "'lookback_days' is from 1 to 90",
    ),
    (
        "the treatment is the control",
        _set(_cuped_row, "treatment", "a"),
        "the treatment is the control",
    ),
    (
        "an unknown correction",
        _set(_experiment, "correction_method", "holm"),
        "'correction_method' is one of none, bonferroni, benjamini_hochberg",
    ),
    (
        "a confidence level of 1",
        _set(_experiment, "confidence_level", 1.0),
        "'confidence_level' is strictly between 0 and 1",
    ),
    (
        "a computed row and nothing planted",
        _drop(_top, "planted"),
        "computed from the history plan, but the key plants nothing",
    ),
    (
        "half an adoption curve",
        _set(_planted, "version", "3.2.1"),
        "[planted] lacks 'previous': an adoption curve gives",
    ),
]


def test_the_experiment_key_loads():
    key = journey.parse(experiment_key())
    assert key.flag is None
    assert key.experiment == journey.Experiment(
        "checkout", "Checkout", 0.95, "benjamini_hochberg"
    )
    assert [r.tolerance for r in key.moment("frozen").rows] == [1e-9, "exact"]
    assert key.moment("frozen").computed
    assert key.planted.version is None


@pytest.mark.parametrize(
    "change,message",
    [r[1:] for r in EXPERIMENT_REFUSALS],
    ids=[r[0] for r in EXPERIMENT_REFUSALS],
)
def test_an_experiment_key_that_could_assert_nothing_is_refused(change, message):
    key = experiment_key()
    change(key)
    with pytest.raises(journey.JourneyRefused) as refused:
        journey.parse(key)
    assert message in str(refused.value)


@pytest.mark.parametrize("tolerance", [1e-9, 1e-6])
def test_a_flag_row_keeps_exact_its_only_tolerance(tolerance):
    key = small_key()
    _flag_row(key)["tolerance"] = tolerance
    with pytest.raises(journey.JourneyRefused, match="is not one of exact"):
        journey.parse(key)


def test_a_results_row_in_a_flag_s_key_is_refused():
    key = small_key()
    key["moment"][0]["row"].append(
        copy.deepcopy(_results_row(experiment_key())) | {"feature": "rules"}
    )
    with pytest.raises(journey.JourneyRefused, match=r"needs the key's \[experiment\]"):
        journey.parse(key)


@pytest.mark.parametrize(
    "expected,observed,tolerance,passes",
    [
        (0.5, 0.5 + 9e-10, 1e-9, True),
        (0.5, 0.5 + 2e-9, 1e-9, False),
        (33.1395, 33.1395 * (1 + 9e-10), 1e-9, True),
        (33.1395, 33.1395 + 1e-6, 1e-9, False),
        ([0.1, 0.2], [0.1, 0.2 + 1e-12], 1e-9, True),
        ([0.1, 0.2], [0.1], 1e-9, False),
        # One end out is enough to fail, whichever end it is.
        ([0.1, 0.2], [0.1, 0.2 + 2e-9], 1e-9, False),
        ([0.1, 0.2], [0.1 - 2e-9, 0.2], 1e-9, False),
        (251, 251, 1e-9, True),
        (251, 252, 1e-6, False),
        (True, 1, 1e-6, False),
        (None, 0.0, 1e-6, False),
        ("benjamini_hochberg", "benjamini_hochberg", 1e-9, True),
        (0.5, 0.5 + 1e-15, "exact", False),
    ],
)
def test_a_numeric_tolerance_holds_floats_only(expected, observed, tolerance, passes):
    assert journey.near(expected, observed, tolerance) is passes


def test_a_computed_row_with_nothing_expected_fails():
    key = journey.parse(experiment_key())
    moment = key.moment("frozen")
    observed = {row.id: {} for row in moment.rows}
    report = journey.judge(key, moment, observed, profile="core")
    assert report.exit_code == 1
    assert report.lines[-2:] == ["0 of 2 assertions passed", "FAIL"]
    assert any("the history plan was not read" in line for line in report.lines)


def _shop_plan(*records: dict[str, Any], counts: dict[str, int] | None = None):
    head = {
        "v": 1,
        "kind": "start",
        "app": "shoplab",
        "scenario": "checkout-returning",
        "seed": 1,
        "generated_at": "2026-11-29T16:00:00+00:00",
        "day0": "2026-01-05",
        "days": 2,
    }
    found = {k: sum(r["kind"] == k for r in records) for k in ("assign", "event")}
    end = {"v": 1, "kind": "end", "counts": counts or {**found, "history_only": 0}}
    return [json.dumps(r) for r in (head, *records, end)]


def _shop_assign(user: str, variant: str, at: str, exp: str = "checkout"):
    return {
        "v": 1,
        "kind": "assign",
        "user": user,
        "exp": exp,
        "variant": variant,
        "at": at,
        "context": {},
    }


def _shop_event(user: str, at: str, exp: str | None = "checkout", value=10.0):
    return {
        "v": 1,
        "kind": "event",
        "user": user,
        "exp": exp,
        "name": "purchase",
        "value": value,
        "at": at,
    }


SHOP_EXPECT = {"app": "shoplab", "scenario": "checkout-returning", "seed": 1, "days": 2}
T0 = "2026-01-05T10:00:00+00:00"


def test_the_plan_is_read_as_the_loader_writes_it():
    lines = _shop_plan(
        _shop_assign("u1", "a", T0),
        _shop_assign("u2", "b", T0),
        _shop_assign("u3", "b", T0),
        _shop_assign("u1", "a", T0, exp="other"),
        # Untagged history six days before u1's assignment counts; eight days
        # before u2's does not; a purchase at the moment of assignment does
        # not either; another experiment's purchase before it does.
        _shop_event("u1", "2025-12-30T10:00:00+00:00", exp=None),
        _shop_event("u2", "2025-12-28T10:00:00+00:00", exp=None),
        _shop_event("u3", T0, exp="other"),
        _shop_event("u2", "2026-01-04T10:00:00+00:00", exp="other"),
        _shop_event("u1", "2026-01-05T11:00:00+00:00", value=12.5),
        _shop_event("u1", "2026-01-06T11:00:00+00:00", value=7.5),
        _shop_event("u3", "2026-01-05T11:00:00+00:00"),
    )
    plan = journey.plan_experiment(lines, "checkout", expect=SHOP_EXPECT)
    assert plan.variants("a") == ["a", "b"]
    assert plan.per_user("a", "purchase", "conversion") == [1.0]
    assert plan.per_user("b", "purchase", "conversion") == [0.0, 1.0]
    assert plan.per_user("a", "purchase", "count") == [2.0]
    assert plan.per_user("a", "purchase", "revenue") == [20.0]
    assert plan.cuped_rows("purchase", "purchase", 7) == [
        ("a", 1, 1),
        ("b", 1, 0),
        ("b", 0, 1),
    ]


@pytest.mark.parametrize(
    "lines,message",
    [
        (
            _shop_plan(_shop_assign("u1", "a", T0), _shop_assign("u1", "b", T0)),
            "assigns u1 to checkout twice",
        ),
        (
            _shop_plan(_shop_assign("u1", "a", T0), _shop_event("u2", T0)),
            "tags an event with checkout before u2 is assigned to it",
        ),
        (
            _shop_plan(
                _shop_assign("u1", "a", T0),
                _shop_event("u1", "2026-01-05T09:59:59+00:00"),
            ),
            "tags an event with checkout before u1 is assigned to it",
        ),
        (_shop_plan(_shop_assign("u1", "a", T0, exp="other")), "assigns nobody"),
        (
            _shop_plan(_shop_assign("u1", "a", T0), counts={"assign": 1, "event": 3}),
            "does not count its event lines",
        ),
        (_shop_plan()[:-1], "the plan has no end line"),
    ],
)
def test_a_plan_the_loader_would_refuse_is_refused(lines, message):
    with pytest.raises(journey.JourneyRefused) as refused:
        journey.plan_experiment(lines, "checkout", expect=SHOP_EXPECT)
    assert message in str(refused.value)


def test_a_variant_the_plan_assigns_nobody_to_is_refused():
    key = journey.parse(experiment_key())
    lines = _shop_plan(_shop_assign("u1", "a", T0), _shop_assign("u2", "a", T0))
    with pytest.raises(journey.JourneyRefused, match="assigns nobody to variant 'b'"):
        journey.expected(key, key.moment("frozen"), lines)


@pytest.mark.regression
@pytest.mark.parametrize("kind", ["results", "cuped"])
def test_a_control_the_plan_assigns_nobody_to_is_refused(kind):
    """A control named as no plan line names it ("A" for "a") is refused like
    a missing treatment, for a cuped row as for a results row, never a
    KeyError."""
    data = experiment_key()
    rows = data["moment"][0]["row"]
    data["moment"][0]["row"] = [r for r in rows if r["kind"] == kind]
    data["moment"][0]["row"][0]["control"] = "A"
    data["features"] = [data["moment"][0]["row"][0]["feature"]]
    key = journey.parse(data)
    lines = _shop_plan(_shop_assign("u1", "a", T0), _shop_assign("u2", "b", T0))
    with pytest.raises(journey.JourneyRefused, match="assigns nobody to variant 'A'"):
        journey.expected(key, key.moment("frozen"), lines)


# ---------------------------------------------------------------------------
# The sample ratio check and a saved segment's results
# ---------------------------------------------------------------------------


def split_key() -> dict[str, Any]:
    """An experiment's key with one moment holding an srm row and a segment
    row."""
    key = experiment_key()
    key["features"] = ["sample ratio", "segment results"]
    key["moment"][0]["row"] = [
        {
            "id": "frozen.srm",
            "kind": "srm",
            "feature": "sample ratio",
            "tolerance": 1e-12,
            "control": "a",
            "treatment": "b",
            "allocation": [50, 50],
        },
        {
            "id": "frozen.list",
            "kind": "segment",
            "feature": "segment results",
            "tolerance": 1e-12,
            "segment": "Subscribers",
            "members_event": "signup",
            "control": "a",
            "treatment": "b",
            "allocation": [50, 50],
            "recommendation": "INCONCLUSIVE",
        },
    ]
    return key


def _srm_row(key: dict) -> dict:
    return key["moment"][0]["row"][0]


def _segment_row(key: dict) -> dict:
    return key["moment"][0]["row"][1]


def _from_the_plan(key: dict) -> None:
    key["moment"][0]["source"] = "plan"


SPLIT_REFUSALS = [
    (
        "one allocation",
        _set(_srm_row, "allocation", [100]),
        "row 'frozen.srm': 'allocation' is not what it must be",
    ),
    (
        "three allocations",
        _set(_srm_row, "allocation", [30, 30, 40]),
        "'allocation' is not what it must be",
    ),
    (
        "an allocation of 0",
        _set(_segment_row, "allocation", [0, 100]),
        "row 'frozen.list': 'allocation' is not what it must be",
    ),
    (
        "an allocation in words",
        _set(_srm_row, "allocation", "50/50"),
        "'allocation' is not what it must be",
    ),
    (
        "an allocation that is true",
        _set(_srm_row, "allocation", [True, 1]),
        "'allocation' is not what it must be",
    ),
    (
        "a recommendation the product never answers",
        _set(_segment_row, "recommendation", "SHIP"),
        "recommendation 'SHIP' is not one of SHIP_VARIANT, KEEP_CONTROL,",
    ),
    ("an srm row with no tolerance", _drop(_srm_row, "tolerance"), "no tolerance"),
    (
        "a p-value tolerance above 1e-6",
        _set(_segment_row, "tolerance", 1e-5),
        "tolerance 1e-05 is 'exact' or a number above 0 and at most 1e-06",
    ),
    (
        "a segment row with no list event",
        _drop(_segment_row, "members_event"),
        "row 'frozen.list' lacks 'members_event'",
    ),
    (
        "an unknown field in an srm row",
        _set(_srm_row, "expected", 0.5),
        "row 'frozen.srm' has unknown field 'expected'",
    ),
    (
        "the treatment is the control",
        _set(_segment_row, "treatment", "a"),
        "the treatment is the control",
    ),
    (
        "a split row and nothing planted",
        _drop(_top, "planted"),
        "computed from the history plan, but the key plants nothing",
    ),
    (
        "a split row read from the plan",
        _from_the_plan,
        "a 'srm' row cannot be read from a 'plan' moment",
    ),
]


def test_the_split_key_loads():
    key = journey.parse(split_key())
    rows = key.moment("frozen").rows
    assert [(r.kind, r.tolerance) for r in rows] == [
        ("srm", 1e-12),
        ("segment", 1e-12),
    ]
    assert rows[1].fields["allocation"] == [50, 50]
    assert key.moment("frozen").computed


@pytest.mark.parametrize(
    "change,message",
    [r[1:] for r in SPLIT_REFUSALS],
    ids=[r[0] for r in SPLIT_REFUSALS],
)
def test_a_split_key_that_could_assert_nothing_is_refused(change, message):
    key = split_key()
    change(key)
    with pytest.raises(journey.JourneyRefused) as refused:
        journey.parse(key)
    assert message in str(refused.value)


@pytest.mark.parametrize("kind", ["srm", "segment"])
def test_a_split_row_in_a_flag_s_key_is_refused(kind):
    key = small_key()
    (row,) = [r for r in split_key()["moment"][0]["row"] if r["kind"] == kind]
    key["moment"][0]["row"].append(copy.deepcopy(row) | {"feature": "rules"})
    with pytest.raises(journey.JourneyRefused, match=r"needs the key's \[experiment\]"):
        journey.parse(key)


T1 = "2026-01-05T11:00:00+00:00"


def _signup(user: str, exp: str | None = "checkout") -> dict[str, Any]:
    return {
        "v": 1,
        "kind": "event",
        "user": user,
        "exp": exp,
        "name": "signup",
        "value": None,
        "at": T1,
    }


def _split_plan(
    control: int,
    treatment: int,
    *,
    members: tuple[int, int] = (0, 0),
    outsiders: int = 0,
    third: int = 0,
) -> list[str]:
    """*control* users assigned to a, *treatment* to b and *third* to c;
    the first ``members[0]`` of a and ``members[1]`` of b sign up after their
    assignment, and *outsiders* users nobody assigned sign up, untagged."""
    records = [
        _shop_assign(f"{variant}{n}", variant, T0)
        for variant, count in (("a", control), ("b", treatment), ("c", third))
        for n in range(count)
    ]
    records += [
        _signup(f"{variant}{n}")
        for variant, count in zip("ab", members, strict=True)
        for n in range(count)
    ]
    records += [_signup(f"outside{n}", exp=None) for n in range(outsiders)]
    return _shop_plan(*records)


def _chi_square_p(observed: list[int], shares: list[float]) -> float:
    """Pearson's chi-square p-value of two counts, one degree of freedom:
    ``erfc(sqrt(statistic / 2))``, written here, not scipy's."""
    total = sum(observed)
    expected = [total * s / math.fsum(shares) for s in shares]
    statistic = math.fsum((o - e) ** 2 / e for o, e in zip(observed, expected))
    return math.erfc(math.sqrt(statistic / 2))


def test_the_split_is_counted_from_the_assignments_and_the_list_s_members():
    """The whole check counts every assigned user. The list holds everyone
    with a signup (225: 80 of a, 140 of b, 5 the experiment never assigned);
    its check counts the 220 members who are assigned, never the 5 who are
    not and never the 1,780 assigned users who are not members."""
    key = journey.parse(split_key())
    lines = _split_plan(1010, 990, members=(80, 140), outsiders=5)
    found = journey.expected(key, key.moment("frozen"), lines)
    assert found["frozen.srm"] == {
        "control_observed": 1010,
        "treatment_observed": 990,
        "p_value": pytest.approx(_chi_square_p([1010, 990], [50, 50]), rel=1e-12),
        "warning": False,
    }
    assert found["frozen.list"] == {
        "member_count": 225,
        "experiment_users": 2000,
        "experiment_srm_warning": False,
        "is_exploratory": True,
        "control_observed": 80,
        "treatment_observed": 140,
        "p_value": pytest.approx(_chi_square_p([80, 140], [50, 50]), rel=1e-12),
        "warning": True,
        "recommendation": "INCONCLUSIVE",
    }


def test_the_split_is_checked_against_the_row_s_allocation():
    data = split_key()
    lines = _split_plan(700, 300)
    _srm_row(data)["allocation"] = [70, 30]
    data["moment"][0]["row"] = [_srm_row(data)]
    data["features"] = ["sample ratio"]
    found = journey.expected(journey.parse(data), journey.parse(data).moments[0], lines)
    assert found["frozen.srm"]["p_value"] == pytest.approx(1.0)
    assert found["frozen.srm"]["warning"] is False
    _srm_row(data)["allocation"] = [50, 50]
    key = journey.parse(data)
    assert journey.expected(key, key.moments[0], lines)["frozen.srm"]["warning"]


def test_a_warning_is_a_p_value_below_0_001_not_0_01():
    key = journey.parse(split_key())
    lines = _split_plan(100, 140, members=(100, 140))
    found = journey.expected(key, key.moment("frozen"), lines)
    for row in ("frozen.srm", "frozen.list"):
        assert 0.001 < found[row]["p_value"] < 0.01
        assert found[row]["warning"] is False


def test_a_plan_with_a_third_variant_is_refused():
    key = journey.parse(split_key())
    lines = _split_plan(10, 10, members=(1, 1), third=3)
    with pytest.raises(journey.JourneyRefused, match="but the plan also assigns 'c'"):
        journey.expected(key, key.moment("frozen"), lines)


@pytest.mark.parametrize(
    "members,outsiders,message",
    [
        ((0, 0), 0, "no user of the plan has a 'signup' event"),
        ((0, 0), 3, "no member of the list is assigned to 'a' or 'b'"),
    ],
    ids=["no list", "nobody on it assigned"],
)
def test_a_list_that_is_empty_or_has_no_member_assigned_is_refused(
    members, outsiders, message
):
    key = journey.parse(split_key())
    lines = _split_plan(10, 10, members=members, outsiders=outsiders)
    with pytest.raises(journey.JourneyRefused, match=message):
        journey.expected(key, key.moment("frozen"), lines)


def _segment_alone(recommendation: str) -> journey.Key:
    data = split_key()
    _segment_row(data)["recommendation"] = recommendation
    data["moment"][0]["row"] = [_segment_row(data)]
    data["features"] = ["segment results"]
    return journey.parse(data)


@pytest.mark.parametrize(
    "whole,members",
    [((1010, 990), (80, 140)), ((1200, 800), (100, 100))],
    ids=["the list warns", "the whole test warns"],
)
def test_a_recommendation_other_than_inconclusive_under_a_warning_fails(whole, members):
    """It loads (no plan is read then), and fails when judged, even against
    a server that answers the key's word: under either warning the product
    makes the recommendation INCONCLUSIVE."""
    key = _segment_alone("CONTINUE_TESTING")
    moment = key.moment("frozen")
    want = journey.expected(key, moment, _split_plan(*whole, members=members))
    agrees = {"frozen.list": dict(want["frozen.list"])}
    report = journey.judge(key, moment, agrees, profile="core", expected_values=want)
    assert report.exit_code == 1
    assert report.lines[1] == (
        "FAIL frozen.list: recommendation 'CONTINUE_TESTING' under a sample ratio"
        " warning: the key must say INCONCLUSIVE"
    )


def test_with_no_warning_the_key_s_recommendation_is_judged_as_written():
    key = _segment_alone("CONTINUE_TESTING")
    moment = key.moment("frozen")
    want = journey.expected(key, moment, _split_plan(1010, 990, members=(100, 100)))
    assert not want["frozen.list"]["warning"]
    assert not want["frozen.list"]["experiment_srm_warning"]
    agrees = {"frozen.list": dict(want["frozen.list"])}
    report = journey.judge(key, moment, agrees, profile="core", expected_values=want)
    assert report.exit_code == 0, report.lines
    other = {"frozen.list": {**want["frozen.list"], "recommendation": "SHIP_VARIANT"}}
    report = journey.judge(key, moment, other, profile="core", expected_values=want)
    assert report.lines[1] == (
        'FAIL frozen.list: recommendation expected "CONTINUE_TESTING", got'
        ' "SHIP_VARIANT" (within 1e-12)'
    )


def _results(srm: Any, variants=(("a", "id-a"), ("b", "id-b"))) -> dict[str, Any]:
    return {
        "metrics": [
            {
                "metric_name": "Signup",
                "variants": [
                    {"variant_name": name, "variant_id": vid} for name, vid in variants
                ],
            }
        ],
        "srm": srm,
    }


CHECK = {
    "chi2": 0.2,
    "p_value": 0.6547,
    "warning": False,
    "expected": {"id-a": 1000.0, "id-b": 1000.0},
    "observed": {"id-b": 990, "id-a": 1010},
}


def test_the_check_s_counts_are_read_by_each_variant_s_id():
    row = journey.parse(split_key()).moment("frozen").rows[0]
    assert journey.observe_srm(_results(CHECK), row) == {
        "control_observed": 1010,
        "treatment_observed": 990,
        "p_value": 0.6547,
        "warning": False,
    }


@pytest.mark.parametrize(
    "variants,message",
    [
        ((("a", "id-a"),), "the results give 0 ids for variant 'b'"),
        (
            (("a", "id-a"), ("b", "id-b"), ("b", "id-c")),
            "the results give 2 ids for variant 'b'",
        ),
    ],
    ids=["no id", "two ids"],
)
def test_a_variant_with_no_id_or_two_is_not_read(variants, message):
    row = journey.parse(split_key()).moment("frozen").rows[0]
    assert journey.observe_srm(_results(CHECK, variants), row) == journey.Unread(
        message
    )


def test_no_check_in_the_answer_reads_as_nulls_and_fails():
    key = journey.parse(split_key())
    moment = key.moment("frozen")
    lines = _split_plan(1010, 990, members=(80, 140))
    want = journey.expected(key, moment, lines)
    observed = {"frozen.srm": journey.observe_srm(_results(None), moment.rows[0])}
    assert set(observed["frozen.srm"].values()) == {None}
    verdict = journey.judge_row(
        moment.rows[0], observed["frozen.srm"], want["frozen.srm"]
    )
    assert (
        verdict.problems[0] == "control_observed expected 1010, got null (within 1e-12)"
    )


def test_a_segment_answer_for_another_list_is_not_read():
    row = journey.parse(split_key()).moment("frozen").rows[1]
    body = {**_results(CHECK), "segment": {"name": "Subscribers (old)"}}
    assert journey.observe_segment(body, row) == journey.Unread(
        "the segment's results are for 'Subscribers (old)', not 'Subscribers'"
    )
