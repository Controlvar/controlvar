"""An experiment's activation event through the experiments API (#2599).

``activation_event_name`` is sent on create and on a draft's ``PUT``, answered
on create, ``PUT``, ``GET``, the list and the clone, and recorded in the audit
log as a value. Left out of a ``PUT`` it is kept; null removes it. Refused
with 422, whichever of the two is sent last: with a bandit, and with a metric
that counts the same event. Once the experiment has left draft no request
changes it (400).
"""

from __future__ import annotations

import fnmatch
import json
import uuid
from typing import Any, Dict, Iterator, List, Optional

import pytest

from backend.app.api.v1.endpoints import results as results_module
from backend.app.core.config import settings
from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.audit_log import AuditLog
from backend.app.models.event import RESERVED_EVENT_NAME_PREFIX
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    Metric,
    Variant,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.regression,
]

BASE = "/api/v1/experiments"
FIELD = "activation_event_name"

PURCHASE = {
    "name": "Purchase",
    "event_name": "purchase",
    "metric_type": "conversion",
    "is_primary": True,
}
SIGNUP = {"name": "Signup", "event_name": "signup", "metric_type": "conversion"}
RATIO = {
    "name": "Per order",
    "event_name": "paid",
    "metric_type": "ratio",
    "definition": {
        "numerator": {"event_name": "paid", "value": "sum"},
        "denominator": {"event_name": "order", "value": "count"},
    },
}
FUNNEL = {
    "name": "Checkout",
    "event_name": "cart",
    "metric_type": "funnel",
    "definition": {"steps": ["cart", "address", "receipt"]},
}
DELAYED = {**SIGNUP, "delay_hours": 24}
#: (the metric beside Purchase, an event it counts)
COUNTED = [
    pytest.param(SIGNUP, "signup", id="conversion"),
    pytest.param(DELAYED, "signup", id="delayed conversion"),
    pytest.param(RATIO, "paid", id="ratio numerator"),
    pytest.param(RATIO, "order", id="ratio denominator"),
    pytest.param(FUNNEL, "cart", id="funnel first step"),
    pytest.param(FUNNEL, "address", id="funnel middle step"),
    pytest.param(FUNNEL, "receipt", id="funnel last step"),
]


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def made(db_session) -> Iterator[List]:
    """The ids of the experiments a test makes, removed afterwards."""
    ids: List = []
    yield ids
    db_session.rollback()
    for model in (AnalysisSnapshot, Metric, Variant):
        db_session.query(model).filter(model.experiment_id.in_(ids)).delete(
            synchronize_session=False
        )
    db_session.query(AuditLog).filter(AuditLog.entity_id.in_(ids)).delete(
        synchronize_session=False
    )
    db_session.query(Experiment).filter(Experiment.id.in_(ids)).delete(
        synchronize_session=False
    )
    db_session.commit()


def _body(metrics=(PURCHASE,), **fields) -> Dict[str, Any]:
    return {
        "name": f"activation {uuid.uuid4().hex[:8]}",
        "experiment_type": "a_b",
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": list(metrics),
        **fields,
    }


def _create(client, made, metrics=(PURCHASE,), **fields) -> Dict[str, Any]:
    response = client.post(f"{BASE}/", json=_body(metrics, **fields))
    assert response.status_code == 201, response.text
    made.append(uuid.UUID(response.json()["id"]))
    return response.json()


def _put(client, created, **body):
    return client.put(f"{BASE}/{created['id']}", json=body)


def _stored(db_session, created) -> Optional[str]:
    db_session.expire_all()
    return db_session.get(Experiment, uuid.UUID(created["id"])).activation_event_name


def _refusal(response) -> tuple:
    assert response.status_code == 422, response.text
    (entry,) = response.json()["detail"]
    return entry["loc"], entry["msg"]


