"""A ratio metric through the API (#2599).

* **Stored** as this version stores one (M15, M19): a count with kind
  ``ratio``, its numerator and denominator as its definition, and the
  placeholder from the row's own id; a clone and the metric library carry the
  definition as sent, and a library change of the denominator alone is
  audited with its values.
* **Answered** (M18): an experiment holding a ratio, its list and a library
  ratio answer the numerator's event, the public type and the definition,
  never the placeholder.
* **A draft's PUT** (M20): a ratio sent without its definition keeps the
  stored ratio's (the type unchanged); an ``event_name`` that is not the
  numerator's is refused; a change of type carries no definition.
* **Refused** (M12), 422 with nothing written: a ratio as a guardrail or as a
  bandit's lead (create and draft PUT), its lead's sample size, a ratio
  without its definition, with two equal sides, or with another event, a
  definition on another type, and a malformed side.
* **Every assigned user counts** (M6): a user with no denominator event stays
  in the variant's ``sample_size``, so 500, never the 400 who sent one.
* **The decision on a ratio lead** (M13): its effect is read from the
  ratio's own interval, in the unit ``ratio``, which is the delta-method
  interval of the users' rows; under sequential testing, from the ratio's
  own always-valid sequence, a relative target times the control's ratio.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List

import numpy as np
import pytest

from backend.app.api.v1.endpoints.experiments import BANDIT_LEAD_KIND_REFUSED
from backend.app.core.config import settings
from backend.app.models.assignment import Assignment
from backend.app.models.audit_log import AuditLog
from backend.app.models.event import Event
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    Metric,
    MetricType,
    Variant,
)
from backend.app.models.library_metric import LibraryMetric
from backend.app.schemas.experiment import GUARDRAIL_RATIO_REFUSED
from backend.app.services import metric_definition as md

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

BASE = "/api/v1/experiments"
LIBRARY = "/api/v1/metric-library"
TWO_VARIANTS = [
    {"name": "control", "is_control": True, "traffic_allocation": 50},
    {"name": "treatment", "is_control": False, "traffic_allocation": 50},
]
REVENUE_PER_ORDER = {
    "numerator": {"event_name": "purchase", "value": "sum"},
    "denominator": {"event_name": "purchase", "value": "count"},
}
RATIO = {
    "event_name": "purchase",
    "metric_type": "ratio",
    "definition": REVENUE_PER_ORDER,
}
Z = 1.959963984540054


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def made(db_session) -> Iterator[List]:
    ids: List = []
    yield ids
    db_session.rollback()
    found = list(ids)
    for model in (Event, Assignment, Metric, Variant):
        db_session.query(model).filter(model.experiment_id.in_(found)).delete(
            synchronize_session=False
        )
    db_session.query(AuditLog).filter(AuditLog.entity_id.in_(found)).delete(
        synchronize_session=False
    )
    db_session.query(Experiment).filter(Experiment.id.in_(found)).delete(
        synchronize_session=False
    )
    db_session.query(LibraryMetric).filter(LibraryMetric.id.in_(found)).delete(
        synchronize_session=False
    )
    db_session.commit()


def _metric(name: str, **fields) -> Dict[str, Any]:
    return {
        "name": name,
        "event_name": "purchase",
        "metric_type": "conversion",
        **fields,
    }


def _body(*metrics, **fields) -> Dict[str, Any]:
    return {
        "name": f"ratio {uuid.uuid4().hex[:8]}",
        "experiment_type": "a_b",
        "variants": TWO_VARIANTS,
        "metrics": list(metrics),
        **fields,
    }


def _create(client, made, *metrics, **fields) -> Dict[str, Any]:
    response = client.post(f"{BASE}/", json=_body(*metrics, **fields))
    assert response.status_code == 201, response.text
    made.append(uuid.UUID(response.json()["id"]))
    return response.json()


def _rows(db_session, experiment_id) -> Dict[str, Metric]:
    db_session.expire_all()
    return {
        m.name: m
        for m in db_session.query(Metric).filter(
            Metric.experiment_id == uuid.UUID(str(experiment_id))
        )
    }


def _never_a_placeholder(answer: Any) -> None:
    assert md.PLACEHOLDER_PREFIX not in json.dumps(answer), answer


def _refused(response, loc, message=None):
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [d["loc"][: len(loc)] for d in detail][:1] == [loc], detail
    if message is not None:
        assert message in detail[0]["msg"], detail


# --- M15, M19, M18: stored, copied and answered ---------------------------------------


@pytest.mark.regression
def test_a_ratio_is_stored_copied_and_answered_by_its_numerator(
    admin_client, db_session, made
):
    created = _create(admin_client, made, _metric("RPO", is_primary=True, **RATIO))
    _never_a_placeholder(created)
    (row,) = _rows(db_session, created["id"]).values()
    assert (row.metric_type, row.kind) == (MetricType.COUNT, "ratio")
    assert row.event_name == md.placeholder(row.id)
    assert row.definition == REVENUE_PER_ORDER
    (answered,) = created["metrics"]
    assert (answered["event_name"], answered["metric_type"]) == ("purchase", "ratio")
    assert answered["definition"] == REVENUE_PER_ORDER

    read = admin_client.get(f"{BASE}/{created['id']}")
    assert read.status_code == 200, read.text
    _never_a_placeholder(read.json())
    assert read.json()["metrics"][0]["definition"] == REVENUE_PER_ORDER
    listed = admin_client.get(f"{BASE}/", params={"search": created["name"]})
    assert listed.status_code == 200, listed.text
    _never_a_placeholder(listed.json())

    clone = admin_client.post(f"{BASE}/{created['id']}/clone")
    assert clone.status_code in (200, 201), clone.text
    made.append(uuid.UUID(clone.json()["id"]))
    (copy,) = _rows(db_session, clone.json()["id"]).values()
    assert (copy.kind, copy.definition) == ("ratio", REVENUE_PER_ORDER)
    assert copy.event_name == md.placeholder(copy.id) != row.event_name
    assert clone.json()["metrics"][0]["definition"] == REVENUE_PER_ORDER

    library = admin_client.post(
        LIBRARY, json={"name": f"RPO {uuid.uuid4().hex[:8]}", **RATIO}
    )
    assert library.status_code == 201, library.text
    library_id = uuid.UUID(library.json()["id"])
    made.append(library_id)
    _never_a_placeholder(library.json())
    assert (library.json()["event_name"], library.json()["metric_type"]) == (
        "purchase",
        "ratio",
    )
    assert library.json()["definition"] == REVENUE_PER_ORDER
    db_session.expire_all()
    stored = db_session.get(LibraryMetric, library_id)
    assert (stored.metric_type, stored.kind) == ("count", "ratio")
    assert stored.event_name == md.placeholder(stored.id)

    # A change of the denominator alone is a change, recorded with its values.
    per_session = {
        "numerator": REVENUE_PER_ORDER["numerator"],
        "denominator": {"event_name": "session", "value": "count"},
    }
    changed = admin_client.patch(
        f"{LIBRARY}/{library_id}", json={"definition": per_session}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["definition"] == per_session
    db_session.expire_all()
    (entry,) = (
        db_session.query(AuditLog)
        .filter(
            AuditLog.entity_id == library_id,
            AuditLog.action_type == "library_metric_update",
        )
        .all()
    )
    assert json.loads(entry.old_value)["definition"] == REVENUE_PER_ORDER
    assert json.loads(entry.new_value)["definition"] == per_session
    _never_a_placeholder(entry.new_value)


@pytest.mark.regression
def test_a_library_ratio_s_definition_cannot_be_cleared(admin_client, made):
    """``null`` clears a library metric's definition only with a change to a
    type that has none; a retention metric's delay is held the same way."""
    retention = {
        "event_name": "open",
        "metric_type": "retention",
        "delay_hours": 168,
        "conversion_window_hours": 24,
    }
    for sent, field, message in (
        (RATIO, "definition", md.RATIO_NEEDS_DEFINITION),
        (retention, "delay_hours", None),
    ):
        library = admin_client.post(
            LIBRARY, json={"name": f"N {uuid.uuid4().hex[:8]}", **sent}
        )
        assert library.status_code == 201, library.text
        path = f"{LIBRARY}/{library.json()['id']}"
        made.append(uuid.UUID(library.json()["id"]))
        _refused(admin_client.patch(path, json={field: None}), ["body", field], message)
        assert admin_client.get(path).json()[field] == sent[field]
    counted = admin_client.patch(path, json={"metric_type": "count", field: None})
    assert counted.status_code == 200, counted.text
    assert counted.json()[field] is None


