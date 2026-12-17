"""The journey checker (``tests/ground_truth/journey_check.py``) against a fake
server (httpx's MockTransport), with no database and no network.

The fake server tells the version-gated rollout as the product does at each
moment: the flag, its schedule, its safety config and audit history, and its
evaluations by the flag hash. Against it the checker passes every moment;
against each of a list of defects (a matched rule ignored, ``<=`` for ``<``,
the experiment hash, a rollback that turns the flag off, ...) some row fails,
and every row of the key fails under at least one of them, so no row passes
for any answer. The checker sends GET only, paced under 200 a minute, each
credential only in its own header; it exits 0, 1, 2 or 4 as documented, and
refuses before connecting when a credential is missing. Time is a fake clock.

A second fake server answers the experiments list, ``/results`` and the
CUPED route for ShopLab's checkout at seed 1, computing its answers from the
plan with its own reading of it, scipy and statsmodels (not the library).
The checker finds the experiment by its name and then its key, reads the
results uncached, and passes; each product defect (conversions matched by
``event_type == "conversion"``, history ignored, a cached answer, a held-out
user counted) fails a row, and every computed row fails under one.

A third answers a two-arm test's sample ratio check, the segments list and
one ID-list segment's results, from a plan written here, with its own reading
of the plan and scipy's chi-square distribution. The checker finds the
segment by its name, then its kind, in one page of the list, and passes;
each product defect (the list's check over every assigned user, the whole
check against 70/30, a held-out user counted, a cached answer, a
recommendation that ignores a warning, a list counted without its members
nobody assigned) fails a row, and every one of these rows fails under one.
None, two, a rules segment, a full page or an answer that is not a list exits
2 before the segment's results are read.
"""

from __future__ import annotations

import importlib
import io
import json
import math
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import httpx
import numpy as np
import pytest
import statsmodels.api as sm
from scipy import stats
from statsmodels.stats.proportion import confint_proportions_2indep
from statsmodels.stats.weightstats import CompareMeans, DescrStatsW

from backend.tests.unit.ground_truth.library import (
    LIBRARY_ROOT,
    generator,
    hashing,
    journey,
    replay,
)
from backend.tests.unit.scripts import shoplab_journey as shop
from backend.tests.unit.scripts import streampulse_journey as sj

# tests/ground_truth is on sys.path once library is imported.
journey_check = importlib.import_module("journey_check")

pytestmark = pytest.mark.unit

KEY_PATH = LIBRARY_ROOT / "journeys" / "version-gated-rollout.toml"
KEY = journey.load(KEY_PATH)
API_MOMENTS = [m.name for m in KEY.moments if m.source == "api"]
CHECKER = LIBRARY_ROOT / "journey_check.py"
#: Nothing listens here.
DEAD_URL = "http://127.0.0.1:58459"
#: Stand-ins with no entropy, so no secret scanner mistakes them for one.
TOKEN = "T" * 40
API_KEY = "K" * 32
ENV = {journey_check.TOKEN_VARIABLE: TOKEN, journey_check.API_KEY_VARIABLE: API_KEY}

FLAG_KEY = KEY.flag
FLAG_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:flag"))
OTHER_FLAG_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:other-flag"))
SCHEDULE_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:schedule"))
CONFIG_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:config"))
EVALUATE_PATH = journey_check.EVALUATE.format(key=FLAG_KEY)
STAGES = (5, 25, 50, 100)
EMPLOYEE = {
    "id": "grp-employees",
    "logical_operator": "AND",
    "conditions": [
        {"id": "c1", "attribute": "employee", "operator": "equals", "value": True}
    ],
}
FIXED_BUILD = {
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
P, R, C = "pending", "in_progress", "completed"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class State:
    """What the server holds at one moment of the story."""

    status: str = "active"
    percentage: int = 5
    groups: tuple[dict[str, Any], ...] = (EMPLOYEE,)
    schedule: str = "active"
    stages: tuple[str, ...] = (R, P, P, P)
    safety_stored: bool = True
    rollback: dict[str, Any] | None = None


ROLLBACK = {
    "trigger_type": "automatic",
    "previous_percentage": 25,
    "new_percentage": 5,
    "deactivated": False,
    "paused_schedules": [SCHEDULE_ID],
}
HONEST = {
    # The rollout scheduler's first tick has completed the seed's stage 1
    # (time-based, started two days ago); stage 2 starts tomorrow.
    "internal-5": State(stages=(C, P, P, P)),
    "quarter": State(percentage=25, stages=(C, R, P, P)),
    "rolled-back": State(schedule="paused", stages=(C, R, P, P), rollback=ROLLBACK),
    "fixed-build": State(
        groups=(EMPLOYEE, FIXED_BUILD),
        schedule="paused",
        stages=(C, R, P, P),
        rollback=ROLLBACK,
    ),
    "half": State(
        percentage=50,
        groups=(EMPLOYEE, FIXED_BUILD),
        stages=(C, C, R, P),
        rollback=ROLLBACK,
    ),
    "complete": State(
        percentage=100,
        groups=(),
        schedule="completed",
        stages=(C, C, C, C),
        rollback=ROLLBACK,
    ),
}
#: Defects in what the server holds, each as the moments it changes.
STATE_DEFECTS = {
    "stage started early": {
        "internal-5": {"percentage": 25, "stages": (C, R, P, P)},
    },
    # The seed's state, as before the scheduler's first tick.
    "scheduler never ticks": {"internal-5": {"stages": (R, P, P, P)}},
    # An advance that moves nothing: each moment keeps the previous one's stage
    # and percentage.
    "stage stuck": {
        "quarter": {"percentage": 5, "stages": (C, P, P, P)},
        "half": {"percentage": 5, "stages": (C, R, P, P)},
        "complete": {"percentage": 50, "schedule": "active", "stages": (C, C, R, P)},
    },
    # Nothing in the story turns the flag back on, so it stays off.
    "rollback deactivates": {
        moment: {"status": "inactive", "rollback": {**ROLLBACK, "deactivated": True}}
        for moment in ("rolled-back", "fixed-build", "half", "complete")
    },
    "schedule left active": {
        moment: {"schedule": "active", "rollback": {**ROLLBACK, "paused_schedules": []}}
        for moment in ("rolled-back", "fixed-build")
    },
    "audit percentages swapped": {
        moment: {
            "rollback": {**ROLLBACK, "previous_percentage": 5, "new_percentage": 25}
        }
        for moment in ("rolled-back", "fixed-build", "half", "complete")
    },
    "default safety config": {moment: {"safety_stored": False} for moment in HONEST},
    "rules kept": {"complete": {"groups": (EMPLOYEE, FIXED_BUILD)}},
}
#: Defects in how the server evaluates a flag.
EVALUATION_DEFECTS = (
    "rule ignored",
    "rule matches every device",
    "<=",
    "experiment hash",
)


def story(moment: str, defect: str | None = None) -> State:
    return replace(HONEST[moment], **STATE_DEFECTS.get(defect, {}).get(moment, {}))


def _semver(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _group_matches(group: dict[str, Any], context: dict[str, Any]) -> bool:
    for condition in group["conditions"]:
        attribute, value = condition["attribute"], condition["value"]
        if attribute not in context:
            return False
        if condition["operator"] == "equals" and context[attribute] != value:
            return False
        if condition["operator"] == "semver_gte" and _semver(context[attribute]) < (
            _semver(value)
        ):
            return False
    return True


def serve(state: State, user: str, context: dict[str, Any], defect: str | None):
    """``(enabled, reason)``: the flag as the server evaluates it."""
    if state.status != "active":
        return False, "inactive"
    matched = any(_group_matches(g, context) for g in state.groups)
    if defect == "rule matches every device":
        matched = bool(state.groups)
    if matched and defect != "rule ignored":
        return True, "targeting_rule"  # the story's rules carry no percentage
    if defect == "experiment hash":
        bucket = hashing.bucket(user, FLAG_KEY)
    else:
        bucket = hashing.flag_bucket(user, FLAG_KEY)
    if state.percentage <= 0:
        return False, "rollout"
    if state.percentage >= 100:
        return True, "rollout"
    inside = bucket <= state.percentage if defect == "<=" else bucket < state.percentage
    return inside, "rollout"


def _audit(state: State) -> list[dict[str, Any]]:
    """The flag's audit history, newest first as the route orders it; an older
    rollback, from a run before this one, comes first, so only the times say
    which is newest."""
    entries = [
        {
            "action_type": "safety_rollback",
            "timestamp": "2026-11-20T10:00:00",
            "new_value": json.dumps(
                {
                    "previous_percentage": 50,
                    "new_percentage": 5,
                    "deactivated": True,
                    "paused_schedules": [],
                }
            ),
        },
        {
            "action_type": "update",
            "timestamp": "2026-11-29T12:00:00",
            "new_value": "{}",
        },
    ]
    if state.rollback is not None:
        entries.append(
            {
                "action_type": "safety_rollback",
                "timestamp": "2026-11-29T11:00:00.250000",
                "new_value": json.dumps(state.rollback, sort_keys=True),
            }
        )
    return entries


@dataclass
class FakeServer:
    """The routes the checker reads, answering the story at ``moment``.
    ``script`` holds answers to give first, per path: an ``httpx.Response`` or
    an exception to raise."""

    clock: Clock
    moment: str = "internal-5"
    defect: str | None = None
    sent: list[tuple[float, httpx.Request]] = field(default_factory=list)
    script: dict[str, list[Any]] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((self.clock.now, request))
        path = request.url.path
        if self.script.get(path):
            answer = self.script[path].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        state = story(self.moment, self.defect)
        params = request.url.params
        if path == EVALUATE_PATH:
            if request.headers.get("X-API-Key") != API_KEY:
                return httpx.Response(401, json={"detail": "API key missing"})
            context = json.loads(params["context"])
            enabled, reason = serve(state, params["user_id"], context, self.defect)
            return httpx.Response(
                200,
                json={
                    "key": FLAG_KEY,
                    "enabled": enabled,
                    "value": enabled,
                    "value_type": "boolean",
                    "config": None,
                    "reason": reason,
                },
            )
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "Not authenticated"})
        if path == journey_check.FLAGS:
            assert params["search"] == FLAG_KEY
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": OTHER_FLAG_ID, "key": f"{FLAG_KEY}_beta"},
                        {"id": FLAG_ID, "key": FLAG_KEY},
                    ],
                    "total": 2,
                },
            )
        if path == journey_check.FLAG.format(id=FLAG_ID):
            rules = (
                {"logical_operator": "OR", "groups": list(state.groups)}
                if state.groups
                else {}
            )
            return httpx.Response(
                200,
                json={
                    "id": FLAG_ID,
                    "key": FLAG_KEY,
                    "status": state.status,
                    "is_active": state.status == "active",
                    "rollout_percentage": state.percentage,
                    "targeting_rules": rules,
                },
            )
        if path == journey_check.SCHEDULES:
            items = []
            if params.get("feature_flag_id") == FLAG_ID:
                stages = [
                    {"stage_order": n, "target_percentage": t, "status": s}
                    for n, (t, s) in enumerate(zip(STAGES, state.stages), 1)
                ]
                items = [
                    {
                        "id": SCHEDULE_ID,
                        "feature_flag_id": FLAG_ID,
                        "status": state.schedule,
                        "stages": stages[::-1],
                    }
                ]
            return httpx.Response(200, json={"items": items, "total": len(items)})
        if path == journey_check.SAFETY.format(id=FLAG_ID):
            if state.safety_stored:
                body = {
                    "id": CONFIG_ID,
                    "feature_flag_id": FLAG_ID,
                    "enabled": True,
                    "rollback_percentage": 5,
                    "metrics": {
                        "error_rate": {
                            "warning_threshold": 0.02,
                            "critical_threshold": 0.05,
                            "comparison_type": "greater_than",
                        }
                    },
                }
            else:
                body = {
                    "id": journey.NIL_ID,
                    "feature_flag_id": FLAG_ID,
                    "enabled": True,
                    "rollback_percentage": 0,
                    "metrics": {},
                }
            return httpx.Response(200, json=body)
        if path == journey_check.AUDIT.format(id=FLAG_ID):
            return httpx.Response(200, json=_audit(state))
        return httpx.Response(404, json={"detail": "Not Found"})

    def paths(self) -> list[str]:
        return [request.url.path for _, request in self.sent]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def server(clock: Clock) -> FakeServer:
    return FakeServer(clock)


