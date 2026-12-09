"""The alert hook receiver, ``POST /api/v1/safety/alerts/{hook_id}`` (#2217).

Through the real application on PostgreSQL, with hooks created through their
own route (so every token is made at run time) and Slack and the webhook
recorded:

* a ``triggered`` alert rolls each covered flag back through the safety
  rollback (0% turns it off, 1-100 lowers it), pauses its active rollout
  schedules, writes one record and one audit entry naming the hook, and sends
  one Slack message per flag rolled back; a flag with nothing to lower has its
  active schedules paused;
* a copy of an alert the hook acted on changes nothing, even after a person
  turns the flag back on;
* every refusal of the token answers the same 401 and changes nothing;
* ``resolved``, an inactive hook, a hook whose flags were deleted, and
  automatic rollbacks switched off each answer 200 with their own outcome;
* the body is refused (422) for anything but its three fields, and ``title``
  is never refused for what it says and never leaves ``last_result``;
* with the rate limiter on, requests to other hook ids, and requests to the
  hook's own path without its token, do not spend the real hook's budget,
  and its own token is still limited; a failure inside the receiver logs no
  token.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.core.alert_hook_tokens import generate_token
from backend.app.main import app
from backend.app.middleware.rate_limiter import (
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
)
from backend.app.models.api_key import APIKey
from backend.app.models.user import UserRole
from backend.app.services import alert_hook_service
from backend.tests.integration.alert_hook_world import (
    NOT_RECOGNISED,
    TOKEN_HEADER,
    V1,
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
    make_schedule,
    make_user,
    records,
    refusals_match,
    send,
    sent,
    state,
    superuser,
    switch,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _flags_and_hook(client, db_session, superuser, *, percentage=10):
    """Flag A at 50% and flag B at 5%, each with an active schedule, under one
    hook at *percentage*."""
    a = make_flag(db_session, percentage=50)
    b = make_flag(db_session, percentage=5)
    schedule_a, _ = make_schedule(db_session, a)
    schedule_b, _ = make_schedule(db_session, b)
    hook = create_hook(client, superuser, [a, b], percentage=percentage)
    return a, b, schedule_a, schedule_b, hook


# --- one alert, its whole effect --------------------------------------------------


@pytest.mark.parametrize("percentage", [0, 10])
def test_an_alert_rolls_back_and_pauses_each_covered_flag(
    client, fresh, db_session, superuser, switch, sent, percentage
):
    a, b, schedule_a, schedule_b, hook = _flags_and_hook(
        client, db_session, superuser, percentage=percentage
    )
    body = alert(title="Checkout errors above 2%")
    response = send(client, hook, body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["outcome"] == "acted"
    by_key = {flag["key"]: flag for flag in answer["flags"]}
    assert by_key[a.key]["outcome"] == "rolled_back"
    assert by_key[a.key]["paused_schedules"] == [str(schedule_a.id)]

    reason = f"Alert {body['alert_id']} from alert hook '{hook['name']}'"
    after = state(fresh, [a.id])
    if percentage == 0:
        assert after.flags == (("inactive", 0),)
    else:
        assert after.flags == (("active", 10),)
    assert after.schedules == ("paused",)
    (record,) = records(fresh, a.id)
    assert record.trigger_type == "alert_hook"
    assert record.trigger_reason == reason
    assert record.target_percentage == percentage
    (entry,) = entries(fresh, a.id)
    assert entry.action_type == "safety_rollback"
    assert entry.user_email == "system:alert-hook"
    assert entry.user_id is None
    assert entry.reason == reason

    if percentage == 0:
        # B is at 5%: a rollback to 0 turns it off too.
        assert by_key[b.key]["outcome"] == "rolled_back"
    else:
        # B is already at or below 10%: nothing to lower, its schedule paused.
        assert by_key[b.key] == {
            "key": b.key,
            "outcome": "paused",
            "paused_schedules": [str(schedule_b.id)],
        }
        assert state(fresh, [b.id]).flags == (("active", 5),)
        assert records(fresh, b.id) == []
        (pause_entry,) = entries(fresh, b.id)
        assert pause_entry.action_type == "feature_flag_update"
        assert pause_entry.user_email == "system:alert-hook"
        assert pause_entry.reason == f"rollout schedule paused: {reason}"
    assert state(fresh, [b.id]).schedules == ("paused",)

    rolled_back = [k for k, v in by_key.items() if v["outcome"] == "rolled_back"]
    assert len(sent.slack) == len(rolled_back)
    assert sorted(m["text"] for m in sent.slack) == sorted(
        f"Safety Rollback: '{key}' rolled back. Reason: {reason}" for key in rolled_back
    )
    assert len(sent.webhook) == len(rolled_back)
    assert all(event["event_type"] == "safety_rollback" for event in sent.webhook)

    row = hook_row(fresh, hook["id"])
    assert row.recent_alert_ids == [body["alert_id"]]
    assert row.last_result["outcome"] == "acted"
    assert row.last_result["title"] == "Checkout errors above 2%"
    # The title reaches the hook's last result and nothing else.
    for text in [m["text"] for m in sent.slack] + [
        e.reason or "" for e in entries(fresh, a.id) + entries(fresh, b.id)
    ]:
        assert "Checkout errors" not in text


def test_the_hook_is_named_by_its_name_in_what_a_rollback_leaves(
    client, fresh, db_session, superuser, switch, sent
):
    """The reason names the hook by its name, which is unique; the hook's id
    is in no rollback record, entry reason, Slack message or webhook event."""
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser, percentage=0)
    assert send(client, hook, alert()).status_code == 200
    texts = [json.dumps(m, default=str) for m in sent.slack + sent.webhook]
    texts += [r.trigger_reason for flag in (a, b) for r in records(fresh, flag.id)]
    texts += [e.reason or "" for flag in (a, b) for e in entries(fresh, flag.id)]
    assert len(texts) == 2 + 2 + 2 + 2
    assert all(hook["name"] in text for text in texts)
    assert not [text for text in texts if hook["id"] in text]


# --- copies ---------------------------------------------------------------------


def test_a_copy_changes_nothing_even_after_the_flag_is_turned_back_on(
    client, fresh, db_session, superuser, switch, sent
):
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser)
    body = alert()
    assert send(client, hook, body).status_code == 200
    once = state(fresh, [a.id, b.id])
    slack_once = len(sent.slack)

    copy = send(client, hook, body)
    assert copy.status_code == 200
    assert copy.json() == {
        "outcome": "duplicate",
        "message": (
            f"Alert '{body['alert_id']}' was already received by this hook; "
            "nothing changed."
        ),
        "flags": [],
    }
    assert state(fresh, [a.id, b.id]) == once
    assert len(sent.slack) == slack_once

    # A person turns A back on at 50%; a third copy still changes nothing.
    session = fresh()
    try:
        row = session.get(type(a), a.id)
        row.rollout_percentage = 50
        session.commit()
    finally:
        session.close()
    assert send(client, hook, body).json()["outcome"] == "duplicate"
    assert state(fresh, [a.id]).flags == (("active", 50),)
    assert len(records(fresh, a.id)) == 1
    assert len(sent.slack) == slack_once

    # A new alert acts again.
    assert send(client, hook, alert()).json()["outcome"] == "acted"
    assert state(fresh, [a.id]).flags == (("active", 10),)


# --- refusals -------------------------------------------------------------------


def test_no_token_or_a_wrong_one_changes_nothing(
    client, fresh, db_session, superuser, switch, sent
):
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser)
    before = state(fresh, [a.id, b.id])
    other = create_hook(client, superuser, [make_flag(db_session)])
    wrong = other["token"]
    answers = [
        client.post(hook["url_path"], json=alert()),
        send(client, hook, alert(), token=""),
        send(client, hook, alert(), token=wrong),
        send(client, hook, alert(), token=hook["token"] + "x"),
        send(client, hook, alert(), token="x" * 300),
    ]
    for response in answers:
        assert response.status_code == 401, response.text
        refusals_match(answers[0], response)
    assert state(fresh, [a.id, b.id]) == before
    assert sent.slack == [] and sent.webhook == []
    assert hook_row(fresh, hook["id"]).last_result is None


def test_every_refusal_answers_alike(
    client, fresh, db_session, superuser, switch, sent, caplog
):
    # The test client's own request lines stay out of the test log.
    for name in ("httpx", "httpx2"):
        caplog.set_level(logging.WARNING, logger=name)
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser)
    other = create_hook(client, superuser, [make_flag(db_session)])
    developer = make_user(db_session, UserRole.DEVELOPER)
    key = client.post(
        f"{V1}/api-keys", json={"name": f"{P} key"}, headers=auth(developer)
    )
    assert key.status_code == 201, key.text
    before = state(fresh, [a.id, b.id])
    token = hook["token"]
    path = hook["url_path"]
    answers = {
        "another hook's token": send(client, hook, alert(), token=other["token"]),
        "this token at another hook": send(client, other, alert(), token=token),
        "an unknown id": client.post(
            f"{V1}/safety/alerts/{uuid.uuid4()}",
            json=alert(),
            headers={TOKEN_HEADER: token},
        ),
        "a malformed id": client.post(
            f"{V1}/safety/alerts/not-an-id", json=alert(), headers={TOKEN_HEADER: token}
        ),
        "the token in the query": client.post(f"{path}?token={token}", json=alert()),
        "the token as a bearer": client.post(
            path, json=alert(), headers={"Authorization": f"Bearer {token}"}
        ),
        "the token as basic": client.post(path, json=alert(), auth=("alert", token)),
        "a signed-in superuser": client.post(
            path, json=alert(), headers=auth(superuser)
        ),
        "a non-ASCII header": client.post(
            path,
            content=json.dumps(alert()).encode(),
            headers=[
                (b"content-type", b"application/json"),
                (TOKEN_HEADER.lower().encode(), "café-token".encode("latin-1")),
            ],
        ),
    }
    answers["an API key"] = client.post(
        path, json=alert(), headers={"X-API-Key": key.json()["key"]}
    )
    first = answers["an unknown id"]
    for label, response in answers.items():
        assert response.status_code == 401, (label, response.status_code)
        refusals_match(first, response)
    assert state(fresh, [a.id, b.id]) == before
    assert sent.slack == []
    _clean_key(fresh, developer)


def _clean_key(fresh, user):
    session = fresh()
    try:
        session.query(APIKey).filter(APIKey.user_id == user.id).delete()
        session.commit()
    finally:
        session.close()


@pytest.mark.parametrize(
    "spell",
    [
        str.upper,
        lambda i: i.replace("-", ""),
        lambda i: "{" + i + "}",
        lambda i: "urn:uuid:" + i,
    ],
    ids=["upper case", "no hyphens", "braces", "urn"],
)
def test_only_the_url_paths_spelling_of_the_id_is_accepted(
    client, fresh, db_session, superuser, switch, sent, spell
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    unknown = client.post(
        f"{V1}/safety/alerts/{uuid.uuid4()}",
        json=alert(),
        headers={TOKEN_HEADER: hook["token"]},
    )
    respelt = client.post(
        f"{V1}/safety/alerts/{spell(hook['id'])}",
        json=alert(),
        headers={TOKEN_HEADER: hook["token"]},
    )
    refusals_match(unknown, respelt)
    assert state(fresh, [flag.id]).flags == (("active", 50),)
    assert hook_row(fresh, hook["id"]).last_result is None
    assert send(client, hook, alert()).status_code == 200


def test_a_deleted_hook_answers_like_an_unknown_one(
    client, fresh, db_session, superuser, switch
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    unknown = client.post(
        f"{V1}/safety/alerts/{uuid.uuid4()}",
        json=alert(),
        headers={TOKEN_HEADER: hook["token"]},
    )
    deleted = client.delete(
        f"{V1}/safety/alert-hooks/{hook['id']}", headers=auth(superuser)
    )
    assert deleted.status_code == 204
    refusals_match(unknown, send(client, hook, alert()))
    assert state(fresh, [flag.id]).flags == (("active", 50),)


def test_only_the_digest_is_stored(client, fresh, db_session, superuser):
    hook = create_hook(client, superuser, [make_flag(db_session)])
    token = hook["token"]
    assert token.startswith("cvah_") and len(token) == 48
    stored = hook_row(fresh, hook["id"]).token_hash
    assert re.fullmatch(r"[0-9a-f]{64}", stored)
    assert stored == hashlib.sha256(token.encode()).hexdigest()


def test_a_deactivated_creator_leaves_the_hook_working(
    client, fresh, db_session, switch, sent
):
    creator = make_user(db_session, UserRole.ADMIN, superuser=True)
    flag = make_flag(db_session)
    hook = create_hook(client, creator, [flag])
    creator.is_active = False
    db_session.commit()
    assert send(client, hook, alert()).json()["outcome"] == "acted"
    assert state(fresh, [flag.id]).flags == (("active", 10),)


# --- what else an alert can be --------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"alert_id": "a1", "status": "warn"},
        {"alert_id": "a1", "status": "no_data"},
        {"alert_id": "a1", "status": "TRIGGERED"},
        {"alert_id": "a1", "status": ""},
        {"alert_id": "a1"},
        {"status": "triggered"},
        {"alert_id": "", "status": "triggered"},
        {"alert_id": "a" * 129, "status": "triggered"},
        {"alert_id": "a 1", "status": "triggered"},
        {"alert_id": "a1", "status": "triggered", "environment": "production"},
        {"alert_id": "a1", "status": "triggered", "tags": ["checkout"]},
        {"alert_id": "a1", "status": "triggered", "flag_keys": ["x"]},
        {"alert_id": "a1", "status": "triggered", "rollback_percentage": 100},
        ["a1"],
    ],
    ids=lambda b: json.dumps(b)[:40],
)
def test_a_body_not_in_the_form_is_refused_and_changes_nothing(
    client, fresh, db_session, superuser, switch, sent, body
):
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser)
    before = state(fresh, [a.id, b.id])
    response = send(client, hook, body)
    assert response.status_code == 422, response.text
    assert state(fresh, [a.id, b.id]) == before
    assert hook_row(fresh, hook["id"]).last_result is None
    assert sent.slack == []


def test_the_status_and_alert_id_refusals_say_what_is_accepted(
    client, db_session, superuser, switch
):
    hook = create_hook(client, superuser, [make_flag(db_session)])
    status = send(client, hook, {"alert_id": "a1", "status": "warn"}).json()
    assert status["detail"][0]["msg"] == "status must be triggered or resolved."
    alert_id = send(client, hook, {"alert_id": "a 1", "status": "triggered"}).json()
    assert alert_id["detail"][0]["msg"] == (
        "alert_id is required: up to 128 characters, the same for every copy of "
        "one alert."
    )


@pytest.mark.regression
def test_a_non_finite_number_is_refused_before_the_token_is_read(
    client, fresh, db_session, superuser, switch
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    for body in (
        b'{"alert_id": "a1", "status": "triggered", "title": NaN}',
        b'{"alert_id": "a1", "status": "triggered", "title": 1e400}',
    ):
        response = client.post(
            hook["url_path"],
            content=body,
            headers={TOKEN_HEADER: hook["token"], "Content-Type": "application/json"},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["type"] == "finite_number"
    no_token = client.post(
        hook["url_path"],
        content=b'{"x": NaN}',
        headers={"Content-Type": "application/json"},
    )
    assert no_token.status_code == 422
    assert state(fresh, [flag.id]).flags == (("active", 50),)


@pytest.mark.parametrize(
    "title, kept",
    [
        ("Checkout\u0000Errors", "CheckoutErrors"),
        ("Checkout\ud800Errors", "CheckoutErrors"),
        ("Checkout\nErrors\x07", "CheckoutErrors"),
        ("<!channel> Checkout & Errors", "<!channel> Checkout & Errors"),
        ("Checkout" + "x" * 500, "Checkout" + "x" * 192),
        (17, None),
    ],
    ids=["nul", "lone-surrogate", "controls", "markup", "long", "not-text"],
)
def test_a_title_is_never_refused_and_kept_only_in_the_last_result(
    client, fresh, db_session, superuser, switch, sent, title, kept, caplog
):
    caplog.set_level(logging.DEBUG)
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    body = json.dumps(alert(title=title), ensure_ascii=True).encode()
    response = client.post(
        hook["url_path"],
        content=body,
        headers={TOKEN_HEADER: hook["token"], "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert hook_row(fresh, hook["id"]).last_result["title"] == kept
    texts = [m["text"] for m in sent.slack] + [
        json.dumps(e.__dict__, default=str) for e in entries(fresh, flag.id)
    ]
    if kept:
        assert not any(kept in text for text in texts)
        # Nor in a log line, at any level.
        assert kept not in caplog.text


def test_a_resolved_alert_changes_nothing_but_the_last_result(
    client, fresh, db_session, superuser, switch, sent
):
    a, b, _sa, _sb, hook = _flags_and_hook(client, db_session, superuser)
    before = state(fresh, [a.id, b.id])
    body = alert(status="resolved")
    response = send(client, hook, body)
    assert response.status_code == 200
    assert response.json()["outcome"] == "resolved"
    assert response.json()["flags"] == []
    assert state(fresh, [a.id, b.id]) == before
    row = hook_row(fresh, hook["id"])
    assert row.last_result["outcome"] == "resolved"
    assert row.last_received_at is not None
    assert row.recent_alert_ids == []
    assert sent.slack == []


def test_an_inactive_hook_checks_everything_and_changes_nothing(
    client, fresh, db_session, superuser, switch, sent
):
    a = make_flag(db_session)
    make_schedule(db_session, a)
    hook = create_hook(client, superuser, [a], active=False)
    before = state(fresh, [a.id])
    assert send(client, hook, alert(), token="wrong").status_code == 401
    assert send(client, hook, {"alert_id": "a1", "status": "x"}).status_code == 422
    response = send(client, hook, alert())
    assert response.status_code == 200
    assert response.json()["outcome"] == "inactive"
    assert response.json()["flags"] == [
        {"key": a.key, "outcome": "skipped", "paused_schedules": []}
    ]
    assert state(fresh, [a.id]) == before
    row = hook_row(fresh, hook["id"])
    assert row.recent_alert_ids == []
    assert row.last_result["flags"] == response.json()["flags"]
    assert sent.slack == []


def test_a_hook_whose_flags_were_deleted_covers_none(
    client, fresh, db_session, superuser, switch, sent
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    db_session.delete(flag)
    db_session.commit()
    response = send(client, hook, alert())
    assert response.status_code == 200
    assert response.json()["outcome"] == "no_flags"
    assert response.json()["flags"] == []
    assert hook_row(fresh, hook["id"]).last_result["outcome"] == "no_flags"


def test_with_automatic_rollbacks_off_it_only_pauses(
    client, fresh, db_session, superuser, switch, sent
):
    a, b, schedule_a, schedule_b, hook = _flags_and_hook(client, db_session, superuser)
    switch(False)
    body = alert()
    response = send(client, hook, body)
    assert response.status_code == 200
    answer = response.json()
    assert answer["outcome"] == "automatic_rollbacks_off"
    assert {f["key"]: f["outcome"] for f in answer["flags"]} == {
        a.key: "paused",
        b.key: "paused",
    }
    assert state(fresh, [a.id]).flags == (("active", 50),)
    assert state(fresh, [a.id, b.id]).schedules == ("paused", "paused")
    assert records(fresh, a.id) == [] and records(fresh, b.id) == []
    assert sent.slack == []
    assert hook_row(fresh, hook["id"]).recent_alert_ids == [body["alert_id"]]


# --- the limiter and the logs ---------------------------------------------------


@pytest.fixture
def limited():
    """The real application behind an enabled limiter with its own counts."""
    wrapped = RateLimitMiddleware(app, enabled=True)
    wrapped._limiter = SlidingWindowRateLimiter()
    return TestClient(wrapped, raise_server_exceptions=False)


@pytest.mark.regression
def test_requests_to_other_ids_do_not_spend_the_hooks_budget(
    client, fresh, db_session, superuser, switch, sent, limited
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    for _ in range(300):
        response = limited.post(
            f"{V1}/safety/alerts/{uuid.uuid4()}",
            json=alert(),
            headers={TOKEN_HEADER: hook["token"]},
        )
        assert response.status_code == 401
    response = limited.post(
        hook["url_path"], json=alert(), headers={TOKEN_HEADER: hook["token"]}
    )
    assert response.status_code == 200, response.text


@pytest.mark.regression
@pytest.mark.parametrize(
    "sender", ["a wrong token", "no token", "another hook's token"]
)
def test_requests_without_the_hooks_token_do_not_spend_its_budget(
    client, fresh, db_session, superuser, switch, sent, limited, sender
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    other = create_hook(client, superuser, [make_flag(db_session)])
    headers = {
        "a wrong token": {TOKEN_HEADER: generate_token()},
        "no token": {},
        "another hook's token": {TOKEN_HEADER: other["token"]},
    }[sender]
    for _ in range(300):
        response = limited.post(hook["url_path"], json=alert(), headers=headers)
        assert response.status_code == 401
    response = limited.post(
        hook["url_path"], json=alert(), headers={TOKEN_HEADER: hook["token"]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "acted"
    assert state(fresh, [flag.id]).flags == (("active", 10),)


def test_the_hooks_own_token_is_still_limited(client, db_session, superuser, limited):
    hook = create_hook(client, superuser, [make_flag(db_session)])
    codes = [
        limited.post(
            hook["url_path"],
            json=alert(status="resolved"),
            headers={TOKEN_HEADER: hook["token"]},
        ).status_code
        for _ in range(301)
    ]
    assert codes[:300] == [200] * 300
    assert codes[300] == 429


def test_the_limiter_does_count_one_path(client, db_session, superuser, limited):
    path = f"{V1}/safety/alerts/{uuid.uuid4()}"
    codes = [
        limited.post(path, json=alert(), headers={TOKEN_HEADER: "x"}).status_code
        for _ in range(301)
    ]
    assert codes[:300] == [401] * 300
    assert codes[300] == 429


def test_no_token_reaches_a_log_line(
    client, db_session, superuser, switch, sent, caplog, monkeypatch
):
    flag = make_flag(db_session)
    hook = create_hook(client, superuser, [flag])
    token = hook["token"]
    caplog.set_level(logging.DEBUG)
    send(client, hook, alert())
    send(client, hook, alert(), token=token + "x")

    def fail(*args, **kwargs):
        raise RuntimeError("receiver failed")

    monkeypatch.setattr(alert_hook_service, "receive_alert", fail)
    raising = TestClient(app, raise_server_exceptions=True)
    with pytest.raises(RuntimeError) as failure:
        send(raising, hook, alert())
    # What the server does with it: uvicorn logs the traceback.
    logging.getLogger("uvicorn.error").error(
        "Exception in ASGI application", exc_info=failure.value
    )
    assert any(r.exc_info for r in caplog.records), "the failure was not logged"
    logged = caplog.text + "\n".join(str(r.__dict__) for r in caplog.records)
    assert "receiver failed" in logged
    assert token not in logged
    assert token[5:20] not in logged
