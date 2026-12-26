"""Every core route that changes something writes its audit entry (#221).

The real routes on Postgres, signed in with local tokens as non-superusers of
the right role (superusers only where the route is superuser-only), read back
in a session of the test's own:

* each request writes exactly the entries listed (normally one) with the
  right action, entity, actor and values, and changes ``audit_events_v2`` by
  exactly what it did before: one event for flag and experiment create,
  update and delete, none for anything else;
* an entry holds no request text it is not allowed to (descriptions, rules,
  passwords, the API key or its hash);
* route sites write after the change commits and fail open: with every audit
  insert refused, the change is kept and one ERROR without values is logged.
  The feature flag routes are the exception (#1042): their entries are written
  with the change, so bulk toggle keeps nothing and answers 500
  (``test_flag_change_audit_strict.py`` covers each of them);
* a superuser's change to a user's role, superuser flag or active status, and
  a change to a user's name, email address, username or password (#2427), is
  written together with its entry or not at all; user changes record the
  superuser flag;
* a Cognito sign-in through ``POST /auth/token`` or the Hosted UI's code
  exchange, ``POST /auth/cognito/exchange`` (against a moto user pool and a
  fake token endpoint, never AWS), writes ``user_login`` with the provider
  ``cognito`` when the identity has an account, and nothing when it has none
  or is refused.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints import auth as auth_endpoints
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.core.metrics import audit_write_failures_total
from backend.app.main import app
from backend.app.middleware import rate_limiter
from backend.app.models.api_key import APIKey
from backend.app.models.audit_log import ActionType, AuditLog, EntityType
from backend.app.models.bandit_state import BanditState
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.global_holdout import GlobalHoldout
from backend.app.models.library_metric import LibraryMetric
from backend.app.models.mutual_exclusion_group import MutualExclusionGroup
from backend.app.models.rollout_schedule import RolloutSchedule
from backend.app.models.segment import Segment
from backend.app.models.user import User, UserRole
from backend.app.services.audit_service import (
    AuditService,
    audit_snapshot,
    record_experiment_change,
)
from backend.app.services.cognito_accounts import cognito_external_id
from backend.tests.smoke.test_audit_inventory import INVENTORY as AUDIT_INVENTORY
from backend.tests.smoke.test_audit_inventory import Audited

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
P = "ae221"
V1 = "/api/v1"
PASSWORD = "Ae221-Passw0rd"


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def fresh(test_db):
    factory = sessionmaker(bind=test_db, expire_on_commit=False)

    def open_session():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return open_session


@pytest.fixture
def client(test_db):
    factory = sessionmaker(bind=test_db, autocommit=False, autoflush=False)

    def override_get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


def _make_user(db_session, role, *, superuser=False, email=True, username=True):
    from backend.app.api.v1.endpoints.users import get_password_hash

    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{P}_{role.name.lower()}_{suffix}" if username else None,
        email=f"{P}_{suffix}@example.com" if email else None,
        full_name="Audit Events User",
        hashed_password=get_password_hash(PASSWORD),
        is_active=True,
        is_superuser=superuser,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture
def developer(db_session):
    return _make_user(db_session, UserRole.DEVELOPER)


@pytest.fixture
def admin(db_session):
    """ADMIN by role, not a superuser."""
    return _make_user(db_session, UserRole.ADMIN)


@pytest.fixture
def superuser(db_session):
    return _make_user(db_session, UserRole.ADMIN, superuser=True)


@pytest.fixture
def target(db_session):
    """A user the superuser changes."""
    return _make_user(db_session, UserRole.VIEWER)


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    """Leave nothing behind: the other suites list flags, holdouts and users."""
    yield
    db_session.rollback()
    s = db_session
    flag_ids = [
        r.id for r in s.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{P}-%"))
    ]
    for schedule in s.query(RolloutSchedule).filter(
        RolloutSchedule.feature_flag_id.in_(flag_ids)
    ):
        s.delete(schedule)
    s.commit()
    users = s.query(User).filter(User.username.like(f"{P}_%")).all()
    user_ids = [u.id for u in users]
    # Clones are named "Copy of ...": every experiment these users own goes,
    # so none is left with a NULL owner once they are deleted.
    exps = (
        s.query(Experiment)
        .filter(Experiment.name.like(f"{P}%") | Experiment.owner_id.in_(user_ids))
        .all()
    )
    exp_ids = [e.id for e in exps]
    s.query(BanditState).filter(BanditState.experiment_id.in_(exp_ids)).delete(
        synchronize_session=False
    )
    for exp in exps:
        s.delete(exp)
    s.commit()
    s.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
        synchronize_session=False
    )
    for model in (GlobalHoldout, MutualExclusionGroup, Segment, LibraryMetric):
        s.query(model).filter(model.name.like(f"{P}%")).delete(
            synchronize_session=False
        )
    s.query(APIKey).filter(APIKey.user_id.in_(user_ids)).delete(
        synchronize_session=False
    )
    s.query(AuditLog).filter(
        AuditLog.user_email.like(f"{P}%") | AuditLog.entity_name.like(f"{P}%")
    ).delete(synchronize_session=False)
    for user in users:
        s.delete(user)
    s.commit()


@pytest.fixture
def audit_insert_refused(db_session):
    """Every insert into ``audit_logs`` raises while the test runs."""
    db_session.execute(
        text(
            f"CREATE OR REPLACE FUNCTION {SCHEMA}.ae221_refuse_audit() "
            "RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'ae221 refused'; END $$"
        )
    )
    db_session.execute(
        text(
            f"CREATE TRIGGER ae221_refuse_audit BEFORE INSERT ON {SCHEMA}.audit_logs "
            f"FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.ae221_refuse_audit()"
        )
    )
    db_session.commit()

    def drop():
        db_session.rollback()
        db_session.execute(
            text(f"DROP TRIGGER IF EXISTS ae221_refuse_audit ON {SCHEMA}.audit_logs")
        )
        db_session.execute(
            text(f"DROP FUNCTION IF EXISTS {SCHEMA}.ae221_refuse_audit()")
        )
        db_session.commit()

    try:
        yield drop
    finally:
        drop()


# --- helpers ------------------------------------------------------------------


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


class Written:
    """The audit rows and ``audit_events_v2`` events one request produced."""

    def __init__(self, fresh):
        self.fresh = fresh
        self.since = datetime.now(timezone.utc) - timedelta(milliseconds=1)
        self.v2_before = self._v2()

    def _v2(self):
        session = self.fresh()
        try:
            return session.execute(
                text(f"SELECT count(*) FROM {SCHEMA}.audit_events_v2")
            ).scalar()
        finally:
            session.close()

    def rows(self):
        """Rows stamped between the mark and now. The upper bound matters:
        other suites leave rows dated in the future."""
        until = datetime.now(timezone.utc) + timedelta(milliseconds=1)
        session = self.fresh()
        try:
            return (
                session.query(AuditLog)
                .filter(AuditLog.timestamp >= self.since)
                .filter(AuditLog.timestamp <= until)
                .order_by(AuditLog.timestamp)
                .all()
            )
        finally:
            session.close()

    def v2_delta(self):
        return self._v2() - self.v2_before


def _one(written, action, entity_type, entity_id, actor, *, v2_delta=0):
    """Exactly one row since the mark, for this action, entity and actor."""
    rows = written.rows()
    assert len(rows) == 1, (
        f"expected 1, found {len(rows)}: {[(r.action_type, r.entity_type) for r in rows]}"
    )
    row = rows[0]
    assert row.action_type == action
    assert row.entity_type == entity_type
    assert str(row.entity_id) == str(entity_id)
    assert row.user_id == actor.id
    assert row.user_email == (actor.email or actor.username or "system")
    assert written.v2_delta() == v2_delta, f"audit_events_v2 delta {written.v2_delta()}"
    return row


def _values(row):
    def load(v):
        return json.loads(v) if v else None

    return load(row.old_value), load(row.new_value)


def _flag(db_session, status=FeatureFlagStatus.INACTIVE, owner=None):
    flag = FeatureFlag(
        key=f"{P}-{uuid.uuid4().hex[:10]}",
        name=f"{P} flag",
        status=status,
        rollout_percentage=0,
        owner_id=owner.id if owner else None,
    )
    db_session.add(flag)
    db_session.commit()
    return flag


def _experiment_payload(name=None):
    return {
        "name": name or f"{P} exp {uuid.uuid4().hex[:6]}",
        "description": "ae221 description",
        "hypothesis": "ae221 hypothesis",
        "experiment_type": "a_b",
        "variants": [
            {"name": "Control", "is_control": True, "traffic_allocation": 50},
            {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [
            {
                "name": "Conversion Rate",
                "event_name": "purchase",
                "metric_type": "conversion",
                "is_primary": True,
            }
        ],
    }


def _create_experiment(client, user):
    response = client.post(
        f"{V1}/experiments/", json=_experiment_payload(), headers=_auth(user)
    )
    assert response.status_code == 201, response.text
    return response.json()


def _put_body(user, **changes):
    """A user PUT body: the schema needs the username and email, unchanged."""
    return {"username": user.username, "email": user.email, **changes}


def _rules(value="US"):
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "country", "operator": "equals", "value": value}
                ],
            }
        ],
    }


# --- G3: feature flags --------------------------------------------------------


@pytest.mark.parametrize("path", ["/feature-flags/", "/feature-flags"])
def test_flag_create(client, fresh, developer, path):
    w = Written(fresh)
    response = client.post(
        f"{V1}{path}",
        json={"key": f"{P}-{uuid.uuid4().hex[:8]}", "name": f"{P} created"},
        headers=_auth(developer),
    )
    assert response.status_code == 201, response.text
    row = _one(
        w,
        "feature_flag_create",
        "feature_flag",
        response.json()["id"],
        developer,
        v2_delta=1,
    )
    old, new = _values(row)
    assert old is None
    assert new["key"] == response.json()["key"]
    assert new["status"] == "INACTIVE"


def test_flag_update_records_only_what_changed(client, fresh, db_session, developer):
    flag = _flag(db_session)
    w = Written(fresh)
    response = client.put(
        f"{V1}/feature-flags/{flag.id}",
        json={"name": f"{P} renamed", "description": "ae221 secret words"},
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "feature_flag_update", "feature_flag", flag.id, developer, v2_delta=1)
    old, new = _values(row)
    assert old == {"name": f"{P} flag"}
    assert new == {"name": f"{P} renamed", "changed_fields": ["description"]}


@pytest.mark.regression
def test_a_change_of_a_flags_tags_alone_is_named(client, fresh, db_session, developer):
    """A flag's tags decide which flags an alert hook covers (#2217): the
    entry names them, and never holds their text."""
    flag = _flag(db_session)
    tag = f"ae221tag{uuid.uuid4().hex[:8]}"
    w = Written(fresh)
    response = client.put(
        f"{V1}/feature-flags/{flag.id}", json={"tags": [tag]}, headers=_auth(developer)
    )
    assert response.status_code == 200, response.text
    row = _one(w, "feature_flag_update", "feature_flag", flag.id, developer, v2_delta=1)
    assert _values(row) == (None, {"changed_fields": ["tags"]})
    for column in (row.entity_name, row.old_value, row.new_value, row.reason):
        assert tag not in (column or "")


@pytest.mark.regression
@pytest.mark.parametrize("tagged", [True, False], ids=["with-tags", "without"])
def test_a_flag_created_with_tags_names_them(client, fresh, developer, tagged):
    """A flag created with tags is covered at once by every alert hook with
    one of them (#2217): its create entry names them, never their text, as a
    change of them does. A flag created without tags names nothing."""
    tag = f"ae221tag{uuid.uuid4().hex[:8]}"
    body = {"key": f"{P}-{uuid.uuid4().hex[:8]}", "name": f"{P} tagged"}
    if tagged:
        body["tags"] = [tag]
    w = Written(fresh)
    response = client.post(f"{V1}/feature-flags/", json=body, headers=_auth(developer))
    assert response.status_code == 201, response.text
    row = _one(
        w,
        "feature_flag_create",
        "feature_flag",
        response.json()["id"],
        developer,
        v2_delta=1,
    )
    old, new = _values(row)
    assert old is None
    assert new == {
        "key": body["key"],
        "name": body["name"],
        "status": "INACTIVE",
        "rollout_percentage": 0,
        "value_type": "boolean",
        **({"changed_fields": ["tags"]} if tagged else {}),
    }
    for column in (row.entity_name, row.old_value, row.new_value, row.reason):
        assert tag not in (column or "")


def test_flag_delete(client, fresh, db_session, developer):
    flag = _flag(db_session)
    w = Written(fresh)
    response = client.delete(f"{V1}/feature-flags/{flag.id}", headers=_auth(developer))
    assert response.status_code == 204, response.text
    row = _one(w, "feature_flag_delete", "feature_flag", flag.id, developer, v2_delta=1)
    assert _values(row)[0]["key"] == flag.key


@pytest.mark.parametrize(
    "verb,start,action,end",
    [
        ("activate", FeatureFlagStatus.INACTIVE, "feature_flag_activate", "ACTIVE"),
        ("deactivate", FeatureFlagStatus.ACTIVE, "feature_flag_deactivate", "INACTIVE"),
        ("toggle", FeatureFlagStatus.INACTIVE, "toggle_enable", None),
        ("enable", FeatureFlagStatus.INACTIVE, "toggle_enable", None),
        ("disable", FeatureFlagStatus.ACTIVE, "toggle_disable", None),
        ("unarchive", FeatureFlagStatus.ARCHIVED, "feature_flag_update", None),
    ],
)
def test_flag_status_verbs(
    client, fresh, db_session, developer, verb, start, action, end
):
    flag = _flag(db_session, start)
    w = Written(fresh)
    response = client.post(
        f"{V1}/feature-flags/{flag.id}/{verb}", json={}, headers=_auth(developer)
    )
    assert response.status_code == 200, response.text
    row = _one(w, action, "feature_flag", flag.id, developer)
    if end:
        assert _values(row) == ({"status": start.value}, {"status": end})


def test_flag_activate_that_changes_nothing_writes_nothing(
    client, fresh, db_session, developer
):
    flag = _flag(db_session, FeatureFlagStatus.ACTIVE)
    w = Written(fresh)
    response = client.post(
        f"{V1}/feature-flags/{flag.id}/activate", headers=_auth(developer)
    )
    assert response.status_code == 200, response.text
    assert w.rows() == []


def test_flag_deactivate_that_changes_nothing_writes_nothing(
    client, fresh, db_session, developer
):
    flag = _flag(db_session, FeatureFlagStatus.INACTIVE)
    w = Written(fresh)
    response = client.post(
        f"{V1}/feature-flags/{flag.id}/deactivate", headers=_auth(developer)
    )
    assert response.status_code == 200, response.text
    assert w.rows() == []


@pytest.mark.parametrize(
    "via,verb,start,action",
    [
        ("route", "enable", FeatureFlagStatus.ACTIVE, "toggle_enable"),
        ("route", "disable", FeatureFlagStatus.INACTIVE, "toggle_disable"),
        ("route", "disable", FeatureFlagStatus.ARCHIVED, "toggle_disable"),
        ("bulk", "enable", FeatureFlagStatus.ACTIVE, "toggle_enable"),
        ("bulk", "disable", FeatureFlagStatus.INACTIVE, "toggle_disable"),
        ("bulk", "disable", FeatureFlagStatus.ARCHIVED, "toggle_disable"),
        ("bulk", "archive", FeatureFlagStatus.ARCHIVED, "feature_flag_update"),
    ],
)
def test_enable_and_disable_that_change_nothing_still_write_one_entry(
    client, fresh, db_session, developer, via, verb, start, action
):
    """audit-logging.md: a request that leaves the status unchanged writes one
    entry with old_value equal to new_value (``/activate`` and ``/deactivate``
    write none, pinned beside this test)."""
    flag = _flag(db_session, start)
    w = Written(fresh)
    if via == "route":
        response = client.post(
            f"{V1}/feature-flags/{flag.id}/{verb}", json={}, headers=_auth(developer)
        )
        assert response.status_code == 200, response.text
    else:
        # A second id that does not exist fails and must get no entry or id.
        response = client.post(
            f"{V1}/feature-flags/bulk-toggle",
            json={"flag_ids": [str(flag.id), str(uuid.uuid4())], "action": verb},
            headers=_auth(developer),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["succeeded"], body["failed"]) == (1, 1), body
    row = _one(w, action, "feature_flag", flag.id, developer)
    # The status words are stored as they are, not as JSON.
    assert row.old_value == row.new_value == start.value, (
        row.old_value,
        row.new_value,
    )
    if via == "bulk":
        assert body["audit_log_ids"] == [str(row.id)]
    flag_status = db_session.query(FeatureFlag.status).filter_by(id=flag.id).scalar()
    assert flag_status == start


@pytest.mark.parametrize(
    "path, body, action, v2_delta",
    [
        ("staging", {"is_active": True}, "feature_flag_environment_update", 0),
        ("production", {"is_active": True}, "feature_flag_update", 1),
        ("staging/promote", {"from": "production"}, "feature_flag_promote", 0),
    ],
    ids=["staging", "production", "promote"],
)
def test_flag_environment_changes(
    client, fresh, db_session, developer, path, body, action, v2_delta
):
    """A flag's settings per environment (#2011). A promotion into production
    writes two entries: ``test_flag_environments_api.py``."""
    flag = _flag(db_session)
    w = Written(fresh)
    response = client.request(
        "POST" if path.endswith("promote") else "PUT",
        f"{V1}/feature-flags/{flag.id}/environments/{path}",
        json=body,
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, action, "feature_flag", flag.id, developer, v2_delta=v2_delta)
    old, new = _values(row)
    if path == "production":
        assert (old, new) == ({"status": "INACTIVE"}, {"status": "ACTIVE"})
    else:
        assert old["environment"] == new["environment"] == "staging"


def test_bulk_toggle_one_entry_per_flag(client, fresh, db_session, developer):
    flags = [_flag(db_session) for _ in range(2)]
    w = Written(fresh)
    response = client.post(
        f"{V1}/feature-flags/bulk-toggle",
        json={"flag_ids": [str(f.id) for f in flags], "action": "enable"},
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    rows = w.rows()
    assert sorted(str(r.entity_id) for r in rows) == sorted(str(f.id) for f in flags)
    assert {r.action_type for r in rows} == {"toggle_enable"}
    assert sorted(response.json()["audit_log_ids"]) == sorted(str(r.id) for r in rows)
    assert w.v2_delta() == 0


def test_rollout_schedule_routes_record_on_the_flag(
    client, fresh, db_session, developer
):
    """The ten schedule and stage routes, in an order each one accepts."""
    flag = _flag(db_session, owner=developer)
    h = _auth(developer)
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    later = (datetime.now(timezone.utc) + timedelta(hours=72)).isoformat()

    def step(method, path, verb, json_body=None, status=(200, 201, 204)):
        w = Written(fresh)
        response = client.request(
            method, f"{V1}/rollout-schedules{path}", json=json_body, headers=h
        )
        assert response.status_code in status, (verb, response.text)
        row = _one(w, "feature_flag_update", "feature_flag", flag.id, developer)
        assert row.reason == f"rollout schedule {verb}"
        return response, row

    created, _ = step(
        "POST",
        "/",
        "created",
        {
            "name": f"{P} schedule",
            "feature_flag_id": str(flag.id),
            "start_date": soon,
            "end_date": later,
            "max_percentage": 100,
            "min_stage_duration": 1,
            "stages": [
                {
                    "name": "One",
                    "stage_order": 1,
                    "target_percentage": 25,
                    "trigger_type": "manual",
                },
                {
                    "name": "Two",
                    "stage_order": 2,
                    "target_percentage": 100,
                    "trigger_type": "manual",
                },
            ],
        },
    )
    schedule = created.json()
    sid = schedule["id"]
    first = next(s for s in schedule["stages"] if s["stage_order"] == 1)
    step("PUT", f"/{sid}", "updated", {"name": f"{P} schedule renamed"})
    added, _ = step(
        "POST",
        f"/{sid}/stages",
        "stage added",
        {
            "name": "Three",
            "stage_order": 3,
            "target_percentage": 100,
            "trigger_type": "manual",
        },
    )
    stage3 = added.json()["id"]
    step("PUT", f"/stages/{stage3}", "stage updated", {"name": "Three renamed"})
    step("DELETE", f"/stages/{stage3}", "stage deleted")
    step("POST", f"/{sid}/activate", "activated")
    _, advanced = step("POST", f"/stages/{first['id']}/advance", "stage advanced")
    assert _values(advanced) == ({"rollout_percentage": 0}, {"rollout_percentage": 25})
    step("POST", f"/{sid}/pause", "paused")
    step("POST", f"/{sid}/cancel", "cancelled")
    step("DELETE", f"/{sid}", "deleted")


# --- G3: experiments ----------------------------------------------------------


def test_experiment_create_update_delete(client, fresh, developer):
    w = Written(fresh)
    exp = _create_experiment(client, developer)
    row = _one(w, "experiment_create", "experiment", exp["id"], developer, v2_delta=1)
    created = _values(row)[1]
    assert created["status"] == "draft"
    assert {"correction_method", "confidence_level"} <= set(created)
    # #848: whether sequential and Bayesian analysis are on, as values.
    assert (created["sequential_testing_enabled"], created["bayesian_enabled"]) == (
        False,
        False,
    )

    w = Written(fresh)
    response = client.put(
        f"{V1}/experiments/{exp['id']}",
        json={"name": f"{P} exp renamed", "hypothesis": "ae221 new hypothesis"},
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_update", "experiment", exp["id"], developer, v2_delta=1)
    assert _values(row) == (
        {"name": exp["name"]},
        {"name": f"{P} exp renamed", "changed_fields": ["hypothesis"]},
    )

    w = Written(fresh)
    response = client.delete(
        f"{V1}/experiments/{exp['id']}",
        params={"experiment_key": exp["id"]},
        headers=_auth(developer),
    )
    assert response.status_code == 204, response.text
    row = _one(w, "experiment_delete", "experiment", exp["id"], developer, v2_delta=1)
    deleted, after = _values(row)
    assert after is None
    assert (deleted["sequential_testing_enabled"], deleted["bayesian_enabled"]) == (
        False,
        False,
    )


def _design():
    """The dashboard's design save: every variant and every metric, re-sent."""
    payload = _experiment_payload()
    return {"variants": payload["variants"], "metrics": payload["metrics"]}


def _save_design(client, user, exp, design):
    response = client.put(
        f"{V1}/experiments/{exp['id']}", json=design, headers=_auth(user)
    )
    assert response.status_code == 200, response.text


@pytest.mark.regression
def test_a_design_save_names_the_variants_and_metrics_it_changed(
    client, fresh, developer
):
    """A design save names the variants and the metrics it changed (#1782).

    A PUT of ``{variants, metrics}`` on a draft writes one ``experiment_update``
    entry whose ``new_value.changed_fields`` names both parts, sorted, and
    holds nothing else: no variant or metric name or content is stored.
    Before #1782 both values were null.
    """
    exp = _create_experiment(client, developer)
    design = _design()
    design["variants"][0]["name"] = "Control renamed"
    design["metrics"][0]["name"] = "Conversion Rate renamed"

    w = Written(fresh)
    _save_design(client, developer, exp, design)
    row = _one(w, "experiment_update", "experiment", exp["id"], developer, v2_delta=1)
    assert row.timestamp is not None
    assert (_values(row), row.reason) == (
        (None, {"changed_fields": ["metrics", "variants"]}),
        None,
    )


# Each case changes a design save and returns the (old_value, new_value) its
# entry must hold.


def _split_only(exp, design):
    design["variants"][0]["traffic_allocation"] = 10
    design["variants"][1]["traffic_allocation"] = 90
    return None, {"changed_fields": ["variants"]}


def _configuration_only(exp, design):
    design["variants"][1]["configuration"] = {"button_color": "green"}
    return None, {"changed_fields": ["variants"]}


def _metrics_only(exp, design):
    design["metrics"][0]["event_name"] = "checkout"
    return None, {"changed_fields": ["metrics"]}


def _unchanged(exp, design):
    return None, None


def _experiment_renamed(exp, design):
    design["name"] = f"{P} exp renamed"
    design["variants"][1]["name"] = "Treatment renamed"
    design["metrics"][0]["name"] = "Conversion Rate renamed"
    return (
        {"name": exp["name"]},
        {"name": f"{P} exp renamed", "changed_fields": ["metrics", "variants"]},
    )


@pytest.mark.parametrize(
    "change",
    [_split_only, _configuration_only, _metrics_only, _unchanged, _experiment_renamed],
    ids=lambda change: change.__name__.lstrip("_"),
)
def test_a_design_save_names_exactly_the_parts_it_changed(
    client, fresh, developer, change
):
    """One entry per save, in D8's one format: only what changed is named.

    Every save re-sends both lists, so every save re-creates the rows; a part
    whose rows hold the same values is not named.
    """
    exp = _create_experiment(client, developer)
    design = _design()
    expected = change(exp, design)

    w = Written(fresh)
    _save_design(client, developer, exp, design)
    row = _one(w, "experiment_update", "experiment", exp["id"], developer, v2_delta=1)
    assert (_values(row), row.reason) == (expected, None)


def test_an_entry_reads_the_rows_a_save_wrote_not_the_rows_the_session_held(
    client, fresh, developer
):
    """``record_experiment_change`` reloads the variants and metrics.

    A session that does not expire on commit keeps the rows it loaded for the
    ``before`` snapshot in the experiment's collections after a save has
    replaced them; the entry must compare the saved rows.
    """
    exp = _create_experiment(client, developer)
    session = fresh()
    try:
        row = session.get(Experiment, uuid.UUID(exp["id"]))
        before = audit_snapshot(EntityType.EXPERIMENT, row)
        for variant in list(row.variants):
            session.delete(variant)
        session.flush()
        for name, control, share in (("Control", True, 10), ("Treatment", False, 90)):
            session.add(
                Variant(
                    experiment_id=row.id,
                    name=name,
                    is_control=control,
                    traffic_allocation=share,
                )
            )
        session.commit()

        w = Written(fresh)
        record_experiment_change(
            session, developer, ActionType.EXPERIMENT_UPDATE, row.id, before
        )
    finally:
        session.close()
    entry = _one(w, "experiment_update", "experiment", exp["id"], developer)
    assert _values(entry) == (None, {"changed_fields": ["variants"]})


def test_a_pause_writes_the_entry_it_wrote_before_variants_were_named(
    client, fresh, developer
):
    """The writers that pass ``before`` but change no variant or metric row
    write the entries they wrote before #1782; here a route, and below a
    differently shaped writer (the bandit weights override)."""
    exp = _create_experiment(client, developer)
    h = _auth(developer)
    response = client.post(f"{V1}/experiments/{exp['id']}/start", headers=h)
    assert response.status_code == 200, response.text

    w = Written(fresh)
    response = client.post(f"{V1}/experiments/{exp['id']}/pause", headers=h)
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_pause", "experiment", exp["id"], developer)
    assert (_values(row), row.reason) == (
        ({"status": "active"}, {"status": "paused"}),
        None,
    )


def test_bandit_weights_on_an_experiment_with_a_design_name_nothing(
    client, fresh, db_session, admin
):
    exp = _create_experiment(client, admin)
    stored = db_session.get(Experiment, uuid.UUID(exp["id"]))
    stored.status = ExperimentStatus.ACTIVE
    stored.optimization_type = "thompson_sampling"
    db_session.commit()

    w = Written(fresh)
    response = client.put(
        f"{V1}/bandit/{exp['id']}/weights",
        json={"weights": {"Control": 0.5, "Treatment": 0.5}},
        headers=_auth(admin),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_update", "experiment", exp["id"], admin)
    assert (_values(row), row.reason) == ((None, None), "bandit weights")


def test_experiment_lifecycle(client, fresh, developer):
    exp = _create_experiment(client, developer)
    h = _auth(developer)
    for verb, action, old, new in [
        ("start", "experiment_start", "draft", "active"),
        ("pause", "experiment_pause", "active", "paused"),
        ("start", "experiment_start", "paused", "active"),
        ("complete", "experiment_complete", "active", "completed"),
    ]:
        w = Written(fresh)
        response = client.post(f"{V1}/experiments/{exp['id']}/{verb}", headers=h)
        assert response.status_code == 200, (verb, response.text)
        row = _one(w, action, "experiment", exp["id"], developer)
        old_v, new_v = _values(row)
        assert old_v["status"] == old and new_v["status"] == new

    w = Written(fresh)
    response = client.post(f"{V1}/experiments/{exp['id']}/archive", headers=h)
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_update", "experiment", exp["id"], developer)
    assert row.reason == "archive"

    w = Written(fresh)
    response = client.post(f"{V1}/experiments/{exp['id']}/unarchive", headers=h)
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_update", "experiment", exp["id"], developer)
    assert row.reason == "unarchive"
    assert _values(row) == ({"status": "archived"}, {"status": "completed"})


def test_experiment_schedule_metadata_and_clone(client, fresh, developer):
    exp = _create_experiment(client, developer)
    h = _auth(developer)
    start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    end = (datetime.now(timezone.utc) + timedelta(days=8)).isoformat()

    w = Written(fresh)
    response = client.put(
        f"{V1}/experiments/{exp['id']}/schedule",
        json={"start_date": start, "end_date": end},
        headers=h,
    )
    assert response.status_code == 200, response.text
    row = _one(w, "experiment_update", "experiment", exp["id"], developer)
    assert row.reason == "schedule"
    assert set(_values(row)[1]) == {"start_date", "end_date"}

    w = Written(fresh)
    response = client.post(
        f"{V1}/experiments/{exp['id']}/metadata", json={"note": "ae221"}, headers=h
    )
    assert response.status_code == 200, response.text
    assert (
        _one(w, "experiment_update", "experiment", exp["id"], developer).reason
        == "metadata"
    )

    w = Written(fresh)
    response = client.post(f"{V1}/experiments/{exp['id']}/clone", headers=h)
    assert response.status_code == 201, response.text
    row = _one(w, "experiment_create", "experiment", response.json()["id"], developer)
    assert row.reason == f"clone of {exp['id']}"


def test_bandit_weights_override(client, fresh, db_session, admin):
    exp = Experiment(
        name=f"{P} bandit",
        owner_id=admin.id,
        status=ExperimentStatus.ACTIVE,
        optimization_type="thompson_sampling",
    )
    db_session.add(exp)
    db_session.commit()
    w = Written(fresh)
    response = client.put(
        f"{V1}/bandit/{exp.id}/weights",
        json={"weights": {"a": 0.5, "b": 0.5}},
        headers=_auth(admin),
    )
    assert response.status_code == 200, response.text
    assert (
        _one(w, "experiment_update", "experiment", exp.id, admin).reason
        == "bandit weights"
    )


# --- G3: API keys -------------------------------------------------------------


def test_api_key_create_and_revoke_hold_no_part_of_the_key(client, fresh, developer):
    w = Written(fresh)
    response = client.post(
        f"{V1}/api-keys", json={"name": f"{P} key"}, headers=_auth(developer)
    )
    assert response.status_code == 201, response.text
    created = response.json()
    row = _one(w, "api_key_create", "api_key", created["id"], developer)
    session = fresh()
    try:
        stored_hash = (
            session.query(APIKey.key).filter(APIKey.id == created["id"]).scalar()
        )
    finally:
        session.close()

    w2 = Written(fresh)
    response = client.delete(f"{V1}/api-keys/{created['id']}", headers=_auth(developer))
    assert response.status_code == 204, response.text
    revoked = _one(w2, "api_key_revoke", "api_key", created["id"], developer)

    for entry in (row, revoked):
        for column in (
            entry.entity_name,
            entry.old_value,
            entry.new_value,
            entry.reason,
        ):
            for secret in (created["key"], created["prefix"], stored_hash):
                assert secret not in (column or "")


# --- G3: holdouts -------------------------------------------------------------


def test_holdout_create_update_and_activation(client, fresh, admin):
    h = _auth(admin)

    def create(name):
        w = Written(fresh)
        response = client.post(
            f"{V1}/holdout",
            json={"name": name, "holdout_percentage": 5, "is_active": False},
            headers=h,
        )
        assert response.status_code == 201, response.text
        _one(w, "holdout_create", "holdout", response.json()["id"], admin)
        return response.json()["id"]

    a = create(f"{P} holdout A")
    b = create(f"{P} holdout B")

    w = Written(fresh)
    response = client.put(
        f"{V1}/holdout/{a}", json={"holdout_percentage": 7}, headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(w, "holdout_update", "holdout", a, admin)
    assert _values(row) == ({"holdout_percentage": 5}, {"holdout_percentage": 7})

    w = Written(fresh)
    response = client.put(f"{V1}/holdout/{a}", json={"is_active": True}, headers=h)
    assert response.status_code == 200, response.text
    # The activation timestamp belongs to the activate entry, not a second one.
    old, new = _values(_one(w, "holdout_activate", "holdout", a, admin))
    assert old == {"is_active": False, "activated_at": None}
    assert set(new) == {"is_active", "activated_at"}
    assert new["is_active"] is True and new["activated_at"]

    # Activating B turns A off: B's entry and one for A.
    w = Written(fresh)
    response = client.put(f"{V1}/holdout/{b}", json={"is_active": True}, headers=h)
    assert response.status_code == 200, response.text
    rows = {(r.action_type, str(r.entity_id)) for r in w.rows()}
    assert rows == {("holdout_activate", b), ("holdout_deactivate", a)}
    assert w.v2_delta() == 0

    w = Written(fresh)
    response = client.put(f"{V1}/holdout/{b}", json={"is_active": False}, headers=h)
    assert response.status_code == 200, response.text
    old, new = _values(_one(w, "holdout_deactivate", "holdout", b, admin))
    assert old == {"is_active": True, "deactivated_at": None}
    assert set(new) == {"is_active", "deactivated_at"}
    assert new["is_active"] is False and new["deactivated_at"]


def test_holdout_post_activation_records_the_one_it_ends(client, fresh, admin):
    """POST with is_active true ends the active holdout: one deactivate for it."""
    h = _auth(admin)

    def create_active(name):
        response = client.post(
            f"{V1}/holdout",
            json={"name": name, "holdout_percentage": 5, "is_active": True},
            headers=h,
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    a = create_active(f"{P} holdout post A")

    w = Written(fresh)
    b = create_active(f"{P} holdout post B")
    rows = {(r.action_type, str(r.entity_id)): r for r in w.rows()}
    assert set(rows) == {("holdout_create", b), ("holdout_deactivate", a)}
    assert w.v2_delta() == 0

    ended = rows[("holdout_deactivate", a)]
    assert ended.user_id == admin.id
    assert _values(ended) == ({"is_active": True}, {"is_active": False})
    _, created = _values(rows[("holdout_create", b)])
    assert created["is_active"] is True and created["activated_at"]
    assert created["deactivated_at"] is None

    session = fresh()
    try:
        stored = session.get(GlobalHoldout, uuid.UUID(a))
        assert stored.is_active is False and stored.deactivated_at is not None
    finally:
        session.close()


# --- G3: mutual exclusion groups ----------------------------------------------


def test_exclusion_group_routes(client, fresh, developer, admin):
    h = _auth(developer)
    w = Written(fresh)
    response = client.post(
        f"{V1}/mutual-exclusion-groups",
        json={"name": f"{P} group", "description": "ae221 group text"},
        headers=h,
    )
    assert response.status_code == 201, response.text
    gid = response.json()["id"]
    _one(w, "mutual_exclusion_group_create", "mutual_exclusion_group", gid, developer)

    w = Written(fresh)
    response = client.put(
        f"{V1}/mutual-exclusion-groups/{gid}", json={"name": f"{P} group 2"}, headers=h
    )
    assert response.status_code == 200, response.text
    _one(w, "mutual_exclusion_group_update", "mutual_exclusion_group", gid, developer)

    exp = _create_experiment(client, developer)
    w = Written(fresh)
    response = client.post(
        f"{V1}/mutual-exclusion-groups/{gid}/experiments",
        json={"experiment_id": exp["id"]},
        headers=h,
    )
    assert response.status_code == 200, response.text
    row = _one(
        w, "mutual_exclusion_group_update", "mutual_exclusion_group", gid, developer
    )
    assert _values(row) == (None, {"experiment_id": exp["id"]})
    assert row.reason == "experiment added"

    w = Written(fresh)
    response = client.delete(
        f"{V1}/mutual-exclusion-groups/{gid}/experiments/{exp['id']}", headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(
        w, "mutual_exclusion_group_update", "mutual_exclusion_group", gid, developer
    )
    assert _values(row) == ({"experiment_id": exp["id"]}, None)

    w = Written(fresh)
    response = client.delete(
        f"{V1}/mutual-exclusion-groups/{gid}", headers=_auth(admin)
    )
    assert response.status_code == 200, response.text
    row = _one(
        w, "mutual_exclusion_group_archive", "mutual_exclusion_group", gid, admin
    )
    assert _values(row)[1] == {"status": "archived"}


# --- G3: segments -------------------------------------------------------------


def test_segment_create_update_archive(client, fresh, developer):
    h = _auth(developer)
    w = Written(fresh)
    response = client.post(
        f"{V1}/segments",
        json={"name": f"{P} segment", "description": "ae221 seg", "rules": _rules()},
        headers=h,
    )
    assert response.status_code in (200, 201), response.text
    sid = response.json()["id"]
    _one(w, "segment_create", "segment", sid, developer)

    w = Written(fresh)
    response = client.put(
        f"{V1}/segments/{sid}", json={"rules": _rules("ae221-CA")}, headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(w, "segment_update", "segment", sid, developer)
    assert _values(row) == (None, {"changed_fields": ["rules"]})

    w = Written(fresh)
    response = client.delete(f"{V1}/segments/{sid}", headers=h)
    assert response.status_code == 204, response.text
    row = _one(w, "segment_archive", "segment", sid, developer)
    assert _values(row)[1] == {"status": "archived"}


# --- G3: the metric library (#2213) ---------------------------------------------


def _library_metric(client, user, **fields):
    response = client.post(
        f"{V1}/metric-library",
        json={
            "name": f"{P} library {uuid.uuid4().hex[:8]}",
            "description": "ae221 library description",
            "event_name": "purchase",
            "metric_type": "revenue",
            **fields,
        },
        headers=_auth(user),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_library_metric_create_update_archive_restore(client, fresh, developer):
    """One entry per change: create, update with the event and the type before
    and after and the description by name, archive, restore; a change that
    changes nothing writes none."""
    h = _auth(developer)
    w = Written(fresh)
    made = _library_metric(client, developer)
    lid = made["id"]
    row = _one(w, "library_metric_create", "library_metric", lid, developer)
    assert row.entity_name == made["name"]
    assert _values(row) == (
        None,
        {
            "name": made["name"],
            "event_name": "purchase",
            "metric_type": "revenue",
            "lower_is_better": False,
            "conversion_window_hours": None,
            "archived_at": None,
            # #2599: the windows are values too, null for a metric without,
            # and so is a ratio's definition, null for every other type.
            "delay_hours": None,
            "lookback_hours": None,
            "definition": None,
        },
    )

    w = Written(fresh)
    response = client.patch(
        f"{V1}/metric-library/{lid}",
        json={
            "event_name": "order_completed",
            "metric_type": "count",
            "description": "ae221 changed",
        },
        headers=h,
    )
    assert response.status_code == 200, response.text
    row = _one(w, "library_metric_update", "library_metric", lid, developer)
    assert _values(row) == (
        {"event_name": "purchase", "metric_type": "revenue"},
        {
            "event_name": "order_completed",
            "metric_type": "count",
            "changed_fields": ["description"],
        },
    )
    assert "ae221 changed" not in (row.new_value or "")

    for body in ({}, {"event_name": "order_completed"}):
        w = Written(fresh)
        response = client.patch(f"{V1}/metric-library/{lid}", json=body, headers=h)
        assert response.status_code == 200, response.text
        assert w.rows() == [], body

    w = Written(fresh)
    response = client.patch(
        f"{V1}/metric-library/{lid}", json={"archived": True}, headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(w, "library_metric_archive", "library_metric", lid, developer)
    old, new = _values(row)
    assert old == {"archived_at": None}
    assert set(new) == {"archived_at"} and new["archived_at"]

    w = Written(fresh)
    response = client.patch(
        f"{V1}/metric-library/{lid}", json={"archived": False}, headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(w, "library_metric_restore", "library_metric", lid, developer)
    assert _values(row)[1] == {"archived_at": None}


@pytest.mark.regression
def test_a_library_change_that_archives_too_writes_one_entry_with_every_field(
    client, fresh, developer
):
    """Archiving and changing in one request: one ``library_metric_archive``
    entry, carrying every changed field before and after."""
    made = _library_metric(client, developer, conversion_window_hours=24)
    w = Written(fresh)
    response = client.patch(
        f"{V1}/metric-library/{made['id']}",
        json={
            "archived": True,
            "event_name": "refund",
            "metric_type": "conversion",
            "lower_is_better": True,
            "conversion_window_hours": None,
        },
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "library_metric_archive", "library_metric", made["id"], developer)
    old, new = _values(row)
    assert old == {
        "archived_at": None,
        "event_name": "purchase",
        "metric_type": "revenue",
        "lower_is_better": False,
        "conversion_window_hours": 24,
    }
    assert {k: v for k, v in new.items() if k != "archived_at"} == {
        "event_name": "refund",
        "metric_type": "conversion",
        "lower_is_better": True,
        "conversion_window_hours": None,
    }
    assert new["archived_at"]


def test_a_refused_library_change_writes_nothing(client, fresh, developer):
    """A taken name (409) and a body the route refuses (422) write no entry."""
    first = _library_metric(client, developer)
    second = _library_metric(client, developer)
    h = _auth(developer)
    w = Written(fresh)
    for body, status in (
        ({"name": first["name"]}, 409),
        ({"name": "a < b"}, 422),
        ({"is_primary": True}, 422),
    ):
        response = client.patch(
            f"{V1}/metric-library/{second['id']}", json=body, headers=h
        )
        assert response.status_code == status, response.text
    assert w.rows() == []


#: A user id that must never appear in an audit entry (#440, #221 EM C8).
MEMBER_MARKER = "ae221-member-marker-7f3c"


@pytest.mark.regression
def test_segment_members_add_and_remove_record_counts_only(client, fresh, developer):
    h = _auth(developer)
    response = client.post(
        f"{V1}/segments",
        json={"name": f"{P} id list", "kind": "id_list"},
        headers=h,
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    ids = [MEMBER_MARKER, f"{MEMBER_MARKER}-2", MEMBER_MARKER]

    w = Written(fresh)
    response = client.post(f"{V1}/segments/{sid}/members", json={"add": ids}, headers=h)
    assert response.status_code == 200, response.text
    row = _one(w, "segment_update", "segment", sid, developer)
    assert _values(row) == (
        None,
        {"added": 2, "already_members": 0, "member_count": 2},
    )
    assert row.reason == "members added"
    assert MEMBER_MARKER not in json.dumps(
        [row.old_value, row.new_value, row.reason, row.entity_name]
    )

    w = Written(fresh)
    response = client.post(
        f"{V1}/segments/{sid}/members/remove",
        json={"remove": [MEMBER_MARKER, "ae221-never-added"]},
        headers=h,
    )
    assert response.status_code == 200, response.text
    row = _one(w, "segment_update", "segment", sid, developer)
    assert _values(row) == (None, {"removed": 1, "not_members": 1, "member_count": 1})
    assert row.reason == "members removed"
    assert MEMBER_MARKER not in json.dumps(
        [row.old_value, row.new_value, row.reason, row.entity_name]
    )


# --- G3: users and sign-in ----------------------------------------------------


def test_user_create(client, fresh, superuser):
    w = Written(fresh)
    response = client.post(
        f"{V1}/users/",
        json={
            "username": f"{P}_made_{uuid.uuid4().hex[:6]}",
            "email": f"{P}_made_{uuid.uuid4().hex[:6]}@example.com",
            "password": PASSWORD,
            "role": "ANALYST",
        },
        headers=_auth(superuser),
    )
    assert response.status_code == 201, response.text
    row = _one(w, "user_create", "user", response.json()["id"], superuser)
    new = _values(row)[1]
    assert new["role"] == "ANALYST" and new["is_superuser"] is False
    assert PASSWORD not in (row.new_value or "")


@pytest.mark.regression
@pytest.mark.parametrize("route", ["/admin/users/{id}", "/users/{id}"])
def test_superuser_flag_through_put_is_recorded(
    client, fresh, superuser, target, route
):
    """User changes record the superuser flag."""
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, is_superuser=True),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "role_assign", "user", target.id, superuser)
    assert _values(row) == (
        {"role": "VIEWER", "is_superuser": False},
        {"role": "VIEWER", "is_superuser": True},
    )


@pytest.mark.parametrize("route", ["/admin/users/{id}", "/users/{id}"])
def test_active_status_through_put_is_recorded(client, fresh, superuser, target, route):
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, is_active=False),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_deactivate", "user", target.id, superuser)
    assert _values(row) == ({"is_active": True}, {"is_active": False})


@pytest.mark.parametrize("route", ["/admin/users/{id}", "/users/{id}"])
def test_put_that_changes_neither_writes_nothing(
    client, fresh, superuser, target, route
):
    """Resending the stored values writes no entry: the username, the email
    address (its domain in another case), the name, the superuser flag and
    the active status as stored, and no password."""
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(
            target,
            email=target.email.replace("example.com", "EXAMPLE.COM"),
            full_name=target.full_name,
            is_superuser=False,
            is_active=True,
            password=None,
        ),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert w.rows() == []


# --- #2427: a change to a user's name, email address, username or password ----

USER_PUTS = ["/admin/users/{id}", "/users/{id}"]
NEW_PASSWORD = "Ae221-Reset-Passw0rd"


def _new_username():
    return f"{P}_renamed_{uuid.uuid4().hex[:8]}"


def _new_email():
    return f"{P}_moved_{uuid.uuid4().hex[:8]}@example.com"


def _stored(fresh, user_id):
    """The user's name columns and password hash, read from the database."""
    session = fresh()
    try:
        return (
            session.query(User.first_name, User.last_name, User.hashed_password)
            .filter(User.id == user_id)
            .one()
        )
    finally:
        session.close()


@pytest.mark.regression
@pytest.mark.parametrize("route", USER_PUTS)
@pytest.mark.parametrize("field", ["username", "email", "full_name", "password"])
def test_a_changed_name_email_username_or_password_writes_one_user_update(
    client, fresh, superuser, target, route, field
):
    """#2427: a change to any of the four through either PUT wrote no entry.
    The username is recorded before and after; the others by name only."""
    old_username = target.username
    change = {
        "username": {"username": _new_username()},
        "email": {"email": _new_email()},
        "full_name": {"full_name": "Another Name"},
        "password": {"password": NEW_PASSWORD},
    }[field]
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, **change),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_update", "user", target.id, superuser)
    if field == "username":
        expected = ({"username": old_username}, {"username": change["username"]})
    else:
        expected = (None, {"changed_fields": [field]})
    assert _values(row) == expected
    assert row.reason == (
        "password reset" if field == "password" else "profile changed"
    )
    assert row.entity_name == change.get("username", old_username)


@pytest.mark.parametrize("route", USER_PUTS)
def test_an_email_with_its_local_part_in_another_case_writes_one_user_update(
    client, fresh, superuser, target, route
):
    """The local part's case is kept, so it is a change of address: compared
    as stored, never lower-cased."""
    local, domain = target.email.split("@")
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, email=f"{local.upper()}@{domain}"),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == f"{local.upper()}@{domain}"
    row = _one(w, "user_update", "user", target.id, superuser)
    assert _values(row) == (None, {"changed_fields": ["email"]})
    assert row.reason == "profile changed"


@pytest.mark.parametrize("route", USER_PUTS)
def test_a_put_changing_all_four_writes_one_entry_naming_them(
    client, fresh, superuser, target, route
):
    old_username, new_username = target.username, _new_username()
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json={
            "username": new_username,
            "email": _new_email(),
            "full_name": "Another Name",
            "password": NEW_PASSWORD,
        },
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_update", "user", target.id, superuser)
    assert _values(row) == (
        {"username": old_username},
        {
            "username": new_username,
            "changed_fields": ["email", "full_name", "password"],
        },
    )
    assert row.reason == "password reset"
    assert row.entity_name == new_username


@pytest.mark.parametrize("route", USER_PUTS)
def test_a_user_update_entry_holds_no_password_hash_email_or_name(
    client, fresh, superuser, target, route
):
    """Searched for the values themselves, read from the database, not for
    the word "password", which ``changed_fields`` holds."""
    hash_before = _stored(fresh, target.id).hashed_password
    old_email, old_name = target.email, target.full_name
    new_email, new_name = _new_email(), "Ae221 Unrecorded Name"
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(
            target, email=new_email, full_name=new_name, password=NEW_PASSWORD
        ),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    hash_after = _stored(fresh, target.id).hashed_password
    assert hash_after != hash_before
    row = _one(w, "user_update", "user", target.id, superuser)
    values = (
        NEW_PASSWORD,
        PASSWORD,
        hash_before,
        hash_after,
        old_email,
        new_email,
        old_name,
        new_name,
    )
    for column in (row.old_value, row.new_value, row.reason, row.entity_name):
        for value in values:
            assert value not in (column or ""), column
    assert _values(row) == (
        None,
        {"changed_fields": ["email", "full_name", "password"]},
    )


@pytest.mark.parametrize("route", USER_PUTS)
def test_resending_a_displayed_name_that_splits_differently_writes_nothing(
    client, fresh, db_session, superuser, target, route
):
    """A first name "Mary Ann" and last name "Smith" are shown as
    "Mary Ann Smith". Sending that back stores "Mary" and "Ann Smith": the
    same name, so no entry."""
    target.first_name, target.last_name = "Mary Ann", "Smith"
    db_session.commit()
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, full_name="Mary Ann Smith"),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert response.json()["full_name"] == "Mary Ann Smith"
    assert w.rows() == []


@pytest.mark.parametrize("route", USER_PUTS)
@pytest.mark.parametrize(
    "stored, sent, entries",
    [
        ("Audit Events User", None, 1),
        (None, "", 0),
        ("Back Again", "Back Again ", 1),
    ],
    ids=["null-clears-a-name", "empty-on-no-name", "trailing-space"],
)
def test_a_name_change_is_compared_as_the_api_shows_the_name(
    client, fresh, db_session, superuser, target, route, stored, sent, entries
):
    """``null`` clears a name: an entry. ``""`` on an account with no name
    changes nothing: none. A trailing space is kept: an entry."""
    target.full_name = stored
    db_session.commit()
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, full_name=sent),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    found = [(r.action_type, _values(r)) for r in w.rows()]
    assert (
        found == [("user_update", (None, {"changed_fields": ["full_name"]}))] * entries
    )


@pytest.mark.parametrize("route", USER_PUTS)
def test_a_superuser_flag_and_name_change_writes_both_entries(
    client, fresh, superuser, target, route
):
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, is_superuser=True, full_name="Another Name"),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert sorted(r.action_type for r in w.rows()) == ["role_assign", "user_update"]


@pytest.mark.parametrize("route", USER_PUTS)
def test_a_refused_put_writes_no_user_update(
    client, fresh, superuser, target, developer, route
):
    """Another account's username: 409, and the name sent with it is not
    saved or recorded."""
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=target.id)}",
        json=_put_body(target, username=developer.username, full_name="Another Name"),
        headers=_auth(superuser),
    )
    assert response.status_code == 409, response.text
    assert w.rows() == []