def run(
    server: FakeServer,
    clock: Clock,
    *args: str,
    moment: str = "internal-5",
    environ: dict[str, str] | None = None,
    key: str | os.PathLike = KEY_PATH,
    url: str = DEAD_URL,
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    argv = [str(key), "--moment", moment, "--api-url", url, "--profile", "core", *args]
    code = journey_check.main(
        argv,
        environ=ENV if environ is None else environ,
        transport=httpx.MockTransport(server),
        clock=clock.time,
        sleep=clock.sleep,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# An honest server passes; each defect fails a row; every row fails under one
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("moment", API_MOMENTS)
def test_an_honest_server_passes_every_moment(server, clock, moment):
    server.moment = moment
    code, out, err = run(server, clock, moment=moment)
    rows = len(KEY.moment(moment).rows)
    assert (code, err) == (0, ""), out + err
    assert out.splitlines()[-2:] == [f"{rows} of {rows} assertions passed", "PASS"]


def _failed_rows(moment: str, defect: str | None, clock: Clock) -> set[str]:
    server = FakeServer(clock, moment=moment, defect=defect)
    with httpx.Client(
        base_url=DEAD_URL, transport=httpx.MockTransport(server)
    ) as client:
        reader = journey_check.Reader(
            client,
            FLAG_KEY,
            token=TOKEN,
            api_key=API_KEY,
            clock=clock.time,
            sleep=clock.sleep,
        )
        observations = reader.observe(KEY.moment(moment))
    report = journey.judge(KEY, KEY.moment(moment), observations, profile="core")
    return {v.row_id for v in report.verdicts if not v.passed}


def _plan_failures(lines: list[str]) -> set[str]:
    plan = KEY.moment("plan")
    # Any start line: the defect is the plan's content, not its name.
    shares = journey.plan_adoption(lines, KEY.planted.version, expect={})
    report = journey.judge(
        KEY, plan, journey.observe_plan(plan, shares), profile="core"
    )
    return {v.row_id for v in report.verdicts if not v.passed}


def test_every_row_fails_under_at_least_one_defect(clock):
    for moment in API_MOMENTS:
        assert _failed_rows(moment, None, clock) == set(), moment
    honest_plan = sj.plan_text(scenario=sj.ADOPTION, days=KEY.planted.days)
    assert _plan_failures(honest_plan.splitlines()) == set()

    moved: dict[str, set[str]] = {}
    for defect in (*STATE_DEFECTS, *EVALUATION_DEFECTS):
        moved[defect] = set().union(
            *(_failed_rows(moment, defect, clock) for moment in API_MOMENTS)
        )
    # A plan with no adoption curve: the same arrivals, a fifth of them on
    # 3.2.1 from the first day.
    baseline = sj.plan_text(scenario=sj.BASELINE, days=KEY.planted.days)
    moved["baseline plan"] = _plan_failures(baseline.splitlines())

    caught = set().union(*moved.values())
    still = [
        f"{row.id} does not move"
        for moment in KEY.moments
        for row in moment.rows
        if row.id not in caught
    ]
    assert still == [], "\n".join(still)
    idle = [defect for defect, rows in moved.items() if not rows]
    assert idle == [], f"defects that fail no row: {idle}"


# ---------------------------------------------------------------------------
# What the checker sends
# ---------------------------------------------------------------------------


def test_the_checker_sends_get_only(server, clock):
    for moment in API_MOMENTS:
        server.moment = moment
        run(server, clock, moment=moment)
    assert server.sent
    assert {request.method for _, request in server.sent} == {"GET"}


def test_each_credential_goes_only_in_its_own_header(server, clock):
    outputs = []
    for moment in API_MOMENTS:
        server.moment = moment
        code, out, err = run(server, clock, moment=moment)
        assert code == 0
        outputs.append(out + err)
    for _, request in server.sent:
        assert TOKEN not in str(request.url) and API_KEY not in str(request.url)
        if request.url.path == EVALUATE_PATH:
            assert request.headers["X-API-Key"] == API_KEY
            assert "Authorization" not in request.headers
        else:
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            assert "X-API-Key" not in request.headers
        for name, value in request.headers.items():
            if name.lower() not in ("authorization", "x-api-key"):
                assert TOKEN not in value and API_KEY not in value
    text = "".join(outputs)
    assert TOKEN not in text and API_KEY not in text


def test_the_reads_are_paced_under_200_a_minute(server, clock):
    run(server, clock, moment="half")
    times = [at for at, _ in server.sent]
    # The flag list, the flag, its schedule and seven evaluations.
    assert len(times) == 10
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert min(gaps) >= journey_check.MIN_INTERVAL - 1e-9
    assert 60 / journey_check.MIN_INTERVAL < 200


@dataclass
class LateScheduler(FakeServer):
    """The seed's schedule (stage 1 in progress) for the first ``late`` reads
    of the schedule list, the scheduler's first tick after that."""

    late: int = 3
    schedule_reads: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == journey_check.SCHEDULES:
            self.schedule_reads += 1
            unsettled = self.schedule_reads <= self.late
            self.defect = "scheduler never ticks" if unsettled else None
        return super().__call__(request)


def test_a_settling_moment_waits_for_the_scheduler_s_first_tick(clock):
    server = LateScheduler(clock, late=3)
    started = clock.now
    code, out, _ = run(server, clock)
    assert code == 0, out
    assert out.splitlines()[-2:] == ["9 of 9 assertions passed", "PASS"]
    assert server.schedule_reads == 4
    assert clock.sleeps.count(journey_check.SETTLE_INTERVAL) == 3
    # Every other read is made once, after the schedule settled.
    assert server.paths().count(EVALUATE_PATH) == 6
    assert server.paths().count(journey_check.FLAGS) == 1
    assert clock.now - started < KEY.moment("internal-5").settle_seconds


def test_a_schedule_that_never_settles_fails_once_the_wait_is_over(clock):
    server = LateScheduler(clock, late=10_000)
    settle = KEY.moment("internal-5").settle_seconds
    started = clock.now
    code, out, _ = run(server, clock)
    assert code == 1
    assert "FAIL internal-5.schedule: in_progress expected [], got [1]" in out
    assert out.splitlines()[-2:] == ["8 of 9 assertions passed", "FAIL"]
    assert server.schedule_reads <= settle / journey_check.SETTLE_INTERVAL + 2
    assert settle <= clock.now - started < settle + 60


def test_each_read_is_made_once_and_only_those_the_moment_needs(server, clock):
    server.moment = "rolled-back"
    run(server, clock, moment="rolled-back")
    paths = server.paths()
    assert paths.count(journey_check.FLAGS) == 1
    assert paths.count(journey_check.SCHEDULES) == 1
    assert paths.count(journey_check.AUDIT.format(id=FLAG_ID)) == 1
    assert journey_check.SAFETY.format(id=FLAG_ID) not in paths
    assert paths.count(EVALUATE_PATH) == 6


# ---------------------------------------------------------------------------
# Exit statuses
# ---------------------------------------------------------------------------


def test_a_429_fails_its_row_naming_the_route_and_is_not_sent_again(server, clock):
    server.script[EVALUATE_PATH] = [
        httpx.Response(429, json={"detail": "Too Many Requests"})
    ]
    code, out, _ = run(server, clock)
    assert code == 1
    assert (
        "FAIL internal-5.sp-iphone-15-us-premium: GET"
        " /api/v1/feature-flags/evaluate/{key} answered 429" in out
    )
    assert out.splitlines()[-2:] == ["8 of 9 assertions passed", "FAIL"]
    assert server.paths().count(EVALUATE_PATH) == 6


def test_a_flag_list_that_fails_fails_the_rows_that_need_it(server, clock):
    server.script[journey_check.FLAGS] = [httpx.Response(500, json={})]
    code, out, _ = run(server, clock)
    assert code == 1
    for row in ("flag", "schedule", "safety-config"):
        assert f"FAIL internal-5.{row}: GET /api/v1/feature-flags/ answered 500" in out


def test_no_answer_exits_4(server, clock):
    server.script[journey_check.FLAGS] = [httpx.ConnectError("connection refused")]
    code, out, err = run(server, clock)
    assert code == 4 and out == ""
    assert (
        err == "unreachable: GET /api/v1/feature-flags/ got no answer (ConnectError)\n"
    )


def test_a_missing_credential_exits_2_before_any_request(server, clock):
    for environ in ({}, {journey_check.TOKEN_VARIABLE: TOKEN}):
        code, out, err = run(server, clock, environ=environ)
        assert code == 2 and out == ""
        assert journey_check.API_KEY_VARIABLE in err
    assert server.sent == []


def test_no_api_url_exits_2_before_any_request(server, clock, capsys):
    out, err = io.StringIO(), io.StringIO()
    argv = [str(KEY_PATH), "--moment", "internal-5", "--profile", "core"]
    code = journey_check.main(
        argv,
        environ=ENV,
        transport=httpx.MockTransport(server),
        clock=clock.time,
        sleep=clock.sleep,
        out=out,
        err=err,
    )
    assert code == 2
    assert "--api-url" in capsys.readouterr().err
    assert server.sent == []


#: Each URL breaks one rule only, so each clause of the check has its own case.
REFUSED_URLS = {
    "a user": "http://reader:pw-placeholder@127.0.0.1:58459",
    "a path": "http://127.0.0.1:58459/api",
    "a query": "http://127.0.0.1:58459/?x=1",
    "a fragment": "http://127.0.0.1:58459/#top",
    "another scheme": "ftp://127.0.0.1:58459",
    "no scheme": "127.0.0.1:58459",
}


@pytest.mark.parametrize(
    "url", list(REFUSED_URLS.values()), ids=list(REFUSED_URLS.keys())
)
def test_a_url_with_a_user_path_query_fragment_or_other_scheme_is_refused(
    server, clock, url
):
    code, out, err = run(server, clock, url=url)
    assert code == 2 and out == ""
    assert "pw-placeholder" not in err
    assert server.sent == []


def test_a_url_with_a_trailing_slash_is_accepted(server, clock):
    code, out, _ = run(server, clock, url=DEAD_URL + "/")
    assert code == 0, out


@pytest.mark.parametrize(
    "variable,value",
    [
        (journey_check.TOKEN_VARIABLE, "T" * 39 + "é"),
        (journey_check.API_KEY_VARIABLE, "K" * 31 + "é"),
        (journey_check.API_KEY_VARIABLE, "K" * 16 + " " + "K" * 15),
        (journey_check.TOKEN_VARIABLE, "T" * 20 + "\n" + "T" * 19),
    ],
    ids=[
        "non-ASCII token",
        "non-ASCII key",
        "key with a space",
        "token with a newline",
    ],
)
def test_a_credential_that_is_not_printable_ascii_exits_2_before_any_request(
    server, clock, variable, value
):
    code, out, err = run(server, clock, environ={**ENV, variable: value})
    assert code == 2 and out == ""
    assert err.startswith(f"refused: {variable} must be printable ASCII")
    assert value not in err and value[:8] not in err
    assert server.sent == []


def test_the_client_takes_nothing_from_the_environment(server, clock, monkeypatch):
    made: list[dict] = []
    real = journey_check.httpx.Client

    def client(**kwargs):
        made.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(journey_check.httpx, "Client", client)
    code, _, _ = run(server, clock)
    assert code == 0
    (kwargs,) = made
    assert kwargs["trust_env"] is False
    assert kwargs["follow_redirects"] is False


def test_a_refused_key_or_moment_exits_2(server, clock, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('owner = "x"\n' + KEY_PATH.read_text(encoding="utf-8"))
    code, _, err = run(server, clock, key=bad)
    assert code == 2 and "the key has unknown field 'owner'" in err
    code, _, err = run(server, clock, moment="day-9")
    assert code == 2 and "the key has no moment 'day-9'" in err
    assert server.sent == []


def test_a_ledger_the_library_refuses_exits_2(server, clock, tmp_path):
    bad = tmp_path / "ledger.jsonl"
    bad.write_text("not a ledger\n")
    code, out, err = run(server, clock, "--ledger", str(bad))
    assert code == 2 and out == ""
    assert err.startswith("refused: the ledger is refused: ")
    assert server.sent == []


def test_a_ledger_the_library_reads_is_accepted(server, clock, tmp_path):
    scenario = generator.Scenario(
        name="journey",
        experiment_key="gt-journey",
        arms=(generator.Arm("control", 50, 0.3), generator.Arm("treatment", 50, 0.3)),
        users=10,
        event_name="purchase",
        metrics=(generator.Metric("buyers", "purchase", "conversion"),),
    )
    good = tmp_path / "ledger.jsonl"
    good.write_text(replay(generator.simulate(1, scenario)))
    code, out, _ = run(server, clock, "--ledger", str(good))
    assert code == 0, out


def test_the_plan_moment_reads_the_plan_and_no_server(server, clock, tmp_path):
    plan = tmp_path / "plan.jsonl"
    plan.write_text(sj.plan_text(scenario=sj.ADOPTION, days=KEY.planted.days))
    code, out, err = run(server, clock, "--plan", str(plan), moment="plan", environ={})
    assert (code, err) == (0, "")
    assert out.splitlines()[-2:] == ["15 of 15 assertions passed", "PASS"]
    assert server.sent == []


def test_a_plan_moment_without_a_plan_or_with_another_run_s_exits_2(
    server, clock, tmp_path
):
    code, _, err = run(server, clock, moment="plan")
    assert code == 2 and "give --plan" in err
    baseline = tmp_path / "plan.jsonl"
    baseline.write_text(sj.plan_text(scenario=sj.BASELINE, days=KEY.planted.days))
    code, _, err = run(server, clock, "--plan", str(baseline), moment="plan")
    assert code == 2
    assert "start line says scenario 'baseline'; the key says 'adoption'" in err


def _daily_key(tmp_path) -> str:
    text = KEY_PATH.read_text(encoding="utf-8")
    marker = 'name = "internal-5"\nsource = "api"\n'
    assert marker in text
    path = tmp_path / "daily.toml"
    path.write_text(text.replace(marker, marker + "daily = true\n"))
    return str(path)


def test_a_daily_moment_needs_its_tail_and_a_split_tail_reads_nothing(
    server, clock, tmp_path
):
    daily = _daily_key(tmp_path)
    code, _, err = run(server, clock, key=daily)
    assert code == 2 and "is daily" in err
    split = (
        "--tail-started",
        "2026-11-29T23:59:30Z",
        "--tail-ended",
        "2026-11-30T00:00:30Z",
    )
    code, out, _ = run(server, clock, *split, key=daily)
    assert code == 1
    assert out.count("the live tail spans two UTC dates; daily rows not judged") == 9
    assert server.sent == []
    same = (
        "--tail-started",
        "2026-11-29T00:00:30Z",
        "--tail-ended",
        "2026-11-29T23:59:30Z",
    )
    code, out, _ = run(server, clock, *same, key=daily)
    assert code == 0, out


def test_a_profile_the_journey_does_not_apply_to(server, clock, tmp_path):
    text = KEY_PATH.read_text(encoding="utf-8")
    applies = 'applies_to = ["core", "full"]\n'
    full_only = tmp_path / "full-only.toml"
    full_only.write_text(text.replace(applies, 'applies_to = ["full"]\n'))
    code, out, _ = run(server, clock, key=full_only)
    assert code == 1 and "gives no reason" in out
    reason = tmp_path / "with-reason.toml"
    reason.write_text(
        text.replace(
            applies,
            'applies_to = ["full"]\nnot_applicable = {core = "a full-profile route"}\n',
        )
    )
    code, out, _ = run(server, clock, key=reason)
    assert code == 0
    assert "NOT APPLICABLE on core: a full-profile route" in out
    assert server.sent == []


def test_as_a_program_with_no_credentials_it_exits_2_and_connects_nowhere():
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CHECKER),
            str(KEY_PATH),
            "--moment",
            "internal-5",
            "--api-url",
            DEAD_URL,
            "--profile",
            "core",
        ],
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    # 4 would mean it tried the dead URL.
    assert result.returncode == 2, result.stdout + result.stderr
    assert journey_check.TOKEN_VARIABLE in result.stderr
    assert "unreachable" not in result.stdout + result.stderr


# ---------------------------------------------------------------------------
# An experiment's key: the lookup, /results and the CUPED route
# ---------------------------------------------------------------------------

CHECKOUT = shop.traffic.CHECKOUT_KEY
RETURNING = shop.traffic._scenarios.SCENARIOS["checkout-returning"]
EXPERIMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:experiment"))
DECOY_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:decoy"))
SEARCH = "Checkout flow"
EXPERIMENT_KEY_TEXT = f"""
journey = "checkout-cuped"
app = "shoplab"
title = "One-page checkout, as the checker reads it"
applies_to = ["core", "full"]
features = ["results", "variance reduction"]

[experiment]
key = "{CHECKOUT}"
search = "{SEARCH}"
confidence_level = 0.95
correction_method = "benjamini_hochberg"

[planted]
scenario = "checkout-returning"
seed = 1
days = 14

[[moment]]
name = "frozen"
source = "api"

[[moment.row]]
id = "frozen.purchase"
kind = "results"
feature = "results"
tolerance = 1e-9
metric = "Purchase"
event = "purchase"
metric_type = "conversion"
control = "standard"
treatment = "one_page"

[[moment.row]]
id = "frozen.order-value"
kind = "results"
feature = "results"
tolerance = 1e-9
metric = "Order value"
event = "purchase"
metric_type = "revenue"
control = "standard"
treatment = "one_page"

[[moment.row]]
id = "frozen.cuped"
kind = "cuped"
feature = "variance reduction"
tolerance = 1e-9
metric = "Purchase"
event = "purchase"
covariate_event = "purchase"
lookback_days = 7
control = "standard"
treatment = "one_page"
"""
COMPUTED_ROWS = {"frozen.purchase", "frozen.order-value", "frozen.cuped"}
#: Defects in what the server computes, each fails a computed row.
PRODUCT_DEFECTS = (
    "conversions matched by event_type",
    "history ignored",
    "cached answer",
    "held-out user counted",
)


@dataclass(frozen=True)
class Shopper:
    variant: str
    x: int
    y: int
    revenue: float


def _shoppers(text: str) -> dict[str, Shopper]:
    """The checkout's users from the plan, read here on their own: the
    variant of each ``assign`` line, a purchase tagged with the checkout after
    it (and the total of its values), and any purchase in the 7 days before
    it."""
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    assigned = {
        r["user"]: (r["variant"], datetime.fromisoformat(r["at"]))
        for r in records
        if r["kind"] == "assign" and r["exp"] == CHECKOUT
    }
    revenue: dict[str, float] = {}
    history: set[str] = set()
    for r in records:
        if r["kind"] != "event" or r["name"] != "purchase" or r["user"] not in assigned:
            continue
        at = datetime.fromisoformat(r["at"])
        variant_at = assigned[r["user"]][1]
        if r["exp"] == CHECKOUT:
            revenue[r["user"]] = revenue.get(r["user"], 0.0) + (r["value"] or 0.0)
        if variant_at - timedelta(days=7) <= at < variant_at:
            history.add(r["user"])
    return {
        user: Shopper(
            variant,
            int(user in history),
            int(user in revenue),
            revenue.get(user, 0.0),
        )
        for user, (variant, _) in assigned.items()
    }


def _arms(shoppers: dict[str, Shopper]) -> tuple[list[Shopper], list[Shopper]]:
    ordered = [shoppers[u] for u in sorted(shoppers)]
    return (
        [s for s in ordered if s.variant == "standard"],
        [s for s in ordered if s.variant == "one_page"],
    )


def _results_body(shoppers: dict[str, Shopper]) -> dict[str, Any]:
    control, treatment = _arms(shoppers)
    n_c, n_t = len(control), len(treatment)
    k_c, k_t = sum(s.y for s in control), sum(s.y for s in treatment)
    low, high = confint_proportions_2indep(
        k_t, n_t, k_c, n_c, method="newcomb", compare="diff", alpha=0.05
    )
    p = float(stats.fisher_exact([[k_t, n_t - k_t], [k_c, n_c - k_c]])[1])
    purchase = [
        {"variant_name": "standard", "sample_size": n_c, "conversions": k_c},
        {
            "variant_name": "one_page",
            "sample_size": n_t,
            "conversions": k_t,
            "absolute_difference": k_t / n_t - k_c / n_c,
            "absolute_difference_ci": [float(low), float(high)],
            "p_value": p,
            # One treatment: Benjamini-Hochberg leaves its p-value as it is.
            "adjusted_p_value": p,
            "is_significant": p < 0.05,
        },
    ]
    r_c = np.array([s.revenue for s in control])
    r_t = np.array([s.revenue for s in treatment])
    if r_c.std() == 0 and r_t.std() == 0:
        interval = None
    else:
        compared = CompareMeans(DescrStatsW(r_t), DescrStatsW(r_c))
        interval = [float(v) for v in compared.tconfint_diff(0.05, usevar="unequal")]
    order_value = [
        {"variant_name": "standard", "sample_size": n_c, "conversions": k_c},
        {
            "variant_name": "one_page",
            "sample_size": n_t,
            "conversions": k_t,
            "absolute_difference": float(r_t.mean() - r_c.mean()),
            "absolute_difference_ci": interval,
            "p_value": 0.026,
            "adjusted_p_value": 0.026,
            "is_significant": True,
        },
    ]
    return {
        "experiment_id": EXPERIMENT_ID,
        "confidence_level": 0.95,
        "correction_method": "benjamini_hochberg",
        "metrics": [
            {"metric_name": "Purchase", "variants": purchase},
            {"metric_name": "Order value", "variants": order_value},
        ],
    }


def _cuped_body(shoppers: dict[str, Shopper]) -> dict[str, Any]:
    control, treatment = _arms(shoppers)
    everyone = control + treatment
    row: dict[str, Any] = {
        "metric_name": "Purchase",
        "variant_name": "one_page",
        "control_sample_size": len(control),
        "treatment_sample_size": len(treatment),
        "covariate_event_name": "purchase",
        "is_significant": False,
        "unavailable_reason": None,
    }
    y = np.array([float(s.y) for s in everyone])
    if y.std() == 0:
        row["unavailable_reason"] = "no_variation"
    else:
        arm = np.array([float(s.variant == "one_page") for s in everyone])
        x = np.array([float(s.x) for s in everyone])
        with_x = sm.OLS(y, np.column_stack([np.ones(len(y)), arm, x])).fit()
        alone = sm.OLS(y, np.column_stack([np.ones(len(y)), arm])).fit()
        n_c = len(control)

        def variance(fit) -> float:
            parts = (fit.resid[:n_c], fit.resid[n_c:])
            return sum(float(np.var(p, ddof=1)) / len(p) for p in parts)

        theta, effect = float(with_x.params[2]), float(with_x.params[1])
        se = math.sqrt(variance(with_x))
        z = float(stats.norm.ppf(0.975))
        p = float(2 * stats.norm.sf(abs(effect) / se))
        overall = x.mean()
        row.update(
            theta=theta,
            adjusted_control_mean=float(
                y[:n_c].mean() - theta * (x[:n_c].mean() - overall)
            ),
            adjusted_treatment_mean=float(
                y[n_c:].mean() - theta * (x[n_c:].mean() - overall)
            ),
            adjusted_effect=effect,
            adjusted_se=se,
            adjusted_p_value=p,
            corrected_p_value=p,
            adjusted_ci_lower=effect - z * se,
            adjusted_ci_upper=effect + z * se,
            unadjusted_effect=float(y[n_c:].mean() - y[:n_c].mean()),
            unadjusted_se=math.sqrt(variance(alone)),
            variance_reduction_pct=100 * (1 - variance(with_x) / variance(alone)),
            covariate_coverage_pct=100 * float(x.mean()),
            is_significant=p < 0.05,
        )
    return {
        "experiment_id": EXPERIMENT_ID,
        "method": "cuped",
        "confidence_level": 0.95,
        "correction_method": "benjamini_hochberg",
        "covariate_lookback_days": 7,
        "metrics": [
            row,
            {
                "metric_name": "Order value",
                "variant_name": "one_page",
                "unavailable_reason": "not_a_proportion_metric",
            },
        ],
    }


def _with_defect(shoppers: dict[str, Shopper], defect: str | None, *, cached: bool):
    if cached or defect == "cached answer":
        # Computed before the last users' rows were in.
        keep = sorted(shoppers)[: len(shoppers) - 25]
        shoppers = {u: shoppers[u] for u in keep}
    if defect == "conversions matched by event_type":
        # The loader stores the event's own name ("purchase"): none match.
        shoppers = {u: replace(s, y=0, revenue=0.0) for u, s in shoppers.items()}
    if defect == "history ignored":
        shoppers = {u: replace(s, x=0) for u, s in shoppers.items()}
    if defect == "held-out user counted":
        shoppers = {**shoppers, "held-out-1": Shopper("standard", 0, 1, 40.0)}
    return shoppers


@dataclass
class ExperimentServer:
    """The experiments list, ``/results`` and the CUPED route for the
    checkout at seed 1. ``listed`` is what the search lists; a ``/results``
    read without ``use_cache=false`` gets the cached answer."""

    clock: Clock
    shoppers: dict[str, Shopper]
    defect: str | None = None
    listed: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"id": DECOY_ID, "key": f"{CHECKOUT}_holiday", "name": "Checkout flow v2"},
            {"id": EXPERIMENT_ID, "key": CHECKOUT, "name": "Checkout flow"},
        ]
    )
    total: int | None = None
    sent: list[tuple[float, httpx.Request]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((self.clock.now, request))
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "Not authenticated"})
        path, params = request.url.path, request.url.params
        if path == journey_check.EXPERIMENTS:
            total = len(self.listed) if self.total is None else self.total
            return httpx.Response(200, json={"items": self.listed, "total": total})
        if path == journey_check.RESULTS.format(id=EXPERIMENT_ID):
            cached = params.get("use_cache") != "false"
            shoppers = _with_defect(self.shoppers, self.defect, cached=cached)
            return httpx.Response(200, json=_results_body(shoppers))
        if path == journey_check.CUPED.format(id=EXPERIMENT_ID):
            shoppers = _with_defect(self.shoppers, self.defect, cached=False)
            return httpx.Response(200, json=_cuped_body(shoppers))
        return httpx.Response(404, json={"detail": "Experiment not found"})

    def paths(self) -> list[str]:
        return [request.url.path for _, request in self.sent]


