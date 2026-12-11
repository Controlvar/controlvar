"""Approval requests: a change held for approval, and its approval (#2013).

The real routes on Postgres, signed in with local tokens, the policy written
through the model (the policy's own PUT is test_flag_environment_policy.py's),
read back in a session of the test's own:

* per environment: what is held where, and what applies;
* "a change" is judged exactly, and is held only when an approval would
  store something;
* the decision is made on the row the route locked;
* one request waits per flag and environment;
* who approves and rejects, under each policy, never the requester;
* an approval applies what was reviewed, exactly once, or fails;
* it is recorded with the change, by the approver, naming the request;
* turning approval off leaves a waiting request decidable;
* who sees whose name;
* the list, and the environments' fields;
* a list item's summary of the change, and one request's settings.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api import flag_approval_gate as gate
from backend.app.api.v1.endpoints import flag_approvals as approval_routes
from backend.app.api.v1.endpoints import flag_environments as environment_routes
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import (
    ARCHIVED_FLAG_DETAIL,
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_approval import FlagApprovalRequest
from backend.app.models.metrics.metric import ErrorLog, MetricType, RawMetric
from backend.app.models.safety import FeatureFlagSafetyConfig, SafetySettings
from backend.app.models.segment import Segment, SegmentKind, SegmentStatus
from backend.app.models.user import User, UserRole
from backend.app.schemas.flag_approval import MAX_COMMENT
from backend.app.services.flag_environment_service import SETTING_FIELDS
from backend.tests.integration.api.test_flag_approval_refusals import (
    APPROVAL_REQUESTS as REQUESTS,
)
from backend.tests.integration.api.test_flag_approval_refusals import (
    FLAGS,
    SCHEMA,
    auth,
    file_request,
    make_flag,
    make_user,
    protect,
    remove_what_the_test_created,
    requests_of,
    rules,
)
from backend.tests.integration.key_environments import configure

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "fa2013q"
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE
ARCHIVED = FeatureFlagStatus.ARCHIVED
SPLIT = [
    {"value": "red", "weight": 40},
    {"value": "blue", "weight": 30},
    {"value": "green", "weight": 30},
]
OTHER_SPLIT = [
    {"value": "red", "weight": 20},
    {"value": "blue", "weight": 40},
    {"value": "green", "weight": 40},
]


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    yield
    db_session.rollback()
    db_session.query(Segment).filter(Segment.name.like(f"{PREFIX}%")).delete(
        synchronize_session=False
    )
    db_session.commit()
    remove_what_the_test_created(db_session, PREFIX)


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


@pytest.fixture
def people(db_session):
    return {
        "requester": make_user(db_session, PREFIX, UserRole.DEVELOPER),
        "superuser": make_user(db_session, PREFIX, UserRole.VIEWER, superuser=True),
        "admin": make_user(db_session, PREFIX, UserRole.ADMIN),
        "developer": make_user(db_session, PREFIX, UserRole.DEVELOPER),
        "analyst": make_user(db_session, PREFIX, UserRole.ANALYST),
        "viewer": make_user(db_session, PREFIX, UserRole.VIEWER),
    }


# --- helpers ------------------------------------------------------------------


def _put(client, user, flag_id, environment, body):
    return client.put(
        f"{FLAGS}/{flag_id}/environments/{environment}", json=body, headers=auth(user)
    )


def _promote(client, user, flag_id, source, target):
    return client.post(
        f"{FLAGS}/{flag_id}/environments/{target}/promote",
        json={"from": source},
        headers=auth(user),
    )


def _approve(client, user, request_id, body=None):
    return client.post(
        f"{REQUESTS}/{request_id}/approve", json=body, headers=auth(user)
    )


def _reject(client, user, request_id, comment="not now"):
    return client.post(
        f"{REQUESTS}/{request_id}/reject", json={"comment": comment}, headers=auth(user)
    )


def _string_flag(db_session, owner, rollout=10, targeting_rules=None, split=None):
    return make_flag(
        db_session,
        PREFIX,
        owner,
        ACTIVE,
        rollout,
        rules() if targeting_rules is None else targeting_rules,
        value_type="string",
        on_value="on",
        off_value="off",
        split=split,
    )


def _stored(fresh, flag_id):
    session = fresh()
    try:
        return session.get(FeatureFlag, flag_id)
    finally:
        session.close()


def _request(fresh, request_id):
    session = fresh()
    try:
        return session.get(FlagApprovalRequest, uuid.UUID(str(request_id)))
    finally:
        session.close()


def _entries(fresh, flag_id, action=None):
    session = fresh()
    try:
        query = session.query(AuditLog).filter(AuditLog.entity_id == flag_id)
        if action is not None:
            query = query.filter(AuditLog.action_type == action)
        return query.order_by(AuditLog.timestamp).all()
    finally:
        session.close()


def _held(response):
    assert response.status_code == 202, response.text
    return response.json()["approval_request"]


# --- per environment ------------------------------------------------------------


@pytest.mark.regression
def test_with_only_staging_protected_its_changes_are_held_and_productions_apply(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 25)
    configure(db_session, flag, "staging", rollout_percentage=40)
    other = make_flag(db_session, PREFIX, requester, ACTIVE, 25)
    configure(db_session, other, "staging", rollout_percentage=40)
    protect(db_session, "staging")

    held = _held(
        _put(client, requester, flag.id, "staging", {"rollout_percentage": 45})
    )
    assert held["environment"] == "staging"
    applied = _put(client, requester, flag.id, "production", {"rollout_percentage": 30})
    assert applied.status_code == 200, f"PUT production 25->30: {applied.status_code}"
    into_staging = _promote(client, requester, other.id, "production", "staging")
    assert into_staging.status_code == 202, (
        f"promote production->staging: {into_staging.status_code}"
    )
    into_production = _promote(client, requester, other.id, "staging", "production")
    assert into_production.status_code == 200, (
        f"promote staging->production: {into_production.status_code}"
    )
    assert _stored(fresh, other.id).rollout_percentage == 40
    assert _stored(fresh, flag.id).rollout_percentage == 30
    assert [r.environment for r in requests_of(fresh, [flag.id, other.id])] == [
        "staging",
        "staging",
    ]


# --- "a change", judged exactly ---------------------------------------------------


def _rules_with(value):
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {"attribute": "beta", "operator": "equals", "value": value}
                ],
            }
        ],
    }


def _reordered(body):
    """The same rules with every object's keys in the opposite order."""
    if isinstance(body, dict):
        return {k: _reordered(body[k]) for k in reversed(list(body))}
    if isinstance(body, list):
        return [_reordered(v) for v in body]
    return body