# --- M20: a draft's PUT ----------------------------------------------------------------


@pytest.mark.regression
def test_a_draft_put_keeps_a_ratio_s_definition_and_refuses_another_event(
    admin_client, db_session, made
):
    created = _create(admin_client, made, _metric("RPO", is_primary=True, **RATIO))
    # A save that sends the ratio without its definition (as a dashboard that
    # does not know the field would) keeps the stored one.
    kept = admin_client.put(
        f"{BASE}/{created['id']}",
        json={
            "metrics": [
                _metric(
                    "RPO", is_primary=True, event_name="purchase", metric_type="ratio"
                )
            ]
        },
    )
    assert kept.status_code == 200, kept.text
    assert _rows(db_session, created["id"])["RPO"].definition == REVENUE_PER_ORDER
    # Another event than the definition's numerator is refused, never
    # resolved either way, and nothing is written.
    _refused(
        admin_client.put(
            f"{BASE}/{created['id']}",
            json={
                "metrics": [
                    _metric(
                        "RPO", is_primary=True, event_name="order", metric_type="ratio"
                    )
                ]
            },
        ),
        ["body", "metrics", 0, "event_name"],
        md.RATIO_EVENT_MISMATCH,
    )
    assert _rows(db_session, created["id"])["RPO"].definition == REVENUE_PER_ORDER
    # A definition sent wins.
    refunds = {
        "numerator": {"event_name": "refund", "value": "sum"},
        "denominator": {"event_name": "purchase", "value": "count"},
    }
    replaced = admin_client.put(
        f"{BASE}/{created['id']}",
        json={
            "metrics": [
                _metric(
                    "RPO",
                    is_primary=True,
                    event_name="refund",
                    metric_type="ratio",
                    definition=refunds,
                )
            ]
        },
    )
    assert replaced.status_code == 200, replaced.text
    assert _rows(db_session, created["id"])["RPO"].definition == refunds
    # A change of type carries nothing over: a count of its event.
    counted = admin_client.put(
        f"{BASE}/{created['id']}",
        json={"metrics": [_metric("RPO", is_primary=True, metric_type="count")]},
    )
    assert counted.status_code == 200, counted.text
    row = _rows(db_session, created["id"])["RPO"]
    assert (row.kind, row.definition, row.event_name) == (None, None, "purchase")
    # And back to a ratio needs its definition.
    _refused(
        admin_client.put(
            f"{BASE}/{created['id']}",
            json={"metrics": [_metric("RPO", is_primary=True, metric_type="ratio")]},
        ),
        ["body", "metrics", 0, "definition"],
        md.RATIO_NEEDS_DEFINITION,
    )


