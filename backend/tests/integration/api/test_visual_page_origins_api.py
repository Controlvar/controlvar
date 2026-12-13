"""GET /api/v1/experiments/visual/page-origins (beta, #1545), on Postgres.

Whether the visual editor can open a page on each origin sent, by the rule
opening the editor applies to an experiment's editor page
(``visual_origin_problem``). Real users of each role and real local tokens;
only ``get_db`` is overridden. Each test sets the CORS and dashboard origins
it needs on the live settings object.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints import visual_editor_tickets
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.core.security import hash_api_key
from backend.app.main import app
from backend.app.models.api_key import APIKey
from backend.app.models.user import User, UserRole
from backend.app.services.visual_origins import (
    EVERY_SITE_ALLOWED,
    ORIGIN_NOT_ALLOWED,
    PAGE_ON_DASHBOARD,
    allowed_page_origins,
    visual_origin_problem,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

URL = "/api/v1/experiments/visual/page-origins"
SHOP = "https://shop.example.com"
STAGING = "https://staging.example.com"
DASHBOARD = "https://dash.example.com"

#: The answers, byte for byte.
OK_BODY = (
    '{"state":"ok","detail":null,"origins":['
    '{"origin":"https://shop.example.com","allowed":true,"reason":null,'
    '"detail":null},'
    '{"origin":"https://staging.example.com","allowed":false,'
    '"reason":"not_allowed","detail":"Controlvar cannot open the editor on '
    "https://staging.example.com: your Controlvar server does not accept "
    "requests from that site. Ask whoever runs Controlvar to add it to "
    'CORS_ORIGINS and restart it."}]}'
)
EVERY_SITE_BODY = (
    '{"state":"every_site_allowed","detail":"The visual editor is off on this '
    "server, because CORS_ORIGINS is * (every site). Ask whoever runs "
    'Controlvar to list your sites in CORS_ORIGINS instead.","origins":[]}'
)
NO_DASHBOARD_BODY = (
    '{"state":"no_dashboard_origin","detail":"The visual editor needs this '
    "dashboard's address: set DASHBOARD_ORIGINS or PUBLIC_BASE_URL.\","
    '"origins":[]}'
)
TWELVE_BODY = (
    '{"detail":[{"type":"too_long","loc":["query","origin"],'
    '"msg":"List should have at most 11 items after validation, not 12",'
    '"ctx":{"field_type":"List","max_length":11,"actual_length":12}}]}'
)
NO_UPDATE = "You don't have permission to update experiments"


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


def _sites(monkeypatch, cors, dashboard=(DASHBOARD,)):
    monkeypatch.setattr(settings, "BACKEND_CORS_ORIGINS", [])
    monkeypatch.setattr(settings, "CORS_ORIGINS", list(cors))
    monkeypatch.setattr(settings, "DASHBOARD_ORIGINS", list(dashboard))
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", None)


def _factory(db_session):
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)

    def session():
        s = factory()
        s.execute(text("SET search_path TO test_experimentation"))
        return s

    return session


def _user(db_session, role, superuser=False, active=True):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"origins_{role.value}_{suffix}",
        email=f"origins_{suffix}@visual.test",
        full_name="Page Origins Test User",
        hashed_password="unused: signs in by token only",
        is_active=active,
        is_superuser=superuser,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture
def developer(db_session):
    return _user(db_session, UserRole.DEVELOPER)


@pytest.fixture
def client(db_session):
    session = _factory(db_session)

    def override_get_db():
        s = session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _check(client, values, headers):
    return client.get(URL, params=[("origin", v) for v in values], headers=headers)


def _answers(client, user, values):
    response = _check(client, values, _auth(user))
    assert response.status_code == 200, response.text
    return response.json()


# --- the operation ---------------------------------------------------------------


def test_the_route_is_beta():
    operation = app.openapi()["paths"][URL]["get"]
    assert operation.get("x-stability") == "beta"


# --- who is admitted -------------------------------------------------------------


def test_only_those_who_may_change_experiments_are_admitted(
    client, db_session, monkeypatch
):
    _sites(monkeypatch, [SHOP])
    admitted = {
        "superuser": _user(db_session, UserRole.VIEWER, superuser=True),
        "ADMIN": _user(db_session, UserRole.ADMIN),
        "DEVELOPER": _user(db_session, UserRole.DEVELOPER),
    }
    refused = {
        "ANALYST": _user(db_session, UserRole.ANALYST),
        "VIEWER": _user(db_session, UserRole.VIEWER),
    }
    raw = f"origins-{uuid.uuid4().hex}"
    db_session.add(
        APIKey(
            key=hash_api_key(raw),
            name=f"origins-{uuid.uuid4().hex[:6]}",
            is_active=True,
            user_id=admitted["ADMIN"].id,
        )
    )
    db_session.commit()

    answers = {
        name: _check(client, [SHOP], _auth(user)).status_code
        for name, user in {**admitted, **refused}.items()
    }
    answers["no token"] = _check(client, [SHOP], {}).status_code
    answers["X-API-Key alone"] = _check(client, [SHOP], {"X-API-Key": raw}).status_code

    assert answers == {
        "superuser": 200,
        "ADMIN": 200,
        "DEVELOPER": 200,
        "ANALYST": 403,
        "VIEWER": 403,
        "no token": 401,
        "X-API-Key alone": 401,
    }
    for user in refused.values():
        assert _check(client, [SHOP], _auth(user)).json() == {"detail": NO_UPDATE}


def test_the_order_of_the_answers(client, db_session, developer, monkeypatch):
    """401, 400 (inactive account), 403, 422, 200: the role check comes
    before the values are validated."""
    _sites(monkeypatch, [SHOP])
    twelve = [SHOP] * 12
    inactive = _user(db_session, UserRole.VIEWER, active=False)
    viewer = _user(db_session, UserRole.VIEWER)

    found = [
        _check(client, twelve, {}).status_code,
        _check(client, twelve, _auth(inactive)).status_code,
        _check(client, twelve, _auth(viewer)).status_code,
        _check(client, twelve, _auth(developer)).status_code,
        _check(client, [SHOP], _auth(developer)).status_code,
    ]

    assert found == [401, 400, 403, 422, 200]


# --- the input -------------------------------------------------------------------


def test_eleven_answered_twelve_refused(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    eleven = [SHOP] + [f"https://site{i}.example.com" for i in range(10)]

    answered = _answers(client, developer, eleven)
    refused = _check(client, eleven + [STAGING], _auth(developer))

    assert [a["origin"] for a in answered["origins"]] == eleven
    assert refused.status_code == 422, refused.text
    assert refused.text == TWELVE_BODY


def test_the_bad_values_are_refused(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    longest = "https://" + "a" * 292

    none = _check(client, [], _auth(developer))
    empty = _check(client, [""], _auth(developer))
    too_long = _check(client, [SHOP, longest + "a"], _auth(developer))

    found = [
        (r.status_code, [(e["type"], e["loc"]) for e in r.json()["detail"] or []])
        for r in (none, empty, too_long)
    ]
    assert found == [
        (422, [("missing", ["query", "origin"])]),
        (422, [("string_too_short", ["query", "origin", 0])]),
        (422, [("string_too_long", ["query", "origin", 1])]),
    ]
    assert len(longest) == 300
    assert _answers(client, developer, [longest])["origins"][0]["origin"] == longest


# --- the answers -----------------------------------------------------------------


def test_each_origin_is_answered_in_the_order_sent(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])

    response = _check(client, [SHOP, STAGING], _auth(developer))
    reversed_order = _answers(client, developer, [STAGING, SHOP])

    assert response.status_code == 200, response.text
    assert response.text == OK_BODY
    assert [a["origin"] for a in reversed_order["origins"]] == [STAGING, SHOP]
    assert [a["allowed"] for a in reversed_order["origins"]] == [False, True]


def test_the_answer_names_only_the_origins_sent(client, developer, monkeypatch):
    others = ["https://other.example.org", "https://third.example.net"]
    _sites(monkeypatch, [SHOP, *others])
    sent = [SHOP, STAGING, DASHBOARD]

    response = _check(client, sent, _auth(developer))

    assert response.status_code == 200, response.text
    for other in others:
        assert other.split("//")[1] not in response.text
    assert [a["origin"] for a in response.json()["origins"]] == sent


def test_the_dashboards_own_origin_is_named(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    sent = [DASHBOARD, f"{DASHBOARD}/experiments"]

    answered = _answers(client, developer, sent)

    assert answered["state"] == "ok"
    assert answered["origins"] == [
        {
            "origin": value,
            "allowed": False,
            "reason": "dashboard_origin",
            "detail": PAGE_ON_DASHBOARD,
        }
        for value in sent
    ]


def test_each_value_is_read_as_the_mint_reads_an_editor_url(
    client, developer, monkeypatch
):
    _sites(monkeypatch, [SHOP])
    sent = ["HTTPS://Shop.Example.com:443", "https://shop.example.com/cart?x=1"]

    answered = _answers(client, developer, sent)

    assert answered["origins"] == [
        {"origin": value, "allowed": True, "reason": None, "detail": None}
        for value in sent
    ]


def test_a_value_with_no_origin_is_not_allowed(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    sent = ["*", "null", "ftp://shop.example.com", "shop.example.com", "*"]

    answered = _answers(client, developer, sent)

    assert answered["state"] == "ok"
    assert answered["origins"] == [
        {
            "origin": value,
            "allowed": False,
            "reason": "not_allowed",
            "detail": ORIGIN_NOT_ALLOWED.format(origin=value),
        }
        for value in sent
    ]
    assert len([a for a in answered["origins"] if a["origin"] == "*"]) == 2


def test_an_empty_cors_list_is_not_a_state(client, developer, monkeypatch):
    """Every CORS entry is a dashboard origin, so no site is allowed: each
    origin is answered not_allowed, and the state is ok."""
    _sites(monkeypatch, [DASHBOARD], dashboard=[DASHBOARD])
    assert allowed_page_origins() == []
    sent = [SHOP, "http://localhost:3200"]

    answered = _answers(client, developer, sent)

    assert answered["state"] == "ok"
    assert answered["detail"] is None
    assert [(a["origin"], a["allowed"], a["reason"]) for a in answered["origins"]] == [
        (SHOP, False, "not_allowed"),
        ("http://localhost:3200", False, "not_allowed"),
    ]


# --- the two states of the server ------------------------------------------------


def test_every_site_allowed_is_a_state(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP, "*"])

    response = _check(client, [SHOP, STAGING], _auth(developer))

    assert response.status_code == 200, response.text
    assert response.text == EVERY_SITE_BODY
    assert response.json()["detail"] == EVERY_SITE_ALLOWED


def test_no_dashboard_origin_is_a_state(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP], dashboard=[])

    response = _check(client, [SHOP, STAGING], _auth(developer))

    assert response.status_code == 200, response.text
    assert response.text == NO_DASHBOARD_BODY


def test_each_value_is_one_call_of_the_mint_rule(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return visual_origin_problem(*args, **kwargs)

    monkeypatch.setattr(visual_editor_tickets, "visual_origin_problem", spy)
    sent = [SHOP, STAGING, "*", SHOP]

    answered = _answers(client, developer, sent)

    assert calls == [(({"editor_url": value, "pages": []},), {}) for value in sent]
    assert [a["allowed"] for a in answered["origins"]] == [True, False, False, True]


def test_the_answer_is_not_stored(client, developer, monkeypatch):
    _sites(monkeypatch, [SHOP])
    answered = _check(client, [SHOP], _auth(developer))
    _sites(monkeypatch, [SHOP], dashboard=[])
    state = _check(client, [SHOP], _auth(developer))

    assert [r.status_code for r in (answered, state)] == [200, 200]
    assert answered.headers.get("cache-control") == "no-store"
    assert state.headers.get("cache-control") == "no-store"
