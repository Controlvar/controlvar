"""A user id holding "/" is answered on the two per-user GET routes.

``GET /api/v1/feature-flags/user/{user_id}`` and
``GET /api/v1/tracking/assignments/{user_id}`` take everything after
``/user/`` (``/assignments/``) as the id, slashes included, so an id that
assign and evaluate accept is answered here too. The SDKs that call them
send the id percent-encoded (a "/" as ``%2F``), and the server decodes it
before routing; with a one-segment parameter such an id matched no route and
was answered 404. Now:

* ``team/r1123``, sent encoded or as it is, reaches the handler as exactly
  ``team/r1123``;
* a trailing slash is part of the id (``alice/``), where it used to be
  answered with a redirect to ``alice``, another user;
* the flags route still takes at most 255 characters, the ``/`` counted; the
  assignments route still has no upper bound;
* an empty id answers 422 at ``["path", "user_id"]``;
* no GET route registered after a route that takes the rest of the path is
  reached through it by a request it would answer (the router tries routes in
  order, and the first that matches answers).

DB-free: through ``backend.app.main.app`` with ``deps.get_db`` and
``deps.get_api_key`` replaced, and the step that reads the database
(``user_flags_one``, ``user_assignments_one``) replaced by one that records
the id it was given. TestClient decodes the path twice (httpx, then
Starlette's test client), so no id here holds a ``%``: what reaches the
handler is then what uvicorn would deliver. The SDK Live Contract sends such
an id through a real server.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import Any, Iterator, List, Tuple, get_args
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from backend.app.api import deps
from backend.app.api.v1.endpoints import feature_flags, tracking
from backend.app.main import app

pytestmark = [pytest.mark.unit, pytest.mark.regression]

#: route -> (the path before the id, the module, the step it calls, its answer)
ROUTES = {
    "user-flags": (
        "/api/v1/feature-flags/user/",
        feature_flags,
        "user_flags_one",
        {"a-flag": True},
    ),
    "assignments": (
        "/api/v1/tracking/assignments/",
        tracking,
        "user_assignments_one",
        [],
    ),
}
#: The routes that take the rest of the path, as the router names them.
PATH_ROUTES = {
    ("GET", "/api/v1/feature-flags/user/{user_id:path}"),
    ("GET", "/api/v1/tracking/assignments/{user_id:path}"),
}
HEADERS = {"X-API-Key": "k-slash-not-a-key"}


@contextlib.contextmanager
def _recorded(route: str, monkeypatch) -> Iterator[Tuple[TestClient, List[str]]]:
    """A client for *route*, and the ids its handler was given."""
    _, module, step, answer = ROUTES[route]
    seen: List[str] = []

    def record(user_id: str, *args: Any) -> Any:
        seen.append(user_id)
        return answer

    monkeypatch.setattr(module, step, record)
    app.dependency_overrides[deps.get_db] = lambda: MagicMock()
    app.dependency_overrides[deps.get_api_key] = lambda: None
    try:
        yield TestClient(app, raise_server_exceptions=False), seen
    finally:
        app.dependency_overrides.pop(deps.get_db, None)
        app.dependency_overrides.pop(deps.get_api_key, None)


def _get(client: TestClient, route: str, sent: str):
    return client.get(ROUTES[route][0] + sent, headers=HEADERS, follow_redirects=False)


@pytest.mark.parametrize("encoded", [True, False], ids=["encoded", "as-is"])
@pytest.mark.parametrize("user_id", ["team/r1123", "org/team/r1123"])
@pytest.mark.parametrize("route", ROUTES)
def test_an_id_holding_a_slash_reaches_the_handler_in_full(
    route, user_id, encoded, monkeypatch
):
    """It answered 404 ``{"detail": "Not Found"}``, and no handler ran."""
    sent = quote(user_id, safe="") if encoded else user_id
    with _recorded(route, monkeypatch) as (client, seen):
        response = _get(client, route, sent)
    assert response.status_code == 200, response.text
    assert response.json() == ROUTES[route][3]
    assert seen == [user_id]


@pytest.mark.parametrize("route", ROUTES)
def test_a_trailing_slash_is_part_of_the_id(route, monkeypatch):
    """``alice/`` was answered 307 to ``.../alice``: an SDK following the
    redirect read another user's answer."""
    sent_forms = ("alice/", quote("alice/", safe=""))
    with _recorded(route, monkeypatch) as (client, seen):
        answers = [_get(client, route, sent) for sent in sent_forms]
    assert [a.status_code for a in answers] == [200, 200], [a.text for a in answers]
    assert seen == ["alice/", "alice/"]


def _too_long() -> dict:
    return {
        "detail": [
            {
                "type": "string_too_long",
                "loc": ["path", "user_id"],
                "msg": "String should have at most 255 characters",
                "ctx": {"max_length": 255},
            }
        ]
    }


def _too_short() -> dict:
    return {
        "detail": [
            {
                "type": "string_too_short",
                "loc": ["path", "user_id"],
                "msg": "String should have at least 1 character",
                "ctx": {"min_length": 1},
            }
        ]
    }


