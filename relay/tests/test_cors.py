"""CORS: only the sites in CORS_ORIGINS get CORS headers, and the server's own
Access-Control-* headers never pass through.

A listed site's preflight for a forwarded row is answered by the relay: GET and
POST, Content-Type and X-API-Key, no credentials. Any other site, path or
request gets no Access-Control-* header at all. A ``*`` is refused when the
relay starts (test_settings.py).
"""

from __future__ import annotations

import httpx
import pytest
from controlvar_relay.app import CORS_EXPOSED_HEADERS, NOT_FORWARDED

pytestmark = [pytest.mark.unit]

SITE = "https://app.example.com"
OTHER = "https://other.example.com"


def cors_headers(answer):
    return [name for name in answer.names() if name.startswith("access-control-")]


def preflight(
    method="GET",
    path=b"/api/v1/feature-flags/evaluate/my-flag",
    origin=SITE,
    wanted="x-api-key, content-type",
):
    headers = [("Origin", origin), ("Access-Control-Request-Method", method)]
    if wanted:
        headers.append(("Access-Control-Request-Headers", wanted))
    return path, headers


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", b"/api/v1/feature-flags/evaluate/my-flag"),
        ("POST", b"/api/v1/tracking/track"),
    ],
)
def test_a_listed_sites_preflight_is_answered_by_the_relay(
    relay, upstream, call, method, path
):
    path, headers = preflight(method, path)
    answer = call(relay(CORS_ORIGINS=SITE), "OPTIONS", path, headers=headers)
    assert answer.status == 200
    assert answer.header("access-control-allow-origin") == SITE
    assert answer.header("access-control-allow-methods") == "GET, POST"
    allowed = {
        h.strip().lower()
        for h in answer.header("access-control-allow-headers").split(",")
    }
    assert {"content-type", "x-api-key"} <= allowed
    assert "authorization" not in allowed
    assert answer.header("access-control-max-age") == "600"
    assert answer.all("access-control-allow-credentials") == []
    assert "Origin" in answer.all("vary")
    assert upstream.requests == []


@pytest.mark.parametrize(
    "path, headers, settings",
    [
        preflight(origin=OTHER) + ({"CORS_ORIGINS": SITE},),
        preflight() + ({},),
        preflight(path=b"/api/v1/experiments") + ({"CORS_ORIGINS": SITE},),
        preflight("POST", b"/api/v1/visual-editor/tickets/claim")
        + ({"CORS_ORIGINS": SITE},),
        preflight("PUT") + ({"CORS_ORIGINS": SITE},),
        preflight("POST", b"/api/v1/sdk/ruleset") + ({"CORS_ORIGINS": SITE},),
        preflight(wanted="authorization") + ({"CORS_ORIGINS": SITE},),
        preflight(wanted="x-api-key, cookie") + ({"CORS_ORIGINS": SITE},),
        (b"/api/v1/sdk/ruleset", [("Origin", SITE)], {"CORS_ORIGINS": SITE}),
    ],
    ids=[
        "unlisted site",
        "no CORS_ORIGINS",
        "unlisted path",
        "the refused row",
        "a method not in the table",
        "a method the path does not take",
        "a header not allowed",
        "a cookie",
        "OPTIONS without a preflight",
    ],
)
def test_any_other_preflight_is_404_with_no_cors_header(
    relay, upstream, call, path, headers, settings
):
    answer = call(relay(**settings), "OPTIONS", path, headers=headers)
    assert answer.status == 404
    assert answer.json() == {"detail": NOT_FORWARDED}
    assert cors_headers(answer) == []
    assert upstream.requests == []


def server_cors_answer(request):
    return httpx.Response(
        200,
        json={"enabled": True},
        headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Expose-Headers": "X-Total-Count",
            "Vary": "Origin",
        },
    )


def test_a_listed_sites_answer_carries_the_relays_cors_headers_only(
    relay, upstream, call
):
    upstream.reply = server_cors_answer
    answer = call(
        relay(CORS_ORIGINS=f"{OTHER},{SITE}"),
        "GET",
        b"/api/v1/feature-flags/evaluate/my-flag?user_id=u-1",
        headers=[("Origin", SITE)],
    )
    assert answer.all("access-control-allow-origin") == [SITE]
    assert answer.all("access-control-expose-headers") == [
        ", ".join(CORS_EXPOSED_HEADERS)
    ]
    assert answer.all("access-control-allow-credentials") == []
    assert "origin" not in upstream.only.headers


@pytest.mark.parametrize(
    "settings", [{"CORS_ORIGINS": SITE}, {}], ids=["listed", "none"]
)
def test_an_unlisted_sites_answer_has_no_cors_header(relay, upstream, call, settings):
    upstream.reply = server_cors_answer
    answer = call(
        relay(**settings),
        "GET",
        b"/api/v1/feature-flags/evaluate/my-flag?user_id=u-1",
        headers=[("Origin", OTHER)],
    )
    assert answer.status == 200
    assert cors_headers(answer) == []


#: Origins that are not the listed one, however close: an origin is the exact
#: scheme, host and port, compared whole.
NEAR_MISSES = [
    "https://app.example.com.other.test",
    "https://app.example.comx",
    "https://app.example.co",
    "https://otherapp.example.com",
    "https://sub.app.example.com",
    "http://app.example.com",
    "https://app.example.com:8443",
    "https://app.example.com/",
    "HTTPS://APP.EXAMPLE.COM",
    "null",
]


@pytest.mark.parametrize("origin", NEAR_MISSES)
def test_an_origin_close_to_a_listed_one_gets_no_cors_header(
    relay, upstream, call, origin
):
    upstream.reply = server_cors_answer
    app = relay(CORS_ORIGINS=SITE)
    answer = call(
        app,
        "GET",
        b"/api/v1/feature-flags/evaluate/my-flag?user_id=u-1",
        headers=[("Origin", origin)],
    )
    assert answer.status == 200
    assert cors_headers(answer) == []
    path, headers = preflight(origin=origin)
    answer = call(app, "OPTIONS", path, headers=headers)
    assert answer.status == 404
    assert cors_headers(answer) == []


@pytest.mark.parametrize(
    "method, path, status",
    [
        ("GET", b"/api/v1/experiments", 404),
        ("POST", b"/api/v1/visual-editor/tickets/claim", 404),
    ],
)
def test_a_listed_site_can_read_the_relays_own_answers(
    relay, call, method, path, status
):
    answer = call(relay(CORS_ORIGINS=SITE), method, path, headers=[("Origin", SITE)])
    assert answer.status == status
    assert answer.header("access-control-allow-origin") == SITE


def test_a_listed_site_can_read_a_502(relay, upstream, call):
    def fail(request):
        raise httpx.ConnectError("refused", request=request)

    upstream.reply = fail
    answer = call(
        relay(CORS_ORIGINS=SITE),
        "POST",
        b"/api/v1/tracking/track",
        headers=[("Origin", SITE)],
    )
    assert answer.status == 502
    assert answer.header("access-control-allow-origin") == SITE
