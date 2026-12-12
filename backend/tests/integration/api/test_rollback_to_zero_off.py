"""A safety rollback to 0% turns the flag off for every user (#629).

Before: a rollback, manual or automatic, wrote only the flag's global
``rollout_percentage``. A user matched by a targeting rule is bucketed by the
rule's own percentage, so after a "rollback to 0" every such user kept the
flag (``enabled: true, reason: targeting_rule``); a native ``default_rule``
kept it for everyone; a flag serving only rule-matched users (global 0%)
could not be rolled back at all ("already at 0%"); the monitor never looked
at such a flag; and a rollout schedule's next stage raised the percentage
straight back.

Now ``execute_rollback`` asks ``rollback_change(flag, target)``:

* target 0 -> the flag turns off (INACTIVE) and its global percentage is 0,
  so every evaluator answers ``enabled: false, reason: inactive``;
* target 1-100 -> only the global percentage drops; users matched by a rule
  keep their rule's percentage (D39-4 as recorded in T108);
* either way every ACTIVE rollout schedule of the flag is paused, in the same
  transaction as the flag write and the record.

The flag keys are fixed and the users are ``user-0`` .. ``user-199``, so the
bucket sets below are exact and compared for equality, never by count.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.metrics.metric import ErrorLog, MetricType, RawMetric
from backend.app.models.rollout_schedule import (
    RolloutSchedule,
    RolloutScheduleStatus,
    RolloutStage,
    RolloutStageStatus,
    TriggerType,
)
from backend.app.models.safety import (
    FeatureFlagSafetyConfig,
    SafetyRollbackRecord,
    SafetySettings,
)
from backend.app.services.feature_flag_service import FeatureFlagService
from backend.app.services.safety_service import SafetyService
from backend.app.services.sdk_ruleset import build_ruleset

pytestmark = [pytest.mark.integration, pytest.mark.regression]

PREFIX = "r629off-"
SCHEMA = "test_experimentation"
FLAGS = "/api/v1/feature-flags"
SAFETY = "/api/v1/safety/feature-flags"
SCHEDULES = "/api/v1/rollout-schedules"
USERS = [f"user-{i}" for i in range(200)]
MATCHED = {"country": "US"}
UNMATCHED = {"country": "FR"}

# The Python SDK's local evaluator, loaded from source: it imports only the
# standard library, and the integration job does not install the SDK.
_REPO = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "r629_sdk_evaluator", _REPO / "sdk" / "python" / "controlvar" / "evaluator.py"
)
sdk_evaluator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sdk_evaluator)

#: O-FLAG, the ground-truth library's flag bucket (standard library only).
_LIBRARY_ROOT = _REPO / "tests" / "ground_truth"
if str(_LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(_LIBRARY_ROOT))

from ground_truth.hashing import flag_bucket as oracle_flag_bucket
from ground_truth.hashing import split_value as oracle_split_value

# ---------------------------------------------------------------------------
# Rules, in the two stored shapes the evaluators read
# ---------------------------------------------------------------------------


def _dashboard_rule() -> dict:
    """``country equals US``, dashboard shape: no rule percentage, so 100%."""
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "country", "operator": "equals", "value": "US"}
                ],
            }
        ],
    }


def _native_rule(rule_percentage: int, default_percentage: int | None = None) -> dict:
    """``country eq US`` at *rule_percentage*, native shape, optional default rule."""
    rules: dict = {
        "rules": [
            {
                "id": "us",
                "priority": 0,
                "rollout_percentage": rule_percentage,
                "rule": {
                    "operator": "and",
                    "conditions": [
                        {"attribute": "country", "operator": "eq", "value": "US"}
                    ],
                },
            }
        ]
    }
    if default_percentage is not None:
        rules["default_rule"] = {
            "id": "everyone",
            "rollout_percentage": default_percentage,
            "rule": {
                "operator": "and",
                "conditions": [
                    {"attribute": "country", "operator": "neq", "value": "US"}
                ],
            },
        }
    return rules


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def session_factory(db_session):
    # autoflush=False, as backend.app.db.session.SessionLocal is configured.
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)

    def make():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return make


@pytest.fixture
def automatic_rollbacks(db_session):
    """Global automatic rollbacks on for the test, restored afterwards."""
    row = db_session.query(SafetySettings).first()
    created = row is None
    if created:
        row = SafetySettings(enable_automatic_rollbacks=True, default_metrics=None)
        db_session.add(row)
        previous = None
    else:
        previous = row.enable_automatic_rollbacks
        row.enable_automatic_rollbacks = True
    db_session.commit()
    yield
    db_session.rollback()
    row = db_session.query(SafetySettings).first()
    if created:
        db_session.delete(row)
    else:
        row.enable_automatic_rollbacks = previous
    db_session.commit()


@pytest.fixture(autouse=True)
def _no_evaluation_metrics(monkeypatch):
    """Each evaluation writes and commits a metrics row; thousands of them make
    this file minutes slower and change no answer. The safety monitor's inputs
    are written by ``_unhealthy`` directly."""
    monkeypatch.setattr(
        "backend.app.services.feature_flag_service.MetricsService.record_flag_evaluation",
        lambda *args, **kwargs: None,
    )


@pytest.fixture(autouse=True)
def _remove_what_the_test_created(db_session):
    yield
    db_session.rollback()
    flag_ids = [
        row.id
        for row in db_session.query(FeatureFlag.id).filter(
            FeatureFlag.key.like(f"{PREFIX}%")
        )
    ]
    if flag_ids:
        schedule_ids = [
            row.id
            for row in db_session.query(RolloutSchedule.id).filter(
                RolloutSchedule.feature_flag_id.in_(flag_ids)
            )
        ]
        if schedule_ids:
            db_session.query(RolloutStage).filter(
                RolloutStage.rollout_schedule_id.in_(schedule_ids)
            ).delete(synchronize_session=False)
            db_session.query(RolloutSchedule).filter(
                RolloutSchedule.id.in_(schedule_ids)
            ).delete(synchronize_session=False)
        for model in (
            SafetyRollbackRecord,
            FeatureFlagSafetyConfig,
            ErrorLog,
            RawMetric,
        ):
            db_session.query(model).filter(model.feature_flag_id.in_(flag_ids)).delete(
                synchronize_session=False
            )
        db_session.query(AuditLog).filter(AuditLog.entity_id.in_(flag_ids)).delete(
            synchronize_session=False
        )
        db_session.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
            synchronize_session=False
        )
    db_session.commit()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bucket(user_id: str, key: str) -> int:
    """The flag bucket, from the SDK's copy of the server's ``md5-mod100-v1``
    (the ruleset vectors pin that the two agree)."""
    return sdk_evaluator.flag_bucket(user_id, key)


def _under(percentage: int, key: str) -> set[str]:
    return {u for u in USERS if _bucket(u, key) < percentage}


def _flag(db_session, name: str, rollout: int, rules) -> FeatureFlag:
    row = FeatureFlag(
        key=f"{PREFIX}{name}",
        name=f"r629 {name}",
        status=FeatureFlagStatus.ACTIVE,
        rollout_percentage=rollout,
        targeting_rules=rules,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _stored(db_session, flag) -> FeatureFlag:
    db_session.expire_all()
    return db_session.query(FeatureFlag).filter(FeatureFlag.id == flag.id).one()


def _answers(client, key: str, context: dict) -> dict[str, tuple[bool, str]]:
    """``GET /evaluate`` for every user: ``{user: (enabled, reason)}``."""
    out = {}
    for user in USERS:
        resp = client.get(
            f"{FLAGS}/evaluate/{key}",
            params={"user_id": user, "context": json.dumps(context)},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        out[user] = (body["enabled"], body["reason"])
    return out


def _served(session_factory, key: str, context: dict) -> dict[str, tuple[bool, str]]:
    """What the server's evaluation answers every user, without HTTP.

    ``FeatureFlagService.evaluate_flag_detailed`` on a freshly read flag is
    what ``GET /evaluate`` calls; P1 and P5 go through the routes themselves.
    """
    session = session_factory()
    try:
        row = session.query(FeatureFlag).filter(FeatureFlag.key == key).one()
        service = FeatureFlagService(session)
        out = {}
        for user in USERS:
            answer = service.evaluate_flag_detailed(row, user, context or None)
            out[user] = (answer["enabled"], answer["reason"])
        return out
    finally:
        session.close()


def _enabled(answers: dict[str, tuple[bool, str]]) -> set[str]:
    return {user for user, (enabled, _) in answers.items() if enabled}


def _rollback(client, flag, percentage: int = 0) -> dict:
    resp = client.post(
        f"{SAFETY}/{flag.id}/rollback",
        params={"percentage": percentage, "reason": "r629"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _records(db_session, flag) -> list[SafetyRollbackRecord]:
    db_session.expire_all()
    return (
        db_session.query(SafetyRollbackRecord)
        .filter(SafetyRollbackRecord.feature_flag_id == flag.id)
        .all()
    )


def _hours_ago(hours: float) -> datetime:
    """A naive UTC timestamp, as ``rollout_stages`` stores them."""
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(tzinfo=None)


def _schedule(db_session, flag) -> RolloutSchedule:
    """An ACTIVE schedule whose first stage (the flag's percentage) is due to
    complete, so the next tick starts stage 2 at 80%."""
    schedule = RolloutSchedule(
        name=f"{PREFIX}{uuid.uuid4().hex[:6]}",
        feature_flag_id=flag.id,
        status=RolloutScheduleStatus.ACTIVE,
        max_percentage=100,
        min_stage_duration=0,
    )
    db_session.add(schedule)
    db_session.commit()
    db_session.refresh(schedule)
    for order, spec in (
        (
            1,
            {
                "target_percentage": flag.rollout_percentage,
                "status": RolloutStageStatus.IN_PROGRESS,
                "updated_at": _hours_ago(30),
            },
        ),
        (2, {"target_percentage": 80, "status": RolloutStageStatus.PENDING}),
    ):
        db_session.add(
            RolloutStage(
                rollout_schedule_id=schedule.id,
                name=f"stage {order}",
                stage_order=order,
                trigger_type=TriggerType.TIME_BASED,
                trigger_configuration={"duration": 24},
                **spec,
            )
        )
    db_session.commit()
    return schedule


def _stage_ids(db_session, schedule) -> list:
    db_session.expire_all()
    return [
        row.id
        for row in db_session.query(RolloutStage)
        .filter(RolloutStage.rollout_schedule_id == schedule.id)
        .order_by(RolloutStage.stage_order)
    ]


def _schedule_status(db_session, schedule) -> RolloutScheduleStatus:
    db_session.expire_all()
    return (
        db_session.query(RolloutSchedule)
        .filter(RolloutSchedule.id == schedule.id)
        .one()
        .status
    )


def _rollout_tick(session_factory) -> None:
    from backend.app.core.rollout_scheduler import RolloutScheduler

    scheduler = RolloutScheduler(interval_minutes=1)
    scheduler._notification_service = MagicMock()
    with patch("backend.app.core.rollout_scheduler.SessionLocal", session_factory):
        asyncio.run(scheduler.process_rollout_schedules())


def _unhealthy(db_session, flag, rollback_percentage: int = 0) -> None:
    """A safety config on the flag and a 20% error rate in the window."""
    db_session.add(
        FeatureFlagSafetyConfig(
            feature_flag_id=flag.id,
            enabled=True,
            metrics={
                "error_rate": {
                    "critical_threshold": 0.05,
                    "comparison_type": "greater_than",
                }
            },
            rollback_percentage=rollback_percentage,
        )
    )
    for _ in range(100):
        db_session.add(
            RawMetric(
                feature_flag_id=flag.id, metric_type=MetricType.FLAG_EVALUATION.value
            )
        )
    for i in range(20):
        db_session.add(
            ErrorLog(feature_flag_id=flag.id, error_type="crash", message=f"r629 {i}")
        )
    db_session.commit()


def _safety_tick(session_factory) -> dict:
    from backend.app.core.safety_scheduler import SafetyScheduler

    scheduler = SafetyScheduler(interval_minutes=1)
    with (
        patch("backend.app.core.safety_scheduler.SessionLocal", session_factory),
        patch.object(scheduler, "_notification_service", MagicMock()),
    ):
        return asyncio.run(scheduler.check_feature_flags_safety())


ALL_OFF = dict.fromkeys(USERS, (False, "inactive"))


# ---------------------------------------------------------------------------
# P1-P3: a rollback to 0 turns the flag off
# ---------------------------------------------------------------------------


def test_p1_a_rule_matched_user_is_off_after_a_rollback_to_0(admin_client, db_session):
    flag = _flag(db_session, "matched", 100, _dashboard_rule())
    assert _enabled(_answers(admin_client, flag.key, MATCHED)) == set(USERS)

    body = _rollback(admin_client, flag, 0)

    assert body["success"] is True, body
    # The issue's test: every rule-matched user is off, through the route.
    assert _answers(admin_client, flag.key, MATCHED) == ALL_OFF
    assert _answers(admin_client, flag.key, UNMATCHED) == ALL_OFF
    assert body["previous_percentage"] == 100
    assert body["new_percentage"] == 0
    assert body["details"]["deactivated"] is True
    assert body["details"]["paused_schedules"] == []
    assert body["message"] == (
        f"Feature flag '{flag.key}' turned off and rolled back from 100% to 0%"
    )
    stored = _stored(db_session, flag)
    assert stored.status == FeatureFlagStatus.INACTIVE
    assert stored.rollout_percentage == 0
    assert stored.targeting_rules == _dashboard_rule()  # rules are left as written


# ---------------------------------------------------------------------------
# A flag with a split and a rule's own value (#2012)
# ---------------------------------------------------------------------------

SPLIT = [
    {"value": "red", "weight": 34},
    {"value": "green", "weight": 33},
    {"value": "blue", "weight": 33},
]


def _multi_way(db_session, name: str, rollout: int, **fields) -> FeatureFlag:
    """A string flag with a split, and a rule (``country eq US``, at 30%) with a
    value of its own."""
    rules = _native_rule(30)
    rules["rules"][0]["value"] = "us-copy"
    row = FeatureFlag(
        key=f"{PREFIX}{name}",
        name=f"r629 {name}",
        status=FeatureFlagStatus.ACTIVE,
        rollout_percentage=rollout,
        **{
            "targeting_rules": rules,
            "value_type": "string",
            "on_value": "on",
            "off_value": "off",
            "split": SPLIT,
            **fields,
        },
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _bodies(client, key: str, context: dict) -> dict[str, dict]:
    """``GET /evaluate``'s whole body for every user."""
    out = {}
    for user in USERS:
        resp = client.get(
            f"{FLAGS}/evaluate/{key}",
            params={"user_id": user, "context": json.dumps(context)},
        )
        assert resp.status_code == 200, resp.text
        out[user] = resp.json()
    return out


def _expected_value(key: str, user: str, percentage: int, own=None) -> str:
    """What the ground-truth copy says: the off value outside *percentage*,
    inside it the rule's own value or the split's."""
    if oracle_flag_bucket(user, key) >= percentage:
        return "off"
    return own if own is not None else oracle_split_value(user, key, SPLIT)


def _values(bodies: dict[str, dict]) -> dict[str, str]:
    return {user: body["value"] for user, body in bodies.items()}


def test_a_rollback_to_0_gives_every_user_of_a_split_the_off_value(
    admin_client, db_session
):
    """The users its rule gave a value of its own among them."""
    flag = _multi_way(db_session, "split", 60)
    for context, percentage, own in ((MATCHED, 30, "us-copy"), (UNMATCHED, 60, None)):
        before = _values(_bodies(admin_client, flag.key, context))
        assert before == {
            u: _expected_value(flag.key, u, percentage, own) for u in USERS
        }
    assert set(before.values()) == {"red", "green", "blue", "off"}

    body = _rollback(admin_client, flag, 0)

    assert body["success"] is True, body
    for context in (MATCHED, UNMATCHED):
        after = _bodies(admin_client, flag.key, context)
        wrong = [
            f"user {user} got {answer['value']!r} after a rollback to 0%"
            for user, answer in after.items()
            if (answer["enabled"], answer["reason"], answer["value"])
            != (False, "inactive", "off")
        ]
        assert wrong == [], wrong[:5]
    stored = _stored(db_session, flag)
    assert (stored.status, stored.split) == (FeatureFlagStatus.INACTIVE, SPLIT)


def test_a_partial_rollback_lowers_only_the_percentage_of_a_split(
    admin_client, db_session
):
    """The users a rule matched keep its percentage and its value; the split is
    stored as it was; and the users still enabled keep their value."""
    flag = _multi_way(db_session, "split-partial", 60)
    matched = _values(_bodies(admin_client, flag.key, MATCHED))
    unmatched = _values(_bodies(admin_client, flag.key, UNMATCHED))

    body = _rollback(admin_client, flag, 20)

    assert body["success"] is True, body
    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 20)
    assert json.dumps(stored.split) == json.dumps(SPLIT)
    assert _values(_bodies(admin_client, flag.key, MATCHED)) == matched
    after = _values(_bodies(admin_client, flag.key, UNMATCHED))
    assert after == {u: _expected_value(flag.key, u, 20) for u in USERS}
    still_on = {u for u, value in after.items() if value != "off"}
    assert still_on == _under(20, flag.key)
    assert {u: after[u] for u in still_on} == {u: unmatched[u] for u in still_on}
    assert len(set(after.values())) == 4


