"""Managing alert hooks: ``/api/v1/safety/alert-hooks`` (#2217).

Superuser only, through the real routes on PostgreSQL:

* create answers 201 with the token once, ``url_path``, ``covered_flags``
  and ``automatic_rollbacks_enabled``; no answer after it, and no audit entry,
  holds the token or its digest;
* flags given by key are stored by id: an unknown key, no key and no tag, or a
  non-production environment is refused (422), a taken name is 409, and a
  renamed flag stays covered; matching is by the exact key (by tag:
  ``test_alert_hook_tags.py``);
* ``PATCH`` changes only the fields sent and never the environment;
  ``DELETE`` makes the URL answer 401;
* every create, change and delete writes its ``alert_hook_*`` entry;
* a signed-in user who is not a superuser is refused on every route (403),
  whatever the role.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.core.logger import failure_detail
from backend.app.main import app
from backend.app.models.user import UserRole
from backend.app.schemas.alert_hook import AlertHookCreate, AlertHookUpdate
from backend.app.services import alert_hook_service
from backend.tests.integration.alert_hook_world import (
    HOOKS,
    P,
    alert,
    auth,
    cleanup,
    client,
    create_hook,
    entries,
    fresh,
    hook_row,
    local_auth,
    make_flag,
    make_user,
    send,
    sent,
    state,
    superuser,
    switch,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _body(flags, **extra):
    return {
        "name": f"{P} hook {uuid.uuid4().hex[:8]}",
        "flag_keys": [flag.key for flag in flags],
        **extra,
    }


def test_create_answers_the_token_once(client, fresh, db_session, superuser, switch):
    a = make_flag(db_session)
    b = make_flag(db_session)
    body = _body([b, a], rollback_percentage=25)
    response = client.post(HOOKS, json=body, headers=auth(superuser))
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    created = response.json()
    token = created["token"]
    assert token.startswith("cvah_") and len(token) == 48
    assert created["url_path"] == f"/api/v1/safety/alerts/{created['id']}"
    assert created["covered_flags"] == sorted(
        [{"id": str(a.id), "key": a.key}, {"id": str(b.id), "key": b.key}],
        key=lambda flag: flag["key"],
    )
    assert created["automatic_rollbacks_enabled"] is True
    assert created["environment"] == "production"
    assert created["rollback_percentage"] == 25
    assert created["is_active"] is True
    assert created["last_result"] is None and created["last_received_at"] is None
    assert "token_hash" not in created

    stored = hook_row(fresh, created["id"]).token_hash
    assert stored == hashlib.sha256(token.encode()).hexdigest()
    one = client.get(f"{HOOKS}/{created['id']}", headers=auth(superuser))
    listed = client.get(HOOKS, headers=auth(superuser))
    assert one.status_code == listed.status_code == 200
    assert one.json() == {k: v for k, v in created.items() if k != "token"}
    assert created["id"] in [hook["id"] for hook in listed.json()]
    for text in (one.text, listed.text):
        assert token not in text and stored not in text
        assert "token" not in json.loads(one.text)

    (entry,) = entries(fresh, created["id"])
    assert entry.action_type == "alert_hook_create"
    assert entry.entity_type == "alert_hook"
    assert entry.user_id == superuser.id
    assert json.loads(entry.new_value) == {
        "name": body["name"],
        "environment": "production",
        "flag_ids": [str(b.id), str(a.id)],
        "tags": [],
        "rollback_percentage": 25,
        "is_active": True,
    }
    for column in (entry.old_value, entry.new_value, entry.reason, entry.entity_name):
        assert token not in (column or "") and stored not in (column or "")


def test_the_switch_shows_on_the_hook(client, db_session, superuser, switch):
    switch(False)
    created = create_hook(client, superuser, [make_flag(db_session)])
    assert created["automatic_rollbacks_enabled"] is False


@pytest.mark.parametrize(
    "change, message",
    [
        (
            {"flag_keys": []},
            "An alert hook covers at least one flag: give flag_keys, tags or both.",
        ),
        (
            {"environment": "staging"},
            "An alert hook acts in production only, where a rollback changes a "
            "flag's settings.",
        ),
        (
            {"environment": "development"},
            "An alert hook acts in production only, where a rollback changes a "
            "flag's settings.",
        ),
        (
            {"name": "a <b>"},
            "name must not contain a control character or any of < > &.",
        ),
        (
            {"name": "a & b"},
            "name must not contain a control character or any of < > &.",
        ),
        (
            {"name": "a\tb"},
            "name must not contain a control character or any of < > &.",
        ),
    ],
)
def test_create_refusals_say_why(client, db_session, superuser, change, message):
    body = {**_body([make_flag(db_session)]), **change}
    response = client.post(HOOKS, json=body, headers=auth(superuser))
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["msg"] == message


@pytest.mark.parametrize(
    "change",
    [
        {"tags": "checkout"},
        {"token": "chosen"},
        {"recent_alert_ids": []},
        {"name": ""},
        {"name": "x" * 101},
        {"rollback_percentage": 101},
        {"rollback_percentage": "10"},
        {"is_active": "yes"},
        {"flag_keys": "one"},
    ],
    ids=lambda c: json.dumps(c)[:30],
)
def test_create_refuses_a_body_not_in_the_form(client, db_session, superuser, change):
    body = {**_body([make_flag(db_session)]), **change}
    response = client.post(HOOKS, json=body, headers=auth(superuser))
    assert response.status_code == 422, response.text


def test_an_unknown_key_is_named(client, db_session, superuser):
    flag = make_flag(db_session)
    missing = f"{P}-missing"
    body = {"name": f"{P} hook", "flag_keys": [flag.key, missing]}
    response = client.post(HOOKS, json=body, headers=auth(superuser))
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "type": "value_error",
            "loc": ["body", "flag_keys", 1],
            "msg": f"No flag has the key '{missing}'.",
        }
    ]


def test_keys_match_exactly(client, db_session, superuser):
    base = f"{P}-{uuid.uuid4().hex[:6]}"
    a = make_flag(db_session, key=base)
    b = make_flag(db_session, key=f"{base}-b")
    make_flag(db_session, key=f"{base}-v2")
    make_flag(db_session, key=f"{base}x")
    created = create_hook(client, superuser, [a, b])
    assert {flag["key"] for flag in created["covered_flags"]} == {a.key, b.key}


def test_a_taken_name_is_409(client, db_session, superuser):
    first = create_hook(client, superuser, [make_flag(db_session)])
    body = {**_body([make_flag(db_session)]), "name": first["name"]}
    response = client.post(HOOKS, json=body, headers=auth(superuser))
    assert response.status_code == 409
    assert response.json() == {
        "detail": f"An alert hook named '{first['name']}' already exists."
    }
    second = create_hook(client, superuser, [make_flag(db_session)])
    taken = client.patch(
        f"{HOOKS}/{second['id']}", json={"name": first["name"]}, headers=auth(superuser)
    )
    assert taken.status_code == 409


def test_patch_changes_only_what_is_sent(client, fresh, db_session, superuser):
    a = make_flag(db_session)
    b = make_flag(db_session)
    created = create_hook(client, superuser, [a], percentage=10)
    path = f"{HOOKS}/{created['id']}"
    response = client.patch(
        path,
        json={"flag_keys": [b.key], "rollback_percentage": 0, "is_active": False},
        headers=auth(superuser),
    )
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed["covered_flags"] == [{"id": str(b.id), "key": b.key}]
    assert changed["rollback_percentage"] == 0
    assert changed["is_active"] is False
    assert changed["name"] == created["name"]
    assert (
        hook_row(fresh, created["id"]).token_hash
        == hashlib.sha256(created["token"].encode()).hexdigest()
    )

    update = [
        e for e in entries(fresh, created["id"]) if e.action_type != "alert_hook_create"
    ]
    assert [e.action_type for e in update] == ["alert_hook_update"]
    old, new = json.loads(update[0].old_value), json.loads(update[0].new_value)
    assert old == {
        "flag_ids": [str(a.id)],
        "rollback_percentage": 10,
        "is_active": True,
    }
    assert new == {
        "flag_ids": [str(b.id)],
        "rollback_percentage": 0,
        "is_active": False,
    }

    for refused in (
        {"environment": "production"},
        {"environment": "staging"},
        {"name": None},
        {"flag_keys": None},
        {"flag_keys": []},
        {"flag_keys": [f"{P}-missing"]},
    ):
        response = client.patch(path, json=refused, headers=auth(superuser))
        assert response.status_code == 422, (refused, response.text)
    assert len(entries(fresh, created["id"])) == 2


def test_a_renamed_flag_stays_covered(client, db_session, superuser):
    flag = make_flag(db_session)
    created = create_hook(client, superuser, [flag])
    flag.key = f"{flag.key}-renamed"
    db_session.commit()
    one = client.get(f"{HOOKS}/{created['id']}", headers=auth(superuser)).json()
    assert one["covered_flags"] == [{"id": str(flag.id), "key": flag.key}]


def test_delete_ends_the_hook(client, fresh, db_session, superuser, switch):
    flag = make_flag(db_session)
    created = create_hook(client, superuser, [flag])
    path = f"{HOOKS}/{created['id']}"
    response = client.delete(path, headers=auth(superuser))
    assert response.status_code == 204
    assert hook_row(fresh, created["id"]) is None
    assert client.get(path, headers=auth(superuser)).status_code == 404
    assert (
        client.patch(
            path, json={"is_active": False}, headers=auth(superuser)
        ).status_code
        == 404
    )
    assert client.delete(path, headers=auth(superuser)).status_code == 404
    assert send(client, created, alert()).status_code == 401
    assert state(fresh, [flag.id]).flags == (("active", 50),)
    deleted = [
        e for e in entries(fresh, created["id"]) if e.action_type == "alert_hook_delete"
    ]
    assert len(deleted) == 1
    assert json.loads(deleted[0].old_value)["name"] == created["name"]
    assert deleted[0].new_value is None


def test_an_unknown_or_malformed_id(client, superuser):
    unknown = f"{HOOKS}/{uuid.uuid4()}"
    assert client.get(unknown, headers=auth(superuser)).status_code == 404
    assert client.get(f"{HOOKS}/not-an-id", headers=auth(superuser)).status_code == 422


@pytest.mark.parametrize(
    "role, superuser_flag",
    [
        (UserRole.ADMIN, False),
        (UserRole.DEVELOPER, False),
        (UserRole.ANALYST, False),
        (UserRole.VIEWER, False),
    ],
)
def test_only_a_superuser_manages_hooks(
    client, fresh, db_session, superuser, role, superuser_flag
):
    flag = make_flag(db_session)
    existing = create_hook(client, superuser, [flag])
    caller = make_user(db_session, role, superuser=superuser_flag)
    h = auth(caller)
    path = f"{HOOKS}/{existing['id']}"
    answers = {
        "create": client.post(HOOKS, json=_body([flag]), headers=h),
        "list": client.get(HOOKS, headers=h),
        "get": client.get(path, headers=h),
        "patch": client.patch(path, json={"is_active": False}, headers=h),
        "delete": client.delete(path, headers=h),
    }
    assert {k: r.status_code for k, r in answers.items()} == dict.fromkeys(answers, 403)
    assert hook_row(fresh, existing["id"]).is_active is True
    assert [e.action_type for e in entries(fresh, existing["id"])] == [
        "alert_hook_create"
    ]


def test_signed_out_callers_are_refused(client):
    assert client.get(HOOKS).status_code == 401
    assert client.post(HOOKS, json={}).status_code == 401


def _logged(caplog) -> str:
    return caplog.text + "\n".join(str(r.__dict__) for r in caplog.records)


@pytest.mark.regression
def test_a_create_the_database_refuses_answers_500_in_fixed_words(
    client, fresh, db_session, superuser, caplog, monkeypatch
):
    """A row the table's check refuses: 500 with the fixed sentence and one
    log line giving the error's type, and the row's value in neither."""
    flag = make_flag(db_session)
    refused = f"refused-{uuid.uuid4().hex}"
    monkeypatch.setattr(alert_hook_service, "hash_token", lambda _token: refused)
    caplog.set_level(logging.DEBUG)
    body = _body([flag])
    raising = TestClient(app, raise_server_exceptions=True)
    try:
        response = raising.post(HOOKS, json=body, headers=auth(superuser))
    except Exception as escaped:
        # What the server does with an error that leaves the application.
        logging.getLogger("uvicorn.error").error(
            "Exception in ASGI application", exc_info=escaped
        )
        response = None
    logged = _logged(caplog)
    assert refused not in logged
    assert response is not None, "the error left the application"
    assert response.status_code == 500, response.text
    request_id = response.headers["x-request-id"]
    assert response.json() == {
        "detail": f"Could not save the alert hook (request ID: {request_id})."
    }
    assert refused not in response.text + str(response.headers)
    assert [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("Alert hook write failed")
    ] == ["Alert hook write failed (IntegrityError, SQLSTATE 23514)"]
    assert not any(r.exc_info for r in caplog.records)
    assert not [
        h
        for h in client.get(HOOKS, headers=auth(superuser)).json()
        if h["name"] == body["name"]
    ]


@pytest.mark.regression
def test_a_change_the_database_refuses_is_the_same_500(
    client, fresh, db_session, superuser, caplog
):
    """The same for a change, given to the service past the request model: a
    percentage the table's check refuses."""
    flag = make_flag(db_session)
    created = create_hook(client, superuser, [flag])
    stored = hook_row(fresh, created["id"]).token_hash
    caplog.set_level(logging.DEBUG)
    session = fresh()
    try:
        with pytest.raises(HTTPException) as refusal:
            alert_hook_service.update_hook(
                session,
                uuid.UUID(created["id"]),
                AlertHookUpdate.model_construct(rollback_percentage=101),
                superuser,
            )
    finally:
        session.close()
    assert refusal.value.status_code == 500
    assert refusal.value.detail == failure_detail(alert_hook_service.WRITE_FAILED)
    assert stored not in _logged(caplog)
    assert not any(r.exc_info for r in caplog.records)
    assert hook_row(fresh, created["id"]).rollback_percentage == 10


