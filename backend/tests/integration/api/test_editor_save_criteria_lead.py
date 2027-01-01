"""The visual editor's design save and the decision criteria's lead (#2599).

``PATCH /api/v1/visual-editor/sessions/current/experiment`` can send the
metrics, and goes through ``_apply_experiment_update``, which judges the
stored decision criteria with the lead the save would leave
(``_refuse_criteria_update``, then ``_criteria_problem``). A lead the criteria
cannot be read with is refused with the criteria's own 422 at
``decision_criteria``, never a 500, and nothing is written; the same save
with a lead they can read is taken.

No request of this version can send a metric of a kind the criteria refuse
(the request's types are the five labels, retention and a funnel, each a
share, and a ratio, read in its own unit, #2599), so the classification is
made to refuse the lead, as it refuses a kind of a later version read from a
stored row.
"""

from __future__ import annotations

import uuid

import pytest

from backend.app.api.v1.endpoints import experiments as route
from backend.app.services.metric_kinds import MetricKindRefused
from backend.tests.integration.api.route_helpers import auth
from backend.tests.integration.api.test_metric_library_api import (
    DASHBOARD,
    EXPERIMENTS,
    SHOP,
    _editor_token,
    _experiment_body,
    _remove_what_the_tests_made,
    _sign_in,
    client,
    developer,
    suffix,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EDITOR_SAVE = "/api/v1/visual-editor/sessions/current/experiment"


@pytest.mark.regression
def test_the_editor_save_answers_422_for_a_lead_the_criteria_cannot_read(
    client, developer, suffix, monkeypatch
):
    page = {"match": "prefix", "url": f"{SHOP}/"}
    lead = {"name": "Signup", "event_name": "signup", "is_primary": True}
    body = _experiment_body(suffix, lead)
    body["visual_config"] = {"version": 1, "editor_url": f"{SHOP}/", "pages": [page]}
    body["decision_criteria"] = {"min_runtime_days": 7}
    created = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))
    assert created.status_code == 201, created.text
    experiment = created.json()
    token = _editor_token(client, developer, experiment["id"])
    editor = {"Authorization": f"Bearer {token}", "Origin": DASHBOARD}
    url = f"{EXPERIMENTS}/{experiment['id']}"
    before = client.get(url, headers=auth(developer)).json()
    changed = {**lead, "event_name": f"signup_{uuid.uuid4().hex[:6]}"}

    def as_a_later_kind(metric):
        raise MetricKindRefused("mystery")

    original = route.analysed_as_share
    monkeypatch.setattr(route, "analysed_as_share", as_a_later_kind)
    refused = client.patch(
        EDITOR_SAVE,
        json={"design_etag": before["design_etag"], "metrics": [changed]},
        headers=editor,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == [
        {
            "loc": ["body", "decision_criteria"],
            "msg": route.DECISION_CRITERIA_LEAD_NOT_DECIDED,
            "type": "value_error",
        }
    ]
    assert client.get(url, headers=auth(developer)).json() == before

    monkeypatch.setattr(route, "analysed_as_share", original)
    taken = client.patch(
        EDITOR_SAVE,
        json={"design_etag": before["design_etag"], "metrics": [changed]},
        headers=editor,
    )
    assert taken.status_code == 200, taken.text
    after = client.get(url, headers=auth(developer)).json()
    assert [m["event_name"] for m in after["metrics"]] == [changed["event_name"]]


#: What a visual draft holds before the editor saves a delay on its lead, and
#: where and with what the save is refused (#2599): an absolute target and a
#: ROPE, which an earlier release meets with zero against zero, and a bandit,
#: which it would allocate by no conversion.
HELD = {
    "absolute target": (
        {
            "decision_criteria": {
                "target_effect": {"kind": "absolute", "value": 0.02},
                "min_runtime_days": 7,
            }
        },
        ["body", "decision_criteria"],
        "ABSOLUTE_TARGET_ON_NEW_SETTING",
    ),
    "rope": (
        {"bayesian_enabled": True, "bayesian_config": {"rope": [-0.01, 0.01]}},
        ["body", "bayesian_config"],
        "ROPE_ON_NEW_SETTING",
    ),
    "bandit": (
        {"optimization_type": "thompson_sampling"},
        ["body", "metrics", 0, "delay_hours"],
        "BANDIT_LEAD_WITH_WINDOWS",
    ),
}


@pytest.mark.regression
@pytest.mark.parametrize("held", list(HELD))
def test_the_editor_save_refuses_a_delay_on_a_lead_an_earlier_release_would_decide_from(
    client, developer, suffix, held
):
    """The visual editor's design save of a delay on the lead of a draft
    with an absolute target, a ROPE or a bandit answers that refusal's 422,
    the lead judged as the save would store it; nothing is written. Without
    the delay the same save is taken."""
    fields, loc, message = HELD[held]
    page = {"match": "prefix", "url": f"{SHOP}/"}
    lead = {"name": "Signup", "event_name": "signup", "is_primary": True}
    body = _experiment_body(suffix, lead)
    body["visual_config"] = {"version": 1, "editor_url": f"{SHOP}/", "pages": [page]}
    body.update(fields)
    created = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))
    assert created.status_code == 201, created.text
    experiment = created.json()
    token = _editor_token(client, developer, experiment["id"])
    editor = {"Authorization": f"Bearer {token}", "Origin": DASHBOARD}
    url = f"{EXPERIMENTS}/{experiment['id']}"
    before = client.get(url, headers=auth(developer)).json()
    refused = client.patch(
        EDITOR_SAVE,
        json={
            "design_etag": before["design_etag"],
            "metrics": [{**lead, "delay_hours": 24}],
        },
        headers=editor,
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == [
        {"loc": loc, "msg": getattr(route, message), "type": "value_error"}
    ]
    assert client.get(url, headers=auth(developer)).json() == before
    taken = client.patch(
        EDITOR_SAVE,
        json={
            "design_etag": before["design_etag"],
            "metrics": [{**lead, "event_name": "signed_up"}],
        },
        headers=editor,
    )
    assert taken.status_code == 200, taken.text
