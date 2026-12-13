"""Shared by the ShopLab journey-mode tests: the traffic generator loaded from its file,
the ground-truth library, a fake API that answers as the documented hashes say, a fake
clock, and the history plan's rules.

The generator is standard library only and loads its two siblings (``scenarios.py``,
``rhythm.py``) by path under ShopLab names; nothing here reaches a network or a
database. Every run passes a URL nothing listens on and a placeholder key.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
SIMULATOR = REPO_ROOT / "demo" / "shoplab" / "simulator"
TRAFFIC = SIMULATOR / "traffic.py"
LIBRARY_ROOT = REPO_ROOT / "tests" / "ground_truth"
if str(LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(LIBRARY_ROOT))

from ground_truth import contract, hashing, holdout, ledger, reference

#: Never a reachable server, and a key no server holds.
API_URL = "http://127.0.0.1:58289"
APP_KEY = "qqqq-not-a-real-key"
#: When a live run's clock starts, and when a plan says it was made.
LIVE_START = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)
MADE_AT = datetime(2026, 11, 29, 14, 0, 0, tzinfo=timezone.utc)
PLAN_TIME = "%Y-%m-%dT%H:%M:%S+00:00"
PLAN_KEYS = {
    "start": {"v", "kind", "app", "scenario", "seed", "generated_at", "day0", "days"},
    "assign": {"v", "kind", "user", "exp", "variant", "at", "context"},
    "event": {"v", "kind", "user", "exp", "name", "value", "at"},
    "history_only": {"v", "kind", "user"},
    "end": {"v", "kind", "counts"},
}


def load_traffic() -> Any:
    name = "journey_tests_shoplab_traffic"
    spec = importlib.util.spec_from_file_location(name, TRAFFIC)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


traffic = load_traffic()
BASELINE = traffic.BASELINE


class FakeTime:
    """A monotonic clock that moves only when slept on."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class RunawayRun(AssertionError):
    """A fake API was called more often than the test allows."""


class FakeApi:
    """Answers as a correct server would for *scenario*: the variant the documented
    experiment hash gives, a flag on when its rollout bucket is below the scenario's
    rollout, every event stored. Logs each call with the fake time. *fail* makes every
    assign raise ``ApiError(fail)`` after *attempts* attempts; *failure_count* is what
    every batch answers. Call *max_calls* + 1 raises ``RunawayRun``, so a run that
    should have stopped fails at once instead of looping."""

    def __init__(
        self,
        scenario: Any = BASELINE,
        time: FakeTime | None = None,
        *,
        fail: int | None = None,
        attempts: int = 1,
        failure_count: int = 0,
        max_calls: int = 100_000,
    ) -> None:
        self.scenario = scenario
        self.time = time
        self.fail = fail
        self.fail_attempts = attempts
        self.failure_count = failure_count
        self.max_calls = max_calls
        self.calls: list[tuple[float, str, Any]] = []
        self.made_with: list[tuple[str, str]] = []
        self.last_status: int | None = None
        self.last_attempts = 0

    def factory(self, api_url: str, api_key: str) -> "FakeApi":
        self.made_with.append((api_url, api_key))
        return self

    def _log(self, kind: str, *args: Any) -> None:
        if len(self.calls) >= self.max_calls:
            raise RunawayRun(
                f"call {len(self.calls) + 1}: the run went on past {self.max_calls} calls"
            )
        self.calls.append((self.time.now if self.time else 0.0, kind, args))

    def evaluate_flag(self, flag_key: str, user_id: str) -> dict:
        self._log("evaluate_flag", flag_key, user_id)
        self.last_status, self.last_attempts = 200, 1
        rollout = self.scenario.flag_rollouts[flag_key]
        return {
            "key": flag_key,
            "enabled": hashing.flag_bucket(user_id, flag_key) < rollout,
            "reason": "rollout",
        }

    def assign(self, experiment_key: str, user_id: str, context: dict) -> dict:
        self._log("assign", experiment_key, user_id, context)
        if self.fail is not None:
            self.last_status, self.last_attempts = self.fail, self.fail_attempts
            raise traffic.ApiError(
                self.fail, '{"detail":"no"}', f"{API_URL}/api/v1/tracking/assign"
            )
        self.last_status, self.last_attempts = 200, 1
        arms = self.scenario.allocations[experiment_key]
        variant = hashing.variant_for(user_id, experiment_key, arms)
        return {
            "experiment_key": experiment_key,
            "user_id": user_id,
            "variant_id": f"id-{variant}",
            "variant_name": variant,
            "is_control": variant == arms[0][0],
            "configuration": {},
            "assigned": True,
            "reason": "assigned",
        }

    def batch(self, events: list[dict]) -> dict:
        self._log("batch", [dict(e) for e in events])
        self.last_status, self.last_attempts = 200, 1
        failed = min(self.failure_count, len(events))
        return {
            "success_count": len(events) - failed,
            "failure_count": failed,
            "duplicate_count": 0,
            "errors": None,
        }

    def users(self) -> list[str]:
        return list(
            dict.fromkeys(
                args[1] for _, kind, args in self.calls if kind == "evaluate_flag"
            )
        )

    def bodies(self) -> list[dict]:
        return [
            event
            for _, kind, args in self.calls
            if kind == "batch"
            for event in args[0]
        ]


