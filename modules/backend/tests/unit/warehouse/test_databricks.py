"""The Databricks connector, against a Databricks written from its documentation.

Every answer here comes from :mod:`.databricks_fake`, which was written from
the vendor's documentation and not recorded.  These tests show that the
connector does what that documentation describes; only the check against a
real warehouse can show that Databricks does.
"""

from __future__ import annotations

import ast
import base64
import json
import logging
import traceback
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from modules.backend.app.core.warehouse_identifiers import WarehouseQueryRefused
from modules.backend.app.models.warehouse_connection import WAREHOUSE_TYPES
from modules.backend.app.services import warehouse_clients as clients
from modules.backend.app.services.warehouse_query_builder import (
    BIGQUERY_SQL,
    DATABRICKS_SQL,
    AnalysisWindow,
    AssignmentMapping,
    BuiltQuery,
    MetricMapping,
    build_diagnostics_query,
    build_metric_query,
)
from modules.backend.app.services.warehouse_runner import statements_json
from modules.backend.app.warehouse import connectors
from modules.backend.app.warehouse import databricks as dbx
from modules.backend.app.warehouse.databricks import (
    DatabricksAdapter,
    DatabricksConnection,
    DatabricksSecret,
)
from modules.backend.app.warehouse.deadlines import Deadline
from modules.backend.app.warehouse.egress import GuardedBackend, GuardedTransport
from modules.backend.app.warehouse.errors import WarehouseError, WarehouseErrorCode
from modules.backend.tests.live_warehouse import selection
from modules.backend.tests.unit.warehouse import databricks_fake as dbx_fake
from modules.backend.tests.unit.warehouse import google_fake
from modules.backend.tests.unit.warehouse.conftest import FakeClock
from modules.backend.tests.unit.warehouse.databricks_fake import (
    ACCESS_TOKEN,
    CANCEL_PATH,
    CLIENT_ID,
    CLIENT_SECRET,
    HOST,
    ORDERS_COLUMNS,
    OTHER_HOST,
    SENTINEL,
    STATEMENT_ID,
    STATEMENT_PATH,
    WAREHOUSE_ID,
    NetworkFake,
    Script,
    api_error,
    described,
    failed,
    happy,
    of_kind,
    offset,
    pending,
    public_resolver,
    statement,
    succeeded,
    token,
    token_refused,
)

pytestmark = pytest.mark.unit

C = WarehouseErrorCode
LOGGER = "modules.backend.app.warehouse.databricks"


@pytest.fixture(autouse=True)
def _only_the_known_request_forms():
    """Every request any test makes is one of the fake's two exact forms."""
    dbx_fake.reset()
    yield
    assert dbx_fake.unexpected_requests() == []


def connection(**changes) -> DatabricksConnection:
    params = {
        "workspace_host": HOST,
        "warehouse_id": WAREHOUSE_ID,
        "query_timeout_seconds": 300,
    }
    params.update(changes)
    return DatabricksConnection(**params)


def secret(**changes) -> DatabricksSecret:
    params = {"host": HOST, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}
    params.update(changes)
    return DatabricksSecret(**params)


class World:
    """One test's clock, network and adapter."""

    def __init__(
        self, handler, *, seconds_per_request=0.0, resolver=public_resolver, **kwargs
    ):
        self.clock = FakeClock()
        self.fake = NetworkFake(
            handler, clock=self.clock, seconds_per_request=seconds_per_request
        )
        self.adapter = DatabricksAdapter(
            kwargs.pop("connection", connection()),
            kwargs.pop("secret", secret()),
            resolver=resolver,
            network_backend=self.fake,
            monotonic=self.clock,
        )

    def deadline(self, seconds=600.0) -> Deadline:
        return Deadline(seconds, clock=self.clock)

    def kinds(self):
        return [Script.key(request) for request in self.fake.requests]

    def of_kind(self, kind):
        return of_kind(self.fake, kind)


def world(**routes) -> World:
    return World(happy(**routes))


ASSIGNMENT = AssignmentMapping(
    table=("main", "analytics", "exposures"),
    unit_id="user_id",
    experiment_key="experiment_key",
    variant="variant",
    exposed_at="exposed_at",
)
WINDOW = AnalysisWindow(
    start=datetime(2026, 9, 1, tzinfo=timezone.utc),
    end=datetime(2026, 9, 15, tzinfo=timezone.utc),
)


def metric_query() -> BuiltQuery:
    return build_metric_query(
        DATABRICKS_SQL,
        ASSIGNMENT,
        MetricMapping(
            table=("main", "analytics", "orders"),
            unit_id="user_id",
            event_at="event_at",
            metric_type="proportion",
        ),
        "checkout-test",
        WINDOW,
    )


def _formatted(exc: BaseException) -> str:
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def _surfaces(error: WarehouseError):
    return (
        str(error),
        repr(error),
        error.message,
        json.dumps(error.to_body()),
        json.dumps(error.log_fields()),
        _formatted(error),
    )


# -- the connection's fields --------------------------------------------------


def test_the_field_patterns_are_these_literals():
    """The API that stores a connection uses these same patterns."""
    assert dbx.WORKSPACE_HOST.pattern == (
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloud\.databricks\.com"
    )
    assert dbx.WAREHOUSE_ID.pattern == r"[0-9a-f]{16}"
    assert dbx.CLIENT_ID.pattern == (
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    )
    assert dbx.CLIENT_SECRET.pattern == r"[!-~]{16,512}"
    assert dbx.STATEMENT_ID.pattern == r"[0-9A-Za-z-]{1,128}"


@pytest.mark.parametrize(
    "host",
    [
        HOST,
        "a.cloud.databricks.com",
        "0.cloud.databricks.com",
        "dbc-1234567890123456.cloud.databricks.com",
        "a" * 63 + ".cloud.databricks.com",
        "ab--cd.cloud.databricks.com",
    ],
)
def test_a_workspace_on_aws_is_accepted(host):
    assert dbx.workspace_host(host) == host
    assert connection(workspace_host=host).workspace_host == host


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("DBC-0A1B2C3D-4E5F.cloud.databricks.com", id="upper-case"),
        pytest.param("dbc-0a1b2c3d-4e5f.Cloud.Databricks.com", id="upper-case-suffix"),
        pytest.param(HOST + "\n", id="trailing-newline"),
        pytest.param("\n" + HOST, id="leading-newline"),
        pytest.param(HOST + ".", id="trailing-dot"),
        pytest.param(" " + HOST, id="leading-space"),
        pytest.param("cloud.databricks.com", id="no-workspace-label"),
        pytest.param("a.b.cloud.databricks.com", id="two-labels"),
        pytest.param("x.cloud.databricks.com.example.com", id="lookalike-suffix"),
        pytest.param("accounts.cloud.databricks.com", id="account-console"),
        pytest.param("xn--a.cloud.databricks.com", id="xn-label"),
        pytest.param("xn--abc-def.cloud.databricks.com", id="xn-label-2"),
        pytest.param("aaxn--b.cloud.databricks.com", id="xn-inside"),
        pytest.param("adb-1234567890123456.7.azuredatabricks.net", id="azure"),
        pytest.param("x.gcp.databricks.com", id="google-cloud"),
        pytest.param("1234567890123456.7.gcp.databricks.com", id="google-cloud-2"),
        pytest.param("dbc-1.cloud.databricks.us", id="gov"),
        pytest.param("adb-1.2.databricks.azure.cn", id="china"),
        pytest.param("example.com", id="other-domain"),
        pytest.param("https://" + HOST, id="url"),
        pytest.param(HOST + ":443", id="port"),
        pytest.param("user@" + HOST, id="userinfo"),
        pytest.param(HOST + "/x", id="path"),
        pytest.param("93.184.216.34", id="ip-literal"),
        pytest.param("-a.cloud.databricks.com", id="leading-hyphen"),
        pytest.param("a-.cloud.databricks.com", id="trailing-hyphen"),
        pytest.param("a" * 64 + ".cloud.databricks.com", id="label-too-long"),
        pytest.param("a_b.cloud.databricks.com", id="underscore"),
        pytest.param("", id="empty"),
        pytest.param(None, id="none"),
        pytest.param(12, id="int"),
    ],
)
def test_any_other_host_is_refused(host):
    with pytest.raises(WarehouseError) as err:
        dbx.workspace_host(host)
    assert err.value.code is C.DESTINATION_NOT_ALLOWED
    with pytest.raises(WarehouseError) as err:
        connection(workspace_host=host)
    assert err.value.code is C.DESTINATION_NOT_ALLOWED