@pytest.mark.parametrize(
    "environment", ["production", "staging"], ids=["production", "staging"]
)
def test_a_change_that_changes_nothing_is_saved_not_held(
    client, db_session, fresh, people, environment
):
    requester = people["requester"]
    flag = _string_flag(db_session, requester, split=SPLIT)
    configure(
        db_session,
        flag,
        "staging",
        rollout_percentage=10,
        targeting_rules=rules(),
        split=SPLIT,
    )
    protect(db_session, environment)
    same = {
        "is_active": True,
        "rollout_percentage": 10,
        "targeting_rules": _reordered(rules()),
        "split": SPLIT,
    }
    response = _put(client, requester, flag.id, environment, same)
    assert response.status_code == 200, response.text
    promoted = _promote(
        client,
        requester,
        flag.id,
        "staging" if environment == "production" else "production",
        environment,
    )
    assert promoted.status_code == 200, promoted.text
    assert requests_of(fresh, [flag.id]) == []


#: (name, the flag's production rules, the change, the field it moves).
EXACT = [
    ("one condition value", rules("US"), {"targeting_rules": rules("CA")}),
    (
        "only the logical operator",
        rules("US"),
        {"targeting_rules": {**rules("US"), "logical_operator": "OR"}},
    ),
    ("true for 1", _rules_with(True), {"targeting_rules": _rules_with(1)}),
    ("a split", rules("US"), {"split": OTHER_SPLIT}),
]


@pytest.mark.regression
@pytest.mark.parametrize(
    "name, start, change", EXACT, ids=[name for name, _, _ in EXACT]
)
def test_a_change_is_held_exactly_when_an_approval_would_store_it(
    client, db_session, fresh, people, name, start, change
):
    requester = people["requester"]
    flag = _string_flag(db_session, requester, targeting_rules=start, split=SPLIT)
    protect(db_session, "production")
    before = _stored(fresh, flag.id)
    response = _put(client, requester, flag.id, "production", change)
    assert response.status_code == 202, (
        f"{name}: {'rules US->CA' if 'value' in name else name} applied without "
        f"approval ({response.status_code})"
    )
    field = next(iter(change))
    assert getattr(_stored(fresh, flag.id), field) == getattr(before, field)
    held = response.json()["approval_request"]
    approved = _approve(client, people["admin"], held["id"])
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "applied"
    after = _stored(fresh, flag.id)
    assert gate.differs(getattr(after, field), getattr(before, field)), (
        f"{name}: the request was applied and stored nothing"
    )
    assert gate.differs(getattr(after, field), change[field]) is False


@pytest.mark.regression
def test_a_promotion_that_moves_only_the_split_is_held(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = _string_flag(db_session, requester, split=SPLIT)
    configure(
        db_session,
        flag,
        "staging",
        rollout_percentage=10,
        targeting_rules=rules(),
        split=OTHER_SPLIT,
    )
    protect(db_session, "production")
    response = _promote(client, requester, flag.id, "staging", "production")
    assert response.status_code == 202, (
        f"split-only promotion applied without approval ({response.status_code})"
    )
    held = response.json()["approval_request"]
    assert held["source_environment"] == "staging"
    assert _stored(fresh, flag.id).split == SPLIT
    approved = _approve(client, people["admin"], held["id"])
    assert approved.status_code == 200, approved.text
    assert _stored(fresh, flag.id).split == OTHER_SPLIT


@pytest.mark.regression
def test_a_split_change_is_held_on_the_environment_route(
    client, db_session, fresh, people
):
    """A split is served per environment like a rollout: in a protected
    production the environment route holds a change to it."""
    requester = people["requester"]
    flag = _string_flag(db_session, requester, split=SPLIT)
    protect(db_session, "production")
    response = _put(client, requester, flag.id, "production", {"split": OTHER_SPLIT})
    assert response.status_code == 202, (
        f"split change applied without approval ({response.status_code})"
    )
    assert _stored(fresh, flag.id).split == SPLIT


# --- decided on the locked row ----------------------------------------------------


@pytest.mark.regression
def test_a_rollback_committed_before_the_lock_is_compared_and_stands(
    client, db_session, fresh, test_db, monkeypatch, people
):
    """The PUT sends what production served when it was read; a rollback
    commits from another connection before the lock. The change now differs
    from what is stored, so it is held, and the rollback stands."""
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 50)
    protect(db_session, "production")
    real = environment_routes.lock_flag

    def rollback_then_lock(db, flag_id):
        with test_db.connect() as other:
            other.execute(
                text(
                    f"UPDATE {SCHEMA}.feature_flags SET status = 'INACTIVE', "
                    "rollout_percentage = 0 WHERE id = :id"
                ),
                {"id": str(flag_id)},
            )
            other.commit()
        return real(db, flag_id)

    monkeypatch.setattr(environment_routes, "lock_flag", rollback_then_lock)
    response = _put(
        client,
        requester,
        flag.id,
        "production",
        {"is_active": True, "rollout_percentage": 50},
    )
    stored = _stored(fresh, flag.id)
    assert (FeatureFlagStatus(stored.status), stored.rollout_percentage) == (
        INACTIVE,
        0,
    ), "the rollback was undone"
    held = _held(response)
    assert held["base"]["is_active"] is False
    assert held["base"]["rollout_percentage"] == 0


# --- one request at a time ------------------------------------------------------


@pytest.mark.regression
def test_one_request_waits_per_flag_and_environment(client, db_session, fresh, people):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production", "staging")
    first = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    second = _put(client, requester, flag.id, "production", {"rollout_percentage": 30})
    assert second.status_code == 409, second.text
    assert second.json() == {
        "detail": gate.pending_refusal_text("production", first["id"])
    }
    promoted = _promote(client, requester, flag.id, "staging", "production")
    assert promoted.status_code == 409, promoted.text
    staging = _put(client, requester, flag.id, "staging", {"rollout_percentage": 30})
    assert staging.status_code == 202, staging.text
    waiting = [r for r in requests_of(fresh, [flag.id]) if r.status == "pending"]
    assert len(waiting) == 2, f"{len(waiting)} pending requests for one flag"
    rejected = _reject(client, people["admin"], first["id"])
    assert rejected.status_code == 200, rejected.text
    third = _put(client, requester, flag.id, "production", {"rollout_percentage": 30})
    assert third.status_code == 202, third.text


