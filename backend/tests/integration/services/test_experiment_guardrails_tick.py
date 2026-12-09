"""The experiment scheduler checks each metric's guardrail (#2218, beta).

Real rows on PostgreSQL through the real tick
(``ExperimentScheduler.process_scheduled_experiments``) or its pass
(``experiment_guardrails.run_guardrail_pass``), with the real
``NotificationService`` and ``SlackNotifier`` sending through a recording
Slack client and webhook. Each experiment is made through the API, started
by writing its row, and given assignments and events by SQL.

What is held, each with the defect that fails it:

* a planted conversion harm pauses an experiment whose guardrail pauses: one
  ``experiment_pause`` entry and one ``guardrail_breached`` entry naming the
  guardrail, one Slack message and one webhook event naming its metric (the
  act keyed on the wrong action: ``ACTIVE != PAUSED``; a misspelt Slack
  method: ``0 != 1``);
* the same with ``alert`` changes nothing (``PAUSED != ACTIVE``);
* a guardrail on a secondary metric reads that metric: a harm on it alone
  pauses, and a harm on the unguarded primary alone changes nothing (the
  check reading the metric the results list first: ``no_breach`` where
  ``breached`` is expected, and the reverse);
* the tick decides with the check the battery tests: the check answering
  "breached" where the pass looks it up pauses a harmless experiment (the
  pass calling a copy of its own: ``ACTIVE != PAUSED``);
* one action and one alert per episode: four ticks of a held breach, a held
  alert-only breach and a held "not measured" each alert once (no claim:
  ``4 != 1``), and the scheduler's own tick and the process route's, on two
  sessions at once, both measuring before either writes, act once and write
  one entry and send one alert (a claim read in Python before it is written:
  ``2 != 1``);
* a Start after the pause is the person's override: the next tick neither
  pauses nor alerts again, and the guardrail stays ``breached`` (acting
  again: ``PAUSED``);
* an experiment completed while the check runs stays completed (the lock
  read without ``populate_existing``: ``COMPLETED`` overwritten by
  ``PAUSED``);
* each "not measured" reason is exact: a misspelt event and an event received
  25 hours before the tick read ``no_recent_events`` (``created_at`` read in
  place of ``updated_at``: measured); 99 of 100 users read
  ``too_few_users``; a control with no conversion reads ``control_is_zero``
  and its alert gives the treatment's users and value;
* a revenue guardrail alerts on a planted revenue harm and changes nothing,
  with each group's users and largest single user's share; one stored with
  ``pause`` by SQL alerts the same and pauses nothing (the pass acting on the
  stored action alone: ``PAUSED != ACTIVE``);
* ``checked_at`` is the tick's own time (``datetime.now`` in the pass: red),
  and the pass stops at its budget, oldest check first, the rest unchanged,
  with the tick's starts and ends applied (no budget: every guardrail
  checked);
* a check that raises is ``check_failed`` with no reading, in a transaction
  of its own: the guardrail checked before it keeps its state (one
  transaction for both: lost);
* a pass that raises leaves the tick's due start and due end applied (the
  pass before the completion's commit: the end is lost);
* ``reading`` has exactly its keys, at both levels, for each reason.

The database is shared with other tests, so each test reads only the rows it
made, and a pass whose budget or order is tested is narrowed to them.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.scheduler import ExperimentScheduler, experiment_scheduler
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.guardrail import Guardrail
from backend.app.models.user import UserRole
from backend.app.services import experiment_guardrails as eg
from backend.app.services import guardrail_check
from backend.app.services import slack_notifier as slack_module
from backend.app.services.notification_service import NotificationService
from backend.tests.integration.api.route_helpers import auth, make_user

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
PREFIX = "guard2218t-"
TAG = "guard2218t"
SCHEMA = "test_experimentation"
READING_KEYS = {
    "margin",
    "control_users",
    "control_mean",
    "control_largest_user_share",
    "newest_event_at",
    "treatments",
}
TREATMENT_KEYS = {
    "variant_name",
    "users",
    "mean",
    "difference",
    "lower",
    "upper",
    "relative_difference_percent",
    "breached",
    "largest_user_share",
}


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


def _factory(db_session):
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)

    def session():
        s = factory()
        s.execute(text(f"SET search_path TO {SCHEMA}"))
        return s

    return session


@pytest.fixture
def sessions(db_session):
    return _factory(db_session)


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    session = _factory(db_session)()
    try:
        ids = [
            row[0]
            for row in session.execute(
                text("SELECT id FROM experiments WHERE name LIKE :p"),
                {"p": f"{PREFIX}%"},
            )
        ]
        if ids:
            session.execute(
                text("DELETE FROM events WHERE experiment_id = ANY(:ids)"),
                {"ids": ids},
            )
            session.execute(
                text("DELETE FROM audit_logs WHERE entity_id = ANY(:ids)"),
                {"ids": ids},
            )
            session.execute(
                text("DELETE FROM experiments WHERE id = ANY(:ids)"), {"ids": ids}
            )
        session.commit()
    finally:
        session.close()


@pytest.fixture
def client(db_session) -> Iterator[TestClient]:
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    def get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag=TAG)


# --- the world ---------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _experiment(
    client,
    user,
    guardrail: Dict[str, Any],
    *,
    event_name: str = "purchase",
    metric_type: str = "conversion",
    lower_is_better: bool = False,
) -> str:
    """A draft through the API, then started by writing its row."""
    response = client.post(
        f"{EXPERIMENTS}/",
        json={
            "name": f"{PREFIX}{uuid.uuid4().hex[:8]}",
            "experiment_type": "a_b",
            "variants": [
                {"name": "Control", "is_control": True, "traffic_allocation": 50},
                {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
            ],
            "metrics": [
                {
                    "name": "Checkout",
                    "event_name": event_name,
                    "metric_type": metric_type,
                    "is_primary": True,
                    "lower_is_better": lower_is_better,
                    "guardrail": guardrail,
                }
            ],
        },
        headers=auth(user),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _start(sessions, experiment_id: str, **values) -> None:
    session = sessions()
    try:
        session.execute(
            update(Experiment)
            .where(Experiment.id == uuid.UUID(experiment_id))
            .values(
                status=ExperimentStatus.ACTIVE,
                start_date=(_now() - timedelta(days=1)).replace(tzinfo=None),
                **values,
            )
        )
        session.commit()
    finally:
        session.close()


def _variants(sessions, experiment_id: str) -> Dict[str, uuid.UUID]:
    session = sessions()
    try:
        return {
            v.name: v.id
            for v in session.query(Variant).filter(
                Variant.experiment_id == uuid.UUID(experiment_id)
            )
        }
    finally:
        session.close()


def _seed(
    sessions,
    experiment_id: str,
    arm: str,
    users: int,
    converting: int,
    *,
    event_name: str = "purchase",
    value: str = "1.0",
    received: Optional[datetime] = None,
    created: Optional[datetime] = None,
) -> None:
    """*users* assigned to *arm*; the first *converting* send one event each,
    received (``updated_at``) at *received* and stamped (``created_at``)
    *created*, both now by default. *value* is SQL over ``g``, the user's
    number."""
    variant_id = _variants(sessions, experiment_id)[arm]
    received = (received or _now()).astimezone(timezone.utc).replace(tzinfo=None)
    stamped = (created or _now()).astimezone(timezone.utc).isoformat()
    user = f"{experiment_id[:8]}-{arm}-"
    session = sessions()
    try:
        session.execute(
            text(
                "INSERT INTO assignments (id, experiment_id, variant_id, user_id, "
                "created_at, updated_at) SELECT gen_random_uuid(), :e, :v, "
                ":u || g, now(), now() FROM generate_series(1, :n) g"
            ),
            {"e": experiment_id, "v": variant_id, "u": user, "n": users},
        )
        if converting:
            session.execute(
                text(
                    "INSERT INTO events (id, event_type, event_name, user_id, "
                    "experiment_id, variant_id, value, created_at, updated_at) "
                    f"SELECT gen_random_uuid(), :name, :name, :u || g, :e, :v, "
                    f"{value}, :stamped, :received "
                    "FROM generate_series(1, :n) g"
                ),
                {
                    "name": event_name,
                    "u": user,
                    "e": experiment_id,
                    "v": variant_id,
                    "n": converting,
                    "stamped": stamped,
                    "received": received,
                },
            )
        session.commit()
    finally:
        session.close()


def _harm(sessions, experiment_id: str, **kwargs) -> None:
    """A conversion harm: 40% of the control converts, 10% of the treatment."""
    _seed(sessions, experiment_id, "Control", 500, 200, **kwargs)
    _seed(sessions, experiment_id, "Treatment", 500, 50, **kwargs)


def _no_harm(sessions, experiment_id: str) -> None:
    _seed(sessions, experiment_id, "Control", 500, 200)
    _seed(sessions, experiment_id, "Treatment", 500, 200)


def _guardrail(sessions, experiment_id: str) -> Guardrail:
    session = sessions()
    try:
        guardrail_id = session.execute(
            text(
                "SELECT g.id FROM guardrails g JOIN metrics m ON m.id = "
                "g.metric_id WHERE m.experiment_id = :e"
            ),
            {"e": experiment_id},
        ).scalar_one()
        row = session.get(Guardrail, guardrail_id)
        session.expunge(row)
        return row
    finally:
        session.close()


def _status(sessions, experiment_id: str) -> ExperimentStatus:
    session = sessions()
    try:
        return session.get(Experiment, uuid.UUID(experiment_id)).status
    finally:
        session.close()


def _entries(sessions, experiment_id: str, action: str) -> List[AuditLog]:
    session = sessions()
    try:
        return (
            session.query(AuditLog)
            .filter(
                AuditLog.entity_id == uuid.UUID(experiment_id),
                AuditLog.action_type == action,
            )
            .all()
        )
    finally:
        session.close()


class Recording:
    """Slack's client and the webhook's POST, recording what they send."""

    def __init__(self) -> None:
        self.slack: List[Dict[str, Any]] = []
        self.webhook: List[Dict[str, Any]] = []
        recording = self

        class Client:
            def __init__(self, token=None, **kwargs):
                pass

            def chat_postMessage(self, **kwargs):
                recording.slack.append(kwargs)
                return {"ok": True}

        class Response:
            status_code = 200

        def post(url, json=None, timeout=None):
            recording.webhook.append(json)
            return Response()

        self.client = Client
        self.post = post

    def about(self, needle: str) -> List[Dict[str, Any]]:
        return [m for m in self.slack if needle in m["text"]]

    def events(self, experiment_id: str) -> List[Dict[str, Any]]:
        return [e for e in self.webhook if e.get("experiment_id") == experiment_id]


@pytest.fixture
def recording(monkeypatch) -> Recording:
    recorded = Recording()
    monkeypatch.setattr(settings, "SLACK_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "token-for-tests")
    monkeypatch.setattr(
        settings, "NOTIFICATION_WEBHOOK_URL", "http://127.0.0.1:59299/hook"
    )
    monkeypatch.setattr(slack_module, "WebClient", recorded.client)
    monkeypatch.setattr(slack_module, "SLACK_SDK_AVAILABLE", True)
    monkeypatch.setattr(
        "backend.app.services.notification_service.httpx.post", recorded.post
    )
    return recorded


def _tick(sessions, *, mine: Optional[List[str]] = None) -> Dict[str, Any]:
    """One real tick, with the real notification service. *mine* narrows the
    guardrail pass to these experiments' guardrails, in its own order."""
    scheduler = ExperimentScheduler()
    scheduler._notification_service = NotificationService()
    patches = [patch("backend.app.core.scheduler.SessionLocal", sessions)]
    if mine is not None:
        patches.append(_narrowed(sessions, mine))
    for p in patches:
        p.start()
    try:
        return asyncio.run(scheduler.process_scheduled_experiments())
    finally:
        for p in reversed(patches):
            p.stop()