@pytest.mark.parametrize("route", USER_PUTS)
def test_a_change_to_your_own_name_is_recorded(client, fresh, superuser, route):
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=superuser.id)}",
        json=_put_body(superuser, full_name="Another Name"),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_update", "user", superuser.id, superuser)
    assert _values(row) == (None, {"changed_fields": ["full_name"]})


def test_a_non_superusers_change_to_their_own_name_is_recorded(
    client, fresh, developer
):
    w = Written(fresh)
    response = client.put(
        f"{V1}/users/{developer.id}",
        json=_put_body(developer, full_name="Another Name"),
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_update", "user", developer.id, developer)
    assert _values(row) == (None, {"changed_fields": ["full_name"]})
    assert row.reason == "profile changed"


@pytest.mark.parametrize(
    "who, route", [("superuser", r) for r in USER_PUTS] + [("developer", USER_PUTS[1])]
)
def test_your_own_password_here_is_refused_and_writes_nothing(
    client, fresh, request, who, route
):
    user = request.getfixturevalue(who)
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=user.id)}",
        json=_put_body(user, full_name="Another Name", password=NEW_PASSWORD),
        headers=_auth(user),
    )
    assert response.status_code == 403, response.text
    assert w.rows() == []


@pytest.mark.regression
@pytest.mark.parametrize("route", USER_PUTS)
def test_your_own_email_change_is_recorded_under_your_old_address(
    client, fresh, superuser, route
):
    """The entry's ``user_email`` is the caller's address when the request
    arrived, so a search by that address finds it."""
    old_email, new_email = superuser.email, _new_email()
    w = Written(fresh)
    response = client.put(
        f"{V1}{route.format(id=superuser.id)}",
        json=_put_body(superuser, email=new_email),
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == new_email
    rows = w.rows()
    assert [(r.action_type, r.user_id, r.user_email) for r in rows] == [
        ("user_update", superuser.id, old_email)
    ]
    assert _values(rows[0]) == (None, {"changed_fields": ["email"]})


def test_both_puts_and_not_the_patch_are_inventoried_as_writing_user_update():
    """The smoke inventory checks only the union of the actions, so this is
    where each route's own set is pinned."""
    for path in (f"{V1}/admin/users/{{user_id}}", f"{V1}/users/{{user_id}}"):
        entry = AUDIT_INVENTORY[("PUT", path)]
        assert isinstance(entry, Audited), entry
        assert ActionType.USER_UPDATE in entry.actions, (path, entry)
    patch = AUDIT_INVENTORY[("PATCH", f"{V1}/admin/users/{{user_id}}")]
    assert isinstance(patch, Audited), patch
    assert ActionType.USER_UPDATE not in patch.actions, patch


def test_patch_role_and_active(client, fresh, superuser, target):
    h = _auth(superuser)
    w = Written(fresh)
    response = client.patch(
        f"{V1}/admin/users/{target.id}", json={"role": "ANALYST"}, headers=h
    )
    assert response.status_code == 200, response.text
    row = _one(w, "role_assign", "user", target.id, superuser)
    assert _values(row) == (
        {"role": "VIEWER", "is_superuser": False},
        {"role": "ANALYST", "is_superuser": False},
    )

    w = Written(fresh)
    response = client.patch(
        f"{V1}/admin/users/{target.id}",
        json={"role": "DEVELOPER", "is_active": False},
        headers=h,
    )
    assert response.status_code == 200, response.text
    assert sorted(r.action_type for r in w.rows()) == ["role_assign", "user_deactivate"]
    assert w.v2_delta() == 0

    w = Written(fresh)
    response = client.patch(
        f"{V1}/admin/users/{target.id}", json={"is_active": True}, headers=h
    )
    assert response.status_code == 200, response.text
    _one(w, "user_activate", "user", target.id, superuser)


@pytest.mark.parametrize("route", ["/admin/users/{id}", "/users/{id}"])
def test_user_delete(client, fresh, superuser, target, route):
    w = Written(fresh)
    target_id = target.id
    response = client.delete(
        f"{V1}{route.format(id=target_id)}", headers=_auth(superuser)
    )
    assert response.status_code == 204, response.text
    row = _one(w, "user_delete", "user", target_id, superuser)
    assert _values(row)[0]["username"] == target.username


def test_an_app_user_erase_writes_a_start_and_a_final_entry(client, fresh, superuser):
    """#2042: two entries under the receipt, counts only, no audit_events_v2."""
    needle = f"{P}-erase-{uuid.uuid4().hex}"
    w = Written(fresh)
    response = client.post(
        f"{V1}/admin/app-users/erase",
        json={"user_id": needle},
        headers=_auth(superuser),
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["receipt_id"]
    rows = w.rows()
    assert sorted(r.action_type for r in rows) == [
        "app_user_erase_started",
        "app_user_erased",
    ]
    for row in rows:
        assert row.entity_type == "app_user"
        assert str(row.entity_id) == receipt
        assert row.user_id == superuser.id
        assert needle not in json.dumps(
            [row.old_value, row.new_value, row.reason, row.entity_name]
        )
    assert w.v2_delta() == 0


def test_deleting_your_own_account_is_recorded_without_a_user_id(
    client, fresh, db_session
):
    user = _make_user(db_session, UserRole.VIEWER)
    w = Written(fresh)
    response = client.delete(f"{V1}/users/{user.id}", headers=_auth(user))
    assert response.status_code == 204, response.text
    rows = w.rows()
    assert len(rows) == 1
    assert rows[0].action_type == "user_delete"
    assert rows[0].user_id is None and rows[0].user_email == user.email


@pytest.mark.parametrize("route", ["login", "token"])
def test_local_sign_in(client, fresh, developer, route):
    w = Written(fresh)
    if route == "login":
        response = client.post(
            f"{V1}/auth/login", json={"email": developer.email, "password": PASSWORD}
        )
    else:
        response = client.post(
            f"{V1}/auth/token",
            data={"username": developer.email, "password": PASSWORD},
        )
    assert response.status_code == 200, response.text
    row = _one(w, "user_login", "user", developer.id, developer)
    assert _values(row) == (None, {"provider": "local"})
    for column in (row.old_value, row.new_value, row.reason, row.entity_name):
        assert PASSWORD not in (column or "")
        assert response.json()["access_token"] not in (column or "")


def test_failed_sign_in_writes_nothing(client, fresh, developer):
    w = Written(fresh)
    response = client.post(
        f"{V1}/auth/login", json={"email": developer.email, "password": "wrong-Pass1"}
    )
    assert response.status_code == 401
    assert w.rows() == []


def test_a_password_change_that_answers_a_token_is_recorded_as_a_sign_in(
    client, fresh, developer
):
    """``POST /users/me/password`` answers a new access token for an account
    that signs in with its password alone (#501): one ``user_login`` entry,
    with how the token was issued, and neither password nor the token."""
    new = "Ae221-Changed-Passw0rd"
    w = Written(fresh)
    response = client.post(
        f"{V1}/users/me/password",
        json={"current_password": PASSWORD, "new_password": new},
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    row = _one(w, "user_login", "user", developer.id, developer)
    assert _values(row) == (None, {"provider": "local", "via": "password_change"})
    for column in (row.old_value, row.new_value, row.reason, row.entity_name):
        assert PASSWORD not in (column or "")
        assert new not in (column or "")
        assert response.json()["access_token"] not in (column or "")
    # The inventory says so too: the smoke test classifies routes without
    # running them, so this is where its entry meets what the route writes.
    entry = AUDIT_INVENTORY[("POST", f"{V1}/users/me/password")]
    assert isinstance(entry, Audited) and ActionType.USER_LOGIN in entry.actions, entry


# --- G3 and G5: Cognito sign-in -------------------------------------------------


@pytest.fixture
def cognito_pool(monkeypatch):
    """``AUTH_PROVIDER=cognito`` against a moto user pool; no AWS call is made.

    Yields ``add_user(username, email)``, which creates a confirmed user in the
    pool with the password ``PASSWORD`` and returns its Cognito ``sub``.
    """
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "cognito")
    allow_all = {"return_value": (True, 999)}
    with (
        mock_aws(),
        patch.object(rate_limiter.RedisRateLimiter, "is_allowed", **allow_all),
        patch.object(rate_limiter.SlidingWindowRateLimiter, "is_allowed", **allow_all),
    ):
        idp = boto3.client("cognito-idp", region_name="us-east-1")
        pool_id = idp.create_user_pool(PoolName=f"{P}-pool")["UserPool"]["Id"]
        client_id = idp.create_user_pool_client(
            UserPoolId=pool_id,
            ClientName=f"{P}-client",
            ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
            GenerateSecret=False,
        )["UserPoolClient"]["ClientId"]
        monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)
        monkeypatch.setenv("COGNITO_CLIENT_ID", client_id)

        def add_user(username, email):
            idp.admin_create_user(
                UserPoolId=pool_id,
                Username=username,
                UserAttributes=[{"Name": "email", "Value": email}],
                MessageAction="SUPPRESS",
            )
            idp.admin_set_user_password(
                UserPoolId=pool_id, Username=username, Password=PASSWORD, Permanent=True
            )
            attributes = idp.admin_get_user(UserPoolId=pool_id, Username=username)[
                "UserAttributes"
            ]
            return next(a["Value"] for a in attributes if a["Name"] == "sub")

        yield add_user


def _cognito_account(db_session, add_user):
    """A user in the pool whose account is linked to it, as an administrator
    links one (``external_id = "cognito:<sub>"``, no local password)."""
    user = _make_user(db_session, UserRole.DEVELOPER)
    sub = add_user(user.username, user.email)
    user.external_id = cognito_external_id(sub)
    user.hashed_password = None
    db_session.commit()
    return user


def _cognito_sign_in(client, username, password=PASSWORD):
    return client.post(
        f"{V1}/auth/token", data={"username": username, "password": password}
    )


def test_cognito_sign_in_with_an_account_is_recorded(
    client, fresh, db_session, cognito_pool
):
    user = _cognito_account(db_session, cognito_pool)
    w = Written(fresh)
    response = _cognito_sign_in(client, user.username)
    assert response.status_code == 200, response.text
    row = _one(w, "user_login", "user", user.id, user)
    assert row.entity_name == user.username
    assert _values(row) == (None, {"provider": "cognito"})
    assert row.reason is None
    tokens = [response.json()[k] for k in ("access_token", "id_token", "refresh_token")]
    for column in (row.old_value, row.new_value, row.reason, row.entity_name):
        assert PASSWORD not in (column or "")
        for token in tokens:
            assert token not in (column or "")


def test_cognito_sign_in_without_an_account_writes_nothing(
    client, fresh, db_session, cognito_pool
):
    """No account is linked to the identity: no entry, and no account made."""
    username = f"{P}_unlinked_{uuid.uuid4().hex[:8]}"
    cognito_pool(username, f"{username}@example.com")
    w = Written(fresh)
    response = _cognito_sign_in(client, username)
    assert response.status_code == 200, response.text
    assert w.rows() == []
    session = fresh()
    try:
        assert session.query(User).filter(User.username == username).count() == 0
    finally:
        session.close()


def test_failed_cognito_sign_in_writes_nothing(client, fresh, db_session, cognito_pool):
    user = _cognito_account(db_session, cognito_pool)
    w = Written(fresh)
    response = _cognito_sign_in(client, user.username, password="Wrong-Passw0rd")
    assert response.status_code == 401
    assert w.rows() == []


def test_cognito_token_for_another_pool_writes_nothing(
    client, fresh, db_session, cognito_pool, monkeypatch
):
    """The token's issuer is not the configured pool: every request with it is
    refused, so the sign-in is not taken for the account's."""
    user = _cognito_account(db_session, cognito_pool)
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_AnotherPool")
    w = Written(fresh)
    response = _cognito_sign_in(client, user.username)
    assert response.status_code == 200, response.text
    assert w.rows() == []


@pytest.fixture
def hosted_ui_sign_in(cognito_pool, monkeypatch):
    """The Hosted UI's code exchange against the fake token endpoint (#708).

    Yields ``sign_in(username)``: the user signs in on the Hosted UI (here,
    moto's USER_PASSWORD_AUTH for the configured app client), and the
    dashboard sends the code Cognito gave it to ``POST /auth/cognito/exchange``.
    """
    from backend.app.services import cognito_hosted_ui
    from backend.tests.integration.cognito_hosted_ui_fake import (
        FakeIssuer,
        new_verifier,
    )

    redirect = "https://dashboard.example.com/auth/callback"
    monkeypatch.setattr(
        settings, "COGNITO_DOMAIN", "ae221.auth.us-east-1.amazoncognito.com"
    )
    with FakeIssuer() as issuer:
        monkeypatch.setattr(cognito_hosted_ui, "transport", issuer.transport())
        idp = boto3.client("cognito-idp", region_name="us-east-1")
        app_client = os.environ["COGNITO_CLIENT_ID"]

        def sign_in(client, username):
            tokens = idp.initiate_auth(
                ClientId=app_client,
                AuthFlow="USER_PASSWORD_AUTH",
                AuthParameters={"USERNAME": username, "PASSWORD": PASSWORD},
            )["AuthenticationResult"]
            verifier = new_verifier()
            code = issuer.issue_code(
                tokens, verifier=verifier, client_id=app_client, redirect_uri=redirect
            )
            response = client.post(
                f"{V1}/auth/cognito/exchange",
                json={
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect,
                },
            )
            return response, tokens

        yield sign_in


def test_hosted_ui_sign_in_with_an_account_is_recorded(
    client, fresh, db_session, cognito_pool, hosted_ui_sign_in
):
    user = _cognito_account(db_session, cognito_pool)
    w = Written(fresh)
    response, tokens = hosted_ui_sign_in(client, user.username)
    assert response.status_code == 200, response.text
    row = _one(w, "user_login", "user", user.id, user)
    assert row.entity_name == user.username
    assert _values(row) == (None, {"provider": "cognito"})
    assert row.reason is None
    for column in (row.old_value, row.new_value, row.reason, row.entity_name):
        for key in ("AccessToken", "IdToken", "RefreshToken"):
            assert tokens[key] not in (column or "")


def test_hosted_ui_sign_in_without_an_account_writes_nothing(
    client, fresh, db_session, cognito_pool, hosted_ui_sign_in
):
    """The first request made with the token creates the account (and writes
    ``user_create``); the exchange itself creates nothing and records none."""
    username = f"{P}_unlinked_{uuid.uuid4().hex[:8]}"
    cognito_pool(username, f"{username}@example.com")
    w = Written(fresh)
    response, _ = hosted_ui_sign_in(client, username)
    assert response.status_code == 200, response.text
    assert w.rows() == []
    session = fresh()
    try:
        assert session.query(User).filter(User.username == username).count() == 0
    finally:
        session.close()


def test_cognito_sign_in_succeeds_when_the_entry_cannot_be_written(
    client, fresh, db_session, cognito_pool, audit_insert_refused, caplog
):
    user = _cognito_account(db_session, cognito_pool)
    caplog.set_level(logging.INFO)
    failures = audit_write_failures_total._value.get()
    w = Written(fresh)
    response = _cognito_sign_in(client, user.username)
    assert response.status_code == 200, response.text
    assert response.json()["access_token"]
    assert w.rows() == []
    assert len(_audit_errors(caplog)) == 1
    assert audit_write_failures_total._value.get() == failures + 1
    _assert_no_values_logged(caplog, "ae221 refused", user.email, user.username)


def test_cognito_sign_in_succeeds_when_the_account_cannot_be_looked_up(
    client, fresh, db_session, cognito_pool, monkeypatch, caplog
):
    user = _cognito_account(db_session, cognito_pool)

    def broken(db, auth_service, access_token):
        raise RuntimeError("ae221 lookup refused")

    monkeypatch.setattr(auth_endpoints, "_cognito_account", broken)
    caplog.set_level(logging.INFO)
    w = Written(fresh)
    response = _cognito_sign_in(client, user.username)
    assert response.status_code == 200, response.text
    assert w.rows() == []
    assert len(_audit_errors(caplog)) == 1
    _assert_no_values_logged(caplog, "ae221 lookup refused", user.email, user.username)


# --- G4: no request text the allow-list does not name -------------------------


def test_free_text_never_reaches_an_entry(client, fresh, db_session, developer):
    canary = f"ae221canary{uuid.uuid4().hex}"
    h = _auth(developer)
    w = Written(fresh)
    flag = client.post(
        f"{V1}/feature-flags/",
        json={
            "key": f"{P}-{uuid.uuid4().hex[:8]}",
            "name": f"{P} canary flag",
            "description": canary,
            "targeting_rules": _rules(canary),
        },
        headers=h,
    )
    assert flag.status_code == 201, flag.text
    client.put(
        f"{V1}/feature-flags/{flag.json()['id']}",
        json={"description": canary + "2", "targeting_rules": _rules(canary + "2")},
        headers=h,
    )
    payload = _experiment_payload()
    payload.update(description=canary, hypothesis=canary)
    exp = client.post(f"{V1}/experiments/", json=payload, headers=h)
    assert exp.status_code == 201, exp.text
    # A design save with the canary in every free-text field of the variants
    # and the metric: its entry may name the two parts, never hold their text.
    design = _design()
    for i, variant in enumerate(design["variants"]):
        variant.update(
            name=f"{canary}v{i}",
            description=canary,
            configuration={canary: canary},
        )
    design["metrics"][0].update(
        name=canary,
        description=canary,
        event_name=canary,
        event_value_path=canary,
    )
    saved = client.put(f"{V1}/experiments/{exp.json()['id']}", json=design, headers=h)
    assert saved.status_code == 200, saved.text
    seg = client.post(
        f"{V1}/segments",
        json={
            "name": f"{P} canary seg",
            "description": canary,
            "rules": _rules(canary),
        },
        headers=h,
    )
    assert seg.status_code in (200, 201), seg.text
    rows = w.rows()
    assert len(rows) == 5
    for row in rows:
        for column in (
            row.entity_name,
            row.old_value,
            row.new_value,
            row.reason,
            row.user_email,
        ):
            assert canary not in (column or ""), (row.action_type, column)


# --- G5: route sites fail open ------------------------------------------------


def _audit_errors(caplog):
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and r.name == "backend.app.services.audit_service"
    ]


