"""GET /api/v1/export/flags (#2216, beta): the flag document export.

Every request is a real one: real ``User`` rows, a real local JWT from
``create_local_access_token``, and no dependency override but ``deps.get_db``,
which gives each request its own session, as production does. The document
holds every flag of the database and every segment that is not archived, and
earlier tests of the session leave theirs, so each test here starts with none
(``no_flags_or_segments``).

The role cells of the export (superuser, ADMIN and DEVELOPER admitted; ANALYST,
VIEWER and no role refused) are in ``test_experiment_data_read_rule.py``'s
table; this file holds what the export reads and sends.
"""

from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.permissions import ROLE_PERMISSIONS, Action, ResourceType
from backend.app.core.security import create_local_access_token
from backend.app.db import request_sessions
from backend.app.main import MAX_REQUEST_BODY_SIZE, app
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.segment import Segment, SegmentMember, SegmentStatus
from backend.app.models.user import User, UserRole
from backend.app.services import flag_document as flag_document_service
from backend.app.services.flag_document import REASON_CODES, validate_document

# The read-rule tests' autouse fixture: the local JWT path, with the
# development sign-in off, and no cache.
from backend.tests.integration.api.test_experiment_data_read_rule import (
    _local_sign_in,
)

pytestmark = [pytest.mark.integration]

SCHEMA = "test_experimentation"
EXPORT = "/api/v1/export/flags"
FORBIDDEN = (
    "Exporting the flag document needs the permission to change feature flags "
    "and experiments: the ADMIN and DEVELOPER roles, or a custom role or direct "
    "grant of both feature_flag (update) and experiment (update)."
)
#: The tables the document is read from: none is read for a refused caller.
DOCUMENT_TABLES = (
    "feature_flags",
    "flag_environment_settings",
    "flag_prerequisites",
    "segments",
    "segment_members",
)

ENVELOPE_KEYS = {
    "format",
    "format_version",
    "source",
    "bucketing",
    "conversion",
    "segments",
    "flags",
}
FLAG_KEYS = {
    "key",
    "name",
    "description",
    "tags",
    "value_type",
    "on_value",
    "off_value",
    "archived",
    "prerequisites",
    "environments",
}
ENVIRONMENT_KEYS = {"is_active", "rollout_percentage", "targeting_rules", "split"}
SEGMENT_KEYS = {"id", "name", "description", "kind", "status"}

ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE
ARCHIVED = FeatureFlagStatus.ARCHIVED


def _rules_naming(segment_id):
    return {
        "logical_operator": "AND",
        "groups": [
            {
                "logical_operator": "AND",
                "conditions": [
                    {
                        "attribute": "segment",
                        "operator": "in_segment",
                        "value": str(segment_id),
                    }
                ],
            }
        ],
    }


COUNTRY_RULES = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {"attribute": "country", "operator": "equals", "value": "US"}
            ],
        }
    ],
}


# --- fixtures -----------------------------------------------------------------


def _session(engine):
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    session.execute(text(f"SET search_path TO {SCHEMA}"))
    return session


@pytest.fixture(scope="module")
def people(test_db):
    """One real user per caller; ``no_role`` has users.role NULL."""
    session = _session(test_db)
    suffix = uuid.uuid4().hex[:8]
    callers = {
        "superuser": (UserRole.ADMIN, True),
        "admin": (UserRole.ADMIN, False),
        "developer": (UserRole.DEVELOPER, False),
        "analyst": (UserRole.ANALYST, False),
        "viewer": (UserRole.VIEWER, False),
        "no_role": (UserRole.VIEWER, False),
    }
    users = {}
    for name, (role, is_superuser) in callers.items():
        users[name] = User(
            username=f"flagdoc_{name}_{suffix}",
            email=f"flagdoc_{name}_{suffix}@flag-document.test",
            full_name="Flag Document Export",
            hashed_password="unused: these users sign in by token only",
            is_active=True,
            is_superuser=is_superuser,
            role=role,
        )
        session.add(users[name])
    session.commit()
    session.execute(
        text("UPDATE users SET role = NULL WHERE id = :id"),
        {"id": users["no_role"].id},
    )
    session.commit()
    session.refresh(users["no_role"])
    assert users["no_role"].role is None
    try:
        yield users
    finally:
        session.close()