def test_create_put_get_list_clone_and_audit_carry_it(admin_client, db_session, made):
    created = _create(admin_client, made, **{FIELD: "cart_view"})
    assert created[FIELD] == "cart_view"
    assert admin_client.get(f"{BASE}/{created['id']}").json()[FIELD] == "cart_view"
    listed = admin_client.get(f"{BASE}/", params={"search": created["name"]}).json()
    assert [i[FIELD] for i in listed["items"]] == ["cart_view"]

    clone = admin_client.post(f"{BASE}/{created['id']}/clone")
    assert clone.status_code in (200, 201), clone.text
    made.append(uuid.UUID(clone.json()["id"]))
    assert clone.json()[FIELD] == "cart_view"
    assert _stored(db_session, clone.json()) == "cart_view"

    # Left out, it is kept, also when the metrics are sent; null removes it.
    assert _put(admin_client, created, description="x").json()[FIELD] == "cart_view"
    kept = _put(admin_client, created, metrics=[PURCHASE, SIGNUP])
    assert kept.json()[FIELD] == "cart_view"
    assert _put(admin_client, created, **{FIELD: "page"}).json()[FIELD] == "page"
    assert _stored(db_session, created) == "page"
    cleared = _put(admin_client, created, **{FIELD: None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()[FIELD] is None
    assert _stored(db_session, created) is None

    changes = [
        (json.loads(e.old_value or "{}").get(FIELD), json.loads(e.new_value)[FIELD])
        for e in db_session.query(AuditLog)
        .filter(AuditLog.entity_id == uuid.UUID(created["id"]))
        .order_by(AuditLog.timestamp)
        if FIELD in json.loads(e.new_value or "{}")
    ]
    assert changes == [(None, "cart_view"), ("cart_view", "page"), ("page", None)]


def test_an_experiment_without_it_answers_null(admin_client, db_session, made):
    created = _create(admin_client, made)
    assert created[FIELD] is None
    assert _stored(db_session, created) is None


@pytest.mark.parametrize("value", ["", "x" * 101, 7, f"{RESERVED_EVENT_NAME_PREFIX}x"])
def test_a_value_that_no_event_can_carry_is_refused(admin_client, made, value):
    created = _create(admin_client, made)
    for response in (
        admin_client.post(f"{BASE}/", json=_body(**{FIELD: value})),
        _put(admin_client, created, **{FIELD: value}),
    ):
        loc, message = _refusal(response)
        assert loc == ["body", FIELD]
        if str(value).startswith(RESERVED_EVENT_NAME_PREFIX):
            assert message.startswith(f"{FIELD} must not start with the reserved")


@pytest.mark.parametrize("metric, event", COUNTED)
def test_an_event_a_metric_counts_is_refused_in_either_order(
    admin_client, db_session, made, metric, event
):
    def says(message):
        return f'the metric "{metric["name"]}" counts' in message

    metrics = [PURCHASE, metric]
    loc, message = _refusal(
        admin_client.post(f"{BASE}/", json=_body(metrics, **{FIELD: event}))
    )
    assert loc == ["body", FIELD] and says(message), (loc, message)

    # The metric is stored, then the event is sent: alone, and beside a save
    # that leaves the metric's definition out (it is kept).
    created = _create(admin_client, made, metrics)
    loc, message = _refusal(_put(admin_client, created, **{FIELD: event}))
    assert loc == ["body", FIELD] and says(message), (loc, message)
    without = [PURCHASE, {k: v for k, v in metric.items() if k != "definition"}]
    loc, message = _refusal(
        _put(admin_client, created, metrics=without, **{FIELD: event})
    )
    assert loc == ["body", FIELD] and says(message), (loc, message)

    # The event is stored, then the metric is sent.
    created = _create(admin_client, made, **{FIELD: event})
    loc, message = _refusal(_put(admin_client, created, metrics=metrics))
    assert loc == ["body", "metrics"] and says(message), (loc, message)
    assert _stored(db_session, created) == event

    # Both at once, the metric replaced by one that does not count it.
    replaced = _put(admin_client, created, metrics=[PURCHASE], **{FIELD: event})
    assert replaced.status_code == 200, replaced.text


def test_a_bandit_and_an_activation_event_are_refused_in_either_order(
    admin_client, made
):
    bandit = {"optimization_type": "thompson_sampling"}
    loc, message = _refusal(
        admin_client.post(f"{BASE}/", json=_body(**bandit, **{FIELD: "cart_view"}))
    )
    assert loc == ["body", FIELD] and message.startswith("A bandit experiment cannot")
    stored_bandit = _create(admin_client, made, **bandit)
    loc, _ = _refusal(_put(admin_client, stored_bandit, **{FIELD: "cart_view"}))
    assert loc == ["body", FIELD]
    stored_event = _create(admin_client, made, **{FIELD: "cart_view"})
    loc, _ = _refusal(_put(admin_client, stored_event, **bandit))
    assert loc == ["body", "optimization_type"]
    both = _put(admin_client, stored_event, **bandit, **{FIELD: None})
    assert both.status_code == 200, both.text


@pytest.mark.parametrize("value", ["cart_view", "page", None])
def test_it_is_fixed_once_the_experiment_leaves_draft(
    admin_client, db_session, made, value
):
    created = _create(admin_client, made, **{FIELD: "cart_view"})
    row = db_session.get(Experiment, uuid.UUID(created["id"]))
    row.status = ExperimentStatus.ACTIVE
    db_session.commit()
    response = _put(admin_client, created, **{FIELD: value})
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == (
        f"Cannot update {FIELD} for experiments in active status"
    )
    assert _stored(db_session, created) == "cart_view"


def test_a_put_that_sets_it_drops_the_cached_results(admin_client, made, monkeypatch):
    """No cache key names the activation event, so the answers computed
    without it are dropped."""
    store: Dict[str, str] = {}

    class Cache:
        def get(self, key):
            return store.get(key)

        def set(self, key, value, expire=0):
            store[key] = value

    class AsyncRedis:
        async def scan_iter(self, match):
            for key in [k for k in store if fnmatch.fnmatchcase(k, match)]:
                yield key

        async def delete(self, *keys):
            for key in keys:
                store.pop(key, None)

        async def aclose(self):
            pass

    monkeypatch.setattr(results_module, "_get_cache_service", lambda: Cache())
    monkeypatch.setattr(results_module, "_async_cache_client", lambda: AsyncRedis())
    created = _create(admin_client, made)
    path = f"/api/v1/results/{created['id']}"
    assert admin_client.get(path).json()["activation"] is None
    assert store
    assert _put(admin_client, created, **{FIELD: "cart_view"}).status_code == 200
    assert not store
    assert admin_client.get(path).json()["activation"]["event_name"] == "cart_view"


def test_a_breakdown_is_refused_whatever_is_cached(admin_client, made, monkeypatch):
    """And before any result is computed."""
    created = _create(admin_client, made, **{FIELD: "cart_view"})
    path = f"/api/v1/results/{created['id']}"
    assert admin_client.get(path).status_code == 200

    def computed(*args, **kwargs):
        pytest.fail("the results were computed")

    monkeypatch.setattr(
        results_module.AnalysisService, "get_experiment_results", computed
    )
    refused = admin_client.get(path, params={"breakdown": "country"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["unavailable_reason"] == "activation_event_not_applied"