def test_a_name_the_url_parser_changes_is_refused(monkeypatch):
    """The host must come back from the URL parser exactly as written."""

    class Parsed:
        def __init__(self, url):
            self.host = "other.cloud.databricks.com"

    monkeypatch.setattr(dbx.httpx, "URL", Parsed)
    with pytest.raises(WarehouseError) as err:
        dbx.workspace_host(HOST)
    assert err.value.code is C.DESTINATION_NOT_ALLOWED


def test_a_parser_error_is_a_refusal_not_a_crash(monkeypatch):
    def refuse(url):
        raise UnicodeError("label")

    monkeypatch.setattr(dbx.httpx, "URL", refuse)
    with pytest.raises(WarehouseError) as err:
        dbx.workspace_host(HOST)
    assert err.value.code is C.DESTINATION_NOT_ALLOWED
    assert err.value.__context__ is None


@pytest.mark.parametrize(
    "warehouse_id",
    [
        "0A1B2C3D4E5F6A7B",
        "0a1b2c3d4e5f6a7",
        "0a1b2c3d4e5f6a7b0",
        "0a1b2c3d4e5f6a7g",
        WAREHOUSE_ID + "\n",
        "/sql/1.0/warehouses/" + WAREHOUSE_ID,
        "",
        None,
    ],
)
def test_a_warehouse_id_is_16_lower_case_hex_digits(warehouse_id):
    with pytest.raises(WarehouseError) as err:
        connection(warehouse_id=warehouse_id)
    assert err.value.code is C.INTERNAL


@pytest.mark.parametrize("value", [0, -1, True, "30", 1.5, None])
def test_the_query_limit_is_a_positive_integer(value):
    with pytest.raises(WarehouseError) as err:
        connection(query_timeout_seconds=value)
    assert err.value.code is C.INTERNAL


@pytest.mark.parametrize(
    "client_id",
    [
        CLIENT_ID.upper(),
        "{" + CLIENT_ID + "}",
        CLIENT_ID.replace("-", ""),
        CLIENT_ID + "\n",
        CLIENT_ID[:-1],
        "",
        None,
        12,
    ],
)
def test_a_client_id_is_a_lower_case_uuid(client_id):
    with pytest.raises(WarehouseError) as err:
        secret(client_id=client_id)
    assert err.value.code is C.INTERNAL


def test_a_client_secret_is_16_to_512_printable_characters():
    assert secret(client_secret="!" * 16).client_secret == "!" * 16
    assert secret(client_secret="~" * 512).client_secret == "~" * 512
    for value in (
        "a" * 15,
        "a" * 513,
        "a" * 8 + " " + "a" * 8,
        "a" * 16 + "\n",
        "a" * 16 + "\t",
        "a" * 15 + "é",
        None,
        12,
    ):
        with pytest.raises(WarehouseError) as err:
            secret(client_secret=value)
        assert err.value.code is C.INTERNAL


# -- the stored blob ----------------------------------------------------------


def test_the_blob_holds_exactly_five_keys():
    blob = secret().to_blob()
    data = json.loads(blob)
    assert data == {
        "v": 1,
        "auth": "oauth_m2m",
        "host": HOST,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }
    assert type(data["v"]) is int
    assert dbx.BLOB_KEYS == ("v", "auth", "host", "client_id", "client_secret")
    again = DatabricksSecret.from_blob(blob)
    assert (again.host, again.client_id, again.client_secret) == (
        HOST,
        CLIENT_ID,
        CLIENT_SECRET,
    )


def _blob(**changes) -> bytes:
    data = json.loads(secret().to_blob())
    for key, value in changes.items():
        if value is _DROP:
            data.pop(key)
        else:
            data[key] = value
    return json.dumps(data).encode("utf-8")


_DROP = object()


@pytest.mark.parametrize(
    "blob",
    [
        pytest.param(_blob(v=2), id="v-2"),
        pytest.param(_blob(v=0), id="v-0"),
        pytest.param(_blob(v="1"), id="v-text"),
        pytest.param(_blob(v=1.0), id="v-float"),
        pytest.param(_blob(v=True), id="v-true"),
        pytest.param(_blob(v=None), id="v-null"),
        pytest.param(_blob(v=_DROP), id="v-missing"),
        pytest.param(_blob(auth="pat"), id="auth-pat"),
        pytest.param(_blob(auth="OAUTH_M2M"), id="auth-case"),
        pytest.param(_blob(auth=None), id="auth-null"),
        pytest.param(_blob(auth=_DROP), id="auth-missing"),
        pytest.param(
            json.dumps({"v": 2, "auth": "oauth_m2m", "token_file": "x"}).encode(),
            id="v-2-other-keys",
        ),
        pytest.param(
            json.dumps({"v": 1, "auth": "oauth_federation", "audience": "x"}).encode(),
            id="other-auth-other-keys",
        ),
    ],
)
def test_an_unknown_version_or_kind_is_credentials_unavailable(blob):
    """``v`` and ``auth`` are read first, whatever else the blob holds."""
    with pytest.raises(WarehouseError) as err:
        DatabricksSecret.from_blob(blob)
    assert err.value.code is C.CREDENTIALS_UNAVAILABLE


@pytest.mark.parametrize(
    "blob",
    [
        pytest.param(b"not json", id="not-json"),
        pytest.param(b"\xff\xfe", id="not-utf8"),
        pytest.param(b"[1]", id="a-list"),
        pytest.param(b'"text"', id="a-string"),
        pytest.param(_blob(host=_DROP), id="host-missing"),
        pytest.param(_blob(client_secret=_DROP), id="secret-missing"),
        pytest.param(_blob(extra="x"), id="extra-key"),
        pytest.param(_blob(host=12), id="host-int"),
        pytest.param(_blob(client_id="not-a-uuid"), id="client-id"),
        pytest.param(_blob(client_secret="short"), id="secret-short"),
        pytest.param(_blob(client_secret=["x" * 20]), id="secret-list"),
    ],
)
def test_a_malformed_blob_is_internal(blob):
    with pytest.raises(WarehouseError) as err:
        DatabricksSecret.from_blob(blob)
    assert err.value.code is C.INTERNAL
    assert CLIENT_SECRET not in "".join(_surfaces(err.value))


def test_repr_never_shows_the_secret():
    for shown in (repr(secret()), repr(world().adapter)):
        assert CLIENT_SECRET not in shown
    assert repr(secret()) == f"DatabricksSecret(client_id={CLIENT_ID!r})"


# -- building the client from a stored connection ----------------------------


def spec(credential=None, **parameter_changes) -> clients.ConnectionSpec:
    parameters = {
        "workspace_host": HOST,
        "warehouse_id": WAREHOUSE_ID,
        "client_id": CLIENT_ID,
    }
    for key, value in parameter_changes.items():
        if value is _DROP:
            parameters.pop(key)
        else:
            parameters[key] = value
    return clients.ConnectionSpec(
        warehouse_type="databricks",
        parameters=parameters,
        query_timeout_seconds=300,
        max_bytes_per_query=None,
        credential=secret().to_blob() if credential is None else credential,
    )


def test_build_client_makes_the_adapter_from_the_blob():
    client = clients.build_client(spec())
    assert client.warehouse_type == "databricks"
    assert isinstance(client.adapter, DatabricksAdapter)
    assert client.dialect is DATABRICKS_SQL
    assert client.adapter.connection == DatabricksConnection(
        workspace_host=HOST, warehouse_id=WAREHOUSE_ID, query_timeout_seconds=300
    )
    assert client.time_types == frozenset(
        {"TIMESTAMP", "TIMESTAMP_LTZ", "TIMESTAMP_NTZ"}
    )
    assert client.numeric_types == frozenset(
        {"TINYINT", "SMALLINT", "INT", "BIGINT", "FLOAT", "DOUBLE", "DECIMAL"}
    )
    assert client.is_time_type("timestamp") and client.is_time_type("timestamp_ntz")
    assert client.is_numeric_type("decimal(10,2)") and not client.is_numeric_type(
        "string"
    )
    assert CLIENT_SECRET not in repr(spec()) + repr(client)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"workspace_host": OTHER_HOST}, id="host-differs"),
        pytest.param(
            {"client_id": "6f1c2d3e-4a5b-4c6d-8e7f-000000000000"},
            id="client-id-differs",
        ),
        pytest.param({"workspace_host": _DROP}, id="host-absent"),
        pytest.param({"client_id": _DROP}, id="client-id-absent"),
        pytest.param({"workspace_host": HOST.upper()}, id="host-case"),
    ],
)
def test_a_blob_for_another_host_or_client_is_credentials_unavailable(changes):
    with pytest.raises(WarehouseError) as err:
        clients.build_client(spec(**changes))
    assert err.value.code is C.CREDENTIALS_UNAVAILABLE


