"""Each assignment falls in exactly one UTC day of the daily series (#2382).

``GET /api/v1/results/{id}/daily`` and ``GET /api/v1/experiments/{id}/daily-results``
count a day's assignments by ``assignments.created_at``, a ``timestamp without
time zone`` column that holds UTC. Each day was bounded by aware datetimes,
``T00:00:00+00:00`` to ``T23:59:59+00:00`` inclusive. PostgreSQL converts an
aware value to the session's time zone before comparing it with such a column,
so on a session whose zone is not UTC every day moved by the zone's offset; and
on a UTC session an assignment in the last second of a day (23:59:59.5 here)
fell in no day. The day list also stepped from the start's time of day, so the end's
day was left out whenever the end's time of day was earlier than the start's:
its assignments were counted on no day and its first conversions on the day
before. A day is now the half-open UTC day ``[D, D+1)``, bounded by naive
datetimes, and the days run from the start's UTC day to the end's.

Every zone case sets the zone itself, on every transaction of every session
the service and both routes open: an ``after_begin`` listener on the session
factory. A zone set once is lost at the service's commit and at the route's
``close()``, and a CI server runs in UTC where a developer's runs in
America/Los_Angeles. A recorder reads the zone the day counts are read in, and
each case asserts the recorded zones exactly, so a zone that never reached the
counts fails instead of passing as UTC. October 2026 dates: Los Angeles is
UTC-7 then, Kolkata UTC+5:30.

Rows created here are deleted in fixture teardown because the shared test
database is not truncated between tests.
"""

import json
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints import experiments as experiments_endpoint
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.main import app
from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import (
    Experiment,
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)
from backend.app.services.analysis_service import AnalysisService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
ZONES = ["UTC", "America/Los_Angeles", "Asia/Kolkata"]
ARMS = ("control", "treatment")

#: Five assignments per arm around the end of the first day, naive UTC as
#: ``assignments.created_at`` stores them.
ASSIGNED_AT = [
    datetime(2026, 10, 14, 0, 0, 0),
    datetime(2026, 10, 14, 17, 30, 0),
    datetime(2026, 10, 14, 23, 59, 59, 500000),
    datetime(2026, 10, 15, 3, 0, 0),
    datetime(2026, 10, 15, 12, 0, 0),
]
#: (day, assigned, converted) per arm, in every zone. The old bounds gave
#: [2, 2, 0] under UTC, [1, 4, 0] under Los Angeles and [3, 1, 0] under Kolkata.
EXPECTED = [("2026-10-14", 3, 0), ("2026-10-15", 2, 0), ("2026-10-16", 0, 0)]

#: The end's time of day is earlier than the start's.
SPAN_START = datetime(2026, 10, 14, 10, 0)
SPAN_END = datetime(2026, 10, 16, 9, 0)
#: One assignment a day per arm; each user converts half an hour later.
SPAN_ASSIGNED_AT = [
    datetime(2026, 10, 14, 12, 0),
    datetime(2026, 10, 15, 12, 0),
    datetime(2026, 10, 16, 8, 0),
]
#: The old day list was [14, 15]: the 16th's assignment was counted on no day,
#: and its conversion on the 15th (1 assigned, 2 converted).
SPAN_EXPECTED = [("2026-10-14", 1, 1), ("2026-10-15", 1, 1), ("2026-10-16", 1, 1)]


def _cleanup(db_session, experiment_id):
    db_session.rollback()
    for model in (AnalysisSnapshot, Event, Assignment, Metric, Variant):
        db_session.query(model).filter(model.experiment_id == experiment_id).delete(
            synchronize_session=False
        )
    db_session.query(Experiment).filter(Experiment.id == experiment_id).delete(
        synchronize_session=False
    )
    db_session.commit()


