"""
``GET /api/v1/sdk/ruleset`` against a real database.

Only ``deps.get_db`` is overridden: keys are created through
``POST /api/v1/api-keys`` and authenticated for real, so the scope check is the
one production runs. A ``dependency_overrides`` entry for ``get_api_key`` --
which some shared fixtures install -- is shown not to bypass it.

The last class stores every flag of ``tests/sdk-contract/ruleset-vectors.json``
and checks the served ruleset entries, and the answers of the public evaluate
endpoint (each value flag's ``value`` among them, #1497), against the file.

The ``schema`` parameter (beta) has the classes after it: schema 1 unchanged,
every value through the real key check, an ETag per format, the edges read
once, a staging key's schema 2 entries, and every flag of
``tests/sdk-contract/ruleset-vectors-2.json`` stored, its prerequisites
written directly as rows rather than through the API.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.sdk_scope import MISSING_SCOPE_DETAIL, OWNER_ROLE_DETAIL
from backend.app.api.v1.endpoints import sdk as sdk_route
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token, get_password_hash
from backend.app.main import app
from backend.app.models.api_key import APIKey
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.segment import (
    Segment,
    SegmentKind,
    SegmentMember,
    SegmentStatus,
)
from backend.app.models.user import User, UserRole
from backend.app.services.sdk_ruleset import canonical_json, ruleset_version
from backend.scripts.generate_ruleset_vectors import (
    MISSING_KEY,
    VECTOR_SEGMENT,
    VECTOR_SEGMENT_MEMBERS,
    VECTORS_2_PATH,
    VECTORS_PATH,
)
from backend.tests.integration.key_environments import configure, environment_key
from backend.tests.unit.api.test_sdk_ruleset_schema_parameter import TABLE
from backend.tests.unit.services.test_sdk_ruleset_vectors import DEFER
from backend.tests.unit.services.test_sdk_ruleset_vectors_2 import Reference2

pytestmark = pytest.mark.integration

URL = "/api/v1/sdk/ruleset"
KEYS = "/api/v1/api-keys"


@pytest.fixture(autouse=True)
def _local_fail_closed(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


def _make_user(db_session, role=UserRole.DEVELOPER, is_superuser=False):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"ruleset_{role.value}_{suffix}",
        email=f"ruleset_{role.value}_{suffix}@ruleset.test",
        full_name="Ruleset User",
        hashed_password=get_password_hash("Demo1234!"),
        is_active=True,
        is_superuser=is_superuser,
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
    body = {"name": f"ruleset-{uuid.uuid4().hex[:6]}"}
    if scopes is not None:
        body["scopes"] = scopes
    response = client.post(KEYS, json=body, headers=_auth(user))
    assert response.status_code == 201, response.text
    return response.json()


def _get(client, key=None, **headers):
    if key is not None:
        headers["X-API-Key"] = key
    return client.get(URL, headers=headers)


@pytest.fixture
def scoped_key(client, developer):
    return _key(client, developer, ["sdk:ruleset"])["key"]


# ---------------------------------------------------------------------------
# The scope
# ---------------------------------------------------------------------------


class TestScope:
    @pytest.mark.parametrize(
        "scopes",
        [None, [], ["read", "write"], ["SDK:RULESET"], ["xsdk:ruleset"]]
        + [["sdk:ruleset-ro"], ["sdk:*"], ["sdk"]],
        ids=repr,
    )
    def test_a_key_without_the_exact_scope_is_refused(self, client, developer, scopes):
        key = _key(client, developer, scopes)["key"]
        response = _get(client, key)
        assert response.status_code == 403
        assert response.json()["detail"] == MISSING_SCOPE_DETAIL

    @pytest.mark.parametrize("scopes", [["sdk:ruleset"], ["read", " sdk:ruleset "]])
    def test_a_key_with_the_scope_is_served(self, client, developer, scopes):
        key = _key(client, developer, scopes)["key"]
        assert _get(client, key).status_code == 200

    def test_a_stored_unnormalised_scope_string_is_parsed(
        self, client, db_session, developer
    ):
        created = _key(client, developer, ["read"])
        row = db_session.query(APIKey).filter(APIKey.id == created["id"]).one()
        row.scopes = "read, sdk:ruleset "
        db_session.commit()
        assert _get(client, created["key"]).status_code == 200

    def test_the_presented_key_decides_not_another_key_of_the_same_user(
        self, client, developer
    ):
        scoped = _key(client, developer, ["sdk:ruleset"])["key"]
        plain = _key(client, developer)["key"]
        assert _get(client, scoped).status_code == 200
        assert _get(client, plain).status_code == 403

    def test_no_key_or_an_unknown_key_is_401(self, client):
        assert _get(client).status_code == 401
        assert _get(client, "eptk_not-a-real-key").status_code == 401

    def test_a_deleted_key_is_401(self, client, developer):
        created = _key(client, developer, ["sdk:ruleset"])
        assert _get(client, created["key"]).status_code == 200
        client.delete(f"{KEYS}/{created['id']}", headers=_auth(developer))
        assert _get(client, created["key"]).status_code == 401

    def test_an_expired_or_inactive_key_is_401(self, client, db_session, developer):
        expired = _key(client, developer, ["sdk:ruleset"])
        inactive = _key(client, developer, ["sdk:ruleset"])
        rows = {
            row.id: row
            for row in db_session.query(APIKey).filter(
                APIKey.id.in_([expired["id"], inactive["id"]])
            )
        }
        rows[uuid.UUID(expired["id"])].expires_at = datetime.now(
            timezone.utc
        ) - timedelta(minutes=1)
        rows[uuid.UUID(inactive["id"])].is_active = False
        db_session.commit()
        assert _get(client, expired["key"]).status_code == 401
        assert _get(client, inactive["key"]).status_code == 401

    def test_an_inactive_owner_is_401(self, client, db_session, developer):
        key = _key(client, developer, ["sdk:ruleset"])["key"]
        developer.is_active = False
        db_session.commit()
        response = _get(client, key)
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid API Key"}

    def test_overriding_get_api_key_does_not_bypass_the_scope(self, client, developer):
        plain = _key(client, developer)["key"]
        app.dependency_overrides[deps.get_api_key] = lambda: developer
        try:
            assert _get(client, plain).status_code == 403
            assert _get(client).status_code == 401
        finally:
            app.dependency_overrides.pop(deps.get_api_key, None)


class TestOwnerRole:
    """A key with sdk:ruleset works only while its owner can change feature flags.

    Real keys, real roles, no dependency override: the owner is re-read on
    every request, so a demotion takes effect on the next poll.
    """

    @pytest.mark.parametrize(
        "role, superuser, expected",
        [
            (UserRole.VIEWER, True, 200),
            (UserRole.ADMIN, False, 200),
            (UserRole.DEVELOPER, False, 200),
            (UserRole.ANALYST, False, 403),
            (UserRole.VIEWER, False, 403),
        ],
        ids=["superuser", "admin", "developer", "analyst", "viewer"],
    )
    def test_only_an_owner_who_can_change_flags_is_served(
        self, client, db_session, role, superuser, expected
    ):
        if expected == 200:
            user = _make_user(db_session, role, is_superuser=superuser)
            key = _key(client, user, ["sdk:ruleset"])["key"]
        else:
            # ANALYST and VIEWER cannot create an sdk:ruleset key (#305), so
            # the key is made the way a demotion leaves one: created by a
            # DEVELOPER through the API, then the owner's role changed.
            user = _make_user(db_session, UserRole.DEVELOPER)
            key = _key(client, user, ["sdk:ruleset"])["key"]
            user.role = role
            db_session.commit()
            refused = client.post(
                KEYS,
                json={"name": "ruleset-refused", "scopes": ["sdk:ruleset"]},
                headers=_auth(user),
            )
            assert refused.status_code == 403, refused.text
        response = _get(client, key)
        assert response.status_code == expected
        if expected == 403:
            assert response.json()["detail"] == OWNER_ROLE_DETAIL

    def test_a_demoted_owners_key_stops_working(self, client, db_session, developer):
        key = _key(client, developer, ["sdk:ruleset"])["key"]
        assert _get(client, key).status_code == 200
        developer.role = UserRole.VIEWER
        db_session.commit()
        response = _get(client, key)
        assert response.status_code == 403
        assert response.json()["detail"] == OWNER_ROLE_DETAIL

    def test_a_key_acts_as_its_creator_not_another_user(self, client, db_session):
        # Two users of different roles; the key belongs to the older one.
        creator = _make_user(db_session, UserRole.DEVELOPER)
        key = _key(client, creator, ["sdk:ruleset"])["key"]
        other = _make_user(db_session, UserRole.VIEWER)
        assert other.created_at > creator.created_at
        assert _get(client, key).status_code == 200

        # Swap their roles: the creator's decides.
        creator.role, other.role = UserRole.VIEWER, UserRole.DEVELOPER
        db_session.commit()
        response = _get(client, key)
        assert response.status_code == 403
        assert response.json()["detail"] == OWNER_ROLE_DETAIL

        # A DEVELOPER again, then deactivated while the other stays active:
        # the key no longer signs anyone in.
        creator.role = UserRole.DEVELOPER
        db_session.commit()
        assert _get(client, key).status_code == 200
        creator.is_active = False
        db_session.commit()
        assert other.is_active
        assert _get(client, key).status_code == 401

    def test_a_stored_scope_on_a_viewers_key_is_refused(self, client, db_session):
        viewer = _make_user(db_session, UserRole.VIEWER)
        created = _key(client, viewer)
        row = db_session.query(APIKey).filter(APIKey.id == created["id"]).one()
        row.scopes = "sdk:ruleset"
        db_session.commit()
        response = _get(client, created["key"])
        assert response.status_code == 403
        assert response.json()["detail"] == OWNER_ROLE_DETAIL


# ---------------------------------------------------------------------------
# Versioning: ETag and If-None-Match
# ---------------------------------------------------------------------------


def _store(db_session, owner, **fields):
    flag = FeatureFlag(
        key=fields.pop("key", f"ruleset-{uuid.uuid4().hex[:10]}"),
        name=fields.pop("name", "Ruleset flag"),
        status=fields.pop("status", FeatureFlagStatus.ACTIVE),
        owner_id=owner.id,
        rollout_percentage=fields.pop("rollout_percentage", 10),
        targeting_rules=fields.pop("targeting_rules", None),
        **fields,
    )
    db_session.add(flag)
    db_session.commit()
    db_session.refresh(flag)
    return flag


class TestVersioning:
    def test_the_etag_is_the_body_version(
        self, client, db_session, developer, scoped_key
    ):
        _store(db_session, developer)
        response = _get(client, scoped_key)
        assert response.status_code == 200
        body = response.json()
        assert response.headers["etag"] == f'"{body["version"]}"'
        assert response.headers["cache-control"] == "private, no-cache"
        assert response.headers["content-type"].startswith("application/json")
        assert body["schema"] == 1 and body["bucketing"] == "md5-mod100-v1"

    @pytest.mark.parametrize(
        "header",
        ["{etag}", "W/{etag}", '"other", {etag}', "*", " {etag} "],
        ids=["exact", "weak", "list", "star", "spaces"],
    )
    def test_a_matching_if_none_match_is_304_with_no_body(
        self, client, scoped_key, header
    ):
        etag = _get(client, scoped_key).headers["etag"]
        response = _get(
            client, scoped_key, **{"If-None-Match": header.format(etag=etag)}
        )
        assert response.status_code == 304
        assert response.content == b""
        assert response.headers["etag"] == etag

    @pytest.mark.parametrize(
        "header",
        ['"deadbeef"', "", "{bare}", "W/"],
        ids=["other", "empty", "unquoted", "weak-empty"],
    )
    def test_a_non_matching_if_none_match_is_200(self, client, scoped_key, header):
        etag = _get(client, scoped_key).headers["etag"]
        response = _get(
            client, scoped_key, **{"If-None-Match": header.format(bare=etag.strip('"'))}
        )
        assert response.status_code == 200
        assert response.headers["etag"] == etag

    def test_a_scope_refusal_comes_before_the_etag(self, client, developer, scoped_key):
        etag = _get(client, scoped_key).headers["etag"]
        plain = _key(client, developer)["key"]
        response = _get(client, plain, **{"If-None-Match": etag})
        assert response.status_code == 403
        assert "etag" not in response.headers

    def test_an_evaluation_change_moves_the_etag_and_a_label_change_does_not(
        self, client, db_session, developer, scoped_key
    ):
        flag = _store(db_session, developer, rollout_percentage=10)
        first = _get(client, scoped_key).headers["etag"]

        flag.name = "Renamed"
        flag.description = "New description"
        flag.tags = ["relabelled"]
        db_session.commit()
        assert _get(client, scoped_key, **{"If-None-Match": first}).status_code == 304

        flag.rollout_percentage = 20
        db_session.commit()
        response = _get(client, scoped_key, **{"If-None-Match": first})
        assert response.status_code == 200
        assert response.headers["etag"] != first

        second = response.headers["etag"]
        db_session.delete(flag)
        db_session.commit()
        assert _get(client, scoped_key, **{"If-None-Match": second}).status_code == 200

    @pytest.mark.regression
    def test_a_value_change_moves_the_etag(
        self, client, db_session, developer, scoped_key
    ):
        """#1497 (B6): a 304 never keeps an old value, on or off, and the
        off value an inactive flag serves is in its entry too."""
        flag = _store(
            db_session,
            developer,
            value_type="string",
            on_value="Buy now",
            off_value="Purchase",
        )
        etag = _get(client, scoped_key).headers["etag"]
        for field, value, status in (
            ("on_value", "Pay now", FeatureFlagStatus.ACTIVE),
            ("off_value", "Order", FeatureFlagStatus.ACTIVE),
            ("off_value", "Checkout", FeatureFlagStatus.INACTIVE),
        ):
            flag.status = status
            db_session.commit()
            etag = _get(client, scoped_key).headers["etag"]
            setattr(flag, field, value)
            db_session.commit()
            response = _get(client, scoped_key, **{"If-None-Match": etag})
            assert response.status_code == 200, (field, status)
            assert response.headers["etag"] != etag
            (entry,) = [e for e in response.json()["flags"] if e["key"] == flag.key]
            assert entry[field] == value and entry["value_type"] == "string", entry
        assert set(entry) == {"key", "active", "value_type", "off_value"}


class TestQueries:
    @pytest.mark.regression
    def test_value_flags_add_no_query(self, client, db_session, developer, scoped_key):
        """PF-2: the route reads every column the builder needs in its one
        query (``load_only``), so the statements one request issues do not grow
        with the number of value flags: the same with 0, 1 and 20."""
        engine = db_session.get_bind()
        counts = {}
        stored = 0
        for total in (0, 1, 20):
            while stored < total:
                stored += 1
                _store(
                    db_session,
                    developer,
                    value_type="number",
                    on_value=stored,
                    off_value=-stored,
                )
            statements = []

            def count(conn, cursor, statement, parameters, context, executemany):
                statements.append(statement)

            # Once unmeasured, so a write the first request makes (the key's
            # last use) is not counted against one total only.
            assert _get(client, scoped_key).status_code == 200
            event.listen(engine, "before_cursor_execute", count)
            try:
                response = _get(client, scoped_key)
            finally:
                event.remove(engine, "before_cursor_execute", count)
            assert response.status_code == 200
            valued = [e for e in response.json()["flags"] if "on_value" in e]
            assert len(valued) >= total
            counts[total] = len(statements)
        assert counts[0] == counts[1] == counts[20], counts

    @pytest.mark.regression
    def test_flags_with_a_split_or_a_rule_value_add_no_query(
        self, client, db_session, developer, scoped_key
    ):
        """#2012: the split is among the columns that one query loads, so the
        statements do not grow with the flags that have one: the same with 0, 1
        and 20, every other one a rule's own value instead."""
        engine = db_session.get_bind()
        split = [{"value": v, "weight": w} for v, w in ((1, 50), (2, 30), (3, 20))]
        ruled = {
            "logical_operator": "AND",
            "groups": [
                {
                    "logical_operator": "AND",
                    "conditions": [
                        {"attribute": "plan", "operator": "equals", "value": "pro"}
                    ],
                }
            ],
            "value": 4,
        }
        counts, keys = {}, set()
        for total in (0, 1, 20):
            while len(keys) < total:
                own = (
                    {"split": split}
                    if len(keys) % 2 == 0
                    else {"targeting_rules": ruled}
                )
                flag = _store(
                    db_session,
                    developer,
                    value_type="number",
                    on_value=10,
                    off_value=2.5,
                    **own,
                )
                keys.add(flag.key)
            statements = []

            def count(conn, cursor, statement, parameters, context, executemany):
                statements.append(statement)

            # Once unmeasured, as above.
            assert _get(client, scoped_key).status_code == 200
            event.listen(engine, "before_cursor_execute", count)
            try:
                response = _get(client, scoped_key)
            finally:
                event.remove(engine, "before_cursor_execute", count)
            assert response.status_code == 200
            remote = {
                entry["key"]
                for entry in response.json()["flags"]
                if entry
                == {"key": entry["key"], "active": True, "evaluation": "remote"}
            }
            assert keys <= remote
            counts[total] = len(statements)
        assert counts[0] == counts[1] == counts[20], counts


