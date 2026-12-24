"""Signing in with Microsoft Entra ID (``azure_ad``) through the real routes.

The browser is the test client. Microsoft Entra ID is ``fake_oidc_provider.py``
in its Entra shape (``FAKE_OIDC_ENTRA_TENANT``), in its own process on this
machine. The API reaches it the way it reaches Microsoft: through the
configuration, whose ``sso_url`` names the tenant, and the three constants
``ENTRA_AUTHORITY``, ``ENTRA_USERINFO_URL`` and ``ENTRA_KEYS_URL``, which
these tests point at the local provider (a monkeypatch). The issuer the API
accepts stays Microsoft's own string.

What this pins:

* a sign-in from the dashboard ends in a session ``/auth/me`` accepts, and
  the provider was asked for its four paths and nothing else;
* the ID token is accepted only when it is signed with a key from the
  tenant's key set: one signed with another key, one with ``alg`` ``none``,
  one with no ``kid`` or a ``kid`` the set lacks, and one from a token
  endpoint elsewhere are refused (``signature``), in both callback modes;
* the key set is fetched once for each sign-in, so a key the tenant rotates
  in signs in at the next one; a key set that cannot be fetched or used is
  ``sso_failed`` (``keys`` or ``signature``) and never a 500;
* a token answer that cannot be read (an ID token or a ``nonce`` with a lone
  surrogate, an ``iss`` that is not a string, an answer that is not a JSON
  object) is refused as a wrong ``iss`` is, never a 500, and writes nothing;
* each refusal goes back to the dashboard with its code, no hand-off code,
  and no account created;
* groups given by object ID map to roles; a group overage leaves an
  account's role as it was;
* a superuser account is refused in both callback modes, and nothing about
  it changes, while an admin and a viewer sign in;
* the save-time rule, through the API and in development too; a
  configuration saved before it starts no sign-in.

Against Postgres; authentication is real (only the database is overridden).
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Tuple
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings as core_settings
from backend.app.db.session import get_db as _session_get_db
from backend.app.main import app
from backend.app.models.audit_log import AuditLog
from backend.app.models.user import User, UserRole
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PROVIDER_SCRIPT = Path(__file__).resolve().parents[1] / "api" / "fake_oidc_provider.py"
LOGIN = "/api/v1/auth/sso/login"
EXCHANGE = "/api/v1/auth/sso/exchange"
CONFIGS = "/api/v1/auth/sso/configs"
DASH = "https://dash.example.com"
API = "https://api.example.com"
#: The known-answer hand-off pair of test_sso_dashboard_sign_in.py.
SECRET = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
HH = "Yw3NKWbEM2aRElRIu7JbT_QSpJxzLbLIq8G4WBvXEN0"
EXPIRING_COOKIE = (
    f'{sso_service.OIDC_STATE_COOKIE}=""; HttpOnly; Max-Age=0; Path=/; '
    "SameSite=lax; Secure"
)


def _issuer(tenant: str) -> str:
    return f"https://login.microsoftonline.com/{tenant}/v2.0"


def _keys_path(tenant: str) -> str:
    return f"/{tenant}/discovery/v2.0/keys"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def client_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def client_secret() -> str:
    """Made when the test runs."""
    return secrets.token_urlsafe(24)


@pytest.fixture
def domain() -> str:
    return f"entra-{uuid.uuid4().hex[:8]}.example.com"


@pytest.fixture
def email(domain) -> str:
    return f"ent-{uuid.uuid4().hex[:8]}@{domain}"


@pytest.fixture
def mode() -> str:
    """The provider's mode; overridden per test."""
    return "good"


@pytest.fixture
def group_ids() -> List[str]:
    """The object IDs of the groups the provider's ID token carries."""
    return [str(uuid.uuid4()), str(uuid.uuid4())]


