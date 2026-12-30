"""The metric library's routes and each metric's library link are in the
snapshots, as built (#2213).

A route missing from a snapshot is only a warning in
``test_openapi_snapshot.py``, so this pins them by name: exactly the five beta
operations under ``/api/v1/metric-library`` in ``docs/api/openapi-v1.stable.json``
(core), ``openapi-v1.full.json`` and the dashboard's
``frontend/src/tests/fixtures/openapi.json``, each with its answers and every id
typed as a UUID; ``MetricBase`` and ``MetricResponse`` gaining exactly
``library_metric_id`` and #2599's beta fields (a delay, a lookback, a ratio's
or a funnel's definition and, answered only, ``unavailable_reason``); and
``docs/api/stability.md`` naming the beta operations in one row and, in
another, every stable operation whose document
carries ``MetricBase`` or ``MetricResponse``, read from the snapshot.
"""

from __future__ import annotations

import json

import pytest

from backend.tests.smoke.modules_manifest import REPO_ROOT

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

SNAPSHOTS = ("openapi-v1.stable.json", "openapi-v1.full.json")
FIXTURE = REPO_ROOT / "frontend" / "src" / "tests" / "fixtures" / "openapi.json"
STABILITY = REPO_ROOT / "docs" / "api" / "stability.md"
PREFIX = "/api/v1/metric-library"

#: (path, method) -> the answers its document lists.
OPERATIONS = {
    (PREFIX, "get"): {"200", "422"},
    (PREFIX, "post"): {"201", "409", "422"},
    (f"{PREFIX}/uses", "get"): {"200", "404", "422"},
    (f"{PREFIX}/{{id}}", "get"): {"200", "404", "422"},
    (f"{PREFIX}/{{id}}", "patch"): {"200", "404", "409", "422"},
}

#: The metric fields before the link, and the link.
METRIC_BASE = {
    "name",
    "description",
    "event_name",
    "metric_type",
    "is_primary",
    "aggregation_method",
    "minimum_sample_size",
    "expected_effect",
    "event_value_path",
    "lower_is_better",
    "conversion_window_hours",
    "guardrail",
}
METRIC_RESPONSE = METRIC_BASE | {"id", "experiment_id", "created_at", "updated_at"}
LINK = "library_metric_id"
#: The beta fields #2599 added: a metric's delay and lookback, sent and
#: answered (a library metric's too), and why a metric's definition cannot be
#: read, answered only.
WINDOWS = {"delay_hours", "lookback_hours"}
REASON = "unavailable_reason"
#: And a ratio's or a funnel's definition, sent and answered (a library
#: metric's too): with the windows, the beta fields a request sends.
SENT = WINDOWS | {"definition"}

#: The stable operations whose document carries MetricBase or MetricResponse,
#: as the snapshot gives them.
CARRIERS = {
    ("GET", "/api/v1/experiments/"),
    ("POST", "/api/v1/experiments/"),
    ("GET", "/api/v1/experiments/{experiment_id}"),
    ("PUT", "/api/v1/experiments/{experiment_id}"),
    ("POST", "/api/v1/experiments/{experiment_id}/archive"),
    ("POST", "/api/v1/experiments/{experiment_id}/clone"),
    ("POST", "/api/v1/experiments/{experiment_id}/complete"),
    ("POST", "/api/v1/experiments/{experiment_id}/pause"),
    ("PUT", "/api/v1/experiments/{experiment_id}/schedule"),
    ("POST", "/api/v1/experiments/{experiment_id}/start"),
}


@pytest.fixture(scope="module", params=SNAPSHOTS)
def snapshot(request) -> dict:
    path = REPO_ROOT / "docs" / "api" / request.param
    return json.loads(path.read_text(encoding="utf-8"))


def _library_operations(document: dict) -> set:
    return {
        (path, method)
        for path, item in document["paths"].items()
        if path == PREFIX or path.startswith(PREFIX + "/")
        for method in item
    }


def _refs(node, found: set) -> set:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref":
                found.add(value.rsplit("/", 1)[1])
            else:
                _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)
    return found


