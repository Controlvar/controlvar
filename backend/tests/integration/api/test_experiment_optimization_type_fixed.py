"""Once an experiment leaves draft, its ``optimization_type`` is fixed (#2532).

``optimization_type`` decides how traffic is allocated: a fixed split, or a
bandit that moves new users between variants as results come in. A switch
between the two on an experiment that has started changes who sees what, and
a bandit's results carry no sample-ratio check. So ``PUT
/api/v1/experiments/{id}`` holds it to the rule its siblings in
``FIXED_AFTER_DRAFT`` follow. Through the API against a real database, with
the columns read back with SQL:

* on an ACTIVE, PAUSED, COMPLETED or ARCHIVED experiment a superuser's ``PUT``
  carrying ``optimization_type`` answers 400 with ``Cannot update
  optimization_type for experiments in <status> status``, and nothing is
  written: from a fixed split to a bandit, from a bandit to a fixed split,
  and the stored value sent back (the refusal is on presence);
* a rename sent with it is refused with it, so the rename is not stored
  either;
* a developer meets the earlier refusal of every change outside draft first
  (``Cannot update experiments in <status> status``): those ids pin the
  order of the two refusals and are not regression tests;
* a draft takes any value, and a clone of a running experiment is a draft
  that takes a new one.

Only a superuser reaches the field's own refusal outside draft, so the
regression tests use one: a developer's request was refused before this
change too.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.user import UserRole
from backend.tests.integration.api.route_helpers import (
    SCHEMA,
    api_client,
    auth,
    create_experiment,
    local_sign_in,
    make_user,
    start,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"

NOT_DRAFT = [
    ExperimentStatus.ACTIVE,
    ExperimentStatus.PAUSED,
    ExperimentStatus.COMPLETED,
    ExperimentStatus.ARCHIVED,
]
STATUS_IDS = [s.value for s in NOT_DRAFT]

#: (stored, sent): a fixed split made a bandit, and a bandit made a fixed split.
DIRECTIONS = [("fixed", "ucb1"), ("thompson_sampling", "fixed")]
DIRECTION_IDS = ["fixed-to-bandit", "bandit-to-fixed"]

FIELD_REFUSED = "Cannot update optimization_type for experiments in {} status"
NOT_DRAFT_REFUSED = "Cannot update experiments in {} status"

#: The columns a refused update could have changed, read with SQL.
COLUMNS = ("name", "optimization_type", "updated_at")


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def superuser(db_session):
    return make_user(db_session, UserRole.ADMIN, superuser=True, tag="fix2532su")


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="fix2532dev")


def _raw(test_db, experiment_id: str) -> Dict[str, Any]:
    with test_db.connect() as conn:
        row = (
            conn.execute(
                text(
                    f"SELECT {', '.join(COLUMNS)} FROM {SCHEMA}.experiments "
                    "WHERE id = :id"
                ),
                {"id": experiment_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _set_status(test_db, experiment_id: str, status: ExperimentStatus) -> None:
    session = sessionmaker(bind=test_db, expire_on_commit=False)()
    try:
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        row = session.get(Experiment, uuid.UUID(experiment_id))
        row.status = status
        session.commit()
    finally:
        session.close()


def _experiment(client, owner, test_db, stored: str, status=ExperimentStatus.DRAFT):
    """An experiment created through the API with *stored* as its
    ``optimization_type``, then put in *status*."""
    created = create_experiment(client, owner, optimization_type=stored)
    assert created["optimization_type"] == stored, created
    if status != ExperimentStatus.DRAFT:
        _set_status(test_db, created["id"], status)
    return created


def _put(client, experiment_id: str, body: Dict[str, Any], user):
    return client.put(f"{EXPERIMENTS}/{experiment_id}", json=body, headers=auth(user))


# ---------------------------------------------------------------------------
# Refused outside draft, for a superuser, with the siblings' detail
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("stored, sent", DIRECTIONS, ids=DIRECTION_IDS)
@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_a_superuser_cannot_change_the_optimization_type_once_out_of_draft(
    client, superuser, test_db, status, stored, sent
):
    created = _experiment(client, superuser, test_db, stored, status)
    before = _raw(test_db, created["id"])
    assert before["optimization_type"] == stored

    response = _put(client, created["id"], {"optimization_type": sent}, superuser)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == FIELD_REFUSED.format(status.value)
    assert _raw(test_db, created["id"]) == before


@pytest.mark.regression
@pytest.mark.parametrize("stored", ["fixed", "thompson_sampling"])
@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_sending_back_the_stored_optimization_type_is_refused_too(
    client, superuser, test_db, status, stored
):
    """The value as GET returns it: a GET-then-PUT of a running experiment."""
    created = _experiment(client, superuser, test_db, stored, status)
    fetched = client.get(f"{EXPERIMENTS}/{created['id']}", headers=auth(superuser))
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["optimization_type"] == stored
    before = _raw(test_db, created["id"])

    response = _put(client, created["id"], {"optimization_type": stored}, superuser)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == FIELD_REFUSED.format(status.value)
    assert _raw(test_db, created["id"]) == before


@pytest.mark.regression
@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_a_rename_sent_with_the_optimization_type_is_refused_and_not_stored(
    client, superuser, test_db, status
):
    """A superuser's rename alone is still taken outside draft; with the
    stored ``optimization_type`` in the same body, the whole request is
    refused."""
    created = _experiment(client, superuser, test_db, "fixed", status)
    before = _raw(test_db, created["id"])
    renamed = f"Renamed {uuid.uuid4().hex[:8]}"

    response = _put(
        client,
        created["id"],
        {"name": renamed, "optimization_type": "fixed"},
        superuser,
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == FIELD_REFUSED.format(status.value)
    after = _raw(test_db, created["id"])
    assert after == before
    assert after["name"] != renamed

    alone = _put(client, created["id"], {"name": renamed}, superuser)
    assert alone.status_code == 200, alone.text
    assert _raw(test_db, created["id"])["name"] == renamed


@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_a_developer_meets_the_refusal_of_every_change_outside_draft_first(
    client, developer, test_db, status
):
    """The guard order, not the fix: this answer is the same before #2532."""
    created = _experiment(client, developer, test_db, "fixed", status)
    before = _raw(test_db, created["id"])

    response = _put(client, created["id"], {"optimization_type": "ucb1"}, developer)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == NOT_DRAFT_REFUSED.format(status.value)
    assert _raw(test_db, created["id"]) == before


