"""POST /api/v1/feature-flags/import (#2216, beta): importing a flag document.

Every request is a real one: real ``User`` rows, a real local JWT, and no
dependency override but ``deps.get_db``, which gives each request its own
session, as production does (never the test's own session: the import rolls
its transaction back on a dry run). Each test starts with no flag and no
segment (``no_flags_or_segments``, from the export's tests), reads what was
written back in a session of its own, and leaves nothing it committed
(``nothing_left_behind``).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import object_session

from backend.app.api import deps
from backend.app.core import permissions as permission_rules
from backend.app.core.permissions import Action, Scope
from backend.app.db import request_sessions
from backend.app.main import MAX_REQUEST_BODY_SIZE, app
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.rollout_schedule import RolloutSchedule, RolloutScheduleStatus
from backend.app.models.safety import SafetyRollbackRecord
from backend.app.models.segment import Segment, SegmentMember
from backend.app.models.user import UserRole
from backend.app.schemas.flag_document import (
    MAX_LISTED_REASONS,
    FlagImportRefused,
    FlagImportReport,
)
from backend.app.services import flag_document_import as importer
from backend.app.services.feature_flag_service import FeatureFlagService
from backend.app.services.flag_document import serialise_document
from backend.app.services.sdk_ruleset import build_ruleset
from backend.tests.integration.api.test_experiment_data_read_rule import (
    _local_sign_in,
)
from backend.tests.integration.api.test_flag_document_export_api import (
    COUNTRY_RULES,
    _auth,
    _flag,
    _rules_naming,
    _seeded,
    _segment,
    _session,
    no_flags_or_segments,
    people,
)

pytestmark = [pytest.mark.integration]

IMPORT = "/api/v1/feature-flags/import"
EXPORT = "/api/v1/export/flags"
FORBIDDEN = (
    "Importing a flag document needs the permission to create or change "
    "feature flags: the ADMIN and DEVELOPER roles, or a custom role or direct "
    "grant of feature_flag (create) or feature_flag (update). Nothing was "
    "imported."
)
SCHEMA = "test_experimentation"
ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE

#: Every table an import can write, counted.
TABLES = (
    "feature_flags",
    "flag_environment_settings",
    "flag_prerequisites",
    "segments",
    "segment_members",
    "audit_logs",
    "audit_events_v2",
)


# --- the client: a session per request, its commits counted -------------------


class Commits:
    """The top-level commits of the request sessions: a savepoint's release
    is not one."""

    def __init__(self):
        self.count = 0

    def __call__(self, session):
        if not session.in_nested_transaction():
            self.count += 1


@contextmanager
def _client(engine, commits=None):
    async def get_db():
        session = _session(engine)
        if commits is not None:
            event.listen(session, "before_commit", commits)
        request_sessions.register(session)
        try:
            yield session
        finally:
            session.close()
            request_sessions.unregister(session)

    app.dependency_overrides[deps.get_db] = get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def client(test_db):
    with _client(test_db) as client:
        yield client


def _import(client, user, document, query="mode=dry_run", raw=None):
    body = raw if raw is not None else json.dumps(document).encode("utf-8")
    return client.post(
        f"{IMPORT}?{query}" if query else IMPORT,
        content=body,
        headers={**_auth(user), "Content-Type": "application/json"},
    )


def _export(client, user):
    response = client.get(EXPORT, headers=_auth(user))
    assert response.status_code == 200, response.text
    return response.content


def _counts(engine):
    session = _session(engine)
    try:
        return {
            table: session.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            for table in TABLES
        }
    finally:
        session.close()


def _ruleset_version(engine):
    session = _session(engine)
    try:
        return build_ruleset(session.query(FeatureFlag).all())["version"]
    finally:
        session.close()


def _empty(engine):
    session = _session(engine)
    try:
        for statement in (
            "DELETE FROM flag_prerequisites",
            "DELETE FROM feature_flags",
            "DELETE FROM segments",
        ):
            session.execute(text(statement))
        session.commit()
    finally:
        session.close()


#: ``TABLES`` in the order a test's rows are deleted, each with its key: a
#: flag's prerequisites before the flag (the database refuses to delete a flag
#: another requires), a segment's members before the segment. Rows in other
#: tables that hang off a flag (rollout schedules, safety rows) go with it, ON
#: DELETE CASCADE.
DELETE_ORDER = (
    ("flag_prerequisites", "id::text"),
    ("flag_environment_settings", "id::text"),
    ("feature_flags", "id::text"),
    ("segment_members", "segment_id::text || ' ' || member_id"),
    ("segments", "id::text"),
    ("audit_logs", "id::text"),
    ("audit_events_v2", "id::text"),
)
assert sorted(table for table, _ in DELETE_ORDER) == sorted(TABLES)


def _keys(engine):
    session = _session(engine)
    try:
        return {
            table: {
                row[0] for row in session.execute(text(f"SELECT {key} FROM {table}"))
            }
            for table, key in DELETE_ORDER
        }
    finally:
        session.close()


@pytest.fixture(autouse=True)
def nothing_left_behind(test_db, no_flags_or_segments):
    """After each test, pass or fail, the rows of ``TABLES`` that were not
    there when it began are deleted: exactly those, never a TRUNCATE (the
    conftest's ``db_session`` says why). The database outlives the test, and
    a flag left on in staging whose rule names a segment makes a later test's
    ``GET /feature-flags/user`` read ``segments`` and ``segment_members``
    too."""
    before = _keys(test_db)
    yield
    after = _keys(test_db)
    session = _session(test_db)
    try:
        for table, key in DELETE_ORDER:
            rows = sorted(after[table] - before[table])
            if rows:
                session.execute(
                    text(f"DELETE FROM {table} WHERE {key} = ANY(:rows)"),
                    {"rows": rows},
                )
        session.commit()
    finally:
        session.close()


def _rows(answer):
    return [
        (row["kind"], row.get("key") or row.get("id") or row["position"], row["action"])
        for row in answer["items"]
    ]


def _actions(answer):
    return {
        (row.get("key") or row.get("id") or row["position"]): row["action"]
        for row in answer["items"]
    }


def _reasons(answer, name):
    (row,) = [row for row in answer["items"] if name in (row.get("key"), row.get("id"))]
    return [reason["code"] for reason in row["reasons"]]


def _warnings(answer, name):
    (row,) = [row for row in answer["items"] if name in (row.get("key"), row.get("id"))]
    return row["warnings"]


def _document(client, people_, db):
    _seeded(db)
    return json.loads(_export(client, people_["admin"]))


def _flag_entry(document, key):
    (flag,) = [flag for flag in document["flags"] if flag["key"] == key]
    return flag


def _new_flag(key, **production):
    environment = {
        "is_active": False,
        "rollout_percentage": 0,
        "targeting_rules": None,
        "split": None,
    }
    return {
        "key": key,
        "name": f"Flag {key}",
        "description": None,
        "tags": None,
        "value_type": "boolean",
        "on_value": True,
        "off_value": False,
        "archived": False,
        "prerequisites": [],
        "environments": {
            "production": {**environment, **production},
            "staging": dict(environment),
            "development": dict(environment),
        },
    }


def _empty_document(**fields):
    return {
        "format": "controlvar-flags",
        "format_version": 1,
        "source": {"tool": "controlvar", "version": "0.51.0"},
        "bucketing": {"rollout": "md5-mod100-v1", "split": "md5-mod100-split-v1"},
        "conversion": None,
        "segments": [],
        "flags": [],
        **fields,
    }


# --- the round trip -------------------------------------------------------------


@pytest.mark.regression
def test_an_export_imports_unchanged_then_into_an_empty_install_byte_for_byte(
    test_db, db_session, people
):
    """A dry run of an install's own export is every row ``unchanged``; into
    an emptied install it is every row ``create`` and writes nothing; the
    apply writes it, and the next export is the same bytes."""
    commits = Commits()
    with _client(test_db, commits) as client:
        _seeded(db_session)
        exported = _export(client, people["admin"])
        document = json.loads(exported)
        rows = len(document["segments"]) + len(document["flags"])

        same = _import(client, people["admin"], None, raw=exported)
        assert same.status_code == 200, same.text
        assert {row["action"] for row in same.json()["items"]} == {"unchanged"}
        assert len(same.json()["items"]) == rows

        _empty(test_db)
        before = _counts(test_db)
        version = _ruleset_version(test_db)
        commits.count = 0
        dry = _import(client, people["admin"], None, raw=exported)
        assert dry.status_code == 200, dry.text
        answer = dry.json()
        assert (answer["mode"], answer["applied"], answer["import_id"]) == (
            "dry_run",
            False,
            None,
        )
        assert {row["action"] for row in answer["items"]} == {"create"}
        assert answer["summary"]["create"] == rows
        assert _counts(test_db) == before
        assert _ruleset_version(test_db) == version
        assert commits.count == 0

        applied = _import(
            client, people["admin"], None, query="mode=apply", raw=exported
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["applied"] is True
        uuid.UUID(applied.json()["import_id"])
        assert commits.count == 1
        assert _export(client, people["admin"]) == exported


@pytest.mark.regression
def test_a_dry_run_and_an_apply_list_the_same_rows(test_db, db_session, people, client):
    """The two modes take one path: a refused apply's rows are the dry run's."""
    document = _document(client, people, db_session)
    _flag_entry(document, "theme")["name"] = "Theme, renamed"
    document["flags"].append(_new_flag("brand-new"))
    document["flags"].append(_new_flag("Not-A-Key"))
    requiring = _new_flag("requires-nothing-here")
    requiring["prerequisites"] = [{"key": "nowhere", "is": "on"}]
    document["flags"].append(requiring)
    dry = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    )
    assert dry.status_code == 200, dry.text
    applied = _import(
        client, people["admin"], document, query="mode=apply&replace_existing=true"
    )
    assert applied.status_code == 409, applied.text
    detail = applied.json()["detail"]
    assert (detail["code"], detail["applied"]) == ("import_refused", False)
    assert detail["items"] == dry.json()["items"]
    assert detail["summary"] == dry.json()["summary"]
    # One row for every segment and flag, the refused one included.
    assert len(detail["items"]) == len(document["segments"]) + len(document["flags"])
    assert sum(v for k, v in detail["summary"].items() if k != "rebucketed") == len(
        detail["items"]
    )
    assert _actions(dry.json())["theme"] == "replace"
    assert _actions(dry.json())["brand-new"] == "create"
    assert _actions(dry.json())["flags[4]"] == "refuse"
    assert _reasons(dry.json(), "requires-nothing-here") == ["unknown_flag"]


def test_a_refused_apply_writes_nothing(test_db, db_session, people, client):
    document = _document(client, people, db_session)
    _empty(test_db)
    document["flags"].append(_new_flag("Not-A-Key"))
    before = _counts(test_db)
    response = _import(client, people["admin"], document, query="mode=apply")
    assert response.status_code == 409, response.text
    assert _counts(test_db) == before


# --- who may import --------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("mode", ["dry_run", "apply"])
@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("superuser", 200),
        ("admin", 200),
        ("developer", 200),
        ("analyst", 403),
        ("viewer", 403),
        ("no_role", 403),
    ],
)
def test_who_may_import(test_db, people, client, caller, expected, mode):
    before = _counts(test_db)
    document = _empty_document(flags=[_new_flag(f"role-{caller}")])
    response = _import(client, people[caller], document, query=f"mode={mode}")
    assert response.status_code == expected, response.text
    if expected == 403:
        assert response.json() == {"detail": FORBIDDEN}
        assert _counts(test_db) == before


@pytest.mark.regression
@pytest.mark.parametrize("body", [b"[]", b'{"format": 3}', b'{"flags": "x"}'])
def test_a_viewer_is_refused_before_the_body_is_read(people, client, body):
    response = _import(client, people["viewer"], None, raw=body)
    assert response.status_code == 403, response.text


def test_no_token_is_answered_401(client):
    response = client.post(f"{IMPORT}?mode=dry_run", json=_empty_document())
    assert response.status_code == 401


@pytest.mark.regression
def test_each_replaced_flag_is_checked_on_its_own(
    test_db, db_session, people, client, monkeypatch
):
    """With a DEVELOPER's flag UPDATE limited to its own flags, a replace of
    another's flag is refused for that flag alone, and the caller's own flag
    is replaced."""
    mine = _flag(db_session, "mine", owner_id=people["developer"].id)
    theirs = _flag(db_session, "theirs", owner_id=people["admin"].id)
    del mine, theirs
    table = {
        role: dict(actions)
        for role, actions in permission_rules.FEATURE_FLAG_SCOPE.items()
    }
    table[UserRole.DEVELOPER][Action.UPDATE] = Scope.OWN
    monkeypatch.setattr(permission_rules, "FEATURE_FLAG_SCOPE", table)
    document = _empty_document(
        flags=[
            _new_flag("mine", rollout_percentage=20),
            _new_flag("theirs", rollout_percentage=20),
        ]
    )
    response = _import(
        client,
        people["developer"],
        document,
        query="mode=dry_run&replace_existing=true",
    )
    assert response.status_code == 200, response.text
    assert _actions(response.json()) == {"mine": "replace", "theirs": "refuse"}
    assert _reasons(response.json(), "theirs") == ["not_permitted"]


@pytest.mark.regression
def test_the_importer_owns_what_is_created(test_db, people, client):
    document = _empty_document(flags=[_new_flag("owned")])
    response = _import(client, people["developer"], document, query="mode=apply")
    assert response.status_code == 200, response.text
    session = _session(test_db)
    try:
        flag = session.query(FeatureFlag).filter_by(key="owned").one()
        assert flag.owner_id == people["developer"].id
    finally:
        session.close()
    document["flags"][0]["owner_id"] = str(people["admin"].id)
    refused = _import(client, people["developer"], document)
    assert refused.status_code == 422
    assert "owner_id" not in refused.text


# --- the query --------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    ("query", "place"),
    [
        ("mode=dry_run&mode=apply", ["query", "mode"]),
        ("mode=apply&replace=true", ["query", "replace"]),
        (
            "mode=apply&replace_existing=true&replace_existing=false",
            ["query", "replace_existing"],
        ),
        ("", ["query", "mode"]),
        ("mode=Apply", ["query", "mode"]),
        ("mode=apply&replace_existing=yes", ["query", "replace_existing"]),
    ],
    ids=["mode-twice", "misspelt", "replace-twice", "no-mode", "Apply", "yes"],
)
def test_the_query_is_exactly_mode_and_replace_existing(
    test_db, people, client, query, place
):
    before = _counts(test_db)
    document = _empty_document(flags=[_new_flag("query-check")])
    response = _import(client, people["admin"], document, query=query)
    assert response.status_code == 422, response.text
    assert place in [entry["loc"] for entry in response.json()["detail"]]
    assert _counts(test_db) == before


# --- the whole document: 422 -------------------------------------------------------


@pytest.mark.regression
def test_a_later_format_version_names_both_versions(people, client):
    response = _import(client, people["admin"], _empty_document(format_version=2))
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "type": "format_version_unknown",
            "loc": ["body", "format_version"],
            "msg": (
                "This document is format_version 2; this installation reads "
                "format_version 1. It was written by a later release: upgrade this "
                "installation first."
            ),
        }
    ]


@pytest.mark.regression
@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["segments"].append(
            {
                "id": str(uuid.uuid4()),
                "name": "List",
                "description": None,
                "kind": "id_list",
                "status": "active",
            }
        ),
        lambda d: d["segments"].append(
            {
                "id": str(uuid.uuid4()),
                "name": "List",
                "description": None,
                "kind": "id_list",
                "status": "active",
                "members": None,
            }
        ),
    ],
    ids=["no-members", "null-members"],
)
def test_an_id_list_without_members_is_refused_whole(test_db, people, client, change):
    document = _empty_document()
    change(document)
    response = _import(client, people["admin"], document, query="mode=apply")
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"][:3] == ["body", "segments", 0]


def test_a_key_twice_is_refused_whole_naming_both(people, client):
    document = _empty_document(flags=[_new_flag("twice"), _new_flag("twice")])
    response = _import(client, people["admin"], document)
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "type": "duplicate_key",
            "loc": ["body", "flags", 1, "key"],
            "msg": "the same key as flags[0]",
        }
    ]


def test_past_a_bound_nothing_else_is_read(people, client):
    document = _empty_document(flags=[{"anything": i} for i in range(1_001)])
    response = _import(client, people["admin"], document)
    assert response.status_code == 422
    assert [entry["type"] for entry in response.json()["detail"]] == ["too_many_flags"]


def _rules_of(patterns):
    return {
        "logical_operator": "OR",
        "groups": [
            {
                "logical_operator": "OR",
                "conditions": [
                    {"attribute": "email", "operator": "regex", "value": pattern}
                    for pattern in patterns
                ],
            }
        ],
    }


def _patterned(total, pattern="^p{:04d}$"):
    """A document whose rules hold *total* ``regex`` conditions, each pattern
    different, at most 10 in one rules value: five rules segments, then each
    flag's three environments."""
    patterns = [pattern.format(n) for n in range(total)]
    chunks = [patterns[start : start + 10] for start in range(0, total, 10)]
    segments = [
        {
            "id": str(uuid.UUID(int=index + 1, version=4)),
            "name": f"Rules {index}",
            "description": None,
            "kind": "rules",
            "status": "active",
            "rules": _rules_of(chunk),
        }
        for index, chunk in enumerate(chunks[:5])
    ]
    flags = []
    rest = chunks[5:]
    for start in range(0, len(rest), 3):
        flag = _new_flag(f"patterned-{start // 3:03d}")
        for name, chunk in zip(
            ("production", "staging", "development"), rest[start : start + 3]
        ):
            flag["environments"][name]["targeting_rules"] = _rules_of(chunk)
        flags.append(flag)
    return _empty_document(segments=segments, flags=flags)


PATTERNS_REFUSED = [
    {
        "type": "too_many_patterns",
        "loc": ["body"],
        "msg": "the document's rules hold 501 regex conditions together; at most 500",
    }
]


@pytest.mark.regression
@pytest.mark.parametrize("mode", ["dry_run", "apply"])
def test_500_regex_conditions_import_and_501_are_refused_whole(
    test_db, people, client, mode
):
    """The rules of a document hold at most 500 regex conditions, flags and
    segments together: 501 answers 422 too_many_patterns and writes nothing."""
    before = _counts(test_db)
    refused = _import(client, people["admin"], _patterned(501), query=f"mode={mode}")
    assert refused.status_code == 422, refused.text[:300]
    assert refused.json()["detail"] == PATTERNS_REFUSED
    assert _counts(test_db) == before
    answer = _import(client, people["admin"], _patterned(500), query=f"mode={mode}")
    assert answer.status_code == 200, answer.text[:300]
    assert answer.json()["applied"] is (mode == "apply")
    assert {row["action"] for row in answer.json()["items"]} == {"create"}
    assert answer.json()["summary"]["create"] == 5 + 15
    after = _counts(test_db)
    if mode == "apply":
        assert after["feature_flags"] == before["feature_flags"] + 15
        assert after["segments"] == before["segments"] + 5
    else:
        assert after == before


@pytest.mark.regression
def test_past_the_patterns_bound_no_pattern_is_compiled(
    test_db, people, client, monkeypatch
):
    """501 patterns RE2 refuses answer too_many_patterns, never a pattern
    refusal: none of them is compiled. At 500 every one is."""
    from backend.app.core import pattern_match

    compiled = []
    real = pattern_match.compile_error

    def spy(pattern):
        compiled.append(pattern)
        return real(pattern)

    monkeypatch.setattr(pattern_match, "compile_error", spy)
    refused = _import(client, people["admin"], _patterned(501, pattern="(?<=p{:04d})"))
    assert refused.status_code == 422, refused.text[:300]
    assert refused.json()["detail"] == PATTERNS_REFUSED
    assert compiled == []
    answer = _import(client, people["admin"], _patterned(500, pattern="(?<=p{:04d})"))
    assert answer.status_code == 200, answer.text[:300]
    assert {row["action"] for row in answer.json()["items"]} == {"refuse"}
    assert len(set(compiled)) == 500


@pytest.mark.regression
def test_more_than_10_regex_conditions_in_one_rules_value_refuse_the_flag(
    test_db, people, client
):
    """A flag's rules hold at most 10 regex conditions, as a flag create
    refuses: 11 in one environment refuse that flag's row, the dry run lists
    it and the apply answers 409 with nothing written."""
    flag = _new_flag("eleven-patterns")
    flag["environments"]["staging"]["targeting_rules"] = _rules_of(
        [f"^e{n}$" for n in range(11)]
    )
    document = _empty_document(flags=[flag, _new_flag("beside-it")])
    dry = _import(client, people["admin"], document)
    assert dry.status_code == 200, dry.text[:300]
    row = _row(dry.json(), "eleven-patterns")
    assert row["action"] == "refuse"
    assert [(reason["code"], reason["message"]) for reason in row["reasons"]] == [
        (
            "invalid",
            "environments.staging.targeting_rules: targeting rules: at most 10 "
            "regex conditions are allowed",
        )
    ]
    assert _actions(dry.json())["beside-it"] == "create"
    before = _counts(test_db)
    applied = _import(client, people["admin"], document, query="mode=apply")
    assert applied.status_code == 409, applied.text[:300]
    assert _counts(test_db) == before


@pytest.mark.regression
def test_an_export_past_500_regex_conditions_answers_409(
    test_db, db_session, people, client
):
    """An installation whose stored rules hold 501 regex conditions, at most 10
    in one flag's rules, exports nothing: no installation could import the
    document. At 500 it exports."""
    stored = [
        _flag(
            db_session,
            f"stored-patterns-{index:02d}",
            targeting_rules=_rules_of(
                [f"^s{index:02d}-{n}$" for n in range(10 if index < 50 else 1)]
            ),
        )
        for index in range(51)
    ]
    refused = client.get(EXPORT, headers=_auth(people["admin"]))
    assert refused.status_code == 409, refused.text[:300]
    detail = refused.json()["detail"]
    assert detail["code"] == "not_importable"
    assert detail["problems"] == [
        {
            "kind": "document",
            "reasons": [
                {
                    "code": "too_many_patterns",
                    "message": (
                        "the document's rules hold 501 regex conditions together; "
                        "at most 500"
                    ),
                }
            ],
        }
    ]
    db_session.query(FeatureFlag).filter(FeatureFlag.id == stored[-1].id).update(
        {"targeting_rules": None}, synchronize_session=False
    )
    db_session.commit()
    assert client.get(EXPORT, headers=_auth(people["admin"])).status_code == 200


def test_a_long_list_of_refusals_is_capped(people, client):
    document = _empty_document(flags=[{"key": f"k{i}"} for i in range(500)])
    response = _import(client, people["admin"], document)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert len(detail) == 101
    assert detail[-1]["type"] == "more_problems"
    assert len(response.content) < 64 * 1024


@pytest.mark.regression
@pytest.mark.parametrize(
    "where",
    ["top", "flag", "environment", "segment"],
)
@pytest.mark.parametrize("number", [b"NaN", b"Infinity", b"1e400"])
def test_a_number_that_is_not_finite_is_refused(people, client, where, number):
    document = _empty_document(
        flags=[_new_flag("finite")],
        segments=[
            {
                "id": str(uuid.uuid4()),
                "name": "List",
                "description": None,
                "kind": "id_list",
                "status": "active",
                "members": [],
            }
        ],
    )
    marker = "__marker__"
    if where == "top":
        document["extra"] = marker
    elif where == "flag":
        document["flags"][0]["description"] = marker
    elif where == "environment":
        document["flags"][0]["environments"]["staging"]["rollout_percentage"] = marker
    else:
        document["segments"][0]["description"] = marker
    raw = json.dumps(document).replace(f'"{marker}"', number.decode()).encode()
    response = _import(client, people["admin"], None, raw=raw)
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "finite_number"


def test_a_deep_body_and_a_large_one_are_refused(people, client):
    deep = b'{"flags": ' + b"[" * 200_000 + b"]" * 200_000 + b"}"
    response = _import(client, people["admin"], None, raw=deep)
    assert 400 <= response.status_code < 500, response.status_code
    large = b'{"x": "' + b"a" * (6 * 1024 * 1024) + b'"}'
    response = _import(client, people["admin"], None, raw=large)
    assert response.status_code == 413


@pytest.mark.regression
def test_the_served_file_at_the_body_limit_is_read_and_one_byte_more_is_not(
    test_db, db_session, people, client
):
    """The export's bound is the import's: a served file of exactly
    MAX_REQUEST_BODY_SIZE bytes dry-runs, one byte more answers 413."""
    segment = _segment(db_session, "Padded", kind="id_list", members=["m-0"])
    body = _export(client, people["admin"])
    member = "m-0"
    pad = MAX_REQUEST_BODY_SIZE - len(body)
    assert pad > 0
    document = json.loads(body)
    count = pad // 260
    members = [member] + [f"m-{i:05d}" + "x" * 238 for i in range(1, count)]
    document["segments"][0]["members"] = members
    shortfall = MAX_REQUEST_BODY_SIZE - len(serialise_document(document))
    index = 1
    while shortfall > 0:
        grow = min(shortfall, 255 - len(members[index]))
        members[index] += "x" * grow
        shortfall -= grow
        index += 1
    assert members == sorted(members)
    exact = serialise_document(document)
    assert len(exact) == MAX_REQUEST_BODY_SIZE, len(exact)
    response = _import(client, people["admin"], None, raw=exact)
    assert response.status_code == 200, response.text[:300]
    assert _actions(response.json())[str(segment.id)] == "skip"
    response = _import(client, people["admin"], None, raw=exact[:-2] + b" }\n")
    assert response.status_code == 413


# --- items ----------------------------------------------------------------------


@pytest.mark.regression
def test_a_staging_split_the_environment_route_refuses_is_refused(people, client):
    """Staging and development go through the environment route's own checks,
    not the flag create's alone."""
    flag = _new_flag("staged")
    flag.update(value_type="string", on_value="a", off_value="b")
    flag["environments"]["staging"]["split"] = [
        {"value": "a", "weight": 50},
        {"value": "b", "weight": 30},
        {"value": "c", "weight": 30},
    ]
    response = _import(client, people["admin"], _empty_document(flags=[flag]))
    assert response.status_code == 200, response.text
    (row,) = response.json()["items"]
    assert row["action"] == "refuse"
    assert row["reasons"][0]["message"].startswith("environments.staging.split")


@pytest.mark.regression
def test_a_json_value_that_differs_only_as_true_from_1_is_a_change(
    test_db, db_session, people, client
):
    _flag(
        db_session,
        "json-flag",
        value_type="json",
        on_value={"a": 1},
        off_value={"a": 0},
    )
    document = json.loads(_export(client, people["admin"]))
    _flag_entry(document, "json-flag")["on_value"] = {"a": True}
    response = _import(client, people["admin"], document)
    assert _actions(response.json())["json-flag"] == "skip"
    (row,) = response.json()["items"]
    assert row["changes"] == ["on_value"]
    response = _import(
        client, people["admin"], document, query="mode=apply&replace_existing=true"
    )
    assert response.status_code == 200, response.text
    session = _session(test_db)
    try:
        stored = session.query(FeatureFlag).filter_by(key="json-flag").one()
        assert json.dumps(stored.on_value) == '{"a": true}'
    finally:
        session.close()


@pytest.mark.regression
def test_a_segment_keeps_its_id_and_its_members(test_db, db_session, people, client):
    """A created segment keeps the document's id, so a rule naming it still
    finds its members; one that exists with other content is skipped, or
    replaced on request, and its kind is never changed."""
    segment = _segment(
        db_session, "Testers", kind="id_list", members=["user-1", "user-2"]
    )
    _flag(
        db_session,
        "for-testers",
        status=ACTIVE,
        rollout_percentage=100,
        targeting_rules=_rules_naming(segment.id),
    )
    document = json.loads(_export(client, people["admin"]))
    _empty(test_db)
    assert (
        _import(client, people["admin"], document, query="mode=apply").status_code
        == 200
    )
    session = _session(test_db)
    try:
        flag = session.query(FeatureFlag).filter_by(key="for-testers").one()
        answer = FeatureFlagService(session).evaluate_flag_detailed(flag, "user-1", {})
        assert answer["enabled"] is True
        assert str(session.query(Segment).one().id) == str(segment.id)
    finally:
        session.close()

    sid = str(segment.id)
    (entry,) = document["segments"]
    entry["members"] = ["user-1", "user-3", "user-4"]
    assert _actions(_import(client, people["admin"], document).json())[sid] == "skip"
    replaced = _import(
        client, people["admin"], document, query="mode=apply&replace_existing=true"
    )
    assert replaced.status_code == 200, replaced.text
    assert _actions(replaced.json())[sid] == "replace"
    warnings = [w["code"] for w in _warnings(replaced.json(), sid)]
    assert warnings == ["members_added"]
    assert "user-3" not in replaced.text
    session = _session(test_db)
    try:
        members = sorted(m for (m,) in session.query(SegmentMember.member_id))
        assert members == ["user-1", "user-3", "user-4"]
    finally:
        session.close()

    entry["kind"] = "rules"
    entry.pop("members")
    entry["rules"] = COUNTRY_RULES
    refused = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    )
    assert _reasons(refused.json(), sid) == ["cannot_change"]