# ---------------------------------------------------------------------------
# Contents
# ---------------------------------------------------------------------------


class TestContents:
    def test_every_owners_flags_and_nothing_else(
        self, client, db_session, developer, scoped_key
    ):
        other = _make_user(db_session, UserRole.ADMIN)
        mine = _store(
            db_session,
            developer,
            name="SENTINEL-NAME",
            description="SENTINEL-DESCRIPTION",
            tags=["SENTINEL-TAG"],
            variants={"on": "SENTINEL-VARIANT"},
            targeting_rules={
                "groups": [
                    {
                        "conditions": [
                            {"attribute": "plan", "operator": "equals", "value": "pro"}
                        ]
                    }
                ]
            },
        )
        theirs = _store(db_session, other, status=FeatureFlagStatus.INACTIVE)
        legacy = _store(
            db_session,
            other,
            targeting_rules=[{"type": "user_id", "user_ids": ["SENTINEL-USER"]}],
        )
        response = _get(client, scoped_key)
        assert response.status_code == 200
        entries = {entry["key"]: entry for entry in response.json()["flags"]}
        assert entries[mine.key]["evaluation"] == "local"
        assert entries[mine.key]["rules"][0]["match"]["groups"][0]["conditions"] == [
            {"attribute": "plan", "operator": "eq", "value": "pro"}
        ]
        assert entries[theirs.key] == {"key": theirs.key, "active": False}
        assert entries[legacy.key] == {
            "key": legacy.key,
            "active": True,
            "evaluation": "remote",
        }
        body = response.text
        for sentinel in ("SENTINEL", str(developer.id), str(other.id), developer.email):
            assert sentinel not in body

    def test_the_route_is_charged_at_the_sdk_rate(self):
        from backend.app.middleware.rate_limiter import resolve_rate_limit

        assert resolve_rate_limit(URL, 1234) == (1234, 60)