@contextmanager
def _fake_entra(
    email: str,
    mode: str,
    tenant: str,
    client_id: str,
    client_secret: str,
    group_ids: List[str],
) -> Iterator[str]:
    """A provider in its Entra shape, on 127.0.0.1, with its own signing key;
    its base URL."""
    proc = subprocess.Popen(
        [sys.executable, str(PROVIDER_SCRIPT), client_id, client_secret, email],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={
            **os.environ,
            "FAKE_OIDC_ENTRA_TENANT": tenant,
            "FAKE_OIDC_ID_TOKEN": mode,
            "FAKE_OIDC_GROUPS": ",".join(group_ids),
        },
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


@pytest.fixture
def provider(email, mode, tenant, client_id, client_secret, group_ids) -> Iterator[str]:
    """The tenant's provider in its Entra shape, on 127.0.0.1; its base URL."""
    with _fake_entra(email, mode, tenant, client_id, client_secret, group_ids) as url:
        yield url


@pytest.fixture
def entra(provider, monkeypatch) -> str:
    """The three constants pointed at the local provider, for this test only.

    ``raising=False`` for ``ENTRA_KEYS_URL`` only, so that the regression
    tests below also run, and fail for their own reason, on a tree without
    the key set.
    """
    monkeypatch.setattr(sso_service, "ENTRA_AUTHORITY", provider)
    monkeypatch.setattr(sso_service, "ENTRA_USERINFO_URL", f"{provider}/oidc/userinfo")
    monkeypatch.setattr(
        sso_service,
        "ENTRA_KEYS_URL",
        f"{provider}/{{tenant}}/discovery/v2.0/keys",
        raising=False,
    )
    return provider


@pytest.fixture
def dashboard(monkeypatch) -> str:
    """One dashboard origin; PUBLIC_BASE_URL is the API's own origin."""
    monkeypatch.setattr(core_settings, "DASHBOARD_ORIGINS", [DASH])
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", API)
    return DASH


@pytest.fixture
def config(
    db_session: Session, entra, domain, tenant, client_id, client_secret
) -> SSOConfig:
    cfg = SSOConfig(
        org_name="Entra Org",
        org_domain=domain,
        provider_type=SSOProviderType.AZURE_AD,
        entity_id=client_id,
        sso_url=_issuer(tenant),
        client_secret=client_secret,
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )
    db_session.add(cfg)
    db_session.commit()
    return cfg


@pytest.fixture
def browser(db_session: Session) -> Iterator[TestClient]:
    """An anonymous client: only the database is overridden, not authentication.

    An unhandled error is the 500 a browser would get, not an exception in
    the test, so that a test can say a 500 never happens.
    """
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


@pytest.fixture(autouse=True, params=["requests", "authlib"])
def branch(request, monkeypatch) -> str:
    """The API's two ways of calling the provider: every test here runs on
    each. CI's Module Tests have both."""
    if request.param == "authlib":
        pytest.importorskip("authlib")
        if not sso_service._AUTHLIB_AVAILABLE:
            pytest.skip("authlib is not importable by the service")
    else:
        monkeypatch.setattr(sso_service, "_AUTHLIB_AVAILABLE", False)
    return request.param


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _start(browser: TestClient, domain: str):
    return browser.get(
        LOGIN,
        params={"domain": domain, "return_to": DASH, "handoff": HH},
        follow_redirects=False,
    )


def _cookie_of(resp) -> str:
    (set_cookie,) = resp.headers.get_list("set-cookie")
    cookie = set_cookie.split(";", 1)[0]
    assert cookie.startswith(f"{sso_service.OIDC_STATE_COOKIE}=")
    return cookie


def _to_provider_and_back(browser: TestClient, login) -> tuple:
    """Visit the provider the 302 *login* names; (callback path, cookie)."""
    assert login.status_code == 302, login.text
    cookie = _cookie_of(login)
    browser.cookies.clear()
    at_provider = requests.get(
        login.headers["location"], allow_redirects=False, timeout=10
    )
    assert at_provider.status_code == 302, at_provider.text
    back = urlparse(at_provider.headers["location"])
    return f"{back.path}?{back.query}", cookie


def _sign_in(browser: TestClient, domain: str):
    callback, cookie = _to_provider_and_back(browser, _start(browser, domain))
    return browser.get(callback, headers={"cookie": cookie}, follow_redirects=False)


def _error_of(resp) -> Dict[str, str]:
    """The `/login?sso_error=...` redirect's parameters, after checking its shape."""
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    assert location.startswith(f"{DASH}/login?"), location
    assert resp.headers.get_list("set-cookie") == [EXPIRING_COOKIE]
    assert "#" not in location and "code=" not in location
    params = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    assert set(params) <= {"sso_error", "provider", "idp_error", "request_id"}
    assert params["provider"] == "azure_ad"
    return params


def _code_of(resp) -> str:
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    prefix = f"{DASH}/sso/complete#code="
    assert location.startswith(prefix), location
    return location[len(prefix) :]


def _session_of(browser: TestClient, code: str) -> dict:
    exchanged = browser.post(EXCHANGE, json={"code": code, "secret": SECRET})
    assert exchanged.status_code == 200, exchanged.text
    me = browser.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {exchanged.json()['access_token']}"},
    )
    assert me.status_code == 200, me.text
    return me.json()


def _calls(provider: str) -> List[str]:
    """Every path the provider was asked for, in order."""
    return requests.get(f"{provider}/_calls", timeout=10).json()["calls"]


