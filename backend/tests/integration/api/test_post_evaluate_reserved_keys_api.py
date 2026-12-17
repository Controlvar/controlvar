"""POST evaluate answers for a flag keyed activate, deactivate or unarchive (#2413).

The status routes ``POST /api/v1/feature-flags/{flag_id}/activate``,
``/deactivate`` and ``/unarchive`` were registered before
``POST /evaluate/{flag_key}``, so they took ``POST /evaluate/activate`` and
the other two: a valid API key got 401 ``Not authenticated``. Now POST
evaluate answers these keys as it answers any other, with the body GET gives
for the same user, and the status routes still change a flag by its id.

Over the real routes and a real database, with real keys and
``deps.get_api_key`` not replaced. A developer, not a superuser, creates the
three flags through the API; they are removed afterwards, because flag keys
are unique.
"""

from __future__ import annotations

import pytest

from backend.app.api import deps
from backend.app.main import app
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.user import UserRole
from backend.tests.integration.api.route_helpers import (
    api_client,
    api_key,
    auth,
    local_sign_in,
    make_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

FLAGS = "/api/v1/feature-flags"
NAMES = ("activate", "deactivate", "unarchive")


@pytest.fixture(autouse=True)
def _real_keys():
    assert deps.get_api_key not in app.dependency_overrides


@pytest.fixture
def client(db_session, monkeypatch):
    local_sign_in(monkeypatch)
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="k2413")


@pytest.fixture
def flags(client, db_session, developer):
    """The three flags, on for everyone, created through the API by the
    developer; removed afterwards with what their evaluations recorded."""
    created = {}
    try:
        for name in NAMES:
            response = client.post(
                f"{FLAGS}/",
                json={
                    "key": name,
                    "name": f"Flag keyed {name}",
                    "is_active": True,
                    "rollout_percentage": 100,
                },
                headers=auth(developer),
            )
            assert response.status_code == 201, response.text
            created[name] = response.json()
        yield created
    finally:
        db_session.rollback()
        db_session.query(FeatureFlag).filter(FeatureFlag.key.in_(NAMES)).delete(
            synchronize_session=False
        )
        db_session.commit()


@pytest.mark.parametrize("name", NAMES)
def test_post_evaluate_answers_for_a_flag_keyed_like_a_status_route(
    client, developer, flags, name
):
    key = api_key(client, developer)
    posted = client.post(
        f"{FLAGS}/evaluate/{name}", json={"user_id": "u-2413"}, headers=key
    )
    assert posted.status_code == 200, posted.text
    assert posted.json()["key"] == name
    assert posted.json()["enabled"] is True
    got = client.get(
        f"{FLAGS}/evaluate/{name}", params={"user_id": "u-2413"}, headers=key
    )
    assert got.status_code == 200, got.text
    assert posted.json() == got.json()


def test_the_status_routes_still_change_a_flag_by_its_id(client, developer, flags):
    """Each verb on the flag keyed with its name: the status route takes the
    flag's id, and after deactivate, POST evaluate of that key answers that
    the flag is inactive."""
    key = api_key(client, developer)
    flag_id = flags["deactivate"]["id"]
    off = client.post(f"{FLAGS}/{flag_id}/deactivate", headers=auth(developer))
    assert off.status_code == 200, off.text
    assert (off.json()["key"], off.json()["status"]) == ("deactivate", "inactive")
    evaluated = client.post(
        f"{FLAGS}/evaluate/deactivate", json={"user_id": "u-2413"}, headers=key
    )
    assert evaluated.status_code == 200, evaluated.text
    assert (evaluated.json()["enabled"], evaluated.json()["reason"]) == (
        False,
        "inactive",
    )

    flag_id = flags["activate"]["id"]
    off = client.post(f"{FLAGS}/{flag_id}/deactivate", headers=auth(developer))
    assert off.json()["status"] == "inactive", off.text
    on = client.post(f"{FLAGS}/{flag_id}/activate", headers=auth(developer))
    assert on.status_code == 200, on.text
    assert (on.json()["key"], on.json()["status"]) == ("activate", "active")

    flag_id = flags["unarchive"]["id"]
    kept = client.post(f"{FLAGS}/{flag_id}/unarchive", headers=auth(developer))
    assert kept.status_code == 200, kept.text
    assert (kept.json()["key"], kept.json()["status"]) == ("unarchive", "active")
