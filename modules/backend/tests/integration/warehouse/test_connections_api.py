"""Warehouse connections: what is accepted, what is stored, what is returned."""

from __future__ import annotations

import base64
import json
import logging
import re
import traceback
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from backend.app.main import app
from modules.backend.app import settings as modules_settings
from modules.backend.app.api.v1.endpoints import warehouse_analysis as wa
from modules.backend.app.models.warehouse_analysis_run import WarehouseAnalysisRun
from modules.backend.app.models.warehouse_connection import WarehouseConnection
from modules.backend.app.models.warehouse_source import WarehouseSource
from modules.backend.app.warehouse import bigquery as bq
from modules.backend.tests.integration.warehouse.conftest import (
    ATHENA_BODY,
    REDSHIFT_BODY,
    WA,
    bigquery_client_factory,
    ts,
)
from modules.backend.tests.unit.warehouse.google_fake import GoogleFake, Script

pytestmark = [pytest.mark.integration, pytest.mark.modules]

KEY_ID = "idsentinel7f3a9c0d1e2b4a5968"
EMAIL = "analysis-reader@acme-analytics.iam.gserviceaccount.com"


def service_account_json(pem: str, **overrides) -> str:
    data = {
        "type": bq.SERVICE_ACCOUNT_TYPE,
        "project_id": "acme-analytics",
        "private_key_id": KEY_ID,
        "private_key": pem,
        "client_email": EMAIL,
        "token_uri": bq.TOKEN_URL,
        "universe_domain": "googleapis.com",
        **overrides,
    }
    return json.dumps(data)


def bigquery_body(pem: str, **overrides) -> dict:
    return {
        "warehouse_type": "bigquery",
        "name": "Prod analytics",
        "billing_project": "acme-analytics",
        "location": "US",
        "max_bytes_per_query": 50_000_000_000,
        "service_account_json": service_account_json(pem),
        **overrides,
    }


@pytest.fixture
def google(wh):
    fake = GoogleFake(Script({"token": ["token_ok"], "dry_run": ["dry_run_select"]}))
    wh.google_factory = bigquery_client_factory(fake)
    return fake


def test_disabled_connector_create_422(wh):
    wh.enabled = frozenset()
    admin = wh.as_("ADMIN")
    before = wh.db.query(WarehouseConnection).count()
    response = admin.post(f"{WA}/connections", json=ATHENA_BODY)
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "connector_disabled",
        "message": "Amazon Athena isn't available on this deployment yet.",
    }
    assert wh.db.query(WarehouseConnection).count() == before


def test_a_connector_disabled_after_creation_is_refused_at_use(wh):
    admin = wh.as_("ADMIN")
    connection = wh.athena_connection(admin)
    wh.enabled = frozenset()
    response = wh.as_("ADMIN").post(f"{WA}/connections/{connection['id']}/test")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "connector_disabled"
    listed = wh.as_("ADMIN").get(f"{WA}/connections/{connection['id']}")
    assert listed.json()["enabled"] is False


def test_the_connector_list_follows_the_enabled_set(wh):
    viewer = wh.as_("VIEWER")
    listed = viewer.get(f"{WA}/connectors").json()["connectors"]
    # Databricks is a known type now, listed and not enabled.
    assert {c["warehouse_type"]: c["enabled"] for c in listed} == {
        "bigquery": True,
        "snowflake": False,
        "athena": True,
        "redshift": False,
        "databricks": False,
    }
    # Without the test's override: what this code ships with.
    app.dependency_overrides.pop(wa.get_enabled_connectors)
    shipped = viewer.get(f"{WA}/connectors").json()["connectors"]
    assert {c["warehouse_type"]: c["enabled"] for c in shipped} == {
        "bigquery": True,
        "snowflake": True,
        "athena": False,
        "redshift": True,
        "databricks": True,
    }
    assert {c["warehouse_type"]: c["name"] for c in shipped}["redshift"] == (
        "Amazon Redshift"
    )