def test_a_rollout_stage_raises_only_the_percentage_of_a_split(
    admin_client, db_session, session_factory
):
    flag = _multi_way(db_session, "split-stage", 20, targeting_rules=None)
    before = _values(_bodies(admin_client, flag.key, UNMATCHED))
    on_before = {u for u, value in before.items() if value != "off"}
    _schedule(db_session, flag)
    columns = {c.name for c in FeatureFlag.__table__.columns}
    row = {name: getattr(flag, name) for name in columns}

    _rollout_tick(session_factory)

    stored = _stored(db_session, flag)
    changed = {name for name in columns if getattr(stored, name) != row[name]}
    assert changed == {"rollout_percentage", "updated_at"}
    assert stored.rollout_percentage == 80 and stored.split == SPLIT
    after = _values(_bodies(admin_client, flag.key, UNMATCHED))
    assert after == {u: _expected_value(flag.key, u, 80) for u in USERS}
    assert {u: after[u] for u in on_before} == {u: before[u] for u in on_before}


def test_p2_a_default_rule_user_is_off_after_a_rollback_to_0(
    admin_client, db_session, session_factory
):
    flag = _flag(db_session, "default", 100, _native_rule(100, default_percentage=100))
    before = _served(session_factory, flag.key, UNMATCHED)
    assert before == dict.fromkeys(USERS, (True, "targeting_rule"))

    assert _rollback(admin_client, flag, 0)["success"] is True

    assert _served(session_factory, flag.key, UNMATCHED) == ALL_OFF
    assert _served(session_factory, flag.key, MATCHED) == ALL_OFF


