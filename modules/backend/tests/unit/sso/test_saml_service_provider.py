"""Each SAML configuration's own service-provider values (#123).

A SAML configuration's entity ID is its metadata URL and its ACS URL is its ACS
route, both under ``PUBLIC_BASE_URL``:
``{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/metadata`` and ``.../acs``.
These pin:

* the metadata names them, with what an IdP reads from it (parsed, never
  matched as text), on the library's path and on the fallback;
* two configurations name two sets of values;
* without ``PUBLIC_BASE_URL`` the metadata and the ACS answer 501 with fixed
  text, in every environment;
* a response the IdP addressed to one configuration is accepted at its ACS and
  refused at another's, under an ``http`` ``PUBLIC_BASE_URL`` on its own port
  too;
* the values are built from ``PUBLIC_BASE_URL``, never from the request;
* an active SAML configuration needs the identity provider's three values.

The expected values are literals built here from a test ``PUBLIC_BASE_URL``
and the configuration's id. Keys and certificates are made when the tests run.
"""

from __future__ import annotations

import base64
import logging
import uuid
from typing import Dict, Iterator, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from defusedxml import ElementTree as DefusedET
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.api import deps
from backend.app.core.config import settings as core_settings
from backend.app.main import app
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.sso import fake_saml_idp as idp
from modules.backend.tests.unit.sso import test_saml_library_validation as saml

pytestmark = [pytest.mark.unit]

MD = "urn:oasis:names:tc:SAML:2.0:metadata"
HTTP_POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
EMAIL_ADDRESS = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"

BASE = "https://sso.example.com"
FIRST = uuid.UUID("1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d")
SECOND = uuid.UUID("6f5e4d3c-2b1a-4c9d-8e7f-a6b5c4d3e2f1")


def _entity_id(base: str, config_id: uuid.UUID) -> str:
    return f"{base}/api/v1/auth/sso/saml/{config_id}/metadata"


def _acs_url(base: str, config_id: uuid.UUID) -> str:
    return f"{base}/api/v1/auth/sso/saml/{config_id}/acs"


@pytest.fixture(scope="module")
def idp_key() -> idp.SigningKey:
    assert sso_service._SAML_AVAILABLE is True, "python3-saml is not importable"
    return idp.new_signing_key("idp.example.com")


@pytest.fixture
def base_url(monkeypatch):
    """Set the deployment's PUBLIC_BASE_URL; ``base_url()`` sets BASE."""

    def _set(value: Optional[str] = BASE) -> Optional[str]:
        monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", value)
        return value

    return _set


@pytest.fixture
def environment(monkeypatch):
    def _set(name: str) -> None:
        monkeypatch.setattr(core_settings, "ENVIRONMENT", name)

    return _set


def _config(config_id: uuid.UUID, certificate: str = "") -> SSOConfig:
    config = saml._config(certificate)
    config.id = config_id
    return config


#: The metadata's three ways of being built: by python3-saml; by the fallback
#: when python3-saml is absent (development and test only); and by the
#: fallback when python3-saml raises.
PATHS = ("library", "no-library", "library-raises")


def _metadata(path: str, config: SSOConfig, monkeypatch) -> str:
    if path == "library":
        # Proves the library built it: the fallback is not allowed to run.
        monkeypatch.setattr(
            sso_service,
            "_build_minimal_sp_metadata",
            MagicMock(side_effect=AssertionError("the fallback ran")),
        )
    elif path == "no-library":
        monkeypatch.setattr(sso_service, "_SAML_AVAILABLE", False)
    else:
        monkeypatch.setattr(
            sso_service,
            "OneLogin_Saml2_Settings",
            MagicMock(side_effect=ValueError("refused")),
        )
    return sso_service.generate_saml_metadata(config)


def _descriptor(xml: str):
    root = DefusedET.fromstring(xml)
    assert root.tag == f"{{{MD}}}EntityDescriptor", root.tag
    (sp,) = root.findall(f"{{{MD}}}SPSSODescriptor")
    return root, sp


