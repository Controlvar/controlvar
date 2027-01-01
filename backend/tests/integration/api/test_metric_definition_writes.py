"""A metric's delay, lookback and retention through the API (#2599).

* **One mapping** (M15): each public type, sent to the experiments API and to
  the metric library, is stored as the label and kind
  ``metric_definition.PUBLIC_TYPES`` gives; retention is a conversion with
  kind ``retention``, never a new enum label.
* **Writes and copies** (M19): create, a draft's ``PUT``, clone and a library
  metric's create store the placeholder built from the row's own id, its
  event in its definition; the clone carries the kind and the definition as
  stored and builds its own placeholder; the audit entry names ``metrics`` when
  only a window changed (the design etag is ``test_design_etag.py``'s).
* **A draft's PUT** (M20): a window left out is kept from the stored metric
  of the same name, null clears it, and a single-event metric's definition is
  built again from the ``event_name`` sent.
* **Answers** (M18): every answer shows the public event and type, never the
  placeholder; a ratio written by hand, with a definition no request would
  send, answers its numerator's event with 200 (a ratio sent through the API
  is ``test_ratio_metric_api.py``'s).
* **Refusals** (M12): a retention metric as a guardrail or a bandit's lead,
  a guardrail with a delay or a lookback, retention without a delay or a
  window, a lookback with a window, an event name with the reserved prefix,
  and a retention lead's sample size, each 422 with nothing written.
* **A lost definition** (M17): a placeholder with no definition answers 200
  with ``unavailable_reason`` ``metric_definition_lost`` and an empty event;
  its start answers 422.
* The visual editor's design save reaches the decision criteria's check
  through ``_apply_experiment_update``: a lead it cannot read answers 422,
  never 500.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Iterator, List

import pytest
from sqlalchemy import text

from backend.app.core.config import settings
from backend.app.core.database_config import get_schema_name
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment, Metric, MetricType, Variant
from backend.app.models.library_metric import LibraryMetric
from backend.app.schemas.experiment import GUARDRAIL_RETENTION_REFUSED
from backend.app.services import metric_definition as md
from backend.app.services.analysis_service import AnalysisService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

BASE = "/api/v1/experiments"
LIBRARY = "/api/v1/metric-library"
TWO_VARIANTS = [
    {"name": "control", "is_control": True, "traffic_allocation": 50},
    {"name": "treatment", "is_control": False, "traffic_allocation": 50},
]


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
    for model in (Metric, Variant):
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


RETENTION = {
    "event_name": "visit",
    "metric_type": "retention",
    "delay_hours": 168,
    "conversion_window_hours": 24,
}
#: A ratio (#2599): revenue per visit, its event the numerator's.
RATIO = {
    "event_name": "visit",
    "metric_type": "ratio",
    "definition": {
        "numerator": {"event_name": "visit", "value": "sum"},
        "denominator": {"event_name": "visit", "value": "count"},
    },
}
#: A funnel (#2599): a visit, then a signup.
FUNNEL = {
    "event_name": "visit",
    "metric_type": "funnel",
    "definition": {"steps": ["visit", "signup"]},
}


def _body(*metrics, **fields) -> Dict[str, Any]:
    return {
        "name": f"windows {uuid.uuid4().hex[:8]}",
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


def _answer(answer: Dict[str, Any]) -> Dict[str, tuple]:
    return {
        m["name"]: (
            m["event_name"],
            m["metric_type"],
            m["delay_hours"],
            m["lookback_hours"],
            m["unavailable_reason"],
        )
        for m in answer["metrics"]
    }


def _never_a_placeholder(answer: Any) -> None:
    assert md.PLACEHOLDER_PREFIX not in json.dumps(answer), answer


# --- M15: one mapping ---------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("public", sorted(md.PUBLIC_TYPES))
def test_each_public_type_is_stored_by_the_one_mapping(
    admin_client, db_session, made, public
):
    fields = (
        dict(RETENTION)
        if public == "retention"
        else dict(RATIO)
        if public == "ratio"
        else dict(FUNNEL)
        if public == "funnel"
        else {"metric_type": public}
    )
    created = _create(admin_client, made, _metric("Metric", is_primary=True, **fields))
    (row,) = _rows(db_session, created["id"]).values()
    label, kind = md.PUBLIC_TYPES[public]
    assert (row.metric_type, row.kind) == (label, kind)
    assert created["metrics"][0]["metric_type"] == public
    library = admin_client.post(
        LIBRARY,
        json={
            "name": f"Library {uuid.uuid4().hex[:8]}",
            "event_name": "visit",
            **fields,
        },
    )
    assert library.status_code == 201, library.text
    made.append(uuid.UUID(library.json()["id"]))
    db_session.expire_all()
    stored = db_session.get(LibraryMetric, uuid.UUID(library.json()["id"]))
    assert (stored.metric_type, stored.kind) == (label.value, kind)
    assert library.json()["metric_type"] == public
    assert library.json()["event_name"] == fields.get("event_name", "visit")


# --- M19: writes and copies ---------------------------------------------------------


@pytest.mark.regression
def test_create_put_clone_and_library_store_their_own_placeholder(
    admin_client, db_session, made
):
    created = _create(
        admin_client,
        made,
        _metric("Delayed", is_primary=True, delay_hours=24, conversion_window_hours=24),
        _metric("Retained", **RETENTION),
        _metric("Plain"),
    )
    _never_a_placeholder(created)
    rows = _rows(db_session, created["id"])
    for name, event in (("Delayed", "purchase"), ("Retained", "visit")):
        row = rows[name]
        assert row.event_name == md.placeholder(row.id), name
        assert row.definition == {"event_name": event}, name
    assert (rows["Plain"].event_name, rows["Plain"].definition) == ("purchase", None)
    assert rows["Retained"].kind == "retention" and rows["Delayed"].kind is None

    first_id = rows["Delayed"].id
    same = admin_client.put(
        f"{BASE}/{created['id']}",
        json={
            "metrics": [
                _metric(
                    "Delayed",
                    is_primary=True,
                    delay_hours=24,
                    conversion_window_hours=24,
                ),
                _metric("Retained", **RETENTION),
                _metric("Plain"),
            ]
        },
    )
    assert same.status_code == 200, same.text
    again = _rows(db_session, created["id"])
    assert again["Delayed"].id != first_id
    assert again["Delayed"].event_name == md.placeholder(again["Delayed"].id)
    # The design etag of a visual draft hashes the public event, so a save
    # like this one keeps it: test_design_etag.py.

    clone = admin_client.post(f"{BASE}/{created['id']}/clone")
    assert clone.status_code in (200, 201), clone.text
    made.append(uuid.UUID(clone.json()["id"]))
    copies = _rows(db_session, clone.json()["id"])
    for name in ("Delayed", "Retained", "Plain"):
        source, copy = again[name], copies[name]
        assert (copy.kind, copy.definition, copy.delay_hours, copy.lookback_hours) == (
            source.kind,
            source.definition,
            source.delay_hours,
            source.lookback_hours,
        ), name
    assert copies["Delayed"].event_name == md.placeholder(copies["Delayed"].id)
    assert copies["Delayed"].event_name != again["Delayed"].event_name
    assert _answer(clone.json()) == _answer(same.json())

    library = admin_client.post(
        LIBRARY,
        json={
            "name": f"Library {uuid.uuid4().hex[:8]}",
            "event_name": "purchase",
            "delay_hours": 48,
        },
    )
    assert library.status_code == 201, library.text
    made.append(uuid.UUID(library.json()["id"]))
    db_session.expire_all()
    row = db_session.get(LibraryMetric, uuid.UUID(library.json()["id"]))
    assert row.event_name == md.placeholder(row.id)
    assert (row.definition, row.delay_hours) == ({"event_name": "purchase"}, 48)
    assert library.json()["event_name"] == "purchase"


@pytest.mark.regression
def test_a_put_changing_only_a_delay_is_audited(admin_client, db_session, made):
    created = _create(admin_client, made, _metric("Delayed", is_primary=True))
    put = admin_client.put(
        f"{BASE}/{created['id']}",
        json={"metrics": [_metric("Delayed", is_primary=True, delay_hours=24)]},
    )
    assert put.status_code == 200, put.text
    db_session.expire_all()
    (entry,) = (
        db_session.query(AuditLog)
        .filter(
            AuditLog.entity_id == uuid.UUID(created["id"]),
            AuditLog.action_type == "experiment_update",
        )
        .all()
    )
    assert json.loads(entry.new_value) == {"changed_fields": ["metrics"]}
    _never_a_placeholder(entry.new_value)


# --- M20: a draft's PUT -------------------------------------------------------------


@pytest.mark.regression
def test_a_draft_put_keeps_what_it_leaves_out_and_clears_what_it_nulls(
    admin_client, db_session, made
):
    created = _create(
        admin_client,
        made,
        _metric("Delayed", is_primary=True, delay_hours=24),
        _metric("Looked", lookback_hours=168),
    )
    # The old dashboard's save: the metrics without the new fields.
    kept = admin_client.put(
        f"{BASE}/{created['id']}",
        json={"metrics": [_metric("Delayed", is_primary=True), _metric("Looked")]},
    )
    assert kept.status_code == 200, kept.text
    rows = _rows(db_session, created["id"])
    assert (rows["Delayed"].delay_hours, rows["Looked"].lookback_hours) == (24, 168)
    assert _answer(kept.json())["Delayed"][2] == 24

    renamed = admin_client.put(
        f"{BASE}/{created['id']}",
        json={
            "metrics": [
                _metric("Delayed", is_primary=True, event_name="checkout"),
                _metric("Looked", lookback_hours=None),
            ]
        },
    )
    assert renamed.status_code == 200, renamed.text
    rows = _rows(db_session, created["id"])
    assert rows["Delayed"].definition == {"event_name": "checkout"}
    assert AnalysisService.lead_metric(SimpleExperiment(rows)).name == "Delayed"
    from backend.app.services.metric_kinds import analysis_event_name

    assert analysis_event_name(rows["Delayed"]) == "checkout"
    assert rows["Looked"].lookback_hours is None
    assert rows["Looked"].event_name == "purchase", "no new setting: the real event"


class SimpleExperiment:
    def __init__(self, rows):
        self.metric_definitions = list(rows.values())


# --- M18: answers -------------------------------------------------------------------


@pytest.mark.regression
def test_every_answer_shows_the_public_event_never_the_placeholder(
    admin_client, db_session, made
):
    created = _create(
        admin_client,
        made,
        _metric("Delayed", is_primary=True, delay_hours=24),
        _metric("Retained", **RETENTION),
    )
    read = admin_client.get(f"{BASE}/{created['id']}")
    assert read.status_code == 200, read.text
    _never_a_placeholder(read.json())
    assert _answer(read.json()) == {
        "Delayed": ("purchase", "conversion", 24, None, None),
        "Retained": ("visit", "retention", 168, None, None),
    }
    listed = admin_client.get(f"{BASE}/", params={"search": created["name"]})
    assert listed.status_code == 200, listed.text
    _never_a_placeholder(listed.json())

    # A ratio stored by a later version: this version answers its numerator.
    row = _rows(db_session, created["id"])["Retained"]
    db_session.execute(
        text(
            f"UPDATE {get_schema_name()}.metrics SET kind = 'ratio', "
            "metric_type = 'COUNT', definition = CAST(:d AS jsonb) WHERE id = :id"
        ),
        {"d": json.dumps({"numerator": {"event_name": "order"}}), "id": row.id},
    )
    db_session.commit()
    read = admin_client.get(f"{BASE}/{created['id']}")
    assert read.status_code == 200, read.text
    assert _answer(read.json())["Retained"][:2] == ("order", "ratio")
    _never_a_placeholder(read.json())


# --- M12 and the window rules: refusals ------------------------------------------------


def _refused(response, loc, message=None):
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [d["loc"] for d in detail] == [loc], detail
    if message is not None:
        assert message in detail[0]["msg"], detail


@pytest.mark.regression
def test_new_types_and_windows_are_refused_where_they_cannot_be_read(
    admin_client, db_session, made
):
    guarded = {"guardrail": {"max_harm_percent": 5, "action": "alert"}}
    # (metrics, other fields, where, and for some the sentence: a retention
    # guardrail also has a delay, so it is told why with its own sentence.)
    cases = [
        (
            [_metric("R", **RETENTION, **guarded)],
            {},
            ["body", "metrics", 0, "guardrail"],
            GUARDRAIL_RETENTION_REFUSED,
        ),
        (
            [_metric("D", delay_hours=24, **guarded)],
            {},
            ["body", "metrics", 0, "guardrail"],
            md.GUARDRAIL_WITH_WINDOWS,
        ),
        (
            [_metric("L", lookback_hours=24, **guarded)],
            {},
            ["body", "metrics", 0, "guardrail"],
            md.GUARDRAIL_WITH_WINDOWS,
        ),
        (
            [_metric("R", metric_type="retention", conversion_window_hours=24)],
            {},
            ["body", "metrics", 0, "delay_hours"],
        ),
        (
            [_metric("R", metric_type="retention", delay_hours=24)],
            {},
            ["body", "metrics", 0, "conversion_window_hours"],
        ),
        (
            [_metric("R", **RETENTION, lookback_hours=24)],
            {},
            ["body", "metrics", 0, "lookback_hours"],
        ),
        (
            [_metric("L", lookback_hours=24, conversion_window_hours=24)],
            {},
            ["body", "metrics", 0, "lookback_hours"],
        ),
        (
            [_metric("X", event_name="reserved::metric:x")],
            {},
            ["body", "metrics", 0, "event_name"],
        ),
        (
            [_metric("R", is_primary=True, **RETENTION)],
            {"optimization_type": "thompson_sampling"},
            ["body", "metrics", 0, "metric_type"],
        ),
    ]
    before = db_session.query(Experiment).count()
    for metrics, fields, loc, *message in cases:
        _refused(
            admin_client.post(f"{BASE}/", json=_body(*metrics, **fields)), loc, *message
        )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before

    # A draft's PUT, after its windows are carried over: a window sent to a
    # metric that keeps a stored lookback.
    created = _create(admin_client, made, _metric("L", lookback_hours=24))
    _refused(
        admin_client.put(
            f"{BASE}/{created['id']}",
            json={"metrics": [_metric("L", conversion_window_hours=24)]},
        ),
        ["body", "metrics", 0, "lookback_hours"],
        md.LOOKBACK_WITH_WINDOW,
    )
    assert _rows(db_session, created["id"])["L"].lookback_hours == 24
    # A bandit sent to a draft whose stored lead is retention.
    retained = _create(admin_client, made, _metric("R", is_primary=True, **RETENTION))
    _refused(
        admin_client.put(
            f"{BASE}/{retained['id']}", json={"optimization_type": "thompson_sampling"}
        ),
        ["body", "optimization_type"],
    )
    # A retention lead's sample size: the plan reads a mean or a proportion.
    sample = admin_client.get(f"/api/v1/results/{retained['id']}/sample-size")
    assert sample.status_code == 422, sample.text
    assert sample.json()["unavailable_reason"] == "metric_kind_not_analysed"
    # The library's own rules.
    _refused(
        admin_client.post(
            LIBRARY,
            json={
                "name": f"L {uuid.uuid4().hex[:6]}",
                **RETENTION,
                "lookback_hours": 1,
            },
        ),
        ["body", "lookback_hours"],
    )


# --- M17: a lost definition -----------------------------------------------------------


@pytest.mark.regression
def test_a_lost_definition_answers_its_reason_and_cannot_start(
    admin_client, db_session, made
):
    created = _create(
        admin_client,
        made,
        _metric("Delayed", is_primary=True, delay_hours=24),
        _metric("Lost", delay_hours=24),
    )
    row = _rows(db_session, created["id"])["Lost"]
    # What an older release's draft save leaves: the placeholder, no definition.
    db_session.execute(
        text(
            f"UPDATE {get_schema_name()}.metrics SET definition = NULL, "
            "delay_hours = NULL WHERE id = :id"
        ),
        {"id": row.id},
    )
    db_session.commit()
    read = admin_client.get(f"{BASE}/{created['id']}")
    assert read.status_code == 200, read.text
    answered = _answer(read.json())
    assert answered["Lost"] == ("", "conversion", None, None, "metric_definition_lost")
    assert answered["Delayed"][4] is None, "a delayed conversion is not lost"
    started = admin_client.post(f"{BASE}/{created['id']}/start")
    assert started.status_code == 422, started.text
    assert started.json()["unavailable_reason"] == "metric_definition_lost"
    db_session.expire_all()
    assert db_session.get(Experiment, uuid.UUID(created["id"])).status.value == "draft"
    # Sending it back as answered is refused: an event name has a character.
    back = admin_client.put(
        f"{BASE}/{created['id']}",
        json={"metrics": list(read.json()["metrics"])},
    )
    assert back.status_code == 422, back.text


# --- the visual editor's save and the criteria's lead -----------------------------------


def test_a_draft_put_answers_422_for_a_lead_the_criteria_cannot_read(
    admin_client, db_session, made, monkeypatch
):
    """A draft's PUT judges the stored decision criteria with the lead it
    would leave (``_criteria_problem``, inside ``_apply_experiment_update``):
    a lead the classification is made to refuse (as it refuses a kind of a
    later version) is refused with the criteria's own 422 at ``decision_criteria``, never a 500, and nothing is written. The
    visual editor's save is
    ``test_editor_save_criteria_lead.py``."""
    from backend.app.api.v1.endpoints import experiments as route
    from backend.app.services.metric_kinds import MetricKindRefused

    created = _create(
        admin_client,
        made,
        _metric("Lead", is_primary=True),
        decision_criteria={"min_runtime_days": 7},
    )

    def refuse(lead):
        raise MetricKindRefused("mystery")

    monkeypatch.setattr(route, "analysed_as_share", refuse)
    problem = route._criteria_problem(
        {"min_runtime_days": 7}, "fixed", [_metric("Lead", is_primary=True)]
    )
    assert problem == route.DECISION_CRITERIA_LEAD_NOT_DECIDED
    put = admin_client.put(
        f"{BASE}/{created['id']}",
        json={"metrics": [_metric("Lead", is_primary=True, event_name="other")]},
    )
    assert put.status_code == 422, put.text
    assert put.json()["detail"][0]["msg"] == route.DECISION_CRITERIA_LEAD_NOT_DECIDED
    assert _rows(db_session, created["id"])["Lead"].event_name == "purchase"


# --- an earlier release never says ship or keep from a lead it reads as zero ------------

ABSOLUTE = {"target_effect": {"kind": "absolute", "value": 0.02}, "min_runtime_days": 7}
RELATIVE = {"target_effect": {"kind": "relative", "value": 0.05}, "min_runtime_days": 7}
ROPE = {"bayesian_enabled": True, "bayesian_config": {"rope": [-0.01, 0.01]}}
#: A lead metric of each new setting (each with its placeholder).
NEW_SETTINGS = {
    "delay": {"delay_hours": 24},
    "lookback": {"lookback_hours": 24},
    "retention": RETENTION,
}


def _unchanged(db_session, created, name, **windows):
    rows = _rows(db_session, created["id"])
    for field, value in windows.items():
        assert getattr(rows[name], field) == value, (field, rows[name])


@pytest.mark.regression
@pytest.mark.parametrize("setting", list(NEW_SETTINGS))
def test_an_absolute_target_or_a_rope_is_refused_on_a_lead_with_a_new_setting(
    admin_client, db_session, made, setting
):
    """A lead metric with a delay, a lookback or retention reads as zero in
    every arm on an earlier release, where an absolute target or a ROPE is
    met by zero against zero. A create with either answers 422 at
    ``decision_criteria`` or ``bayesian_config``, and nothing is stored; a
    relative target, no target and no ROPE are taken."""
    from backend.app.api.v1.endpoints import experiments as route

    lead = _metric("Lead", is_primary=True, **NEW_SETTINGS[setting])
    before = db_session.query(Experiment).count()
    _refused(
        admin_client.post(f"{BASE}/", json=_body(lead, decision_criteria=ABSOLUTE)),
        ["body", "decision_criteria"],
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    )
    _refused(
        admin_client.post(f"{BASE}/", json=_body(lead, **ROPE)),
        ["body", "bayesian_config"],
        route.ROPE_ON_NEW_SETTING,
    )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before
    _create(admin_client, made, lead, decision_criteria=RELATIVE)
    _create(admin_client, made, lead, decision_criteria={"min_runtime_days": 7})
    _create(admin_client, made, lead, bayesian_enabled=True)
    # A secondary metric's setting is not the lead's.
    _create(
        admin_client,
        made,
        _metric("Plain", is_primary=True),
        _metric("Other", **NEW_SETTINGS[setting]),
        decision_criteria=ABSOLUTE,
        **ROPE,
    )


@pytest.mark.regression
def test_a_ratio_lead_keeps_an_absolute_target_and_a_rope_unless_it_has_a_window(
    admin_client, db_session, made
):
    """A ratio lead (#2599) may carry an absolute target and a ROPE: an
    earlier release reads a ratio by its stored label, as a count, a mean of 0
    for every user with no spread, which neither meets. Taken on a create and
    on a draft's PUT, where the lead is judged as stored. A ratio lead with a
    delay or a lookback is refused as any lead with one is, at the same field
    with the same sentence, and nothing is stored."""
    from backend.app.api.v1.endpoints import experiments as route

    ratio = _metric("Lead", is_primary=True, **RATIO)
    _create(admin_client, made, ratio, decision_criteria=ABSOLUTE)
    _create(admin_client, made, ratio, **ROPE)
    draft = _create(admin_client, made, ratio)
    response = admin_client.put(
        f"{BASE}/{draft['id']}", json={"decision_criteria": ABSOLUTE, **ROPE}
    )
    assert response.status_code == 200, response.text
    db_session.expire_all()
    stored = db_session.get(Experiment, uuid.UUID(draft["id"]))
    assert stored.decision_criteria["target_effect"]["kind"] == "absolute"
    assert (stored.bayesian_config or {}).get("rope") == [-0.01, 0.01]

    before = db_session.query(Experiment).count()
    for setting in ("delay", "lookback"):
        windowed = _metric("Lead", is_primary=True, **RATIO, **NEW_SETTINGS[setting])
        _refused(
            admin_client.post(
                f"{BASE}/", json=_body(windowed, decision_criteria=ABSOLUTE)
            ),
            ["body", "decision_criteria"],
            route.ABSOLUTE_TARGET_ON_NEW_SETTING,
        )
        _refused(
            admin_client.post(f"{BASE}/", json=_body(windowed, **ROPE)),
            ["body", "bayesian_config"],
            route.ROPE_ON_NEW_SETTING,
        )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before


@pytest.mark.regression
def test_a_draft_put_refuses_them_in_either_order_judging_the_lead_as_stored(
    admin_client, db_session, made
):
    """A draft's PUT is judged on what it leaves (#2599): the lead as stored,
    after a window left out is carried over and after a change of primary.
    Metrics with a delay on the lead sent to a draft with an absolute target
    or a ROPE, an absolute target or a ROPE sent to a draft whose lead has a
    delay, the same lead sent without ``delay_hours`` (the old dashboard's
    body, which keeps the stored delay) with an absolute target, with
    Bayesian analysis and a ROPE, or with a bandit, and a change of primary
    to a metric with a delay: each 422, nothing written."""
    from backend.app.api.v1.endpoints import experiments as route

    plain = _create(
        admin_client, made, _metric("Lead", is_primary=True), decision_criteria=ABSOLUTE
    )
    _refused(
        admin_client.put(
            f"{BASE}/{plain['id']}",
            json={"metrics": [_metric("Lead", is_primary=True, delay_hours=24)]},
        ),
        ["body", "decision_criteria"],
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    )
    _unchanged(db_session, plain, "Lead", delay_hours=None)
    roped = _create(admin_client, made, _metric("Lead", is_primary=True), **ROPE)
    _refused(
        admin_client.put(
            f"{BASE}/{roped['id']}",
            json={"metrics": [_metric("Lead", is_primary=True, delay_hours=24)]},
        ),
        ["body", "bayesian_config"],
        route.ROPE_ON_NEW_SETTING,
    )
    _unchanged(db_session, roped, "Lead", delay_hours=None)

    delayed = _create(
        admin_client, made, _metric("Lead", is_primary=True, delay_hours=24)
    )
    url = f"{BASE}/{delayed['id']}"
    _refused(
        admin_client.put(url, json={"decision_criteria": ABSOLUTE}),
        ["body", "decision_criteria"],
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    )
    _refused(
        admin_client.put(url, json={"bayesian_config": {"rope": [-0.01, 0.01]}}),
        ["body", "bayesian_config"],
        route.ROPE_ON_NEW_SETTING,
    )
    # Judged as stored: the delay the save leaves out is kept, so it counts.
    _refused(
        admin_client.put(
            url,
            json={
                "metrics": [_metric("Lead", is_primary=True)],
                "decision_criteria": ABSOLUTE,
            },
        ),
        ["body", "decision_criteria"],
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    )
    db_session.expire_all()
    stored = db_session.get(Experiment, uuid.UUID(delayed["id"]))
    assert stored.decision_criteria is None
    _unchanged(db_session, delayed, "Lead", delay_hours=24)
    # The ROPE and the bandit are judged as stored too: the old dashboard's
    # body keeps the stored delay, so neither can come in beside it.
    _refused(
        admin_client.put(
            url,
            json={"metrics": [_metric("Lead", is_primary=True)], **ROPE},
        ),
        ["body", "bayesian_config"],
        route.ROPE_ON_NEW_SETTING,
    )
    _refused(
        admin_client.put(
            url,
            json={
                "metrics": [_metric("Lead", is_primary=True)],
                "optimization_type": "thompson_sampling",
            },
        ),
        ["body", "metrics", 0, "delay_hours"],
        route.BANDIT_LEAD_WITH_WINDOWS,
    )
    db_session.expire_all()
    stored = db_session.get(Experiment, uuid.UUID(delayed["id"]))
    assert (stored.bayesian_config or {}).get("rope") is None, stored.bayesian_config
    assert stored.bayesian_enabled is False
    assert (
        str(
            getattr(stored.optimization_type, "value", stored.optimization_type)
            or "fixed"
        )
        == "fixed"
    )
    _unchanged(db_session, delayed, "Lead", delay_hours=24)
    # Null clears the delay: then the absolute target is taken.
    taken = admin_client.put(
        url,
        json={
            "metrics": [_metric("Lead", is_primary=True, delay_hours=None)],
            "decision_criteria": ABSOLUTE,
        },
    )
    assert taken.status_code == 200, taken.text

    # A change of primary to a metric with a delay.
    two = _create(
        admin_client,
        made,
        _metric("Lead", is_primary=True),
        _metric("Later", delay_hours=24),
        decision_criteria=ABSOLUTE,
    )
    _refused(
        admin_client.put(
            f"{BASE}/{two['id']}",
            json={
                "metrics": [
                    _metric("Lead", is_primary=False),
                    _metric("Later", is_primary=True),
                ]
            },
        ),
        ["body", "decision_criteria"],
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    )


@pytest.mark.regression
def test_a_bandits_lead_cannot_have_a_delay_or_a_lookback(
    admin_client, db_session, made
):
    """An earlier release counts a lead with a delay or a lookback as no
    conversion, and a bandit allocates traffic by it (#2599). A bandit with
    such a lead answers 422 at the lead's window on a create and on a PUT
    that sends the metrics with the window, and at ``optimization_type``
    when a bandit is sent alone to a draft whose lead has one; nothing is
    written. A PUT that sends the metrics without the stored window keeps
    it and is refused too: that case is
    ``test_a_draft_put_refuses_them_in_either_order_judging_the_lead_as_stored``.
    A secondary metric's window is taken."""
    from backend.app.api.v1.endpoints import experiments as route

    bandit = {"optimization_type": "thompson_sampling"}
    before = db_session.query(Experiment).count()
    for field in ("delay_hours", "lookback_hours"):
        _refused(
            admin_client.post(
                f"{BASE}/",
                json=_body(_metric("Lead", is_primary=True, **{field: 24}), **bandit),
            ),
            ["body", "metrics", 0, field],
            route.BANDIT_LEAD_WITH_WINDOWS,
        )
    db_session.expire_all()
    assert db_session.query(Experiment).count() == before

    delayed = _create(
        admin_client, made, _metric("Lead", is_primary=True, delay_hours=24)
    )
    _refused(
        admin_client.put(f"{BASE}/{delayed['id']}", json=bandit),
        ["body", "optimization_type"],
        route.BANDIT_LEAD_WITH_WINDOWS,
    )
    db_session.expire_all()
    stored = db_session.get(Experiment, uuid.UUID(delayed["id"]))
    assert (
        str(
            getattr(stored.optimization_type, "value", stored.optimization_type)
            or "fixed"
        )
        == "fixed"
    )

    allocating = _create(
        admin_client,
        made,
        _metric("Lead", is_primary=True),
        _metric("Later", delay_hours=24),
        **bandit,
    )
    _refused(
        admin_client.put(
            f"{BASE}/{allocating['id']}",
            json={"metrics": [_metric("Lead", is_primary=True, lookback_hours=24)]},
        ),
        ["body", "metrics", 0, "lookback_hours"],
        route.BANDIT_LEAD_WITH_WINDOWS,
    )
    _unchanged(db_session, allocating, "Lead", lookback_hours=None)