def _narrowed(sessions, experiment_ids: List[str]):
    real = eg.due_guardrails
    session = sessions()
    try:
        ids = {
            row[0]
            for row in session.execute(
                text(
                    "SELECT g.id FROM guardrails g JOIN metrics m ON m.id = "
                    "g.metric_id WHERE m.experiment_id = ANY(:e)"
                ),
                {"e": [uuid.UUID(e) for e in experiment_ids]},
            )
        }
    finally:
        session.close()
    return patch.object(
        eg, "due_guardrails", lambda db: [g for g in real(db) if g in ids]
    )


# --- acting and alerting ------------------------------------------------------------


@pytest.mark.regression
def test_a_conversion_harm_pauses_the_experiment_once_and_says_so(
    client, sessions, developer, recording
):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    _tick(sessions, mine=[experiment_id])

    assert _status(sessions, experiment_id) == ExperimentStatus.PAUSED
    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.reason, row.action_result) == ("breached", None, "paused")
    assert row.acted_at is not None and row.acted_at == row.checked_at
    (paused,) = _entries(sessions, experiment_id, "experiment_pause")
    assert str(row.id) in paused.reason
    assert paused.user_email == "system:experiment-scheduler"
    (breached,) = _entries(sessions, experiment_id, "guardrail_breached")
    assert str(row.id) in breached.reason and "Checkout" in breached.reason
    (message,) = recording.about("Checkout")
    assert message["text"].startswith("Guardrail breached: “Checkout” on experiment")
    assert message["text"].endswith("The experiment is paused.")
    (sent,) = recording.events(experiment_id)
    assert sent["event_type"] == "guardrail_breached"
    assert set(sent["metadata"]) == {
        "experiment_id",
        "experiment_name",
        "metric_name",
        "guardrail_id",
        "state",
        "reason",
        "action",
        "action_result",
        "reading",
    }
    assert (sent["metadata"]["action_result"], sent["new_status"]) == (
        "paused",
        "paused",
    )


