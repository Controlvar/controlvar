"""A library metric is copied, never read live (#2213): changing or archiving
it moves no byte of any experiment, and a picked metric is a typed one.

On PostgreSQL through the real routes, with the results cache in a real Redis
(``test_experiment_cache_redis.py``'s ``redis_server``, database 15):

* Copies   the fixed experiment of ``test_unfiltered_results_pinned.py``, its
           Revenue metric linked to a library metric D, started, its events
           seeded, the clock frozen. The cached answer (read first, so it is
           the one stored before), ``/results?use_cache=false``, the alias
           and the three ``analysis_snapshots`` payloads; the experiment's
           metrics as GET answers them; every column of every ``metrics`` row
           with its ``xmin``; and a draft copied from D: all identical after
           every field of D is changed and D is archived, and no experiment
           audit entry or compliance event is written. A results path that
           read D's window would move the computed answer while the cached
           one, served from before, stayed: the computed leg is the gate.
* Picked   an experiment whose metric was picked from D (D's fields as GET
           answers them, and its id) and one whose metric was typed with the
           same fields, with the same users and events, answer the same
           results, ids and names aside, before and after D's window and
           ``lower_is_better`` change.
* Fits     on the database: each copied text column of ``library_metrics`` is
           no longer than ``metrics``' column, the type check's values are
           the labels ``MetricType``'s values are stored as (retention as a
           conversion, #2599), and the two window checks print the same.
"""

from __future__ import annotations

import importlib
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from freezegun import freeze_time
from sqlalchemy import text

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.assignment import Assignment
from backend.app.models.audit_log import AuditLog
from backend.app.models.compliance_audit_event import ComplianceAuditEvent
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.library_metric import LibraryMetric
from backend.app.schemas.experiment import MetricType
from backend.app.schemas.library_metric import COPIED_FIELDS
from backend.app.services.metric_definition import PUBLIC_TYPES
from backend.tests.integration.api import test_unfiltered_results_pinned as pinned