# --- who approves and rejects --------------------------------------------------

#: persona -> may decide, under each policy.
DECIDERS = {
    "ADMIN": {
        "superuser": True,
        "admin": True,
        "developer": False,
        "analyst": False,
        "viewer": False,
    },
    "DEVELOPER": {
        "superuser": True,
        "admin": True,
        "developer": True,
        "analyst": False,
        "viewer": False,
    },
}
DECISION_CELLS = [
    (policy, persona, verb)
    for policy in DECIDERS
    for persona in DECIDERS[policy]
    for verb in ("approve", "reject")
]


@pytest.mark.regression
@pytest.mark.parametrize("policy, persona, verb", DECISION_CELLS)
def test_who_may_approve_and_reject(
    client, db_session, fresh, people, policy, persona, verb
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production", approver_role=policy)
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    decide = _approve if verb == "approve" else _reject
    response = decide(client, people[persona], held["id"])
    if DECIDERS[policy][persona]:
        assert response.status_code == 200, response.text
        assert response.json()["status"] == (
            "applied" if verb == "approve" else "rejected"
        )
        return
    assert response.status_code == 403, (
        f"{persona.upper()} {verb}d under {policy} policy: {response.status_code}"
    )
    assert response.json() == {
        "detail": gate.approver_refusal_text("production", policy)
    }
    assert _request(fresh, held["id"]).status == "pending"
    assert _stored(fresh, flag.id).rollout_percentage == 10


@pytest.mark.regression
@pytest.mark.parametrize("requester_kind", ["superuser", "developer"])
@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_nobody_decides_their_own_request(
    client, db_session, fresh, people, requester_kind, verb
):
    requester = people[requester_kind]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production", approver_role="DEVELOPER")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    decide = _approve if verb == "approve" else _reject
    response = decide(client, requester, held["id"])
    assert response.status_code == 403, (
        f"{requester_kind} {verb}d own request: {response.status_code}"
    )
    assert response.json() == {"detail": gate.OWN_REQUEST_REFUSED}
    assert held["can_approve"] is False
    assert _request(fresh, held["id"]).status == "pending"


@pytest.mark.regression
def test_a_requester_who_does_not_own_the_flag_still_cannot_decide_it(
    client, db_session, fresh, people
):
    """The refusal is about who requested the change, not who owns the flag:
    an ADMIN owns it, a DEVELOPER requests a change under a DEVELOPER policy,
    so the requester holds the approver role and is not the owner."""
    owner, requester = people["admin"], people["developer"]
    flag = make_flag(db_session, PREFIX, owner, ACTIVE, 10)
    protect(db_session, "production", approver_role="DEVELOPER")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    assert held["can_approve"] is False
    for decide in (_approve, _reject):
        response = decide(client, requester, held["id"])
        assert response.status_code == 403, (
            f"requester {decide.__name__[1:]}d own request: {response.status_code}"
        )
        assert response.json() == {"detail": gate.OWN_REQUEST_REFUSED}
    assert _request(fresh, held["id"]).status == "pending"
    assert _stored(fresh, flag.id).rollout_percentage == 10
    approved = _approve(client, owner, held["id"])
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "applied"
    assert _stored(fresh, flag.id).rollout_percentage == 20


@pytest.mark.regression
def test_a_rejected_request_is_never_approved(client, db_session, fresh, people):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    rejected = _reject(client, people["admin"], held["id"])
    assert rejected.status_code == 200, rejected.text
    approved = _approve(client, people["superuser"], held["id"])
    assert approved.status_code == 409, (
        f"a rejected request was approved: {approved.status_code}"
    )
    assert approved.json() == {"detail": gate.decided_refusal_text("rejected")}
    assert _request(fresh, held["id"]).status == "rejected"
    assert _stored(fresh, flag.id).rollout_percentage == 10


def test_only_the_requester_or_a_superuser_cancels(client, db_session, fresh, people):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    for persona in ("admin", "developer", "analyst", "viewer"):
        response = client.post(
            f"{REQUESTS}/{held['id']}/cancel", headers=auth(people[persona])
        )
        assert response.status_code == 403, (persona, response.text)
        assert response.json() == {"detail": gate.CANCEL_REFUSED}
    response = client.post(f"{REQUESTS}/{held['id']}/cancel", headers=auth(requester))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    again = client.post(
        f"{REQUESTS}/{held['id']}/cancel", headers=auth(people["superuser"])
    )
    assert again.status_code == 409, again.text
    assert again.json() == {"detail": gate.decided_refusal_text("cancelled")}
    approved = _approve(client, people["admin"], held["id"])
    assert approved.status_code == 409, approved.text
    assert approved.json() == {"detail": gate.decided_refusal_text("cancelled")}


@pytest.mark.regression
def test_a_requester_whose_role_was_lowered_still_cancels(
    client, db_session, fresh, people
):
    """Cancel has no role dependency (#2453): its rule is the requester or a
    superuser, so a requester lowered to VIEWER after filing still cancels."""
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    requester.role = UserRole.VIEWER
    db_session.commit()

    response = client.post(f"{REQUESTS}/{held['id']}/cancel", headers=auth(requester))

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert _request(fresh, held["id"]).status == "cancelled"
    assert _stored(fresh, flag.id).rollout_percentage == 10


def test_a_superuser_cancels_another_users_request(client, db_session, fresh, people):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    response = client.post(
        f"{REQUESTS}/{held['id']}/cancel", headers=auth(people["superuser"])
    )
    assert response.status_code == 200, response.text
    assert _stored(fresh, flag.id).rollout_percentage == 10


# --- an approval applies what was reviewed, once ------------------------------


@pytest.mark.regression
def test_an_approval_after_a_rollback_fails_and_the_rollback_stands(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 50})
    )
    rolled = client.post(
        f"/api/v1/safety/feature-flags/{flag.id}/rollback",
        params={"percentage": 0, "reason": "r1"},
        headers=auth(people["superuser"]),
    )
    assert rolled.status_code == 200, rolled.text
    response = _approve(client, people["admin"], held["id"])
    stored = _stored(fresh, flag.id)
    assert stored.rollout_percentage == 0, (
        "approval re-raised a flag the safety monitor rolled back "
        f"(0 -> {stored.rollout_percentage})"
    )
    assert response.status_code == 409, response.text
    assert response.json() == {"detail": gate.stale_refusal_text("production")}
    failed = _request(fresh, held["id"])
    assert failed.status == "failed"
    assert failed.decision_comment == approval_routes.FAILED_STALE
    assert str(failed.decided_by) == str(people["admin"].id)
    (entry,) = _entries(fresh, flag.id, "approval_request_fail")
    assert str(entry.user_id) == str(people["admin"].id)
    assert held["id"] in entry.new_value


