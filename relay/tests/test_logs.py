"""What the relay logs: one line per request naming the method, the matched
template, the status, whether the relay answered it itself (``local``) or
sent it to the server (``forwarded``) and the time taken, and nothing a client
sent.

A key, a query value and a user id in the path are sent; none of them appears
in any log record, the relay's own or a library's. uvicorn's access log, which
writes the path with its query string, is off. The relay's polls and reports
log the path and the status or error class, never its key, a key's hash or
the server's URL.
"""

from __future__ import annotations

import hashlib
import logging
import re

import httpx
import pytest
from controlvar_relay.__main__ import server_config
from controlvar_relay.app import FORWARDED, LOCAL, NOT_LISTED, create_app
from controlvar_relay.settings import Settings

pytestmark = [pytest.mark.unit]

KEY = "key-value-4f1c9e"
QUERY_VALUE = "query-value-77ad02"
USER = "user-in-path-30b8e1"
SENT = (KEY, QUERY_VALUE, USER)
#: conftest.py's relay key and server URL.
SERVER_KEY = "relay-own-key-0001"
API_URL = "http://controlvar-api.internal:8000"


def settings() -> Settings:
    return Settings.from_environ(
        {"CONTROLVAR_API_URL": "http://api:8000", "CONTROLVAR_SERVER_KEY": SERVER_KEY}
    )


def everything_logged(records):
    for record in records:
        yield record.getMessage()
        yield repr(record.args)
        if record.exc_info:
            yield logging.Formatter().formatException(record.exc_info)


def assert_nothing_sent_is_logged(records):
    for text in everything_logged(records):
        for sent in SENT:
            assert sent not in text, (sent, text)


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def test_a_forwarded_request_is_one_line_with_its_template(relay, upstream, call, logs):
    call(
        relay(),
        "GET",
        f"/api/v1/tracking/assignments/{USER}?user_id={QUERY_VALUE}".encode(),
        headers=[("X-API-Key", KEY)],
    )
    assert_nothing_sent_is_logged(logs.records)
    lines = [r.getMessage() for r in logs.records if r.name == "controlvar_relay"]
    assert len(lines) == 1, lines
    assert re.fullmatch(
        r"GET /api/v1/tracking/assignments/\{user_id\} 200 forwarded [0-9]+\.[0-9] ms",
        lines[0],
    ), lines


def test_a_path_not_forwarded_is_logged_without_it(relay, call, logs):
    call(
        relay(),
        "GET",
        f"/api/v1/users/{USER}?q={QUERY_VALUE}".encode(),
        headers=[("X-API-Key", KEY)],
    )
    assert_nothing_sent_is_logged(logs.records)
    lines = [r.getMessage() for r in logs.records if r.name == "controlvar_relay"]
    assert [line.rsplit(" ", 2)[0] for line in lines] == [
        f"GET {NOT_LISTED} 404 {LOCAL}"
    ]


def test_a_check_answered_from_the_ruleset_is_logged_local(primed, call, logs):
    """The relay's own answer, for a listed key: the word is ``local``, and
    neither the key, the user id, the query nor the flag key is logged."""
    app = primed()
    logs.clear()
    answer = call(
        app,
        "GET",
        f"/api/v1/feature-flags/evaluate/str-contains-0?user_id={USER}"
        f"&context=%7B%22other%22%3A%22{QUERY_VALUE}%22%7D".encode(),
        headers=[("X-API-Key", "client-key-1")],
    )
    assert answer.status == 200
    assert_nothing_sent_is_logged(logs.records)
    lines = [r.getMessage() for r in logs.records if r.name == "controlvar_relay"]
    assert len(lines) == 1, lines
    assert re.fullmatch(
        r"GET /api/v1/feature-flags/evaluate/\{flag_key\} 200 local [0-9]+\.[0-9] ms",
        lines[0],
    ), lines
    assert "str-contains-0" not in lines[0]
    assert {LOCAL, FORWARDED} == {"local", "forwarded"}


def test_polls_and_reports_log_no_key_hash_or_server_url(
    relay, upstream, documents, logs, tools
):
    """Every kind of poll and report failure: each line names the path and a
    status or an error class, never the relay's key, any key's hash or the
    server's URL."""
    run, CLIENT_KEY = tools.run, tools.CLIENT_KEY
    app = relay()
    failures = [
        lambda request: httpx.Response(503),
        lambda request: httpx.Response(401, json={"detail": "x" * 10_000}),
        lambda request: httpx.Response(400, json={"detail": "Invalid host header"}),
        lambda request: httpx.Response(200, content=b"not json"),
    ]

    def unreachable(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    def slow(request):
        raise httpx.ReadTimeout(f"no answer from {request.url}", request=request)

    for reply in failures + [unreachable, slow]:
        upstream.reply = reply
        run(app.poller.poll_once)
    upstream.reply = documents.reply
    run(app.poller.poll_once)
    app.reporter.count({"str-contains-0": True})
    upstream.reply = unreachable
    run(app.reporter.flush)

    texts = list(everything_logged(logs.records))
    assert any("poll GET /api/v1/sdk/relay/keys: 503" in text for text in texts), texts
    forbidden = [
        SERVER_KEY,
        hashlib.sha256(SERVER_KEY.encode()).hexdigest()[:16],
        hashlib.sha256(CLIENT_KEY.encode()).hexdigest()[:16],
        "controlvar-api.internal",
        "x" * 200,
    ]
    for text in texts:
        for value in forbidden:
            assert value not in text, (value, text)


def test_a_failed_request_names_the_error_class_only(relay, upstream, call, logs):
    def fail(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    upstream.reply = fail
    call(
        relay(),
        "GET",
        f"/api/v1/feature-flags/user/{USER}?context={QUERY_VALUE}".encode(),
        headers=[("X-API-Key", KEY)],
    )
    assert_nothing_sent_is_logged(logs.records)
    lines = [r.getMessage() for r in logs.records if r.name == "controlvar_relay"]
    assert lines[0] == "GET /api/v1/feature-flags/user/{user_id}: ConnectError"
    assert lines[1].startswith(
        f"GET /api/v1/feature-flags/user/{{user_id}} 502 {FORWARDED} "
    )


def test_uvicorns_access_log_is_off():
    config = server_config(create_app(settings()), settings())
    assert config.access_log is False
    assert config.server_header is False
    assert config.date_header is False


def test_httpx_does_not_log_request_urls_at_info():
    create_app(settings())
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