# The Redis the results cache uses, database 15, emptied; a run that requires
# one fails without it.
from backend.tests.integration.api.test_experiment_cache_redis import (
    redis_server,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

SCHEMA = "test_experimentation"
LIBRARY = "/api/v1/metric-library"
EXPERIMENTS = "/api/v1/experiments"
TAG = "copy2213"
FROZEN_AT = pinned.FROZEN_AT


@pytest.fixture(autouse=True)
def _remove_what_the_tests_made(db_session):
    yield
    db_session.rollback()
    made = "SELECT id FROM experiments WHERE name LIKE :p"
    for table in ("analysis_snapshots", "events", "assignments"):
        db_session.execute(
            text(f"DELETE FROM {table} WHERE experiment_id IN ({made})"),
            {"p": f"%{TAG}%"},
        )
    db_session.execute(
        text("DELETE FROM experiments WHERE name LIKE :p"), {"p": f"%{TAG}%"}
    )
    db_session.execute(
        text("DELETE FROM library_metrics WHERE name LIKE :p"), {"p": f"%{TAG}%"}
    )
    db_session.commit()


def _ok(response, status=200) -> Dict[str, Any]:
    assert response.status_code == status, response.text
    return response.json()


def _copied(library: Dict[str, Any], **fields) -> Dict[str, Any]:
    """An experiment's metric picked from *library*: its copied fields and id."""
    return {
        **{field: library[field] for field in COPIED_FIELDS},
        "library_metric_id": library["id"],
        **fields,
    }


def _metrics_rows(db_session, experiment_id) -> List[Dict[str, Any]]:
    """Every column of every ``metrics`` row of the experiment, and ``xmin``:
    a write that sets a column to its own value still moves ``xmin``."""
    rows = db_session.execute(
        text(
            "SELECT m.*, m.xmin::text AS xmin FROM metrics m "
            "WHERE m.experiment_id = :e ORDER BY m.id"
        ),
        {"e": str(experiment_id)},
    ).mappings()
    return [dict(row) for row in rows]


def _audit_marks(db_session, since: datetime) -> Dict[str, int]:
    db_session.expire_all()
    return {
        "experiment entries": db_session.query(AuditLog)
        .filter(AuditLog.entity_type == "experiment", AuditLog.timestamp >= since)
        .count(),
        "compliance events": db_session.query(ComplianceAuditEvent).count(),
    }


def _snapshots(db_session) -> Dict[str, Any]:
    return pinned._snapshot_payloads(db_session)


def _answers(client, db_session, redis_server, *, cached_first: bool) -> Dict[str, Any]:
    """The cached answer (when *cached_first*: the one stored before), the
    computed one with its snapshots, then the alias computed with the cache
    emptied."""
    importlib.import_module("statsmodels.stats.power")
    results = f"/api/v1/results/{pinned.EXPERIMENT_ID}"
    out: Dict[str, Any] = {}
    with freeze_time(FROZEN_AT, real_asyncio=True):
        if cached_first:
            assert redis_server.keys(f"results:{pinned.EXPERIMENT_ID}:*")
            out["cache_hit"] = _ok(client.get(results))
        out["computed"] = _ok(client.get(results, params={"use_cache": "false"}))
        snapshots = _snapshots(db_session)
        assert redis_server.keys(f"results:{pinned.EXPERIMENT_ID}:*")
        if not cached_first:
            out["cache_hit"] = _ok(client.get(results))
        redis_server.flushdb()
        out["alias"] = _ok(client.get(f"{EXPERIMENTS}/{pinned.EXPERIMENT_ID}/results"))
    for kind in ("frequentist", "bayesian", "sequential"):
        out[f"snapshot_{kind}"] = snapshots[kind]
    return out


def _digests(found: Dict[str, Any]) -> Dict[str, str]:
    return {name: pinned.digest(document) for name, document in found.items()}


@pytest.fixture
def linked(db_session, admin_user):
    """The pinned experiment, its Revenue metric copied from library metric D."""
    pinned._remove(db_session)
    pinned._build(db_session, admin_user.id)
    library = LibraryMetric(
        name=f"{TAG} Revenue {uuid.uuid4().hex[:8]}",
        description=None,
        event_name="revenue",
        metric_type="revenue",
        lower_is_better=False,
        conversion_window_hours=None,
    )
    db_session.add(library)
    db_session.commit()
    db_session.execute(
        text("UPDATE metrics SET library_metric_id = :l WHERE id = :m"),
        {"l": str(library.id), "m": str(pinned.REVENUE_ID)},
    )
    db_session.commit()
    try:
        yield str(library.id)
    finally:
        pinned._remove(db_session)


def test_changing_and_archiving_a_library_metric_moves_no_byte_of_an_experiment(
    linked, admin_client, db_session, redis_server
):
    client = admin_client
    library = _ok(client.get(f"{LIBRARY}/{linked}"))
    assert library["experiment_count"] == 1
    draft = _ok(
        client.post(
            f"{EXPERIMENTS}/",
            json={
                "name": f"{TAG} draft {uuid.uuid4().hex[:6]}",
                "experiment_type": "a_b",
                "variants": [
                    {"name": "Control", "is_control": True, "traffic_allocation": 50},
                    {"name": "B", "is_control": False, "traffic_allocation": 50},
                ],
                "metrics": [_copied(library, is_primary=True)],
            },
        ),
        201,
    )

    before = _answers(client, db_session, redis_server, cached_first=False)
    assert _digests(before) == {
        name: digest
        for name, digest in pinned.PINNED[ENGINE_VERSION].items()
        if name != "breakdown_tier"
    }, "the link moved the pinned answers"
    shown = {
        experiment: _ok(client.get(f"{EXPERIMENTS}/{experiment}"))["metrics"]
        for experiment in (pinned.EXPERIMENT_ID, draft["id"])
    }
    rows = {
        experiment: _metrics_rows(db_session, experiment)
        for experiment in (pinned.EXPERIMENT_ID, draft["id"])
    }
    db_session.commit()
    # Stored again with the pinned experiment's answer: the edit must not
    # reach it either way.
    with freeze_time(FROZEN_AT, real_asyncio=True):
        _ok(client.get(f"/api/v1/results/{pinned.EXPERIMENT_ID}"))
    since = datetime.now(timezone.utc) - timedelta(milliseconds=1)
    marks = _audit_marks(db_session, since)

    for change in (
        {"name": f"{TAG} Revenue per order {uuid.uuid4().hex[:6]}"},
        {"description": "changed"},
        {"event_name": "purchase"},
        # A count has no definition, so the change to one drops it.
        {
            "metric_type": "ratio",
            "event_name": "purchase",
            "definition": {
                "numerator": {"event_name": "purchase", "value": "sum"},
                "denominator": {"event_name": "purchase", "value": "count"},
            },
        },
        {"metric_type": "count"},
        {"lower_is_better": True},
        {"lookback_hours": 48},
        # A lookback never goes with a conversion window, so it is taken off.
        {"lookback_hours": None, "conversion_window_hours": 24},
        {"delay_hours": 2},
        {"archived": True},
    ):
        _ok(client.patch(f"{LIBRARY}/{linked}", json=change))
        # Each copied field is listed as differing once it is changed.
        now = {field for field in COPIED_FIELDS if change.get(field) is not None}
        uses = _ok(client.get(f"{LIBRARY}/uses", params={"library_metric_id": linked}))
        assert len(uses["items"]) == 2, uses
        assert all(now <= set(use["differing_fields"]) for use in uses["items"]), (
            change,
            uses,
        )
    assert _ok(client.get(f"{LIBRARY}/{linked}"))["archived"] is True

    after = _answers(client, db_session, redis_server, cached_first=True)
    moved = {
        name: pinned.first_difference(
            pinned.canonical(before[name]), pinned.canonical(after[name])
        )
        for name in before
        if pinned.digest(before[name]) != pinned.digest(after[name])
    }
    assert moved == {}, moved
    for experiment in (pinned.EXPERIMENT_ID, draft["id"]):
        assert (
            _ok(client.get(f"{EXPERIMENTS}/{experiment}"))["metrics"]
            == shown[experiment]
        )
        assert _metrics_rows(db_session, experiment) == rows[experiment], experiment
    db_session.commit()
    assert _audit_marks(db_session, since) == marks
    assert marks["experiment entries"] == 0
    uses = _ok(client.get(f"{LIBRARY}/uses", params={"library_metric_id": linked}))
    assert {use["experiment_id"] for use in uses["items"]} == {
        str(pinned.EXPERIMENT_ID),
        draft["id"],
    }
    # Every copied field was changed; the lookback and the definition were
    # changed back.
    back = ("lookback_hours", "definition")
    changed = [field for field in COPIED_FIELDS if field not in back]
    assert all(use["differing_fields"] == changed for use in uses["items"]), uses


# --- picked equals typed ---------------------------------------------------------------

USERS = [f"p{index:02d}" for index in range(1, 13)]
BASE = datetime(2026, 11, 2, 9, 0, 0)
#: (user, value, hours after the user's assignment). A conversion metric: a
#: mean's p-value comes from a permutation test seeded by the experiment, so
#: two experiments' would differ however their metrics were made.
PURCHASES = [
    ("p01", 5.0, 2),
    ("p01", 7.0, 40),
    ("p02", 3.0, 30),
    ("p04", 10.0, 1),
    ("p05", 30.0, 20),
    ("p06", 8.0, 50),
    ("p07", 4.0, 3),
    ("p09", 100.0, 25),
    ("p10", 12.0, 5),
    ("p11", 6.0, 70),
]


def _seeded(client, db_session, metric: Dict[str, Any]) -> str:
    """An experiment with *metric*, active, with ``USERS`` assigned and
    ``PURCHASES`` sent, at the same times as every other one made here."""
    made = _ok(
        client.post(
            f"{EXPERIMENTS}/",
            json={
                "name": f"{TAG} picked {uuid.uuid4().hex[:6]}",
                "experiment_type": "a_b",
                "variants": [
                    {"name": "control", "is_control": True, "traffic_allocation": 50},
                    {
                        "name": "treatment",
                        "is_control": False,
                        "traffic_allocation": 50,
                    },
                ],
                "metrics": [{**metric, "is_primary": True}],
            },
        ),
        201,
    )
    experiment_id = uuid.UUID(made["id"])
    variants = {v["name"]: uuid.UUID(v["id"]) for v in made["variants"]}
    row = db_session.get(Experiment, experiment_id)
    row.status = ExperimentStatus.ACTIVE
    row.start_date = datetime(2026, 11, 1)
    assigned = {}
    for index, user in enumerate(USERS):
        variant = variants["control" if index % 2 == 0 else "treatment"]
        at = BASE + timedelta(minutes=index)
        assigned[user] = (variant, at)
        db_session.add(
            Assignment(
                experiment_id=experiment_id,
                variant_id=variant,
                user_id=user,
                created_at=at,
                updated_at=at,
            )
        )
    for user, value, hours in PURCHASES:
        variant, at = assigned[user]
        when = at + timedelta(hours=hours)
        db_session.add(
            Event(
                event_type="purchase",
                event_name="purchase",
                user_id=user,
                experiment_id=experiment_id,
                variant_id=variant,
                value=value,
                created_at=when.isoformat() + "Z",
                updated_at=when,
            )
        )
    db_session.commit()
    return made["id"]


def _without_ids_and_names(value: Any, labels: Dict[str, str]) -> Any:
    """*value* with each of the experiment's own ids (as a key or a value)
    replaced by its label, and the experiment's name left out."""
    if isinstance(value, dict):
        return {
            labels.get(key, key): _without_ids_and_names(item, labels)
            for key, item in value.items()
            if key != "experiment_name"
        }
    if isinstance(value, list):
        return [_without_ids_and_names(item, labels) for item in value]
    if isinstance(value, str):
        return labels.get(value, value)
    return value


def _results(client, experiment_id: str) -> Dict[str, Any]:
    made = _ok(client.get(f"{EXPERIMENTS}/{experiment_id}"))
    labels = {experiment_id: "experiment"}
    labels.update({v["id"]: f"variant {v['name']}" for v in made["variants"]})
    labels.update({m["id"]: f"metric {m['name']}" for m in made["metrics"]})
    importlib.import_module("statsmodels.stats.power")
    with freeze_time(FROZEN_AT, real_asyncio=True):
        found = _ok(
            client.get(
                f"/api/v1/results/{experiment_id}", params={"use_cache": "false"}
            )
        )
    return pinned.canonical(_without_ids_and_names(found, labels))


def test_a_picked_metric_answers_as_the_same_metric_typed(admin_client, db_session):
    client = admin_client
    library = _ok(
        client.post(
            LIBRARY,
            json={
                "name": f"{TAG} Purchase in a day {uuid.uuid4().hex[:6]}",
                "event_name": "purchase",
                "metric_type": "conversion",
                "lower_is_better": True,
                "conversion_window_hours": 24,
            },
        ),
        201,
    )
    picked_from = _ok(client.get(f"{LIBRARY}/{library['id']}"))
    picked = _seeded(client, db_session, _copied(picked_from))
    typed_metric = {
        k: v for k, v in _copied(picked_from).items() if k != "library_metric_id"
    }
    typed = _seeded(client, db_session, typed_metric)
    links = {
        experiment: _ok(client.get(f"{EXPERIMENTS}/{experiment}"))["metrics"][0][
            "library_metric_id"
        ]
        for experiment in (picked, typed)
    }
    assert links == {picked: library["id"], typed: None}

    before, typed_before = _results(client, picked), _results(client, typed)
    assert before == typed_before, pinned.first_difference(typed_before, before)
    (metric,) = before["metrics"]
    assert metric["conversion_window_hours"] == 24
    assert metric["metric_name"] == library["name"]

    _ok(
        client.patch(
            f"{LIBRARY}/{library['id']}",
            json={"conversion_window_hours": None, "lower_is_better": False},
        )
    )
    after, typed_after = _results(client, picked), _results(client, typed)
    assert after == typed_after, pinned.first_difference(typed_after, after)
    assert after == before, pinned.first_difference(before, after)


# --- every library value fits a metric's column --------------------------------------


def _columns(db_session, table: str) -> Dict[str, Any]:
    return {
        row["column_name"]: row["character_maximum_length"]
        for row in db_session.execute(
            text(
                "SELECT column_name, character_maximum_length "
                "FROM information_schema.columns "
                "WHERE table_schema = :s AND table_name = :t"
            ),
            {"s": SCHEMA, "t": table},
        ).mappings()
    }


def _check(db_session, table: str, name: str) -> str:
    return db_session.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = :s AND t.relname = :t AND c.conname = :c"
        ),
        {"s": SCHEMA, "t": table, "c": name},
    ).scalar_one()