@pytest.mark.regression
def test_a_refused_create_whose_rollback_fails_is_the_same_500(
    fresh, db_session, superuser, caplog, monkeypatch
):
    """The same when rolling the refused create back fails too: one more log
    line, giving both errors' types."""
    flag = make_flag(db_session)
    refused = f"refused-{uuid.uuid4().hex}"
    monkeypatch.setattr(alert_hook_service, "hash_token", lambda _token: refused)
    caplog.set_level(logging.DEBUG)
    session = fresh()
    roll_back = session.rollback

    def fail_once():
        session.rollback = roll_back
        raise RuntimeError("rollback failed")

    session.rollback = fail_once
    try:
        with pytest.raises(HTTPException) as refusal:
            alert_hook_service.create_hook(
                session, AlertHookCreate(**_body([flag])), superuser
            )
    finally:
        session.rollback = roll_back
        session.close()
    assert refusal.value.status_code == 500
    assert refusal.value.detail == failure_detail(alert_hook_service.WRITE_FAILED)
    logged = _logged(caplog)
    assert refused not in refusal.value.detail and refused not in logged
    assert [
        r.getMessage()
        for r in caplog.records
        if r.name == alert_hook_service.logger.name
    ] == [
        "Rolling back an alert hook change failed "
        "(RuntimeError from IntegrityError, SQLSTATE 23514)",
        "Alert hook write failed (IntegrityError, SQLSTATE 23514)",
    ]
    assert not any(r.exc_info for r in caplog.records)
