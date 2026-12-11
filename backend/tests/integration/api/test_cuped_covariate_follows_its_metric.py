"""The CUPED covariate stays on its metric across a clone and a design save
(#2415), end to end.

``variance_reduction_config.covariate_metric_id`` names one of the
experiment's own metrics. A design save (``PUT`` with ``metrics``) deletes the
metric rows and inserts new ones, and a clone inserts copies, so every metric
gets a new id. Before the fix the covariate kept the old id, which named no
metric, and the CUPED results listed every metric as
``covariate_metric_not_found``.

* A clone's covariate names the clone's copy of the source's metric; the
  source keeps its own.
* A design save moves the covariate to the new metric with the same name. The
  metrics are created as Alpha, Mid, Zeta and saved as Mid, Zeta, Alpha, so
  pairing old and new metrics by position is wrong whether the old ones are
  read in name order or in the order they were created.
* Names match exactly: a save that sends "alpha" or " Alpha " in place of
  "Alpha" keeps the stored id as it is.
* A save that leaves the covariate's metric out keeps the stored id as it is,
  so it names none of the experiment's metrics.
* A covariate that names none of the experiment's metrics is kept as it is,
  and the save answers 200. Ids match as the CUPED results read them,
  ``str(metric.id)``, so the upper-case form of a metric's id names no metric.
* A save that sends the metrics and a config naming a metric it keeps moves
  the covariate to that metric's new row: the config sent is the one moved.
  A null config sent with the metrics is stored as null.
* The CUPED results of a started experiment, after such a save, read the
  history of the covariate metric's event.

Every check reads the experiment back with a fresh ``GET``: the config column
is JSONB, and a change made to the stored value in place is never written.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.api.v1.endpoints.auth import create_local_access_token
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus
from backend.app.models.user import User, UserRole

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
CUPED = "/api/v1/results/{}/cuped"
PREFIX = "covariate2415"

#: The fields VariantBase and MetricBase hold: what the dashboard sends per item.
VARIANT_FIELDS = ("name", "description", "is_control", "traffic_allocation")
METRIC_FIELDS = (
    "name",
    "description",
    "event_name",
    "metric_type",
    "is_primary",
    "aggregation_method",
    "minimum_sample_size",
    "event_value_path",
    "lower_is_better",
)

VARIANTS = [
    {"name": "Control", "is_control": True, "traffic_allocation": 50},
    {"name": "Treatment", "is_control": False, "traffic_allocation": 50},
]

#: Created in this order; a design save sends them as SAVED.
CREATED = ("Alpha", "Mid", "Zeta")
SAVED = ("Mid", "Zeta", "Alpha")


@pytest.fixture(autouse=True)
def _local_auth(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(test_db):
    factory = sessionmaker(bind=test_db, autocommit=False, autoflush=False)

    def override_get_db():
        session = factory()
        session.execute(text("SET search_path TO test_experimentation"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def headers(db_session):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{PREFIX}_dev_{suffix}",
        email=f"{PREFIX}_dev_{suffix}@covariate.test",
        full_name="Covariate Follows",
        hashed_password="unused: this user signs in by token only",
        is_active=True,
        is_superuser=False,
        role=UserRole.DEVELOPER,
    )
    db_session.add(user)
    db_session.commit()
    return {"Authorization": f"Bearer {create_local_access_token(user)}"}


def _create(client, headers, suffix):
    """A draft with the metrics CREATED, each with its own event, and CUPED
    on with the covariate naming Alpha. Returns its id and Alpha's id."""
    response = client.post(
        f"{EXPERIMENTS}/",
        headers=headers,
        json={
            "name": f"{PREFIX} {suffix}",
            "experiment_type": "a_b",
            "variants": VARIANTS,
            "metrics": [
                {
                    "name": name,
                    "event_name": f"{name.lower()}_{suffix}",
                    "metric_type": "conversion",
                    "is_primary": name == "Alpha",
                }
                for name in CREATED
            ],
        },
    )
    assert response.status_code == 201, response.text
    experiment_id = response.json()["id"]
    alpha = _ids(_get(client, headers, experiment_id))["Alpha"]
    _set_config(client, headers, experiment_id, alpha)
    return experiment_id, alpha