def _assert_no_values_logged(caplog, *values):
    """The audit writer's lines carry none of ``values`` and no traceback."""
    for record in caplog.records:
        if record.name != "backend.app.services.audit_service":
            continue
        message = record.getMessage()
        for value in values:
            assert value not in message, (record.name, message)
        if record.levelno >= logging.ERROR:
            assert record.exc_info is None, (record.name, message)


def test_route_site_keeps_the_change_when_the_audit_write_fails(
    client, fresh, developer, audit_insert_refused, caplog
):
    caplog.set_level(logging.INFO)
    exp = _create_experiment(client, developer)
    caplog.clear()
    failures = audit_write_failures_total._value.get()

    response = client.post(
        f"{V1}/experiments/{exp['id']}/start", headers=_auth(developer)
    )

    assert response.status_code == 200, response.text
    session = fresh()
    try:
        status = (
            session.query(Experiment.status).filter(Experiment.id == exp["id"]).scalar()
        )
        rows = session.query(AuditLog).filter(AuditLog.entity_id == exp["id"]).all()
    finally:
        session.close()
    assert status == ExperimentStatus.ACTIVE
    assert rows == []
    assert len(_audit_errors(caplog)) == 1
    assert audit_write_failures_total._value.get() == failures + 1
    _assert_no_values_logged(caplog, "ae221 refused", exp["name"], developer.email)


