"""A metric's delay, lookback and retention in the results (#2599).

On ``metric_window_world``'s rows, every event moved 24 hours later
(``SHIFTED``), a conversion metric with a 24-hour delay and a 24-hour window
counts exactly the users the plain 24-hour window counts on the rows as they
are: 7 of 12 in control and 4 of 11 in treatment. Each row sits one
microsecond on either side of an edge, so a rule that read ``<=`` for ``<`` at
the end, that counted a day as a calendar day in Los Angeles (whose summer
time ends four hours after the assignments, so its day there is 25 hours),
or that started the window from the user's first event instead of their
assignment answers another number. Each test runs with the database session
in UTC and in Los Angeles.

A retention metric (the same delay and window) on an experiment completed at
``S + 48 h`` counts only the users whose window had closed by then: the five
assigned a fraction of a second after ``S`` are left out of the sample, so 4
of 9 in control and 3 of 9 in treatment. Counting them as not retained reads
9 of 12 and 11 users.

A lookback is placed against when the experiment's counting stopped: for a
completed experiment two instants a day apart answer the same metric result;
archived without an end date it answers ``metric_window_not_computed`` in its
own entry, and the other metrics are answered. A placeholder without its
definition answers ``metric_definition_lost`` in its own entry. A retention
lead is decided from as a share of users: the decision's interval is the
retention metric's own.
"""

from __future__ import annotations

import dataclasses
import importlib
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Iterator

import pytest
from fastapi.testclient import TestClient
from freezegun import freeze_time
from sqlalchemy import create_engine, text
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.main import app
from backend.app.models.experiment import ExperimentStatus
from backend.app.schemas.decision_criteria import DecisionCriteria
from backend.app.services import metric_definition as md
from backend.tests.integration import metric_window_world as mw
from backend.tests.integration.conftest import make_client_for_user

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

ZONES = ("UTC", "America/Los_Angeles")
DELAY = timedelta(hours=24)
END = mw.S + 48 * mw.HOUR
#: The plain window's counts on the rows as they are (test_metric_window_results).
EXPECTED = {"control": (12, 7), "treatment": (11, 4)}
#: The users assigned after ``S``, whose window had not closed at ``END``.
OPEN = {"u06", "u07", "u21", "u22", "u23"}
RETAINED = {"control": (9, 4), "treatment": (9, 3)}


def _shift(at: Any) -> Any:
    if isinstance(at, str):
        return (datetime.fromisoformat(at) + DELAY).isoformat()
    return at + DELAY


SHIFTED = tuple(
    dataclasses.replace(
        row,
        sent=tuple(
            dataclasses.replace(
                sent,
                at=_shift(sent.at),
                received=None if sent.received is None else sent.received + DELAY,
            )
            for sent in row.sent
        ),
    )
    for row in mw.ALL_ROWS
)


def _stored(name: str, event: str = "purchase", **fields) -> Dict[str, Any]:
    """A metric as P1 stores one with a new setting: the placeholder from its
    own id, its event in its definition."""
    metric_id = uuid.uuid4()
    return mw.metric(
        name,
        id=metric_id,
        event_name=md.placeholder(metric_id),
        definition={"event_name": event},
        **fields,
    )


DELAYED = _stored("Delayed purchase", hours=24, delay_hours=24, is_primary=True)


@pytest.fixture(params=ZONES)
def zoned(request, db_session) -> Iterator[Session]:
    engine = create_engine(
        db_session.get_bind().url,
        poolclass=NullPool,
        connect_args={"options": f"-c TimeZone={request.param}"},
    )

    @sa_event.listens_for(engine, "connect")
    def _schema(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("SET search_path TO test_experimentation")
        cursor.close()

    session = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )()
    assert session.execute(text("SHOW TimeZone")).scalar() == request.param
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


@pytest.fixture
def client(zoned, admin_user) -> Iterator[TestClient]:
    yield make_client_for_user(zoned, admin_user)
    app.dependency_overrides.clear()


@pytest.fixture
def worlds(zoned) -> Iterator[list]:
    made: list = []
    yield made
    mw.remove(zoned, [w.experiment.id for w in made])


def _build(zoned, admin_user, worlds, metrics, rows=SHIFTED, **fields) -> mw.World:
    fresh = [dict(m, id=uuid.uuid4()) if "id" in m else dict(m) for m in metrics]
    for metric in fresh:
        if "id" in metric and md.is_placeholder(metric["event_name"]):
            metric["event_name"] = md.placeholder(metric["id"])
    world = mw.build(zoned, admin_user.id, rows=rows, metrics=fresh, **fields)
    worlds.append(world)
    return world