def _experiment(db_session, admin_user, *, start, end, metric_type, assigned, converts):
    """An active experiment with one primary metric and, per arm, one user
    assigned at each of ``assigned``; with ``converts`` each user sends the
    metric's event half an hour after being assigned."""
    suffix = uuid.uuid4().hex[:8]
    experiment = Experiment(
        name=f"UTC days {suffix}",
        key=f"utc-days-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        owner_id=admin_user.id,
        start_date=start,
        end_date=end,
    )
    db_session.add(experiment)
    db_session.flush()
    variants = {
        arm: Variant(
            experiment_id=experiment.id,
            name=arm,
            is_control=arm == "control",
            traffic_allocation=50,
        )
        for arm in ARMS
    }
    db_session.add_all(variants.values())
    db_session.add(
        Metric(
            experiment_id=experiment.id,
            name="Purchases",
            event_name="purchase",
            metric_type=metric_type,
            is_primary=True,
        )
    )
    db_session.flush()
    for arm in ARMS:
        for i, at in enumerate(assigned):
            user_id = f"utc-days-{suffix}-{arm}-{i}"
            db_session.add(
                Assignment(
                    experiment_id=experiment.id,
                    variant_id=variants[arm].id,
                    user_id=user_id,
                    created_at=at,
                    updated_at=at,
                )
            )
            if converts:
                happened = at + timedelta(minutes=30)
                db_session.add(
                    Event(
                        event_type="purchase",
                        event_name="purchase",
                        user_id=user_id,
                        experiment_id=experiment.id,
                        variant_id=variants[arm].id,
                        value=1.0,
                        created_at=happened,
                        updated_at=happened,
                    )
                )
    db_session.commit()
    db_session.refresh(experiment)
    return experiment


@pytest.fixture
def around_midnight(db_session, admin_user):
    """Five assignments per arm around the end of 2026-10-14; the experiment
    runs from 10-14 00:00 to 10-16 12:00 UTC, so its days are 14, 15 and 16."""
    experiment = _experiment(
        db_session,
        admin_user,
        start=datetime(2026, 10, 14, 0, 0),
        end=datetime(2026, 10, 16, 12, 0),
        metric_type=MetricType.CONVERSION,
        assigned=ASSIGNED_AT,
        converts=False,
    )
    try:
        yield experiment
    finally:
        _cleanup(db_session, experiment.id)


@pytest.fixture(params=["conversion", "count"])
def end_before_start_time(request, db_session, admin_user):
    """Starts 10-14 10:00 and ends 10-16 09:00 UTC: one assignment and one
    conversion a day per arm. A conversion metric's series and a count
    metric's (a mean, read by ``mean_arms``) both list the 16th."""
    metric_type = {"conversion": MetricType.CONVERSION, "count": MetricType.COUNT}
    experiment = _experiment(
        db_session,
        admin_user,
        start=SPAN_START,
        end=SPAN_END,
        metric_type=metric_type[request.param],
        assigned=SPAN_ASSIGNED_AT,
        converts=True,
    )
    try:
        yield experiment
    finally:
        _cleanup(db_session, experiment.id)


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


@pytest.fixture
def zoned(db_session, zone):
    """A session factory whose every transaction runs in ``zone``."""
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    @event.listens_for(factory, "after_begin")
    def _set_zone(_session, _transaction, connection):
        connection.execute(
            text(
                "SELECT set_config('TimeZone', :zone, true), "
                "set_config('search_path', :schema, true)"
            ),
            {"zone": zone, "schema": SCHEMA},
        )

    return factory


@pytest.fixture
def zoned_client(admin_client, zoned):
    """``admin_client`` with every request's session from ``zoned``."""

    def override_get_db():
        session = zoned()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    return admin_client