def test_an_alert_only_guardrail_changes_nothing(
    client, sessions, developer, recording
):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "alert", "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    _tick(sessions, mine=[experiment_id])

    assert _status(sessions, experiment_id) == ExperimentStatus.ACTIVE
    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.acted_at, row.action_result) == ("breached", None, None)
    assert _entries(sessions, experiment_id, "experiment_pause") == []
    assert len(_entries(sessions, experiment_id, "guardrail_breached")) == 1
    (message,) = recording.about("Checkout")
    assert message["text"].endswith("Nothing was changed.")


@pytest.mark.parametrize(
    "harmed, state, status",
    [
        ("signup", "breached", ExperimentStatus.PAUSED),
        ("purchase", "no_breach", ExperimentStatus.ACTIVE),
    ],
    ids=["its-own-metric-harmed", "only-the-primary-harmed"],
)
def test_a_guardrail_on_a_secondary_metric_reads_that_metric(
    client, sessions, developer, recording, harmed, state, status
):
    """The primary metric, Checkout, has no guardrail; the secondary one,
    Signup, has one that pauses. The check reads Signup, never the metric the
    results list first."""
    response = client.post(
        f"{EXPERIMENTS}/",
        json={
            "name": f"{PREFIX}{uuid.uuid4().hex[:8]}",
            "experiment_type": "a_b",
            "variants": [
                {"name": "Control", "is_control": True, "traffic_allocation": 50},
                {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
            ],
            "metrics": [
                {
                    "name": "Checkout",
                    "event_name": "purchase",
                    "metric_type": "conversion",
                    "is_primary": True,
                },
                {
                    "name": "Signup",
                    "event_name": "signup",
                    "metric_type": "conversion",
                    "is_primary": False,
                    "guardrail": {
                        "max_harm_percent": 2,
                        "action": "pause",
                        "min_users": 100,
                    },
                },
            ],
        },
        headers=auth(developer),
    )
    assert response.status_code == 201, response.text
    experiment_id = response.json()["id"]
    _start(sessions, experiment_id)
    healthy = "purchase" if harmed == "signup" else "signup"
    _harm(sessions, experiment_id, event_name=harmed)
    # The same users send the other metric's event, as often in each group.
    _seed(sessions, experiment_id, "Control", 0, 200, event_name=healthy)
    _seed(sessions, experiment_id, "Treatment", 0, 200, event_name=healthy)
    _tick(sessions, mine=[experiment_id])

    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.reason) == (state, None)
    assert _status(sessions, experiment_id) == status
    messages = recording.about("Signup")
    if state == "breached":
        (message,) = messages
        assert message["text"].endswith("The experiment is paused.")
    else:
        assert messages == []
        assert recording.events(experiment_id) == []