def test_every_library_value_fits_a_metric_s_column(db_session):
    library, metrics = (
        _columns(db_session, "library_metrics"),
        _columns(db_session, "metrics"),
    )
    assert set(COPIED_FIELDS) <= set(library) & set(metrics)
    for field in ("name", "event_name"):
        assert library[field] is not None and library[field] <= metrics[field], field
    type_check = _check(db_session, "library_metrics", "check_library_metric_type")
    # The labels the public types are stored as: retention and a funnel are a
    # conversion and a ratio a count, each with its kind (#2599), so the
    # stored labels are the types but those three.
    stored = {label.value for label, _ in PUBLIC_TYPES.values()}
    assert stored == {m.value for m in MetricType} - {"retention", "ratio", "funnel"}
    assert set(re.findall(r"'([a-z_]+)'", type_check)) == stored
    # The labels of the enum metrics.metric_type is stored as, wherever it lives.
    labels = db_session.execute(
        text(
            "SELECT e.enumlabel FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_enum e ON e.enumtypid = a.atttypid "
            "WHERE n.nspname = :s AND c.relname = 'metrics' "
            "AND a.attname = 'metric_type'"
        ),
        {"s": SCHEMA},
    ).scalars()
    assert {label.lower() for label in labels} == stored
    window = _check(db_session, "metrics", "check_metric_conversion_window")
    assert "8760" in window
    assert (
        _check(db_session, "library_metrics", "check_library_metric_conversion_window")
        == window
    )
