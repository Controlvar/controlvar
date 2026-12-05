"""Changing an experiment's traffic coverage through the API, on PostgreSQL (#1932).

``PUT /api/v1/experiments/{id}`` takes ``coverage_percentage`` from every role
that may update experiments, a superuser no more than the others:

* draft: any value, with other fields;
* active or paused: only on its own (alone means the request names no other
  field, ``status`` included), and not lower than the stored value; an equal
  value is accepted;
* completed or archived: refused.

Each refusal is a 400 in its own words, checked before the guard that keeps a
role other than the superuser from changing a running experiment, so an ADMIN
or a DEVELOPER hears the coverage rule, not that guard. ANALYST and VIEWER get
403. A body without the field is answered as before.

When the field is sent the route reads the row again, for update, and runs the
whole rule on it once more. The races below hold that: a hook around
``_read_row_for_update`` makes another request (a raise, ``/start`` or
``/complete``, each through its real route) and joins it before the locked
read. Re-checking only ``FIXED_AFTER_DRAFT`` there, as the ``visual_config``
read does, lets each of them through; one sends coverage with ``name`` to a
draft that ``/start`` overtakes, so "alone" is judged on the locked row too.

Also: every value outside 1-100 is a 422 at ``["body",
"coverage_percentage"]`` on both routes; 37 reads back from create, get, list,
clone, the schedule and every lifecycle answer, and the audit entries record
the old and new values; a detail cached before the field existed reads 100.
Every behavioural case runs below 100.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.api import deps
from backend.app.api.v1.endpoints import experiments as experiments_endpoints
from backend.app.main import app
from backend.app.models.audit_log import ActionType, AuditLog
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)
from backend.app.models.user import User, UserRole
from backend.app.schemas.experiment import COVERAGE_BELOW_ONE_ERROR, COVERAGE_ERROR
from backend.tests.integration.conftest import HASHED_PASSWORD, make_client_for_user

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

V1 = "/api/v1/experiments"
DRAFT = ExperimentStatus.DRAFT
ACTIVE = ExperimentStatus.ACTIVE
PAUSED = ExperimentStatus.PAUSED
COMPLETED = ExperimentStatus.COMPLETED
ARCHIVED = ExperimentStatus.ARCHIVED

#: The roles that may update experiments: an ADMIN and a DEVELOPER who are
#: not superusers, and a superuser.
UPDATERS = ["admin", "developer", "superuser"]


def lower_text(stored: int) -> str:
    return (
        "coverage_percentage can only be raised once the experiment has started; "
        f"it is {stored}. People already in the experiment keep their variant, so "
        "a lower value would take nobody out. Pause or complete the experiment to "
        "stop enrolling."
    )


def ended_text(state: str) -> str:
    return (
        "coverage_percentage can be changed only while the experiment is draft, "
        f"active or paused; it is {state}."
    )


def alone_text(state: str) -> str:
    return (
        f"While the experiment is {state}, coverage_percentage can be changed "
        "only on its own; send it without other fields."
    )


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
def _user(db_session, kind: str) -> User:
    role = {
        "admin": UserRole.ADMIN,
        "developer": UserRole.DEVELOPER,
        "superuser": UserRole.ADMIN,
        "analyst": UserRole.ANALYST,
        "viewer": UserRole.VIEWER,
    }[kind]
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"cov_{kind}_{suffix}",
        email=f"cov_{kind}_{suffix}@int.test",
        full_name=f"Coverage {kind}",
        hashed_password=HASHED_PASSWORD,
        is_active=True,
        is_superuser=kind == "superuser",
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _client(db_session, kind: str) -> TestClient:
    """A client signed in as a new user of *kind*. Made after the setup: the
    sign-in is app-global, so the last client made is the one every client
    acts as."""
    return make_client_for_user(db_session, _user(db_session, kind))


def _experiment(
    db_session, make_experiment, state: ExperimentStatus, coverage: int
) -> Experiment:
    """An A/B experiment in *state* at *coverage*: control and treatment at
    50/50 and one conversion metric, so a draft can be started."""
    suffix = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    dates: Dict[str, Any] = {}
    if state != DRAFT:
        dates["start_date"] = now - timedelta(days=2)
    if state in (COMPLETED, ARCHIVED):
        dates["end_date"] = now - timedelta(days=1)
    experiment = make_experiment(
        name=f"Coverage {suffix}",
        key=f"coverage-change-{suffix}",
        status=state,
        experiment_type=ExperimentType.A_B,
        coverage_percentage=coverage,
        **dates,
    )
    db_session.add_all(
        [
            Variant(
                experiment_id=experiment.id,
                name=name,
                is_control=name == "control",
                traffic_allocation=50,
            )
            for name in ("control", "treatment")
        ]
        + [
            Metric(
                experiment_id=experiment.id,
                name="Buy",
                event_name="buy",
                metric_type=MetricType.CONVERSION,
                is_primary=True,
            )
        ]
    )
    db_session.commit()
    db_session.refresh(experiment)
    return experiment


def _row(db_session, experiment_id) -> Dict[str, Any]:
    """Every column of the experiment's row, as committed now."""
    db_session.commit()
    return dict(
        db_session.execute(
            text("SELECT * FROM experiments WHERE id = :id"), {"id": str(experiment_id)}
        )
        .mappings()
        .one()
    )


