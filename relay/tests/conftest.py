"""relay/tests: puts relay/ on ``sys.path`` and drives the relay over ASGI.

The repository-root conftest.py puts the repository root on ``sys.path``, not
relay/, and the relay is not installed in the relay leg of sdk-unit-tests.yml
(only its pins and the Python SDK are), so ``controlvar_relay`` is imported
from here. This module imports only pytest and the standard library; the
fixtures import httpx and anyio when they run.

``upstream`` is the server: an ``httpx.MockTransport`` that records every
request it receives and answers with ``upstream.reply(request)``. ``call``
sends one request to the relay as uvicorn would deliver it (raw path bytes,
the body in the chunks given, the client's own address) and returns the
answer, so a test controls exactly the bytes a client sends.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import pytest

RELAY = Path(__file__).resolve().parents[1]
if str(RELAY) not in sys.path:
    sys.path.insert(0, str(RELAY))

API_URL = "http://controlvar-api.internal:8000"
#: The address every test client connects from.
PEER = "203.0.113.7"


class Answer:
    """The relay's answer: status, headers (lower-case names) and body."""

    def __init__(
        self, status: int, headers: List[Tuple[str, str]], body: bytes
    ) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> Optional[str]:
        values = self.all(name)
        return values[0] if values else None

    def all(self, name: str) -> List[str]:
        return [value for key, value in self.headers if key == name.lower()]

    def names(self) -> List[str]:
        return [key for key, _ in self.headers]

    def json(self) -> Any:
        import json

        return json.loads(self.body)


class Upstream:
    """The server behind the relay, as an httpx transport."""

    def __init__(self) -> None:
        import httpx

        self.requests: List[Any] = []
        self.reply: Callable[[Any], Any] = lambda request: httpx.Response(
            200, json={"ok": True}
        )
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: Any) -> Any:
        request.read()
        self.requests.append(request)
        return self.reply(request)

    @property
    def only(self) -> Any:
        """The one request the server received."""
        assert len(self.requests) == 1, len(self.requests)
        return self.requests[0]


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def relay(upstream: Upstream) -> Callable[..., Any]:
    """``relay(**settings)``: a relay in front of ``upstream``."""
    from controlvar_relay.app import create_app
    from controlvar_relay.settings import Settings

    def build(**settings: str) -> Any:
        environ = {"CONTROLVAR_API_URL": API_URL}
        environ.update(settings)
        return create_app(Settings.from_environ(environ), transport=upstream.transport)

    return build


def asgi_call(
    app: Any,
    method: str,
    target: bytes,
    headers: Iterable[Tuple[str, str]] = (),
    body: bytes = b"",
    chunks: Optional[Sequence[bytes]] = None,
    peer: Optional[str] = PEER,
) -> Answer:
    """One request to *app*, delivered as uvicorn delivers it."""
    import anyio

    raw_path, _, query = target.partition(b"?")
    scope: Dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": raw_path.decode("latin-1"),
        "raw_path": raw_path,
        "query_string": query,
        "root_path": "",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers
        ],
        "client": (peer, 50000) if peer else None,
        "server": ("127.0.0.1", 8081),
    }
    parts = list(chunks) if chunks is not None else [body]
    incoming = [
        {"type": "http.request", "body": part, "more_body": i < len(parts) - 1}
        for i, part in enumerate(parts)
    ]
    sent: List[Dict[str, Any]] = []

    async def receive() -> Dict[str, Any]:
        if incoming:
            return incoming.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: Dict[str, Any]) -> None:
        sent.append(message)

    anyio.run(app, scope, receive, send)
    start = sent[0]
    assert start["type"] == "http.response.start", sent
    return Answer(
        start["status"],
        [
            (name.decode("latin-1").lower(), value.decode("latin-1"))
            for name, value in start["headers"]
        ],
        b"".join(m.get("body", b"") for m in sent[1:]),
    )


@pytest.fixture
def call() -> Callable[..., Answer]:
    return asgi_call