def test_build_client_refuses_an_unknown_blob_and_a_malformed_one():
    with pytest.raises(WarehouseError) as err:
        clients.build_client(spec(credential=_blob(v=2)))
    assert err.value.code is C.CREDENTIALS_UNAVAILABLE
    with pytest.raises(WarehouseError) as err:
        clients.build_client(spec(credential=b"not json"))
    assert err.value.code is C.INTERNAL
    no_credential = clients.ConnectionSpec(
        warehouse_type="databricks",
        parameters={},
        query_timeout_seconds=300,
        max_bytes_per_query=None,
    )
    with pytest.raises(WarehouseError) as err:
        clients.build_client(no_credential)
    assert err.value.code is C.INTERNAL


def test_the_adapter_refuses_a_secret_saved_for_another_host():
    with pytest.raises(WarehouseError) as err:
        DatabricksAdapter(connection(), secret(host=OTHER_HOST))
    assert err.value.code is C.CREDENTIALS_UNAVAILABLE


def test_databricks_is_a_known_type_and_enabled():
    """A deployment knows the type and may use it: its check against a real
    warehouse passed, so a connection of it is no longer 422
    ``connector_disabled``."""
    assert "databricks" in connectors.KNOWN_CONNECTORS
    assert "databricks" in connectors.ENABLED_CONNECTORS
    assert connectors._NAMES["databricks"] == "Databricks"
    assert "databricks" in WAREHOUSE_TYPES


def test_the_databricks_parameter_fields():
    """The three parameters the client is built from, in the order responses
    show them."""
    assert clients.PARAMETER_FIELDS["databricks"] == (
        "workspace_host",
        "warehouse_id",
        "client_id",
    )


# -- sign-in ----------------------------------------------------------------


def test_the_one_scope_is_sql_read_restricted_query():
    """Pinned before any request is made: there is no other scope to ask for."""
    assert dbx.SCOPE == "sql:restricted-query"
    assert dbx.TOKEN_PATH == "/oidc/v1/token"


def test_the_token_request():
    w = world(submit=[offset()])
    w.adapter.check_connection(w.deadline(30))
    (request,) = w.of_kind("token")
    assert (request.method, request.host, request.path) == (
        "POST",
        HOST,
        "/oidc/v1/token",
    )
    assert request.form() == {
        "grant_type": ["client_credentials"],
        "scope": ["sql:restricted-query"],
    }
    scheme, _, value = request.headers["authorization"].partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(value).decode("ascii") == f"{CLIENT_ID}:{CLIENT_SECRET}"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    (submit,) = w.of_kind("submit")
    assert submit.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"


def test_the_token_is_held_until_300_seconds_before_it_expires():
    w = world(token=[token(expires_in=3600)], submit=[offset()])
    start = w.clock()
    w.adapter.check_connection(w.deadline(30))
    assert len(w.of_kind("token")) == 1
    w.clock.now = start + 3600 - 300 - 1
    w.adapter.check_connection(w.deadline(30))
    assert len(w.of_kind("token")) == 1
    w.clock.now = start + 3600 - 300
    w.adapter.check_connection(w.deadline(30))
    assert len(w.of_kind("token")) == 2
    assert dbx.TOKEN_REFRESH_MARGIN_SECONDS == 300


def test_a_token_lifetime_up_to_a_day_is_held_until_300_seconds_before_it_ends():
    w = world(token=[token(expires_in=86_400)], submit=[offset()])
    start = w.clock()
    w.adapter.check_connection(w.deadline(30))
    w.clock.now = start + 86_400 - 300 - 1
    w.adapter.check_connection(w.deadline(30))
    assert len(w.of_kind("token")) == 1
    assert dbx.MAX_TOKEN_SECONDS == 86_400


@pytest.mark.parametrize(
    "answer, vendor_code",
    [
        (token_refused(400, "invalid_scope"), "invalid_scope"),
        (token_refused(401, "invalid_client"), "invalid_client"),
        ((400, b"<html>" + SENTINEL.encode() + b"</html>"), None),
    ],
)
def test_a_refused_sign_in_is_auth_failed_and_asks_nothing_else(answer, vendor_code):
    w = world(token=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.AUTH_FAILED
    assert err.value.vendor_code == vendor_code
    assert w.kinds() == ["token"]
    for surface in _surfaces(err.value):
        assert SENTINEL not in surface


@pytest.mark.parametrize(
    "answer",
    [
        token(access_token="has space"),
        token(expires_in="3600"),
        token(expires_in=0),
        token(expires_in=-1),
        token(expires_in=True),
        token(expires_in=3600.0),
        token(expires_in=86_401),
        token(expires_in=10**400),
        (200, {"access_token": ACCESS_TOKEN, "token_type": "mac", "expires_in": 60}),
        (200, {"token_type": "Bearer", "expires_in": 60}),
        (200, b"not json"),
        (200, [ACCESS_TOKEN]),
    ],
)
def test_a_token_answer_of_another_shape_is_result_invalid(answer):
    w = world(token=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.RESULT_INVALID
    assert w.kinds() == ["token"]


def test_a_401_from_the_api_drops_the_held_token():
    w = world(submit=[api_error(401, "UNAUTHENTICATED"), offset()])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.AUTH_FAILED
    w.adapter.check_connection(w.deadline(30))
    assert w.kinds() == ["token", "submit", "token", "submit"]


# -- the submit ----------------------------------------------------------------


_BODY_KEYS = {
    "statement",
    "warehouse_id",
    "format",
    "disposition",
    "row_limit",
    "wait_timeout",
    "on_wait_timeout",
    "query_tags",
}


def _common(body):
    assert set(body) == _BODY_KEYS
    assert body["warehouse_id"] == WAREHOUSE_ID
    assert body["format"] == "JSON_ARRAY"
    assert body["disposition"] == "INLINE"
    assert body["row_limit"] == 1000
    assert body["query_tags"] == [{"key": "controlvar", "value": "analysis"}]
    for never in ("catalog", "schema", "parameters", "byte_limit"):
        assert never not in body


def test_a_run_waits_on_the_server_and_is_cancelled_there():
    w = world()
    query = metric_query()
    w.adapter.run_query(query, w.deadline())
    (submit,) = w.of_kind("submit")
    body = submit.json()
    _common(body)
    assert body["statement"] == query.sql
    assert (body["wait_timeout"], body["on_wait_timeout"]) == ("20s", "CANCEL")
    assert w.kinds() == ["token", "submit"]


@pytest.mark.parametrize("wait", [None, True, False, 4, 0, -1, 4.9, 5.0, "20"])
def test_a_submit_body_that_would_not_wait_is_internal(wait):
    """Every statement is waited for: no body without a wait of at least 5 s."""
    adapter = world().adapter
    with pytest.raises(WarehouseError) as err:
        adapter.submit_body("SELECT 1", wait)
    assert err.value.code is C.INTERNAL


@pytest.mark.parametrize(
    "wait, sent", [(5, "5s"), (19, "19s"), (20, "20s"), (60, "20s")]
)
def test_a_submit_body_waits_at_most_20_seconds_and_cancels(wait, sent):
    body = world().adapter.submit_body("SELECT 1", wait)
    _common(body)
    assert (body["wait_timeout"], body["on_wait_timeout"]) == (sent, "CANCEL")


def test_the_connection_test_waits_on_the_server_and_cancels_there():
    w = world(submit=[offset()])
    w.adapter.check_connection(w.deadline(30))
    body = w.of_kind("submit")[0].json()
    _common(body)
    assert body["statement"] == dbx.CONNECTION_TEST_SQL
    assert (body["wait_timeout"], body["on_wait_timeout"]) == ("20s", "CANCEL")


@pytest.mark.parametrize(
    "total, timeout, wait",
    [
        (30, 300, "20s"),
        (60, 300, "20s"),
        (23, 300, "13s"),
        (30, 8, "8s"),
        (15, 300, "5s"),
    ],
)
def test_the_server_wait_is_the_statement_limit_up_to_20_seconds(total, timeout, wait):
    w = World(
        happy(submit=[offset()]), connection=connection(query_timeout_seconds=timeout)
    )
    w.adapter.check_connection(w.deadline(total))
    assert w.of_kind("submit")[0].json()["wait_timeout"] == wait


@pytest.mark.parametrize("total", [14.99, 10, 5, 1])
def test_with_under_5_seconds_to_run_nothing_is_sent(total):
    w = world()
    for call in (
        lambda d: w.adapter.run_query(metric_query(), d),
        w.adapter.check_connection,
        lambda d: w.adapter.table_columns(("main", "analytics", "orders"), d),
    ):
        with pytest.raises(WarehouseError) as err:
            call(w.deadline(total))
        assert err.value.code is C.TIME_LIMIT
    assert w.fake.requests == [] and w.fake.connects == []


def test_with_under_5_seconds_left_after_signing_in_the_statement_is_not_sent():
    w = World(happy(), seconds_per_request=1.5)
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline(16))
    assert err.value.code is C.TIME_LIMIT
    assert w.kinds() == ["token"]


@pytest.mark.parametrize(
    "answer",
    [
        api_error(500, "INTERNAL_ERROR"),
        api_error(429, "TOO_MANY_REQUESTS"),
        api_error(503, "TEMPORARILY_UNAVAILABLE"),
        (200, b"not json"),
    ],
)
def test_a_submit_is_never_sent_twice(answer):
    w = world(submit=[answer, pending()])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code in (C.UNRECOGNISED_WAREHOUSE_ERROR, C.RESULT_INVALID)
    assert w.kinds() == ["token", "submit"]


def test_a_submit_answered_after_the_limit_is_not_sent_again():
    """A late answer that is still PENDING is the end: nothing follows it."""
    w = World(happy(), seconds_per_request=0.0)
    script = happy(submit=[pending()])

    def slow(request):
        if Script.key(request) == "submit":
            w.clock.advance(1000.0)
        return script(request)

    w.fake.handler = slow
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline(60))
    assert err.value.code is C.RESULT_INVALID
    assert w.kinds() == ["token", "submit"]


