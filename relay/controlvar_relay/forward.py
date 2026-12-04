"""One request passed on to the Controlvar server, and its answer passed back.

The relay sends exactly one request upstream for each request it forwards: no
retry (a 429 comes back with its ``Retry-After``), no redirect followed, no
cookie kept. It talks to an httpx *transport*, not a client, so nothing a
client adds (default headers, a cookie jar, proxies or credentials from the
environment) can reach the request.

What goes upstream: the method, the raw path and query string and the body
bytes, unchanged; from the client's headers only ``X-API-Key``,
``Content-Type``, ``Accept``, ``If-None-Match`` and ``User-Agent``; ``Host``
from the relay's settings; ``X-Forwarded-For`` with the client's address
appended; and ``Content-Length``, computed from the body.

What comes back: the status, body and headers unchanged, except the hop-by-hop
headers and every ``Access-Control-*`` header, which are dropped, and
``Content-Encoding`` and ``Content-Length``, which describe the body the relay
sends (decoded, with its own length).

An answer is read as it arrives (:func:`read_capped`): its bytes as sent, and,
when it is compressed with gzip or deflate, those decompressed by the relay
itself, one layer and no more, never more than :data:`MAX_ANSWER_BYTES` past
what it has read. One larger than that, compressed or decompressed, is not
passed on: the client gets 502 with :data:`ANSWER_TOO_LARGE`. Nor is one
compressed more than once or with any other coding: 502 with
:data:`ANSWER_CODING`.
"""

from __future__ import annotations

import zlib
from typing import Any, List, Optional, Sequence, Tuple

import httpx

Header = Tuple[bytes, bytes]

#: The largest request body the relay forwards, the server's own limit
#: (``MAX_REQUEST_BODY_SIZE`` in backend/app/main.py). A larger one is answered
#: 413 with the server's sentence.
MAX_BODY_BYTES = 5 * 1024 * 1024
TOO_LARGE = f"Request body larger than {MAX_BODY_BYTES} bytes"
#: 502: the request never left the relay.
UNREACHABLE = "The flag relay could not reach the Controlvar server. Nothing was sent."
#: 504: the request may have reached the server.
NO_ANSWER = (
    "The Controlvar server did not answer the flag relay in time."
    " The request may have been stored."
)
#: The largest answer body the relay reads from the server, decoded, counted
#: as it is read: a forwarded answer, or the answer to one of the relay's own
#: polls. 8 MiB: some 240 times the ruleset of 172 flags in
#: tests/sdk-contract/ruleset-vectors.json.
MAX_ANSWER_BYTES = 8 * 1024 * 1024
#: 502: the server answered, with more than the relay passes on.
ANSWER_TOO_LARGE = (
    f"The Controlvar server's answer is larger than {MAX_ANSWER_BYTES} bytes,"
    " the most the flag relay passes on."
)
#: 502: the server answered, compressed in a way the relay does not read.
ANSWER_CODING = (
    "The Controlvar server's answer is compressed more than once, or not with"
    " gzip or deflate, so the flag relay does not pass it on."
)
#: The content codings the relay decompresses, one layer at most, and zlib's
#: window bits for each (deflate is tried as zlib data, then as raw deflate,
#: as httpx reads it).
DECOMPRESSED = {
    "gzip": zlib.MAX_WBITS | 16,
    "x-gzip": zlib.MAX_WBITS | 16,
    "deflate": zlib.MAX_WBITS,
}

#: The client's request headers the relay passes on (lower case).
FORWARDED_REQUEST_HEADERS = frozenset(
    {"accept", "content-type", "if-none-match", "user-agent", "x-api-key"}
)
#: Headers that describe one connection, not the message (RFC 9110 7.6.1).
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
#: Answer headers the relay writes itself, for the bytes it sends.
RECOMPUTED = frozenset({"content-encoding", "content-length"})

#: Raised before any byte of the request was sent: answered 502. Every other
#: error once sending began is answered 504.
NOTHING_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class AnswerTooLarge(Exception):
    """The answer's body, as sent or decompressed, is longer than
    :data:`MAX_ANSWER_BYTES`."""


class AnswerCoding(Exception):
    """The answer is compressed more than once, or with a coding the relay
    does not decompress."""


def _coding(response: httpx.Response) -> Optional[str]:
    """The answer's one content coding the relay decompresses, or None for
    none. Raises :class:`AnswerCoding` for any other."""
    codings = [
        value.strip().lower()
        for value in response.headers.get_list("content-encoding", split_commas=True)
    ]
    codings = [coding for coding in codings if coding and coding != "identity"]
    if not codings:
        return None
    if len(codings) > 1 or codings[0] not in DECOMPRESSED:
        raise AnswerCoding
    return codings[0]


#: The most zlib is asked for at once.
_STEP = 64 * 1024


def _decompress(decompressor: Any, data: bytes, budget: int) -> bytes:
    try:
        return decompressor.decompress(data, budget)
    except zlib.error as exc:
        raise httpx.DecodingError(
            f"The answer's compressed body is not valid: {exc}"
        ) from exc


def _inflate(decompressor: Any, data: bytes, room: int) -> List[bytes]:
    """What *data* decompresses to, asked of zlib :data:`_STEP` bytes at a
    time. Stops once the output passes *room*: the caller then refuses it."""
    pieces: List[bytes] = []
    total = 0
    while True:
        ask = min(_STEP, room - total + 1)
        out = _decompress(decompressor, data, ask)
        pieces.append(out)
        total += len(out)
        data = decompressor.unconsumed_tail
        if total > room or (len(out) < ask and not data):
            return pieces


