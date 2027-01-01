"""Every string a warehouse request can carry is listed, bounded and patterned.

The shape of the request schemas is the contract, not the names of their
fields: a field called ``sql`` and a field called ``expression`` are the same
risk.  So this walks the JSON schema of every model in every
``modules/backend/app/schemas/warehouse*.py`` file and pins the exact set of
string-typed positions, each with its maximum length and pattern.  Adding any
free-text field -- whatever it is called -- fails here until it is listed with
its bounds, and a string without a maximum length or a pattern cannot be
listed at all.

The walk covers every position a JSON value can take: properties, array items,
and a map's keys (``{key}``) and values (``{}``).  A map whose keys are not
constrained, or whose values may be anything, is itself a free-text position.
"""

from __future__ import annotations

import importlib
import inspect
import secrets
import uuid
from pathlib import Path

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from modules.backend.app.schemas import warehouse_connections as wc
from modules.backend.app.schemas import warehouse_runs as wr
from modules.backend.app.schemas import warehouse_sources as ws
from modules.backend.app.warehouse import databricks as dbx

pytestmark = pytest.mark.unit

SCHEMA_DIR = Path(ws.__file__).parent

NAME = ("text", 200, ws.NAME_PATTERN)
IDENT = ("text", 1024, ws.IDENTIFIER_PATTERN)
TABLE = ("text", 2080, ws.TABLE_PATTERN)
LITERAL = ("text", 256, ws.LITERAL_PATTERN)
UUID = ("format", "uuid")
OPERATOR = ("enum", ("eq", "in", "is_not_null", "is_null", "ne", "not_in"))
METRIC_TYPE = ("enum", ("mean", "proportion"))
DATETIME = ("format", "date-time")
CONNECTION_NAME = ("text", 200, ws.NAME_PATTERN)
SNOWFLAKE_OBJECT = ("text", 255, wc.SNOWFLAKE_OBJECT_PATTERN)

_FILTER = {
    "filters[].column": {IDENT},
    "filters[].operator": {OPERATOR},
    "filters[].value": {LITERAL},
    "filters[].value[]": {LITERAL},
}
_ASSIGNMENT = {
    "name": {NAME},
    "table": {TABLE},
    "columns.unit_id": {IDENT},
    "columns.experiment_key": {IDENT},
    "columns.variant": {IDENT},
    "columns.exposed_at": {IDENT},
    "kind": {("enum", ("assignment",))},
    **_FILTER,
}
_METRIC = {
    "name": {NAME},
    "table": {TABLE},
    "columns.unit_id": {IDENT},
    "columns.event_at": {IDENT},
    "columns.value": {IDENT},
    "metric_type": {METRIC_TYPE},
    "kind": {("enum", ("metric",))},
    **_FILTER,
}


def _without(d: dict, *keys: str) -> dict:
    return {k: v for k, v in d.items() if k not in keys}


def _prefixed(prefix: str, d: dict) -> dict:
    return {f"{prefix}.{k}": v for k, v in d.items()}


_SNOWFLAKE = {
    "name": {CONNECTION_NAME},
    "warehouse_type": {("enum", ("snowflake",))},
    "account": {("text", 300, wc.SNOWFLAKE_ACCOUNT_PATTERN)},
    "user": {SNOWFLAKE_OBJECT},
    "role": {SNOWFLAKE_OBJECT},
    "warehouse": {SNOWFLAKE_OBJECT},
}
_BIGQUERY = {
    "name": {CONNECTION_NAME},
    "warehouse_type": {("enum", ("bigquery",))},
    "billing_project": {("text", 30, wc.BIGQUERY_PROJECT_PATTERN)},
    "location": {("text", 64, wc.BIGQUERY_LOCATION_PATTERN)},
}
_SERVICE_ACCOUNT = {
    "service_account_json": {
        ("text", wc.MAX_SERVICE_ACCOUNT_JSON_CHARS, wc.SERVICE_ACCOUNT_JSON_PATTERN)
    }
}
_ATHENA = {
    "name": {CONNECTION_NAME},
    "warehouse_type": {("enum", ("athena",))},
    "region": {("text", 32, wc.AWS_REGION_PATTERN)},
    "role_arn": {("text", 600, wc.ROLE_ARN_PATTERN)},
    "workgroup": {("text", 128, wc.ATHENA_WORKGROUP_PATTERN)},
    "database": {("text", 255, wc.ATHENA_DATABASE_PATTERN)},
}
_REDSHIFT = {
    "name": {CONNECTION_NAME},
    "warehouse_type": {("enum", ("redshift",))},
    "region": {("text", 32, wc.AWS_REGION_PATTERN)},
    "role_arn": {("text", 600, wc.ROLE_ARN_PATTERN)},
    "workgroup_name": {("text", 64, wc.REDSHIFT_WORKGROUP_PATTERN)},
    "cluster_identifier": {("text", 63, wc.REDSHIFT_CLUSTER_PATTERN)},
    "db_user": {("text", 64, wc.REDSHIFT_DB_USER_PATTERN)},
    "database": {("text", 127, wc.REDSHIFT_DATABASE_PATTERN)},
}
_DATABRICKS = {
    "name": {CONNECTION_NAME},
    "warehouse_type": {("enum", ("databricks",))},
    "workspace_host": {
        (
            "text",
            wc.MAX_DATABRICKS_WORKSPACE_HOST_CHARS,
            wc.DATABRICKS_WORKSPACE_HOST_PATTERN,
        )
    },
    "warehouse_id": {
        ("text", wc.MAX_DATABRICKS_ID_CHARS, wc.DATABRICKS_WAREHOUSE_ID_PATTERN)
    },
    "client_id": {
        ("text", wc.MAX_DATABRICKS_ID_CHARS, wc.DATABRICKS_CLIENT_ID_PATTERN)
    },
}
_DATABRICKS_SECRET = {
    "client_secret": {
        (
            "text",
            wc.MAX_DATABRICKS_CLIENT_SECRET_CHARS,
            wc.DATABRICKS_CLIENT_SECRET_PATTERN,
        )
    }
}
_WINDOW = {"window_start": {DATETIME}, "window_end": {DATETIME}}
_RUN = {
    **_WINDOW,
    "connection_id": {UUID},
    "assignment_source_id": {UUID},
    "metric_source_ids[]": {UUID},
    "variant_map{key}": {("text", 64, ws.NAME_PATTERN)},
    "variant_map{}": {UUID},
    "correction_method": {("enum", ("benjamini_hochberg", "bonferroni", "none"))},
}