def _account(db_session: Session, email: str, role: UserRole, superuser: bool) -> User:
    user = User(
        username=f"acct-{uuid.uuid4().hex[:8]}",
        email=email,
        hashed_password="x",
        is_active=True,
        is_superuser=superuser,
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _user(db_session: Session, email: str):
    db_session.expire_all()
    return db_session.query(User).filter(User.email == email).first()


# ---------------------------------------------------------------------------
# A sign-in
# ---------------------------------------------------------------------------


def test_an_entra_sign_in_from_the_dashboard_ends_in_a_session(
    browser, config, dashboard, email, entra, tenant, client_id, branch, db_session
):
    login = _start(browser, domain=config.org_domain)
    assert login.status_code == 302, login.text
    location = login.headers["location"]
    assert location.startswith(f"{entra}/{tenant}/oauth2/v2.0/authorize?"), location
    query = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    assert query["client_id"] == client_id
    assert query["redirect_uri"] == f"{API}/api/v1/auth/sso/oidc/azure_ad/callback"
    assert query["scope"] == "openid email profile"
    assert query["code_challenge_method"] == "S256" and query["nonce"]

    callback, cookie = _to_provider_and_back(browser, login)
    resp = browser.get(callback, headers={"cookie": cookie}, follow_redirects=False)
    me = _session_of(browser, _code_of(resp))
    assert me["email"] == email

    # The provider was asked for its four paths, and for nothing else: no
    # group lookup, whatever the token says.
    assert _calls(entra) == [
        f"/{tenant}/oauth2/v2.0/authorize",
        f"/{tenant}/oauth2/v2.0/token",
        _keys_path(tenant),
        "/oidc/userinfo",
    ]
    user = _user(db_session, email)
    assert (user.role, user.external_id) == (UserRole.VIEWER, f"sub-{email}")


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("other-tenant", "sso_failed"),
        ("consumer-tenant", "sso_failed"),
        ("wrong-iss", "sso_failed"),
        ("other-tid", "sso_failed"),
        ("wrong-aud", "sso_failed"),
        ("wrong-nonce", "sso_failed"),
        ("edov-false", "sso_unverified"),
        ("edov-absent", "sso_unverified"),
        ("edov-string", "sso_unverified"),
        ("guest", "sso_account"),
        ("guest-empty-idp", "sso_account"),
        ("guest-v1-issuer", "sso_account"),
        ("sub-mismatch", "sso_account"),
        ("no-email", "sso_email"),
        ("access-denied", "sso_idp_error"),
    ],
)
def test_each_refusal_goes_back_with_its_code_and_creates_no_account(
    browser, config, dashboard, email, db_session, mode, code
):
    params = _error_of(_sign_in(browser, config.org_domain))
    assert params["sso_error"] == code
    assert _user(db_session, email) is None


def test_a_client_secret_the_provider_refuses_ends_in_sso_failed(
    browser, config, dashboard, email, db_session, caplog
):
    """An expired secret: the token exchange is refused with ``invalid_client``."""
    config.client_secret = secrets.token_urlsafe(24)
    db_session.commit()
    with caplog.at_level(logging.ERROR, logger=sso_service.logger.name):
        params = _error_of(_sign_in(browser, config.org_domain))
    assert params["sso_error"] == "sso_failed"
    assert "OIDC token exchange failed" in caplog.text
    assert "(invalid_client)" in caplog.text
    assert _user(db_session, email) is None


def test_groups_given_by_object_id_map_to_roles(
    browser, config, dashboard, email, db_session, group_ids
):
    config.role_mapping = {group_ids[1]: "developer", "Developers": "admin"}
    db_session.commit()
    _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    assert _user(db_session, email).role == UserRole.DEVELOPER


@pytest.mark.parametrize("mode", ["overage"])
def test_a_group_overage_leaves_an_accounts_role_as_it_was(
    browser, config, dashboard, email, db_session, group_ids, entra, caplog, mode
):
    account = _account(db_session, email, UserRole.ANALYST, superuser=False)
    config.role_mapping = {group_ids[0]: "admin", group_ids[1]: "admin"}
    db_session.commit()
    with caplog.at_level(logging.WARNING, logger=sso_service.logger.name):
        me = _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    assert me["id"] == str(account.id)
    assert _user(db_session, email).role == UserRole.ANALYST
    assert "more groups than a token carries" in caplog.text
    # The token pointed at another place to read the groups; nothing went there.
    assert len(_calls(entra)) == 4


# ---------------------------------------------------------------------------
# A superuser signs in with a password
# ---------------------------------------------------------------------------


