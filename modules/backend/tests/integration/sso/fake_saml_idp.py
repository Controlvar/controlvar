"""A SAML identity provider for tests: signs responses in the test's own process.

The service provider never calls a SAML identity provider, so the tests need
no server: they build the response a provider would post, sign it with a key
made when the tests run, and post it to the ACS themselves. The keys,
certificates and responses are made at run time by ``cryptography`` and
python3-saml's own signer; none is committed.

:func:`build_response` builds a response the way a provider answering one
request would, and each keyword changes or leaves out one part of it, so a
test names exactly what it changes. ``None`` leaves an attribute or element
out.

Run as a script, it is a small HTTP provider for the browser journey
(``frontend/tests/e2e/saml-sign-in.sso.spec.ts``):

    python fake_saml_idp.py <email>

It prints ``READY <port>`` once it listens on 127.0.0.1. ``GET /certificate``
answers its signing certificate (PEM); ``GET /sso?SAMLRequest=...`` answers a
page that posts a signed response for *email*, in answer to that request, to
the ACS URL the request names; and ``GET /portal?acs=<ACS URL>`` answers a page
that posts a signed response answering no request, as a sign-in started from
the provider's own portal would.
"""

from __future__ import annotations

import base64
import datetime
import html
import sys
import uuid
import zlib
from dataclasses import dataclass
from typing import Dict, Optional, Sequence
from urllib.parse import parse_qs, urlparse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from defusedxml import ElementTree

SAML_NS = "urn:oasis:names:tc:SAML:2.0:assertion"
SAMLP_NS = "urn:oasis:names:tc:SAML:2.0:protocol"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
RESPONDER = "urn:oasis:names:tc:SAML:2.0:status:Responder"

IDP_ENTITY_ID = "https://idp.example.test/saml"

#: Stands for "the value the provider would send": the default of each keyword.
DEFAULT = object()


@dataclass(frozen=True)
class SigningKey:
    private_key_pem: str
    certificate_pem: str


def new_signing_key(common_name: str = "idp.example.test") -> SigningKey:
    """A new RSA key and a self-signed certificate for it."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return SigningKey(
        private_key_pem=key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ).decode(),
        certificate_pem=certificate.public_bytes(serialization.Encoding.PEM).decode(),
    )


def instant(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sign(xml: str, key: SigningKey, *, sha1: bool = False) -> str:
    """*xml* with an enveloped signature on its root element, by python3-saml.

    RSA-SHA256 and SHA-256, or RSA-SHA1 and SHA-1 with *sha1*.
    """
    from onelogin.saml2.constants import OneLogin_Saml2_Constants as C
    from onelogin.saml2.utils import OneLogin_Saml2_Utils

    algorithms = (
        {"sign_algorithm": C.RSA_SHA1, "digest_algorithm": C.SHA1} if sha1 else {}
    )
    signed = OneLogin_Saml2_Utils.add_sign(
        xml, key.private_key_pem, key.certificate_pem, **algorithms
    )
    return signed.decode() if isinstance(signed, bytes) else signed


def _attribute(name: str, value: object) -> str:
    return "" if value is None else f' {name}="{html.escape(str(value), quote=True)}"'


def build_assertion(
    *,
    email: str,
    entity_id: str,
    acs_url: str,
    in_response_to: Optional[str],
    groups: Sequence[str] = (),
    issuer: str = IDP_ENTITY_ID,
    now: Optional[datetime.datetime] = None,
    audiences: object = DEFAULT,
    recipient: object = DEFAULT,
    scd_in_response_to: object = DEFAULT,
    scd_not_on_or_after: object = DEFAULT,
    not_before: object = DEFAULT,
    not_on_or_after: object = DEFAULT,
    method: str = BEARER,
    attributes: Optional[Dict[str, Sequence[str]]] = None,
) -> str:
    """An unsigned assertion for *email*, addressed to *entity_id* at *acs_url*.

    ``audiences`` is a list of AudienceRestriction elements, each a list of
    Audience values (``[]`` leaves Conditions without one). Times default to
    *now* minus 60 s (NotBefore) and plus 300 s (each NotOnOrAfter).
    ``attributes`` adds attributes beside ``groups``.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    later = instant(now + datetime.timedelta(seconds=300))
    audiences = [[entity_id]] if audiences is DEFAULT else audiences
    recipient = acs_url if recipient is DEFAULT else recipient
    scd_in_response_to = (
        in_response_to if scd_in_response_to is DEFAULT else scd_in_response_to
    )
    scd_not_on_or_after = (
        later if scd_not_on_or_after is DEFAULT else scd_not_on_or_after
    )
    not_before = (
        instant(now - datetime.timedelta(seconds=60))
        if not_before is DEFAULT
        else not_before
    )
    not_on_or_after = later if not_on_or_after is DEFAULT else not_on_or_after
    assertion_id = f"_{uuid.uuid4().hex}"
    restrictions = "".join(
        "<saml:AudienceRestriction>"
        + "".join(f"<saml:Audience>{html.escape(a)}</saml:Audience>" for a in values)
        + "</saml:AudienceRestriction>"
        for values in audiences
    )
    named = dict(attributes or {})
    if groups:
        named["groups"] = list(groups)
    statement = "".join(
        f'<saml:Attribute Name="{html.escape(name, quote=True)}">'
        + "".join(
            f"<saml:AttributeValue>{html.escape(v)}</saml:AttributeValue>"
            for v in values
        )
        + "</saml:Attribute>"
        for name, values in named.items()
    )
    attributes_xml = (
        f"<saml:AttributeStatement>{statement}</saml:AttributeStatement>"
        if named
        else ""
    )
    return (
        f'<saml:Assertion xmlns:saml="{SAML_NS}" ID="{assertion_id}" Version="2.0"'
        f' IssueInstant="{instant(now)}">'
        f"<saml:Issuer>{html.escape(issuer)}</saml:Issuer>"
        "<saml:Subject>"
        '<saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">'
        f"{html.escape(email)}</saml:NameID>"
        f'<saml:SubjectConfirmation Method="{method}">'
        "<saml:SubjectConfirmationData"
        f"{_attribute('NotOnOrAfter', scd_not_on_or_after)}"
        f"{_attribute('Recipient', recipient)}"
        f"{_attribute('InResponseTo', scd_in_response_to)}/>"
        "</saml:SubjectConfirmation>"
        "</saml:Subject>"
        f"<saml:Conditions{_attribute('NotBefore', not_before)}"
        f"{_attribute('NotOnOrAfter', not_on_or_after)}>"
        f"{restrictions}"
        "</saml:Conditions>"
        f'<saml:AuthnStatement AuthnInstant="{instant(now)}" SessionIndex="{assertion_id}">'
        "<saml:AuthnContext><saml:AuthnContextClassRef>"
        "urn:oasis:names:tc:SAML:2.0:ac:classes:Password"
        "</saml:AuthnContextClassRef></saml:AuthnContext>"
        "</saml:AuthnStatement>"
        f"{attributes_xml}"
        "</saml:Assertion>"
    )