@pytest.fixture
def recorded_zones(monkeypatch):
    """The session zone each daily series' counts were read in, in order."""
    zones = []
    original = AnalysisService._daily_entries

    def recording(self, *args, **kwargs):
        zones.append(
            self.db.execute(text("SELECT current_setting('TimeZone')")).scalar()
        )
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AnalysisService, "_daily_entries", recording)
    return zones


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _from_entries(entries):
    """``{arm: [(day, assigned, converted)]}`` from the service's entries or
    ``/daily-results``' answer."""
    by_arm = {}
    for day in entries:
        for v in day["metrics"][0]["variants"]:
            by_arm.setdefault(v["variant_name"], []).append(
                (day["date"], v["assignments"], v["conversions"])
            )
    return by_arm


def _from_series(body):
    """``{arm: [(day, assigned, converted)]}`` from ``/daily``'s answer."""
    return {
        s["variant_name"]: [
            (p["date"], p["sample_size"], p["conversions"]) for p in s["values"]
        ]
        for s in body["series"]
    }


def _three_answers(zoned, client, experiment_id):
    """The service's series, ``/daily``'s and ``/daily-results``', in that
    order, each as ``_from_entries`` gives it."""
    session = zoned()
    try:
        service = _from_entries(
            AnalysisService(session).get_daily_results(experiment_id)
        )
    finally:
        session.close()
    daily = _from_series(_ok(client.get(f"/api/v1/results/{experiment_id}/daily")))
    daily_results = _from_entries(
        _ok(client.get(f"/api/v1/experiments/{experiment_id}/daily-results"))
    )
    return service, daily, daily_results


@pytest.mark.regression
def test_each_assignment_counts_on_its_utc_day_in_every_session_zone(
    zoned, zoned_client, recorded_zones, around_midnight, zone
):
    experiment = around_midnight
    want = dict.fromkeys(ARMS, EXPECTED)

    service, daily, daily_results = _three_answers(zoned, zoned_client, experiment.id)

    assert recorded_zones == [zone] * 3
    assert service == want, f"service under {zone}"
    assert daily == want, f"/daily under {zone}"
    assert daily_results == want, f"/daily-results under {zone}"
    # The days add up to the results' users.
    results = _ok(
        zoned_client.get(
            f"/api/v1/results/{experiment.id}", params={"use_cache": "false"}
        )
    )
    assert {
        v["variant_name"]: v["sample_size"] for v in results["metrics"][0]["variants"]
    } == {arm: len(ASSIGNED_AT) for arm in ARMS}


@pytest.mark.regression
def test_the_days_run_to_the_ends_utc_day_when_it_ends_earlier_in_the_day(
    zoned, zoned_client, recorded_zones, end_before_start_time, zone
):
    experiment = end_before_start_time
    want = dict.fromkeys(ARMS, SPAN_EXPECTED)

    service, daily, daily_results = _three_answers(zoned, zoned_client, experiment.id)

    assert recorded_zones == [zone] * 3
    assert service == want, f"service under {zone}"
    assert daily == want, f"/daily under {zone}"
    assert daily_results == want, f"/daily-results under {zone}"


# ---------------------------------------------------------------------------
# The day list of a start the service may hold naive or aware
# ---------------------------------------------------------------------------


class _OneExperiment:
    """A session that answers ``get_daily_results``' one query."""

    def __init__(self, experiment):
        self.experiment = experiment

    def query(self, *_entities):
        return self

    def options(self, *_options):
        return self

    def filter(self, *_clauses):
        return self

    def first(self):
        return self.experiment


