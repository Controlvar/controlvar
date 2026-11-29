"""With no primary metric, every analysis reads the metric ``GET /results``
lists first (#2383).

``GET /results`` puts the primary metric first and the rest by name, in
code-point order (``Zeta`` before ``alpha``). The bandit, the sequential and
Bayesian analyses and the live results stream took "the primary, else the
first metric", and an experiment's metrics came in the order the database
returned the rows. With no primary, those could be a different metric from
the one the results lead with, and which one could change after an unrelated
update to the table. The minimum sample size behind the recommendation was
100 with no primary, whatever the lead metric's own.

The fixture: three metrics, none primary, each with its own converters, so
the counts below say which metric was read. ``Zeta`` leads by name, is
lower-is-better and has a minimum sample of 10; the others keep the default
100. Their ids are chosen so that a CLUSTER of the metrics table on its
primary key lays them out ``mid, alpha, Zeta``; an UPDATE of ``mid`` then
writes it last, so with index scans off the database returns them
``alpha, Zeta, mid`` (the same mechanism as the export's order tests). Every
read here sees that order, and every service-level read uses a fresh session,
so no in-memory list stands in for the database's.

Rows created here are deleted at teardown: the shared test database is not
truncated between tests.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, List, Tuple

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.core.bandit_scheduler import BanditScheduler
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
from backend.app.models.segment import Segment, SegmentMember, SegmentStatus
from backend.app.services.results_streaming_service import ResultsStreamingService
from backend.app.services.sequential_testing_service import SequentialTestingService
from backend.tests.integration.api.test_export_api import (
    _clustered_on_id,
    _last_ids,
    _physical_order,
    _rewrite,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

#: Users per arm.
USERS = 40

#: Per metric, the users who converted: (control, treatment).
CONVERTERS: Dict[str, Tuple[int, int]] = {
    "Zeta": (30, 6),
    "alpha": (10, 12),
    "mid": (4, 20),
}

#: In id order, so CLUSTER lays them out in this order.
BY_ID = ("mid", "alpha", "Zeta")


@dataclass
class World:
    experiment_id: uuid.UUID
    control_id: uuid.UUID
    treatment_id: uuid.UUID
    segment_id: uuid.UUID
    #: A start_date that keeps the experiments export to experiments made
    #: from this one on.
    since: str


def _build(db_session, owner_id) -> World:
    suffix = uuid.uuid4().hex[:8]
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=3)
    experiment = Experiment(
        name=f"No primary metric {suffix}",
        key=f"no-primary-metric-{suffix}",
        status=ExperimentStatus.ACTIVE,
        experiment_type=ExperimentType.A_B,
        owner_id=owner_id,
        start_date=start,
        sequential_testing_enabled=True,
        sequential_testing_config={"method": "msprt"},
        bayesian_enabled=True,
        bayesian_config={"prior_family": "beta", "alpha": 1.0, "beta": 1.0},
    )
    db_session.add(experiment)
    db_session.flush()
    control = Variant(
        experiment_id=experiment.id,
        name="control",
        is_control=True,
        traffic_allocation=50,
    )
    treatment = Variant(
        experiment_id=experiment.id,
        name="treatment",
        is_control=False,
        traffic_allocation=50,
    )
    db_session.add_all([control, treatment])
    for metric_id, name in zip(_last_ids(3), BY_ID):
        db_session.add(
            Metric(
                id=metric_id,
                experiment_id=experiment.id,
                name=name,
                event_name=f"ev_{name.lower()}",
                metric_type=MetricType.CONVERSION,
                is_primary=False,
                lower_is_better=name == "Zeta",
                minimum_sample_size=10 if name == "Zeta" else 100,
            )
        )
    db_session.flush()

    rows: List = []
    members: List[str] = []
    for arm, variant in enumerate((control, treatment)):
        for i in range(USERS):
            user_id = f"np-{suffix}-{variant.name}-{i}"
            members.append(user_id)
            rows.append(
                Assignment(
                    experiment_id=experiment.id,
                    variant_id=variant.id,
                    user_id=user_id,
                    created_at=start.replace(tzinfo=None),
                )
            )
            for name, converted in CONVERTERS.items():
                if i < converted[arm]:
                    rows.append(
                        Event(
                            event_type=f"ev_{name.lower()}",
                            event_name=f"ev_{name.lower()}",
                            user_id=user_id,
                            experiment_id=experiment.id,
                            variant_id=variant.id,
                            value=1.0,
                            created_at=(start + timedelta(days=1)).isoformat(),
                        )
                    )
    segment = Segment(
        name=f"No primary metric {suffix}",
        kind="id_list",
        status=SegmentStatus.ACTIVE,
        owner_id=owner_id,
    )
    db_session.add_all(rows)
    db_session.add(segment)
    db_session.flush()
    db_session.add_all(
        SegmentMember(segment_id=segment.id, member_id=member) for member in members
    )
    db_session.commit()
    return World(
        experiment.id,
        control.id,
        treatment.id,
        segment.id,
        (experiment.created_at - timedelta(seconds=1)).isoformat(),
    )


def _remove(db_session, world: World) -> None:
    db_session.rollback()
    db_session.query(SegmentMember).filter(
        SegmentMember.segment_id == world.segment_id
    ).delete(synchronize_session=False)
    db_session.query(Segment).filter(Segment.id == world.segment_id).delete(
        synchronize_session=False
    )
    for model in (AnalysisSnapshot, Event, Assignment, Metric, Variant):
        db_session.query(model).filter(
            model.experiment_id == world.experiment_id
        ).delete(synchronize_session=False)
    db_session.query(Experiment).filter(Experiment.id == world.experiment_id).delete(
        synchronize_session=False
    )
    db_session.commit()


def _names_without_order(db_session, world: World) -> List[str]:
    names = [
        name
        for (name,) in db_session.query(Metric.name)
        .filter(Metric.experiment_id == world.experiment_id)
        .all()
    ]
    db_session.commit()
    return names


@pytest.fixture
def world(db_session, admin_user) -> Iterator[World]:
    """The experiment, its metrics read back ``alpha, Zeta, mid`` by the
    database for the whole test."""
    built = _build(db_session, admin_user.id)
    try:
        _clustered_on_id(db_session, Metric)
        with _physical_order(db_session):
            assert _names_without_order(db_session, built) == list(BY_ID)
            mid = (
                db_session.query(Metric.id)
                .filter(Metric.experiment_id == built.experiment_id)
                .filter(Metric.name == "mid")
                .scalar()
            )
            _rewrite(db_session, Metric, mid)
            assert _names_without_order(db_session, built) == [
                "alpha",
                "Zeta",
                "mid",
            ], "the plant did not move the row"
            yield built
    finally:
        _remove(db_session, built)


def _fresh_session(db_session):
    session = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)()
    session.execute(text("SET search_path TO test_experimentation"))
    return session


def _ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def _zeta_by_arm(world: World) -> Dict[str, int]:
    control, treatment = CONVERTERS["Zeta"]
    return {str(world.control_id): control, str(world.treatment_id): treatment}


def test_the_sequential_analysis_reads_the_lead_metric(
    world, admin_client, monkeypatch
):
    """``/sequential`` and the ``sequential_testing`` block of ``/results``."""
    analysed = []
    run = SequentialTestingService.run_sequential_analysis

    def spy(self, **kwargs):
        analysed.append(
            (
                kwargs["control_successes"],
                kwargs["control_total"],
                kwargs["treatment_successes"],
                kwargs["treatment_total"],
            )
        )
        return run(self, **kwargs)

    monkeypatch.setattr(SequentialTestingService, "run_sequential_analysis", spy)
    base = f"/api/v1/results/{world.experiment_id}"
    route = _ok(admin_client.get(f"{base}/sequential"))
    embedded = _ok(admin_client.get(base, params={"use_cache": "false"}))
    assert analysed == [(30, USERS, 6, USERS), (30, USERS, 6, USERS)]
    assert embedded["sequential_testing"]["msprt_result"] == route["msprt_result"]


def test_the_bayesian_analysis_reads_the_lead_metric(world, admin_client):
    """``/bayesian`` and the ``bayesian_results`` block of ``/results``: a
    Beta(1, 1) prior updated with each arm's Zeta converters."""
    base = f"/api/v1/results/{world.experiment_id}"
    expected = {
        "control": (1.0 + 30, 1.0 + USERS - 30),
        "treatment": (1.0 + 6, 1.0 + USERS - 6),
    }
    for body in (
        _ok(admin_client.get(f"{base}/bayesian")),
        _ok(admin_client.get(base, params={"use_cache": "false"}))["bayesian_results"],
    ):
        assert {
            v["variant_key"]: (v["posterior"]["alpha"], v["posterior"]["beta"])
            for v in body["variant_results"]
        } == expected


