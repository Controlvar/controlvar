"""The relay's polls of the server, driven one cycle at a time.

``poll_once`` runs one cycle on a fake clock with the jitter fixed, so every
delay is checked exactly and nothing waits. The server is conftest's
``Documents``: a key list and a ruleset, with ETags and 304s.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Dict, List, Optional

import httpx
import pytest
from controlvar_relay import polls
from controlvar_relay.forward import MAX_ANSWER_BYTES
from controlvar_relay.polls import (
    KEY_REFUSED_401,
    KEY_REFUSED_403,
    MAX_BACKOFF_SECONDS,
    POLL_ERROR_STATUS,
    POLL_INVALID,
    POLL_NO_ANSWER,
    POLL_RATE_LIMITED,
    POLL_TOO_LARGE,
    POLL_UNREACHABLE,
    REFUSED_RETRY_SECONDS,
    RULESET_FORMAT,
    SERVER_TOO_OLD,
)
from controlvar_relay.settings import POLL_HOST_REFUSED

pytestmark = [pytest.mark.unit]

OFF_THEN_ON = "all-on"


def no_jitter(low: float, high: float) -> float:
    return 1.0


def polled_paths(upstream: Any) -> List[str]:
    return [
        r.url.path for r in upstream.requests if r.url.path.startswith("/api/v1/sdk/")
    ]


def one_flag(active: bool, rollout: int = 100, version: str = "v1") -> dict:
    entry = (
        {
            "key": OFF_THEN_ON,
            "active": True,
            "evaluation": "local",
            "rollout_percentage": rollout,
            "rules": [],
        }
        if active
        else {"key": OFF_THEN_ON, "active": False}
    )
    return {
        "schema": 1,
        "bucketing": "md5-mod100-v1",
        "version": version,
        "flags": [entry],
    }


def check(app: Any, call: Any, tools: Any) -> Any:
    return call(
        app,
        "GET",
        b"/api/v1/feature-flags/evaluate/" + OFF_THEN_ON.encode() + b"?user_id=u-1",
        headers=[("X-API-Key", tools.CLIENT_KEY)],
    )


def test_each_poll_sends_the_relays_key_its_host_and_the_ruleset_asks_for_schema_2(
    relay, upstream, documents, tools
):
    """``?schema=2`` on the ruleset's poll and nowhere else: the key list's
    poll has no query."""
    app = relay(RELAY_SERVER_HOST="controlvar.example.com")
    tools.run(app.poller.poll_once)
    assert polled_paths(upstream) == [tools.KEYS_PATH, tools.RULESET_PATH]
    assert [request.url.query for request in upstream.requests] == [b"", b"schema=2"]
    for request in upstream.requests:
        assert request.method == "GET"
        assert request.headers.get_list("x-api-key") == [tools.SERVER_KEY]
        assert request.headers.get_list("host") == ["controlvar.example.com"]
        assert "if-none-match" not in request.headers
        query = request.url.query
        assert request.url.raw_path == request.url.path.encode() + (
            b"?" + query if query else b""
        )


def test_the_next_poll_sends_each_documents_own_etag_and_a_304_confirms_it(
    relay, upstream, documents, tools
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), uniform=no_jitter)
    tools.run(app.poller.poll_once)
    clock.advance(30)
    upstream.requests.clear()
    assert tools.run(app.poller.poll_once) == 30
    keys, ruleset = upstream.requests
    assert keys.headers["if-none-match"] == f'"{documents.keys["version"]}"'
    assert ruleset.headers["if-none-match"] == f'"{documents.ruleset["version"]}"'
    assert app.poller.keys.age(app.clock) == app.poller.ruleset.age(app.clock) == 0


def test_a_flag_turned_off_is_answered_off_after_the_next_poll(
    relay, upstream, documents, call, tools
):
    """No answer is kept between polls: the check after the poll gets the
    server's new rules."""
    documents.ruleset = one_flag(active=True)
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), uniform=no_jitter)
    tools.run(app.poller.poll_once)
    assert json.loads(check(app, call, tools).body)["enabled"] is True
    documents.ruleset = one_flag(active=False, version="v2")
    assert json.loads(check(app, call, tools).body)["enabled"] is True
    clock.advance(30)
    tools.run(app.poller.poll_once)
    body = json.loads(check(app, call, tools).body)
    assert (body["enabled"], body["reason"]) == (False, "inactive")


