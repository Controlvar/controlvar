"""The daily series of a revenue, count, duration or custom metric reads its
values per user, one computation per process at a time (#2214).

``GET /results/{id}/daily`` and ``GET /experiments/{id}/daily-results`` gave
such a metric the share of users who sent its event.  They now give its mean
per assigned user by day (``mean_arms.prepare_daily_mean_arms``):
``cumulative`` is the total of the values of the users assigned by each day,
from their events by that day, over those users, so its last point is the
headline mean; ``values`` is each day's increase in that total over the
day's assignments.

One daily computation of a mean runs at a time per API process, as for
segment results: another request answers 503 with ``Retry-After``, which is
never a 500, is never cached and logs no traceback.

The dataset is ``mean_metrics_harness.SHARE_IS_NOT_THE_MEAN``, with no
database; the hand-built series on both routes over a real database is
``backend/tests/integration/api/test_daily_mean_series.py``.
"""

from __future__ import annotations

import json
import logging
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.app.api import deps
from backend.app.main import app
from backend.app.models.experiment import MetricType
from backend.app.models.user import User, UserRole
from backend.app.services import analysis_service as analysis_module
from backend.app.services import mean_arms
from backend.app.services.analysis_service import (
    DAILY_MEAN_BUSY,
    DAILY_MEAN_SLOT,
    AnalysisService,
    DailyMeanBusy,
)
from backend.tests.unit.services import mean_metrics_harness as harness

pytestmark = [pytest.mark.unit]

DAILY = f"/api/v1/results/{harness.EXPERIMENT_ID}/daily"
EXPERIMENT_DAILY = f"/api/v1/experiments/{harness.EXPERIMENT_ID}/daily-results"
DAYS = ["2026-01-05", "2026-01-06", "2026-01-07"]


def _by_hand():
    """Each variant's assignments, cumulative means and daily means by day,
    from the dataset's definition: a user is assigned at noon on one of the
    three days and a buyer buys an hour later."""
    out = {}
    for variant_id in harness.SPEND:
        users = [u for u in harness.SHARE_IS_NOT_THE_MEAN if u.variant_id == variant_id]
        assigned, added = [0, 0, 0], [Fraction(0)] * 3
        for user in users:
            day = (user.assigned_at.date() - harness.FIRST_DAY.date()).days
            assigned[day] += 1
            if user.value is not None:
                added[day] += Fraction(user.value)
        cumulative = [sum(added[: d + 1]) / sum(assigned[: d + 1]) for d in range(3)]
        daily = [added[d] / assigned[d] for d in range(3)]
        out[variant_id] = (assigned, cumulative, daily)
    return out


@pytest.fixture
def session(monkeypatch):
    s = harness.ViewsSession(harness.experiment(dated=True))
    harness.install(s, monkeypatch)
    return s


@pytest.fixture
def cache():
    """A cache that records what the daily-results route writes."""

    class _Redis:
        def __init__(self):
            self.store = {}

        async def get(self, key):
            return self.store.get(key)

        async def setex(self, key, _ttl, value):
            self.store[key] = value

    return deps.CacheControl(enabled=True, redis=_Redis())


@pytest.fixture
def client(session, cache):
    user = MagicMock(spec=User)
    user.id = 1
    user.username = "analyst"
    user.email = "analyst@example.com"
    user.role = UserRole.ANALYST
    user.is_active = True
    user.is_superuser = False
    user.hashed_password = "hashed"
    app.dependency_overrides[deps.get_current_active_user] = lambda: user
    app.dependency_overrides[deps.get_current_user] = lambda: user
    app.dependency_overrides[deps.require_experiment_read] = lambda: None
    app.dependency_overrides[deps.get_db] = lambda: session
    app.dependency_overrides[deps.get_cache_control] = lambda: cache
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides = {}


@pytest.fixture
def held_slot():
    """The daily mean slot, held as another computation holds it."""
    assert DAILY_MEAN_SLOT.acquire(blocking=False), "the slot was already taken"
    try:
        yield
    finally:
        DAILY_MEAN_SLOT.release()


def _slot_is_free() -> bool:
    if DAILY_MEAN_SLOT.acquire(blocking=False):
        DAILY_MEAN_SLOT.release()
        return True
    return False


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_the_series_is_the_mean_per_user_by_day(client, session):
    """The control's buyers spend 5.0 per user over its 2,000 users, the
    treatment's 6.5, while 10% of each buy: the share-of-users series was 0.10
    for both.  Each day's points are the hand-worked fractions, and the last
    cumulative points are the headline means."""
    response = client.get(DAILY)
    assert response.status_code == 200, response.text
    assert session.unexpected == []
    body = response.json()
    assert (body["analysis"], body["metric_id"]) == ("mean", harness.METRIC_ID)
    expected = _by_hand()
    for series in body["series"]:
        assigned, cumulative, daily = expected[series["variant_id"]]
        assert [p["date"] for p in series["values"]] == DAYS
        assert [p["sample_size"] for p in series["values"]] == assigned
        assert [p["mean"] for p in series["values"]] == [float(x) for x in daily]
        assert [p["mean"] for p in series["cumulative"]] == [
            float(x) for x in cumulative
        ]
        assert series["cumulative"][-1]["sample_size"] == harness.USERS_PER_ARM
    reference = harness.reference()
    assert {s["variant_id"]: s["cumulative"][-1]["mean"] for s in body["series"]} == {
        variant_id: float(mean) for variant_id, mean in reference.means.items()
    }