def test_the_bandit_reads_the_lead_metric(world, db_session):
    """The tick's PostgreSQL counts and the metric's direction."""
    session = _fresh_session(db_session)
    try:
        experiment = (
            session.query(Experiment).filter(Experiment.id == world.experiment_id).one()
        )
        scheduler = BanditScheduler(session)
        scheduler._stats_from_dynamodb = lambda *_args: None
        arms = [str(world.control_id), str(world.treatment_id)]
        stats = scheduler.get_variant_stats_from_counters(
            world.experiment_id, arms, experiment=experiment
        )
        assert {arm: stats[arm].successes for arm in arms} == _zeta_by_arm(world)
        assert {arm: stats[arm].pulls for arm in arms} == dict.fromkeys(arms, USERS)
        assert BanditScheduler._primary_lower_is_better(experiment) is True
    finally:
        session.close()


def test_the_live_results_stream_reads_the_lead_metric(world, db_session):
    factory = sessionmaker(bind=db_session.get_bind())
    snapshot = asyncio.run(
        ResultsStreamingService(factory).get_live_snapshot(str(world.experiment_id))
    )
    assert snapshot["event"] == "results_update", snapshot
    assert {
        v["name"]: (v["participant_count"], v["conversion_count"])
        for v in snapshot["variants"]
    } == {"control": (USERS, 30), "treatment": (USERS, 6)}