def test_the_delays_are_the_interval_with_jitter_and_an_exact_capped_backoff(
    relay, upstream, documents, tools
):
    clock = tools.FakeClock()
    jitters: List[Any] = []

    def uniform(low: float, high: float) -> float:
        jitters.append((low, high))
        return high

    app = relay(clock=clock.clock(), uniform=uniform)
    assert tools.run(app.poller.poll_once) == pytest.approx(33.0)
    assert jitters == [(0.9, 1.1)]

    upstream.reply = lambda request: httpx.Response(503)
    delays = [tools.run(app.poller.poll_once) for _ in range(7)]
    assert delays == [30, 60, 120, 240, 300, 300, 300]
    assert jitters == [(0.9, 1.1)]
    assert app.poller.last_error == POLL_ERROR_STATUS

    upstream.reply = documents.reply
    assert tools.run(app.poller.poll_once) == pytest.approx(33.0)
    upstream.reply = lambda request: httpx.Response(503)
    assert tools.run(app.poller.poll_once) == 30
    assert MAX_BACKOFF_SECONDS == 300


def test_the_backoff_never_overflows(relay, upstream, tools):
    app = relay()
    upstream.reply = lambda request: httpx.Response(503)
    app.poller._failures = 5000
    assert tools.run(app.poller.poll_once) == MAX_BACKOFF_SECONDS


@pytest.mark.parametrize(
    "retry_after, expected",
    [
        ("7", 30),
        ("120", 120),
        ("0", 30),
        (None, 30),
        ("soon", 30),
        ("nan", 30),
        ("inf", 30),
        ("599", 599),
        ("600", 600),
        ("99999999", REFUSED_RETRY_SECONDS),
        ("Fri, 31 Dec 9999 23:59:59 GMT", REFUSED_RETRY_SECONDS),
    ],
)
def test_a_429_waits_for_its_retry_after_and_at_least_the_interval(
    relay, upstream, documents, tools, retry_after, expected
):
    app = relay(uniform=no_jitter)
    tools.run(app.poller.poll_once)
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    upstream.reply = lambda request: httpx.Response(429, headers=headers)
    assert tools.run(app.poller.poll_once) == expected
    assert app.poller.last_error == POLL_RATE_LIMITED
    assert app.poller.usable() is not None


def test_a_429_with_an_http_date(relay, upstream, documents, tools):
    clock = tools.FakeClock(wall=1_800_000_000.0)
    app = relay(clock=clock.clock(), uniform=no_jitter)
    upstream.reply = lambda request: httpx.Response(
        429, headers={"Retry-After": "Fri, 15 Jan 2027 08:00:00 GMT"}
    )
    clock.now = polls.parse_utc("2027-01-15T07:58:00.000000Z")
    assert tools.run(app.poller.poll_once) == 120


