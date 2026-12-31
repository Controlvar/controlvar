"""A funnel metric through the API (#2599).

* **Stored** as this version stores one (M15): a conversion with kind
  ``funnel``, its steps as its definition and the placeholder from the row's
  own id; a clone and the metric library carry the steps as sent, and a
  library change of one step is audited with its values.
* **Answered**: an experiment holding a funnel, its list and a library funnel
  answer the first step's event, the public type and the steps, never the
  placeholder.
* **A draft's PUT** (M20): a funnel sent without its steps keeps the stored
  funnel's (the type unchanged); an ``event_name`` that is not the first
  step's is refused; a change of type carries no steps.
* **Refused** (M12), 422 with nothing written: a funnel as a guardrail or as
  a bandit's lead (create and draft PUT), its lead's sample size, 1 or 7
  steps, a step the same as the one before it, a step with the reserved
  prefix, and steps on another type. As every lead an earlier release reads as
  zero, it takes no absolute target and no ROPE, in either order.
* **The steps count in order** (M7), each over every assigned user.
* **The decision on a funnel lead** (M13): its effect is its last step's own
  interval, in points; a relative target is accepted.
* **One read**: a results request reads each funnel's events once.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from backend.app.api.v1.endpoints import experiments as route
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
from backend.app.schemas.experiment import (
    FUNNEL_STEP_REPEATED,
    GUARDRAIL_FUNNEL_REFUSED,
    RESERVED_EVENT_NAME_REFUSED,
)
from backend.app.services import metric_definition as md
from backend.app.services.analysis_service import AnalysisService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

BASE = "/api/v1/experiments"
LIBRARY = "/api/v1/metric-library"
TWO_VARIANTS = [
    {"name": "control", "is_control": True, "traffic_allocation": 50},
    {"name": "treatment", "is_control": False, "traffic_allocation": 50},
]
STEPS = ["view_item", "add_to_cart", "purchase"]
CHECKOUT = {"steps": STEPS}
FUNNEL = {
    "event_name": "view_item",
    "metric_type": "funnel",
    "definition": CHECKOUT,
}
RELATIVE = {"target_effect": {"kind": "relative", "value": 0.05}, "min_runtime_days": 0}
ABSOLUTE = {"target_effect": {"kind": "absolute", "value": 0.02}, "min_runtime_days": 0}
ROPE = {"bayesian_enabled": True, "bayesian_config": {"rope": [-0.01, 0.01]}}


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
        "event_name": "view_item",
        "metric_type": "conversion",
        **fields,
    }


def _body(*metrics, **fields) -> Dict[str, Any]:
    return {
        "name": f"funnel {uuid.uuid4().hex[:8]}",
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


# --- M15: stored, copied and answered ---------------------------------------------------


@pytest.mark.regression
def test_a_funnel_is_stored_copied_and_answered_by_its_first_step(
    admin_client, db_session, made
):
    created = _create(
        admin_client, made, _metric("Checkout", is_primary=True, **FUNNEL)
    )
    _never_a_placeholder(created)
    (row,) = _rows(db_session, created["id"]).values()
    assert (row.metric_type, row.kind) == (MetricType.CONVERSION, "funnel")
    assert row.event_name == md.placeholder(row.id)
    assert row.definition == CHECKOUT
    (answered,) = created["metrics"]
    assert (answered["event_name"], answered["metric_type"]) == ("view_item", "funnel")
    assert answered["definition"] == CHECKOUT

    read = admin_client.get(f"{BASE}/{created['id']}")
    assert read.status_code == 200, read.text
    _never_a_placeholder(read.json())
    assert read.json()["metrics"][0]["definition"] == CHECKOUT
    listed = admin_client.get(f"{BASE}/", params={"search": created["name"]})
    assert listed.status_code == 200, listed.text
    _never_a_placeholder(listed.json())

    clone = admin_client.post(f"{BASE}/{created['id']}/clone")
    assert clone.status_code in (200, 201), clone.text
    made.append(uuid.UUID(clone.json()["id"]))
    (copy,) = _rows(db_session, clone.json()["id"]).values()
    assert (copy.kind, copy.definition) == ("funnel", CHECKOUT)
    assert copy.event_name == md.placeholder(copy.id) != row.event_name
    assert clone.json()["metrics"][0]["definition"] == CHECKOUT


@pytest.mark.regression
def test_a_library_funnel_keeps_its_steps_while_it_is_a_funnel(
    admin_client, db_session, made
):
    library = admin_client.post(
        LIBRARY, json={"name": f"Checkout {uuid.uuid4().hex[:8]}", **FUNNEL}
    )
    assert library.status_code == 201, library.text
    library_id = uuid.UUID(library.json()["id"])
    made.append(library_id)
    path = f"{LIBRARY}/{library_id}"
    _never_a_placeholder(library.json())
    assert library.json()["metric_type"] == "funnel"
    assert library.json()["event_name"] == "view_item"
    assert library.json()["definition"] == CHECKOUT
    db_session.expire_all()
    stored = db_session.get(LibraryMetric, library_id)
    assert (stored.metric_type, stored.kind) == ("conversion", "funnel")
    assert stored.event_name == md.placeholder(stored.id)

    # A change of one step alone is a change, recorded with its values.
    longer = {"steps": ["view_item", "add_to_cart", "checkout", "purchase"]}
    changed = admin_client.patch(path, json={"definition": longer})
    assert changed.status_code == 200, changed.text
    assert changed.json()["definition"] == longer
    db_session.expire_all()
    (entry,) = (
        db_session.query(AuditLog)
        .filter(
            AuditLog.entity_id == library_id,
            AuditLog.action_type == "library_metric_update",
        )
        .all()
    )
    assert json.loads(entry.old_value)["definition"] == CHECKOUT
    assert json.loads(entry.new_value)["definition"] == longer
    _never_a_placeholder(entry.new_value)

    # The steps cannot be cleared, nor carried over to a ratio.
    _refused(
        admin_client.patch(path, json={"definition": None}),
        ["body", "definition"],
        md.FUNNEL_NEEDS_DEFINITION,
    )
    _refused(
        admin_client.patch(path, json={"metric_type": "ratio"}),
        ["body", "definition"],
        md.RATIO_NEEDS_DEFINITION,
    )
    assert admin_client.get(path).json()["definition"] == longer
    counted = admin_client.patch(path, json={"metric_type": "conversion"})
    assert counted.status_code == 200, counted.text
    assert counted.json()["definition"] is None
    assert counted.json()["event_name"] == "view_item"


# --- M20: a draft's PUT ------------------------------------------------------------------


@pytest.mark.regression
def test_a_draft_put_keeps_a_funnel_s_steps_and_refuses_another_event(
    admin_client, db_session, made
):
    created = _create(
        admin_client, made, _metric("Checkout", is_primary=True, **FUNNEL)
    )
    path = f"{BASE}/{created['id']}"

    def put(**fields):
        return admin_client.put(
            path,
            json={"metrics": [_metric("Checkout", is_primary=True, **fields)]},
        )

    # As a dashboard that does not know the field would send it.
    kept = put(metric_type="funnel")
    assert kept.status_code == 200, kept.text
    assert _rows(db_session, created["id"])["Checkout"].definition == CHECKOUT
    _refused(
        put(metric_type="funnel", event_name="purchase"),
        ["body", "metrics", 0, "event_name"],
        md.FUNNEL_EVENT_MISMATCH,
    )
    assert _rows(db_session, created["id"])["Checkout"].definition == CHECKOUT
    other = {"steps": ["open", "purchase"]}
    replaced = put(metric_type="funnel", event_name="open", definition=other)
    assert replaced.status_code == 200, replaced.text
    assert _rows(db_session, created["id"])["Checkout"].definition == other
    # A change of type carries nothing over, to a ratio neither.
    _refused(
        put(metric_type="ratio", event_name="open"),
        ["body", "metrics", 0, "definition"],
        md.RATIO_NEEDS_DEFINITION,
    )
    plain = put(event_name="open")
    assert plain.status_code == 200, plain.text
    row = _rows(db_session, created["id"])["Checkout"]
    assert (row.kind, row.definition, row.event_name) == (None, None, "open")
    _refused(
        put(metric_type="funnel", event_name="open"),
        ["body", "metrics", 0, "definition"],
        md.FUNNEL_NEEDS_DEFINITION,
    )


# --- M12: refusals ------------------------------------------------------------------------


def _steps(*steps) -> Dict[str, Any]:
    return {**FUNNEL, "event_name": steps[0], "definition": {"steps": list(steps)}}


@pytest.mark.regression
def test_a_funnel_is_refused_where_it_cannot_be_read(admin_client, db_session, made):
    guarded = {"guardrail": {"max_harm_percent": 5, "action": "alert"}}
    definition = ["body", "metrics", 0, "definition"]
    reserved = f"{md.RESERVED_EVENT_NAME_PREFIX}x"
    cases = [
        (
            [_metric("F", **FUNNEL, **guarded)],
            {},
            ["body", "metrics", 0, "guardrail"],
            GUARDRAIL_FUNNEL_REFUSED,
        ),
        (
            [_metric("F", is_primary=True, **FUNNEL)],
            {"optimization_type": "thompson_sampling"},
            ["body", "metrics", 0, "metric_type"],
            route.BANDIT_LEAD_KIND_REFUSED,
        ),
        (
            [_metric("F", metric_type="funnel")],
            {},
            definition,
            md.FUNNEL_NEEDS_DEFINITION,
        ),
        ([_metric("F", **_steps("a"))], {}, [*definition, "steps"], "at least 2"),
        ([_metric("F", **_steps(*"abcdefg"))], {}, [*definition, "steps"], "at most 6"),
        (
            [_metric("F", **_steps("a", "b", "b"))],
            {},
            [*definition, "steps"],
            FUNNEL_STEP_REPEATED,
        ),
        (
            [_metric("F", **_steps("a", reserved))],
            {},
            [*definition, "steps"],
            RESERVED_EVENT_NAME_REFUSED,
        ),
        ([_metric("F", **_steps("a", ""))], {}, [*definition, "steps", 1], None),
        (
            [_metric("F", **{**FUNNEL, "definition": {**CHECKOUT, "window": 2}})],
            {},
            [*definition, "window"],
            None,
        ),
        (
            [_metric("F", **{**FUNNEL, "event_name": "purchase"})],
            {},
            ["body", "metrics", 0, "event_name"],
            md.FUNNEL_EVENT_MISMATCH,
        ),
        (
            [_metric("C", definition=CHECKOUT)],
            {},
            definition,
            md.DEFINITION_ONLY_FOR_DEFINED_KINDS,
        ),
        (
            [_metric("R", metric_type="ratio", definition=CHECKOUT)],
            {},
            definition,
            md.RATIO_NEEDS_DEFINITION,
        ),
    ]
    before = db_session.query(Experiment).count()
    for metrics, fields, loc, message in cases:
        _refused(
            admin_client.post(f"{BASE}/", json=_body(*metrics, **fields)), loc, message
        )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before

    funnel = _create(admin_client, made, _metric("F", is_primary=True, **FUNNEL))
    _refused(
        admin_client.put(
            f"{BASE}/{funnel['id']}", json={"optimization_type": "thompson_sampling"}
        ),
        ["body", "optimization_type"],
        route.BANDIT_LEAD_KIND_REFUSED,
    )
    # A funnel lead's sample size: the plan reads a mean or a proportion.
    sample = admin_client.get(f"/api/v1/results/{funnel['id']}/sample-size")
    assert sample.status_code == 422, sample.text
    assert sample.json()["unavailable_reason"] == "metric_kind_not_analysed"


@pytest.mark.regression
@pytest.mark.parametrize(
    "setting,loc,message",
    [
        (
            {"decision_criteria": ABSOLUTE},
            ["body", "decision_criteria"],
            route.ABSOLUTE_TARGET_ON_NEW_SETTING,
        ),
        (ROPE, ["body", "bayesian_config"], route.ROPE_ON_NEW_SETTING),
    ],
    ids=["absolute target", "rope"],
)
def test_a_funnel_lead_takes_no_absolute_target_and_no_rope_in_either_order(
    admin_client, db_session, made, setting, loc, message
):
    """An earlier release reads a funnel as 0 of its users in every arm,
    which an absolute target or a ROPE would turn into ship or keep: refused
    on a create, on a draft whose lead is a funnel, and on a draft that holds
    one when its lead becomes a funnel. A relative target is taken."""
    lead = _metric("Lead", is_primary=True, **FUNNEL)
    _refused(admin_client.post(f"{BASE}/", json=_body(lead, **setting)), loc, message)

    funnel = _create(admin_client, made, lead)
    _refused(admin_client.put(f"{BASE}/{funnel['id']}", json=setting), loc, message)
    taken = admin_client.put(
        f"{BASE}/{funnel['id']}", json={"decision_criteria": RELATIVE}
    )
    assert taken.status_code == 200, taken.text

    held = _create(admin_client, made, _metric("Lead", is_primary=True), **setting)
    _refused(
        admin_client.put(f"{BASE}/{held['id']}", json={"metrics": [lead]}), loc, message
    )
    assert _rows(db_session, held["id"])["Lead"].kind is None


# --- M7: the steps count in order, over every assigned user --------------------------------

ASSIGNED = 10
#: What each user did: (minutes after their assignment, step number); one
#: event with the other variant's tag. The steps each did in order beside it.
DID = [
    ([(1, 1), (2, 2), (3, 3)], 3),
    ([(1, 1), (5, 1), (6, 2), (60, 3)], 3),
    # The third step before the second, and again after it.
    ([(1, 1), (2, 3), (3, 2), (4, 3)], 3),
    # All in one second, stored in the reverse order.
    ([(1, 3), (1, 2), (1, 1)], 3),
    # The third step before the second only.
    ([(1, 1), (2, 3), (3, 2)], 2),
    # The second step before the assignment.
    ([(-5, 2), (1, 1), (2, 3)], 1),
    # The first step again and again.
    ([(1, 1), (2, 1), (3, 1)], 1),
    # The first step before the assignment.
    ([(-5, 1), (1, 2), (2, 3)], 0),
    ([(1, "other"), (2, 2), (3, 3)], 0),
    ([], 0),
]
#: Users who did steps 1, 2 and 3 in order: over the 10 assigned.
REACHED = [7, 5, 4]


def _seed(db_session, experiment_id: str, did=DID, arms=("control", "treatment")):
    variants = {
        v.name: v
        for v in db_session.query(Variant).filter(
            Variant.experiment_id == uuid.UUID(experiment_id)
        )
    }
    assigned = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=30)
    other = {"control": "treatment", "treatment": "control"}
    for name in arms:
        for i, (events, _) in enumerate(did):
            user = f"{experiment_id[:8]}-{name}-{i}"
            db_session.add(
                Assignment(
                    experiment_id=variants[name].experiment_id,
                    variant_id=variants[name].id,
                    user_id=user,
                    created_at=assigned,
                )
            )
            for minute, step in events:
                tagged = variants[other[name] if step == "other" else name]
                event = STEPS[0 if step == "other" else step - 1]
                db_session.add(
                    Event(
                        event_type=event,
                        event_name=event,
                        user_id=user,
                        experiment_id=tagged.experiment_id,
                        variant_id=tagged.id,
                        created_at=(assigned + timedelta(minutes=minute)).isoformat(),
                    )
                )
    db_session.commit()


def _start(db_session, experiment_id: str, **fields) -> None:
    experiment = db_session.get(Experiment, uuid.UUID(experiment_id))
    experiment.status = ExperimentStatus.ACTIVE
    experiment.start_date = datetime.now(timezone.utc) - timedelta(days=3)
    for name, value in fields.items():
        setattr(experiment, name, value)
    db_session.commit()


def _results(client, experiment_id: str, **params) -> Dict[str, Any]:
    response = client.get(
        f"/api/v1/results/{experiment_id}", params={"use_cache": "false", **params}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _counts(entry, index, arm="control"):
    (variant,) = [
        v for v in entry["funnel_steps"][index]["variants"] if v["variant_name"] == arm
    ]
    return variant["conversions"], variant["sample_size"]


@pytest.mark.regression
def test_the_steps_count_in_order_over_every_assigned_user(
    admin_client, db_session, made
):
    assert [sum(1 for _, n in DID if n >= step) for step in (1, 2, 3)] == REACHED
    created = _create(
        admin_client, made, _metric("Checkout", is_primary=True, **FUNNEL)
    )
    _seed(db_session, created["id"])
    _start(db_session, created["id"])
    results = _results(admin_client, created["id"])
    (entry,) = results["metrics"]
    assert (entry["metric_type"], entry["analysis"]) == ("funnel", "funnel")
    assert [s["event_name"] for s in entry["funnel_steps"]] == STEPS
    for arm in ("control", "treatment"):
        for index in (2, 1, 0):
            done, users = _counts(entry, index, arm)
            assert done == REACHED[index], (
                f"step {index + 1} converters {done} != {REACHED[index]}"
            )
            assert users == ASSIGNED, f"step {index + 1} users {users} != {ASSIGNED}"
    for variant in entry["variants"]:
        assert (variant["conversions"], variant["sample_size"]) == (4, ASSIGNED)
        assert variant["mean"] == pytest.approx(0.4)
    # The experiment's converting users are those who did every step.
    assert results["summary"]["total_users"] == 2 * ASSIGNED
    assert results["summary"]["total_conversions"] == 2 * REACHED[-1]


@pytest.mark.regression
def test_a_funnel_s_windows_apply_to_every_step(admin_client, db_session, made):
    """A conversion window of an hour is measured from the assignment, for
    each step: the purchase in the 60th minute is outside it. A delay leaves
    out the events before it."""
    windowed = {**FUNNEL, "conversion_window_hours": 1}
    delayed = {**FUNNEL, "delay_hours": 1}
    created = _create(
        admin_client,
        made,
        _metric("Windowed", is_primary=True, **windowed),
        _metric("Delayed", **delayed),
    )
    did = [
        ([(1, 1), (2, 2), (59, 3)], 3),
        ([(1, 1), (2, 2), (60, 3)], 2),
        ([(1, 1), (61, 2), (62, 3)], 1),
        ([(60, 1), (61, 2), (62, 3)], 0),
    ]
    _seed(db_session, created["id"], did=did)
    _start(db_session, created["id"])
    entries = {
        m["metric_name"]: m for m in _results(admin_client, created["id"])["metrics"]
    }
    windowed_counts = [_counts(entries["Windowed"], i)[0] for i in range(3)]
    delayed_counts = [_counts(entries["Delayed"], i)[0] for i in range(3)]
    assert windowed_counts == [3, 2, 1]
    assert delayed_counts == [1, 1, 1]
    # Every step's variants say how many users have less than a whole window.
    for step in entries["Windowed"]["funnel_steps"]:
        assert [v["open_window_users"] for v in step["variants"]] == [0, 0]


@pytest.mark.regression
def test_a_funnel_s_lookback_is_placed_at_the_computation_s_instant(
    admin_client, db_session, made
):
    """The instant given is the one the lookback ends at: read 61 minutes after
    the assignment, the events of the hour before count; read now, 30 hours after
    it, none does."""
    created = _create(
        admin_client,
        made,
        _metric("Recent", is_primary=True, **FUNNEL, lookback_hours=1),
    )
    _seed(db_session, created["id"])
    _start(db_session, created["id"])
    experiment = db_session.get(Experiment, uuid.UUID(created["id"]))
    (metric,) = experiment.metric_definitions
    assigned = (
        db_session.query(Assignment.created_at)
        .filter(Assignment.experiment_id == experiment.id)
        .first()[0]
    )
    if assigned.tzinfo is None:
        assigned = assigned.replace(tzinfo=timezone.utc)
    service = AnalysisService(db_session)

    def reached(at):
        arms = service._funnel_arms(experiment, metric, at).arms
        return [list(arm.reached) for arm in arms]

    assert reached(assigned + timedelta(minutes=61)) == [REACHED, REACHED]
    assert reached(datetime.now(timezone.utc)) == [[0, 0, 0], [0, 0, 0]]


@pytest.mark.regression
def test_each_funnel_s_events_are_read_once_for_a_results_request(
    admin_client, db_session, made
):
    """The summary's converting users come from the read the metric's result
    used: two funnels are two reads of their events. They are counted once
    each, across the funnels and a conversion metric beside them."""
    early = {**FUNNEL, "definition": {"steps": STEPS[:2]}}
    created = _create(
        admin_client,
        made,
        _metric("Checkout", is_primary=True, **FUNNEL),
        _metric("Cart", **early),
        _metric("Purchases", event_name="purchase"),
    )
    _seed(db_session, created["id"])
    _start(db_session, created["id"])
    statements: List[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(" ".join(statement.split()).lower())

    event.listen(Engine, "before_cursor_execute", record)
    try:
        results = _results(admin_client, created["id"])
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    # What funnel_users alone sends: the events themselves, ordered by user.
    reads = [
        s
        for s in statements
        if re.search(r"events\.created_at.* order by \S*events\.user_id$", s)
        and "group by" not in s
    ]
    assert len(reads) == 2, f"funnel reads {len(reads)} != 2: {reads}"
    # From DID itself: did both of Cart's steps, or sent a purchase tagged
    # with their own variant after the assignment.
    either = sum(
        1
        for events, done in DID
        if done >= 2 or any(step == 3 and minute >= 0 for minute, step in events)
    )
    assert either > REACHED[1]
    assert results["summary"]["total_conversions"] == 2 * either


@pytest.mark.regression
def test_the_correction_counts_every_step(admin_client, db_session, made):
    """Under Bonferroni, three steps and one treatment are three tests; a
    conversion metric beside the funnel keeps its own, as before."""
    created = _create(
        admin_client,
        made,
        _metric("Checkout", is_primary=True, **FUNNEL),
        _metric("Views"),
    )
    more = [([(1, 1), (2, 2), (3, 3)], 3)] * 12 + [([], 0)] * 4
    fewer = [([(1, 1), (2, 2), (3, 3)], 3)] * 2 + [([], 0)] * 14
    _seed(db_session, created["id"], did=fewer, arms=("control",))
    _seed(db_session, created["id"], did=more, arms=("treatment",))
    _start(db_session, created["id"])
    results = _results(admin_client, created["id"], correction_method="bonferroni")
    entries = {m["metric_name"]: m for m in results["metrics"]}
    steps = [
        next(v for v in step["variants"] if not v["is_control"])
        for step in entries["Checkout"]["funnel_steps"]
    ]
    for variant in steps:
        assert variant["adjusted_p_value"] == pytest.approx(3 * variant["p_value"])
    (own,) = [v for v in entries["Checkout"]["variants"] if not v["is_control"]]
    assert own["adjusted_p_value"] == steps[-1]["adjusted_p_value"]
    (views,) = [v for v in entries["Views"]["variants"] if not v["is_control"]]
    assert views["adjusted_p_value"] == pytest.approx(views["p_value"])
    assert entries["Views"]["funnel_steps"] is None


# --- M13: the decision ---------------------------------------------------------------------


@pytest.mark.regression
def test_a_funnel_lead_is_decided_from_its_last_step_s_own_interval(
    admin_client, db_session, made
):
    created = _create(
        admin_client,
        made,
        _metric("Checkout", is_primary=True, **FUNNEL),
        decision_criteria=RELATIVE,
    )
    all_steps = ([(1, 1), (2, 2), (3, 3)], 3)
    two = ([(1, 1), (2, 2)], 2)
    _seed(
        db_session,
        created["id"],
        did=[all_steps] * 20 + [two] * 40 + [([], 0)] * 60,
        arms=("control",),
    )
    _seed(
        db_session,
        created["id"],
        did=[all_steps] * 45 + [two] * 15 + [([], 0)] * 60,
        arms=("treatment",),
    )
    _start(db_session, created["id"])

    def effect_and_treatment():
        results = _results(admin_client, created["id"])
        (entry,) = results["metrics"]
        (treatment,) = [v for v in entry["variants"] if not v["is_control"]]
        (effect,) = [
            r
            for r in results["summary"]["decision"]["reasons"]
            if r["code"] == "effect"
        ]
        return effect, treatment

    effect, treatment = effect_and_treatment()
    assert effect["unit"] == "relative", effect
    low, high = treatment["relative_improvement_pct_ci"]
    assert effect["interval"] == pytest.approx([low / 100.0, high / 100.0], rel=1e-12)

    # A target stored in points is read in points, from the same interval.
    db_session.query(Experiment).filter(
        Experiment.id == uuid.UUID(created["id"])
    ).update({Experiment.decision_criteria: ABSOLUTE}, synchronize_session=False)
    db_session.commit()
    effect, treatment = effect_and_treatment()
    assert effect["unit"] == "absolute", effect
    assert "points" in effect["sentence"], effect
    assert effect["interval"] == pytest.approx(
        treatment["absolute_difference_ci"], rel=1e-12
    )
    assert treatment["conversions"] == 45


@pytest.mark.regression
def test_a_funnel_lead_has_no_sequential_and_no_bayesian_block(
    admin_client, db_session, made
):
    """Neither analysis reads a funnel for now: with both on, each block is
    null, and the decision, which would read the sequence, names no winner
    (#2599)."""
    created = _create(
        admin_client,
        made,
        _metric("Checkout", is_primary=True, **FUNNEL),
        decision_criteria=RELATIVE,
        sequential_testing_enabled=True,
        bayesian_enabled=True,
    )
    everyone = [([(1, 1), (2, 2), (3, 3)], 3)] * 60
    nobody = [([], 0)] * 60
    _seed(db_session, created["id"], did=nobody, arms=("control",))
    _seed(db_session, created["id"], did=everyone, arms=("treatment",))
    _start(db_session, created["id"])
    results = _results(admin_client, created["id"])
    assert results["sequential_testing"] is None
    assert results["bayesian_results"] is None
    (effect,) = [
        r for r in results["summary"]["decision"]["reasons"] if r["code"] == "effect"
    ]
    assert effect["status"] == "not_assessed", effect
    assert results["summary"]["recommendation"] not in (
        "SHIP_VARIANT",
        "KEEP_CONTROL",
    )


@pytest.mark.regression
def test_a_sequential_funnel_lead_without_criteria_is_judged_at_the_fixed_horizon(
    admin_client, db_session, made
):
    """With sequential testing on and no decision criteria, the block is null
    and the recommendation is the fixed-horizon test's: the one the same data
    gets with sequential testing off (#2599)."""
    created = _create(
        admin_client,
        made,
        _metric("Checkout", is_primary=True, **FUNNEL),
        sequential_testing_enabled=True,
    )
    all_steps = [([(1, 1), (2, 2), (3, 3)], 3)]
    none = [([], 0)]
    _seed(db_session, created["id"], did=all_steps * 10 + none * 110, arms=("control",))
    _seed(
        db_session, created["id"], did=all_steps * 60 + none * 60, arms=("treatment",)
    )
    _start(db_session, created["id"])
    on = _results(admin_client, created["id"])
    assert on["sequential_testing"] is None
    assert on["summary"].get("decision") is None
    _start(db_session, created["id"], sequential_testing_enabled=False)
    off = _results(admin_client, created["id"])
    assert on["metrics"][0]["has_significant_result"] is True
    for key in ("recommendation", "recommendation_reason"):
        assert on["summary"][key] == off["summary"][key], key
    assert on["summary"]["recommendation"] == "SHIP_VARIANT"
