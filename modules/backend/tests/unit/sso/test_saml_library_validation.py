"""How the ACS validates a SAML response, without a database (#1150, #123).

``verify_saml_response`` is python3-saml's strict validation;
``check_saml_assertion`` adds the checks the library leaves out, on the signed
element; ``saml_user_info`` reads the account from the signed element. These
hand them well-formed SAML 2.0 responses and replace nothing:

* the control: a genuine response signed by the configured IdP, answering the
  request, is accepted with the email and groups it asserts. Without it the
  refusals below would prove nothing;
* refused as ``sso_failed``, each built by the same code as the control: an
  unsigned assertion; one signed by a different key; an extra unsigned
  assertion next to a signed one; a signed assertion edited after signing;
  and, with the configured certificate empty, an unsigned and a
  differently-signed assertion;
* refused as ``sso_failed`` by the checks the ACS adds, each with its reason
  in the log: no AudienceRestriction, one that does not name the entity ID,
  a Recipient that is missing or only contains the ACS URL, a Destination that
  only starts with it, a SubjectConfirmationData without InResponseTo or
  NotOnOrAfter;
* the time window at each clock-skew boundary, with a frozen clock;
* an unsigned NameID outside the signed assertion is not the account; a
  response signed by an independent signer (xmlsec's own template) is
  accepted, and refused once edited;
* a status other than Success is ``sso_idp_error`` only when the Response
  element is signed by the IdP and answers the request.

The responses are addressed to the configuration's own entity ID and ACS URL,
written out below as literals, not read from the code under test.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Callable, Dict, Tuple

import pytest
from freezegun import freeze_time

from backend.app.core.config import settings as core_settings
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service
from modules.backend.tests.integration.sso.fake_saml_idp import (
    IDP_ENTITY_ID,
    RESPONDER,
    SigningKey,
    build_assertion,
    build_response,
    encode,
    instant,
    new_signing_key,
    sign,
)

pytestmark = [pytest.mark.unit, pytest.mark.regression]

#: The deployment's PUBLIC_BASE_URL, and the configuration these responses are
#: addressed to: its entity ID and ACS URL, as its IdP registers them.
PUBLIC_BASE_URL = "https://sso.example.com"
CONFIG_ID = uuid.UUID("5b1d7c2e-8a4f-4e3b-9c6d-0f2a1b3c4d5e")
SP_ENTITY_ID = (
    "https://sso.example.com/api/v1/auth/sso/saml/"
    "5b1d7c2e-8a4f-4e3b-9c6d-0f2a1b3c4d5e/metadata"
)
SP_ACS_URL = (
    "https://sso.example.com/api/v1/auth/sso/saml/"
    "5b1d7c2e-8a4f-4e3b-9c6d-0f2a1b3c4d5e/acs"
)
REQUEST_ID = "ONELOGIN_0123456789abcdef0123456789abcdef01234567"
OTHER_REQUEST_ID = "ONELOGIN_fedcba9876543210fedcba9876543210fedcba98"

ALICE = "alice@example.com"
BOB = "bob@example.com"
GROUPS = ["analysts", "experimenters"]


@pytest.fixture(scope="module")
def library() -> None:
    # A failure, not a skip: without python3-saml this module tests nothing.
    assert sso_service._SAML_AVAILABLE is True, "python3-saml is not importable"


@pytest.fixture(autouse=True)
def public_base_url(monkeypatch) -> str:
    monkeypatch.setattr(core_settings, "PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    return PUBLIC_BASE_URL


@pytest.fixture(scope="module")
def idp_key(library) -> SigningKey:
    return new_signing_key("idp.example.test")


@pytest.fixture(scope="module")
def other_key(library) -> SigningKey:
    return new_signing_key("other.example.test")


def _config(certificate: str) -> SSOConfig:
    return SSOConfig(
        id=CONFIG_ID,
        org_name="Example",
        org_domain="example.com",
        provider_type=SSOProviderType.SAML,
        entity_id=IDP_ENTITY_ID,
        sso_url=f"{IDP_ENTITY_ID}/sso",
        x509_certificate=certificate,
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )


def _assertion(email: str = ALICE, groups=GROUPS, **changes) -> str:
    return build_assertion(
        email=email,
        entity_id=SP_ENTITY_ID,
        acs_url=SP_ACS_URL,
        in_response_to=REQUEST_ID,
        groups=groups,
        **changes,
    )


def _response(*assertions: str, **changes) -> str:
    changes.setdefault("in_response_to", REQUEST_ID)
    return build_response(*assertions, acs_url=SP_ACS_URL, **changes)


def _accept(certificate: str, xml: str, request_id=REQUEST_ID) -> Dict:
    """The ACS's three steps on a response; what it signs in."""
    config = _config(certificate)
    verified = sso_service.verify_saml_response(config, encode(xml), request_id)
    sso_service.check_saml_assertion(
        verified, sso_service.saml_service_provider(config.id), request_id
    )
    return sso_service.saml_user_info(verified)