# -- the statement id ---------------------------------------------------------


_BAD_IDS = [
    pytest.param("../../../2.0/jobs/run-now", id="dot-segments"),
    pytest.param("a/b", id="slash"),
    pytest.param("a.b", id="dot"),
    pytest.param("a?b=1", id="query"),
    pytest.param("a#b", id="fragment"),
    pytest.param("a%2Fb", id="percent"),
    pytest.param("a b", id="space"),
    pytest.param(STATEMENT_ID + "\n", id="newline"),
    pytest.param("", id="empty"),
    pytest.param("a" * 129, id="too-long"),
    pytest.param(None, id="none"),
    pytest.param(12, id="int"),
    pytest.param(True, id="bool"),
    pytest.param(["x"], id="list"),
]


@pytest.mark.parametrize("finished", [False, True], ids=["pending", "finished"])
@pytest.mark.parametrize("bad", _BAD_IDS)
def test_a_statement_id_that_is_not_plain_is_refused_before_it_is_used(
    bad, finished, caplog
):
    caplog.set_level(logging.DEBUG)
    answer = succeeded(["variant", "n"], [["a", "1"]])[1] if finished else pending()[1]
    answer["statement_id"] = bad
    w = world(submit=[(200, answer)])
    outcome = None
    shown = ""
    try:
        outcome = w.adapter.run_query(metric_query(), w.deadline()).statement_handle
    except WarehouseError as exc:
        outcome = exc.code
        shown = "".join(_surfaces(exc))
    # Nothing handed back as the statement's handle, nothing logged, and
    # nothing more sent (the fixture also fails any other request).  Every
    # place is checked before the test fails, so a failure names them all.
    seen = []
    if outcome is not C.RESULT_INVALID:
        seen.append(("outcome", outcome))
    if [r for r in caplog.records if hasattr(r, "statement_id")]:
        seen.append(("logged", True))
    if isinstance(bad, str) and bad and (bad in caplog.text or bad in shown):
        seen.append(("shown", True))
    if w.kinds() != ["token", "submit"]:
        seen.append(("requests", w.kinds()))
    assert seen == []


@pytest.mark.parametrize("good", [STATEMENT_ID, "A" * 128, "0", "-"])
def test_a_plain_statement_id_is_the_statement_handle(good):
    answer = succeeded(["variant", "n"], [["a", "1"]])[1]
    answer["statement_id"] = good
    w = world(submit=[(200, answer)])
    result = w.adapter.run_query(metric_query(), w.deadline())
    assert result.statement_handle == good


@pytest.mark.parametrize("stage", ["token", "submit"])
def test_an_answer_nested_too_deep_to_read_is_result_invalid(stage):
    w = world(**{stage: [(200, b"[" * 200_000 + b"]" * 200_000)]})
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is C.RESULT_INVALID
    assert w.kinds() == {"token": ["token"], "submit": ["token", "submit"]}[stage]


def test_a_url_in_an_answer_is_never_used():
    status, body = succeeded(["variant", "n"], [["a", "1"]])
    body["status"]["url"] = f"https://{OTHER_HOST}/api/2.0/sql/statements/x"
    w = world(submit=[(status, body)])
    result = w.adapter.run_query(metric_query(), w.deadline())
    assert result.statement_handle == STATEMENT_ID
    assert [(r.host, r.path) for r in w.fake.requests] == [
        (HOST, "/oidc/v1/token"),
        (HOST, "/api/2.0/sql/statements"),
    ]


def test_each_submit_logs_its_statement_id_and_sha256_and_nothing_else(caplog):
    caplog.set_level(logging.DEBUG)
    w = world()
    query = metric_query()
    w.adapter.run_query(query, w.deadline())
    records = [r for r in caplog.records if r.name == LOGGER]
    assert len(records) == 1
    (record,) = records
    assert record.levelno == logging.INFO
    assert record.getMessage() == "databricks statement submitted"
    assert record.statement_id == STATEMENT_ID
    assert record.statement_sha256 == query.sha256
    assert statements_json([query])[0]["sha256"] == record.statement_sha256
    assert query.sql not in caplog.text


# -- the server's wait: one submit, its own answer, nothing more ----------------


def test_a_run_returns_the_rows_of_the_submits_own_answer():
    w = world(submit=[succeeded(["variant", "n"], [["a", "10"], ["b", None]])])
    result = w.adapter.run_query(metric_query(), w.deadline())
    assert result.rows == ({"variant": "a", "n": "10"}, {"variant": "b", "n": None})
    assert result.statement_handle == STATEMENT_ID
    assert result.warehouse == WAREHOUSE_ID
    assert [(r.method, r.host, r.path) for r in w.fake.requests] == [
        ("POST", HOST, "/oidc/v1/token"),
        ("POST", HOST, "/api/2.0/sql/statements"),
    ]


@pytest.mark.parametrize(
    "total, timeout, wait",
    [(60, 300, "20s"), (600, 12, "12s"), (23, 300, "13s"), (15, 300, "5s")],
)
def test_a_runs_wait_is_its_limit_up_to_20_seconds(total, timeout, wait):
    """min(query limit, what is left less 10 s), and never above 20 s."""
    w = World(happy(), connection=connection(query_timeout_seconds=timeout))
    w.adapter.run_query(metric_query(), w.deadline(total))
    body = w.of_kind("submit")[0].json()
    assert (body["wait_timeout"], body["on_wait_timeout"]) == (wait, "CANCEL")


_OPERATIONS = {
    "run_query": lambda a, d: a.run_query(metric_query(), d),
    "check_connection": lambda a, d: a.check_connection(d),
    "table_columns": lambda a, d: a.table_columns(("main", "analytics", "orders"), d),
}
_FINAL_ANSWERS = {
    "run_query": succeeded(["variant", "n"], [["a", "10"], ["b", "12"]]),
    "check_connection": offset(),
    "table_columns": described(ORDERS_COLUMNS),
}