@pytest.mark.regression
def test_bulk_toggle_keeps_nothing_when_the_audit_write_fails(
    client, fresh, db_session, developer, audit_insert_refused, caplog
):
    """Bulk toggle writes its entries with its changes (#1042): with every
    audit insert refused it answers 500 and no flag changes. It used to keep
    the change and answer 200 with no entry."""
    caplog.set_level(logging.INFO)
    flag = _flag(db_session)
    failures = audit_write_failures_total._value.get()
    response = client.post(
        f"{V1}/feature-flags/bulk-toggle",
        json={"flag_ids": [str(flag.id)], "action": "enable"},
        headers=_auth(developer),
    )
    assert response.status_code == 500, response.text
    assert "audit_log_ids" not in response.json()
    session = fresh()
    try:
        stored = (
            session.query(FeatureFlag.status).filter(FeatureFlag.id == flag.id).scalar()
        )
    finally:
        session.close()
    assert FeatureFlagStatus(stored) == FeatureFlagStatus.INACTIVE
    # Nothing is missing, so nothing is counted as a lost entry.
    assert _audit_errors(caplog) == []
    assert audit_write_failures_total._value.get() == failures
    _assert_no_values_logged(caplog, "ae221 refused")


def test_bulk_toggle_stores_a_1000_character_reason(
    client, fresh, db_session, developer
):
    flag = _flag(db_session)
    reason = "r" * 1000
    w = Written(fresh)
    response = client.post(
        f"{V1}/feature-flags/bulk-toggle",
        json={"flag_ids": [str(flag.id)], "action": "enable", "reason": reason},
        headers=_auth(developer),
    )
    assert response.status_code == 200, response.text
    assert _one(w, "toggle_enable", "feature_flag", flag.id, developer).reason == reason