@pytest.mark.regression
def test_the_experiment_route_carries_the_same_means(client, session):
    response = client.get(EXPERIMENT_DAILY)
    assert response.status_code == 200, response.text
    expected = _by_hand()
    for day, entry in enumerate(response.json()):
        (metric,) = entry["metrics"]
        assert (metric["analysis"], metric["metric_id"]) == ("mean", harness.METRIC_ID)
        for variant in metric["variants"]:
            assigned, cumulative, daily = expected[variant["variant_id"]]
            assert variant["assignments"] == assigned[day]
            assert variant["mean"] == float(daily[day])
            assert variant["cumulative_mean"] == float(cumulative[day])


def test_a_date_range_chooses_the_days_but_the_series_counts_from_the_start(
    client,
):
    """``start_date`` shows the second day on, and its cumulative point is
    still over the users assigned since the first day."""
    full = client.get(DAILY).json()
    later = client.get(DAILY, params={"start_date": DAYS[1]}).json()
    for whole, part in zip(full["series"], later["series"]):
        assert part["values"] == whole["values"][1:]
        assert part["cumulative"] == whole["cumulative"][1:]


def test_a_conversion_metric_keeps_its_series_and_names_its_analysis(client, session):
    session.experiment.metric_definitions[0].metric_type = MetricType.CONVERSION
    body = client.get(DAILY).json()
    # metric_id stays as it was for a conversion series: the request's.
    assert (body["analysis"], body["metric_id"]) == ("proportion", None)
    for series in body["series"]:
        assert series["cumulative"][-1]["mean"] == pytest.approx(0.1)
    (metric,) = client.get(EXPERIMENT_DAILY).json()[0]["metrics"]
    assert metric["analysis"] == "proportion"
    assert "cumulative_mean" not in metric["variants"][0]


# ---------------------------------------------------------------------------
# One computation at a time
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.usefixtures("held_slot")
def test_a_busy_slot_answers_503_with_retry_after(client, cache, caplog):
    caplog.set_level(logging.DEBUG)
    for url in (DAILY, EXPERIMENT_DAILY):
        response = client.get(url)
        assert response.status_code == 503, (url, response.text)
        assert response.json()["detail"] == DAILY_MEAN_BUSY
        # The contract is the 503 and the header, not its seconds.
        assert int(response.headers["Retry-After"]) > 0
    assert cache.redis.store == {}, "a 503 was cached"
    assert not [r for r in caplog.records if r.exc_info], "a 503 logged a traceback"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.regression
def test_the_slot_is_free_again_after_each_computation(client, cache):
    """Two requests in a row on each route both answer 200, so the first
    gave the slot back; the experiment route then caches its answer."""
    for url in (DAILY, DAILY, EXPERIMENT_DAILY):
        response = client.get(url)
        assert response.status_code == 200, (url, response.text)
        assert _slot_is_free()
    (cached,) = cache.redis.store.values()
    assert json.loads(cached) == client.get(EXPERIMENT_DAILY).json()


def test_the_slot_is_free_again_after_a_failure(client, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("a read failed")

    monkeypatch.setattr(analysis_module, "prepare_daily_mean_arms", broken)
    assert client.get(DAILY).status_code == 500
    assert _slot_is_free()


@pytest.mark.usefixtures("held_slot")
def test_a_conversion_metric_does_not_wait_for_the_slot(client, session):
    session.experiment.metric_definitions[0].metric_type = MetricType.CONVERSION
    assert client.get(DAILY).status_code == 200
    assert client.get(EXPERIMENT_DAILY).status_code == 200


@pytest.mark.usefixtures("held_slot")
def test_the_service_raises_before_it_reads(session):
    """The slot is taken before anything is read, and the busy answer is its
    own exception, not one the routes map to 404 or 500."""
    service = AnalysisService(session)
    with pytest.raises(DailyMeanBusy):
        service.get_daily_results(harness.EXPERIMENT_ID)
    assert not issubclass(DailyMeanBusy, ValueError)


def test_only_the_metric_answered_is_computed(session, monkeypatch):
    """``GET /results/{id}/daily`` answers for the first metric only, so a
    secondary mean metric is not computed for it (nor takes the slot)."""
    secondary = SimpleNamespace(
        **{**vars(session.experiment.metric_definitions[0]), "is_primary": False}
    )
    secondary.id = "6f1e0b5a-3c2d-4e8f-9a01-00000000a002"
    secondary.name = "Zz secondary"
    session.experiment.metric_definitions.append(secondary)
    computed = []
    real = mean_arms.prepare_daily_mean_arms

    def spy(reader, experiment, metric, days):
        computed.append(str(metric.id))
        return real(reader, experiment, metric, days)

    monkeypatch.setattr(analysis_module, "prepare_daily_mean_arms", spy)
    AnalysisService(session).get_daily_results(
        harness.EXPERIMENT_ID, first_metric_only=True
    )
    assert computed == [harness.METRIC_ID]