def _variant_rows(db_session, experiment_id):
    db_session.commit()
    return sorted(
        tuple(row)
        for row in db_session.execute(
            text("SELECT * FROM variants WHERE experiment_id = :id"),
            {"id": str(experiment_id)},
        )
    )


def _changed(before: Dict[str, Any], after: Dict[str, Any]):
    return sorted(name for name in before if before[name] != after[name])


def _put(client, experiment, body):
    return client.put(f"{V1}/{experiment.id}", json=body)


def _put_raw(client, experiment, raw: str):
    return client.put(
        f"{V1}/{experiment.id}",
        content=raw,
        headers={"Content-Type": "application/json"},
    )


# ---------------------------------------------------------------------------
# Who may change it, and when
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("kind", UPDATERS)
def test_a_draft_takes_any_value_with_other_fields(db_session, make_experiment, kind):
    experiment = _experiment(db_session, make_experiment, DRAFT, 50)
    client = _client(db_session, kind)

    lowered = _put(client, experiment, {"coverage_percentage": 10, "name": "Lower"})
    raised = _put(
        client, experiment, {"coverage_percentage": 37, "description": "raised"}
    )

    assert lowered.status_code == 200, lowered.text
    assert (lowered.json()["coverage_percentage"], lowered.json()["name"]) == (
        10,
        "Lower",
    )
    assert raised.status_code == 200, raised.text
    row = _row(db_session, experiment.id)
    assert (row["coverage_percentage"], row["name"], row["description"]) == (
        37,
        "Lower",
        "raised",
    )


@pytest.mark.regression
@pytest.mark.parametrize("state", [ACTIVE, PAUSED])
@pytest.mark.parametrize("kind", UPDATERS)
def test_a_running_experiment_takes_a_raise_sent_alone_and_nothing_else_changes(
    db_session, make_experiment, kind, state
):
    experiment = _experiment(db_session, make_experiment, state, 10)
    client = _client(db_session, kind)
    before = _row(db_session, experiment.id)
    variants = _variant_rows(db_session, experiment.id)

    raised = _put(client, experiment, {"coverage_percentage": 37})
    after = _row(db_session, experiment.id)
    equal = _put(client, experiment, {"coverage_percentage": 37})

    assert raised.status_code == 200, raised.text
    assert raised.json()["coverage_percentage"] == 37
    assert raised.json()["status"] == state.value
    assert _changed(before, after) == ["coverage_percentage", "updated_at"]
    assert after["coverage_percentage"] == 37
    assert equal.status_code == 200, equal.text
    assert _row(db_session, experiment.id)["coverage_percentage"] == 37
    assert _variant_rows(db_session, experiment.id) == variants