# --- G5: a superuser's change to a user is written with its entry or not at all


@pytest.mark.regression
def test_patch_under_a_failed_audit_write_keeps_neither(
    client, fresh, superuser, target, audit_insert_refused
):
    h = _auth(superuser)
    response = client.patch(
        f"{V1}/admin/users/{target.id}", json={"role": "ADMIN"}, headers=h
    )
    assert response.status_code == 500, response.text
    session = fresh()
    try:
        role = session.query(User.role).filter(User.id == target.id).scalar()
        rows = session.query(AuditLog).filter(AuditLog.entity_id == target.id).all()
    finally:
        session.close()
    assert role == UserRole.VIEWER
    assert rows == []

    # Once the failure clears, the identical request commits once.
    audit_insert_refused()
    w = Written(fresh)
    response = client.patch(
        f"{V1}/admin/users/{target.id}", json={"role": "ADMIN"}, headers=h
    )
    assert response.status_code == 200, response.text
    _one(w, "role_assign", "user", target.id, superuser)


@pytest.mark.regression
@pytest.mark.parametrize("route", ["/admin/users/{id}", "/users/{id}"])
def test_put_under_a_failed_audit_write_keeps_neither(
    client, fresh, superuser, target, route, audit_insert_refused
):
    h = _auth(superuser)
    path = f"{V1}{route.format(id=target.id)}"
    response = client.put(path, json=_put_body(target, is_superuser=True), headers=h)
    assert response.status_code == 500, response.text
    session = fresh()
    try:
        flag = session.query(User.is_superuser).filter(User.id == target.id).scalar()
        rows = session.query(AuditLog).filter(AuditLog.entity_id == target.id).all()
    finally:
        session.close()
    assert flag is False
    assert rows == []

    audit_insert_refused()
    w = Written(fresh)
    response = client.put(path, json=_put_body(target, is_superuser=True), headers=h)
    assert response.status_code == 200, response.text
    _one(w, "role_assign", "user", target.id, superuser)


