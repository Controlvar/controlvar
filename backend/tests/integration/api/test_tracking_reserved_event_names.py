"""The tracking API refuses event names that start with ``reserved::``.

An event whose ``event_type`` or ``event_name`` starts with the prefix is
refused, and nothing is stored for it: no event row and no ``event_id`` claim.

* ``/tracking/track`` and ``/tracking/events`` answer 422 with the detail
  ``Invalid event: <field> must not start with 'reserved::'; event names that
  start with it are reserved``, the field being ``event_type`` when it starts
  with the prefix and ``event_name`` otherwise. ``/track`` stores
  ``event_name or event_type``, so an event sent with only a reserved
  ``event_type`` is refused naming ``event_type``.
* ``/tracking/batch`` answers 200 and reports each such entry in ``errors``
  with the same sentence, without the ``Invalid event:`` prefix, as it reports
  any entry refused when its event is built, and stores the others.

The comparison is exact: case-sensitive, not trimmed, at the start of the name
only. The detail never repeats the name that was sent. The server's own events
(the view recorded by ``/tracking/assign``, ``EventService.track_conversion``
and ``EventService.track_exposure``) are stored as before.

Rows created here are deleted in teardown: the shared test database is not
truncated between tests.
"""

from __future__ import annotations

import uuid
from typing import Dict, List, Tuple

import pytest
from sqlalchemy import text

from backend.app.models.assignment import Assignment
from backend.app.models.event import Event, EventType
from backend.app.models.event_dedup_key import EventDedupKey
from backend.app.models.experiment import ExperimentStatus, ExperimentType, Variant
from backend.app.services.event_service import EventService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

#: The published prefix, written out: a change to the server's constant makes
#: every refusal here an acceptance.
PREFIX = "reserved::"

TRACK = "/api/v1/tracking/track"
BATCH = "/api/v1/tracking/batch"
EVENTS = "/api/v1/tracking/events"
ASSIGN = "/api/v1/tracking/assign"


def _refusal(field: str) -> str:
    return (
        f"{field} must not start with 'reserved::'; "
        "event names that start with it are reserved"
    )


def _reserved() -> str:
    return f"{PREFIX}{uuid.uuid4()}"


@pytest.fixture
def users(db_session):
    """User ids a test registers here have their rows deleted after it."""
    registered: set = set()
    yield registered
    db_session.rollback()
    if registered:
        for model in (Event, EventDedupKey, Assignment):
            db_session.query(model).filter(model.user_id.in_(registered)).delete(
                synchronize_session=False
            )
        db_session.commit()


@pytest.fixture
def user(users) -> str:
    user_id = f"reserved-names-{uuid.uuid4().hex[:10]}"
    users.add(user_id)
    return user_id


@pytest.fixture
def experiment(db_session, make_experiment):
    """An ACTIVE A/B experiment with two variants, split 50/50."""
    suffix = uuid.uuid4().hex[:8]
    exp = make_experiment(
        name=f"Reserved event names {suffix}",
        key=f"reserved-event-names-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
    )
    for name, is_control in (("control", True), ("treatment", False)):
        db_session.add(
            Variant(
                experiment_id=exp.id,
                name=name,
                is_control=is_control,
                traffic_allocation=50,
                configuration={},
            )
        )
    db_session.commit()
    db_session.refresh(exp)
    yield exp
    db_session.rollback()
    for model in (Event, Assignment):
        db_session.query(model).filter(model.experiment_id == exp.id).delete(
            synchronize_session=False
        )
    db_session.commit()


def _stored(db_session) -> Tuple[int, int]:
    """Committed rows in ``events`` and ``event_dedup_keys``."""
    with db_session.get_bind().connect() as conn:
        conn.execute(text("SET search_path TO test_experimentation"))
        return tuple(
            conn.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            for table in ("events", "event_dedup_keys")
        )


def _rows(db_session, user_id: str) -> List[Event]:
    db_session.expire_all()
    return db_session.query(Event).filter(Event.user_id == user_id).all()


# ---------------------------------------------------------------------------
# /tracking/track
# ---------------------------------------------------------------------------

