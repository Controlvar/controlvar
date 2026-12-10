"""Setting a flag's prerequisites through the API (#2014, beta), and deleting
a flag others require.

The real routes on Postgres, signed in with local tokens as non-superusers,
read back in a session of the test's own:

* ``GET`` and ``PUT /feature-flags/{id}/prerequisites``: the list replaced as
  sent, sorted by key, with ``required_by``; an unknown flag is the flag
  routes' own 404 detail, never the router's ``Not Found``;
* each refusal: 422 at its entry, with a fixed sentence that repeats no key
  that was sent; 409 for a cycle, a chain of more than three links and a
  reach of more than 20 flags, naming keys read from the database;
* who may change and read them (by role, not ownership);
* one audit entry per change, saved with it; a list equal to the stored one
  writes nothing;
* two writes at once never store a cycle and never answer 500, and a write
  does not wait for a row that only refers to the flag;
* ``DELETE /feature-flags/{id}`` of a flag others require answers 409
  ``flag_is_prerequisite`` and deletes nothing, also when the database is the
  one that refuses; archiving it is allowed.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints import feature_flags as flag_routes
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.metrics.metric import MetricType, RawMetric
from backend.app.models.user import User, UserRole
from backend.app.services import flag_prerequisite_writes as writes
from backend.app.services.audit_service import AuditService
from backend.app.services.feature_flag_service import FeatureFlagService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "fp2014"
SCHEMA = "test_experimentation"
FLAGS = "/api/v1/feature-flags"

ACTIVE = FeatureFlagStatus.ACTIVE
INACTIVE = FeatureFlagStatus.INACTIVE


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


def _user(db_session, role):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{PREFIX}_{role.value}_{suffix}",
        email=f"{PREFIX}_{suffix}@prereq.test",
        full_name="Flag Prerequisites User",
        hashed_password="unused: this user signs in by token only",
        is_active=True,
        is_superuser=False,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture
def developer(db_session):
    return _user(db_session, UserRole.DEVELOPER)


@pytest.fixture
def fresh(test_db):
    """A session of the test's own, opened per read, never the request's."""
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


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    """Leave nothing behind: other suites list flags and count entries."""
    yield
    s = db_session
    s.rollback()
    flag_ids = [
        r.id
        for r in s.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{PREFIX}-%"))
    ]
    user_ids = [
        r.id for r in s.query(User.id).filter(User.username.like(f"{PREFIX}_%"))
    ]
    s.query(FlagPrerequisite).filter(
        FlagPrerequisite.feature_flag_id.in_(flag_ids)
        | FlagPrerequisite.prerequisite_flag_id.in_(flag_ids)
    ).delete(synchronize_session=False)
    s.query(RawMetric).filter(RawMetric.feature_flag_id.in_(flag_ids)).delete(
        synchronize_session=False
    )
    s.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
        synchronize_session=False
    )
    s.query(AuditLog).filter(
        AuditLog.entity_id.in_(flag_ids) | AuditLog.user_id.in_(user_ids)
    ).delete(synchronize_session=False)
    s.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    s.commit()


# --- helpers ------------------------------------------------------------------


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _flag(db_session, status=ACTIVE, value_type="boolean", **columns):
    flag = FeatureFlag(
        key=f"{PREFIX}-{uuid.uuid4().hex[:10]}",
        name=f"{PREFIX} flag",
        status=status,
        rollout_percentage=100,
        value_type=value_type,
        **columns,
    )
    db_session.add(flag)
    db_session.commit()
    return flag


def _plan(db_session, **columns):
    """A string flag: on "pro", off "free", rules and split as given."""
    return _flag(
        db_session, value_type="string", on_value="pro", off_value="free", **columns
    )


def _put(client, user, flag, entries):
    return client.put(
        f"{FLAGS}/{flag.id}/prerequisites",
        json={"prerequisites": entries},
        headers=_auth(user),
    )


def _on(flag):
    return {"key": flag.key, "is": "on"}


def _rows(fresh, flag):
    """``{(prerequisite id, requirement, value)}`` as stored, with row ids."""
    session = fresh()
    try:
        return {
            (r.id, r.prerequisite_flag_id, r.requirement, json.dumps(r.required_value))
            for r in session.query(FlagPrerequisite).filter(
                FlagPrerequisite.feature_flag_id == flag.id
            )
        }
    finally:
        session.close()


def _every_row(fresh):
    session = fresh()
    try:
        return {
            (r.feature_flag_id, r.prerequisite_flag_id)
            for r in session.query(FlagPrerequisite)
        }
    finally:
        session.close()


def _entries(fresh, flag):
    session = fresh()
    try:
        return [
            (
                e.action_type,
                json.loads(e.old_value) if e.old_value else None,
                json.loads(e.new_value) if e.new_value else None,
            )
            for e in session.query(AuditLog)
            .filter(AuditLog.entity_id == flag.id)
            .order_by(AuditLog.timestamp)
        ]
    finally:
        session.close()


def _updated_at(fresh, flag) -> datetime:
    session = fresh()
    try:
        return session.get(FeatureFlag, flag.id).updated_at
    finally:
        session.close()


# --- set, read, clear -----------------------------------------------------------


def test_a_list_is_stored_sorted_and_read_back(client, developer, db_session, fresh):
    dependent = _flag(db_session)
    gate = _flag(db_session)
    plan = _plan(db_session)
    before = _updated_at(fresh, dependent)

    answer = _put(
        client, developer, dependent, [{"key": plan.key, "value": "pro"}, _on(gate)]
    )
    assert answer.status_code == 200, answer.text
    expected = sorted(
        [{"key": gate.key, "is": "on"}, {"key": plan.key, "value": "pro"}],
        key=lambda item: item["key"],
    )
    assert answer.json() == {"prerequisites": expected, "required_by": []}
    assert {row[1:] for row in _rows(fresh, dependent)} == {
        (gate.id, "on", "null"),
        (plan.id, "value", '"pro"'),
    }
    assert _updated_at(fresh, dependent) > before

    read = client.get(f"{FLAGS}/{dependent.id}/prerequisites", headers=_auth(developer))
    assert read.status_code == 200
    assert read.json() == answer.json()
    required = client.get(f"{FLAGS}/{gate.id}/prerequisites", headers=_auth(developer))
    assert required.json() == {"prerequisites": [], "required_by": [dependent.key]}


def test_an_empty_list_clears_it(client, developer, db_session, fresh):
    dependent, gate = _flag(db_session), _flag(db_session)
    assert _put(client, developer, dependent, [_on(gate)]).status_code == 200
    cleared = _put(client, developer, dependent, [])
    assert cleared.status_code == 200
    assert cleared.json() == {"prerequisites": [], "required_by": []}
    assert _rows(fresh, dependent) == set()


def test_each_change_writes_one_audit_entry_and_an_equal_list_writes_nothing(
    client, developer, db_session, fresh
):
    """The entry records the keys before and after and names the change in
    ``changed_fields``; a value required is a flag value, never stored."""
    dependent, gate = _flag(db_session), _flag(db_session)
    plan = _plan(db_session, targeting_rules={"value": "vip", "groups": []})
    assert _put(client, developer, dependent, [_on(gate)]).status_code == 200
    assert _entries(fresh, dependent) == [
        (
            "feature_flag_update",
            {"prerequisites": []},
            {"prerequisites": [gate.key], "changed_fields": ["prerequisites"]},
        )
    ]
    rows, moved = _rows(fresh, dependent), _updated_at(fresh, dependent)

    again = _put(client, developer, dependent, [_on(gate)])
    assert again.status_code == 200
    assert again.json()["prerequisites"] == [{"key": gate.key, "is": "on"}]
    assert len(_entries(fresh, dependent)) == 1
    assert _rows(fresh, dependent) == rows
    assert _updated_at(fresh, dependent) == moved

    # A value required, then another: the second changes no key, and the
    # entry names the change without either value.
    for value in ("pro", "vip"):
        sent = [_on(gate), {"key": plan.key, "value": value}]
        assert _put(client, developer, dependent, sent).status_code == 200
    entries = _entries(fresh, dependent)
    assert len(entries) == 3
    assert "pro" not in json.dumps(entries) and "vip" not in json.dumps(entries)
    assert entries[-1][1:] == (None, {"changed_fields": ["prerequisites"]})


def test_a_change_whose_audit_entry_fails_is_not_made(
    client, developer, db_session, fresh, monkeypatch
):
    dependent, gate = _flag(db_session), _flag(db_session)

    def broken(*args, **kwargs):
        raise RuntimeError("audit store down")

    monkeypatch.setattr(AuditService, "record", broken)
    answer = _put(client, developer, dependent, [_on(gate)])
    assert answer.status_code == 500
    assert _rows(fresh, dependent) == set()
    assert _updated_at(fresh, dependent) == dependent.updated_at


# --- who may ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "role, allowed",
    [
        (UserRole.ADMIN, True),
        (UserRole.DEVELOPER, True),
        (UserRole.ANALYST, False),
        (UserRole.VIEWER, False),
    ],
)
def test_changing_them_is_a_flag_change_by_role(
    client, db_session, fresh, role, allowed
):
    user = _user(db_session, role)
    dependent, gate = _flag(db_session), _flag(db_session)
    answer = _put(client, user, dependent, [_on(gate)])
    if allowed:
        assert answer.status_code == 200, answer.text
        assert len(_rows(fresh, dependent)) == 1
    else:
        assert answer.status_code == 403
        assert answer.json() == {
            "detail": "Not enough permissions to update this feature flag"
        }
        assert _rows(fresh, dependent) == set()
    read = client.get(f"{FLAGS}/{dependent.id}/prerequisites", headers=_auth(user))
    assert read.status_code == 200


@pytest.mark.parametrize("method", ["get", "put"])
def test_an_unknown_flag_is_the_flag_routes_404(client, developer, method):
    """Told apart from a release without these routes, whose router answers
    ``{"detail": "Not Found"}``."""
    answer = getattr(client, method)(
        f"{FLAGS}/{uuid.uuid4()}/prerequisites",
        headers=_auth(developer),
        **({"json": {"prerequisites": []}} if method == "put" else {}),
    )
    assert answer.status_code == 404
    assert answer.json() == {"detail": "Feature flag not found"}


# --- 422 ----------------------------------------------------------------------------


def _refusals(answer):
    assert answer.status_code == 422, answer.text
    return [(tuple(e["loc"]), e["msg"]) for e in answer.json()["detail"]]


def test_each_entry_is_refused_at_its_place_with_a_fixed_sentence(
    client, developer, db_session, fresh
):
    dependent = _flag(db_session)
    gate = _flag(db_session)
    plan = _plan(db_session)
    sent_unknown = f"{PREFIX}-no-such-{uuid.uuid4().hex[:6]}"
    answer = _put(
        client,
        developer,
        dependent,
        [
            _on(gate),
            _on(gate),
            {"key": sent_unknown, "is": "on"},
            _on(dependent),
            _on(plan),
            {"key": plan.key, "value": "free"},
        ],
    )
    refusals = _refusals(answer)
    assert refusals == [
        (("body", "prerequisites", 1, "key"), writes.LISTED_TWICE),
        (("body", "prerequisites", 2, "key"), writes.NO_SUCH_FLAG),
        (("body", "prerequisites", 3, "key"), writes.ITSELF_REFUSED),
        (("body", "prerequisites", 5, "key"), writes.LISTED_TWICE),
    ]
    assert sent_unknown not in answer.text
    assert _rows(fresh, dependent) == set()


@pytest.mark.parametrize(
    "case, value, where, sentence",
    [
        ("boolean", True, "gate", writes.BOOLEAN_TAKES_ON),
        ("off value", "free", "plan", writes.OFF_VALUE_REFUSED),
        ("not served", "enterprise", "plan", writes.NOT_SERVED),
        (
            "wrong type",
            7,
            "plan",
            "value must be a string, because value_type is string",
        ),
    ],
)
def test_a_value_the_flag_cannot_be_required_to_serve_is_refused(
    client, developer, db_session, fresh, case, value, where, sentence
):
    dependent = _flag(db_session)
    flags = {"gate": _flag(db_session), "plan": _plan(db_session)}
    answer = _put(
        client, developer, dependent, [{"key": flags[where].key, "value": value}]
    )
    assert _refusals(answer) == [(("body", "prerequisites", 0, "value"), sentence)]
    assert _rows(fresh, dependent) == set()


def test_a_value_served_only_by_a_split_or_a_rule_somewhere_is_accepted(
    client, developer, db_session, fresh
):
    """Its on value, a value of its split, a rule's own value, in any
    environment: a staging-only split value counts."""
    dependent = _flag(db_session)
    plan = _plan(
        db_session,
        targeting_rules={
            "logical_operator": "OR",
            "value": "vip",
            "groups": [
                {
                    "logical_operator": "AND",
                    "conditions": [
                        {"attribute": "tier", "operator": "equals", "value": "gold"}
                    ],
                }
            ],
        },
    )
    db_session.add(
        FlagEnvironmentSetting(
            feature_flag_id=plan.id,
            environment="staging",
            is_active=True,
            rollout_percentage=100,
            split=[
                {"value": "pro", "weight": 40},
                {"value": "team", "weight": 30},
                {"value": "solo", "weight": 30},
            ],
        )
    )
    db_session.commit()
    for value in ("pro", "vip", "team"):
        answer = _put(client, developer, dependent, [{"key": plan.key, "value": value}])
        assert answer.status_code == 200, (value, answer.text)


@pytest.mark.parametrize(
    "body, where",
    [
        ({"prerequisites": [{"key": "a", "is": "on", "value": "x"}]}, (0,)),
        ({"prerequisites": [{"key": "a"}]}, (0,)),
        ({"prerequisites": [{"key": "a", "is": None}]}, (0, "is")),
        ({"prerequisites": [{"key": "a", "is": "off"}]}, (0, "is")),
        ({"prerequisites": [{"key": "A B", "is": "on"}]}, (0, "key")),
        ({"prerequisites": [{"key": "a\u0000", "is": "on"}]}, (0, "key")),
        ({"prerequisites": [], "environment": "staging"}, ()),
        ({"prerequisites": [{"key": f"k{i}", "is": "on"} for i in range(11)]}, ()),
    ],
    ids=[
        "both",
        "neither",
        "is null",
        "is off",
        "not a key",
        "nul",
        "environment",
        "eleven",
    ],
)
def test_a_body_of_the_wrong_shape_is_refused_whatever_the_flag(
    client, developer, db_session, fresh, body, where
):
    dependent = _flag(db_session)
    answer = client.put(
        f"{FLAGS}/{dependent.id}/prerequisites", json=body, headers=_auth(developer)
    )
    assert answer.status_code == 422, answer.text
    places = [tuple(e["loc"])[2:] for e in answer.json()["detail"]]
    assert places == [where], places
    assert _rows(fresh, dependent) == set()


def test_ten_entries_are_accepted(client, developer, db_session, fresh):
    dependent = _flag(db_session)
    gates = [_flag(db_session) for _ in range(10)]
    answer = _put(client, developer, dependent, [_on(gate) for gate in gates])
    assert answer.status_code == 200, answer.text
    assert len(_rows(fresh, dependent)) == 10


# --- 409 ----------------------------------------------------------------------------


def test_a_cycle_is_refused_naming_the_keys_and_a_diamond_is_not(
    client, developer, db_session, fresh
):
    a, b, c, d = (_flag(db_session) for _ in range(4))
    assert _put(client, developer, a, [_on(b)]).status_code == 200
    two = _put(client, developer, b, [_on(a)])
    assert two.status_code == 409
    assert two.json()["detail"]["code"] == "prerequisite_cycle"
    assert two.json()["detail"]["path"] == [b.key, a.key, b.key]
    assert f"({b.key} → {a.key} → {b.key})" in two.json()["detail"]["message"]

    assert _put(client, developer, b, [_on(c)]).status_code == 200
    three = _put(client, developer, c, [_on(a)])
    assert three.status_code == 409
    assert three.json()["detail"]["path"] == [c.key, a.key, b.key, c.key]

    # A diamond: a needs b and c, both need d. Not a cycle.
    assert _put(client, developer, c, [_on(d)]).status_code == 200
    assert _put(client, developer, b, [_on(c), _on(d)]).status_code == 200
    assert _put(client, developer, a, [_on(b), _on(c)]).status_code == 200
    assert _every_row(fresh) >= {(a.id, b.id), (a.id, c.id), (b.id, d.id)}


def test_a_chain_of_three_links_is_the_deepest(client, developer, db_session, fresh):
    a, b, c, d, e = (_flag(db_session) for _ in range(5))
    for dependent, required in ((a, b), (b, c), (c, d)):
        assert _put(client, developer, dependent, [_on(required)]).status_code == 200
    below = _put(client, developer, d, [_on(e)])
    assert below.status_code == 409
    detail = below.json()["detail"]
    assert detail["code"] == "prerequisite_too_deep"
    assert detail["path"] == [a.key, b.key, c.key, d.key, e.key]
    above = _put(client, developer, e, [_on(a)])
    assert above.status_code == 409
    assert above.json()["detail"]["code"] == "prerequisite_too_deep"
    assert (d.id, e.id) not in _every_row(fresh)


def test_a_flag_reaches_at_most_twenty_flags(client, developer, db_session, fresh):
    top = _flag(db_session)
    middle = [_flag(db_session) for _ in range(10)]
    bottom = [_flag(db_session) for _ in range(11)]
    assert _put(client, developer, top, [_on(f) for f in middle]).status_code == 200
    first = _put(client, developer, middle[0], [_on(f) for f in bottom[:10]])
    assert first.status_code == 200  # top reaches 20
    over = _put(client, developer, middle[1], [_on(bottom[10])])
    assert over.status_code == 409
    detail = over.json()["detail"]
    assert detail["code"] == "prerequisite_reach"
    assert detail["path"] == [top.key]
    assert "reach 21 flags" in detail["message"]
    assert _rows(fresh, middle[1]) == set()


# --- two writes at once -------------------------------------------------------------


def _both(client, user, first, second, pause=None):
    """Send two PUTs at once; their answers in order."""
    answers = [None, None]

    def send(index, flag, entries):
        answers[index] = _put(client, user, flag, entries)

    threads = [
        threading.Thread(target=send, args=(0, *first)),
        threading.Thread(target=send, args=(1, *second)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return answers


@pytest.mark.regression
def test_two_writes_at_once_never_store_a_cycle(
    client, developer, db_session, fresh, monkeypatch
):
    """Each write holds at its graph check until the other reaches its own or
    a second passes: without the lock both checks see no cycle."""
    a, b = _flag(db_session), _flag(db_session)
    barrier = threading.Barrier(2, timeout=1.0)
    real = writes.check_graph

    def held(*args, **kwargs):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return real(*args, **kwargs)

    monkeypatch.setattr(writes, "check_graph", held)
    answers = _both(client, developer, (a, [_on(b)]), (b, [_on(a)]))
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    rows = _every_row(fresh)
    assert not {(a.id, b.id), (b.id, a.id)} <= rows


@pytest.mark.regression
def test_two_writes_along_one_chain_both_succeed(client, developer, db_session, fresh):
    a, b, d = _flag(db_session), _flag(db_session), _flag(db_session)
    answers = _both(client, developer, (a, [_on(b)]), (b, [_on(d)]))
    assert [answer.status_code for answer in answers] == [200, 200]
    assert {(a.id, b.id), (b.id, d.id)} <= _every_row(fresh)


@pytest.mark.regression
def test_a_write_does_not_wait_for_a_row_that_only_refers_to_the_flag(
    client, developer, db_session, fresh, test_db
):
    """An evaluation's metric row refers to the flag (a key-share lock on it).
    A write of the flag's prerequisites locks the row FOR NO KEY UPDATE, so
    it does not wait for that row's transaction."""
    a, b = _flag(db_session), _flag(db_session)
    holder = test_db.connect()
    transaction = holder.begin()
    try:
        holder.execute(text(f"SET search_path TO {SCHEMA}"))
        holder.execute(
            RawMetric.__table__.insert().values(
                id=uuid.uuid4(),
                feature_flag_id=a.id,
                metric_type=MetricType.FLAG_EVALUATION.value,
                value=1.0,
                timestamp=datetime.utcnow(),
            )
        )
        answers = [None]

        def send():
            answers[0] = _put(client, developer, a, [_on(b)])

        thread = threading.Thread(target=send)
        thread.start()
        thread.join(timeout=10)
        finished = not thread.is_alive()
    finally:
        transaction.rollback()
        holder.close()
    if not finished:
        thread.join(timeout=30)
    assert finished, "the write waited for a row that only refers to the flag"
    assert answers[0].status_code == 200


