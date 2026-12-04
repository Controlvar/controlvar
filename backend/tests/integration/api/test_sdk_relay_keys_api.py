"""
``GET /api/v1/sdk/relay/keys`` (#2212) against a real database.

The list a flag relay polls: the hash and expiry of every API key the server
accepts now in the presented key's flag environment. Only ``deps.get_db`` is
overridden; keys are created through ``POST /api/v1/api-keys`` (or written as
a row where no request makes such a key) and authenticated for real.

The last class pins that a listed hash is not itself a key: sent as
``X-API-Key`` it is refused with 401 on flag evaluation, the ruleset, the
tracking routes and this route, because every lookup hashes the header it is
sent before comparing it with what is stored.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.sdk_scope import MISSING_SCOPE_DETAIL, OWNER_ROLE_DETAIL
from backend.app.core.config import settings
from backend.app.core.security import (
    create_local_access_token,
    get_password_hash,
    hash_api_key,
)
from backend.app.main import app
from backend.app.models.api_key import APIKey
from backend.app.models.user import User, UserRole
from backend.tests.integration.key_environments import environment_key

pytestmark = pytest.mark.integration

URL = "/api/v1/sdk/relay/keys"
KEYS = "/api/v1/api-keys"
HEX64 = re.compile(r"[0-9a-f]{64}")


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    # The root conftest pins the development sign-in off on the same object.
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


def _make_user(db_session, role=UserRole.DEVELOPER):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"relaykeys_{role.value}_{suffix}",
        email=f"relaykeys_{role.value}_{suffix}@relaykeys.test",
        full_name="Relay Keys User",
        hashed_password=get_password_hash("Demo1234!"),
        is_active=True,
        is_superuser=False,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def developer(db_session):
    return _make_user(db_session)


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


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _key(client, user, scopes=None):
    body = {"name": f"relaykeys-{uuid.uuid4().hex[:6]}"}
    if scopes is not None:
        body["scopes"] = scopes
    response = client.post(KEYS, json=body, headers=_auth(user))
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def scoped_key(client, developer):
    return _key(client, developer, ["sdk:ruleset"])["key"]


def _get(client, key=None, **headers):
    if key is not None:
        headers["X-API-Key"] = key
    return client.get(URL, headers=headers)


def _listed(client, key):
    response = _get(client, key)
    assert response.status_code == 200, response.text
    return response.json()


def _hashes(document):
    return [entry["hash"] for entry in document["keys"]]


def _accepted(db_session, environment):
    """The stored hashes of *environment* the server accepts now, decided by
    the model (``APIKey.is_valid``) and the owner row, as ``get_api_key``
    decides them: not by the route's query."""
    db_session.expire_all()
    rows = db_session.query(APIKey).filter(APIKey.environment == environment).all()
    owners = {
        user.id: user
        for user in db_session.query(User).filter(
            User.id.in_({row.user_id for row in rows})
        )
    }
    return {
        row.key
        for row in rows
        if row.is_valid
        and owners.get(row.user_id) is not None
        and owners[row.user_id].is_active
    }


def _evaluate(client, key):
    return client.get(
        "/api/v1/feature-flags/evaluate/relay-keys-probe",
        params={"user_id": "relay-keys-user"},
        headers={"X-API-Key": key},
    )


# ---------------------------------------------------------------------------
# What is listed
# ---------------------------------------------------------------------------