@pytest.mark.parametrize(
    "status, sentence", [(401, KEY_REFUSED_401), (403, KEY_REFUSED_403)]
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_the_relays_key_refused_drops_both_documents_for_ten_minutes(
    primed, upstream, documents, call, tools, status, sentence, which
):
    app = primed()
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = lambda request: (
        httpx.Response(status, json={"detail": "x" * 10_000})
        if request.url.path == path
        else documents.reply(request)
    )
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS == 600
    assert (app.poller.keys, app.poller.ruleset, app.poller.usable()) == (
        None,
        None,
        None,
    )
    assert app.poller.last_error == sentence
    upstream.reply = documents.reply
    upstream.requests.clear()
    assert json.loads(check(app, call, tools).body) == {"forwarded": True}
    assert len(upstream.requests) == 1


def test_a_404_means_a_server_too_old_and_drops_both(primed, upstream, tools):
    app = primed()
    upstream.reply = lambda request: httpx.Response(404, json={"detail": "Not Found"})
    assert tools.run(app.poller.poll_once) == 600
    assert (app.poller.keys, app.poller.ruleset) == (None, None)
    assert app.poller.last_error == SERVER_TOO_OLD


def test_a_ruleset_in_a_format_the_relay_does_not_read_is_dropped(
    primed, upstream, documents, call, tools
):
    """The body decides: a schema the relay does not know is dropped, the key
    list kept, and every check forwarded."""
    app = primed()
    documents.ruleset = {
        "schema": 3,
        "bucketing": "md5-mod100-v1",
        "version": "v3",
        "flags": [],
    }
    assert tools.run(app.poller.poll_once) == 600
    assert app.poller.ruleset is None and app.poller.keys is not None
    assert app.poller.last_error == RULESET_FORMAT
    upstream.requests.clear()
    check(app, call, tools)
    assert [r.url.path for r in upstream.requests] == [
        "/api/v1/feature-flags/evaluate/" + OFF_THEN_ON
    ]


def test_an_unknown_bucketing_is_dropped_too(relay, upstream, documents, tools):
    app = relay()
    documents.ruleset = {
        "schema": 1,
        "bucketing": "md5-mod100-v2",
        "version": "b2",
        "flags": [],
    }
    assert tools.run(app.poller.poll_once) == 600
    assert app.poller.ruleset is None
    assert app.poller.last_error == RULESET_FORMAT


@pytest.mark.parametrize(
    "reply, sentence",
    [
        (lambda request: httpx.Response(500), POLL_ERROR_STATUS),
        (lambda request: httpx.Response(200, content=b"{not json"), POLL_INVALID),
        (
            lambda request: httpx.Response(200, json={"keys": "not a list"}),
            POLL_INVALID,
        ),
        (lambda request: httpx.Response(200, content=b"\xff\xfe"), POLL_INVALID),
        (
            lambda request: httpx.Response(400, json={"detail": "Invalid host header"}),
            POLL_HOST_REFUSED,
        ),
        (
            lambda request: httpx.Response(400, json={"detail": "Bad request"}),
            POLL_ERROR_STATUS,
        ),
    ],
    ids=[
        "500",
        "not JSON",
        "not a key list",
        "not UTF-8",
        "Host refused",
        "another 400",
    ],
)
def test_a_transient_failure_keeps_what_is_held(
    relay, upstream, documents, tools, reply, sentence
):
    app = relay(uniform=no_jitter)
    tools.run(app.poller.poll_once)
    held = (app.poller.keys, app.poller.ruleset)
    upstream.reply = reply
    assert tools.run(app.poller.poll_once) == 30
    assert app.poller.last_error == sentence
    assert (app.poller.keys, app.poller.ruleset) == held
    assert app.poller.last_cycle_ok is False


def test_a_304_for_a_document_not_held_is_not_one(relay, upstream, documents, tools):
    app = relay(uniform=no_jitter)
    upstream.reply = lambda request: httpx.Response(304)
    assert tools.run(app.poller.poll_once) == 30
    assert app.poller.last_error == POLL_INVALID
    assert app.poller.usable() is None


@pytest.mark.parametrize(
    "error, sentence",
    [
        (httpx.ConnectError, POLL_UNREACHABLE),
        (httpx.ConnectTimeout, POLL_UNREACHABLE),
        (httpx.ReadTimeout, POLL_NO_ANSWER),
        (httpx.RemoteProtocolError, POLL_NO_ANSWER),
    ],
)
def test_an_unreachable_server_keeps_what_is_held(
    primed, upstream, tools, error, sentence
):
    app = primed()

    def fail(request):
        raise error(f"failed at {request.url}", request=request)

    upstream.reply = fail
    held = (app.poller.keys, app.poller.ruleset)
    tools.run(app.poller.poll_once)
    assert (app.poller.keys, app.poller.ruleset) == held
    assert app.poller.last_error == sentence
    assert "controlvar-api.internal" not in app.poller.last_error


def test_an_answer_over_the_cap_keeps_what_is_held(primed, upstream, tools):
    app = primed()
    keys, held = app.poller.keys, app.poller.ruleset
    upstream.reply = lambda request: over_the_cap(200)
    assert tools.run(app.poller.poll_once) == 30
    assert app.poller.keys is keys
    assert app.poller.ruleset is held
    assert app.poller.last_error == POLL_TOO_LARGE


def over_the_cap(status: int, headers: Optional[Dict[str, str]] = None) -> Any:
    """An answer of *status* whose body is one byte longer than the relay
    reads."""
    return httpx.Response(
        status, headers=headers or {}, content=b"x" * (MAX_ANSWER_BYTES + 1)
    )


def answer_on(path: str, answer: Any, documents: Any) -> Any:
    """The server: *answer* to the poll of *path*, the documents to the other."""
    return lambda request: (
        answer() if request.url.path == path else documents.reply(request)
    )


@pytest.mark.parametrize(
    "status, headers, delay, sentence",
    [
        (500, None, 30, POLL_ERROR_STATUS),
        (503, None, 30, POLL_ERROR_STATUS),
        (429, {"Retry-After": "120"}, 120, POLL_RATE_LIMITED),
    ],
    ids=["500", "503", "429"],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_an_error_status_over_the_cap_keeps_what_is_held(
    primed, upstream, documents, tools, status, headers, delay, sentence, which
):
    """The status decides: a 5xx backs off and a 429 waits for its
    ``Retry-After``, whatever the size of the body."""
    app = primed()
    keys, ruleset = app.poller.keys, app.poller.ruleset
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: over_the_cap(status, headers), documents)
    assert tools.run(app.poller.poll_once) == delay
    assert app.poller.ruleset is ruleset
    assert app.poller.keys is not None and app.poller.keys.value == keys.value
    assert app.poller.last_error == sentence


@pytest.mark.regression
@pytest.mark.parametrize(
    "status, sentence",
    [(401, KEY_REFUSED_401), (403, KEY_REFUSED_403), (404, SERVER_TOO_OLD)],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_a_refusal_over_the_cap_drops_both_documents_and_their_files(
    relay, upstream, documents, tools, tmp_path, status, sentence, which
):
    data_dir = tmp_path / "relay-data"
    data_dir.mkdir(mode=0o700)
    os.chmod(data_dir, 0o700)
    app = relay(RELAY_DATA_DIR=str(data_dir))
    tools.run(app.poller.poll_once)
    assert sorted(p.name.split("-")[0] for p in data_dir.iterdir()) == [
        "keys",
        "ruleset",
    ]
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: over_the_cap(status), documents)
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS
    assert (app.poller.keys, app.poller.ruleset, app.poller.usable()) == (
        None,
        None,
        None,
    )
    assert app.poller.last_error == sentence
    assert list(data_dir.iterdir()) == []


@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_a_400_over_the_cap_is_an_error_status_and_keeps_what_is_held(
    primed, upstream, documents, tools, which
):
    app = primed()
    keys, ruleset = app.poller.keys, app.poller.ruleset
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: over_the_cap(400), documents)
    assert tools.run(app.poller.cycle) == 30
    assert app.poller.last_error == POLL_ERROR_STATUS
    assert app.poller.ruleset is ruleset
    assert app.poller.keys is not None and app.poller.keys.value == keys.value