class RestrictedQuery:
    """What a ``sql:restricted-query`` token gets: a statement's status and a
    cancel are refused 403 (as a real workspace refused both); a submit that
    is answered at once gets PENDING, and a waited submit gets ``final``."""

    def __init__(self, final):
        self.final = final
        self.seen = []

    def __call__(self, request):
        submit = (request.method, request.path) == ("POST", dbx.STATEMENTS_PATH)
        if (request.method, request.path) == ("POST", dbx.TOKEN_PATH):
            kind, answer = "token", token()
        elif submit and dbx_fake.waited_submit(request):
            kind, answer = "submit", self.final
        elif submit:
            kind, answer = "submit at once", pending()
        elif (request.method, request.path) == ("GET", STATEMENT_PATH):
            kind, answer = "status", api_error(403, "PERMISSION_DENIED")
        elif (request.method, request.path) == ("POST", CANCEL_PATH):
            kind, answer = "cancel", api_error(403, "PERMISSION_DENIED")
        else:
            kind, answer = "other", (599, {"error_code": "NOT_A_KNOWN_REQUEST"})
        self.seen.append(kind)
        return answer


@pytest.mark.regression
@pytest.mark.parametrize("operation", sorted(_OPERATIONS))
def test_with_status_and_cancel_refused_every_operation_completes(operation):
    """A token that may not read a statement's status or cancel it still runs
    every operation: one waited submit, whose own answer is read."""
    handler = RestrictedQuery(_FINAL_ANSWERS[operation])
    w = World(handler)
    _OPERATIONS[operation](w.adapter, w.deadline())
    assert handler.seen == ["token", "submit"]
    body = w.fake.requests[-1].json()
    assert (body["wait_timeout"], body["on_wait_timeout"]) == ("20s", "CANCEL")


@pytest.mark.regression
@pytest.mark.parametrize("state", ["PENDING", "RUNNING"])
@pytest.mark.parametrize("operation", sorted(_OPERATIONS))
def test_still_running_after_the_wait_is_result_invalid_and_nothing_more_is_sent(
    operation, state
):
    """Undocumented under CANCEL, so never ``time_limit``: no stop was seen."""
    handler = RestrictedQuery(pending(state))
    w = World(handler)
    with pytest.raises(WarehouseError) as err:
        _OPERATIONS[operation](w.adapter, w.deadline())
    assert (err.value.code, err.value.http_status) == (C.RESULT_INVALID, None)
    assert handler.seen == ["token", "submit"]


@pytest.mark.regression
@pytest.mark.parametrize("operation", sorted(_OPERATIONS))
def test_canceled_at_the_wait_is_time_limit_for_every_operation(operation):
    handler = RestrictedQuery((200, statement("CANCELED")))
    w = World(handler)
    with pytest.raises(WarehouseError) as err:
        _OPERATIONS[operation](w.adapter, w.deadline())
    assert (err.value.code, err.value.http_status) == (C.TIME_LIMIT, None)
    assert handler.seen == ["token", "submit"]


@pytest.mark.parametrize("total", [15, 25, 30, 60, 600], ids=lambda t: f"{t}s-to-run")
def test_the_socket_read_outlasts_the_servers_wait_by_10_seconds(monkeypatch, total):
    """The server's answer comes inside our own read: the read's limit less the
    wait is exactly the 10 s margin, so the server's cancel always comes first."""
    reads = []
    real_read = google_fake._Stream.read

    def read(stream, max_bytes, timeout=None):
        first = stream._answer is None
        data = real_read(stream, max_bytes, timeout)
        if first:
            reads.append((Script.key(stream._fake.requests[-1]), timeout))
        return data

    monkeypatch.setattr(google_fake._Stream, "read", read)
    w = world()
    w.adapter.run_query(metric_query(), w.deadline(total))
    (submit,) = w.of_kind("submit")
    wait = int(submit.json()["wait_timeout"][:-1])
    (read_limit,) = [limit for kind, limit in reads if kind == "submit"]
    assert read_limit - wait == dbx.LIMIT_MARGIN_SECONDS == 10
    assert dbx.WAIT_SECONDS == 20


@pytest.mark.parametrize(
    "answer, code",
    [
        (api_error(500, "INTERNAL_ERROR"), C.UNRECOGNISED_WAREHOUSE_ERROR),
        ((200, b"not json"), C.RESULT_INVALID),
        (pending("QUEUED"), C.RESULT_INVALID),
        ((200, statement("RUNNING", status="RUNNING")), C.RESULT_INVALID),
    ],
)
def test_an_answer_that_does_not_say_how_it_ended_sends_nothing_more(answer, code):
    w = world(submit=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is code
    assert w.kinds() == ["token", "submit"]


# -- states ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer, code",
    [
        (failed("42501"), C.PERMISSION_DENIED),
        ((200, statement("CANCELED")), C.TIME_LIMIT),
        ((200, statement("CLOSED")), C.RESULT_INVALID),
        (
            (
                200,
                statement(
                    "CLOSED", manifest={"format": "JSON_ARRAY", "total_row_count": 0}
                ),
            ),
            C.RESULT_INVALID,
        ),
    ],
)
def test_each_end_state_is_mapped_and_nothing_more_is_sent(answer, code):
    w = world(submit=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is code
    assert w.kinds() == ["token", "submit"]


@pytest.mark.parametrize("state", ["", "succeeded", "UNKNOWN", "CANCELLED", None, 1])
def test_an_unknown_state_is_result_invalid(state):
    w = world(
        submit=[(200, {"statement_id": STATEMENT_ID, "status": {"state": state}})]
    )
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is C.RESULT_INVALID


@pytest.mark.parametrize("operation", sorted(_OPERATIONS))
def test_canceled_is_time_limit_for_every_operation(operation):
    w = world(submit=[(200, statement("CANCELED"))])
    with pytest.raises(WarehouseError) as err:
        _OPERATIONS[operation](w.adapter, w.deadline(30))
    assert err.value.code is C.TIME_LIMIT
    assert w.kinds() == ["token", "submit"]


# -- results ----------------------------------------------------------------


def _ok(columns=("variant", "n"), rows=(("a", "1"), ("b", "2"))):
    return succeeded(list(columns), [list(r) for r in rows])[1]


def _run_with(body):
    w = world(submit=[(200, body)])
    return w, w.adapter.run_query(metric_query(), w.deadline())


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda b: b["manifest"].update(truncated=True), id="truncated"),
        pytest.param(
            lambda b: b["manifest"].update(truncated="true"), id="truncated-text"
        ),
        pytest.param(
            lambda b: b["manifest"].update(truncated=None), id="truncated-null"
        ),
        pytest.param(lambda b: b["manifest"].update(format="ARROW_STREAM"), id="arrow"),
        pytest.param(lambda b: b["manifest"].update(format="CSV"), id="csv"),
        pytest.param(lambda b: b["manifest"].pop("format"), id="no-format"),
        pytest.param(lambda b: b.pop("manifest"), id="no-manifest"),
        pytest.param(
            lambda b: b["manifest"].update(total_chunk_count=2), id="two-chunks"
        ),
        pytest.param(
            lambda b: b["manifest"].pop("total_chunk_count"), id="no-chunk-count"
        ),
        pytest.param(
            lambda b: b["manifest"].update(chunks=[{}, {}]), id="two-chunks-listed"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=3), id="count-above"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=1), id="count-below"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count="2"), id="count-text"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=True), id="count-bool"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=1001), id="count-over-limit"
        ),
        pytest.param(lambda b: b["manifest"].pop("total_row_count"), id="no-count"),
        pytest.param(lambda b: b["result"].update(row_count=3), id="chunk-count"),
        pytest.param(lambda b: b["result"].update(chunk_index=1), id="chunk-index"),
        pytest.param(lambda b: b["result"].update(row_offset=2), id="row-offset"),
        pytest.param(lambda b: b["result"].update(next_chunk_index=1), id="next-chunk"),
        pytest.param(
            lambda b: b["result"].update(
                next_chunk_internal_link=f"{STATEMENT_PATH}/result/chunks/1"
            ),
            id="next-chunk-link",
        ),
        pytest.param(
            lambda b: b["result"].update(
                external_links=[{"external_link": "https://example.com/chunk"}]
            ),
            id="external-links",
        ),
        pytest.param(lambda b: b.update(external_links=[]), id="external-links-top"),
        pytest.param(
            lambda b: b["manifest"]["chunks"][0].update(
                next_chunk_internal_link=f"{STATEMENT_PATH}/result/chunks/1"
            ),
            id="manifest-chunk-link",
        ),
        pytest.param(
            lambda b: b["manifest"]["chunks"][0].update(next_chunk_index=1),
            id="manifest-chunk-next-index",
        ),
        pytest.param(
            lambda b: b["manifest"].update(
                next_chunk_internal_link=f"{STATEMENT_PATH}/result/chunks/1"
            ),
            id="manifest-link",
        ),
        pytest.param(
            lambda b: b["manifest"].update(chunks=[1]), id="manifest-chunk-int"
        ),
        pytest.param(lambda b: b.update(result=[]), id="result-list"),
        pytest.param(lambda b: b["result"].pop("data_array"), id="no-data"),
        pytest.param(lambda b: b["result"]["data_array"][0].append("x"), id="row-wide"),
        pytest.param(lambda b: b["result"]["data_array"][0].pop(), id="row-narrow"),
        pytest.param(
            lambda b: b["result"]["data_array"].__setitem__(0, "a,1"), id="row-text"
        ),
        pytest.param(
            lambda b: b["result"]["data_array"][0].__setitem__(1, 1), id="cell-int"
        ),
        pytest.param(
            lambda b: b["result"]["data_array"][0].__setitem__(1, 1.5), id="cell-float"
        ),
        pytest.param(
            lambda b: b["result"]["data_array"][0].__setitem__(1, True), id="cell-bool"
        ),
        pytest.param(
            lambda b: b["result"]["data_array"][0].__setitem__(1, {}), id="cell-object"
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"]["columns"][1].update(name="VARIANT"),
            id="names-differ-in-case",
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"]["columns"][1].update(name="n-1"),
            id="name-hyphen",
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"]["columns"][1].update(name="1n"),
            id="name-digit",
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"]["columns"][1].pop("name"),
            id="name-missing",
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"].update(column_count=3), id="column-count"
        ),
        pytest.param(
            lambda b: b["manifest"]["schema"].update(columns=[]), id="no-columns"
        ),
    ],
)
def test_a_result_that_is_not_one_complete_chunk_is_refused(mutate):
    body = _ok()
    mutate(body)
    with pytest.raises(WarehouseError) as err:
        _run_with(body)
    assert err.value.code is C.RESULT_INVALID


