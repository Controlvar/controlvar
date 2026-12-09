"""The alert hook receiver's rate-limit counter (#2217).

``POST /api/v1/safety/alerts/{hook_id}`` takes no sign-in: the hook's token,
in the ``X-Controlvar-Alert-Token`` header, is the one thing it reads. Its
counter is the address and the path, as for every route, plus a tag for the
header's value. So requests from the same address that do not carry the
hook's token never spend the budget of the alerts that do, and each token
value, no header included, is still limited on its own.

These rows send to a stand-in for the receiver behind the real middleware,
which counts with the in-memory limiter.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import List, Tuple

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.app.core.alert_hook_tokens import (
    TOKEN_MAX_LENGTH,
    generate_token,
    hash_token,
)
from backend.app.middleware.rate_limiter import (
    ALERT_HOOK_RECEIVER_PREFIX,
    ALERT_HOOK_TOKEN_HEADER,
    DEFAULT_RATE_LIMIT,
    NO_ALERT_TOKEN_TAG,
    RateLimitMiddleware,
    SlidingWindowRateLimiter,
    alert_token_tag,
)

pytestmark = [pytest.mark.unit]

LIMIT = DEFAULT_RATE_LIMIT[0]
OTHER_PATH = "/api/v1/experiments"


class _Counting(SlidingWindowRateLimiter):
    """The in-memory limiter, recording the name of every counter it is asked
    about."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: List[str] = []

    def is_allowed(self, key: str, limit: int, window_seconds: int):
        self.keys.append(key)
        return super().is_allowed(key, limit, window_seconds)


def _receiver(token: str) -> Tuple[TestClient, _Counting]:
    """A stand-in receiver that accepts only *token*, behind the limiter."""
    stub = FastAPI()

    @stub.post(ALERT_HOOK_RECEIVER_PREFIX + "{hook_id}")
    async def receive(hook_id: str, request: Request):
        if request.headers.get(ALERT_HOOK_TOKEN_HEADER) == token:
            return {"outcome": "acted"}
        return JSONResponse(status_code=401, content={"detail": "not recognised"})

    @stub.post(OTHER_PATH)
    async def other():
        return {}

    middleware = RateLimitMiddleware(stub, enabled=False)
    middleware._enabled = True
    counting = _Counting()
    middleware._limiter = counting
    return TestClient(middleware), counting


def _hook_path() -> str:
    return f"{ALERT_HOOK_RECEIVER_PREFIX}{uuid.uuid4()}"


def _post(client: TestClient, path: str, value=None):
    """POST with *value* as the token header: None sends no header, bytes are
    sent as they are."""
    if value is None:
        return client.post(path, json={})
    name = ALERT_HOOK_TOKEN_HEADER.lower().encode()
    raw = value if isinstance(value, bytes) else value.encode("latin-1")
    return client.post(
        path,
        content=b"{}",
        headers=[(b"content-type", b"application/json"), (name, raw)],
    )


SENDERS = {
    "a wrong token": lambda: generate_token(),
    "another hook's token": lambda: generate_token(),
    "no header": lambda: None,
    "an empty header": lambda: "",
    "an oversized header": lambda: "x" * (TOKEN_MAX_LENGTH + 1),
    "a header that is not ASCII": lambda: b"\xff" * 20,
}


@pytest.mark.regression
@pytest.mark.parametrize("sender", list(SENDERS), ids=list(SENDERS))
def test_requests_without_the_token_leave_its_budget_alone(sender):
    token = generate_token()
    client, _ = _receiver(token)
    path = _hook_path()
    value = SENDERS[sender]()
    codes = {_post(client, path, value).status_code for _ in range(LIMIT)}
    assert codes == {401}
    answer = _post(client, path, token)
    assert answer.status_code == 200, answer.text
    assert answer.headers["X-RateLimit-Remaining"] == str(LIMIT - 1)