@pytest.mark.regression
def test_a_guardrail_s_new_state_drops_the_cached_detail_and_a_pause_the_results(
    client, sessions, developer
):
    """The cached detail carries each guardrail's state: a change drops it,
    paused or not. A pause also clears the results, whose key does not name
    the status."""
    alerting = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "alert", "min_users": 100}
    )
    pausing = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    for experiment_id in (alerting, pausing):
        _start(sessions, experiment_id)
        _harm(sessions, experiment_id)
    dropped: List[Any] = []
    cleared: List[Any] = []

    async def drop(ids):
        dropped.extend(str(i) for i in ids)

    async def clear(experiment_id):
        cleared.append(str(experiment_id))

    with (
        patch(
            "backend.app.core.scheduler.experiment_cache.drop_cached_experiment_details",
            drop,
        ),
        patch(
            "backend.app.core.scheduler.results_endpoints.clear_cached_results", clear
        ),
    ):
        _tick(sessions, mine=[alerting, pausing])
    assert sorted(set(dropped) & {alerting, pausing}) == sorted([alerting, pausing])
    assert [c for c in cleared if c in (alerting, pausing)] == [pausing]


def test_the_tick_decides_with_the_check_the_battery_tests(
    client, sessions, developer, recording
):
    """Where the pass looks the check up, a check that says "breached"
    pauses an experiment with no harm at all."""
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    _start(sessions, experiment_id)
    _no_harm(sessions, experiment_id)
    real = guardrail_check.check_conversion_arms

    def breached(arms, **kwargs):
        check = real(arms, **kwargs)
        (treatment,) = check.treatments
        return guardrail_check.GuardrailCheck(
            guardrail_check.BREACHED,
            None,
            check.margin,
            check.control_users,
            check.control_mean,
            (treatment._replace(breached=True),),
        )

    with patch.object(eg, "check_conversion_arms", breached):
        _tick(sessions, mine=[experiment_id])
    assert _status(sessions, experiment_id) == ExperimentStatus.PAUSED