# --- delete and archive ---------------------------------------------------------------


def test_deleting_a_flag_others_require_answers_409_and_deletes_nothing(
    client, developer, db_session, fresh
):
    dependent, gate = _flag(db_session), _flag(db_session)
    db_session.add(
        FlagEnvironmentSetting(
            feature_flag_id=dependent.id,
            environment="development",
            is_active=True,
            rollout_percentage=100,
        )
    )
    db_session.commit()
    assert _put(client, developer, dependent, [_on(gate)]).status_code == 200

    refused = client.delete(f"{FLAGS}/{gate.id}", headers=_auth(developer))
    assert refused.status_code == 409
    assert refused.json() == {
        "detail": {
            "code": "flag_is_prerequisite",
            "message": (
                "This flag is a prerequisite of 1 flag. "
                "Remove it from their prerequisites first."
            ),
            "feature_flags": [
                {
                    "id": str(dependent.id),
                    "key": dependent.key,
                    "name": dependent.name,
                    "environments": ["production", "development"],
                }
            ],
        }
    }
    session = fresh()
    try:
        assert session.get(FeatureFlag, gate.id) is not None
    finally:
        session.close()
    assert len(_rows(fresh, dependent)) == 1

    # The dependent goes, with its own rows; then the flag it required can.
    assert (
        client.delete(f"{FLAGS}/{dependent.id}", headers=_auth(developer)).status_code
        == 204
    )
    assert _every_row(fresh) & {(dependent.id, gate.id)} == set()
    assert (
        client.delete(f"{FLAGS}/{gate.id}", headers=_auth(developer)).status_code == 204
    )