@pytest.mark.regression
def test_a_rule_may_name_an_active_segment_of_this_install(
    test_db, db_session, people, client
):
    segment = _segment(db_session, "Here only")
    flag = _new_flag("names-it")
    flag["environments"]["production"]["targeting_rules"] = _rules_naming(segment.id)
    response = _import(client, people["admin"], _empty_document(flags=[flag]))
    assert _actions(response.json()) == {"names-it": "create"}
    flag["environments"]["production"]["targeting_rules"] = _rules_naming(uuid.uuid4())
    response = _import(client, people["admin"], _empty_document(flags=[flag]))
    assert _reasons(response.json(), "names-it") == ["segment_missing"]


@pytest.mark.regression
def test_prerequisites_are_checked_over_the_final_graph(
    test_db, db_session, people, client
):
    """A document A→B into an install that has B→A is a cycle; a key in
    neither is unknown_flag."""
    a = _flag(db_session, "pre-a")
    b = _flag(db_session, "pre-b")
    db_session.add(
        FlagPrerequisite(
            feature_flag_id=b.id, prerequisite_flag_id=a.id, requirement="on"
        )
    )
    db_session.commit()
    flag = _new_flag("pre-a")
    flag["prerequisites"] = [{"key": "pre-b", "is": "on"}]
    response = _import(
        client,
        people["admin"],
        _empty_document(flags=[flag]),
        query="mode=dry_run&replace_existing=true",
    )
    assert _reasons(response.json(), "pre-a") == ["prerequisite_cycle"]
    flag["prerequisites"] = [{"key": "nowhere", "is": "on"}]
    response = _import(
        client,
        people["admin"],
        _empty_document(flags=[flag]),
        query="mode=dry_run&replace_existing=true",
    )
    assert _reasons(response.json(), "pre-a") == ["unknown_flag"]