@pytest.fixture(autouse=True)
def no_flags_or_segments(db_session):
    """No flag and no segment: the document is exactly what a test writes."""
    for statement in (
        "DELETE FROM flag_prerequisites",
        "DELETE FROM feature_flags",
        "DELETE FROM segments",
    ):
        db_session.execute(text(statement))
    db_session.commit()


def _get_db(engine, registered):
    """``deps.get_db`` on the test engine: a session per request, registered
    as production registers it (so the route class ends its transaction
    before the handler runs) or not (as the read-rule tests' override)."""

    async def get_db():
        session = _session(engine)
        if registered:
            request_sessions.register(session)
        try:
            yield session
        finally:
            session.close()
            if registered:
                request_sessions.unregister(session)

    return get_db


@contextmanager
def _client(db_session, registered=False):
    app.dependency_overrides[deps.get_db] = _get_db(db_session.get_bind(), registered)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def client(db_session):
    with _client(db_session) as client:
        yield client


@contextmanager
def _statements(engine):
    """Every statement *engine* sends while the block runs."""
    seen = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _export(client, user):
    return client.get(EXPORT, headers=_auth(user))


# --- data ---------------------------------------------------------------------


def _flag(db, key, status=INACTIVE, **fields):
    flag = FeatureFlag(
        key=key,
        name=fields.pop("name", f"Flag {key}"),
        status=status,
        rollout_percentage=fields.pop("rollout_percentage", 0),
        **fields,
    )
    db.add(flag)
    db.commit()
    return flag


def _segment(db, name, kind="rules", status=SegmentStatus.ACTIVE, members=()):
    segment = Segment(
        name=name,
        kind=kind,
        status=status,
        rules=COUNTRY_RULES if kind == "rules" else None,
    )
    db.add(segment)
    db.flush()
    for member in members:
        db.add(SegmentMember(segment_id=segment.id, member_id=member))
    db.commit()
    return segment


def _set_status(engine, model, row_id, status):
    """A status written from another connection, committed at once."""
    session = _session(engine)
    try:
        row = session.get(model, row_id)
        row.status = status
        session.commit()
    finally:
        session.close()


def _seeded(db):
    """Three flags (boolean, string with a split and staging settings, json),
    a rules segment a flag's rule names, an ID-list segment of five members,
    and a prerequisite."""
    rules_segment = _segment(db, "Country US")
    id_list = _segment(
        db,
        "Beta testers",
        kind="id_list",
        members=[f"tester-{i}" for i in (5, 3, 1, 4, 2)],
    )
    banner = _flag(
        db,
        "banner",
        status=ACTIVE,
        rollout_percentage=40,
        targeting_rules=_rules_naming(rules_segment.id),
        tags=["ui"],
    )
    copy = _flag(
        db,
        "checkout-copy",
        status=ACTIVE,
        rollout_percentage=100,
        value_type="string",
        on_value="new",
        off_value="old",
        split=[
            {"value": "new", "weight": 50},
            {"value": "short", "weight": 30},
            {"value": "long", "weight": 20},
        ],
        description="The checkout button's words",
    )
    db.add(
        FlagEnvironmentSetting(
            feature_flag_id=copy.id,
            environment="staging",
            is_active=True,
            rollout_percentage=10,
            targeting_rules=_rules_naming(id_list.id),
        )
    )
    theme = _flag(
        db,
        "theme",
        value_type="json",
        on_value={"color": "blue"},
        off_value={"color": "grey"},
    )
    db.add(
        FlagPrerequisite(
            feature_flag_id=banner.id,
            prerequisite_flag_id=copy.id,
            requirement="value",
            required_value="new",
        )
    )
    db.commit()
    return {
        "rules_segment": rules_segment,
        "id_list": id_list,
        "flags": (banner, copy, theme),
    }