# ---------------------------------------------------------------------------
# The live-contract seed mints one plain and one scoped key
# ---------------------------------------------------------------------------


class TestContractSeed:
    def test_the_seed_writes_a_plain_and_a_scoped_key(
        self, client, db_session, developer, tmp_path, monkeypatch
    ):
        from backend.scripts import seed_sdk_contract as seed

        monkeypatch.setattr(seed, "LOCAL_KEY_FILE", tmp_path / ".api_key_local")
        name = f"sdk-contract-smoke-{uuid.uuid4().hex[:6]}"
        plain = seed.seed_api_key(
            db_session, developer, name=name, key_file=tmp_path / ".api_key"
        )
        scoped = seed.seed_local_api_key(db_session, developer)

        assert (tmp_path / ".api_key").read_text().strip() == plain
        assert (tmp_path / ".api_key_local").read_text().strip() == scoped
        assert _get(client, plain).status_code == 403
        assert _get(client, scoped).status_code == 200

        # The scoped key's owner must be able to change flags (a VIEWER is refused).
        viewer = _make_user(db_session, UserRole.VIEWER)
        with pytest.raises(SystemExit):
            seed.seed_local_api_key(db_session, viewer)

        # Idempotent: a second run keeps both keys.
        assert seed.seed_local_api_key(db_session, developer) == scoped
        assert (
            seed.seed_api_key(
                db_session, developer, name=name, key_file=tmp_path / ".api_key"
            )
            == plain
        )

    @pytest.mark.regression
    def test_the_seeds_staging_keys_pass_the_live_contracts_staging_row(
        self, client, db_session, developer, tmp_path, monkeypatch
    ):
        """#2011: the seed's own functions, and the runner's own
        ``check_staging``, with its two requests made to this application. The
        seed's other keys are production keys."""
        from backend.scripts import seed_sdk_contract as seed

        runner_path = (
            Path(__file__).resolve().parents[4]
            / "tests"
            / "sdk-contract"
            / "live"
            / "run_live_contract.py"
        )
        spec = importlib.util.spec_from_file_location("live_contract", runner_path)
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)

        for name in (
            "KEY_FILE",
            "LOCAL_KEY_FILE",
            "STAGING_KEY_FILE",
            "STAGING_LOCAL_KEY_FILE",
        ):
            monkeypatch.setattr(seed, name, tmp_path / name.lower())
        for name in (
            "SDK_CONTRACT_API_KEY",
            "SDK_CONTRACT_STAGING_API_KEY",
            "SDK_CONTRACT_LOCAL_STAGING_API_KEY",
        ):
            monkeypatch.delenv(name, raising=False)

        def ruleset(api_url, key, etag=""):
            answer = _get(client, key)
            return answer.status_code, dict(answer.headers), answer.content

        def evaluate(api_url, key, flag_key):
            answer = client.get(
                f"/api/v1/feature-flags/evaluate/{flag_key}",
                params={"user_id": "contract-user"},
                headers={"X-API-Key": key},
            )
            return answer.status_code, answer.json()

        monkeypatch.setattr(runner, "_ruleset_request", ruleset)
        monkeypatch.setattr(runner, "_evaluate_request", evaluate)

        def row():
            return runner.check_staging(
                "http://in-process",
                plain,
                seed.STAGING_KEY_FILE.read_text().strip(),
                seed.STAGING_LOCAL_KEY_FILE.read_text().strip(),
                seed.FLAG_KEY,
                seed.TARGETED_FLAG_KEY,
            )

        try:
            seed.seed_flag(db_session, developer)
            seed.seed_targeted_flag(db_session, developer)
            seed.seed_staging_settings(db_session)
            plain = seed.seed_api_key(
                db_session, developer, key_file=tmp_path / ".api_key"
            )
            seed.seed_staging_api_keys(db_session, developer)
            status, detail = row()
            assert status == "PASS", detail
            environments = dict(
                db_session.query(APIKey.name, APIKey.environment)
                .filter(APIKey.user_id == developer.id)
                .tuples()
                .all()
            )
            assert environments == {
                seed.API_KEY_NAME: "production",
                seed.STAGING_API_KEY_NAME: "staging",
                seed.STAGING_LOCAL_API_KEY_NAME: "staging",
            }

            # A second run puts an edited setting back, and keeps the keys.
            keys = [
                path.read_text()
                for path in (seed.STAGING_KEY_FILE, seed.STAGING_LOCAL_KEY_FILE)
            ]
            flag = (
                db_session.query(FeatureFlag)
                .filter(FeatureFlag.key == seed.FLAG_KEY)
                .one()
            )
            configure(db_session, flag, "staging", rollout_percentage=100)
            assert row()[0] == "FAIL"
            seed.seed_staging_settings(db_session)
            seed.seed_staging_api_keys(db_session, developer)
            assert row()[0] == "PASS"
            assert keys == [
                path.read_text()
                for path in (seed.STAGING_KEY_FILE, seed.STAGING_LOCAL_KEY_FILE)
            ]

            # A key of another environment under the seed's name is replaced.
            db_session.query(APIKey).filter(
                APIKey.name == seed.STAGING_API_KEY_NAME
            ).update({"environment": "production"}, synchronize_session=False)
            db_session.commit()
            assert row()[0] == "FAIL"
            seed.seed_staging_api_keys(db_session, developer)
            assert row()[0] == "PASS"
        finally:
            db_session.rollback()
            seed.reset(db_session)
        assert not seed.STAGING_KEY_FILE.exists()
        assert (
            db_session.query(APIKey).filter(APIKey.user_id == developer.id).count() == 0
        )