@pytest.mark.parametrize(
    "sender", ["the token", "a wrong token", "no header", "an oversized header"]
)
def test_each_token_value_is_still_limited(sender):
    token = generate_token()
    client, _ = _receiver(token)
    path = _hook_path()
    value = token if sender == "the token" else SENDERS[sender]()
    codes = [_post(client, path, value).status_code for _ in range(LIMIT + 1)]
    assert 429 not in codes[:LIMIT]
    assert codes[LIMIT] == 429


def test_an_oversized_header_is_counted_with_no_header():
    client, _ = _receiver(generate_token())
    path = _hook_path()
    for _ in range(LIMIT):
        _post(client, path, "x" * (TOKEN_MAX_LENGTH + 1))
    assert _post(client, path, None).status_code == 429


def test_other_paths_are_counted_without_a_tag():
    client, counting = _receiver(generate_token())
    codes = [
        _post(client, OTHER_PATH, generate_token()).status_code
        for _ in range(LIMIT + 1)
    ]
    assert codes[:LIMIT] == [200] * LIMIT
    assert codes[LIMIT] == 429
    assert set(counting.keys) == {f"testclient:{OTHER_PATH}"}


@pytest.mark.regression
def test_no_counter_is_named_with_the_token_or_its_stored_digest():
    token = generate_token()
    wrong = generate_token()
    client, counting = _receiver(token)
    path = _hook_path()
    assert _post(client, path, token).status_code == 200
    assert _post(client, path, wrong).status_code == 401
    assert _post(client, path, None).status_code == 401
    assert len(counting.keys) == 3
    for sent in (token, wrong):
        for key in counting.keys:
            assert sent not in key
            assert sent[5:20] not in key
            assert hash_token(sent)[:16] not in key
            assert key.rsplit(":", 1)[1] not in hash_token(sent)
    right_key, wrong_key, none_key = counting.keys
    assert re.fullmatch(rf"testclient:{re.escape(path)}:[0-9a-f]{{16}}", right_key)
    assert re.fullmatch(rf"testclient:{re.escape(path)}:[0-9a-f]{{16}}", wrong_key)
    assert right_key != wrong_key
    assert none_key == f"testclient:{path}:{NO_ALERT_TOKEN_TAG}"
    assert right_key == f"testclient:{path}:{alert_token_tag(token)}"


def test_a_429_at_the_receiver_logs_neither_the_token_nor_its_tag(caplog):
    token = generate_token()
    client, _ = _receiver(token)
    path = _hook_path()
    caplog.set_level(logging.DEBUG)
    codes = [_post(client, path, token).status_code for _ in range(LIMIT + 1)]
    assert codes[LIMIT] == 429
    logged = caplog.text + "\n".join(str(r.__dict__) for r in caplog.records)
    assert "Rate limit exceeded" in logged
    assert token not in logged
    assert token[5:20] not in logged
    assert alert_token_tag(token) not in logged


def test_the_tagged_path_is_the_receivers_and_only_its():
    from backend.app.main import app

    hook_id = str(uuid.uuid4())
    assert app.url_path_for("receive_alert", hook_id=hook_id).startswith(
        ALERT_HOOK_RECEIVER_PREFIX
    )
    for name, params in (
        ("create_alert_hook", {}),
        ("list_alert_hooks", {}),
        ("get_alert_hook", {"hook_id": hook_id}),
        ("update_alert_hook", {"hook_id": hook_id}),
        ("delete_alert_hook", {"hook_id": hook_id}),
    ):
        assert not app.url_path_for(name, **params).startswith(
            ALERT_HOOK_RECEIVER_PREFIX
        ), name


def test_the_header_is_the_one_the_receiver_reads():
    from backend.app.api.v1.endpoints import alert_hooks

    assert ALERT_HOOK_TOKEN_HEADER.lower() == alert_hooks.ALERT_TOKEN_HEADER.lower()