@pytest.mark.regression
def test_an_import_and_a_prerequisites_put_never_store_a_cycle(
    test_db, db_session, people, client, monkeypatch
):
    """The import takes the prerequisite write lock before any row lock: an
    import of A→B and a PUT of B→A at once give one refusal, no deadlock and
    no 500."""
    _flag(db_session, "race-a")
    b = _flag(db_session, "race-b")
    flag = _new_flag("race-a")
    flag["prerequisites"] = [{"key": "race-b", "is": "on"}]
    document = _empty_document(flags=[flag, _new_flag("race-b")])
    held = threading.Event()
    go = threading.Event()
    original = importer._lock_and_read

    def slow(db, check):
        found = original(db, check)
        held.set()
        go.wait(5)
        return found

    monkeypatch.setattr(importer, "_lock_and_read", slow)
    answers = {}

    def run_import():
        answers["import"] = _import(
            client, people["admin"], document, query="mode=apply&replace_existing=true"
        )

    worker = threading.Thread(target=run_import)
    worker.start()
    assert held.wait(10)
    with _client(test_db) as other:
        put = threading.Thread(
            target=lambda: answers.__setitem__(
                "put",
                other.put(
                    f"/api/v1/feature-flags/{b.id}/prerequisites",
                    json={"prerequisites": [{"key": "race-a", "is": "on"}]},
                    headers=_auth(people["admin"]),
                ),
            )
        )
        put.start()
        time.sleep(0.3)
        go.set()
        worker.join(30)
        put.join(30)
    assert answers["import"].status_code == 200, answers["import"].text
    assert answers["put"].status_code == 409, answers["put"].text
    assert answers["put"].json()["detail"]["code"] == "prerequisite_cycle"