def _get(client, headers, experiment_id):
    response = client.get(f"{EXPERIMENTS}/{experiment_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _ids(experiment):
    return {metric["name"]: metric["id"] for metric in experiment["metrics"]}


def _covariate(experiment):
    return experiment["variance_reduction_config"]["covariate_metric_id"]


def _set_config(client, headers, experiment_id, covariate):
    """A PUT of the config alone: it stores the covariate as sent."""
    response = client.put(
        f"{EXPERIMENTS}/{experiment_id}",
        headers=headers,
        json={
            "variance_reduction_config": {
                "method": "cuped",
                "covariate_metric_id": covariate,
            }
        },
    )
    assert response.status_code == 200, response.text
    assert _covariate(response.json()) == covariate


def _design_body(experiment, order=SAVED, rename=None):
    """The dashboard's design save: the variants and the metrics as read,
    the metrics in *order*, each name changed by *rename* if given."""
    metrics = {metric["name"]: metric for metric in experiment["metrics"]}
    rename = rename or {}
    return {
        "variants": [{k: v[k] for k in VARIANT_FIELDS} for v in experiment["variants"]],
        "metrics": [
            {
                **{k: metrics[name][k] for k in METRIC_FIELDS},
                "name": rename.get(name, name),
            }
            for name in order
        ],
    }


def _save(client, headers, experiment_id, body):
    response = client.put(f"{EXPERIMENTS}/{experiment_id}", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.regression
def test_a_clone_names_its_copy_of_the_covariate_metric(client, headers):
    source_id, alpha = _create(client, headers, uuid.uuid4().hex[:8])
    source_ids = _ids(_get(client, headers, source_id))

    response = client.post(f"{EXPERIMENTS}/{source_id}/clone", headers=headers)
    assert response.status_code == 201, response.text

    clone = _get(client, headers, response.json()["id"])
    clone_ids = _ids(clone)
    assert _covariate(clone) == clone_ids["Alpha"]
    assert clone_ids["Alpha"] != alpha
    source = _get(client, headers, source_id)
    assert _covariate(source) == alpha
    assert _ids(source) == source_ids


@pytest.mark.regression
def test_a_design_save_in_another_order_keeps_the_covariate_on_its_metric(
    client, headers
):
    experiment_id, alpha = _create(client, headers, uuid.uuid4().hex[:8])
    before = _get(client, headers, experiment_id)

    _save(client, headers, experiment_id, _design_body(before))

    after = _get(client, headers, experiment_id)
    ids = _ids(after)
    assert _covariate(after) == ids["Alpha"]
    assert ids["Alpha"] != alpha


@pytest.mark.regression
@pytest.mark.parametrize("renamed", ["alpha", " Alpha "])
def test_a_metric_renamed_by_case_or_spaces_is_another_metric(client, headers, renamed):
    experiment_id, alpha = _create(client, headers, uuid.uuid4().hex[:8])
    before = _get(client, headers, experiment_id)

    _save(
        client,
        headers,
        experiment_id,
        _design_body(before, rename={"Alpha": renamed}),
    )

    after = _get(client, headers, experiment_id)
    assert renamed in _ids(after)
    assert _covariate(after) == alpha


@pytest.mark.regression
def test_a_design_save_that_leaves_the_covariate_metric_out_keeps_an_id_naming_none(
    client, headers
):
    experiment_id, _ = _create(client, headers, uuid.uuid4().hex[:8])
    mid = _ids(_get(client, headers, experiment_id))["Mid"]
    _set_config(client, headers, experiment_id, mid)
    before = _get(client, headers, experiment_id)

    _save(client, headers, experiment_id, _design_body(before, order=("Zeta", "Alpha")))

    after = _get(client, headers, experiment_id)
    ids = _ids(after)
    assert set(ids) == {"Zeta", "Alpha"}
    assert _covariate(after) == mid
    assert _covariate(after) not in ids.values()


@pytest.mark.regression
@pytest.mark.parametrize("stored", ["a deleted metric's", "upper-case", "text"])
def test_a_covariate_naming_no_metric_is_kept_by_a_design_save(client, headers, stored):
    experiment_id, alpha = _create(client, headers, uuid.uuid4().hex[:8])
    covariate = {
        "a deleted metric's": str(uuid.uuid4()),
        "upper-case": alpha.upper(),
        "text": "pre_revenue",
    }[stored]
    assert covariate != alpha
    _set_config(client, headers, experiment_id, covariate)
    before = _get(client, headers, experiment_id)

    saved = _save(client, headers, experiment_id, _design_body(before))

    assert _covariate(saved) == covariate
    assert _covariate(_get(client, headers, experiment_id)) == covariate


@pytest.mark.regression
def test_a_design_save_with_a_config_naming_a_kept_metric_moves_it(client, headers):
    experiment_id, _ = _create(client, headers, uuid.uuid4().hex[:8])
    before = _get(client, headers, experiment_id)
    mid = _ids(before)["Mid"]

    _save(
        client,
        headers,
        experiment_id,
        {
            **_design_body(before),
            "variance_reduction_config": {
                "method": "cuped",
                "covariate_metric_id": mid,
            },
        },
    )

    after = _get(client, headers, experiment_id)
    ids = _ids(after)
    assert _covariate(after) == ids["Mid"]
    assert ids["Mid"] != mid


@pytest.mark.regression
def test_a_design_save_with_a_null_config_stores_null(client, headers):
    """The config sent wins over the stored one even when it is null: the
    stored covariate is not moved and written back over it."""
    experiment_id, _ = _create(client, headers, uuid.uuid4().hex[:8])
    before = _get(client, headers, experiment_id)

    _save(
        client,
        headers,
        experiment_id,
        {**_design_body(before), "variance_reduction_config": None},
    )

    assert _get(client, headers, experiment_id)["variance_reduction_config"] is None


# --- the CUPED results after a design save ----------------------------------------

#: Users per arm: the first CONVERTED convert after their assignment; the
#: first HISTORY of them, and as many again of those who do not convert, sent
#: Alpha's event the day before.
USERS, CONVERTED, HISTORY = 40, {"Control": 8, "Treatment": 14}, 5
ASSIGNED = datetime(2026, 9, 20, 15, 0, 0)


@pytest.mark.regression
def test_cuped_after_a_design_save_reads_the_covariate_metric_history(
    client, headers, db_session
):
    suffix = uuid.uuid4().hex[:8]
    experiment_id, _ = _create(client, headers, suffix)
    before = _get(client, headers, experiment_id)
    _save(client, headers, experiment_id, _design_body(before))

    experiment = _get(client, headers, experiment_id)
    row = db_session.get(Experiment, uuid.UUID(experiment_id))
    row.status = ExperimentStatus.ACTIVE
    row.start_date = ASSIGNED - timedelta(days=1)
    events = [metric["event_name"] for metric in experiment["metrics"]]
    alpha_event = f"alpha_{suffix}"
    rows = []
    for variant in experiment["variants"]:
        converted = CONVERTED[variant["name"]]
        for i in range(USERS):
            user = f"{suffix}-{variant['name']}-{i:03d}"
            assigned = ASSIGNED + timedelta(seconds=i)
            rows.append(
                Assignment(
                    experiment_id=row.id,
                    variant_id=uuid.UUID(variant["id"]),
                    user_id=user,
                    created_at=assigned,
                )
            )
            if i < converted:
                for name in events:
                    rows.append(
                        Event(
                            event_type=name,
                            event_name=name,
                            user_id=user,
                            experiment_id=row.id,
                            variant_id=uuid.UUID(variant["id"]),
                            created_at=(assigned + timedelta(hours=1)).isoformat(),
                            updated_at=assigned + timedelta(hours=1),
                        )
                    )
            if i < HISTORY or converted <= i < converted + HISTORY:
                happened = assigned - timedelta(days=1)
                rows.append(
                    Event(
                        event_type=alpha_event,
                        event_name=alpha_event,
                        user_id=user,
                        created_at=happened.isoformat(),
                        updated_at=happened,
                    )
                )
    db_session.add_all(rows)
    db_session.commit()

    response = client.get(CUPED.format(experiment_id), headers=headers)
    assert response.status_code == 200, response.text
    results = response.json()["metrics"]

    assert sorted(result["metric_name"] for result in results) == sorted(CREATED)
    for result in results:
        assert result["unavailable_reason"] is None, result
        assert result["covariate_event_name"] == alpha_event, result