@pytest.mark.parametrize("coding", ["gzip, gzip", "br"])
def test_an_answer_compressed_twice_or_otherwise_keeps_what_is_held(
    primed, upstream, documents, tools, coding
):
    import gzip

    app = primed()
    held = (app.poller.keys, app.poller.ruleset)
    body = gzip.compress(gzip.compress(json.dumps(documents.keys).encode()))
    upstream.reply = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(body), headers={"Content-Encoding": coding}
    )
    tools.run(app.poller.poll_once)
    assert (app.poller.keys, app.poller.ruleset) == held
    assert app.poller.last_error == POLL_INVALID


class CutShort(httpx.AsyncByteStream):
    """A body that stops after its first bytes: httpx raises
    RemoteProtocolError, as for a connection closed mid-body."""

    async def __aiter__(self) -> Any:
        yield b'{"detail": '
        raise httpx.RemoteProtocolError("the body stopped short")


#: Ways the relay cannot read an answer's body, the status having arrived.
UNREAD_FORMS = ["br", "not gzip", "cut short"]


def unreadable(form: str, status: int, headers: Optional[Dict[str, str]] = None) -> Any:
    """An answer of *status* whose body the relay cannot read, by *form*:
    one of :data:`UNREAD_FORMS`, or ``over the cap``."""
    headers = dict(headers or {})
    if form == "over the cap":
        return over_the_cap(status, headers)
    if form == "cut short":
        return httpx.Response(status, headers=headers, stream=CutShort())
    headers["Content-Encoding"] = "br" if form == "br" else "gzip"
    return httpx.Response(
        status, headers=headers, stream=httpx.ByteStream(b'{"detail": "x"}')
    )


