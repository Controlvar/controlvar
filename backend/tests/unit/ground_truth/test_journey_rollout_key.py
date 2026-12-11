"""The version-gated rollout's answer key
(``tests/ground_truth/journeys/version-gated-rollout.toml``), held to two
implementations each.

* Every flag evaluation the key expects is regenerated from the flag hash
  (``journey.flag_answer`` on ``hashing.flag_bucket``, a matched rule deciding
  with its own percentage) and is also what the server's own evaluator
  (``FeatureFlagService.evaluate_flag_detailed``, in process, metrics stubbed)
  answers under that moment's rules and percentage. The galaxy preset's bucket
  is 5, so at 5% it sits on the boundary.
* Every adoption row is what ``journey.plan_adoption`` reads from a seed-1,
  15-day plan of the adoption scenario, regenerated here, and equals the pin
  the plan's own tests hold; another stack's exclusion group changes no row.
* The ``[planted]`` block is the scenario's; the moment the key starts from is
  the seed's; the rollback the key expects (25% to 5%) is one the server makes.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from backend.app.core.rollout_scheduler import RolloutScheduler
from backend.app.models import register_core_models
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutStage,
    RolloutStageStatus,
)
from backend.app.services.feature_flag_service import FeatureFlagService
from backend.app.services.metrics_service import MetricsService
from backend.app.services.safety_service import rollback_change
from backend.scripts import seed_streampulse
from backend.tests.unit.ground_truth.library import LIBRARY_ROOT, hashing, journey
from backend.tests.unit.scripts import streampulse_journey as sj
from backend.tests.unit.scripts.test_streampulse_journey_plan import (
    ADOPTION_PER_DAY_SEED_1,
)

pytestmark = pytest.mark.unit

KEY = journey.load(LIBRARY_ROOT / "journeys" / "version-gated-rollout.toml")
API_MOMENTS = [m for m in KEY.moments if m.source == "api"]
PRESETS = {d.device_id: d.attributes() for d in sj.traffic.PRESET_DEVICES}
#: The one device the panel adds to the presets: bucket 4, so inside every
#: percentage the story uses.
INSIDE = "rollout-device-075"
GALAXY = "sp-galaxy-s10-us-premium"


def _flag_row(moment: journey.Moment) -> journey.Row:
    (row,) = [r for r in moment.rows if r.kind == "flag"]
    return row


def _evaluate_rows(moment: journey.Moment) -> list[journey.Row]:
    return [r for r in moment.rows if r.kind == "evaluate"]


def _semver(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _matches(group: list[list[Any]], context: dict[str, Any]) -> bool:
    """A group of the key's rules matches when each of its conditions does."""
    for attribute, operator, value in group:
        if attribute not in context:
            return False
        if operator == "equals":
            if context[attribute] != value:
                return False
        elif operator == "semver_gte":
            if _semver(context[attribute]) < _semver(value):
                return False
        else:
            raise AssertionError(f"no reading here for operator {operator!r}")
    return True


def _dashboard_rules(groups: list[list[list[Any]]]) -> dict[str, Any]:
    """The key's groups in the shape the dashboard editor stores."""
    if not groups:
        return {}
    return {
        "logical_operator": "OR",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": a, "operator": o, "value": v} for a, o, v in group
                ],
            }
            for group in groups
        ],
    }


def test_each_moment_asks_the_presets_and_one_device_inside_the_rollout():
    for moment in API_MOMENTS:
        asked = [
            (r.fields["user"], r.fields["context"].get("app_version"))
            for r in _evaluate_rows(moment)
        ]
        expected = {(user, attrs["app_version"]) for user, attrs in PRESETS.items()}
        expected.add((INSIDE, "3.2.0"))
        if moment.name in ("fixed-build", "half", "complete"):
            expected.add((GALAXY, "3.2.1"))
        assert sorted(asked) == sorted(expected), moment.name
        for row in _evaluate_rows(moment):
            user, context = row.fields["user"], row.fields["context"]
            if user in PRESETS:
                assert context == {
                    **PRESETS[user],
                    "app_version": context["app_version"],
                }
            else:
                assert context == {"app_version": "3.2.0", "employee": False}
    assert hashing.flag_bucket(INSIDE, KEY.flag) == 4


def test_every_flag_evaluation_is_the_flag_hash_s_answer():
    cells = 0
    problems = []
    for moment in API_MOMENTS:
        flag = _flag_row(moment).fields
        for row in _evaluate_rows(moment):
            context = row.fields["context"]
            matched = [100] if any(_matches(g, context) for g in flag["rules"]) else []
            answer = journey.flag_answer(
                row.fields["user"], KEY.flag, flag["rollout_percentage"], matched
            )
            cells += 1
            if answer != (row.fields["enabled"], row.fields["reason"]):
                problems.append(f"{row.id}: the flag hash gives {answer}")
    assert problems == []
    assert cells == 39