@pytest.fixture(scope="module")
def checkout_plan() -> str:
    return shop.plan_text(RETURNING)


@pytest.fixture(scope="module")
def checkout_shoppers(checkout_plan) -> dict[str, Shopper]:
    return _shoppers(checkout_plan)


@pytest.fixture
def experiment_files(tmp_path, checkout_plan) -> tuple[str, str]:
    key = tmp_path / "checkout.toml"
    key.write_text(EXPERIMENT_KEY_TEXT, encoding="utf-8")
    plan = tmp_path / "plan.jsonl"
    plan.write_text(checkout_plan, encoding="utf-8")
    return str(key), str(plan)


def run_experiment(
    server: ExperimentServer,
    files: tuple[str, str],
    *args: str,
    environ: dict[str, str] | None = None,
    key: str | None = None,
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    key_path, plan = files
    argv = [
        key or key_path,
        "--moment",
        "frozen",
        "--api-url",
        DEAD_URL,
        "--profile",
        "core",
        *(args or ("--plan", plan)),
    ]
    code = journey_check.main(
        argv,
        environ={journey_check.TOKEN_VARIABLE: TOKEN} if environ is None else environ,
        transport=httpx.MockTransport(server),
        clock=server.clock.time,
        sleep=server.clock.sleep,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def test_the_checkout_key_passes_an_honest_server_with_the_token_alone(
    clock, checkout_shoppers, experiment_files
):
    server = ExperimentServer(clock, checkout_shoppers)
    code, out, err = run_experiment(server, experiment_files)
    assert (code, err) == (0, ""), out + err
    assert out.splitlines()[-2:] == ["3 of 3 assertions passed", "PASS"]
    # No evaluate row, so no app key was asked for or sent.
    assert all("X-API-Key" not in request.headers for _, request in server.sent)
    assert {request.method for _, request in server.sent} == {"GET"}


def test_the_experiment_is_searched_by_name_and_results_read_uncached(
    clock, checkout_shoppers, experiment_files
):
    server = ExperimentServer(clock, checkout_shoppers)
    run_experiment(server, experiment_files)
    (lookup,) = [r for _, r in server.sent if r.url.path == journey_check.EXPERIMENTS]
    assert dict(lookup.url.params) == {"search": SEARCH}
    (results,) = [
        r
        for _, r in server.sent
        if r.url.path == journey_check.RESULTS.format(id=EXPERIMENT_ID)
    ]
    assert dict(results.url.params) == {"use_cache": "false"}
    assert server.paths() == [
        journey_check.EXPERIMENTS,
        journey_check.RESULTS.format(id=EXPERIMENT_ID),
        journey_check.CUPED.format(id=EXPERIMENT_ID),
    ]
    times = [at for at, _ in server.sent]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert min(gaps) >= journey_check.MIN_INTERVAL - 1e-9


def _computed_failures(
    plan: str, shoppers: dict[str, Shopper], defect: str | None, clock: Clock
) -> set[str]:
    key = journey.loads(EXPERIMENT_KEY_TEXT)
    moment = key.moment("frozen")
    want = journey.expected(key, moment, plan.splitlines())
    server = ExperimentServer(clock, shoppers, defect=defect)
    with httpx.Client(base_url=DEAD_URL, transport=httpx.MockTransport(server)) as c:
        reader = journey_check.Reader(
            c,
            None,
            token=TOKEN,
            api_key="",
            experiment=key.experiment,
            clock=clock.time,
            sleep=clock.sleep,
        )
        observations = reader.observe(moment)
    report = journey.judge(
        key, moment, observations, profile="core", expected_values=want
    )
    return {v.row_id for v in report.verdicts if not v.passed}


def test_each_product_defect_fails_a_row_and_every_computed_row_fails_once(
    clock, checkout_plan, checkout_shoppers
):
    assert _computed_failures(checkout_plan, checkout_shoppers, None, clock) == set()
    moved = {
        defect: _computed_failures(checkout_plan, checkout_shoppers, defect, clock)
        for defect in PRODUCT_DEFECTS
    }
    assert all(moved.values()), moved
    assert set().union(*moved.values()) == COMPUTED_ROWS, moved
    assert moved["history ignored"] == {"frozen.cuped"}
    assert moved["held-out user counted"] == COMPUTED_ROWS


@pytest.mark.parametrize("defect", PRODUCT_DEFECTS)
def test_the_checker_fails_on_each_product_defect(
    clock, checkout_shoppers, experiment_files, defect
):
    server = ExperimentServer(clock, checkout_shoppers, defect=defect)
    code, out, _ = run_experiment(server, experiment_files)
    assert code == 1, out
    assert out.splitlines()[-1] == "FAIL"


def test_a_cached_answer_names_the_counts_that_moved(
    clock, checkout_shoppers, experiment_files
):
    server = ExperimentServer(clock, checkout_shoppers, defect="cached answer")
    code, out, _ = run_experiment(server, experiment_files)
    assert code == 1
    assert "FAIL frozen.purchase: control_users expected" in out
    assert "(within 1e-09)" in out


@pytest.mark.parametrize(
    "listed,total,count",
    [
        ([{"id": DECOY_ID, "key": f"{CHECKOUT}_holiday"}], None, 0),
        ([], None, 0),
        (
            [
                {"id": DECOY_ID, "key": CHECKOUT},
                {"id": EXPERIMENT_ID, "key": CHECKOUT},
            ],
            None,
            2,
        ),
    ],
    ids=["only another key", "nothing", "the key twice"],
)
def test_no_single_experiment_with_the_key_exits_2_naming_the_count(
    clock, checkout_shoppers, experiment_files, listed, total, count
):
    server = ExperimentServer(clock, checkout_shoppers, listed=listed, total=total)
    code, out, err = run_experiment(server, experiment_files)
    assert (code, out) == (2, "")
    assert f"lists {count} experiments with key {CHECKOUT}" in err
    assert server.paths() == [journey_check.EXPERIMENTS]


def test_a_search_matching_more_than_its_page_exits_2(
    clock, checkout_shoppers, experiment_files
):
    server = ExperimentServer(clock, checkout_shoppers, total=101)
    code, out, err = run_experiment(server, experiment_files)
    assert (code, out) == (2, "")
    assert "matched 101 experiments" in err
    assert server.paths() == [journey_check.EXPERIMENTS]


def test_a_computed_moment_needs_the_plan_of_the_planted_run(
    clock, checkout_shoppers, experiment_files, tmp_path
):
    server = ExperimentServer(clock, checkout_shoppers)
    key, _ = experiment_files
    # Any argument list replaces run_experiment's --plan.
    code, _, err = run_experiment(server, experiment_files, "--profile", "core")
    assert code == 2 and "give --plan" in err
    other = tmp_path / "seed-2.jsonl"
    other.write_text(shop.plan_text(RETURNING, seed=2), encoding="utf-8")
    code, _, err = run_experiment(server, experiment_files, "--plan", str(other))
    assert code == 2
    assert "the plan is refused: the plan's start line says seed 2" in err
    assert server.sent == []


@pytest.mark.regression
def test_a_cuped_row_s_control_no_plan_line_names_exits_2(
    clock, checkout_shoppers, experiment_files, tmp_path
):
    """A typo in a cuped row's control ("Standard") refuses the plan, exit 2
    before any connection, as the same typo in a results row does."""
    marker = 'lookback_days = 7\ncontrol = "standard"\n'
    assert EXPERIMENT_KEY_TEXT.count(marker) == 1
    typo = tmp_path / "typo.toml"
    typo.write_text(
        EXPERIMENT_KEY_TEXT.replace(marker, marker.replace("standard", "Standard")),
        encoding="utf-8",
    )
    server = ExperimentServer(clock, checkout_shoppers)
    code, out, err = run_experiment(server, experiment_files, key=str(typo))
    assert (code, out) == (2, "")
    assert "the plan is refused: the plan assigns nobody to variant 'Standard'" in err
    assert server.sent == []


def test_the_token_is_still_required_and_goes_only_in_its_header(
    clock, checkout_shoppers, experiment_files
):
    server = ExperimentServer(clock, checkout_shoppers)
    code, out, err = run_experiment(server, experiment_files, environ={})
    assert code == 2 and journey_check.TOKEN_VARIABLE in err
    assert journey_check.API_KEY_VARIABLE not in err
    assert server.sent == []
    code, out, err = run_experiment(server, experiment_files)
    assert code == 0
    for _, request in server.sent:
        assert TOKEN not in str(request.url)
    assert TOKEN not in out + err


# ---------------------------------------------------------------------------
# A sample ratio check and a saved segment: the list's lookup and its results
# ---------------------------------------------------------------------------

LANDING = "landing"
SEGMENT_NAME = "Subscribers"
SEGMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:segment"))
DECOY_SEGMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:old-segment"))
RULES_SEGMENT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "journey-check:rules-segment"))
VARIANT_IDS = {
    arm: str(uuid.uuid5(uuid.NAMESPACE_URL, f"journey-check:{arm}"))
    for arm in ("control", "redesign")
}
SPLIT_KEY_TEXT = f"""
journey = "landing-split"
app = "shoplab"
title = "A landing page, as the checker reads its split"
applies_to = ["core", "full"]
features = ["sample ratio", "segment results"]

[experiment]
key = "{LANDING}"
search = "Landing"
confidence_level = 0.95
correction_method = "none"

[planted]
scenario = "landing"
seed = 1
days = 2

[[moment]]
name = "frozen"
source = "api"

[[moment.row]]
id = "frozen.srm"
kind = "srm"
feature = "sample ratio"
tolerance = 1e-12
control = "control"
treatment = "redesign"
allocation = [50, 50]

[[moment.row]]
id = "frozen.list"
kind = "segment"
feature = "segment results"
tolerance = 1e-12
segment = "{SEGMENT_NAME}"
members_event = "signup"
control = "control"
treatment = "redesign"
allocation = [50, 50]
recommendation = "INCONCLUSIVE"
"""
SPLIT_ROWS = {"frozen.srm", "frozen.list"}
#: Defects in what the server computes, each fails a row of the split key.
SPLIT_DEFECTS = (
    "the list's check over every assigned user",
    "the whole check against 70/30",
    "a held-out user counted",
    "a cached answer",
    "a recommendation that ignores a warning",
    "a list counted without its members nobody assigned",
)