def primed_with_files(relay: Any, tmp_path: Any, tools: Any) -> Any:
    """A relay with a data directory that has polled the documents once:
    both held, both files written."""
    data_dir = tmp_path / "relay-data"
    data_dir.mkdir(mode=0o700)
    os.chmod(data_dir, 0o700)
    app = relay(RELAY_DATA_DIR=str(data_dir), uniform=no_jitter)
    tools.run(app.poller.poll_once)
    assert files_in(data_dir) == ["keys", "ruleset"]
    return app, data_dir


def files_in(data_dir: Any) -> List[str]:
    return sorted(p.name.split("-")[0] for p in data_dir.iterdir())


@pytest.mark.regression
@pytest.mark.parametrize("form", UNREAD_FORMS)
@pytest.mark.parametrize(
    "status, sentence",
    [(401, KEY_REFUSED_401), (403, KEY_REFUSED_403), (404, SERVER_TOO_OLD)],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_a_refusal_the_relay_could_not_read_drops_both_documents_and_their_files(
    relay, upstream, documents, tools, tmp_path, status, sentence, which, form
):
    """The status decides, whether or not the body was read."""
    app, data_dir = primed_with_files(relay, tmp_path, tools)
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: unreadable(form, status), documents)
    assert tools.run(app.poller.poll_once) == REFUSED_RETRY_SECONDS
    assert (app.poller.keys, app.poller.ruleset, app.poller.usable()) == (
        None,
        None,
        None,
    )
    assert app.poller.last_error == sentence
    assert list(data_dir.iterdir()) == []


@pytest.mark.parametrize(
    "form, sentence",
    [("br", POLL_INVALID), ("not gzip", POLL_NO_ANSWER), ("cut short", POLL_NO_ANSWER)],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_a_200_the_relay_could_not_read_keeps_what_is_held(
    relay, upstream, documents, tools, tmp_path, form, sentence, which
):
    """A 200 whose body was not read is no sign the document changed: unlike
    one too large, it keeps the ruleset as well as the key list."""
    app, data_dir = primed_with_files(relay, tmp_path, tools)
    keys, ruleset = app.poller.keys, app.poller.ruleset
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: unreadable(form, 200), documents)
    assert tools.run(app.poller.poll_once) == 30
    assert app.poller.ruleset is ruleset
    assert app.poller.keys is not None and app.poller.keys.value == keys.value
    assert app.poller.last_error == sentence
    assert files_in(data_dir) == ["keys", "ruleset"]


