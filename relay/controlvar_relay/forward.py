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
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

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

    Raises what httpx raises; the caller answers 502 for :data:`NOTHING_SENT`
    and 504 for anything else.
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
        content = await response.aread()
    finally:
        await response.aclose()
    return response.status_code, list(response.headers.raw), content
