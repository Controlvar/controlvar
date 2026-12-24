"""A token endpoint answer the sign-in cannot read is refused like a wrong one.

Through the real OIDC callback, okta-shaped, in both callback modes (the
dashboard's redirect and the JSON answer) and through both clients the
exchange can use (``requests``, and authlib where it is installed).

The provider is a small HTTP server in this file, on 127.0.0.1. Its
``/v1/authorize`` sends the browser back with a code and the ``state`` it was
given, and its ``/v1/token`` answers 200 with the body each case names:

* an ID token that ends in a lone surrogate (JSON ``"\\ud800"``);
* an ID token whose ``iss`` is a list, or an object;
* an ID token whose ``nonce`` is a lone surrogate;
* a token answer that is a JSON list, a string or ``null``.

Nothing in the API is replaced: the token request goes out over HTTP and its
answer comes back through the client's own parsing.

Each case is compared with an existing refusal, ``fake_oidc_provider.py`` in
its ``wrong-iss`` mode, run in the same test with the same client and callback
mode: the same status and ``Set-Cookie``, and in the dashboard mode the same
``sso_error``. The case's own reason is in the log, nothing is logged as an
unexpected error, and no table gains or loses a row.

Google's token endpoint is a fixed https URL, so google's cases are unit tests
(``modules/backend/tests/unit/services/test_sso_service.py``).

Against Postgres; authentication is real (only the database is overridden).
"""

from __future__ import annotations

import base64
import http.server
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings as core_settings
from backend.app.db.session import get_db as _session_get_db
from backend.app.main import app
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PROVIDER_SCRIPT = Path(__file__).resolve().parents[1] / "api" / "fake_oidc_provider.py"
CLIENT_ID = "answer-client"
CLIENT_SECRET = "answer-secret"
DASH = "https://dash.example.com"
#: The known-answer hand-off hash of test_sso_dashboard_sign_in.py.
HH = "Yw3NKWbEM2aRElRIu7JbT_QSpJxzLbLIq8G4WBvXEN0"

ID_TOKEN_REFUSED = "OIDC ID token refused for SSO config "
EXCHANGE_FAILED = "OIDC token exchange failed"


# ---------------------------------------------------------------------------
# The token endpoint's answers
# ---------------------------------------------------------------------------


