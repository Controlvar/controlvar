"""The daily series of a revenue metric, worked out by hand over three days
(#2214).

Through the real routes and a real database, a revenue primary metric over
three days, 4 users per arm:

control (assigned on days 0, 0, 1, 2):
  c1 assigned day 0, buys 10 on day 0 and 30 on day 2;
  c2 assigned day 0, buys nothing;
  c3 assigned day 1, buys 20 on day 1, and 7 dated day 0, before it was
     assigned (it counts from day 1, its day of assignment);
  c4 assigned day 2, buys 40 on day 2, and a value of 2e12 on day 2, beyond
     the bound, which ``/results`` does not add (it still counts c4 as a
     buyer), so neither does the series.
treatment (assigned on days 0, 1, 1, 2):
  t1 assigned day 0, buys 50 on day 1;
  t2 assigned day 1, buys nothing;
  t3 assigned day 1, buys 5 and 15 on day 1;
  t4 assigned day 2, buys 60 on day 2.

``cumulative`` is the total of the values of the users assigned by each day,
from their events by that day, over those users; ``values`` is each day's
increase in that total over the day's assignments:

control:   totals 10, 37, 107 over 2, 3, 4 users: 5, 37/3, 26.75; daily 5, 27, 70
treatment: totals 0, 70, 130 over 1, 3, 4 users:  0, 70/3, 32.5;  daily 0, 35, 60

The last cumulative points, 26.75 and 32.5, are ``GET /results``' means.  A
series that divided by the day's senders, or counted the share of buyers,
answers other numbers on every day.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest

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

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: Day 0, midnight UTC: naive, as ``assignments.created_at`` is stored.
DAY0 = datetime(2026, 3, 2)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
DATES = ["2026-03-02", "2026-03-03", "2026-03-04"]

#: (arm, label, assigned at, [(happened at, value)]).
USERS = [
    (
        "control",
        "c1",
        DAY0 + 10 * HOUR,
        [(DAY0 + 11 * HOUR, 10.0), (DAY0 + 2 * DAY + 9 * HOUR, 30.0)],
    ),
    ("control", "c2", DAY0 + 12 * HOUR, []),
    (
        "control",
        "c3",
        DAY0 + DAY + 8 * HOUR,
        [(DAY0 + DAY + 9 * HOUR, 20.0), (DAY0 + 23 * HOUR, 7.0)],
    ),
    (
        "control",
        "c4",
        DAY0 + 2 * DAY + 8 * HOUR,
        [(DAY0 + 2 * DAY + 10 * HOUR, 40.0), (DAY0 + 2 * DAY + 11 * HOUR, 2e12)],
    ),
    ("treatment", "t1", DAY0 + 9 * HOUR, [(DAY0 + DAY + 9 * HOUR, 50.0)]),
    ("treatment", "t2", DAY0 + DAY + 10 * HOUR, []),
    (
        "treatment",
        "t3",
        DAY0 + DAY + 11 * HOUR,
        [(DAY0 + DAY + 12 * HOUR, 5.0), (DAY0 + DAY + 13 * HOUR, 15.0)],
    ),
    ("treatment", "t4", DAY0 + 2 * DAY + 7 * HOUR, [(DAY0 + 2 * DAY + 8 * HOUR, 60.0)]),
]

#: Per arm: users assigned each day, cumulative means, daily means.
EXPECTED = {
    "control": ([2, 1, 1], [5.0, 37 / 3, 26.75], [5.0, 27.0, 70.0]),
    "treatment": ([1, 2, 1], [0.0, 70 / 3, 32.5], [0.0, 35.0, 60.0]),
}


@pytest.fixture
def three_days(db_session, admin_user):
    suffix = uuid.uuid4().hex[:8]
    experiment = Experiment(
        name=f"Three days of revenue {suffix}",
        key=f"three-days-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        owner_id=admin_user.id,
        start_date=DAY0,
        end_date=DAY0 + 2 * DAY + 23 * HOUR,
    )
    db_session.add(experiment)
    db_session.flush()
    variants = {
        name: Variant(
            experiment_id=experiment.id,
            name=name,
            is_control=name == "control",
            traffic_allocation=50,
        )
        for name in ("control", "treatment")
    }
    db_session.add_all(variants.values())
    db_session.add(
        Metric(
            experiment_id=experiment.id,
            name="Revenue",
            event_name="purchase",
            metric_type=MetricType.REVENUE,
            is_primary=True,
        )
    )
    db_session.flush()
    for arm, label, assigned, purchases in USERS:
        user_id = f"three-days-{suffix}-{label}"
        db_session.add(
            Assignment(
                experiment_id=experiment.id,
                variant_id=variants[arm].id,
                user_id=user_id,
                created_at=assigned,
                updated_at=assigned,
            )
        )
        for happened, value in purchases:
            db_session.add(
                Event(
                    event_type="purchase",
                    event_name="purchase",
                    user_id=user_id,
                    experiment_id=experiment.id,
                    variant_id=variants[arm].id,
                    value=value,
                    created_at=happened,
                    updated_at=happened,
                )
            )
    db_session.commit()
    db_session.refresh(experiment)
    try:
        yield experiment
    finally:
        db_session.rollback()
        for model in (AnalysisSnapshot, Event, Assignment, Metric, Variant):
            db_session.query(model).filter(model.experiment_id == experiment.id).delete(
                synchronize_session=False
            )
        db_session.query(Experiment).filter(Experiment.id == experiment.id).delete(
            synchronize_session=False
        )
        db_session.commit()


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.regression
def test_the_daily_series_of_a_revenue_metric_is_its_mean_by_day(
    admin_client, three_days
):
    exp = three_days
    results = _ok(
        admin_client.get(f"/api/v1/results/{exp.id}", params={"use_cache": "false"})
    )
    (metric,) = results["metrics"]
    headline = {v["variant_name"]: v["mean"] for v in metric["variants"]}
    assert headline == {"control": 26.75, "treatment": 32.5}

    daily = _ok(admin_client.get(f"/api/v1/results/{exp.id}/daily"))
    assert (daily["analysis"], daily["metric_id"]) == ("mean", metric["metric_id"])
    for series in daily["series"]:
        assigned, cumulative, values = EXPECTED[series["variant_name"]]
        assert [p["date"] for p in series["values"]] == DATES
        assert [p["sample_size"] for p in series["values"]] == assigned
        assert [p["mean"] for p in series["values"]] == values
        assert [p["mean"] for p in series["cumulative"]] == cumulative
        assert [p["sample_size"] for p in series["cumulative"]] == [
            sum(assigned[: d + 1]) for d in range(3)
        ]
        assert series["cumulative"][-1]["mean"] == headline[series["variant_name"]]

    by_day = _ok(admin_client.get(f"/api/v1/experiments/{exp.id}/daily-results"))
    assert [day["date"] for day in by_day] == DATES
    for d, day in enumerate(by_day):
        (entry,) = day["metrics"]
        assert (entry["analysis"], entry["metric_id"]) == ("mean", metric["metric_id"])
        for variant in entry["variants"]:
            assigned, cumulative, values = EXPECTED[variant["variant_name"]]
            assert variant["assignments"] == assigned[d]
            assert variant["mean"] == values[d]
            assert variant["cumulative_mean"] == cumulative[d]
    last = {
        v["variant_name"]: v["cumulative_mean"]
        for v in by_day[-1]["metrics"][0]["variants"]
    }
    assert last == headline


def test_the_daily_buyers_are_still_counted_by_their_first_purchase(
    admin_client, three_days
):
    """``conversions`` stays the users whose first purchase falls on the day
    (c3's first, the one dated before it was assigned, is on day 0)."""
    daily = _ok(admin_client.get(f"/api/v1/results/{three_days.id}/daily"))
    buyers = {
        s["variant_name"]: [p["conversions"] for p in s["values"]]
        for s in daily["series"]
    }
    assert buyers == {"control": [2, 0, 1], "treatment": [0, 2, 1]}


def test_an_assignment_outside_the_days_counts_on_the_nearest_one(
    admin_client, db_session, three_days
):
    """A control user assigned a day before day 0, with no purchase, counts
    on day 0 for the revenue metric, so the series still ends at the
    headline (107 over 5 users).  A conversion metric beside it counts that
    day's assignments as before, without them.  Under a date range the
    cumulative points still count from the experiment's start.  A full day
    early keeps this user before day 0 in any database time zone; the other
    users' days are UTC's."""
    exp = three_days
    control = next(v for v in exp.variants if v.is_control)
    db_session.add(
        Assignment(
            experiment_id=exp.id,
            variant_id=control.id,
            user_id=f"{exp.key}-c0-early",
            created_at=DAY0 - DAY,
            updated_at=DAY0 - DAY,
        )
    )
    db_session.add(
        Metric(
            experiment_id=exp.id,
            name="Purchased",
            event_name="purchase",
            metric_type=MetricType.CONVERSION,
            is_primary=False,
        )
    )
    db_session.commit()

    by_day = _ok(admin_client.get(f"/api/v1/experiments/{exp.id}/daily-results"))
    day0 = {m["metric_name"]: m for m in by_day[0]["metrics"]}
    assigned = {
        name: next(v["assignments"] for v in m["variants"] if v["is_control"])
        for name, m in day0.items()
    }
    assert assigned == {"Revenue": 3, "Purchased": 2}

    results = _ok(
        admin_client.get(f"/api/v1/results/{exp.id}", params={"use_cache": "false"})
    )
    revenue = next(m for m in results["metrics"] if m["metric_name"] == "Revenue")
    headline = next(v["mean"] for v in revenue["variants"] if v["is_control"])
    assert headline == 107 / 5

    daily = _ok(admin_client.get(f"/api/v1/results/{exp.id}/daily"))
    series = next(s for s in daily["series"] if s["is_control"])
    assert series["cumulative"][-1]["mean"] == headline
    later = _ok(
        admin_client.get(
            f"/api/v1/results/{exp.id}/daily", params={"start_date": DATES[1]}
        )
    )
    first = next(s for s in later["series"] if s["is_control"])["cumulative"][0]
    assert (first["date"], first["sample_size"], first["conversions"]) == (
        DATES[1],
        4,
        2,
    )
