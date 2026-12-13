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

``Documents`` is the server's side of the relay's polls: a key list and a
ruleset (tests/sdk-contract/ruleset-vectors.json's by default), served with
their ETags and a 304 to a matching ``If-None-Match``. By default it answers
the ruleset poll's ``?schema=2`` with that schema 1 ruleset, as a server older
than 0.51.0 does; with ``ruleset_2`` set, it answers exactly ``?schema=2``
with that document, as a newer server does, and any other query with
``ruleset``. ``FakeClock`` is the time the relay reads, moved by hand.

In the backend's environment the Python SDK is not installed: run these with
sdk/python on ``PYTHONPATH``. The relay leg installs it from the same tree.
"""

from __future__ import annotations

import hashlib
import json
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
#: The relay's own key (CONTROLVAR_SERVER_KEY) and an application's.
SERVER_KEY = "relay-own-key-0001"
CLIENT_KEY = "client-key-1"
VECTORS_FILE = RELAY.parent / "tests" / "sdk-contract" / "ruleset-vectors.json"
VECTORS_2_FILE = RELAY.parent / "tests" / "sdk-contract" / "ruleset-vectors-2.json"
KEYS_PATH = "/api/v1/sdk/relay/keys"
RULESET_PATH = "/api/v1/sdk/ruleset"
EVALUATIONS_PATH = "/api/v1/tracking/evaluations"


def vectors() -> Dict[str, Any]:
    return json.loads(VECTORS_FILE.read_text(encoding="utf-8"))


def vectors_2() -> Dict[str, Any]:
    return json.loads(VECTORS_2_FILE.read_text(encoding="utf-8"))


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def keys_document(
    *keys: str,
    environment: str = "production",
    expires: Optional[Dict[str, Optional[str]]] = None,
) -> Dict[str, Any]:
    """The server's key list holding *keys*."""
    expires = expires or {}
    entries = sorted(
        ({"hash": key_hash(k), "expires_at": expires.get(k)} for k in keys),
        key=lambda entry: entry["hash"],
    )
    content = {"environment": environment, "keys": entries}
    version = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return {**content, "version": version}


class Documents:
    """The server's two documents for the relay's polls, and what it did."""

    def __init__(
        self,
        keys: Optional[Dict[str, Any]] = None,
        ruleset: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.keys = keys if keys is not None else keys_document(CLIENT_KEY)
        self.ruleset = ruleset if ruleset is not None else vectors()["ruleset"]
        #: The answer to exactly ``?schema=2``, when set.
        self.ruleset_2: Optional[Dict[str, Any]] = None
        #: The reports the server received, parsed.
        self.reports: List[Dict[str, Any]] = []
        #: Answers for any other request (an evaluate the relay forwards).
        self.other: Callable[[Any], Any] = lambda request: _response(
            200, {"forwarded": True}
        )

    def reply(self, request: Any) -> Any:
        path = request.url.path
        if request.method == "GET" and path in (KEYS_PATH, RULESET_PATH):
            document = self.keys if path == KEYS_PATH else self.ruleset
            if (
                path == RULESET_PATH
                and self.ruleset_2 is not None
                and request.url.query == b"schema=2"
            ):
                document = self.ruleset_2
            etag = f'"{document["version"]}"'
            if request.headers.get("if-none-match") == etag:
                return _response(304, None, {"ETag": etag})
            return _response(200, document, {"ETag": etag})
        if request.method == "POST" and path == EVALUATIONS_PATH:
            report = json.loads(request.content)
            self.reports.append(report)
            accepted = sum(entry["count"] for entry in report["evaluations"])
            return _response(201, {"accepted": accepted, "errors": []})
        return self.other(request)


def _response(status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> Any:
    import httpx

    content = b"" if body is None else json.dumps(body).encode()
    return httpx.Response(
        status,
        content=content,
        headers={"Content-Type": "application/json", **(headers or {})},
    )


class FakeClock:
    """A clock the test moves: monotonic seconds and wall seconds."""

    def __init__(self, wall: float = 1_796_000_000.0) -> None:
        self.mono = 1000.0
        self.now = wall

    def monotonic(self) -> float:
        return self.mono

    def wall(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.now += seconds

    def clock(self) -> Any:
        from controlvar_relay.polls import Clock

        return Clock(monotonic=self.monotonic, wall=self.wall)


def run(coroutine_function: Callable[..., Any], *args: Any) -> Any:
    """One coroutine on a new event loop."""
    import anyio

    return anyio.run(coroutine_function, *args)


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
        return unread(self.reply(request))

    @property
    def only(self) -> Any:
        """The one request the server received."""
        assert len(self.requests) == 1, len(self.requests)
        return self.requests[0]


def unread(response: Any) -> Any:
    """*response* as a transport hands it over: its body as sent, not read
    yet. httpx reads (and decompresses) a Response built with ``content=`` or
    ``json=`` at once, which no real transport does."""
    import httpx

    if not isinstance(response.stream, httpx.ByteStream):
        return response
    return httpx.Response(
        response.status_code,
        headers=response.headers.raw,
        stream=httpx.ByteStream(b"".join(response.stream)),
    )


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def tools() -> Any:
    """This module's helpers, for tests (a conftest is not imported by name:
    another one may hold that name in the same run)."""
    import types

    return types.SimpleNamespace(
        API_URL=API_URL,
        SERVER_KEY=SERVER_KEY,
        CLIENT_KEY=CLIENT_KEY,
        KEYS_PATH=KEYS_PATH,
        RULESET_PATH=RULESET_PATH,
        EVALUATIONS_PATH=EVALUATIONS_PATH,
        Documents=Documents,
        FakeClock=FakeClock,
        keys_document=keys_document,
        key_hash=key_hash,
        vectors=vectors,
        vectors_2=vectors_2,
        environ=environ,
        run=run,
        request=asgi_request,
    )


def environ(**settings: str) -> Dict[str, str]:
    """The settings every test relay starts from, with *settings* over them."""
    return {
        "CONTROLVAR_API_URL": API_URL,
        "CONTROLVAR_SERVER_KEY": SERVER_KEY,
        **settings,
    }


@pytest.fixture
def relay(upstream: Upstream) -> Callable[..., Any]:
    """``relay(**settings)``: a relay in front of ``upstream``. ``clock`` and
    ``uniform`` keyword arguments go to the app, not the settings."""
    from controlvar_relay.app import create_app
    from controlvar_relay.settings import Settings

    def build(clock: Any = None, uniform: Any = None, **settings: str) -> Any:
        return create_app(
            Settings.from_environ(environ(**settings)),
            transport=upstream.transport,
            clock=clock,
            uniform=uniform,
        )

    return build


@pytest.fixture
def documents(upstream: Upstream) -> Documents:
    """The server's documents, served by ``upstream``."""
    served = Documents()
    upstream.reply = served.reply
    return served


@pytest.fixture
def primed(relay: Callable[..., Any], documents: Documents) -> Callable[..., Any]:
    """``primed(**settings)``: a relay that has polled ``documents`` once."""

    def build(**settings: Any) -> Any:
        app = relay(**settings)
        run(app.poller.poll_once)
        assert app.poller.usable() is not None
        return app

    return build


async def asgi_request(
    app: Any,
    method: str,
    target: bytes,
    headers: Iterable[Tuple[str, str]] = (),
    body: bytes = b"",
    chunks: Optional[Sequence[bytes]] = None,
    peer: Optional[str] = PEER,
) -> Answer:
    """One request to *app*, delivered as uvicorn delivers it, on the
    running event loop."""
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

    await app(scope, receive, send)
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


def asgi_call(app: Any, method: str, target: bytes, **request: Any) -> Answer:
    """:func:`asgi_request` on a new event loop."""
    import anyio

    async def go() -> Answer:
        return await asgi_request(app, method, target, **request)

    return anyio.run(go)


@pytest.fixture
def call() -> Callable[..., Answer]:
    return asgi_call