# ---------------------------------------------------------------------------
# The vectors, through the real routes and a real database
# ---------------------------------------------------------------------------


def _has_lone_surrogate(value) -> bool:
    if isinstance(value, str):
        return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)
    if isinstance(value, list):
        return any(_has_lone_surrogate(item) for item in value)
    if isinstance(value, dict):
        return any(
            _has_lone_surrogate(key) or _has_lone_surrogate(item)
            for key, item in value.items()
        )
    return False


#: The evaluate routes refuse a user_id longer than the evaluation can record
#: (#2176); the vectors keep a 300-character one, which local evaluation answers.
USER_ID_MAX_LENGTH = 255
TOO_LONG_USER_ID = {
    "detail": [
        {
            "type": "string_too_long",
            "loc": ["query", "user_id"],
            "msg": "String should have at most 255 characters",
            "ctx": {"max_length": 255},
        }
    ]
}


def _remove_prerequisites(db_session, keys) -> None:
    """The prerequisite rows of the flags with *keys*, either side: the
    database refuses to delete a flag another requires."""
    ids = select(FeatureFlag.id).where(FeatureFlag.key.in_(keys))
    db_session.query(FlagPrerequisite).filter(
        FlagPrerequisite.feature_flag_id.in_(ids)
        | FlagPrerequisite.prerequisite_flag_id.in_(ids)
    ).delete(synchronize_session=False)