@pytest.mark.regression
@pytest.mark.parametrize("route", USER_PUTS)
@pytest.mark.parametrize("change", ["full_name", "password"])
def test_a_name_or_password_change_under_a_failed_audit_write_keeps_neither(
    client, fresh, superuser, target, route, change, audit_insert_refused
):
    """The name and the password hash stay as they were, and no entry is
    written; once the failure clears, the same request saves both."""
    h = _auth(superuser)
    path = f"{V1}{route.format(id=target.id)}"
    body = _put_body(
        target,
        **({"full_name": "Another Name"} if change == "full_name" else {}),
        **({"password": NEW_PASSWORD} if change == "password" else {}),
    )
    before = _stored(fresh, target.id)
    response = client.put(path, json=body, headers=h)
    assert response.status_code == 500, response.text
    assert _stored(fresh, target.id) == before
    session = fresh()
    try:
        rows = session.query(AuditLog).filter(AuditLog.entity_id == target.id).all()
    finally:
        session.close()
    assert rows == []

    audit_insert_refused()
    w = Written(fresh)
    response = client.put(path, json=body, headers=h)
    assert response.status_code == 200, response.text
    _one(w, "user_update", "user", target.id, superuser)
    assert _stored(fresh, target.id) != before


@pytest.mark.regression
def test_superuser_without_email_or_username_is_recorded_as_system(
    client, fresh, db_session, target
):
    nameless = _make_user(
        db_session, UserRole.ADMIN, superuser=True, email=False, username=False
    )
    w = Written(fresh)
    try:
        response = client.patch(
            f"{V1}/admin/users/{target.id}",
            json={"role": "ANALYST"},
            headers=_auth(nameless),
        )
        assert response.status_code == 200, response.text
        rows = w.rows()
        assert len(rows) == 1
        assert rows[0].user_email == "system"
        assert rows[0].user_id == nameless.id
    finally:
        db_session.rollback()
        db_session.query(AuditLog).filter(AuditLog.user_id == nameless.id).delete(
            synchronize_session=False
        )
        db_session.delete(db_session.merge(nameless))
        db_session.commit()


