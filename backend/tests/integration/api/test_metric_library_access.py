"""Who may read and who may change the metric library, route by route (#2213).

Every cell is a real request: real ``User`` rows, a real local JWT from
``create_local_access_token``, and no dependency override except
``deps.get_db``, so each request goes through ``get_current_active_user`` and
the route's own check, as a dashboard session does.

The callers are a superuser; a non-superuser ADMIN, DEVELOPER, ANALYST and
VIEWER; no token at all; and an ANALYST whose role has had READ on experiments
taken out of the role table, keeping LIST. Every shipped role holds READ, so
that last column is the only one that tells a READ check apart from a LIST
check or none: the uses name experiments, so they ask READ themselves. The
whole matrix runs with the experiment cache off and on.

Every cell gets its own library metric, and a change that is refused changes
nothing.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.permissions import ROLE_PERMISSIONS, Action, ResourceType
from backend.app.main import app
from backend.app.models.library_metric import LibraryMetric
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.route_helpers import auth, local_sign_in

pytestmark = [pytest.mark.integration, pytest.mark.regression]

SCHEMA = "test_experimentation"
LIBRARY = "/api/v1/metric-library"
TAG = "acc2213"

#: column -> (role, superuser)
CALLERS = {
    "superuser": (UserRole.ADMIN, True),
    "admin": (UserRole.ADMIN, False),
    "developer": (UserRole.DEVELOPER, False),
    "analyst": (UserRole.ANALYST, False),
    "viewer": (UserRole.VIEWER, False),
    "analyst_without_read": (UserRole.ANALYST, False),
}
NO_TOKEN = "no_token"
COLUMNS = [*CALLERS, NO_TOKEN]


def _row(ok, *, others=403, without_read=403):
    return {
        "superuser": ok,
        "admin": ok,
        "developer": ok,
        "analyst": others,
        "viewer": others,
        "analyst_without_read": without_read,
        NO_TOKEN: 401,
    }


#: row -> (method, path after /metric-library with {id}, body)
ROUTES = {
    "list": ("GET", "", None),
    "create": ("POST", "", "create"),
    "uses": ("GET", "/uses?library_metric_id={id}", None),
    "read": ("GET", "/{id}", None),
    "change": ("PATCH", "/{id}", {"event_name": "order_completed"}),
    "archive": ("PATCH", "/{id}", {"archived": True}),
}
EXPECTED = {
    "list": _row(200, others=200, without_read=200),
    "create": _row(201),
    "uses": _row(200, others=200),
    "read": _row(200, others=200),
    "change": _row(200),
    "archive": _row(200),
}
CELLS = [(row, column) for row in EXPECTED for column in COLUMNS]


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    local_sign_in(monkeypatch)


@pytest.fixture(params=["off", "on"])
def cache(request, monkeypatch):
    """The experiment cache off, and on (a Redis where the run has one); the
    library caches nothing, so every cell answers the same."""
    monkeypatch.setattr(settings, "CACHE_ENABLED", request.param == "on")
    monkeypatch.setattr(deps, "_redis_pool", None)
    yield request.param
    monkeypatch.setattr(deps, "_redis_pool", None)


@pytest.fixture(scope="module")
def people(test_db):
    factory = sessionmaker(bind=test_db, expire_on_commit=False)
    session = factory()
    session.execute(text(f"SET search_path TO {SCHEMA}"))
    suffix = uuid.uuid4().hex[:8]
    users = {}
    for column, (role, superuser) in CALLERS.items():
        users[column] = User(
            username=f"{TAG}_{column}_{suffix}",
            email=f"{TAG}_{column}_{suffix}@access.test",
            full_name="Library Access User",
            hashed_password="unused: these users sign in by token only",
            is_active=True,
            is_superuser=superuser,
            role=role,
        )
        session.add(users[column])
    session.commit()
    try:
        yield users
    finally:
        session.execute(
            text("DELETE FROM library_metrics WHERE name LIKE :p"), {"p": f"{TAG}%"}
        )
        session.commit()
        session.close()


@pytest.fixture
def client(db_session, cache):
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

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


def _name() -> str:
    return f"{TAG} {uuid.uuid4().hex[:12]}"


def _library_metric(db_session) -> LibraryMetric:
    row = LibraryMetric(
        name=_name(),
        event_name="purchase",
        metric_type="revenue",
        lower_is_better=False,
    )
    db_session.add(row)
    db_session.commit()
    return row


def _without_read(monkeypatch, column):
    if column == "analyst_without_read":
        monkeypatch.setitem(
            ROLE_PERMISSIONS[UserRole.ANALYST], ResourceType.EXPERIMENT, [Action.LIST]
        )


def test_the_matrix_is_the_size_it_says():
    """6 rows by 7 callers, each run with the cache off and on."""
    assert len(ROUTES) == len(EXPECTED) == 6
    assert all(list(cells) == COLUMNS for cells in EXPECTED.values())
    assert len(CELLS) == 42


@pytest.mark.parametrize(("row", "column"), CELLS, ids=[f"{r}-{c}" for r, c in CELLS])
def test_status_by_route_and_caller(
    client, db_session, people, monkeypatch, row, column
):
    row_before = _library_metric(db_session)
    method, path, body = ROUTES[row]
    url = LIBRARY + path.replace("{id}", str(row_before.id))
    if body == "create":
        body = {"name": _name(), "event_name": "purchase"}
    headers = auth(people[column]) if column != NO_TOKEN else {}
    _without_read(monkeypatch, column)

    response = client.request(method, url, json=body, headers=headers)

    assert response.status_code == EXPECTED[row][column], response.text
    db_session.expire_all()
    stored = db_session.get(LibraryMetric, row_before.id)
    changed = response.status_code == 200 and row in ("change", "archive")
    assert (stored.event_name == "order_completed") == (changed and row == "change")
    assert (stored.archived_at is not None) == (changed and row == "archive")
    if row == "create":
        made = db_session.query(LibraryMetric).filter_by(name=body["name"]).count()
        assert made == (1 if response.status_code == 201 else 0)