def _answer_for(fresh, flag):
    """What the flag answers a user now, read in a session of the test's own."""
    session = fresh()
    try:
        row = session.get(FeatureFlag, flag.id)
        return FeatureFlagService(session).evaluate_flag_detailed(
            row, "user-1", {}, record_metrics=False
        )["reason"]
    finally:
        session.close()


@pytest.mark.parametrize("how", ["deactivate", "archive"])
def test_turning_a_required_flag_off_or_archiving_it_turns_its_dependents_off(
    client, developer, db_session, fresh, how
):
    """One request each, allowed while other flags require it; the
    requirement stays, and the dependent answers ``prerequisite``."""
    dependent, gate = _flag(db_session), _flag(db_session)
    assert _put(client, developer, dependent, [_on(gate)]).status_code == 200
    assert _answer_for(fresh, dependent) == "rollout"
    if how == "deactivate":
        off = client.post(f"{FLAGS}/{gate.id}/deactivate", headers=_auth(developer))
    else:
        off = client.post(
            f"{FLAGS}/bulk-toggle",
            json={"flag_ids": [str(gate.id)], "action": "archive"},
            headers=_auth(developer),
        )
    assert off.status_code == 200, off.text
    assert len(_rows(fresh, dependent)) == 1
    assert _answer_for(fresh, dependent) == "prerequisite"