def _json_callback(browser: TestClient, domain: str):
    """The API and CLI sign-in: its callback answers JSON."""
    login = browser.get(
        "/api/v1/auth/sso/oidc/azure_ad/login",
        params={"org_domain": domain},
        follow_redirects=False,
    )
    callback, cookie = _to_provider_and_back(browser, login)
    return browser.get(callback, headers={"cookie": cookie})


@pytest.mark.parametrize("callback", ["dashboard", "json"])
@pytest.mark.parametrize(
    "mapped", [False, True], ids=["no-group-mapped", "viewer-mapped"]
)
def test_a_superuser_account_is_refused_and_left_as_it_was(
    browser, config, dashboard, email, db_session, group_ids, callback, mapped
):
    root = _account(db_session, email, UserRole.ADMIN, superuser=True)
    if mapped:
        config.role_mapping = {group_ids[0]: "viewer"}
        db_session.commit()
    if callback == "dashboard":
        assert _error_of(_sign_in(browser, config.org_domain))["sso_error"] == (
            "sso_account"
        )
    else:
        resp = _json_callback(browser, config.org_domain)
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"] == sso_service.SUPERUSER_ACCOUNT_DETAIL
        assert "access_token" not in resp.text
    db_session.expire_all()
    row = db_session.get(User, root.id)
    assert (row.role, row.is_superuser) == (UserRole.ADMIN, True)
    assert db_session.query(AuditLog).filter(AuditLog.entity_id == root.id).all() == []


@pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.VIEWER])
def test_an_admin_or_a_viewer_in_the_domain_still_signs_in(
    browser, config, dashboard, email, db_session, group_ids, role
):
    account = _account(db_session, email, role, superuser=False)
    config.role_mapping = {group_ids[0]: "viewer"}
    db_session.commit()
    me = _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    assert me["id"] == str(account.id)
    assert _user(db_session, email).role == UserRole.VIEWER


def test_the_api_sign_in_answers_json_with_a_session(browser, config, dashboard, email):
    resp = _json_callback(browser, config.org_domain)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["email"], body["provider"]) == (email, "azure_ad")
    me = browser.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert me.status_code == 200, me.text


# ---------------------------------------------------------------------------
# The signature, and the tenant's key set
# ---------------------------------------------------------------------------


def _reasons(caplog) -> List[str]:
    """The reason of each ID token refusal the API logged, in order."""
    prefix = "OIDC ID token refused for SSO config "
    return [
        record.getMessage().split(": ", 1)[1].split(" ", 1)[0]
        for record in caplog.records
        if record.name == sso_service.logger.name
        and record.getMessage().startswith(prefix)
    ]


def _assert_refused(
    browser: TestClient,
    domain: str,
    callback: str,
    reason: str,
    caplog,
) -> None:
    """A sign-in through *domain* in *callback* mode is refused for *reason*:
    the dashboard gets ``sso_failed`` with a Request ID, the API and CLI
    sign-in a 400 naming *reason*; no hand-off code, no session, never a 500.
    """
    with caplog.at_level(logging.WARNING, logger=sso_service.logger.name):
        if callback == "dashboard":
            params = _error_of(_sign_in(browser, domain))
            assert params["sso_error"] == "sso_failed"
            assert params.get("request_id")
        else:
            resp = _json_callback(browser, domain)
            assert resp.status_code == 400, resp.text
            assert resp.json()["detail"] == (
                f"OIDC ID token was not accepted ({reason})"
            )
            assert "access_token" not in resp.text
    assert _reasons(caplog) == [reason]


@pytest.mark.regression
@pytest.mark.parametrize("mode", ["foreign-key"])
def test_an_entra_token_signed_by_another_key_is_refused(
    browser, config, dashboard, email, db_session, caplog, mode
):
    """The same claims and header as an accepted token, signed with a key the
    tenant's key set does not hold: ``sso_failed``, no account."""
    _assert_refused(browser, config.org_domain, "dashboard", "signature", caplog)
    assert _user(db_session, email) is None


@pytest.mark.regression
@pytest.mark.parametrize("mode", ["alg-none"])
def test_an_entra_token_with_alg_none_is_refused(
    browser, config, dashboard, email, db_session, caplog, mode
):
    """``alg`` ``none`` and no signature: ``sso_failed``, no account."""
    _assert_refused(browser, config.org_domain, "dashboard", "signature", caplog)
    assert _user(db_session, email) is None