def _refusal(certificate: str, xml: str, request_id=REQUEST_ID):
    with pytest.raises(sso_service.SSORefusal) as raised:
        accepted = _accept(certificate, xml, request_id)
        pytest.fail(f"accepted: {accepted['email']!r} {accepted['groups']!r}")
    return raised.value


def test_a_genuine_response_signed_by_the_configured_certificate_is_accepted(
    idp_key: SigningKey,
):
    user_info = _accept(idp_key.certificate_pem, _response(sign(_assertion(), idp_key)))

    assert user_info["email"] == ALICE
    assert user_info["name_id"] == ALICE
    assert user_info["groups"] == GROUPS


#: Each case: (the configured certificate, the response), from the IdP's key
#: and the other one.
Case = Callable[[SigningKey, SigningKey], Tuple[str, str]]


def _edited(xml: str, old: str, new: str) -> str:
    assert xml.count(old) == 1, f"{old!r} is not in the response exactly once"
    return xml.replace(old, new)


REFUSED_CASES: Dict[str, Case] = {
    "unsigned": lambda idp, other: (
        idp.certificate_pem,
        _response(_assertion(BOB)),
    ),
    "signed-by-a-different-key": lambda idp, other: (
        idp.certificate_pem,
        _response(sign(_assertion(BOB), other)),
    ),
    "extra-unsigned-assertion-next-to-a-signed-one": lambda idp, other: (
        idp.certificate_pem,
        _response(_assertion(BOB, ["admins"]), sign(_assertion(), idp)),
    ),
    "edited-after-signing-nameid": lambda idp, other: (
        idp.certificate_pem,
        _edited(_response(sign(_assertion(), idp)), f">{ALICE}<", f">{BOB}<"),
    ),
    "edited-after-signing-group": lambda idp, other: (
        idp.certificate_pem,
        _edited(_response(sign(_assertion(), idp)), f">{GROUPS[0]}<", ">admins<"),
    ),
    "signed-with-sha1": lambda idp, other: (
        idp.certificate_pem,
        _response(sign(_assertion(), idp, sha1=True)),
    ),
    "certificate-empty-unsigned": lambda idp, other: (
        "",
        _response(_assertion(BOB)),
    ),
    "certificate-empty-signed-by-a-different-key": lambda idp, other: (
        "",
        _response(sign(_assertion(BOB), other)),
    ),
}


@pytest.mark.parametrize("case", list(REFUSED_CASES))
def test_the_library_refuses(case: str, idp_key: SigningKey, other_key: SigningKey):
    certificate, response = REFUSED_CASES[case](idp_key, other_key)
    refusal = _refusal(certificate, response)
    assert (refusal.sso_error, refusal.detail) == (
        "sso_failed",
        sso_service.SAML_REFUSED_DETAIL,
    )