# ---------------------------------------------------------------------------
# The metadata
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_the_metadata_names_the_configurations_own_entity_id_and_acs_url(
    path, base_url, idp_key, monkeypatch
):
    base_url()
    root, sp = _descriptor(
        _metadata(path, _config(FIRST, idp_key.certificate_pem), monkeypatch)
    )
    assert root.get("entityID") == (
        "https://sso.example.com/api/v1/auth/sso/saml/"
        "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/metadata"
    )
    (acs,) = sp.findall(f"{{{MD}}}AssertionConsumerService")
    assert acs.get("Location") == (
        "https://sso.example.com/api/v1/auth/sso/saml/"
        "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/acs"
    )


@pytest.mark.parametrize("path", PATHS)
def test_the_metadata_carries_what_an_idp_reads(path, base_url, idp_key, monkeypatch):
    base_url()
    _root, sp = _descriptor(
        _metadata(path, _config(FIRST, idp_key.certificate_pem), monkeypatch)
    )
    (acs,) = sp.findall(f"{{{MD}}}AssertionConsumerService")
    assert acs.get("Binding") == HTTP_POST
    assert sp.get("WantAssertionsSigned") == "true"
    assert sp.get("AuthnRequestsSigned") == "false"
    assert [n.text for n in sp.findall(f"{{{MD}}}NameIDFormat")] == [EMAIL_ADDRESS]
    assert sp.findall(f"{{{MD}}}SingleLogoutService") == []