@pytest.mark.parametrize(
    "guardrail, harm, entry",
    [
        (
            {"max_harm_percent": 2, "action": "pause", "min_users": 100},
            True,
            "guardrail_breached",
        ),
        (
            {"max_harm_percent": 2, "action": "alert", "min_users": 100},
            True,
            "guardrail_breached",
        ),
        (
            {"max_harm_percent": 2, "action": "pause", "min_users": 10000},
            True,
            "guardrail_not_measured",
        ),
    ],
    ids=["pause", "alert", "not-measured"],
)
def test_four_ticks_of_one_episode_alert_and_act_once(
    client, sessions, developer, recording, guardrail, harm, entry
):
    experiment_id = _experiment(client, developer, guardrail)
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    for _ in range(4):
        _tick(sessions, mine=[experiment_id])
    assert len(_entries(sessions, experiment_id, entry)) == 1
    assert len(recording.events(experiment_id)) == 1
    assert len(recording.about("Checkout")) == 1
    pauses = _entries(sessions, experiment_id, "experiment_pause")
    assert len(pauses) == (
        1 if entry == "guardrail_breached" and guardrail["action"] == "pause" else 0
    )


def test_a_bandit_s_guardrail_is_not_checked(client, sessions, developer):
    """The API refuses one; a stored one is left as it is."""
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    _start(sessions, experiment_id, optimization_type="thompson_sampling")
    _harm(sessions, experiment_id)
    with _narrowed(sessions, [experiment_id]):
        session = sessions()
        try:
            eg.run_guardrail_pass(session, _now())
        finally:
            session.close()
    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.reason, row.checked_at) == (
        "not_measured",
        "not_checked_yet",
        None,
    )
    assert _status(sessions, experiment_id) == ExperimentStatus.ACTIVE


def _two_ticks_at_once(client, sessions, superuser, experiment_id: str) -> None:
    """The scheduler's own tick and the process route's, on two sessions at
    once: each has measured the breach before either writes."""
    barrier = threading.Barrier(2, timeout=60)
    real = eg.measure
    passed: List[int] = []
    errors: List[BaseException] = []

    def measured_then_wait(db, experiment, metric, guardrail, current_time):
        found = real(db, experiment, metric, guardrail, current_time)
        # A broken barrier would be recorded as check_failed, not raised.
        barrier.wait()
        passed.append(1)
        return found

    def own_tick():
        try:
            scheduler = ExperimentScheduler()
            scheduler._notification_service = NotificationService()
            asyncio.run(scheduler.process_scheduled_experiments())
        except BaseException as error:
            errors.append(error)

    def route_tick():
        try:
            response = client.post(
                f"{EXPERIMENTS}/schedules/process", headers=auth(superuser)
            )
            assert response.status_code == 202, response.text
        except BaseException as error:
            errors.append(error)

    with (
        patch("backend.app.core.scheduler.SessionLocal", sessions),
        _narrowed(sessions, [experiment_id]),
        patch.object(eg, "measure", measured_then_wait),
    ):
        threads = [
            threading.Thread(target=own_tick, name="own"),
            threading.Thread(target=route_tick, name="route"),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
    assert errors == []
    assert passed == [1, 1]


@pytest.mark.regression
@pytest.mark.parametrize("action", ["pause", "alert"])
def test_two_ticks_at_once_on_two_sessions_act_and_alert_once(
    db_session, client, sessions, developer, recording, monkeypatch, action
):
    """A claim read before it is written (``alerted`` compared in Python, then
    set): two entries and two alerts."""
    superuser = make_user(db_session, UserRole.ADMIN, superuser=True, tag=TAG)
    monkeypatch.setattr(
        experiment_scheduler, "_notification_service", NotificationService()
    )
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": action, "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    _two_ticks_at_once(client, sessions, superuser, experiment_id)

    paused = action == "pause"
    assert _status(sessions, experiment_id) == (
        ExperimentStatus.PAUSED if paused else ExperimentStatus.ACTIVE
    )
    assert len(_entries(sessions, experiment_id, "experiment_pause")) == int(paused)
    assert len(_entries(sessions, experiment_id, "guardrail_breached")) == 1
    assert len(recording.events(experiment_id)) == 1
    assert len(recording.about("Checkout")) == 1
    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.alerted) == ("breached", "breached")


@pytest.mark.regression
def test_a_start_after_the_pause_is_not_undone_by_the_next_tick(
    client, sessions, developer, recording
):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    _tick(sessions, mine=[experiment_id])
    assert _status(sessions, experiment_id) == ExperimentStatus.PAUSED
    acted = _guardrail(sessions, experiment_id)

    started = client.post(
        f"{EXPERIMENTS}/{experiment_id}/start", headers=auth(developer)
    )
    assert started.status_code == 200, started.text
    _tick(sessions, mine=[experiment_id])

    assert _status(sessions, experiment_id) == ExperimentStatus.ACTIVE
    row = _guardrail(sessions, experiment_id)
    assert (row.state, row.reason, row.alerted) == ("breached", None, "breached")
    assert (row.acted_at, row.action_result) == (acted.acted_at, "paused")
    assert row.checked_at > acted.checked_at
    assert len(_entries(sessions, experiment_id, "experiment_pause")) == 1
    assert len(_entries(sessions, experiment_id, "guardrail_breached")) == 1
    assert len(recording.about("Checkout")) == 1