@pytest.fixture
def los_angeles_process(monkeypatch):
    """This process's local zone is Los Angeles, as on a developer's laptop,
    so ``astimezone()`` on a naive value would move it by 7 hours in October;
    CI's process zone is UTC, where it would not move."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "America/Los_Angeles"
    time.tzset()
    try:
        # The probe works: a naive value is read as local time here.
        assert datetime(2026, 10, 14).astimezone(timezone.utc).hour == 7
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


def _days(monkeypatch, start, end):
    """The days ``get_daily_results`` lists for ``start`` and ``end``, as an
    in-memory experiment holds them."""
    metric = SimpleNamespace(
        id=uuid.uuid4(),
        name="Purchases",
        event_name="purchase",
        metric_type=MetricType.CONVERSION,
        is_primary=True,
    )
    experiment = SimpleNamespace(
        id=uuid.uuid4(),
        start_date=start,
        end_date=end,
        variants=[],
        metric_definitions=[metric],
    )
    monkeypatch.setattr(
        AnalysisService,
        "_daily_entries",
        lambda _self, _exp, _metrics, dates, _means: [{"date": d} for d in dates],
    )
    entries = AnalysisService(_OneExperiment(experiment)).get_daily_results(
        experiment.id
    )
    return [entry["date"] for entry in entries]


@pytest.mark.regression
def test_a_naive_start_is_a_utc_time(los_angeles_process, monkeypatch):
    # An offset-less string, which _parse_dt leaves naive.
    assert _days(monkeypatch, "2026-10-14T20:00:00", "2026-10-16T21:00:00") == [
        "2026-10-14",
        "2026-10-15",
        "2026-10-16",
    ]


@pytest.mark.regression
def test_an_aware_start_is_converted_to_utc(los_angeles_process, monkeypatch):
    # 01:30 on the 15th in Kolkata is 20:00 on the 14th in UTC.
    kolkata = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2026, 10, 15, 1, 30, tzinfo=kolkata)
    end = datetime(2026, 10, 16, 21, 0, tzinfo=timezone.utc)
    assert _days(monkeypatch, start, end) == ["2026-10-14", "2026-10-15", "2026-10-16"]


@pytest.mark.regression
def test_a_naive_start_with_no_end_runs_to_today_in_utc(
    los_angeles_process, monkeypatch
):
    today_before = datetime.now(timezone.utc).date()
    days = _days(monkeypatch, "2026-10-14T20:00:00", None)
    today_after = datetime.now(timezone.utc).date()
    assert days[0] == "2026-10-14"
    # Today in UTC, read before or after the call (they differ only when the
    # call crosses midnight UTC).
    last = date.fromisoformat(days[-1])
    assert last in (today_before, today_after)
    assert len(days) == (last - date(2026, 10, 14)).days + 1


# ---------------------------------------------------------------------------
# A cached answer
# ---------------------------------------------------------------------------


class _Redis:
    """The two calls the daily results route makes, on a dict."""

    def __init__(self):
        self.store = {}
        self.ttls = []

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, ttl, value):
        self.ttls.append((key, ttl))
        self.store[key] = value


@pytest.mark.regression
def test_an_answer_cached_under_the_same_engine_version_is_served_for_an_hour(
    admin_client, around_midnight
):
    """The key names the experiment and the engine version, and this change
    moves neither, so with CACHE_ENABLED on an answer cached before the
    upgrade under the same engine version is served until its hour is up."""
    experiment = around_midnight
    redis = _Redis()

    async def cache_on():
        return deps.CacheControl(enabled=True, redis=redis)

    app.dependency_overrides[deps.get_cache_control] = cache_on
    url = f"/api/v1/experiments/{experiment.id}/daily-results"
    key = experiments_endpoint._daily_results_cache_key(experiment.id, None)
    assert key == f"experiment_daily_results:{experiment.id}:{ENGINE_VERSION}"

    # An answer cached before the upgrade (a marker in place of its days).
    before = [{"date": "2026-10-14", "from": "before the upgrade"}]
    redis.store[key] = json.dumps(before)
    assert _ok(admin_client.get(url)) == before
    assert redis.ttls == []

    # Once it has expired, the answer is computed and kept for an hour.
    del redis.store[key]
    fresh = _ok(admin_client.get(url))
    assert _from_entries(fresh) == dict.fromkeys(ARMS, EXPECTED)
    assert redis.ttls == [(key, 3600)]
    assert json.loads(redis.store[key]) == fresh
