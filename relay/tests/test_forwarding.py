"""What the relay sends to the server, and what it sends back.

The server here is an ``httpx.MockTransport`` (conftest's ``upstream``) that
records each request. For every forwarded row: the method, raw path, query
string and body bytes arrive unchanged, with the client's key, in exactly one
request, and the server's status, body and headers come back.
"""

from __future__ import annotations

import gzip
import json
import os
import tracemalloc
import zlib

import httpx
import pytest
from controlvar_relay import forward
from controlvar_relay.__main__ import LIMIT_CONCURRENCY, server_config
from controlvar_relay.app import ROWS, create_app
from controlvar_relay.paths import ANSWER, FORWARD
from controlvar_relay.settings import HOST_SETTING, Settings

pytestmark = [pytest.mark.unit]

#: conftest.py's server URL, client address and relay key.
API_URL = "http://controlvar-api.internal:8000"
PEER = "203.0.113.7"
SERVER_KEY = "relay-own-key-0001"
#: Every row the relay may send to the server: the forwarded ones, and the
#: answered ones, which a relay holding no ruleset forwards.
FORWARDED = [r for r in ROWS if r.action in (FORWARD, ANSWER)]


def settings(**environ: str) -> Settings:
    return Settings.from_environ(
        {"CONTROLVAR_API_URL": API_URL, "CONTROLVAR_SERVER_KEY": SERVER_KEY, **environ}
    )


def test_the_per_row_test_below_covers_every_row_but_the_refused_one():
    assert len(FORWARDED) == 16
    assert len(ROWS) - len(FORWARDED) == 1


#: Every header name the server may receive, written out: the client's five,
#: and the three the relay sets.
SENT_HEADERS = {
    "accept",
    "content-type",
    "if-none-match",
    "user-agent",
    "x-api-key",
    "host",
    "x-forwarded-for",
    "content-length",
}
#: Client headers that must never reach the server, whatever the allow-list
#: says: credentials of another kind, and addresses or hosts a client chose.
NEVER_SENT = [
    "cookie",
    "authorization",
    "proxy-authorization",
    "forwarded",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-port",
    "x-real-ip",
]


def filled(template: str) -> bytes:
    return (
        template.replace("{flag_key}", "checkout.v2")
        .replace("{user_id}", "user%40example.com")
        .encode()
    )


def client_headers(**extra: str):
    headers = [
        ("X-API-Key", "client-key-1"),
        ("Content-Type", "application/json"),
        ("Accept", "application/json"),
        ("User-Agent", "controlvar-python/0.3.0"),
    ]
    return headers + list(extra.items())


@pytest.mark.parametrize("row", FORWARDED, ids=lambda r: f"{r.method} {r.template}")
def test_each_forwarded_row_reaches_the_server_unchanged_and_once(
    relay, upstream, call, row
):
    query = b"user_id=u%2B1&context=%7B%22plan%22%3A%22pro%22%7D&flag=a&flag=b"
    body = (
        b'{"user_id":"u-1","event_type":"purchase","value":9.5}'
        if row.method == "POST"
        else b""
    )
    upstream.reply = lambda request: httpx.Response(
        201,
        content=b'{"server":"answer"}',
        headers={
            "Content-Type": "application/json",
            "X-Request-ID": "req-1",
            "ETag": '"v1"',
            "Cache-Control": "private, no-cache",
        },
    )
    answer = call(
        relay(),
        row.method,
        filled(row.template) + b"?" + query,
        headers=client_headers(**{"If-None-Match": '"v0"'}),
        body=body,
    )

    sent = upstream.only
    assert sent.method == row.method
    assert sent.url.raw_path == filled(row.template) + b"?" + query
    assert sent.content == body
    assert sent.headers.get_list("x-api-key") == ["client-key-1"]
    assert SERVER_KEY not in str(sent.headers.raw)
    assert sent.headers["content-type"] == "application/json"
    assert sent.headers["accept"] == "application/json"
    assert sent.headers["user-agent"] == "controlvar-python/0.3.0"
    assert sent.headers["if-none-match"] == '"v0"'

    assert answer.status == 201
    assert answer.body == b'{"server":"answer"}'
    assert answer.header("x-request-id") == "req-1"
    assert answer.header("etag") == '"v1"'
    assert answer.header("cache-control") == "private, no-cache"
    assert answer.header("content-type") == "application/json"
    assert answer.header("content-length") == str(len(answer.body))


