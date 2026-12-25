"""Which requests the relay forwards, and the 404 it gives everything else.

The table (controlvar_relay/paths.py) is matched on the raw path, byte for
byte. A request matching no forwarded row is answered 404 with one fixed
sentence that repeats nothing from the request, and the server never sees it.
"""

from __future__ import annotations

import json

import pytest
from controlvar_relay.app import NOT_FORWARDED, ROWS, match
from controlvar_relay.paths import ANSWER, FORWARD, PATHS, REFUSE

pytestmark = [pytest.mark.unit]

NOT_FORWARDED_BODY = json.dumps(
    {"detail": NOT_FORWARDED}, separators=(",", ":")
).encode()


def filled(template: str, name: str = "plain-name") -> bytes:
    """*template* with every ``{name}`` segment replaced by *name*."""
    return "/".join(
        name if part.startswith("{") else part for part in template.split("/")
    ).encode("latin-1")


def assert_not_forwarded(answer, upstream) -> None:
    assert answer.status == 404, (answer.status, answer.body)
    assert answer.body == NOT_FORWARDED_BODY
    assert upstream.requests == []


def test_every_row_is_answered_or_forwarded_except_the_visual_editor_sign_in():
    assert [(m, t) for m, t, a in PATHS if a == REFUSE] == [
        ("POST", "/api/v1/visual-editor/tickets/claim")
    ]
    assert [(m, t) for m, t, a in PATHS if a == ANSWER] == [
        ("GET", "/api/v1/feature-flags/evaluate/{flag_key}"),
        ("POST", "/api/v1/feature-flags/evaluate/{flag_key}"),
        ("GET", "/api/v1/feature-flags/user/{user_id}"),
    ]
    assert {a for _, _, a in PATHS} == {FORWARD, ANSWER, REFUSE}
    assert len({(m, t) for m, t, _ in PATHS}) == len(PATHS) == 17


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r.method} {r.template}")
def test_each_row_is_the_one_its_own_path_matches(row):
    assert match(row.method, filled(row.template)) is row


@pytest.mark.parametrize(
    "method, target",
    [
        ("GET", b"/api/v1/experiments"),
        ("POST", b"/api/v1/api-keys"),
        ("GET", b"/api/v1/sdk/relay/keys"),
        ("GET", b"/api/v1/tracking/"),
        ("GET", b"/api/v1/tracking/split-url/abc"),
        ("POST", b"/api/v1/feature-flags/"),
        ("GET", b"/api/v1/feature-flags/evaluate"),
        ("GET", b"/health/"),
        ("GET", b"/healthz"),
        ("GET", b"/"),
        ("GET", b"/docs"),
        ("POST", b"/api/v2/tracking/track"),
        ("POST", b"/api/v1/tracking/track/"),
        ("POST", b"/API/V1/tracking/track"),
        ("POST", b"/api/v1/Tracking/track"),
        ("POST", b"/api/v1/tracking/Track"),
        ("GET", b"/api/v1/feature-flags/EVALUATE/my-flag"),
        ("GET", b"/api/v1/SDK/ruleset"),
        ("POST", b"/api/v1/tracking/%74rack"),
    ],
)
def test_a_path_not_in_the_table_is_answered_404(relay, upstream, call, method, target):
    assert_not_forwarded(call(relay(), method, target), upstream)


def check(relay, call, method: str, name: bytes):
    """A flag check of *name* through a new relay, as the SDKs send it: GET
    with the user id in the query, POST with it in the body. Returns the
    answer and the request target."""
    target = b"/api/v1/feature-flags/evaluate/" + name
    if method == "GET":
        target += b"?user_id=u-1"
        return call(relay(), method, target), target
    answer = call(
        relay(),
        method,
        target,
        headers=[("Content-Type", "application/json")],
        body=b'{"user_id":"u-1"}',
    )
    return answer, target