#: (model, position) -> the set of string shapes allowed there.
ALLOWLIST = {
    **_prefixed("_Limits", {"name": {CONNECTION_NAME}}),
    **_prefixed("_SnowflakeFields", _SNOWFLAKE),
    **_prefixed("SnowflakeConnectionCreate", _SNOWFLAKE),
    **_prefixed("SnowflakeConnectionUpdate", _SNOWFLAKE),
    **_prefixed("_BigQueryFields", _BIGQUERY),
    **_prefixed("BigQueryConnectionCreate", {**_BIGQUERY, **_SERVICE_ACCOUNT}),
    **_prefixed("BigQueryConnectionUpdate", {**_BIGQUERY, **_SERVICE_ACCOUNT}),
    **_prefixed("BigQueryConnectionTest", {**_BIGQUERY, **_SERVICE_ACCOUNT}),
    **_prefixed("_AthenaFields", _ATHENA),
    **_prefixed("AthenaConnectionCreate", _ATHENA),
    **_prefixed("AthenaConnectionUpdate", _ATHENA),
    **_prefixed("AthenaConnectionTest", _ATHENA),
    **_prefixed("_RedshiftFields", _REDSHIFT),
    **_prefixed("RedshiftConnectionCreate", _REDSHIFT),
    **_prefixed("RedshiftConnectionUpdate", _REDSHIFT),
    **_prefixed("_DatabricksFields", _DATABRICKS),
    **_prefixed("DatabricksConnectionCreate", {**_DATABRICKS, **_DATABRICKS_SECRET}),
    **_prefixed("DatabricksConnectionUpdate", {**_DATABRICKS, **_DATABRICKS_SECRET}),
    **_prefixed("DatabricksConnectionTest", {**_DATABRICKS, **_DATABRICKS_SECRET}),
    **_prefixed("_Window", _WINDOW),
    **_prefixed("RunCreate", _RUN),
    **_prefixed(
        "PreviewRequest",
        {
            **_WINDOW,
            "experiment_key": {("text", 100, wr.EXPERIMENT_KEY_PATTERN)},
        },
    ),
    **_prefixed("AssignmentSourceCreate", {**_ASSIGNMENT, "connection_id": {UUID}}),
    **_prefixed("AssignmentSourceUpdate", _ASSIGNMENT),
    **_prefixed("_AssignmentSourceBody", _without(_ASSIGNMENT, "kind")),
    **_prefixed("MetricSourceCreate", {**_METRIC, "connection_id": {UUID}}),
    **_prefixed("MetricSourceUpdate", _METRIC),
    **_prefixed("_MetricSourceBody", _without(_METRIC, "kind")),
    **_prefixed(
        "SourceFilterIn", {k.removeprefix("filters[]."): v for k, v in _FILTER.items()}
    ),
    **_prefixed(
        "AssignmentColumns",
        {
            k.removeprefix("columns."): v
            for k, v in _ASSIGNMENT.items()
            if k.startswith("columns.")
        },
    ),
    **_prefixed(
        "MetricColumns",
        {
            k.removeprefix("columns."): v
            for k, v in _METRIC.items()
            if k.startswith("columns.")
        },
    ),
}


