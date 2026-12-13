"""The rule for query values that are not logged (backend/app/core/query_redaction.py)."""

from __future__ import annotations

import logging

import pytest

from backend.app.core.alert_hook_tokens import generate_token
from backend.app.core.query_redaction import (
    MAX_QUERY_CHARS,
    QUERY_VALUE_REDACTOR,
    REDACTED,
    TRUNCATED,
    QueryValueRedactor,
    is_oidc_callback,
    redact_query,
    redact_query_params,
    redact_target,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

CALLBACK = "/api/v1/auth/sso/oidc/okta/callback"


@pytest.mark.parametrize(
    "name",
    [
        "code",
        "state",
        "token",
        "access_token",
        "id_token",
        "refresh_token",
        "client_secret",
        "api_key",
        "apikey",
        "password",
        "secret",
        "jwt",
        "CODE",
        "API_KEY",
        "ApiKey",
        "Password",
        "JWT",
        "%73ecret",  # percent-encoded
        "Access_Token",
        "%63ode",  # "code", percent-encoded
        "client%5Fsecret",
        "ID_TOKEN",
        # The end user's attributes on the flag-evaluation routes (#1552).
        pytest.param("context", marks=pytest.mark.regression),
        pytest.param("Context", marks=pytest.mark.regression),
        pytest.param("%63ontext", marks=pytest.mark.regression),
        # The alert hook token header's name, sent as a query key (#2217).
        "X-Controlvar-Alert-Token",
        "x-controlvar-alert-token",
        "X%2DCONTROLVAR-alert-token",
    ],
)
def test_a_listed_name_has_its_value_replaced_on_any_route(name):
    assert redact_query("/api/v1/anything", f"{name}=v4lue-1&page=2") == (
        f"{name}={REDACTED}&page=2"
    )


def test_other_parameters_are_kept_as_sent():
    query = "page=2&sort=-created_at&q=a%20b&codename=x&statex=y&key=k&api=a"
    assert redact_query("/api/v1/experiments", query) == query


def test_every_value_on_the_oidc_callback_is_replaced_and_every_name_kept():
    query = "code=c0de-v4lue&state=st4te-v4lue&session_state=s3ss&iss=https%3A%2F%2Fidp"
    assert redact_query(CALLBACK, query) == (
        f"code={REDACTED}&state={REDACTED}&session_state={REDACTED}&iss={REDACTED}"
    )


@pytest.mark.parametrize(
    "path",
    [
        CALLBACK,
        "/api/v1/auth/sso/oidc/google/callback/",
        "/API/V1/AUTH/SSO/OIDC/okta/CALLBACK",
        "http%3A//host/api/v1/auth/sso/oidc/okta/callback",  # absolute-form target
    ],
)
def test_the_callback_is_recognised(path):
    assert is_oidc_callback(path)


@pytest.mark.parametrize(
    "path",
    ["/api/v1/auth/sso/oidc/okta/login", "/api/v1/auth/sso/login", "/callback"],
)
def test_other_routes_are_not_the_callback(path):
    assert not is_oidc_callback(path)


def test_a_pair_without_a_value_is_kept():
    assert redact_query("/x", "code&token=&debug") == f"code&token={REDACTED}&debug"


def test_an_empty_query_stays_empty():
    assert redact_query("/x", "") == ""


def test_a_target_without_a_query_is_unchanged():
    assert redact_target("/api/v1/auth/sso/oidc/okta/callback") == CALLBACK


def test_a_target_has_its_query_rewritten():
    assert redact_target("/metrics?token=t0ken-v4lue") == f"/metrics?token={REDACTED}"


def test_a_long_query_is_cut_before_it_is_read():
    query = "page=1&" + "a" * (MAX_QUERY_CHARS * 50) + "&code=c0de-v4lue"
    out = redact_query("/x", query)
    assert out.endswith(TRUNCATED)
    assert len(out) <= MAX_QUERY_CHARS + len(TRUNCATED)
    assert "c0de-v4lue" not in out


def test_a_value_cut_at_the_limit_is_still_replaced():
    query = "page=1&code=" + "c" * (MAX_QUERY_CHARS * 2)
    out = redact_query("/x", query)
    assert out == f"page=1&code={REDACTED}{TRUNCATED}"


def test_parsed_parameters_follow_the_same_rule():
    assert redact_query_params(
        "/api/v1/experiments", {"Code": "c", "page": "2", "token": "t"}
    ) == {"Code": REDACTED, "page": "2", "token": REDACTED}
    assert redact_query_params(CALLBACK, {"code": "c", "iss": "i"}) == {
        "code": REDACTED,
        "iss": REDACTED,
    }


def _record(msg, args, name="uvicorn.access"):
    return logging.LogRecord(name, logging.INFO, __file__, 1, msg, args, None)


# An alert hook token in a query string is never logged, whatever the
# parameter is called (#2217). Each row: the query, with {t} for what is sent,
# and how it is logged.
ALERT = "/api/v1/safety/alerts/0b5e6a3c-1d2f-4e5a-9b8c-7d6e5f4a3b2c"
TOKEN_ROWS = {
    "the header's name, underscores": (
        "X_Controlvar_Alert_Token={t}",
        f"X_Controlvar_Alert_Token={REDACTED}",
    ),
    "the header's name, lower case underscores": (
        "x_controlvar_alert_token={t}",
        f"x_controlvar_alert_token={REDACTED}",
    ),
    "the header's name, no separators": (
        "XControlvarAlertToken={t}",
        f"XControlvarAlertToken={REDACTED}",
    ),
    "the header's name, dots": (
        "x.controlvar.alert.token={t}",
        f"x.controlvar.alert.token={REDACTED}",
    ),
    "the header's name, a trailing space": (
        "X-Controlvar-Alert-Token%20={t}&page=2",
        f"X-Controlvar-Alert-Token%20={REDACTED}&page=2",
    ),
    "the header's name, a trailing plus": (
        "X-Controlvar-Alert-Token+={t}",
        f"X-Controlvar-Alert-Token+={REDACTED}",
    ),
    "alert_token": ("alert_token={t}", f"alert_token={REDACTED}"),
    "alert-token": ("alert-token={t}", f"alert-token={REDACTED}"),
    "hook_token": ("page=2&hook_token={t}", f"page=2&hook_token={REDACTED}"),
    "authorization, bearer": (
        "Authorization=Bearer+{t}",
        f"Authorization={REDACTED}",
    ),
    "authorization, bearer, encoded space": (
        "authorization=Bearer%20{t}",
        f"authorization={REDACTED}",
    ),
    "upper case": ("alert_token={T}", f"alert_token={REDACTED}"),
    "first letter encoded": ("alert_token={c63}", f"alert_token={REDACTED}"),
    "underscore encoded": ("alert_token={u5f}", f"alert_token={REDACTED}"),
    "the token alone": ("{t}", REDACTED),
    "the token alone, between others": (
        "page=2&{t}&sort=name",
        f"page=2&{REDACTED}&sort=name",
    ),
    "the token as a name": ("{t}=1&page=2", f"{REDACTED}&page=2"),
}


def _sent(template, token):
    return template.format(
        t=token,
        T=token.upper(),
        c63="%" + format(ord(token[0]), "x") + token[1:],
        u5f=token.replace("_", "%5F", 1),
    )


@pytest.mark.parametrize("row", list(TOKEN_ROWS), ids=list(TOKEN_ROWS))
def test_a_pair_holding_an_alert_hook_token_is_not_logged_under_any_name(row):
    token = generate_token()
    template, logged = TOKEN_ROWS[row]
    query = _sent(template, token)
    assert redact_query("/api/v1/anything", query) == logged
    assert redact_target(f"{ALERT}?{query}") == f"{ALERT}?{logged}"
    record = _record(
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", f"{ALERT}?{query}", "1.1", 401),
    )
    assert QueryValueRedactor().filter(record) is True
    line = record.getMessage()
    assert line == f'127.0.0.1:5000 - "POST {ALERT}?{logged} HTTP/1.1" 401'
    assert token[5:] not in line and token[5:].upper() not in line


def test_a_token_alone_on_the_oidc_callback_is_not_logged():
    token = generate_token()
    assert redact_query(CALLBACK, f"code=c0de&{token}") == f"code={REDACTED}&{REDACTED}"


def test_a_token_cut_at_the_limit_is_still_replaced():
    token = generate_token()
    padding = "p=" + "x" * (MAX_QUERY_CHARS - len("p=") - len("&t=") - 10)
    out = redact_query("/x", f"{padding}&t={token}")
    assert out == f"{padding}&t={REDACTED}{TRUNCATED}"


def test_parsed_parameters_holding_an_alert_hook_token_are_not_logged():
    token = generate_token()
    assert redact_query_params(
        ALERT,
        {
            "X_Controlvar_Alert_Token": token,
            "alert_token": f"Bearer {token.upper()}",
            "page": "2",
        },
    ) == {
        "X_Controlvar_Alert_Token": REDACTED,
        "alert_token": REDACTED,
        "page": "2",
    }
    assert redact_query_params(ALERT, {token: "", "page": "2"}) == {
        REDACTED: REDACTED,
        "page": "2",
    }


def test_a_value_without_a_token_is_kept():
    query = "probe=hello&q=cvah&name=cvahx&page=2"
    assert redact_query("/api/v1/experiments", query) == query
    assert redact_query_params("/x", {"probe": "hello", "q": "cvah"}) == {
        "probe": "hello",
        "q": "cvah",
    }


def test_the_filter_rewrites_uvicorns_access_line():
    record = _record(
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"{CALLBACK}?code=c0de&state=st4te", "1.1", 302),
    )
    assert QueryValueRedactor().filter(record) is True
    assert record.getMessage() == (
        f'127.0.0.1:5000 - "GET {CALLBACK}?code={REDACTED}&state={REDACTED} '
        'HTTP/1.1" 302'
    )