def _part(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _id_token(claims: Dict[str, Any]) -> str:
    """Built by hand, so that a claim can hold any JSON value; the API does
    not check an okta ID token's signature."""
    head = _part(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    return f"{head}.{_part(json.dumps(claims).encode())}.{_part(b'not-checked')}"


def _token_answer(id_token: str) -> bytes:
    # json.dumps writes a lone surrogate as the escape "\ud800".
    return json.dumps(
        {
            "access_token": secrets.token_urlsafe(16),
            "token_type": "Bearer",
            "expires_in": 3600,
            "id_token": id_token,
        }
    ).encode()


#: Each case's ``/v1/token`` body, from the claims a right ID token carries.
ANSWERS: Dict[str, Callable[[Dict[str, Any]], bytes]] = {
    "well-formed": lambda c: _token_answer(_id_token(c)),
    "id-token-lone-surrogate": lambda c: _token_answer(_id_token(c) + "\ud800"),
    "iss-list": lambda c: _token_answer(_id_token({**c, "iss": [c["iss"]]})),
    "iss-object": lambda c: _token_answer(_id_token({**c, "iss": {"iss": c["iss"]}})),
    "nonce-lone-surrogate": lambda c: _token_answer(
        _id_token({**c, "nonce": "\ud800"})
    ),
    "token-answer-list": lambda c: b'["access_token"]',
    "token-answer-string": lambda c: b'"access_token"',
    "token-answer-null": lambda c: b"null",
}


class _Answers(http.server.BaseHTTPRequestHandler):
    """Okta's three endpoints at the server's root."""

    def log_message(self, *args: Any) -> None:  # keep the test output clean
        pass

    def _send(self, status: int, body: bytes, location: str = "") -> None:
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        server = self.server
        if url.path == "/v1/authorize":
            code = secrets.token_urlsafe(16)
            server.nonces[code] = query.get("nonce", "")
            back = urlencode({"code": code, "state": query.get("state", "")})
            return self._send(302, b"", f"{query['redirect_uri']}?{back}")
        if url.path == "/v1/userinfo":
            info = {"sub": f"sub-{server.email}", "email": server.email}
            return self._send(200, json.dumps(info).encode())
        return self._send(404, b'{"error": "not_found"}')

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        server = self.server
        nonce = server.nonces.pop(form.get("code", ""), None)
        if urlparse(self.path).path != "/v1/token" or nonce is None:
            return self._send(400, b'{"error": "invalid_grant"}')
        now = int(time.time())
        claims = {
            "iss": server.issuer,
            "sub": f"sub-{server.email}",
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "email": server.email,
            "email_verified": True,
        }
        return self._send(200, server.answer(claims))


@contextmanager
def _answering(email: str, case: str) -> Iterator[str]:
    """The provider of this file, answering ``case``, on 127.0.0.1; its URL."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    server.issuer = f"http://127.0.0.1:{server.server_port}"
    server.email = email
    server.answer = ANSWERS[case]
    server.nonces = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.issuer
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _fake_provider(email: str, mode: str) -> Iterator[str]:
    """``fake_oidc_provider.py`` in ``mode``, in its own process; its URL."""
    proc = subprocess.Popen(
        [sys.executable, str(PROVIDER_SCRIPT), CLIENT_ID, CLIENT_SECRET, email],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "FAKE_OIDC_ID_TOKEN": mode},
    )
    first: List[str] = []
    reader = threading.Thread(
        target=lambda: first.append(proc.stdout.readline()), daemon=True
    )
    reader.start()
    reader.join(timeout=20)
    line = first[0] if first else ""
    if not line.startswith("READY "):
        proc.kill()
        _, err = proc.communicate(timeout=5)
        pytest.fail(f"the fake OIDC provider did not start: {line!r} {err}")
    try:
        yield f"http://127.0.0.1:{int(line.split()[1])}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def browser(db_session: Session) -> Iterator[TestClient]:
    """An anonymous client: only the database is overridden, not authentication.

    A server error is answered as the API answers it, a 500, rather than
    raised into the test."""
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    def override_get_db():
        session = factory()
        session.execute(text("SET search_path TO test_experimentation"))
        try:
            yield session
        finally:
            session.close()

    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    app.dependency_overrides[deps.get_db] = override_get_db
    app.dependency_overrides[_session_get_db] = override_get_db
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


@pytest.fixture
def dashboard(monkeypatch) -> str:
    """One configured dashboard origin, and no PUBLIC_BASE_URL."""
    monkeypatch.setattr(core_settings, "DASHBOARD_ORIGINS", [DASH])
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", None)
    return DASH


@pytest.fixture(params=["requests", "authlib"])
def branch(request, monkeypatch) -> str:
    """Which client the exchange uses."""
    _use(monkeypatch, request.param)
    return request.param


@pytest.fixture(params=["json", "dashboard"])
def callback_mode(request) -> str:
    """How the sign-in started: ``/oidc/okta/login`` (JSON) or the dashboard's."""
    return request.param


def _use(monkeypatch, branch: str) -> None:
    if branch == "authlib":
        pytest.importorskip("authlib")
        if not sso_service._AUTHLIB_AVAILABLE:
            pytest.skip("authlib is not importable by the service")
    else:
        monkeypatch.setattr(sso_service, "_AUTHLIB_AVAILABLE", False)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class Outcome:
    status: int
    set_cookie: List[str]
    #: The dashboard mode's ``/login?...`` parameters, without ``request_id``.
    redirect: Optional[Dict[str, str]]
    #: The JSON mode's ``detail``.
    detail: Optional[str]
    #: The claim each ID token refusal named in the log.
    reasons: List[str]
    #: The log's failed-exchange lines.
    exchange_failures: List[str]
    #: The log's lines about an unexpected error.
    unexpected: List[str]
    #: Each table whose row count changed, with the change.
    written: Dict[str, int]


def _row_counts(db_session: Session) -> Dict[str, int]:
    """The number of rows in each table of the test schema."""
    with db_session.get_bind().connect() as conn:
        names = (
            conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema() "
                    "AND table_type = 'BASE TABLE'"
                )
            )
            .scalars()
            .all()
        )
        counts = {
            name: conn.execute(text(f'SELECT count(*) FROM "{name}"')).scalar_one()
            for name in names
        }
    assert {"users", "audit_logs"} <= set(counts), sorted(counts)
    return counts