@pytest.mark.regression
def test_an_active_schedule_refuses_a_replace_and_a_safety_rollback_is_named(
    test_db, db_session, people, client
):
    """A replace of a flag with an ACTIVE rollout schedule is refused; one that
    raises a flag a safety rollback lowered warns, naming the rollback."""
    scheduled = _flag(db_session, "scheduled", status=ACTIVE, rollout_percentage=10)
    rolled = _flag(db_session, "rolled-back", status=ACTIVE, rollout_percentage=10)
    db_session.add(
        RolloutSchedule(
            name="Ramp",
            feature_flag_id=scheduled.id,
            status=RolloutScheduleStatus.ACTIVE,
            owner_id=people["admin"].id,
            start_date=datetime.utcnow(),
            end_date=datetime.utcnow() + timedelta(days=7),
            max_percentage=100,
            min_stage_duration=1,
        )
    )
    db_session.add(
        SafetyRollbackRecord(
            feature_flag_id=rolled.id,
            trigger_type="error_rate",
            trigger_reason="test",
            previous_percentage=30,
            target_percentage=10,
            success=True,
        )
    )
    db_session.commit()
    document = json.loads(_export(client, people["admin"]))
    for key in ("scheduled", "rolled-back"):
        _flag_entry(document, key)["environments"]["production"][
            "rollout_percentage"
        ] = 30
    before = _counts(test_db)
    response = _import(
        client, people["admin"], document, query="mode=apply&replace_existing=true"
    )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert _reasons(detail, "scheduled") == ["schedule_active"]
    assert _counts(test_db) == before
    warnings = _warnings(detail, "rolled-back")
    assert [w["code"] for w in warnings] == ["raises_rollout"]
    assert "from 10% to 30%" in warnings[0]["message"]
    assert "lowered it from 30% to 10%" in warnings[0]["message"]


@pytest.mark.regression
def test_rebucketing_is_warned_on_exactly_the_flags_that_place_users(people, client):
    flags = [
        _new_flag("half", is_active=True, rollout_percentage=50),
        _new_flag("all", is_active=True, rollout_percentage=100),
        _new_flag("none"),
    ]
    other = _empty_document(
        flags=flags, bucketing={"rollout": "other-hash", "split": "other-split"}
    )
    answer = _import(client, people["admin"], other).json()
    assert [w["code"] for w in _warnings(answer, "half")] == ["rebucketing"]
    assert _warnings(answer, "all") == [] and _warnings(answer, "none") == []
    assert answer["summary"]["rebucketed"] == 1
    ours = _import(client, people["admin"], _empty_document(flags=flags)).json()
    assert ours["summary"]["rebucketed"] == 0
    assert "other-hash" not in json.dumps(answer)


def _regex_rules():
    return {
        "groups": [
            {
                "conditions": [
                    {"attribute": "email", "operator": "regex", "value": "^a.*@b$"}
                ]
            }
        ]
    }


def test_a_pattern_from_another_tool_is_warned(people, client):
    flag = _new_flag("patterned")
    flag["environments"]["staging"]["targeting_rules"] = _regex_rules()
    other = _empty_document(flags=[flag], source={"tool": "elsewhere", "version": "9"})
    answer = _import(client, people["admin"], other).json()
    assert [w["code"] for w in _warnings(answer, "patterned")] == ["pattern"]
    assert "elsewhere" not in json.dumps(answer)
    ours = _import(client, people["admin"], _empty_document(flags=[flag])).json()
    assert _warnings(ours, "patterned") == []


def test_turning_a_flag_on_is_warned(test_db, db_session, people, client):
    _flag(db_session, "dark", status=INACTIVE)
    document = json.loads(_export(client, people["admin"]))
    _flag_entry(document, "dark")["environments"]["production"]["is_active"] = True
    answer = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    ).json()
    assert [w["code"] for w in _warnings(answer, "dark")] == ["turns_on"]
    (warning,) = _warnings(answer, "dark")
    assert "off in production now" in warning["message"]