@pytest.mark.parametrize(
    "method, name",
    [
        ("POST", b"activate"),
        ("POST", b"deactivate"),
        ("POST", b"unarchive"),
        ("POST", b"%61ctivate"),
        ("POST", b"de%61ctivate"),
        ("POST", b"%75n%61rchive"),
        ("POST", b"%2561ctivate"),
        ("GET", b"activate"),
        ("GET", b"unarchive"),
        ("POST", b"activated"),
        ("POST", b"reactivate"),
        ("POST", b"Activate"),
    ],
)
def test_a_flag_key_named_like_a_flag_route_is_forwarded_as_sent(
    relay, upstream, call, method, name
):
    """A flag keyed ``activate``, ``deactivate`` or ``unarchive``, in any
    percent-encoding, is checked like any other key: the server's evaluate
    routes take ``.../evaluate/activate`` on POST as on GET (#2413), so the
    relay forwards it byte for byte."""
    answer, target = check(relay, call, method, name)
    assert answer.status == 200, (answer.status, answer.body)
    assert upstream.only.url.raw_path == target


@pytest.mark.parametrize(
    "method, name, refused",
    [
        ("POST", b"planted", True),
        ("POST", b"%70lanted", True),
        ("POST", b"%2570lanted", True),
        ("POST", b"planted-2", False),
        ("GET", b"planted", False),
    ],
)
def test_a_name_in_not_names_is_answered_404_on_its_row_only(
    relay, upstream, call, monkeypatch, method, name, refused
):
    """``NOT_NAMES`` is empty, and the refusal still works: a name planted on
    the POST evaluate row is answered 404 in any percent-encoding and never
    forwarded, and another name, or the same name on GET, is forwarded.
    ``ROWS`` is built from ``NOT_NAMES`` when the app is imported, so the name
    is planted on the row."""
    from dataclasses import replace

    from controlvar_relay import app

    row = ("POST", "/api/v1/feature-flags/evaluate/{flag_key}")
    monkeypatch.setattr(
        app,
        "ROWS",
        tuple(
            replace(r, not_names=frozenset({b"planted"}))
            if (r.method, r.template) == row
            else r
            for r in ROWS
        ),
    )
    answer, target = check(relay, call, method, name)
    if refused:
        assert_not_forwarded(answer, upstream)
    else:
        assert answer.status == 200, (answer.status, answer.body)
        assert upstream.only.url.raw_path == target


@pytest.mark.parametrize(
    "method, target",
    [
        ("GET", b"/api/v1/tracking/track"),
        ("PUT", b"/api/v1/feature-flags/evaluate/my-flag"),
        ("DELETE", b"/api/v1/feature-flags/evaluate/my-flag"),
        ("PATCH", b"/api/v1/tracking/assign"),
        ("HEAD", b"/api/v1/sdk/ruleset"),
        ("POST", b"/api/v1/sdk/ruleset"),
        ("POST", b"/api/v1/feature-flags/user/u-1"),
        ("GET", b"/api/v1/visual-editor/tickets/claim"),
    ],
)
def test_a_listed_path_with_another_method_is_answered_404(
    relay, upstream, call, method, target
):
    assert_not_forwarded(call(relay(), method, target), upstream)


def test_the_visual_editor_sign_in_is_answered_404_and_never_sent(
    relay, upstream, call
):
    answer = call(
        relay(),
        "POST",
        b"/api/v1/visual-editor/tickets/claim",
        headers=[("Content-Type", "application/json")],
        body=b'{"ticket":"t"}',
    )
    assert_not_forwarded(answer, upstream)