def test_p3_a_rule_only_flag_can_be_rolled_back(
    admin_client, db_session, session_factory
):
    flag = _flag(db_session, "rule-only", 0, _dashboard_rule())
    assert _enabled(_served(session_factory, flag.key, MATCHED)) == set(USERS)

    body = _rollback(admin_client, flag, 0)

    assert body["success"] is True, body
    assert body["previous_percentage"] == 0
    assert _stored(db_session, flag).status == FeatureFlagStatus.INACTIVE
    assert _answers(admin_client, flag.key, MATCHED) == ALL_OFF
    assert len(_records(db_session, flag)) == 1


# ---------------------------------------------------------------------------
# P4: a partial rollback lowers only the global rollout
# ---------------------------------------------------------------------------


def test_p4_a_partial_rollback_lowers_only_the_global_rollout(
    admin_client, db_session, session_factory
):
    flag = _flag(db_session, "partial", 40, _native_rule(30))
    matched_before = _enabled(_served(session_factory, flag.key, MATCHED))
    assert matched_before == _under(30, flag.key)
    assert _enabled(_served(session_factory, flag.key, UNMATCHED)) == _under(
        40, flag.key
    )

    body = _rollback(admin_client, flag, 10)

    assert body["success"] is True, body
    assert body["details"]["deactivated"] is False
    stored = _stored(db_session, flag)
    assert stored.status == FeatureFlagStatus.ACTIVE
    assert stored.rollout_percentage == 10
    assert _enabled(_served(session_factory, flag.key, UNMATCHED)) == _under(
        10, flag.key
    )
    assert _enabled(_served(session_factory, flag.key, MATCHED)) == matched_before