def test_segment_warnings(test_db, db_session, people, client):
    """A created segment named like another here, and a replaced one that
    flags outside the document use, each say so."""
    used = _segment(db_session, "Used elsewhere")
    _flag(db_session, "outside", targeting_rules=_rules_naming(used.id))
    _segment(db_session, "Taken name")
    document = json.loads(_export(client, people["admin"]))
    document["flags"] = []
    (entry,) = [s for s in document["segments"] if s["id"] == str(used.id)]
    entry["description"] = "Changed"
    document["segments"].append(
        {
            "id": str(uuid.uuid4()),
            "name": "Taken name",
            "description": None,
            "kind": "rules",
            "status": "active",
            "rules": COUNTRY_RULES,
        }
    )
    answer = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    ).json()
    (used_warning,) = _warnings(answer, str(used.id))
    assert used_warning["code"] == "used_by_other_flags"
    assert used_warning["message"].endswith(": outside.")
    created = document["segments"][-1]["id"]
    assert [w["code"] for w in _warnings(answer, created)] == ["name_exists"]
    assert "Taken name" not in json.dumps(_warnings(answer, created))


def test_an_archived_segment_is_never_recreated(test_db, db_session, people, client):
    from backend.app.models.segment import SegmentStatus

    archived = _segment(db_session, "Gone", status=SegmentStatus.ARCHIVED)
    document = _empty_document(
        segments=[
            {
                "id": str(archived.id),
                "name": "Gone",
                "description": None,
                "kind": "rules",
                "status": "active",
                "rules": COUNTRY_RULES,
            }
        ]
    )
    answer = _import(client, people["admin"], document).json()
    assert _reasons(answer, str(archived.id)) == ["segment_archived"]


@pytest.mark.regression
def test_a_flag_or_segment_not_in_the_document_is_kept(
    test_db, db_session, people, client
):
    _flag(db_session, "kept-flag")
    kept = _segment(db_session, "Kept segment")
    response = _import(
        client,
        people["admin"],
        _empty_document(flags=[_new_flag("new-flag")]),
        query="mode=apply&replace_existing=true",
    )
    assert response.status_code == 200, response.text
    session = _session(test_db)
    try:
        assert session.query(FeatureFlag).filter_by(key="kept-flag").count() == 1
        assert session.query(Segment).filter_by(id=kept.id).count() == 1
    finally:
        session.close()


@pytest.mark.regression
@pytest.mark.parametrize(
    "name", ["List\u0000one", "List\ud800one"], ids=["nul", "surrogate"]
)
def test_a_segment_name_the_database_cannot_store_is_refused_not_a_500(
    test_db, people, client, name
):
    """A created segment's name is looked up among this installation's only
    when the database can compare it; one with NUL or an unpaired surrogate is
    refused by the segment's own check: 200 on a dry run, 409 on an apply."""
    document = _empty_document(
        segments=[
            {
                "id": str(uuid.uuid4()),
                "name": name,
                "description": None,
                "kind": "rules",
                "status": "active",
                "rules": COUNTRY_RULES,
            }
        ]
    )
    before = _counts(test_db)
    dry = _import(client, people["admin"], document)
    assert dry.status_code == 200, dry.text
    (row,) = dry.json()["items"]
    assert (row["action"], [r["code"] for r in row["reasons"]]) == (
        "refuse",
        ["invalid"],
    )
    applied = _import(client, people["admin"], document, query="mode=apply")
    assert applied.status_code == 409, applied.text
    assert _counts(test_db) == before


@contextmanager
def _row_held(engine, key, then=None, seconds=2.0):
    """Another transaction holds *key*'s row (FOR UPDATE), runs *then* on it,
    and commits after *seconds*, in a thread of its own."""
    session = _session(engine)
    flag = (
        session.query(FeatureFlag)
        .filter(FeatureFlag.key == key)
        .with_for_update()
        .one()
    )
    if then is not None:
        then(flag)
        session.flush()

    def release():
        time.sleep(seconds)
        session.commit()

    worker = threading.Thread(target=release)
    worker.start()
    try:
        yield
    finally:
        worker.join(30)
        session.close()


@pytest.mark.regression
def test_a_lock_held_past_the_import_lock_timeout_answers_500(
    test_db, db_session, people, client, monkeypatch
):
    """The import waits for a row at most its lock timeout: past it, 500 and
    nothing changed, never a wait as long as the other transaction's."""
    monkeypatch.setattr(importer, "LOCK_TIMEOUT", "200ms")
    _flag(db_session, "held", rollout_percentage=10)
    document = _empty_document(flags=[_new_flag("held", rollout_percentage=30)])
    before = _counts(test_db)
    with _row_held(test_db, "held", seconds=3.0):
        response = _import(
            client, people["admin"], document, query="mode=apply&replace_existing=true"
        )
    assert response.status_code == 500, response.text
    assert _counts(test_db) == before


@pytest.mark.regression
def test_a_flag_is_decided_on_as_committed_after_its_lock(
    test_db, db_session, people, client
):
    """The import locks the flags it names, then reads them: a change another
    transaction commits while holding the row is what it decides on."""
    _flag(db_session, "racing", rollout_percentage=10)
    document = _empty_document(flags=[_new_flag("racing", rollout_percentage=30)])

    def raise_to_30(flag):
        flag.rollout_percentage = 30

    with _row_held(test_db, "racing", then=raise_to_30, seconds=2.0):
        answer = _import(
            client,
            people["admin"],
            document,
            query="mode=dry_run&replace_existing=true",
        )
    assert answer.status_code == 200, answer.text
    assert _actions(answer.json()) == {"racing": "unchanged"}


@pytest.mark.regression
def test_only_a_rollback_that_ran_is_named(test_db, db_session, people, client):
    rolled = _flag(db_session, "rolled", status=ACTIVE, rollout_percentage=10)
    now = datetime.utcnow()
    for previous, target, success, when in (
        (30, 10, True, now - timedelta(days=1)),
        (50, 20, False, now),
    ):
        db_session.add(
            SafetyRollbackRecord(
                feature_flag_id=rolled.id,
                trigger_type="error_rate",
                trigger_reason="test",
                previous_percentage=previous,
                target_percentage=target,
                success=success,
                created_at=when,
            )
        )
    db_session.commit()
    document = json.loads(_export(client, people["admin"]))
    _flag_entry(document, "rolled")["environments"]["production"][
        "rollout_percentage"
    ] = 30
    answer = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    ).json()
    (warning,) = _warnings(answer, "rolled")
    assert warning["code"] == "raises_rollout"
    assert "lowered it from 30% to 10%" in warning["message"]


# --- one transaction ------------------------------------------------------------


@pytest.mark.regression
def test_a_failure_part_way_leaves_nothing(test_db, people, client, monkeypatch):
    """A failure at the third flag answers 500 and keeps none of the first
    two."""
    original = importer._write_flag
    written = []

    def fail_third(db, row, installed, records, owner_id):
        written.append(row.item.name)
        if len(written) == 3:
            raise RuntimeError("injected")
        return original(db, row, installed, records, owner_id)

    monkeypatch.setattr(importer, "_write_flag", fail_third)
    before = _counts(test_db)
    document = _empty_document(flags=[_new_flag(f"part-{i}") for i in range(5)])
    response = _import(client, people["admin"], document, query="mode=apply")
    assert response.status_code == 500
    assert "nothing was changed" in response.text
    assert _counts(test_db) == before


@pytest.mark.regression
def test_a_key_taken_while_the_import_runs_refuses_that_flag(
    test_db, people, client, monkeypatch
):
    """A flag created by another request after the import read the keys is
    refused, 409, never a 500 or an overwrite."""
    original = importer._lock_and_read

    def then_someone_creates_it(db, check):
        found = original(db, check)
        other = _session(test_db)
        try:
            other.add(FeatureFlag(key="contested", name="Theirs", rollout_percentage=0))
            other.commit()
        finally:
            other.close()
        return found

    monkeypatch.setattr(importer, "_lock_and_read", then_someone_creates_it)
    document = _empty_document(flags=[_new_flag("contested"), _new_flag("fine")])
    response = _import(client, people["admin"], document, query="mode=apply")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert _reasons(detail, "contested") == ["invalid"]
    session = _session(test_db)
    try:
        assert (
            session.query(FeatureFlag).filter_by(key="contested").one().name == "Theirs"
        )
        assert session.query(FeatureFlag).filter_by(key="fine").count() == 0
    finally:
        session.close()


@pytest.mark.regression
def test_a_writer_that_drops_a_field_is_caught_before_the_commit(
    test_db, people, client, monkeypatch
):
    """What was written is read back and compared with the document: a
    difference answers 500 and keeps nothing."""
    original = importer.flag_columns

    def no_description(found):
        return {**original(found), "description": None}

    monkeypatch.setattr(importer, "flag_columns", no_description)
    flag = _new_flag("described")
    flag["description"] = "Kept"
    before = _counts(test_db)
    response = _import(
        client, people["admin"], _empty_document(flags=[flag]), query="mode=apply"
    )
    assert response.status_code == 500
    assert _counts(test_db) == before


# --- audit ------------------------------------------------------------------------


