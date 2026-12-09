"""
Winsorization caps each user's total of a mean metric in every results view
(#2214, #1735), through the real routes and a real database.

The dataset is the one the unit tests read (``mean_metrics_harness``), stored:
2,000 users per arm, assigned over three days and balanced on ``platform``
(``ios`` or ``web``), every 10th of them a buyer.  The control's buyers spend
40 (web) or 60 (ios), the treatment's 52 or 78, so the means per user are 5.0
and 6.5.  Every user's exposure carries their platform, so a breakdown by it
has the two rows.

The experiment stores ``variance_reduction_config.method`` ``winsorization``:

* at the 95th percentile the cap is 52.4 (every user's total, the 3,600 with
  none as 0, interpolated between the 3,800th and the 3,801st): the 100
  control buyers at 60 and the 100 treatment buyers at 78 are set to 52.4, so
  every view reads the means 4.62 and 5.22 and carries the same
  ``winsorization``.  A segment of the ``ios`` users is capped at its own
  members' cap, 60.9: its control's 60s are under it, its treatment's 78s
  are not;
* at the 90th percentile the cap is 4.0, below every buyer's total, so
  nothing is capped and every view reads 5.0 and 6.5.

Before, the method was stored and capped nothing: every view read 5.0 and
6.5 at both percentiles.

Rows created here are deleted in fixture teardown because the shared test
database is not truncated between tests.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event, EventType
from backend.app.models.experiment import (
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)
from backend.app.models.segment import Segment, SegmentMember, SegmentStatus
from backend.app.services.results_streaming_service import ResultsStreamingService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

USERS_PER_ARM = 2_000
BUYER_EVERY = 10
SPEND = {"control": (40.0, 60.0), "treatment": (52.0, 78.0)}
DAYS = 3
PLATFORM = "platform"


def _platform(i: int) -> str:
    return "web" if i % (2 * BUYER_EVERY) < BUYER_EVERY else "ios"


def _spend(arm: str, i: int):
    if i % BUYER_EVERY:
        return None
    low, high = SPEND[arm]
    return low if (i // BUYER_EVERY) % 2 == 0 else high


def _user(exp, arm: str, i: int) -> str:
    return f"wins-{exp.key}-{arm}-{i}"


class _SharedSession:
    """The test session, handed to the streaming service; close() is a no-op."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def _make(db_session, make_experiment, config) -> Any:
    suffix = uuid.uuid4().hex[:8]
    first_day = (datetime.now(timezone.utc) - timedelta(days=DAYS + 2)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    exp = make_experiment(
        name=f"Winsorized revenue {suffix}",
        key=f"winsorized-revenue-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        start_date=first_day,
        end_date=first_day + timedelta(days=DAYS - 1, hours=23),
        bayesian_enabled=True,
        bayesian_config={"prior_family": "beta", "alpha": 1.0, "beta": 1.0},
        sequential_testing_enabled=True,
        sequential_testing_config={"method": "msprt"},
        balance_within={"attribute": PLATFORM, "values": ["ios", "web"]},
        variance_reduction_config=config,
    )
    db_session.add_all(
        [
            Variant(
                experiment_id=exp.id,
                name=arm,
                is_control=arm == "control",
                traffic_allocation=50,
            )
            for arm in SPEND
        ]
        + [
            Metric(
                experiment_id=exp.id,
                name="Revenue per user",
                event_name="purchase",
                metric_type=MetricType.REVENUE,
                is_primary=True,
                minimum_sample_size=100,
            )
        ]
    )
    db_session.commit()
    db_session.refresh(exp)
    ids = {v.name: v.id for v in exp.variants}
    assignments: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []
    for arm, variant_id in ids.items():
        for i in range(USERS_PER_ARM):
            assigned = (first_day + timedelta(days=i % DAYS, hours=12)).replace(
                tzinfo=None
            )
            user = _user(exp, arm, i)
            assignments.append(
                {
                    "id": uuid.uuid4(),
                    "experiment_id": exp.id,
                    "variant_id": variant_id,
                    "user_id": user,
                    "created_at": assigned,
                    "balance_group": _platform(i),
                    "balance_seq": len(assignments),
                }
            )
            events.append(
                {
                    "id": uuid.uuid4(),
                    "event_type": EventType.EXPOSURE.value,
                    "event_name": "exposure",
                    "user_id": user,
                    "experiment_id": exp.id,
                    "variant_id": variant_id,
                    "event_metadata": {PLATFORM: _platform(i)},
                    "created_at": assigned.isoformat() + "+00:00",
                    "updated_at": assigned,
                }
            )
            spent = _spend(arm, i)
            if spent is not None:
                bought = assigned + timedelta(hours=1)
                events.append(
                    {
                        "id": uuid.uuid4(),
                        "event_type": "purchase",
                        "event_name": "purchase",
                        "user_id": user,
                        "experiment_id": exp.id,
                        "variant_id": variant_id,
                        "value": spent,
                        "event_metadata": {PLATFORM: _platform(i)},
                        "created_at": bought.isoformat() + "+00:00",
                        "updated_at": bought,
                    }
                )
    db_session.bulk_insert_mappings(Assignment, assignments)
    db_session.bulk_insert_mappings(Event, events)
    db_session.commit()
    db_session.refresh(exp)
    return exp


def _cleanup(db_session, exp, segments) -> None:
    db_session.rollback()
    for segment_id in segments:
        db_session.query(SegmentMember).filter(
            SegmentMember.segment_id == segment_id
        ).delete(synchronize_session=False)
        db_session.query(Segment).filter(Segment.id == segment_id).delete(
            synchronize_session=False
        )
    for model in (AnalysisSnapshot, Event, Assignment):
        db_session.query(model).filter(model.experiment_id == exp.id).delete(
            synchronize_session=False
        )
    db_session.commit()


@pytest.fixture
def world(db_session, make_experiment, admin_user):
    """``world(config)``: the dataset under ``config``, and ``segment(users)``
    for an ID-list segment of those users."""
    made: List[Any] = []
    segments: List[uuid.UUID] = []

    def make(config):
        exp = _make(db_session, make_experiment, config)
        made.append(exp)
        return exp

    def segment(members):
        row = Segment(
            name=f"wins ios {uuid.uuid4().hex[:6]}",
            kind="id_list",
            status=SegmentStatus.ACTIVE,
            owner_id=admin_user.id,
        )
        db_session.add(row)
        db_session.flush()
        segments.append(row.id)
        db_session.add_all(
            SegmentMember(segment_id=row.id, member_id=member) for member in members
        )
        db_session.commit()
        return row.id

    make.segment = segment  # type: ignore[attr-defined]
    yield make
    for exp in made:
        _cleanup(db_session, exp, segments)


def _get(client, url: str, **params) -> Any:
    response = client.get(url, params=params)
    assert response.status_code == 200, (url, response.text)
    return response.json()


def _by_name(variants, key="variant_name", value="mean") -> Dict[str, float]:
    return {v[key]: v[value] for v in variants}


def _weighted(segments) -> Dict[str, float]:
    """Each variant's rows' users times means over their users."""
    totals: Dict[str, List[float]] = {}
    for segment in segments:
        for v in segment["variants"]:
            seen = totals.setdefault(v["variant_name"], [0.0, 0.0])
            seen[0] += v["mean"] * v["sample_size"]
            seen[1] += v["sample_size"]
    return {name: total / users for name, (total, users) in totals.items()}


def _state(state, ids) -> Dict[str, Any]:
    """``winsorization`` with its variants by name, in a fixed order."""
    names = {str(v): k for k, v in ids.items()}
    return {
        **state,
        "variants": sorted(
            ({**v, "variant_id": names[v["variant_id"]]} for v in state["variants"]),
            key=lambda v: v["variant_id"],
        ),
    }


def _expected(percentile, cap, clipped, users_with_value=200, reason=None):
    return {
        "applied": reason is None,
        "percentile": percentile,
        "cap": pytest.approx(cap, abs=1e-9),
        "reason": reason,
        "variants": [
            {
                "variant_id": "control",
                "users_with_value": users_with_value,
                "clipped_users": clipped[0],
            },
            {
                "variant_id": "treatment",
                "users_with_value": users_with_value,
                "clipped_users": clipped[1],
            },
        ],
    }


def _every_view(client, db_session, exp) -> Dict[str, Any]:
    """Each view's means by variant name, and its ``winsorization``."""
    base = f"/api/v1/results/{exp.id}"
    views: Dict[str, Any] = {}

    results = _get(client, base, use_cache="false")
    (metric,) = results["metrics"]
    views["results"] = (_by_name(metric["variants"]), metric["winsorization"])

    alias = _get(client, f"/api/v1/experiments/{exp.id}/results")
    (metric,) = alias["metrics"]
    views["results alias"] = (_by_name(metric["variants"]), metric["winsorization"])

    bayesian = _get(client, f"{base}/bayesian")
    views["bayesian"] = (
        {r["variant_key"]: r["posterior"]["mean"] for r in bayesian["variant_results"]},
        bayesian["winsorization"],
    )

    sequential = _get(client, f"{base}/sequential")
    sequence = sequential["confidence_sequence"]
    views["sequential"] = (
        {"difference": (sequence["lower"] + sequence["upper"]) / 2},
        sequential["winsorization"],
    )

    plan = _get(client, f"{base}/sample-size")
    views["sample size"] = ({"control": plan["baseline_mean"]}, plan["winsorization"])

    daily = _get(client, f"{base}/daily")
    views["daily"] = (
        {s["variant_name"]: s["cumulative"][-1]["mean"] for s in daily["series"]},
        daily["winsorization"],
    )

    days = _get(client, f"/api/v1/experiments/{exp.id}/daily-results")
    (last,) = days[-1]["metrics"]
    views["daily-results"] = (
        _by_name(last["variants"], value="cumulative_mean"),
        last["winsorization"],
    )

    breakdown = _get(client, base, breakdown=PLATFORM, use_cache="false")["breakdown"]
    views["breakdown"] = (_weighted(breakdown["segments"]), breakdown["winsorization"])

    segmented = _get(
        client, f"/api/v1/experiments/{exp.id}/segmented-results/{PLATFORM}"
    )
    rows = [{"variants": s["metrics"][0]["variants"]} for s in segmented["segments"]]
    for row in rows:
        for v in row["variants"]:
            v.setdefault("mean", 0.0)
    states = {repr(s["metrics"][0]["winsorization"]) for s in segmented["segments"]}
    assert len(states) == 1, states
    views["segmented-results"] = (
        _weighted(rows),
        segmented["segments"][0]["metrics"][0]["winsorization"],
    )

    groups = _get(client, f"{base}/balanced-groups")["groups"]
    views["balanced groups"] = (_weighted(groups["segments"]), groups["winsorization"])

    service = ResultsStreamingService(lambda: _SharedSession(db_session))
    live = asyncio.run(service.get_live_snapshot(str(exp.id)))
    assert live.get("event") == "results_update", live
    views["live"] = (_by_name(live["variants"], key="name"), live["winsorization"])
    return views


def _expected_means(view: str, control: float, treatment: float) -> Dict[str, Any]:
    if view == "sequential":
        return {"difference": pytest.approx(treatment - control, abs=1e-9)}
    if view == "sample size":
        return {"control": pytest.approx(control, abs=1e-9)}
    return {
        "control": pytest.approx(control, abs=1e-9),
        "treatment": pytest.approx(treatment, abs=1e-9),
    }


@pytest.mark.regression
def test_every_view_reads_one_set_of_capped_values(admin_client, db_session, world):
    """At the 95th percentile every view, the export included, reads the
    means 4.62 and 5.22 and carries one ``winsorization``: cap 52.4, 100
    users capped in each arm.  Before, every view read 5.0 and 6.5."""
    exp = world({"method": "winsorization", "winsorization_percentile": 95})
    ids = {v.name: v.id for v in exp.variants}
    expected = _expected(95.0, 52.4, (100, 100))
    for view, (means, state) in _every_view(admin_client, db_session, exp).items():
        assert means == _expected_means(view, 4.62, 5.22), view
        assert _state(state, ids) == expected, view

    rows = {
        row["variant_name"]: row
        for row in _get(admin_client, "/api/v1/export/variants", format="json")
        if row["experiment_id"] == str(exp.id)
    }
    assert rows["treatment"]["relative_improvement_pct"] == pytest.approx(
        (5.22 - 4.62) / 4.62 * 100, rel=1e-9
    )


def test_a_segment_is_capped_at_its_own_members_cap(admin_client, world):
    """A segment of the ``ios`` users (1,000 per arm; the control's 100
    buyers spend 60, the treatment's 78): the cap of its 2,000 members is
    60.9, so only the treatment's buyers are capped, and the means are 6.0
    and 6.09."""
    exp = world({"method": "winsorization", "winsorization_percentile": 95})
    ids = {v.name: v.id for v in exp.variants}
    members = [
        _user(exp, arm, i)
        for arm in SPEND
        for i in range(USERS_PER_ARM)
        if _platform(i) == "ios"
    ]
    segment_id = world.segment(members)
    body = _get(admin_client, f"/api/v1/results/{exp.id}/segments/{segment_id}")
    (metric,) = body["metrics"]
    assert _by_name(metric["variants"]) == {
        "control": pytest.approx(6.0, abs=1e-9),
        "treatment": pytest.approx(6.09, abs=1e-9),
    }
    assert _state(metric["winsorization"], ids) == _expected(
        95.0, 60.9, (0, 100), users_with_value=100
    )


def test_a_cap_below_every_buyer_leaves_every_view_as_it_was(
    admin_client, db_session, world
):
    """At the 90th percentile the cap is 4.0, below every buyer's total:
    nothing is capped, every view reads 5.0 and 6.5, and each says why."""
    exp = world({"method": "winsorization", "winsorization_percentile": 90})
    ids = {v.name: v.id for v in exp.variants}
    expected = _expected(90.0, 4.0, (0, 0), reason="cap_below_every_positive_value")
    for view, (means, state) in _every_view(admin_client, db_session, exp).items():
        assert means == _expected_means(view, 5.0, 6.5), view
        assert _state(state, ids) == expected, view


@pytest.mark.regression
@pytest.mark.parametrize(
    "status",
    [ExperimentStatus.DRAFT, ExperimentStatus.ACTIVE, ExperimentStatus.COMPLETED],
)
def test_a_started_or_ended_experiment_is_capped_too(
    admin_client, db_session, world, status
):
    """The method was stored and capped nothing before; from this engine
    on, an experiment that stores it is capped whatever its state, a running
    or an ended one included, and says so."""
    exp = world({"method": "winsorization", "winsorization_percentile": 95})
    exp.status = status
    db_session.commit()
    ids = {v.name: v.id for v in exp.variants}
    results = _get(admin_client, f"/api/v1/results/{exp.id}", use_cache="false")
    (metric,) = results["metrics"]
    assert _by_name(metric["variants"]) == _expected_means("results", 4.62, 5.22)
    assert _state(metric["winsorization"], ids) == _expected(95.0, 52.4, (100, 100))


@pytest.mark.parametrize(
    "config",
    [
        None,
        {"method": "none", "winsorization_percentile": 99.0},
        {
            "method": "cuped",
            "covariate_lookback_days": 7,
            "winsorization_percentile": 99.0,
        },
    ],
    ids=["nothing_stored", "none", "cuped"],
)
def test_without_the_method_no_view_is_capped(admin_client, db_session, world, config):
    """Every stored setting carries a winsorization_percentile; only the
    method turns it on.  The views read 5.0 and 6.5 with ``winsorization``
    null."""
    exp = world(config)
    for view, (means, state) in _every_view(admin_client, db_session, exp).items():
        assert means == _expected_means(view, 5.0, 6.5), view
        assert state is None, view