@pytest.mark.parametrize("form", UNREAD_FORMS)
@pytest.mark.parametrize(
    "status, headers, delay, sentence",
    [
        (500, None, 30, POLL_ERROR_STATUS),
        (503, None, 30, POLL_ERROR_STATUS),
        (429, {"Retry-After": "120"}, 120, POLL_RATE_LIMITED),
        (400, None, 30, POLL_ERROR_STATUS),
    ],
    ids=["500", "503", "429", "400"],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_an_error_status_the_relay_could_not_read_keeps_what_is_held(
    relay,
    upstream,
    documents,
    tools,
    tmp_path,
    status,
    headers,
    delay,
    sentence,
    which,
    form,
):
    """The status decides: a 5xx or a 400 backs off and a 429 waits for its
    ``Retry-After``, whether or not the body was read."""
    app, data_dir = primed_with_files(relay, tmp_path, tools)
    keys, ruleset = app.poller.keys, app.poller.ruleset
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(
        path, lambda: unreadable(form, status, headers), documents
    )
    assert tools.run(app.poller.poll_once) == delay
    assert app.poller.ruleset is ruleset
    assert app.poller.keys is not None and app.poller.keys.value == keys.value
    assert app.poller.last_error == sentence
    assert files_in(data_dir) == ["keys", "ruleset"]


@pytest.mark.parametrize("form", ["over the cap", *UNREAD_FORMS])
@pytest.mark.parametrize(
    "which, delay, sentence, kept",
    [
        ("ruleset", REFUSED_RETRY_SECONDS, RULESET_FORMAT, ["keys"]),
        ("keys", 30, POLL_ERROR_STATUS, ["keys", "ruleset"]),
    ],
    ids=["ruleset", "keys"],
)
def test_a_422_the_relay_could_not_read_drops_the_ruleset_only_on_its_poll(
    relay, upstream, documents, tools, tmp_path, which, delay, sentence, kept, form
):
    app, data_dir = primed_with_files(relay, tmp_path, tools)
    keys = app.poller.keys
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH
    upstream.reply = answer_on(path, lambda: unreadable(form, 422), documents)
    assert tools.run(app.poller.poll_once) == delay
    assert app.poller.keys is not None and app.poller.keys.value == keys.value
    assert (app.poller.ruleset is not None) == ("ruleset" in kept)
    assert app.poller.last_error == sentence
    assert files_in(data_dir) == kept


def test_a_304_the_relay_could_not_read_confirms_what_is_held(
    relay, upstream, documents, tools
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), uniform=no_jitter)
    tools.run(app.poller.poll_once)
    clock.advance(100)
    upstream.reply = lambda request: unreadable("br", 304)
    tools.run(app.poller.poll_once)
    assert (app.poller.last_error, app.poller.last_cycle_ok) == (None, True)
    assert app.poller.keys.age(app.clock) == app.poller.ruleset.age(app.clock) == 0


@pytest.mark.parametrize(
    "error, sentence",
    [(httpx.ReadTimeout, POLL_NO_ANSWER), (httpx.ConnectError, POLL_UNREACHABLE)],
    ids=["ReadTimeout", "ConnectError"],
)
@pytest.mark.parametrize("which", ["keys", "ruleset"])
def test_an_error_before_the_status_keeps_what_is_held(
    relay, upstream, documents, tools, tmp_path, error, sentence, which
):
    """No status arrived, so none decides: the poll keeps what is held and
    backs off."""
    app, data_dir = primed_with_files(relay, tmp_path, tools)
    keys, ruleset = app.poller.keys, app.poller.ruleset
    path = tools.KEYS_PATH if which == "keys" else tools.RULESET_PATH

    def reply(request):
        if request.url.path == path:
            raise error("no status", request=request)
        return documents.reply(request)

    upstream.reply = reply
    assert tools.run(app.poller.cycle) == 30
    assert app.poller.last_error == sentence
    assert app.poller.ruleset is ruleset
    assert app.poller.keys is not None and app.poller.keys.value == keys.value
    assert files_in(data_dir) == ["keys", "ruleset"]


def test_a_poll_answer_compressed_once_is_read(relay, upstream, documents, tools):
    import gzip

    def compressed(request):
        plain = documents.reply(request)
        return httpx.Response(
            plain.status_code,
            stream=httpx.ByteStream(gzip.compress(plain.content)),
            headers={"ETag": plain.headers["etag"], "Content-Encoding": "gzip"},
        )

    upstream.reply = compressed
    app = relay()
    tools.run(app.poller.poll_once)
    assert app.poller.usable() is not None
    assert app.poller.last_error is None


