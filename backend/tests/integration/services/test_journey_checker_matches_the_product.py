"""The journey checker's expected numbers against the product's own, on one
small experiment written with the models (#2381).

The experiment has two arms, a conversion metric and CUPED with a 7-day
lookback. Its users are written as a history plan and as the rows the
history loader writes for that plan: each assignment, each purchase tagged
with the experiment, untagged purchases inside the lookback (history),
outside it, and after the user's assignment (neither history nor a
conversion), and for some users with no other history a purchase inside the
lookback tagged with another experiment (history too: ``docs/api/cuped.md``
lets history carry any experiment key). The checker computes what the server
must answer from the plan
(``journey.expected``: ``cuped`` for the CUPED route, ``reference.compare``
and ``reference.newcombe_interval`` for ``/results``), and each of
``get_cuped_results_data`` and ``get_experiment_results(use_cache=False)``
must agree to 1e-9, judged as the checker judges a server's answer.
"""

from __future__ import annotations

import json
import random
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backend.app.api.v1.endpoints import results as results_module
from backend.app.models.analysis_snapshot import AnalysisSnapshot
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import (
    ExperimentStatus,
    ExperimentType,
    Metric,
    MetricType,
    Variant,
)

LIBRARY_ROOT = Path(__file__).resolve().parents[4] / "tests" / "ground_truth"
if str(LIBRARY_ROOT) not in sys.path:
    sys.path.insert(0, str(LIBRARY_ROOT))

from ground_truth import journey

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: Naive UTC, as the models store it; each user is assigned a minute apart.
BASE = datetime(2026, 9, 21, 9, 0, 0)
USERS_PER_ARM = 150
START = {"app": "shoplab", "scenario": "product-comparison", "seed": 7, "days": 3}


def _key(experiment_key: str) -> journey.Key:
    row = {"feature": "numbers", "tolerance": 1e-9, "metric": "Purchase"}
    arms = {"event": "purchase", "control": "standard", "treatment": "one_page"}
    return journey.parse(
        {
            "journey": "product-comparison",
            "app": "shoplab",
            "title": "The checker against the product",
            "experiment": {
                "key": experiment_key,
                "search": experiment_key,
                "confidence_level": 0.95,
                "correction_method": "benjamini_hochberg",
            },
            "applies_to": ["core", "full"],
            "features": ["numbers"],
            "planted": {k: START[k] for k in ("scenario", "seed", "days")},
            "moment": [
                {
                    "name": "frozen",
                    "source": "api",
                    "row": [
                        {
                            **row,
                            **arms,
                            "id": "results",
                            "kind": "results",
                            "metric_type": "conversion",
                        },
                        {
                            **row,
                            **arms,
                            "id": "cuped",
                            "kind": "cuped",
                            "covariate_event": "purchase",
                            "lookback_days": 7,
                        },
                    ],
                }
            ],
        }
    )


