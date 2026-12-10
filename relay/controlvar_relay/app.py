"""The flag relay's ASGI application.

Every request is matched against :data:`controlvar_relay.paths.PATHS` on its
raw path, byte for byte (Starlette's router matches the decoded path, so the
relay does its own matching). A request that matches an ``ANSWER`` row is
answered from the server's ruleset when the relay can be sure of the server's
answer (:mod:`controlvar_relay.answers`); it and every request that matches a
``FORWARD`` row are otherwise sent on to the server
(:mod:`controlvar_relay.forward`) and the server's answer comes back. The
relay itself answers only these:

* 200 with a flag check's answer, from its ruleset.
* ``/health/live``, ``/health/ready`` and ``/health`` (:mod:`controlvar_relay.health`).
* 404 with :data:`NOT_FORWARDED` for a path or method not in the table, the
  refused row, a ``{name}`` segment it will not pass on (empty, ``.`` or
  ``..``, or holding a slash, a backslash or an encoded dot, at any depth of
  percent-encoding, or one of its row's ``NOT_NAMES``), any path with ``//``
  or a dot segment, and a request target httpx would change. The answer
  repeats nothing from the request. A local answer comes only for a request
  that passed all of these.
* 413 for a body over the server's limit, declared or counted.
* 502 when nothing reached the server, or its answer was larger than
  ``forward.MAX_ANSWER_BYTES`` or compressed in a way the relay does not read;
  504 once something may have reached it.
* 200 to a CORS preflight from a listed origin for an answered or forwarded row.

The relay writes no 401 or 403: a request without a key, or with a key the
relay's list does not hold, is forwarded, and the server answers it.

While it serves, one task polls the server (:mod:`controlvar_relay.polls`) and
sends the counts of its own answers (:mod:`controlvar_relay.reports`); when it
stops, it sends them once more.

Each request is logged as one line: the method, the matched template (never the
raw path or its query), the status, :data:`LOCAL` or :data:`FORWARDED`, and
the time taken.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import unquote_to_bytes

import httpx
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse, Response

from controlvar_relay import forward, health
from controlvar_relay.answers import Answers
from controlvar_relay.paths import ANSWER, FORWARD, NOT_NAMES, PATHS
from controlvar_relay.polls import Clock, Poller
from controlvar_relay.reports import FLUSH_INTERVAL_SECONDS, Reporter
from controlvar_relay.settings import Settings
from controlvar_relay.store import Store

Scope = Dict[str, Any]
Message = Dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

logger = logging.getLogger("controlvar_relay")

NOT_FORWARDED = (
    "The flag relay does not answer or forward this path."
    " Send it to the Controlvar server."
)
#: The template a log line names for a request that matched no row.
NOT_LISTED = "(not listed)"
#: A log line's word: the relay answered the request itself (from its
#: ruleset, health, or its own 404 or 413), or sent it to the server.
LOCAL = "local"
FORWARDED = "forwarded"
#: The rows the relay may send to the server.
FORWARDABLE = frozenset({FORWARD, ANSWER})

#: CORS, for a listed origin: the server's own choices, narrowed to what the
#: forwarded paths use. Credentials are never allowed.
CORS_METHODS = ("GET", "POST")
#: The request headers a page may send: the two the SDKs need, and the
#: CORS-safelisted ones the server also names.
CORS_REQUEST_HEADERS = (
    "Accept",
    "Accept-Language",
    "Content-Language",
    "Content-Type",
    "X-API-Key",
)
#: The answer headers a page may read: those the server exposes that the
#: forwarded paths send.
CORS_EXPOSED_HEADERS = (
    "X-Request-ID",
    "Retry-After",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Window",
)
CORS_MAX_AGE = 600

_PARAM = object()
_UNRESERVED = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
#: RFC 3986 ``pchar``: what a path segment may hold, ``%`` for its escapes.
_PCHAR = frozenset(_UNRESERVED + b"!$&'()*+,;=:@%")
#: RFC 3986 ``query``.
_QUERY = _PCHAR | frozenset(b"/?")
_HEX = frozenset(b"0123456789abcdefABCDEF")
#: Rounds of percent-decoding a ``{name}`` segment must settle within.
_DECODE_ROUNDS = 4


@dataclass(frozen=True)
class Row:
    method: str
    template: str
    action: str
    segments: Tuple[Any, ...]
    #: Names its ``{name}`` segment may not take (``NOT_NAMES``), decoded.
    not_names: FrozenSet[bytes] = frozenset()


_NOT_NAMES = {
    (method, template): frozenset(name.encode("ascii") for name in names)
    for method, template, names in NOT_NAMES
}

ROWS = tuple(
    Row(
        method,
        template,
        action,
        tuple(
            _PARAM if part.startswith("{") else part.encode("ascii")
            for part in template.split("/")[1:]
        ),
        _NOT_NAMES.get((method, template), frozenset()),
    )
    for method, template, action in PATHS
)


def _escapes_ok(raw: bytes) -> bool:
    """Every ``%`` starts an escape of two hex digits."""
    i = raw.find(b"%")
    while i != -1:
        if len(raw) < i + 3 or raw[i + 1] not in _HEX or raw[i + 2] not in _HEX:
            return False
        i = raw.find(b"%", i + 3)
    return True


def _name_ok(segment: bytes) -> bool:
    """Whether a ``{name}`` segment may be passed on as it is."""
    if segment in (b"", b".", b"..") or not set(segment) <= _PCHAR:
        return False
    if not _escapes_ok(segment):
        return False
    lower = segment.lower()
    if b"%2f" in lower or b"%2e" in lower or b"%5c" in lower:
        return False
    # Decoded once, or again by any later hop, it must stay one segment that
    # is not a dot segment.
    value = segment
    for _ in range(_DECODE_ROUNDS):
        decoded = unquote_to_bytes(value)
        if b"/" in decoded or b"\\" in decoded or decoded in (b"", b".", b".."):
            return False
        if decoded == value:
            return True
        value = decoded
    return False


def _decodings(segment: bytes) -> List[bytes]:
    """*segment* and each percent-decoding of it, until it settles."""
    found = [segment]
    for _ in range(_DECODE_ROUNDS):
        decoded = unquote_to_bytes(found[-1])
        if decoded == found[-1]:
            break
        found.append(decoded)
    return found


def _name_allowed(row: Row, segment: bytes) -> bool:
    if not _name_ok(segment):
        return False
    return not row.not_names.intersection(_decodings(segment))


def match(method: Optional[str], raw_path: Optional[bytes]) -> Optional[Row]:
    """The row for *method* and *raw_path*, or None."""
    if not method or not raw_path or not raw_path.startswith(b"/api/v1/"):
        return None
    segments = raw_path.split(b"/")[1:]
    if any(part in (b"", b".", b"..") for part in segments):
        return None
    for row in ROWS:
        if row.method != method or len(row.segments) != len(segments):
            continue
        if all(
            _name_allowed(row, part) if expected is _PARAM else part == expected
            for expected, part in zip(row.segments, segments)
        ):
            return row
    return None


def _query_ok(query: bytes) -> bool:
    return set(query) <= _QUERY and _escapes_ok(query)


class _TooLarge(Exception):
    pass


class _Disconnected(Exception):
    pass


async def _read_body(headers: Headers, receive: Receive) -> bytes:
    """The whole request body. Raises :class:`_TooLarge` over the limit,
    declared or counted, and :class:`_Disconnected` when the client left."""
    declared = headers.get("content-length", "").strip()
    if declared.isdigit() and int(declared) > forward.MAX_BODY_BYTES:
        raise _TooLarge
    chunks: List[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise _Disconnected
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > forward.MAX_BODY_BYTES:
            raise _TooLarge
        chunks.append(chunk)
        if not message.get("more_body", False):
            return b"".join(chunks)


def _cors_answer_headers(origin: Optional[str]) -> List[forward.Header]:
    if origin is None:
        return []
    return [
        (b"access-control-allow-origin", origin.encode("latin-1")),
        (b"access-control-expose-headers", ", ".join(CORS_EXPOSED_HEADERS).encode()),
        (b"vary", b"Origin"),
    ]


class RelayApp:
    """The relay (:func:`create_app`).

    *transport* is the httpx transport requests go out on; tests pass an
    ``httpx.MockTransport``, or an ``httpx.ASGITransport`` around the server.
    *clock* and *uniform* (the polls' jitter) are for tests.
    """

    def __init__(
        self,
        settings: Settings,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Optional[Clock] = None,
        uniform: Optional[Callable[[float, float], float]] = None,
    ) -> None:
        self.settings = settings
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0)
        self.clock = clock or Clock()
        # httpx logs each request's whole URL, query included, at INFO.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        store = (
            Store(settings.data_dir, settings.api_url, settings.server_key)
            if settings.data_dir
            else None
        )
        self.poller = Poller(settings, self.transport, store, self.clock, uniform)
        self.reporter = Reporter(settings, self.transport, self.clock)
        self.answers = Answers(self.poller, self.reporter, self.clock)
        self._background: Optional["asyncio.Task[None]"] = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
        elif scope["type"] == "http":
            started = time.monotonic()
            template, status, word = await self._http(scope, receive, send)
            logger.info(
                "%s %s %d %s %.1f ms",
                scope["method"],
                template,
                status,
                word,
                (time.monotonic() - started) * 1000,
            )
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1000})

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                self._background = asyncio.get_running_loop().create_task(self.run())
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await self.stop()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def run(self) -> None:
        """Poll the server and send the counts, each on its own timetable,
        until cancelled. Neither ever raises."""
        clock = self.clock
        next_poll = clock.monotonic()
        next_flush = next_poll + FLUSH_INTERVAL_SECONDS
        while True:
            now = clock.monotonic()
            if now >= next_poll:
                next_poll = clock.monotonic() + await self.poller.cycle()
            if now >= next_flush:
                await self.reporter.flush()
                next_flush = clock.monotonic() + FLUSH_INTERVAL_SECONDS
            await asyncio.sleep(
                max(0.0, min(next_poll, next_flush) - clock.monotonic())
            )

    async def stop(self) -> None:
        """Stop polling, send the last counts once, and close the transport."""
        task, self._background = self._background, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.reporter.flush()
        await self.transport.aclose()

    async def _http(
        self, scope: Scope, receive: Receive, send: Send
    ) -> Tuple[str, int, str]:
        method = scope["method"]
        raw_path = scope.get("raw_path")
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin not in self.settings.cors_origins:
            origin = None

        async def answer(status: int, detail: str, close: bool = False) -> None:
            response = JSONResponse({"detail": detail}, status_code=status)
            if close:
                response.raw_headers.append((b"connection", b"close"))
            response.raw_headers += _cors_answer_headers(origin)
            await response(scope, receive, send)

        if method == "OPTIONS":
            template, status = await self._preflight(
                scope, receive, send, headers, origin
            )
            return template, status, LOCAL

        if raw_path in health.PATHS:
            return await self._health(method, raw_path, scope, receive, send)

        row = match(method, raw_path)
        if row is None or row.action not in FORWARDABLE:
            await answer(404, NOT_FORWARDED)
            return (row.template if row else NOT_LISTED), 404, LOCAL

        query = scope.get("query_string", b"")
        request_target = forward.target(raw_path, query)
        url = (
            forward.upstream_url(self.settings.api_url, request_target)
            if _query_ok(query)
            else None
        )
        if url is None:
            await answer(404, NOT_FORWARDED)
            return NOT_LISTED, 404, LOCAL

        try:
            body = await _read_body(headers, receive)
        except _TooLarge:
            await answer(413, forward.TOO_LARGE, close=True)
            return row.template, 413, LOCAL
        except _Disconnected:
            return row.template, 499, LOCAL

        if row.action == ANSWER:
            try:
                content = self.answers.answer(
                    method,
                    row.template,
                    raw_path,
                    query,
                    scope.get("headers", ()),
                    body,
                )
            except Exception as exc:
                # Never a wrong answer: the server is asked instead.
                logger.warning("%s %s: %s", method, row.template, type(exc).__name__)
                content = None
            if content is not None:
                response = JSONResponse(content)
                response.raw_headers += _cors_answer_headers(origin)
                await response(scope, receive, send)
                return row.template, 200, LOCAL

        client = scope.get("client")
        upstream_headers = forward.request_headers(
            scope.get("headers", ()),
            self.settings.server_host,
            client[0] if client else None,
        )
        try:
            status, answer_headers, answer_content = await forward.send(
                self.transport,
                method,
                url,
                upstream_headers,
                body,
                self.settings.timeout_seconds,
            )
        except Exception as exc:
            logger.warning("%s %s: %s", method, row.template, type(exc).__name__)
            if isinstance(exc, forward.NOTHING_SENT):
                await answer(502, forward.UNREACHABLE)
                return row.template, 502, FORWARDED
            if isinstance(exc, forward.AnswerTooLarge):
                await answer(502, forward.ANSWER_TOO_LARGE)
                return row.template, 502, FORWARDED
            if isinstance(exc, forward.AnswerCoding):
                await answer(502, forward.ANSWER_CODING)
                return row.template, 502, FORWARDED
            await answer(504, forward.NO_ANSWER)
            return row.template, 504, FORWARDED

        response = Response(answer_content, status_code=status)
        response.raw_headers += forward.response_headers(answer_headers)
        response.raw_headers += _cors_answer_headers(origin)
        await response(scope, receive, send)
        return row.template, status, FORWARDED

    async def _health(
        self, method: str, path: bytes, scope: Scope, receive: Receive, send: Send
    ) -> Tuple[str, int, str]:
        if method != "GET":
            response = JSONResponse({"detail": NOT_FORWARDED}, status_code=404)
            await response(scope, receive, send)
            return path.decode("ascii"), 404, LOCAL
        status, content = health.answer(
            path, self.poller, self.answers.counters, self.reporter
        )
        response = JSONResponse(content, status_code=status)
        response.raw_headers.append((b"cache-control", b"no-store"))
        await response(scope, receive, send)
        return path.decode("ascii"), status, LOCAL

    async def _preflight(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        headers: Headers,
        origin: Optional[str],
    ) -> Tuple[str, int]:
        row = match(headers.get("access-control-request-method"), scope.get("raw_path"))
        allowed = {name.lower() for name in CORS_REQUEST_HEADERS}
        wanted = headers.get("access-control-request-headers", "")
        headers_ok = all(
            name.strip().lower() in allowed
            for name in wanted.split(",")
            if name.strip()
        )
        if (
            origin is None
            or row is None
            or row.action not in FORWARDABLE
            or not headers_ok
        ):
            response: Response = JSONResponse(
                {"detail": NOT_FORWARDED}, status_code=404
            )
            await response(scope, receive, send)
            return (row.template if row else NOT_LISTED), 404
        response = PlainTextResponse("OK", status_code=200)
        response.raw_headers += [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"access-control-allow-methods", ", ".join(CORS_METHODS).encode()),
            (b"access-control-allow-headers", ", ".join(CORS_REQUEST_HEADERS).encode()),
            (b"access-control-max-age", str(CORS_MAX_AGE).encode()),
            (b"vary", b"Origin"),
        ]
        await response(scope, receive, send)
        return row.template, 200


def create_app(
    settings: Settings,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    clock: Optional[Clock] = None,
    uniform: Optional[Callable[[float, float], float]] = None,
) -> RelayApp:
    return RelayApp(settings, transport, clock, uniform)