def warehouse_request_models() -> list[type[BaseModel]]:
    models = []
    for path in sorted(SCHEMA_DIR.glob("warehouse*.py")):
        module = importlib.import_module(f"modules.backend.app.schemas.{path.stem}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseModel) and obj.__module__ == module.__name__:
                models.append(obj)
    return models


def _string_positions(model: type[BaseModel]) -> dict[str, set]:
    schema = model.model_json_schema(mode="validation")
    defs = schema.get("$defs", {})
    found: dict[str, set] = {}

    def walk(node: dict, path: str) -> None:
        if "$ref" in node:
            node = defs[node["$ref"].split("/")[-1]]
        for key in ("anyOf", "oneOf", "allOf"):
            for option in node.get(key, []):
                walk(option, path)
        if node.get("type") == "object" or "properties" in node:
            for name, prop in node.get("properties", {}).items():
                walk(prop, f"{path}.{name}" if path else name)
            # A map: its values are at "{}" and its keys at "{key}".  Pydantic
            # writes a key pattern as patternProperties (pattern -> value) and
            # a key's length as propertyNames.
            extra = node.get("additionalProperties")
            patterned = node.get("patternProperties") or {}
            if extra is True or extra == {}:
                found.setdefault(f"{path}{{}}", set()).add(("any",))
            elif isinstance(extra, dict):
                walk(extra, f"{path}{{}}")
            for value in patterned.values():
                walk(value, f"{path}{{}}")
            if extra not in (None, False) or patterned:
                names = node.get("propertyNames") or {}
                for pattern in list(patterned) or [names.get("pattern")]:
                    found.setdefault(f"{path}{{key}}", set()).add(
                        ("text", names.get("maxLength"), pattern)
                    )
        if node.get("type") == "array":
            walk(node.get("items", {}), f"{path}[]")
        if node.get("type") == "string":
            if "enum" in node or "const" in node:
                values = node.get("enum") or [node["const"]]
                shape = ("enum", tuple(sorted(values)))
            elif node.get("format") in ("uuid", "date-time"):
                shape = ("format", node["format"])
            else:
                shape = ("text", node.get("maxLength"), node.get("pattern"))
            found.setdefault(path, set()).add(shape)

    walk(schema, "")
    return found


def _all_positions() -> dict[str, set]:
    positions = {}
    for model in warehouse_request_models():
        for path, shapes in _string_positions(model).items():
            positions[f"{model.__name__}.{path}"] = shapes
    return positions


def test_the_request_models_are_found():
    names = {m.__name__ for m in warehouse_request_models()}
    assert {
        "AssignmentSourceCreate",
        "MetricSourceCreate",
        "SourceFilterIn",
        "BigQueryConnectionCreate",
        "SnowflakeConnectionCreate",
        "AthenaConnectionCreate",
        "RedshiftConnectionCreate",
        "RedshiftConnectionUpdate",
        "DatabricksConnectionCreate",
        "DatabricksConnectionUpdate",
        "DatabricksConnectionTest",
        "RunCreate",
        "PreviewRequest",
    } <= names


class _Map(BaseModel):
    labels: dict[str, str]


class _Anything(BaseModel):
    extra: dict


class _Expression(BaseModel):
    expression: str


@pytest.mark.parametrize(
    ("model", "position"),
    [
        (_Map, "labels{key}"),
        (_Map, "labels{}"),
        (_Anything, "extra{}"),
        (_Expression, "expression"),
    ],
)
def test_the_walk_sees_free_text_in_every_position(model, position):
    """A model the walk would pass unseen is a hole in the gate itself: map
    keys and values are positions, and an unbounded one is free text."""
    positions = _string_positions(model)
    assert position in positions
    assert all(
        shape[0] == "any" or (shape[0] == "text" and None in shape[1:])
        for shape in positions[position]
    )


def test_every_string_field_is_bounded_and_patterned():
    unbounded = [
        (path, shape)
        for path, shapes in _all_positions().items()
        for shape in shapes
        if shape[0] == "text" and (shape[1] is None or shape[2] is None)
    ]
    assert unbounded == []


def test_every_string_field_is_allowlisted_exactly():
    assert _all_positions() == ALLOWLIST


def test_every_request_model_forbids_unknown_fields():
    for model in warehouse_request_models():
        assert model.model_config.get("extra") == "forbid", model.__name__


def test_no_request_model_accepts_a_float_that_is_not_bounded():
    for model in warehouse_request_models():
        schema = model.model_json_schema(mode="validation")
        for name, prop in schema.get("properties", {}).items():
            options = prop.get("anyOf", [prop])
            for option in options:
                if option.get("type") == "number":
                    assert "maximum" in option and (
                        "exclusiveMinimum" in option or "minimum" in option
                    ), (model.__name__, name)


def _metric(**overrides):
    body = {
        "connection_id": str(uuid.uuid4()),
        "kind": "metric",
        "name": "Revenue",
        "table": "acme-prod.analytics.orders",
        "columns": {"unit_id": "user_id", "event_at": "event_at", "value": "amount"},
        "metric_type": "mean",
        "cap_value": 500,
        "filters": [{"column": "status", "operator": "eq", "value": "paid"}],
    }
    body.update(overrides)
    return body


def test_valid_bodies_are_accepted():
    ws.MetricSourceCreate.model_validate(_metric())
    ws.AssignmentSourceCreate.model_validate(
        {
            "connection_id": str(uuid.uuid4()),
            "kind": "assignment",
            "name": "Exposures",
            "table": "ANALYTICS.PUBLIC.EXPOSURES",
            "columns": {
                "unit_id": "USER_ID",
                "experiment_key": "EXPERIMENT_KEY",
                "variant": "VARIANT",
                "exposed_at": "EXPOSED_AT",
            },
            "filters": [
                {"column": "PLATFORM", "operator": "in", "value": ["web", "ios"]}
            ],
        }
    )


@pytest.mark.parametrize(
    "tamper",
    ['"', "`", "'", ";", "--", "/*", "\u2028", "\x00", "\n", "\r", " "],
)
def test_schema_tampers_refused(tamper):
    for body in (
        _metric(table="acme-prod.analytics.orders" + tamper),
        _metric(columns={"unit_id": "user_id" + tamper, "event_at": "e", "value": "v"}),
        _metric(
            filters=[{"column": "status" + tamper, "operator": "eq", "value": "paid"}]
        ),
    ):
        with pytest.raises(ValidationError):
            ws.MetricSourceCreate.model_validate(body)
    if tamper not in (" ", "--"):
        with pytest.raises(ValidationError):
            ws.MetricSourceCreate.model_validate(
                _metric(
                    filters=[
                        {"column": "status", "operator": "eq", "value": "paid" + tamper}
                    ]
                )
            )


@pytest.mark.parametrize(
    "body",
    [
        _metric(expression="1=1"),
        _metric(sql="SELECT 1"),
        _metric(table="a.b.c.d"),
        _metric(table="orders"),
        _metric(name=""),
        _metric(name="x" * 201),
        _metric(name="line\nbreak"),
        _metric(metric_type="ratio"),
        _metric(metric_type="proportion"),  # value column given
        _metric(cap_value=0),
        _metric(cap_value=float("inf")),
        _metric(cap_value=2e15),
        _metric(conversion_window_hours=0),
        _metric(conversion_window_hours="24"),
        _metric(filters=[{"column": "s", "operator": "eq", "value": "x"}] * 6),
        _metric(
            filters=[
                {"column": "s", "operator": "in", "value": [str(i) for i in range(51)]}
            ]
        ),
        _metric(filters=[{"column": "s", "operator": "in", "value": ["a", 1]}]),
        _metric(filters=[{"column": "s", "operator": "in", "value": "a"}]),
        _metric(filters=[{"column": "s", "operator": "eq", "value": ["a"]}]),
        _metric(filters=[{"column": "s", "operator": "is_null", "value": "a"}]),
        _metric(filters=[{"column": "s", "operator": "like", "value": "a%"}]),
        _metric(filters=[{"column": "s", "operator": "eq", "value": 1.5}]),
        _metric(filters=[{"column": "s", "operator": "eq", "value": "1", "extra": 1}]),
    ],
)
def test_bodies_outside_the_contract_are_refused(body):
    with pytest.raises(ValidationError):
        ws.MetricSourceCreate.model_validate(body)


@pytest.mark.parametrize("cap", [True, False, "1.0", "500", b"1", [1.0], {"v": 1}])
def test_cap_value_is_strict(cap):
    """A boolean or a string is refused, not coerced to a number."""
    with pytest.raises(ValidationError) as refused:
        ws.MetricSourceCreate.model_validate(_metric(cap_value=cap))
    assert refused.value.errors()[0]["loc"][0] == "cap_value"


@pytest.mark.parametrize("cap", [500, 500.5, 1e15, 1e-05])
def test_cap_value_accepts_json_numbers(cap):
    assert ws.MetricSourceCreate.model_validate(_metric(cap_value=cap)).cap_value == cap


@pytest.mark.parametrize("value", ["true", "false", 1, 0, "yes", None, [True]])
@pytest.mark.parametrize("model", [ws.MetricSourceCreate, ws.MetricSourceUpdate])
def test_lower_is_better_is_a_json_boolean_only(model, value):
    """A string, a number or null is refused (bool_type), not coerced (#1386)."""
    body = _metric(lower_is_better=value)
    if model is ws.MetricSourceUpdate:
        body.pop("connection_id")
    with pytest.raises(ValidationError) as refused:
        model.model_validate(body)
    (error,) = refused.value.errors()
    assert (error["type"], error["loc"]) == ("bool_type", ("lower_is_better",))


@pytest.mark.parametrize("value", [True, False])
def test_lower_is_better_takes_a_boolean_and_defaults_to_false(value):
    assert ws.MetricSourceCreate.model_validate(_metric()).lower_is_better is False
    body = _metric(lower_is_better=value)
    assert ws.MetricSourceCreate.model_validate(body).lower_is_better is value


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize(
    "model", [ws.AssignmentSourceCreate, ws.AssignmentSourceUpdate]
)
def test_an_assignment_body_refuses_lower_is_better(model, value):
    """An assignment source has no direction: the field is an unknown one."""
    body = {
        "kind": "assignment",
        "name": "Exposures",
        "table": "ANALYTICS.PUBLIC.EXPOSURES",
        "columns": {
            "unit_id": "USER_ID",
            "experiment_key": "EXPERIMENT_KEY",
            "variant": "VARIANT",
            "exposed_at": "EXPOSED_AT",
        },
        "lower_is_better": value,
    }
    if model is ws.AssignmentSourceCreate:
        body["connection_id"] = str(uuid.uuid4())
    with pytest.raises(ValidationError) as refused:
        model.model_validate(body)
    (error,) = refused.value.errors()
    assert (error["type"], error["loc"]) == ("extra_forbidden", ("lower_is_better",))


@pytest.mark.regression
def test_filter_integers_are_described_as_int64_not_as_bounds():
    # 2**63 - 1 is not a number a double holds; written as `maximum` it came
    # back from the 0.12.0 release pull request as 9223372036854776000.
    assert TypeAdapter(ws.IntLiteral).json_schema() == {
        "type": "integer",
        "format": "int64",
    }


def test_filter_integers_span_int64():
    for value in (-(2**63), 2**63 - 1, 0):
        ws.SourceFilterIn.model_validate(
            {"column": "c", "operator": "eq", "value": value}
        )
    for value in (-(2**63) - 1, 2**63):
        with pytest.raises(ValidationError):
            ws.SourceFilterIn.model_validate(
                {"column": "c", "operator": "eq", "value": value}
            )


def test_source_names_refuse_line_and_paragraph_separators():
    ws.MetricSourceCreate.model_validate(_metric(name="Umsatz pro Kunde é — EU"))
    for bad in ("a\u2028b", "a\u2029b", "a\nb", "a\x7fb", "a\x00b"):
        with pytest.raises(ValidationError):
            ws.MetricSourceCreate.model_validate(_metric(name=bad))


# -- Amazon Redshift connections and the role ARN (#826) -----------------------
ROLE_ARN = "arn:aws:iam::123456789012:role/controlvar-warehouse/analysis-reader"
#: Leave the key out of the body.
_ABSENT = object()

_CREATE = TypeAdapter(wc.ConnectionCreate)
_UPDATE = TypeAdapter(wc.ConnectionUpdate)
_TEST = TypeAdapter(wc.ConnectionTest)


def _redshift(**overrides) -> dict:
    """A Serverless body; ``cluster_identifier`` and ``db_user`` make it a
    provisioned one once ``workgroup_name`` is left out."""
    body = {
        "warehouse_type": "redshift",
        "name": "Redshift prod",
        "region": "eu-west-1",
        "role_arn": ROLE_ARN,
        "workgroup_name": "analytics",
        "database": "dev",
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not _ABSENT}


def _cluster(**overrides) -> dict:
    shape = {
        "workgroup_name": _ABSENT,
        "cluster_identifier": "prod-cluster-1",
        "db_user": "controlvar_reader",
    }
    return _redshift(**{**shape, **overrides})


@pytest.mark.parametrize(
    "body",
    [
        _redshift(),
        _cluster(),
        _redshift(workgroup_name="abc"),
        _redshift(workgroup_name="a" * 64),
        _redshift(workgroup_name="0-analytics-1"),
        _cluster(cluster_identifier="a"),
        _cluster(cluster_identifier="a" + "b-1" * 20 + "xy"),
        _redshift(database="_dev$1"),
        _redshift(database="d" * 127),
        _cluster(db_user="reader.one+two@acme_co-x"),
        _cluster(db_user="r" * 64),
        _redshift(
            role_arn="arn:aws:iam::123456789012:role/controlvar-warehouse/R+=,.@_-1"
        ),
        _redshift(query_timeout_seconds=10, max_runs_per_day=1),
        _redshift(query_timeout_seconds=86400, max_runs_per_day=10_000),
    ],
    ids=[
        "serverless",
        "provisioned",
        "workgroup-3",
        "workgroup-64",
        "workgroup-digits-and-hyphens",
        "cluster-1",
        "cluster-63",
        "database-underscore-dollar",
        "database-127",
        "db-user-punctuation",
        "db-user-64",
        "role-name-characters",
        "limits-low",
        "limits-high",
    ],
)
def test_a_redshift_body_in_the_contract_is_accepted(body):
    for adapter, model in (
        (_CREATE, wc.RedshiftConnectionCreate),
        (_UPDATE, wc.RedshiftConnectionUpdate),
    ):
        parsed = adapter.validate_python(body)
        assert type(parsed) is model
        assert (parsed.workgroup_name is None) != (parsed.cluster_identifier is None)
        assert (parsed.cluster_identifier is None) == (parsed.db_user is None)


def test_a_redshift_body_defaults_its_limits_and_has_no_byte_cap():
    parsed = _CREATE.validate_python(_redshift())
    assert (parsed.query_timeout_seconds, parsed.max_runs_per_day) == (300, 20)
    assert "max_bytes_per_query" not in wc.RedshiftConnectionCreate.model_fields


#: Every refusal the contract names, with the error it must be refused with.
#: A field outside the contract is ``extra_forbidden`` at that field; a shape
#: that is neither Serverless nor provisioned is a ``value_error``; a value
#: outside its pattern or bound is refused at that field.
REDSHIFT_REFUSALS = [
    ("password", _redshift(password="hunter2"), "extra_forbidden", "password"),
    (
        "secret-arn",
        _redshift(secret_arn="arn:aws:secretsmanager:x"),
        "extra_forbidden",
        "secret_arn",
    ),
    (
        "external-id",
        _redshift(external_id="exp-" + "0" * 32),
        "extra_forbidden",
        "external_id",
    ),
    (
        "endpoint",
        _redshift(endpoint="https://example.com"),
        "extra_forbidden",
        "endpoint",
    ),
    (
        "byte-cap",
        _redshift(max_bytes_per_query=10_000_000),
        "extra_forbidden",
        "max_bytes_per_query",
    ),
    (
        "both-shapes",
        _redshift(cluster_identifier="prod", db_user="reader"),
        "value_error",
        None,
    ),
    ("neither-shape", _redshift(workgroup_name=_ABSENT), "value_error", None),
    ("db-user-with-a-workgroup", _redshift(db_user="reader"), "value_error", None),
    ("cluster-without-a-db-user", _cluster(db_user=_ABSENT), "value_error", None),
    (
        "workgroup-short",
        _redshift(workgroup_name="ab"),
        "string_pattern_mismatch",
        "workgroup_name",
    ),
    (
        "workgroup-upper",
        _redshift(workgroup_name="Analytics"),
        "string_pattern_mismatch",
        "workgroup_name",
    ),
    (
        "workgroup-underscore",
        _redshift(workgroup_name="an_alytics"),
        "string_pattern_mismatch",
        "workgroup_name",
    ),
    (
        "workgroup-65",
        _redshift(workgroup_name="a" * 65),
        "string_too_long",
        "workgroup_name",
    ),
    (
        "cluster-digit-first",
        _cluster(cluster_identifier="1prod"),
        "string_pattern_mismatch",
        "cluster_identifier",
    ),
    (
        "cluster-upper",
        _cluster(cluster_identifier="Prod"),
        "string_pattern_mismatch",
        "cluster_identifier",
    ),
    (
        "cluster-64",
        _cluster(cluster_identifier="a" * 64),
        "string_too_long",
        "cluster_identifier",
    ),
    (
        "database-upper",
        _redshift(database="Dev"),
        "string_pattern_mismatch",
        "database",
    ),
    (
        "database-digit-first",
        _redshift(database="1dev"),
        "string_pattern_mismatch",
        "database",
    ),
    (
        "database-hyphen",
        _redshift(database="dev-1"),
        "string_pattern_mismatch",
        "database",
    ),
    ("database-empty", _redshift(database=""), "string_pattern_mismatch", "database"),
    ("database-128", _redshift(database="d" * 128), "string_too_long", "database"),
    ("db-user-upper", _cluster(db_user="Reader"), "string_pattern_mismatch", "db_user"),
    (
        "db-user-digit-first",
        _cluster(db_user="1reader"),
        "string_pattern_mismatch",
        "db_user",
    ),
    ("db-user-colon", _cluster(db_user="a:b"), "string_pattern_mismatch", "db_user"),
    ("db-user-slash", _cluster(db_user="a/b"), "string_pattern_mismatch", "db_user"),
    ("db-user-65", _cluster(db_user="r" * 65), "string_too_long", "db_user"),
    (
        "role-at-the-root-path",
        _redshift(role_arn="arn:aws:iam::123456789012:role/analysis-reader"),
        "string_pattern_mismatch",
        "role_arn",
    ),
    (
        "role-on-another-path",
        _redshift(role_arn="arn:aws:iam::123456789012:role/other/analysis-reader"),
        "string_pattern_mismatch",
        "role_arn",
    ),
    (
        "role-below-the-path",
        _redshift(
            role_arn="arn:aws:iam::123456789012:role/controlvar-warehouse/x/reader"
        ),
        "string_pattern_mismatch",
        "role_arn",
    ),
    (
        "role-name-65",
        _redshift(
            role_arn="arn:aws:iam::123456789012:role/controlvar-warehouse/" + "r" * 65
        ),
        "string_pattern_mismatch",
        "role_arn",
    ),
    (
        "role-account-11",
        _redshift(role_arn="arn:aws:iam::12345678901:role/controlvar-warehouse/reader"),
        "string_pattern_mismatch",
        "role_arn",
    ),
    ("region", _redshift(region="EU-WEST-1"), "string_pattern_mismatch", "region"),
    (
        "timeout-low",
        _redshift(query_timeout_seconds=9),
        "greater_than_equal",
        "query_timeout_seconds",
    ),
    (
        "timeout-high",
        _redshift(query_timeout_seconds=86401),
        "less_than_equal",
        "query_timeout_seconds",
    ),
    (
        "runs-zero",
        _redshift(max_runs_per_day=0),
        "greater_than_equal",
        "max_runs_per_day",
    ),
]


@pytest.mark.regression
@pytest.mark.parametrize(
    ("body", "error_type", "field"),
    [
        pytest.param(body, kind, field, id=case)
        for case, body, kind, field in REDSHIFT_REFUSALS
    ],
)
def test_a_redshift_body_outside_the_contract_is_refused(body, error_type, field):
    """Each refusal is the contract's own, not the discriminator's: before
    ``redshift`` was a type, every one of these was ``union_tag_invalid``."""
    for adapter in (_CREATE, _UPDATE):
        with pytest.raises(ValidationError) as refused:
            adapter.validate_python(body)
        errors = refused.value.errors()
        assert [e["type"] for e in errors] == [error_type], errors
        expected_loc = ("redshift",) if field is None else ("redshift", field)
        assert errors[0]["loc"] == expected_loc, errors


@pytest.mark.parametrize(
    "body", [_redshift(), _cluster()], ids=["serverless", "provisioned"]
)
def test_a_redshift_connection_cannot_be_tested_before_it_is_saved(body):
    """``POST /connections/test`` has no Redshift body: the role's trust
    policy names the external ID generated on save."""
    with pytest.raises(ValidationError) as refused:
        _TEST.validate_python(body)
    assert [e["type"] for e in refused.value.errors()] == ["union_tag_invalid"]


@pytest.mark.regression
@pytest.mark.parametrize(
    "role_arn",
    [
        "arn:aws:iam::123456789012:role/controlvar-reader",
        "arn:aws:iam::123456789012:role/other/controlvar-reader",
    ],
)
def test_an_athena_role_outside_the_path_is_refused_too(role_arn):
    """The role ARN rule is shared: an Athena body with a role outside
    ``/controlvar-warehouse/`` is refused as a Redshift one is."""
    body = {
        "warehouse_type": "athena",
        "name": "Lake",
        "region": "us-east-1",
        "role_arn": role_arn,
        "workgroup": "primary",
        "database": "main",
        "max_bytes_per_query": 10_000_000_000,
    }
    for adapter in (_CREATE, _UPDATE, _TEST):
        with pytest.raises(ValidationError) as refused:
            adapter.validate_python(body)
        assert [(e["type"], e["loc"]) for e in refused.value.errors()] == [
            ("string_pattern_mismatch", ("athena", "role_arn"))
        ]
    _CREATE.validate_python({**body, "role_arn": ROLE_ARN})


# -- Databricks connections (#1605) -------------------------------------------
DBX_HOST = "dbc-0a1b2c3d-4e5f.cloud.databricks.com"
DBX_WAREHOUSE_ID = "0a1b2c3d4e5f6a7b"
DBX_CLIENT_ID = "0a1b2c3d-4e5f-4a7b-8c9d-0e1f2a3b4c5d"


def _dbx_secret(length: int = 34) -> str:
    """A client secret made at run time, so that no file holds one."""
    return ("s-" + secrets.token_hex(length))[:length]


def _token_shaped() -> str:
    """A value shaped as a personal access token, made at run time: its start
    in two halves, then 32 hex digits."""
    return "da" + "pi" + secrets.token_hex(16)


def _databricks(**overrides) -> dict:
    body = {
        "warehouse_type": "databricks",
        "name": "Lakehouse",
        "workspace_host": DBX_HOST,
        "warehouse_id": DBX_WAREHOUSE_ID,
        "client_id": DBX_CLIENT_ID,
        "client_secret": _dbx_secret(),
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not _ABSENT}


_DBX_ADAPTERS = (
    (_CREATE, wc.DatabricksConnectionCreate),
    (_UPDATE, wc.DatabricksConnectionUpdate),
    (_TEST, wc.DatabricksConnectionTest),
)


def _dbx_errors(adapter, body) -> list:
    with pytest.raises(ValidationError) as refused:
        adapter.validate_python(body)
    return refused.value.errors()


def test_a_databricks_body_is_accepted_by_create_update_and_test():
    body = _databricks()
    for adapter, model in _DBX_ADAPTERS:
        parsed = adapter.validate_python(body)
        assert type(parsed) is model
        assert parsed.workspace_host == DBX_HOST
        assert parsed.client_secret == body["client_secret"]
        # The limit defaults to the connector's wait, 20 s, and can be no more.
        assert (parsed.query_timeout_seconds, parsed.max_runs_per_day) == (20, 20)
        assert "max_bytes_per_query" not in model.model_fields


def test_a_databricks_limit_is_10_to_20_seconds():
    """Each statement waits on the server for at most the connector's wait, so
    a longer limit is refused, never shortened, on create, update and test."""
    assert dbx.WAIT_SECONDS == 20
    for adapter, model in _DBX_ADAPTERS:
        for seconds in (10, 20):
            parsed = adapter.validate_python(_databricks(query_timeout_seconds=seconds))
            assert type(parsed) is model
            assert parsed.query_timeout_seconds == seconds
        for seconds, error_type, ctx in (
            (9, "greater_than_equal", {"ge": 10}),
            (21, "less_than_equal", {"le": dbx.WAIT_SECONDS}),
            (300, "less_than_equal", {"le": dbx.WAIT_SECONDS}),
        ):
            errors = _dbx_errors(adapter, _databricks(query_timeout_seconds=seconds))
            assert [(e["type"], e["loc"]) for e in errors] == [
                (error_type, ("databricks", "query_timeout_seconds"))
            ], errors
            assert errors[0]["ctx"] == ctx, errors


def test_a_databricks_connection_defaults_to_the_connectors_wait():
    """Pydantic does not validate a default, so only this catches a default
    above the bound."""
    body = _databricks(query_timeout_seconds=_ABSENT)
    for adapter, model in _DBX_ADAPTERS:
        assert model.model_fields["query_timeout_seconds"].default == (dbx.WAIT_SECONDS)
        assert adapter.validate_python(body).query_timeout_seconds == (dbx.WAIT_SECONDS)


def test_the_published_databricks_limit_states_20_seconds_and_the_warehouse():
    for _adapter, model in _DBX_ADAPTERS:
        published = model.model_json_schema()["properties"]["query_timeout_seconds"]
        assert published["minimum"] == 10, published
        assert published["maximum"] == published["default"] == dbx.WAIT_SECONDS, (
            published
        )
        for words in ("20 seconds", "serverless", "already-running"):
            assert words in published["description"], published


def test_the_other_warehouses_keep_their_limit():
    bodies = {
        wc.SnowflakeConnectionCreate: {
            "warehouse_type": "snowflake",
            "name": "Snowflake prod",
            "account": "MYORG-MYACCOUNT",
            "user": "CONTROLVAR_READER",
            "role": "ANALYST",
            "warehouse": "ANALYTICS_WH",
        },
        wc.BigQueryConnectionCreate: {
            "warehouse_type": "bigquery",
            "name": "BigQuery prod",
            "billing_project": "acme-analytics",
            "location": "US",
            "max_bytes_per_query": 10_000_000,
            "service_account_json": '{"type": "service_account"}',
        },
        wc.AthenaConnectionCreate: {
            "warehouse_type": "athena",
            "name": "Athena prod",
            "region": "eu-west-1",
            "role_arn": ROLE_ARN,
            "workgroup": "primary",
            "database": "analytics",
            "max_bytes_per_query": 10_000_000,
        },
        wc.RedshiftConnectionCreate: _redshift(),
    }
    for model, body in bodies.items():
        assert type(_CREATE.validate_python(body)) is model
        assert _CREATE.validate_python(body).query_timeout_seconds == 300
        parsed = _CREATE.validate_python({**body, "query_timeout_seconds": 86400})
        assert parsed.query_timeout_seconds == 86400
        published = model.model_json_schema()["properties"]["query_timeout_seconds"]
        assert (published["maximum"], published["default"]) == (86400, 300)


def test_the_secret_is_required_except_on_an_update():
    body = _databricks(client_secret=_ABSENT)
    for adapter in (_CREATE, _TEST):
        errors = _dbx_errors(adapter, body)
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("missing", ("databricks", "client_secret"))
        ]
    assert _UPDATE.validate_python(body).client_secret is None


