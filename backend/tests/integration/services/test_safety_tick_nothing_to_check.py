"""The safety tick spends no queries on a flag with no threshold (#2795).

``SafetyService.flags_with_nothing_to_check`` picks the ACTIVE flags whose
check can only answer "healthy"; the tick counts them and checks every other
flag in full. Each outcome is asserted as the tick runs and with that selection
emptied, when every flag is checked in full: the two must agree.
"""

import asyncio
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event, null, text
from sqlalchemy.orm import sessionmaker

from backend.app.core import safety_scheduler as scheduler_module
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.metrics.metric import ErrorLog, MetricType, RawMetric
from backend.app.models.safety import FeatureFlagSafetyConfig, SafetySettings
from backend.app.services.safety_service import SafetyService

pytestmark = pytest.mark.integration

LOW = {"error_rate": {"critical_threshold": 0.05}}
HIGH = {"error_rate": {"critical_threshold": 0.9}}
NO_CONFIG = object()

#: name -> (stored metrics, monitoring on). Each flag's error rate is 20%.
FLAGS = {
    "no-config": (NO_CONFIG, True),
    "empty": ({}, True),
    "json-null": (None, True),
    "off": (LOW, False),
    "off-empty": ({}, False),
    "healthy": (HIGH, True),
    "breached": (LOW, True),
    "bad-value": ({"error_rate": {"critical_threshold": "x"}}, True),
    "bad-shape": ([], True),
}


@pytest.fixture
def world(db_session):
    """Only the test's flags are ACTIVE, and only its settings row exists."""
    kept = [
        (row.enable_automatic_rollbacks, row.default_metrics)
        for row in db_session.query(SafetySettings)
    ]
    active = db_session.query(FeatureFlag.id).filter(FeatureFlag.status == "ACTIVE")
    others = [flag_id for (flag_id,) in active]
    status = db_session.query(FeatureFlag).filter(FeatureFlag.id.in_(others)).update
    status({"status": FeatureFlagStatus.INACTIVE}, synchronize_session=False)
    db_session.query(SafetySettings).delete()
    db_session.commit()
    yield db_session
    db_session.rollback()
    mine = [f.id for f in db_session.query(FeatureFlag).filter_by(name="c2795")]
    for column in (
        ErrorLog.feature_flag_id,
        RawMetric.feature_flag_id,
        AuditLog.entity_id,
        FeatureFlag.id,
    ):
        db_session.query(column.class_).filter(column.in_(mine)).delete(
            synchronize_session=False
        )
    db_session.query(SafetySettings).delete()
    for rollbacks, default_metrics in kept:
        _settings(db_session, default_metrics, rollbacks)
    status({"status": FeatureFlagStatus.ACTIVE}, synchronize_session=False)
    db_session.commit()


def _settings(db, default_metrics, rollbacks=True) -> None:
    db.add(
        SafetySettings(
            enable_automatic_rollbacks=rollbacks, default_metrics=default_metrics
        )
    )
    db.commit()


def _flag(db, key, metrics=NO_CONFIG, enabled=True, errors=20) -> None:
    flag = FeatureFlag(key=key, name="c2795", status="ACTIVE", rollout_percentage=50)
    db.add(flag)
    db.flush()
    of_flag = {"feature_flag_id": flag.id}
    if metrics is not NO_CONFIG:
        db.add(FeatureFlagSafetyConfig(**of_flag, enabled=enabled, metrics=metrics))
    if errors:
        evaluation = MetricType.FLAG_EVALUATION.value
        db.add(RawMetric(**of_flag, metric_type=evaluation, count=100))
        for _ in range(errors):
            db.add(ErrorLog(**of_flag, error_type="crash", message="c2795"))
    db.commit()


@pytest.fixture
def tick(world, monkeypatch):
    """Runs one tick: (processed, failed, flags rolled back), statements."""
    engine = world.get_bind()
    monkeypatch.setattr(
        scheduler_module, "SessionLocal", sessionmaker(bind=engine, autoflush=False)
    )

    def run():
        scheduler = scheduler_module.SafetyScheduler(interval_minutes=1)
        scheduler._notification_service = alerts = MagicMock()
        statements = []

        def count(conn, cursor, statement, *_):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            result = asyncio.run(scheduler.check_feature_flags_safety())
        finally:
            event.remove(engine, "before_cursor_execute", count)
        off = world.query(FeatureFlag.key).filter_by(name="c2795", status="INACTIVE")
        rolled_back = {key for (key,) in off}
        calls = alerts.notify_safety_rollback.call_args_list
        assert {c.kwargs["feature_flag_name"] for c in calls} == rolled_back
        assert result["metadata"]["rollbacks"] == len(calls) == len(rolled_back)
        outcome = (result["items_processed"], result["items_failed"], rolled_back)
        return outcome, len(statements)

    return run


