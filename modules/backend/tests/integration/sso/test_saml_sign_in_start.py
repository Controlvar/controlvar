"""Starting a SAML sign-in from the dashboard: ``GET /api/v1/auth/sso/login`` (#123).

For a domain whose active configuration is SAML, ``/login`` answers 302 to the
identity provider's ``sso_url`` with an unsigned AuthnRequest
(HTTP-Redirect), and stores one row: the request's id, the configuration, the
dashboard origin and the hand-off hash. The URL carries neither of the last
two. Without ``PUBLIC_BASE_URL`` or python3-saml it starts nothing and sends
the browser back with ``sso_not_configured``. Each start deletes rows that
expired more than an hour before.

The fixtures here are shared with ``test_saml_sign_in.py``. Against Postgres;
authentication is real (only the database is overridden).
"""

from __future__ import annotations

import logging
import uuid
from typing import Dict, Iterator, List
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings as core_settings
from backend.app.db.session import get_db as _session_get_db
from backend.app.main import app
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.sso.fake_saml_idp import (
    IDP_ENTITY_ID,
    AuthnRequest,
    SigningKey,
    authn_request_of,
    new_signing_key,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

LOGIN = "/api/v1/auth/sso/login"
DASH = "https://dash.example.com"
API = "https://api.example.com"
IDP_SSO_URL = "https://idp.example.test/sso"
#: The known-answer hand-off pair of test_sso_dashboard_sign_in.py.
SECRET = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
HH = "Yw3NKWbEM2aRElRIu7JbT_QSpJxzLbLIq8G4WBvXEN0"


def sp_entity_id(config_id) -> str:
    return f"{API}/api/v1/auth/sso/saml/{config_id}/metadata"


def sp_acs_url(config_id) -> str:
    return f"{API}/api/v1/auth/sso/saml/{config_id}/acs"


@pytest.fixture(scope="module")
def idp_key() -> SigningKey:
    assert sso_service._SAML_AVAILABLE is True, "python3-saml is not importable"
    return new_signing_key()


@pytest.fixture
def domain() -> str:
    return f"saml-{uuid.uuid4().hex[:10]}.example.com"


@pytest.fixture
def dashboard(monkeypatch) -> str:
    """One dashboard origin; PUBLIC_BASE_URL is the API's own origin."""
    monkeypatch.setattr(core_settings, "DASHBOARD_ORIGINS", [DASH])
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", API)
    return DASH


@pytest.fixture
def role_mapping() -> Dict[str, str]:
    return {}


def saml_config(
    db_session: Session,
    domain: str,
    certificate: str,
    role_mapping: Dict[str, str] | None = None,
    **values,
) -> SSOConfig:
    cfg = SSOConfig(
        org_name="SAML Org",
        org_domain=domain,
        provider_type=SSOProviderType.SAML,
        entity_id=values.pop("entity_id", IDP_ENTITY_ID),
        sso_url=values.pop("sso_url", IDP_SSO_URL),
        x509_certificate=certificate,
        role_mapping=role_mapping or {},
        is_enforced=False,
        is_active=True,
    )
    db_session.add(cfg)
    db_session.commit()
    return cfg


@pytest.fixture
def config(db_session: Session, domain: str, idp_key, role_mapping) -> SSOConfig:
    return saml_config(db_session, domain, idp_key.certificate_pem, role_mapping)


@pytest.fixture
def browser(db_session: Session) -> Iterator[TestClient]:
    """An anonymous client: only the database is overridden, not authentication."""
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
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


def start(
    browser: TestClient, domain: str, *, return_to: str = DASH, handoff: str = HH
):
    return browser.get(
        LOGIN,
        params={"domain": domain, "return_to": return_to, "handoff": handoff},
        follow_redirects=False,
    )


def started(browser: TestClient, domain: str, **kwargs) -> AuthnRequest:
    """Start a SAML sign-in; the AuthnRequest the browser carries to the IdP."""
    resp = start(browser, domain, **kwargs)
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"].startswith(f"{IDP_SSO_URL}?"), resp.headers
    return authn_request_of(resp.headers["location"])


def rows(db_session: Session, **where) -> List[Dict]:
    clause = " AND ".join(f"{k} = :{k}" for k in where) or "TRUE"
    result = db_session.execute(
        text(
            "SELECT id, config_id, return_to, handoff_hash, used_at, "
            "EXTRACT(EPOCH FROM expires_at - created_at) AS ttl "
            f"FROM test_experimentation.sso_saml_requests WHERE {clause}"
        ),
        where,
    )
    return [dict(r._mapping) for r in result]


def error_of(resp, origin: str = DASH) -> Dict[str, str]:
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    assert location.startswith(f"{origin}/login?"), location
    params = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    assert set(params) <= {"sso_error", "provider", "idp_error", "request_id"}
    return params


# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_a_saml_domain_goes_to_its_identity_provider(
    browser, db_session, dashboard, config, domain
):
    resp = start(browser, domain)

    assert resp.status_code == 302, resp.text
    assert resp.headers["cache-control"] == "no-store"
    location = resp.headers["location"]
    assert location.startswith(f"{IDP_SSO_URL}?SAMLRequest="), location
    assert "sso_saml_only" not in location

    request = authn_request_of(location)
    assert request.acs_url == sp_acs_url(config.id)
    assert request.destination == IDP_SSO_URL
    assert f">{sp_entity_id(config.id)}</saml:Issuer>" in request.xml
    assert "RequestedAuthnContext" not in request.xml
    assert "NameIDPolicy" not in request.xml
    assert "Signature" not in request.xml


