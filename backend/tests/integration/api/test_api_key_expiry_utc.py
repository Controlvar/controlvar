"""An API key's ``expires_at`` is stored as the instant sent, whatever the
database session's time zone (#2608).

``api_keys.expires_at`` is a ``timestamp without time zone`` column. PostgreSQL
converts a value sent with ``Z`` or an offset to the session's time zone on the
way into such a column, so on a session that was not in UTC the stored expiry,
the create's answer and the moment the key stopped being accepted all moved by
the session's offset. The column now binds through ``UTCDateTime``, which
converts such a value to naive UTC first; a value with no zone is taken as UTC,
as before.

CI's PostgreSQL is expected to run in UTC, where none of this can happen, so
every request here gets its session from an engine whose sessions all start in
one zone (UTC, America/Los_Angeles or Asia/Kolkata). The zone is a startup
option, so no rollback can undo it. ``deps.get_db`` and
``backend.app.db.session.get_db`` are overridden with that engine's sessions,
and ``test_the_route_session_is_in_the_zone`` proves that each request's
sessions really are in the zone.

Each of the four shapes sent means 2030-01-01T00:00:00 in UTC. The tests of
when a key stops being accepted use an expiry an hour before or after now, well
inside either zone's offset (7 or 8 hours, and 5.5 hours); no duration is
measured. Every user is made for one test, and its teardown removes that user's
keys with SQL.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy import event as sa_event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token, hash_api_key
from backend.app.db.session import SessionLocal
from backend.app.db.session import get_db as _session_get_db
from backend.app.main import app
from backend.app.models.api_key import APIKey, generate_api_key
from backend.app.models.user import User, UserRole
from backend.tests.conftest import DEFAULT_TEST_DB_URL

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
KEYS = "/api/v1/api-keys"
# An SDK route that takes an API key and answers 200 with no other setup.
PROBE = "/api/v1/feature-flags/user/probe-user"
# The key list a server pulls: the stored hash and expiry of every key the
# server accepts now, in the presented key's environment.
KEY_LIST = "/api/v1/sdk/relay/keys"

UTC = "UTC"
LOS_ANGELES = "America/Los_Angeles"
KOLKATA = "Asia/Kolkata"
TOKYO = "Asia/Tokyo"

ZONES = [
    pytest.param(UTC, id="utc"),
    pytest.param(LOS_ANGELES, id="los-angeles"),
    pytest.param(KOLKATA, id="kolkata"),
]

#: 2030-01-01T00:00:00 in UTC, as stored and as answered.
INSTANT = datetime(2030, 1, 1)
ANSWERED = "2030-01-01T00:00:00"

#: That instant in each shape the API takes.
SHAPES = {
    "z": "2030-01-01T00:00:00Z",
    "plus-05-30": "2030-01-01T05:30:00+05:30",
    "minus-08-00": "2029-12-31T16:00:00-08:00",
    "naive": "2030-01-01T00:00:00",
}

#: ``'2030-01-01T00:00:00Z'::timestamptz::timestamp`` in each non-UTC zone:
#: what PostgreSQL makes of a value with a zone bound into such a column there.
#: On that day Los Angeles is at UTC-8; Kolkata has no daylight saving time.
CAST = {
    LOS_ANGELES: datetime(2029, 12, 31, 16, 0),
    KOLKATA: datetime(2030, 1, 1, 5, 30),
}


def _search_path(dbapi_conn, _record) -> None:
    cursor = dbapi_conn.cursor()
    cursor.execute(f"SET search_path TO {SCHEMA}")
    cursor.close()
    dbapi_conn.commit()


class Zoned:
    """Sessions that all start in ``zone``, and the zone each session a request
    got from the override showed (``shown``)."""

    def __init__(self, zone: str) -> None:
        self.zone = zone
        # A startup option, not a SET: every session from this engine starts
        # in the zone, and no rollback can undo it.
        self.engine = create_engine(
            DEFAULT_TEST_DB_URL,
            poolclass=NullPool,
            connect_args={"options": f"-c TimeZone={zone}"},
        )
        sa_event.listen(self.engine, "connect", _search_path)
        # As backend.app.db.session.SessionLocal is configured: its own
        # options, with this engine in place of its bind.
        self.factory = sessionmaker(**{**SessionLocal.kw, "bind": self.engine})
        self.shown: List[str] = []

    def read(self, sql: str, **params: Any) -> Any:
        session = self.factory()
        try:
            return session.execute(text(sql), params).scalar_one()
        finally:
            session.close()


@pytest.fixture
def zoned(test_db, zone) -> Iterator[Zoned]:
    made = Zoned(zone)
    try:
        yield made
    finally:
        made.engine.dispose()


@pytest.fixture
def local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def api(zoned, local_auth) -> Iterator[TestClient]:
    """A client whose every request gets its sessions from ``zoned``; each
    session's ``SHOW TimeZone`` is added to ``zoned.shown``."""

    def override_get_db():
        session = zoned.factory()
        zoned.shown.append(session.execute(text("SHOW TimeZone")).scalar_one())
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    app.dependency_overrides[_session_get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.pop(deps.get_db, None)
        app.dependency_overrides.pop(_session_get_db, None)


@pytest.fixture
def own_user(test_db) -> Iterator[Callable[[], User]]:
    """Make a DEVELOPER for this test only; the teardown removes, with SQL, the
    API keys of every user it made."""
    factory = sessionmaker(bind=test_db, autoflush=False, expire_on_commit=False)
    made: List[User] = []

    def make() -> User:
        suffix = uuid.uuid4().hex[:8]
        user = User(
            username=f"keyexpiry_{suffix}",
            email=f"keyexpiry_{suffix}@keyexpiry.test",
            full_name="Key expiry",
            hashed_password="unused: this user signs in by token only",
            is_active=True,
            is_superuser=False,
            role=UserRole.DEVELOPER,
        )
        session = factory()
        try:
            session.add(user)
            session.commit()
        finally:
            session.close()
        made.append(user)
        return user

    yield make

    with test_db.begin() as conn:
        conn.execute(text(f"SET search_path TO {SCHEMA}"))
        for user in made:
            conn.execute(
                text("DELETE FROM api_keys WHERE user_id = :id"), {"id": str(user.id)}
            )


@pytest.fixture
def kolkata_process():
    """This process's local zone is Asia/Kolkata, so ``astimezone()`` with no
    argument would move a value by 5.5 hours; CI's process zone is UTC, where it
    would not move it."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = KOLKATA
    time.tzset()
    try:
        # The probe works: a naive value is read as Kolkata time here.
        assert datetime(2030, 1, 1).astimezone(timezone.utc) == datetime(
            2029, 12, 31, 18, 30, tzinfo=timezone.utc
        )
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def _auth(user: User) -> Dict[str, str]:
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _create(api: TestClient, user: User, **body: Any):
    payload = {"name": f"expiry {uuid.uuid4().hex[:8]}", **body}
    return api.post(KEYS, json=payload, headers=_auth(user))


def _stored(zoned: Zoned, key_id: Any) -> Optional[datetime]:
    return zoned.read("SELECT expires_at FROM api_keys WHERE id = :id", id=str(key_id))


def _recorded(zoned: Zoned, key_id: Any) -> Any:
    """``expires_at`` as the create's change record holds it."""
    new_value = zoned.read(
        "SELECT new_value FROM audit_logs "
        "WHERE action_type = 'api_key_create' AND entity_id = :id",
        id=str(key_id),
    )
    return json.loads(new_value)["expires_at"]


def _each_session_in(zoned: Zoned) -> None:
    assert zoned.shown, "the request got no session from the override"
    for shown in zoned.shown:
        assert shown == zoned.zone


# ---------------------------------------------------------------------------
# The positive control
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "zone",
    [pytest.param(LOS_ANGELES, id="los-angeles"), pytest.param(KOLKATA, id="kolkata")],
)
def test_the_route_session_is_in_the_zone(api, zoned, own_user, zone):
    """Not vacuous: every session that a create, a list and a key's use get is
    in the zone, and there a ``Z`` value cast to ``timestamp`` lands at the
    zone's clock time."""
    owner = own_user()

    zoned.shown.clear()
    created = _create(api, owner, expires_at=SHAPES["z"])
    assert created.status_code == 201, created.text
    _each_session_in(zoned)

    zoned.shown.clear()
    assert api.get(KEYS, headers=_auth(owner)).status_code == 200
    _each_session_in(zoned)

    zoned.shown.clear()
    used = api.get(PROBE, headers={"X-API-Key": created.json()["key"]})
    assert used.status_code == 200, used.text
    _each_session_in(zoned)

    cast = zoned.read("SELECT '2030-01-01T00:00:00Z'::timestamptz::timestamp")
    assert cast == CAST[zone]