def test_the_librarys_metadata_is_valid_for_two_days(base_url, idp_key, monkeypatch):
    base_url()
    root, _sp = _descriptor(
        _metadata("library", _config(FIRST, idp_key.certificate_pem), monkeypatch)
    )
    import datetime

    valid_until = datetime.datetime.strptime(
        root.get("validUntil"), "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=datetime.timezone.utc)
    ahead = valid_until - datetime.datetime.now(datetime.timezone.utc)
    assert datetime.timedelta(days=2) - ahead < datetime.timedelta(minutes=5)


@pytest.mark.regression
@pytest.mark.parametrize("path", PATHS)
def test_two_saml_configurations_each_name_their_own_values(
    path, base_url, idp_key, monkeypatch
):
    """A second configuration's IdP used to be told the deployment's one ACS
    URL and entity ID, so its responses could not be accepted."""
    base_url()
    seen = {}
    for config_id in (FIRST, SECOND):
        root, sp = _descriptor(
            _metadata(path, _config(config_id, idp_key.certificate_pem), monkeypatch)
        )
        (acs,) = sp.findall(f"{{{MD}}}AssertionConsumerService")
        seen[config_id] = (root.get("entityID"), acs.get("Location"))
    assert seen == {
        FIRST: (_entity_id(BASE, FIRST), _acs_url(BASE, FIRST)),
        SECOND: (_entity_id(BASE, SECOND), _acs_url(BASE, SECOND)),
    }


def test_a_trailing_slash_on_the_base_is_not_doubled(base_url, monkeypatch):
    base_url(BASE + "/")
    assert sso_service.saml_service_provider(FIRST) == sso_service.SamlServiceProvider(
        entity_id=_entity_id(BASE, FIRST), acs_url=_acs_url(BASE, FIRST)
    )


# ---------------------------------------------------------------------------
# Without PUBLIC_BASE_URL: 501, in every environment
# ---------------------------------------------------------------------------

ENVIRONMENTS = ("development", "test", "staging", "production")


def _errors(caplog) -> List[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == sso_service.logger.name and r.levelno >= logging.ERROR
    ]


def _assert_501(exc: HTTPException, caplog, *request_values: str) -> None:
    assert exc.status_code == 501
    assert exc.detail == sso_service.SAML_PUBLIC_BASE_URL_DETAIL
    assert exc.detail.startswith("SAML single sign-on needs PUBLIC_BASE_URL: ")
    (record,) = _errors(caplog)
    message = record.getMessage()
    assert "PUBLIC_BASE_URL" in message
    for value in request_values:
        assert value not in message


@pytest.mark.parametrize("unset", [None, ""])
@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("library", [True, False])
def test_without_public_base_url_the_metadata_answers_501(
    unset, env, library, base_url, environment, idp_key, monkeypatch, caplog
):
    base_url(unset)
    environment(env)
    monkeypatch.setattr(sso_service, "_SAML_AVAILABLE", library)
    with caplog.at_level(logging.ERROR, logger=sso_service.logger.name):
        with pytest.raises(HTTPException) as refused:
            sso_service.generate_saml_metadata(_config(FIRST, idp_key.certificate_pem))
    _assert_501(refused.value, caplog, str(FIRST))


@pytest.mark.parametrize("unset", [None, ""])
@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("library", [True, False])
def test_without_public_base_url_the_acs_answers_501(
    unset, env, library, base_url, environment, idp_key, monkeypatch, caplog
):
    """Before anything reads the response, with python3-saml or without it."""
    base_url(unset)
    environment(env)
    monkeypatch.setattr(sso_service, "_SAML_AVAILABLE", library)
    reached = MagicMock(side_effect=AssertionError("the response was read"))
    monkeypatch.setattr(sso_service, "saml_response_in_response_to", reached)
    monkeypatch.setattr(sso_service, "OneLogin_Saml2_Response", reached)
    body = base64.b64encode(b"<samlp:Response/>").decode()
    with caplog.at_level(logging.ERROR, logger=sso_service.logger.name):
        with pytest.raises(HTTPException) as refused:
            sso_service.verify_saml_response(
                _config(FIRST, idp_key.certificate_pem), body, None
            )
    _assert_501(refused.value, caplog, str(FIRST), body)
    reached.assert_not_called()


@pytest.fixture
def client(monkeypatch, idp_key) -> Iterator[TestClient]:
    """The app with the configuration lookup answered without a database."""
    configs = {
        config_id: _config(config_id, idp_key.certificate_pem)
        for config_id in (FIRST, SECOND)
    }
    monkeypatch.setattr(
        sso_service, "get_sso_config_by_id", lambda db, config_id: configs[config_id]
    )
    app.dependency_overrides[deps.get_db] = lambda: MagicMock()
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


def test_without_public_base_url_both_routes_answer_501(base_url, client, caplog):
    base_url(None)
    body = base64.b64encode(b"<samlp:Response/>").decode()
    with caplog.at_level(logging.ERROR, logger=sso_service.logger.name):
        metadata = client.get(f"/api/v1/auth/sso/saml/{FIRST}/metadata")
        acs = client.post(
            f"/api/v1/auth/sso/saml/{FIRST}/acs", data={"SAMLResponse": body}
        )
    for response in (metadata, acs):
        assert response.status_code == 501, response.text
        assert response.json()["detail"] == sso_service.SAML_PUBLIC_BASE_URL_DETAIL
    messages = [r.getMessage() for r in _errors(caplog)]
    assert len(messages) == 2, messages
    assert not [
        m for m in messages if str(FIRST) in m or body in m or "testserver" in m
    ]


# ---------------------------------------------------------------------------
# The ACS checks a response against its own configuration's values
# ---------------------------------------------------------------------------


def _signed_response(key: idp.SigningKey, base: str, config_id: uuid.UUID) -> str:
    """A response the IdP addressed to *config_id* at *base*."""
    assertion = idp.build_assertion(
        email=saml.ALICE,
        groups=saml.GROUPS,
        entity_id=_entity_id(base, config_id),
        acs_url=_acs_url(base, config_id),
        in_response_to=saml.REQUEST_ID,
    )
    return idp.build_response(
        idp.sign(assertion, key),
        acs_url=_acs_url(base, config_id),
        in_response_to=saml.REQUEST_ID,
    )


def _parse_at(config_id: uuid.UUID, key: idp.SigningKey, xml: str) -> Dict:
    """The ACS's validation of *xml* at *config_id*'s ACS."""
    config = _config(config_id, key.certificate_pem)
    verified = sso_service.verify_saml_response(
        config, idp.encode(xml), saml.REQUEST_ID
    )
    sso_service.check_saml_assertion(
        verified, sso_service.saml_service_provider(config_id), saml.REQUEST_ID
    )
    return sso_service.saml_user_info(verified)


@pytest.mark.parametrize(
    "base", [BASE, "http://sso.test:8080", "https://sso.example.com:8443"]
)
def test_a_response_for_one_configuration_is_accepted_at_its_acs_and_refused_at_another(
    base, base_url, idp_key
):
    base_url(base)
    response = _signed_response(idp_key, base, FIRST)
    # Addressed to the first configuration, and to it only.
    assert f"<saml:Audience>{_entity_id(base, FIRST)}</saml:Audience>" in response
    assert f'Destination="{_acs_url(base, FIRST)}"' in response
    assert str(SECOND) not in response

    assert _parse_at(FIRST, idp_key, response)["email"] == saml.ALICE
    with pytest.raises(sso_service.SSORefusal) as refused:
        _parse_at(SECOND, idp_key, response)
    assert (refused.value.sso_error, refused.value.detail) == (
        "sso_failed",
        sso_service.SAML_REFUSED_DETAIL,
    )
    # And the second configuration accepts the response addressed to it.
    other = _signed_response(idp_key, base, SECOND)
    assert _parse_at(SECOND, idp_key, other)["email"] == saml.ALICE


def test_the_values_come_from_public_base_url_whatever_host_the_request_names(
    base_url, client
):
    base_url()
    elsewhere = {
        "host": "elsewhere.example.net",
        "x-forwarded-host": "elsewhere.example.net",
        "x-forwarded-proto": "http",
    }
    metadata = client.get(f"/api/v1/auth/sso/saml/{FIRST}/metadata", headers=elsewhere)
    assert metadata.status_code == 200, metadata.text
    root, sp = _descriptor(metadata.text)
    (acs,) = sp.findall(f"{{{MD}}}AssertionConsumerService")
    assert (root.get("entityID"), acs.get("Location")) == (
        _entity_id(BASE, FIRST),
        _acs_url(BASE, FIRST),
    )

    seen = []
    settings_seen = []

    class Response:
        def __init__(self, settings, saml_response):
            pass

        def is_valid(self, request, request_id, raise_exceptions=False):
            seen.append((request, settings_seen[-1]))
            raise RuntimeError("stop here")

    with (
        patch.object(
            sso_service,
            "OneLogin_Saml2_Settings",
            lambda settings: settings_seen.append(settings) or settings,
        ),
        patch.object(sso_service, "OneLogin_Saml2_Response", Response),
    ):
        acs_answer = client.post(
            f"/api/v1/auth/sso/saml/{FIRST}/acs",
            data={"SAMLResponse": base64.b64encode(b"<x/>").decode()},
            headers=elsewhere,
            follow_redirects=False,
        )
    # Refused (the stand-in library stops it), and sent to the dashboard.
    assert acs_answer.status_code == 303, acs_answer.text
    assert "elsewhere" not in acs_answer.headers["location"]
    ((request, settings),) = seen
    assert (request["https"], request["http_host"], request["script_name"]) == (
        "on",
        "sso.example.com",
        f"/api/v1/auth/sso/saml/{FIRST}/acs",
    )
    assert settings["sp"]["entityId"] == _entity_id(BASE, FIRST)
    assert settings["sp"]["assertionConsumerService"]["url"] == _acs_url(BASE, FIRST)


# ---------------------------------------------------------------------------
# An active SAML configuration needs the identity provider's three values
# ---------------------------------------------------------------------------

IDP_VALUES = {
    "entity_id": "https://idp.example.com",
    "sso_url": "https://idp.example.com/sso",
    "x509_certificate": "MIIC-test-cert",
}
SAML_FIELDS = tuple(IDP_VALUES)

#: Every way of missing one, two or all three values.
MISSING = [
    ["entity_id"],
    ["sso_url"],
    ["x509_certificate"],
    ["entity_id", "sso_url"],
    ["entity_id", "x509_certificate"],
    ["sso_url", "x509_certificate"],
    ["entity_id", "sso_url", "x509_certificate"],
]


def _db(stored: Optional[SSOConfig] = None) -> MagicMock:
    """A session whose lookups find *stored* by id and no other domain."""
    db = MagicMock()
    query = db.query.return_value.filter.return_value
    query.first.return_value = stored
    query.filter.return_value.first.return_value = None
    return db


def _saml_fields(**overrides) -> Dict:
    return {
        "org_name": "Acme",
        "org_domain": "acme.example.com",
        "provider_type": SSOProviderType.SAML,
        **IDP_VALUES,
        "is_active": True,
        **overrides,
    }


def _assert_names_exactly(exc: HTTPException, missing: List[str]) -> None:
    assert exc.status_code == 400
    assert exc.detail.startswith(
        "An active SAML configuration needs the identity provider's entity_id, "
        "sso_url and x509_certificate; missing: "
    )
    named = exc.detail.split("; missing: ", 1)[1].split(". ", 1)[0]
    assert named.split(", ") == missing


@pytest.mark.parametrize("blank", ["absent", None, ""])
@pytest.mark.parametrize("missing", MISSING, ids=lambda m: "+".join(m))
@pytest.mark.parametrize("env", ["development", "production"])
def test_creating_an_active_saml_configuration_needs_the_idp_values(
    missing, blank, env, environment
):
    environment(env)
    db = _db()
    fields = _saml_fields(**dict.fromkeys(missing, blank))
    if blank == "absent":
        for name in missing:
            del fields[name]
    with pytest.raises(HTTPException) as refused:
        sso_service.create_sso_config(db, fields)
    _assert_names_exactly(refused.value, missing)
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("name", ["entity_id", "x509_certificate"])
def test_a_value_of_white_space_only_is_missing(name, environment):
    # Not sso_url: one of spaces is refused first as a URL that is not https.
    environment("development")
    with pytest.raises(HTTPException) as refused:
        sso_service.create_sso_config(_db(), _saml_fields(**{name: "  \n"}))
    _assert_names_exactly(refused.value, [name])


@pytest.mark.parametrize("missing", MISSING, ids=lambda m: "+".join(m))
@pytest.mark.parametrize("env", ["development", "production"])
def test_an_update_that_leaves_saml_active_without_the_idp_values_is_refused(
    missing, env, environment
):
    environment(env)
    # Stored inactive and incomplete; the update switches it on.
    stored = _config(FIRST, "")
    stored.is_active = False
    for name in SAML_FIELDS:
        setattr(stored, name, None if name in missing else IDP_VALUES[name])
    db = _db(stored)
    with pytest.raises(HTTPException) as refused:
        sso_service.update_sso_config(db, FIRST, {"is_active": True})
    _assert_names_exactly(refused.value, missing)
    db.commit.assert_not_called()

    # Stored active and complete; the update blanks the values.
    stored = _config(FIRST, IDP_VALUES["x509_certificate"])
    db = _db(stored)
    with pytest.raises(HTTPException) as refused:
        sso_service.update_sso_config(db, FIRST, dict.fromkeys(missing, ""))
    _assert_names_exactly(refused.value, missing)
    db.commit.assert_not_called()
    assert stored.x509_certificate == IDP_VALUES["x509_certificate"]


def test_an_oidc_configuration_switched_to_saml_while_active_needs_them(environment):
    environment("development")
    stored = _config(FIRST, "")
    stored.provider_type = SSOProviderType.OKTA
    stored.entity_id = "client-1"
    stored.sso_url = "https://acme.okta.com/oauth2/default"
    stored.x509_certificate = None
    with pytest.raises(HTTPException) as refused:
        sso_service.update_sso_config(_db(stored), FIRST, {"provider_type": "saml"})
    _assert_names_exactly(refused.value, ["x509_certificate"])


def test_an_incomplete_inactive_saml_configuration_saves(environment):
    """How an administrator learns the id the IdP needs before it gives its
    own values."""
    environment("development")
    db = _db()
    fields = {
        "org_name": "Acme",
        "org_domain": "acme.example.com",
        "provider_type": SSOProviderType.SAML,
        "is_active": False,
    }
    created = sso_service.create_sso_config(db, fields)
    assert created.is_active is False and created.entity_id is None
    db.commit.assert_called_once()

    # And it is renamed while inactive, still without them.
    stored = _config(FIRST, "")
    stored.is_active = False
    stored.entity_id = stored.sso_url = stored.x509_certificate = None
    db = _db(stored)
    assert sso_service.update_sso_config(db, FIRST, {"org_name": "Acme 2"}) is stored
    db.commit.assert_called_once()


def test_a_complete_active_saml_configuration_and_an_oidc_one_save(environment):
    environment("development")
    db = _db()
    sso_service.create_sso_config(db, _saml_fields())
    sso_service.create_sso_config(
        db,
        {
            "org_name": "Acme",
            "org_domain": "okta.example.com",
            "provider_type": SSOProviderType.OKTA,
            "entity_id": "client-1",
            "sso_url": "https://acme.okta.com/oauth2/default",
            "is_active": True,
        },
    )
    assert db.commit.call_count == 2