def test_a_link_in_an_answer_is_never_followed():
    body = _ok()
    body["result"]["external_links"] = [
        {
            "external_link": f"https://{HOST}/api/2.0/sql/statements/{STATEMENT_ID}/result/chunks/1"
        }
    ]
    body["result"]["next_chunk_internal_link"] = f"{STATEMENT_PATH}/result/chunks/1"
    w = world(submit=[(200, body)])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is C.RESULT_INVALID
    assert w.kinds() == ["token", "submit"]


def test_a_result_without_truncated_or_chunk_details_is_read():
    body = _ok()
    body["manifest"].pop("truncated")
    body["manifest"].pop("chunks")
    body["manifest"]["schema"].pop("column_count")
    for name in ("chunk_index", "row_offset", "row_count"):
        body["result"].pop(name)
    _, result = _run_with(body)
    assert result.rows == ({"variant": "a", "n": "1"}, {"variant": "b", "n": "2"})


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda b: None, id="no-result"),
        pytest.param(lambda b: b.update(result={}), id="empty-result"),
        pytest.param(lambda b: b.update(result=None), id="null-result"),
        pytest.param(lambda b: b.update(result={"data_array": []}), id="empty-data"),
        pytest.param(
            lambda b: b["manifest"].pop("total_chunk_count"), id="no-chunk-count"
        ),
        pytest.param(lambda b: b["manifest"].pop("schema"), id="no-schema"),
    ],
)
def test_an_answer_with_no_rows_is_read_as_empty(mutate):
    """Every statement groups by variant, so an empty window has no rows."""
    body = succeeded(["variant", "n"], [])[1]
    mutate(body)
    _, result = _run_with(body)
    assert result.rows == ()


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda b: b["manifest"].pop("total_row_count"), id="no-count"),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=None), id="null-count"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=2), id="count-and-no-chunk"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_row_count=2, total_chunk_count=1),
            id="count-one-chunk-and-no-data",
        ),
        pytest.param(lambda b: b["manifest"].update(truncated=True), id="truncated"),
        pytest.param(
            lambda b: b.update(result={"data_array": [["a", "1"]]}), id="data"
        ),
        pytest.param(lambda b: b.update(result={"next_chunk_index": 0}), id="link"),
        pytest.param(
            lambda b: b.update(result={"external_links": []}), id="external-links"
        ),
        pytest.param(
            lambda b: b["manifest"].update(total_chunk_count=2), id="two-chunks"
        ),
        pytest.param(lambda b: b["manifest"].update(format="CSV"), id="csv"),
    ],
)
def test_an_answer_with_no_rows_must_say_so_and_carry_nothing(mutate):
    body = succeeded(["variant", "n"], [])[1]
    mutate(body)
    with pytest.raises(WarehouseError) as err:
        _run_with(body)
    assert err.value.code is C.RESULT_INVALID


# -- errors -----------------------------------------------------------------


@pytest.mark.parametrize(
    "sql_state, code",
    [
        ("42501", C.PERMISSION_DENIED),
        ("42P01", C.OBJECT_NOT_FOUND),
        ("42703", C.OBJECT_NOT_FOUND),
        ("42704", C.OBJECT_NOT_FOUND),
        ("57014", C.CANCELLED),
        ("57KD0", C.TIME_LIMIT),
        ("42KD1", C.NOT_A_SELECT),
        ("XX000", C.UNRECOGNISED_WAREHOUSE_ERROR),
        ("42000", C.UNRECOGNISED_WAREHOUSE_ERROR),
        (None, C.UNRECOGNISED_WAREHOUSE_ERROR),
    ],
)
def test_a_failed_statement_maps_by_sql_state_without_its_text(sql_state, code, caplog):
    caplog.set_level(logging.DEBUG)
    w = world(submit=[failed(sql_state, "TABLE_OR_VIEW_NOT_FOUND")])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is code
    assert err.value.vendor_code == "TABLE_OR_VIEW_NOT_FOUND"
    for surface in (*_surfaces(err.value), caplog.text):
        assert SENTINEL not in surface
    assert w.kinds() == ["token", "submit"]


def test_the_sql_state_table_is_exactly_this():
    assert dict(dbx.SQLSTATE_CODES) == {
        "42501": C.PERMISSION_DENIED,
        "42P01": C.OBJECT_NOT_FOUND,
        "42703": C.OBJECT_NOT_FOUND,
        "42704": C.OBJECT_NOT_FOUND,
        "57014": C.CANCELLED,
        "57KD0": C.TIME_LIMIT,
        "42KD1": C.NOT_A_SELECT,
    }