# ---------------------------------------------------------------------------
# Stored and answered as the UTC instant
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("sent", list(SHAPES.values()), ids=list(SHAPES))
@pytest.mark.parametrize("zone", ZONES)
def test_an_api_key_expiry_is_stored_and_echoed_as_its_utc_instant(
    api, zoned, own_user, zone, sent
):
    """The stored value, the create's answer, the owner's key list and the
    create's change record each show 2030-01-01T00:00:00, the UTC instant sent,
    in every session zone and for every shape."""
    owner = own_user()
    created = _create(api, owner, expires_at=sent)
    assert created.status_code == 201, created.text
    key_id = created.json()["id"]
    listed = api.get(KEYS, headers=_auth(owner))
    assert listed.status_code == 200, listed.text
    (row,) = [key for key in listed.json() if key["id"] == key_id]

    seen = {
        "stored": _stored(zoned, key_id),
        "answered": created.json()["expires_at"],
        "listed": row["expires_at"],
        "recorded": _recorded(zoned, key_id),
    }
    assert seen == {
        "stored": INSTANT,
        "answered": ANSWERED,
        "listed": ANSWERED,
        "recorded": ANSWERED,
    }


@pytest.mark.parametrize(
    "sent", [SHAPES["plus-05-30"], SHAPES["naive"]], ids=["plus-05-30", "naive"]
)
@pytest.mark.parametrize("zone", [pytest.param(UTC, id="utc")])
def test_the_expiry_is_utc_whatever_the_process_zone(
    kolkata_process, api, zoned, own_user, zone, sent
):
    """The instant is UTC, not the API process's local time: with the process
    in Asia/Kolkata, an offset and a value with no zone are both stored and
    answered as 2030-01-01T00:00:00."""
    owner = own_user()
    created = _create(api, owner, expires_at=sent)
    assert created.status_code == 201, created.text
    seen = {
        "stored": _stored(zoned, created.json()["id"]),
        "answered": created.json()["expires_at"],
    }
    assert seen == {"stored": INSTANT, "answered": ANSWERED}