# ---------------------------------------------------------------------------
# A draft takes any value; a clone of a running experiment is a draft
# ---------------------------------------------------------------------------
def test_a_draft_still_takes_any_optimization_type(client, developer, test_db):
    created = _experiment(client, developer, test_db, "fixed")

    for sent in ("ucb1", "ucb1", "epsilon_greedy", "fixed"):
        response = _put(client, created["id"], {"optimization_type": sent}, developer)
        assert response.status_code == 200, (sent, response.text)
        assert response.json()["status"] == "draft"
        assert response.json()["optimization_type"] == sent
        assert _raw(test_db, created["id"])["optimization_type"] == sent


def test_a_clone_of_a_running_experiment_takes_a_new_optimization_type_as_a_draft(
    client, superuser, test_db
):
    source = _experiment(client, superuser, test_db, "fixed")
    start(client, source, superuser)
    source_before = _raw(test_db, source["id"])

    refused = _put(client, source["id"], {"optimization_type": "ucb1"}, superuser)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == FIELD_REFUSED.format("active")

    cloned = client.post(f"{EXPERIMENTS}/{source['id']}/clone", headers=auth(superuser))
    assert cloned.status_code == 201, cloned.text
    copy = cloned.json()
    assert copy["status"] == "draft"
    assert copy["optimization_type"] == "fixed"

    response = _put(client, copy["id"], {"optimization_type": "ucb1"}, superuser)
    assert response.status_code == 200, response.text
    assert _raw(test_db, copy["id"])["optimization_type"] == "ucb1"
    assert _raw(test_db, source["id"]) == source_before