#: Each case: the assertion's changes, and the reason the log must carry. The
#: library accepts the first group (it checks these only when present, or as a
#: substring or prefix); the ACS's own checks refuse them.
CHECKS_THE_ACS_ADDS = {
    "no-audience-restriction": (
        {"audiences": []},
        "no AudienceRestriction",
    ),
    "a-second-restriction-without-the-entity-id": (
        {"audiences": [[SP_ENTITY_ID], ["https://other.example.com/metadata"]]},
        "does not name this entity ID",
    ),
    "no-recipient": ({"recipient": None}, "Recipient is not this ACS URL"),
    "a-recipient-that-only-contains-the-acs-url": (
        {"recipient": f"{SP_ACS_URL}/elsewhere"},
        "Recipient is not this ACS URL",
    ),
    "no-in-response-to-on-the-subject-confirmation": (
        {"scd_in_response_to": None},
        "InResponseTo is not the request's",
    ),
    "no-not-on-or-after-on-the-subject-confirmation": (
        {"scd_not_on_or_after": None},
        "has no NotOnOrAfter",
    ),
}


@pytest.mark.parametrize("case", list(CHECKS_THE_ACS_ADDS))
def test_the_acs_refuses_what_the_library_accepts(case, idp_key, caplog):
    changes, reason = CHECKS_THE_ACS_ADDS[case]
    xml = _response(sign(_assertion(**changes), idp_key))
    config = _config(idp_key.certificate_pem)
    # The library alone accepts it: this is the gap the check closes.
    sso_service.verify_saml_response(config, encode(xml), REQUEST_ID)

    caplog.set_level(logging.WARNING, logger=sso_service.logger.name)
    refusal = _refusal(idp_key.certificate_pem, xml)

    assert refusal.sso_error == "sso_failed"
    assert reason in caplog.text


@pytest.mark.parametrize(
    "destination", [f"{SP_ACS_URL}x", f"{SP_ACS_URL}/elsewhere"], ids=["suffix", "path"]
)
def test_a_destination_that_only_starts_with_the_acs_url_is_refused(
    destination, idp_key, caplog
):
    caplog.set_level(logging.WARNING, logger=sso_service.logger.name)
    xml = _response(sign(_assertion(), idp_key), destination=destination)
    assert _refusal(idp_key.certificate_pem, xml).sso_error == "sso_failed"
    assert "Destination is not this ACS URL" in caplog.text


def test_a_response_without_a_destination_is_accepted(idp_key):
    """A Destination is checked when present, as SAML's bindings allow."""
    xml = _response(sign(_assertion(), idp_key), destination=None)
    assert _accept(idp_key.certificate_pem, xml)["email"] == ALICE


#: Refused by the library, each for its own reason.
LIBRARY_REFUSES = {
    "another-audience": (
        {"audiences": [["https://other.example.com/metadata"]]},
        "is not a valid audience",
    ),
    "another-recipient": (
        {"recipient": "https://other.example.com/acs"},
        "A valid SubjectConfirmation was not found",
    ),
    "a-subject-confirmation-for-another-request": (
        {"scd_in_response_to": OTHER_REQUEST_ID},
        "A valid SubjectConfirmation was not found",
    ),
    "a-subject-confirmation-past-its-not-on-or-after": (
        {
            "scd_not_on_or_after": instant(
                datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(seconds=1)
            )
        },
        "A valid SubjectConfirmation was not found",
    ),
    "a-holder-of-key-confirmation-only": (
        {"method": "urn:oasis:names:tc:SAML:2.0:cm:holder-of-key"},
        "A valid SubjectConfirmation was not found",
    ),
}


@pytest.mark.parametrize("case", list(LIBRARY_REFUSES))
def test_the_library_refuses_with_its_reason_logged(case, idp_key, caplog):
    changes, reason = LIBRARY_REFUSES[case]
    caplog.set_level(logging.WARNING, logger=sso_service.logger.name)
    xml = _response(sign(_assertion(**changes), idp_key))
    assert _refusal(idp_key.certificate_pem, xml).sso_error == "sso_failed"
    assert reason in caplog.text