# ---------------------------------------------------------------------------
# The key stops being accepted at the UTC instant
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    ("hours", "status"),
    [
        pytest.param(-1, 401, id="expired-an-hour-ago"),
        pytest.param(1, 200, id="expires-in-an-hour"),
    ],
)
@pytest.mark.parametrize("zone", ZONES)
def test_an_api_key_expires_at_its_utc_instant(
    api, zoned, own_user, zone, hours, status
):
    """A key whose expiry, sent with ``Z``, passed an hour ago answers 401, and
    the key list a server pulls leaves it out; one that expires in an hour
    answers 200 and is in that list. In every session zone."""
    owner = own_user()
    reader = _create(api, owner, scopes=["sdk:ruleset"])
    assert reader.status_code == 201, reader.text
    moment = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=hours)
    created = _create(api, owner, expires_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert created.status_code == 201, created.text
    key = created.json()["key"]

    keys = api.get(KEY_LIST, headers={"X-API-Key": reader.json()["key"]})
    assert keys.status_code == 200, keys.text
    seen = {
        "answer": api.get(PROBE, headers={"X-API-Key": key}).status_code,
        "in the key list": hash_api_key(key)
        in {entry["hash"] for entry in keys.json()["keys"]},
    }
    assert seen == {"answer": status, "in the key list": status == 200}


# ---------------------------------------------------------------------------
# The column type is what does it
# ---------------------------------------------------------------------------


def test_an_api_key_expiry_is_still_timestamp_without_time_zone():
    """A type change made only in the model is invisible to an autogenerate run
    against a database built from the models, so the compiled DDL is asserted:
    the database type does not change, and no migration ships with this."""
    ddl = APIKey.__table__.c.expires_at.type.compile(dialect=postgresql.dialect())
    assert ddl.upper() == "TIMESTAMP WITHOUT TIME ZONE", (
        f"api_keys.expires_at compiles to {ddl}"
    )


@pytest.mark.parametrize("zone", [pytest.param(TOKYO, id="tokyo")])
def test_an_aware_expiry_written_through_the_model_is_stored_as_utc(
    zoned, own_user, zone
):
    """Any write through ``APIKey.expires_at``, not only the create route's,
    stores the UTC instant: 09:00 in Tokyo, written on a Tokyo session, is
    stored as 2030-01-01T00:00:00."""
    owner = own_user()
    key_id = uuid.uuid4()
    session = zoned.factory()
    try:
        assert session.execute(text("SHOW TimeZone")).scalar_one() == TOKYO
        session.add(
            APIKey(
                id=key_id,
                user_id=owner.id,
                key=hash_api_key(generate_api_key()),
                name="written through the model",
                expires_at=datetime(
                    2030, 1, 1, 9, 0, tzinfo=timezone(timedelta(hours=9))
                ),
            )
        )
        session.commit()
    finally:
        session.close()
    assert _stored(zoned, key_id) == INSTANT