@pytest.fixture
def service(monkeypatch) -> FeatureFlagService:
    """The server's evaluator with its metrics writes stubbed (no database)."""
    monkeypatch.setattr(
        MetricsService, "record_flag_evaluation", staticmethod(lambda **_: None)
    )
    monkeypatch.setattr(MetricsService, "log_error", staticmethod(lambda **_: None))
    return FeatureFlagService(db=None)


def test_the_server_s_evaluator_gives_every_flag_evaluation(service):
    problems = []
    for moment in API_MOMENTS:
        flag_row = _flag_row(moment).fields
        assert flag_row["status"] == "active"
        flag = FeatureFlag(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"{KEY.flag}:{moment.name}"),
            key=KEY.flag,
            name=KEY.flag,
            status=FeatureFlagStatus.ACTIVE,
            rollout_percentage=flag_row["rollout_percentage"],
            targeting_rules=_dashboard_rules(flag_row["rules"]),
        )
        for row in _evaluate_rows(moment):
            answer = service.evaluate_flag_detailed(
                flag, row.fields["user"], row.fields["context"]
            )
            if (answer["enabled"], answer["reason"]) != (
                row.fields["enabled"],
                row.fields["reason"],
            ):
                problems.append(f"{row.id}: the server answers {answer}")
    assert problems == []


def test_the_key_starts_where_the_seed_starts():
    (spec,) = [f for f in seed_streampulse.FLAGS if f["key"] == KEY.flag]
    assert KEY.flag == seed_streampulse.PLAYER_FLAG
    start = KEY.moment("internal-5")
    flag = _flag_row(start).fields
    assert flag["rollout_percentage"] == spec["rollout_percentage"] == 5
    assert flag["rules"] == journey.normalise_rules(seed_streampulse.PLAYER_V2_RULES)
    (safety,) = [r.fields for r in start.rows if r.kind == "safety_config"]
    error_rate = seed_streampulse.SAFETY_METRICS["error_rate"]
    assert set(seed_streampulse.SAFETY_METRICS) == {"error_rate"}
    assert safety["rollback_percentage"] == spec["safety"]["rollback_percentage"]
    assert safety["error_rate_warning"] == error_rate["warning_threshold"]
    assert safety["error_rate_critical"] == error_rate["critical_threshold"]
    assert safety["error_rate_comparison"] == error_rate["comparison_type"]


def test_the_rows_agree_with_each_other():
    by_name = {m.name: m for m in API_MOMENTS}

    def fields(moment: str, kind: str) -> dict[str, Any]:
        (row,) = [r for r in by_name[moment].rows if r.kind == kind]
        return dict(row.fields)

    audit = fields("rolled-back", "audit")
    safety = fields("internal-5", "safety_config")
    assert (
        audit["previous_percentage"] == fields("quarter", "flag")["rollout_percentage"]
    )
    assert audit["new_percentage"] == safety["rollback_percentage"]
    assert (
        audit["new_percentage"] == fields("rolled-back", "flag")["rollout_percentage"]
    )
    # While a stage runs, the flag is at its target.
    for moment in ("quarter", "half"):
        schedule = fields(moment, "schedule")
        (stage,) = schedule["in_progress"]
        assert schedule["status"] == "active"
        assert (
            schedule["stages"][stage - 1]
            == fields(moment, "flag")["rollout_percentage"]
        )
    # At the first moment the scheduler has completed stage 1 and started
    # nothing: the flag is still at stage 1's target.
    first = fields("internal-5", "schedule")
    assert (first["status"], first["in_progress"]) == ("active", [])
    assert first["stages"][0] == fields("internal-5", "flag")["rollout_percentage"]