@pytest.mark.regression
def test_an_approval_after_a_split_changed_while_approval_was_off_fails(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = _string_flag(db_session, requester, split=SPLIT)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 50})
    )
    protect(db_session, "production", on=False)
    changed = client.put(
        f"{FLAGS}/{flag.id}", json={"split": OTHER_SPLIT}, headers=auth(requester)
    )
    assert changed.status_code == 200, changed.text
    protect(db_session, "production")
    response = _approve(client, people["admin"], held["id"])
    stored = _stored(fresh, flag.id)
    assert stored.rollout_percentage == 10, "approval applied over a later split change"
    assert response.status_code == 409, response.text
    assert _request(fresh, held["id"]).status == "failed"


def test_an_approval_after_a_previous_release_wrote_the_flag_fails(
    client, db_session, fresh, test_db, people
):
    """An older task, which knows nothing of approval, writes the row."""
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 50})
    )
    with test_db.connect() as other:
        other.execute(
            text(
                f"UPDATE {SCHEMA}.feature_flags SET rollout_percentage = 15 "
                "WHERE id = :id"
            ),
            {"id": str(flag.id)},
        )
        other.commit()
    response = _approve(client, people["admin"], held["id"])
    assert response.status_code == 409, response.text
    assert _stored(fresh, flag.id).rollout_percentage == 15
    assert _request(fresh, held["id"]).status == "failed"


def test_an_approval_of_a_flag_archived_since_fails_with_400(
    client, db_session, fresh, test_db, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, INACTIVE, 10)
    protect(db_session, "production")
    held = _held(_put(client, requester, flag.id, "production", {"is_active": True}))
    with test_db.connect() as other:
        other.execute(
            text(
                f"UPDATE {SCHEMA}.feature_flags SET status = 'ARCHIVED' WHERE id = :id"
            ),
            {"id": str(flag.id)},
        )
        other.commit()
    response = _approve(client, people["admin"], held["id"])
    assert response.status_code == 400, response.text
    assert response.json() == {"detail": ARCHIVED_FLAG_DETAIL}
    failed = _request(fresh, held["id"])
    assert (failed.status, failed.decision_comment) == ("failed", ARCHIVED_FLAG_DETAIL)
    assert FeatureFlagStatus(_stored(fresh, flag.id).status) == ARCHIVED


