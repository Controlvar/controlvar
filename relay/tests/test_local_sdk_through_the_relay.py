"""A Python SDK in local mode, pointed at the relay, evaluates locally.

The relay forwards ``GET /api/v1/sdk/ruleset`` to the server, so an SDK that
evaluates flags itself fetches the server's ruleset through it. If the relay
answered that path 404, the SDK would discard its ruleset and send every flag
to the server.

The SDK is sdk/python from this tree (the relay leg installs it), given a
transport that delivers each request to the relay's ASGI app; the relay's
upstream is a stub server that serves tests/sdk-contract/ruleset-vectors.json's
ruleset with an ETag and answers 304 to it. Every case the file marks
``must_local`` is answered locally, with the file's answer, and no flag check
reaches the server. While the server cannot be reached the relay answers 502,
which the SDK treats as a passing failure: it keeps the ruleset it holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import unquote, urlsplit

import httpx
import pytest
from controlvar import ExperimentationClient
from controlvar.evaluator import evaluate_locally, index_ruleset
from controlvar.local import RULESET_PATH, LocalEvaluation
from controlvar.transport import Response

pytestmark = [pytest.mark.unit]

VECTORS = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "tests"
        / "sdk-contract"
        / "ruleset-vectors.json"
    ).read_text(encoding="utf-8")
)
RULESET = VECTORS["ruleset"]
ETAG = f'"{RULESET["version"]}"'
RELAY_URL = "http://relay.example:8081"
SERVER_KEY = "server-side-key-1"


def stub_server(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == RULESET_PATH:
        if request.headers.get("if-none-match") == ETAG:
            return httpx.Response(304, headers={"ETag": ETAG})
        return httpx.Response(
            200,
            content=json.dumps(RULESET).encode(),
            headers={"ETag": ETAG, "Content-Type": "application/json"},
        )
    if path == "/api/v1/tracking/evaluations":
        return httpx.Response(202, json={"accepted": True})
    return httpx.Response(500, json={"detail": "not expected in this test"})


class ThroughTheRelay:
    """A controlvar Transport whose requests go to the relay's ASGI app."""

    def __init__(self, app: Any, call: Any) -> None:
        self.app = app
        self.call = call

    def send(
        self, method: str, url: str, headers: Dict[str, str], body: Any, timeout: float
    ) -> Response:
        parts = urlsplit(url)
        target = parts.path + ("?" + parts.query if parts.query else "")
        answer = self.call(
            self.app,
            method,
            target.encode("ascii"),
            headers=list(headers.items()),
            body=body or b"",
        )
        return Response(answer.status, dict(answer.headers), answer.body)


def requests_to(upstream: Any, path: str) -> List[httpx.Request]:
    return [r for r in upstream.requests if r.url.path == path]


def test_a_local_sdk_answers_every_local_case_from_the_ruleset_it_fetched_through_the_relay(
    relay, upstream, call
):
    upstream.reply = stub_server
    wrong = []
    with ExperimentationClient(
        RELAY_URL,
        SERVER_KEY,
        evaluation="local",
        transport=ThroughTheRelay(relay(), call),
    ) as client:
        assert client.ready(timeout_seconds=30)
        local = [case for case in VECTORS["cases"] if case.get("must_local")]
        assert len(local) == VECTORS["counts"]["must_local"]
        for case in local:
            result = client.get_feature_flag(
                case["flag"], case["user_id"], case["context"]
            )
            got = (result.source, result.enabled, result.reason)
            if got != (
                "local",
                case["expected"]["enabled"],
                case["expected"]["reason"],
            ):
                wrong.append((case["id"], got))
    assert wrong == []

    fetched = requests_to(upstream, RULESET_PATH)
    assert fetched and all(
        r.headers.get_list("x-api-key") == [SERVER_KEY] for r in fetched
    )
    assert [
        r.url.path for r in upstream.requests if "/feature-flags/" in r.url.path
    ] == []
    # The counts sent at close went through the relay too.
    assert requests_to(upstream, "/api/v1/tracking/evaluations")


