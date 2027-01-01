"""Warehouse sources: the identifier gate, validation, previews and the audit log."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from modules.backend.app.api.v1.endpoints import warehouse_analysis as wa
from modules.backend.app.models.warehouse_analysis_run import WarehouseAnalysisRun
from modules.backend.app.models.warehouse_source import WarehouseSource
from modules.backend.app.schemas.responses_warehouse import PreviewOut
from modules.backend.app.services import warehouse_source_service as service
from modules.backend.tests.integration.warehouse.conftest import (
    REDSHIFT_BODY,
    WA,
    ts,
)

pytestmark = [pytest.mark.integration, pytest.mark.modules]


def _tables(wh, key="checkout"):
    wh.exposures(
        [
            ("u1", key, "control", ts(12)),
            ("u2", key, "control", ts(13)),
            ("u3", key, "treatment", ts(14)),
            (None, key, "treatment", ts(14)),
            ("u4", key, None, ts(15)),
            ("old", key, "control", ts(1)),
        ]
    )
    wh.events([("u1", ts(13), 2.5), ("u2", ts(14), None), ("u3", ts(19), 1.0)])


@pytest.mark.parametrize(
    "table",
    [
        "main.exposures.extra",
        "MAIN.exposures",
        "main",
        "main.exposures\n",
        'main."x"',
        "main.ex posures",
    ],
)
def test_the_identifier_gate_refuses_at_create(wh, table):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    before = wh.db.query(WarehouseSource).count()
    response = admin.post(
        f"{WA}/sources",
        json={
            "kind": "assignment",
            "connection_id": connection["id"],
            "name": "Exposures",
            "table": table,
            "columns": {
                "unit_id": "user_id",
                "experiment_key": "experiment_key",
                "variant": "variant",
                "exposed_at": "exposed_at",
            },
        },
    )
    assert response.status_code == 422, response.text
    assert wh.db.query(WarehouseSource).count() == before
    assert wh.queries == [] and wh.specs == []


def test_a_filter_literal_outside_the_allowlist_is_refused(wh):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    for value in ("paid'", "a;b", "x/*", "tab\there", "back\\slash"):
        response = admin.post(
            f"{WA}/sources",
            json={
                "kind": "metric",
                "connection_id": connection["id"],
                "name": f"Orders {uuid.uuid4().hex[:4]}",
                "table": "main.events",
                "columns": {"unit_id": "user_id", "event_at": "event_at"},
                "metric_type": "proportion",
                "filters": [{"column": "status", "operator": "eq", "value": value}],
            },
        )
        assert response.status_code == 422, value


def test_validate_returns_columns_and_types(wh):
    _tables(wh)
    connection = wh.athena_connection(wh.as_("ADMIN"))
    analyst = wh.as_("ANALYST")
    metric = wh.metric_source(
        analyst,
        connection["id"],
        metric_type="mean",
        columns={"unit_id": "user_id", "event_at": "event_at", "value": "amount"},
    )
    assert metric["validated_at"] is None
    validated = wh.validate(analyst, metric["id"])
    assert set(validated) == {"source", "columns"}
    assert validated["columns"] == [
        {"name": "user_id", "type": "VARCHAR"},
        {"name": "event_at", "type": "TIMESTAMP WITH TIME ZONE"},
        {"name": "amount", "type": "DOUBLE"},
    ]
    assert validated["source"]["columns"] == {
        "unit_id": {"name": "user_id", "type": "VARCHAR"},
        "event_at": {"name": "event_at", "type": "TIMESTAMP WITH TIME ZONE"},
        "value": {"name": "amount", "type": "DOUBLE"},
    }
    assert validated["source"]["validated_at"] is not None
    # Validation read metadata only: no statement was sent.
    assert wh.queries == []
    # Editing clears it.  The analyst who created the source edits it; the
    # client is re-made here because the auth override is app-global.
    analyst = wh.as_("ANALYST")
    edited = analyst.put(
        f"{WA}/sources/{metric['id']}",
        json={
            "kind": "metric",
            "name": "Revenue",
            "table": "main.events",
            "columns": {
                "unit_id": "user_id",
                "event_at": "event_at",
                "value": "amount",
            },
            "metric_type": "mean",
        },
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["validated_at"] is None


def _validate(client, source_id):
    return client.post(f"{WA}/sources/{source_id}/validate")


def _edit(client, source_id, **change):
    """PUT the definition ``wh.metric_source`` saves, with ``change``."""
    body = {
        "kind": "metric",
        "name": "Purchases",
        "table": "main.events",
        "columns": {"unit_id": "user_id", "event_at": "event_at"},
        "metric_type": "proportion",
        "conversion_window_hours": 168,
        **change,
    }
    return client.put(f"{WA}/sources/{source_id}", json=body)


REFUNDS = {
    "table": "main.refunds",
    "columns": {"unit_id": "user_id", "event_at": "refunded_at"},
}
SOURCE_CHANGED = {
    "code": "source_changed",
    "message": "The source changed while it was being validated. Validate it again.",
}


def _source_actions(wh, source_id):
    """The audit log's actions for one source, oldest first."""
    return [row.action for row in _audit_rows(wh, source_id)]