#: Each Databricks field's pattern, and the connector's compiled pattern it is
#: built from.
DBX_PATTERNS = [
    pytest.param(
        wc.DATABRICKS_WORKSPACE_HOST_PATTERN, dbx.WORKSPACE_HOST, id="workspace_host"
    ),
    pytest.param(
        wc.DATABRICKS_WAREHOUSE_ID_PATTERN, dbx.WAREHOUSE_ID, id="warehouse_id"
    ),
    pytest.param(wc.DATABRICKS_CLIENT_ID_PATTERN, dbx.CLIENT_ID, id="client_id"),
    pytest.param(
        wc.DATABRICKS_CLIENT_SECRET_PATTERN, dbx.CLIENT_SECRET, id="client_secret"
    ),
]


@pytest.mark.parametrize(("field_pattern", "connector_pattern"), DBX_PATTERNS)
def test_each_databricks_pattern_is_the_connectors_own_anchored(
    field_pattern, connector_pattern
):
    """The schema holds no pattern of its own: each is the connector's text,
    anchored at both ends."""
    assert field_pattern == "^(?:" + connector_pattern.pattern + ")$"


#: Each field's type alone (its pattern and length, no validator), the
#: connector's pattern, and values on both sides of it.
DBX_FIELDS = [
    pytest.param(
        wc.DatabricksWorkspaceHost,
        dbx.WORKSPACE_HOST,
        [
            DBX_HOST,
            "a.cloud.databricks.com",
            "a" * 63 + ".cloud.databricks.com",
            "x.cloud.databricks.com.example.com",
            "example.x.cloud.databricks.com/",
            "a.b.cloud.databricks.com",
            DBX_HOST + "\n",
            DBX_HOST + ".",
            "https://" + DBX_HOST,
            DBX_HOST + ":443",
            "user@" + DBX_HOST,
            "DBC-1.cloud.databricks.com",
            "accounts.cloud.databricks.com",
            "xn--a.cloud.databricks.com",
            "adb-1234567890123456.7.azuredatabricks.net",
            "x.gcp.databricks.com",
            "dbc-1.cloud.databricks.us",
            "93.184.216.34",
            "",
        ],
        id="workspace_host",
    ),
    pytest.param(
        wc.DatabricksWarehouseId,
        dbx.WAREHOUSE_ID,
        [
            DBX_WAREHOUSE_ID,
            DBX_WAREHOUSE_ID.upper(),
            DBX_WAREHOUSE_ID[:-1],
            DBX_WAREHOUSE_ID + "0",
            "0a1b2c3d4e5f6a7g",
            "/sql/1.0/warehouses/" + DBX_WAREHOUSE_ID,
            DBX_WAREHOUSE_ID + "\n",
            " " + DBX_WAREHOUSE_ID,
        ],
        id="warehouse_id",
    ),
    pytest.param(
        wc.DatabricksClientId,
        dbx.CLIENT_ID,
        [
            DBX_CLIENT_ID,
            DBX_CLIENT_ID.upper(),
            "x" + DBX_CLIENT_ID,
            DBX_CLIENT_ID + "x",
            DBX_CLIENT_ID.replace("-", ""),
            "{" + DBX_CLIENT_ID + "}",
            DBX_CLIENT_ID + "\n",
        ],
        id="client_id",
    ),
    pytest.param(
        wc.DatabricksClientSecret,
        dbx.CLIENT_SECRET,
        [
            "a" * 16,
            "~" * 512,
            "a" * 15,
            "a" * 513,
            "a" * 16 + " " + "b" * 16,
            "a" * 16 + "\n",
            "a" * 16 + "\t" + "b",
            "a" * 16 + "é",
        ],
        id="client_secret",
    ),
]