def test_the_filter_leaves_other_records_alone():
    record = _record("Started server process [%d]", (42,), name="uvicorn.error")
    assert QueryValueRedactor().filter(record) is True
    assert record.getMessage() == "Started server process [42]"
    plain = _record("no arguments", ())
    assert QueryValueRedactor().filter(plain) is True
    assert plain.getMessage() == "no arguments"


def test_the_filter_drops_the_whole_query_if_the_rule_fails(monkeypatch):
    def broken(target):
        raise RuntimeError("boom")

    monkeypatch.setattr("backend.app.core.query_redaction.redact_target", broken)
    record = _record("%s", ("/x?code=c0de-v4lue",))
    assert QueryValueRedactor().filter(record) is True
    assert record.getMessage() == f"/x?{REDACTED}"


def test_configure_logging_installs_one_filter_however_often_it_runs():
    import io

    import structlog

    from backend.app.core.logger import configure_logging

    root = logging.root
    handlers, root_level = list(root.handlers), root.level
    saved = structlog.get_config()
    try:
        for _ in range(3):
            configure_logging(json_logs=True, stream=io.StringIO())
        for name in ("uvicorn.access", "uvicorn.error"):
            filters = logging.getLogger(name).filters
            assert filters.count(QUERY_VALUE_REDACTOR) == 1, (name, filters)
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in handlers:
            root.addHandler(handler)
        root.setLevel(root_level)
        structlog.configure(**saved)