@pytest.fixture(params=["as-it-runs", "all-in-full"])
def both_ways(request, monkeypatch):
    if request.param == "all-in-full":
        monkeypatch.setattr(
            SafetyService, "flags_with_nothing_to_check", lambda self: set()
        )


# Counted: every flag but the two that are off and the two that cannot be read.
# Settings that cannot be read fail every flag that is on, after the four with
# a readable configuration of their own were counted.
@pytest.mark.parametrize(
    "default_metrics, rollbacks, expected",
    [
        pytest.param(null(), True, (5, 2, {"breached"}), id="sql-null"),
        pytest.param(None, True, (5, 2, {"breached"}), id="json-null"),
        pytest.param({}, True, (5, 2, {"breached"}), id="empty"),
        pytest.param(LOW, True, (5, 2, {"breached", "no-config"}), id="breached"),
        pytest.param(HIGH, True, (5, 2, {"breached"}), id="healthy"),
        pytest.param(LOW, False, (5, 2, set()), id="rollbacks-off"),
        pytest.param([], True, (4, 7, set()), id="unreadable"),
    ],
)
def test_the_tick_finds_what_a_full_check_of_every_flag_finds(
    world, tick, both_ways, default_metrics, rollbacks, expected
):
    _settings(world, default_metrics, rollbacks)
    for key, (metrics, enabled) in FLAGS.items():
        _flag(world, key, metrics, enabled)
    assert tick()[0] == expected


@pytest.mark.parametrize("enabled, rows", [(True, [False]), (False, [])])
def test_the_tick_creates_the_default_settings_row(
    world, tick, both_ways, enabled, rows
):
    _flag(world, "first", {}, enabled)
    tick()
    stored = world.query(SafetySettings.enable_automatic_rollbacks).all()
    assert [on for (on,) in stored] == rows


@pytest.mark.regression
def test_flags_with_nothing_to_check_add_no_statement(world, tick, monkeypatch):
    _settings(world, None)
    monkeypatch.setattr(scheduler_module, "logger", MagicMock())
    statements = []
    for first, last in ((0, 50), (50, 200)):
        for n in range(first, last):
            _flag(world, str(n), ({}, None, NO_CONFIG)[n % 3], errors=0)
        outcome, count = tick()
        assert outcome == (last, 0, set())
        statements.append(count)
    assert statements[0] == statements[1]
    said = [c.args[1:] for c in scheduler_module.logger.info.call_args_list]
    assert [args for args in said if args] == [(50,), (200,)], "one line a tick"


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE safety_settings SET enable_automatic_rollbacks = false",
        "UPDATE feature_flag_safety_configs SET enabled = false",
        "UPDATE feature_flag_safety_configs SET metrics = jsonb_set(metrics,"
        " '{error_rate,critical_threshold}', '0.9')",
    ],
    ids=["rollbacks-off", "monitoring-off", "threshold-raised"],
)
def test_a_change_saved_during_the_tick_stops_the_rollback(
    world, tick, monkeypatch, change
):
    """A second connection commits ``change`` after the tick has picked the
    flags to check, just before it reads the breached one's configuration."""
    _settings(world, None)
    _flag(world, "empty", {})
    _flag(world, "breached", LOW)
    read_config = SafetyService.async_get_feature_flag_safety_config
    changed = []

    async def change_first(self, feature_flag_id):
        if not changed:
            with world.get_bind().begin() as other:
                changed.append(other.execute(text(change)).rowcount)
        return await read_config(self, feature_flag_id)

    monkeypatch.setattr(
        SafetyService, "async_get_feature_flag_safety_config", change_first
    )
    (_, failed, rolled_back), _ = tick()
    assert changed[0] >= 1
    assert (failed, rolled_back) == (0, set())