@pytest.mark.regression
@pytest.mark.parametrize(("field", "pattern", "values"), DBX_FIELDS)
def test_each_databricks_field_alone_accepts_exactly_what_the_connector_does(
    field, pattern, values
):
    """Pydantic searches a pattern in the value; anchored, the field accepts
    and refuses exactly what the connector's ``fullmatch`` does."""
    adapter = TypeAdapter(field)
    accepted = []
    for value in values:
        try:
            adapter.validate_python(value)
        except ValidationError:
            continue
        accepted.append(value)
    assert accepted == [v for v in values if pattern.fullmatch(v)]
    assert accepted and len(accepted) < len(values)


#: A workspace hosted outside AWS: Azure, Google Cloud, the AWS government
#: cloud, Azure's China and government clouds.
DBX_OTHER_CLOUDS = [
    pytest.param("adb-1234567890123456.7.azuredatabricks.net", id="azure"),
    pytest.param("x.gcp.databricks.com", id="google-cloud"),
    pytest.param("1234567890123456.7.gcp.databricks.com", id="google-cloud-2"),
    pytest.param("dbc-1.cloud.databricks.us", id="gov"),
    pytest.param("adb-1.2.databricks.azure.cn", id="china"),
    pytest.param("adb-1.2.databricks.azure.us", id="azure-gov"),
    pytest.param("ADB-1.2.AZUREDATABRICKS.NET", id="azure-upper-case"),
]


