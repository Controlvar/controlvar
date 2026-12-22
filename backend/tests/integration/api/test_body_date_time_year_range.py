"""A body date-time whose UTC instant is outside years 1-9999 answers 422.

Three request fields are refused by the request model when the value, converted
to UTC, is before 0001-01-01T00:00:00 or after 9999-12-31T23:59:59.999999: an
API key's ``expires_at`` (``POST /api/v1/api-keys``) and a rollout schedule's
``start_date`` and ``end_date`` (``POST /api/v1/rollout-schedules/`` and
``PUT /api/v1/rollout-schedules/{schedule_id}``). The answer is 422 at
``["body", <field>]`` with a fixed message that never repeats the value
(``backend.app.api.datetime_bounds.utc_instant_in_range``), and nothing is
stored. The last second of 9999 in UTC is accepted, sent with no zone or with
an offset.

Every request is a real one on PostgreSQL (a local JWT; ``deps.get_db``, the
one these routes read, is overridden). Each test signs in as users of its own,
and its teardown removes those users' API keys and rollout schedules with SQL.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.app.models.user import User, UserRole
from backend.tests.integration.api.rollout_rules import (
    SCHEDULES,
    client,
    create,
    fresh,
    local_auth,
    new_flag,
    rollout_invariants,
    send,
    session_factory,
    stage,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.usefixtures("local_auth", "rollout_invariants"),
]

KEYS = "/api/v1/api-keys"
RANGE_MSG = (
    "Value error, the date-time must be in the years 1 to 9999 once converted to UTC"
)

# Each is a valid date-time as written; converted to UTC it is in year 10000
# or in year 0.
OUTSIDE = {
    "after-9999": "9999-12-31T23:00:00-05:00",
    "before-0001": "0001-01-01T00:00:00+05:00",
}
# 9999-12-31T23:59:59 in UTC, with no zone and with an offset.
LAST_SECOND = {
    "naive": "9999-12-31T23:59:59",
    "-05:00": "9999-12-31T18:59:59-05:00",
}
SCHEDULE_DATE = OUTSIDE["after-9999"]


@pytest.fixture
def own_user(fresh):
    """Make a user for this test only; the teardown removes, with SQL, the API
    keys and rollout schedules of every user it made."""
    made = []

    def make(role: UserRole = UserRole.DEVELOPER) -> User:
        suffix = uuid.uuid4().hex[:8]
        user = User(
            username=f"yearrange_{role.value}_{suffix}",
            email=f"yearrange_{role.value}_{suffix}@yearrange.test",
            full_name="Year range",
            hashed_password="unused: this user signs in by token only",
            is_active=True,
            is_superuser=False,
            role=role,
        )

        def work(session):
            session.add(user)
            return user

        made.append(fresh(work))
        return made[-1]

    yield make

    def remove(session):
        for user in made:
            params = {"id": str(user.id)}
            session.execute(text("DELETE FROM api_keys WHERE user_id = :id"), params)
            session.execute(
                text("DELETE FROM rollout_schedules WHERE owner_id = :id"), params
            )

    fresh(remove)


def _count(fresh, sql: str, **params) -> int:
    return fresh(lambda session: session.execute(text(sql), params).scalar())


def _keys_of(fresh, user: User) -> int:
    return _count(
        fresh, "SELECT count(*) FROM api_keys WHERE user_id = :id", id=str(user.id)
    )


def _schedules_of(fresh, user: User) -> int:
    return _count(
        fresh,
        "SELECT count(*) FROM rollout_schedules WHERE owner_id = :id",
        id=str(user.id),
    )


def _schedule_dates(fresh, schedule_id) -> tuple:
    return fresh(
        lambda session: tuple(
            session.execute(
                text(
                    "SELECT start_date::text, end_date::text, updated_at::text "
                    "FROM rollout_schedules WHERE id = :id"
                ),
                {"id": str(schedule_id)},
            ).one()
        )
    )


def _refused(resp, field: str, sent: str) -> None:
    detail = resp.json()["detail"]
    assert [(d["type"], d["loc"], d["msg"]) for d in detail] == [
        ("value_error", ["body", field], RANGE_MSG)
    ], detail
    assert sent[:19] not in resp.text
    assert sent[-6:] not in resp.text
    assert "10000" not in resp.text


def _post_key(client, user: User, expires_at=None, scopes=None):
    body = {"name": f"year range {uuid.uuid4().hex[:8]}"}
    if expires_at is not None:
        body["expires_at"] = expires_at
    if scopes is not None:
        body["scopes"] = scopes
    return send(client, "POST", KEYS, user, body)


@pytest.mark.regression
@pytest.mark.parametrize("sent", list(OUTSIDE.values()), ids=list(OUTSIDE))
def test_an_api_key_expiry_outside_years_1_to_9999_in_utc_answers_422(
    client, own_user, fresh, sent
):
    owner = own_user()
    admin = own_user(UserRole.ADMIN)
    sdk = _post_key(client, owner, scopes=["sdk:ruleset"])
    assert sdk.status_code == 201, sdk.text
    before = _keys_of(fresh, owner)

    resp = _post_key(client, owner, expires_at=sent)
    seen = {
        "POST status": resp.status_code,
        "keys added": _keys_of(fresh, owner) - before,
        "GET ?all=true": send(client, "GET", f"{KEYS}?all=true", admin).status_code,
        "GET sdk keys": client.get(
            "/api/v1/sdk/relay/keys", headers={"X-API-Key": sdk.json()["key"]}
        ).status_code,
    }
    assert seen == {
        "POST status": 422,
        "keys added": 0,
        "GET ?all=true": 200,
        "GET sdk keys": 200,
    }
    _refused(resp, "expires_at", sent)


@pytest.mark.parametrize("sent", list(LAST_SECOND.values()), ids=list(LAST_SECOND))
def test_an_api_key_expiry_on_the_last_second_of_9999_in_utc_is_accepted(
    client, own_user, fresh, sent
):
    owner = own_user()
    before = _keys_of(fresh, owner)
    resp = _post_key(client, owner, expires_at=sent)
    assert resp.status_code == 201, resp.text
    assert _keys_of(fresh, owner) == before + 1


@pytest.mark.regression
@pytest.mark.parametrize("field", ["start_date", "end_date"])
def test_a_schedule_date_outside_years_1_to_9999_in_utc_answers_422_on_create(
    client, own_user, new_flag, fresh, field
):
    owner = own_user()
    before = _schedules_of(fresh, owner)
    body = {
        "name": f"year range {uuid.uuid4().hex[:8]}",
        "feature_flag_id": str(new_flag()),
        "stages": [stage(1, 10), stage(2, 50)],
        field: SCHEDULE_DATE,
    }

    resp = send(client, "POST", f"{SCHEDULES}/", owner, body)
    seen = {
        "POST status": resp.status_code,
        "schedules added": _schedules_of(fresh, owner) - before,
        "GET schedules": send(client, "GET", f"{SCHEDULES}/", owner).status_code,
    }
    assert seen == {"POST status": 422, "schedules added": 0, "GET schedules": 200}
    _refused(resp, field, SCHEDULE_DATE)


@pytest.mark.regression
@pytest.mark.parametrize("field", ["start_date", "end_date"])
def test_a_schedule_date_outside_years_1_to_9999_in_utc_answers_422_on_update(
    client, own_user, new_flag, fresh, field
):
    owner = own_user()
    schedule = create(client, owner, new_flag(), [stage(1, 10), stage(2, 50)])
    before = _schedules_of(fresh, owner)
    dates = _schedule_dates(fresh, schedule["id"])

    resp = send(
        client, "PUT", f"{SCHEDULES}/{schedule['id']}", owner, {field: SCHEDULE_DATE}
    )
    seen = {
        "PUT status": resp.status_code,
        "schedules added": _schedules_of(fresh, owner) - before,
        "dates changed": _schedule_dates(fresh, schedule["id"]) != dates,
        "GET schedules": send(client, "GET", f"{SCHEDULES}/", owner).status_code,
    }
    assert seen == {
        "PUT status": 422,
        "schedules added": 0,
        "dates changed": False,
        "GET schedules": 200,
    }
    _refused(resp, field, SCHEDULE_DATE)