@pytest.mark.parametrize("callback", ["dashboard", "json"])
@pytest.mark.parametrize("mode", ["foreign-key", "alg-none", "no-kid", "other-kid"])
def test_a_token_the_tenants_keys_do_not_verify_is_refused_after_one_fetch(
    browser, config, dashboard, email, db_session, entra, tenant, caplog, callback, mode
):
    """Another key, ``alg`` ``none``, no ``kid``, a ``kid`` the set lacks: in
    both callback modes ``signature``, after exactly one fetch of the key set,
    and no request after it."""
    _assert_refused(browser, config.org_domain, callback, "signature", caplog)
    assert _user(db_session, email) is None
    assert _calls(entra) == [
        f"/{tenant}/oauth2/v2.0/authorize",
        f"/{tenant}/oauth2/v2.0/token",
        _keys_path(tenant),
    ]


@pytest.mark.regression
def test_a_token_endpoint_elsewhere_signs_no_one_in(
    browser,
    config,
    dashboard,
    email,
    db_session,
    entra,
    tenant,
    client_id,
    client_secret,
    group_ids,
    monkeypatch,
    caplog,
):
    """The authorization and token requests go to another provider, with its
    own key and its own ``kid``, which serves that key at its own keys path;
    the key set still comes from the tenant's. Its token is refused
    (``signature``), and the tenant's provider was asked for its keys once."""
    with _fake_entra(
        email, "good", tenant, client_id, client_secret, group_ids
    ) as elsewhere:
        monkeypatch.setattr(sso_service, "ENTRA_AUTHORITY", elsewhere)
        monkeypatch.setattr(
            sso_service, "ENTRA_USERINFO_URL", f"{elsewhere}/oidc/userinfo"
        )
        # It would verify its own token: its key set is there to be fetched.
        own = requests.get(f"{elsewhere}{_keys_path(tenant)}", timeout=10).json()
        assert (
            own["keys"][0]["kid"]
            != (requests.get(f"{entra}{_keys_path(tenant)}", timeout=10).json())[
                "keys"
            ][0]["kid"]
        )
        _assert_refused(browser, config.org_domain, "dashboard", "signature", caplog)
        assert _calls(elsewhere) == [
            _keys_path(tenant),
            f"/{tenant}/oauth2/v2.0/authorize",
            f"/{tenant}/oauth2/v2.0/token",
        ]
    assert _calls(entra) == [_keys_path(tenant), _keys_path(tenant)]
    assert _user(db_session, email) is None


def test_each_sign_in_fetches_the_key_set_once(
    browser, config, dashboard, email, entra, tenant
):
    """Three sign-ins, three fetches of the key set, each at the tenant's own
    keys path: nothing is kept from one sign-in for the next."""
    for _ in range(3):
        _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    calls = _calls(entra)
    assert [c for c in calls if c.endswith("/keys")] == [_keys_path(tenant)] * 3
    assert len(calls) == 12


def test_a_key_the_tenant_rotates_in_signs_in_at_the_next_sign_in(
    browser, config, dashboard, email, entra, tenant
):
    """The tenant replaces its key, and the key set then holds only the new
    one: the next sign-in fetches the set again (two fetches in all) and is
    accepted."""
    _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    assert _calls(entra).count(_keys_path(tenant)) == 1
    rotated = requests.get(f"{entra}/_rotate", timeout=10).json()
    assert rotated["kid"] != rotated["old"]
    me = _session_of(browser, _code_of(_sign_in(browser, config.org_domain)))
    assert me["email"] == email
    assert _calls(entra).count(_keys_path(tenant)) == 2


@contextmanager
def _key_set_server(
    answer: Callable[[], Tuple[int, Dict[str, str], bytes, float]],
) -> Iterator[str]:
    """A key set on 127.0.0.1 that gives each GET *answer*'s ``(status,
    headers, body, delay in seconds)``; its base URL."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            status, headers, body, delay = answer()
            time.sleep(delay)
            try:
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the API stopped waiting first

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _closed_port() -> int:
    """A port on 127.0.0.1 that nothing listens on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _with_private_members(entry: dict) -> dict:
    """*entry*'s ``kid`` and ``use`` on a key that carries its private members."""
    private = jwt.algorithms.RSAAlgorithm.to_jwk(
        rsa.generate_private_key(public_exponent=65537, key_size=2048), as_dict=True
    )
    return {**private, "kid": entry["kid"], "use": "sig"}


#: Each way the key set can fail, with the reason the refusal names. Every
#: token is otherwise one the API accepts, so the key set is the only reason.
KEY_SET_FAILURES = {
    "a 500": "keys",
    "HTML": "keys",
    "an empty list": "keys",
    "keys that are not a list": "keys",
    "a redirect to keys that verify": "keys",
    "a refused connection": "keys",
    "an answer after the timeout": "keys",
    "a key with its private members": "signature",
    "entries that are not objects": "signature",
}