@pytest.mark.regression
@pytest.mark.parametrize("host", DBX_OTHER_CLOUDS)
def test_a_workspace_outside_aws_is_refused_with_a_message_that_says_so(host):
    for adapter, _model in _DBX_ADAPTERS:
        errors = _dbx_errors(adapter, _databricks(workspace_host=host))
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("value_error", ("databricks", "workspace_host"))
        ], errors
        assert errors[0]["msg"] == "Value error, " + wc.DATABRICKS_AWS_ONLY_MESSAGE
        assert host not in errors[0]["msg"] and host.lower() not in errors[0]["msg"]


#: Every other host the connector refuses, refused in the field.
DBX_REFUSED_HOSTS = [
    pytest.param("x.cloud.databricks.com.example.com", id="lookalike-suffix"),
    pytest.param("example.x.cloud.databricks.com/", id="lookalike-prefix"),
    pytest.param(DBX_HOST + ".", id="trailing-dot"),
    pytest.param(DBX_HOST + ":443", id="port"),
    pytest.param("user@" + DBX_HOST, id="userinfo"),
    pytest.param("93.184.216.34", id="ip-literal"),
    pytest.param("http://" + DBX_HOST, id="http"),
    pytest.param("https://" + DBX_HOST, id="url"),
    pytest.param(DBX_HOST + "/x", id="path"),
    pytest.param("a.b.cloud.databricks.com", id="two-labels"),
    pytest.param("cloud.databricks.com", id="no-workspace-label"),
    pytest.param("accounts.cloud.databricks.com", id="account-console"),
    pytest.param("DBC-0A1B2C3D-4E5F.cloud.databricks.com", id="upper-case"),
    pytest.param("dbc-1.Cloud.Databricks.com", id="upper-case-suffix"),
    pytest.param("xn--a.cloud.databricks.com", id="xn-label"),
    pytest.param("aaxn--b.cloud.databricks.com", id="xn-inside"),
    pytest.param(DBX_HOST + "\n", id="trailing-newline"),
    pytest.param(" " + DBX_HOST, id="leading-space"),
    pytest.param("example.com", id="other-domain"),
    pytest.param("", id="empty"),
]