class TestVectorsThroughTheRoutes:
    @pytest.fixture
    def stored_corpus(self, db_session, developer):
        vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        keys = [spec["key"] for spec in vectors["stored_flags"]]
        _remove_prerequisites(db_session, keys)
        db_session.query(FeatureFlag).filter(FeatureFlag.key.in_(keys)).delete(
            synchronize_session=False
        )
        stored = {}
        for spec in vectors["stored_flags"]:
            # A value flag's row carries its type and two values (#1497); a
            # boolean flag's spec names none, and its row stores NULL/NULL.
            stored[spec["key"]] = flag = FeatureFlag(
                key=spec["key"],
                name=spec["key"][:100],
                status=FeatureFlagStatus[spec["status"]],
                owner_id=developer.id,
                rollout_percentage=spec["rollout_percentage"],
                targeting_rules=spec["targeting_rules"],
                value_type=spec.get("value_type", "boolean"),
                on_value=spec.get("on_value"),
                off_value=spec.get("off_value"),
                split=spec.get("split"),
            )
            db_session.add(flag)
        db_session.flush()
        # The prerequisites (#2014), once every flag is stored.
        for spec in vectors["stored_flags"]:
            for entry in spec.get("prerequisites", ()):
                db_session.add(
                    FlagPrerequisite(
                        feature_flag_id=stored[spec["key"]].id,
                        prerequisite_flag_id=stored[entry["key"]].id,
                        requirement="on" if "is" in entry else "value",
                        required_value=entry.get("value"),
                    )
                )
        # The segment the segment flags name, stored with the members the
        # generator's stubbed resolver gives (#440), so the routes answer
        # them from the database as the vectors expect. The unknown one is
        # left absent.
        db_session.query(Segment).filter(
            Segment.id == uuid.UUID(VECTOR_SEGMENT)
        ).delete(synchronize_session=False)
        db_session.add(
            Segment(
                id=uuid.UUID(VECTOR_SEGMENT),
                name="Vector segment",
                kind=SegmentKind.ID_LIST.value,
                status=SegmentStatus.ACTIVE,
                owner_id=developer.id,
            )
        )
        db_session.flush()
        for member in VECTOR_SEGMENT_MEMBERS[VECTOR_SEGMENT]:
            db_session.add(
                SegmentMember(segment_id=uuid.UUID(VECTOR_SEGMENT), member_id=member)
            )
        db_session.commit()
        yield vectors
        db_session.rollback()
        db_session.query(Segment).filter(
            Segment.id == uuid.UUID(VECTOR_SEGMENT)
        ).delete(synchronize_session=False)
        # So that a later test may delete the flags they name.
        _remove_prerequisites(db_session, keys)
        db_session.commit()

    def test_the_served_entries_are_the_vectors_entries(
        self, client, stored_corpus, scoped_key
    ):
        served = {e["key"]: e for e in _get(client, scoped_key).json()["flags"]}
        for entry in stored_corpus["ruleset"]["flags"]:
            assert served[entry["key"]] == entry

    def test_the_evaluate_endpoint_gives_every_expected_answer(
        self, client, stored_corpus, scoped_key, monkeypatch
    ):
        """GET /feature-flags/evaluate/{key}, as the SDKs call it, per case.

        A case with an ill-formed string cannot be put in a URL at all (the
        SDKs' remote call fails before sending), so only well-formed cases go
        through HTTP; every ``must_local`` case is well-formed.

        The per-evaluation metric rows are not what this checks, and writing
        two thousand of them dominates the run, so that write is stubbed; the
        answer is computed by the unmodified route and service.
        """
        from backend.app.services.metrics_service import MetricsService

        monkeypatch.setattr(
            MetricsService, "record_flag_evaluation", staticmethod(lambda **_: None)
        )
        checked = values = skipped = refused = 0
        wrong = []
        for case in stored_corpus["cases"]:
            if _has_lone_surrogate(case["user_id"]) or _has_lone_surrogate(
                case["context"]
            ):
                assert not case["must_local"], case["id"]
                skipped += 1
                continue
            params = {"user_id": case["user_id"]}
            if case["context"] is not None:
                params["context"] = json.dumps(case["context"])
            response = client.get(
                f"/api/v1/feature-flags/evaluate/{quote(case['flag'], safe='')}",
                params=params,
                headers={"X-API-Key": scoped_key},
            )
            if len(case["user_id"]) > USER_ID_MAX_LENGTH:
                assert response.status_code == 422, (case["id"], response.text)
                assert response.json() == TOO_LONG_USER_ID, case["id"]
                refused += 1
                continue
            assert response.status_code == 200, (case["id"], response.text)
            answer = {k: response.json()[k] for k in ("enabled", "reason")}
            if answer != case["expected"]:
                wrong.append((case["id"], answer, case["expected"]))
            if "expected_value" in case:
                # #1497: the value as the route answers it, compared as JSON
                # text (so 1 is not true, and 10 is not 10.0).
                values += 1
                served = json.dumps(response.json()["value"], sort_keys=True)
                if served != json.dumps(case["expected_value"], sort_keys=True):
                    wrong.append((case["id"], served, case["expected_value"]))
            checked += 1
        assert not wrong, wrong[:10]
        # An exact accounting: every case went through HTTP or is one of the 11
        # lone-surrogate cases no client can send; of those sent, the 7 with a
        # 300-character user_id answered 422. A loop that quietly skipped
        # more (or fewer) cases would break this equation, which a bare
        # `checked >= must_local` let through.
        assert skipped == 11
        assert refused == 7
        total = len(stored_corpus["cases"])
        assert total == stored_corpus["counts"]["cases"] == 2566
        assert checked + skipped + refused == total
        assert checked >= stored_corpus["counts"]["must_local"]
        # Every value flag's case, all 51 of them well-formed, the 164 of the
        # flags with a split or a rule's own value (#2012), less the one of
        # those refused (split-string#25), and the 10 of the string flag that
        # requires another (#2014).
        assert values == 224