@pytest.mark.regression
def test_each_created_or_replaced_item_writes_its_own_entry(
    test_db, db_session, people, client
):
    document = _document(client, people, db_session)
    _empty(test_db)
    response = _import(client, people["developer"], document, query="mode=apply")
    assert response.status_code == 200, response.text
    import_id = response.json()["import_id"]
    session = _session(test_db)
    try:
        entries = (
            session.query(AuditLog)
            .filter(AuditLog.reason == f"Imported ({import_id})")
            .all()
        )
        kinds = sorted(entry.action_type for entry in entries)
        assert kinds.count("feature_flag_create") == 3
        assert kinds.count("segment_create") == 2
        assert kinds.count("feature_flag_environment_update") == 1
        assert kinds.count("feature_flag_update") == 1
        assert {entry.user_id for entry in entries} == {people["developer"].id}
        text_of_entries = json.dumps(
            [(entry.old_value, entry.new_value) for entry in entries]
        )
        assert "tester-1" not in text_of_entries
        created = [
            json.loads(entry.new_value)
            for entry in entries
            if entry.action_type == "segment_create"
        ]
        assert sorted(
            entry.get("members") for entry in created if "members" in entry
        ) == [5]
        flags = {
            json.loads(entry.new_value)["key"]: json.loads(entry.new_value)
            for entry in entries
            if entry.action_type == "feature_flag_create"
        }
        # Tags are named, never recorded.
        assert flags["banner"]["changed_fields"] == ["tags"]
        assert "ui" not in json.dumps(flags["banner"])
    finally:
        session.close()


@pytest.fixture
def refused_audit_writes(test_db):
    """Every insert into the audit tables raises, until the test ends."""
    session = _session(test_db)
    function = "x121b_refuse_audit"
    session.execute(
        text(
            f"CREATE OR REPLACE FUNCTION {SCHEMA}.{function}() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'refused'; END $$"
        )
    )
    for table in ("audit_logs", "audit_events_v2"):
        session.execute(
            text(
                f"CREATE TRIGGER {function}_{table} BEFORE INSERT ON {SCHEMA}.{table} "
                f"FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.{function}()"
            )
        )
    session.commit()
    try:
        yield
    finally:
        for table in ("audit_logs", "audit_events_v2"):
            session.execute(
                text(f"DROP TRIGGER IF EXISTS {function}_{table} ON {SCHEMA}.{table}")
            )
        session.execute(text(f"DROP FUNCTION IF EXISTS {SCHEMA}.{function}()"))
        session.commit()
        session.close()


@pytest.mark.regression
@pytest.mark.parametrize("mode", ["dry_run", "apply"])
def test_an_audit_entry_that_cannot_be_written_answers_500(
    test_db, people, client, refused_audit_writes, mode
):
    before = _counts(test_db)
    document = _empty_document(flags=[_new_flag("unaudited")])
    response = _import(client, people["admin"], document, query=f"mode={mode}")
    assert response.status_code == 500, response.text
    assert "nothing was changed" in response.text
    assert _counts(test_db) == before


# --- grants (full profile) --------------------------------------------------------


@pytest.fixture
def granted(test_db):
    """VIEWER users each holding one direct grant; removed afterwards."""
    from backend.app.models.user import User

    session = _session(test_db)
    made = []

    def make(resource, actions, *more):
        user = User(
            username=f"import_grant_{uuid.uuid4().hex[:8]}",
            email=f"import_grant_{uuid.uuid4().hex[:8]}@flag-import.test",
            full_name="Flag Import Grant",
            hashed_password="unused: these users sign in by token only",
            is_active=True,
            is_superuser=False,
            role=UserRole.VIEWER,
        )
        session.add(user)
        session.commit()
        for grant_resource, grant_actions in ((resource, actions), *more):
            session.execute(
                text(
                    "INSERT INTO direct_permission_grants (id, user_id, resource, "
                    "actions, is_active, activated_at, created_at, updated_at) "
                    "VALUES (:id, :user, :resource, CAST(:actions AS jsonb), true, "
                    "now(), now(), now())"
                ),
                {
                    "id": uuid.uuid4(),
                    "user": user.id,
                    "resource": grant_resource,
                    "actions": json.dumps(grant_actions),
                },
            )
        session.commit()
        made.append(user.id)
        return user

    try:
        yield make
    finally:
        session.rollback()
        for user_id in made:
            session.execute(
                text("DELETE FROM direct_permission_grants WHERE user_id = :id"),
                {"id": user_id},
            )
        session.commit()
        session.close()


@pytest.mark.modules
@pytest.mark.regression
def test_each_grant_admits_exactly_its_part(
    test_db, db_session, people, client, granted
):
    """A grant of feature_flag (create) creates flags only; feature_flag
    (update) replaces flags only; experiment (update) alone is not enough to
    import at all. A segment, created or replaced, needs the experiment pair
    either way."""
    _flag(db_session, "granted-old")
    segment = _segment(db_session, "Granted segment")
    document = json.loads(_export(client, people["admin"]))
    _flag_entry(document, "granted-old")["environments"]["production"][
        "rollout_percentage"
    ] = 20
    document["flags"].append(_new_flag("granted-new"))
    document["segments"][0]["description"] = "Changed"
    created = {
        "id": str(uuid.uuid4()),
        "name": "Granted new segment",
        "description": None,
        "kind": "rules",
        "status": "active",
        "rules": COUNTRY_RULES,
    }
    document["segments"].append(created)
    query = "mode=dry_run&replace_existing=true"
    sid = str(segment.id)
    new_sid = created["id"]

    creator = granted("feature_flag", ["create"])
    answer = _import(client, creator, document, query=query)
    assert answer.status_code == 200, answer.text
    assert _actions(answer.json()) == {
        sid: "refuse",
        new_sid: "refuse",
        "granted-old": "refuse",
        "granted-new": "create",
    }
    for name in (sid, new_sid, "granted-old"):
        assert _reasons(answer.json(), name) == ["not_permitted"]

    changer = granted("feature_flag", ["update"])
    answer = _import(client, changer, document, query=query)
    assert answer.status_code == 200, answer.text
    assert _actions(answer.json()) == {
        sid: "refuse",
        new_sid: "refuse",
        "granted-old": "replace",
        "granted-new": "refuse",
    }
    for name in (sid, new_sid, "granted-new"):
        assert _reasons(answer.json(), name) == ["not_permitted"]

    segments_only = granted("experiment", ["update"])
    answer = _import(client, segments_only, document, query=query)
    assert answer.status_code == 403
    assert answer.json() == {"detail": FORBIDDEN}


def _row(answer, name):
    (row,) = [row for row in answer["items"] if name in (row.get("key"), row.get("id"))]
    return row


@pytest.mark.modules
@pytest.mark.regression
def test_a_row_the_caller_may_not_write_says_nothing_else(
    test_db, db_session, people, client, granted
):
    """A dry run tells a caller nothing more about an item they may not
    change than that: no field it would change, no warning (not the count of
    IDs a replace would add) and no other reason. A caller who may change it
    sees them."""
    stored = _segment(db_session, "Testers", kind="id_list", members=["a", "b"])
    document = json.loads(_export(client, people["admin"]))
    (entry,) = document["segments"]
    entry["members"] = ["a", "b", "c"]
    sid = str(stored.id)

    admin_skip = _row(_import(client, people["admin"], document).json(), sid)
    assert (admin_skip["action"], admin_skip["changes"]) == ("skip", ["members"])
    admin_replace = _row(
        _import(
            client,
            people["admin"],
            document,
            query="mode=dry_run&replace_existing=true",
        ).json(),
        sid,
    )
    assert admin_replace["action"] == "replace"
    assert [(w["code"], w["message"]) for w in admin_replace["warnings"]] == [
        ("members_added", "The replace adds 1 ID to this list.")
    ]

    flags_only = granted("feature_flag", ["update"])
    for query in ("mode=dry_run", "mode=dry_run&replace_existing=true"):
        row = _row(_import(client, flags_only, document, query=query).json(), sid)
        assert row["action"] == "refuse"
        assert row["changes"] == [] and row["warnings"] == []
        assert [reason["code"] for reason in row["reasons"]] == ["not_permitted"]


def _denied_only(row):
    assert row["action"] == "refuse", row
    assert row["changes"] == [] and row["warnings"] == [], row
    assert [reason["code"] for reason in row["reasons"]] == ["not_permitted"], row
    assert "more_reasons" not in row, row


@pytest.mark.modules
@pytest.mark.regression
def test_a_denied_row_hides_kind_status_and_archiving(
    test_db, db_session, people, client, granted
):
    """A caller who may not change segments learns nothing of a stored
    segment's kind or status, or that its id is archived here: the row is
    not_permitted and nothing else, replace_existing or not."""
    from backend.app.models.segment import SegmentStatus

    rules_segment = _segment(db_session, "Rules here")
    archived = _segment(db_session, "Archived here", status=SegmentStatus.ARCHIVED)
    document = json.loads(_export(client, people["admin"]))
    (entry,) = document["segments"]
    entry["kind"] = "id_list"
    entry.pop("rules")
    entry["members"] = ["a"]
    document["segments"].append(
        {
            "id": str(archived.id),
            "name": "Archived here",
            "description": None,
            "kind": "rules",
            "status": "active",
            "rules": COUNTRY_RULES,
        }
    )
    admin = _import(
        client, people["admin"], document, query="mode=dry_run&replace_existing=true"
    ).json()
    assert _reasons(admin, str(rules_segment.id)) == ["cannot_change"]
    assert _reasons(admin, str(archived.id)) == ["segment_archived"]

    flags_only = granted("feature_flag", ["create", "update"])
    for query in ("mode=dry_run", "mode=dry_run&replace_existing=true"):
        answer = _import(client, flags_only, document, query=query).json()
        _denied_only(_row(answer, str(rules_segment.id)))
        _denied_only(_row(answer, str(archived.id)))