@pytest.mark.regression
@pytest.mark.parametrize("host", DBX_REFUSED_HOSTS)
def test_any_other_workspace_host_is_refused_in_the_field(host):
    for adapter, _model in _DBX_ADAPTERS:
        errors = _dbx_errors(adapter, _databricks(workspace_host=host))
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("value_error", ("databricks", "workspace_host"))
        ], errors
        # A fixed text: it never repeats the value.
        assert errors[0]["msg"] == "Value error, " + wc.DATABRICKS_HOST_MESSAGE


def test_a_host_longer_than_any_workspace_host_is_refused_for_its_length():
    host = "a" * 64 + ".cloud.databricks.com"
    errors = _dbx_errors(_CREATE, _databricks(workspace_host=host))
    assert [(e["type"], e["loc"]) for e in errors] == [
        ("string_too_long", ("databricks", "workspace_host"))
    ]


@pytest.mark.parametrize("host", [None, 12, ["a"], {"host": DBX_HOST}])
def test_a_workspace_host_that_is_not_a_string_is_refused_as_one(host):
    errors = _dbx_errors(_CREATE, _databricks(workspace_host=host))
    assert [(e["type"], e["loc"]) for e in errors] == [
        ("string_type", ("databricks", "workspace_host"))
    ]


#: Values next to each id and the secret that a pattern searched for in the
#: value, rather than matched to all of it, would take.
DBX_LOOKALIKES = [
    pytest.param(
        "warehouse_id", "/sql/1.0/warehouses/" + DBX_WAREHOUSE_ID, id="warehouse-path"
    ),
    pytest.param("warehouse_id", DBX_WAREHOUSE_ID + "0" * 8, id="warehouse-longer"),
    pytest.param("warehouse_id", DBX_WAREHOUSE_ID.upper(), id="warehouse-upper"),
    pytest.param("client_id", "x" + DBX_CLIENT_ID, id="client-prefixed"),
    pytest.param("client_id", DBX_CLIENT_ID + "-0", id="client-suffixed"),
    pytest.param("client_id", DBX_CLIENT_ID.upper(), id="client-upper"),
    pytest.param("client_secret", "a" * 16 + " " + "b" * 16, id="secret-space"),
    pytest.param("client_secret", "a" * 16 + "\n", id="secret-newline"),
    pytest.param("client_secret", "a" * 16 + "é", id="secret-not-ascii"),
    pytest.param("client_secret", "a" * 15, id="secret-15"),
]


