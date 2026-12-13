"""Traffic coverage in the split URL routes (#1932).

A crawler never reaches ``/tracking/assign``: the assign route answers it from
its own branch, with the variant a new visitor would get and nothing recorded.
That branch checks the experiment's traffic coverage itself, so a crawler
outside it is served the control page, as a person outside it is, and keeps the
``bot`` reason. A person outside it gets the reason ``coverage``, which the
reference integration reports as not enrolled. The check sits in the route, not in
``split_url_service.new_visitor_variant``, which the preview shares: the
preview checks no rule, coverage included. At weights 0/100 every new visitor
the weights choose is sent to the treatment, so the control can only come from
coverage. The expected side of each id comes from an oracle written with
``hashlib`` (``backend/tests/unit/services/test_coverage_draw.py``'s
description), never from the function under test.
"""

from __future__ import annotations

import hashlib
import struct
from typing import Dict

import pytest

from modules.backend.app.api.v1.endpoints.split_url_routing import REASONS
from modules.backend.tests.integration.split_url.controlvar_split_url import SplitUrl
from modules.backend.tests.integration.split_url.test_split_url_assign_e2e import (
    exposures,
    rows,
    visit,
)
from modules.backend.tests.integration.split_url.transport import client_transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

KEY = "split-coverage"
IDS = [f"split-coverage-{i}" for i in range(200)]
CRAWLER = "Mozilla/5.0 (compatible; Googlebot/2.1)"
EVERYONE_TO_THE_VARIANT = {"Control": 0.0, "Treatment": 1.0}


def oracle_in(user_id: str, key: str, percentage: int) -> bool:
    digest = hashlib.md5(
        f"{user_id}:{key}:coverage".encode("utf-8"), usedforsecurity=False
    ).digest()
    return struct.unpack_from("<I", digest)[0] * 100 // 4294967296 < percentage


def _covered(db_session, split_experiment, percentage: int):
    experiment = split_experiment(
        KEY,
        optimization_type="thompson_sampling",
        bandit_weights=EVERYONE_TO_THE_VARIANT,
    )
    experiment.coverage_percentage = percentage
    db_session.commit()
    db_session.refresh(experiment)
    return experiment


def _preview(client, experiment, user_id: str) -> Dict:
    response = client.get(
        f"/api/v1/experiments/{experiment.id}/split-url/preview",
        params={"user_id": user_id},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.regression
@pytest.mark.parametrize("percentage", [10, 37, 100])
def test_a_crawler_outside_coverage_is_served_the_control_and_recorded_nowhere(
    admin_client, split_experiment, db_session, percentage
):
    experiment = _covered(db_session, split_experiment, percentage)
    inside = [u for u in IDS if percentage >= 100 or oracle_in(u, KEY, percentage)]
    outside = [u for u in IDS if u not in inside]
    print(f"{percentage}%: {len(inside)} of {len(IDS)} inside (the oracle's)")
    if percentage < 100:
        assert inside and outside

    answers = {u: visit(admin_client, u, key=KEY, user_agent=CRAWLER) for u in IDS}

    for user_id in outside:
        answer = answers[user_id]
        assert (answer["action"], answer["variant_name"]) == ("serve", "Control")
        assert (answer["reason"], answer["assigned"]) == ("bot", False)
        assert answer["location"] is None
    for user_id in inside:
        answer = answers[user_id]
        assert (answer["action"], answer["variant_name"]) == ("redirect", "Treatment")
        assert (answer["reason"], answer["assigned"]) == ("bot", False)
    assert rows(db_session, experiment) == {}
    assert exposures(db_session, experiment) == 0


@pytest.mark.regression
def test_a_person_and_a_crawler_outside_coverage_both_get_the_control(
    admin_client, split_experiment, db_session
):
    """The same ids, as a person (``/tracking/assign``'s answer, reason
    ``coverage``) and as a crawler (reason ``bot``): served the control
    alike."""
    _covered(db_session, split_experiment, 10)
    outside = [u for u in IDS if not oracle_in(u, KEY, 10)][:20]
    for user_id in outside:
        crawler = visit(admin_client, user_id, key=KEY, user_agent=CRAWLER)
        person = visit(admin_client, user_id, key=KEY)
        assert (crawler["action"], crawler["variant_name"]) == ("serve", "Control")
        assert (person["action"], person["variant_name"]) == ("serve", "Control")
        assert (person["reason"], person["assigned"]) == ("coverage", False)


@pytest.mark.regression
def test_a_person_outside_coverage_is_reported_as_not_enrolled_by_the_integration(
    admin_client, split_experiment, db_session
):
    """``coverage`` is one of the route's reasons, and the reference
    integration, run against the route as a site runs it, serves a person
    outside coverage the page with ``X-Split-URL: not-enrolled``, as it does
    one the holdout keeps out; a person inside is sent to the variant."""
    _covered(db_session, split_experiment, 10)
    outside = [u for u in IDS if not oracle_in(u, KEY, 10)][:10]
    inside = [u for u in IDS if oracle_in(u, KEY, 10)][:3]
    split_url = SplitUrl("http://api", "key", http=client_transport(admin_client))

    assert "coverage" in REASONS
    for user_id in outside:
        answer = split_url.answer(
            "GET", "e.com", "/checkout", "", f"controlvar_uid={user_id}"
        )
        assert (answer.outcome, answer.status) == ("not-enrolled", None), user_id
        assert ("X-Split-URL", "not-enrolled") in answer.headers
    for user_id in inside:
        answer = split_url.answer(
            "GET", "e.com", "/checkout", "", f"controlvar_uid={user_id}"
        )
        assert (answer.outcome, answer.status) == ("redirected", 302), user_id


@pytest.mark.regression
def test_the_preview_ignores_coverage(admin_client, split_experiment, db_session):
    """At 10 the preview still answers the weights' choice for every id,
    outside coverage included, and records nothing: it checks no rule."""
    experiment = _covered(db_session, split_experiment, 10)
    outside = [u for u in IDS if not oracle_in(u, KEY, 10)]
    assert outside
    previewed = {_preview(admin_client, experiment, u)["variant_name"] for u in IDS}
    assert previewed == {"Treatment"}
    assert rows(db_session, experiment) == {}
    assert exposures(db_session, experiment) == 0