@pytest.mark.parametrize(
    "answer, code",
    [
        (api_error(403, "PERMISSION_DENIED"), C.PERMISSION_DENIED),
        (api_error(404, "RESOURCE_DOES_NOT_EXIST"), C.PERMISSION_DENIED),
        (api_error(401, "UNAUTHENTICATED"), C.AUTH_FAILED),
        (api_error(400, "INVALID_PARAMETER_VALUE"), C.UNRECOGNISED_WAREHOUSE_ERROR),
        (api_error(504, "DEADLINE_EXCEEDED"), C.TIME_LIMIT),
        (
            (500, b"<html>" + SENTINEL.encode() + b"</html>"),
            C.UNRECOGNISED_WAREHOUSE_ERROR,
        ),
    ],
)
def test_a_refused_submit_maps_by_status(answer, code, caplog):
    caplog.set_level(logging.DEBUG)
    w = world(submit=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is code
    assert w.kinds() == ["token", "submit"]
    for surface in (*_surfaces(err.value), caplog.text):
        assert SENTINEL not in surface


# -- the connection test --------------------------------------------------------


def test_the_connection_test_reads_the_session_offset_and_no_table():
    assert dbx.CONNECTION_TEST_SQL == (
        "SELECT CASE WHEN current_timezone() IN ('UTC','Etc/UTC','Z','+00:00')"
        " THEN '+00:00' ELSE current_timezone() END AS session_offset"
    )
    assert dbx.CONNECTION_TEST_SQL == (
        "SELECT " + DATABRICKS_SQL.session_offset + " AS session_offset"
    )
    assert " FROM " not in dbx.CONNECTION_TEST_SQL.upper()
    w = world(submit=[offset("+00:00")])
    check = w.adapter.check_connection(w.deadline(30))
    assert (check.session_offset, check.warehouse) == ("+00:00", WAREHOUSE_ID)
    assert w.kinds() == ["token", "submit"]


@pytest.mark.parametrize(
    "value", ["Z", "UTC", "Etc/UTC", "America/New_York", "+01:00", "-00:00", "", None]
)
def test_a_connection_test_offset_other_than_plus_zero_is_timezone_not_utc(value):
    w = world(submit=[offset(value)])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.TIMEZONE_NOT_UTC


@pytest.mark.parametrize(
    "answer",
    [
        succeeded(["session_offset"], [["+00:00"], ["+00:00"]]),
        succeeded(["session_offset"], []),
        succeeded(["session_offset", "x"], [["+00:00", "1"]]),
        succeeded(["offset"], [["+00:00"]]),
    ],
)
def test_a_connection_test_of_another_shape_is_result_invalid(answer):
    w = world(submit=[answer])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.RESULT_INVALID


def test_a_connection_test_answered_pending_is_result_invalid():
    w = world(submit=[pending()])
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.RESULT_INVALID
    assert w.kinds() == ["token", "submit"]


# -- run_query ------------------------------------------------------------------


def test_only_generated_databricks_statements_run():
    w = world()
    other = BuiltQuery(kind="metric", dialect="bigquery", sql="SELECT 1")
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(other, w.deadline())
    assert err.value.code is C.INTERNAL
    with pytest.raises(WarehouseError):
        w.adapter.run_query("SELECT 1", w.deadline())  # type: ignore[arg-type]
    assert w.fake.requests == []
    assert BIGQUERY_SQL.name == "bigquery"


def test_the_diagnostics_statement_is_sent_as_built():
    query = build_diagnostics_query(DATABRICKS_SQL, ASSIGNMENT, "checkout-test", WINDOW)
    w = world()
    w.adapter.run_query(query, w.deadline())
    assert w.of_kind("submit")[0].json()["statement"] == query.sql


# -- column listing ---------------------------------------------------------------


def test_table_columns_describes_the_rendered_table():
    w = world(submit=[described(ORDERS_COLUMNS)])
    columns = w.adapter.table_columns(("main", "analytics", "orders"), w.deadline(30))
    assert columns == (
        ("user_id", "STRING"),
        ("event_at", "TIMESTAMP_LTZ"),
        ("amount", "DECIMAL"),
    )
    body = w.of_kind("submit")[0].json()
    assert body["statement"] == (
        "DESCRIBE TABLE EXTENDED `main`.`analytics`.`orders` AS JSON"
    )
    assert (body["wait_timeout"], body["on_wait_timeout"]) == ("20s", "CANCEL")
    _common(body)


def test_table_columns_accepts_a_hyphenated_name_and_a_bare_type_name():
    w = world(submit=[described([("ts", "timestamp_ntz"), ("v", {"name": "double"})])])
    columns = w.adapter.table_columns(("main-prod", "a_b", "t-1"), w.deadline(30))
    assert columns == (("ts", "TIMESTAMP_NTZ"), ("v", "DOUBLE"))
    assert w.of_kind("submit")[0].json()["statement"] == (
        "DESCRIBE TABLE EXTENDED `main-prod`.`a_b`.`t-1` AS JSON"
    )


_REFUSED_TABLES = [
    ("system", "access", "audit"),
    ("SYSTEM", "access", "audit"),
    ("hive_metastore", "default", "orders"),
    ("Hive_Metastore", "default", "orders"),
    ("samples", "tpch", "orders"),
    ("spark_catalog", "default", "orders"),
    ("Spark_Catalog", "default", "orders"),
    ("__databricks_internal", "x", "y"),
    ("__DATABRICKS_INTERNAL", "x", "y"),
    ("main", "analytics"),
    ("main", "analytics", "orders", "extra"),
    ("main", "analytics", "ord`ers"),
    ("main", "analytics", 'ord"ers'),
    ("main", "analytics", "orders$"),
    ("main", "${x}", "orders"),
    ("main", "analytics", "orders\n"),
    ("main", "analytics", "ord ers"),
    ("main--", "analytics", "orders"),
    ("main", "a--b", "orders"),
    ("-main", "analytics", "orders"),
    ("main", "analytics", "a.b"),
    ("main", "analytics", "a/b"),
    ("main", "analytics", "a:b"),
    ("main", "analytics", "orders;"),
    ("main", "analytics", ""),
    ("main", "analytics", None),
]


@pytest.mark.parametrize("table", _REFUSED_TABLES)
def test_a_name_the_rules_refuse_is_never_sent(table):
    """No request at all -- not even the sign-in -- for a refused name."""
    w = world(submit=[described(ORDERS_COLUMNS)])
    with pytest.raises(WarehouseQueryRefused) as err:
        w.adapter.table_columns(table, w.deadline(30))
    assert err.value.code == "invalid_identifier"
    assert w.fake.requests == [] and w.fake.connects == []


@pytest.mark.parametrize(
    "metadata",
    [
        "not json",
        json.dumps({"columns": []}),
        json.dumps({"columns": "user_id"}),
        json.dumps({"table_name": "orders"}),
        json.dumps({"columns": [{"name": "user id", "type": {"name": "string"}}]}),
        json.dumps(
            {"columns": [{"name": "user_id", "type": {"name": "map<string,int>"}}]}
        ),
        json.dumps({"columns": [{"name": "user_id", "type": {}}]}),
        json.dumps({"columns": [{"name": "user_id"}]}),
        json.dumps([1]),
        None,
    ],
)
def test_a_description_of_another_shape_is_result_invalid(metadata):
    w = world(submit=[succeeded(["json_metadata"], [[metadata]])])
    with pytest.raises(WarehouseError) as err:
        w.adapter.table_columns(("main", "analytics", "orders"), w.deadline(30))
    assert err.value.code is C.RESULT_INVALID


# -- where requests go ------------------------------------------------------------


def test_every_request_is_to_the_workspace_host_on_443_at_a_checked_address():
    w = world()
    w.adapter.run_query(metric_query(), w.deadline(60))
    assert {r.host for r in w.fake.requests} == {HOST}
    assert set(w.fake.connects) == {(dbx_fake.PUBLIC_ADDRESS, 443)}
    assert set(w.fake.tls_hostnames) == {HOST}
    assert w.kinds() == ["token", "submit"]


@pytest.mark.parametrize(
    "url",
    [
        f"https://{OTHER_HOST}/api/2.0/sql/statements",
        "https://oauth2.googleapis.com/token",
        "https://bigquery.googleapis.com/bigquery/v2/projects",
        "https://accounts.cloud.databricks.com/oidc/accounts/x/v1/token",
        f"http://{HOST}/api/2.0/sql/statements",
        f"https://{HOST}:8443/api/2.0/sql/statements",
        f"https://user:pw@{HOST}/api/2.0/sql/statements",
        f"https://user@{HOST}/api/2.0/sql/statements",
        f"https://{HOST}./api/2.0/sql/statements",
        f"https://{HOST}.example.com/api/2.0/sql/statements",
        "https://93.184.216.34/api/2.0/sql/statements",
    ],
)
def test_the_adapters_transport_admits_only_its_own_host(url):
    w = world()
    with w.adapter._client(w.deadline(30)) as client:
        assert isinstance(client.transport, GuardedTransport)
        assert isinstance(client.transport.network_backend, GuardedBackend)
        with pytest.raises(WarehouseError) as err:
            client.request("GET", url)
    assert err.value.code is C.DESTINATION_NOT_ALLOWED
    assert w.fake.connects == [] and w.fake.requests == []


@pytest.mark.parametrize(
    "addresses",
    [
        [("169.254.169.254", 443)],
        [("93.184.216.34", 443), ("169.254.169.254", 443)],
        [("10.0.0.7", 443)],
        [("::ffff:169.254.169.254", 443)],
        [("127.0.0.1", 443)],
    ],
    ids=["metadata", "public-and-metadata", "private", "mapped-metadata", "loopback"],
)
def test_a_workspace_name_resolving_to_a_private_address_is_never_connected(addresses):
    w = World(happy(submit=[offset()]), resolver=lambda host, port: list(addresses))
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.DESTINATION_NOT_ALLOWED
    assert w.fake.connects == [] and w.fake.requests == []


def test_a_redirect_is_refused_and_not_followed():
    script = happy()

    def handler(request):
        if Script.key(request) == "token":
            return 302, b""
        return script(request)

    w = World(handler)
    with pytest.raises(WarehouseError) as err:
        w.adapter.check_connection(w.deadline(30))
    assert err.value.code is C.REDIRECT_REFUSED
    assert w.kinds() == ["token"]


# -- what never reaches a log record or an error ------------------------------


def test_no_credential_reaches_a_log_record_an_error_or_the_statements(caplog):
    """At DEBUG on the root logger, with httpx and httpcore tracing on."""
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG, logger="httpcore")
    w = world(submit=[(200, statement("CANCELED"))])
    query = metric_query()
    with pytest.raises(WarehouseError) as timed_out:
        w.adapter.run_query(query, w.deadline(60))
    refused = world(token=[token_refused(401, "invalid_client")])
    with pytest.raises(WarehouseError) as signed_out:
        refused.adapter.check_connection(refused.deadline(30))
    basic = w.of_kind("token")[0].headers["authorization"].split(" ", 1)[1]
    text = caplog.text + "".join(str(r.__dict__) for r in caplog.records)
    assert any(r.name.split(".")[0] in ("httpx", "httpcore") for r in caplog.records)
    shown = (
        text
        + repr(w.adapter)
        + repr(spec())
        + "".join(_surfaces(timed_out.value))
        + "".join(_surfaces(signed_out.value))
        + json.dumps(statements_json([query]))
    )
    for value in (CLIENT_SECRET, basic, ACCESS_TOKEN):
        assert value not in shown


