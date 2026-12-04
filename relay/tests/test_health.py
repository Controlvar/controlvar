"""The relay's health: ``/health/live``, ``/health/ready`` and ``/health``.

Ready while the relay holds a ruleset and a key list it may answer from, a
stale one within ``RELAY_MAX_STALE_SECONDS`` included: a relay taken out of
service while the server is down would fail exactly when it is needed. No
field holds a key, a hash, a query, a user id or the server's URL.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
import pytest
from controlvar.evaluator import reads_locally
from controlvar_relay.polls import KEY_REFUSED_401, POLL_UNREACHABLE

pytestmark = [pytest.mark.unit]

FIELDS = [
    "status",
    "flag_environment",
    "ruleset_schema",
    "ruleset_version",
    "ruleset_age_seconds",
    "keys_age_seconds",
    "last_refresh_at",
    "last_error",
    "local_flags",
    "remote_flags",
    "answered_locally",
    "forwarded_unlisted_key",
    "reports",
]


def get(app: Any, call: Any, path: bytes, method: str = "GET") -> Any:
    return call(app, method, path)


def ready(app: Any, call: Any) -> int:
    return get(app, call, b"/health/ready").status


def down(request: Any) -> Any:
    raise httpx.ConnectError("refused", request=request)


def test_live_is_200_whatever_the_relay_holds(relay, call):
    answer = get(relay(), call, b"/health/live")
    assert (answer.status, json.loads(answer.body)) == (200, {"status": "ok"})


def test_nothing_held_is_not_ready(relay, upstream, call):
    app = relay()
    assert ready(app, call) == 503
    answer = get(app, call, b"/health")
    body = json.loads(answer.body)
    assert answer.status == 503
    assert list(body) == FIELDS
    assert body["status"] == "no_ruleset"
    assert upstream.requests == []


def test_ready_and_ok_once_both_documents_are_held(primed, call, tools):
    clock = tools.FakeClock()
    app = primed(clock=clock.clock())
    clock.advance(12.7)
    assert ready(app, call) == 200
    answer = get(app, call, b"/health")
    body = json.loads(answer.body)
    vectors = tools.vectors()
    active = [f for f in vectors["ruleset"]["flags"] if f["active"]]
    assert answer.status == 200
    assert answer.header("cache-control") == "no-store"
    assert body == {
        "status": "ok",
        "flag_environment": "production",
        "ruleset_schema": 1,
        "ruleset_version": vectors["ruleset"]["version"],
        "ruleset_age_seconds": 12,
        "keys_age_seconds": 12,
        "last_refresh_at": body["last_refresh_at"],
        "last_error": None,
        "local_flags": sum(1 for f in active if reads_locally(f)),
        "remote_flags": sum(1 for f in active if not reads_locally(f)),
        "answered_locally": 0,
        "forwarded_unlisted_key": 0,
        "reports": {
            "accepted": 0,
            "ceiling": 0,
            "environment": 0,
            "unknown_flag": 0,
            "failed": 0,
        },
    }
    assert body["last_refresh_at"].endswith("Z")
    assert body["local_flags"] + body["remote_flags"] == len(active)


def test_stale_within_the_limit_is_still_ready(primed, upstream, call, tools):
    clock = tools.FakeClock()
    app = primed(clock=clock.clock(), RELAY_MAX_STALE_SECONDS="600")
    upstream.reply = down
    clock.advance(600)
    tools.run(app.poller.poll_once)
    assert ready(app, call) == 200
    body = json.loads(get(app, call, b"/health").body)
    assert (body["status"], body["last_error"], body["ruleset_age_seconds"]) == (
        "stale",
        POLL_UNREACHABLE,
        600,
    )
    clock.advance(1)
    assert ready(app, call) == 503
    assert json.loads(get(app, call, b"/health").body)["status"] == "no_ruleset"


def test_stale_with_no_limit_is_ready_however_old(primed, upstream, call, tools):
    clock = tools.FakeClock()
    app = primed(clock=clock.clock())
    upstream.reply = down
    clock.advance(7 * 24 * 3600)
    tools.run(app.poller.poll_once)
    assert ready(app, call) == 200
    assert json.loads(get(app, call, b"/health/ready").body) == {"status": "stale"}


def test_the_relays_key_refused_is_not_ready(primed, upstream, call, tools):
    app = primed()
    upstream.reply = lambda request: httpx.Response(
        401, json={"detail": "Invalid API Key"}
    )
    tools.run(app.poller.poll_once)
    assert ready(app, call) == 503
    body = json.loads(get(app, call, b"/health").body)
    assert (body["status"], body["last_error"]) == ("no_ruleset", KEY_REFUSED_401)
    assert (body["ruleset_schema"], body["flag_environment"]) == (None, None)


def test_health_counts_the_checks_it_answered_and_the_keys_it_did_not_know(
    primed, upstream, call, tools
):
    app = primed()
    check = b"/api/v1/feature-flags/evaluate/str-contains-0?user_id=user-1"
    call(app, "GET", check, headers=[("X-API-Key", tools.CLIENT_KEY)])
    call(app, "GET", check, headers=[("X-API-Key", tools.CLIENT_KEY)])
    call(app, "GET", check, headers=[("X-API-Key", "unlisted")])
    body = json.loads(get(app, call, b"/health").body)
    assert (body["answered_locally"], body["forwarded_unlisted_key"]) == (2, 1)


def test_the_environment_is_the_key_lists(relay, upstream, documents, call, tools):
    documents.keys = tools.keys_document(tools.CLIENT_KEY, environment="staging")
    app = relay()
    tools.run(app.poller.poll_once)
    assert json.loads(get(app, call, b"/health").body)["flag_environment"] == "staging"


@pytest.mark.parametrize("path", [b"/health", b"/health/live", b"/health/ready"])
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "HEAD", "OPTIONS"])
def test_another_method_on_health_is_404(relay, upstream, call, path, method):
    assert get(relay(), call, path, method).status == 404
    assert upstream.requests == []


def test_health_never_shows_a_key_a_hash_a_query_a_user_or_the_server(
    primed, upstream, call, tools
):
    app = primed()
    user, value = "user-in-health-7d2c", "value-in-health-41aa"
    call(
        app,
        "GET",
        f"/api/v1/feature-flags/evaluate/str-contains-0?user_id={user}&context=%7B%22a%22%3A%22{value}%22%7D".encode(),
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )
    other_key = "another-key-93fe"
    call(
        app,
        "GET",
        f"/api/v1/feature-flags/user/{user}".encode(),
        headers=[("X-API-Key", other_key)],
    )
    upstream.reply = lambda request: httpx.Response(
        401, json={"detail": tools.SERVER_KEY}
    )
    texts = [
        get(app, call, path).body.decode() for path in (b"/health", b"/health/ready")
    ]
    tools.run(app.poller.poll_once)
    texts += [
        get(app, call, path).body.decode() for path in (b"/health", b"/health/ready")
    ]
    hashes = [
        tools.key_hash(k) for k in (tools.CLIENT_KEY, tools.SERVER_KEY, other_key)
    ]
    forbidden = [
        tools.SERVER_KEY,
        tools.CLIENT_KEY,
        other_key,
        user,
        value,
        "controlvar-api.internal",
    ]
    forbidden += hashes + [h[:8] for h in hashes]
    forbidden.append(
        hashlib.sha256(f"{tools.API_URL}\n{tools.SERVER_KEY}".encode()).hexdigest()[:8]
    )
    for text in texts:
        for item in forbidden:
            assert item not in text, item