async def read_capped(response: httpx.Response, limit: int = MAX_ANSWER_BYTES) -> bytes:
    """*response*'s body, read a chunk at a time as it arrives.

    The bytes as sent are counted against *limit*, and so, when the answer is
    compressed, are the bytes decompressed from them: zlib is asked for
    :data:`_STEP` bytes at a time and never past one byte beyond what is left,
    so memory stays within the limit whatever the compression. Raises
    :class:`AnswerTooLarge` once past *limit*, without reading the rest, and
    :class:`AnswerCoding` before reading anything for an answer compressed
    more than once or with another coding.
    """
    coding = _coding(response)
    decompressor = zlib.decompressobj(DECOMPRESSED[coding]) if coding else None
    first = True
    chunks: List[bytes] = []
    pending = bytearray()
    sent = size = 0
    async for data in response.aiter_raw():
        if not data:
            continue
        sent += len(data)
        if sent > limit:
            raise AnswerTooLarge
        if decompressor is not None and decompressor.eof:
            continue
        if decompressor is None:
            pieces = [data]
        elif first and coding == "deflate":
            try:
                pieces = _inflate(decompressor, data, limit - size)
            except httpx.DecodingError:
                # Not zlib data: raw deflate, as httpx reads it.
                decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                pieces = _inflate(decompressor, data, limit - size)
        else:
            pieces = _inflate(decompressor, data, limit - size)
        first = False
        for out in pieces:
            size += len(out)
            if size > limit:
                raise AnswerTooLarge
            if len(out) >= _STEP:
                if pending:
                    chunks.append(bytes(pending))
                    pending.clear()
                chunks.append(out)
            else:
                pending += out
                if len(pending) >= _STEP:
                    chunks.append(bytes(pending))
                    pending.clear()
    if decompressor is not None:
        try:
            out = decompressor.flush()
        except zlib.error as exc:
            raise httpx.DecodingError(
                f"The answer's compressed body is not valid: {exc}"
            ) from exc
        size += len(out)
        if size > limit:
            raise AnswerTooLarge
        pending += out
    chunks.append(bytes(pending))
    return b"".join(chunks)


def target(raw_path: bytes, query: bytes) -> bytes:
    """The request target as the client sent it: raw path, then ``?query``."""
    return raw_path + (b"?" + query if query else b"")


def upstream_url(api_url: str, request_target: bytes) -> Optional[httpx.URL]:
    """The server's URL for *request_target*, or None when httpx would send any
    other bytes than these (it encodes some characters and removes dot
    segments); such a request is not forwarded."""
    try:
        url = httpx.URL(api_url).copy_with(raw_path=request_target)
    except (httpx.InvalidURL, UnicodeError, ValueError):
        return None
    return url if url.raw_path == request_target else None


def request_headers(
    incoming: Sequence[Header], server_host: str, peer: Optional[str]
) -> List[Header]:
    """The headers sent upstream: ``Host``, the allowed client headers in
    their order, and ``X-Forwarded-For`` with *peer* appended."""
    out: List[Header] = [(b"host", server_host.encode("ascii"))]
    forwarded_for: List[bytes] = []
    for name, value in incoming:
        lower = name.lower()
        if lower.decode("latin-1") in FORWARDED_REQUEST_HEADERS:
            out.append((lower, value))
        elif lower == b"x-forwarded-for" and value.strip():
            forwarded_for.append(value.strip())
    forwarded_for.append((peer or "unknown").encode("latin-1"))
    out.append((b"x-forwarded-for", b", ".join(forwarded_for)))
    return out


def response_headers(upstream: Sequence[Header]) -> List[Header]:
    """The upstream answer's headers the relay sends on. ``Content-Length`` is
    added by the response itself (Starlette's ``Response``), from the bytes it
    sends, and left out for a 1xx, 204 or 304 as the server leaves it out."""
    named_by_connection = {
        token.strip().lower()
        for name, value in upstream
        if name.lower() == b"connection"
        for token in value.decode("latin-1").split(",")
    }
    out: List[Header] = []
    for name, value in upstream:
        lower = name.decode("latin-1").lower()
        if (
            lower in HOP_BY_HOP
            or lower in RECOMPUTED
            or lower in named_by_connection
            or lower.startswith("access-control-")
        ):
            continue
        out.append((lower.encode("latin-1"), value))
    return out


async def send(
    transport: httpx.AsyncBaseTransport,
    method: str,
    url: httpx.URL,
    headers: List[Header],
    body: bytes,
    timeout_seconds: float,
) -> Tuple[int, List[Header], bytes]:
    """One request upstream: ``(status, raw headers, decoded body)``.

    Raises what httpx raises, :class:`AnswerTooLarge` and
    :class:`AnswerCoding`; the caller answers 502 for :data:`NOTHING_SENT`,
    :class:`AnswerTooLarge` and :class:`AnswerCoding`, and 504 for anything
    else.
    """
    request = httpx.Request(
        method,
        url,
        headers=headers,
        content=body,
        extensions={"timeout": httpx.Timeout(timeout_seconds).as_dict()},
    )
    response = await transport.handle_async_request(request)
    response.request = request
    try:
        content = await read_capped(response)
    finally:
        await response.aclose()
    return response.status_code, list(response.headers.raw), content