# ---------------------------------------------------------------------------
# The schema parameter (beta): ?schema=2
# ---------------------------------------------------------------------------

SCHEMA_REFUSAL = {"detail": "The ruleset schema must be 1 or 2."}

#: The flags whose schema 1 entries are pinned below, by fixed key: one of
#: each kind schema 2 changes, and one it does not.
PINNED_KEYS = (
    "schema-pin-bool",
    "schema-pin-json-off",
    "schema-pin-rule-value",
    "schema-pin-split",
)

_PRO = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [{"attribute": "plan", "operator": "equals", "value": "pro"}],
        }
    ],
}


def _query(client, query="", key=None, **headers):
    if key is not None:
        headers["X-API-Key"] = key
    return client.get(f"{URL}?{query}" if query else URL, headers=headers)


def _requires(db_session, flag, required, value=None) -> None:
    """A requirement row, written directly rather than through the API."""
    db_session.add(
        FlagPrerequisite(
            feature_flag_id=flag.id,
            prerequisite_flag_id=required.id,
            requirement="on" if value is None else "value",
            required_value=value,
        )
    )
    db_session.commit()


def _store_pinned(db_session, owner) -> None:
    _remove_prerequisites(db_session, list(PINNED_KEYS))
    db_session.query(FeatureFlag).filter(FeatureFlag.key.in_(PINNED_KEYS)).delete(
        synchronize_session=False
    )
    db_session.commit()
    _store(
        db_session,
        owner,
        key="schema-pin-bool",
        rollout_percentage=30,
        targeting_rules=_PRO,
    )
    _store(
        db_session,
        owner,
        key="schema-pin-json-off",
        status=FeatureFlagStatus.INACTIVE,
        value_type="json",
        on_value={"x": 1},
        off_value=["off"],
    )
    _store(
        db_session,
        owner,
        key="schema-pin-rule-value",
        rollout_percentage=0,
        value_type="number",
        on_value=1,
        off_value=2,
        targeting_rules={**_PRO, "value": 5},
    )
    _store(
        db_session,
        owner,
        key="schema-pin-split",
        rollout_percentage=40,
        value_type="string",
        on_value="on",
        off_value="off",
        split=[
            {"value": "a", "weight": 50},
            {"value": "b", "weight": 25},
            {"value": "c", "weight": 25},
        ],
    )


class TestSchemaOneUnchanged:
    @pytest.mark.regression
    def test_no_parameter_and_schema_1_serve_what_schema_1_served(
        self, client, db_session, developer, scoped_key
    ):
        """The same bytes and ETag for both, and the header and the pinned
        flags' entries are the ones schema 1 served before the parameter
        existed: no schema 2 field reaches them."""
        _store_pinned(db_session, developer)
        plain = _query(client, key=scoped_key)
        one = _query(client, "schema=1", key=scoped_key)
        assert plain.status_code == one.status_code == 200
        assert plain.content == one.content
        assert plain.headers["etag"] == one.headers["etag"]
        body = plain.json()
        assert plain.content == canonical_json(body).encode("ascii")
        content = {k: v for k, v in body.items() if k != "version"}
        assert plain.headers["etag"] == f'"{ruleset_version(content)}"'
        pinned = {
            "header": {k: v for k, v in content.items() if k != "flags"},
            "entries": [e for e in body["flags"] if e["key"] in PINNED_KEYS],
        }
        assert len(pinned["entries"]) == len(PINNED_KEYS)
        digest = hashlib.sha256(canonical_json(pinned).encode("ascii")).hexdigest()
        assert digest == SCHEMA_1_PINNED_DIGEST


#: The digest of schema 1's header and the pinned flags' entries, as schema 1
#: served them before the parameter existed.
SCHEMA_1_PINNED_DIGEST = (
    "58d456649245be253750fc1c223d2b529dacd5d8e5927a0de625fdbbfde4903a"
)