def _landing_plan() -> str:
    """1,010 users in control and 990 in redesign; 80 and 140 of them sign up
    after their assignment, and 5 users the experiment never assigned sign
    up too (an untagged event): a list of 225."""
    at, later = "2026-01-05T10:00:00+00:00", "2026-01-05T10:05:00+00:00"
    records: list[dict[str, Any]] = []
    for variant, count, signers in (("control", 1010, 80), ("redesign", 990, 140)):
        for n in range(count):
            user = f"{variant}-{n:04d}"
            records.append(
                {
                    "v": 1,
                    "kind": "assign",
                    "user": user,
                    "exp": LANDING,
                    "variant": variant,
                    "at": at,
                    "context": {},
                }
            )
            if n < signers:
                records.append(
                    {
                        "v": 1,
                        "kind": "event",
                        "user": user,
                        "exp": LANDING,
                        "name": "signup",
                        "value": None,
                        "at": later,
                    }
                )
    records += [
        {
            "v": 1,
            "kind": "event",
            "user": f"outside-{n}",
            "exp": None,
            "name": "signup",
            "value": None,
            "at": later,
        }
        for n in range(5)
    ]
    head = {
        "v": 1,
        "kind": "start",
        "app": "shoplab",
        "scenario": "landing",
        "seed": 1,
        "generated_at": "2026-12-12T00:00:00+00:00",
        "day0": "2026-01-05",
        "days": 2,
    }
    counts = {k: sum(r["kind"] == k for r in records) for k in ("assign", "event")}
    end = {"v": 1, "kind": "end", "counts": {**counts, "history_only": 0}}
    return "".join(json.dumps(r) + "\n" for r in (head, *records, end))


