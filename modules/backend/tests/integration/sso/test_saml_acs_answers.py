"""What the SAML ACS answers, through the HTTP route (#123).

* a response it cannot read: 303 to the dashboard's
  ``/login?sso_error=sso_failed&provider=saml``, with the request id the
  response's ``X-Request-ID`` carries;
* an assertion for a deactivated account: ``sso_inactive``, as the OIDC
  sign-in answers, and no code;
* an active account: 303 to the dashboard's ``/sso/complete#code=``.

Against Postgres; authentication is real (only the database is overridden).
"""

from __future__ import annotations

import base64
import uuid
from typing import Iterator
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.db.session import get_db as _session_get_db
from backend.app.main import app
from backend.app.models.user import User, UserRole
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.sso import fake_saml_idp

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.regression]

BASE = "/api/v1/auth/sso"
DASH = "https://dash.example.com"


@pytest.fixture(scope="module")
def key() -> fake_saml_idp.SigningKey:
    assert sso_service._SAML_AVAILABLE is True, "python3-saml is not importable"
    return fake_saml_idp.new_signing_key()


@pytest.fixture
def domain() -> str:
    return f"acs-{uuid.uuid4().hex[:10]}.example.com"


@pytest.fixture
def config(db_session: Session, domain: str, key, monkeypatch) -> SSOConfig:
    # Without PUBLIC_BASE_URL the ACS answers 501 before it reads anything.
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "https://sso.example.com")
    monkeypatch.setattr(settings, "DASHBOARD_ORIGINS", [DASH])
    cfg = SSOConfig(
        org_name="ACS Org",
        org_domain=domain,
        provider_type=SSOProviderType.SAML,
        entity_id=fake_saml_idp.IDP_ENTITY_ID,
        sso_url="https://idp.example.com/sso",
        x509_certificate=key.certificate_pem,
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )
    db_session.add(cfg)
    db_session.commit()
    return cfg


@pytest.fixture
def anonymous(db_session: Session) -> Iterator[TestClient]:
    """Only the database is overridden; authentication is real."""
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


def test_an_unreadable_response_gets_the_fixed_message_with_the_request_id(
    anonymous: TestClient, config: SSOConfig
):
    marker = "MARKERq7z"
    body = base64.b64encode(f"<{marker}></r>".encode()).decode()

    resp = anonymous.post(
        f"{BASE}/saml/{config.id}/acs",
        data={"SAMLResponse": body},
        follow_redirects=False,
    )

    assert resp.status_code == 303, resp.text
    location = resp.headers["location"]
    assert location.startswith(f"{DASH}/login?"), location
    # Spelled out: this is what the dashboard shows, and docs/auth/sso.md
    # quotes the code.
    assert {k: v[0] for k, v in parse_qs(urlparse(location).query).items()} == {
        "sso_error": "sso_failed",
        "provider": "saml",
        "request_id": resp.headers["x-request-id"],
    }
    assert marker not in location


def test_a_deactivated_account_is_refused_like_the_oidc_sign_in(
    anonymous: TestClient, db_session: Session, config: SSOConfig, domain, key
):
    email = f"former-{uuid.uuid4().hex[:6]}@{domain}"
    db_session.add(
        User(
            username=f"u_{uuid.uuid4().hex[:10]}",
            email=email,
            hashed_password="not-a-real-hash",
            is_active=False,
            role=UserRole.VIEWER,
        )
    )
    db_session.commit()

    resp = fake_saml_idp.sign_in(anonymous, config, key, email, return_to=DASH)

    assert fake_saml_idp.sso_error_of(resp) == "sso_inactive"
    assert "#code=" not in resp.headers["location"]


def test_an_active_account_gets_the_hand_off(
    anonymous: TestClient, config: SSOConfig, domain, key
):
    """The positive control for the refusal above."""
    email = f"active-{uuid.uuid4().hex[:6]}@{domain}"
    resp = fake_saml_idp.sign_in(anonymous, config, key, email, return_to=DASH)
    assert resp.status_code == 303, resp.text
    assert resp.headers["location"].startswith(f"{DASH}/sso/complete#code=")
