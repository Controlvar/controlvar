"""POST evaluate takes a flag keyed activate, deactivate or unarchive (#2413).

``POST /api/v1/feature-flags/{flag_id}/activate``, ``/deactivate`` and
``/unarchive`` were registered before ``POST /evaluate/{flag_key}``, and the
router takes the first route that matches, so ``POST /evaluate/activate`` went
to the activate route with ``flag_id`` ``evaluate``: a valid API key got 401
``Not authenticated``. The three status routes now come after the evaluate
routes.

Which route answers is told by its dependencies, replaced here, so no database
is needed: the API key check (the evaluate routes) answers 418, the signed-in
user check (the status routes) answers 419. The status routes still take a
flag id followed by their verb. The replacements are saved and restored, so a
failure here leaves no override behind for the next test.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.api import deps
from backend.app.main import app

pytestmark = [pytest.mark.unit, pytest.mark.regression]

FLAGS = "/api/v1/feature-flags"
FLAG_ID = "00000000-0000-4000-8000-000000000001"
EVALUATED = 418
SIGNED_IN_ROUTE = 419


def _evaluate_route_ran():
    raise HTTPException(status_code=EVALUATED, detail="the evaluate route")


def _signed_in_route_ran():
    raise HTTPException(status_code=SIGNED_IN_ROUTE, detail="a signed-in route")


def _no_database():
    yield None


@pytest.fixture
def client():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[deps.get_api_key] = _evaluate_route_ran
    app.dependency_overrides[deps.get_current_active_user] = _signed_in_route_ran
    app.dependency_overrides[deps.get_db] = _no_database
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


@pytest.mark.parametrize(
    "flag_key",
    [
        "activate",
        "deactivate",
        "unarchive",
        "%61ctivate",
        # Controls: keys no route of that shape ever took.
        "toggle",
        "my-flag",
    ],
)
def test_post_evaluate_takes_every_flag_key(client, flag_key):
    response = client.post(
        f"{FLAGS}/evaluate/{flag_key}",
        json={"user_id": "u-1"},
        headers={"X-API-Key": "a-key"},
    )
    assert response.status_code == EVALUATED, response.text


@pytest.mark.parametrize("verb", ["activate", "deactivate", "unarchive"])
def test_the_status_routes_still_take_a_flag_id(client, verb):
    response = client.post(f"{FLAGS}/{FLAG_ID}/{verb}")
    assert response.status_code == SIGNED_IN_ROUTE, response.text