@pytest.mark.regression
@pytest.mark.parametrize(
    "change",
    [
        REFUNDS,
        {"name": "Orders"},
        {"filters": [{"column": "user_id", "operator": "ne", "value": "bot"}]},
        {"lower_is_better": True},
    ],
    ids=["table-and-column", "name", "filters", "lower-is-better"],
)
def test_an_edit_during_a_validation_is_kept_and_not_marked_validated(wh, change):
    """#2733: the validation wrote the column mapping it had loaded over the
    edit's, and marked a table it had never read as validated."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    validation, edit = wh.while_it_reads_the_warehouse(
        lambda: _validate(admin, source["id"]),
        lambda: _edit(admin, source["id"], **change),
    )
    assert edit.status_code == 200, edit.text
    assert edit.json()["validated_at"] is None
    assert admin.get(f"{WA}/sources/{source['id']}").json() == edit.json()
    assert validation.status_code == 409, validation.text
    assert validation.json()["detail"] == SOURCE_CHANGED
    assert _source_actions(wh, source["id"]) == ["CREATE", "UPDATE"]


@pytest.mark.regression
@pytest.mark.parametrize(
    "change", [REFUNDS, {"name": "Orders"}], ids=["table-and-column", "name"]
)
def test_an_edit_is_not_marked_validated_by_a_validation_inside_it(wh, change):
    """#2733, the other way round: a whole validation ran between the edit's
    read and its save, and the edit was stored as validated."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    edit, validation = wh.while_it_saves(
        "_apply_source",
        "warehouse_sources",
        source["id"],
        lambda: _edit(admin, source["id"], **change),
        lambda: _validate(admin, source["id"]),
    )
    assert edit.status_code == 200, edit.text
    assert edit.json()["validated_at"] is None
    assert admin.get(f"{WA}/sources/{source['id']}").json() == edit.json()
    assert validation.status_code == 409, validation.text
    assert validation.json()["detail"] == SOURCE_CHANGED