def _landing_reading(text: str) -> tuple[dict[str, str], set[str]]:
    """Each assigned user's variant, and the list (everyone with a signup),
    read here on their own."""
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    assigned = {
        r["user"]: r["variant"]
        for r in records
        if r["kind"] == "assign" and r["exp"] == LANDING
    }
    members = {
        r["user"] for r in records if r["kind"] == "event" and r["name"] == "signup"
    }
    return assigned, members


def _chi_square(counts: dict[str, int], shares: dict[str, float]) -> dict[str, Any]:
    """The server's sample ratio check, with scipy's chi-square
    distribution: counts and expectations keyed by variant id."""
    total = sum(counts.values())
    expected = {v: total * s / sum(shares.values()) for v, s in shares.items()}
    statistic = sum((counts[v] - e) ** 2 / e for v, e in expected.items())
    p = float(stats.chi2.sf(statistic, len(shares) - 1))
    return {
        "chi2": statistic,
        "p_value": p,
        "warning": p < 0.001,
        "expected": {VARIANT_IDS[v]: e for v, e in expected.items()},
        "observed": {VARIANT_IDS[v]: c for v, c in counts.items()},
    }


def _per_arm(assigned: dict[str, str]) -> dict[str, int]:
    return {arm: sum(v == arm for v in assigned.values()) for arm in VARIANT_IDS}