# --- G5: the writer's log lines -----------------------------------------------


def test_writer_log_lines_carry_no_values(db_session, caplog):
    canary = f"ae221canary{uuid.uuid4().hex}"
    caplog.set_level(logging.INFO)
    actor = User(id=uuid.uuid4(), email=f"{canary}@audit.test", username=canary)

    failed = AuditService.record_after_commit(
        db_session,
        actor=actor,
        action="feature_flag_update",
        entity_type="feature_flag",
        entity_id=uuid.uuid4(),
        entity_name=None,  # NOT NULL: the insert fails
        before={"name": canary},
        after={"name": canary + "2"},
        reason=canary,
    )
    assert failed is None
    assert len(_audit_errors(caplog)) == 1

    written = AuditService.record_after_commit(
        db_session,
        actor=type("A", (), {"id": None, "email": None, "username": None})(),
        action="feature_flag_update",
        entity_type="feature_flag",
        entity_id=uuid.uuid4(),
        entity_name=f"{P} {canary}",
        before={"name": canary},
        after={"name": canary + "2"},
        reason=canary,
    )
    assert written is not None
    _assert_no_values_logged(caplog, canary)
    db_session.query(AuditLog).filter(AuditLog.id == written).delete()
    db_session.commit()


# --- #1970: the global safety settings ----------------------------------------