def test_an_archived_flag_can_be_required(client, developer, db_session, fresh):
    dependent = _flag(db_session)
    archived = _flag(db_session, status=FeatureFlagStatus.ARCHIVED)
    answer = _put(client, developer, dependent, [_on(archived)])
    assert answer.status_code == 200, answer.text
    assert _answer_for(fresh, dependent) == "prerequisite"


@pytest.mark.regression
def test_a_delete_the_database_refuses_answers_the_same_409(
    client, developer, db_session, fresh, monkeypatch
):
    """A requirement stored after the route's own read: ON DELETE RESTRICT
    refuses (23503), and the answer is the same 409, never 500."""
    dependent, gate = _flag(db_session), _flag(db_session)
    assert _put(client, developer, dependent, [_on(gate)]).status_code == 200
    real = flag_routes.flag_is_prerequisite

    def read_before_the_requirement(db, flag_id, *, refused=False):
        return real(db, flag_id, refused=True) if refused else None

    monkeypatch.setattr(
        flag_routes, "flag_is_prerequisite", read_before_the_requirement
    )
    refused = client.delete(f"{FLAGS}/{gate.id}", headers=_auth(developer))
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "flag_is_prerequisite"
    assert [f["key"] for f in refused.json()["detail"]["feature_flags"]] == [
        dependent.key
    ]
    session = fresh()
    try:
        assert session.get(FeatureFlag, gate.id) is not None
    finally:
        session.close()


