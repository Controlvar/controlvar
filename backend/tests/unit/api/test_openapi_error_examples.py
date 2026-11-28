"""The error examples in the OpenAPI document are the bodies the API sends.

Every error the API answers with is ``{"detail": ...}`` (a string, or a list
for a 422), except the bare 500 the server itself sends, which is the text
``Internal Server Error``. Some routers declared examples shaped
``{"error": {"status_code", "message"}}`` instead, which no route ever sent, so
a client written from the document looked for a key that was never there.

This reads ``app.openapi()``, not a committed snapshot.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

HTTP_METHODS = ("get", "put", "post", "delete", "patch", "options", "head")


@pytest.fixture(scope="module")
def openapi():
    from backend.app.main import app

    return app.openapi()


def _error_examples(openapi):
    """Yield (method, path, status, media type, example) for every 4xx/5xx example."""
    for path, item in openapi["paths"].items():
        for method in HTTP_METHODS:
            operation = item.get(method)
            if not operation:
                continue
            for status, response in operation.get("responses", {}).items():
                if not status.isdigit() or int(status) < 400:
                    continue
                for media, body in response.get("content", {}).items():
                    if "example" in body:
                        yield method, path, status, media, body["example"]


@pytest.mark.regression
def test_no_example_has_the_error_object_shape(openapi):
    wrong = [
        f"{method.upper()} {path} {status}"
        for method, path, status, _media, example in _error_examples(openapi)
        if isinstance(example, dict) and "error" in example
    ]
    assert wrong == [], f"{len(wrong)} examples use an `error` object: {wrong[:5]}"


@pytest.mark.regression
def test_every_json_error_example_is_a_detail_body(openapi):
    wrong = [
        f"{method.upper()} {path} {status}"
        for method, path, status, media, example in _error_examples(openapi)
        if media == "application/json"
        and not (isinstance(example, dict) and set(example) == {"detail"})
    ]
    assert wrong == [], f"{len(wrong)} examples are not a detail body: {wrong[:5]}"


@pytest.mark.regression
def test_a_declared_500_shows_both_bodies_it_can_send(openapi):
    """A failure a route catches is JSON ``detail``; an unhandled one is text."""
    seen = 0
    for path, item in openapi["paths"].items():
        for method in HTTP_METHODS:
            response = (item.get(method) or {}).get("responses", {}).get("500")
            if not response or "example" not in str(response.get("content", {})):
                continue
            seen += 1
            content = response["content"]
            assert set(content) == {"application/json", "text/plain"}, (method, path)
            assert content["text/plain"]["example"] == "Internal Server Error"
            assert list(content["application/json"]["example"]) == ["detail"]
    assert seen >= 30


@pytest.mark.regression
@pytest.mark.parametrize("method", ["get", "post"])
def test_flag_evaluate_401_is_the_missing_key_answer(openapi, method):
    responses = openapi["paths"]["/api/v1/feature-flags/evaluate/{flag_key}"][method][
        "responses"
    ]
    assert responses["401"]["content"]["application/json"]["example"] == {
        "detail": "API key missing"
    }