def _metrics(counts: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {
            "metric_name": "Signup",
            "variants": [
                {
                    "variant_id": VARIANT_IDS[arm],
                    "variant_name": arm,
                    "sample_size": counts[arm],
                }
                for arm in VARIANT_IDS
            ],
        }
    ]


@dataclass
class SplitServer:
    """The experiments list, ``/results`` (its ``srm``), the segments list
    and one ID-list segment's results for the landing plan. ``segments`` is
    what the list answers; a ``/results`` read without ``use_cache=false``
    gets the cached answer."""

    clock: Clock
    assigned: dict[str, str]
    members: set[str]
    defect: str | None = None
    segments: Any = field(
        default_factory=lambda: [
            {"id": DECOY_SEGMENT_ID, "name": "Subscribers (old)", "kind": "id_list"},
            {"id": RULES_SEGMENT_ID, "name": "Subscribers by rule", "kind": "rules"},
            {"id": SEGMENT_ID, "name": SEGMENT_NAME, "kind": "id_list"},
        ]
    )
    sent: list[tuple[float, httpx.Request]] = field(default_factory=list)

    def _assigned(self, *, cached: bool) -> dict[str, str]:
        assigned = dict(self.assigned)
        if cached or self.defect == "a cached answer":
            # Computed before the last users' rows were in.
            assigned = {u: assigned[u] for u in sorted(assigned)[:-25]}
        if self.defect == "a held-out user counted":
            assigned["held-out-1"] = "control"
        return assigned

    def _whole(self, assigned: dict[str, str]) -> dict[str, Any]:
        shares = (
            {"control": 70, "redesign": 30}
            if self.defect == "the whole check against 70/30"
            else {"control": 50, "redesign": 50}
        )
        return _chi_square(_per_arm(assigned), shares)

    def results(self, *, cached: bool) -> dict[str, Any]:
        assigned = self._assigned(cached=cached)
        return {
            "experiment_id": EXPERIMENT_ID,
            "metrics": _metrics(_per_arm(assigned)),
            "srm": self._whole(assigned),
        }

    def segment(self) -> dict[str, Any]:
        assigned = self._assigned(cached=False)
        whole = self._whole(assigned)
        inside = {u: v for u, v in assigned.items() if u in self.members}
        if self.defect == "the list's check over every assigned user":
            inside = assigned
        srm = _chi_square(_per_arm(inside), {"control": 50, "redesign": 50})
        member_count = len(self.members)
        if self.defect == "a list counted without its members nobody assigned":
            member_count = len(self.members & set(assigned))
        warned = srm["warning"] or whole["warning"]
        recommendation = "INCONCLUSIVE" if warned else "CONTINUE_TESTING"
        if self.defect == "a recommendation that ignores a warning":
            recommendation = "CONTINUE_TESTING"
        return {
            "experiment_id": EXPERIMENT_ID,
            "status": "paused",
            "metrics": _metrics(_per_arm(inside)),
            "summary": {"recommendation": recommendation},
            "srm": srm,
            "segment": {
                "id": SEGMENT_ID,
                "name": SEGMENT_NAME,
                "kind": "id_list",
                "status": "active",
                "membership": "current",
                "member_count": member_count,
                "experiment_users": len(assigned),
                "experiment_srm_warning": whole["warning"],
            },
            "is_exploratory": True,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((self.clock.now, request))
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"detail": "Not authenticated"})
        path, params = request.url.path, request.url.params
        if path == journey_check.EXPERIMENTS:
            listed = [{"id": EXPERIMENT_ID, "key": LANDING, "name": "Landing page"}]
            return httpx.Response(200, json={"items": listed, "total": 1})
        if path == journey_check.RESULTS.format(id=EXPERIMENT_ID):
            cached = params.get("use_cache") != "false"
            return httpx.Response(200, json=self.results(cached=cached))
        if path == journey_check.SEGMENTS:
            return httpx.Response(200, json=self.segments)
        if path == journey_check.SEGMENT_RESULTS.format(
            id=EXPERIMENT_ID, segment_id=SEGMENT_ID
        ):
            return httpx.Response(200, json=self.segment())
        return httpx.Response(404, json={"detail": "Segment not found"})

    def paths(self) -> list[str]:
        return [request.url.path for _, request in self.sent]