def test_an_unexpected_error_is_a_failed_cycle_never_a_crash(
    primed, upstream, tools, monkeypatch
):
    app = primed()

    def broken(*args):
        raise KeyError("a bug")

    monkeypatch.setattr(app.poller, "_confirm", broken)
    assert tools.run(app.poller.cycle) == 30
    assert app.poller.last_error == polls.POLL_FAILED
    assert app.poller.last_cycle_ok is False
    assert app.poller.usable() is not None


def test_age_is_counted_from_the_last_answer_and_a_failure_never_resets_it(
    relay, upstream, documents, tools
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), uniform=no_jitter)
    tools.run(app.poller.poll_once)
    upstream.reply = lambda request: httpx.Response(503)
    for _ in range(3):
        clock.advance(100)
        tools.run(app.poller.poll_once)
    assert app.poller.ruleset.age(app.clock) == app.poller.keys.age(app.clock) == 300
    upstream.reply = documents.reply
    tools.run(app.poller.poll_once)
    assert app.poller.ruleset.age(app.clock) == 0


def test_past_the_stale_limit_nothing_is_answered_and_within_it_everything_is(
    relay, upstream, documents, call, tools
):
    clock = tools.FakeClock()
    app = relay(clock=clock.clock(), uniform=no_jitter, RELAY_MAX_STALE_SECONDS="120")
    tools.run(app.poller.poll_once)
    upstream.reply = lambda request: httpx.Response(503)
    clock.advance(120)
    tools.run(app.poller.poll_once)
    assert app.poller.usable() is not None
    clock.advance(0.5)
    assert app.poller.usable() is None
    upstream.requests.clear()
    check(app, call, tools)
    assert [r.url.path for r in upstream.requests] == [
        "/api/v1/feature-flags/evaluate/" + OFF_THEN_ON
    ]


def test_with_no_stale_limit_the_relay_answers_however_old(
    primed, upstream, call, tools
):
    clock = tools.FakeClock()
    app = primed(clock=clock.clock())
    upstream.reply = lambda request: httpx.Response(503)
    clock.advance(30 * 24 * 3600)
    tools.run(app.poller.poll_once)
    assert app.poller.usable() is not None


def test_a_poll_held_open_does_not_hold_a_flag_check(primed, upstream, tools):
    """The polls run beside the requests, never on their path: while a poll
    waits for a server that does not answer, a check is answered at once."""
    app = primed()
    release = asyncio.Event()

    async def held_open(request):
        await release.wait()
        return httpx.Response(503, stream=httpx.ByteStream(b""))

    upstream.transport = httpx.MockTransport(held_open)
    app.poller.transport = upstream.transport

    async def scenario() -> Any:
        polling = asyncio.ensure_future(app.poller.poll_once())
        await asyncio.sleep(0)
        answer = await asyncio.wait_for(
            tools.request(
                app,
                "GET",
                b"/api/v1/feature-flags/evaluate/str-contains-0?user_id=user-1",
                headers=[("X-API-Key", tools.CLIENT_KEY)],
            ),
            timeout=5,
        )
        assert not polling.done()
        release.set()
        await polling
        return answer

    answer = asyncio.run(scenario())
    assert answer.status == 200
    assert json.loads(answer.body)["key"] == "str-contains-0"


def test_the_loop_polls_and_reports_on_their_own_timetables(
    relay, upstream, documents, tools
):
    """``run`` until cancelled; ``stop`` sends the last counts once."""
    app = relay()

    async def scenario() -> None:
        task = asyncio.ensure_future(app.run())
        app._background = task
        for _ in range(50):
            await asyncio.sleep(0)
            if app.poller.usable() is not None:
                break
        app.reporter.count({"str-contains-0": True})
        await app.stop()
        assert task.cancelled() or task.done()

    asyncio.run(scenario())
    assert app.poller.usable() is not None
    assert [r["evaluations"][0]["count"] for r in documents.reports] == [1]
