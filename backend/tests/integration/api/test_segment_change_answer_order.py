"""Saving a segment refuses a role that may not first.

``POST /api/v1/segments`` and ``PUT /api/v1/segments/{segment_id}`` check the
caller's permission in a route dependency, as the flag and experiment changes
do, so a role that may not create or change segments answers 403 before the
path, the body and the segment are checked, with the sentence the route
answered before. A role that may gets the answers it got before: 422 for the
path or the body, then 404, then the change.

Every caller here is a real user signing in with a real local token, a
superuser only where a test says so; the only dependency override is the
database session.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

import pytest
from sqlalchemy import text

from backend.app.core.config import settings
from backend.app.models.audit_log import AuditLog
from backend.app.models.segment import Segment
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

TAG = "sgorder"
SEGMENTS = "/api/v1/segments"

#: The 403 both routes answered before their dependency, and answer now.
REFUSED = "Not enough permissions to perform this action on segments"

RULES = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {"attribute": "country", "operator": "equals", "value": "US"}
            ],
        }
    ],
}

#: The callers, by role and superuser flag: each built-in role,
#: a user with no role, none of them a superuser, and a superuser whose role
#: may not save a segment.
ACTORS: Dict[str, Tuple[Optional[UserRole], bool]] = {
    "viewer": (UserRole.VIEWER, False),
    "analyst": (UserRole.ANALYST, False),
    "no role": (None, False),
    "developer": (UserRole.DEVELOPER, False),
    "admin": (UserRole.ADMIN, False),
    "superuser": (UserRole.VIEWER, True),
}
MAY_SAVE = ("developer", "admin", "superuser")

CASES = (
    ("create", "valid body"),
    ("create", "invalid body"),
    ("create", "no body"),
    ("update", "unknown id"),
    ("update", "valid body"),
    ("update", "invalid body"),
    ("update", "id not a UUID"),
    ("update", "no body"),
)


def _errors(*pairs: Tuple[str, List[Any]]) -> List[List[Any]]:
    return [[kind, loc] for kind, loc in pairs]


def _admitted(unknown: str) -> Dict[Tuple[str, str], Tuple[int, Any]]:
    """What a caller who may save a segment gets, per route and case. A body
    refused here is refused for its name, a field the role check has nothing
    to do with."""
    return {
        ("create", "valid body"): (201, "ok"),
        ("create", "invalid body"): (
            422,
            _errors(("string_too_short", ["body", "name"])),
        ),
        ("create", "no body"): (422, _errors(("missing", ["body"]))),
        ("update", "unknown id"): (404, f"Segment '{unknown}' not found"),
        ("update", "valid body"): (200, "ok"),
        ("update", "invalid body"): (
            422,
            _errors(("string_too_short", ["body", "name"])),
        ),
        ("update", "id not a UUID"): (
            422,
            _errors(("uuid_parsing", ["path", "segment_id"])),
        ),
        ("update", "no body"): (422, _errors(("missing", ["body"]))),
    }


def _expected(unknown: str) -> Dict[Tuple[str, str, str], Tuple[int, Any]]:
    admitted = _admitted(unknown)
    return {
        (route, case, actor): (
            admitted[(route, case)] if actor in MAY_SAVE else (403, REFUSED)
        )
        for route, case in CASES
        for actor in ACTORS
    }


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    """Leave nothing behind: other suites list segments and count entries."""
    yield
    s = db_session
    s.rollback()
    user_ids = [r.id for r in s.query(User.id).filter(User.username.like(f"{TAG}_%"))]
    segment_ids = [
        r.id for r in s.query(Segment.id).filter(Segment.name.like(f"{TAG} %"))
    ]
    s.query(AuditLog).filter(
        AuditLog.entity_id.in_(segment_ids) | AuditLog.user_id.in_(user_ids)
    ).delete(synchronize_session=False)
    s.query(Segment).filter(Segment.id.in_(segment_ids)).delete(
        synchronize_session=False
    )
    s.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    s.commit()


# --- helpers ------------------------------------------------------------------


def _user(db_session, role: Optional[UserRole], superuser: bool) -> User:
    """A user of *role*; with no role, the column is written NULL by SQL."""
    user = make_user(db_session, role or UserRole.VIEWER, superuser=superuser, tag=TAG)
    if role is None:
        db_session.execute(
            text("UPDATE users SET role = NULL WHERE id = :id"), {"id": user.id}
        )
        db_session.commit()
        db_session.refresh(user)
        assert user.role is None
    return user


def _name() -> str:
    return f"{TAG} {uuid.uuid4().hex[:10]}"


def _segment(client, owner: User) -> str:
    """A segment created through the API by *owner*."""
    response = client.post(
        SEGMENTS, json={"name": _name(), "rules": RULES}, headers=auth(owner)
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _summary(response) -> Tuple[int, Any]:
    """The status and what identifies the answer: ``ok`` for a change made,
    the sentence of a 403 or 404, the type and place of each 422 error."""
    if response.status_code < 300:
        return response.status_code, "ok"
    detail = response.json()["detail"]
    if isinstance(detail, list):
        return response.status_code, [[e["type"], e["loc"]] for e in detail]
    return response.status_code, detail


def _requests(segment_id: str, unknown: str) -> Dict[Tuple[str, str], tuple]:
    """(method, path, body) per route and case; a body of None sends none,
    and ``new`` a valid create body with a name of its own."""
    one = f"{SEGMENTS}/{segment_id}"
    return {
        ("create", "valid body"): ("POST", SEGMENTS, "new"),
        ("create", "invalid body"): ("POST", SEGMENTS, {"name": "x", "rules": RULES}),
        ("create", "no body"): ("POST", SEGMENTS, None),
        ("update", "unknown id"): (
            "PUT",
            f"{SEGMENTS}/{unknown}",
            {"description": "d"},
        ),
        ("update", "valid body"): ("PUT", one, {"description": "d"}),
        ("update", "invalid body"): ("PUT", one, {"name": "x"}),
        ("update", "id not a UUID"): ("PUT", f"{SEGMENTS}/abc", {"description": "d"}),
        ("update", "no body"): ("PUT", one, None),
    }


def _send(client, method: str, path: str, user: User, body: Any):
    headers = auth(user)
    if body is None:
        return client.request(method, path, headers=headers)
    if body == "new":
        body = {"name": _name(), "rules": RULES}
    return client.request(method, path, json=body, headers=headers)


# --- the order of the answers -------------------------------------------------


def test_a_role_that_may_not_save_a_segment_gets_403_before_404_and_422(
    client, db_session
):
    """Every caller on every case of the two routes, compared as one dict.

    The callers who may save a segment are the control: their 404s and 422s
    show that each case is one the route answers before the change, so a 403
    in the same case is the role check answering first. A superuser gets the
    same answers as they do, whatever its role."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    segment_id = _segment(client, owner)
    unknown = str(uuid.uuid4())
    requests = _requests(segment_id, unknown)
    users = {
        actor: _user(db_session, role, superuser)
        for actor, (role, superuser) in ACTORS.items()
    }

    answers = {}
    for (route, case), (method, path, body) in requests.items():
        for actor, user in users.items():
            response = _send(client, method, path, user, body)
            answers[(route, case, actor)] = _summary(response)

    assert set(requests) == set(CASES)
    assert answers == _expected(unknown)


def test_a_body_that_is_not_json_answers_422_first_and_then_authentication_401(
    client, db_session
):
    """Before the role: a body that is not JSON answers 422 to every caller,
    signed in or not, and otherwise a caller who is not signed in gets 401."""
    owner = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    refused_role = make_user(db_session, UserRole.ANALYST, tag=TAG)
    segment_id = _segment(client, owner)
    routes = {
        "create": ("POST", SEGMENTS),
        "update": ("PUT", f"{SEGMENTS}/{segment_id}"),
    }
    json_header = {"Content-Type": "application/json"}
    callers = {
        "not signed in": json_header,
        "signed in": {**json_header, **auth(refused_role)},
    }

    answers = {}
    for route, (method, path) in routes.items():
        for caller, headers in callers.items():
            for case, content in (("not JSON", b"{"), ("an object", b"{}")):
                response = client.request(
                    method, path, content=content, headers=headers
                )
                answers[(route, caller, case)] = response.status_code

    assert answers == {
        (route, caller, case): (
            422 if case == "not JSON" else 401 if caller == "not signed in" else 403
        )
        for route in routes
        for caller in callers
        for case in ("not JSON", "an object")
    }