@pytest.mark.regression
def test_an_experiment_completed_while_it_is_checked_stays_completed(
    client, sessions, developer
):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "action": "pause", "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    real = eg.measure

    def completed_meanwhile(db, experiment, metric, guardrail, current_time):
        found = real(db, experiment, metric, guardrail, current_time)
        # A person completes it from another session after the pass read it.
        other = sessions()
        try:
            other.execute(
                update(Experiment)
                .where(Experiment.id == uuid.UUID(experiment_id))
                .values(status=ExperimentStatus.COMPLETED)
            )
            other.commit()
        finally:
            other.close()
        return found

    with patch.object(eg, "measure", completed_meanwhile):
        _tick(sessions, mine=[experiment_id])
    assert _status(sessions, experiment_id) == ExperimentStatus.COMPLETED
    assert _guardrail(sessions, experiment_id).acted_at is None
    assert _entries(sessions, experiment_id, "experiment_pause") == []


# --- not measured -----------------------------------------------------------------------


def _check(sessions, experiment_id: str, current_time: Optional[datetime] = None):
    with _narrowed(sessions, [experiment_id]):
        session = sessions()
        try:
            work = eg.run_guardrail_pass(session, current_time or _now())
        finally:
            session.close()
    return work, _guardrail(sessions, experiment_id)


def test_a_misspelt_event_reads_no_recent_events(client, sessions, developer):
    experiment_id = _experiment(
        client,
        developer,
        {"max_harm_percent": 2, "min_users": 100},
        event_name="purchse",
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id)
    _, row = _check(sessions, experiment_id)
    assert (row.state, row.reason) == ("not_measured", "no_recent_events")
    assert row.reading["newest_event_at"] is None


def test_99_of_100_users_reads_too_few_users(client, sessions, developer):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "min_users": 100}
    )
    _start(sessions, experiment_id)
    _seed(sessions, experiment_id, "Control", 99, 40)
    _seed(sessions, experiment_id, "Treatment", 100, 40)
    work, row = _check(sessions, experiment_id)
    assert (row.state, row.reason) == ("not_measured", "too_few_users")
    (alert,) = work.alerts
    assert "99 of 100 users in each group so far." in alert["message"]


@pytest.mark.regression
@pytest.mark.parametrize("future_stamp", [False, True], ids=["old", "stamped-ahead"])
def test_events_received_25_hours_ago_read_no_recent_events(
    client, sessions, developer, future_stamp
):
    """When the server received them counts, never the time the sender
    stamped on them: one stamped a year ahead is still 25 hours old."""
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "min_users": 100}
    )
    _start(sessions, experiment_id)
    received = _now() - timedelta(hours=25)
    stamped = _now() + timedelta(days=365) if future_stamp else received
    _harm(sessions, experiment_id, received=received, created=stamped)
    _, row = _check(sessions, experiment_id)
    assert (row.state, row.reason) == ("not_measured", "no_recent_events")
    assert row.reading["newest_event_at"].startswith(
        received.strftime("%Y-%m-%dT%H:%M")
    )


def test_a_receipt_time_ahead_of_the_tick_reads_as_the_tick(
    client, sessions, developer
):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "min_users": 100}
    )
    _start(sessions, experiment_id)
    _harm(sessions, experiment_id, received=_now() + timedelta(hours=3))
    current = _now()
    _, row = _check(sessions, experiment_id, current)
    assert row.state == "breached"
    assert row.reading["newest_event_at"] == current.isoformat()


@pytest.mark.regression
def test_a_control_with_no_conversion_reads_control_is_zero_and_says_why(
    client, sessions, developer
):
    """An error rate is lower-is-better: while the control has none, a
    treatment's rise is not compared, and the alert shows it instead."""
    experiment_id = _experiment(
        client,
        developer,
        {"max_harm_percent": 2, "min_users": 100},
        event_name="error",
        lower_is_better=True,
    )
    _start(sessions, experiment_id)
    _seed(sessions, experiment_id, "Control", 500, 0, event_name="error")
    _seed(sessions, experiment_id, "Treatment", 500, 150, event_name="error")
    work, row = _check(sessions, experiment_id)
    assert (row.state, row.reason) == ("not_measured", "control_is_zero")
    (alert,) = work.alerts
    assert alert["message"] == (
        "Guardrail not measured: “Checkout” on experiment "
        f"“{alert['experiment_name']}”: The control's value is 0, and the "
        "threshold is a share of it, so no treatment is compared until the "
        "control has some. Treatment: 500 users, value 0.3. Nothing was changed."
    )


