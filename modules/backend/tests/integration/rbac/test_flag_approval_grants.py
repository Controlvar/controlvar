"""A grant of feature_flag (update) does not get round approval (#2013).

An ANALYST holding an active direct grant of ``feature_flag (update)`` may
change flags (``can_act_on_feature_flag`` admits it), and while production
requires approval its changes are refused or held like anyone's. No grant can
make anyone an approver (``GRANTABLE`` names no such pair), and a grant of
``audit_log (read)`` shows who requested and who decided a request, as it
shows the audit log. Full profile only: the grants are the rbac module's.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from backend.app.api import flag_approval_gate as gate
from backend.app.models.feature_flag import FeatureFlagStatus
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    local_sign_in,
    make_user,
)
from backend.tests.integration.api.test_flag_approval_refusals import (
    APPROVAL_REQUESTS as REQUESTS,
)
from backend.tests.integration.api.test_flag_approval_refusals import (
    FLAGS,
    file_request,
    make_flag,
    protect,
    remove_what_the_test_created,
    requests_of,
    rows,
)
from modules.backend.tests.integration.rbac.rbac_states import cleanup, plant

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.regression,
]

TAG = "fag2013"


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture(autouse=True)
def _cleanup(db_session):
    yield
    users = db_session.query(User).filter(User.username.like(f"{TAG}_%")).all()
    cleanup(db_session, TAG, [u.id for u in users])
    remove_what_the_test_created(db_session, TAG)


@pytest.fixture
def fresh(db_session):
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)

    def open_session():
        session = factory()
        session.execute(text("SET search_path TO test_experimentation"))
        return session

    return open_session


def _grant_holder(db: Session) -> User:
    holder = make_user(db, UserRole.ANALYST, tag=TAG)
    plant(db, holder.id, ("feature_flag", "update"), "grant-active", TAG)
    return holder


def test_a_grant_holder_may_change_a_flag_while_nothing_is_protected(
    client, db_session
):
    holder = _grant_holder(db_session)
    flag = make_flag(db_session, TAG, None, FeatureFlagStatus.ACTIVE, 10)
    response = client.put(
        f"{FLAGS}/{flag.id}", json={"rollout_percentage": 20}, headers=auth(holder)
    )
    assert response.status_code == 200, response.text


def test_a_grant_holder_is_refused_on_the_stable_routes_in_a_protected_production(
    client, db_session, fresh
):
    holder = _grant_holder(db_session)
    flag = make_flag(db_session, TAG, None, FeatureFlagStatus.ACTIVE, 10)
    protect(db_session, "production")
    before = rows(fresh, [flag.id])
    h = auth(holder)
    response = client.put(
        f"{FLAGS}/{flag.id}", json={"rollout_percentage": 100}, headers=h
    )
    assert response.status_code == 403, (
        f"grant holder changed production without approval: {response.status_code}"
    )
    assert response.json() == {"detail": gate.production_refusal_text(flag.id)}
    response = client.post(f"{FLAGS}/{flag.id}/toggle", json={}, headers=h)
    assert response.status_code == 403, response.text
    assert rows(fresh, [flag.id]) == before
    assert requests_of(fresh, [flag.id]) == []


def test_a_grant_holders_change_in_a_protected_production_is_held(
    client, db_session, fresh
):
    holder = _grant_holder(db_session)
    flag = make_flag(db_session, TAG, None, FeatureFlagStatus.ACTIVE, 10)
    protect(db_session, "production")
    response = client.put(
        f"{FLAGS}/{flag.id}/environments/production",
        json={"rollout_percentage": 100},
        headers=auth(holder),
    )
    assert response.status_code == 202, (
        f"grant holder changed production without approval: {response.status_code}"
    )
    assert [r.status for r in requests_of(fresh, [flag.id])] == ["pending"]


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_a_grant_holder_never_approves(client, db_session, fresh, verb):
    holder = _grant_holder(db_session)
    requester = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    flag = make_flag(db_session, TAG, None, FeatureFlagStatus.ACTIVE, 10)
    protect(db_session, "production", approver_role="DEVELOPER")
    request = file_request(
        db_session, flag, "production", {"rollout_percentage": 20}, requester
    )
    body = {"comment": "no"} if verb == "reject" else None
    response = client.post(
        f"{REQUESTS}/{request.id}/{verb}", json=body, headers=auth(holder)
    )
    assert response.status_code == 403, response.text
    assert response.json() == {
        "detail": gate.approver_refusal_text("production", "DEVELOPER")
    }
    assert [r.status for r in requests_of(fresh, [flag.id])] == ["pending"]


def test_an_audit_log_read_grant_shows_who_requested(client, db_session):
    reader = make_user(db_session, UserRole.VIEWER, tag=TAG)
    plant(db_session, reader.id, ("audit_log", "read"), "grant-active", TAG)
    plain = make_user(db_session, UserRole.VIEWER, tag=TAG)
    requester = make_user(db_session, UserRole.DEVELOPER, tag=TAG)
    flag = make_flag(db_session, TAG, None, FeatureFlagStatus.ACTIVE, 10)
    protect(db_session, "production")
    request = file_request(
        db_session, flag, "production", {"rollout_percentage": 20}, requester
    )
    seen = {}
    for name, user in (("reader", reader), ("plain", plain)):
        body = client.get(f"{REQUESTS}/{request.id}", headers=auth(user)).json()
        seen[name] = (body["requested_by"], body["requested_by_email"])
    assert seen == {
        "reader": (str(requester.id), requester.email),
        "plain": (None, None),
    }