# ---------------------------------------------------------------------------
# P5, P6: every evaluation path agrees
# ---------------------------------------------------------------------------


def _local(flag_row, user: str, context: dict) -> dict:
    ruleset = json.loads(json.dumps(build_ruleset([flag_row])))
    indexed = sdk_evaluator.index_ruleset(ruleset)
    assert indexed is not None
    answer = sdk_evaluator.evaluate_locally(
        indexed, flag_row.key, user, sdk_evaluator.to_wire_context(context)
    )
    assert answer is not sdk_evaluator.DEFER
    return answer


@pytest.mark.parametrize("target", [0, 10], ids=["to-0", "to-10"])
def test_p5_get_post_and_user_routes_agree_after_a_rollback(
    admin_client, db_session, target
):
    flag = _flag(db_session, f"paths-{target}", 40, _native_rule(100))
    assert _rollback(admin_client, flag, target)["success"] is True

    for context in (MATCHED, UNMATCHED):
        get_answers = _answers(admin_client, flag.key, context)
        for user in USERS:
            post = admin_client.post(
                f"{FLAGS}/evaluate/{flag.key}",
                json={"user_id": user, "context": context},
            )
            assert post.status_code == 200, post.text
            assert (post.json()["enabled"], post.json()["reason"]) == get_answers[user]
            listing = admin_client.get(
                f"{FLAGS}/user/{user}", params={"context": json.dumps(context)}
            )
            assert listing.status_code == 200, listing.text
            if target == 0:
                # /user lists ACTIVE flags only: an off flag is absent, and
                # the SDK's caller default (off) applies. Pinned.
                assert flag.key not in listing.json()
            else:
                assert listing.json()[flag.key] is get_answers[user][0]