@pytest.mark.modules
@pytest.mark.regression
def test_a_flag_the_caller_may_not_change_is_refused_even_as_a_skip(
    test_db, db_session, people, client, granted
):
    _flag(db_session, "theirs-to-change", rollout_percentage=10)
    document = _empty_document(
        flags=[_new_flag("theirs-to-change", rollout_percentage=40)]
    )
    admin = _row(_import(client, people["admin"], document).json(), "theirs-to-change")
    assert (admin["action"], admin["changes"]) == (
        "skip",
        ["environments.production.rollout_percentage"],
    )
    creator = granted("feature_flag", ["create"])
    _denied_only(_row(_import(client, creator, document).json(), "theirs-to-change"))


@pytest.mark.modules
@pytest.mark.regression
def test_a_flag_naming_a_segment_the_caller_may_not_create_is_refused(
    test_db, people, client, granted
):
    created = {
        "id": str(uuid.uuid4()),
        "name": "Not theirs to create",
        "description": None,
        "kind": "rules",
        "status": "active",
        "rules": COUNTRY_RULES,
    }
    flag = _new_flag("names-the-new-segment")
    flag["environments"]["production"]["targeting_rules"] = _rules_naming(created["id"])
    document = _empty_document(segments=[created], flags=[flag])
    creator = granted("feature_flag", ["create"])
    answer = _import(client, creator, document).json()
    _denied_only(_row(answer, created["id"]))
    assert _reasons(answer, "names-the-new-segment") == ["segment_not_usable"]


@pytest.mark.modules
@pytest.mark.regression
def test_a_denied_row_says_so_when_the_reasons_budget_is_spent(
    test_db, db_session, people, client, granted
):
    """999 reasons from segments the caller may create spend all but one of
    the document's budget; the archived id's own reason, built on a budget of
    its own, takes none of it. The denied row still says not_permitted, and
    nothing about the archive."""
    from backend.app.models.segment import SegmentStatus

    archived = _segment(db_session, "Archived here", status=SegmentStatus.ARCHIVED)
    filler = [
        {
            "id": str(uuid.uuid4()),
            "name": f"Filler {index}",
            "description": None,
            "kind": "id_list",
            "status": "active",
            # Each ID too long, and only that: one reason each.
            "members": [
                f"{n:03d}" + "x" * 297 for n in range(21 if index < 49 else 19)
            ],
        }
        for index in range(50)
    ]
    document = _empty_document(
        segments=[
            *filler,
            {
                "id": str(archived.id),
                "name": "Archived here",
                "description": None,
                "kind": "rules",
                "status": "active",
                "rules": COUNTRY_RULES,
            },
        ]
    )
    caller = granted("feature_flag", ["create"], ("experiment", ["create"]))
    answer = _import(client, caller, document).json()
    listed = sum(len(row["reasons"]) for row in answer["items"][:50])
    assert listed == 999
    _denied_only(_row(answer, str(archived.id)))


@pytest.mark.modules
@pytest.mark.regression
def test_a_denied_row_first_takes_nothing_from_the_reasons_budget(
    test_db, db_session, people, client, granted
):
    """A denied row before the rows that spend the document's budget: whether
    its id is an archived segment here or a stored one, the rows after it list
    the same reasons and it says the same, so the answer tells nothing about
    what is stored."""
    from backend.app.models.segment import SegmentStatus

    archived = _segment(db_session, "Archived here", status=SegmentStatus.ARCHIVED)
    stored = _segment(db_session, "Stored here")
    filler = [
        {
            "id": str(uuid.uuid4()),
            "name": f"Filler {index}",
            "description": None,
            "kind": "id_list",
            "status": "active",
            # Each ID too long: twenty reasons listed each, a thousand in all.
            "members": [f"{n:03d}" + "x" * 297 for n in range(20)],
        }
        for index in range(50)
    ]
    caller = granted("feature_flag", ["create"], ("experiment", ["create"]))
    seen = []
    for segment in (archived, stored):
        denied = {
            "id": str(segment.id),
            "name": "Changed here",
            "description": None,
            "kind": "rules",
            "status": "active",
            "rules": COUNTRY_RULES,
        }
        answer = _import(
            client, caller, _empty_document(segments=[denied, *filler])
        ).json()
        row = {k: v for k, v in _row(answer, str(segment.id)).items() if k != "id"}
        seen.append((row, [len(item["reasons"]) for item in answer["items"][1:]]))
    assert seen[0] == seen[1]
    assert sum(seen[1][1]) == 1000
    assert seen[1][0]["action"] == "refuse"


@pytest.mark.modules
@pytest.mark.regression
def test_a_denied_rows_own_reasons_go_back_to_the_budget(
    test_db, db_session, people, client, granted
):
    """999 reasons from segments the caller may create, then a stored list
    the caller may not change, whose entry has a reason of its own: that
    reason takes the last of the budget, goes back to it when the row is
    denied, and the row says not_permitted and nothing else."""
    stored = _segment(db_session, "Stored list", kind="id_list", members=["a"])
    filler = [
        {
            "id": str(uuid.uuid4()),
            "name": f"Filler {index}",
            "description": None,
            "kind": "id_list",
            "status": "active",
            # Each ID too long, and only that: one reason each.
            "members": [
                f"{n:03d}" + "x" * 297 for n in range(21 if index < 49 else 19)
            ],
        }
        for index in range(50)
    ]
    changed = {
        "id": str(stored.id),
        "name": "Stored list",
        "description": None,
        "kind": "id_list",
        "status": "active",
        "members": ["a", "b" + "x" * 300],
    }
    caller = granted("feature_flag", ["create"], ("experiment", ["create"]))
    answer = _import(
        client, caller, _empty_document(segments=[*filler, changed])
    ).json()
    assert sum(len(row["reasons"]) for row in answer["items"][:50]) == 999
    _denied_only(_row(answer, str(stored.id)))


# --- approvals: an import is never sent for approval ------------------------------


@contextmanager
def _protected(engine, *environments):
    """Each of *environments* requires approval for flag changes; afterwards
    none does."""
    from backend.app.models.flag_approval import FlagEnvironmentPolicy

    session = _session(engine)
    try:
        for name in environments:
            session.add(FlagEnvironmentPolicy(environment=name, requires_approval=True))
        session.commit()
        yield
    finally:
        session.rollback()
        session.query(FlagEnvironmentPolicy).delete(synchronize_session=False)
        session.commit()
        session.close()


def _stored(engine):
    """Every row an import can write, and every approval request, as
    Postgres's own JSON text: equal exactly when nothing was written."""
    session = _session(engine)
    try:
        return {
            table: sorted(
                row[0]
                for row in session.execute(
                    text(f"SELECT row_to_json(t)::text FROM {table} t")
                )
            )
            for table in (*TABLES, "flag_approval_requests")
        }
    finally:
        session.close()


def _serving_change(document):
    _flag_entry(document, "banner")["environments"]["production"][
        "rollout_percentage"
    ] = 50
    return ("production",), "banner", "production"


def _split_only(document):
    _flag_entry(document, "checkout-copy")["environments"]["production"]["split"] = [
        {"value": "new", "weight": 40},
        {"value": "short", "weight": 40},
        {"value": "long", "weight": 20},
    ]
    return ("production",), "checkout-copy", "production"


def _off_serving(document):
    _flag_entry(document, "theme")["environments"]["production"][
        "rollout_percentage"
    ] = 30
    return ("production",), "theme", "production"


def _off_turned_on(document):
    _flag_entry(document, "theme")["environments"]["production"]["is_active"] = True
    return ("production",), "theme", "production"


def _created_on(document):
    flag = _new_flag("p1-created-on")
    flag["environments"]["staging"]["is_active"] = True
    document["flags"].append(flag)
    return ("staging",), "p1-created-on", "staging"


def _values(document):
    _flag_entry(document, "theme")["on_value"] = {"color": "green"}
    return ("staging",), "theme", None


def _archived(document):
    _flag_entry(document, "theme")["archived"] = True
    return ("development",), "theme", None


def _prerequisites(document):
    _flag_entry(document, "theme")["prerequisites"] = [{"key": "banner", "is": "on"}]
    return ("staging",), "theme", None


def _created_requiring(document):
    flag = _new_flag("p1-created-requiring")
    flag["prerequisites"] = [{"key": "banner", "is": "on"}]
    document["flags"].append(flag)
    return ("staging",), "p1-created-requiring", None


def _segment_changed(document):
    (segment,) = [s for s in document["segments"] if s["name"] == "Country US"]
    segment["description"] = "Changed by an import"
    return ("staging",), segment["id"], None


#: Each change a protected environment would hold: the environments it
#: protects, the row, and the environment whose serving it changes (None: it
#: applies in every environment, or it is a segment).
HELD_CHANGES = {
    "serving": _serving_change,
    "split-only": _split_only,
    "off-serving": _off_serving,
    "off-turned-on": _off_turned_on,
    "created-on": _created_on,
    "values": _values,
    "archived": _archived,
    "prerequisites": _prerequisites,
    "created-requiring": _created_requiring,
    "segment": _segment_changed,
}