def test_the_sdks_conditional_refresh_gets_the_servers_304_and_keeps_its_ruleset(
    relay, upstream, call
):
    upstream.reply = stub_server
    transport = ThroughTheRelay(relay(), call)
    errors: List[Any] = []

    def send(method: str, path: str, headers: Any, body: Any) -> Response:
        sent = {"X-API-Key": SERVER_KEY, **headers}
        return transport.send(method, RELAY_URL + path, sent, body, 5.0)

    local = LocalEvaluation(
        send=send,
        report=lambda error, operation: errors.append((operation, error)),
        refresh_interval_seconds=30,
        start=False,
    )
    try:
        local.refresh_once()
        first = local.status()
        local.refresh_once()
        second = local.status()
        case = next(c for c in VECTORS["cases"] if c.get("must_local"))
        answer = local.answer(case["flag"], case["user_id"], case["context"])
    finally:
        local.close()

    fetched = requests_to(upstream, RULESET_PATH)
    assert len(fetched) == 2
    assert "if-none-match" not in fetched[0].headers
    assert fetched[1].headers["if-none-match"] == ETAG
    assert errors == []
    assert first.ready and second.ready
    assert second.ruleset_version == first.ruleset_version == RULESET["version"]
    assert answer["enabled"] == case["expected"]["enabled"]


def test_while_the_server_cannot_be_reached_a_local_sdk_keeps_its_ruleset(
    relay, upstream, call
):
    upstream.reply = stub_server
    transport = ThroughTheRelay(relay(), call)
    errors: List[Any] = []

    def send(method: str, path: str, headers: Any, body: Any) -> Response:
        sent = {"X-API-Key": SERVER_KEY, **headers}
        return transport.send(method, RELAY_URL + path, sent, body, 5.0)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    local = LocalEvaluation(
        send=send,
        report=lambda error, operation: errors.append((operation, error)),
        refresh_interval_seconds=30,
        start=False,
    )
    try:
        local.refresh_once()
        upstream.reply = unreachable
        local.refresh_once()
        status = local.status()
        case = next(c for c in VECTORS["cases"] if c.get("must_local"))
        answer = local.answer(case["flag"], case["user_id"], case["context"])
    finally:
        local.close()

    # The refresh got the relay's 502, and so did the counts sent at close.
    assert [(operation, error.status) for operation, error in errors] == [
        ("refresh", 502),
        ("flush", 502),
    ]
    assert status.ready
    assert status.ruleset_version == RULESET["version"]
    assert answer["enabled"] == case["expected"]["enabled"]


def test_a_key_created_after_the_relays_last_poll_is_forwarded_then_answered_locally(
    relay, upstream, documents, call, tools
):
    """The relay answers only for a key in its list, and writes no 401 for one
    it does not hold yet: that key's checks are forwarded and the server
    answers them, so an SDK with it keeps evaluating locally. After the
    relay's next poll the list holds the key, and the relay answers it."""
    new_key = "created-after-the-poll-1"
    indexed = index_ruleset(RULESET)

    def the_server_evaluates(request: httpx.Request) -> httpx.Response:
        if not request.url.path.startswith("/api/v1/feature-flags/evaluate/"):
            return httpx.Response(500, json={"detail": "not expected in this test"})
        flag = unquote(request.url.path.rsplit("/", 1)[1])
        found = evaluate_locally(indexed, flag, request.url.params["user_id"], None)
        return httpx.Response(
            200,
            json={
                "key": flag,
                "enabled": found["enabled"],
                "value": found["value"],
                "value_type": found["value_type"],
                "config": None,
                "reason": found["reason"],
            },
        )

    documents.other = the_server_evaluates
    app = relay()
    tools.run(app.poller.poll_once)
    case = next(
        c
        for c in VECTORS["cases"]
        if c["must_local"] and c["context"] is None and c["user_id"].isalnum()
    )
    transport = ThroughTheRelay(app, call)

    def checks_sent() -> int:
        return len([r for r in upstream.requests if "/feature-flags/" in r.url.path])

    with (
        ExperimentationClient(
            RELAY_URL, new_key, evaluation="local", transport=transport
        ) as local_sdk,
        ExperimentationClient(RELAY_URL, new_key, transport=transport) as server_sdk,
    ):
        assert local_sdk.ready(timeout_seconds=30)
        first = server_sdk.get_feature_flag(case["flag"], case["user_id"])
        assert (first.enabled, first.reason) == (
            case["expected"]["enabled"],
            case["expected"]["reason"],
        )
        assert checks_sent() == 1
        assert app.answers.counters.forwarded_unlisted_key == 1
        assert (
            local_sdk.get_feature_flag(case["flag"], case["user_id"]).source == "local"
        )

        documents.keys = tools.keys_document(tools.CLIENT_KEY, new_key)
        tools.run(app.poller.poll_once)
        server_sdk.clear_cache()
        second = server_sdk.get_feature_flag(case["flag"], case["user_id"])
        assert (second.enabled, second.reason) == (first.enabled, first.reason)
        assert checks_sent() == 1
        assert app.answers.counters.answered_locally == 1
        assert (
            local_sdk.get_feature_flag(case["flag"], case["user_id"]).source == "local"
        )
        assert local_sdk.status().ready