@pytest.mark.regression
def test_two_edits_at_once_do_not_mix(wh):
    """#2733: each edit saved only the fields it changed from the row it had
    read, so the stored source had one edit's table and the other's name."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    first, second = wh.while_it_saves(
        "_apply_source",
        "warehouse_sources",
        source["id"],
        lambda: _edit(admin, source["id"], **REFUNDS),
        lambda: _edit(admin, source["id"], name="Orders"),
    )
    assert (first.status_code, second.status_code) == (200, 200)
    _, one, two = _audit_rows(wh, source["id"])
    assert one.new_value["table_reference"] == {"parts": ["main", "refunds"]}
    assert one.new_value["name"] == "Purchases"
    assert two.old_value == one.new_value
    stored = admin.get(f"{WA}/sources/{source['id']}").json()
    assert (stored["table"], stored["name"]) == ("main.events", "Orders")
    assert stored == second.json()


@pytest.mark.regression
def test_a_source_deleted_during_its_validation_answers_404(wh):
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    validation, deleted = wh.while_it_reads_the_warehouse(
        lambda: _validate(admin, source["id"]),
        lambda: admin.delete(f"{WA}/sources/{source['id']}"),
    )
    assert deleted.status_code == 204, deleted.text
    assert validation.status_code == 404, validation.text
    assert _source_actions(wh, source["id"]) == ["CREATE", "DELETE"]


@pytest.mark.regression
@pytest.mark.parametrize("save", [_edit, _validate], ids=["edit", "validation"])
def test_a_delete_waiting_for_a_save_does_not_break_its_answer(wh, save):
    """The save read the source again after its commit, when a delete that had
    waited for it could already have removed the row."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    url = f"{WA}/sources/{source['id']}"
    saved, deleted = wh.with_a_delete_waiting(
        "warehouse_sources",
        lambda: save(admin, source["id"]),
        lambda: admin.delete(url),
    )
    assert deleted.status_code == 204, deleted.text
    assert saved.status_code == 200, saved.text
    answer = saved.json()
    answer = answer.get("source", answer)
    assert (answer["id"], answer["name"]) == (source["id"], "Purchases")
    assert answer["updated_at"] is not None
    assert admin.get(url).status_code == 404
    assert _source_actions(wh, source["id"]) == ["CREATE", "UPDATE", "DELETE"]


@pytest.mark.parametrize(("role", "status"), [("VIEWER", 403), ("ADMIN", 200)])
def test_an_edit_checks_the_role_before_it_holds_the_source(
    wh, monkeypatch, role, status
):
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    client = wh.as_(role)
    require = wa.require
    held = []

    def check(*args):
        held.append(wh.row_is_held("warehouse_sources", source["id"]))
        return require(*args)

    monkeypatch.setattr(wa, "require", check)
    assert _edit(client, source["id"]).status_code == status
    assert held == [False]


def test_an_edit_of_a_source_deleted_after_its_role_check_answers_404(wh, monkeypatch):
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    require = wa.require

    def check(*args):
        require(*args)
        # Fails, and does not hang, if the edit already holds the row.
        wh.db.execute(text("SET LOCAL lock_timeout = '5s'"))
        wh.db.query(WarehouseSource).filter_by(id=uuid.UUID(source["id"])).delete()
        wh.db.commit()

    monkeypatch.setattr(wa, "require", check)
    assert _edit(admin, source["id"]).status_code == 404