def test_the_recommendation_reads_the_lead_metrics_minimum_sample(world, admin_client):
    """Zeta's treatment wins (lower is better) with 40 users per arm: enough
    for Zeta's minimum of 10. The minimum was 100 with no primary."""
    body = _ok(
        admin_client.get(
            f"/api/v1/results/{world.experiment_id}", params={"use_cache": "false"}
        )
    )
    assert body["metrics"][0]["metric_name"] == "Zeta"
    assert body["summary"]["winning_variant_id"] == str(world.treatment_id)
    assert body["summary"]["recommendation"] == "SHIP_VARIANT"


def test_the_export_and_the_report_carry_that_recommendation(world, admin_client):
    report = _ok(
        admin_client.get(f"/api/v1/export/reports/experiments/{world.experiment_id}")
    )
    assert [row["recommendation"] for row in report["experiments"]] == ["SHIP_VARIANT"]
    exported = _ok(
        admin_client.get(
            "/api/v1/export/experiments",
            params={"format": "json", "start_date": world.since},
        )
    )
    assert [
        row["recommendation"]
        for row in exported
        if row["experiment_id"] == str(world.experiment_id)
    ] == ["SHIP_VARIANT"]


def test_the_saved_segment_recommendation_reads_the_lead_metrics_minimum_sample(
    world, admin_client
):
    """A segment of every assigned user: the same answer as the results."""
    body = _ok(
        admin_client.get(
            f"/api/v1/results/{world.experiment_id}/segments/{world.segment_id}"
        )
    )
    assert body["summary"]["winning_variant_id"] == str(world.treatment_id)
    assert body["summary"]["recommendation"] == "SHIP_VARIANT"


def test_the_experiment_lists_its_metrics_by_name_in_code_point_order(
    world, admin_client
):
    body = _ok(admin_client.get(f"/api/v1/experiments/{world.experiment_id}"))
    assert [m["name"] for m in body["metrics"]] == ["Zeta", "alpha", "mid"]
