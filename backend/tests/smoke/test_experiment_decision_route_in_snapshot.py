"""Recording a decision is in both OpenAPI snapshots, as beta (#2598).

A route missing from a snapshot is only a warning in
``test_openapi_snapshot.py``, so this pins the operation by name in
``docs/api/openapi-v1.stable.json`` (core) and ``openapi-v1.full.json``:
present, POST only, marked beta, equal to the operation the application
serves now, taking ``DecisionRecordRequest`` and answering
``DecisionRecord``, with every schema it reaches as the application has it,
and guarded and answered as complete is. A ``make openapi`` left out fails
here.
"""

from __future__ import annotations

import json

import pytest

from backend.tests.smoke.modules_manifest import REPO_ROOT
from backend.tests.smoke.test_openapi_snapshot import referenced_schemas

pytestmark = [pytest.mark.smoke, pytest.mark.regression]

SNAPSHOTS = ("openapi-v1.stable.json", "openapi-v1.full.json")
PATH = "/api/v1/experiments/{experiment_id}/decision"
COMPLETE = "/api/v1/experiments/{experiment_id}/complete"


def _snapshot(name: str) -> dict:
    return json.loads((REPO_ROOT / "docs" / "api" / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def live() -> dict:
    from backend.app.main import app

    return app.openapi()


@pytest.mark.parametrize("name", SNAPSHOTS)
def test_the_decision_route_is_in_the_snapshot_as_beta(name, live):
    snapshot = _snapshot(name)
    assert PATH in snapshot["paths"], f"(post, {PATH}) not in docs/api/{name}"
    operations = snapshot["paths"][PATH]
    assert set(operations) == {"post"}
    operation = operations["post"]
    assert operation.get("x-stability") == "beta"
    assert operation["summary"] == "Record a decision (beta)"
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"$ref": "#/components/schemas/DecisionRecordRequest"}
    ok = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert ok == {"$ref": "#/components/schemas/DecisionRecord"}
    assert operation == live["paths"][PATH]["post"], f"{name}: run make openapi"
    reached = referenced_schemas(snapshot, operation)
    assert {"DecisionRecordRequest", "DecisionRecord", "DecisionReason"} <= reached
    for schema in reached:
        assert (
            snapshot["components"]["schemas"][schema]
            == (live["components"]["schemas"][schema])
        ), f"{name}: {schema} differs; run make openapi"


@pytest.mark.parametrize("name", SNAPSHOTS)
def test_it_is_guarded_and_answers_as_complete_does(name):
    paths = _snapshot(name)["paths"]
    decision, complete = paths[PATH]["post"], paths[COMPLETE]["post"]
    assert set(decision["responses"]) == set(complete["responses"]) | {"422"}
    assert decision.get("security") == complete.get("security")
    assert [p["name"] for p in decision["parameters"]] == [
        p["name"] for p in complete["parameters"]
    ]