class TestTheSchemaParameter:
    @pytest.mark.parametrize(
        "query, schema", TABLE, ids=[q or "none" for q, _ in TABLE]
    )
    def test_each_value_through_the_real_key_check(
        self, client, scoped_key, query, schema
    ):
        response = _query(client, query, key=scoped_key)
        if schema is None:
            assert response.status_code == 422, response.text
            assert response.json() == SCHEMA_REFUSAL
            assert "etag" not in response.headers
        else:
            assert response.status_code == 200, response.text
            assert response.json()["schema"] == schema

    @pytest.mark.parametrize("query", ["schema=3", "schema=2", "schema=2&schema=2"])
    def test_no_key_or_an_unknown_key_is_401_first(self, client, query):
        response = _query(client, query)
        assert response.status_code == 401
        assert response.json() == {"detail": "API key missing"}
        response = _query(client, query, key="eptk_not-a-real-key")
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid API Key"}

    @pytest.mark.parametrize("query", ["schema=3", "schema=2", "schema="])
    def test_a_key_without_the_scope_is_403_first(self, client, developer, query):
        plain = _key(client, developer)["key"]
        response = _query(client, query, key=plain)
        assert response.status_code == 403
        assert response.json()["detail"] == MISSING_SCOPE_DETAIL

    @pytest.mark.regression
    def test_an_etag_answers_304_only_for_its_own_format(self, client, scoped_key):
        one = _query(client, key=scoped_key)
        two = _query(client, "schema=2", key=scoped_key)
        assert (one.status_code, two.status_code) == (200, 200)
        assert two.json()["schema"] == 2
        assert two.json()["split_bucketing"] == "md5-mod100-split-v1"
        assert one.headers["etag"] != two.headers["etag"]
        for query, etag in (
            ("schema=2", one.headers["etag"]),
            ("", two.headers["etag"]),
            ("schema=1", two.headers["etag"]),
        ):
            response = _query(client, query, key=scoped_key, **{"If-None-Match": etag})
            assert response.status_code == 200, (query, etag)
        response = _query(
            client, "schema=2", key=scoped_key, **{"If-None-Match": two.headers["etag"]}
        )
        assert response.status_code == 304
        assert response.content == b""
        assert response.headers["etag"] == two.headers["etag"]

    @pytest.mark.regression
    def test_a_failed_read_of_the_prerequisites_fails_the_request(
        self, client, scoped_key, monkeypatch
    ):
        """Never a schema 2 document without them: 500, and nothing served."""

        def broken(db, flags):
            raise RuntimeError("the read failed")

        monkeypatch.setattr(sdk_route, "prerequisites_of", broken)
        response = _query(client, "schema=2", key=scoped_key)
        assert response.status_code == 500
        assert b'"flags"' not in response.content
        assert "etag" not in response.headers
        assert _query(client, key=scoped_key).status_code == 200


class TestStatements:
    @pytest.mark.regression
    def test_both_formats_issue_the_same_statements_whatever_the_flags_require(
        self, client, db_session, developer, scoped_key
    ):
        """The edges are read in one statement, never per flag: the same
        number of statements for schema 1 and 2, with 0, 1 and 20 flags that
        require another."""
        engine = db_session.get_bind()
        flags = [_store(db_session, developer, rollout_percentage=50)]
        counts = {}
        try:
            for total in (0, 1, 20):
                while len(flags) < total + 1:
                    flag = _store(db_session, developer, rollout_percentage=50)
                    _requires(db_session, flag, flags[-1])
                    flags.append(flag)
                for query in ("", "schema=2"):
                    statements = []

                    def count(conn, cursor, statement, parameters, context, many):
                        statements.append(statement)

                    # Once unmeasured, as above.
                    assert _query(client, query, key=scoped_key).status_code == 200
                    event.listen(engine, "before_cursor_execute", count)
                    try:
                        response = _query(client, query, key=scoped_key)
                    finally:
                        event.remove(engine, "before_cursor_execute", count)
                    assert response.status_code == 200
                    counts[(query or "schema=1", total)] = len(statements)
            assert len(set(counts.values())) == 1, counts
        finally:
            _remove_prerequisites(db_session, [flag.key for flag in flags])
            db_session.commit()


class TestStagingKey:
    def test_a_staging_keys_schema_2_entries_answer_as_staging_does(
        self, client, db_session, developer
    ):
        """Rules, rollout and split are each environment's: a staging key's
        schema 2 entries, evaluated locally, give staging's /evaluate answers."""
        split = [
            {"value": "a", "weight": 34},
            {"value": "b", "weight": 33},
            {"value": "c", "weight": 33},
        ]
        valued = _store(
            db_session,
            developer,
            rollout_percentage=100,
            value_type="string",
            on_value="on",
            off_value="off",
            split=split,
        )
        gate = _store(db_session, developer, rollout_percentage=100)
        dependent = _store(db_session, developer, rollout_percentage=100)
        try:
            _requires(db_session, dependent, gate)
            _requires(db_session, valued, gate)
            staging_split = [
                {"value": "x", "weight": 50},
                {"value": "y", "weight": 50},
                {"value": "z", "weight": 0},
            ]
            configure(
                db_session,
                valued,
                "staging",
                rollout_percentage=70,
                split=staging_split,
                targeting_rules={**_PRO, "value": "pro-copy"},
            )
            configure(db_session, gate, "staging", rollout_percentage=50)
            configure(db_session, dependent, "staging", rollout_percentage=100)
            key = environment_key(db_session, developer, "staging", "sdk:ruleset")
            document = client.get(f"{URL}?schema=2", headers=key).json()
            entries = {e["key"]: e for e in document["flags"]}
            assert entries[valued.key]["split"] == staging_split
            assert entries[valued.key]["prerequisites"] == [
                {"key": gate.key, "is": "on"}
            ]
            vectors = json.loads(VECTORS_2_PATH.read_text(encoding="utf-8"))
            reference = Reference2({**vectors, "ruleset": document})
            local = {flag.key: 0 for flag in (valued, gate, dependent)}
            for index in range(20):
                for context in ({"plan": "pro"}, {"plan": "free"}):
                    for flag in (valued, gate, dependent):
                        mine = reference.answer(flag.key, f"user-{index}", context, 0)
                        assert mine is not DEFER, flag.key
                        answer = client.get(
                            f"/api/v1/feature-flags/evaluate/{flag.key}",
                            params={
                                "user_id": f"user-{index}",
                                "context": json.dumps(context),
                            },
                            headers=key,
                        ).json()
                        assert {
                            k: answer[k] for k in ("enabled", "reason", "value")
                        } == mine
                        local[flag.key] += 1
            assert local == {flag.key: 40 for flag in (valued, gate, dependent)}
        finally:
            _remove_prerequisites(db_session, [valued.key, gate.key, dependent.key])
            db_session.commit()