@pytest.mark.regression
def test_saving_the_global_safety_settings_writes_one_entry(
    client, fresh, db_session, superuser, developer
):
    """#1970: a save wrote nothing; a refused or invalid save still writes nothing."""
    had_row = db_session.execute(
        text(f"SELECT count(*) FROM {SCHEMA}.safety_settings")
    ).scalar()
    try:
        # A developer is refused (superuser only): no entry.
        w = Written(fresh)
        response = client.post(
            f"{V1}/safety/settings",
            json={"enable_automatic_rollbacks": True},
            headers=_auth(developer),
        )
        assert response.status_code == 403, response.text
        assert w.rows() == []

        # An invalid body is refused: no entry.
        w = Written(fresh)
        response = client.post(
            f"{V1}/safety/settings",
            json={"enable_automatic_rollbacks": "not-a-bool"},
            headers=_auth(superuser),
        )
        assert response.status_code == 422, response.text
        assert w.rows() == []

        # A save writes exactly one entry, with the values before and after.
        h = _auth(superuser)
        first = {
            "enable_automatic_rollbacks": False,
            "default_metrics": {"error_rate": {"critical_threshold": 0.05}},
        }
        response = client.post(f"{V1}/safety/settings", json=first, headers=h)
        assert response.status_code == 200, response.text
        sid = response.json()["id"]

        w = Written(fresh)
        response = client.post(
            f"{V1}/safety/settings",
            json={"enable_automatic_rollbacks": True},
            headers=h,
        )
        assert response.status_code == 200, response.text
        row = _one(w, "safety_config_update", "safety_config", sid, superuser)
        old, new = _values(row)
        assert old["enable_automatic_rollbacks"] is False
        assert new["enable_automatic_rollbacks"] is True
    finally:
        db_session.rollback()
        if not had_row:
            db_session.execute(text(f"DELETE FROM {SCHEMA}.safety_settings"))
            db_session.commit()


# --- #2217: alert hooks -----------------------------------------------------------


def test_alert_hook_changes_and_alerts_write_their_entries(
    client, fresh, db_session, superuser
):
    """Create, change and delete write one ``alert_hook_*`` entry each, by the
    superuser, holding neither the token nor its digest; an alert writes the
    rollback's entry by ``system:alert-hook``."""
    from backend.app.models.alert_hook import AlertHook
    from backend.app.models.safety import SafetyRollbackRecord, SafetySettings

    flag = _flag(db_session, status=FeatureFlagStatus.ACTIVE)
    flag.rollout_percentage = 50
    db_session.commit()
    settings_row = db_session.query(SafetySettings).first()
    switch_before = (
        None if settings_row is None else settings_row.enable_automatic_rollbacks
    )
    if settings_row is None:
        db_session.add(SafetySettings(enable_automatic_rollbacks=True))
    else:
        settings_row.enable_automatic_rollbacks = True
    db_session.commit()
    h = _auth(superuser)
    hooks = f"{V1}/safety/alert-hooks"
    try:
        w = Written(fresh)
        response = client.post(
            hooks,
            json={
                "name": f"{P} hook",
                "flag_keys": [flag.key],
                "rollback_percentage": 10,
            },
            headers=h,
        )
        assert response.status_code == 201, response.text
        created = response.json()
        hook_id = created["id"]
        created_row = _one(w, "alert_hook_create", "alert_hook", hook_id, superuser)
        assert created_row.entity_name == f"{P} hook"
        assert _values(created_row) == (
            None,
            {
                "name": f"{P} hook",
                "environment": "production",
                "flag_ids": [str(flag.id)],
                "tags": [],
                "rollback_percentage": 10,
                "is_active": True,
            },
        )
        session = fresh()
        try:
            digest = session.get(AlertHook, uuid.UUID(hook_id)).token_hash
        finally:
            session.close()

        w = Written(fresh)
        response = client.patch(
            f"{hooks}/{hook_id}", json={"rollback_percentage": 20}, headers=h
        )
        assert response.status_code == 200, response.text
        changed = _one(w, "alert_hook_update", "alert_hook", hook_id, superuser)
        assert _values(changed) == (
            {"rollback_percentage": 10},
            {"rollback_percentage": 20},
        )

        w = Written(fresh)
        response = client.post(
            created["url_path"],
            json={"alert_id": f"{P}-1", "status": "triggered", "title": f"{P} title"},
            headers={"X-Controlvar-Alert-Token": created["token"]},
        )
        assert response.status_code == 200, response.text
        rows = w.rows()
        assert [(r.action_type, r.user_email, r.user_id) for r in rows] == [
            ("safety_rollback", "system:alert-hook", None)
        ]
        assert rows[0].reason == f"Alert {P}-1 from alert hook '{P} hook'"
        assert f"{P} title" not in json.dumps([r.to_dict() for r in rows])

        w = Written(fresh)
        response = client.delete(f"{hooks}/{hook_id}", headers=h)
        assert response.status_code == 204, response.text
        deleted = _one(w, "alert_hook_delete", "alert_hook", hook_id, superuser)

        for entry in (created_row, changed, deleted):
            for column in (entry.old_value, entry.new_value, entry.reason):
                assert created["token"] not in (column or "")
                assert digest not in (column or "")
    finally:
        db_session.rollback()
        db_session.query(SafetyRollbackRecord).filter(
            SafetyRollbackRecord.feature_flag_id == flag.id
        ).delete(synchronize_session=False)
        db_session.query(AuditLog).filter(
            AuditLog.entity_name.like(f"{P}%") | AuditLog.entity_id.in_([flag.id])
        ).delete(synchronize_session=False)
        db_session.query(AlertHook).filter(AlertHook.name.like(f"{P}%")).delete(
            synchronize_session=False
        )
        row = db_session.query(SafetySettings).first()
        if switch_before is None:
            db_session.query(SafetySettings).delete()
        else:
            row.enable_automatic_rollbacks = switch_before
        db_session.commit()


# --- G7: who reads the log (the role rules are in test_audit_log_reads.py) ----


@pytest.mark.parametrize(
    "path", ["/audit-logs/", "/audit-logs/stats", "/audit-logs/stream"]
)
def test_signed_out_callers_read_nothing(client, path):
    assert client.get(f"{V1}{path}").status_code == 401