@pytest.mark.parametrize("callback", ["dashboard", "json"])
@pytest.mark.parametrize("failure", sorted(KEY_SET_FAILURES))
def test_a_key_set_that_cannot_be_used_is_sso_failed_never_a_500(
    browser,
    config,
    dashboard,
    email,
    db_session,
    entra,
    tenant,
    monkeypatch,
    caplog,
    callback,
    failure,
):
    real_url = f"{entra}{_keys_path(tenant)}"
    real = requests.get(real_url, timeout=10).json()
    json_type = {"Content-Type": "application/json"}

    def answer() -> Tuple[int, Dict[str, str], bytes, float]:
        if failure == "a 500":
            return 500, json_type, b'{"error": "server_error"}', 0
        if failure == "HTML":
            return 200, {"Content-Type": "text/html"}, b"<html>sign in</html>", 0
        if failure == "a redirect to keys that verify":
            return 302, {"Location": real_url}, b"", 0
        if failure == "an answer after the timeout":
            return 200, json_type, json.dumps(real).encode(), 2.0
        body = {
            "an empty list": {"keys": []},
            "keys that are not a list": {"keys": {}},
            "a key with its private members": {
                "keys": [_with_private_members(real["keys"][0])]
            },
            "entries that are not objects": {
                "keys": ["key", 7, None, [real["keys"][0]]]
            },
        }[failure]
        return 200, json_type, json.dumps(body).encode(), 0

    # The API waits 0.5 s for each phase; the late answer comes after 2 s,
    # and holds keys that verify the token.
    monkeypatch.setattr(sso_service, "ENTRA_KEYS_TIMEOUT_SECONDS", 0.5)
    with _key_set_server(answer) as server:
        if failure == "a refused connection":
            server = f"http://127.0.0.1:{_closed_port()}"
        monkeypatch.setattr(
            sso_service, "ENTRA_KEYS_URL", f"{server}/{{tenant}}/discovery/v2.0/keys"
        )
        _assert_refused(
            browser, config.org_domain, callback, KEY_SET_FAILURES[failure], caplog
        )
    assert _user(db_session, email) is None


#: Each token answer the API cannot read, as a mode of the stand-in, with the
#: reason its refusal names: an ID token refusal's, or ``exchange`` for a
#: failed token exchange.
TOKEN_ANSWER_REFUSALS = {
    "id-token-lone-surrogate": "malformed",
    "token-response-list": "exchange",
    "token-response-null": "exchange",
    "token-response-string": "exchange",
    "iss-list": "iss",
    "iss-object": "iss",
    "nonce-lone-surrogate": "nonce",
}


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


def _answered(
    browser: TestClient, db_session: Session, caplog, domain: str, callback: str
) -> dict:
    """One sign-in through *domain* in *callback* mode: the callback's status,
    ``Set-Cookie`` and answer, what the API logged, and each table whose row
    count changed."""
    if callback == "dashboard":
        login = _start(browser, domain)
    else:
        login = browser.get(
            "/api/v1/auth/sso/oidc/azure_ad/login",
            params={"org_domain": domain},
            follow_redirects=False,
        )
    path, cookie = _to_provider_and_back(browser, login)
    before = _row_counts(db_session)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        resp = browser.get(path, headers={"cookie": cookie}, follow_redirects=False)
    after = _row_counts(db_session)
    messages = [record.getMessage() for record in caplog.records]
    if callback == "dashboard":
        location = urlparse(resp.headers.get("location", ""))
        answer = {k: v[0] for k, v in parse_qs(location.query).items()}
        answer["request_id"] = bool(answer.pop("request_id", None))
        answer["at"] = f"{location.scheme}://{location.netloc}{location.path}"
    elif resp.headers.get("content-type", "").startswith("application/json"):
        answer = {"detail": resp.json().get("detail")}
    else:
        answer = {"body": resp.text}
    return {
        "status": resp.status_code,
        "set_cookie": resp.headers.get_list("set-cookie"),
        "answer": answer,
        "reasons": _reasons(caplog),
        "exchange": [m for m in messages if m.startswith("OIDC token exchange failed")],
        "unexpected": [m for m in messages if "unexpected error" in m],
        "written": {
            name: after.get(name, 0) - before.get(name, 0)
            for name in {**before, **after}
            if after.get(name, 0) != before.get(name, 0)
        },
    }