def _config(db_session: Session, sso_url: str, domain: str) -> SSOConfig:
    cfg = SSOConfig(
        org_name="Answer Org",
        org_domain=domain,
        provider_type=SSOProviderType.OKTA,
        entity_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        sso_url=sso_url,
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )
    db_session.add(cfg)
    db_session.commit()
    return cfg


def _to_provider_and_back(
    browser: TestClient, domain: str, callback_mode: str
) -> Tuple[str, str]:
    """Start the sign-in, visit the provider; (callback path, cookie)."""
    if callback_mode == "dashboard":
        login = browser.get(
            "/api/v1/auth/sso/login",
            params={"domain": domain, "return_to": DASH, "handoff": HH},
            follow_redirects=False,
        )
    else:
        login = browser.get(
            "/api/v1/auth/sso/oidc/okta/login",
            params={"org_domain": domain},
            follow_redirects=False,
        )
    assert login.status_code == 302, login.text
    (set_cookie,) = login.headers.get_list("set-cookie")
    cookie = set_cookie.split(";", 1)[0]
    assert cookie.startswith(f"{sso_service.OIDC_STATE_COOKIE}=")
    browser.cookies.clear()
    at_provider = requests.get(
        login.headers["location"], allow_redirects=False, timeout=10
    )
    assert at_provider.status_code == 302, at_provider.text
    back = urlparse(at_provider.headers["location"])
    return f"{back.path}?{back.query}", cookie


def _sign_in(
    browser: TestClient,
    db_session: Session,
    caplog,
    sso_url: str,
    domain: str,
    callback_mode: str,
) -> Outcome:
    """A sign-in for ``domain`` against the provider at ``sso_url``; what the
    callback did."""
    cfg = _config(db_session, sso_url, domain)
    callback, cookie = _to_provider_and_back(browser, cfg.org_domain, callback_mode)
    before = _row_counts(db_session)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        resp = browser.get(callback, headers={"cookie": cookie}, follow_redirects=False)
    after = _row_counts(db_session)
    messages = [r.getMessage() for r in caplog.records]

    redirect = detail = None
    if callback_mode == "dashboard":
        location = urlparse(resp.headers.get("location", ""))
        redirect = {k: v[0] for k, v in parse_qs(location.query).items()}
        redirect.pop("request_id", None)
        redirect["at"] = f"{location.scheme}://{location.netloc}{location.path}"
    elif resp.headers.get("content-type", "").startswith("application/json"):
        detail = resp.json().get("detail")
    return Outcome(
        status=resp.status_code,
        set_cookie=resp.headers.get_list("set-cookie"),
        redirect=redirect,
        detail=detail,
        reasons=[
            m.rsplit(": ", 1)[1] for m in messages if m.startswith(ID_TOKEN_REFUSED)
        ],
        exchange_failures=[m for m in messages if m.startswith(EXCHANGE_FAILED)],
        unexpected=[m for m in messages if "unexpected error" in m],
        written={
            name: after.get(name, 0) - count
            for name, count in {**after, **before}.items()
            if after.get(name, 0) != before.get(name, 0)
        },
    )


def _domain() -> str:
    return f"answer-{uuid.uuid4().hex[:8]}.example.com"


def _wrong_iss(
    browser: TestClient, db_session: Session, caplog, callback_mode: str
) -> Outcome:
    """The existing refusal each case is compared with: the fake provider's
    ``wrong-iss`` mode, refused with ``iss`` and nothing written."""
    domain = _domain()
    with _fake_provider(f"user@{domain}", "wrong-iss") as url:
        reference = _sign_in(browser, db_session, caplog, url, domain, callback_mode)
    assert reference.reasons == ["iss"]
    assert reference.written == {}
    assert len(reference.set_cookie) == 1
    assert "Max-Age=0" in reference.set_cookie[0]
    if callback_mode == "dashboard":
        assert reference.status == 302
        assert reference.redirect == {
            "sso_error": "sso_failed",
            "provider": "okta",
            "at": f"{DASH}/login",
        }
    else:
        assert reference.status == 400
        assert reference.detail == "OIDC ID token was not accepted (iss)"
    return reference