class TestTheList:
    def test_the_list_is_the_keys_the_server_accepts_in_the_presented_keys_environment(
        self, client, db_session, developer, scoped_key
    ):
        other = _make_user(db_session)
        plain = _key(client, developer)["key"]
        others = _key(client, other)["key"]
        staging = environment_key(db_session, developer, "staging")["X-API-Key"]

        before = _accepted(db_session, "production")
        document = _listed(client, scoped_key)
        after = _accepted(db_session, "production")

        assert document["environment"] == "production"
        listed = set(_hashes(document))
        # Nothing is written meanwhile, so a key can only stop being accepted.
        assert after <= listed <= before
        for key in (scoped_key, plain, others):
            assert hash_api_key(key) in listed
        assert hash_api_key(staging) not in listed

    def test_a_staging_key_gets_the_staging_keys(self, client, db_session, developer):
        presented = environment_key(
            db_session, developer, "staging", scopes="sdk:ruleset"
        )["X-API-Key"]
        plain = environment_key(db_session, developer, "staging")["X-API-Key"]
        production = _key(client, developer)["key"]

        before = _accepted(db_session, "staging")
        document = _listed(client, presented)
        after = _accepted(db_session, "staging")

        assert document["environment"] == "staging"
        listed = set(_hashes(document))
        assert after <= listed <= before
        assert {hash_api_key(presented), hash_api_key(plain)} <= listed
        assert hash_api_key(production) not in listed

    def test_a_key_the_server_refuses_is_not_listed(
        self, client, db_session, developer, scoped_key
    ):
        inactive = _key(client, developer)
        expired = _key(client, developer)
        deleted = _key(client, developer)
        expiring = _key(client, developer)
        leaver = _make_user(db_session)
        leavers = _key(client, leaver)
        rows = {
            str(row.id): row
            for row in db_session.query(APIKey).filter(
                APIKey.id.in_(
                    [uuid.UUID(k["id"]) for k in (inactive, expired, expiring)]
                )
            )
        }
        rows[inactive["id"]].is_active = False
        rows[expired["id"]].expires_at = datetime.now(timezone.utc).replace(
            tzinfo=None
        ) - timedelta(minutes=1)
        rows[expiring["id"]].expires_at = datetime(2099, 1, 2, 3, 4, 5, 678901)
        leaver.is_active = False
        db_session.commit()
        assert client.delete(
            f"{KEYS}/{deleted['id']}", headers=_auth(developer)
        ).status_code in (200, 204)

        document = _listed(client, scoped_key)
        by_hash = {entry["hash"]: entry for entry in document["keys"]}

        for refused in (inactive, expired, deleted, leavers):
            assert hash_api_key(refused["key"]) not in by_hash
            # The list agrees with the server: each one is refused there.
            assert _evaluate(client, refused["key"]).status_code == 401
        assert by_hash[hash_api_key(expiring["key"])] == {
            "hash": hash_api_key(expiring["key"]),
            "expires_at": "2099-01-02T03:04:05.678901Z",
        }
        assert by_hash[hash_api_key(scoped_key)]["expires_at"] is None
        for accepted in (expiring["key"], scoped_key):
            assert _evaluate(client, accepted).status_code != 401

    def test_each_entry_is_a_hash_and_an_expiry_and_nothing_else(
        self, client, db_session, developer, scoped_key
    ):
        created = _key(client, developer, ["sdk:ruleset", "read"])
        response = _get(client, scoped_key)
        assert response.status_code == 200
        document = response.json()

        assert set(document) == {"environment", "version", "keys"}
        assert all(set(entry) == {"hash", "expires_at"} for entry in document["keys"])
        hashes = _hashes(document)
        assert hashes == sorted(hashes)
        assert len(hashes) == len(set(hashes))
        for key in (created["key"], scoped_key):
            assert HEX64.fullmatch(hash_api_key(key))
            assert hash_api_key(key) in hashes
            assert key not in response.text
        for absent in (
            created["name"],
            created["id"],
            str(developer.id),
            "sdk:ruleset",
        ):
            assert absent not in response.text


# ---------------------------------------------------------------------------
# Versioning: ETag and If-None-Match
# ---------------------------------------------------------------------------