# --- M12: refusals ----------------------------------------------------------------------


@pytest.mark.regression
def test_a_ratio_is_refused_where_it_cannot_be_read(admin_client, db_session, made):
    guarded = {"guardrail": {"max_harm_percent": 5, "action": "alert"}}
    cases = [
        (
            [_metric("R", **RATIO, **guarded)],
            {},
            ["body", "metrics", 0, "guardrail"],
            GUARDRAIL_RATIO_REFUSED,
        ),
        (
            [_metric("R", is_primary=True, **RATIO)],
            {"optimization_type": "thompson_sampling"},
            ["body", "metrics", 0, "metric_type"],
            BANDIT_LEAD_KIND_REFUSED,
        ),
        (
            [_metric("R", event_name="purchase", metric_type="ratio")],
            {},
            ["body", "metrics", 0, "definition"],
            md.RATIO_NEEDS_DEFINITION,
        ),
        (
            [
                _metric(
                    "R",
                    **{
                        **RATIO,
                        "definition": {
                            "numerator": REVENUE_PER_ORDER["numerator"],
                            "denominator": REVENUE_PER_ORDER["numerator"],
                        },
                    },
                )
            ],
            {},
            ["body", "metrics", 0, "definition"],
            md.RATIO_SIDES_EQUAL,
        ),
        (
            [_metric("R", **{**RATIO, "event_name": "order"})],
            {},
            ["body", "metrics", 0, "event_name"],
            md.RATIO_EVENT_MISMATCH,
        ),
        (
            [_metric("C", definition=REVENUE_PER_ORDER)],
            {},
            ["body", "metrics", 0, "definition"],
            md.DEFINITION_ONLY_FOR_DEFINED_KINDS,
        ),
        (
            [
                _metric(
                    "R",
                    **{
                        **RATIO,
                        "definition": {
                            "numerator": {"event_name": "purchase", "value": "mean"},
                            "denominator": REVENUE_PER_ORDER["denominator"],
                        },
                    },
                )
            ],
            {},
            ["body", "metrics", 0, "definition", "numerator", "value"],
            None,
        ),
        (
            [
                _metric(
                    "R",
                    **{
                        **RATIO,
                        "definition": {**REVENUE_PER_ORDER, "weight": 2},
                    },
                )
            ],
            {},
            ["body", "metrics", 0, "definition", "weight"],
            None,
        ),
    ]
    before = db_session.query(Experiment).count()
    for metrics, fields, loc, message in cases:
        _refused(
            admin_client.post(f"{BASE}/", json=_body(*metrics, **fields)), loc, message
        )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before

    # A bandit sent to a draft whose stored lead is a ratio.
    ratio = _create(admin_client, made, _metric("R", is_primary=True, **RATIO))
    _refused(
        admin_client.put(
            f"{BASE}/{ratio['id']}", json={"optimization_type": "thompson_sampling"}
        ),
        ["body", "optimization_type"],
        BANDIT_LEAD_KIND_REFUSED,
    )
    # A ratio lead's sample size: the plan reads a mean or a proportion.
    sample = admin_client.get(f"/api/v1/results/{ratio['id']}/sample-size")
    assert sample.status_code == 422, sample.text
    assert sample.json()["unavailable_reason"] == "metric_kind_not_analysed"
    # The library holds a ratio to the same rules.
    _refused(
        admin_client.post(
            LIBRARY,
            json={
                "name": f"R {uuid.uuid4().hex[:6]}",
                "event_name": "purchase",
                "metric_type": "ratio",
            },
        ),
        ["body", "definition"],
        md.RATIO_NEEDS_DEFINITION,
    )


