"""The ACS answers a SAML response it cannot read with a fixed code (#123).

The browser is sent to the dashboard's ``/login?sso_error=sso_failed`` with
``provider=saml`` and the request id an administrator searches the API log
for. What python3-saml said goes to the log, bounded, and never into the
redirect.
"""

from __future__ import annotations

import base64
import uuid
from typing import Iterator
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from backend.app.api import deps
from backend.app.core.config import settings as core_settings
from backend.app.main import app
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service

pytestmark = [pytest.mark.unit, pytest.mark.regression]

MARKER = "MARKERq7z"
REQUEST_ID = "3f9c2e1a-req"
DASH = "https://dash.example.com"


@pytest.fixture(autouse=True)
def public_base_url(monkeypatch) -> None:
    """Set, so the ACS reaches the response: without it the ACS answers 501."""
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", "https://sso.example.com")
    monkeypatch.setattr(core_settings, "DASHBOARD_ORIGINS", [DASH])
    assert sso_service._SAML_AVAILABLE is True, "python3-saml is not importable"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


#: Responses python3-saml cannot read, each carrying MARKER where a parser
#: repeats what it was given.
PAYLOADS = {
    "mismatched-tag": _b64(f"<{MARKER}></r>"),
    "doctype": _b64(
        f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY e SYSTEM "file:///{MARKER}">]>'
        "<r>&e;</r>"
    ),
    "not-base64": f"{MARKER}!!!",
}


def _config() -> SSOConfig:
    return SSOConfig(
        id=uuid.uuid4(),
        org_name="Example",
        org_domain="example.com",
        provider_type=SSOProviderType.SAML,
        entity_id="https://idp.example.com",
        sso_url="https://idp.example.com/sso",
        x509_certificate="CERT_PLACEHOLDER",
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )


@pytest.fixture
def client(monkeypatch) -> Iterator[TestClient]:
    """The app with the configuration lookup answered without a database. A
    response that names no request never reaches the database."""
    config = _config()
    monkeypatch.setattr(sso_service, "get_sso_config_by_id", lambda db, cid: config)
    app.dependency_overrides[deps.get_db] = lambda: MagicMock()
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.mark.parametrize("payload", sorted(PAYLOADS))
def test_an_unreadable_saml_response_gets_a_fixed_message_and_the_request_id(
    client, payload
):
    resp = client.post(
        f"/api/v1/auth/sso/saml/{uuid.uuid4()}/acs",
        data={"SAMLResponse": PAYLOADS[payload]},
        follow_redirects=False,
    )

    assert resp.status_code == 303, resp.text
    location = resp.headers["location"]
    assert location.startswith(f"{DASH}/login?"), location
    params = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    assert params == {
        "sso_error": "sso_failed",
        "provider": "saml",
        "request_id": resp.headers["x-request-id"],
    }
    assert MARKER not in location


@pytest.mark.parametrize("payload", sorted(PAYLOADS))
def test_the_refusal_is_fixed_text(payload):
    with pytest.raises(sso_service.SSORefusal) as refused:
        sso_service.verify_saml_response(_config(), PAYLOADS[payload], None)
    assert (refused.value.status_code, refused.value.detail) == (
        400,
        sso_service.SAML_REFUSED_DETAIL,
    )
    assert refused.value.sso_error == "sso_failed"


@pytest.fixture
def log(monkeypatch) -> MagicMock:
    logger = MagicMock()
    monkeypatch.setattr(sso_service, "logger", logger)
    monkeypatch.setattr(
        sso_service, "get_log_context", lambda: {"request_id": REQUEST_ID}
    )
    return logger


def _logged_line(log: MagicMock) -> tuple:
    calls = [
        c.args
        for c in log.warning.call_args_list
        if c.args and c.args[0].startswith("SAML response refused")
    ]
    assert len(calls) == 1, log.mock_calls
    return calls[0]


def test_the_log_line_carries_the_reason_the_class_and_the_request_id(log):
    with pytest.raises(sso_service.SSORefusal):
        sso_service.verify_saml_response(_config(), PAYLOADS["mismatched-tag"], None)
    fmt, reason, request_id = _logged_line(log)
    line = fmt % (reason, request_id)
    exc_class = reason.split(":")[0]
    assert exc_class.isidentifier() and exc_class[0].isupper(), line
    assert MARKER in reason  # the reason is the operator's, in the log
    assert line.endswith(f"request_id={REQUEST_ID}"), line


def test_the_logged_reason_is_bounded(log):
    with pytest.raises(sso_service.SSORefusal):
        sso_service.verify_saml_response(
            _config(), _b64(f"<{MARKER * 100}></r>" + " " * 1000), None
        )
    _fmt, reason, _request_id = _logged_line(log)
    assert 0 < len(reason) <= sso_service.SAML_LOG_REASON_LIMIT