@pytest.mark.parametrize("target", [0, 10], ids=["to-0", "to-10"])
def test_p6_the_ruleset_and_local_sdk_agree_with_the_server(
    admin_client, db_session, session_factory, target
):
    flag = _flag(
        db_session, f"local-{target}", 40, _native_rule(100, default_percentage=50)
    )
    assert _rollback(admin_client, flag, target)["success"] is True
    stored = _stored(db_session, flag)
    if target == 0:
        assert build_ruleset([stored])["flags"] == [{"key": flag.key, "active": False}]

    # matched (the rule), default (the default rule) and a user with no
    # context at all, who matches neither rule's condition.
    for context in (MATCHED, UNMATCHED, {}):
        server = _served(session_factory, flag.key, context)
        for user in USERS:
            local = _local(stored, user, context)
            assert (local["enabled"], local["reason"]) == server[user], (
                user,
                context,
            )


# ---------------------------------------------------------------------------
# P8, P9: the automatic monitor
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("automatic_rollbacks")
@pytest.mark.parametrize("rollout", [50, 0], ids=["global-50", "rule-only"])
def test_p8_p9_the_monitor_turns_the_flag_off_once(
    admin_client, db_session, session_factory, rollout
):
    flag = _flag(db_session, f"monitor-{rollout}", rollout, _dashboard_rule())
    _unhealthy(db_session, flag, rollback_percentage=0)

    first = _safety_tick(session_factory)
    assert first["metadata"]["rollbacks"] >= 1, first
    stored = _stored(db_session, flag)
    assert stored.status == FeatureFlagStatus.INACTIVE
    assert stored.rollout_percentage == 0
    assert _served(session_factory, flag.key, MATCHED) == ALL_OFF

    # The error window is still hot: a second tick writes no second record.
    _safety_tick(session_factory)
    (record,) = _records(db_session, flag)
    assert record.trigger_type == "automatic"
    assert record.previous_percentage == rollout
    assert record.target_percentage == 0