def test_an_approval_naming_a_segment_deactivated_since_fails_with_422(
    client, db_session, fresh, test_db, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    segment = Segment(
        name=f"{PREFIX} {uuid.uuid4().hex[:8]}",
        kind=SegmentKind.ID_LIST.value,
        status=SegmentStatus.ACTIVE,
        owner_id=requester.id,
    )
    db_session.add(segment)
    db_session.commit()
    segment_rules = {
        "groups": [
            {
                "conditions": [
                    {
                        "attribute": "segment",
                        "operator": "in_segment",
                        "value": str(segment.id),
                    }
                ]
            }
        ]
    }
    protect(db_session, "staging")
    held = _held(
        _put(client, requester, flag.id, "staging", {"targeting_rules": segment_rules})
    )
    with test_db.connect() as other:
        other.execute(
            text(f"UPDATE {SCHEMA}.segments SET status = 'INACTIVE' WHERE id = :id"),
            {"id": str(segment.id)},
        )
        other.commit()
    response = _approve(client, people["admin"], held["id"])
    assert response.status_code == 422, response.text
    failed = _request(fresh, held["id"])
    assert (failed.status, failed.decision_comment) == (
        "failed",
        approval_routes.FAILED_REFUSED,
    )


@pytest.mark.regression
def test_two_approvals_of_one_request_apply_it_once(
    client, db_session, fresh, monkeypatch, people
):
    """A second approver's approval commits after the first one read the
    request and before it locks the flag; the first then finds it decided."""
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    real = approval_routes.lock_flag
    second = []

    def another_approval_first(db, flag_id):
        if not second:
            # The other approver's whole request, on its own connection and
            # session, committed before this one takes the lock.
            second.append("started")
            other = fresh()
            try:
                approval_routes.approve_approval_request(
                    request_id=uuid.UUID(held["id"]),
                    decision=None,
                    db=other,
                    current_user=other.get(User, people["superuser"].id),
                )
                second.append(200)
            except HTTPException as refused:
                second.append(refused.status_code)
            finally:
                other.close()
        return real(db, flag_id)

    monkeypatch.setattr(approval_routes, "lock_flag", another_approval_first)
    first = _approve(client, people["admin"], held["id"])
    statuses = sorted([first.status_code, second[1]])
    updates = _entries(fresh, flag.id, "feature_flag_update")
    assert len(updates) == 1, f"expected 1 applied change, found {len(updates)}"
    assert statuses == [200, 409], statuses
    assert first.json() == {"detail": gate.decided_refusal_text("applied")}
    assert len(_entries(fresh, flag.id, "approval_request_approve")) == 1


def test_an_approval_locks_the_flag_then_the_request(
    client, db_session, fresh, test_db, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    seen = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    sa_event.listen(test_db, "before_cursor_execute", capture)
    try:
        response = _approve(client, people["admin"], held["id"])
    finally:
        sa_event.remove(test_db, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    locks = [
        ("flag" if "feature_flags" in s.split("FROM", 1)[-1][:80] else "request")
        for s in seen
        if s.lstrip().startswith("SELECT") and "FOR" in s and "UPDATE" in s
    ]
    assert locks[:2] == ["flag", "request"], locks


# --- recorded with the change ---------------------------------------------------


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_an_approved_change_is_recorded_by_the_approver_naming_the_request(
    client, db_session, fresh, people, environment
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    configure(db_session, flag, "staging", rollout_percentage=10)
    protect(db_session, environment)
    held = _held(
        _put(client, requester, flag.id, environment, {"rollout_percentage": 20})
    )
    (created,) = _entries(fresh, flag.id, "approval_request_create")
    assert str(created.user_id) == str(requester.id)
    assert created.reason == f"approval request {held['id']}"
    approved = _approve(client, people["admin"], held["id"], {"comment": "fine"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["decision_comment"] == "fine"
    change = (
        "feature_flag_update"
        if environment == "production"
        else "feature_flag_environment_update"
    )
    (entry,) = _entries(fresh, flag.id, change)
    assert str(entry.user_id) == str(people["admin"].id)
    assert entry.reason == (
        f"approval request {held['id']}, requested by {requester.email}"
    )
    (approval,) = _entries(fresh, flag.id, "approval_request_approve")
    assert str(approval.user_id) == str(people["admin"].id)
    assert held["id"] in approval.new_value


def test_a_held_change_names_rules_and_never_records_them(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    _held(
        _put(client, requester, flag.id, "production", {"targeting_rules": rules("NZ")})
    )
    (created,) = _entries(fresh, flag.id, "approval_request_create")
    assert '"changed_fields": ["targeting_rules"]' in created.new_value
    assert "NZ" not in created.new_value


# --- approval turned off ---------------------------------------------------------


@pytest.mark.regression
def test_a_request_stays_decidable_after_approval_is_turned_off(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production", approver_role="DEVELOPER")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    protect(db_session, "production", approver_role="DEVELOPER", on=False)
    assert _request(fresh, held["id"]).status == "pending", (
        "request cancelled when approval was turned off"
    )
    response = _approve(client, people["developer"], held["id"])
    assert response.status_code == 200, (
        f"request could not be approved after approval was turned off: "
        f"{response.status_code}"
    )
    assert _stored(fresh, flag.id).rollout_percentage == 20


# --- the automatic rollback, then the approval ---------------------------------


@pytest.fixture
def automatic_rollbacks(db_session):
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


@pytest.mark.regression
def test_after_an_automatic_rollback_the_earlier_request_fails(
    client, db_session, fresh, test_db, people, automatic_rollbacks
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 50)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 70})
    )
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
            rollback_percentage=0,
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
            ErrorLog(feature_flag_id=flag.id, error_type="crash", message=f"fa {i}")
        )
    db_session.commit()

    from backend.app.core.safety_scheduler import SafetyScheduler

    factory = sessionmaker(bind=test_db)

    def make():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    scheduler = SafetyScheduler(interval_minutes=1)
    with (
        patch("backend.app.core.safety_scheduler.SessionLocal", make),
        patch.object(scheduler, "_notification_service", MagicMock()),
    ):
        asyncio.run(scheduler.check_feature_flags_safety())
    assert _stored(fresh, flag.id).rollout_percentage == 0
    response = _approve(client, people["admin"], held["id"])
    assert response.status_code == 409, response.text
    assert _stored(fresh, flag.id).rollout_percentage == 0


# --- who sees whose name --------------------------------------------------------

#: persona -> (sees the requester, sees the decider), under each policy. The
#: request is the requester's; the admin rejected it.
NAMES = {
    "ADMIN": {
        "superuser": (True, True),
        "admin": (True, True),
        "analyst": (True, True),
        "developer": (False, False),
        "viewer": (False, False),
        "requester": (True, False),
    },
    "DEVELOPER": {
        "superuser": (True, True),
        "admin": (True, True),
        "analyst": (True, True),
        "developer": (True, False),
        "viewer": (False, False),
        "requester": (True, False),
    },
}


@pytest.mark.regression
@pytest.mark.parametrize(
    "policy, persona",
    [(policy, persona) for policy in NAMES for persona in NAMES[policy]],
)
def test_names_follow_the_audit_logs_reader_rule(
    client, db_session, fresh, people, policy, persona
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production", approver_role=policy)
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    rejected = _reject(client, people["admin"], held["id"])
    assert rejected.status_code == 200, rejected.text
    sees_requester, sees_decider = NAMES[policy][persona]
    headers = auth(people[persona])
    listed = client.get(
        REQUESTS,
        params={"status": "rejected", "feature_flag_id": str(flag.id)},
        headers=headers,
    )
    one = client.get(f"{REQUESTS}/{held['id']}", headers=headers)
    assert listed.status_code == 200 and one.status_code == 200, listed.text
    (item,) = listed.json()["items"]
    for body in (item, one.json()):
        assert body["requested_by_email"] == (
            requester.email if sees_requester else None
        ), (
            f"{persona.upper()} read requested_by_email of another user's request"
            if not sees_requester
            else body
        )
        assert body["requested_by"] == (str(requester.id) if sees_requester else None)
        assert body["decided_by_email"] == (
            people["admin"].email if sees_decider else None
        )
        assert body["decided_by"] == (str(people["admin"].id) if sees_decider else None)
        assert body["can_approve"] is False and body["can_cancel"] is False
        assert body["decision_comment"] == "not now"


def test_can_approve_and_can_cancel_are_the_callers(client, db_session, people):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    seen = {}
    for persona in people:
        body = client.get(
            f"{REQUESTS}/{held['id']}", headers=auth(people[persona])
        ).json()
        seen[persona] = (body["can_approve"], body["can_cancel"])
    assert seen == {
        "requester": (False, True),
        "superuser": (True, True),
        "admin": (True, False),
        "developer": (False, False),
        "analyst": (False, False),
        "viewer": (False, False),
    }


# --- the list, and the environments ------------------------------------------------


def test_the_list_filters_pages_and_counts(client, db_session, fresh, people):
    requester = people["requester"]
    flags = [make_flag(db_session, PREFIX, requester, ACTIVE, 10) for _ in range(3)]
    protect(db_session, "production", "staging")
    made = [
        _held(_put(client, requester, f.id, "production", {"rollout_percentage": 20}))
        for f in flags
    ]
    _held(_put(client, requester, flags[0].id, "staging", {"rollout_percentage": 20}))
    h = auth(people["viewer"])
    ids = [str(f.id) for f in flags]

    def listed(**params):
        response = client.get(REQUESTS, params=params, headers=h)
        assert response.status_code == 200, response.text
        body = response.json()
        return [i["id"] for i in body["items"] if i["feature_flag_id"] in ids], body

    newest_first, _ = listed(environment="production", limit=100)
    assert newest_first == [m["id"] for m in reversed(made)]
    one, body = listed(feature_flag_id=ids[1])
    assert (one, body["total"]) == ([made[1]["id"]], 1)
    page, body = listed(feature_flag_id=ids[0], limit=1)
    assert len(page) == 1 and body["total"] == 2 and body["limit"] == 1
    none, body = listed(feature_flag_id=ids[0], status="applied")
    assert (none, body["total"]) == ([], 0)
    for bad in ({"limit": 0}, {"limit": 101}, {"status": "waiting"}):
        assert client.get(REQUESTS, params=bad, headers=h).status_code == 422
    missing = client.get(f"{REQUESTS}/{uuid.uuid4()}", headers=h)
    assert missing.status_code == 404


def test_every_request_route_needs_a_sign_in(client):
    some = uuid.uuid4()
    for method, path in (
        ("GET", REQUESTS),
        ("GET", f"{REQUESTS}/{some}"),
        ("POST", f"{REQUESTS}/{some}/approve"),
        ("POST", f"{REQUESTS}/{some}/reject"),
        ("POST", f"{REQUESTS}/{some}/cancel"),
    ):
        assert client.request(method, path).status_code == 401, (method, path)


def test_the_environments_say_whether_they_require_approval(client, db_session, people):
    h = auth(people["viewer"])
    listed = client.get("/api/v1/environments", headers=h).json()
    assert [(e["key"], e["requires_approval"], e["approver_role"]) for e in listed] == [
        ("production", False, "ADMIN"),
        ("staging", False, "ADMIN"),
        ("development", False, "ADMIN"),
    ]
    protect(db_session, "production", approver_role="DEVELOPER")
    listed = client.get("/api/v1/environments", headers=h).json()
    assert [(e["key"], e["requires_approval"], e["approver_role"]) for e in listed] == [
        ("production", True, "DEVELOPER"),
        ("staging", False, "ADMIN"),
        ("development", False, "ADMIN"),
    ]
    protect(db_session, "production", approver_role="DEVELOPER", on=False)
    production = client.get("/api/v1/environments", headers=h).json()[0]
    assert (production["requires_approval"], production["approver_role"]) == (
        False,
        "DEVELOPER",
    )


# --- a list item's summary, and one request's settings ------------------------------

#: A string every value of :func:`_long_rules` carries.
MARKER = "fa2013q-marker"

#: Every setting unchanged.
UNCHANGED = dict.fromkeys(SETTING_FIELDS)


def _long_rules(at_least=256 * 1024, tag="sent"):
    """Targeting rules at least *at_least* characters long as JSON, every
    value carrying :data:`MARKER` (and *tag*, so two such rule sets differ)."""
    values = [f"{MARKER}-{tag}-{i:06d}@example.com" for i in range(at_least // 30 + 1)]
    made = {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "OR",
                # At most 1000 values in one condition.
                "conditions": [
                    {
                        "attribute": "email",
                        "operator": "in",
                        "value": values[i : i + 1000],
                    }
                    for i in range(0, len(values), 1000)
                ],
            }
        ],
    }
    assert len(json.dumps(made)) >= at_least
    return made


def _summary(**changed):
    """The summary of a change to each of *changed*, given as (before, after)."""
    return {
        **UNCHANGED,
        **{
            name: {"before": before, "after": after}
            for name, (before, after) in changed.items()
        },
    }


def _listed(client, user, flag_id, status="pending"):
    """The list's answer holding *flag_id*'s one request, and that item."""
    response = client.get(
        REQUESTS,
        params={"feature_flag_id": str(flag_id), "status": status},
        headers=auth(user),
    )
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    return response, item


def _one(client, user, request_id):
    response = client.get(f"{REQUESTS}/{request_id}", headers=auth(user))
    assert response.status_code == 200, response.text
    return response.json()


def _changed(summary):
    return {name for name, change in summary.items() if change is not None}


def _same_as_one_read(client, user, item):
    """*item*'s summary is the one-request read's, and names exactly the
    settings ``changed_fields`` finds in that read's ``changes`` and ``base``."""
    one = _one(client, user, item["id"])
    assert item["summary"] == one["summary"], item["id"]
    assert _changed(item["summary"]) == set(
        gate.changed_fields(one["changes"], one["base"], SETTING_FIELDS)
    ), item["id"]
    return one


def test_a_list_item_carries_a_summary_and_one_request_its_settings(
    client, db_session, fresh, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    protect(db_session, "production")
    long_rules = _long_rules()
    held = _held(
        _put(client, requester, flag.id, "production", {"targeting_rules": long_rules})
    )
    expected = _summary(targeting_rules=("none", "set"))
    assert held["summary"] == expected
    listed, item = _listed(client, people["viewer"], flag.id)
    assert "changes" not in item and "base" not in item, sorted(item)
    assert item["summary"] == expected
    assert MARKER not in listed.text
    assert len(listed.content) < 16384, len(listed.content)
    one = _same_as_one_read(client, people["viewer"], item)
    assert one["changes"] == {"targeting_rules": long_rules}
    assert one["base"] == _request(fresh, held["id"]).base
    assert (held["changes"], held["base"]) == (one["changes"], one["base"])


#: name -> (the flag's production settings, the change, the summary)
SUMMARY_CELLS = {
    "rules none to set": (
        {},
        {"targeting_rules": rules("NZ")},
        _summary(targeting_rules=("none", "set")),
    ),
    "rules set to none": (
        {"targeting_rules": rules()},
        {"targeting_rules": None},
        _summary(targeting_rules=("set", "none")),
    ),
    "rules {} are set": (
        {},
        {"targeting_rules": {}},
        _summary(targeting_rules=("none", "set")),
    ),
    "rules with no groups are none": (
        {"targeting_rules": rules()},
        {"targeting_rules": {"logical_operator": "AND", "groups": []}},
        _summary(targeting_rules=("set", "none")),
    ),
    "an empty list is none": (
        {"targeting_rules": rules()},
        {"targeting_rules": []},
        _summary(targeting_rules=("set", "none")),
    ),
    "split set to set": (
        {"split": SPLIT},
        {"split": OTHER_SPLIT},
        _summary(split=("set", "set")),
    ),
    "split none to set": ({}, {"split": SPLIT}, _summary(split=("none", "set"))),
    "rollout": ({}, {"rollout_percentage": 20}, _summary(rollout_percentage=(10, 20))),
    "on to off": ({}, {"is_active": False}, _summary(is_active=(True, False))),
    "a setting sent as it is": (
        {},
        {"rollout_percentage": 10, "is_active": False},
        _summary(is_active=(True, False)),
    ),
    # A change as approval judges one: 1 and 1.0 are different JSON text.
    "a rule value 1 sent as 1.0": (
        {"targeting_rules": _rules_with(1)},
        {"targeting_rules": _rules_with(1.0)},
        _summary(targeting_rules=("set", "set")),
    ),
}


@pytest.mark.parametrize("cell", list(SUMMARY_CELLS))
def test_a_summary_says_what_each_setting_becomes(client, db_session, people, cell):
    stored, change, expected = SUMMARY_CELLS[cell]
    requester = people["requester"]
    flag = make_flag(
        db_session,
        PREFIX,
        requester,
        ACTIVE,
        10,
        stored.get("targeting_rules"),
        value_type="string",
        on_value="on",
        off_value="off",
        split=stored.get("split"),
    )
    file_request(db_session, flag, "production", change, requester)
    _, item = _listed(client, people["admin"], flag.id)
    assert item["summary"] == expected
    _same_as_one_read(client, people["admin"], item)


def test_a_promotion_summarises_only_the_settings_it_changes(
    client, db_session, people
):
    requester = people["requester"]
    flag = _string_flag(db_session, requester, rollout=10, split=SPLIT)
    configure(
        db_session,
        flag,
        "staging",
        is_active=True,
        rollout_percentage=30,
        targeting_rules=rules("NZ"),
        split=SPLIT,
    )
    protect(db_session, "production")
    held = _held(_promote(client, requester, flag.id, "staging", "production"))
    assert set(held["changes"]) == set(SETTING_FIELDS)
    expected = _summary(rollout_percentage=(10, 30), targeting_rules=("set", "set"))
    assert held["summary"] == expected
    _, item = _listed(client, people["admin"], flag.id)
    assert item["summary"] == expected
    _same_as_one_read(client, people["admin"], item)


def test_each_item_of_one_list_summarises_its_own_request(client, db_session, people):
    requester = people["requester"]
    protect(db_session, "production")
    changes = [
        {"rollout_percentage": 20},
        {"is_active": False},
        {"targeting_rules": rules("NZ")},
        # The percentage sent as it is: not in the summary.
        {"rollout_percentage": 10, "is_active": False, "targeting_rules": rules("NZ")},
    ]
    flags = [make_flag(db_session, PREFIX, requester, ACTIVE, 10) for _ in changes]
    for flag, change in zip(flags, changes):
        _held(_put(client, requester, flag.id, "production", change))
    response = client.get(
        REQUESTS,
        params={"environment": "production", "limit": 100},
        headers=auth(people["admin"]),
    )
    assert response.status_code == 200, response.text
    ids = {str(flag.id) for flag in flags}
    items = [i for i in response.json()["items"] if i["feature_flag_id"] in ids]
    assert len(items) == len(changes)
    assert len({json.dumps(i["summary"], sort_keys=True) for i in items}) == len(items)
    for item in items:
        _same_as_one_read(client, people["admin"], item)


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_the_list_never_fetches_a_requests_settings(
    client, db_session, test_db, people, environment
):
    """Fetched by the database driver, not only left out of the answer: every
    row the list's statements return is read here before the route reads it.
    The environment already has long rules, so ``base`` holds them as
    ``changes`` holds the ones sent; production's are the flag row's own."""
    requester = people["requester"]
    stored = _long_rules(tag="stored")
    if environment == "production":
        flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10, stored)
    else:
        flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
        configure(
            db_session, flag, "staging", rollout_percentage=10, targeting_rules=stored
        )
    protect(db_session, environment)
    _held(
        _put(
            client, requester, flag.id, environment, {"targeting_rules": _long_rules()}
        )
    )
    fetched = []

    def fetch(conn, cursor, statement, parameters, context, executemany):
        if cursor.description is None:
            return
        rows = cursor.fetchall()
        if rows:  # psycopg2 refuses to scroll an empty result
            cursor.scroll(0, mode="absolute")
        fetched.extend(repr(row) for row in rows)

    sa_event.listen(test_db, "after_cursor_execute", fetch)
    try:
        listed, item = _listed(client, people["viewer"], flag.id)
    finally:
        sa_event.remove(test_db, "after_cursor_execute", fetch)
    assert item["summary"] == _summary(targeting_rules=("set", "set"))
    assert fetched
    assert [row[:80] for row in fetched if MARKER in row] == []
    assert sum(len(row) for row in fetched) < 64 * 1024


#: name -> (the stored change, the stored ``rollout_percentage``, the summary)
ODD_VALUES = {
    "rollout 20.5": (
        '{"rollout_percentage": 20.5}',
        "10",
        _summary(rollout_percentage=(10, None)),
    ),
    "rollout 1e30": (
        '{"rollout_percentage": 1e30}',
        "10",
        _summary(rollout_percentage=(10, None)),
    ),
    "rollout as text": (
        '{"rollout_percentage": "20"}',
        "10",
        _summary(rollout_percentage=(10, None)),
    ),
    "stored rollout 20.5": (
        '{"rollout_percentage": 30}',
        "20.5",
        _summary(rollout_percentage=(None, 30)),
    ),
    "on as text": ('{"is_active": "yes"}', "10", _summary(is_active=(True, None))),
}


def test_a_stored_value_of_the_wrong_type_is_summarised_as_null(
    client, db_session, people
):
    """Rows written by SQL, not by the API: the list still answers, with
    those values null."""
    requester = people["requester"]
    made = {}
    for name, (change, rollout, _) in ODD_VALUES.items():
        flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
        made[name] = flag
        db_session.execute(
            text(
                f"INSERT INTO {SCHEMA}.flag_approval_requests (id, feature_flag_id, "
                "environment, changes, base, status, requested_by, created_at, "
                "updated_at) VALUES (:id, :flag, 'production', CAST(:changes AS "
                "jsonb), CAST(:base AS jsonb), 'pending', :requester, now(), now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "flag": str(flag.id),
                "changes": change,
                "base": '{"is_active": true, "rollout_percentage": '
                + rollout
                + ', "targeting_rules": null, "split": null}',
                "requester": str(requester.id),
            },
        )
    db_session.commit()
    response = client.get(
        REQUESTS,
        params={"environment": "production", "limit": 100},
        headers=auth(people["admin"]),
    )
    assert response.status_code == 200, response.text
    by_flag = {item["feature_flag_id"]: item for item in response.json()["items"]}
    for name, (_, _, expected) in ODD_VALUES.items():
        item = by_flag[str(made[name].id)]
        assert item["summary"] == expected, name
        assert _one(client, people["admin"], item["id"])["summary"] == expected, name


def test_a_list_item_is_bounded_with_the_longest_text_it_can_hold(
    client, db_session, people
):
    """The longest flag key, two of the longest emails and the longest
    comment, each character one that JSON writes as six bytes."""
    requester, admin = people["requester"], people["admin"]
    for user in (requester, admin):
        user.email = (f"{PREFIX}_{uuid.uuid4().hex[:8]}_" + "x" * 100)[:85] + (
            "@approvals.test"
        )
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    flag.key = (flag.key + "-" + "k" * 100)[:100]
    db_session.commit()
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 20})
    )
    comment = "\u0001" * MAX_COMMENT
    assert _reject(client, admin, held["id"], comment).status_code == 200
    listed, item = _listed(client, admin, flag.id, status="rejected")
    assert item["decision_comment"] == comment
    assert [
        len(item[f]) for f in ("flag_key", "requested_by_email", "decided_by_email")
    ] == [
        100,
        100,
        100,
    ]
    assert len(listed.content) < 16384, len(listed.content)


# --- without the tables -----------------------------------------------------------


_AWAY = ("flag_environment_policies", "flag_approval_requests")


@pytest.mark.parametrize(
    "method, path",
    [
        ("PUT", "env-put"),
        ("POST", "promote"),
        ("GET", "list"),
        ("GET", "one"),
        ("POST", "approve"),
        ("GET", "environments"),
    ],
    ids=lambda v: v,
)
def test_without_the_approval_tables_these_answer_500(
    client, db_session, fresh, people, method, path
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    configure(db_session, flag, "staging", rollout_percentage=40)
    some = uuid.uuid4()
    url, body = {
        "env-put": (
            f"{FLAGS}/{flag.id}/environments/staging",
            {"rollout_percentage": 50},
        ),
        "promote": (
            f"{FLAGS}/{flag.id}/environments/production/promote",
            {"from": "staging"},
        ),
        "list": (REQUESTS, None),
        "one": (f"{REQUESTS}/{some}", None),
        "approve": (f"{REQUESTS}/{some}/approve", None),
        "environments": ("/api/v1/environments", None),
    }[path]
    db_session.rollback()
    for name in _AWAY:
        db_session.execute(text(f"ALTER TABLE {SCHEMA}.{name} RENAME TO {name}_away"))
    db_session.commit()
    try:
        response = client.request(method, url, json=body, headers=auth(requester))
    finally:
        db_session.rollback()
        for name in _AWAY:
            db_session.execute(
                text(f"ALTER TABLE {SCHEMA}.{name}_away RENAME TO {name}")
            )
        db_session.commit()
    assert response.status_code == 500, (path, response.status_code, response.text)
    stored = _stored(fresh, flag.id)
    assert stored.rollout_percentage == 10


# --- saved with its entries, and read at once ----------------------------------


_REFUSE = f"{SCHEMA}.fa2013q_refuse"


@pytest.fixture
def refuse_audit_inserts(db_session):
    """Every insert into ``audit_logs`` raises, until the test ends."""
    made = []

    def install():
        db_session.rollback()
        db_session.execute(
            text(
                f"CREATE OR REPLACE FUNCTION {_REFUSE}() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'refused'; END $$"
            )
        )
        db_session.execute(
            text(
                f"CREATE TRIGGER fa2013q_refuse BEFORE INSERT ON {SCHEMA}.audit_logs "
                f"FOR EACH ROW EXECUTE FUNCTION {_REFUSE}()"
            )
        )
        db_session.commit()
        made.append(True)

    def lift():
        db_session.rollback()
        db_session.execute(
            text(f"DROP TRIGGER IF EXISTS fa2013q_refuse ON {SCHEMA}.audit_logs")
        )
        db_session.execute(text(f"DROP FUNCTION IF EXISTS {_REFUSE}()"))
        db_session.commit()
        made.clear()

    try:
        yield install, lift
    finally:
        if made:
            lift()


@pytest.mark.regression
@pytest.mark.parametrize("environment", ["production", "staging"])
def test_an_approval_whose_entry_is_refused_applies_nothing(
    client, db_session, fresh, people, refuse_audit_inserts, environment
):
    """The change, its entries and the approval's are saved together: with
    the entries refused the approval answers 500, nothing is applied and the
    request stays pending; once the refusal is lifted the same approval applies
    it."""
    install, lift = refuse_audit_inserts
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 10)
    configure(db_session, flag, "staging", rollout_percentage=10)
    protect(db_session, environment)
    held = _held(
        _put(client, requester, flag.id, environment, {"rollout_percentage": 30})
    )
    before = len(_entries(fresh, flag.id))
    install()
    response = _approve(client, people["admin"], held["id"])
    assert response.status_code == 500, response.text
    session = fresh()
    try:
        stored = session.get(FeatureFlag, flag.id)
        side = (
            session.query(FlagEnvironmentSetting)
            .filter(
                FlagEnvironmentSetting.feature_flag_id == flag.id,
                FlagEnvironmentSetting.environment == "staging",
            )
            .one()
        )
        assert (stored.rollout_percentage, side.rollout_percentage) == (10, 10), (
            "change applied with no audit entry"
        )
    finally:
        session.close()
    assert _request(fresh, held["id"]).status == "pending"
    assert len(_entries(fresh, flag.id)) == before
    lift()
    again = _approve(client, people["admin"], held["id"])
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "applied"


def test_the_flag_detail_and_list_show_an_approved_change_at_once(
    client, db_session, people
):
    requester = people["requester"]
    flag = make_flag(db_session, PREFIX, requester, ACTIVE, 50)
    protect(db_session, "production")
    held = _held(
        _put(client, requester, flag.id, "production", {"rollout_percentage": 70})
    )
    h = auth(people["viewer"])
    assert (
        client.get(f"{FLAGS}/{flag.id}", headers=h).json()["rollout_percentage"] == 50
    )
    approved = _approve(client, people["admin"], held["id"])
    assert approved.status_code == 200, approved.text
    detail = client.get(f"{FLAGS}/{flag.id}", headers=h).json()
    listing = client.get(f"{FLAGS}/", params={"search": flag.key}, headers=h).json()
    assert detail["rollout_percentage"] == 70
    assert [(i["id"], i["rollout_percentage"]) for i in listing["items"]] == [
        (str(flag.id), 70)
    ]
