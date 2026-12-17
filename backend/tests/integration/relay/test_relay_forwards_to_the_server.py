"""The flag relay in front of the real API, on a real database.

The relay's upstream is the API itself (``httpx.ASGITransport`` around
``backend.app.main.app``). Only ``deps.get_db`` is overridden; keys are created
through ``POST /api/v1/api-keys`` and authenticated for real, as in
test_sdk_relay_keys_api.py. Each answer through the relay is compared with the
same request sent to the API directly, and the relay's limit, sentence and CORS
choices are compared with the server's own, read by import or from the
server's answers, never from a copy.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

import anyio
import httpx
import pytest
from controlvar_relay import forward
from controlvar_relay.app import CORS_EXPOSED_HEADERS, create_app
from controlvar_relay.settings import HOST_SETTING, Settings
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.sdk_scope import MISSING_SCOPE_DETAIL
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token, get_password_hash
from backend.app.main import MAX_REQUEST_BODY_SIZE, app, cors_origins
from backend.app.middleware.request_body_limit_middleware import (
    RequestBodyLimitMiddleware,
)
from backend.app.middleware.trusted_host_middleware import TrustedHostMiddleware
from backend.app.models.event import Event
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.user import User, UserRole

pytestmark = pytest.mark.integration

#: Where the relay is told the server is. The request reaches the API through
#: the ASGI transport whatever the host; only the Host header names it.
API_URL = "http://controlvar-api.internal:8000"
PUBLIC_URL = "https://controlvar.example.com"
#: Headers the server exposes that no forwarded path sends.
EXPOSED_ELSEWHERE = {"x-total-count"}


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    # The root conftest pins the development sign-in off on the same object.
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


@pytest.fixture
def client(db_session):
    engine = db_session.get_bind()
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    def override_get_db():
        session = factory()
        session.execute(text("SET search_path TO test_experimentation"))
        try:
            yield session
        finally:
            session.close()

    assert deps.get_api_key not in app.dependency_overrides
    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def developer(db_session) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"relay_{suffix}",
        email=f"relay_{suffix}@relay.test",
        full_name="Relay User",
        hashed_password=get_password_hash("Demo1234!"),
        is_active=True,
        is_superuser=False,
        role=UserRole.DEVELOPER,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def new_key(client, user, scopes=None) -> str:
    body: Dict[str, Any] = {"name": f"relay-{uuid.uuid4().hex[:6]}"}
    if scopes is not None:
        body["scopes"] = scopes
    response = client.post(
        "/api/v1/api-keys",
        json=body,
        headers={"Authorization": f"Bearer {create_local_access_token(user)}"},
    )
    assert response.status_code == 201, response.text
    return response.json()["key"]


@pytest.fixture
def ruleset_key(client, developer) -> str:
    return new_key(client, developer, ["sdk:ruleset"])


@pytest.fixture
def plain_key(client, developer) -> str:
    return new_key(client, developer)


@pytest.fixture
def flag(db_session, developer) -> FeatureFlag:
    row = FeatureFlag(
        key=f"relay-{uuid.uuid4().hex[:10]}",
        name="Relay flag",
        status=FeatureFlagStatus.ACTIVE,
        owner_id=developer.id,
        rollout_percentage=100,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def relayed(
    method: str,
    path: str,
    headers: Optional[Dict[str, str]] = None,
    content: bytes = b"",
    **environ: str,
) -> httpx.Response:
    """One request through a relay whose upstream is the API. It holds no
    ruleset (it has not polled), so it forwards every request."""
    relay = create_app(
        Settings.from_environ(
            {
                "CONTROLVAR_API_URL": API_URL,
                "CONTROLVAR_SERVER_KEY": "relay-own-key-0001",
                **environ,
            }
        ),
        transport=httpx.ASGITransport(app=app),
    )

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=relay), base_url="http://relay.test:8081"
        ) as c:
            response = await c.request(method, path, headers=headers, content=content)
            await response.aread()
            return response

    return anyio.run(go)


def test_evaluate_and_user_through_the_relay_equal_the_servers_own(
    client, plain_key, flag
):
    headers = {"X-API-Key": plain_key}
    for path in (
        f"/api/v1/feature-flags/evaluate/{flag.key}?user_id=u-1",
        f"/api/v1/feature-flags/evaluate/{flag.key}?user_id=u-1&context=%7B%22country%22%3A%22US%22%7D",
        "/api/v1/feature-flags/evaluate/no-such-flag-7c1e?user_id=u-1",
        "/api/v1/feature-flags/user/u-1",
    ):
        direct = client.get(path, headers=headers)
        through = relayed("GET", path, headers)
        assert (through.status_code, through.json()) == (
            direct.status_code,
            direct.json(),
        ), path
    direct = client.post(
        f"/api/v1/feature-flags/evaluate/{flag.key}",
        json={"user_id": "u-2"},
        headers=headers,
    )
    through = relayed(
        "POST",
        f"/api/v1/feature-flags/evaluate/{flag.key}",
        {**headers, "Content-Type": "application/json"},
        json.dumps({"user_id": "u-2"}).encode(),
    )
    assert (through.status_code, through.json()) == (direct.status_code, direct.json())


#: Flag keys that are also the verbs of the server's status routes.
STATUS_ROUTE_NAMES = ("activate", "deactivate", "unarchive")


@pytest.fixture
def flags_named_like_status_routes(db_session, developer):
    """A flag keyed with each verb, on for everyone; removed afterwards,
    because flag keys are unique."""
    db_session.add_all(
        FeatureFlag(
            key=name,
            name=f"Relay flag {name}",
            status=FeatureFlagStatus.ACTIVE,
            owner_id=developer.id,
            rollout_percentage=100,
        )
        for name in STATUS_ROUTE_NAMES
    )
    db_session.commit()
    try:
        yield STATUS_ROUTE_NAMES
    finally:
        db_session.rollback()
        db_session.query(FeatureFlag).filter(
            FeatureFlag.key.in_(STATUS_ROUTE_NAMES)
        ).delete(synchronize_session=False)
        db_session.commit()


@pytest.mark.regression
@pytest.mark.parametrize("name", STATUS_ROUTE_NAMES)
def test_post_evaluate_of_a_flag_keyed_like_a_status_route_is_answered_through_the_relay(
    client, plain_key, flags_named_like_status_routes, name
):
    """The relay forwards ``POST .../evaluate/activate`` and the other two, and
    the server evaluates them (#2413): 200 with the flag's key. Checked against
    the answer itself, not the server's own: when the server's status routes
    took these paths, both answered 401."""
    through = relayed(
        "POST",
        f"/api/v1/feature-flags/evaluate/{name}",
        {"X-API-Key": plain_key, "Content-Type": "application/json"},
        json.dumps({"user_id": "u-2"}).encode(),
    )
    assert through.status_code == 200, through.text
    assert through.json()["key"] == name
    assert through.json()["enabled"] is True


def test_one_tracked_event_through_the_relay_is_stored_once(
    client, db_session, plain_key, flag
):
    def track(user_id: str) -> Dict[str, Any]:
        return {
            "event_type": "relay_check",
            "user_id": user_id,
            "feature_flag_key": flag.key,
        }

    headers = {"X-API-Key": plain_key, "Content-Type": "application/json"}
    direct = client.post(
        "/api/v1/tracking/track", json=track("direct-user"), headers=headers
    )
    user_id = f"relayed-{uuid.uuid4().hex[:8]}"
    through = relayed(
        "POST", "/api/v1/tracking/track", headers, json.dumps(track(user_id)).encode()
    )
    assert through.status_code == direct.status_code == 200, (through.text, direct.text)
    assert set(through.json()) == set(direct.json())
    db_session.expire_all()
    assert db_session.query(Event).filter(Event.user_id == user_id).count() == 1


def test_the_ruleset_through_the_relay_has_the_servers_etag_and_304(
    client, ruleset_key
):
    headers = {"X-API-Key": ruleset_key}
    direct = client.get("/api/v1/sdk/ruleset", headers=headers)
    first = relayed("GET", "/api/v1/sdk/ruleset", headers)
    assert first.status_code == 200
    assert first.content == direct.content
    assert first.headers["etag"] == direct.headers["etag"]
    second = relayed(
        "GET",
        "/api/v1/sdk/ruleset",
        {**headers, "If-None-Match": first.headers["etag"]},
    )
    assert second.status_code == 304
    assert second.content == b""


@pytest.mark.regression
def test_a_key_without_the_ruleset_scope_gets_the_servers_403_through_the_relay(
    client, plain_key
):
    through = relayed("GET", "/api/v1/sdk/ruleset", {"X-API-Key": plain_key})
    assert through.status_code == 403
    assert through.json() == {"detail": MISSING_SCOPE_DETAIL}
    assert relayed("GET", "/api/v1/sdk/ruleset").status_code == 401


@contextmanager
def answering_only_on(public_url: str, monkeypatch) -> Iterator[None]:
    """The API as it runs with PUBLIC_BASE_URL set and ALLOWED_HOSTS unset:
    its host check built again from the settings."""
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", public_url)
    monkeypatch.setattr(settings, "ALLOWED_HOSTS", [])
    entry = next(m for m in app.user_middleware if m.cls is TrustedHostMiddleware)
    before = entry.kwargs["allowed_hosts"]
    entry.kwargs["allowed_hosts"] = settings.effective_allowed_hosts
    app.middleware_stack = None
    try:
        yield
    finally:
        entry.kwargs["allowed_hosts"] = before
        app.middleware_stack = None


def test_the_host_setting_sends_the_host_the_server_answers_on(
    client, plain_key, flag, monkeypatch
):
    path = f"/api/v1/feature-flags/evaluate/{flag.key}?user_id=u-1"
    headers = {"X-API-Key": plain_key, "Host": "relay.example:8081"}
    with answering_only_on(PUBLIC_URL, monkeypatch):
        assert settings.effective_allowed_hosts == ["controlvar.example.com"]
        refused = relayed("GET", path, headers)
        assert refused.status_code == 400
        assert refused.json() == {"detail": "Invalid host header"}
        answered = relayed(
            "GET", path, headers, **{HOST_SETTING: "controlvar.example.com"}
        )
        assert answered.status_code == 200
        assert answered.json()["key"] == flag.key


def test_the_relays_body_limit_and_sentence_are_the_servers(client, plain_key):
    assert forward.MAX_BODY_BYTES == MAX_REQUEST_BODY_SIZE
    limit = RequestBodyLimitMiddleware(app=None, max_body_size=MAX_REQUEST_BODY_SIZE)
    assert forward.TOO_LARGE == limit.detail

    body = b"x" * (MAX_REQUEST_BODY_SIZE + 1)
    headers = {"X-API-Key": plain_key, "Content-Type": "application/json"}
    direct = client.post("/api/v1/tracking/batch", content=body, headers=headers)
    through = relayed("POST", "/api/v1/tracking/batch", headers, body)
    assert (
        (through.status_code, through.json())
        == (direct.status_code, direct.json())
        == (
            413,
            {"detail": limit.detail},
        )
    )


def browser_origin() -> str:
    """A site the server allows in this environment."""
    return next(origin for origin in cors_origins if origin.startswith("http"))


def comma_set(value: Optional[str]) -> set:
    return {part.strip().lower() for part in (value or "").split(",") if part.strip()}


def test_a_preflight_through_the_relay_offers_what_the_server_offers_or_less(
    client, flag
):
    origin = browser_origin()
    path = f"/api/v1/feature-flags/evaluate/{flag.key}"
    ask = {
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "x-api-key, content-type",
    }
    server = client.options(path, headers=ask)
    relay = relayed("OPTIONS", path, ask, CORS_ORIGINS=origin)
    assert (relay.status_code, server.status_code) == (200, 200)
    for name in ("access-control-allow-origin", "access-control-max-age"):
        assert relay.headers.get(name) == server.headers.get(name), name
    assert "access-control-allow-credentials" not in relay.headers
    assert "access-control-allow-credentials" not in server.headers
    relay_methods = comma_set(relay.headers["access-control-allow-methods"])
    assert relay_methods == {"get", "post"}
    assert relay_methods <= comma_set(server.headers["access-control-allow-methods"])
    relay_allowed = comma_set(relay.headers["access-control-allow-headers"])
    assert {"content-type", "x-api-key"} <= relay_allowed
    assert relay_allowed <= comma_set(server.headers["access-control-allow-headers"])


def test_the_relay_exposes_the_headers_the_server_exposes_on_these_paths(
    client, plain_key, flag
):
    origin = browser_origin()
    path = f"/api/v1/feature-flags/evaluate/{flag.key}?user_id=u-1"
    headers = {"X-API-Key": plain_key, "Origin": origin}
    server = client.get(path, headers=headers)
    relay = relayed("GET", path, headers, CORS_ORIGINS=origin)
    assert (
        relay.headers["access-control-allow-origin"]
        == server.headers["access-control-allow-origin"]
    )
    server_exposed = comma_set(server.headers["access-control-expose-headers"])
    relay_exposed = comma_set(relay.headers["access-control-expose-headers"])
    assert relay_exposed == {h.lower() for h in CORS_EXPOSED_HEADERS}
    assert server_exposed - relay_exposed == EXPOSED_ELSEWHERE
    assert relay_exposed <= server_exposed