@pytest.mark.usefixtures("automatic_rollbacks")
def test_p9_a_partial_automatic_rollback_is_written_once(db_session, session_factory):
    flag = _flag(db_session, "monitor-partial", 50, _dashboard_rule())
    _unhealthy(db_session, flag, rollback_percentage=5)

    _safety_tick(session_factory)
    _safety_tick(session_factory)

    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 5)
    assert len(_records(db_session, flag)) == 1


# ---------------------------------------------------------------------------
# P12: an automatic partial rollback, against an independent oracle (UC-G11-5)
# ---------------------------------------------------------------------------

P12_USERS = [f"g115-{i:04d}" for i in range(2000)]
_P12_RNG = random.Random(11005)
P12_COUNTRY = {u: _P12_RNG.choice(("US",) * 3 + ("FR",) * 2) for u in P12_USERS}
SAFETY_MONITOR = "system:safety-monitor"

# O-FLAG's counts for these 2,000 ids and these two flag keys. If the oracle
# or the sample moves, these move, and the test says so instead of passing
# over a sample that tests nothing.
P12_MATCHED = 1186
P12_UNMATCHED = 814
P12_MATCHED_ON = 352  # bucket < 30
P12_MATCHED_BETWEEN = 223  # 10 <= bucket < 30: the users a global-only cut must keep
P12_UNMATCHED_ON_BEFORE = 313  # bucket < 40
P12_UNMATCHED_ON_AFTER = 82  # bucket < 10
P12_UNMATCHED_TURNED_OFF = 231


