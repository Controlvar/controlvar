"""What the relay sends to the server, and what it sends back.

The server here is an ``httpx.MockTransport`` (conftest's ``upstream``) that
records each request. For every forwarded row: the method, raw path, query
string and body bytes arrive unchanged, with the client's key, in exactly one
request, and the server's status, body and headers come back.
"""

from __future__ import annotations

import gzip
import json

import httpx
import pytest
from controlvar_relay import forward
from controlvar_relay.__main__ import server_config
from controlvar_relay.app import ROWS, create_app
from controlvar_relay.paths import FORWARD
from controlvar_relay.settings import HOST_SETTING, Settings

pytestmark = [pytest.mark.unit]

#: conftest.py's server URL and client address.
API_URL = "http://controlvar-api.internal:8000"
PEER = "203.0.113.7"
FORWARDED = [r for r in ROWS if r.action == FORWARD]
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
        settings = Settings.from_environ({"CONTROLVAR_API_URL": API_URL, **environ})
        app = create_app(settings, transport=upstream.transport)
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
    settings = Settings.from_environ({"CONTROLVAR_API_URL": API_URL})
    config = server_config(create_app(settings), settings)
    assert config.proxy_headers is False
    assert config.workers == 1
    assert (config.host, config.port) == ("127.0.0.1", 8081)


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
    settings = Settings.from_environ({"CONTROLVAR_API_URL": API_URL})
    transport = create_app(settings).transport
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    assert transport._pool._retries == 0