@pytest.mark.regression
def test_a_flag_being_required_cannot_be_deleted_until_the_write_commits(
    client, developer, db_session, fresh, monkeypatch
):
    """The write reads the flags it names ``FOR KEY SHARE``: a delete of one
    of them waits for the write's commit, then the database refuses it (409).
    Without that lock the delete goes through first and the write's insert
    fails (500)."""
    dependent, gate = _flag(db_session), _flag(db_session)
    reached, release = threading.Event(), threading.Event()
    real = writes.check_graph

    def held(*args, **kwargs):
        reached.set()
        release.wait(timeout=30)
        return real(*args, **kwargs)

    monkeypatch.setattr(writes, "check_graph", held)
    answers = {}

    def put():
        answers["put"] = _put(client, developer, dependent, [_on(gate)])

    def remove():
        answers["delete"] = client.delete(
            f"{FLAGS}/{gate.id}", headers=_auth(developer)
        )

    writer = threading.Thread(target=put)
    writer.start()
    assert reached.wait(timeout=30), "the write never reached its graph check"
    deleter = threading.Thread(target=remove)
    deleter.start()
    deleter.join(timeout=2)
    waited = deleter.is_alive()
    release.set()
    writer.join(timeout=60)
    deleter.join(timeout=60)
    assert answers["put"].status_code == 200, answers["put"].text
    assert answers["delete"].status_code == 409, answers["delete"].text
    assert waited, "the delete did not wait for the write that requires the flag"
    assert {row[1] for row in _rows(fresh, dependent)} == {gate.id}