def test_a_revenue_harm_alerts_and_changes_nothing(client, sessions, developer):
    refused = client.post(
        f"{EXPERIMENTS}/",
        json={
            "name": f"{PREFIX}{uuid.uuid4().hex[:8]}",
            "experiment_type": "a_b",
            "variants": [
                {"name": "Control", "is_control": True, "traffic_allocation": 50},
                {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
            ],
            "metrics": [
                {
                    "name": "Checkout",
                    "event_name": "purchase",
                    "metric_type": "revenue",
                    "guardrail": {"max_harm_percent": 2, "action": "pause"},
                }
            ],
        },
        headers=auth(developer),
    )
    assert refused.status_code == 422, refused.text
    experiment_id = _experiment(
        client,
        developer,
        {"max_harm_percent": 2, "min_users": 100},
        metric_type="revenue",
    )
    _start(sessions, experiment_id)
    _seed(sessions, experiment_id, "Control", 300, 300, value="10.0 + (g % 3)")
    _seed(sessions, experiment_id, "Treatment", 300, 300, value="5.0 + (g % 3)")
    work, row = _check(sessions, experiment_id)
    assert (row.state, row.action) == ("breached", "alert")
    assert _status(sessions, experiment_id) == ExperimentStatus.ACTIVE
    assert row.reading["control_largest_user_share"] == pytest.approx(12.0 / 3300.0)
    (treatment,) = row.reading["treatments"]
    assert treatment["largest_user_share"] == pytest.approx(7.0 / 1800.0)
    (alert,) = work.alerts
    assert alert["message"].endswith(
        " Users, and the largest single user's share of the group's total: "
        "control 300 (0.364%), Treatment 300 (0.389%). Nothing was changed."
    )


@pytest.mark.regression
def test_a_revenue_guardrail_stored_with_pause_only_alerts(
    client, sessions, developer, recording
):
    """The writers refuse ``pause`` on a mean metric; a row stored with it
    anyway (written here by SQL) alerts and pauses nothing."""
    experiment_id = _experiment(
        client,
        developer,
        {"max_harm_percent": 2, "min_users": 100},
        metric_type="revenue",
    )
    session = sessions()
    try:
        session.execute(
            text(
                "UPDATE guardrails SET action = 'pause' FROM metrics m WHERE "
                "m.id = guardrails.metric_id AND m.experiment_id = :e"
            ),
            {"e": experiment_id},
        )
        session.commit()
    finally:
        session.close()
    _start(sessions, experiment_id)
    _seed(sessions, experiment_id, "Control", 300, 300, value="10.0 + (g % 3)")
    _seed(sessions, experiment_id, "Treatment", 300, 300, value="5.0 + (g % 3)")
    _tick(sessions, mine=[experiment_id])

    assert _status(sessions, experiment_id) == ExperimentStatus.ACTIVE
    row = _guardrail(sessions, experiment_id)
    assert (row.action, row.state) == ("pause", "breached")
    assert (row.acted_at, row.action_result) == (None, None)
    assert _entries(sessions, experiment_id, "experiment_pause") == []
    assert len(_entries(sessions, experiment_id, "guardrail_breached")) == 1
    (message,) = recording.about("Checkout")
    assert message["text"].endswith("Nothing was changed.")


# --- when, how many, and failures --------------------------------------------------------


@pytest.mark.regression
def test_checked_at_is_the_tick_s_own_time(client, sessions, developer):
    experiment_id = _experiment(
        client, developer, {"max_harm_percent": 2, "min_users": 100}
    )
    _start(sessions, experiment_id)
    _no_harm(sessions, experiment_id)
    tick = _now() + timedelta(hours=2)
    work, row = _check(sessions, experiment_id, tick)
    assert row.checked_at == tick
    assert row.state == "no_breach"
    # No breach sends nothing; it is recorded, so a later breach alerts.
    assert (row.alerted, work.alerts) == ("no_breach", [])
    assert _entries(sessions, experiment_id, "guardrail_breached") == []


def test_the_pass_stops_at_its_budget_oldest_first(client, sessions, developer):
    ids = [
        _experiment(client, developer, {"max_harm_percent": 2, "min_users": 100})
        for _ in range(5)
    ]
    for experiment_id in ids:
        _start(sessions, experiment_id)
    # The first was checked longest ago; the second never.
    session = sessions()
    for index, experiment_id in enumerate(ids):
        if index == 1:
            continue
        session.execute(
            text(
                "UPDATE guardrails SET checked_at = :at WHERE metric_id IN "
                "(SELECT id FROM metrics WHERE experiment_id = :e)"
            ),
            {"at": _now() - timedelta(hours=10 - index), "e": experiment_id},
        )
    session.commit()
    session.close()
    before = {e: _guardrail(sessions, e).checked_at for e in ids}

    clock = [0.0]
    real = eg._check_one

    def slow(*args):
        clock[0] += 25.0
        return real(*args)

    with (
        patch.object(eg, "_monotonic", lambda: clock[0]),
        patch.object(eg, "_check_one", slow),
    ):
        _tick(sessions, mine=ids)
    after = {e: _guardrail(sessions, e).checked_at for e in ids}
    checked = [e for e in ids if after[e] != before[e]]
    # 0 s, 25 s and 50 s are inside 60 s; the fourth would start at 75 s.
    assert checked == [ids[0], ids[1], ids[2]]
    for e in ids[3:]:
        row = _guardrail(sessions, e)
        assert (row.checked_at, row.reason) == (before[e], "not_checked_yet")


def test_a_check_that_fails_is_recorded_alone_and_the_one_before_it_stays(
    client, sessions, developer
):
    first = _experiment(client, developer, {"max_harm_percent": 2, "min_users": 100})
    second = _experiment(client, developer, {"max_harm_percent": 2, "min_users": 100})
    for experiment_id in (first, second):
        _start(sessions, experiment_id)
        _no_harm(sessions, experiment_id)
    # The first is checked first (never checked), the second after it.
    session = sessions()
    session.execute(
        text(
            "UPDATE guardrails SET checked_at = now() - interval '1 hour' WHERE "
            "metric_id IN (SELECT id FROM metrics WHERE experiment_id = :e)"
        ),
        {"e": second},
    )
    session.commit()
    session.close()
    real = eg.measure
    timeouts = []

    def second_fails(db, experiment, metric, guardrail, current_time):
        timeouts.append(db.execute(text("SHOW statement_timeout")).scalar_one())
        if str(experiment.id) == second:
            raise RuntimeError("the check failed")
        return real(db, experiment, metric, guardrail, current_time)

    with (
        _narrowed(sessions, [first, second]),
        patch.object(eg, "measure", second_fails),
    ):
        session = sessions()
        try:
            work = eg.run_guardrail_pass(session, _now())
        finally:
            session.close()
    assert timeouts == ["20s", "20s"]
    assert _guardrail(sessions, first).state == "no_breach"
    failed = _guardrail(sessions, second)
    assert (failed.state, failed.reason, failed.reading) == (
        "not_measured",
        "check_failed",
        None,
    )
    assert work.failed == 1
    assert [a["reason"] for a in work.alerts] == ["check_failed"]


@pytest.mark.regression
def test_a_pass_that_raises_leaves_the_tick_s_start_and_end_applied(
    client, sessions, developer
):
    to_start = _experiment(client, developer, {"max_harm_percent": 2})
    to_end = _experiment(client, developer, {"max_harm_percent": 2})
    session = sessions()
    session.execute(
        update(Experiment)
        .where(Experiment.id == uuid.UUID(to_start))
        .values(start_date=(_now() - timedelta(minutes=5)).replace(tzinfo=None))
    )
    session.commit()
    session.close()
    _start(
        sessions,
        to_end,
        end_date=(_now() - timedelta(minutes=5)).replace(tzinfo=None),
    )

    def raising(db, current_time):
        db.rollback()
        raise RuntimeError("the pass failed")

    with patch("backend.app.core.scheduler.run_guardrail_pass", raising):
        result = _tick(sessions)
    assert _status(sessions, to_start) == ExperimentStatus.ACTIVE
    assert _status(sessions, to_end) == ExperimentStatus.COMPLETED
    assert result["items_failed"] >= 1


# --- what reading holds ----------------------------------------------------------------


def test_reading_has_exactly_its_keys_for_each_reason(client, sessions, developer):
    cases = {
        "breached": lambda e: _harm(sessions, e),
        "no_breach": lambda e: _no_harm(sessions, e),
        "too_few_users": lambda e: (
            _seed(sessions, e, "Control", 50, 20),
            _seed(sessions, e, "Treatment", 50, 20),
        ),
        "no_comparison_group": lambda e: _seed(sessions, e, "Control", 500, 200),
        "control_is_zero": lambda e: (
            _seed(sessions, e, "Control", 500, 0),
            _seed(sessions, e, "Treatment", 500, 100),
        ),
    }
    seen = set()
    for name, seed in cases.items():
        experiment_id = _experiment(
            client, developer, {"max_harm_percent": 2, "min_users": 100}
        )
        _start(sessions, experiment_id)
        seed(experiment_id)
        _, row = _check(sessions, experiment_id)
        seen.add(row.reason or row.state)
        assert set(row.reading) == READING_KEYS, name
        for treatment in row.reading["treatments"]:
            assert set(treatment) == TREATMENT_KEYS, name
    assert seen == set(cases)