def test_the_relay_state_is_short_and_carries_nothing_of_the_sign_in(
    browser, dashboard, config, domain
):
    request = started(browser, domain)
    relay = request.relay_state or ""
    assert 0 < len(relay.encode()) <= 80
    for value in (HH, SECRET, DASH, "dash.example.com", domain, str(config.id)):
        assert value not in relay


def test_the_start_is_stored_with_ten_minutes_by_the_database_clock(
    browser, db_session, dashboard, config, domain
):
    request = started(browser, domain)

    (row,) = rows(db_session, id=request.id)
    assert row["config_id"] == config.id
    assert (row["return_to"], row["handoff_hash"]) == (DASH, HH)
    assert row["used_at"] is None
    assert float(row["ttl"]) == 600.0


@pytest.mark.regression
def test_each_start_deletes_rows_expired_over_an_hour_ago(
    browser, db_session, dashboard, config, domain
):
    old, recent = f"_old_{uuid.uuid4().hex}", f"_recent_{uuid.uuid4().hex}"
    for row_id, ago in ((old, "61 minutes"), (recent, "59 minutes")):
        db_session.execute(
            text(
                "INSERT INTO test_experimentation.sso_saml_requests "
                "(id, config_id, return_to, handoff_hash, expires_at) "
                f"VALUES (:id, :cfg, :rt, :hh, now() - interval '{ago}')"
            ),
            {"id": row_id, "cfg": config.id, "rt": DASH, "hh": HH},
        )
    db_session.commit()

    started(browser, domain)

    db_session.expire_all()
    assert rows(db_session, id=old) == []
    assert len(rows(db_session, id=recent)) == 1


@pytest.mark.regression
def test_without_public_base_url_nothing_starts(
    browser, db_session, dashboard, config, domain, monkeypatch, caplog
):
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", None)
    caplog.set_level(logging.WARNING)

    params = error_of(start(browser, domain))

    assert (params["sso_error"], params["provider"]) == ("sso_not_configured", "saml")
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1 and "PUBLIC_BASE_URL" in errors[0].getMessage()
    assert rows(db_session, config_id=config.id) == []


@pytest.mark.regression
@pytest.mark.parametrize("environment", ["development", "test", "staging"])
def test_without_the_library_nothing_starts_in_any_environment(
    browser, db_session, dashboard, config, domain, monkeypatch, caplog, environment
):
    monkeypatch.setattr(core_settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(sso_service, "_SAML_AVAILABLE", False)
    caplog.set_level(logging.WARNING)

    params = error_of(start(browser, domain))

    assert (params["sso_error"], params["provider"]) == ("sso_not_configured", "saml")
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1 and "python3-saml" in errors[0].getMessage()
    assert rows(db_session, config_id=config.id) == []


def test_a_configuration_without_an_sso_url_starts_nothing(
    browser, db_session, dashboard, domain, idp_key, caplog
):
    cfg = saml_config(db_session, domain, idp_key.certificate_pem, sso_url=None)
    caplog.set_level(logging.WARNING)

    params = error_of(start(browser, domain))

    assert params["sso_error"] == "sso_not_configured"
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
    assert rows(db_session, config_id=cfg.id) == []


def test_an_inactive_saml_configuration_is_not_configured(
    browser, db_session, dashboard, config, domain
):
    config.is_active = False
    db_session.commit()
    assert error_of(start(browser, domain))["sso_error"] == "sso_not_configured"
    assert rows(db_session, config_id=config.id) == []


def test_each_start_is_its_own_request(browser, db_session, dashboard, config, domain):
    first, second = started(browser, domain), started(browser, domain)
    assert first.id != second.id
    assert len(rows(db_session, config_id=config.id)) == 2