#: The import's own sentences, word for word: a replace of a flag that is on
#: in production (banner and checkout-copy are), a replace of a flag that is
#: off there (theme is), kept off or turned on, a flag created on in staging,
#: and a segment. Every other change gets the flag-level sentence.
HELD_SENTENCES = {
    "serving": (
        "Production requires approval for flag changes, and an import cannot be "
        "sent for approval. The flag is on in Production: request this change "
        "with PUT /api/v1/feature-flags/{flag_id}/environments/production, which "
        "applies it when an approver approves it, or ask a superuser to turn "
        "approval off for the import."
    ),
    "split-only": (
        "Production requires approval for flag changes, and an import cannot be "
        "sent for approval. The flag is on in Production: request this change "
        "with PUT /api/v1/feature-flags/{flag_id}/environments/production, which "
        "applies it when an approver approves it, or ask a superuser to turn "
        "approval off for the import."
    ),
    "off-serving": (
        "Production requires approval for flag changes, and an import cannot be "
        "sent for approval. Request this change with PUT "
        "/api/v1/feature-flags/{flag_id}/environments/production, which applies "
        "it when an approver approves it, or ask a superuser to turn approval off "
        "for the import."
    ),
    "off-turned-on": (
        "Production requires approval for flag changes, and an import cannot be "
        "sent for approval. Request this change with PUT "
        "/api/v1/feature-flags/{flag_id}/environments/production, which applies "
        "it when an approver approves it, or ask a superuser to turn approval off "
        "for the import."
    ),
    "created-on": (
        "Staging requires approval for flag changes, and an import cannot be sent "
        "for approval. Import the flag off in Staging and request turning it on "
        "there, or ask a superuser to turn approval off for the import."
    ),
    "segment": (
        "An import does not change an existing segment while an environment "
        "requires approval (staging): a segment applies in every environment, "
        "and an import cannot send a change for approval. A superuser can turn "
        "approval off. Nothing was changed."
    ),
}


def _exactly(model, body):
    """*body* is an answer of *model* and holds nothing more: it validates, and
    a round trip through the model gives it back unchanged, so a field the
    model does not declare, at any level, fails."""
    assert model.model_validate(body).model_dump(mode="json", exclude_unset=True) == (
        body
    )


@pytest.mark.regression
@pytest.mark.parametrize("change", sorted(HELD_CHANGES))
@pytest.mark.parametrize("caller", ["developer", "superuser"])
def test_a_change_a_protected_environment_holds_is_refused_not_held(
    test_db, db_session, people, client, caller, change
):
    """An import cannot be sent for approval, so while an environment requires
    approval a row it would hold is refused (approval_required), whoever asks:
    the apply answers 409, no approval request is made, and every row and the
    ruleset's version are as they were. With nothing protected the same row is
    imported. Each answer is its schema's, with no other field."""
    from backend.app.api.flag_approval_gate import flag_level_refusal_text

    document = _document(client, people, db_session)
    protected, name, _ = HELD_CHANGES[change](document)
    message = HELD_SENTENCES.get(change) or flag_level_refusal_text(protected)
    expected = {"code": "approval_required", "message": message}
    query = "replace_existing=true"
    user = people[caller]

    unprotected = _import(client, user, document, query=f"mode=dry_run&{query}")
    assert unprotected.status_code == 200, unprotected.text
    _exactly(FlagImportReport, unprotected.json())
    free = _row(unprotected.json(), name)
    assert expected not in free["reasons"], free
    if change != "archived":
        # Archiving is refused anyway (cannot_change), protected or not.
        assert free["action"] in ("create", "replace"), free

    with _protected(test_db, *protected):
        dry = _import(client, user, document, query=f"mode=dry_run&{query}")
        assert dry.status_code == 200, dry.text
        _exactly(FlagImportReport, dry.json())
        row = _row(dry.json(), name)
        assert row["action"] == "refuse", row
        assert expected in row["reasons"], row
        before, version = _stored(test_db), _ruleset_version(test_db)
        applied = _import(client, user, document, query=f"mode=apply&{query}")
        assert applied.status_code == 409, applied.text
        assert list(applied.json()) == ["detail"], applied.text
        _exactly(FlagImportRefused, applied.json()["detail"])
        detail = applied.json()["detail"]
        assert (detail["code"], detail["applied"]) == ("import_refused", False)
        assert expected in _row(detail, name)["reasons"]
        assert _stored(test_db) == before
        assert _ruleset_version(test_db) == version


@pytest.mark.regression
def test_only_what_a_protected_environment_holds_is_refused(
    test_db, db_session, people, client
):
    """With only staging protected, a change to production is imported, and so
    is a flag created off in staging."""
    document = _document(client, people, db_session)
    _serving_change(document)
    document["flags"].append(_new_flag("p1-created-off"))
    with _protected(test_db, "staging"):
        answer = _import(
            client,
            people["developer"],
            document,
            query="mode=apply&replace_existing=true",
        )
        assert answer.status_code == 200, answer.text
        _exactly(FlagImportReport, answer.json())
        assert _actions(answer.json())["banner"] == "replace"
        assert _actions(answer.json())["p1-created-off"] == "create"


@pytest.mark.regression
def test_approval_turned_on_while_the_import_waits_for_a_row_refuses_its_change(
    test_db, db_session, people, client
):
    """The import reads which environments require approval once it holds its
    rows: production turned to require approval by a transaction that holds a
    flag's row while the import waits for it is what the import decides on.
    The change is refused and nothing is written."""
    from backend.app.models.flag_approval import FlagEnvironmentPolicy

    _flag(db_session, "waiting", rollout_percentage=10)
    document = _empty_document(flags=[_new_flag("waiting", rollout_percentage=30)])

    def require_approval(flag):
        object_session(flag).add(
            FlagEnvironmentPolicy(environment="production", requires_approval=True)
        )

    before = _stored(test_db)
    try:
        with _row_held(test_db, "waiting", then=require_approval, seconds=2.0):
            answer = _import(
                client,
                people["developer"],
                document,
                query="mode=apply&replace_existing=true",
            )
        assert answer.status_code == 409, answer.text
        (row,) = answer.json()["detail"]["items"]
        assert row["action"] == "refuse", row
        assert [reason["code"] for reason in row["reasons"]] == ["approval_required"]
        assert _stored(test_db) == before
    finally:
        session = _session(test_db)
        try:
            session.query(FlagEnvironmentPolicy).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()


# --- what an answer never holds ---------------------------------------------------


@pytest.mark.regression
def test_no_answer_repeats_a_value_from_the_document(
    test_db, db_session, people, client
):
    """A sentinel in a refused member id, a rule value, a refused key, a
    segment name and a converter's note reaches no 200, 409 or 422."""
    sentinel = "SENTINEL-x121b"
    segment = {
        "id": str(uuid.uuid4()),
        "name": sentinel,
        "description": None,
        "kind": "id_list",
        "status": "active",
        "members": ["b", sentinel * 20],
    }
    valued = _new_flag("valued")
    valued["environments"]["production"]["targeting_rules"] = {
        "groups": [
            {
                "conditions": [
                    {"attribute": sentinel, "operator": sentinel, "value": sentinel}
                ]
            }
        ]
    }
    bad_key = _new_flag(f"{sentinel}-KEY")
    document = _empty_document(
        segments=[segment],
        flags=[valued, bad_key],
        conversion={
            "not_converted": [{"kind": "flag", "key": sentinel, "reason": sentinel}],
            "warnings": [{"key": sentinel, "warning": sentinel}],
        },
    )
    dry = _import(client, people["admin"], document)
    assert dry.status_code == 200
    assert {w["code"] for w in dry.json()["warnings"]} == {"converted"}
    applied = _import(client, people["admin"], document, query="mode=apply")
    assert applied.status_code == 409
    broken = dict(document, **{sentinel: sentinel})
    whole = _import(client, people["admin"], broken)
    assert whole.status_code == 422
    for response in (dry, applied, whole):
        assert sentinel not in response.text, response.text[:500]


# --- the bound-size apply, timed (printed, never asserted) ------------------------


def test_the_bound_size_apply_is_timed(test_db, people, client, capsys):
    """1,000 flags, 200 segments and 100,000 members, applied into an empty
    install three times: the best time is printed for the record."""
    segments = []
    for index in range(200):
        segments.append(
            {
                "id": str(uuid.UUID(int=index + 1, version=4)),
                "name": f"List {index}",
                "description": None,
                "kind": "id_list",
                "status": "active",
                "members": sorted(f"u{index:03d}-{n:03d}" for n in range(500)),
            }
        )
    flags = [
        _new_flag(f"bound-{index:04d}", rollout_percentage=index % 100)
        for index in range(1_000)
    ]
    document = _empty_document(segments=segments, flags=flags)
    times = []
    for _ in range(3):
        _empty(test_db)
        started = time.perf_counter()
        response = _import(client, people["admin"], document, query="mode=apply")
        times.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text[:300]
    _empty(test_db)
    with capsys.disabled():
        print(f"\nbound-size apply: best of three {min(times):.2f} s")