def run(
    argv: list[str],
    api: FakeApi | None = None,
    time: FakeTime | None = None,
    **kwargs: Any,
) -> tuple[int, str, str, FakeApi]:
    """``traffic.main(argv)`` with a fake API and clock; (exit code, out, err, api)."""
    time = time or FakeTime()
    api = api or FakeApi(time=time)
    api.time = api.time or time
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        code = traffic.main(
            argv,
            client_factory=api.factory,
            sleep=time.sleep,
            out=out,
            clock=time.clock,
            utcnow=lambda: LIVE_START,
            **kwargs,
        )
    return code, out.getvalue(), err.getvalue(), api


def first_difference(one: str, two: str) -> str | None:
    """None when the two texts are equal, else their first differing line. A plan is
    megabytes: asserting ``==`` on two would have pytest diff them whole."""
    if one == two:
        return None
    a, b = one.splitlines(), two.splitlines()
    for number, (x, y) in enumerate(zip(a, b), 1):
        if x != y:
            return f"line {number}: {x[:400]!r} against {y[:400]!r}"
    return f"{len(a)} lines against {len(b)}"


def live_argv(*extra: str, seed: int = 1, visitors: int = 50) -> list[str]:
    return [
        "--scenario",
        "baseline",
        "--seed",
        str(seed),
        "--api-url",
        API_URL,
        "--api-key",
        APP_KEY,
        "--max-visitors",
        str(visitors),
        *extra,
    ]


def plan_text(
    scenario: Any = BASELINE,
    seed: int = 1,
    days: int = 14,
    made_at: datetime = MADE_AT,
    **kwargs: Any,
) -> str:
    stream = io.StringIO()
    traffic.write_plan(stream, scenario, seed, days, made_at, **kwargs)
    return stream.getvalue()


def plan_lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines()]


def arm_rates(
    assigns: dict[tuple[str, str], str], converted: set[tuple[str, str]]
) -> dict[tuple[str, str], tuple[int, int]]:
    """(experiment, variant) -> (users, users who converted) from each user's arm and the
    (user, experiment) pairs with a primary-metric event."""
    users: Counter[tuple[str, str]] = Counter()
    wins: Counter[tuple[str, str]] = Counter()
    for (user, exp), variant in assigns.items():
        users[exp, variant] += 1
        wins[exp, variant] += (user, exp) in converted
    return {arm: (users[arm], wins[arm]) for arm in sorted(users)}