#: (fields sent besides user_id, the field the detail names)
TRACK_CASES = [
    pytest.param(
        lambda: {"event_type": "purchase", "event_name": _reserved()},
        "event_name",
        id="name-prefix-and-uuid",
    ),
    pytest.param(
        lambda: {"event_type": _reserved()}, "event_type", id="type-prefix-and-uuid"
    ),
    pytest.param(
        lambda: {"event_type": "purchase", "event_name": PREFIX},
        "event_name",
        id="name-prefix-alone",
    ),
    pytest.param(lambda: {"event_type": PREFIX}, "event_type", id="type-prefix-alone"),
    pytest.param(
        lambda: {"event_type": _reserved(), "event_name": "purchase"},
        "event_type",
        id="type-with-an-ordinary-name",
    ),
]


@pytest.mark.parametrize("tagged", [True, False], ids=["tagged", "untagged"])
@pytest.mark.parametrize("fields,field", TRACK_CASES)
def test_track_refuses_a_reserved_name_and_stores_nothing(
    admin_client, db_session, experiment, user, fields, field, tagged
):
    sent = fields()
    body = {"user_id": user, **sent}
    if tagged:
        body["experiment_key"] = experiment.key
    before = _stored(db_session)

    response = admin_client.post(TRACK, json=body)

    assert response.status_code == 422, response.text
    assert response.json() == {"detail": f"Invalid event: {_refusal(field)}"}
    for value in sent.values():
        if value.startswith(PREFIX) and value != PREFIX:
            assert value[len(PREFIX) :] not in response.text
    assert _stored(db_session) == before
    assert _rows(db_session, user) == []


def test_track_refuses_a_reserved_name_sent_with_an_event_id(
    admin_client, db_session, experiment, user
):
    """No ``event_id`` claim is recorded for the refused event: the same
    ``event_id`` with an ordinary name is then stored, not a duplicate."""
    body = {"user_id": user, "experiment_key": experiment.key, "event_id": "order-1"}
    before = _stored(db_session)

    refused = admin_client.post(TRACK, json={**body, "event_type": _reserved()})

    assert refused.status_code == 422, refused.text
    assert refused.json() == {"detail": f"Invalid event: {_refusal('event_type')}"}
    assert _stored(db_session) == before

    stored = admin_client.post(TRACK, json={**body, "event_type": "purchase"})

    assert stored.status_code == 200, stored.text
    assert stored.json()["duplicate"] is False
    assert [(r.event_type, r.event_name) for r in _rows(db_session, user)] == [
        ("purchase", "purchase")
    ]


# ---------------------------------------------------------------------------
# /tracking/events
# ---------------------------------------------------------------------------

EVENTS_CASES = [
    pytest.param(
        lambda: {"event_type": "custom", "event_name": _reserved()},
        "event_name",
        id="name-prefix-and-uuid",
    ),
    pytest.param(
        lambda: {"event_type": _reserved(), "event_name": "purchase"},
        "event_type",
        id="type-prefix-and-uuid",
    ),
    pytest.param(
        lambda: {"event_type": "custom", "event_name": PREFIX},
        "event_name",
        id="name-prefix-alone",
    ),
]


@pytest.mark.parametrize("fields,field", EVENTS_CASES)
def test_events_by_ids_refuses_a_reserved_name_and_stores_nothing(
    admin_client, db_session, experiment, user, fields, field
):
    before = _stored(db_session)

    response = admin_client.post(
        EVENTS,
        json={"user_id": user, "experiment_id": str(experiment.id), **fields()},
    )

    assert response.status_code == 422, response.text
    assert response.json() == {"detail": f"Invalid event: {_refusal(field)}"}
    assert _stored(db_session) == before
    assert _rows(db_session, user) == []


# ---------------------------------------------------------------------------
# /tracking/batch
# ---------------------------------------------------------------------------


def test_batch_reports_each_reserved_entry_and_stores_the_others(
    admin_client, db_session, experiment, user
):
    reserved_type = _reserved()
    entries: List[Dict] = [
        {"event_type": "purchase"},
        {"event_type": "purchase", "event_name": _reserved()},
        {"event_type": reserved_type},
        {"event_type": "purchase", "event_name": PREFIX},
        {"event_type": PREFIX},
        {"event_type": "click", "event_id": "click-1"},
    ]
    before = _stored(db_session)

    response = admin_client.post(
        BATCH,
        json={
            "events": [
                {"user_id": user, "experiment_key": experiment.key, **entry}
                for entry in entries
            ]
        },
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "success_count": 2,
        "failure_count": 4,
        "duplicate_count": 0,
        "errors": [
            {
                "index": 1,
                "event_type": "purchase",
                "user_id": user,
                "error": _refusal("event_name"),
            },
            {
                "index": 2,
                "event_type": reserved_type,
                "user_id": user,
                "error": _refusal("event_type"),
            },
            {
                "index": 3,
                "event_type": "purchase",
                "user_id": user,
                "error": _refusal("event_name"),
            },
            {
                "index": 4,
                "event_type": PREFIX,
                "user_id": user,
                "error": _refusal("event_type"),
            },
        ],
    }
    events, claims = _stored(db_session)
    assert (events, claims) == (before[0] + 2, before[1] + 1)
    assert sorted((r.event_type, r.event_name) for r in _rows(db_session, user)) == [
        ("click", "click"),
        ("purchase", "purchase"),
    ]