def _at(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _design(seed: int = 2381):
    """Per user: (name, variant, assigned, converts, offsets of untagged
    purchases, offsets of purchases tagged with another experiment). History
    in the window goes with buying; some users have a purchase nine days
    before, or an hour after, which must count as neither; every seventh user
    with neither has one three days before tagged with another experiment,
    which is history."""
    rng = random.Random(seed)
    users = []
    for arm, lift in (("standard", 0.0), ("one_page", 0.07)):
        for i in range(USERS_PER_ARM):
            assigned = BASE + timedelta(minutes=i)
            history = rng.random() < 0.35
            converts = rng.random() < (0.72 if history else 0.42) + lift
            untagged = []
            if history:
                untagged.append(-timedelta(days=2))
            elif rng.random() < 0.2:
                untagged.append(-timedelta(days=9))
            if rng.random() < 0.15:
                untagged.append(timedelta(hours=1))
            elsewhere = [-timedelta(days=3)] if not untagged and i % 7 == 3 else []
            users.append(
                (f"{arm}-{i:04d}", arm, assigned, converts, untagged, elsewhere)
            )
    return users


def _plan(experiment_key: str, other_key: str, users) -> list[str]:
    records = [{"v": 1, "kind": "start", **START, "day0": "2026-09-14"}]
    events = []
    for user, arm, assigned, converts, untagged, elsewhere in users:
        records.append(
            {
                "v": 1,
                "kind": "assign",
                "user": user,
                "exp": experiment_key,
                "variant": arm,
                "at": _at(assigned),
                "context": {},
            }
        )
        for offset in untagged:
            events.append((assigned + offset, user, None))
        for offset in elsewhere:
            events.append((assigned + offset, user, other_key))
        if converts:
            events.append((assigned + timedelta(minutes=30), user, experiment_key))
    for at, user, exp in sorted(events, key=lambda e: (e[0], e[1], e[2] or "")):
        records.append(
            {
                "v": 1,
                "kind": "event",
                "user": user,
                "exp": exp,
                "name": "purchase",
                "value": 25.0,
                "at": _at(at),
            }
        )
    counts = {"assign": len(users), "event": len(events), "history_only": 0}
    records.append({"v": 1, "kind": "end", "counts": counts})
    return [json.dumps(r) for r in records]


@pytest.fixture
def built(db_session, make_experiment):
    """The experiment, its rows as the loader writes them, and its plan;
    every row made here is deleted afterwards."""
    made = []

    def _build():
        suffix = uuid.uuid4().hex[:8]
        key = f"checker-{suffix}"
        exp = make_experiment(
            name=f"Checker comparison {suffix}",
            key=key,
            status=ExperimentStatus.PAUSED,
            experiment_type=ExperimentType.A_B,
            start_date=BASE - timedelta(days=1),
            variance_reduction_config={"method": "cuped", "covariate_lookback_days": 7},
            confidence_level=0.95,
            correction_method="benjamini_hochberg",
        )
        made.append(exp.id)
        variants = {
            name: Variant(
                experiment_id=exp.id,
                name=name,
                is_control=name == "standard",
                traffic_allocation=50,
            )
            for name in ("standard", "one_page")
        }
        db_session.add_all(variants.values())
        db_session.add(
            Metric(
                experiment_id=exp.id,
                name="Purchase",
                event_name="purchase",
                metric_type=MetricType.CONVERSION,
                is_primary=True,
            )
        )
        other_key = f"checker-other-{suffix}"
        other = make_experiment(
            name=f"Checker other {suffix}",
            key=other_key,
            status=ExperimentStatus.ACTIVE,
            experiment_type=ExperimentType.A_B,
        )
        other_variant = Variant(
            experiment_id=other.id,
            name="control",
            is_control=True,
            traffic_allocation=100,
        )
        db_session.add(other_variant)
        db_session.commit()
        users = [(f"{suffix}-{u}", *rest) for u, *rest in _design()]
        rows = []
        for user, arm, assigned, converts, untagged, elsewhere in users:
            variant = variants[arm]
            for offset in elsewhere:
                happened = assigned + offset
                rows.append(
                    Event(
                        event_type="purchase",
                        event_name="purchase",
                        user_id=user,
                        experiment_id=other.id,
                        variant_id=other_variant.id,
                        value=25.0,
                        created_at=happened.isoformat(),
                        updated_at=happened,
                    )
                )
            rows.append(
                Assignment(
                    experiment_id=exp.id,
                    variant_id=variant.id,
                    user_id=user,
                    created_at=assigned,
                    updated_at=assigned,
                )
            )
            for offset in untagged:
                happened = assigned + offset
                rows.append(
                    Event(
                        event_type="purchase",
                        event_name="purchase",
                        user_id=user,
                        value=25.0,
                        created_at=happened.isoformat(),
                        updated_at=happened,
                    )
                )
            if converts:
                happened = assigned + timedelta(minutes=30)
                rows.append(
                    Event(
                        event_type="purchase",
                        event_name="purchase",
                        user_id=user,
                        experiment_id=exp.id,
                        variant_id=variant.id,
                        value=25.0,
                        created_at=happened.isoformat(),
                        updated_at=happened,
                    )
                )
        db_session.add_all(rows)
        db_session.commit()
        db_session.refresh(exp)
        return exp, key, _plan(key, other_key, users)

    yield _build

    db_session.rollback()
    if made:
        users = (
            db_session.query(Assignment.user_id)
            .filter(Assignment.experiment_id.in_(made))
            .subquery()
        )
        db_session.query(Event).filter(Event.user_id.in_(users)).delete(
            synchronize_session=False
        )
        for model in (AnalysisSnapshot, Assignment):
            db_session.query(model).filter(model.experiment_id.in_(made)).delete(
                synchronize_session=False
            )
        db_session.commit()


def test_the_checker_s_numbers_are_the_product_s(db_session, built, admin_user):
    exp, experiment_key, plan = built()
    key = _key(experiment_key)
    moment = key.moment("frozen")
    want = journey.expected(key, moment, plan)

    cuped_body = results_module.get_cuped_results_data(exp.id, db_session).model_dump(
        mode="json"
    )
    results_body = results_module.get_experiment_results(
        exp.id,
        confidence_level=None,
        correction_method=None,
        use_cache=False,
        breakdown=None,
        db=db_session,
        current_user=admin_user,
    ).model_dump(mode="json")

    found = {}
    for row in moment.rows:
        if row.kind == "results":
            observed = journey.observe_results(results_body, row)
        else:
            observed = journey.observe_cuped(cuped_body, row)
        found[row.id] = journey.judge_row(row, observed, want[row.id]).problems
    assert found == {"results": (), "cuped": ()}

    # The design is one the copies could get wrong: history that adjusts, an
    # interval that is not centred on the difference, and purchases outside
    # the window or after the assignment that count as nothing.
    cuped, results = want["cuped"], want["results"]
    assert cuped["theta"] > 0.1 and cuped["variance_reduction_pct"] > 5
    low, high = results["absolute_difference_ci"]
    assert abs((low + high) / 2 - results["absolute_difference"]) > 1e-4
    rows = journey.plan_experiment(plan, experiment_key, expect=START).cuped_rows(
        "purchase", "purchase", 7
    )
    users = _design()
    in_window = sum(1 for u in users if -timedelta(days=2) in u[4])
    elsewhere = sum(1 for u in users if u[5])
    assert elsewhere >= 10
    # A purchase tagged with another experiment is history like an untagged one.
    assert sum(x for _, x, _ in rows) == in_window + elsewhere
    assert any(timedelta(hours=1) in u[4] for u in users)
    assert any(-timedelta(days=9) in u[4] for u in users)