def _results(client, world) -> Dict[str, Any]:
    response = client.get(
        f"/api/v1/results/{world.experiment.id}", params={"use_cache": "false"}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _entry(results, name) -> Dict[str, Any]:
    (found,) = [m for m in results["metrics"] if m["metric_name"] == name]
    return found


def _counts(entry) -> Dict[str, tuple]:
    return {
        v["variant_name"]: (v["sample_size"], v["conversions"])
        for v in entry["variants"]
    }


@pytest.mark.regression
def test_a_delay_shifts_the_window_by_elapsed_hours(zoned, admin_user, worlds, client):
    world = _build(zoned, admin_user, worlds, [DELAYED])
    entry = _entry(_results(client, world), "Delayed purchase")
    assert _counts(entry) == EXPECTED
    assert (entry["delay_hours"], entry["conversion_window_hours"]) == (24, 24)
    assert entry["metric_type"] == "conversion" and entry["analysis"] == "proportion"


@pytest.mark.regression
def test_retention_counts_only_the_users_whose_window_closed(
    zoned, admin_user, worlds, client
):
    retention = _stored(
        "Retained",
        hours=24,
        delay_hours=24,
        kind="retention",
        is_primary=True,
    )
    world = _build(
        zoned,
        admin_user,
        worlds,
        [retention],
        status=ExperimentStatus.COMPLETED,
        end_date=END,
    )
    entry = _entry(_results(client, world), "Retained")
    assert _counts(entry) == RETAINED
    assert (entry["metric_type"], entry["analysis"]) == ("retention", "proportion")
    assert {v["variant_name"]: v["open_window_users"] for v in entry["variants"]} == {
        "control": 3,
        "treatment": 2,
    }
    assert sorted(OPEN) == sorted(
        row.label for row in mw.ALL_ROWS if row.variant and row.assigned > timedelta(0)
    )


@pytest.mark.regression
def test_a_lookback_does_not_drift_and_is_not_computed_without_an_end(
    zoned, admin_user, worlds, client
):
    world = _build(
        zoned,
        admin_user,
        worlds,
        [mw.IN_A_DAY, _stored("Purchased lately", hours=None, lookback_hours=24)],
        status=ExperimentStatus.COMPLETED,
        end_date=END,
        sequential_testing_enabled=False,
        bayesian_enabled=False,
    )
    # Imported first: importing pandas under a frozen clock does not finish.
    importlib.import_module("statsmodels.stats.power")
    entries = []
    for instant in (END + mw.HOUR, END + 25 * mw.HOUR):
        with freeze_time(instant, real_asyncio=True):
            entries.append(_entry(_results(client, world), "Purchased lately"))
    assert entries[0] == entries[1]
    # Inside [S + 24 h, S + 48 h): the shifted rows' purchases there.
    assert sum(v["conversions"] for v in entries[0]["variants"]) > 0
    zoned.execute(
        text(
            "UPDATE test_experimentation.experiments SET status = 'ARCHIVED', "
            "end_date = NULL WHERE id = :id"
        ),
        {"id": world.experiment.id},
    )
    zoned.commit()
    results = _results(client, world)
    looked = _entry(results, "Purchased lately")
    assert looked["unavailable_reason"] == "metric_window_not_computed"
    assert (looked["variants"], looked["winning_variant_id"]) == ([], None)
    assert _entry(results, mw.IN_A_DAY["name"])["variants"]


@pytest.mark.regression
def test_a_lost_definition_answers_its_own_entry(zoned, admin_user, worlds, client):
    lost = mw.metric("Lost", hours=None, event_name=md.placeholder(uuid.uuid4()))
    world = _build(zoned, admin_user, worlds, [DELAYED, lost])
    results = _results(client, world)
    entry = _entry(results, "Lost")
    assert entry["unavailable_reason"] == "metric_definition_lost"
    assert entry["variants"] == [] and not entry["has_significant_result"]
    assert _counts(_entry(results, "Delayed purchase")) == EXPECTED
    assert _entry(results, "Delayed purchase")["unavailable_reason"] is None


@pytest.mark.regression
def test_a_retention_lead_is_decided_from_its_own_interval(
    zoned, admin_user, worlds, client
):
    retention = _stored(
        "Retained", hours=24, delay_hours=24, kind="retention", is_primary=True
    )
    world = _build(
        zoned,
        admin_user,
        worlds,
        [retention],
        status=ExperimentStatus.COMPLETED,
        end_date=END,
        sequential_testing_enabled=False,
        decision_criteria=DecisionCriteria.model_validate(
            {
                "target_effect": {"kind": "absolute", "value": 0.02},
                "min_runtime_days": 1,
            }
        ).model_dump(mode="json"),
    )
    results = _results(client, world)
    decision = results["summary"]["decision"]
    # Criteria that could not be read would answer the fixed failure, with no
    # effect reason at all.
    (effect,) = [r for r in decision["reasons"] if r["code"] == "effect"]
    (treatment,) = [
        v for v in _entry(results, "Retained")["variants"] if not v["is_control"]
    ]
    assert effect["interval"] == list(treatment["absolute_difference_ci"])
    assert effect["variant_id"] == treatment["variant_id"]

    # Its absolute target is a share of users too: above 1 it is unreadable,
    # as a proportion's is (a mean's could be up to 1e9).
    world.experiment.decision_criteria = {
        "target_effect": {"kind": "absolute", "value": 1.5},
        "min_runtime_days": 1,
    }
    zoned.commit()
    unreadable = _results(client, world)["summary"]["decision"]
    assert [r["code"] for r in unreadable["reasons"] if r["code"] == "effect"] == []
    assert unreadable["verdict"] == "INCONCLUSIVE", unreadable
