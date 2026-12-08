"""``GET /api/v1/sdk/ruleset``'s ``schema`` parameter, through the real router.

Every value a client can send, against the route's own declaration and its own
reading of the query (``requested_schema``): none or exactly one ``1`` is
schema 1, exactly one ``2`` is schema 2, and anything else answers 422 with the
one sentence, before anything is read. The key's dependency and the session
are replaced, and so is ``_ruleset_response``, which reads the database: the
table is about the parameter alone. The real key check, and the documents
themselves, are ``backend/tests/integration/api/test_sdk_ruleset_api.py``'s.

Two declarations look right and are not, and the table holds both off:
``Literal[1, 2]`` refuses ``?schema=2`` (a query value is text), and
``Literal["1", "2"]`` lets ``?schema=2&schema=1`` through (FastAPI keeps only
the last of a repeated parameter).
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.responses import Response

from backend.app.api import deps
from backend.app.api.sdk_scope import MISSING_SCOPE_DETAIL, require_sdk_ruleset_key
from backend.app.api.v1.endpoints import sdk

pytestmark = pytest.mark.unit

URL = "/api/v1/sdk/ruleset"
REFUSED = {"detail": "The ruleset schema must be 1 or 2."}

#: Each query string, as sent, and the format it gets (None: refused, 422).
TABLE = [
    ("", 1),
    ("schema=1", 1),
    ("schema=2", 2),
    # Another parameter: ignored.
    ("Schema=2", 1),
    ("SCHEMA=2", 1),
    ("other=2", 1),
    ("schema=2&other=x", 2),
    # Not exactly "1" or "2".
    ("schema=0", None),
    ("schema=3", None),
    ("schema=-1", None),
    ("schema=01", None),
    ("schema=02", None),
    ("schema=2.0", None),
    ("schema=1e0", None),
    ("schema=%2B2", None),
    ("schema=+2", None),
    ("schema=%202", None),
    ("schema=2%20", None),
    ("schema=2%00", None),
    ("schema=%EF%BC%92", None),
    ("schema=true", None),
    ("schema=abc", None),
    ("schema=", None),
    ("schema", None),
    # Twice, even with the same value.
    ("schema=2&schema=2", None),
    ("schema=1&schema=1", None),
    ("schema=2&schema=1", None),
    ("schema=1&schema=2", None),
    ("schema=&schema=2", None),
]


class _Key:
    environment = "production"


class _Session:
    def close(self) -> None:
        pass


@pytest.fixture
def served(monkeypatch):
    """The formats ``_ruleset_response`` was asked for, in order."""
    asked = []

    def response(request, environment, db, schema=sdk.RULESET_SCHEMA):
        asked.append(schema)
        return Response(content=f'{{"schema":{schema}}}', media_type="application/json")

    monkeypatch.setattr(sdk, "_ruleset_response", response)
    return asked


@pytest.fixture
def client(served):
    app = FastAPI()
    app.include_router(sdk.router, prefix="/api/v1/sdk")

    def key(request: Request):
        presented = request.headers.get("x-api-key")
        if not presented:
            raise HTTPException(status_code=401, detail="API key missing")
        if presented == "no-scope":
            raise HTTPException(status_code=403, detail=MISSING_SCOPE_DETAIL)
        return _Key()

    app.dependency_overrides[require_sdk_ruleset_key] = key
    app.dependency_overrides[deps.get_db] = lambda: _Session()
    with TestClient(app) as test_client:
        yield test_client


def _get(client, query, key="scoped"):
    url = f"{URL}?{query}" if query else URL
    headers = {"X-API-Key": key} if key else {}
    return client.get(url, headers=headers)


@pytest.mark.parametrize("query, schema", TABLE, ids=[q or "none" for q, _ in TABLE])
def test_each_value_gets_its_format_or_the_one_refusal(client, served, query, schema):
    response = _get(client, query)
    if schema is None:
        assert response.status_code == 422, response.text
        # Exactly the sentence: nothing of what was sent comes back.
        assert response.json() == REFUSED
        # Refused before anything is read.
        assert served == []
    else:
        assert response.status_code == 200, response.text
        assert response.json() == {"schema": schema}
        assert served == [schema]


def test_the_table_covers_both_formats_and_the_refusal():
    assert {schema for _, schema in TABLE} == {1, 2, None}


@pytest.mark.parametrize("query", ["schema=3", "schema=2&schema=2", "schema=2"])
def test_no_key_is_401_before_the_parameter_is_read(client, served, query):
    response = _get(client, query, key=None)
    assert response.status_code == 401
    assert response.json() == {"detail": "API key missing"}
    assert served == []


@pytest.mark.parametrize("query", ["schema=3", "schema=", "schema=2"])
def test_a_key_without_the_scope_is_403_before_the_parameter_is_read(
    client, served, query
):
    response = _get(client, query, key="no-scope")
    assert response.status_code == 403
    assert response.json() == {"detail": MISSING_SCOPE_DETAIL}
    assert served == []


def test_the_refusal_is_one_constant():
    assert sdk.SCHEMA_REFUSAL == REFUSED["detail"]
    assert sdk.SCHEMA_VALUES == {"1": 1, "2": 2}


def test_the_parameter_is_declared_as_optional_text():
    """An optional string named ``schema``, in the query: never an integer or
    an enum, which FastAPI would validate first, with a body of its own."""
    app = FastAPI()
    app.include_router(sdk.router, prefix="/api/v1/sdk")
    operation = app.openapi()["paths"][URL]["get"]
    (parameter,) = [p for p in operation["parameters"] if p["name"] == "schema"]
    assert parameter["in"] == "query"
    assert parameter["required"] is False
    options = parameter["schema"].get("anyOf", [parameter["schema"]])
    assert sorted(option.get("type") for option in options) == ["null", "string"]
    assert not any("enum" in option or "const" in option for option in options)
    assert "422" in operation["responses"]