#: The one flag of ruleset-vectors-2.json no database can hold: it requires a
#: flag the file does not have, which the foreign key refuses.
NOT_STORED = {"s2-missing"}


class TestVectors2ThroughTheRoutes:
    @pytest.fixture
    def stored_corpus(self, db_session, developer):
        vectors = json.loads(VECTORS_2_PATH.read_text(encoding="utf-8"))
        specs = {spec["key"]: spec for spec in vectors["stored_flags"]}
        unstorable = {
            key
            for key, spec in specs.items()
            if any(entry["key"] not in specs for entry in spec.get("prerequisites", ()))
        }
        assert unstorable == NOT_STORED
        assert {entry["key"] for entry in specs["s2-missing"]["prerequisites"]} == {
            MISSING_KEY
        }
        keys = [key for key in specs if key not in NOT_STORED]
        _remove_prerequisites(db_session, list(specs))
        db_session.query(FeatureFlag).filter(FeatureFlag.key.in_(list(specs))).delete(
            synchronize_session=False
        )
        stored = {}
        for key in keys:
            spec = specs[key]
            stored[key] = flag = FeatureFlag(
                key=key,
                name=key[:100],
                status=FeatureFlagStatus[spec["status"]],
                owner_id=developer.id,
                rollout_percentage=spec["rollout_percentage"],
                targeting_rules=spec["targeting_rules"],
                value_type=spec.get("value_type", "boolean"),
                on_value=spec.get("on_value"),
                off_value=spec.get("off_value"),
                split=spec.get("split"),
            )
            db_session.add(flag)
        db_session.flush()
        # Every requirement as a row written directly, not through the API:
        # the cycle, the 21 and the boolean flag required by value among them.
        for key in keys:
            for entry in specs[key].get("prerequisites", ()):
                db_session.add(
                    FlagPrerequisite(
                        feature_flag_id=stored[key].id,
                        prerequisite_flag_id=stored[entry["key"]].id,
                        requirement="on" if "is" in entry else "value",
                        required_value=entry.get("value"),
                    )
                )
        db_session.query(Segment).filter(
            Segment.id == uuid.UUID(VECTOR_SEGMENT)
        ).delete(synchronize_session=False)
        db_session.add(
            Segment(
                id=uuid.UUID(VECTOR_SEGMENT),
                name="Vector segment",
                kind=SegmentKind.ID_LIST.value,
                status=SegmentStatus.ACTIVE,
                owner_id=developer.id,
            )
        )
        db_session.flush()
        for member in VECTOR_SEGMENT_MEMBERS[VECTOR_SEGMENT]:
            db_session.add(
                SegmentMember(segment_id=uuid.UUID(VECTOR_SEGMENT), member_id=member)
            )
        db_session.commit()
        yield vectors
        db_session.rollback()
        db_session.query(Segment).filter(
            Segment.id == uuid.UUID(VECTOR_SEGMENT)
        ).delete(synchronize_session=False)
        _remove_prerequisites(db_session, list(specs))
        db_session.commit()

    def test_the_served_schema_2_entries_are_the_vectors_entries(
        self, client, stored_corpus, scoped_key
    ):
        response = _query(client, "schema=2", key=scoped_key)
        assert response.status_code == 200
        served = {e["key"]: e for e in response.json()["flags"]}
        compared = 0
        for entry in stored_corpus["ruleset"]["flags"]:
            if entry["key"] in NOT_STORED:
                continue
            assert served[entry["key"]] == entry
            compared += 1
        assert compared == stored_corpus["counts"]["flags"] - len(NOT_STORED)

    def test_the_evaluate_endpoint_gives_every_expected_answer(
        self, client, stored_corpus, scoped_key, monkeypatch
    ):
        """As for the first file: every case a client can send, through
        GET /feature-flags/evaluate/{key}, but the flag no database holds."""
        from backend.app.services.metrics_service import MetricsService

        monkeypatch.setattr(
            MetricsService, "record_flag_evaluation", staticmethod(lambda **_: None)
        )
        checked = values = skipped = refused = not_stored = 0
        wrong = []
        for case in stored_corpus["cases"]:
            if case["flag"] in NOT_STORED:
                not_stored += 1
                continue
            if _has_lone_surrogate(case["user_id"]) or _has_lone_surrogate(
                case["context"]
            ):
                assert not case["must_local"], case["id"]
                skipped += 1
                continue
            params = {"user_id": case["user_id"]}
            if case["context"] is not None:
                params["context"] = json.dumps(case["context"])
            response = client.get(
                f"/api/v1/feature-flags/evaluate/{quote(case['flag'], safe='')}",
                params=params,
                headers={"X-API-Key": scoped_key},
            )
            if len(case["user_id"]) > USER_ID_MAX_LENGTH:
                assert response.status_code == 422, (case["id"], response.text)
                refused += 1
                continue
            assert response.status_code == 200, (case["id"], response.text)
            answer = {k: response.json()[k] for k in ("enabled", "reason")}
            if answer != case["expected"]:
                wrong.append((case["id"], answer, case["expected"]))
            if "expected_value" in case:
                values += 1
                served = json.dumps(response.json()["value"], sort_keys=True)
                if served != json.dumps(case["expected_value"], sort_keys=True):
                    wrong.append((case["id"], served, case["expected_value"]))
            checked += 1
        assert not wrong, wrong[:10]
        total = len(stored_corpus["cases"])
        assert total == stored_corpus["counts"]["cases"] == 2806
        assert (skipped, refused, not_stored) == (11, 7, 4)
        assert checked + skipped + refused + not_stored == total
        assert values == VECTORS_2_VALUES_SENT


#: The cases of a string, number or json flag sent above: the first file's
#: 224 and the schema 2 flags' 119.
VECTORS_2_VALUES_SENT = 343