def _against_this_file(
    browser: TestClient, db_session: Session, caplog, case: str, callback_mode: str
) -> Outcome:
    """A sign-in against this file's provider answering ``case``."""
    domain = _domain()
    with _answering(f"user@{domain}", case) as url:
        return _sign_in(browser, db_session, caplog, url, domain, callback_mode)


def _assert_refused_like(outcome: Outcome, reference: Outcome) -> None:
    assert outcome.status == reference.status
    assert outcome.set_cookie == reference.set_cookie
    assert outcome.redirect == reference.redirect


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("id-token-lone-surrogate", "malformed"),
        ("iss-list", "iss"),
        ("iss-object", "iss"),
        ("nonce-lone-surrogate", "nonce"),
    ],
)
def test_an_id_token_that_cannot_be_read_is_refused_like_a_wrong_one(
    browser, db_session, caplog, dashboard, branch, callback_mode, case, reason
):
    reference = _wrong_iss(browser, db_session, caplog, callback_mode)
    outcome = _against_this_file(browser, db_session, caplog, case, callback_mode)

    _assert_refused_like(outcome, reference)
    assert outcome.reasons == [reason]
    assert outcome.unexpected == []
    if callback_mode == "json":
        assert outcome.detail == f"OIDC ID token was not accepted ({reason})"
    assert outcome.written == {}


@pytest.mark.regression
@pytest.mark.parametrize(
    "case", ["token-answer-list", "token-answer-string", "token-answer-null"]
)
def test_a_token_answer_that_is_not_an_object_is_refused_like_a_wrong_id_token(
    browser, db_session, caplog, dashboard, monkeypatch, callback_mode, case
):
    """Through the ``requests`` client; authlib's is the test below."""
    _use(monkeypatch, "requests")
    reference = _wrong_iss(browser, db_session, caplog, callback_mode)
    outcome = _against_this_file(browser, db_session, caplog, case, callback_mode)

    _assert_refused_like(outcome, reference)
    assert outcome.exchange_failures == [f"{EXCHANGE_FAILED}: ValueError"]
    assert outcome.unexpected == []
    if callback_mode == "json":
        assert outcome.detail == EXCHANGE_FAILED
    assert outcome.written == {}


@pytest.mark.parametrize(
    "case", ["token-answer-list", "token-answer-string", "token-answer-null"]
)
def test_authlib_refuses_a_token_answer_that_is_not_an_object_too(
    browser, db_session, caplog, dashboard, monkeypatch, callback_mode, case
):
    """The authlib client refused these before the ``requests`` one did."""
    _use(monkeypatch, "authlib")
    reference = _wrong_iss(browser, db_session, caplog, callback_mode)
    outcome = _against_this_file(browser, db_session, caplog, case, callback_mode)

    _assert_refused_like(outcome, reference)
    assert len(outcome.exchange_failures) == 1
    assert outcome.exchange_failures[0].startswith(f"{EXCHANGE_FAILED}: ")
    assert outcome.unexpected == []
    if callback_mode == "json":
        assert outcome.detail == EXCHANGE_FAILED
    assert outcome.written == {}


def test_a_well_formed_answer_signs_in(
    browser, db_session, caplog, dashboard, branch, callback_mode
):
    """The control: the same provider and the same row count sign in, and
    the count sees the account, so the cases above are refused for their own
    reason and ``written == {}`` can fail."""
    outcome = _against_this_file(
        browser, db_session, caplog, "well-formed", callback_mode
    )

    assert outcome.reasons == [] and outcome.exchange_failures == []
    assert outcome.unexpected == []
    if callback_mode == "dashboard":
        assert outcome.status == 302
        assert outcome.redirect["at"] == f"{DASH}/sso/complete"
    else:
        assert outcome.status == 200
    assert outcome.written["users"] == 1
    assert outcome.written["audit_logs"] >= 1