def test_as_shipped_snowflake_and_bigquery_are_created_and_athena_is_422(
    wh, google, service_account_pem
):
    """With no override, Snowflake and BigQuery connections are created; Athena is not."""
    admin = wh.as_("ADMIN")
    app.dependency_overrides.pop(wa.get_enabled_connectors)
    before = wh.db.query(WarehouseConnection).count()
    created = admin.post(
        f"{WA}/connections",
        json={
            "warehouse_type": "snowflake",
            "name": "Snow",
            "account": "MYORG-MYACCOUNT",
            "user": "CONTROLVAR_READER",
            "role": "ANALYSIS_READER",
            "warehouse": "ANALYSIS_WH",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is True
    created = admin.post(f"{WA}/connections", json=bigquery_body(service_account_pem))
    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is True
    refused = admin.post(f"{WA}/connections", json=ATHENA_BODY)
    assert refused.status_code == 422
    assert refused.json()["detail"] == {
        "code": "connector_disabled",
        "message": "Amazon Athena isn't available on this deployment yet.",
    }
    assert wh.db.query(WarehouseConnection).count() == before + 2


def test_bigquery_connection_create_and_test(wh, google, service_account_pem):
    admin = wh.as_("ADMIN")
    response = admin.post(f"{WA}/connections", json=bigquery_body(service_account_pem))
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["parameters"] == {
        "billing_project": "acme-analytics",
        "location": "US",
        "client_email": EMAIL,
    }
    assert created["credentials_status"] == "ok"
    assert created["worst_case_bytes_per_day"] == 20 * 11 * 50_000_000_000
    assert created["worst_case_seconds_per_day"] is None
    tested = admin.post(f"{WA}/connections/{created['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json() == {
        "ok": True,
        "warehouse_type": "bigquery",
        "promoted_pending_key": False,
    }
    # The stored key holds exactly the four fields the connector keeps.
    row = wh.db.get(WarehouseConnection, uuid.UUID(created["id"]))
    assert set(json.loads(row.get_credentials())) == set(bq.ServiceAccountKey.FIELDS)


def test_a_connection_can_be_tested_before_it_is_saved(wh, google, service_account_pem):
    admin = wh.as_("ADMIN")
    before = wh.db.query(WarehouseConnection).count()
    body = bigquery_body(service_account_pem)
    body.pop("name")
    body["name"] = "Trial"
    response = admin.post(f"{WA}/connections/test", json=body)
    assert response.status_code == 200, response.text
    assert wh.db.query(WarehouseConnection).count() == before
    assert [r.host for r in google.requests] == [
        "oauth2.googleapis.com",
        "bigquery.googleapis.com",
    ]


def test_a_key_naming_another_token_endpoint_is_refused(
    wh, google, service_account_pem
):
    admin = wh.as_("ADMIN")
    body = bigquery_body(
        service_account_pem,
        service_account_json=service_account_json(
            service_account_pem, token_uri="https://example.test/token"
        ),
    )
    response = admin.post(f"{WA}/connections", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "token_endpoint_not_allowed"
    assert google.requests == []


@pytest.mark.parametrize(
    "field", ["output_location", "external_id", "password", "credentials", "sql"]
)
def test_fields_outside_the_contract_are_refused(wh, field):
    response = wh.as_("ADMIN").post(
        f"{WA}/connections", json={**ATHENA_BODY, field: "s3://bucket/prefix"}
    )
    assert response.status_code == 422


def test_limits_above_the_operator_ceiling_are_refused(wh, monkeypatch):
    monkeypatch.setattr(
        modules_settings.settings, "WAREHOUSE_MAX_BYTES_PER_QUERY", 10**11
    )
    monkeypatch.setattr(modules_settings.settings, "WAREHOUSE_MAX_RUNS_PER_DAY", 50)
    admin = wh.as_("ADMIN")
    for override, field in (
        ({"max_bytes_per_query": 10**11 + 1}, "max_bytes_per_query"),
        ({"max_runs_per_day": 51}, "max_runs_per_day"),
        ({"query_timeout_seconds": 1801}, "query_timeout_seconds"),
    ):
        response = admin.post(f"{WA}/connections", json={**ATHENA_BODY, **override})
        assert response.status_code == 422, override
        assert response.json()["detail"] == {
            "code": "limit_too_high",
            "message": response.json()["detail"]["message"],
            "field": field,
        }


def test_athena_external_id_is_generated(wh):
    created = wh.athena_connection(wh.as_("ADMIN"))
    assert created["external_id"].startswith("exp-")
    assert len(created["external_id"]) == 36
    assert created["credentials_status"] == "ok"


def test_snowflake_admin_roles_are_refused(wh):
    wh.enabled = frozenset({"snowflake"})
    for role in ("ACCOUNTADMIN", "sysadmin", "OrgAdmin"):
        response = wh.as_("ADMIN").post(
            f"{WA}/connections",
            json={
                "warehouse_type": "snowflake",
                "name": "Snow",
                "account": "MYORG-MYACCOUNT",
                "user": "CONTROLVAR",
                "role": role,
                "warehouse": "ANALYSIS_WH",
            },
        )
        assert response.status_code == 422, role
        assert response.json()["detail"]["code"] == "role_not_allowed"


def test_absent_keys_503(wh, google, service_account_pem, monkeypatch):
    monkeypatch.setattr(modules_settings.settings, "WAREHOUSE_CREDENTIALS_KEYS", None)
    admin = wh.as_("ADMIN")
    before = wh.db.query(WarehouseConnection).count()
    response = admin.post(f"{WA}/connections", json=bigquery_body(service_account_pem))
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "credentials_unavailable"
    assert (
        "WAREHOUSE_CREDENTIALS_KEYS is not set" in response.json()["detail"]["message"]
    )
    assert wh.db.query(WarehouseConnection).count() == before


def test_keys_removed_after_saving(wh, google, service_account_pem, monkeypatch):
    admin = wh.as_("ADMIN")
    created = admin.post(
        f"{WA}/connections", json=bigquery_body(service_account_pem)
    ).json()
    monkeypatch.setattr(
        modules_settings.settings,
        "WAREHOUSE_CREDENTIALS_KEYS",
        Fernet.generate_key().decode(),
    )
    shown = admin.get(f"{WA}/connections/{created['id']}").json()
    assert shown["credentials_status"] == "needs_new_credentials"
    tested = admin.post(f"{WA}/connections/{created['id']}/test")
    assert tested.status_code == 409
    assert tested.json()["detail"]["code"] == "credentials_undecryptable"
    monkeypatch.setattr(modules_settings.settings, "WAREHOUSE_CREDENTIALS_KEYS", None)
    shown = admin.get(f"{WA}/connections/{created['id']}").json()
    assert shown["credentials_status"] == "unavailable"
    tested = admin.post(f"{WA}/connections/{created['id']}/test")
    assert tested.status_code == 503


def test_a_connection_keeps_its_type(wh):
    admin = wh.as_("ADMIN")
    created = wh.athena_connection(admin)
    response = admin.put(
        f"{WA}/connections/{created['id']}",
        json={
            "warehouse_type": "bigquery",
            "name": "x",
            "billing_project": "acme-analytics",
            "location": "US",
            "max_bytes_per_query": 10**10,
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "warehouse_type_immutable"
    regenerate = admin.post(f"{WA}/connections/{created['id']}/regenerate-key")
    assert regenerate.status_code == 422
    assert regenerate.json()["detail"]["code"] == "not_applicable"


# -- Amazon Redshift (#826): enabled once its real-account check passed -------------

REDSHIFT_DISABLED = {
    "code": "connector_disabled",
    "message": "Amazon Redshift isn't available on this deployment yet.",
}

#: A provisioned cluster in place of the Serverless workgroup.
REDSHIFT_CLUSTER = {
    **{k: v for k, v in REDSHIFT_BODY.items() if k != "workgroup_name"},
    "cluster_identifier": "prod-cluster-1",
    "db_user": "controlvar_reader",
}


def _connection_count(wh) -> int:
    return wh.db.query(WarehouseConnection).count()


@pytest.mark.parametrize(
    "body", [REDSHIFT_BODY, REDSHIFT_CLUSTER], ids=["serverless", "provisioned"]
)
def test_as_shipped_a_redshift_connection_is_created_with_an_external_id(wh, body):
    """With no override, a valid Redshift body is accepted: the connector is
    enabled as shipped, one row is written, and it carries an external ID."""
    admin = wh.as_("ADMIN")
    app.dependency_overrides.pop(wa.get_enabled_connectors)
    before = _connection_count(wh)

    created = admin.post(f"{WA}/connections", json=body)

    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is True
    assert re.fullmatch(r"exp-[0-9a-f]{32}", created.json()["external_id"])
    assert _connection_count(wh) == before + 1
    row = wh.db.get(WarehouseConnection, uuid.UUID(created.json()["id"]))
    assert row.warehouse_type == "redshift"


@pytest.mark.regression
def test_the_harness_deployment_also_refuses_redshift(wh):
    """The integration harness enables Athena and BigQuery only; Redshift is
    refused there too, with its own name."""
    response = wh.as_("ADMIN").post(f"{WA}/connections", json=REDSHIFT_BODY)
    assert response.status_code == 422
    assert response.json()["detail"] == REDSHIFT_DISABLED


def test_a_redshift_connection_cannot_be_tested_before_it_is_saved(wh):
    wh.enabled = frozenset({"redshift"})
    response = wh.as_("ADMIN").post(f"{WA}/connections/test", json=REDSHIFT_BODY)
    assert response.status_code == 422
    locs = [tuple(map(str, e["loc"])) for e in response.json()["detail"]]
    # Refused because no test body is a Redshift one: each member it has
    # refuses the type.
    assert ("body", "AthenaConnectionTest", "warehouse_type") in locs, locs
    assert ("body", "BigQueryConnectionTest", "warehouse_type") in locs, locs
    assert not any("Redshift" in part for loc in locs for part in loc), locs


@pytest.mark.regression
@pytest.mark.parametrize(
    "field",
    ["password", "secret_arn", "external_id", "endpoint", "max_bytes_per_query"],
)
def test_redshift_fields_outside_the_contract_are_refused(wh, field):
    wh.enabled = frozenset({"redshift"})
    before = _connection_count(wh)
    response = wh.as_("ADMIN").post(
        f"{WA}/connections", json={**REDSHIFT_BODY, field: "x"}
    )
    assert response.status_code == 422
    # The Redshift member's own refusal: the field is not in its contract.
    refusals = [
        e
        for e in response.json()["detail"]
        if "RedshiftConnectionCreate" in str(e["loc"][1]) and e["loc"][-1] == field
    ]
    assert [e["type"] for e in refusals] == ["extra_forbidden"], response.json()
    assert _connection_count(wh) == before


@pytest.mark.regression
@pytest.mark.parametrize(
    ("body", "stored_parameters"),
    [
        (
            REDSHIFT_BODY,
            {
                "region": "eu-west-1",
                "role_arn": REDSHIFT_BODY["role_arn"],
                "workgroup_name": "analytics",
                "database": "dev",
            },
        ),
        (
            REDSHIFT_CLUSTER,
            {
                "region": "eu-west-1",
                "role_arn": REDSHIFT_BODY["role_arn"],
                "cluster_identifier": "prod-cluster-1",
                "db_user": "controlvar_reader",
                "database": "dev",
            },
        ),
    ],
    ids=["serverless", "provisioned"],
)
def test_once_enabled_a_redshift_connection_is_saved_with_an_external_id(
    wh, body, stored_parameters
):
    """What enabling the connector will expose, held now: the row stores one
    shape's parameters and no secret, the platform generates the external ID,
    and the connection is capped in time, not bytes."""
    wh.enabled = frozenset({"redshift"})
    created = wh.as_("ADMIN").post(f"{WA}/connections", json=body)

    assert created.status_code == 201, created.text
    shown = created.json()
    assert shown["warehouse_type"] == "redshift"
    assert shown["parameters"] == stored_parameters
    assert shown["credentials_status"] == "ok"
    assert re.fullmatch(r"exp-[0-9a-f]{32}", shown["external_id"])
    assert shown["max_bytes_per_query"] is None
    assert shown["worst_case_bytes_per_day"] is None
    assert shown["worst_case_seconds_per_day"] == 20 * 11 * 300
    assert shown["public_key"] is None
    row = wh.db.get(WarehouseConnection, uuid.UUID(shown["id"]))
    wh.db.refresh(row)
    assert row.parameters == stored_parameters
    assert row.credentials_ciphertext is None
    assert row.pending_credentials_ciphertext is None


@pytest.mark.regression
def test_once_enabled_a_redshift_connection_changes_shape_and_keeps_its_external_id(
    wh,
):
    wh.enabled = frozenset({"redshift"})
    admin = wh.as_("ADMIN")
    created = admin.post(f"{WA}/connections", json=REDSHIFT_BODY).json()

    updated = admin.put(f"{WA}/connections/{created['id']}", json=REDSHIFT_CLUSTER)

    assert updated.status_code == 200, updated.text
    assert "workgroup_name" not in updated.json()["parameters"]
    assert updated.json()["parameters"]["cluster_identifier"] == "prod-cluster-1"
    assert updated.json()["external_id"] == created["external_id"]


# -- Databricks (#1605): enabled as shipped ------------------------------------------

DATABRICKS_DISABLED = {
    "code": "connector_disabled",
    "message": "Databricks isn't available on this deployment yet.",
}
DBX_HOST = "dbc-0a1b2c3d-4e5f.cloud.databricks.com"
DBX_OTHER_HOST = "dbc-9f8e7d6c-5b4a.cloud.databricks.com"
DBX_CLIENT_ID = "0a1b2c3d-4e5f-4a7b-8c9d-0e1f2a3b4c5d"
DBX_OTHER_CLIENT_ID = "9f8e7d6c-5b4a-4c3d-8e2f-1a0b9c8d7e6f"


def _dbx_secret() -> str:
    """A secret made at run time, distinct in every test, so a needle found
    anywhere can only have come from the request that sent it."""
    return "dbxsentinel-" + uuid.uuid4().hex


def databricks_body(**overrides) -> dict:
    return {
        "warehouse_type": "databricks",
        "name": "Lakehouse",
        "workspace_host": DBX_HOST,
        "warehouse_id": "0a1b2c3d4e5f6a7b",
        "client_id": DBX_CLIENT_ID,
        "client_secret": _dbx_secret(),
        **overrides,
    }


def _stored_secret(wh, connection_id: str) -> dict:
    """The stored blob of a connection, opened with the deployment's key."""
    row = wh.db.get(WarehouseConnection, uuid.UUID(connection_id))
    wh.db.refresh(row)
    return json.loads(row.get_credentials())


def _ciphertext(wh, connection_id: str) -> bytes:
    row = wh.db.get(WarehouseConnection, uuid.UUID(connection_id))
    wh.db.refresh(row)
    return bytes(row.credentials_ciphertext)


@pytest.mark.regression
def test_as_shipped_databricks_is_listed_and_every_use_is_allowed(wh):
    """With no override: Databricks is listed as available, and create, the
    test before saving, update and the test of a saved connection each
    succeed; one row is written, and no response carries a secret."""
    admin = wh.as_("ADMIN")
    app.dependency_overrides.pop(wa.get_enabled_connectors)
    before = _connection_count(wh)

    listed = admin.get(f"{WA}/connectors").json()["connectors"]
    assert {
        "warehouse_type": "databricks",
        "name": "Databricks",
        "enabled": True,
    } in listed
    body = databricks_body()
    created = admin.post(f"{WA}/connections", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is True
    connection_id = created.json()["id"]
    tested_body = databricks_body()
    tested = admin.post(f"{WA}/connections/test", json=tested_body)
    updated_body = databricks_body()
    updated = admin.put(f"{WA}/connections/{connection_id}", json=updated_body)
    tested_saved = admin.post(f"{WA}/connections/{connection_id}/test")

    assert tested.status_code == 200, tested.text
    assert tested.json()["ok"] is True
    assert updated.status_code == 200, updated.text
    assert updated.json()["enabled"] is True
    assert tested_saved.status_code == 200, tested_saved.text
    assert tested_saved.json()["ok"] is True
    for response, sent in (
        (created, body),
        (tested, tested_body),
        (updated, updated_body),
    ):
        assert sent["client_secret"] not in response.text
    assert _connection_count(wh) == before + 1
    row = wh.db.get(WarehouseConnection, uuid.UUID(connection_id))
    assert row.warehouse_type == "databricks"
    assert wh.specs and {spec.warehouse_type for spec in wh.specs} == {"databricks"}
    shown = admin.get(f"{WA}/connections/{connection_id}").json()
    assert shown["enabled"] is True


@pytest.mark.regression
def test_the_harness_deployment_also_refuses_databricks(wh):
    response = wh.as_("ADMIN").post(f"{WA}/connections", json=databricks_body())
    assert response.status_code == 422
    assert response.json()["detail"] == DATABRICKS_DISABLED


@pytest.mark.regression
def test_once_enabled_a_databricks_connection_is_saved_with_its_secret_encrypted(wh):
    """What enabling the connector will expose, held now: the parameters are
    the host, the warehouse and the client id; the secret is stored only as
    ciphertext of the five-key blob, and no response returns it."""
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    body = databricks_body()

    created = admin.post(f"{WA}/connections", json=body)

    assert created.status_code == 201, created.text
    shown = created.json()
    parameters = {
        "workspace_host": DBX_HOST,
        "warehouse_id": "0a1b2c3d4e5f6a7b",
        "client_id": DBX_CLIENT_ID,
    }
    assert shown["parameters"] == parameters
    assert shown["credentials_status"] == "ok"
    assert shown["external_id"] is None and shown["public_key"] is None
    assert shown["max_bytes_per_query"] is None
    # 20 runs a day, 11 statements each, at the default limit of 20 s.
    assert shown["query_timeout_seconds"] == 20
    assert shown["worst_case_seconds_per_day"] == 20 * 11 * 20
    read = admin.get(f"{WA}/connections/{shown['id']}")
    listed = admin.get(f"{WA}/connections")
    for response in (created, read, listed):
        assert body["client_secret"] not in response.text
    assert read.json()["parameters"] == parameters
    assert _stored_secret(wh, shown["id"]) == {
        "v": 1,
        "auth": "oauth_m2m",
        "host": DBX_HOST,
        "client_id": DBX_CLIENT_ID,
        "client_secret": body["client_secret"],
    }
    assert body["client_secret"].encode() not in _ciphertext(wh, shown["id"])


def _dbx_state(wh, connection_id: str) -> tuple:
    """What a refused change must leave as it was: the parameters, the
    ciphertext and the audit rows."""
    row = wh.db.get(WarehouseConnection, uuid.UUID(connection_id))
    wh.db.refresh(row)
    return (
        dict(row.parameters),
        bytes(row.credentials_ciphertext),
        len(_audit(wh, "warehouse_connection", connection_id)),
    )


@pytest.mark.regression
@pytest.mark.parametrize(
    "change",
    [
        {"workspace_host": DBX_OTHER_HOST},
        {"client_id": DBX_OTHER_CLIENT_ID},
        {"workspace_host": DBX_OTHER_HOST, "client_id": DBX_OTHER_CLIENT_ID},
    ],
    ids=["host", "client-id", "both"],
)
def test_changing_the_host_or_client_id_without_the_secret_is_refused(wh, change):
    """The host, client ID and secret are saved together: a body that moves
    either without a new secret is 422 ``client_secret_required`` before
    anything is changed."""
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    created = admin.post(f"{WA}/connections", json=databricks_body()).json()
    before = _dbx_state(wh, created["id"])
    secret = _stored_secret(wh, created["id"])
    body = {k: v for k, v in databricks_body(**change).items() if k != "client_secret"}

    response = admin.put(f"{WA}/connections/{created['id']}", json=body)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "client_secret_required",
        "message": (
            "Changing the workspace host or client ID needs the new client "
            "secret in the same request."
        ),
        "field": "client_secret",
    }
    assert _dbx_state(wh, created["id"]) == before
    assert _stored_secret(wh, created["id"]) == secret


@pytest.mark.regression
def test_a_new_host_with_a_new_secret_is_saved_together(wh):
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    created = admin.post(f"{WA}/connections", json=databricks_body()).json()
    body = databricks_body(workspace_host=DBX_OTHER_HOST, client_id=DBX_OTHER_CLIENT_ID)

    response = admin.put(f"{WA}/connections/{created['id']}", json=body)

    assert response.status_code == 200, response.text
    assert response.json()["parameters"]["workspace_host"] == DBX_OTHER_HOST
    assert response.json()["parameters"]["client_id"] == DBX_OTHER_CLIENT_ID
    assert body["client_secret"] not in response.text
    stored = _stored_secret(wh, created["id"])
    assert (stored["host"], stored["client_id"], stored["client_secret"]) == (
        DBX_OTHER_HOST,
        DBX_OTHER_CLIENT_ID,
        body["client_secret"],
    )


@pytest.mark.regression
def test_a_secret_alone_replaces_the_secret_and_keeps_the_host_and_client_id(wh):
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    first = databricks_body()
    created = admin.post(f"{WA}/connections", json=first).json()
    renamed = databricks_body(name="Renamed")
    kept = {k: v for k, v in renamed.items() if k != "client_secret"}

    # Without a secret and with the same host and client id: the secret stays.
    response = admin.put(f"{WA}/connections/{created['id']}", json=kept)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Renamed"
    kept_secret = _stored_secret(wh, created["id"])["client_secret"]
    assert kept_secret == first["client_secret"]

    response = admin.put(f"{WA}/connections/{created['id']}", json=renamed)
    assert response.status_code == 200, response.text
    stored = _stored_secret(wh, created["id"])
    assert (stored["host"], stored["client_id"], stored["client_secret"]) == (
        DBX_HOST,
        DBX_CLIENT_ID,
        renamed["client_secret"],
    )


@pytest.mark.regression
def test_a_databricks_connection_can_be_tested_before_it_is_saved(wh):
    """The blob is built in memory and handed to the client; no row is
    written."""
    wh.enabled = frozenset({"databricks"})
    before = _connection_count(wh)
    body = databricks_body()

    response = wh.as_("ADMIN").post(f"{WA}/connections/test", json=body)

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert response.json()["warehouse_type"] == "databricks"
    assert body["client_secret"] not in response.text
    (spec,) = wh.specs
    assert spec.warehouse_type == "databricks"
    assert json.loads(spec.credential) == {
        "v": 1,
        "auth": "oauth_m2m",
        "host": DBX_HOST,
        "client_id": DBX_CLIENT_ID,
        "client_secret": body["client_secret"],
    }
    assert spec.parameters == {
        "workspace_host": DBX_HOST,
        "warehouse_id": "0a1b2c3d4e5f6a7b",
        "client_id": DBX_CLIENT_ID,
    }
    assert _connection_count(wh) == before


@pytest.mark.regression
@pytest.mark.parametrize("role", ["DEVELOPER", "ANALYST", "VIEWER"])
def test_only_an_admin_changes_or_tests_a_databricks_connection(wh, role):
    wh.enabled = frozenset({"databricks"})
    created = wh.as_("ADMIN").post(f"{WA}/connections", json=databricks_body())
    assert created.status_code == 201, created.text
    connection_id = created.json()["id"]
    before = _dbx_state(wh, connection_id)
    count = _connection_count(wh)
    client = wh.as_(role)

    responses = [
        client.post(f"{WA}/connections", json=databricks_body()),
        client.put(f"{WA}/connections/{connection_id}", json=databricks_body()),
        client.delete(f"{WA}/connections/{connection_id}"),
        client.post(f"{WA}/connections/test", json=databricks_body()),
        client.post(f"{WA}/connections/{connection_id}/test"),
    ]
    if role == "VIEWER":
        responses += [
            client.get(f"{WA}/connections"),
            client.get(f"{WA}/connections/{connection_id}"),
        ]

    for response in responses:
        assert response.status_code == 403, (response.request.url, response.text)
        assert response.json()["detail"]["code"] == "role_required"
    assert _connection_count(wh) == count
    assert _dbx_state(wh, connection_id) == before
    assert wh.specs == []


@pytest.mark.regression
def test_a_databricks_body_outside_the_contract_is_422_and_stores_nothing(wh):
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    before = _connection_count(wh)
    token = "da" + "pi" + uuid.uuid4().hex
    cases = [
        (
            {"workspace_host": "adb-1234567890123456.7.azuredatabricks.net"},
            "value_error",
            "workspace_host",
        ),
        (
            {"workspace_host": "x.cloud.databricks.com.example.com"},
            "value_error",
            "workspace_host",
        ),
        (
            {"workspace_host": "accounts.cloud.databricks.com"},
            "value_error",
            "workspace_host",
        ),
        ({"client_secret": token}, "personal_access_token", "client_secret"),
        ({"password": "x"}, "extra_forbidden", "password"),
    ]
    for change, error_type, field in cases:
        body = databricks_body(**change)
        response = admin.post(f"{WA}/connections", json=body)
        assert response.status_code == 422, response.text
        refusals = [
            e
            for e in response.json()["detail"]
            if "DatabricksConnectionCreate" in str(e["loc"][1])
        ]
        assert [(e["type"], e["loc"][-1]) for e in refusals] == [(error_type, field)], (
            response.json()
        )
        # No value sent comes back: the host, the ids and the secret.
        for field in ("workspace_host", "warehouse_id", "client_id", "client_secret"):
            assert body[field] not in response.text, field
    assert _connection_count(wh) == before


@pytest.mark.regression
def test_a_databricks_limit_above_20_seconds_is_refused_and_nothing_is_stored(wh):
    """Each statement waits on the server for at most 20 s, so a longer limit
    is refused at its field, on create, the test before saving and update,
    and is never shortened: nothing is written and the stored limit stays."""
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    created = admin.post(
        f"{WA}/connections", json=databricks_body(query_timeout_seconds=15)
    )
    assert created.status_code == 201, created.text
    connection_id = created.json()["id"]
    before = (_connection_count(wh), _dbx_state(wh, connection_id))

    responses = [
        admin.post(f"{WA}/connections", json=databricks_body(query_timeout_seconds=21)),
        admin.post(
            f"{WA}/connections/test", json=databricks_body(query_timeout_seconds=21)
        ),
        admin.put(
            f"{WA}/connections/{connection_id}",
            json=databricks_body(query_timeout_seconds=21),
        ),
    ]
    for response in responses:
        assert response.status_code == 422, response.text
        refusals = [
            e for e in response.json()["detail"] if "Databricks" in str(e["loc"][1])
        ]
        # These routes answer a refusal with its type, place and message only;
        # the message names the bound.
        assert [(e["type"], e["loc"][-1], e["msg"]) for e in refusals] == [
            (
                "less_than_equal",
                "query_timeout_seconds",
                "Input should be less than or equal to 20",
            )
        ], response.json()
    assert (_connection_count(wh), _dbx_state(wh, connection_id)) == before
    row = wh.db.get(WarehouseConnection, uuid.UUID(connection_id))
    wh.db.refresh(row)
    assert row.query_timeout_seconds == 15
    assert wh.specs == []

    defaulted = admin.post(f"{WA}/connections", json=databricks_body(name="Default"))
    assert defaulted.status_code == 201, defaulted.text
    assert defaulted.json()["query_timeout_seconds"] == 20
    row = wh.db.get(WarehouseConnection, uuid.UUID(defaulted.json()["id"]))
    wh.db.refresh(row)
    assert row.query_timeout_seconds == 20


def test_databricks_secret_sentinels_absent(wh, caplog):
    """A client secret never comes back: not in a response (a refused one
    included), a log record, an access-log line, the audit log, or any column
    of the warehouse tables in any encoding."""
    caplog.set_level(logging.DEBUG)
    wh.enabled = frozenset({"databricks"})
    admin = wh.as_("ADMIN")
    body = databricks_body()
    responses = [admin.post(f"{WA}/connections", json=body)]
    connection_id = responses[0].json()["id"]
    renamed = {**body, "name": "Renamed"}
    responses += [
        admin.get(f"{WA}/connections"),
        admin.get(f"{WA}/connections/{connection_id}"),
        admin.post(f"{WA}/connections/{connection_id}/test"),
        admin.put(f"{WA}/connections/{connection_id}", json=renamed),
        admin.post(f"{WA}/connections/test", json=body),
        # Refused bodies that carry the secret.
        admin.post(f"{WA}/connections", json={**body, "warehouse_id": "BAD"}),
        admin.post(f"{WA}/connections", json={**body, "extra_field": 1}),
        admin.post(
            f"{WA}/connections",
            json={**body, "workspace_host": "x.gcp.databricks.com"},
        ),
        admin.put(
            f"{WA}/connections/{connection_id}",
            json={
                k: v
                for k, v in {**body, "client_id": DBX_OTHER_CLIENT_ID}.items()
                if k != "client_secret"
            },
        ),
        admin.post(
            f"{WA}/connections",
            content=json.dumps(body)[:-5],
            headers={"Content-Type": "application/json"},
        ),
    ]
    assert [r.status_code for r in responses] == [
        201,
        200,
        200,
        200,
        200,
        200,
        422,
        422,
        422,
        422,
        422,
    ]

    secrets = [body["client_secret"]]
    haystacks = {
        "responses": "\n".join(r.text for r in responses),
        "headers": "\n".join(repr(dict(r.headers)) for r in responses),
        "logs": "\n".join(_record_text(r) for r in caplog.records),
        "access log": "\n".join(_uvicorn_access_line(r) for r in responses),
        "database": _module_rows_text(wh),
        "audit": repr(_audit(wh, "warehouse_connection", connection_id)),
    }
    found = [
        (where, secret[:12])
        for where, haystack in haystacks.items()
        for secret in secrets
        for form in _forms(secret)
        if form in haystack
    ]
    assert found == []
    # The probe is not vacuous: the secret is in what was sent.
    assert any(form in json.dumps(body) for form in _forms(secrets[0]))


# -- credentials never come back ---------------------------------------------------


def _forms(secret: str) -> list[str]:
    raw = secret.encode()
    return [
        secret,
        repr(secret),
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode(),
    ]


def _pem_line(pem: str) -> str:
    """One full 64-character line from the middle of the PEM's base64 body.

    A key that got out -- in a JSON string with ``\n`` escapes, in a log line,
    base64-encoded again -- still carries its lines whole, so one line is a
    needle that survives every encoding a whole-key needle would miss."""
    lines = [line for line in pem.splitlines() if "-----" not in line]
    return lines[len(lines) // 2]


def _uvicorn_access_line(response) -> str:
    request = response.request
    target = request.url.raw_path.decode()
    return (
        f'127.0.0.1:50000 - "{request.method} {target} HTTP/1.1" {response.status_code}'
    )


def _record_text(record: logging.LogRecord) -> str:
    parts = [record.getMessage(), repr(record.__dict__)]
    if record.exc_info:
        parts.append("".join(traceback.format_exception(*record.exc_info)))
    return "\n".join(parts)


def _module_rows_text(wh) -> str:
    """Every row of every warehouse table and the audit log, as text."""
    chunks = []
    for table in (
        "warehouse_connections",
        "warehouse_sources",
        "warehouse_analysis_runs",
        "audit_events_v2",
    ):
        for row in wh.db.execute(text(f"SELECT * FROM test_experimentation.{table}")):  # nosec B608 - fixed table names
            for value in row:
                if isinstance(value, (bytes, memoryview)):
                    value = bytes(value)
                    chunks.append(value.decode("latin-1"))
                    try:
                        chunks.append(base64.urlsafe_b64decode(value).decode("latin-1"))
                    except Exception:
                        pass
                else:
                    chunks.append(str(value))
    return "\n".join(chunks)


def test_credential_sentinels_absent(wh, google, service_account_pem, caplog):
    """A pasted key never comes back: not in a response (including a refused
    one), a log record, a traceback, an access-log line, the audit log, or any
    column of the warehouse tables in any encoding."""
    caplog.set_level(logging.DEBUG)
    admin = wh.as_("ADMIN")
    body = bigquery_body(service_account_pem)
    responses = []
    created = admin.post(f"{WA}/connections", json=body)
    responses.append(created)
    connection_id = created.json()["id"]
    responses.append(admin.get(f"{WA}/connections"))
    responses.append(admin.get(f"{WA}/connections/{connection_id}"))
    responses.append(admin.post(f"{WA}/connections/{connection_id}/test"))
    update = dict(body)
    update["name"] = "Renamed"
    responses.append(admin.put(f"{WA}/connections/{connection_id}", json=update))
    responses.append(admin.post(f"{WA}/connections/test", json=body))
    # Refused bodies that carry the key: a bad field, an unknown field, an
    # unknown type, a model-level refusal and malformed JSON.
    responses.append(
        admin.post(f"{WA}/connections", json={**body, "billing_project": "BAD"})
    )
    responses.append(admin.post(f"{WA}/connections", json={**body, "extra_field": 1}))
    responses.append(
        admin.post(f"{WA}/connections", json={**body, "warehouse_type": "redshift"})
    )
    responses.append(
        admin.post(
            f"{WA}/connections",
            json={
                **body,
                "service_account_json": body["service_account_json"] + "\x00",
            },
        )
    )
    responses.append(
        admin.post(
            f"{WA}/connections",
            content=json.dumps(body)[:-5],
            headers={"Content-Type": "application/json"},
        )
    )
    assert [r.status_code for r in responses] == [
        201,
        200,
        200,
        200,
        200,
        200,
        422,
        422,
        422,
        422,
        422,
    ]

    secrets = [_pem_line(service_account_pem), KEY_ID, body["service_account_json"]]
    haystacks = {
        "responses": "\n".join(r.text for r in responses),
        "headers": "\n".join(repr(dict(r.headers)) for r in responses),
        "logs": "\n".join(_record_text(r) for r in caplog.records),
        "access log": "\n".join(_uvicorn_access_line(r) for r in responses),
        "database": _module_rows_text(wh),
    }
    found = [
        (where, secret[:12])
        for where, haystack in haystacks.items()
        for secret in secrets
        for form in _forms(secret)
        if form in haystack
    ]
    assert found == []
    # The probe is not vacuous: every secret is in what was sent.
    sent = json.dumps(body)
    assert all(any(form in sent for form in _forms(s)) for s in secrets[:2])


def _columns_holding(wh, needle: bytes) -> list[tuple[str, str]]:
    """Every (table, column) in the test schema whose value contains ``needle``."""
    columns = wh.db.execute(
        text(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'test_experimentation' AND data_type IN "
            "('bytea', 'text', 'character varying', 'json', 'jsonb')"
        )
    ).all()
    hits = []
    for table, column, kind in columns:
        if kind == "bytea":
            condition = f'position(:needle in "{column}") > 0'
            params = {"needle": needle}
        else:
            condition = f'strpos("{column}"::text, :needle) > 0'
            params = {"needle": needle.decode("latin-1")}
        found = wh.db.execute(
            text(
                f'SELECT 1 FROM test_experimentation."{table}" WHERE {condition} LIMIT 1'
            ),  # nosec B608 - names from information_schema
            params,
        ).first()
        if found:
            hits.append((table, column))
    return hits


def test_delete_connection_leaves_no_ciphertext(wh, google, service_account_pem):
    """Deleting a connection deletes the row: its ciphertext is nowhere in the
    database afterwards, its sources are gone, and its runs keep its name."""
    admin = wh.as_("ADMIN")
    created = admin.post(
        f"{WA}/connections", json=bigquery_body(service_account_pem)
    ).json()
    connection_id = uuid.UUID(created["id"])
    source = admin.post(
        f"{WA}/sources",
        json={
            "kind": "metric",
            "connection_id": created["id"],
            "name": "Orders",
            "table": "acme-analytics.shop.orders",
            "columns": {"unit_id": "user_id", "event_at": "event_at"},
            "metric_type": "proportion",
        },
    )
    assert source.status_code == 201, source.text
    run = WarehouseAnalysisRun(
        kind="preview",
        status="succeeded",
        connection_id=connection_id,
        connection_name="Prod analytics",
        warehouse_type="bigquery",
        request={},
    )
    wh.db.add(run)
    wh.db.commit()
    row = wh.db.get(WarehouseConnection, connection_id)
    ciphertext = bytes(row.credentials_ciphertext)
    assert _columns_holding(wh, ciphertext) == [
        ("warehouse_connections", "credentials_ciphertext")
    ]

    response = admin.delete(f"{WA}/connections/{created['id']}")
    assert response.status_code == 204
    wh.db.expire_all()
    assert _columns_holding(wh, ciphertext) == []
    assert _columns_holding(wh, _pem_line(service_account_pem).encode()) == []
    assert wh.db.get(WarehouseConnection, connection_id) is None
    assert wh.db.get(WarehouseSource, uuid.UUID(source.json()["id"])) is None
    wh.db.refresh(run)
    assert run.connection_id is None and run.connection_name == "Prod analytics"
    assert admin.get(f"{WA}/connections/{created['id']}").status_code == 404


def _audit(wh, resource_type: str, resource_id: str):
    return wh.db.execute(
        text(
            "SELECT action, old_value, new_value FROM test_experimentation.audit_events_v2 "
            "WHERE resource_type = :type AND resource_id = :id ORDER BY timestamp"
        ),
        {"type": resource_type, "id": resource_id},
    ).all()


def test_connection_changes_are_audited_without_credentials(
    wh, google, service_account_pem
):
    admin = wh.as_("ADMIN")
    body = bigquery_body(service_account_pem)
    created = admin.post(f"{WA}/connections", json=body).json()
    admin.put(f"{WA}/connections/{created['id']}", json={**body, "name": "Renamed"})
    admin.delete(f"{WA}/connections/{created['id']}")
    rows = _audit(wh, "warehouse_connection", created["id"])
    assert [str(r.action).split(".")[-1] for r in rows] == [
        "CREATE",
        "UPDATE",
        "DELETE",
    ]
    assert rows[0].new_value["parameters"] == {
        "billing_project": "acme-analytics",
        "location": "US",
        "client_email": EMAIL,
    }
    assert rows[1].old_value["name"] == "Prod analytics"
    assert rows[1].new_value["name"] == "Renamed"
    assert rows[2].old_value["name"] == "Renamed"
    assert "private_key" not in str(rows) and KEY_ID not in str(rows)