def test_a_request_without_a_key_is_forwarded_and_the_server_answers_it(
    relay, upstream, call
):
    upstream.reply = lambda request: httpx.Response(
        401,
        json={"detail": "API key missing"},
        headers={"WWW-Authenticate": "APIKey"},
    )
    answer = call(relay(), "GET", b"/api/v1/feature-flags/evaluate/my-flag?user_id=u-1")
    # Not the relay's own key either: that goes on its polls and reports only.
    assert "x-api-key" not in upstream.only.headers
    assert answer.status == 401
    assert answer.json() == {"detail": "API key missing"}
    assert answer.header("www-authenticate") == "APIKey"


def test_a_429_comes_back_with_its_retry_after_and_is_not_retried(
    relay, upstream, call
):
    upstream.reply = lambda request: httpx.Response(
        429, json={"detail": "Too many requests"}, headers={"Retry-After": "7"}
    )
    answer = call(relay(), "POST", b"/api/v1/tracking/track", headers=client_headers())
    assert len(upstream.requests) == 1
    assert answer.status == 429
    assert answer.header("retry-after") == "7"


def test_a_redirect_comes_back_and_is_not_followed(relay, upstream, call):
    upstream.reply = lambda request: httpx.Response(
        307, headers={"Location": "http://elsewhere.example/api/v1/sdk/ruleset"}
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset", headers=client_headers())
    assert len(upstream.requests) == 1
    assert answer.status == 307
    assert answer.header("location") == "http://elsewhere.example/api/v1/sdk/ruleset"


def test_only_the_listed_client_headers_reach_the_server(relay, upstream, call):
    call(
        relay(),
        "POST",
        b"/api/v1/tracking/track",
        headers=client_headers(
            **{
                "Host": "client-chosen.example",
                "Cookie": "session=c-1",
                "Authorization": "Bearer t-1",
                "Proxy-Authorization": "Basic p-1",
                "Forwarded": "for=192.0.2.9;host=x;proto=https",
                "X-Forwarded-Host": "x.example",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Port": "443",
                "X-Real-IP": "192.0.2.9",
                "Origin": "https://app.example.com",
                "Referer": "https://app.example.com/page",
                "Connection": "keep-alive, x-hop",
                "X-Hop": "1",
                "TE": "trailers",
                "Upgrade": "websocket",
                "Accept-Encoding": "br",
                "Content-Encoding": "gzip",
                "X-Custom": "c",
            }
        ),
        body=b"{}",
    )
    names = {name.decode().lower() for name, _ in upstream.only.headers.raw}
    assert [name for name in NEVER_SENT if name in names] == []
    assert names <= SENT_HEADERS, sorted(names - SENT_HEADERS)
    assert upstream.only.headers.get_list("host") == ["controlvar-api.internal:8000"]


@pytest.mark.parametrize(
    "target",
    [
        b"/api/v1/feature-flags/evaluate/a/../b",
        b"/api/v1/feature-flags/evaluate/./b",
        b'/api/v1/feature-flags/evaluate/a"b',
        b"/api/v1/feature-flags/evaluate/a<b",
        b"/api/v1/feature-flags/evaluate/a{b}",
        b"/api/v1/feature-flags/evaluate/a`b",
        b"/api/v1/feature-flags/evaluate/a b",
        b"/api/v1/feature-flags/evaluate/a?q=a#b",
        b"/api/v1/feature-flags/evaluate/a?q=a<b",
        b"/api/v1/feature-flags/evaluate/a?q=\xff",
    ],
)
def test_a_target_httpx_would_send_differently_is_not_given_a_url(target):
    """The last check before a request is built: the URL httpx makes must
    send exactly the target the client sent, or there is no URL."""
    assert forward.upstream_url(API_URL, target) is None


@pytest.mark.parametrize(
    "target",
    [
        b"/api/v1/feature-flags/evaluate/my-flag?user_id=u%2B1&context=%7B%7D",
        b"/api/v1/feature-flags/evaluate/user%40example.com",
        b"/api/v1/tracking/track",
        b"/api/v1/sdk/ruleset?x=1&x=2",
    ],
)
def test_a_target_httpx_sends_as_it_is_is_given_its_url(target):
    url = forward.upstream_url(API_URL, target)
    assert url is not None
    assert url.raw_path == target
    assert (url.scheme, url.host, url.port) == ("http", "controlvar-api.internal", 8000)


def test_host_is_the_servers_own_unless_the_host_setting_names_another(upstream, call):
    for environ, expected in (
        ({}, "controlvar-api.internal:8000"),
        ({HOST_SETTING: "controlvar.example.com"}, "controlvar.example.com"),
        ({HOST_SETTING: "localhost:58791"}, "localhost:58791"),
    ):
        upstream.requests.clear()
        app = create_app(settings(**environ), transport=upstream.transport)
        call(
            app, "GET", b"/api/v1/sdk/ruleset", headers=[("Host", "relay.example:8081")]
        )
        assert upstream.only.headers.get_list("host") == [expected]
        assert upstream.only.url.host == "controlvar-api.internal"
        assert upstream.only.url.port == 8000


@pytest.mark.parametrize(
    "incoming, expected",
    [
        ([], PEER),
        ([("X-Forwarded-For", "198.51.100.1")], f"198.51.100.1, {PEER}"),
        (
            [
                ("X-Forwarded-For", "198.51.100.1, 198.51.100.2"),
                ("X-Forwarded-For", "192.0.2.3"),
            ],
            f"198.51.100.1, 198.51.100.2, 192.0.2.3, {PEER}",
        ),
    ],
)
def test_the_clients_address_is_appended_to_x_forwarded_for(
    relay, upstream, call, incoming, expected
):
    call(relay(), "GET", b"/api/v1/sdk/ruleset", headers=incoming)
    assert upstream.only.headers.get_list("x-forwarded-for") == [expected]


def test_uvicorn_runs_without_proxy_headers_so_the_address_is_the_connections():
    config = server_config(create_app(settings()), settings())
    assert config.proxy_headers is False
    assert config.workers == 1
    assert (config.host, config.port) == ("127.0.0.1", 8081)


def test_uvicorn_serves_a_bounded_number_of_requests_at_once():
    config = server_config(create_app(settings()), settings())
    assert config.limit_concurrency == LIMIT_CONCURRENCY == 128
    # Each one holds at most its body and the server's answer, twice while
    # the answer's pieces are joined.
    held = LIMIT_CONCURRENCY * (forward.MAX_BODY_BYTES + 2 * forward.MAX_ANSWER_BYTES)
    assert held == 2688 * 2**20


def test_the_answer_drops_connection_headers_and_keeps_the_rest(relay, upstream, call):
    upstream.reply = lambda request: httpx.Response(
        200,
        content=b'{"a":1}',
        headers=[
            ("Content-Type", "application/json"),
            ("Connection", "keep-alive, X-Hop"),
            ("Keep-Alive", "timeout=5"),
            ("X-Hop", "1"),
            ("Proxy-Authenticate", "Basic"),
            ("Trailer", "X-T"),
            ("Upgrade", "h2c"),
            ("Access-Control-Allow-Origin", "*"),
            ("Access-Control-Allow-Credentials", "true"),
            ("Vary", "Accept-Encoding"),
            ("Vary", "Accept"),
            ("Set-Cookie", "a=1"),
            ("Set-Cookie", "b=2"),
            ("X-RateLimit-Remaining", "5999"),
        ],
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    names = answer.names()
    for dropped in (
        "connection",
        "keep-alive",
        "x-hop",
        "proxy-authenticate",
        "trailer",
        "upgrade",
        "access-control-allow-origin",
        "access-control-allow-credentials",
    ):
        assert dropped not in names, dropped
    assert answer.all("vary") == ["Accept-Encoding", "Accept"]
    assert answer.all("set-cookie") == ["a=1", "b=2"]
    assert answer.header("x-ratelimit-remaining") == "5999"
    assert answer.body == b'{"a":1}'


def test_a_compressed_answer_is_sent_on_decoded_with_its_own_length(
    relay, upstream, call
):
    document = json.dumps({"schema": 1, "flags": ["x"] * 500}).encode()
    packed = gzip.compress(document)
    upstream.reply = lambda request: httpx.Response(
        200,
        content=packed,
        headers={
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "Content-Length": str(len(packed)),
            "ETag": '"v7"',
        },
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 200
    assert answer.body == document
    assert answer.all("content-encoding") == []
    assert answer.all("content-length") == [str(len(document))]
    assert answer.header("etag") == '"v7"'


def test_a_304_comes_back_with_its_etag_and_no_body(relay, upstream, call):
    upstream.reply = lambda request: httpx.Response(304, headers={"ETag": '"v7"'})
    answer = call(
        relay(), "GET", b"/api/v1/sdk/ruleset", headers=[("If-None-Match", '"v7"')]
    )
    assert upstream.only.headers["if-none-match"] == '"v7"'
    assert answer.status == 304
    assert answer.body == b""
    assert answer.header("etag") == '"v7"'
    assert answer.all("content-length") == []


def too_large(answer, upstream):
    assert answer.status == 413
    assert answer.json() == {"detail": forward.TOO_LARGE}
    assert answer.header("connection") == "close"
    assert upstream.requests == []


def test_a_body_declared_over_the_limit_is_answered_413_unread(relay, upstream, call):
    answer = call(
        relay(),
        "POST",
        b"/api/v1/tracking/batch",
        headers=[("Content-Length", str(forward.MAX_BODY_BYTES + 1))],
        chunks=[],
    )
    too_large(answer, upstream)


def test_a_body_sent_in_chunks_over_the_limit_is_answered_413(relay, upstream, call):
    half = b"x" * (forward.MAX_BODY_BYTES // 2)
    answer = call(relay(), "POST", b"/api/v1/tracking/batch", chunks=[half, half, b"y"])
    too_large(answer, upstream)


def test_a_body_of_exactly_the_limit_is_forwarded(relay, upstream, call):
    half = b"x" * (forward.MAX_BODY_BYTES // 2)
    answer = call(relay(), "POST", b"/api/v1/tracking/batch", chunks=[half, half])
    assert answer.status == 200
    assert upstream.only.content == half + half


#: Every concrete error httpx can raise for one request.
REQUEST_ERRORS = {
    httpx.ConnectError: 502,
    httpx.ConnectTimeout: 502,
    httpx.PoolTimeout: 502,
    httpx.ReadTimeout: 504,
    httpx.WriteTimeout: 504,
    httpx.ReadError: 504,
    httpx.WriteError: 504,
    httpx.CloseError: 504,
    httpx.RemoteProtocolError: 504,
    httpx.LocalProtocolError: 504,
    httpx.ProxyError: 504,
    httpx.UnsupportedProtocol: 504,
    httpx.DecodingError: 504,
    httpx.TooManyRedirects: 504,
}


def concrete(cls):
    found = set()
    for sub in cls.__subclasses__():
        found |= concrete(sub) if sub.__subclasses__() else {sub}
    return found


def test_every_httpx_request_error_is_classified():
    assert concrete(httpx.RequestError) == set(REQUEST_ERRORS)


@pytest.mark.parametrize(
    "error, status",
    REQUEST_ERRORS.items(),
    ids=lambda v: getattr(v, "__name__", str(v)),
)
def test_nothing_sent_is_502_and_anything_else_is_504(
    relay, upstream, call, error, status
):
    def fail(request):
        raise error("failed", request=request)

    upstream.reply = fail
    answer = call(relay(), "POST", b"/api/v1/tracking/track", body=b"{}")
    assert len(upstream.requests) == 1
    assert answer.status == status
    expected = forward.UNREACHABLE if status == 502 else forward.NO_ANSWER
    assert answer.json() == {"detail": expected}


def test_an_answer_cut_off_mid_body_is_504(relay, upstream, call):
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"part'
            raise httpx.ReadError("cut")

    upstream.reply = lambda request: httpx.Response(200, stream=Broken())
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 504
    assert answer.json() == {"detail": forward.NO_ANSWER}


def test_the_timeout_setting_is_the_requests_timeout(relay, upstream, call):
    call(relay(RELAY_TIMEOUT_SECONDS="2"), "GET", b"/api/v1/sdk/ruleset")
    assert upstream.only.extensions["timeout"] == httpx.Timeout(2).as_dict()


def test_the_real_transport_never_retries():
    transport = create_app(settings()).transport
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    assert transport._pool._retries == 0


class Counted(httpx.AsyncByteStream):
    """An answer body in chunks, counting how many the relay read."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.read = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk


def test_an_answer_of_exactly_the_cap_is_passed_on(relay, upstream, call):
    body = b"x" * forward.MAX_ANSWER_BYTES
    upstream.reply = lambda request: httpx.Response(200, content=body)
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 200
    assert answer.body == body


def test_an_answer_one_byte_over_the_cap_is_502_and_read_no_further(
    relay, upstream, call
):
    half = forward.MAX_ANSWER_BYTES // 2
    stream = Counted([b"x" * half, b"x" * half, b"y", b"z" * half])
    upstream.reply = lambda request: httpx.Response(200, stream=stream)
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}
    assert stream.read == 3
    assert len(upstream.requests) == 1


def test_small_pieces_then_a_large_one_are_passed_on_in_order(relay, upstream, call):
    """Pieces under 64 KiB are gathered as they come; a piece of 64 KiB or
    more goes after what was gathered before it, never ahead of it."""
    small = [bytes([n]) * 100 for n in (1, 2, 3)]
    large = bytes(range(256)) * 512
    tail = b"\xfe" * 10
    assert len(large) >= 65536 > 300
    upstream.reply = lambda request: httpx.Response(
        200, stream=Counted([*small, large, tail])
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert (answer.status, answer.body) == (200, b"".join([*small, large, tail]))


def test_a_compressed_answer_in_two_raw_chunks_is_passed_on_byte_for_byte(
    relay, upstream, call
):
    """The first raw chunk inflates to less than 64 KiB (gathered), the second
    to pieces of 64 KiB and more: the decoded body keeps the order sent."""
    varied = b"".join(
        zlib.crc32(n.to_bytes(4, "big")).to_bytes(4, "big") for n in range(400)
    )
    document = varied + bytes(300_000) + varied
    packed = gzip.compress(document, mtime=0)
    split = 600
    first = zlib.decompressobj(zlib.MAX_WBITS | 16).decompress(packed[:split])
    assert 0 < len(first) < 65536, len(first)
    upstream.reply = lambda request: httpx.Response(
        200,
        stream=Counted([packed[:split], packed[split:]]),
        headers={"Content-Encoding": "gzip"},
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert (answer.status, answer.body) == (200, document)


def test_a_compressed_answer_that_inflates_past_the_cap_is_stopped(
    relay, upstream, call
):
    """Counted decoded, as it is read: a small gzip answer that inflates to
    more than the cap is refused before the rest of it is read."""
    whole = gzip.compress(b"\0" * (8 * forward.MAX_ANSWER_BYTES))
    assert len(whole) < forward.MAX_ANSWER_BYTES // 64
    packed = [whole[i : i + 1024] for i in range(0, len(whole), 1024)]
    stream = Counted(packed)
    upstream.reply = lambda request: httpx.Response(
        200, stream=stream, headers={"Content-Encoding": "gzip"}
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}
    assert stream.read < len(packed)


def gzip_of_zeros(size: int) -> bytes:
    """gzip of *size* zero bytes, built a MiB at a time."""
    packer = zlib.compressobj(9, zlib.DEFLATED, zlib.MAX_WBITS | 16)
    block = b"\0" * (1024 * 1024)
    parts = [packer.compress(block) for _ in range(size // len(block))]
    return b"".join(parts) + packer.flush()


def peak_while(run):
    """What *run* returns, and the most memory Python held while it ran."""
    tracemalloc.start()
    try:
        result = run()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return result, peak


def test_an_answer_compressed_twice_is_502_and_never_decompressed(
    relay, upstream, call
):
    """Two layers of gzip, 64 MiB of zeros inside: refused before any of it
    is decompressed, with memory well under twice the cap."""
    inner = gzip_of_zeros(8 * forward.MAX_ANSWER_BYTES)
    outer = gzip.compress(inner)
    upstream.reply = lambda request: httpx.Response(
        200,
        stream=httpx.ByteStream(outer),
        headers={"Content-Encoding": "gzip, gzip"},
    )
    app = relay()
    answer, peak = peak_while(lambda: call(app, "GET", b"/api/v1/sdk/ruleset"))
    print(f"tracemalloc peak: {peak} bytes")  # noqa: T201
    assert peak < 2 * forward.MAX_ANSWER_BYTES, f"tracemalloc peak {peak} bytes"
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_CODING}


def test_one_layer_that_inflates_far_past_the_cap_holds_no_more_than_the_cap(
    relay, upstream, call
):
    """One raw chunk of gzip that inflates to 64 MiB: zlib is never asked for
    more than one byte past the cap."""
    packed = gzip_of_zeros(8 * forward.MAX_ANSWER_BYTES)
    upstream.reply = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(packed), headers={"Content-Encoding": "gzip"}
    )
    app = relay()
    answer, peak = peak_while(lambda: call(app, "GET", b"/api/v1/sdk/ruleset"))
    print(f"tracemalloc peak: {peak} bytes")  # noqa: T201
    assert peak < 2 * forward.MAX_ANSWER_BYTES, f"tracemalloc peak {peak} bytes"
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}


DOCUMENT = json.dumps({"schema": 1, "flags": ["x"] * 50}).encode()


def deflated(data: bytes, wbits: int) -> bytes:
    packer = zlib.compressobj(6, zlib.DEFLATED, wbits)
    return packer.compress(data) + packer.flush()


@pytest.mark.parametrize(
    "coding, content",
    [
        ("identity", DOCUMENT),
        ("gzip", gzip.compress(DOCUMENT)),
        ("x-gzip", gzip.compress(DOCUMENT)),
        ("GZIP", gzip.compress(DOCUMENT)),
        ("deflate", deflated(DOCUMENT, zlib.MAX_WBITS)),
        ("deflate", deflated(DOCUMENT, -zlib.MAX_WBITS)),
        ("gzip, identity", gzip.compress(DOCUMENT)),
    ],
    ids=[
        "identity",
        "gzip",
        "x-gzip",
        "upper case",
        "deflate",
        "raw deflate",
        "and identity",
    ],
)
def test_one_layer_of_gzip_or_deflate_is_decompressed(
    relay, upstream, call, coding, content
):
    upstream.reply = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(content), headers={"Content-Encoding": coding}
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert (answer.status, answer.body) == (200, DOCUMENT)
    assert answer.all("content-encoding") == []


@pytest.mark.parametrize(
    "headers",
    [
        [("Content-Encoding", "gzip, gzip")],
        [("Content-Encoding", "gzip"), ("Content-Encoding", "gzip")],
        [("Content-Encoding", "deflate, gzip")],
        [("Content-Encoding", "br")],
        [("Content-Encoding", "zstd")],
        [("Content-Encoding", "compress")],
        [("Content-Encoding", "gzip, br")],
    ],
    ids=[
        "gzip twice",
        "two headers",
        "deflate then gzip",
        "br",
        "zstd",
        "compress",
        "gzip and br",
    ],
)
def test_an_answer_compressed_twice_or_otherwise_is_502(relay, upstream, call, headers):
    upstream.reply = lambda request: httpx.Response(
        200,
        stream=httpx.ByteStream(gzip.compress(gzip.compress(DOCUMENT))),
        headers=headers,
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_CODING}
    assert len(upstream.requests) == 1


def test_a_compressed_answer_that_is_not_valid_is_504(relay, upstream, call):
    upstream.reply = lambda request: httpx.Response(
        200,
        stream=httpx.ByteStream(b"\x1f\x8b not gzip at all"),
        headers={"Content-Encoding": "gzip"},
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 504
    assert answer.json() == {"detail": forward.NO_ANSWER}


class Pieces(httpx.AsyncByteStream):
    """An answer sent *size* bytes at a time, each piece made as it is sent,
    then *after* pieces of 64 KiB of zeros (none by default)."""

    def __init__(self, data: bytes, size: int, after: int = 0) -> None:
        self.data = data
        self.size = size
        self.after = after

    async def __aiter__(self):
        for i in range(0, len(self.data), self.size):
            yield self.data[i : i + self.size]
        for _ in range(self.after):
            yield bytes(65536)


def test_an_answer_sent_in_tiny_pieces_holds_no_more_than_twice_the_cap(
    relay, upstream, call
):
    """1 MiB sent two bytes at a time: the pieces are gathered as they come,
    not kept as one object each."""
    document = bytes(range(256)) * 4096
    upstream.reply = lambda request: httpx.Response(200, stream=Pieces(document, 2))
    app = relay()
    answer, peak = peak_while(lambda: call(app, "GET", b"/api/v1/sdk/ruleset"))
    print(f"tracemalloc peak: {peak} bytes")  # noqa: T201
    assert peak < 2 * forward.MAX_ANSWER_BYTES, f"tracemalloc peak {peak} bytes"
    assert (answer.status, answer.body) == (200, document)


def test_bytes_after_a_compressed_document_are_not_kept_and_pass_the_cap(
    relay, upstream, call
):
    """A small gzip document, then more than the cap in further bytes: zlib is
    fed nothing after the document's end, and the bytes as sent still count."""
    head = gzip.compress(DOCUMENT)
    rest = forward.MAX_ANSWER_BYTES // 65536 + 1
    upstream.reply = lambda request: httpx.Response(
        200,
        stream=Pieces(head, len(head), after=rest),
        headers={"Content-Encoding": "gzip"},
    )
    app = relay()
    answer, peak = peak_while(lambda: call(app, "GET", b"/api/v1/sdk/ruleset"))
    print(f"tracemalloc peak: {peak} bytes")  # noqa: T201
    assert peak < forward.MAX_ANSWER_BYTES, f"tracemalloc peak {peak} bytes"
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}


def test_compressed_bytes_past_the_cap_are_502_though_they_decompress_to_less(
    relay, upstream, call
):
    """Stored (level 0) gzip of random bytes: a little longer as sent than
    decompressed, so only the count of the bytes as sent refuses it."""
    plain = os.urandom(forward.MAX_ANSWER_BYTES - 64)
    packer = zlib.compressobj(0, zlib.DEFLATED, zlib.MAX_WBITS | 16)
    packed = packer.compress(plain) + packer.flush()
    assert len(plain) <= forward.MAX_ANSWER_BYTES < len(packed)
    upstream.reply = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(packed), headers={"Content-Encoding": "gzip"}
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}


def test_an_answer_whose_compressed_bytes_pass_the_cap_is_502(relay, upstream, call):
    """The bytes as sent are counted too, whatever they decompress to."""
    upstream.reply = lambda request: httpx.Response(
        200,
        content=b"x" * (forward.MAX_ANSWER_BYTES + 1),
        headers={"Content-Encoding": "identity"},
    )
    answer = call(relay(), "GET", b"/api/v1/sdk/ruleset")
    assert answer.status == 502
    assert answer.json() == {"detail": forward.ANSWER_TOO_LARGE}