def build_response(
    *assertions: str,
    acs_url: str,
    in_response_to: Optional[str],
    issuer: str = IDP_ENTITY_ID,
    destination: object = DEFAULT,
    status: str = SUCCESS,
    second_status: Optional[str] = None,
    status_message: Optional[str] = None,
    extensions: str = "",
    now: Optional[datetime.datetime] = None,
) -> str:
    """A response carrying *assertions* (signed or not, as given), in order."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    destination = acs_url if destination is DEFAULT else destination
    inner = f'<samlp:StatusCode Value="{second_status}"/>' if second_status else ""
    message = (
        f"<samlp:StatusMessage>{html.escape(status_message)}</samlp:StatusMessage>"
        if status_message is not None
        else ""
    )
    return (
        f'<samlp:Response xmlns:samlp="{SAMLP_NS}" xmlns:saml="{SAML_NS}"'
        f' ID="_{uuid.uuid4().hex}" Version="2.0" IssueInstant="{instant(now)}"'
        f"{_attribute('Destination', destination)}"
        f"{_attribute('InResponseTo', in_response_to)}>"
        f"<saml:Issuer>{html.escape(issuer)}</saml:Issuer>"
        f"{extensions}"
        f'<samlp:Status><samlp:StatusCode Value="{status}">{inner}</samlp:StatusCode>'
        f"{message}</samlp:Status>" + "".join(assertions) + "</samlp:Response>"
    )


def encode(xml: str) -> str:
    """The ``SAMLResponse`` form value for *xml*."""
    return base64.b64encode(xml.encode()).decode()


def signed_response(
    key: SigningKey,
    *,
    email: str,
    entity_id: str,
    acs_url: str,
    in_response_to: Optional[str],
    groups: Sequence[str] = (),
    **assertion_changes: object,
) -> str:
    """The ``SAMLResponse`` a provider answering *in_response_to* would post:
    one assertion, signed by *key*."""
    assertion = build_assertion(
        email=email,
        entity_id=entity_id,
        acs_url=acs_url,
        in_response_to=in_response_to,
        groups=groups,
        **assertion_changes,  # type: ignore[arg-type]
    )
    return encode(
        build_response(
            sign(assertion, key), acs_url=acs_url, in_response_to=in_response_to
        )
    )


@dataclass(frozen=True)
class AuthnRequest:
    """What a test reads back from the SP's redirect to the provider."""

    id: str
    acs_url: str
    destination: str
    relay_state: Optional[str]
    xml: str


