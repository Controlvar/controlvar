"""A metric's guardrail through the experiments API (#2218, beta).

``guardrail`` on a metric (``max_harm_percent``, ``action``, ``min_users``)
is written by every writer of a metric and read back by every answer:

* create, a draft's ``PUT``, clone and the visual editor's save each store
  it, one ``guardrails`` row per metric, and ``GET``, the list and each of
  those answer it with its last check (``state``, ``reason``,
  ``checked_at``, ``reading``, ``acted_at``, ``action_result``);
* a ``PUT`` replaces the metrics, so a metric sent without it has none;
  a body read back from ``GET`` is taken as it is (the response-only keys
  are dropped), and any other key is refused;
* clone copies the definition with a fresh state;
* a visual draft's ``design_etag`` moves when its guardrail does.

Each refusal is a 422 with one fixed sentence at the field: ``roll_back``,
a revenue, count, duration or custom metric's ``pause``, a bandit (on create,
or on a draft's update that sends ``metrics`` or ``optimization_type``: both
are fixed after draft, so outside it a superuser gets their 400 first),
out-of-range numbers and anything but a number (``true``,
``1000.0`` and ``"1000"`` as ``min_users``), and none of them repeats what
was sent. ADMIN and DEVELOPER set guardrails, ANALYST and VIEWER cannot, and
once the experiment leaves draft nobody changes them.

A page of experiments reads every guardrail it answers in one query.

Planted defects, each red here: the update path dropping the body's
guardrail (``0 != 1``); a default ``relationship()`` from Metric to
Guardrail (a draft ``PUT`` answers 500, the one-parent check); each refusal
removed; a list that reads each experiment's guardrails on its own.
"""

from __future__ import annotations

import json
import secrets
import uuid
from typing import Any, Dict, Iterator, List, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text, update
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.db import request_sessions
from backend.app.main import app
from backend.app.models.experiment import Experiment, ExperimentStatus, Metric
from backend.app.models.guardrail import Guardrail
from backend.app.models.user import UserRole
from backend.app.schemas.experiment import (
    GUARDRAIL_MEAN_METRIC_ALERT_ONLY,
    GUARDRAIL_ON_BANDIT_REFUSED,
    GUARDRAIL_ROLL_BACK_REFUSED,
)
from backend.tests.integration.api.route_helpers import auth, make_user

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
SESSIONS = "/api/v1/visual-editor/sessions"
DESIGN = f"{SESSIONS}/current/experiment"
CLAIM = "/api/v1/visual-editor/tickets/claim"
PREFIX = "guard2218w-"
TAG = "guard2218w"
SCHEMA = "test_experimentation"
SHOP = "https://shop.example.com"
DASHBOARD = "https://dash.example.com"

GUARDRAIL = {"max_harm_percent": 2.0, "action": "pause", "min_users": 500}
#: A metric's ``guardrail`` as every answer gives it.
RESPONSE_KEYS = {
    "max_harm_percent",
    "action",
    "min_users",
    "state",
    "reason",
    "checked_at",
    "reading",
    "acted_at",
    "action_result",
}
FRESH = {
    "state": "not_measured",
    "reason": "not_checked_yet",
    "checked_at": None,
    "reading": None,
    "acted_at": None,
    "action_result": None,
}
PAGE = {"match": "prefix", "url": f"{SHOP}/"}
VISUAL = {
    "version": 1,
    "editor_url": f"{SHOP}/start",
    "pages": [PAGE],
    "goals": [
        {"event_name": "purchase", "kind": "click", "selector": "#buy", "page": PAGE}
    ],
}


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "BACKEND_CORS_ORIGINS", [])
    monkeypatch.setattr(settings, "CORS_ORIGINS", [SHOP])
    monkeypatch.setattr(settings, "DASHBOARD_ORIGINS", [DASHBOARD])
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", None)


def _session(db_session):
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)
    session = factory()
    session.execute(text(f"SET search_path TO {SCHEMA}"))
    return session


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    session = _session(db_session)
    try:
        # The metrics, and so their guardrails, go with the experiments.
        session.execute(
            text("DELETE FROM experiments WHERE name LIKE :p"), {"p": f"{PREFIX}%"}
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture
def client(db_session) -> Iterator[TestClient]:
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    async def registering_get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        request_sessions.register(session)
        try:
            yield session
        finally:
            try:
                session.close()
            finally:
                request_sessions.unregister(session)

    app.dependency_overrides[deps.get_db] = registering_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag=TAG)