def _p12_schedule(db_session, flag, status) -> RolloutSchedule:
    row = RolloutSchedule(
        name=f"{PREFIX}{status.value}-{uuid.uuid4().hex[:6]}",
        feature_flag_id=flag.id,
        status=status,
        max_percentage=100,
        min_stage_duration=0,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _p12_statuses(db_session, schedules: dict) -> dict:
    db_session.expire_all()
    return {
        name: db_session.get(RolloutSchedule, row.id).status
        for name, row in schedules.items()
    }


def _p12_served(session_factory, key: str) -> dict[str, tuple[bool, str]]:
    """The server's answer for every id, each with its own country."""
    session = session_factory()
    try:
        row = session.query(FeatureFlag).filter(FeatureFlag.key == key).one()
        service = FeatureFlagService(session)
        out = {}
        for user in P12_USERS:
            answer = service.evaluate_flag_detailed(
                row, user, {"country": P12_COUNTRY[user]}
            )
            out[user] = (answer["enabled"], answer["reason"])
        return out
    finally:
        session.close()


def _p12_expected(key: str, global_percentage: int, rule_percentage: int) -> dict:
    """O-FLAG: a matched user is bucketed by the rule's own percentage, any
    other user by the flag's global percentage."""
    out = {}
    for user in P12_USERS:
        bucket = oracle_flag_bucket(user, key)
        if P12_COUNTRY[user] == "US":
            out[user] = (bucket < rule_percentage, "targeting_rule")
        else:
            out[user] = (bucket < global_percentage, "rollout")
    return out


def _p12_diff(answered: dict, expected: dict, key: str) -> str:
    wrong = [u for u in P12_USERS if answered[u] != expected[u]]
    first = [
        (u, P12_COUNTRY[u], oracle_flag_bucket(u, key), answered[u], expected[u])
        for u in wrong[:10]
    ]
    return f"{len(wrong)}/{len(P12_USERS)} answers differ from O-FLAG; first: {first}"


@pytest.mark.usefixtures("automatic_rollbacks")
def test_p12_an_automatic_partial_rollback_keeps_rule_users_and_pauses_only_the_active_schedule(
    db_session, session_factory
):
    flag = _flag(db_session, "uc-g11-5", 40, _native_rule(30))
    other = _flag(db_session, "uc-g11-5-other", 50, None)
    # The shared schema's defaults must never roll the bystander back.
    db_session.add(
        FeatureFlagSafetyConfig(feature_flag_id=other.id, enabled=False, metrics=None)
    )
    db_session.commit()
    # Written directly: this test does not test the API's one-ACTIVE-per-flag rule.
    schedules = {
        status.name: _p12_schedule(db_session, flag, status)
        for status in (
            RolloutScheduleStatus.ACTIVE,
            RolloutScheduleStatus.DRAFT,
            RolloutScheduleStatus.PAUSED,
            RolloutScheduleStatus.COMPLETED,
            RolloutScheduleStatus.CANCELLED,
        )
    }
    bystander = {
        "OTHER_ACTIVE": _p12_schedule(db_session, other, RolloutScheduleStatus.ACTIVE)
    }
    statuses_before = _p12_statuses(db_session, {**schedules, **bystander})
    _unhealthy(db_session, flag, rollback_percentage=10)

    # The sample is what it is claimed to be.
    matched = [u for u in P12_USERS if P12_COUNTRY[u] == "US"]
    unmatched = [u for u in P12_USERS if P12_COUNTRY[u] != "US"]
    bucket = {u: oracle_flag_bucket(u, flag.key) for u in P12_USERS}
    assert (len(matched), len(unmatched)) == (P12_MATCHED, P12_UNMATCHED)
    assert sum(bucket[u] < 30 for u in matched) == P12_MATCHED_ON
    assert sum(10 <= bucket[u] < 30 for u in matched) == P12_MATCHED_BETWEEN
    assert sum(bucket[u] < 40 for u in unmatched) == P12_UNMATCHED_ON_BEFORE
    assert sum(bucket[u] < 10 for u in unmatched) == P12_UNMATCHED_ON_AFTER
    assert sum(10 <= bucket[u] < 40 for u in unmatched) == P12_UNMATCHED_TURNED_OFF
    assert len(set(bucket.values())) == 100

    # 1. Before the tick the server answers as O-FLAG does.
    before = _p12_served(session_factory, flag.key)
    expected_before = _p12_expected(flag.key, 40, 30)
    assert before == expected_before, _p12_diff(before, expected_before, flag.key)
    matched_before = {u: before[u] for u in matched}

    # 2. One tick of the real monitor.
    tick = _safety_tick(session_factory)
    assert tick["metadata"]["rollbacks"] >= 1, tick

    # 3. F: ACTIVE at 10%, rules as written. G: unchanged.
    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (FeatureFlagStatus.ACTIVE, 10)
    assert stored.targeting_rules == _native_rule(30)
    stored_other = _stored(db_session, other)
    assert (stored_other.status, stored_other.rollout_percentage) == (
        FeatureFlagStatus.ACTIVE,
        50,
    )

    # 4. One automatic record on F, none on G.
    (record,) = _records(db_session, flag)
    assert record.trigger_type == "automatic"
    assert (record.previous_percentage, record.target_percentage) == (40, 10)
    assert _records(db_session, other) == []

    # 5. Only F's ACTIVE schedule was paused.
    expected_statuses = {**statuses_before, "ACTIVE": RolloutScheduleStatus.PAUSED}
    assert _p12_statuses(db_session, {**schedules, **bystander}) == expected_statuses

    # 6. ALL of F's audit rows: exactly one, by the monitor, naming the pause.
    db_session.expire_all()
    audit = db_session.query(AuditLog).filter(AuditLog.entity_id == flag.id).all()
    assert [(row.action_type, row.user_email, row.user_id) for row in audit] == [
        ("safety_rollback", SAFETY_MONITOR, None)
    ]
    new_value = json.loads(audit[0].new_value)
    assert new_value["paused_schedules"] == [str(schedules["ACTIVE"].id)]
    assert new_value["deactivated"] is False
    assert (new_value["previous_percentage"], new_value["new_percentage"]) == (40, 10)

    # 7. Afterwards: matched users unchanged, the rest at the new 10%.
    after = _p12_served(session_factory, flag.key)
    expected_after = _p12_expected(flag.key, 10, 30)
    assert after == expected_after, _p12_diff(after, expected_after, flag.key)
    assert {u: after[u] for u in matched} == matched_before
    assert sum(after[u][0] for u in matched) == P12_MATCHED_ON
    assert sum(after[u][0] for u in unmatched) == P12_UNMATCHED_ON_AFTER
    assert (
        sum(before[u][0] for u in unmatched) - sum(after[u][0] for u in unmatched)
        == P12_UNMATCHED_TURNED_OFF
    )


# ---------------------------------------------------------------------------
# P10: a rollout schedule cannot undo a rollback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", [0, 10], ids=["to-0", "to-10"])
def test_p10_a_tick_and_a_stage_advance_after_a_rollback_leave_users_off(
    admin_client, db_session, session_factory, target
):
    flag = _flag(db_session, f"schedule-{target}", 50, None)
    schedule = _schedule(db_session, flag)

    body = _rollback(admin_client, flag, target)
    assert body["success"] is True, body
    assert body["details"]["paused_schedules"] == [str(schedule.id)]
    assert _schedule_status(db_session, schedule) == RolloutScheduleStatus.PAUSED

    _rollout_tick(session_factory)
    pending = _stage_ids(db_session, schedule)[1]
    advance = admin_client.post(f"{SCHEDULES}/stages/{pending}/advance")
    assert advance.status_code == 400, advance.text

    stored = _stored(db_session, flag)
    assert stored.rollout_percentage == target
    assert _schedule_status(db_session, schedule) == RolloutScheduleStatus.PAUSED
    expected_on = set() if target == 0 else _under(target, flag.key)
    assert _enabled(_served(session_factory, flag.key, UNMATCHED)) == expected_on


# ---------------------------------------------------------------------------
# P11: the documented restore steps give back the pre-rollback state
# ---------------------------------------------------------------------------


def test_p11_the_documented_restore_steps_restore_every_user(
    admin_client, db_session, session_factory
):
    flag = _flag(db_session, "restore", 40, _native_rule(30))
    schedule = _schedule(db_session, flag)
    before = {
        "matched": _served(session_factory, flag.key, MATCHED),
        "unmatched": _served(session_factory, flag.key, UNMATCHED),
    }

    body = _rollback(admin_client, flag, 0)
    assert body["success"] is True, body

    # safety.md "Re-Enabling After Rollback", in order:
    # 1. turn the flag on;
    on = admin_client.post(f"{FLAGS}/{flag.id}/activate")
    assert on.status_code == 200, on.text
    # 2. set the rollout back to the response's previous_percentage;
    put = admin_client.put(
        f"{FLAGS}/{flag.id}",
        json={"rollout_percentage": body["previous_percentage"]},
    )
    assert put.status_code == 200, put.text
    # 3. resume the paused schedule explicitly.
    resumed = admin_client.post(f"{SCHEDULES}/{schedule.id}/activate")
    assert resumed.status_code == 200, resumed.text

    after = {
        "matched": _served(session_factory, flag.key, MATCHED),
        "unmatched": _served(session_factory, flag.key, UNMATCHED),
    }
    assert after == before
    assert _schedule_status(db_session, schedule) == RolloutScheduleStatus.ACTIVE


# ---------------------------------------------------------------------------
# Refusals name their reason; only the active schedule is paused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "rollout", "target", "message"),
    [
        (FeatureFlagStatus.ARCHIVED, 50, 0, "is archived; nothing to roll back"),
        (FeatureFlagStatus.INACTIVE, 50, 0, "is already off; nothing to roll back"),
        (FeatureFlagStatus.ACTIVE, 5, 10, "is already at 5% (target 10%)"),
    ],
    ids=["archived", "inactive", "at-or-below"],
)
def test_a_rollback_that_changes_nothing_says_why(
    admin_client, db_session, status, rollout, target, message
):
    flag = _flag(db_session, f"noop-{status.value.lower()}", rollout, None)
    flag.status = status
    db_session.commit()
    schedule = _schedule(db_session, _stored(db_session, flag))

    body = _rollback(admin_client, flag, target)

    assert body["success"] is False, body
    assert message in body["message"]
    stored = _stored(db_session, flag)
    assert (stored.status, stored.rollout_percentage) == (status, rollout)
    assert _schedule_status(db_session, schedule) == RolloutScheduleStatus.PAUSED
    assert _records(db_session, flag) == []


# ---------------------------------------------------------------------------
# PE C1: one transaction, even when the flag has no stored safety config
# ---------------------------------------------------------------------------


def test_a_rollback_commits_exactly_once_on_a_flag_with_no_config(
    db_session, session_factory
):
    flag = _flag(db_session, "one-commit", 50, _dashboard_rule())
    assert (
        db_session.query(FeatureFlagSafetyConfig)
        .filter(FeatureFlagSafetyConfig.feature_flag_id == flag.id)
        .count()
        == 0
    )

    session = session_factory()
    commits = []

    def count(s):
        # A savepoint's release also fires after_commit (the audit entry is
        # written in one, #221); it is not a commit and releases no lock.
        if not s.in_nested_transaction():
            commits.append(1)

    event.listen(session, "after_commit", count)
    try:
        result = SafetyService(session).execute_rollback(
            session, flag.id, target_percentage=0
        )
    finally:
        session.close()

    assert result.success is True, result.message
    assert len(commits) == 1
    db_session.expire_all()
    # And it gave the flag no safety config: it stays on the defaults (#1206).
    assert (
        db_session.query(FeatureFlagSafetyConfig)
        .filter(FeatureFlagSafetyConfig.feature_flag_id == flag.id)
        .count()
        == 0
    )