@pytest.mark.regression
@pytest.mark.parametrize("callback", ["dashboard", "json"])
@pytest.mark.parametrize("answer", sorted(TOKEN_ANSWER_REFUSALS))
def test_a_token_answer_that_cannot_be_read_is_refused_like_a_wrong_iss(
    browser,
    config,
    dashboard,
    email,
    db_session,
    entra,
    branch,
    caplog,
    callback,
    answer,
):
    """The stand-in answers the token request with *answer*, after a right
    exchange. The callback answers as it does to the stand-in's ``wrong-iss``,
    run first in the same test: the same status and ``Set-Cookie``, and in
    the dashboard mode the same redirect. The log names the refusal's own
    reason and no unexpected error, and no table gains or loses a row: no
    account, session or audit entry."""
    set_mode = f"{entra}/_mode?set="
    assert requests.get(f"{set_mode}wrong-iss", timeout=10).status_code == 200
    reference = _answered(browser, db_session, caplog, config.org_domain, callback)
    assert reference["reasons"] == ["iss"] and reference["written"] == {}
    assert reference["set_cookie"] == [EXPIRING_COOKIE]
    if callback == "dashboard":
        assert (reference["status"], reference["answer"]) == (
            302,
            {
                "sso_error": "sso_failed",
                "provider": "azure_ad",
                "request_id": True,
                "at": f"{DASH}/login",
            },
        )
    else:
        assert (reference["status"], reference["answer"]) == (
            400,
            {"detail": "OIDC ID token was not accepted (iss)"},
        )

    assert requests.get(f"{set_mode}{answer}", timeout=10).status_code == 200
    outcome = _answered(browser, db_session, caplog, config.org_domain, callback)

    assert outcome["status"] == reference["status"]
    assert outcome["set_cookie"] == reference["set_cookie"]
    reason = TOKEN_ANSWER_REFUSALS[answer]
    if reason == "exchange":
        assert outcome["reasons"] == []
        if branch == "requests":
            assert outcome["exchange"] == ["OIDC token exchange failed: ValueError"]
        else:
            assert len(outcome["exchange"]) == 1, outcome["exchange"]
        detail = "OIDC token exchange failed"
    else:
        assert outcome["reasons"] == [reason]
        assert outcome["exchange"] == []
        detail = f"OIDC ID token was not accepted ({reason})"
    if callback == "dashboard":
        assert outcome["answer"] == reference["answer"]
    else:
        assert outcome["answer"] == {"detail": detail}
    assert outcome["unexpected"] == []
    assert outcome["written"] == {}
    assert _user(db_session, email) is None


@pytest.mark.parametrize("callback", ["dashboard", "json"])
def test_the_row_count_sees_a_sign_in(
    browser, config, dashboard, email, db_session, caplog, callback
):
    """The control: the count above sees an account and its audit entry, so
    ``written == {}`` can fail."""
    outcome = _answered(browser, db_session, caplog, config.org_domain, callback)
    assert outcome["status"] == (302 if callback == "dashboard" else 200)
    assert outcome["reasons"] == [] and outcome["unexpected"] == []
    assert outcome["written"]["users"] == 1
    assert outcome["written"]["audit_logs"] >= 1