def _metric(name: str, guardrail: Any = None, **fields) -> Dict[str, Any]:
    metric = {
        "name": name,
        "event_name": "purchase",
        "metric_type": "conversion",
        **fields,
    }
    if guardrail is not None:
        metric["guardrail"] = guardrail
    return metric


def _body(*metrics: Dict[str, Any], **fields) -> Dict[str, Any]:
    return {
        "name": f"{PREFIX}{uuid.uuid4().hex[:8]}",
        "experiment_type": "a_b",
        "variants": [
            {"name": "Control", "is_control": True, "traffic_allocation": 50},
            {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": list(metrics),
        **fields,
    }


def _create(client, user, *metrics, **fields) -> Dict[str, Any]:
    response = client.post(
        f"{EXPERIMENTS}/", json=_body(*metrics, **fields), headers=auth(user)
    )
    assert response.status_code == 201, response.text
    return response.json()


def _answered(answer: Dict[str, Any]) -> Dict[str, Optional[Dict[str, Any]]]:
    return {m["name"]: m["guardrail"] for m in answer["metrics"]}


def _stored(db_session, experiment_id) -> Dict[str, Any]:
    """Each metric's stored guardrail definition, by metric name."""
    session = _session(db_session)
    try:
        rows = (
            session.query(Metric.name, Guardrail)
            .outerjoin(Guardrail, Guardrail.metric_id == Metric.id)
            .filter(Metric.experiment_id == uuid.UUID(str(experiment_id)))
            .all()
        )
        return {
            name: None
            if row is None
            else (row.max_harm_percent, row.action, row.min_users)
            for name, row in rows
        }
    finally:
        session.close()


def _guardrail_rows(db_session, experiment_id) -> int:
    session = _session(db_session)
    try:
        return session.execute(
            text(
                "SELECT count(*) FROM guardrails g JOIN metrics m "
                "ON m.id = g.metric_id WHERE m.experiment_id = :e"
            ),
            {"e": str(experiment_id)},
        ).scalar_one()
    finally:
        session.close()


def _as_sent(metric: Dict[str, Any]) -> Dict[str, Any]:
    """A metric of an answer as a PUT takes it back."""
    return {
        k: v
        for k, v in metric.items()
        if k not in ("id", "experiment_id", "created_at", "updated_at")
    }


def _set_status(db_session, experiment_id, status: ExperimentStatus) -> None:
    session = _session(db_session)
    try:
        session.execute(
            update(Experiment)
            .where(Experiment.id == uuid.UUID(str(experiment_id)))
            .values(status=status)
        )
        session.commit()
    finally:
        session.close()


# --- every writer carries it -------------------------------------------------------


def test_create_put_get_list_and_clone_carry_the_guardrail(
    client, db_session, developer
):
    created = _create(
        client,
        developer,
        _metric("Checkout", GUARDRAIL, is_primary=True),
        _metric("Signup"),
    )
    experiment_id = created["id"]
    answered = _answered(created)
    assert set(answered["Checkout"]) == RESPONSE_KEYS
    assert answered == {"Checkout": {**GUARDRAIL, **FRESH}, "Signup": None}
    assert _stored(db_session, experiment_id) == {
        "Checkout": (2.0, "pause", 500),
        "Signup": None,
    }

    read = client.get(f"{EXPERIMENTS}/{experiment_id}", headers=auth(developer))
    assert read.status_code == 200, read.text
    assert _answered(read.json()) == answered
    listed = client.get(
        f"{EXPERIMENTS}/", params={"search": created["name"]}, headers=auth(developer)
    )
    assert listed.status_code == 200, listed.text
    (item,) = [i for i in listed.json()["items"] if i["id"] == experiment_id]
    assert _answered(item) == answered

    put = client.put(
        f"{EXPERIMENTS}/{experiment_id}",
        json={
            "metrics": [
                _metric("Checkout", {"max_harm_percent": 5}, is_primary=True),
                _metric("Signup", {"max_harm_percent": 1.5, "min_users": 100}),
            ]
        },
        headers=auth(developer),
    )
    assert put.status_code == 200, put.text
    changed = {"Checkout": (5.0, "alert", 1000), "Signup": (1.5, "alert", 100)}
    assert _stored(db_session, experiment_id) == changed
    assert _guardrail_rows(db_session, experiment_id) == 2

    # A guardrail's last check, as the scheduler writes it, is not cloned.
    session = _session(db_session)
    session.execute(
        text(
            "UPDATE guardrails SET state = 'breached', reason = NULL, "
            "reading = '{\"margin\": 1.0}', checked_at = now(), alerted = "
            "'breached' WHERE metric_id IN (SELECT id FROM metrics WHERE "
            "experiment_id = :e)"
        ),
        {"e": experiment_id},
    )
    session.commit()
    session.close()
    clone = client.post(f"{EXPERIMENTS}/{experiment_id}/clone", headers=auth(developer))
    assert clone.status_code in (200, 201), clone.text
    assert _stored(db_session, clone.json()["id"]) == changed
    assert _answered(clone.json()) == {
        "Checkout": {
            "max_harm_percent": 5.0,
            "action": "alert",
            "min_users": 1000,
            **FRESH,
        },
        "Signup": {
            "max_harm_percent": 1.5,
            "action": "alert",
            "min_users": 100,
            **FRESH,
        },
    }


@pytest.mark.regression
def test_a_put_that_leaves_a_guardrail_out_stores_none_and_one_that_sends_it_keeps_it(
    client, db_session, developer
):
    """A draft's PUT replaces its metrics, guardrails with them: the body's
    guardrail is what the metric has afterwards (the old row went with the
    old metric, in the database)."""
    created = _create(client, developer, _metric("Checkout", GUARDRAIL))
    kept = client.put(
        f"{EXPERIMENTS}/{created['id']}",
        json={"metrics": [_metric("Checkout", GUARDRAIL, description="new")]},
        headers=auth(developer),
    )
    assert kept.status_code == 200, kept.text
    assert _guardrail_rows(db_session, created["id"]) == 1
    left_out = client.put(
        f"{EXPERIMENTS}/{created['id']}",
        json={"metrics": [_metric("Checkout")]},
        headers=auth(developer),
    )
    assert left_out.status_code == 200, left_out.text
    assert _guardrail_rows(db_session, created["id"]) == 0
    assert _answered(left_out.json()) == {"Checkout": None}


def test_a_get_then_put_of_a_draft_keeps_its_guardrail(client, db_session, developer):
    created = _create(client, developer, _metric("Checkout", GUARDRAIL))
    read = client.get(f"{EXPERIMENTS}/{created['id']}", headers=auth(developer))
    sent = [_as_sent(m) for m in read.json()["metrics"]]
    assert set(sent[0]["guardrail"]) == RESPONSE_KEYS
    put = client.put(
        f"{EXPERIMENTS}/{created['id']}",
        json={"metrics": sent},
        headers=auth(developer),
    )
    assert put.status_code == 200, put.text
    assert _stored(db_session, created["id"]) == {"Checkout": (2.0, "pause", 500)}


def test_a_key_a_guardrail_does_not_have_is_refused(client, db_session, developer):
    created = _create(client, developer, _metric("Checkout"))
    refused = client.put(
        f"{EXPERIMENTS}/{created['id']}",
        json={"metrics": [_metric("Checkout", {"max_harm_pct": 2})]},
        headers=auth(developer),
    )
    assert refused.status_code == 422, refused.text
    locs = {tuple(e["loc"]): e["msg"] for e in refused.json()["detail"]}
    assert locs[("body", "metrics", 0, "guardrail", "max_harm_pct")] == (
        "Extra inputs are not permitted"
    )
    assert _guardrail_rows(db_session, created["id"]) == 0


# --- the refusals ---------------------------------------------------------------

#: (guardrail as raw JSON text, metric type, the field, the message)
REFUSED = [
    (
        '{"max_harm_percent": 2, "action": "roll_back"}',
        "conversion",
        "action",
        "Value error, " + GUARDRAIL_ROLL_BACK_REFUSED,
    ),
    (
        '{"max_harm_percent": 2, "action": "pause"}',
        "revenue",
        None,
        "Value error, " + GUARDRAIL_MEAN_METRIC_ALERT_ONLY,
    ),
    (
        '{"max_harm_percent": 2, "action": "pause"}',
        "count",
        None,
        "Value error, " + GUARDRAIL_MEAN_METRIC_ALERT_ONLY,
    ),
    (
        '{"max_harm_percent": 2, "min_users": true}',
        "conversion",
        "min_users",
        "Value error, min_users must be an integer from 100 to 1,000,000",
    ),
    (
        '{"max_harm_percent": 2, "min_users": 1000.0}',
        "conversion",
        "min_users",
        "Value error, min_users must be an integer from 100 to 1,000,000",
    ),
    (
        '{"max_harm_percent": 2, "min_users": "1000"}',
        "conversion",
        "min_users",
        "Value error, min_users must be an integer from 100 to 1,000,000",
    ),
    (
        '{"max_harm_percent": 2, "min_users": 99}',
        "conversion",
        "min_users",
        "Value error, min_users must be an integer from 100 to 1,000,000",
    ),
    (
        '{"max_harm_percent": true}',
        "conversion",
        "max_harm_percent",
        "Value error, max_harm_percent must be a finite number from 0 to 100",
    ),
    (
        '{"max_harm_percent": 100.5}',
        "conversion",
        "max_harm_percent",
        "Value error, max_harm_percent must be a finite number from 0 to 100",
    ),
    (
        '{"max_harm_percent": "-1"}',
        "conversion",
        "max_harm_percent",
        "Value error, max_harm_percent must be a finite number from 0 to 100",
    ),
]


def _raw(guardrail: str, metric_type: str) -> str:
    """A create body with *guardrail* written into it as raw JSON."""
    body = _body(_metric("Checkout", metric_type=metric_type, guardrail={"x": 1}))
    return json.dumps(body).replace('{"x": 1}', guardrail)


@pytest.mark.parametrize(
    "guardrail, metric_type, field, message",
    REFUSED,
    ids=[f"{r[1]}:{r[0]}" for r in REFUSED],
)
def test_each_refusal_answers_its_one_sentence_at_the_field(
    client, db_session, developer, guardrail, metric_type, field, message
):
    refused = client.post(
        f"{EXPERIMENTS}/",
        content=_raw(guardrail, metric_type),
        headers={**auth(developer), "Content-Type": "application/json"},
    )
    assert refused.status_code == 422, refused.text
    loc = ["body", "metrics", 0, "guardrail"] + ([field] if field else [])
    assert [(e["loc"], e["msg"]) for e in refused.json()["detail"]] == [(loc, message)]
    session = _session(db_session)
    try:
        assert (
            session.query(Experiment)
            .filter(
                Experiment.name.like(f"{PREFIX}%"), Experiment.owner_id == developer.id
            )
            .count()
            == 0
        )
    finally:
        session.close()


@pytest.mark.parametrize("sent", ["NaN", '"NaN"', '"Infinity"', '"1e400"'])
def test_a_number_that_is_not_finite_is_refused(client, developer, sent):
    """As every number field: in the JSON or as a string."""
    refused = client.post(
        f"{EXPERIMENTS}/",
        content=_raw('{"max_harm_percent": %s}' % sent, "conversion"),
        headers={**auth(developer), "Content-Type": "application/json"},
    )
    assert refused.status_code == 422, refused.text
    (error,) = refused.json()["detail"]
    assert error["loc"] == ["body", "metrics", 0, "guardrail", "max_harm_percent"]
    assert error["type"] == "finite_number"


def test_a_number_sent_as_a_string_is_read_as_the_number(client, db_session, developer):
    created = client.post(
        f"{EXPERIMENTS}/",
        content=_raw('{"max_harm_percent": "2.5"}', "conversion"),
        headers={**auth(developer), "Content-Type": "application/json"},
    )
    assert created.status_code == 201, created.text
    assert _stored(db_session, created.json()["id"]) == {
        "Checkout": (2.5, "alert", 1000)
    }


def test_a_refusal_never_repeats_what_was_sent(client, developer):
    sent = "q" * 10_000
    for guardrail in (
        json.dumps({"max_harm_percent": sent}),
        json.dumps({"max_harm_percent": 2, "min_users": sent}),
        json.dumps({"max_harm_percent": 2, "action": sent}),
    ):
        refused = client.post(
            f"{EXPERIMENTS}/",
            content=_raw(guardrail, "conversion"),
            headers={**auth(developer), "Content-Type": "application/json"},
        )
        assert refused.status_code == 422, refused.text
        assert "qqqqqqqq" not in refused.text
        assert len(refused.text) < 1000, len(refused.text)


def test_a_mean_metric_s_guardrail_may_alert(client, db_session, developer):
    created = _create(
        client,
        developer,
        _metric("Revenue", {"max_harm_percent": 2}, metric_type="revenue"),
    )
    assert _stored(db_session, created["id"]) == {"Revenue": (2.0, "alert", 1000)}


# --- a bandit has none ------------------------------------------------------------


def _bandit_refusal(response, loc):
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == [
        {"loc": loc, "msg": GUARDRAIL_ON_BANDIT_REFUSED, "type": "value_error"}
    ]


def test_a_bandit_cannot_have_a_guardrail(client, db_session, developer):
    created_bandit = client.post(
        f"{EXPERIMENTS}/",
        json=_body(
            _metric("Signup"),
            _metric("Checkout", GUARDRAIL),
            optimization_type="thompson_sampling",
        ),
        headers=auth(developer),
    )
    _bandit_refusal(created_bandit, ["body", "metrics", 1, "guardrail"])

    guarded = _create(client, developer, _metric("Checkout", GUARDRAIL))
    to_bandit = client.put(
        f"{EXPERIMENTS}/{guarded['id']}",
        json={"optimization_type": "ucb1"},
        headers=auth(developer),
    )
    _bandit_refusal(to_bandit, ["body", "optimization_type"])

    bandit = _create(
        client, developer, _metric("Checkout"), optimization_type="epsilon_greedy"
    )
    sends_one = client.put(
        f"{EXPERIMENTS}/{bandit['id']}",
        json={"metrics": [_metric("Checkout", GUARDRAIL)]},
        headers=auth(developer),
    )
    _bandit_refusal(sends_one, ["body", "metrics", 0, "guardrail"])
    sends_none = client.put(
        f"{EXPERIMENTS}/{bandit['id']}",
        json={"metrics": [_metric("Checkout", description="none")]},
        headers=auth(developer),
    )
    assert sends_none.status_code == 200, sends_none.text
    assert _stored(db_session, guarded["id"]) == {"Checkout": (2.0, "pause", 500)}


@pytest.mark.regression
def test_a_superuser_cannot_make_a_running_guarded_experiment_a_bandit(
    client, db_session, developer
):
    """A superuser passes the state guard, and ``optimization_type`` is fixed
    after draft (#2532): the field's 400 comes before the guardrail's 422,
    and nothing is written."""
    superuser = make_user(db_session, UserRole.ADMIN, superuser=True, tag=TAG)
    guarded = _create(client, developer, _metric("Checkout", GUARDRAIL))
    _set_status(db_session, guarded["id"], ExperimentStatus.ACTIVE)
    refused = client.put(
        f"{EXPERIMENTS}/{guarded['id']}",
        json={"optimization_type": "thompson_sampling"},
        headers=auth(superuser),
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == (
        "Cannot update optimization_type for experiments in active status"
    )
    assert _stored(db_session, guarded["id"]) == {"Checkout": (2.0, "pause", 500)}
    session = _session(db_session)
    try:
        stored = session.get(Experiment, uuid.UUID(guarded["id"]))
        assert (stored.optimization_type or "fixed") == "fixed"
    finally:
        session.close()


# --- who may set one ----------------------------------------------------------------


@pytest.mark.parametrize(
    "role, can",
    [
        (UserRole.ADMIN, True),
        (UserRole.DEVELOPER, True),
        (UserRole.ANALYST, False),
        (UserRole.VIEWER, False),
    ],
)
def test_each_role_sets_a_guardrail_only_as_it_changes_experiments(
    client, db_session, developer, role, can
):
    user = make_user(db_session, role, superuser=False, tag=TAG)
    created = client.post(
        f"{EXPERIMENTS}/",
        json=_body(_metric("Checkout", GUARDRAIL)),
        headers=auth(user),
    )
    draft = _create(client, developer, _metric("Checkout"))
    put = client.put(
        f"{EXPERIMENTS}/{draft['id']}",
        json={"metrics": [_metric("Checkout", GUARDRAIL)]},
        headers=auth(user),
    )
    if can:
        assert created.status_code == 201, created.text
        assert put.status_code == 200, put.text
        assert _stored(db_session, draft["id"]) == {"Checkout": (2.0, "pause", 500)}
    else:
        assert (created.status_code, put.status_code) == (403, 403)
        assert _stored(db_session, draft["id"]) == {"Checkout": None}


@pytest.mark.parametrize("superuser", [False, True])
def test_after_draft_nobody_changes_a_guardrail(client, db_session, superuser):
    user = make_user(db_session, UserRole.ADMIN, superuser=superuser, tag=TAG)
    guarded = _create(client, user, _metric("Checkout", GUARDRAIL))
    _set_status(db_session, guarded["id"], ExperimentStatus.ACTIVE)
    refused = client.put(
        f"{EXPERIMENTS}/{guarded['id']}",
        json={"metrics": [_metric("Checkout", {"max_harm_percent": 50})]},
        headers=auth(user),
    )
    assert refused.status_code == 400, refused.text
    assert _stored(db_session, guarded["id"]) == {"Checkout": (2.0, "pause", 500)}


# --- the visual editor's save and the design etag ---------------------------------


def _editor_token(client, user, experiment_id: str) -> str:
    minted = client.post(
        f"{EXPERIMENTS}/{experiment_id}/visual/editor-tickets",
        headers={**auth(user), "Origin": DASHBOARD},
    )
    assert minted.status_code == 201, minted.text
    ticket = minted.json()["open_url"].partition("#controlvar-editor=")[2]
    claim = secrets.token_urlsafe(32)
    claimed = client.post(
        CLAIM, json={"ticket": ticket, "claim": claim}, headers={"Origin": SHOP}
    )
    assert claimed.status_code == 201, claimed.text
    opened = client.post(
        SESSIONS,
        json={"claim": claim, "page_origin": SHOP},
        headers={"Origin": DASHBOARD},
    )
    assert opened.status_code == 201, opened.text
    return opened.json()["token"]


def test_the_editor_s_save_carries_the_guardrail_and_moves_the_etag(
    client, db_session, developer
):
    created = _create(
        client,
        developer,
        _metric("Purchase", is_primary=True),
        visual_config=VISUAL,
    )
    experiment_id = created["id"]
    token = _editor_token(client, developer, experiment_id)
    bearer = {"Authorization": f"Bearer {token}", "Origin": DASHBOARD}
    etags = [created["design_etag"]]
    for guardrail in (GUARDRAIL, {**GUARDRAIL, "min_users": 600}, None):
        saved = client.patch(
            DESIGN,
            json={
                "design_etag": etags[-1],
                "metrics": [_metric("Purchase", guardrail, is_primary=True)],
            },
            headers=bearer,
        )
        assert saved.status_code == 200, saved.text
        etags.append(saved.json()["experiment"]["design_etag"])
        stored = _stored(db_session, experiment_id)["Purchase"]
        assert stored == (
            None
            if guardrail is None
            else (
                guardrail["max_harm_percent"],
                guardrail["action"],
                guardrail["min_users"],
            )
        )
        read = client.get(f"{EXPERIMENTS}/{experiment_id}", headers=auth(developer))
        assert read.json()["design_etag"] == etags[-1]
    # Each guardrail change moved the etag; with none it is the first again.
    assert len(set(etags[:3])) == 3, etags
    assert etags[3] == etags[0]


# --- one query for a page -----------------------------------------------------------


def _statements(db_session, call) -> int:
    engine = db_session.get_bind()
    seen: List[str] = []

    def count(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return sum(1 for s in seen if "guardrails" in s)


def test_a_page_reads_the_guardrails_of_all_its_experiments_at_once(
    client, db_session, developer
):
    tag = uuid.uuid4().hex[:8]

    def make(count: int) -> str:
        search = f"{PREFIX}{tag}{count}"
        for _ in range(count):
            body = _body(_metric("Checkout", GUARDRAIL), _metric("Signup"))
            body["name"] = f"{search}-{uuid.uuid4().hex[:6]}"
            response = client.post(
                f"{EXPERIMENTS}/", json=body, headers=auth(developer)
            )
            assert response.status_code == 201, response.text
        return search

    one, three = make(1), make(3)

    def listed(search: str, expected: int):
        def call():
            response = client.get(
                f"{EXPERIMENTS}/", params={"search": search}, headers=auth(developer)
            )
            assert response.status_code == 200, response.text
            items = response.json()["items"]
            assert len(items) == expected
            assert all(_answered(i)["Checkout"] for i in items)

        return call

    assert (
        _statements(db_session, listed(one, 1))
        == _statements(db_session, listed(three, 3))
        == 1
    )
