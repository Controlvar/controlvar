"""A superuser turns approval for flag changes on or off per environment (#2013).

``PUT /api/v1/environments/{environment}`` on Postgres, signed in with local
tokens, read back in a session of the test's own:

* only a superuser may send it: anyone else gets 403 ``Not enough
  permissions``, whatever the body or the environment, and nothing changes;
* an unknown field, a null or an unknown role answers 422, no body 422;
* an empty body, or values the environment already has, answers 200 and
  writes nothing: no row, no audit entry;
* a change writes one ``environment_policy_update`` entry, with the setting
  before and after, in the change's own transaction: with the entry refused
  the answer is 500 and the setting is as it was;
* the next flag change reads it: held once approval is on, applied once it
  is off; a request already waiting stays waiting and is decided under the
  stored approver role;
* two first changes at once, and a change committed by another connection
  just before the lock, give one row and a true ``before``;
* it reads and writes the setting alone: no flag and no approval request.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api import flag_approval_gate as gate
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_approval import FlagEnvironmentPolicy
from backend.app.models.user import UserRole
from backend.tests.integration.api.test_flag_approval_refusals import (
    APPROVAL_REQUESTS,
    FLAGS,
    SCHEMA,
    auth,
    make_flag,
    make_user,
    remove_what_the_test_created,
    requests_of,
    rows,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "fa2013p"
ENVIRONMENTS = "/api/v1/environments"
ACTION = "environment_policy_update"
#: The answer of every non-superuser.
REFUSED = {"detail": "Not enough permissions"}
#: What an environment with no row has.
DEFAULTS = {"requires_approval": False, "approver_role": "ADMIN"}


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    yield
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
        "superuser": make_user(db_session, PREFIX, UserRole.VIEWER, superuser=True),
        "admin": make_user(db_session, PREFIX, UserRole.ADMIN),
        "developer": make_user(db_session, PREFIX, UserRole.DEVELOPER),
        "requester": make_user(db_session, PREFIX, UserRole.DEVELOPER),
        "analyst": make_user(db_session, PREFIX, UserRole.ANALYST),
        "viewer": make_user(db_session, PREFIX, UserRole.VIEWER),
    }


# --- helpers ------------------------------------------------------------------


def _set(client, user, environment, body):
    return client.put(f"{ENVIRONMENTS}/{environment}", json=body, headers=auth(user))


def _policies(fresh):
    """Every stored policy row, by environment: (requires, role, updated_by)."""
    session = fresh()
    try:
        return {
            row.environment: (row.requires_approval, row.approver_role, row.updated_by)
            for row in session.query(FlagEnvironmentPolicy).all()
        }
    finally:
        session.close()


def _row_text(fresh, environment):
    """The environment's row as Postgres's own JSON text, or None."""
    session = fresh()
    try:
        found = session.execute(
            text(
                f"SELECT row_to_json(t)::text FROM {SCHEMA}.flag_environment_policies t "
                "WHERE environment = :e"
            ),
            {"e": environment},
        ).first()
        return None if found is None else found[0]
    finally:
        session.close()


def _entries(fresh):
    session = fresh()
    try:
        return (
            session.query(AuditLog)
            .filter(AuditLog.action_type == ACTION)
            .order_by(AuditLog.timestamp)
            .all()
        )
    finally:
        session.close()


def _commit_from_another_connection(test_db, sql, **params):
    with test_db.connect() as other:
        other.execute(text(sql), params)
        other.commit()


def _insert_row(test_db, environment, requires, role):
    _commit_from_another_connection(
        test_db,
        f"INSERT INTO {SCHEMA}.flag_environment_policies "
        "(id, environment, requires_approval, approver_role, created_at, updated_at) "
        "VALUES (:id, :e, :r, :role, now(), now())",
        id=str(uuid.uuid4()),
        e=environment,
        r=requires,
        role=role,
    )


def _before_statement(test_db, matches, act):
    """Run *act* once, from inside the first statement *matches* accepts,
    just before it is sent. Returns (installed hook, what it saw)."""
    seen = []

    def hook(conn, cursor, statement, parameters, context, executemany):
        if seen or not matches(statement):
            return
        seen.append(statement)
        act()

    sa_event.listen(test_db, "before_cursor_execute", hook)
    return hook, seen


def _is_insert(statement):
    return statement.lstrip().startswith("INSERT") and (
        "flag_environment_policies" in statement
    )


def _is_lock(statement):
    return "flag_environment_policies" in statement and "FOR UPDATE" in statement


# --- who may change it ------------------------------------------------------------


@pytest.mark.parametrize("persona", ["admin", "developer", "analyst", "viewer"])
def test_only_a_superuser_changes_the_approval_setting(
    client, db_session, fresh, people, persona
):
    _set(client, people["superuser"], "production", {"requires_approval": True})
    before = _row_text(fresh, "production")
    entries = len(_entries(fresh))
    for environment, body in (
        ("production", {"requires_approval": False}),
        ("staging", {"requires_approval": True, "approver_role": "DEVELOPER"}),
        ("production", {}),
        ("nowhere", {"requires_approval": False}),
        ("production", {"unknown": 1}),
    ):
        response = _set(client, people[persona], environment, body)
        assert (response.status_code, response.json()) == (403, REFUSED), (
            persona,
            environment,
            body,
        )
    assert _row_text(fresh, "production") == before
    assert set(_policies(fresh)) == {"production"}
    assert len(_entries(fresh)) == entries


def test_signed_out_it_answers_401(client, fresh):
    response = client.put(
        f"{ENVIRONMENTS}/production", json={"requires_approval": True}
    )
    assert response.status_code == 401
    assert _policies(fresh) == {}


# --- what it accepts --------------------------------------------------------------


@pytest.mark.parametrize(
    "environment, body",
    [
        ("production", {"unknown": True}),
        ("production", {"requires_approval": True, "unknown": True}),
        ("production", {"requires_approval": None}),
        ("production", {"approver_role": None}),
        ("production", {"approver_role": "admin"}),
        ("production", {"approver_role": "VIEWER"}),
        ("production", {"requires_approval": "maybe"}),
        ("nowhere", {"requires_approval": True}),
    ],
)
def test_an_unknown_field_a_null_or_a_bad_value_answers_422(
    client, fresh, people, environment, body
):
    response = _set(client, people["superuser"], environment, body)
    assert response.status_code == 422, response.text
    assert _policies(fresh) == {}
    assert _entries(fresh) == []


def test_no_body_answers_422(client, fresh, people):
    response = client.put(
        f"{ENVIRONMENTS}/production", headers=auth(people["superuser"])
    )
    assert response.status_code == 422, response.text
    assert _policies(fresh) == {}


@pytest.mark.regression
def test_an_empty_body_answers_200_and_writes_nothing(client, fresh, people):
    su = people["superuser"]
    response = _set(client, su, "staging", {})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "key": "staging",
        "name": "Staging",
        "default": False,
        **DEFAULTS,
    }
    assert _policies(fresh) == {}
    assert _entries(fresh) == []

    _set(client, su, "staging", {"requires_approval": True})
    row, entries = _row_text(fresh, "staging"), len(_entries(fresh))
    response = _set(client, su, "staging", {})
    assert response.status_code == 200, response.text
    assert response.json()["requires_approval"] is True
    assert _row_text(fresh, "staging") == row
    assert len(_entries(fresh)) == entries


@pytest.mark.regression
@pytest.mark.parametrize(
    "body",
    [
        {"requires_approval": False},
        {"approver_role": "ADMIN"},
        {"requires_approval": False, "approver_role": "ADMIN"},
    ],
)
def test_the_values_it_already_has_write_nothing(client, fresh, people, body):
    """With no row the defaults are what it has: no row is made."""
    su = people["superuser"]
    response = _set(client, su, "development", body)
    assert response.status_code == 200, response.text
    assert {k: response.json()[k] for k in DEFAULTS} == DEFAULTS
    assert _policies(fresh) == {}
    assert _entries(fresh) == []

    _set(client, su, "development", {"requires_approval": True})
    row, entries = _row_text(fresh, "development"), len(_entries(fresh))
    again = _set(client, su, "development", {"requires_approval": True})
    assert again.status_code == 200, again.text
    assert _row_text(fresh, "development") == row
    assert len(_entries(fresh)) == entries


# --- a change, and its entry ------------------------------------------------------


@pytest.mark.regression
def test_a_superuser_turns_approval_on_and_off_and_each_is_recorded(
    client, fresh, people
):
    su = people["superuser"]
    on = _set(client, su, "production", {"requires_approval": True})
    assert on.status_code == 200, on.text
    assert on.json() == {
        "key": "production",
        "name": "Production",
        "default": True,
        "requires_approval": True,
        "approver_role": "ADMIN",
    }
    listed = client.get(ENVIRONMENTS, headers=auth(people["viewer"])).json()
    assert listed[0] == on.json()
    assert _policies(fresh) == {"production": (True, "ADMIN", su.id)}

    role = _set(client, su, "production", {"approver_role": "DEVELOPER"})
    off = _set(client, su, "production", {"requires_approval": False})
    assert (role.status_code, off.status_code) == (200, 200)
    assert off.json()["approver_role"] == "DEVELOPER", "the role is kept while off"

    session = fresh()
    try:
        (row_id,) = session.query(FlagEnvironmentPolicy.id).one()
    finally:
        session.close()
    entries = _entries(fresh)
    assert [
        (e.entity_type, e.entity_id, e.entity_name, e.user_id, e.reason)
        for e in entries
    ] == [("environment", row_id, "production", su.id, None)] * 3
    assert [(json.loads(e.old_value), json.loads(e.new_value)) for e in entries] == [
        (DEFAULTS, {"requires_approval": True, "approver_role": "ADMIN"}),
        (
            {"requires_approval": True, "approver_role": "ADMIN"},
            {"requires_approval": True, "approver_role": "DEVELOPER"},
        ),
        (
            {"requires_approval": True, "approver_role": "DEVELOPER"},
            {"requires_approval": False, "approver_role": "DEVELOPER"},
        ),
    ]


_REFUSE = f"{SCHEMA}.fa2013p_refuse"


@pytest.fixture
def refuse_audit_inserts(db_session):
    """Every insert into ``audit_logs`` raises, until lifted."""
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
                f"CREATE TRIGGER fa2013p_refuse BEFORE INSERT ON {SCHEMA}.audit_logs "
                f"FOR EACH ROW EXECUTE FUNCTION {_REFUSE}()"
            )
        )
        db_session.commit()
        made.append(True)

    def lift():
        db_session.rollback()
        db_session.execute(
            text(f"DROP TRIGGER IF EXISTS fa2013p_refuse ON {SCHEMA}.audit_logs")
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
def test_with_its_entry_refused_the_setting_is_unchanged(
    client, fresh, people, refuse_audit_inserts
):
    install, lift = refuse_audit_inserts
    su = people["superuser"]
    install()
    first = _set(client, su, "production", {"requires_approval": True})
    assert first.status_code == 500, first.text
    assert _policies(fresh) == {}, "approval turned on with no audit entry"
    lift()
    assert (
        _set(client, su, "production", {"requires_approval": True}).status_code == 200
    )
    row = _row_text(fresh, "production")
    install()
    second = _set(client, su, "production", {"requires_approval": False})
    assert second.status_code == 500, second.text
    assert _row_text(fresh, "production") == row, "approval turned off with no entry"
    lift()
    assert len(_entries(fresh)) == 1


# --- what the next flag change does ---------------------------------------------


@pytest.mark.regression
def test_the_next_change_reads_the_setting_at_once(client, db_session, fresh, people):
    """Held from the request after approval is turned on; applied from the
    request after it is turned off."""
    su, dev = people["superuser"], people["developer"]
    flag = make_flag(db_session, PREFIX, dev, FeatureFlagStatus.ACTIVE, 10)
    url = f"{FLAGS}/{flag.id}/environments/production"
    first = client.put(url, json={"rollout_percentage": 20}, headers=auth(dev))
    assert first.status_code == 200, first.text

    assert (
        _set(client, su, "production", {"requires_approval": True}).status_code == 200
    )
    held = client.put(url, json={"rollout_percentage": 30}, headers=auth(dev))
    assert held.status_code == 202, (
        f"a change applied after production was protected: {held.status_code}"
    )
    stable = client.put(
        f"{FLAGS}/{flag.id}", json={"rollout_percentage": 40}, headers=auth(dev)
    )
    assert (stable.status_code, stable.json()) == (
        403,
        {"detail": gate.production_refusal_text(flag.id)},
    )

    assert (
        _set(client, su, "production", {"requires_approval": False}).status_code == 200
    )
    applied = client.put(url, json={"rollout_percentage": 50}, headers=auth(dev))
    assert applied.status_code == 200, applied.text
    session = fresh()
    try:
        assert session.get(FeatureFlag, flag.id).rollout_percentage == 50
    finally:
        session.close()


def test_turning_staging_on_refuses_a_flags_deletion(client, db_session, fresh, people):
    """A flag's key, values, archiving and deletion apply in every environment:
    refused while any environment requires approval."""
    su, dev = people["superuser"], people["developer"]
    flag = make_flag(db_session, PREFIX, dev, FeatureFlagStatus.ACTIVE, 10)
    assert _set(client, su, "staging", {"requires_approval": True}).status_code == 200
    response = client.delete(f"{FLAGS}/{flag.id}", headers=auth(dev))
    assert (response.status_code, response.json()) == (
        403,
        {"detail": gate.flag_level_refusal_text(["staging"])},
    )
    session = fresh()
    try:
        assert session.get(FeatureFlag, flag.id) is not None
    finally:
        session.close()


def test_turning_staging_on_refuses_a_flags_prerequisites(
    client, db_session, fresh, people
):
    """A flag's prerequisites apply in every environment (#2014): once staging
    requires approval, a developer's PUT of them is refused and stores
    nothing."""
    su, dev = people["superuser"], people["developer"]
    flag = make_flag(db_session, PREFIX, dev, FeatureFlagStatus.ACTIVE, 10)
    required = make_flag(db_session, PREFIX, dev, FeatureFlagStatus.ACTIVE, 100)
    assert _set(client, su, "staging", {"requires_approval": True}).status_code == 200
    before = rows(fresh, [flag.id])
    response = client.put(
        f"{FLAGS}/{flag.id}/prerequisites",
        json={"prerequisites": [{"key": required.key, "is": "on"}]},
        headers=auth(dev),
    )
    assert (response.status_code, response.json()) == (
        403,
        {"detail": gate.flag_level_refusal_text(["staging"])},
    )
    assert rows(fresh, [flag.id]) == before


@pytest.mark.regression
def test_turning_approval_off_leaves_a_waiting_request_to_the_stored_role(
    client, db_session, fresh, people
):
    su = people["superuser"]
    requester, approver = people["requester"], people["developer"]
    flag = make_flag(db_session, PREFIX, requester, FeatureFlagStatus.ACTIVE, 10)
    turned_on = _set(
        client,
        su,
        "production",
        {"requires_approval": True, "approver_role": "DEVELOPER"},
    )
    assert turned_on.status_code == 200, turned_on.text
    held = client.put(
        f"{FLAGS}/{flag.id}/environments/production",
        json={"rollout_percentage": 20},
        headers=auth(requester),
    )
    assert held.status_code == 202, held.text
    request_id = held.json()["approval_request"]["id"]

    off = _set(client, su, "production", {"requires_approval": False})
    assert off.status_code == 200, off.text
    (waiting,) = requests_of(fresh, [flag.id])
    assert waiting.status == "pending", "request cancelled when approval was turned off"

    approved = client.post(
        f"{APPROVAL_REQUESTS}/{request_id}/approve", headers=auth(approver)
    )
    assert approved.status_code == 200, (
        f"request could not be approved after approval was turned off: "
        f"{approved.status_code}"
    )
    assert approved.json()["status"] == "applied"
    session = fresh()
    try:
        assert session.get(FeatureFlag, flag.id).rollout_percentage == 20
    finally:
        session.close()


# --- at the same moment as another connection ------------------------------------


@pytest.mark.regression
def test_a_row_committed_just_before_its_insert_gives_one_row(
    client, test_db, fresh, people
):
    """Two first changes at once: the other's row is committed between this
    PUT's read and its insert. One row, this PUT's change on top of it."""
    su = people["superuser"]
    hook, seen = _before_statement(
        test_db,
        _is_insert,
        lambda: _insert_row(test_db, "production", False, "DEVELOPER"),
    )
    try:
        response = _set(client, su, "production", {"requires_approval": True})
    finally:
        sa_event.remove(test_db, "before_cursor_execute", hook)
    assert seen, "the PUT sent no insert"
    assert response.status_code == 200, response.text
    assert _policies(fresh) == {"production": (True, "DEVELOPER", su.id)}
    (entry,) = _entries(fresh)
    assert json.loads(entry.old_value) == {
        "requires_approval": False,
        "approver_role": "DEVELOPER",
    }


@pytest.mark.regression
def test_the_same_values_committed_just_before_its_insert_add_no_entry(
    client, test_db, fresh, people
):
    su = people["superuser"]
    hook, seen = _before_statement(
        test_db,
        _is_insert,
        lambda: _insert_row(test_db, "production", True, "ADMIN"),
    )
    try:
        response = _set(client, su, "production", {"requires_approval": True})
    finally:
        sa_event.remove(test_db, "before_cursor_execute", hook)
    assert seen and response.status_code == 200, response.text
    assert _policies(fresh) == {"production": (True, "ADMIN", None)}
    assert _entries(fresh) == []


@pytest.mark.regression
def test_a_change_committed_just_before_its_lock_is_its_before(
    client, test_db, fresh, people
):
    """Another connection turns approval on just before this PUT locks the
    row; this PUT sends only the role. The entry's ``before`` is the committed
    row, and approval stays on."""
    su = people["superuser"]
    _insert_row(test_db, "production", False, "ADMIN")
    hook, seen = _before_statement(
        test_db,
        _is_lock,
        lambda: _commit_from_another_connection(
            test_db,
            f"UPDATE {SCHEMA}.flag_environment_policies SET requires_approval = true "
            "WHERE environment = 'production'",
        ),
    )
    try:
        response = _set(client, su, "production", {"approver_role": "DEVELOPER"})
    finally:
        sa_event.remove(test_db, "before_cursor_execute", hook)
    assert seen, "the PUT took no lock"
    assert response.status_code == 200, response.text
    assert response.json()["requires_approval"] is True
    assert _policies(fresh) == {"production": (True, "DEVELOPER", su.id)}
    (entry,) = _entries(fresh)
    assert json.loads(entry.old_value) == {
        "requires_approval": True,
        "approver_role": "ADMIN",
    }, "the entry recorded a setting older than the lock"


# --- it touches the setting alone -------------------------------------------------


@pytest.mark.regression
def test_it_sends_nothing_to_flags_or_requests_and_locks_only_the_setting(
    client, db_session, test_db, fresh, people
):
    su, requester = people["superuser"], people["requester"]
    flag = make_flag(db_session, PREFIX, requester, FeatureFlagStatus.ACTIVE, 10)

    def statements(body):
        seen = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            seen.append(statement)

        sa_event.listen(test_db, "before_cursor_execute", capture)
        try:
            response = _set(client, su, "production", body)
        finally:
            sa_event.remove(test_db, "before_cursor_execute", capture)
        assert response.status_code == 200, response.text
        return seen

    turning_on = statements({"requires_approval": True})
    held = client.put(
        f"{FLAGS}/{flag.id}/environments/production",
        json={"rollout_percentage": 20},
        headers=auth(requester),
    )
    assert held.status_code == 202, held.text
    turning_off = statements({"requires_approval": False})
    for sent in (turning_on, turning_off):
        named = [
            s for s in sent if "feature_flags" in s or "flag_approval_requests" in s
        ]
        assert named == [], f"the PUT sent: {named}"
        locks = [s for s in sent if "FOR UPDATE" in s or "FOR NO KEY UPDATE" in s]
        assert len(locks) == 1 and "flag_environment_policies" in locks[0], locks
    (waiting,) = requests_of(fresh, [flag.id])
    assert waiting.status == "pending"
