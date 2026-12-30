"""Writing an experiment's decision criteria (#2598), through the API against
a real database, with the column read back with SQL.

``decision_criteria`` is set by ``POST /api/v1/experiments/`` and by a draft's
``PUT /api/v1/experiments/{experiment_id}``, and copied by
``POST /api/v1/experiments/{experiment_id}/clone``; nothing else writes it.
The results decide from it (``backend/app/services/decision.py``):

* left out, or null, on a create: SQL NULL, and the response's
  ``decision_criteria`` is null;
* a key left out is stored with its default (no target, 7 days), the
  defaults ``GET /api/v1/experiments/decision-defaults`` serves, so the stored
  object always holds both keys;
* refused with 422, nothing stored: booleans, NaN and the infinities (sent as
  raw JSON), a target of 0 or below, a negative runtime, unknown keys, a
  relative target above 10, an absolute one above 1 when the lead metric is a
  conversion metric, and criteria on a bandit, in either order (criteria sent
  to a bandit, a bandit sent to an experiment with criteria);
* a lead metric of a kind the criteria cannot be read with (#2599: neither a
  share of users, a proportion or retention, nor a mean) is refused with the
  same 422 at ``decision_criteria`` on a create and on a draft's ``PUT``
  (``DECISION_CRITERIA_LEAD_NOT_DECIDED``), and nothing is stored;
* fixed once the experiment leaves draft, on presence, for every role;
* ``null`` on a draft's ``PUT`` removes them (SQL NULL);
* a ``PUT`` that sends them clears the cached results, so the next read is
  decided from the new criteria;
* a clone copies them, never the recorded decision, and takes no body, so
  it cannot change ``optimization_type`` beside them.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api.v1.endpoints.experiments import (
    DECISION_CRITERIA_FOR_THE_LEAD,
    DECISION_CRITERIA_LEAD_NOT_DECIDED,
    DECISION_CRITERIA_ON_BANDIT,
)
from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.user import UserRole
from backend.app.services import metric_kinds
from backend.tests.integration.api.route_helpers import (
    SCHEMA,
    api_client,
    auth,
    create_experiment,
    fake_results_cache,
    local_sign_in,
    make_user,
    start,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
DEFAULTS = {"target_effect": None, "min_runtime_days": 7}
CRITERIA = {
    "target_effect": {"kind": "relative", "value": 0.05},
    "min_runtime_days": 14,
}

NOT_DRAFT = [
    ExperimentStatus.ACTIVE,
    ExperimentStatus.PAUSED,
    ExperimentStatus.COMPLETED,
    ExperimentStatus.ARCHIVED,
]
STATUS_IDS = [s.value for s in NOT_DRAFT]
FIELD_REFUSED = "Cannot update {} for experiments in {} status"
NOT_DRAFT_REFUSED = "Cannot update experiments in {} status"

#: Each refused value, sent as raw JSON (Python's ``json`` writes NaN and
#: Infinity), and the type and place of its 422 inside ``decision_criteria``.
REFUSED = {
    "runtime-true": (
        '{"min_runtime_days": true}',
        ("int_type", ["min_runtime_days"]),
    ),
    "runtime-float": (
        '{"min_runtime_days": 7.0}',
        ("int_type", ["min_runtime_days"]),
    ),
    "runtime-negative": (
        '{"min_runtime_days": -1}',
        ("greater_than_equal", ["min_runtime_days"]),
    ),
    "runtime-over-365": (
        '{"min_runtime_days": 366}',
        ("less_than_equal", ["min_runtime_days"]),
    ),
    "value-true": (
        '{"target_effect": {"kind": "relative", "value": true}}',
        ("float_type", ["target_effect", "value"]),
    ),
    "value-string": (
        '{"target_effect": {"kind": "relative", "value": "0.05"}}',
        ("float_type", ["target_effect", "value"]),
    ),
    "value-nan": (
        '{"target_effect": {"kind": "relative", "value": NaN}}',
        ("finite_number", ["target_effect", "value"]),
    ),
    "value-infinity": (
        '{"target_effect": {"kind": "absolute", "value": Infinity}}',
        ("finite_number", ["target_effect", "value"]),
    ),
    "value-minus-infinity": (
        '{"target_effect": {"kind": "absolute", "value": -Infinity}}',
        ("finite_number", ["target_effect", "value"]),
    ),
    "value-zero": (
        '{"target_effect": {"kind": "relative", "value": 0}}',
        ("greater_than", ["target_effect", "value"]),
    ),
    "value-negative": (
        '{"target_effect": {"kind": "absolute", "value": -0.02}}',
        ("greater_than", ["target_effect", "value"]),
    ),
    "relative-over-10": (
        '{"target_effect": {"kind": "relative", "value": 10.5}}',
        ("less_than_equal", ["target_effect", "value"]),
    ),
    "absolute-over-1e9": (
        '{"target_effect": {"kind": "absolute", "value": 2e9}}',
        ("less_than_equal", ["target_effect", "value"]),
    ),
    "unknown-key": (
        '{"min_runtime_days": 7, "target": 0.05}',
        ("extra_forbidden", ["target"]),
    ),
    "unknown-target-key": (
        '{"target_effect": {"kind": "relative", "value": 0.05, "side": "up"}}',
        ("extra_forbidden", ["target_effect", "side"]),
    ),
    "unknown-kind": (
        '{"target_effect": {"kind": "percent", "value": 5}}',
        ("literal_error", ["target_effect", "kind"]),
    ),
    "not-an-object": ("true", ("model_attributes_type", [])),
}


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="dc2598dev")


@pytest.fixture
def superuser(db_session):
    return make_user(db_session, UserRole.ADMIN, superuser=True, tag="dc2598su")


@pytest.fixture
def viewer(db_session):
    return make_user(db_session, UserRole.VIEWER, tag="dc2598view")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _row(test_db, experiment_id: str) -> Dict[str, Any]:
    """The columns a write could change, with SQL: whether the criteria are
    SQL NULL, and their JSON text."""
    with test_db.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT decision_criteria IS NULL AS sql_null, "
                    "decision_criteria::text AS criteria_text, "
                    "decision_record IS NULL AS record_null, "
                    "optimization_type, name, updated_at "
                    f"FROM {SCHEMA}.experiments WHERE id = :id"
                ),
                {"id": experiment_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _stored(test_db, experiment_id: str) -> Optional[Dict[str, Any]]:
    row = _row(test_db, experiment_id)
    return None if row["sql_null"] else json.loads(row["criteria_text"])


def _count(test_db, name: str) -> int:
    with test_db.connect() as conn:
        return conn.execute(
            text(f"SELECT count(*) FROM {SCHEMA}.experiments WHERE name = :name"),
            {"name": name},
        ).scalar_one()


def _set_status(test_db, experiment_id: str, status: ExperimentStatus) -> None:
    session = sessionmaker(bind=test_db, expire_on_commit=False)()
    try:
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        row = session.get(Experiment, uuid.UUID(experiment_id))
        row.status = status
        session.commit()
    finally:
        session.close()


def _body(
    suffix: str, metric_type: str = "conversion", **fields: Any
) -> Dict[str, Any]:
    return {
        "name": f"Criteria {suffix}",
        "key": f"criteria-{suffix}",
        "experiment_type": "a_b",
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [
            {
                "name": "Lead",
                "event_name": f"lead_{suffix}",
                "metric_type": metric_type,
                "is_primary": True,
            }
        ],
        **fields,
    }


def _raw_post(client, user, body: Dict[str, Any], criteria_json: str):
    """POST a create whose ``decision_criteria`` is *criteria_json* verbatim."""
    rest = json.dumps(body)
    content = rest[:-1] + f', "decision_criteria": {criteria_json}}}'
    return client.post(
        f"{EXPERIMENTS}/",
        content=content,
        headers={**auth(user), "Content-Type": "application/json"},
    )


def _raw_put(client, user, experiment_id: str, criteria_json: str):
    return client.put(
        f"{EXPERIMENTS}/{experiment_id}",
        content=f'{{"decision_criteria": {criteria_json}}}',
        headers={**auth(user), "Content-Type": "application/json"},
    )


def _put(client, user, experiment_id: str, body: Dict[str, Any]):
    return client.put(f"{EXPERIMENTS}/{experiment_id}", json=body, headers=auth(user))


def _errors(response) -> List[tuple]:
    assert response.status_code == 422, response.text
    return [(e["type"], e["loc"]) for e in response.json()["detail"]]


def _refusal(response, loc: List[Any], message: str) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == [
        {"loc": ["body", *loc], "msg": message, "type": "value_error"}
    ]


def _decision(client, user, experiment_id: str, use_cache: bool = True):
    response = client.get(
        f"/api/v1/results/{experiment_id}",
        params={} if use_cache else {"use_cache": "false"},
        headers=auth(user),
    )
    assert response.status_code == 200, response.text
    return response.json()["summary"]["decision"]


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_create_without_criteria_stores_sql_null(client, developer, test_db):
    created = create_experiment(client, developer)
    sent_null = create_experiment(client, developer, decision_criteria=None)

    for experiment in (created, sent_null):
        assert experiment["decision_criteria"] is None
        row = _row(test_db, experiment["id"])
        assert row["sql_null"] is True, row
        assert row["record_null"] is True, row
        assert _decision(client, developer, experiment["id"], use_cache=False) is None


@pytest.mark.regression
@pytest.mark.parametrize(
    "sent, stored",
    [
        ({}, DEFAULTS),
        ({"min_runtime_days": 0}, {"target_effect": None, "min_runtime_days": 0}),
        (
            {"target_effect": {"kind": "absolute", "value": 0.02}},
            {
                "target_effect": {"kind": "absolute", "value": 0.02},
                "min_runtime_days": 7,
            },
        ),
        (
            {"target_effect": {"kind": "relative", "value": 1}},
            {
                "target_effect": {"kind": "relative", "value": 1.0},
                "min_runtime_days": 7,
            },
        ),
        (CRITERIA, CRITERIA),
    ],
    ids=["empty", "runtime-only", "target-only", "whole-number", "both"],
)
def test_a_create_stores_both_keys_and_answers_them(
    client, developer, test_db, sent, stored
):
    """A key left out is stored with its default, so the stored object is the
    whole of it; the response echoes it, and the results decide from it."""
    created = create_experiment(client, developer, decision_criteria=sent)

    assert created["decision_criteria"] == stored
    assert _stored(test_db, created["id"]) == stored
    decision = _decision(client, developer, created["id"], use_cache=False)
    assert decision["criteria"] == stored
    assert decision["verdict"] == "CONTINUE_TESTING"


@pytest.mark.regression
def test_the_defaults_route_serves_what_an_empty_object_stores(
    client, developer, viewer, test_db
):
    for user in (developer, viewer):
        response = client.get(f"{EXPERIMENTS}/decision-defaults", headers=auth(user))
        assert response.status_code == 200, response.text
        assert response.json() == DEFAULTS
    created = create_experiment(client, developer, decision_criteria={})
    assert _stored(test_db, created["id"]) == DEFAULTS

    anonymous = client.get(f"{EXPERIMENTS}/decision-defaults")
    assert anonymous.status_code == 401, anonymous.text


@pytest.mark.regression
@pytest.mark.parametrize("case", sorted(REFUSED), ids=sorted(REFUSED))
def test_a_create_with_a_refused_value_answers_422_and_stores_nothing(
    client, developer, test_db, case
):
    criteria_json, (error_type, loc) = REFUSED[case]
    suffix = uuid.uuid4().hex[:8]
    body = _body(suffix)

    response = _raw_post(client, developer, body, criteria_json)

    assert _errors(response) == [(error_type, ["body", "decision_criteria", *loc])]
    assert _count(test_db, body["name"]) == 0


@pytest.mark.regression
def test_an_absolute_target_above_1_is_refused_for_a_conversion_lead_only(
    client, developer, test_db
):
    """The bound depends on the lead metric: a conversion metric's absolute
    target is a share of users. What is stored is what the results read."""
    criteria = {"target_effect": {"kind": "absolute", "value": 1.5}}
    conversion = _body(uuid.uuid4().hex[:8], decision_criteria=criteria)
    refused = client.post(f"{EXPERIMENTS}/", json=conversion, headers=auth(developer))
    _refusal(refused, ["decision_criteria"], DECISION_CRITERIA_FOR_THE_LEAD)
    assert _count(test_db, conversion["name"]) == 0

    at_one = create_experiment(
        client,
        developer,
        decision_criteria={"target_effect": {"kind": "absolute", "value": 1}},
    )
    assert at_one["decision_criteria"]["target_effect"]["value"] == 1.0

    revenue = client.post(
        f"{EXPERIMENTS}/",
        json=_body(uuid.uuid4().hex[:8], "revenue", decision_criteria=criteria),
        headers=auth(developer),
    )
    assert revenue.status_code == 201, revenue.text
    stored = _stored(test_db, revenue.json()["id"])
    assert stored == {**DEFAULTS, **criteria}
    for experiment_id in (at_one["id"], revenue.json()["id"]):
        decision = _decision(client, developer, experiment_id, use_cache=False)
        assert decision["criteria"] == _stored(test_db, experiment_id)


# ---------------------------------------------------------------------------
# A bandit has no criteria, in either order (and a clone cannot make one)
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("bandit", ["thompson_sampling", "ucb1", "epsilon_greedy"])
def test_a_bandit_cannot_be_created_with_criteria(client, developer, test_db, bandit):
    body = _body(uuid.uuid4().hex[:8], optimization_type=bandit, decision_criteria={})

    response = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))

    _refusal(response, ["decision_criteria"], DECISION_CRITERIA_ON_BANDIT)
    assert _count(test_db, body["name"]) == 0
    without = create_experiment(client, developer, optimization_type=bandit)
    assert _row(test_db, without["id"])["sql_null"] is True


@pytest.mark.regression
def test_criteria_sent_to_a_draft_bandit_are_refused(client, developer, test_db):
    bandit = create_experiment(client, developer, optimization_type="ucb1")
    before = _row(test_db, bandit["id"])

    response = _put(client, developer, bandit["id"], {"decision_criteria": CRITERIA})

    _refusal(response, ["decision_criteria"], DECISION_CRITERIA_ON_BANDIT)
    assert _row(test_db, bandit["id"]) == before

    both = _put(
        client,
        developer,
        bandit["id"],
        {"optimization_type": "thompson_sampling", "decision_criteria": {}},
    )
    _refusal(both, ["decision_criteria"], DECISION_CRITERIA_ON_BANDIT)
    assert _row(test_db, bandit["id"]) == before


@pytest.mark.regression
def test_a_draft_with_criteria_cannot_be_made_a_bandit(client, developer, test_db):
    created = create_experiment(client, developer, decision_criteria=CRITERIA)
    before = _row(test_db, created["id"])

    response = _put(client, developer, created["id"], {"optimization_type": "ucb1"})

    _refusal(response, ["optimization_type"], DECISION_CRITERIA_ON_BANDIT)
    assert _row(test_db, created["id"]) == before
    assert before["optimization_type"] == "fixed"


@pytest.mark.regression
def test_a_bandit_sent_with_null_criteria_is_a_bandit_without_them(
    client, developer, test_db
):
    """The rule reads the experiment as it would be stored."""
    created = create_experiment(client, developer, decision_criteria=CRITERIA)

    response = _put(
        client,
        developer,
        created["id"],
        {"optimization_type": "ucb1", "decision_criteria": None},
    )

    assert response.status_code == 200, response.text
    assert response.json()["decision_criteria"] is None
    row = _row(test_db, created["id"])
    assert (row["sql_null"], row["optimization_type"]) == (True, "ucb1")


@pytest.mark.regression
def test_a_clone_takes_no_body_so_it_copies_the_allocation_with_the_criteria(
    client, developer, test_db
):
    """The third way to a bandit with criteria would be a clone that changes
    the allocation while it copies the criteria. The route has no body: what
    a client sends is not read, and the copy has the source's pair."""
    source = create_experiment(client, developer, decision_criteria=CRITERIA)

    cloned = client.post(
        f"{EXPERIMENTS}/{source['id']}/clone",
        json={"optimization_type": "ucb1", "decision_criteria": None},
        headers=auth(developer),
    )

    assert cloned.status_code == 201, cloned.text
    copy = cloned.json()
    assert (copy["optimization_type"], copy["decision_criteria"]) == ("fixed", CRITERIA)
    row = _row(test_db, copy["id"])
    assert (row["optimization_type"], _stored(test_db, copy["id"])) == (
        "fixed",
        CRITERIA,
    )