@pytest.fixture(scope="module")
def landing_plan() -> str:
    return _landing_plan()


@pytest.fixture
def split_files(tmp_path, landing_plan) -> tuple[str, str]:
    key = tmp_path / "landing.toml"
    key.write_text(SPLIT_KEY_TEXT, encoding="utf-8")
    plan = tmp_path / "landing.jsonl"
    plan.write_text(landing_plan, encoding="utf-8")
    return str(key), str(plan)


def _split_server(clock: Clock, plan: str, **changes: Any) -> SplitServer:
    assigned, members = _landing_reading(plan)
    return SplitServer(clock, assigned, members, **changes)


READS = [
    journey_check.EXPERIMENTS,
    journey_check.RESULTS.format(id=EXPERIMENT_ID),
    journey_check.SEGMENTS,
    journey_check.SEGMENT_RESULTS.format(id=EXPERIMENT_ID, segment_id=SEGMENT_ID),
]


def test_the_split_key_passes_an_honest_server_finding_the_list_by_name_then_kind(
    clock, landing_plan, split_files
):
    """The list's first item has another name and its second is a rules
    segment; its 225 members include 5 nobody assigned, whom the check does
    not count, and its 220 assigned members are not all 2,000 users."""
    server = _split_server(clock, landing_plan)
    code, out, err = run_experiment(server, split_files)
    assert (code, err) == (0, ""), out + err
    assert out.splitlines()[-2:] == ["2 of 2 assertions passed", "PASS"]
    assert server.paths() == READS
    params = {r.url.path: dict(r.url.params) for _, r in server.sent}
    assert params[READS[1]] == {"use_cache": "false"}
    assert params[READS[2]] == {"limit": "200"}
    assert params[READS[3]] == {}
    assert {request.method for _, request in server.sent} == {"GET"}
    assert all("X-API-Key" not in request.headers for _, request in server.sent)
    times = [at for at, _ in server.sent]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert min(gaps) >= journey_check.MIN_INTERVAL - 1e-9


