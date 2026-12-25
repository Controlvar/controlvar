"""An experiment's audit entries record its decision criteria as a value (#2598).

``decision_criteria`` (beta) was in neither audit list of
``backend/app/services/audit_service.py``: a create with criteria wrote an
``experiment_create`` entry without them, and a draft's ``PUT`` that changed
only the criteria, or set them to ``null``, wrote an ``experiment_update``
entry with no old and no new value. The criteria are a small object of two
bounded keys, so they are recorded as a value, as they are stored (a key the
request left out holds its default), in the create entry (a clone's too), the
delete entry, and an update entry whenever a draft's update changes them.

Each case is a real request by a DEVELOPER who is not a superuser, signed in
with a local token, on a draft that developer created through the API, read
back through ``GET /api/v1/audit-logs/``, the route the dashboard's Audit Log
page reads.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment
from backend.app.models.user import User, UserRole

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
P = "au2598c"
V1 = "/api/v1"

#: Criteria a request sends, and what a create or an update stores for them.
FOURTEEN_DAYS = {
    "target_effect": {"kind": "relative", "value": 0.05},
    "min_runtime_days": 14,
}
TARGET_ONLY = {"target_effect": {"kind": "absolute", "value": 0.02}}
TARGET_ONLY_STORED = {
    "target_effect": {"kind": "absolute", "value": 0.02},
    "min_runtime_days": 7,
}
DEFAULTS_STORED = {"target_effect": None, "min_runtime_days": 7}


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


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
def developer(db_session):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{P}_developer_{suffix}",
        email=f"{P}_{suffix}@example.com",
        full_name="Decision Criteria Audit User",
        hashed_password="unused: this user signs in by token only",
        is_active=True,
        is_superuser=False,
        role=UserRole.DEVELOPER,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    """Leave no experiment, entry or user of this file behind."""
    yield
    db_session.rollback()
    s = db_session
    users = s.query(User).filter(User.username.like(f"{P}_%")).all()
    user_ids = [u.id for u in users]
    for exp in s.query(Experiment).filter(Experiment.owner_id.in_(user_ids)):
        s.delete(exp)
    s.commit()
    s.query(AuditLog).filter(AuditLog.user_email.like(f"{P}%")).delete(
        synchronize_session=False
    )
    for user in users:
        s.delete(user)
    s.commit()


def _auth(user):
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _draft(client, user, **fields):
    """A draft experiment, created through the API as *user*."""
    response = client.post(
        f"{V1}/experiments/",
        json={
            "name": f"{P} exp {uuid.uuid4().hex[:6]}",
            "experiment_type": "a_b",
            "variants": [
                {"name": "Control", "is_control": True, "traffic_allocation": 50},
                {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
            ],
            "metrics": [
                {
                    "name": "Conversion Rate",
                    "event_name": "purchase",
                    "metric_type": "conversion",
                    "is_primary": True,
                }
            ],
            **fields,
        },
        headers=_auth(user),
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["status"] == "draft"
    return created


def _put(client, user, experiment_id, body):
    response = client.put(
        f"{V1}/experiments/{experiment_id}", json=body, headers=_auth(user)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _entries(client, user, experiment_id, action):
    """One experiment's entries of one action, read through the route."""
    response = client.get(
        f"{V1}/audit-logs/",
        params={
            "entity_type": "experiment",
            "entity_id": experiment_id,
            "action_type": action,
        },
        headers=_auth(user),
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _values(entry):
    def load(value):
        return json.loads(value) if value else None

    return load(entry["old_value"]), load(entry["new_value"])


@pytest.mark.regression
@pytest.mark.parametrize(
    "sent, stored",
    [
        pytest.param(FOURTEEN_DAYS, FOURTEEN_DAYS, id="both-keys"),
        pytest.param(TARGET_ONLY, TARGET_ONLY_STORED, id="a-key-left-out"),
        pytest.param({}, DEFAULTS_STORED, id="empty-object"),
    ],
)
def test_a_create_and_a_delete_record_the_criteria_as_stored(
    client, developer, sent, stored
):
    """The create entry holds the criteria as stored, a left-out key with its
    default, not as the request sent them; the delete entry holds them too."""
    exp = _draft(client, developer, decision_criteria=sent)
    assert exp["decision_criteria"] == stored

    (created,) = _entries(client, developer, exp["id"], "experiment_create")
    old, new = _values(created)
    assert old is None
    assert new["decision_criteria"] == stored

    response = client.delete(
        f"{V1}/experiments/{exp['id']}",
        params={"experiment_key": exp["id"]},
        headers=_auth(developer),
    )
    assert response.status_code == 204, response.text
    (deleted,) = _entries(client, developer, exp["id"], "experiment_delete")
    old, new = _values(deleted)
    assert new is None
    assert old["decision_criteria"] == stored


@pytest.mark.regression
def test_a_create_without_criteria_records_null(client, developer):
    exp = _draft(client, developer)

    (created,) = _entries(client, developer, exp["id"], "experiment_create")
    _, new = _values(created)
    assert "decision_criteria" in new
    assert new["decision_criteria"] is None


@pytest.mark.regression
def test_a_clone_records_the_criteria_it_copied(client, developer):
    exp = _draft(client, developer, decision_criteria=FOURTEEN_DAYS)

    response = client.post(
        f"{V1}/experiments/{exp['id']}/clone", headers=_auth(developer)
    )
    assert response.status_code == 201, response.text
    clone = response.json()

    (created,) = _entries(client, developer, clone["id"], "experiment_create")
    assert created["reason"] == f"clone of {exp['id']}"
    _, new = _values(created)
    assert new["decision_criteria"] == FOURTEEN_DAYS


@pytest.mark.regression
@pytest.mark.parametrize(
    "create_with, body, old, new",
    [
        pytest.param(
            FOURTEEN_DAYS,
            {"decision_criteria": TARGET_ONLY},
            FOURTEEN_DAYS,
            TARGET_ONLY_STORED,
            id="changed",
        ),
        pytest.param(
            None,
            {"decision_criteria": {}},
            None,
            DEFAULTS_STORED,
            id="added",
        ),
        pytest.param(
            FOURTEEN_DAYS,
            {"decision_criteria": None},
            FOURTEEN_DAYS,
            None,
            id="set-to-null",
        ),
    ],
)
def test_a_draft_put_of_only_the_criteria_records_old_and_new(
    client, developer, create_with, body, old, new
):
    """Whole values: the entry holds the criteria before and after (null when
    there were none, or none are left), and nothing else."""
    fields = {} if create_with is None else {"decision_criteria": create_with}
    exp = _draft(client, developer, **fields)

    _put(client, developer, exp["id"], body)

    (entry,) = _entries(client, developer, exp["id"], "experiment_update")
    assert entry["user_id"] == str(developer.id)
    assert _values(entry) == ({"decision_criteria": old}, {"decision_criteria": new})


@pytest.mark.regression
@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({}, id="not-sent"),
        pytest.param({"decision_criteria": FOURTEEN_DAYS}, id="sent-unchanged"),
    ],
)
def test_an_update_that_does_not_change_the_criteria_records_none_of_them(
    client, developer, extra
):
    """The create recorded the criteria; a rename that leaves them as they
    are, sent again or not sent, records the name alone."""
    exp = _draft(client, developer, decision_criteria=FOURTEEN_DAYS)
    (created,) = _entries(client, developer, exp["id"], "experiment_create")
    assert _values(created)[1]["decision_criteria"] == FOURTEEN_DAYS

    renamed = f"{P} renamed {uuid.uuid4().hex[:6]}"
    _put(client, developer, exp["id"], {"name": renamed, **extra})

    (entry,) = _entries(client, developer, exp["id"], "experiment_update")
    assert _values(entry) == ({"name": exp["name"]}, {"name": renamed})