def plan_arm_rates(records: list[dict]) -> dict[tuple[str, str], tuple[int, int]]:
    assigns = {
        (r["user"], r["exp"]): r["variant"] for r in records if r["kind"] == "assign"
    }
    metrics = traffic._scenarios.ARM_METRICS
    converted = {
        (r["user"], r["exp"])
        for r in records
        if r["kind"] == "event" and r["exp"] and r["name"] == metrics[r["exp"]]
    }
    return arm_rates(assigns, converted)


def plan_problems(records: list[dict]) -> list[str]:
    """Every rule of the history plan's format a record breaks (``write_plan``)."""
    found: list[str] = []
    if not records or records[0].get("kind") != "start":
        return ["the first line is not start"]
    if records[-1].get("kind") != "end":
        found.append("the last line is not end")
    start = records[0]
    day0 = datetime.fromisoformat(start["day0"] + "T00:00:00+00:00")
    if day0.weekday() != 0:
        found.append(f"day0 {start['day0']} is not a Monday")
    stop = day0 + timedelta(days=start["days"])
    assigned: dict[tuple[str, str], datetime] = {}
    counts: Counter[str] = Counter()
    for number, record in enumerate(records, 1):
        kind = record.get("kind")
        if record.get("v") != 1:
            found.append(f"line {number}: v is not 1")
        if kind not in PLAN_KEYS:
            found.append(f"line {number}: unknown kind {kind!r}")
            continue
        if set(record) != PLAN_KEYS[kind]:
            found.append(f"line {number}: {kind} keys {sorted(record)}")
        if kind in ("start", "end") and number not in (1, len(records)):
            found.append(f"line {number}: {kind} in the middle")
        if kind in ("assign", "event", "history_only"):
            counts[kind] += 1
        if kind not in ("assign", "event"):
            continue
        at_text = record["at"]
        try:
            at = datetime.strptime(at_text, PLAN_TIME).replace(tzinfo=timezone.utc)
        except ValueError:
            found.append(
                f"line {number}: at {at_text!r} is not YYYY-MM-DDTHH:MM:SS+00:00"
            )
            continue
        if at.strftime(PLAN_TIME) != at_text:
            found.append(f"line {number}: at {at_text!r} is not canonical")
        if at >= stop:
            found.append(f"line {number}: at {at_text} is not before day0 + days")
        pair = (record["user"], record["exp"])
        if kind == "assign":
            if at < day0:
                found.append(f"line {number}: assign before day0")
            if pair in assigned:
                found.append(f"line {number}: a second assign for {pair}")
            assigned[pair] = at
            if not isinstance(record["context"], dict):
                found.append(f"line {number}: context is not an object")
        else:
            value = record["value"]
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value != value
                or abs(value) == float("inf")
            ):
                found.append(f"line {number}: value {value!r} is not finite or null")
            if record["exp"] is not None:
                if pair not in assigned:
                    found.append(f"line {number}: event before any assign of {pair}")
                elif at < assigned[pair]:
                    found.append(f"line {number}: event at {at_text} before its assign")
            if record["name"] in contract.EXPOSURE_TYPES:
                found.append(f"line {number}: an exposure line")
    end = records[-1]
    if end.get("kind") == "end" and end.get("counts") != {
        k: counts[k] for k in ("assign", "event", "history_only")
    }:
        found.append(
            f"end counts {end.get('counts')} disagree with the lines {dict(counts)}"
        )
    return found


def ledger_records(text: str, secrets: tuple[str, ...] = (APP_KEY,)) -> list[dict]:
    return ledger.read(io.StringIO(text), secrets=secrets)


__all__ = [
    "API_URL",
    "APP_KEY",
    "BASELINE",
    "LIVE_START",
    "MADE_AT",
    "FakeApi",
    "FakeTime",
    "contract",
    "hashing",
    "holdout",
    "ledger",
    "reference",
    "traffic",
]