@pytest.mark.parametrize(
    "name",
    [
        b"",
        b".",
        b"..",
        b"a%2Fb",
        b"a%2fb",
        b"%2E%2E",
        b"%2e",
        b"a%2Eb",
        b"a%5Cb",
        b"a%5cb",
        b"a\\b",
        b"a%252Fb",
        b"%252E%252E",
        b"a%25252fb",
        b"%25%32%46",
        b"a b",
        b'a"b',
        b"a<b",
        b"a{b",
        b"a|b",
        b"a^b",
        b"a`b",
        b"a#b",
        b"caf\xc3\xa9",
        b"a%zz",
        b"a%4",
        b"a%",
    ],
)
@pytest.mark.parametrize(
    "method, template",
    [(r.method, r.template) for r in ROWS if "{" in r.template],
)
def test_a_name_that_is_not_one_plain_segment_is_not_forwarded(
    relay, upstream, call, method, template, name
):
    answer = call(relay(), method, filled(template).replace(b"plain-name", name))
    assert_not_forwarded(answer, upstream)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_user_id_holding_a_slash_is_checked_per_flag_in_the_query_or_the_body(
    relay, upstream, call, method
):
    """The two routes that take a user id in the path refuse an id holding a
    slash (it is not one plain segment), so a relay user asks for each flag:
    evaluate takes the id in the query (GET) or the body (POST), where the
    relay reads it as the server does, and passes the request on as sent."""
    from controlvar_relay.answers import _body_inputs, _query_inputs

    for template in (
        "/api/v1/feature-flags/user/{user_id}",
        "/api/v1/tracking/assignments/{user_id}",
    ):
        assert match("GET", filled(template, "team%2Fr1123")) is None, template

    path = b"/api/v1/feature-flags/evaluate/my-flag"
    row = match(method, path)
    assert row is not None
    assert (row.method, row.template) == (
        method,
        "/api/v1/feature-flags/evaluate/{flag_key}",
    )
    if method == "GET":
        assert _query_inputs(b"user_id=team%2Fr1123", with_user=True) == (
            "team/r1123",
            None,
        )
        target = path + b"?user_id=team%2Fr1123"
        answer = call(relay(), method, target)
        assert answer.status == 200, (answer.status, answer.body)
        assert upstream.only.url.raw_path == target
        return
    body = b'{"user_id":"team/r1123"}'
    headers = [("Content-Type", "application/json")]
    assert _body_inputs([(b"content-type", b"application/json")], body) == (
        "team/r1123",
        None,
    )
    answer = call(relay(), method, path, headers=headers, body=body)
    assert answer.status == 200, (answer.status, answer.body)
    assert upstream.only.url.raw_path == path
    assert upstream.only.content == body


@pytest.mark.parametrize(
    "method, target",
    [
        ("POST", b"/api/v1//tracking/track"),
        ("POST", b"/api/v1/tracking//track"),
        ("POST", b"/api/v1/./tracking/track"),
        ("POST", b"/api/v1/tracking/./track"),
        ("POST", b"/api/v1/tracking/../tracking/track"),
        ("GET", b"/api/v1/feature-flags/evaluate/../../sdk/ruleset"),
        ("GET", b"/api/v1/feature-flags/evaluate/x/.."),
        ("GET", b"/api/v1/feature-flags/user/../evaluate/x"),
        ("GET", b"//api/v1/sdk/ruleset"),
        ("GET", b"http://elsewhere/api/v1/sdk/ruleset"),
        ("GET", b"/api/v1/sdk/ruleset/."),
    ],
)
def test_a_path_with_an_empty_or_dot_segment_is_not_forwarded(
    relay, upstream, call, method, target
):
    assert_not_forwarded(call(relay(), method, target), upstream)


@pytest.mark.parametrize(
    "query",
    [
        b"user_id=a#b",
        b'user_id=a"b',
        b"user_id=a<b",
        b"user_id=a b",
        b"q=%zz",
        b"q=\xff",
    ],
)
def test_a_query_httpx_would_change_is_not_forwarded(relay, upstream, call, query):
    answer = call(relay(), "GET", b"/api/v1/feature-flags/evaluate/my-flag?" + query)
    assert_not_forwarded(answer, upstream)


@pytest.mark.parametrize(
    "name",
    [
        b"my-flag",
        b"checkout.v2",
        b"user@example.com",
        b"user%40example.com",
        b"50%25off",
        b"a+b",
        b"a:b",
        b"it's",
        b"%E2%9C%93",
        b"%20",
        b"~tilde_1",
    ],
)
def test_a_plain_name_is_forwarded_as_it_was_sent(relay, upstream, call, name):
    target = (
        b"/api/v1/feature-flags/evaluate/" + name + b"?user_id=u%2B1&context=%7B%7D"
    )
    answer = call(relay(), "GET", target)
    assert answer.status == 200
    assert upstream.only.url.raw_path == target


def test_the_404_repeats_nothing_from_the_request(relay, upstream, call):
    answer = call(
        relay(),
        "GET",
        b"/api/v1/users/someone-7f3a?token=query-value-91c2",
        headers=[("X-API-Key", "key-value-55d1")],
    )
    assert_not_forwarded(answer, upstream)
    for sent in (b"someone-7f3a", b"query-value-91c2", b"key-value-55d1", b"users"):
        assert sent not in answer.body
        assert all(sent.decode() not in value for _, value in answer.headers)