# -- no path to a status read or a cancel ---------------------------------------

#: The live check, which sends through the same adapter.
LIVE_FILE = selection.LIVE_DIRECTORY / "test_databricks_live.py"
#: The only paths a request may name: the sign-in and the submit.
_ALLOWED_PATHS = {"TOKEN_PATH", "STATEMENTS_PATH"}
#: Ways round ``.request(``: the client's own HTTP client and transport.
_BYPASSES = {"http", "transport", "stream", "send", "handle_request"}
#: The steps that read a status or sent a cancel.
_GONE = {
    "_poll",
    "_wait",
    "_cancel",
    "_statement_path",
    "_send_cancel",
    "_final_state",
    "_cancel_at_once",
}


def _named_path(node) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _ALLOWED_PATHS
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "databricks"
        and node.attr in _ALLOWED_PATHS
    )


def _argument(call: ast.Call, index: int, name: str):
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == name), None)


def request_problems(source: str):
    """Each way ``source`` could send anything but a sign-in or a submit.

    An allow-list: every ``.request(`` names the literal ``"POST"`` and the URL
    ``_url(TOKEN_PATH)`` or ``_url(STATEMENTS_PATH)``, and ``.request`` is
    named nowhere else, so an alias (``send = client.request``) is refused;
    nothing reaches the client's own HTTP client or transport; no step that
    polled or cancelled is defined or called.  A name built at run time
    (``getattr`` with a string) is not seen.
    """
    problems = []
    tree = ast.parse(source)
    called = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "request"
    }
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "request"
            and id(node) not in called
        ):
            problems.append(f"{line}: .request named other than in a call")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "request"
        ):
            method = _argument(node, 0, "method")
            url = _argument(node, 1, "url")
            if not (isinstance(method, ast.Constant) and method.value == "POST"):
                problems.append(
                    f"{line}: a request whose method is not the literal POST"
                )
            if not (
                isinstance(url, ast.Call)
                and isinstance(url.func, ast.Attribute)
                and url.func.attr == "_url"
                and len(url.args) == 1
                and not url.keywords
                and _named_path(url.args[0])
            ):
                problems.append(f"{line}: a request to another URL")
        if isinstance(node, ast.Attribute) and node.attr in _BYPASSES:
            problems.append(f"{line}: .{node.attr}")
        name = getattr(node, "name", None) or getattr(node, "id", None)
        if isinstance(node, ast.Attribute):
            name = node.attr
        if name in _GONE:
            problems.append(f"{line}: {name}")
    return problems


def _strings(source: str):
    return [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_no_path_can_send_a_status_read_or_a_cancel():
    """The connector and the live check send nothing but the sign-in and the
    submit; nothing in the connector names a cancel, docstrings included."""
    connector = Path(dbx.__file__).read_text(encoding="utf-8")
    assert request_problems(connector) == []
    assert request_problems(LIVE_FILE.read_text(encoding="utf-8")) == []
    assert [s for s in _strings(connector) if "/cancel" in s] == []
    for name in ("_poll", "_wait", "_cancel", "_statement_path"):
        assert not hasattr(DatabricksAdapter, name), name
    for name in ("POLL_PAUSES_SECONDS", "CANCEL_SECONDS", "STILL_RUNNING_STATUSES"):
        assert not hasattr(dbx, name), name


@pytest.mark.parametrize(
    "planted",
    [
        pytest.param(
            'method = "GET"\nclient.request(method, self._url(STATEMENTS_PATH))',
            id="method-in-a-variable",
        ),
        pytest.param(
            'url = self._url(STATEMENTS_PATH + "/" + statement_id + "/cancel")\n'
            'client.request("POST", url)',
            id="cancel-url-in-a-variable",
        ),
        pytest.param(
            'def _read_state(client, url):\n    return client.request("GET", url)',
            id="get-through-a-helper",
        ),
        pytest.param(
            'client.request("POST", self._url(STATEMENTS_PATH + "/x"))',
            id="statement-path",
        ),
        pytest.param("client.http.get(url)", id="around-request"),
        pytest.param("adapter._poll(client, token, statement_id)", id="a-poll"),
        pytest.param(
            "def _peek(self, client):\n"
            "    send = client.request\n"
            '    return send("GET", self._url(STATEMENTS_PATH))',
            id="request-aliased",
        ),
    ],
)
def test_the_request_check_refuses_each_way_round_it(planted):
    assert request_problems(planted) != []


@pytest.mark.regression
@pytest.mark.parametrize(
    "status, code",
    [
        pytest.param(
            {
                "state": "FAILED",
                "error": {"error_code": "BAD_REQUEST", "message": SENTINEL},
                "sql_state": "22018",
            },
            C.UNRECOGNISED_WAREHOUSE_ERROR,
            id="real:22018",
        ),
        pytest.param(
            {
                "state": "FAILED",
                "error": {"error_code": "BAD_REQUEST", "message": SENTINEL},
                "sql_state": "42501",
            },
            C.PERMISSION_DENIED,
            id="real:42501",
        ),
        pytest.param(
            {
                "state": "FAILED",
                "error": {"error_code": "BAD_REQUEST", "message": SENTINEL},
                "sql_state": "42P01",
            },
            C.OBJECT_NOT_FOUND,
            id="real:42P01",
        ),
        pytest.param(
            {
                "state": "FAILED",
                "error": {"error_code": "BAD_REQUEST", "message": SENTINEL},
                "sql_state": "42000",
            },
            C.UNRECOGNISED_WAREHOUSE_ERROR,
            id="real:42000",
        ),
        pytest.param(
            {
                "state": "FAILED",
                "error": {
                    "error_code": "BAD_REQUEST",
                    "message": SENTINEL,
                    "sql_state": "42501",
                },
            },
            C.UNRECOGNISED_WAREHOUSE_ERROR,
            id="old-shape:42501",
        ),
    ],
)
def test_a_refused_statement_maps_by_the_sql_state_where_a_workspace_sends_it(
    status, code, caplog
):
    """A real workspace sends a refused statement's SQL state in
    ``status.sql_state``; ``status.error`` holds only ``error_code`` and
    ``message``.  These answers are written out here rather than built by the
    fake, so the fake and the connector cannot agree on a shape no workspace
    sends; a SQL state inside ``status.error`` is not read."""
    caplog.set_level(logging.DEBUG)
    w = world(submit=[(200, {"statement_id": STATEMENT_ID, "status": status})])
    with pytest.raises(WarehouseError) as err:
        w.adapter.run_query(metric_query(), w.deadline())
    assert err.value.code is code
    assert err.value.vendor_code == "BAD_REQUEST"
    assert err.value.http_status is None
    for surface in (*_surfaces(err.value), caplog.text):
        assert SENTINEL not in surface
    assert w.kinds() == ["token", "submit"]
