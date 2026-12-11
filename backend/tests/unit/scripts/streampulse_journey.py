"""Shared by the StreamPulse journey-mode tests: the traffic generator loaded from its
file, the ground-truth library, a fake API that answers as the documented hashes and the
seeded flag rules say, two exclusion group files, and the history plan's helpers.

The generator is standard library only and loads its two siblings (``scenarios.py``,
``rhythm.py``) by path under StreamPulse names; nothing here reaches a network or a
database. Every run passes a URL nothing listens on and a placeholder key. The fake
clock, the plan-format checker and ``first_difference`` are the ShopLab journey tests'.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.tests.unit.scripts.shoplab_journey import (
    FakeTime,
    RunawayRun,
    first_difference,
    plan_problems,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
SIMULATOR = REPO_ROOT / "demo" / "streampulse" / "simulator"
TRAFFIC = SIMULATOR / "traffic.py"
LIBRARY_ROOT = REPO_ROOT / "tests" / "ground_truth"
if str(LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(LIBRARY_ROOT))

from ground_truth import contract, exclusion, hashing, holdout, ledger, reference

#: Never a reachable server, and a key no server holds.
API_URL = "http://127.0.0.1:58359"
APP_KEY = "zzzz-not-a-real-key"
#: When a live run's clock starts (a Monday, 09:00 UTC), and when a plan says it was made.
LIVE_START = datetime(2026, 3, 2, 9, 0, tzinfo=timezone.utc)
MADE_AT = datetime(2026, 11, 29, 16, 0, 0, tzinfo=timezone.utc)
PLAN_TIME = "%Y-%m-%dT%H:%M:%S+00:00"
WRAPPED = "streampulse_wrapped"
BADGES = "streampulse_profile_badges"
#: Two exclusion group files, as two stacks would write them: the ids differ.
GROUP = {
    "id": "6b0f3c7e-2d4a-4e1b-9a55-1c2d3e4f5a6b",
    "traffic_allocation": 1.0,
    "experiments": {
        WRAPPED: "1f9e2a3b-4c5d-4e6f-8a7b-9c0d1e2f3a4b",
        BADGES: "a83c5d6e-7f80-4912-a3b4-c5d6e7f8091a",
    },
}
OTHER_GROUP = {
    "id": "d2e4f6a8-1b3c-4d5e-8f70-9a1b2c3d4e5f",
    "traffic_allocation": 1.0,
    "experiments": {
        WRAPPED: "0c1d2e3f-4a5b-4c6d-9e7f-8091a2b3c4d5",
        BADGES: "f7e6d5c4-b3a2-4918-8776-655443322110",
    },
}


def load_traffic() -> Any:
    name = "journey_tests_streampulse_traffic"
    spec = importlib.util.spec_from_file_location(name, TRAFFIC)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


traffic = load_traffic()
BASELINE = traffic.BASELINE
ADOPTION = traffic._scenarios.ADOPTION


def group(data: dict = GROUP) -> Any:
    return traffic.ExclusionGroup(
        data["id"], float(data["traffic_allocation"]), dict(data["experiments"])
    )


def write_group(path: Path, data: Any = GROUP) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def meets(conditions: tuple, context: dict) -> bool:
    """The seeded targeting rules' reading: every condition met; ``semver_gte``
    compares the versions' numbers."""
    for attribute, operator, value in conditions:
        have = context.get(attribute)
        if operator == "equals" and have != value:
            return False
        if operator == "semver_gte" and (
            have is None or _version(have) < _version(value)
        ):
            return False
    return True