def test_a_batch_of_reserved_entries_only_stores_nothing(
    admin_client, db_session, experiment, user
):
    before = _stored(db_session)

    response = admin_client.post(
        BATCH,
        json={
            "events": [
                {"user_id": user, "event_type": _reserved()},
                {"user_id": user, "event_type": "x", "event_name": _reserved()},
            ]
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["success_count"], body["failure_count"]) == (0, 2)
    assert _stored(db_session) == before
    assert _rows(db_session, user) == []


# ---------------------------------------------------------------------------
# What is still accepted
# ---------------------------------------------------------------------------

ACCEPTED = [
    pytest.param(lambda: f"x{PREFIX}{uuid.uuid4()}", id="prefix-in-the-middle"),
    pytest.param(lambda: f"{uuid.uuid4()}{PREFIX}", id="prefix-at-the-end"),
    pytest.param(lambda: f"{PREFIX.upper()}{uuid.uuid4()}", id="upper-case"),
    pytest.param(lambda: f"Reserved::{uuid.uuid4()}", id="capitalised"),
    pytest.param(lambda: f" {PREFIX}{uuid.uuid4()}", id="leading-space"),
    pytest.param(lambda: f"reserved:{uuid.uuid4()}", id="one-colon"),
]


@pytest.mark.parametrize("make_name", ACCEPTED)
def test_a_name_that_does_not_start_with_the_prefix_is_stored_as_sent(
    admin_client, db_session, experiment, user, make_name
):
    as_name, as_type, in_batch = make_name(), make_name(), make_name()

    by_name = admin_client.post(
        TRACK,
        json={
            "user_id": user,
            "experiment_key": experiment.key,
            "event_type": "click",
            "event_name": as_name,
        },
    )
    by_type = admin_client.post(
        TRACK,
        json={"user_id": user, "experiment_key": experiment.key, "event_type": as_type},
    )
    batch = admin_client.post(
        BATCH,
        json={
            "events": [
                {
                    "user_id": user,
                    "experiment_key": experiment.key,
                    "event_type": in_batch,
                }
            ]
        },
    )

    assert by_name.status_code == 200, by_name.text
    assert by_type.status_code == 200, by_type.text
    assert batch.status_code == 200, batch.text
    assert batch.json()["success_count"] == 1, batch.text
    assert sorted((r.event_type, r.event_name) for r in _rows(db_session, user)) == (
        sorted([("click", as_name), (as_type, as_type), (in_batch, in_batch)])
    )


# ---------------------------------------------------------------------------
# The server's own events
# ---------------------------------------------------------------------------


def test_the_view_recorded_by_assign_is_still_stored(
    admin_client, db_session, experiment, user
):
    response = admin_client.post(
        ASSIGN, json={"experiment_key": experiment.key, "user_id": user}
    )

    assert response.status_code == 200, response.text
    assert response.json()["assigned"] is True
    assert [(r.event_type, r.event_name) for r in _rows(db_session, user)] == [
        (EventType.EXPOSURE.value, "variant_exposure")
    ]


def test_the_services_own_conversion_and_exposure_are_still_stored(
    db_session, experiment, user
):
    service = EventService(db_session)
    variant = experiment.variants[0]

    service.track_exposure(
        user_id=user, experiment_id=experiment.id, variant_id=variant.id
    )
    service.track_conversion(
        user_id=user, event_name="purchase", experiment_id=experiment.id, value=1.0
    )

    assert sorted((r.event_type, r.event_name) for r in _rows(db_session, user)) == [
        (EventType.CONVERSION.value, "purchase"),
        (EventType.EXPOSURE.value, "variant_exposure"),
    ]
