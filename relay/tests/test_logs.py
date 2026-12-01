"""What the relay logs: one line per request naming the method, the matched
template, the status and the time taken, and nothing a client sent.

A key, a query value and a user id in the path are sent; none of them appears
in any log record, the relay's own or a library's. uvicorn's access log, which
writes the path with its query string, is off.
"""

from __future__ import annotations

import logging
import re

import httpx
import pytest
from controlvar_relay.__main__ import server_config
from controlvar_relay.app import NOT_LISTED, create_app
from controlvar_relay.settings import Settings

pytestmark = [pytest.mark.unit]

KEY = "key-value-4f1c9e"
QUERY_VALUE = "query-value-77ad02"
USER = "user-in-path-30b8e1"
SENT = (KEY, QUERY_VALUE, USER)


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
        r"GET /api/v1/tracking/assignments/\{user_id\} 200 [0-9]+\.[0-9] ms", lines[0]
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
    assert [line.rsplit(" ", 2)[0] for line in lines] == [f"GET {NOT_LISTED} 404"]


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
    assert lines[1].startswith("GET /api/v1/feature-flags/user/{user_id} 502 ")


def test_uvicorns_access_log_is_off():
    settings = Settings.from_environ({"CONTROLVAR_API_URL": "http://api:8000"})
    config = server_config(create_app(settings), settings)
    assert config.access_log is False
    assert config.server_header is False
    assert config.date_header is False


def test_httpx_does_not_log_request_urls_at_info():
    create_app(Settings.from_environ({"CONTROLVAR_API_URL": "http://api:8000"}))
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