class FakeApi:
    """Answers as a correct server would for *scenario* and the exclusion group *group*:
    a flag on when the device meets its rule or its rollout bucket is below the rollout;
    a device the holdout keeps out, or the group gives the other experiment, unassigned
    with the control variant; otherwise the variant the documented experiment hash gives;
    every event stored. Logs each call with the fake time. *fail* makes every assign
    raise ``ApiError(fail)`` after *attempts* attempts; *failure_count* is what every
    batch answers. Call *max_calls* + 1 raises ``RunawayRun``, so a run that should have
    stopped fails at once instead of looping."""

    def __init__(
        self,
        scenario: Any = BASELINE,
        time: FakeTime | None = None,
        *,
        group: dict = GROUP,
        fail: int | None = None,
        attempts: int = 1,
        failure_count: int = 0,
        max_calls: int = 100_000,
    ) -> None:
        self.scenario = scenario
        self.time = time
        self.group = group
        self.fail = fail
        self.fail_attempts = attempts
        self.failure_count = failure_count
        self.max_calls = max_calls
        self.calls: list[tuple[float, str, Any]] = []
        self.made_with: list[tuple[str, str]] = []
        self.last_status: int | None = None
        self.last_attempts = 0

    def factory(self, api_url: str, api_key: str, **kwargs: Any) -> "FakeApi":
        self.made_with.append((api_url, api_key))
        return self

    def _log(self, kind: str, *args: Any) -> None:
        if len(self.calls) >= self.max_calls:
            raise RunawayRun(
                f"call {len(self.calls) + 1}: the run went on past {self.max_calls} calls"
            )
        self.calls.append((self.time.now if self.time else 0.0, kind, args))

    def evaluate_flag(self, flag_key: str, user_id: str, context: dict) -> dict:
        self._log("evaluate_flag", flag_key, user_id, dict(context))
        self.last_status, self.last_attempts = 200, 1
        rule = self.scenario.flag_rules.get(flag_key)
        if rule and meets(rule, context):
            return {"key": flag_key, "enabled": True, "reason": "targeting_rule"}
        rollout = self.scenario.flag_rollouts[flag_key]
        on = hashing.flag_bucket(user_id, flag_key) < rollout
        return {"key": flag_key, "enabled": on, "reason": "rollout"}

    def assign(self, experiment_key: str, user_id: str, context: dict) -> dict:
        self._log("assign", experiment_key, user_id, dict(context))
        if self.fail is not None:
            self.last_status, self.last_attempts = self.fail, self.fail_attempts
            raise traffic.ApiError(
                self.fail, '{"detail":"no"}', f"{API_URL}/api/v1/tracking/assign"
            )
        self.last_status, self.last_attempts = 200, 1
        arms = self.scenario.allocations[experiment_key]
        control = arms[0][0]
        reason = "assigned"
        if holdout.held_out(
            user_id, self.scenario.holdout_salt, self.scenario.holdout_percentage
        ):
            reason = "holdout"
        elif experiment_key in self.group["experiments"]:
            chosen = exclusion.choose(
                user_id,
                self.group["id"],
                self.group["traffic_allocation"],
                list(self.group["experiments"].values()),
            )
            if chosen != self.group["experiments"][experiment_key]:
                reason = "mutual_exclusion"
        variant = (
            hashing.variant_for(user_id, experiment_key, arms)
            if reason == "assigned"
            else control
        )
        return {
            "experiment_key": experiment_key,
            "user_id": user_id,
            "variant_id": f"id-{variant}",
            "variant_name": variant,
            "is_control": variant == control,
            "configuration": {},
            "assigned": reason == "assigned",
            "reason": reason,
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


def live_argv(
    *extra: str, seed: int = 1, ticks: int = 50, scenario: str = "baseline"
) -> list[str]:
    return [
        "--scenario",
        scenario,
        "--seed",
        str(seed),
        "--api-url",
        API_URL,
        "--api-key",
        APP_KEY,
        "--max-ticks",
        str(ticks),
        *extra,
    ]


def plan_text(
    scenario: Any = BASELINE,
    seed: int = 1,
    days: int = 7,
    made_at: datetime = MADE_AT,
    group_data: dict = GROUP,
    **kwargs: Any,
) -> str:
    stream = io.StringIO()
    traffic.write_plan(
        stream, scenario, seed, days, made_at, group(group_data), **kwargs
    )
    return stream.getvalue()


def plan_lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines()]


def arm_rates(
    assigns: dict[tuple[str, str], str], converted: set[tuple[str, str]]
) -> dict[tuple[str, str], tuple[int, int]]:
    """(experiment, variant) -> (devices, devices that converted) from each device's arm
    and the (device, experiment) pairs with a primary-metric event."""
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


def ledger_records(text: str, secrets: tuple[str, ...] = (APP_KEY,)) -> list[dict]:
    return ledger.read(io.StringIO(text), secrets=secrets)


__all__ = [
    "ADOPTION",
    "API_URL",
    "APP_KEY",
    "BASELINE",
    "FakeApi",
    "FakeTime",
    "RunawayRun",
    "contract",
    "exclusion",
    "first_difference",
    "hashing",
    "holdout",
    "ledger",
    "plan_problems",
    "reference",
    "traffic",
]