class TestVersioning:
    def test_the_etag_is_the_version_and_an_unchanged_list_answers_304(
        self, client, scoped_key
    ):
        response = _get(client, scoped_key)
        assert response.status_code == 200
        document = response.json()
        content = {"environment": document["environment"], "keys": document["keys"]}
        canonical = json.dumps(
            content, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        assert document["version"] == hashlib.sha256(canonical.encode()).hexdigest()
        assert response.headers["etag"] == f'"{document["version"]}"'
        assert response.headers["cache-control"] == "private, no-cache"

        for sent in (response.headers["etag"], f"W/{response.headers['etag']}"):
            again = _get(client, scoped_key, **{"If-None-Match": sent})
            assert again.status_code == 304
            assert again.content == b""
            assert again.headers["etag"] == response.headers["etag"]

    def test_a_new_key_changes_the_version(self, client, developer, scoped_key):
        first = _get(client, scoped_key)
        created = _key(client, developer)
        second = _get(client, scoped_key, **{"If-None-Match": first.headers["etag"]})
        assert second.status_code == 200
        assert second.json()["version"] != first.json()["version"]
        assert hash_api_key(created["key"]) in _hashes(second.json())
        assert hash_api_key(created["key"]) not in _hashes(first.json())


# ---------------------------------------------------------------------------
# Refusals: the ruleset's own
# ---------------------------------------------------------------------------


class TestRefusals:
    def test_no_key_or_an_unknown_key_is_401(self, client):
        missing = _get(client)
        assert missing.status_code == 401
        assert missing.json() == {"detail": "API key missing"}
        unknown = _get(client, "eptk_not-a-real-key")
        assert unknown.status_code == 401
        assert unknown.json() == {"detail": "Invalid API Key"}

    def test_a_key_without_the_scope_is_403(self, client, developer):
        plain = _key(client, developer)["key"]
        response = _get(client, plain)
        assert response.status_code == 403
        assert response.json()["detail"] == MISSING_SCOPE_DETAIL

    def test_a_demoted_owners_key_is_403(self, client, db_session, developer):
        key = _key(client, developer, ["sdk:ruleset"])["key"]
        assert _get(client, key).status_code == 200
        developer.role = UserRole.VIEWER
        db_session.commit()
        response = _get(client, key)
        assert response.status_code == 403
        assert response.json()["detail"] == OWNER_ROLE_DETAIL


# ---------------------------------------------------------------------------
# A listed hash is not a key
# ---------------------------------------------------------------------------


def _routes():
    now = datetime.now(timezone.utc)
    return {
        "evaluate": ("GET", "/api/v1/feature-flags/evaluate/relay-keys-probe", None),
        "ruleset": ("GET", "/api/v1/sdk/ruleset", None),
        "track": (
            "POST",
            "/api/v1/tracking/track",
            {"event_type": "relay-keys-probe", "user_id": "relay-keys-user"},
        ),
        "evaluations": (
            "POST",
            "/api/v1/tracking/evaluations",
            {
                "evaluations": [
                    {
                        "flag_key": "relay-keys-probe",
                        "count": 1,
                        "enabled_count": 1,
                        "window_start": (now - timedelta(seconds=30)).isoformat(),
                        "window_end": now.isoformat(),
                    }
                ]
            },
        ),
        "relay keys": ("GET", URL, None),
    }


def _call(client, name, key):
    method, path, body = _routes()[name]
    params = {"user_id": "relay-keys-user"} if name == "evaluate" else None
    return client.request(
        method, path, params=params, json=body, headers={"X-API-Key": key}
    )


class TestAListedHashIsNotAKey:
    @pytest.mark.parametrize("route", list(_routes()))
    def test_the_stored_hash_sent_as_the_key_is_401(
        self, client, db_session, developer, route
    ):
        created = _key(client, developer, ["sdk:ruleset"])
        stored = db_session.query(APIKey).filter(APIKey.id == created["id"]).one().key
        # What the list hands out is exactly what the row stores.
        assert stored in _hashes(_listed(client, created["key"]))

        accepted = _call(client, route, created["key"])
        assert accepted.status_code not in (401, 403), accepted.text

        refused = _call(client, route, stored)
        assert refused.status_code == 401, refused.text
        assert refused.json() == {"detail": "Invalid API Key"}