def test_the_flags_route_takes_255_characters_with_the_slash_and_refuses_256(
    monkeypatch,
):
    longest = "team/" + "u" * 250
    assert len(longest) == 255
    with _recorded("user-flags", monkeypatch) as (client, seen):
        answered = _get(client, "user-flags", longest)
        refused = _get(client, "user-flags", longest + "u")
    assert answered.status_code == 200, answered.text
    assert refused.status_code == 422, refused.text
    assert refused.json() == _too_long()
    assert seen == [longest]


def test_the_assignments_route_still_has_no_upper_bound(monkeypatch):
    """No limit is added here: a long id answered 200 before, and still does."""
    long = "team/" + "u" * 251
    with _recorded("assignments", monkeypatch) as (client, seen):
        response = _get(client, "assignments", long)
    assert response.status_code == 200, response.text
    assert seen == [long]


@pytest.mark.parametrize("route", ROUTES)
def test_an_empty_id_answers_422_and_no_handler_runs(route, monkeypatch):
    """The converter alone takes an empty id (200, ``user_id=""``)."""
    with _recorded(route, monkeypatch) as (client, seen):
        response = _get(client, route, "")
    assert response.status_code == 422, response.text
    assert response.json() == _too_short()
    assert seen == []


# ---------------------------------------------------------------------------
# No later GET route is reached through a route that takes the rest of the path
# ---------------------------------------------------------------------------

#: Values tried for a parameter after the shared prefix: any one its type takes.
FILLS = ("probe", "0", "00000000-0000-4000-8000-000000000000")


def _contexts(application) -> List[Any]:
    """Every route, in the order the router tries them (FastAPI's own
    flattening of the included routers)."""
    found = []
    for route in application.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            if not isinstance(route, APIRoute):
                continue
            contexts = (route,)
        found.extend(contexts() if callable(contexts) else contexts)
    return found


def _takes(annotation: Any, value: str) -> bool:
    """Whether a path parameter of *annotation* accepts *value*."""
    try:
        TypeAdapter(annotation).validate_python(value)
    except ValidationError:
        return False
    return True


def _fill(ctx: Any, name: str, wanted: str | None) -> str | None:
    """*wanted* if parameter *name* of *ctx* takes it, else (when *wanted* is
    None) a value it takes; None when it takes neither."""
    annotations = {p.name: p.field_info.annotation for p in ctx.dependant.path_params}
    annotation = annotations.get(name, str)
    if wanted is not None:
        return wanted if _takes(annotation, wanted) else None
    for value in (*FILLS, *(str(a) for a in get_args(annotation))):
        if _takes(annotation, value):
            return value
    return None


def reached_through_a_path_route(application) -> List[str]:
    """Each GET route registered after a route that takes the rest of the path
    (``{name:path}``) that a request it would answer reaches the earlier one
    instead: its segments filled so that the path starts with the earlier
    route's fixed part, each parameter only with a value its type takes."""
    contexts = [c for c in _contexts(application) if getattr(c, "methods", None)]
    problems = []
    for index, path_route in enumerate(contexts):
        if ":path}" not in path_route.path:
            continue
        prefix = path_route.path.split("{", 1)[0].rstrip("/").split("/")
        for later in contexts[index + 1 :]:
            if "GET" not in later.methods:
                continue
            parts = later.path_format.split("/")
            if len(parts) <= len(prefix):
                continue
            filled = []
            for position, part in enumerate(parts):
                wanted = prefix[position] if position < len(prefix) else None
                if part.startswith("{"):
                    value = _fill(later, part[1:-1], wanted)
                elif wanted is None or part == wanted:
                    value = part
                else:
                    value = None
                if value is None:
                    break
                filled.append(value)
            else:
                path = "/".join(filled)
                if later.path_regex.match(path) and path_route.path_regex.match(path):
                    problems.append(
                        f"GET {later.path} is reached through {path_route.path} as {path}"
                    )
    return problems


def test_the_application_has_exactly_these_path_routes():
    found = {
        (method, ctx.path)
        for ctx in _contexts(app)
        if ":path}" in ctx.path
        for method in ctx.methods or ()
    }
    assert found == PATH_ROUTES


def test_no_later_get_route_is_reached_through_a_path_route():
    """Four GET routes start ``/feature-flags/{flag_id}/`` after the user
    route; their ``flag_id`` is a UUID, so only a malformed request (one they
    would refuse with 422) reaches the user route."""
    assert reached_through_a_path_route(app) == []


def test_a_planted_route_reached_through_a_path_route_is_found():
    """The check above on a scratch application: a str-typed route after the
    path route that shares its prefix is reported; a UUID-typed one, a POST
    one, an earlier one and one with another prefix are not."""
    scratch = FastAPI()

    @scratch.get("/f/user/before")
    def before() -> None: ...

    @scratch.get("/f/user/{user_id:path}")
    def user(user_id: str) -> None: ...

    @scratch.get("/f/{flag_id}/environments/{environment}")
    def environment(flag_id: str, environment: str) -> None: ...

    @scratch.get("/f/{flag_id}/history")
    def history(flag_id: uuid.UUID) -> None: ...

    @scratch.post("/f/{flag_id}/toggle")
    def toggle(flag_id: str) -> None: ...

    @scratch.get("/g/{name}/x")
    def elsewhere(name: str) -> None: ...

    assert reached_through_a_path_route(scratch) == [
        "GET /f/{flag_id}/environments/{environment} is reached through"
        " /f/user/{user_id:path} as /f/user/environments/probe"
    ]