@pytest.mark.regression
def test_no_edit_is_saved_while_a_validation_compares(wh, monkeypatch):
    """No edit can commit between the comparison and the validation's own
    commit."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    source = wh.metric_source(admin, wh.athena_connection(admin)["id"])
    same_definition = service.same_definition
    held = []

    def compare(loaded, current):
        held.append(wh.row_is_held("warehouse_sources", source["id"]))
        return same_definition(loaded, current)

    monkeypatch.setattr(service, "same_definition", compare)
    wh.validate(admin, source["id"])
    assert held == [True]


@pytest.mark.parametrize(
    ("columns", "code", "field"),
    [
        (
            {"unit_id": "user_id", "event_at": "missing"},
            "identifier_not_found",
            "columns.event_at",
        ),
        (
            {"unit_id": "user_id", "event_at": "user_id"},
            "unsupported_column_type",
            "columns.event_at",
        ),
    ],
)
def test_validation_refusals_name_the_column(wh, columns, code, field):
    _tables(wh)
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    source = wh.metric_source(admin, connection["id"], columns=columns)
    response = admin.post(f"{WA}/sources/{source['id']}/validate")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    assert response.json()["detail"]["field"] == field


def test_a_non_numeric_value_column_is_refused(wh):
    _tables(wh)
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    source = wh.metric_source(
        admin,
        connection["id"],
        metric_type="mean",
        columns={"unit_id": "user_id", "event_at": "event_at", "value": "user_id"},
    )
    response = admin.post(f"{WA}/sources/{source['id']}/validate")
    assert response.json()["detail"]["code"] == "unsupported_column_type"


PREVIEW_FIELDS = {
    "kind",
    "window_start",
    "window_end",
    "total_rows",
    "null_unit_rows",
    "null_variant_rows",
    "variants",
    "null_value_rows",
    "earliest",
    "latest",
    "run_id",
}


def test_preview_returns_aggregates_only(wh):
    """The preview's response schema has counts, time bounds and labels; no
    field can carry a row."""
    assert set(PreviewOut.model_fields) == PREVIEW_FIELDS
    variant_fields = PreviewOut.model_json_schema()["$defs"]["PreviewVariantOut"][
        "properties"
    ]
    assert set(variant_fields) == {"label", "units"}

    _tables(wh, key="exp-a")
    wh.now = datetime(2026, 9, 19, tzinfo=timezone.utc)
    admin = wh.as_("ADMIN")
    ids = wh.ready(admin)
    assignment = admin.post(
        f"{WA}/sources/{ids['assignment_source_id']}/preview",
        json={"experiment_key": "exp-a"},
    )
    assert assignment.status_code == 200, assignment.text
    body = assignment.json()
    assert set(body) == PREVIEW_FIELDS
    assert body["kind"] == "assignment"
    # The default window: the last 7 days before the clock (Sep 19).
    assert body["window_start"].startswith("2026-09-12T00:00:00")
    assert (body["total_rows"], body["null_unit_rows"], body["null_variant_rows"]) == (
        5,
        1,
        1,
    )
    assert body["variants"] == [
        {"label": "control", "units": 2},
        {"label": "treatment", "units": 1},
    ]
    assert body["earliest"].startswith("2026-09-12T00:00:00")
    assert body["latest"].startswith("2026-09-15T00:00:00")

    metric = admin.post(
        f"{WA}/sources/{ids['metric_source_id']}/preview",
        json={
            "window_start": "2026-09-01T00:00:00Z",
            "window_end": "2026-09-19T00:00:00Z",
        },
    )
    assert metric.status_code == 200, metric.text
    body = metric.json()
    assert (body["total_rows"], body["null_unit_rows"], body["null_value_rows"]) == (
        2,
        0,
        None,
    )
    assert body["variants"] is None

    run = wh.db.get(WarehouseAnalysisRun, uuid.UUID(body["run_id"]))
    assert (run.kind, run.status) == ("preview", "succeeded")
    assert set(run.results) == {
        "total_rows",
        "null_unit_rows",
        "null_value_rows",
        "earliest",
        "latest",
    }
    for unit in ("u1", "u2", "u3", "u4", "old"):
        assert unit not in assignment.text and unit not in metric.text


def test_a_preview_needs_a_validated_source(wh):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    source = wh.metric_source(admin, connection["id"])
    response = admin.post(f"{WA}/sources/{source['id']}/preview")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "source_not_validated"


def test_a_failed_preview_is_recorded_with_its_code(wh):
    from modules.backend.app.warehouse.errors import WarehouseError, WarehouseErrorCode

    _tables(wh)
    admin = wh.as_("ADMIN")
    ids = wh.ready(admin)
    wh.fail_with = WarehouseError(WarehouseErrorCode.BYTES_LIMIT)
    response = admin.post(f"{WA}/sources/{ids['metric_source_id']}/preview")
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "bytes_limit"
    wh.db.expire_all()
    rows = (
        wh.db.query(WarehouseAnalysisRun)
        .filter(WarehouseAnalysisRun.connection_id == uuid.UUID(ids["connection_id"]))
        .all()
    )
    assert [(r.status, r.error_code, r.results) for r in rows] == [
        ("failed", "bytes_limit", None)
    ]


def _audit_rows(wh, source_id: str):
    return wh.db.execute(
        text(
            "SELECT action, old_value, new_value FROM test_experimentation.audit_events_v2 "
            "WHERE resource_type = 'warehouse_source' AND resource_id = :id "
            "ORDER BY timestamp"
        ),
        {"id": source_id},
    ).all()


def test_source_audit_has_full_definition(wh):
    _tables(wh)
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    created = wh.metric_source(
        admin,
        connection["id"],
        name="Paid orders",
        filters=[{"column": "user_id", "operator": "ne", "value": "bot"}],
    )
    admin.put(
        f"{WA}/sources/{created['id']}",
        json={
            "kind": "metric",
            "name": "Paid orders",
            "table": "main.events",
            "columns": {"unit_id": "user_id", "event_at": "event_at"},
            "metric_type": "proportion",
            "conversion_window_hours": 24,
        },
    )
    admin.delete(f"{WA}/sources/{created['id']}")
    rows = _audit_rows(wh, created["id"])
    assert [str(r.action).split(".")[-1] for r in rows] == [
        "CREATE",
        "UPDATE",
        "DELETE",
    ]
    definition = rows[0].new_value
    assert definition == {
        "connection_id": connection["id"],
        "kind": "metric",
        "name": "Paid orders",
        "table_reference": {"parts": ["main", "events"]},
        "column_mapping": {
            "unit_id": {"name": "user_id", "type": None},
            "event_at": {"name": "event_at", "type": None},
        },
        "filters": [{"column": "user_id", "operator": "ne", "value": "bot"}],
        "metric_type": "proportion",
        "conversion_window_hours": 168,
        "cap_value": None,
        "lower_is_better": False,
        "validated_at": None,
    }
    assert rows[1].old_value == definition
    assert rows[1].new_value["conversion_window_hours"] == 24
    assert rows[1].new_value["filters"] == []
    assert rows[1].new_value["lower_is_better"] is False
    assert rows[2].old_value["conversion_window_hours"] == 24
    assert rows[2].new_value is None


def _metric_put(**overrides):
    return {
        "kind": "metric",
        "name": "Checkout errors",
        "table": "main.events",
        "columns": {"unit_id": "user_id", "event_at": "event_at"},
        "metric_type": "proportion",
        **overrides,
    }


def test_a_metric_source_stores_and_returns_its_direction(wh):
    """lower_is_better is stored, and every route that returns a source
    returns it: create, get, list, validate and update (#1386)."""
    _tables(wh)
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    created = wh.metric_source(
        admin, connection["id"], name="Checkout errors", lower_is_better=True
    )
    assert created["lower_is_better"] is True
    assert admin.get(f"{WA}/sources/{created['id']}").json()["lower_is_better"] is True
    listed = {s["id"]: s for s in admin.get(f"{WA}/sources").json()["sources"]}
    assert listed[created["id"]]["lower_is_better"] is True
    assert wh.validate(admin, created["id"])["source"]["lower_is_better"] is True
    updated = admin.put(
        f"{WA}/sources/{created['id']}", json=_metric_put(lower_is_better=True)
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["lower_is_better"] is True
    stored = wh.db.get(WarehouseSource, uuid.UUID(created["id"]))
    wh.db.refresh(stored)
    assert stored.lower_is_better is True
    # The audit trail records it in the definition, before and after (the
    # validation is recorded between the two).
    rows = _audit_rows(wh, created["id"])
    create, update = rows[0], rows[-1]
    assert [str(r.action).split(".")[-1] for r in (create, update)] == [
        "CREATE",
        "UPDATE",
    ]
    assert create.new_value["lower_is_better"] is True
    assert (
        update.old_value["lower_is_better"],
        update.new_value["lower_is_better"],
    ) == (
        True,
        True,
    )


@pytest.mark.regression
def test_a_put_without_lower_is_better_sets_it_back_to_false(wh):
    """PUT replaces the whole definition: a body without the field sets it to
    false, as an omitted cap_value clears the cap.  The audit trail shows the
    change."""
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    created = wh.metric_source(
        admin, connection["id"], name="Checkout errors", lower_is_better=True
    )

    response = admin.put(f"{WA}/sources/{created['id']}", json=_metric_put())

    assert response.status_code == 200, response.text
    assert response.json()["lower_is_better"] is False
    assert admin.get(f"{WA}/sources/{created['id']}").json()["lower_is_better"] is False
    _, update = _audit_rows(wh, created["id"])
    assert (
        update.old_value["lower_is_better"],
        update.new_value["lower_is_better"],
    ) == (
        True,
        False,
    )


@pytest.mark.parametrize("value", ["true", 1, None])
def test_lower_is_better_must_be_a_json_boolean(wh, value):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    created = wh.metric_source(admin, connection["id"], name="Checkout errors")
    before = wh.db.query(WarehouseSource).count()
    for response in (
        admin.post(
            f"{WA}/sources",
            json={
                "connection_id": connection["id"],
                **_metric_put(name="Other", lower_is_better=value),
            },
        ),
        admin.put(
            f"{WA}/sources/{created['id']}", json=_metric_put(lower_is_better=value)
        ),
    ):
        assert response.status_code == 422, response.text
        assert any(
            e["type"] == "bool_type" and e["loc"][-1] == "lower_is_better"
            for e in response.json()["detail"]
        ), response.json()
    assert wh.db.query(WarehouseSource).count() == before


def test_an_assignment_source_has_no_direction(wh):
    """null in every response and in the audit definition, and a body that
    sends one is refused."""
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    assignment = wh.assignment_source(admin, connection["id"])
    assert assignment["lower_is_better"] is None
    got = admin.get(f"{WA}/sources/{assignment['id']}").json()
    assert got["lower_is_better"] is None
    (create,) = _audit_rows(wh, assignment["id"])
    assert create.new_value["lower_is_better"] is None

    body = {
        "kind": "assignment",
        "name": "Exposures 2",
        "table": "main.exposures",
        "columns": {
            "unit_id": "user_id",
            "experiment_key": "experiment_key",
            "variant": "variant",
            "exposed_at": "exposed_at",
        },
        "lower_is_better": False,
    }
    for response in (
        admin.post(f"{WA}/sources", json={"connection_id": connection["id"], **body}),
        admin.put(f"{WA}/sources/{assignment['id']}", json=body),
    ):
        assert response.status_code == 422, response.text
        assert any(
            e["type"] == "extra_forbidden" and e["loc"][-1] == "lower_is_better"
            for e in response.json()["detail"]
        ), response.json()


def test_a_source_name_is_unique_per_connection_and_kind(wh):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    wh.metric_source(admin, connection["id"], name="Orders")
    response = admin.post(
        f"{WA}/sources",
        json={
            "kind": "metric",
            "connection_id": connection["id"],
            "name": "Orders",
            "table": "main.events",
            "columns": {"unit_id": "user_id", "event_at": "event_at"},
            "metric_type": "proportion",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "source_name_taken"


@pytest.mark.regression
def test_a_source_on_a_redshift_connection_is_checked_by_redshifts_rules(wh):
    """#826: a source on a stored Redshift connection found no identifier
    rules for its type, and POST /sources answered 500.  It answers by
    Redshift's: schema.table, in the connection's own database."""
    admin = wh.as_("ADMIN")
    wh.enabled = frozenset({"redshift"})
    created = admin.post(f"{WA}/connections", json=REDSHIFT_BODY)
    assert created.status_code == 201, created.text
    body = {
        "kind": "assignment",
        "connection_id": created.json()["id"],
        "name": "Exposures",
        "table": "analytics.Exposures_2026",
        "columns": {
            "unit_id": "user_id",
            "experiment_key": "experiment_key",
            "variant": "variant",
            "exposed_at": "exposed_at",
        },
    }
    saved = admin.post(f"{WA}/sources", json=body)
    assert saved.status_code == 201, saved.text
    stored = wh.db.query(WarehouseSource).filter_by(id=saved.json()["id"]).one()
    assert stored.table_reference == {"parts": ["analytics", "Exposures_2026"]}

    before = wh.db.query(WarehouseSource).count()
    # Each passes the body's pattern and is refused by Redshift's gate.
    for table in (
        "dev.analytics.exposures",
        "1analytics.exposures",
        "analytics.$exposures",
    ):
        refused = admin.post(
            f"{WA}/sources", json={**body, "name": "Another", "table": table}
        )
        assert refused.status_code == 422, (table, refused.text)
        assert refused.json()["detail"]["code"] == "invalid_identifier"
        assert refused.json()["detail"]["field"].startswith("table")
    three = admin.post(
        f"{WA}/sources",
        json={**body, "name": "Another", "table": "dev.analytics.exposures"},
    )
    assert three.json()["detail"] == {
        "code": "invalid_identifier",
        "message": "table must have exactly 2 dot-separated parts: schema.table",
        "field": "table",
    }
    assert wh.db.query(WarehouseSource).count() == before
    assert wh.queries == [] and wh.specs == []