# --- M6 and M13: the results ------------------------------------------------------------

USERS = 500
#: Users of each arm with no event at all: no denominator, still assigned.
SILENT = 100


def _seed(db_session, experiment_id: str, seed: int) -> Dict[str, Any]:
    """500 users in each arm, 100 of them with no event; the others buy 1 to
    3 times, each purchase worth lognormal(3, 0.8) (times 1.3 in the
    treatment). Returns each arm's per-user ``(x, y)`` over all 500 users."""
    rng = np.random.default_rng(seed)
    variants = {
        v.name: v
        for v in db_session.query(Variant).filter(
            Variant.experiment_id == uuid.UUID(experiment_id)
        )
    }
    at = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    rows: Dict[str, Any] = {}
    for name, scale in (("control", 1.0), ("treatment", 1.3)):
        variant = variants[name]
        x = np.zeros(USERS)
        y = np.zeros(USERS)
        for i in range(USERS):
            user = f"{experiment_id[:8]}-{name}-{i}"
            db_session.add(
                Assignment(
                    experiment_id=variant.experiment_id,
                    variant_id=variant.id,
                    user_id=user,
                )
            )
            if i < SILENT:
                continue
            for _ in range(int(rng.integers(1, 4))):
                value = float(rng.lognormal(3.0, 0.8)) * scale
                x[i] += value
                y[i] += 1
                db_session.add(
                    Event(
                        event_type="purchase",
                        event_name="purchase",
                        user_id=user,
                        experiment_id=variant.experiment_id,
                        variant_id=variant.id,
                        value=value,
                        created_at=at,
                    )
                )
        rows[name] = (x, y)
    db_session.commit()
    return rows


def _reference(x: np.ndarray, y: np.ndarray):
    ratio = x.sum() / y.sum()
    return ratio, ((x - ratio * y) / y.mean()).std(ddof=1) / math.sqrt(x.size)


def _start(db_session, experiment_id: str, **fields) -> None:
    experiment = db_session.get(Experiment, uuid.UUID(experiment_id))
    experiment.status = ExperimentStatus.ACTIVE
    experiment.start_date = datetime.now(timezone.utc) - timedelta(days=3)
    for name, value in fields.items():
        setattr(experiment, name, value)
    db_session.commit()