def test_a_response_to_another_request_is_refused(idp_key, caplog):
    caplog.set_level(logging.WARNING, logger=sso_service.logger.name)
    xml = _response(sign(_assertion(), idp_key), in_response_to=OTHER_REQUEST_ID)
    assert _refusal(idp_key.certificate_pem, xml).sso_error == "sso_failed"
    assert "does not match the ID of the AuthNRequest" in caplog.text


def test_the_logged_reason_is_cut_to_the_limit_and_never_shown(idp_key, caplog):
    """The library appends the IdP's StatusMessage to its reason."""
    caplog.set_level(logging.WARNING, logger=sso_service.logger.name)
    refusal = _refusal(idp_key.certificate_pem, _status_response())
    (record,) = [r for r in caplog.records if "SAML response refused" in r.message]
    assert len(record.args[0]) == sso_service.SAML_LOG_REASON_LIMIT
    assert "Account locked" in record.args[0]
    assert refusal.detail == sso_service.SAML_REFUSED_DETAIL


# ---------------------------------------------------------------------------
# The time window, at each boundary of the library's clock skew (300 s on
# Conditions, none on SubjectConfirmationData), with the clock frozen.
# ---------------------------------------------------------------------------

T0 = datetime.datetime(2026, 11, 30, 12, 0, 0, tzinfo=datetime.timezone.utc)
SKEW = 300


def _at(seconds: int) -> str:
    return instant(T0 + datetime.timedelta(seconds=seconds))


def _windowed(idp_key: SigningKey, **times) -> str:
    """A response issued at T0; the SubjectConfirmationData valid for an hour
    unless *times* says otherwise."""
    times.setdefault("scd_not_on_or_after", _at(3600))
    return _response(sign(_assertion(now=T0, **times), idp_key), now=T0)


@pytest.mark.parametrize(
    ("case", "times", "frozen_at", "accepted"),
    [
        (
            "conditions-expired-within-the-skew",
            {"not_on_or_after": _at(0)},
            SKEW - 1,
            True,
        ),
        (
            "conditions-expired-past-the-skew",
            {"not_on_or_after": _at(0)},
            SKEW + 1,
            False,
        ),
        ("not-yet-valid-within-the-skew", {"not_before": _at(SKEW - 1)}, 0, True),
        ("not-yet-valid-past-the-skew", {"not_before": _at(SKEW + 1)}, 0, False),
        ("subject-confirmation-just-valid", {"scd_not_on_or_after": _at(1)}, 0, True),
        ("subject-confirmation-expired", {"scd_not_on_or_after": _at(0)}, 0, False),
    ],
)
def test_the_time_window_at_each_boundary(case, times, frozen_at, accepted, idp_key):
    xml = _windowed(idp_key, **times)
    with freeze_time(T0 + datetime.timedelta(seconds=frozen_at)):
        if accepted:
            assert _accept(idp_key.certificate_pem, xml)["email"] == ALICE
        else:
            assert _refusal(idp_key.certificate_pem, xml).sso_error == "sso_failed"


# ---------------------------------------------------------------------------
# The account comes from the signed element; another signer agrees
# ---------------------------------------------------------------------------


def test_an_unsigned_name_id_outside_the_signed_assertion_is_not_the_account(idp_key):
    """python3-saml accepts a response whose samlp:Extensions carries an
    unsigned NameID before the signed assertion. The account is the signed
    assertion's NameID."""
    extensions = (
        "<samlp:Extensions>"
        f'<saml:NameID xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">{BOB}'
        "</saml:NameID></samlp:Extensions>"
    )
    xml = _response(sign(_assertion(), idp_key), extensions=extensions)
    assert xml.index(f">{BOB}<") < xml.index(f">{ALICE}<")

    user_info = _accept(idp_key.certificate_pem, xml)

    assert (user_info["email"], user_info["name_id"]) == (ALICE, ALICE)