def carriers(document: dict) -> set:
    """Every stable operation whose document reaches MetricBase or
    MetricResponse through its references."""
    schemas = document["components"]["schemas"]

    def reached(names):
        seen, todo = set(), list(names)
        while todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                todo.extend(_refs(schemas.get(name, {}), set()))
        return seen

    return {
        (method.upper(), path)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if operation.get("x-stability") != "beta"
        and reached(_refs(operation, set())) & {"MetricBase", "MetricResponse"}
    }


def test_exactly_the_five_operations_are_in_the_snapshot_each_beta(snapshot):
    assert _library_operations(snapshot) == set(OPERATIONS)
    for (path, method), answers in OPERATIONS.items():
        operation = snapshot["paths"][path][method]
        assert operation["x-stability"] == "beta", (path, method)
        assert set(operation["responses"]) == answers, (path, method)


def test_exactly_the_five_operations_are_in_the_dashboard_s_fixture():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert _library_operations(fixture) == set(OPERATIONS)


def test_every_id_is_a_uuid(snapshot):
    typed = []
    for path, method in sorted(OPERATIONS):
        for parameter in snapshot["paths"][path][method].get("parameters", []):
            if parameter["name"] in ("id", "library_metric_id", "experiment_id"):
                schema = parameter["schema"]
                formats = {schema.get("format")} | {
                    s.get("format") for s in schema.get("anyOf", [])
                }
                assert "uuid" in formats, (path, method, parameter["name"])
                typed.append((path, method, parameter["name"]))
    assert len(typed) == 4, typed
    assert {p for p, _, name in typed if name == "id"} == {f"{PREFIX}/{{id}}"}
    schemas = snapshot["components"]["schemas"]
    for name in ("LibraryMetricResponse", "LibraryMetricUse"):
        assert (
            schemas[name]["properties"]["id" if "Response" in name else LINK]["format"]
            == "uuid"
        ), name


def test_the_bodies_take_nothing_else(snapshot):
    schemas = snapshot["components"]["schemas"]
    copied = {
        "name",
        "description",
        "event_name",
        "metric_type",
        "lower_is_better",
        "conversion_window_hours",
        *SENT,
    }
    assert set(schemas["LibraryMetricCreate"]["properties"]) == copied
    assert set(schemas["LibraryMetricUpdate"]["properties"]) == copied | {"archived"}
    for name in ("LibraryMetricCreate", "LibraryMetricUpdate"):
        assert schemas[name]["additionalProperties"] is False, name
    assert schemas["LibraryMetricCreate"]["properties"]["metric_type"]["$ref"].endswith(
        "/backend__app__schemas__experiment__MetricType"
    )


def test_metric_base_and_metric_response_gain_exactly_the_link(snapshot):
    """And, besides the link, exactly #2599's beta fields, none required."""
    schemas = snapshot["components"]["schemas"]
    assert set(schemas["MetricBase"]["properties"]) == METRIC_BASE | {LINK} | SENT
    assert set(schemas["MetricResponse"]["properties"]) == (
        METRIC_RESPONSE | {LINK} | SENT | {REASON}
    )
    for name in ("MetricBase", "MetricResponse"):
        link = schemas[name]["properties"][LINK]
        assert link["description"].startswith("Beta. The library metric"), name
        assert {s.get("format") for s in link["anyOf"]} == {"uuid", None}, name
        added = SENT | ({REASON} if name == "MetricResponse" else set())
        for field in {LINK} | added:
            assert field not in schemas[name].get("required", []), (name, field)
        for field in added:
            described = schemas[name]["properties"][field]["description"]
            assert described.startswith("Beta."), (name, field)


def test_the_carriers_are_the_ten_experiment_operations(snapshot):
    assert carriers(snapshot) == CARRIERS


def _row(label: str) -> str:
    text = STABILITY.read_text(encoding="utf-8")
    row = next((line for line in text.splitlines() if f"| {label} |" in line), None)
    assert row is not None, f"docs/api/stability.md has no {label} row"
    return row


def test_stability_md_names_the_beta_operations():
    row = _row("#2213")
    for path, method in OPERATIONS:
        assert f"`{method.upper()} {path}` (beta)" in row, (method, path)


def test_stability_md_names_every_stable_operation_that_carries_the_link():
    row = _row("#2213 (library link)")
    for method, path in CARRIERS:
        assert f"`{method} {path}`" in row, (method, path)
    for fact in (f"`{LINK}`", "(beta)", "422", "`MetricBase`", "`MetricResponse`"):
        assert fact in row, fact