@pytest.mark.regression
def test_an_undeclared_key_beside_it_is_ignored_and_changes_nothing_else(
    db_session, make_experiment
):
    """An update ignores a key it does not declare: it is not a field sent,
    so the raise is still alone, and nothing but the coverage changes."""
    experiment = _experiment(db_session, make_experiment, ACTIVE, 10)
    client = _client(db_session, "developer")
    before = _row(db_session, experiment.id)

    response = _put(client, experiment, {"coverage_percentage": 50, "not_a_field": 1})

    assert response.status_code == 200, response.text
    after = _row(db_session, experiment.id)
    assert _changed(before, after) == ["coverage_percentage", "updated_at"]
    assert after["coverage_percentage"] == 50


@pytest.mark.regression
@pytest.mark.parametrize("state", [ACTIVE, PAUSED])
@pytest.mark.parametrize("kind", UPDATERS)
def test_a_running_experiment_refuses_a_lower_value(
    db_session, make_experiment, kind, state
):
    experiment = _experiment(db_session, make_experiment, state, 37)
    client = _client(db_session, kind)
    before = _row(db_session, experiment.id)

    response = _put(client, experiment, {"coverage_percentage": 10})

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == lower_text(37)
    assert _row(db_session, experiment.id) == before


#: Another field beside the coverage: ``status`` equal to the stored one (it
#: is a field sent, and the only one the processed update drops), a field a
#: superuser may change on a running experiment, and a nullable one sent as
#: null.
OTHER_FIELDS = {
    "status": lambda state: {"status": state.value},
    "name": lambda state: {"name": "Renamed"},
    "description-null": lambda state: {"description": None},
}