@pytest.mark.regression
@pytest.mark.parametrize(("field", "value"), DBX_LOOKALIKES)
def test_an_id_or_secret_outside_its_pattern_is_refused(field, value):
    for adapter, _model in _DBX_ADAPTERS:
        errors = _dbx_errors(adapter, _databricks(**{field: value}))
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("string_pattern_mismatch", ("databricks", field))
        ], errors


def test_the_secret_is_16_to_512_characters():
    for length in (16, 512):
        _CREATE.validate_python(_databricks(client_secret=_dbx_secret(length)))
    errors = _dbx_errors(_CREATE, _databricks(client_secret="a" * 513))
    assert [(e["type"], e["loc"]) for e in errors] == [
        ("string_too_long", ("databricks", "client_secret"))
    ]


@pytest.mark.regression
def test_a_personal_access_token_is_refused_by_name_without_its_value():
    token = _token_shaped()
    for adapter, _model in _DBX_ADAPTERS:
        errors = _dbx_errors(adapter, _databricks(client_secret=token))
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("personal_access_token", ("databricks", "client_secret"))
        ], errors
        assert errors[0]["msg"] == wc.DATABRICKS_PERSONAL_ACCESS_TOKEN_MESSAGE
        assert token not in errors[0]["msg"] and token[4:] not in errors[0]["msg"]
    # The same value with anything in front of it is an ordinary secret.
    _CREATE.validate_python(_databricks(client_secret="x" + token))


@pytest.mark.regression
@pytest.mark.parametrize(
    "field", ["password", "token", "max_bytes_per_query", "external_id"]
)
def test_databricks_fields_outside_the_contract_are_refused(field):
    for adapter, _model in _DBX_ADAPTERS:
        errors = _dbx_errors(adapter, _databricks(**{field: "x"}))
        assert [(e["type"], e["loc"]) for e in errors] == [
            ("extra_forbidden", ("databricks", field))
        ], errors