class _Seeding:
    """A session the seed adds its schedule to; nothing is written."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        pass


class _Query:
    """The rollout scheduler's queries, answered from the seeded objects: a
    flag or a schedule by ``first``/``one_or_none``, the stage in progress by
    ``first`` and the pending stages, in order, by ``all`` (the two stage
    queries ``_process_schedule`` makes)."""

    def __init__(self, tick: _Tick, model: Any) -> None:
        self.tick, self.model = tick, model

    def filter(self, *_: Any) -> _Query:
        return self

    def populate_existing(self) -> _Query:
        return self

    def with_for_update(self) -> _Query:
        return self

    def order_by(self, *_: Any) -> _Query:
        return self

    def first(self) -> Any:
        if self.model is FeatureFlag:
            return self.tick.flag
        assert self.model is RolloutStage, self.model
        running = [
            s for s in self.tick.stages if s.status == RolloutStageStatus.IN_PROGRESS
        ]
        return running[0] if running else None

    def one_or_none(self) -> Any:
        assert self.model is RolloutSchedule, self.model
        return self.tick.schedule

    def all(self) -> list[Any]:
        assert self.model is RolloutStage, self.model
        pending = [
            s for s in self.tick.stages if s.status == RolloutStageStatus.PENDING
        ]
        return sorted(pending, key=lambda s: s.stage_order)


class _Tick:
    def __init__(self, flag: Any, schedule: Any, stages: list[Any]) -> None:
        self.flag, self.schedule, self.stages = flag, schedule, stages

    def query(self, model: Any) -> _Query:
        return _Query(self, model)

    def add(self, obj: Any) -> None:
        pass


def test_the_first_moment_is_the_seeded_schedule_after_one_scheduler_tick():
    """The seed's schedule (``_seed_player_schedule``) through the rollout
    scheduler's own ``_process_schedule`` at the seed's moment: stage 1,
    time-based and started two days ago, is completed (24 hours after it
    started), stage 2 starts tomorrow and stays pending, and the flag stays at
    stage 1's percentage. That is what the key's first moment says."""
    register_core_models()
    flag = FeatureFlag(
        id=uuid.uuid4(),
        key=KEY.flag,
        name=KEY.flag,
        status=FeatureFlagStatus.ACTIVE,
        rollout_percentage=5,
    )
    seeding = _Seeding()
    seed_streampulse._seed_player_schedule(
        seeding, flag, SimpleNamespace(id=uuid.uuid4())
    )
    (schedule,) = [o for o in seeding.added if isinstance(o, RolloutSchedule)]
    stages = sorted(
        (o for o in seeding.added if isinstance(o, RolloutStage)),
        key=lambda s: s.stage_order,
    )

    def state() -> tuple[list[int], list[str]]:
        return (
            [
                s.stage_order
                for s in stages
                if s.status == RolloutStageStatus.IN_PROGRESS
            ],
            [s.status.value for s in stages],
        )

    assert state()[0] == [1]  # as seeded
    tick = _Tick(flag, schedule, stages)
    scheduler = RolloutScheduler(interval_minutes=1)
    now = datetime.now(timezone.utc)
    changed, started, _ = asyncio.run(scheduler._process_schedule(tick, schedule, now))
    assert (changed, started) == (True, 0)
    assert state()[1] == ["completed", "pending", "pending", "pending"]
    first = KEY.moment("internal-5")
    (row,) = [r for r in first.rows if r.kind == "schedule"]
    assert state()[0] == row.fields["in_progress"]
    assert flag.rollout_percentage == _flag_row(first).fields["rollout_percentage"]
    # The next tick changes nothing: stage 2's start is a day away.
    later = now + timedelta(minutes=1)
    assert asyncio.run(scheduler._process_schedule(tick, schedule, later))[:2] == (
        False,
        0,
    )


def test_the_plan_rows_are_the_adoption_plan_s_and_its_pin():
    text = sj.plan_text(scenario=sj.ADOPTION, seed=1, days=KEY.planted.days)
    shares = journey.plan_adoption(
        text.splitlines(), KEY.planted.version, expect=KEY.plan_start()
    )
    assert [(a, o) for _, a, o in shares] == ADOPTION_PER_DAY_SEED_1
    plan = KEY.moment("plan")
    assert [
        (r.fields["day"], r.fields["arrived"], r.fields["on_version"])
        for r in plan.rows
    ] == shares


def test_another_stack_s_exclusion_group_changes_no_plan_row():
    days = KEY.planted.days
    one = sj.plan_text(scenario=sj.ADOPTION, days=days)
    other = sj.plan_text(scenario=sj.ADOPTION, days=days, group_data=sj.OTHER_GROUP)
    assert one != other
    assert journey.plan_adoption(
        one.splitlines(), "3.2.1", expect=KEY.plan_start()
    ) == journey.plan_adoption(other.splitlines(), "3.2.1", expect=KEY.plan_start())


def test_the_planted_block_is_the_adoption_scenario_s():
    adoption = sj.traffic._scenarios.ADOPTION_3_2_1
    planted = KEY.planted
    assert sj.ADOPTION.adoption == adoption
    assert planted.scenario == sj.ADOPTION.name == "adoption"
    assert (planted.version, planted.previous, planted.release) == (
        adoption.version,
        adoption.previous,
        adoption.release,
    )
    assert planted.knots == adoption.knots
    assert (planted.seed, planted.days) == (1, len(ADOPTION_PER_DAY_SEED_1))


def test_the_rollback_the_key_expects_is_one_the_server_makes():
    at = SimpleNamespace(status=FeatureFlagStatus.ACTIVE, rollout_percentage=25)
    assert rollback_change(at, 5) == "lower"
    # At 5% there is nothing to roll back to 5%, so no evaluation the checker
    # sends at internal-5 can lead to one.
    assert (
        rollback_change(SimpleNamespace(status="ACTIVE", rollout_percentage=5), 5)
        is None
    )