def authn_request_of(location: str) -> AuthnRequest:
    """The AuthnRequest an HTTP-Redirect URL carries (deflated, base64)."""
    query = parse_qs(urlparse(location).query)
    (encoded,) = query["SAMLRequest"]
    xml = zlib.decompress(base64.b64decode(encoded), -15).decode()
    root = ElementTree.fromstring(xml)
    relay = query.get("RelayState")
    return AuthnRequest(
        id=root.get("ID"),
        acs_url=root.get("AssertionConsumerServiceURL"),
        destination=root.get("Destination"),
        relay_state=relay[0] if relay else None,
        xml=xml,
    )


#: A hand-off secret and its hash, as the dashboard's tab holds them (the
#: known-answer pair of test_sso_dashboard_sign_in.py).
HANDOFF_SECRET = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
HANDOFF_HASH = "Yw3NKWbEM2aRElRIu7JbT_QSpJxzLbLIq8G4WBvXEN0"


def sign_in(
    client,
    config,
    key: SigningKey,
    email: str,
    *,
    return_to: str,
    groups: Sequence[str] = (),
    attributes: Optional[Dict[str, Sequence[str]]] = None,
):
    """A whole SAML sign-in through the routes; the ACS's answer.

    Starts it at ``GET /login`` for *config*'s domain (so ``DASHBOARD_ORIGINS``
    must name *return_to* and ``PUBLIC_BASE_URL`` must be set), then posts the
    response *key*'s provider signs for *email*, answering that request.
    """
    started = client.get(
        "/api/v1/auth/sso/login",
        params={
            "domain": config.org_domain,
            "return_to": return_to,
            "handoff": HANDOFF_HASH,
        },
        follow_redirects=False,
    )
    assert started.status_code == 302, started.text
    request = authn_request_of(started.headers["location"])
    saml_response = signed_response(
        key,
        email=email,
        entity_id=request.acs_url[: -len("/acs")] + "/metadata",
        acs_url=request.acs_url,
        in_response_to=request.id,
        groups=groups,
        attributes=attributes,
    )
    return client.post(
        f"/api/v1/auth/sso/saml/{config.id}/acs",
        data={"SAMLResponse": saml_response},
        follow_redirects=False,
    )


def exchange(client, acs_answer):
    """``POST /exchange`` with the code an accepted sign-in's answer carries."""
    location = acs_answer.headers["location"]
    assert acs_answer.status_code == 303 and "/sso/complete#code=" in location, (
        acs_answer.status_code,
        location,
    )
    return client.post(
        "/api/v1/auth/sso/exchange",
        json={"code": location.split("#code=", 1)[1], "secret": HANDOFF_SECRET},
    )


def sso_error_of(acs_answer) -> Optional[str]:
    """The ``sso_error`` of a refused sign-in's answer; None for an accepted one."""
    assert acs_answer.status_code == 303, acs_answer.text
    query = parse_qs(urlparse(acs_answer.headers["location"]).query)
    return query.get("sso_error", [None])[0]


def _serve(email: str) -> None:  # pragma: no cover - the browser journey's
    from http.server import BaseHTTPRequestHandler, HTTPServer

    key = new_signing_key()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def _answer(self, status: int, body: str, content_type: str) -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/certificate":
                self._answer(200, key.certificate_pem, "text/plain")
                return
            if url.path == "/sso":
                request = authn_request_of(self.path)
                acs_url, request_id = request.acs_url, request.id
            elif url.path == "/portal":
                (acs_url,) = parse_qs(url.query)["acs"]
                request_id = None
            else:
                self._answer(404, "not found", "text/plain")
                return
            saml_response = signed_response(
                key,
                email=email,
                entity_id=acs_url[: -len("/acs")] + "/metadata",
                acs_url=acs_url,
                in_response_to=request_id,
            )
            page = (
                "<!doctype html><html><body>"
                f'<form method="post" action="{html.escape(acs_url, quote=True)}">'
                '<input type="hidden" name="SAMLResponse" '
                f'value="{html.escape(saml_response, quote=True)}">'
                "<noscript><button>Continue</button></noscript></form>"
                "<script>document.forms[0].submit()</script>"
                "</body></html>"
            )
            self._answer(200, page, "text/html")

    server = HTTPServer(("127.0.0.1", 0), Handler)
    print(f"READY {server.server_address[1]}", flush=True)
    server.serve_forever()


if __name__ == "__main__":  # pragma: no cover
    _serve(sys.argv[1])