def _signed_by_xmlsec(assertion: str, key: SigningKey) -> str:
    """*assertion* signed through xmlsec's own template, not python3-saml's signer."""
    import xmlsec
    from lxml import etree

    root = etree.fromstring(assertion.encode())
    signature = xmlsec.template.create(
        root, xmlsec.constants.TransformExclC14N, xmlsec.constants.TransformRsaSha256
    )
    root.insert(1, signature)  # after the Issuer, as the schema requires
    reference = xmlsec.template.add_reference(
        signature, xmlsec.constants.TransformSha256, uri=f"#{root.get('ID')}"
    )
    xmlsec.template.add_transform(reference, xmlsec.constants.TransformEnveloped)
    xmlsec.template.add_transform(reference, xmlsec.constants.TransformExclC14N)
    xmlsec.template.add_x509_data(xmlsec.template.ensure_key_info(signature))
    xmlsec.tree.add_ids(root, ["ID"])
    context = xmlsec.SignatureContext()
    signing_key = xmlsec.Key.from_memory(
        key.private_key_pem, xmlsec.constants.KeyDataFormatPem
    )
    signing_key.load_cert_from_memory(
        key.certificate_pem, xmlsec.constants.KeyDataFormatPem
    )
    context.key = signing_key
    context.sign(signature)
    return etree.tostring(root).decode()


def test_a_response_from_an_independent_signer_is_accepted(idp_key):
    xml = _response(_signed_by_xmlsec(_assertion(), idp_key))
    assert _accept(idp_key.certificate_pem, xml)["email"] == ALICE


def test_the_independent_signers_response_edited_after_signing_is_refused(idp_key):
    xml = _edited(
        _response(_signed_by_xmlsec(_assertion(), idp_key)), f">{ALICE}<", f">{BOB}<"
    )
    assert _refusal(idp_key.certificate_pem, xml).sso_error == "sso_failed"


# ---------------------------------------------------------------------------
# A status other than Success
# ---------------------------------------------------------------------------

AUTHN_FAILED = "urn:oasis:names:tc:SAML:2.0:status:AuthnFailed"


def _status_response(**changes) -> str:
    changes.setdefault("status", RESPONDER)
    changes.setdefault("second_status", AUTHN_FAILED)
    changes.setdefault("status_message", "<b>Account locked</b> " + "x" * 300)
    return _response(**changes)


def test_a_signed_refusal_from_the_idp_is_sso_idp_error(idp_key):
    refusal = _refusal(idp_key.certificate_pem, sign(_status_response(), idp_key))

    assert (refusal.sso_error, refusal.idp_error) == ("sso_idp_error", "authn_failed")
    assert refusal.detail == sso_service.SAML_IDP_STATUS_DETAIL


def test_an_unmapped_status_is_sso_idp_error_without_an_idp_error(idp_key):
    xml = sign(_status_response(second_status=None), idp_key)
    refusal = _refusal(idp_key.certificate_pem, xml)
    assert (refusal.sso_error, refusal.idp_error) == ("sso_idp_error", None)


@pytest.mark.parametrize(
    "case", ["unsigned", "signed-by-a-different-key", "another-request", "no-request"]
)
def test_an_unverified_refusal_from_the_idp_is_sso_failed(case, idp_key, other_key):
    request_id = None if case == "no-request" else REQUEST_ID
    xml = {
        "unsigned": lambda: _status_response(),
        "signed-by-a-different-key": lambda: sign(_status_response(), other_key),
        "another-request": lambda: sign(
            _status_response(in_response_to=OTHER_REQUEST_ID), idp_key
        ),
        "no-request": lambda: sign(_status_response(), idp_key),
    }[case]()
    refusal = _refusal(idp_key.certificate_pem, xml, request_id)
    assert (refusal.sso_error, refusal.idp_error) == ("sso_failed", None)