def _split_failures(plan: str, defect: str | None, clock: Clock) -> set[str]:
    key = journey.loads(SPLIT_KEY_TEXT)
    moment = key.moment("frozen")
    want = journey.expected(key, moment, plan.splitlines())
    server = _split_server(clock, plan, defect=defect)
    with httpx.Client(base_url=DEAD_URL, transport=httpx.MockTransport(server)) as c:
        reader = journey_check.Reader(
            c,
            None,
            token=TOKEN,
            api_key="",
            experiment=key.experiment,
            clock=clock.time,
            sleep=clock.sleep,
        )
        observations = reader.observe(moment)
    report = journey.judge(
        key, moment, observations, profile="core", expected_values=want
    )
    return {v.row_id for v in report.verdicts if not v.passed}


def test_each_split_defect_fails_a_row_and_every_split_row_fails_once(
    clock, landing_plan
):
    assert _split_failures(landing_plan, None, clock) == set()
    moved = {
        defect: _split_failures(landing_plan, defect, clock) for defect in SPLIT_DEFECTS
    }
    assert all(moved.values()), moved
    assert set().union(*moved.values()) == SPLIT_ROWS, moved
    assert moved["the list's check over every assigned user"] == {"frozen.list"}
    assert moved["the whole check against 70/30"] == SPLIT_ROWS
    assert moved["a recommendation that ignores a warning"] == {"frozen.list"}


@pytest.mark.parametrize("defect", SPLIT_DEFECTS)
def test_the_checker_fails_on_each_split_defect(
    clock, landing_plan, split_files, defect
):
    server = _split_server(clock, landing_plan, defect=defect)
    code, out, _ = run_experiment(server, split_files)
    assert code == 1, out
    assert out.splitlines()[-1] == "FAIL"


def _segment(name: str, kind: str = "id_list", sid: str = SEGMENT_ID) -> dict:
    return {"id": sid, "name": name, "kind": kind}


@pytest.mark.parametrize(
    "segments,message",
    [
        (
            [_segment("Subscribers (old)", sid=DECOY_SEGMENT_ID)],
            "lists 0 segments named 'Subscribers'; exactly one is needed",
        ),
        ([], "lists 0 segments named 'Subscribers'"),
        (
            [_segment(SEGMENT_NAME, sid=DECOY_SEGMENT_ID), _segment(SEGMENT_NAME)],
            "lists 2 segments named 'Subscribers'",
        ),
        (
            [_segment(SEGMENT_NAME, kind="rules")],
            "lists 1 segment named 'Subscribers', of kind 'rules'",
        ),
        (
            [_segment(SEGMENT_NAME)]
            + [
                _segment(f"List {n}", sid=str(uuid.uuid5(uuid.NAMESPACE_URL, str(n))))
                for n in range(journey_check.SEGMENT_PAGE - 1)
            ],
            "lists 200 segments, a full page",
        ),
        (
            {"items": [_segment(SEGMENT_NAME)]},
            "GET /api/v1/segments answered no list",
        ),
    ],
    ids=[
        "only another name",
        "nothing",
        "the name twice",
        "a rules segment",
        "a full page",
        "not a list",
    ],
)
def test_no_single_id_list_segment_with_the_name_exits_2_naming_the_count(
    clock, landing_plan, split_files, segments, message
):
    server = _split_server(clock, landing_plan, segments=segments)
    code, out, err = run_experiment(server, split_files)
    assert (code, out) == (2, "")
    assert message in err
    # The segment's results are never read.
    assert server.paths() == READS[:3]