# ---------------------------------------------------------------------------
# The configuration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("environment", ["development", "test"])
def test_the_save_rule_applies_through_the_api(
    admin_client, monkeypatch, domain, tenant, client_id, environment
):
    monkeypatch.setattr(core_settings, "ENVIRONMENT", environment)
    body = {
        "org_name": "Entra Org",
        "org_domain": domain,
        "provider_type": "azure_ad",
        "entity_id": client_id.upper(),
        "sso_url": "https://login.microsoftonline.com/common/v2.0",
        "client_secret": secrets.token_urlsafe(24),
    }
    refused = admin_client.post(CONFIGS, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == sso_service.ENTRA_CONFIG_DETAIL

    created = admin_client.post(
        CONFIGS, json={**body, "sso_url": _issuer(tenant).upper()}
    )
    assert created.status_code == 201, created.text
    saved = created.json()
    assert (saved["sso_url"], saved["entity_id"]) == (_issuer(tenant), client_id)
    assert "client_secret" not in saved

    for change in ({"entity_id": "my-app"}, {"sso_url": _issuer(tenant) + "/"}):
        resp = admin_client.put(f"{CONFIGS}/{saved['id']}", json=change)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == sso_service.ENTRA_CONFIG_DETAIL
    assert (
        admin_client.put(
            f"{CONFIGS}/{saved['id']}", json={"org_name": "Renamed"}
        ).status_code
        == 200
    )


#: Mistakes an administrator can make in the body of a create, each with what
#: it changes: each is answered the one 400.
SAVE_MISTAKES = {
    "a domain name in place of the tenant ID": {
        "sso_url": "https://login.microsoftonline.com/contoso.onmicrosoft.com/v2.0"
    },
    "no /v2.0": {"sso_url": "https://login.microsoftonline.com/{tenant}"},
    "a trailing slash": {"sso_url": "https://login.microsoftonline.com/{tenant}/v2.0/"},
    "the authorization endpoint": {
        "sso_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
    },
    "the metadata URL": {
        "sso_url": "https://login.microsoftonline.com/{tenant}/v2.0/"
        ".well-known/openid-configuration"
    },
    "common": {"sso_url": "https://login.microsoftonline.com/common/v2.0"},
    "no client secret": {"client_secret": None},
    "a client ID that is not a GUID": {"entity_id": "my-app"},
}


@pytest.mark.parametrize("mistake", sorted(SAVE_MISTAKES))
def test_each_save_mistake_is_answered_400_through_the_api(
    admin_client, domain, tenant, client_id, mistake
):
    body = {
        "org_name": "Entra Org",
        "org_domain": domain,
        "provider_type": "azure_ad",
        "entity_id": client_id,
        "sso_url": _issuer(tenant),
        "client_secret": secrets.token_urlsafe(24),
    }
    for name, value in SAVE_MISTAKES[mistake].items():
        if value is None:
            del body[name]
        else:
            body[name] = value.format(tenant=tenant)
    resp = admin_client.post(CONFIGS, json=body)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == sso_service.ENTRA_CONFIG_DETAIL


def test_a_configuration_saved_before_the_rule_starts_no_sign_in(
    browser, db_session, dashboard, entra, domain, client_id, client_secret
):
    db_session.add(
        SSOConfig(
            org_name="Entra Org",
            org_domain=domain,
            provider_type=SSOProviderType.AZURE_AD,
            entity_id=client_id,
            sso_url="https://login.microsoftonline.com/organizations/v2.0",
            client_secret=client_secret,
            is_active=True,
        )
    )
    db_session.commit()
    params = _error_of(_start(browser, domain))
    assert params["sso_error"] == "sso_failed"
    assert _calls(entra) == []


#: The tenant IDs of Microsoft personal accounts: public, the same everywhere.
PERSONAL_TENANTS = {
    "consumers": "9188040d-6c67-4c5b-b112-36a304b66dad",
    "msa": "f8cdef31-a31e-4b4a-93e4-5f571e91255a",
}


@pytest.mark.regression
@pytest.mark.parametrize("which", sorted(PERSONAL_TENANTS))
def test_a_personal_account_tenant_cannot_be_saved(
    admin_client, domain, client_id, which
):
    resp = admin_client.post(
        CONFIGS,
        json={
            "org_name": "Entra Org",
            "org_domain": domain,
            "provider_type": "azure_ad",
            "entity_id": client_id,
            "sso_url": _issuer(PERSONAL_TENANTS[which]),
            "client_secret": secrets.token_urlsafe(24),
        },
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == sso_service.ENTRA_CONFIG_DETAIL


@pytest.mark.regression
@pytest.mark.parametrize("which", sorted(PERSONAL_TENANTS))
def test_a_stored_personal_account_tenant_signs_no_one_in(
    browser, db_session, dashboard, entra, domain, client_id, client_secret, which
):
    """Stored past the save rule, it starts no sign-in: no URL is built."""
    db_session.add(
        SSOConfig(
            org_name="Entra Org",
            org_domain=domain,
            provider_type=SSOProviderType.AZURE_AD,
            entity_id=client_id,
            sso_url=_issuer(PERSONAL_TENANTS[which]),
            client_secret=client_secret,
            is_active=True,
        )
    )
    db_session.commit()
    assert _error_of(_start(browser, domain))["sso_error"] == "sso_failed"
    assert _calls(entra) == []


@pytest.mark.regression
@pytest.mark.parametrize("where", ["login", "callback"])
def test_a_stored_sso_url_in_upper_case_signs_no_one_in(
    browser, config, dashboard, email, db_session, entra, tenant, where
):
    """Only the exact form a save stores signs in. Stored in upper case
    (written past the save rule), the tenant's own issuer starts no sign-in
    at /login, and at the callback asks for no token: ``sso_failed``, no
    account."""
    upper = _issuer(tenant).upper()
    if where == "login":
        config.sso_url = upper
        db_session.commit()
        assert _error_of(_start(browser, config.org_domain))["sso_error"] == (
            "sso_failed"
        )
        assert _calls(entra) == []
    else:
        callback, cookie = _to_provider_and_back(
            browser, _start(browser, config.org_domain)
        )
        config.sso_url = upper
        db_session.commit()
        resp = browser.get(callback, headers={"cookie": cookie}, follow_redirects=False)
        assert _error_of(resp)["sso_error"] == "sso_failed"
        assert _calls(entra) == [f"/{tenant}/oauth2/v2.0/authorize"]
    assert _user(db_session, email) is None