# --- what an admitted caller gets ---------------------------------------------


@pytest.mark.parametrize(
    "registered", [False, True], ids=["test-session", "request-session"]
)
def test_an_admin_gets_the_document_as_a_file(db_session, people, registered):
    """200 with the file's name, no-store, and a document that validates. The
    request session runs both ways: registered, as production's get_db does
    (the route class ends its transaction before the handler), and not."""
    seeded = _seeded(db_session)
    with _client(db_session, registered=registered) as client:
        response = _export(client, people["admin"])
    assert response.status_code == 200, response.text
    assert (
        response.headers["content-disposition"]
        == "attachment; filename=controlvar-flags.json"
    )
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    document = json.loads(response.content)
    assert validate_document(document) == []
    assert [flag["key"] for flag in document["flags"]] == [
        "banner",
        "checkout-copy",
        "theme",
    ]
    assert [segment["id"] for segment in document["segments"]] == sorted(
        str(seeded[name].id) for name in ("rules_segment", "id_list")
    )
    banner = document["flags"][0]
    assert banner["prerequisites"] == [{"key": "checkout-copy", "value": "new"}]
    copy = document["flags"][1]
    assert copy["environments"]["staging"]["is_active"] is True
    assert copy["environments"]["staging"]["rollout_percentage"] == 10
    assert copy["environments"]["development"] == {
        "is_active": False,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    (id_list,) = [s for s in document["segments"] if s["kind"] == "id_list"]
    assert id_list["members"] == [f"tester-{i}" for i in range(1, 6)]
    assert document["bucketing"] == {
        "rollout": "md5-mod100-v1",
        "split": "md5-mod100-split-v1",
    }
    assert document["source"] == {"tool": "controlvar", "version": settings.VERSION}
    assert document["conversion"] is None


def test_the_200_is_never_stored_by_a_cache(client, db_session, people):
    """The file holds ID-list members, so the answer says no-store."""
    _segment(db_session, "Listed", kind="id_list", members=["one"])
    response = _export(client, people["developer"])
    assert response.status_code == 200, response.text
    assert response.headers.get("cache-control") == "no-store"


def test_the_document_holds_exactly_these_fields(client, db_session, people):
    """No id, owner, default_value, variants or workspace: the key sets are
    exact at every level, and each segment kind has only its own field."""
    _seeded(db_session)
    _flag(db_session, "with-variants", variants={"a": 1}, owner_id=people["admin"].id)
    response = _export(client, people["superuser"])
    assert response.status_code == 200, response.text
    document = json.loads(response.content)
    assert set(document) == ENVELOPE_KEYS
    assert set(document["source"]) == {"tool", "version"}
    assert set(document["bucketing"]) == {"rollout", "split"}
    for flag in document["flags"]:
        assert set(flag) == FLAG_KEYS, flag["key"]
        assert set(flag["environments"]) == {"production", "staging", "development"}
        for settings_there in flag["environments"].values():
            assert set(settings_there) == ENVIRONMENT_KEYS
    kinds = {}
    for segment in document["segments"]:
        kinds[segment["kind"]] = set(segment)
    assert kinds == {
        "rules": SEGMENT_KEYS | {"rules"},
        "id_list": SEGMENT_KEYS | {"members"},
    }
    assert str(people["admin"].id) not in response.text


def test_two_exports_are_byte_equal_and_sorted(client, db_session, people):
    """Flags written z, a, m with one created_at, and rules whose keys were
    sent in two orders: the bytes are sorted by key at every level, and a
    second export is byte-equal."""
    for key in ("z-flag", "a-flag", "m-flag"):
        _flag(
            db_session,
            key,
            targeting_rules=(
                {"groups": COUNTRY_RULES["groups"], "logical_operator": "AND"}
                if key == "a-flag"
                else dict(COUNTRY_RULES)
            ),
        )
    db_session.execute(
        text("UPDATE feature_flags SET created_at = '2026-01-01T00:00:00'")
    )
    db_session.commit()
    first = _export(client, people["admin"])
    second = _export(client, people["admin"])
    assert first.status_code == 200, first.text
    assert first.content == second.content
    document = json.loads(first.content)
    assert [flag["key"] for flag in document["flags"]] == ["a-flag", "m-flag", "z-flag"]
    canonical = json.dumps(
        document, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False
    )
    assert first.content == (canonical + "\n").encode("utf-8")


@pytest.fixture
def members_compared_without_punctuation(test_db, db_session):
    """``segment_members.member_id`` under an ICU collation that ignores
    punctuation, as glibc's en_US.UTF-8 does (``new-ui`` after
    ``newsletter``); restored afterwards, also when the test fails."""
    column = f"{SCHEMA}.segment_members"
    collation = f"{SCHEMA}.fd2216_shifted"
    with test_db.begin() as conn:
        conn.execute(
            text(
                f"CREATE COLLATION IF NOT EXISTS {collation} "
                "(provider = icu, locale = 'en-US-u-ka-shifted')"
            )
        )
        conn.execute(
            text(
                f"ALTER TABLE {column} ALTER COLUMN member_id TYPE varchar(255) "
                f"COLLATE {collation}"
            )
        )
        shifted = conn.execute(
            text(f"SELECT 'a-new-ui' COLLATE {collation} > 'a-newsletter'")
        ).scalar()
    try:
        assert shifted, "the collation does not ignore punctuation: no probe"
        yield
    finally:
        db_session.rollback()
        with test_db.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '30s'"))
            conn.execute(
                text(
                    f"ALTER TABLE {column} ALTER COLUMN member_id TYPE varchar(255) "
                    'COLLATE "default"'
                )
            )
            conn.execute(text(f"DROP COLLATION IF EXISTS {collation}"))


@pytest.mark.regression
def test_members_are_in_pythons_order_whatever_the_collation(
    client, db_session, people, members_compared_without_punctuation
):
    """The members are sorted by their characters' codes, so a database
    that orders ``new-ui`` after ``newsletter`` changes nothing."""
    members = ["a-newsletter", "a-new-ui", "b", "a-new_ui"]
    _segment(db_session, "Punctuated", kind="id_list", members=members)
    response = _export(client, people["admin"])
    assert response.status_code == 200, response.text
    (segment,) = json.loads(response.content)["segments"]
    assert segment["members"] == sorted(members)
    assert segment["members"].index("a-new-ui") < segment["members"].index(
        "a-newsletter"
    )


def test_archived_flags_are_in_it_and_archived_segments_are_not(
    client, db_session, people
):
    archived_flag = _flag(db_session, "retired", status=ARCHIVED)
    kept = _segment(db_session, "Kept")
    gone = _segment(db_session, "Gone", status=SegmentStatus.ARCHIVED)
    response = _export(client, people["admin"])
    assert response.status_code == 200, response.text
    document = json.loads(response.content)
    (flag,) = document["flags"]
    assert flag["key"] == archived_flag.key
    assert flag["archived"] is True
    assert all(
        not settings_there["is_active"]
        for settings_there in flag["environments"].values()
    )
    assert [segment["id"] for segment in document["segments"]] == [str(kept.id)]
    assert str(gone.id) not in response.text


# --- who may export, and what a refused caller costs ----------------------------


def _touched(statements):
    return {
        table
        for table in DOCUMENT_TABLES
        for statement in statements
        if re.search(rf"\b{table}\b", statement)
    }


@pytest.mark.parametrize("caller", ["analyst", "viewer", "no_role"])
def test_a_refused_caller_reads_no_flag_or_segment(
    client, db_session, test_db, people, caller
):
    """403 with the fixed sentence, before any of the document's tables is
    read; the positive control is an ADMIN, for whom all five are read."""
    _seeded(db_session)
    with _statements(test_db) as refused_statements:
        refused = _export(client, people[caller])
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == FORBIDDEN
    assert _touched(refused_statements) == set()

    with _statements(test_db) as admitted_statements:
        admitted = _export(client, people["admin"])
    assert admitted.status_code == 200, admitted.text
    assert _touched(admitted_statements) == set(DOCUMENT_TABLES)


def test_no_token_is_answered_401(client):
    """Also the guard of every cell here: with the development sign-in on, a
    request with no token would be served, and this would answer 200."""
    assert client.get(EXPORT).status_code == 401


#: The role's actions on (experiments, feature flags) -> the answer.
ONE_OF_THE_TWO = {
    "both": (None, None, 200),
    "flags_only": (
        [Action.CREATE, Action.READ, Action.DELETE, Action.LIST],
        None,
        403,
    ),
    "experiments_only": (
        None,
        [Action.CREATE, Action.READ, Action.DELETE, Action.LIST],
        403,
    ),
}


@pytest.mark.parametrize("case", list(ONE_OF_THE_TWO))
def test_the_export_needs_update_on_flags_and_on_experiments(
    client, db_session, people, monkeypatch, case
):
    """A DEVELOPER whose role has lost UPDATE on experiments, or on feature
    flags, is refused: changing flags alone, or segments alone, is not
    enough."""
    experiment_actions, flag_actions, expected = ONE_OF_THE_TWO[case]
    if experiment_actions is not None:
        monkeypatch.setitem(
            ROLE_PERMISSIONS[UserRole.DEVELOPER],
            ResourceType.EXPERIMENT,
            experiment_actions,
        )
    if flag_actions is not None:
        monkeypatch.setitem(
            ROLE_PERMISSIONS[UserRole.DEVELOPER],
            ResourceType.FEATURE_FLAG,
            flag_actions,
        )
    response = _export(client, people["developer"])
    assert response.status_code == expected, response.text
    if expected == 403:
        assert response.json()["detail"] == FORBIDDEN


# --- the reads ------------------------------------------------------------------


def _reads(statements):
    """The statements after the snapshot's SET TRANSACTION."""
    (start,) = [
        index
        for index, statement in enumerate(statements)
        if statement.startswith("SET TRANSACTION")
    ]
    return statements[start + 1 :]


def test_the_reads_do_not_grow_with_the_flags(client, db_session, test_db, people):
    """Five statements after the snapshot, for 3 flags as for 30."""
    counts = []
    for start, total in ((0, 3), (3, 30)):
        for index in range(start, total):
            _flag(
                db_session,
                f"many-{index:02d}",
                status=ACTIVE,
                targeting_rules=dict(COUNTRY_RULES),
            )
        with _statements(test_db) as statements:
            response = _export(client, people["admin"])
        assert response.status_code == 200, response.text
        assert len(json.loads(response.content)["flags"]) == total
        counts.append(len(_reads(statements)))
    assert counts == [5, 5]


@pytest.mark.regression
def test_the_document_is_read_from_one_snapshot(
    client, db_session, test_db, people, monkeypatch
):
    """A segment archived from another connection after the flags were read
    is still in the document, as the flags that name it saw it: one
    REPEATABLE READ, READ ONLY snapshot. Without one, the flag would name a
    segment the document lacks."""
    segment = _segment(db_session, "Archived meanwhile")
    _flag(
        db_session,
        "uses-it",
        status=ACTIVE,
        targeting_rules=_rules_naming(segment.id),
    )
    real = flag_document_service.prerequisites_of
    seen = []

    def archive_after_the_flags(db, flags):
        graph = real(db, flags)
        seen.append(
            (
                db.execute(text("SHOW transaction_isolation")).scalar(),
                db.execute(text("SHOW transaction_read_only")).scalar(),
            )
        )
        _set_status(test_db, Segment, segment.id, SegmentStatus.ARCHIVED)
        return graph

    monkeypatch.setattr(
        flag_document_service, "prerequisites_of", archive_after_the_flags
    )
    response = _export(client, people["admin"])
    assert seen == [("repeatable read", "on")], seen
    assert response.status_code == 200, response.text
    document = json.loads(response.content)
    assert [s["id"] for s in document["segments"]] == [str(segment.id)]
    stored = db_session.execute(
        text("SELECT status FROM segments WHERE id = :id"), {"id": segment.id}
    ).scalar()
    assert stored == SegmentStatus.ARCHIVED.name


# --- 409: what another installation would refuse ----------------------------------


def _problems(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "not_importable"
    for problem in detail["problems"]:
        for reason in problem["reasons"]:
            assert reason["code"] in REASON_CODES, reason
    return detail["problems"]


@pytest.mark.regression
def test_an_archived_flag_on_an_archived_segment_and_a_legacy_flag_are_named(
    client, db_session, test_db, people
):
    """The two states the routes allow and an import refuses: exactly those
    two flags, each by its key, and nothing is sent."""
    segment = _segment(db_session, "Retired list", kind="id_list", members=["m-1"])
    retired = _flag(db_session, "retired", targeting_rules=_rules_naming(segment.id))
    _set_status(test_db, FeatureFlag, retired.id, ARCHIVED)
    _set_status(test_db, Segment, segment.id, SegmentStatus.ARCHIVED)
    _flag(
        db_session,
        "legacy",
        targeting_rules=[{"type": "context", "attribute": "country", "value": "US"}],
    )
    _flag(db_session, "fine", status=ACTIVE, rollout_percentage=50)
    response = _export(client, people["admin"])
    problems = _problems(response)
    assert [(p["kind"], p.get("key")) for p in problems] == [
        ("flag", "legacy"),
        ("flag", "retired"),
    ]
    legacy, retired_problem = problems
    assert [r["code"] for r in legacy["reasons"]] == ["invalid"]
    assert legacy["reasons"][0]["message"].startswith(
        "environments.production.targeting_rules: "
    )
    assert [r["code"] for r in retired_problem["reasons"]] == ["segment_missing"]
    assert "content-disposition" not in response.headers
    assert "m-1" not in response.text


@pytest.mark.regression
def test_an_archived_flag_on_an_inactive_segment_is_named(
    client, db_session, test_db, people
):
    segment = _segment(db_session, "Paused list")
    retired = _flag(db_session, "retired", targeting_rules=_rules_naming(segment.id))
    _set_status(test_db, FeatureFlag, retired.id, ARCHIVED)
    _set_status(test_db, Segment, segment.id, SegmentStatus.INACTIVE)
    (problem,) = _problems(_export(client, people["admin"]))
    assert problem["key"] == "retired"
    assert [r["code"] for r in problem["reasons"]] == ["segment_not_usable"]


@pytest.mark.regression
def test_a_key_the_key_rule_refuses_is_named_by_its_place(client, db_session, people):
    """A key written to the database directly, which the key rule refuses, is
    never repeated: the flag is named by its place."""
    _flag(db_session, "drapeau-été")
    response = _export(client, people["admin"])
    (problem,) = _problems(response)
    assert problem == {
        "kind": "flag",
        "position": "flags[0]",
        "reasons": [
            {
                "code": "invalid",
                "message": "key: Key must be lowercase alphanumeric characters, "
                "hyphens, or underscores only",
            }
        ],
    }
    assert "drapeau" not in response.text


@pytest.mark.regression
def test_a_required_value_that_became_the_off_value_is_named(client, people):
    """Through the routes: A requires B to serve "x"; then B's off value
    becomes "x", which no write re-checks. An import would refuse A's list."""
    headers = _auth(people["admin"])
    created = {}
    for body in (
        {"key": "needs-b", "name": "Needs B"},
        {
            "key": "b-flag",
            "name": "B",
            "value_type": "string",
            "on_value": "x",
            "off_value": "y",
            "is_active": True,
        },
    ):
        response = client.post("/api/v1/feature-flags/", json=body, headers=headers)
        assert response.status_code == 201, response.text
        created[body["key"]] = response.json()["id"]
    response = client.put(
        f"/api/v1/feature-flags/{created['needs-b']}/prerequisites",
        json={"prerequisites": [{"key": "b-flag", "value": "x"}]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    response = client.put(
        f"/api/v1/feature-flags/{created['b-flag']}",
        json={"on_value": "z", "off_value": "x"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    (problem,) = _problems(_export(client, people["admin"]))
    assert problem["key"] == "needs-b"
    assert [r["code"] for r in problem["reasons"]] == ["off_value"]


def _fill(db, segment_id, count):
    """*count* members of 255 characters each, written at once."""
    db.execute(
        text(
            "INSERT INTO segment_members (segment_id, member_id) "
            "SELECT :segment, lpad(n::text, 8, '0') || repeat('x', 247) "
            "FROM generate_series(1, :count) AS n"
        ),
        {"segment": segment_id, "count": count},
    )
    db.commit()


def _rename(db, segment_id, old, new):
    db.execute(
        text(
            "UPDATE segment_members SET member_id = :new "
            "WHERE segment_id = :segment AND member_id = :old"
        ),
        {"segment": segment_id, "old": old, "new": new},
    )
    db.commit()


@pytest.mark.regression
def test_the_size_bound_is_on_the_bytes_served(client, db_session, people):
    """Served bytes of exactly the API's request body limit answer 200; one
    byte more, from one member id one character longer, answers 409
    too_large, naming the segment and its member count."""
    segment = _segment(db_session, "Large list", kind="id_list", members=["|", "~"])
    _fill(db_session, segment.id, 19_000)
    first = _export(client, people["admin"])
    assert first.status_code == 200, first.text
    missing = MAX_REQUEST_BODY_SIZE - len(first.content)
    # One more member of 255 characters adds 267 bytes (its line, and a comma
    # on the line before); each character added to an id adds one byte.
    full = 267
    extra = max(0, -(-(missing - 506) // full))
    if extra:
        db_session.execute(
            text(
                "INSERT INTO segment_members (segment_id, member_id) "
                "SELECT :segment, 'z' || lpad(n::text, 8, '0') || repeat('x', 246) "
                "FROM generate_series(1, :count) AS n"
            ),
            {"segment": segment.id, "count": extra},
        )
        db_session.commit()
    rest = missing - extra * full
    assert 0 <= rest <= 506, rest
    # Two pads of 1 to 255 characters take up the rest, the second at most
    # 254 so that one more character still fits.
    first_pad = min(254, rest)
    second_pad = rest - first_pad
    _rename(db_session, segment.id, "|", "|" + "y" * first_pad)
    _rename(db_session, segment.id, "~", "~" + "y" * second_pad)

    exact = _export(client, people["admin"])
    assert exact.status_code == 200, exact.text
    assert len(exact.content) == MAX_REQUEST_BODY_SIZE

    _rename(
        db_session, segment.id, "~" + "y" * second_pad, "~" + "y" * (second_pad + 1)
    )
    (problem,) = _problems(_export(client, people["admin"]))
    assert problem["kind"] == "document"
    (reason,) = problem["reasons"]
    assert reason["code"] == "too_large"
    assert reason["segments"] == [{"id": str(segment.id), "members": 19_002 + extra}]


@pytest.mark.regression
def test_too_many_members_names_each_list_and_its_count(client, db_session, people):
    small = _segment(db_session, "Small list", kind="id_list", members=["only"])
    large = _segment(db_session, "Large list", kind="id_list")
    db_session.execute(
        text(
            "INSERT INTO segment_members (segment_id, member_id) "
            "SELECT :segment, 'm' || lpad(n::text, 6, '0') "
            "FROM generate_series(1, 100000) AS n"
        ),
        {"segment": large.id},
    )
    db_session.commit()
    (problem,) = _problems(_export(client, people["admin"]))
    assert problem["kind"] == "document"
    (reason,) = problem["reasons"]
    assert reason["code"] == "too_many_members"
    assert sorted(reason["segments"], key=lambda item: item["id"]) == sorted(
        [
            {"id": str(small.id), "members": 1},
            {"id": str(large.id), "members": 100_000},
        ],
        key=lambda item: item["id"],
    )