# ---------------------------------------------------------------------------
# A draft's PUT
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_draft_put_sets_changes_and_clears_the_criteria(client, developer, test_db):
    created = create_experiment(client, developer)
    url_id = created["id"]

    set_ = _put(
        client, developer, url_id, {"decision_criteria": {"min_runtime_days": 3}}
    )
    assert set_.status_code == 200, set_.text
    assert set_.json()["decision_criteria"] == {
        "target_effect": None,
        "min_runtime_days": 3,
    }

    changed = _put(client, developer, url_id, {"decision_criteria": CRITERIA})
    assert changed.status_code == 200, changed.text
    assert _stored(test_db, url_id) == CRITERIA

    renamed = _put(
        client, developer, url_id, {"name": f"Renamed {uuid.uuid4().hex[:6]}"}
    )
    assert renamed.status_code == 200, renamed.text
    assert _stored(test_db, url_id) == CRITERIA, "left out: not changed"

    cleared = _put(client, developer, url_id, {"decision_criteria": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["decision_criteria"] is None
    assert _row(test_db, url_id)["sql_null"] is True
    assert _decision(client, developer, url_id, use_cache=False) is None


@pytest.mark.regression
@pytest.mark.parametrize("case", sorted(REFUSED), ids=sorted(REFUSED))
def test_a_draft_put_with_a_refused_value_answers_422_and_changes_nothing(
    client, developer, test_db, case
):
    criteria_json, (error_type, loc) = REFUSED[case]
    created = create_experiment(client, developer, decision_criteria=CRITERIA)
    before = _row(test_db, created["id"])

    response = _raw_put(client, developer, created["id"], criteria_json)

    assert _errors(response) == [(error_type, ["body", "decision_criteria", *loc])]
    assert _row(test_db, created["id"]) == before


@pytest.mark.regression
def test_new_metrics_whose_lead_the_stored_criteria_cannot_judge_are_refused(
    client, developer, test_db
):
    """A draft whose revenue lead has an absolute target of 1.5 cannot be
    given a conversion lead without new criteria: the stored ones would not
    be readable. With criteria sent beside the metrics, those are judged."""
    criteria = {
        "target_effect": {"kind": "absolute", "value": 1.5},
        "min_runtime_days": 7,
    }
    created = client.post(
        f"{EXPERIMENTS}/",
        json=_body(uuid.uuid4().hex[:8], "revenue", decision_criteria=criteria),
        headers=auth(developer),
    )
    assert created.status_code == 201, created.text
    experiment_id = created.json()["id"]
    before = _row(test_db, experiment_id)
    conversion = [
        {
            "name": "Signup",
            "event_name": "signup",
            "metric_type": "conversion",
            "is_primary": True,
        }
    ]

    refused = _put(client, developer, experiment_id, {"metrics": conversion})

    _refusal(refused, ["decision_criteria"], DECISION_CRITERIA_FOR_THE_LEAD)
    assert _row(test_db, experiment_id) == before
    fetched = client.get(f"{EXPERIMENTS}/{experiment_id}", headers=auth(developer))
    assert [m["metric_type"] for m in fetched.json()["metrics"]] == ["revenue"]

    with_new = _put(
        client,
        developer,
        experiment_id,
        {
            "metrics": conversion,
            "decision_criteria": {"target_effect": {"kind": "absolute", "value": 0.02}},
        },
    )
    assert with_new.status_code == 200, with_new.text
    assert _stored(test_db, experiment_id)["target_effect"]["value"] == 0.02


# ---------------------------------------------------------------------------
# A lead metric of a kind the criteria cannot be read with (#2599)
# ---------------------------------------------------------------------------
#: A retention and a funnel lead are read as a share of users and a ratio lead
#: in its own unit (#2599), so none of them is here.
NOT_ANALYSED = ("mystery",)


def _leads_read_as(monkeypatch, name: str, *event_names: str) -> None:
    """Read each metric whose event is one of *event_names* as the type
    *name*, which no request or row can hold yet
    (``metric_kinds.stored_type_name``): a request's metric and a stored
    row alike."""
    original = metric_kinds.stored_type_name

    def stored(metric: Any) -> Any:
        if metric_kinds._field(metric, "event_name") in event_names:
            return name
        return original(metric)

    monkeypatch.setattr(metric_kinds, "stored_type_name", stored)


@pytest.mark.regression
@pytest.mark.parametrize("name", NOT_ANALYSED)
def test_a_lead_of_a_kind_not_analysed_is_refused_alike_on_a_create_and_a_put(
    client, developer, test_db, monkeypatch, name
):
    """The criteria are read with the lead as a share of users or a mean; a
    lead of any other kind cannot be read, so a create and a draft's PUT
    answer the same 422, the criteria's own refusal at
    ``decision_criteria`` (never the results' sentence about what a view
    analyses), and store nothing. The PUT judged it inside the update's
    catch-all, which answered 500."""
    draft = create_experiment(client, developer)
    before = _row(test_db, draft["id"])
    body = _body(uuid.uuid4().hex[:8], decision_criteria=CRITERIA)
    _leads_read_as(
        monkeypatch,
        name,
        draft["metrics"][0]["event_name"],
        body["metrics"][0]["event_name"],
    )

    put = _put(client, developer, draft["id"], {"decision_criteria": CRITERIA})
    created = client.post(f"{EXPERIMENTS}/", json=body, headers=auth(developer))

    expected = {
        "detail": [
            {
                "loc": ["body", "decision_criteria"],
                "msg": DECISION_CRITERIA_LEAD_NOT_DECIDED,
                "type": "value_error",
            }
        ]
    }
    for response in (put, created):
        assert response.status_code == 422, response.text
        assert response.json() == expected
    assert _row(test_db, draft["id"]) == before
    assert _count(test_db, body["name"]) == 0


# ---------------------------------------------------------------------------
# Fixed after draft
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize(
    "sent", [CRITERIA, None, {}], ids=["stored", "null", "defaults"]
)
@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_a_superuser_cannot_change_the_criteria_once_out_of_draft(
    client, superuser, test_db, status, sent
):
    """On presence: the stored value sent back, and null, are refused too."""
    created = create_experiment(client, superuser, decision_criteria=CRITERIA)
    _set_status(test_db, created["id"], status)
    before = _row(test_db, created["id"])

    response = _put(client, superuser, created["id"], {"decision_criteria": sent})

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == FIELD_REFUSED.format(
        "decision_criteria", status.value
    )
    assert _row(test_db, created["id"]) == before


@pytest.mark.parametrize("status", NOT_DRAFT, ids=STATUS_IDS)
def test_a_developer_meets_the_refusal_of_every_change_outside_draft_first(
    client, developer, test_db, status
):
    created = create_experiment(client, developer, decision_criteria=CRITERIA)
    _set_status(test_db, created["id"], status)
    before = _row(test_db, created["id"])

    response = _put(client, developer, created["id"], {"decision_criteria": None})

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == NOT_DRAFT_REFUSED.format(status.value)
    assert _row(test_db, created["id"]) == before


@pytest.mark.regression
def test_the_guard_order_for_a_body_with_a_fixed_field_and_criteria(
    client, superuser, test_db
):
    """Outside draft the 400 names the first fixed field in the route's order,
    and ``decision_criteria`` comes after ``optimization_type``; a value the
    schema refuses answers 422 before any state is read; on a draft the
    result is judged (422 for a bandit with criteria)."""
    created = create_experiment(client, superuser, decision_criteria=CRITERIA)
    start(client, created, superuser)
    before = _row(test_db, created["id"])

    both = _put(
        client,
        superuser,
        created["id"],
        {"optimization_type": "fixed", "decision_criteria": CRITERIA},
    )
    assert both.status_code == 400, both.text
    assert both.json()["detail"] == FIELD_REFUSED.format("optimization_type", "active")

    invalid = _raw_put(client, superuser, created["id"], '{"min_runtime_days": -1}')
    assert _errors(invalid) == [
        ("greater_than_equal", ["body", "decision_criteria", "min_runtime_days"])
    ]
    assert _row(test_db, created["id"]) == before

    draft = create_experiment(client, superuser, decision_criteria=CRITERIA)
    on_a_draft = _put(
        client,
        superuser,
        draft["id"],
        {"optimization_type": "ucb1", "decision_criteria": CRITERIA},
    )
    _refusal(on_a_draft, ["decision_criteria"], DECISION_CRITERIA_ON_BANDIT)


@pytest.mark.regression
def test_a_clone_of_a_running_experiment_copies_the_criteria_never_the_record(
    client, superuser, test_db
):
    source = create_experiment(client, superuser, decision_criteria=CRITERIA)
    start(client, source, superuser)
    with test_db.begin() as conn:
        conn.execute(
            text(
                f"UPDATE {SCHEMA}.experiments SET decision_record = "
                "CAST(:record AS jsonb) WHERE id = :id"
            ),
            {"record": json.dumps({"choice": "keep_control"}), "id": source["id"]},
        )

    cloned = client.post(f"{EXPERIMENTS}/{source['id']}/clone", headers=auth(superuser))

    assert cloned.status_code == 201, cloned.text
    copy = cloned.json()
    assert copy["status"] == "draft"
    assert copy["decision_criteria"] == CRITERIA
    row = _row(test_db, copy["id"])
    assert (_stored(test_db, copy["id"]), row["record_null"]) == (CRITERIA, True)
    changed = _put(client, superuser, copy["id"], {"decision_criteria": None})
    assert changed.status_code == 200, changed.text
    assert _stored(test_db, source["id"]) == CRITERIA


# ---------------------------------------------------------------------------
# A PUT that sends the criteria clears the cached results
# ---------------------------------------------------------------------------
class _AsyncView:
    """The results cache's async client, over the same ``FakeRedis`` as its
    sync one, so ``clear_cached_results`` clears what the route cached."""

    def __init__(self, fake) -> None:
        self.fake = fake

    async def scan_iter(self, match: str = "*", **_: Any):
        for key in self.fake.keys(match):
            yield key

    async def delete(self, *keys: str) -> int:
        return self.fake.delete(*keys)

    async def aclose(self) -> None:
        return None


@pytest.mark.regression
def test_a_put_that_sends_the_criteria_clears_the_cached_results(
    client, developer, monkeypatch
):
    """A draft's results are kept 24 hours. Without the clear, the next read
    would answer the decision made from the old criteria."""
    from backend.app.api.v1.endpoints import results as results_endpoints

    redis = fake_results_cache(monkeypatch)
    monkeypatch.setattr(
        results_endpoints, "_async_cache_client", lambda: _AsyncView(redis)
    )
    created = create_experiment(client, developer, decision_criteria=CRITERIA)
    prefix = f"results:{created['id']}:"

    assert _decision(client, developer, created["id"])["criteria"] == CRITERIA
    assert [ttl for key, ttl in redis.sets if key.startswith(prefix)] == [86400]

    new = {"target_effect": None, "min_runtime_days": 0}
    changed = _put(client, developer, created["id"], {"decision_criteria": new})
    assert changed.status_code == 200, changed.text
    assert _decision(client, developer, created["id"])["criteria"] == new

    cleared = _put(client, developer, created["id"], {"decision_criteria": None})
    assert cleared.status_code == 200, cleared.text
    assert _decision(client, developer, created["id"]) is None