@pytest.mark.regression
@pytest.mark.parametrize("other", sorted(OTHER_FIELDS))
@pytest.mark.parametrize("state", [ACTIVE, PAUSED])
@pytest.mark.parametrize("kind", UPDATERS)
def test_a_running_experiment_refuses_it_with_another_field(
    db_session, make_experiment, kind, state, other
):
    experiment = _experiment(db_session, make_experiment, state, 10)
    client = _client(db_session, kind)
    before = _row(db_session, experiment.id)

    response = _put(
        client, experiment, {"coverage_percentage": 37, **OTHER_FIELDS[other](state)}
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == alone_text(state.value)
    assert _row(db_session, experiment.id) == before


@pytest.mark.regression
@pytest.mark.parametrize("value", [10, 60])
@pytest.mark.parametrize("state", [COMPLETED, ARCHIVED])
@pytest.mark.parametrize("kind", UPDATERS)
def test_an_ended_experiment_refuses_it(
    db_session, make_experiment, kind, state, value
):
    experiment = _experiment(db_session, make_experiment, state, 10)
    client = _client(db_session, kind)
    before = _row(db_session, experiment.id)

    response = _put(client, experiment, {"coverage_percentage": value})

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == ended_text(state.value)
    assert _row(db_session, experiment.id) == before


@pytest.mark.regression
@pytest.mark.parametrize("state", [DRAFT, ACTIVE])
@pytest.mark.parametrize("kind", ["analyst", "viewer"])
def test_a_role_without_update_gets_403(db_session, make_experiment, kind, state):
    experiment = _experiment(db_session, make_experiment, state, 10)
    client = _client(db_session, kind)
    before = _row(db_session, experiment.id)

    response = _put(client, experiment, {"coverage_percentage": 37})

    assert response.status_code == 403, response.text
    assert _row(db_session, experiment.id) == before


@pytest.mark.regression
def test_a_body_without_it_is_answered_as_before(db_session, make_experiment):
    """Outside draft only a superuser changes other fields, and a paused
    experiment's targeting goes on its own, coverage or no coverage."""
    experiment = _experiment(db_session, make_experiment, ACTIVE, 10)
    paused = _experiment(db_session, make_experiment, PAUSED, 10)
    developer = _client(db_session, "developer")

    renamed = _put(developer, experiment, {"name": "Renamed"})
    targeted = _put(developer, paused, {"targeting_rules": None})

    assert renamed.status_code == 400, renamed.text
    assert renamed.json()["detail"] == "Cannot update experiments in active status"
    assert targeted.status_code == 200, targeted.text
    superuser = _client(db_session, "superuser")
    assert _put(superuser, experiment, {"name": "Renamed"}).status_code == 200
    assert _row(db_session, experiment.id)["coverage_percentage"] == 10


# ---------------------------------------------------------------------------
# The value
# ---------------------------------------------------------------------------
#: (JSON text, error type, message). Every body goes as raw content, so 10.0
#: stays 10.0, and NaN is sent at all: the client's own JSON encoder refuses
#: it. NaN is refused before the field is read, by the application's check
#: of every JSON body for a number that is not finite, at the same place.
REFUSED = [
    ("0", "greater_than_equal", COVERAGE_BELOW_ONE_ERROR),
    ("101", "less_than_equal", COVERAGE_ERROR),
    ("10.5", "int_type", COVERAGE_ERROR),
    ("10.0", "int_type", COVERAGE_ERROR),
    ('"10"', "int_type", COVERAGE_ERROR),
    ("true", "int_type", COVERAGE_ERROR),
    ("NaN", "finite_number", "Input should be a finite number"),
]


def _create_body(name: str, coverage: Optional[int] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "name": name,
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [{"name": "Buy", "event_name": "buy", "is_primary": True}],
    }
    if coverage is not None:
        body["coverage_percentage"] = coverage
    return body


def _named(db_session, name: str) -> int:
    db_session.commit()
    return db_session.query(Experiment).filter(Experiment.name == name).count()


def _only_error(response):
    assert response.status_code == 422, response.text
    return [(e["type"], e["loc"], e["msg"]) for e in response.json()["detail"]]


@pytest.mark.regression
@pytest.mark.parametrize(
    "raw, error_type, message",
    REFUSED + [("null", "int_type", COVERAGE_ERROR)],
    ids=[r[0] for r in REFUSED] + ["null"],
)
def test_a_create_refuses_a_value_outside_1_to_100(
    db_session, raw, error_type, message
):
    client = _client(db_session, "developer")
    name = f"Refused {uuid.uuid4().hex[:8]}"
    body = json.dumps({**_create_body(name), "coverage_percentage": "@"}).replace(
        '"@"', raw
    )

    response = client.post(
        f"{V1}/", content=body, headers={"Content-Type": "application/json"}
    )

    assert _only_error(response) == [
        (error_type, ["body", "coverage_percentage"], message)
    ]
    assert _named(db_session, name) == 0


@pytest.mark.regression
@pytest.mark.parametrize(
    "raw, error_type, message",
    REFUSED + [("null", "null_not_allowed", "coverage_percentage cannot be null")],
    ids=[r[0] for r in REFUSED] + ["null"],
)
def test_an_update_refuses_a_value_outside_1_to_100(
    db_session, make_experiment, raw, error_type, message
):
    experiment = _experiment(db_session, make_experiment, DRAFT, 37)
    client = _client(db_session, "developer")
    before = _row(db_session, experiment.id)

    response = _put_raw(client, experiment, '{"coverage_percentage": %s}' % raw)

    assert _only_error(response) == [
        (error_type, ["body", "coverage_percentage"], message)
    ]
    assert _row(db_session, experiment.id) == before


def test_a_create_without_it_stores_100(db_session):
    client = _client(db_session, "developer")
    name = f"Default {uuid.uuid4().hex[:8]}"

    response = client.post(f"{V1}/", json=_create_body(name))

    assert response.status_code == 201, response.text
    assert response.json()["coverage_percentage"] == 100
    assert _row(db_session, response.json()["id"])["coverage_percentage"] == 100


# ---------------------------------------------------------------------------
# 37 on every surface, and the audit entries
# ---------------------------------------------------------------------------
def _entries(db_session, experiment_id, action: ActionType):
    db_session.commit()
    return (
        db_session.query(AuditLog)
        .filter(
            AuditLog.entity_id == experiment_id,
            AuditLog.action_type == action.value,
        )
        .order_by(AuditLog.timestamp)
        .all()
    )


@pytest.mark.regression
def test_37_reads_back_from_every_answer_and_the_audit_records_old_and_new(
    db_session,
):
    """A DEVELOPER creates at 37: create, get, list, clone, the schedule and
    start, pause and start again answer 37. A raise to 50 on its own answers
    50 and is recorded as 37 to 50; complete, archive and unarchive answer 50.
    The clone, a draft, is set to 10 with another field, recorded as 37 to
    10."""
    client = _client(db_session, "developer")
    name = f"Round trip {uuid.uuid4().hex[:8]}"

    created = client.post(f"{V1}/", json=_create_body(name, 37))
    assert created.status_code == 201, created.text
    experiment_id = created.json()["id"]
    url = f"{V1}/{experiment_id}"
    answers = {"create": created}
    answers["get"] = client.get(url)
    listed = client.get(f"{V1}/", params={"search": name})
    answers["clone"] = client.post(f"{url}/clone")
    later = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    answers["schedule"] = client.put(f"{url}/schedule", json={"end_date": later})
    answers["start"] = client.post(f"{url}/start")
    answers["pause"] = client.post(f"{url}/pause")
    answers["resume"] = client.post(f"{url}/start")
    for step, response in answers.items():
        assert response.status_code in (200, 201), (step, response.text)
        assert response.json()["coverage_percentage"] == 37, step
    assert listed.status_code == 200, listed.text
    assert [i["coverage_percentage"] for i in listed.json()["items"]] == [37]

    raised = client.put(url, json={"coverage_percentage": 50})
    after = {"raise": raised}
    after["complete"] = client.post(f"{url}/complete")
    after["archive"] = client.post(f"{url}/archive")
    after["unarchive"] = client.post(f"{url}/unarchive")
    for step, response in after.items():
        assert response.status_code == 200, (step, response.text)
        assert response.json()["coverage_percentage"] == 50, step
    assert _row(db_session, experiment_id)["coverage_percentage"] == 50

    clone_id = answers["clone"].json()["id"]
    assert client.get(f"{V1}/{clone_id}").json()["coverage_percentage"] == 37
    cloned = client.put(
        f"{V1}/{clone_id}", json={"coverage_percentage": 10, "name": f"{name} b"}
    )
    assert cloned.status_code == 200, cloned.text
    assert cloned.json()["coverage_percentage"] == 10

    (create_entry,) = _entries(
        db_session, uuid.UUID(experiment_id), ActionType.EXPERIMENT_CREATE
    )
    assert json.loads(create_entry.new_value)["coverage_percentage"] == 37
    updates = _entries(
        db_session, uuid.UUID(experiment_id), ActionType.EXPERIMENT_UPDATE
    )
    recorded = [
        (json.loads(e.old_value or "{}"), json.loads(e.new_value or "{}"))
        for e in updates
    ]
    assert ({"coverage_percentage": 37}, {"coverage_percentage": 50}) in recorded
    (clone_update,) = _entries(
        db_session, uuid.UUID(clone_id), ActionType.EXPERIMENT_UPDATE
    )
    old, new = json.loads(clone_update.old_value), json.loads(clone_update.new_value)
    assert (old["coverage_percentage"], new["coverage_percentage"]) == (37, 10)


class _Cache:
    """A cache holding one detail, as Redis would answer it."""

    def __init__(self, value: str) -> None:
        self.value = value

    async def get(self, key: str):
        return self.value

    async def setex(self, key, ttl, value) -> None:
        return None

    async def delete(self, *keys) -> None:
        return None


@pytest.mark.regression
def test_a_detail_cached_without_the_field_answers_100(db_session, make_experiment):
    """A detail cached by a release before the field existed has no such key:
    the read answers 200 with 100 (every row held 100 then) until the entry
    expires or the experiment changes."""
    experiment = _experiment(db_session, make_experiment, ACTIVE, 37)
    client = _client(db_session, "developer")
    fresh = client.get(f"{V1}/{experiment.id}")
    assert fresh.json()["coverage_percentage"] == 37
    cached = {k: v for k, v in fresh.json().items() if k != "coverage_percentage"}

    async def cache_holding_the_old_detail():
        return deps.CacheControl(enabled=True, redis=_Cache(json.dumps(cached)))

    app.dependency_overrides[deps.get_cache_control] = cache_holding_the_old_detail
    response = client.get(f"{V1}/{experiment.id}")

    assert response.status_code == 200, response.text
    assert response.json()["coverage_percentage"] == 100
    assert response.json()["name"] == experiment.name


# ---------------------------------------------------------------------------
# Races: the whole rule again on the row read for update
# ---------------------------------------------------------------------------
class _Race:
    """Wraps ``_read_row_for_update``: its first call makes *compete*'s
    request from a thread and joins it, then reads the row. Later calls (the
    competing request's own) read at once."""

    def __init__(self, monkeypatch, compete) -> None:
        self.compete = compete
        self.answer = None
        self.error: Optional[BaseException] = None
        self.fired = False
        self.original = experiments_endpoints._read_row_for_update
        monkeypatch.setattr(experiments_endpoints, "_read_row_for_update", self._read)

    def _run(self) -> None:
        try:
            self.answer = self.compete(TestClient(app))
        except BaseException as error:  # reported by the test, not the route
            self.error = error

    def _read(self, db, experiment_id):
        if not self.fired:
            self.fired = True
            thread = threading.Thread(target=self._run)
            thread.start()
            thread.join(timeout=60)
        return self.original(db, experiment_id)

    def competed(self) -> int:
        assert self.fired, "the hook never ran: the route read no row for update"
        assert self.error is None, repr(self.error)
        assert self.answer is not None, "the competing request did not finish"
        return self.answer.status_code


@pytest.mark.regression
def test_a_stale_raise_does_not_store_a_value_below_one_committed_since(
    db_session, make_experiment, monkeypatch
):
    experiment = _experiment(db_session, make_experiment, ACTIVE, 10)
    client = _client(db_session, "developer")
    race = _Race(
        monkeypatch,
        lambda other: _put(other, experiment, {"coverage_percentage": 50}),
    )

    response = _put(client, experiment, {"coverage_percentage": 25})

    assert race.competed() == 200
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == lower_text(50)
    row = _row(db_session, experiment.id)
    assert (row["status"], row["coverage_percentage"]) == ("ACTIVE", 50)


@pytest.mark.regression
def test_a_drafts_value_does_not_land_on_an_experiment_just_started(
    db_session, make_experiment, monkeypatch
):
    experiment = _experiment(db_session, make_experiment, DRAFT, 50)
    client = _client(db_session, "developer")
    race = _Race(monkeypatch, lambda other: other.post(f"{V1}/{experiment.id}/start"))

    response = _put(client, experiment, {"coverage_percentage": 5})

    assert race.competed() == 200
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == lower_text(50)
    row = _row(db_session, experiment.id)
    assert (row["status"], row["coverage_percentage"]) == ("ACTIVE", 50)


@pytest.mark.regression
def test_a_raise_does_not_change_an_experiment_just_completed(
    db_session, make_experiment, monkeypatch
):
    experiment = _experiment(db_session, make_experiment, ACTIVE, 10)
    client = _client(db_session, "developer")
    race = _Race(
        monkeypatch, lambda other: other.post(f"{V1}/{experiment.id}/complete")
    )

    response = _put(client, experiment, {"coverage_percentage": 50})

    assert race.competed() == 200
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == ended_text("completed")
    row = _row(db_session, experiment.id)
    assert (row["status"], row["coverage_percentage"]) == ("COMPLETED", 10)


@pytest.mark.regression
def test_a_drafts_change_with_another_field_does_not_land_once_started(
    db_session, make_experiment, monkeypatch
):
    """On a draft, coverage may go with other fields; once ``/start`` lands,
    only on its own. The locked row decides "alone" too: a DEVELOPER's draft
    edit of coverage and ``name`` overtaken by ``/start`` changes neither."""
    experiment = _experiment(db_session, make_experiment, DRAFT, 50)
    name = experiment.name
    client = _client(db_session, "developer")
    race = _Race(monkeypatch, lambda other: other.post(f"{V1}/{experiment.id}/start"))

    response = _put(client, experiment, {"coverage_percentage": 60, "name": "Renamed"})

    assert race.competed() == 200
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == alone_text("active")
    row = _row(db_session, experiment.id)
    assert (row["status"], row["coverage_percentage"], row["name"]) == (
        "ACTIVE",
        50,
        name,
    )