def _results(client, experiment_id: str) -> Dict[str, Any]:
    response = client.get(
        f"/api/v1/results/{experiment_id}", params={"use_cache": "false"}
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.regression
def test_every_assigned_user_counts_in_a_ratio_s_sample(admin_client, db_session, made):
    """M6: 100 of each arm's 500 users sent nothing; each stays in its
    variant's ``sample_size`` and in the ratio's standard error, which is the
    delta-method reference over all 500."""
    created = _create(admin_client, made, _metric("RPO", is_primary=True, **RATIO))
    rows = _seed(db_session, created["id"], seed=2599_06)
    _start(db_session, created["id"])
    (entry,) = _results(admin_client, created["id"])["metrics"]
    assert entry["analysis"] == "ratio"
    for variant in entry["variants"]:
        x, y = rows[variant["variant_name"]]
        ratio, se = _reference(x, y)
        assert variant["sample_size"] == USERS, (
            f"sample_size {variant['sample_size']} != {USERS}"
        )
        assert variant["conversions"] == USERS - SILENT
        assert variant["mean"] == pytest.approx(ratio, rel=1e-9)
        assert variant["std_dev"] / math.sqrt(USERS) == pytest.approx(se, rel=1e-9)


@pytest.mark.regression
def test_a_ratio_lead_is_decided_from_its_own_interval_in_its_unit(
    admin_client, db_session, made
):
    """M13: with decision criteria and a ratio lead, the effect is read from
    the ratio's own interval: an absolute target reads the delta-method
    interval of the difference, unit ``ratio``; a relative one the MOVER-R
    interval, unit ``relative``. An absolute target above 1 is readable (a
    ratio is not a share)."""
    created = _create(
        admin_client,
        made,
        _metric("RPO", is_primary=True, **RATIO),
        decision_criteria={
            "target_effect": {"kind": "absolute", "value": 2.5},
            "min_runtime_days": 0,
        },
    )
    rows = _seed(db_session, created["id"], seed=2599_13)
    _start(db_session, created["id"])
    results = _results(admin_client, created["id"])
    (entry,) = results["metrics"]
    (treatment,) = [v for v in entry["variants"] if not v["is_control"]]
    (effect,) = [
        r for r in results["summary"]["decision"]["reasons"] if r["code"] == "effect"
    ]
    assert effect["unit"] == "ratio", effect
    assert effect["interval_source"] == "fixed_horizon"
    low, high = treatment["absolute_difference_ci"]
    assert effect["interval"][0] == pytest.approx(low, rel=1e-12)
    assert effect["interval"][1] == pytest.approx(high, rel=1e-12)
    assert effect["required"] == 2.5
    # The interval is the ratio's delta-method interval of the users' rows.
    (ratio_c, se_c), (ratio_t, se_t) = (
        _reference(*rows["control"]),
        _reference(*rows["treatment"]),
    )
    half = Z * math.sqrt(se_c**2 + se_t**2)
    assert low == pytest.approx(ratio_t - ratio_c - half, rel=1e-9)
    assert high == pytest.approx(ratio_t - ratio_c + half, rel=1e-9)

    db_session.query(Experiment).filter(
        Experiment.id == uuid.UUID(created["id"])
    ).update(
        {
            Experiment.decision_criteria: {
                "target_effect": {"kind": "relative", "value": 0.05},
                "min_runtime_days": 0,
            }
        },
        synchronize_session=False,
    )
    db_session.commit()
    results = _results(admin_client, created["id"])
    (entry,) = results["metrics"]
    (treatment,) = [v for v in entry["variants"] if not v["is_control"]]
    (effect,) = [
        r for r in results["summary"]["decision"]["reasons"] if r["code"] == "effect"
    ]
    assert effect["unit"] == "relative", effect
    low, high = treatment["relative_improvement_pct_ci"]
    assert effect["interval"] == pytest.approx([low / 100.0, high / 100.0], rel=1e-12)


@pytest.mark.regression
def test_a_sequential_ratio_lead_is_decided_from_its_own_sequence(
    admin_client, db_session, made
):
    """M13 under sequential testing: the effect is read from the ratio's own
    always-valid sequence (``/sequential``'s, analysis ``ratio``), in the
    unit ``ratio``, and a relative target is a fraction of the control's
    ratio."""
    created = _create(
        admin_client,
        made,
        _metric("RPO", is_primary=True, **RATIO),
        decision_criteria={
            "target_effect": {"kind": "relative", "value": 0.05},
            "min_runtime_days": 0,
        },
    )
    _seed(db_session, created["id"], seed=2599_131)
    _start(
        db_session,
        created["id"],
        sequential_testing_enabled=True,
        sequential_testing_config={"method": "msprt"},
    )
    results = _results(admin_client, created["id"])
    sequential = admin_client.get(f"/api/v1/results/{created['id']}/sequential")
    assert sequential.status_code == 200, sequential.text
    assert sequential.json()["analysis"] == "ratio"
    sequence = sequential.json()["confidence_sequence"]
    assert results["sequential_testing"]["confidence_sequence"] == sequence
    (entry,) = results["metrics"]
    control = next(v for v in entry["variants"] if v["is_control"])
    (effect,) = [
        r for r in results["summary"]["decision"]["reasons"] if r["code"] == "effect"
    ]
    assert effect["interval_source"] == "always_valid", effect
    assert effect["unit"] == "ratio", effect
    assert effect["interval"] == pytest.approx(
        [sequence["lower"], sequence["upper"]], rel=1e-12
    )
    assert effect["required"] == pytest.approx(0.05 * abs(control["mean"]), rel=1e-12)