@pytest.fixture
def keys_compared_without_punctuation(test_db, db_session):
    """``feature_flags.key`` under an ICU collation that ignores punctuation,
    as glibc's en_US.UTF-8 does (``new-ui`` after ``newsletter``); restored
    afterwards, also when the test fails. The test's own session ends its
    transaction first, so the restore waits for nothing."""
    column = f"{SCHEMA}.feature_flags"
    collation = f"{SCHEMA}.fp2014_shifted"
    with test_db.begin() as conn:
        conn.execute(
            text(
                f"CREATE COLLATION IF NOT EXISTS {collation} "
                "(provider = icu, locale = 'en-US-u-ka-shifted')"
            )
        )
        conn.execute(
            text(
                f"ALTER TABLE {column} ALTER COLUMN key TYPE varchar(100) "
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
                    f"ALTER TABLE {column} ALTER COLUMN key TYPE varchar(100) "
                    'COLLATE "default"'
                )
            )
            conn.execute(text(f"DROP COLLATION IF EXISTS {collation}"))


@pytest.mark.regression
def test_the_order_and_a_no_op_do_not_depend_on_the_databases_collation(
    client, developer, db_session, fresh, keys_compared_without_punctuation
):
    """Keys are ordered by their characters' codes, as Python sorts them, so
    the stored list read back equals the list sent: sending it again writes
    nothing, and every answer lists keys in one order."""
    tag = uuid.uuid4().hex[:6]
    dependent, gate = _flag(db_session), _flag(db_session)
    pair = []
    for name in ("new-ui", "newsletter"):
        flag = FeatureFlag(
            key=f"{PREFIX}-{tag}-{name}",
            name=f"{PREFIX} flag",
            status=ACTIVE,
            rollout_percentage=100,
        )
        db_session.add(flag)
        db_session.commit()
        pair.append(flag)
    keys = sorted(flag.key for flag in pair)

    first = _put(client, developer, dependent, [_on(f) for f in reversed(pair)])
    assert first.status_code == 200, first.text
    moved = _updated_at(fresh, dependent)
    again = _put(client, developer, dependent, [_on(f) for f in pair])
    assert again.status_code == 200, again.text
    assert len(_entries(fresh, dependent)) == 1
    assert _updated_at(fresh, dependent) == moved
    read = client.get(f"{FLAGS}/{dependent.id}/prerequisites", headers=_auth(developer))
    for answer in (first, again, read):
        assert [item["key"] for item in answer.json()["prerequisites"]] == keys

    for flag in pair:
        assert _put(client, developer, flag, [_on(gate)]).status_code == 200
    required = client.get(f"{FLAGS}/{gate.id}/prerequisites", headers=_auth(developer))
    assert required.json()["required_by"] == keys
    refused = client.delete(f"{FLAGS}/{gate.id}", headers=_auth(developer))
    assert refused.status_code == 409
    assert [f["key"] for f in refused.json()["detail"]["feature_flags"]] == keys
