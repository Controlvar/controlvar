"""
SSO Service — EP-037 SSO/SAML & OIDC authentication.

Provides helpers for:
  - CRUD operations on SSOConfig records
  - SAML 2.0 SP metadata generation and assertion parsing
  - OIDC/OAuth2 authorization-code exchange and user-info fetch
  - Just-In-Time (JIT) user provisioning
  - Role mapping from IdP groups to platform roles
  - The OIDC login's state: a signed cookie binding the callback to the
    browser that started the login, carrying the PKCE verifier

The service stays importable without the optional ``python3-saml`` (onelogin)
package. A SAML sign-in needs it in every environment: without it the ACS
answers 501 (:func:`require_saml_library`) and ``/login`` does not start one
(:func:`start_saml_login`). Only the SP metadata falls back to minimal XML
without it, in development and test (:func:`_require_saml_support`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import math
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

# defusedxml guards against entity-expansion / external-entity attacks when
# parsing IdP-supplied SAML responses (Bandit B314, Semgrep use-defused-xml).
import httpx
import jwt
from defusedxml import ElementTree as ET
from fastapi import HTTPException, status
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.core.config import settings as core_settings
from backend.app.core.logger import get_log_context
from backend.app.models.audit_log import ActionType, EntityType
from backend.app.models.user import User, UserRole
from backend.app.schemas.storable_text import contains_unstorable_text
from backend.app.services.audit_service import (
    SYSTEM_SSO_SYNC,
    AuditService,
    audit_identity,
    audit_snapshot,
    role_value,
)
from modules.backend.app.core.sso_secret import (
    MAX_CLIENT_SECRET_LENGTH,
    SSOSecretUnreadable,
)
from modules.backend.app.models.sso_config import SSOConfig
from modules.backend.app.models.sso_saml_request import SSOSAMLRequest

# Optional: python3-saml
try:
    from onelogin.saml2.authn_request import (  # type: ignore
        OneLogin_Saml2_Authn_Request,
    )
    from onelogin.saml2.constants import OneLogin_Saml2_Constants  # type: ignore
    from onelogin.saml2.errors import OneLogin_Saml2_ValidationError  # type: ignore
    from onelogin.saml2.response import OneLogin_Saml2_Response  # type: ignore
    from onelogin.saml2.settings import OneLogin_Saml2_Settings  # type: ignore
    from onelogin.saml2.utils import OneLogin_Saml2_Utils  # type: ignore
    from onelogin.saml2.xml_utils import OneLogin_Saml2_XML  # type: ignore

    _SAML_AVAILABLE = True
except ImportError:  # pragma: no cover
    OneLogin_Saml2_Authn_Request = None  # type: ignore
    OneLogin_Saml2_Constants = None  # type: ignore
    OneLogin_Saml2_ValidationError = None  # type: ignore
    OneLogin_Saml2_Response = None  # type: ignore
    OneLogin_Saml2_Settings = None  # type: ignore
    OneLogin_Saml2_Utils = None  # type: ignore
    OneLogin_Saml2_XML = None  # type: ignore
    _SAML_AVAILABLE = False

# Optional: authlib
try:
    from authlib.integrations.httpx_client import AsyncOAuth2Client  # type: ignore

    _AUTHLIB_AVAILABLE = True
except ImportError:  # pragma: no cover
    AsyncOAuth2Client = None  # type: ignore
    _AUTHLIB_AVAILABLE = False

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Refusals and the dashboard's `sso_error` codes
# ---------------------------------------------------------------------------
#
# Every refusal of an OIDC sign-in is an `SSORefusal`: an HTTPException, so a
# JSON-mode caller (the legacy `/oidc/{provider}/login` flow) gets exactly the
# status and detail it always did, which also carries the code a dashboard
# sign-in is redirected to `/login?sso_error=<code>` with. A plain
# HTTPException that reaches the dashboard callback is `sso_failed`. A SAML
# sign-in's refusals are `SSORefusal`s too; the ACS always redirects.

SSO_EXPIRED = "sso_expired"
SSO_STATE = "sso_state"
SSO_UNSOLICITED = "sso_unsolicited"
SSO_IDP_ERROR = "sso_idp_error"
SSO_EMAIL = "sso_email"
SSO_UNVERIFIED = "sso_unverified"
SSO_DOMAIN = "sso_domain"
SSO_ACCOUNT = "sso_account"
SSO_INACTIVE = "sso_inactive"
SSO_NOT_CONFIGURED = "sso_not_configured"
#: No longer sent: ``/login`` starts a SAML sign-in. Kept so that a link that
#: still carries it shows its message.
SSO_SAML_ONLY = "sso_saml_only"
SSO_FAILED = "sso_failed"

SSO_ERROR_CODES = frozenset(
    {
        SSO_EXPIRED,
        SSO_STATE,
        SSO_UNSOLICITED,
        SSO_IDP_ERROR,
        SSO_EMAIL,
        SSO_UNVERIFIED,
        SSO_DOMAIN,
        SSO_ACCOUNT,
        SSO_INACTIVE,
        SSO_NOT_CONFIGURED,
        SSO_SAML_ONLY,
        SSO_FAILED,
    }
)


class SSORefusal(HTTPException):
    """A refused sign-in: the JSON status and detail, plus its `sso_error` code."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        sso_error: str = SSO_FAILED,
        *,
        idp_error: Optional[str] = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.sso_error = sso_error if sso_error in SSO_ERROR_CODES else SSO_FAILED
        self.idp_error = idp_error


#: The shape a request id must have to be shown to a user: in a redirect URL
#: or in a refusal's detail.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def current_request_id() -> Optional[str]:
    """This request's id (the one on its `X-Request-ID`), if it is safe to show."""
    value = get_log_context().get("request_id")
    if isinstance(value, str) and REQUEST_ID_PATTERN.fullmatch(value):
        return value
    return None


#: The detail of every SAML response the ACS refuses before or during
#: validation: fixed text. The reason is logged, never shown.
SAML_REFUSED_DETAIL = "The SAML response was refused"
#: How much of the reason the log line keeps.
SAML_LOG_REASON_LIMIT = 200


def _saml_refused(reason: str) -> SSORefusal:
    """``sso_failed`` with fixed text; *reason*, cut to the log limit, is logged."""
    logger.warning(
        "SAML response refused: reason=%r request_id=%s",
        reason[:SAML_LOG_REASON_LIMIT],
        current_request_id(),
    )
    return SSORefusal(status.HTTP_400_BAD_REQUEST, SAML_REFUSED_DETAIL, SSO_FAILED)


#: The 501 of the metadata when ``python3-saml`` is not installed and the
#: environment is not one where it may be served without it, and of the ACS
#: whenever it is not installed. 501 is the same "this deployment does not
#: have it" answer the core gives for a capability no module registered
#: (``backend/app/core/optional_modules.py``).
SAML_NOT_INSTALLED_DETAIL = (
    "SAML single sign-on is not available in this deployment: the optional "
    "'python3-saml' dependency is not installed, and without it assertions "
    "cannot be validated. Install python3-saml (it needs the system xmlsec1 "
    "and libxml2 libraries) and restart the API."
)


def require_saml_library() -> None:
    """Raise 501 when ``python3-saml`` is not installed, in every environment.

    The ACS's check. Without the library no response can be validated, and
    nothing stands in for it.
    """
    if _SAML_AVAILABLE:
        return
    logger.error(
        "Refusing a SAML response: python3-saml is not installed (ENVIRONMENT=%s).",
        core_settings.ENVIRONMENT,
    )
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=SAML_NOT_INSTALLED_DETAIL,
    )


def saml_stub_allowed() -> bool:
    """Whether the SP metadata may be served without the library (minimal XML).

    ``development`` and ``test`` only -- the allow-list
    ``settings.dev_fallbacks_allowed`` shares with the dev-admin auth bypass,
    read from the *core* settings singleton (the modules' settings only mirror
    ``ENVIRONMENT``).  Asked at call time rather than at import so a test can
    move the environment, and asked as a named allow-list rather than
    ``ENVIRONMENT == "production"`` so staging is hardened too and an
    unrecognised environment name fails closed.
    """
    return bool(core_settings.dev_fallbacks_allowed)


def _require_saml_support() -> None:
    """Raise 501 when neither python3-saml nor the stub may serve this request.

    The stub is a development convenience that reads the NameID out of the
    POSTed XML: it checks no signature, no issuer, no audience and no expiry,
    so an unauthenticated caller who knows an administrator's email address
    could mint a session with a SAML response they wrote themselves.  Anywhere
    but development and test, a missing library is an error, never a fallback.
    """
    if _SAML_AVAILABLE:
        return
    if saml_stub_allowed():
        logger.warning(
            "python3-saml is not installed; serving SAML with the stub parser, "
            "which does NOT validate assertion signatures. ENVIRONMENT=%s.",
            core_settings.ENVIRONMENT,
        )
        return
    logger.error(
        "Refusing a SAML request: python3-saml is not installed and "
        "ENVIRONMENT=%s does not permit the unvalidating stub parser.",
        core_settings.ENVIRONMENT,
    )
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail=SAML_NOT_INSTALLED_DETAIL,
    )


# ---------------------------------------------------------------------------
# OIDC provider discovery metadata
# ---------------------------------------------------------------------------

_OIDC_PROVIDERS: Dict[str, Dict[str, str]] = {
    "google": {
        "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_endpoint": "https://oauth2.googleapis.com/token",
        "userinfo_endpoint": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
    },
    "github": {
        "authorization_endpoint": "https://github.com/login/oauth/authorize",
        "token_endpoint": "https://github.com/login/oauth/access_token",
        "userinfo_endpoint": "https://api.github.com/user",
        "scope": "read:user user:email",
    },
    "microsoft": {
        "authorization_endpoint": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_endpoint": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "userinfo_endpoint": "https://graph.microsoft.com/oidc/userinfo",
        "scope": "openid email profile",
    },
    "okta": {
        "authorization_endpoint": "{sso_url}/v1/authorize",
        "token_endpoint": "{sso_url}/v1/token",
        "userinfo_endpoint": "{sso_url}/v1/userinfo",
        "scope": "openid email profile groups",
    },
    # Microsoft Entra ID: its endpoints are built for each configuration from
    # ENTRA_AUTHORITY, the configured tenant and ENTRA_USERINFO_URL
    # (:func:`_entra_endpoint`).
    "azure_ad": {
        "scope": "openid email profile",
    },
    "onelogin": {
        "authorization_endpoint": "https://{subdomain}.onelogin.com/oidc/2/auth",
        "token_endpoint": "https://{subdomain}.onelogin.com/oidc/2/token",
        "userinfo_endpoint": "https://{subdomain}.onelogin.com/oidc/2/me",
        "scope": "openid email profile groups",
    },
}


# ---------------------------------------------------------------------------
# Microsoft Entra ID (``azure_ad``): one tenant per configuration
# ---------------------------------------------------------------------------

#: Where Microsoft Entra ID signs a user in. A configuration's authorization
#: and token endpoints are this, its tenant ID and the path.
ENTRA_AUTHORITY = "https://login.microsoftonline.com"
#: Microsoft Graph's OpenID Connect user info, which Entra's access token is
#: for. A constant, as ``ENTRA_AUTHORITY`` is.
ENTRA_USERINFO_URL = "https://graph.microsoft.com/oidc/userinfo"
#: Where Microsoft Entra ID publishes a tenant's signing keys, ``{tenant}``
#: being the configured tenant ID: the only keys an ``azure_ad`` ID token is
#: checked against (:func:`id_token_keys`). Its own literal, never built from
#: ``ENTRA_AUTHORITY``, so that the token request and the keys its token is
#: checked against are two separate addresses.
ENTRA_KEYS_URL = "https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
#: The keys fetch's timeout, in seconds, for each phase of the request
#: (connecting, sending, reading), not for the whole of it.
ENTRA_KEYS_TIMEOUT_SECONDS = 10

#: An ``azure_ad`` configuration's ``sso_url``, lower-cased: the issuer of
#: one tenant, named by its directory (tenant) ID. ``common``,
#: ``organizations``, ``consumers``, a domain name and another cloud's host
#: do not match. Its own literal, never built from ``ENTRA_AUTHORITY``.
_ENTRA_SSO_URL = re.compile(
    r"https://login\.microsoftonline\.com/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/v2\.0"
)
#: An application (client) ID, lower-cased.
_ENTRA_CLIENT_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
#: The tenant IDs of Microsoft personal accounts: never a configuration's.
_ENTRA_PERSONAL_TENANTS = frozenset(
    {
        "9188040d-6c67-4c5b-b112-36a304b66dad",
        "f8cdef31-a31e-4b4a-93e4-5f571e91255a",
    }
)
#: The paths, after ``ENTRA_AUTHORITY`` and the tenant ID, of the two
#: endpoints there.
_ENTRA_PATHS = {
    "authorization_endpoint": "oauth2/v2.0/authorize",
    "token_endpoint": "oauth2/v2.0/token",
}

#: The 400 for an ``azure_ad`` configuration that is not one Entra tenant's:
#: when it is saved, whichever value is wrong, and at sign-in for one saved
#: before this rule. Fixed text.
ENTRA_CONFIG_DETAIL = (
    "A Microsoft Entra ID configuration needs entity_id, the application "
    "(client) ID; sso_url, https://login.microsoftonline.com/<directory "
    "(tenant) ID>/v2.0; and client_secret"
)


def entra_tenant(sso_url: Any) -> Optional[str]:
    """The tenant ID an ``azure_ad`` configuration's ``sso_url`` names, or None.

    None also for a tenant of Microsoft personal accounts
    (``_ENTRA_PERSONAL_TENANTS``).

    The one place the tenant is read: saving a configuration uses what this
    returns, and every sign-in through it (its endpoints, its issuer and the
    ``tid`` it accepts) through :func:`stored_entra_tenant`.
    """
    if not isinstance(sso_url, str) or not sso_url.isascii():
        return None
    match = _ENTRA_SSO_URL.fullmatch(sso_url.lower())
    if match is None or match.group(1) in _ENTRA_PERSONAL_TENANTS:
        return None
    return match.group(1)


def entra_issuer(tenant: str) -> str:
    """The ``iss`` of an ID token from *tenant*. Its own literal, never built
    from ``ENTRA_AUTHORITY``."""
    return f"https://login.microsoftonline.com/{tenant}/v2.0"


def stored_entra_tenant(sso_url: Any) -> Optional[str]:
    """The tenant a stored ``azure_ad`` configuration signs in, or None.

    Only the exact form a save stores, ``entra_issuer(tenant)`` (lower-cased),
    names one: any other stored value, upper case or a value an earlier
    release saved, names none, so its sign-in is refused. The endpoints, the
    issuer and the ``tid`` a sign-in accepts all come from this.
    """
    tenant = entra_tenant(sso_url)
    if tenant is None or sso_url != entra_issuer(tenant):
        return None
    return tenant


def _entra_client_id(entity_id: Any) -> Optional[str]:
    """*entity_id* lower-cased when it is an application (client) ID; else None."""
    if not isinstance(entity_id, str) or not entity_id.isascii():
        return None
    value = entity_id.lower()
    return value if _ENTRA_CLIENT_ID.fullmatch(value) else None


def _is_entra(provider_type: Any) -> bool:
    return getattr(provider_type, "value", provider_type) == "azure_ad"


def checked_entra_values(
    values: Dict[str, Any], *, secret_stored: bool = False
) -> Dict[str, str]:
    """An ``azure_ad`` configuration's ``sso_url`` and ``entity_id``, lower-cased.

    *values* is the configuration as it would be saved: a create's fields,
    or an update's over the stored ones. *secret_stored* says whether the
    stored row already holds a client secret, for an update that does not
    send one. One fixed 400 (``ENTRA_CONFIG_DETAIL``) unless ``entity_id`` is
    a GUID, ``sso_url`` is one tenant's issuer (:func:`entra_tenant`) and
    there is a client secret, in every environment. Empty for any other
    provider.
    """
    if not _is_entra(values.get("provider_type")):
        return {}
    tenant = entra_tenant(values.get("sso_url"))
    client_id = _entra_client_id(values.get("entity_id"))
    if "client_secret" in values:
        secret = values["client_secret"]
        has_secret = isinstance(secret, str) and bool(secret.strip())
    else:
        has_secret = secret_stored
    if tenant is None or client_id is None or not has_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ENTRA_CONFIG_DETAIL,
        )
    return {"sso_url": entra_issuer(tenant), "entity_id": client_id}


def _entra_endpoint(config: SSOConfig, key: str) -> str:
    """One of an ``azure_ad`` configuration's endpoints.

    The authorization and token endpoints are ``ENTRA_AUTHORITY``, the
    configured tenant and the path; the user info is ``ENTRA_USERINFO_URL``.
    A stored ``sso_url`` or ``entity_id`` in any form but the exact one a
    save stores (:func:`stored_entra_tenant`; the client ID lower-cased) is
    refused here, before any URL is built: ``sso_failed``.
    """
    tenant = stored_entra_tenant(config.sso_url)
    client_id = _entra_client_id(config.entity_id)
    if tenant is None or client_id is None or client_id != config.entity_id:
        logger.error(
            "Refusing a Microsoft Entra ID sign-in for SSO config %s: its "
            "sso_url or entity_id is not one Entra tenant's; save the "
            "configuration again",
            config.id,
        )
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, ENTRA_CONFIG_DETAIL, SSO_FAILED)
    if key == "userinfo_endpoint":
        return ENTRA_USERINFO_URL
    return f"{ENTRA_AUTHORITY}/{tenant}/{_ENTRA_PATHS[key]}"


# ---------------------------------------------------------------------------
# CRUD helpers
# ---------------------------------------------------------------------------


ORG_DOMAIN_REQUIRED_DETAIL = "org_domain is required"
ORG_DOMAIN_TAKEN_DETAIL = "An SSO configuration already exists for this domain"
#: The 400 for a configuration whose OIDC endpoints are built from an
#: ``sso_url`` that is not https: when the configuration is saved, and when a
#: sign-in uses it (``_provider_endpoint``).
SSO_URL_HTTPS_DETAIL = (
    "OIDC provider endpoints must use https; check this SSO configuration's sso_url"
)
#: The 400 for a SAML configuration whose ``sso_url``, the IdP's single sign-on
#: URL, is not https, when the configuration is saved (#1100). A sign-in does
#: not check it: the API never contacts a SAML ``sso_url``.
SAML_SSO_URL_HTTPS_DETAIL = (
    "SAML single sign-on URL must use https; check this SSO configuration's sso_url"
)


def _endpoints_use_sso_url(provider_type: Any) -> bool:
    """Whether the provider's OIDC endpoints are built from ``sso_url``.

    Okta's are (``{sso_url}/v1/token``); the other providers' are constants
    and SAML has none, so their ``sso_url`` never reaches an OIDC request.
    """
    key = getattr(provider_type, "value", provider_type)
    meta = _OIDC_PROVIDERS.get(key) if isinstance(key, str) else None
    return bool(meta) and any("{sso_url}" in value for value in meta.values())


def refuse_non_https_sso_url(provider_type: Any, sso_url: Any) -> None:
    """400 when a configuration's ``sso_url`` must be https and is not, outside test.

    The rule a sign-in applies to the provider endpoints built from
    ``sso_url`` (:func:`_provider_endpoint`), applied when the configuration is
    created or updated, so an ``http://`` URL is refused when it is saved
    rather than at the first sign-in. It applies to the same providers: those
    whose endpoints contain ``{sso_url}`` (Okta today), with
    ``SSO_URL_HTTPS_DETAIL``. It applies to SAML too, whose ``sso_url`` is the
    IdP's single sign-on URL, with ``SAML_SSO_URL_HTTPS_DETAIL`` (#1100); a
    SAML sign-in does not check it. Google, GitHub and the other providers
    ignore ``sso_url``, and an empty value is not checked. The test
    environment, whose fake provider is local, is exempt, as it is at sign-in.
    """
    if not sso_url:
        return
    if _endpoints_use_sso_url(provider_type):
        detail = SSO_URL_HTTPS_DETAIL
    elif getattr(provider_type, "value", provider_type) == "saml":
        detail = SAML_SSO_URL_HTTPS_DETAIL
    else:
        return
    if core_settings.is_test:
        return
    try:
        scheme = urlparse(str(sso_url)).scheme
    except ValueError:
        scheme = ""
    if scheme != "https":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )


#: The identity provider's values an active SAML configuration needs, in the
#: order the 400 names them: its entity ID (the ``Issuer`` of its responses),
#: its single sign-on URL and its signing certificate.
SAML_IDP_FIELDS = ("entity_id", "sso_url", "x509_certificate")


def saml_idp_values_missing_detail(missing: List[str]) -> str:
    """The 400 for an active SAML configuration without *missing*, which it names."""
    return (
        "An active SAML configuration needs the identity provider's entity_id, "
        f"sso_url and x509_certificate; missing: {', '.join(missing)}. Save it "
        "with is_active false until you have them."
    )


def refuse_incomplete_active_saml(values: Dict[str, Any]) -> None:
    """400 when *values* describe an active SAML configuration missing an IdP value.

    *values* is the configuration as it would be saved: a create's fields, or
    an update's over the stored ones. A value that is absent, null or only
    white space is missing. An inactive configuration, and any other
    provider, is not checked: an administrator saves a SAML configuration
    inactive to learn its id, whose entity ID and ACS URL the IdP asks for
    before it gives its own values. Every environment, development included.
    """
    provider = values.get("provider_type")
    if getattr(provider, "value", provider) != "saml":
        return
    # The column's default, for a create that does not send it.
    if not values.get("is_active", True):
        return
    missing = [
        name
        for name in SAML_IDP_FIELDS
        if not (isinstance(values.get(name), str) and values[name].strip())
    ]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=saml_idp_values_missing_detail(missing),
        )


#: The 400 for a ``client_secret`` longer than the configuration stores, on
#: create and on update, before anything is written.
CLIENT_SECRET_TOO_LONG_DETAIL = (
    f"client_secret is longer than {MAX_CLIENT_SECRET_LENGTH} characters"
)


def refuse_long_client_secret(client_secret: Any) -> None:
    """400 when *client_secret* is a string over ``MAX_CLIENT_SECRET_LENGTH``
    characters; exactly that many is accepted."""
    if isinstance(client_secret, str) and len(client_secret) > MAX_CLIENT_SECRET_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=CLIENT_SECRET_TOO_LONG_DETAIL,
        )


#: The 400 for a ``client_secret`` with a U+0000 in it, which no text column
#: holds: on create and on update, before anything is written.
CLIENT_SECRET_UNSTORABLE_DETAIL = (
    "client_secret holds a character that cannot be stored (U+0000)"
)


#: The 400 for a ``client_secret`` with an unpaired surrogate (U+D800-U+DFFF)
#: in it: ``json.loads`` makes one from ``"\\ud800"``, and it has no UTF-8
#: form, so it can be neither encrypted nor stored.
CLIENT_SECRET_SURROGATE_DETAIL = (
    "client_secret holds a character that cannot be stored (an unpaired surrogate)"
)
_UNPAIRED_SURROGATE = re.compile("[\ud800-\udfff]")


def refuse_unstorable_client_secret(client_secret: Any) -> None:
    """400 when *client_secret* is a string with a U+0000 or an unpaired
    surrogate in it."""
    if not isinstance(client_secret, str):
        return
    if "\x00" in client_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=CLIENT_SECRET_UNSTORABLE_DETAIL,
        )
    if _UNPAIRED_SURROGATE.search(client_secret):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=CLIENT_SECRET_SURROGATE_DETAIL,
        )


#: The 400 of a token exchange whose configuration's client secret cannot be
#: opened with this deployment's ``SECRET_KEY``: fixed text. The log line
#: names the configuration; neither carries any part of the stored value.
CLIENT_SECRET_UNREADABLE_DETAIL = (
    "This SSO configuration's client secret must be entered again"
)


def _refuse_unreadable_client_secret(config: SSOConfig) -> None:
    """``sso_failed`` and one log line when *config*'s client secret cannot
    be opened; nothing when it can, or when there is none."""
    try:
        config.client_secret
    except SSOSecretUnreadable:
        logger.error(
            "SSO configuration %s: its stored client secret cannot be opened "
            "with this SECRET_KEY; re-enter the client secret",
            getattr(config, "id", None),
        )
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST,
            CLIENT_SECRET_UNREADABLE_DETAIL,
            SSO_FAILED,
        ) from None


def _stored_domain_normalised() -> Any:
    """``SSOConfig.org_domain`` normalised in SQL, as :func:`normalise_domain` does.

    Rows written before ``org_domain`` was normalised on write may carry
    capitals, surrounding spaces or a leading ``@``; this makes them compare
    as the domain they sign in for. SQL ``trim`` strips spaces only, where
    ``str.strip`` strips all whitespace.
    """
    return func.ltrim(func.lower(func.trim(SSOConfig.org_domain)), "@")


def _refuse_taken_domain(
    db: Session, domain: str, exclude_id: Optional[uuid.UUID] = None
) -> None:
    """409 when another configuration's normalised ``org_domain`` is *domain*."""
    query = db.query(SSOConfig).filter(_stored_domain_normalised() == domain)
    if exclude_id is not None:
        query = query.filter(SSOConfig.id != exclude_id)
    if query.first() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=ORG_DOMAIN_TAKEN_DETAIL,
        )


def create_sso_config(db: Session, config_data: Dict[str, Any]) -> SSOConfig:
    """Create a new SSOConfig record, storing ``normalise_domain(org_domain)``.

    Raises:
        HTTPException 400 if ``org_domain`` is empty once normalised.
        HTTPException 400 if the provider builds its endpoints from
        ``sso_url``, or is SAML, and it is not https
        (:func:`refuse_non_https_sso_url`).
        HTTPException 400 if ``client_secret`` is longer than the
        configuration stores (:func:`refuse_long_client_secret`) or has a
        U+0000 or an unpaired surrogate in it
        (:func:`refuse_unstorable_client_secret`).
        HTTPException 409 if another configuration's ``org_domain``
        normalises to the same domain.
        HTTPException 400 if it is an active SAML configuration without one
        of the identity provider's values (:func:`refuse_incomplete_active_saml`).
        HTTPException 400 if it is an ``azure_ad`` configuration that is not
        one Entra tenant's (:func:`checked_entra_values`); one that is has
        its ``sso_url`` and ``entity_id`` stored lower-cased.
    """
    org_domain = normalise_domain(config_data.get("org_domain"))
    if not org_domain:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ORG_DOMAIN_REQUIRED_DETAIL,
        )
    refuse_non_https_sso_url(
        config_data.get("provider_type"), config_data.get("sso_url")
    )
    refuse_long_client_secret(config_data.get("client_secret"))
    refuse_unstorable_client_secret(config_data.get("client_secret"))

    _refuse_taken_domain(db, org_domain)
    refuse_incomplete_active_saml(config_data)
    entra = checked_entra_values(config_data)

    sso_config = SSOConfig(**{**config_data, **entra, "org_domain": org_domain})
    db.add(sso_config)
    db.commit()
    db.refresh(sso_config)
    return sso_config


def get_sso_config(db: Session, org_domain: str) -> Optional[SSOConfig]:
    """Return the SSOConfig for the given *org_domain*, or ``None``."""
    return db.query(SSOConfig).filter(SSOConfig.org_domain == org_domain).first()


def get_sso_config_by_id(db: Session, config_id: uuid.UUID) -> Optional[SSOConfig]:
    """Return the SSOConfig with the given *config_id*, or ``None``."""
    return db.query(SSOConfig).filter(SSOConfig.id == config_id).first()


def list_sso_configs(db: Session) -> List[SSOConfig]:
    """Return all SSOConfig records ordered by creation date."""
    return db.query(SSOConfig).order_by(SSOConfig.created_at).all()


def update_sso_config(
    db: Session,
    config_id: uuid.UUID,
    data: Dict[str, Any],
) -> SSOConfig:
    """Update an existing SSOConfig.

    Raises:
        HTTPException 404 if not found.
        HTTPException 400 if a given ``org_domain`` is empty once normalised.
        HTTPException 400 if the update sets ``sso_url`` or ``provider_type``
        and the result is a provider that builds its endpoints from an
        ``sso_url`` that is not https, or a SAML configuration whose
        ``sso_url`` is not https (:func:`refuse_non_https_sso_url`).
        HTTPException 400 if a given ``client_secret`` is longer than the
        configuration stores (:func:`refuse_long_client_secret`) or has a
        U+0000 or an unpaired surrogate in it
        (:func:`refuse_unstorable_client_secret`).
        HTTPException 409 if a given ``org_domain`` normalises to another
        configuration's.
        HTTPException 400 if the result is an active SAML configuration
        without one of the identity provider's values
        (:func:`refuse_incomplete_active_saml`), whichever fields the update
        sends.
        HTTPException 400 if the result is an ``azure_ad`` configuration that
        is not one Entra tenant's (:func:`checked_entra_values`), whichever
        fields the update sends; one that is has its ``sso_url`` and
        ``entity_id`` stored lower-cased.

    An update that does not name ``org_domain`` leaves the stored value as it
    is, normalised or not.
    """
    sso_config = get_sso_config_by_id(db, config_id)
    if not sso_config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO config '{config_id}' not found",
        )

    if "sso_url" in data or "provider_type" in data:
        refuse_non_https_sso_url(
            data.get("provider_type", sso_config.provider_type),
            data.get("sso_url", sso_config.sso_url),
        )
    refuse_long_client_secret(data.get("client_secret"))
    refuse_unstorable_client_secret(data.get("client_secret"))

    # Checked even when the normalised value equals this row's own: two
    # legacy rows may differ only in case, and writing one's normalised form
    # must not collide with the other.
    if "org_domain" in data:
        new_domain = normalise_domain(data["org_domain"])
        if not new_domain:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ORG_DOMAIN_REQUIRED_DETAIL,
            )
        _refuse_taken_domain(db, new_domain, exclude_id=config_id)
        data = {**data, "org_domain": new_domain}

    refuse_incomplete_active_saml(
        {
            name: data.get(name, getattr(sso_config, name))
            for name in ("provider_type", "is_active", *SAML_IDP_FIELDS)
        }
    )
    # The row as it would be saved, whichever fields the update sends: a
    # switch to azure_ad, or an entity_id alone, is judged with the rest.
    merged = {
        name: data.get(name, getattr(sso_config, name))
        for name in ("provider_type", "sso_url", "entity_id")
    }
    if "client_secret" in data:
        merged["client_secret"] = data["client_secret"]
    secret_stored = bool(
        getattr(sso_config, "client_secret_ciphertext", None)
        or getattr(sso_config, "client_secret_plaintext", None)
    )
    data = {**data, **checked_entra_values(merged, secret_stored=secret_stored)}

    for key, value in data.items():
        setattr(sso_config, key, value)

    # A value in the ``client_secret`` column itself was saved by the previous
    # release while both were serving: store it as this release does. (An
    # update that sent ``client_secret`` has emptied that column already.)
    earlier = getattr(sso_config, "client_secret_plaintext", None)
    if isinstance(earlier, str):
        sso_config.client_secret = earlier

    db.commit()
    db.refresh(sso_config)
    return sso_config


def delete_sso_config(db: Session, config_id: uuid.UUID) -> bool:
    """Delete an SSOConfig.

    Returns:
        True if deleted, False if not found.
    """
    sso_config = get_sso_config_by_id(db, config_id)
    if not sso_config:
        return False
    db.delete(sso_config)
    db.commit()
    return True


# ---------------------------------------------------------------------------
# SAML helpers
# ---------------------------------------------------------------------------

#: Where the SAML routes are served. A configuration's entity ID and ACS URL
#: are its two routes under ``PUBLIC_BASE_URL``.
SAML_ROUTE_PREFIX = "/api/v1/auth/sso/saml"

#: The 501 for a SAML route on a deployment without ``PUBLIC_BASE_URL``, in
#: every environment. Fixed text.
SAML_PUBLIC_BASE_URL_DETAIL = (
    "SAML single sign-on needs PUBLIC_BASE_URL: each SAML configuration's "
    "entity ID and ACS URL are built from it. Set PUBLIC_BASE_URL to the URL "
    "users reach this service at, and restart the API."
)

#: The name ID format the metadata asks for: the platform signs a user in by
#: email address.
SAML_NAMEID_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"


@dataclass(frozen=True)
class SamlServiceProvider:
    """One SAML configuration's service-provider values, as its IdP registers them."""

    entity_id: str
    acs_url: str


def saml_service_provider(config_id: Any) -> SamlServiceProvider:
    """The entity ID and ACS URL of the SAML configuration *config_id*.

    ``{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/metadata`` and
    ``.../acs``: the configuration's own metadata and ACS routes, so two
    configurations never share a value. Built from ``PUBLIC_BASE_URL`` and
    the id, never from the request, so every request for a configuration
    meets the values its IdP registered, whatever host or scheme it names.

    Raises 501 with fixed text when ``PUBLIC_BASE_URL`` is unset or empty, in
    every environment, and logs one ERROR line that names the setting only.
    """
    base = (core_settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not base:
        logger.error(
            "Refusing a SAML request: PUBLIC_BASE_URL is not set, and each SAML "
            "configuration's entity ID and ACS URL are built from it."
        )
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=SAML_PUBLIC_BASE_URL_DETAIL,
        )
    prefix = f"{base}{SAML_ROUTE_PREFIX}/{config_id}"
    return SamlServiceProvider(entity_id=f"{prefix}/metadata", acs_url=f"{prefix}/acs")


def saml_request_data(
    sp: SamlServiceProvider, saml_response_b64: str
) -> Dict[str, Any]:
    """The request python3-saml validates a response as having arrived at.

    The library builds the URL it compares ``Destination`` and ``Recipient``
    with from these keys, so they are the ACS URL's own scheme, host (with
    its port, if it names one) and path: an ``http`` URL, or one on another
    port, is that URL. No ``server_port``: the library takes the port from
    ``http_host`` and deprecates the separate key.
    """
    acs = urlparse(sp.acs_url)
    return {
        "https": "on" if acs.scheme == "https" else "off",
        "http_host": acs.netloc,
        "script_name": acs.path,
        "get_data": {},
        "post_data": {"SAMLResponse": saml_response_b64},
    }


def generate_saml_metadata(config: SSOConfig) -> str:
    """Generate Service-Provider (SP) metadata XML for the given SSOConfig.

    It advertises the configuration's own entity ID and ACS URL
    (:func:`saml_service_provider`), the HTTP-POST binding, signed assertions
    wanted, unsigned authentication requests, the email address name ID
    format, and no single logout.

    When the *python3-saml* library is available it delegates to
    ``OneLogin_Saml2_Settings``; in development and test it falls back to
    minimal XML so the endpoint works without the optional dependency. The
    library's document carries a ``validUntil`` two days ahead.

    Raises:
        HTTPException 501 when ``PUBLIC_BASE_URL`` is not set, in every
        environment.
        HTTPException 501 when the library is missing outside development/test.
        Metadata is the document that tells an IdP where to POST assertions,
        and a deployment that cannot validate one has no business advertising
        an ACS endpoint -- ``/saml/{id}/acs`` answers 501 there too.
    """
    sp = saml_service_provider(config.id)
    _require_saml_support()

    if _SAML_AVAILABLE and OneLogin_Saml2_Settings is not None:
        saml_settings: Dict[str, Any] = {
            "sp": {
                "entityId": sp.entity_id,
                "assertionConsumerService": {
                    "url": sp.acs_url,
                    "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST",
                },
                "NameIDFormat": SAML_NAMEID_FORMAT,
            },
            "idp": {
                "entityId": config.entity_id or "",
                "singleSignOnService": {
                    "url": config.sso_url or "",
                    "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect",
                },
                "x509cert": config.x509_certificate or "",
            },
            # What the metadata advertises; the ACS's own checks are set in
            # _saml_validation_settings.
            "security": {
                "authnRequestsSigned": False,
                "wantAssertionsSigned": True,
            },
            "strict": False,
            "debug": False,
        }
        try:
            settings_obj = OneLogin_Saml2_Settings(saml_settings)
            return settings_obj.get_sp_metadata()
        except Exception as exc:
            logger.warning("python3-saml metadata generation failed: %s", exc)

    # Fallback: minimal SP metadata XML
    return _build_minimal_sp_metadata(config, sp.entity_id, sp.acs_url)


def _build_minimal_sp_metadata(
    config: SSOConfig, sp_entity_id: str, sp_acs_url: str
) -> str:
    """Build a minimal SAML 2.0 SP metadata XML string without external libraries.

    The same attributes the library's document carries, but no ``validUntil``.
    Each value is escaped for a double-quoted attribute (``&``, ``<``, ``>``
    and both quote characters).
    """
    return (
        '<?xml version="1.0"?>\n'
        '<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata"\n'
        f'  entityID="{html.escape(sp_entity_id, quote=True)}">\n'
        "  <md:SPSSODescriptor\n"
        '    AuthnRequestsSigned="false"\n'
        '    WantAssertionsSigned="true"\n'
        '    protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">\n'
        f"    <md:NameIDFormat>{SAML_NAMEID_FORMAT}</md:NameIDFormat>\n"
        "    <md:AssertionConsumerService\n"
        '      Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"\n'
        f'      Location="{html.escape(sp_acs_url, quote=True)}"\n'
        '      index="1"/>\n'
        "  </md:SPSSODescriptor>\n"
        "</md:EntityDescriptor>"
    )


# ---------------------------------------------------------------------------
# SAML sign-in from the dashboard (#123): started at /login, finished at the ACS
# ---------------------------------------------------------------------------
#
# `/login` sends the browser to the IdP with an AuthnRequest and records one
# row in `sso_saml_requests`: the request's id, the configuration, the
# dashboard origin to return to and the hand-off hash the starting tab holds.
# The ACS accepts a response only for a row of its own configuration that is
# unused and unexpired, uses the row once, and answers with the same hand-off
# as an OIDC sign-in: `{return_to}/sso/complete#code=<hand-off code>`. Every
# expiry is compared with the database's clock.

#: How long a started SAML sign-in stays usable: ten minutes, as an OIDC one
#: (``OIDC_STATE_TTL_SECONDS``).
SAML_REQUEST_TTL = timedelta(seconds=600)
#: How long an expired row is kept before a later sign-in start deletes it.
SAML_REQUEST_KEPT_AFTER_EXPIRY = timedelta(hours=1)
#: The longest ``SAMLResponse`` the ACS reads, in characters, checked before
#: anything decodes it.
SAML_RESPONSE_MAX_LENGTH = 262_144
#: The longest request id the table holds (its primary key's length).
SAML_REQUEST_ID_MAX_LENGTH = 64

SAMLP_NS = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML_NS = "urn:oasis:names:tc:SAML:2.0:assertion"
SAML_BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
_SAML_HTTP_POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
_SAML_HTTP_REDIRECT = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
_SAML_STATUS_PREFIX = "urn:oasis:names:tc:SAML:2.0:status:"

#: The second-level SAML status codes the dashboard may name as `idp_error`.
#: Anything else is sent as `sso_idp_error` with no `idp_error`; the IdP's own
#: StatusMessage is never sent.
SAML_STATUS_IDP_ERRORS = {
    "AuthnFailed": "authn_failed",
    "RequestDenied": "request_denied",
    "NoPassive": "no_passive",
    "NoAuthnContext": "no_authn_context",
    "UnknownPrincipal": "unknown_principal",
    "InvalidNameIDPolicy": "invalid_name_id_policy",
    "RequestUnsupported": "request_unsupported",
}

SAML_NOT_STARTED_DETAIL = "SAML sign-in cannot start for this configuration"
SAML_RESPONSE_REQUIRED_DETAIL = "SAMLResponse is required"
SAML_RESPONSE_TOO_LONG_DETAIL = (
    f"SAMLResponse is longer than {SAML_RESPONSE_MAX_LENGTH} characters"
)
SAML_UNSOLICITED_DETAIL = (
    "This SAML response answers no sign-in started here: start it from the dashboard"
)
SAML_STATE_DETAIL = "This SAML response does not match a sign-in in progress"
SAML_EXPIRED_DETAIL = "This SAML sign-in expired; start it again"
SAML_IDP_STATUS_DETAIL = "The identity provider did not sign the user in"


@dataclass(frozen=True)
class SamlLoginStart:
    """A started SAML sign-in: the AuthnRequest's id and where to send the browser."""

    request_id: str
    redirect_url: str


def start_saml_login(config: Any) -> SamlLoginStart:
    """An unsigned AuthnRequest for *config*, by HTTP-Redirect to its ``sso_url``.

    No ``RequestedAuthnContext`` and no ``NameIDPolicy``. The RelayState is a
    random value of 22 characters that is never read back: where the sign-in
    returns is in its row, not in the URL.

    Refuses with ``sso_not_configured`` and one ERROR line: no python3-saml, no
    ``PUBLIC_BASE_URL`` (:func:`saml_service_provider` logs that one), or a
    configuration the request cannot be built from.
    """
    if not _SAML_AVAILABLE:
        logger.error(
            "SAML sign-in not started for SSO config %s: python3-saml is not "
            "installed (ENVIRONMENT=%s).",
            config.id,
            core_settings.ENVIRONMENT,
        )
        raise SSORefusal(
            status.HTTP_501_NOT_IMPLEMENTED,
            SAML_NOT_INSTALLED_DETAIL,
            SSO_NOT_CONFIGURED,
        )
    try:
        sp = saml_service_provider(config.id)
    except HTTPException as exc:
        raise SSORefusal(exc.status_code, str(exc.detail), SSO_NOT_CONFIGURED) from None
    try:
        saml_settings = OneLogin_Saml2_Settings(
            {
                "strict": True,
                "debug": False,
                "sp": {
                    "entityId": sp.entity_id,
                    "assertionConsumerService": {
                        "url": sp.acs_url,
                        "binding": _SAML_HTTP_POST,
                    },
                    "NameIDFormat": SAML_NAMEID_FORMAT,
                },
                "idp": {
                    "entityId": config.entity_id or "",
                    "singleSignOnService": {
                        "url": config.sso_url or "",
                        "binding": _SAML_HTTP_REDIRECT,
                    },
                },
                "security": {
                    "authnRequestsSigned": False,
                    "requestedAuthnContext": False,
                },
            },
            sp_validation_only=True,
        )
        authn_request = OneLogin_Saml2_Authn_Request(
            saml_settings, set_nameid_policy=False
        )
        request_id = authn_request.get_id()
        if not request_id or len(request_id) > SAML_REQUEST_ID_MAX_LENGTH:
            raise ValueError("the AuthnRequest's id does not fit the table")
        redirect_url = OneLogin_Saml2_Utils.redirect(
            config.sso_url or "",
            {
                "SAMLRequest": authn_request.get_request(),
                "RelayState": secrets.token_urlsafe(16),
            },
        )
    except Exception as exc:
        logger.error(
            "SAML sign-in not started for SSO config %s: %s",
            config.id,
            type(exc).__name__,
        )
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, SAML_NOT_STARTED_DETAIL, SSO_NOT_CONFIGURED
        ) from None
    return SamlLoginStart(request_id=request_id, redirect_url=redirect_url)


def record_saml_request(
    db: Session,
    *,
    request_id: str,
    config_id: uuid.UUID,
    return_to: str,
    handoff_hash: str,
) -> None:
    """Store a started SAML sign-in, in one transaction with the purge.

    Rows that expired more than :data:`SAML_REQUEST_KEPT_AFTER_EXPIRY` ago are
    deleted first, so the table holds only recent starts. ``expires_at`` is
    the database's ``now()`` plus :data:`SAML_REQUEST_TTL`.
    """
    db.execute(
        delete(SSOSAMLRequest)
        .where(SSOSAMLRequest.expires_at < func.now() - SAML_REQUEST_KEPT_AFTER_EXPIRY)
        .execution_options(synchronize_session=False)
    )
    db.execute(
        insert(SSOSAMLRequest).values(
            id=request_id,
            config_id=config_id,
            return_to=return_to,
            handoff_hash=handoff_hash,
            expires_at=func.now() + SAML_REQUEST_TTL,
        )
    )
    db.commit()


@dataclass(frozen=True)
class SamlSignInRequest:
    """A SAML sign-in in progress, as plain values."""

    id: str
    return_to: str
    handoff_hash: str


def live_saml_request(
    db: Session, request_id: Optional[str], config_id: uuid.UUID
) -> Optional[SamlSignInRequest]:
    """The row *request_id* names, if it is *config_id*'s, unused and unexpired.

    Reads only; nothing is written.
    """
    if not request_id or len(request_id) > SAML_REQUEST_ID_MAX_LENGTH:
        return None
    row = db.execute(
        select(
            SSOSAMLRequest.id, SSOSAMLRequest.return_to, SSOSAMLRequest.handoff_hash
        ).where(
            SSOSAMLRequest.id == request_id,
            SSOSAMLRequest.config_id == config_id,
            SSOSAMLRequest.used_at.is_(None),
            SSOSAMLRequest.expires_at > func.now(),
        )
    ).first()
    if row is None:
        return None
    return SamlSignInRequest(
        id=row.id, return_to=row.return_to, handoff_hash=row.handoff_hash
    )


def saml_request_refusal(
    db: Session, request_id: Optional[str], config_id: uuid.UUID
) -> Tuple[SSORefusal, Optional[str]]:
    """Why a verified response that names no live row is refused, and where to.

    No InResponseTo: ``sso_unsolicited`` (a sign-in started from the IdP's
    portal). A row of this configuration that has expired: ``sso_expired``.
    Anything else -- no such row, another configuration's, one already used:
    ``sso_state``. The second value is the row's ``return_to`` when the row is
    this configuration's, else None.
    """
    if not request_id:
        return (
            SSORefusal(
                status.HTTP_400_BAD_REQUEST, SAML_UNSOLICITED_DETAIL, SSO_UNSOLICITED
            ),
            None,
        )
    state = SSORefusal(status.HTTP_400_BAD_REQUEST, SAML_STATE_DETAIL, SSO_STATE)
    if len(request_id) > SAML_REQUEST_ID_MAX_LENGTH:
        return state, None
    row = db.execute(
        select(
            SSOSAMLRequest.config_id,
            SSOSAMLRequest.return_to,
            SSOSAMLRequest.used_at,
            (SSOSAMLRequest.expires_at <= func.now()).label("expired"),
        ).where(SSOSAMLRequest.id == request_id)
    ).first()
    if row is None or row.config_id != config_id:
        return state, None
    if row.used_at is None and row.expired:
        return (
            SSORefusal(status.HTTP_400_BAD_REQUEST, SAML_EXPIRED_DETAIL, SSO_EXPIRED),
            row.return_to,
        )
    return state, row.return_to


def consume_saml_request(db: Session, request_id: str) -> bool:
    """Mark the row used, once: True for the one call that does.

    One ``UPDATE ... WHERE used_at IS NULL AND expires_at > now()``: of two
    requests consuming the same row at once, the second waits for the first
    to commit and then matches nothing.
    """
    consumed = db.execute(
        update(SSOSAMLRequest)
        .where(
            SSOSAMLRequest.id == request_id,
            SSOSAMLRequest.used_at.is_(None),
            SSOSAMLRequest.expires_at > func.now(),
        )
        .values(used_at=func.now())
        .returning(SSOSAMLRequest.id)
        .execution_options(synchronize_session=False)
    ).first()
    db.commit()
    return consumed is not None


def bounded_saml_response(value: Optional[str]) -> str:
    """``SAMLResponse`` as posted, refused before decoding when absent or too long."""
    if not isinstance(value, str) or not value:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, SAML_RESPONSE_REQUIRED_DETAIL, SSO_FAILED
        )
    if len(value) > SAML_RESPONSE_MAX_LENGTH:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, SAML_RESPONSE_TOO_LONG_DETAIL, SSO_FAILED
        )
    return value


def saml_response_in_response_to(saml_response_b64: str) -> Optional[str]:
    """The ``InResponseTo`` of the Response element, read before validation.

    It only chooses which row to validate against; nothing is trusted or
    written on the strength of it. Parsed with defusedxml (``ET``). None when
    the response cannot be read, is not a ``samlp:Response`` or carries none.
    """
    try:
        root = ET.fromstring(base64.b64decode(saml_response_b64), forbid_dtd=True)
    except Exception:
        return None
    if root.tag != f"{{{SAMLP_NS}}}Response":
        return None
    value = root.get("InResponseTo")
    return value if isinstance(value, str) and value else None


def _saml_validation_settings(config: Any, sp: SamlServiceProvider) -> Dict[str, Any]:
    """python3-saml's settings for validating a response at *config*'s ACS."""
    return {
        "strict": True,
        "debug": False,
        "sp": {
            "entityId": sp.entity_id,
            "assertionConsumerService": {"url": sp.acs_url, "binding": _SAML_HTTP_POST},
        },
        "idp": {
            "entityId": config.entity_id or "",
            "singleSignOnService": {
                "url": config.sso_url or "",
                "binding": _SAML_HTTP_REDIRECT,
            },
            "x509cert": config.x509_certificate or "",
        },
        "security": {
            "rejectDeprecatedAlgorithm": True,
            "wantAttributeStatement": False,
            "wantNameId": True,
        },
    }


def _signed_status_idp_error(
    response: Any, saml_settings: Any, request_id: str
) -> Optional[str]:
    """For a response whose status is not Success: its ``idp_error``, or None.

    Only when the Response element itself carries a signature by the
    configured IdP, names that IdP as its Issuer and answers *request_id*;
    otherwise None, and the response is refused as ``sso_failed``. The value
    is from :data:`SAML_STATUS_IDP_ERRORS` ("" for a code not in it).
    """
    try:
        signed = response.process_signed_elements()
        if f"{{{SAMLP_NS}}}Response" not in signed:
            return None
        certificate = saml_settings.get_idp_cert()
        if not certificate or not OneLogin_Saml2_Utils.validate_sign(
            response.document,
            certificate,
            xpath=OneLogin_Saml2_Utils.RESPONSE_SIGNATURE_XPATH,
            raise_exceptions=False,
        ):
            return None
        if response.get_in_response_to() != request_id:
            return None
        issuers = OneLogin_Saml2_XML.query(
            response.document, "/samlp:Response/saml:Issuer"
        )
        idp_entity_id = saml_settings.get_idp_data()["entityId"]
        if len(issuers) != 1 or (
            OneLogin_Saml2_XML.element_text(issuers[0]) != idp_entity_id
        ):
            return None
        codes = OneLogin_Saml2_XML.query(
            response.document,
            "/samlp:Response/samlp:Status/samlp:StatusCode/samlp:StatusCode",
        )
    except Exception:
        return None
    value = codes[0].get("Value", "") if codes else ""
    if not value.startswith(_SAML_STATUS_PREFIX):
        return ""
    return SAML_STATUS_IDP_ERRORS.get(value[len(_SAML_STATUS_PREFIX) :], "")


def verify_saml_response(
    config: Any, saml_response_b64: str, request_id: Optional[str]
) -> Any:
    """python3-saml's strict validation of a response at *config*'s ACS.

    With *request_id*, the library also refuses a Response or a
    SubjectConfirmationData whose InResponseTo names another request. Returns
    the library's response object, verified; everything read from it after
    this comes from the signed element.

    Refuses with ``sso_failed`` (fixed text; the reason logged, cut to
    :data:`SAML_LOG_REASON_LIMIT`), except a response whose status is not
    Success, whose Response element is signed by the configured IdP and which
    answers *request_id*: ``sso_idp_error``.
    """
    sp = saml_service_provider(config.id)
    try:
        saml_settings = OneLogin_Saml2_Settings(_saml_validation_settings(config, sp))
        response = OneLogin_Saml2_Response(saml_settings, saml_response_b64)
    except Exception as exc:
        raise _saml_refused(f"{type(exc).__name__}: {exc}") from None
    try:
        response.is_valid(
            saml_request_data(sp, saml_response_b64), request_id, raise_exceptions=True
        )
    except Exception as exc:
        not_success = (
            isinstance(exc, OneLogin_Saml2_ValidationError)
            and exc.code == OneLogin_Saml2_ValidationError.STATUS_CODE_IS_NOT_SUCCESS
        )
        if not_success and request_id is not None:
            idp_error = _signed_status_idp_error(response, saml_settings, request_id)
            if idp_error is not None:
                logger.warning(
                    "SAML sign-in refused by the identity provider: idp_error=%r "
                    "request_id=%s",
                    idp_error,
                    current_request_id(),
                )
                raise SSORefusal(
                    status.HTTP_400_BAD_REQUEST,
                    SAML_IDP_STATUS_DETAIL,
                    SSO_IDP_ERROR,
                    idp_error=idp_error or None,
                ) from None
        raise _saml_refused(f"{type(exc).__name__}: {exc}") from None
    return response


def check_saml_assertion(
    response: Any, sp: SamlServiceProvider, request_id: str
) -> None:
    """The checks python3-saml leaves out, on the signed element (``sso_failed``).

    * every AudienceRestriction names this configuration's entity ID, and
      there is at least one;
    * there is a bearer SubjectConfirmation, and each one's
      SubjectConfirmationData carries InResponseTo equal to *request_id*, a
      Recipient equal to this configuration's ACS URL and a NotOnOrAfter;
    * the Response's Destination, when present, equals the ACS URL.

    Each comparison is exact. The library compares the Recipient as a
    substring and the Destination as a prefix, and checks each of these only
    when it is present.
    """
    # _query_assertion is python3-saml's reader of the signed assertion: the
    # one its own checks and get_nameid() use (response.py:795).
    restrictions = response._query_assertion(
        "/saml:Conditions/saml:AudienceRestriction"
    )
    if not restrictions:
        raise _saml_refused("the assertion has no AudienceRestriction")
    for restriction in restrictions:
        audiences = [
            OneLogin_Saml2_XML.element_text(node)
            for node in OneLogin_Saml2_XML.query(restriction, "./saml:Audience")
        ]
        if sp.entity_id not in audiences:
            raise _saml_refused("an AudienceRestriction does not name this entity ID")
    confirmations = [
        node
        for node in response._query_assertion("/saml:Subject/saml:SubjectConfirmation")
        if node.get("Method") == SAML_BEARER
    ]
    if not confirmations:
        raise _saml_refused("the assertion has no bearer SubjectConfirmation")
    for node in confirmations:
        data = OneLogin_Saml2_XML.query(node, "./saml:SubjectConfirmationData")
        if len(data) != 1:
            raise _saml_refused(
                "a bearer SubjectConfirmation has no single data element"
            )
        values = data[0]
        if values.get("InResponseTo") != request_id:
            raise _saml_refused(
                "a SubjectConfirmationData's InResponseTo is not the request's"
            )
        if values.get("Recipient") != sp.acs_url:
            raise _saml_refused(
                "a SubjectConfirmationData's Recipient is not this ACS URL"
            )
        if not values.get("NotOnOrAfter"):
            raise _saml_refused("a SubjectConfirmationData has no NotOnOrAfter")
    destination = response.document.get("Destination")
    if destination is not None and destination != sp.acs_url:
        raise _saml_refused("the Response's Destination is not this ACS URL")


def saml_user_info(response: Any) -> Dict[str, Any]:
    """The account a verified response asserts, read from its signed element.

    ``email`` is the NameID when it is an address, else the first ``email``
    attribute (or its claims URI). ``groups`` from the ``groups`` attribute
    (or its claims URI).
    """
    try:
        name_id = response.get_nameid()
        attributes = response.get_attributes()
    except Exception as exc:
        raise _saml_refused(f"{type(exc).__name__}: {exc}") from None
    email = (
        name_id
        if "@" in (name_id or "")
        else (
            attributes.get("email", [None])[0]
            or attributes.get(
                "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
                [None],
            )[0]
            or name_id
        )
    )
    groups = attributes.get("groups", []) or attributes.get(
        "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups", []
    )
    first_name = (attributes.get("firstName", [None]) or [None])[0]
    last_name = (attributes.get("lastName", [None]) or [None])[0]
    return {
        "email": email,
        "name_id": name_id,
        "attributes": attributes,
        "groups": groups,
        "first_name": first_name,
        "last_name": last_name,
    }


# ---------------------------------------------------------------------------
# OIDC helpers
# ---------------------------------------------------------------------------


def _provider_endpoint(config: SSOConfig, meta: Dict[str, str], key: str) -> str:
    """One of the provider's endpoints, with ``{sso_url}`` filled in; https only.

    Except for ``azure_ad``'s, the ID token is checked without its signature,
    relying on TLS to the token endpoint instead (OIDC Core s.3.1.3.7 step 6),
    and the client secret and access token travel to these endpoints -- so a
    plain-http endpoint is refused everywhere except the test environment,
    whose fake provider is local. The built-in providers' endpoints are https constants; this is the
    check on an administrator-supplied ``sso_url``. An ``azure_ad``
    configuration's are built by :func:`_entra_endpoint`.
    """
    if _is_entra(config.provider_type):
        url = _entra_endpoint(config, key)
    else:
        url = meta[key]
    if "{sso_url}" in url and config.sso_url:
        url = url.replace("{sso_url}", config.sso_url.rstrip("/"))
    if urlparse(url).scheme != "https" and not core_settings.is_test:
        logger.error("Refusing a non-https OIDC %s for SSO config %s", key, config.id)
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST,
            SSO_URL_HTTPS_DETAIL,
            SSO_FAILED,
        )
    return url


def uses_id_token(provider_key: str) -> bool:
    """Whether the provider is OpenID Connect (an ID token) or plain OAuth 2 (GitHub)."""
    meta = _OIDC_PROVIDERS.get(provider_key) or {}
    return "openid" in meta.get("scope", "").split()


def expected_issuers(
    config: SSOConfig, provider_key: str, claims: Dict[str, Any]
) -> set:
    """The ``iss`` values an ID token from this configuration may carry.

    Per provider, because each names itself differently. Never read from the
    token itself (*claims* is not used to build any of them):

    * google -- both ``https://accounts.google.com`` and ``accounts.google.com``.
    * azure_ad -- the configured tenant's,
      ``https://login.microsoftonline.com/{tenant}/v2.0``, with the tenant
      from the configuration's stored ``sso_url``
      (:func:`stored_entra_tenant`); none when it names no tenant.
    * microsoft (the ``common`` endpoint) -- none: it names no tenant.
    * okta -- the authorization server: ``sso_url`` for a custom one
      (``https://org.okta.com/oauth2/default``), the org URL for the org one
      (``sso_url`` ``https://org.okta.com/oauth2`` -> ``https://org.okta.com``).
    * onelogin -- ``https://{subdomain}.onelogin.com/oidc/2``, from the token
      endpoint's host.
    """
    if provider_key == "google":
        return {"https://accounts.google.com", "accounts.google.com"}
    if provider_key == "azure_ad":
        tenant = stored_entra_tenant(config.sso_url)
        return {entra_issuer(tenant)} if tenant else set()
    if provider_key == "okta":
        base = (config.sso_url or "").rstrip("/")
        if not base:
            return set()
        return {base[: -len("/oauth2")]} if base.endswith("/oauth2") else {base}
    if provider_key == "onelogin":
        host = urlparse(_OIDC_PROVIDERS["onelogin"]["token_endpoint"]).hostname
        return {f"https://{host}/oidc/2"} if host else set()
    return set()


#: Clock skew allowed on the ID token's ``exp``.
_ID_TOKEN_LEEWAY_SECONDS = 60

#: The providers whose ID token's signature is checked, against the keys
#: :func:`id_token_keys` fetches.
SIGNED_ID_TOKEN_PROVIDERS = frozenset({"azure_ad"})


def _id_token_refusal(config: Any, reason: str, cause: str = "") -> HTTPException:
    """The fixed 400 for an ID token that is not accepted, naming *reason*.

    *cause*, an exception's class name, goes to the log only.
    """
    # Logs a claim NAME ("nonce", "aud", ...), "keys" or "signature", and an
    # exception's class name: never the token, a key or a value.
    logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        "OIDC ID token refused for SSO config %s: %s%s",
        config.id,
        reason,
        f" ({cause})" if cause else "",
    )
    return SSORefusal(
        status.HTTP_400_BAD_REQUEST,
        f"OIDC ID token was not accepted ({reason})",
        SSO_FAILED,
    )


async def id_token_keys(
    config: SSOConfig, provider_key: str
) -> Optional[Dict[str, Any]]:
    """The keys this sign-in's ID token is checked against, or None.

    None, with no request, for a provider not in
    ``SIGNED_ID_TOKEN_PROVIDERS``. For ``azure_ad``: the configured tenant's
    key set, from ``ENTRA_KEYS_URL`` with the tenant of the stored
    ``sso_url`` (:func:`stored_entra_tenant`). One GET for each sign-in, with
    no credentials and no retry; nothing is kept for the next sign-in, and a
    redirect is not followed. ``ENTRA_KEYS_TIMEOUT_SECONDS`` bounds each
    phase of the request.

    Refused with a fixed 400 (``sso_failed``; the log names ``keys`` and the
    exception's class, nothing else) unless the answer is a 200 whose body is
    a JSON object with a non-empty ``keys`` list: a connection that fails or
    times out, any other status, a body that is not JSON, or JSON of another
    shape. A configuration that names no tenant is refused before any
    request, as at every other step of its sign-in.
    """
    if provider_key not in SIGNED_ID_TOKEN_PROVIDERS:
        return None
    tenant = stored_entra_tenant(config.sso_url)
    if tenant is None:
        logger.error(
            "Refusing a Microsoft Entra ID sign-in for SSO config %s: its "
            "sso_url is not one Entra tenant's; save the configuration again",
            config.id,
        )
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, ENTRA_CONFIG_DETAIL, SSO_FAILED)
    url = ENTRA_KEYS_URL.format(tenant=tenant)
    try:
        async with httpx.AsyncClient(
            timeout=ENTRA_KEYS_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise httpx.HTTPStatusError(
                "the key set did not answer 200",
                request=response.request,
                response=response,
            )
        keys = response.json()
        found = keys.get("keys") if isinstance(keys, dict) else None
        if not isinstance(found, list) or not found:
            raise ValueError("the answer is not a key set")
    except Exception as exc:
        raise _id_token_refusal(config, "keys", type(exc).__name__) from None
    return keys


def _check_signature(config: Any, id_token: str, keys: Any) -> None:
    """Refuse *id_token* unless the one key of *keys* its header names
    verifies its RS256 signature.

    The key is the entry of ``keys["keys"]`` whose ``kid`` is the header's,
    whose ``kty`` is ``RSA`` and whose ``use`` is ``sig`` or absent; an entry
    that is not a JSON object is skipped. No key, or more than one, is
    ``signature``, and so is any failure to verify with it.
    """
    entries = keys.get("keys") if isinstance(keys, dict) else None
    if not isinstance(entries, list):
        raise _id_token_refusal(config, "signature")
    try:
        header = jwt.get_unverified_header(id_token)
    except Exception:
        raise _id_token_refusal(config, "malformed") from None
    kid = header.get("kid")
    if not isinstance(kid, str):
        raise _id_token_refusal(config, "signature")
    matching = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("kid") == kid
        and entry.get("kty") == "RSA"
        and entry.get("use", "sig") == "sig"
    ]
    if len(matching) != 1:
        raise _id_token_refusal(config, "signature")
    try:
        jwt.PyJWS().decode(
            id_token, jwt.PyJWK(matching[0], algorithm="RS256"), algorithms=["RS256"]
        )
    except Exception:
        # Any failure, not only PyJWT's own: a key entry that carries private
        # members, for one, raises AttributeError.
        raise _id_token_refusal(config, "signature") from None


def verify_id_token(
    config: SSOConfig,
    provider_key: str,
    id_token: Optional[str],
    nonce: str,
    *,
    keys: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Check the ID token from this login's own token response (OIDC Core s.3.1.3.7).

    For a provider in ``SIGNED_ID_TOKEN_PROVIDERS`` (``azure_ad``) its RS256
    signature is checked first, with the key that *keys*
    (:func:`id_token_keys`) holds under the token's ``kid``
    (:func:`_check_signature`); without *keys* the token is refused
    (``signature``). For every other provider the signature is not checked:
    the token came straight from the token endpoint over https (step 6 allows
    TLS server validation instead). The claims are:
    ``iss`` (step 2, per provider -- :func:`expected_issuers`), ``aud`` holds
    this client and ``azp`` is this client when there are several (steps 3-5),
    ``exp`` (step 9), and ``nonce`` equals the one this browser's cookie
    carries (step 11). The nonce is what binds the token to this login where a
    provider ignores PKCE. For ``azure_ad`` the ``tid`` is also the
    configured tenant.

    Refuses with a fixed 400 naming only the check that failed.
    """

    def refuse(reason: str) -> HTTPException:
        return _id_token_refusal(config, reason)

    if not id_token or not isinstance(id_token, str):
        raise refuse("missing")
    if provider_key in SIGNED_ID_TOKEN_PROVIDERS:
        _check_signature(config, id_token, keys)
    try:
        # The claims, read here without the signature: a provider in
        # SIGNED_ID_TOKEN_PROVIDERS has had it checked above; every other
        # provider's token came straight from the token endpoint over https
        # (OIDC Core s.3.1.3.7 step 6). iss, aud, exp and nonce are checked
        # below. Never call this on a token from the browser.
        # fmt: off
        claims = jwt.decode(id_token, options={"verify_signature": False})  # nosemgrep: python.jwt.security.unverified-jwt-decode.unverified-jwt-decode
        # fmt: on
    except Exception:
        raise refuse("malformed") from None

    issuers = expected_issuers(config, provider_key, claims)
    iss = claims.get("iss")
    if not issuers or not isinstance(iss, str) or iss not in issuers:
        raise refuse("iss")
    # Entra names its tenant twice: in ``iss`` and in ``tid``. Both must be
    # the configured one.
    if provider_key == "azure_ad" and claims.get("tid") != stored_entra_tenant(
        config.sso_url
    ):
        raise refuse("tid")

    client_id = config.entity_id or ""
    aud = claims.get("aud")
    audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
    if not client_id or client_id not in audiences:
        raise refuse("aud")
    if len(audiences) > 1 and claims.get("azp") != client_id:
        raise refuse("azp")

    exp = claims.get("exp")
    # The decode above reads NaN, Infinity and 1e400 as floats that are not
    # finite, and NaN and +Infinity pass the comparison below. Only a float is
    # tested: an int is always finite, and math.isfinite raises OverflowError on
    # one too large for a float.
    if (
        not isinstance(exp, (int, float))
        or (isinstance(exp, float) and not math.isfinite(exp))
        or exp + _ID_TOKEN_LEEWAY_SECONDS < time.time()
    ):
        raise refuse("exp")

    token_nonce = claims.get("nonce")
    if (
        not isinstance(token_nonce, str)
        or not token_nonce.isascii()
        or not hmac.compare_digest(token_nonce.encode("utf-8"), nonce.encode("utf-8"))
    ):
        raise refuse("nonce")
    return claims


_OAUTH_ERROR_CODE = re.compile(r"[a-z_]{1,64}")


def _idp_error_code(exc: BaseException) -> Optional[str]:
    """The OAuth ``error`` code a provider sent, if any -- never its free text.

    A failed exchange or userinfo call carries text the caller must not see: the
    provider's ``error_description``, the token URL, connection errors naming
    internal hosts. Only the standard error code (``invalid_grant``, ...) is
    passed on, and only if it looks like one.
    """
    code = getattr(exc, "error", None)
    if code is None:
        response = getattr(exc, "response", None)
        try:
            code = response.json().get("error") if response is not None else None
        except Exception:
            code = None
    if isinstance(code, str) and _OAUTH_ERROR_CODE.fullmatch(code):
        return code
    return None


def _refusal(what: str, exc: BaseException) -> HTTPException:
    code = _idp_error_code(exc)
    logger.error("%s: %s%s", what, type(exc).__name__, f" ({code})" if code else "")
    return SSORefusal(
        status.HTTP_400_BAD_REQUEST,
        f"{what}" + (f" ({code})" if code else ""),
        SSO_FAILED,
    )


async def exchange_oidc_code(
    config: SSOConfig,
    code: str,
    redirect_uri: str,
    *,
    code_verifier: str,
    http_client: Any = None,
) -> Dict[str, Any]:
    """Exchange an OAuth2 authorization code for tokens.

    ``code_verifier`` is the PKCE verifier from the login's state cookie; it
    is sent on every branch, so a code intercepted on its way back to the
    callback cannot be redeemed without it.

    ``http_client`` is an optional injected HTTP client (e.g. an
    ``httpx.AsyncClient`` mock) used in tests.  When ``None`` and authlib is
    available a fresh ``AsyncOAuth2Client`` is used; otherwise falls back to
    a synchronous ``requests`` call.

    Returns the token response dict (access_token, id_token, …).

    Raises:
        HTTPException 400 on error.
    """
    provider_key = config.provider_type.value
    meta = _OIDC_PROVIDERS.get(provider_key)
    if not meta:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown OIDC provider '{provider_key}'",
            SSO_FAILED,
        )

    token_url = _provider_endpoint(config, meta, "token_endpoint")
    _refuse_unreadable_client_secret(config)

    token_params = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": config.entity_id or "",
        "client_secret": config.client_secret or "",
        "code_verifier": code_verifier,
    }

    try:
        if http_client is not None:
            # Injected mock client (used in tests)
            response = await http_client.post(token_url, data=token_params)
            if hasattr(response, "json"):
                return response.json()
            return response

        if _AUTHLIB_AVAILABLE and AsyncOAuth2Client is not None:
            async with AsyncOAuth2Client(
                client_id=config.entity_id or "",
                client_secret=config.client_secret or "",
            ) as client:
                token = await client.fetch_token(
                    token_url,
                    code=code,
                    redirect_uri=redirect_uri,
                    code_verifier=code_verifier,
                )
                return dict(token)

        # Fallback: synchronous requests (always available in stdlib-adjacent)
        import requests  # type: ignore

        # No redirects: a redirected POST would re-send the client secret to
        # wherever the redirect points.
        resp = requests.post(
            token_url, data=token_params, timeout=10, allow_redirects=False
        )
        if resp.is_redirect:
            raise requests.HTTPError("token endpoint redirected", response=resp)
        resp.raise_for_status()
        token_data = resp.json()
        if not isinstance(token_data, dict):
            raise ValueError("the token response is not a JSON object")
        return token_data

    except HTTPException:
        raise
    except Exception as exc:
        raise _refusal("OIDC token exchange failed", exc) from None


async def get_oidc_user_info(
    config: SSOConfig,
    access_token: str,
    http_client: Any = None,
) -> Dict[str, Any]:
    """Fetch user info from the OIDC provider using the given access token.

    Returns a normalized ``user_info`` dict with at minimum:
      - ``email``
      - ``name`` (optional)
      - ``groups`` (list, may be empty)
      - ``sub`` (provider-specific user identifier)

    Raises:
        HTTPException 400 on error.
    """
    provider_key = config.provider_type.value
    meta = _OIDC_PROVIDERS.get(provider_key)
    if not meta:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown OIDC provider '{provider_key}'",
            SSO_FAILED,
        )

    userinfo_url = _provider_endpoint(config, meta, "userinfo_endpoint")

    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        if http_client is not None:
            response = await http_client.get(userinfo_url, headers=headers)
            if hasattr(response, "json"):
                raw = response.json()
            else:
                raw = response
        elif _AUTHLIB_AVAILABLE and AsyncOAuth2Client is not None:
            async with AsyncOAuth2Client(
                token={"access_token": access_token}
            ) as client:
                resp = await client.get(userinfo_url)
                resp.raise_for_status()  # an error body is not user info
                raw = resp.json()
        else:
            import requests  # type: ignore

            resp = requests.get(
                userinfo_url, headers=headers, timeout=10, allow_redirects=False
            )
            if resp.is_redirect:
                raise requests.HTTPError("userinfo endpoint redirected", response=resp)
            resp.raise_for_status()
            raw = resp.json()

        return _normalize_userinfo(provider_key, raw)

    except HTTPException:
        raise
    except Exception as exc:
        raise _refusal("OIDC userinfo fetch failed", exc) from None


def _normalize_userinfo(provider_key: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize provider-specific user-info into a common dict."""
    # Extract email from various provider-specific fields
    email = raw.get("email") or ""
    if not email and isinstance(raw.get("emails"), list):
        emails_list = raw.get("emails", [])
        if emails_list and isinstance(emails_list[0], dict):
            email = emails_list[0].get("value", "")
        elif emails_list and isinstance(emails_list[0], str):
            email = emails_list[0]

    name = raw.get("name") or raw.get("login") or raw.get("displayName") or ""
    sub = str(raw.get("sub") or raw.get("id") or raw.get("login") or "")
    groups = raw.get("groups", []) or []

    return {
        "email": email,
        "name": name,
        "sub": sub,
        "groups": groups,
        "raw": raw,
    }


# ---------------------------------------------------------------------------
# User provisioning
# ---------------------------------------------------------------------------


#: Providers whose sign-in is refused until they are supported properly.
UNSUPPORTED_OIDC_PROVIDERS = frozenset({"microsoft", "onelogin"})

UNSUPPORTED_PROVIDER_DETAIL = "This single sign-on provider is not supported yet"
EMAIL_INVALID_DETAIL = "SSO assertion did not contain a valid email address"
EMAIL_DOMAIN_DETAIL = (
    "This account's email is not in the domain this single sign-on is configured for"
)
EMAIL_UNVERIFIED_DETAIL = (
    "The identity provider has not verified this account's email address"
)
IDENTITY_MISMATCH_DETAIL = (
    "The identity provider's user info does not match its ID token"
)
IDENTITY_TAKEN_DETAIL = (
    "This identity is already linked to another account; ask an administrator"
)
EMAIL_AMBIGUOUS_DETAIL = (
    "More than one account matches this email address; ask an administrator"
)
SUPERUSER_ACCOUNT_DETAIL = (
    "Single sign-on does not sign in superuser accounts; sign in with a password"
)
ENTRA_GUEST_DETAIL = (
    "Microsoft Entra ID signed in a guest of this tenant; only the tenant's "
    "own accounts can sign in"
)

#: The most each value a sign-in stores can hold, read from the columns (#662),
#: so a value is refused or shortened here instead of failing in the database.
EMAIL_MAX: int = User.__table__.c.email.type.length
NAME_MAX: int = min(
    User.__table__.c.first_name.type.length, User.__table__.c.last_name.type.length
)
EXTERNAL_ID_MAX: int = User.__table__.c.external_id.type.length

EMAIL_TOO_LONG_DETAIL = (
    f"This account's email address is longer than {EMAIL_MAX} characters, "
    "the most an account can hold. Ask an administrator."
)
IDENTITY_UNUSABLE_DETAIL = (
    "The identity provider's identifier for this account is longer than "
    f"{EXTERNAL_ID_MAX} characters or not valid text; ask an administrator"
)


def require_supported_provider(provider: str) -> None:
    """Refuse, with a fixed 400, a provider on the unsupported list."""
    if provider in UNSUPPORTED_OIDC_PROVIDERS:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, UNSUPPORTED_PROVIDER_DETAIL, SSO_FAILED
        )


def normalise_domain(value: Optional[str]) -> str:
    """``org_domain`` as compared: stripped, lower-cased, no leading ``@``."""
    return (value or "").strip().lstrip("@").lower()


def _sso_email(user_info: Dict[str, Any], config: SSOConfig) -> str:
    """The email a sign-in may use: well-formed, ASCII, in the config's domain.

    ASCII is checked before lower-casing: ``str.lower`` folds some non-ASCII
    characters into ASCII ones (U+212A KELVIN SIGN becomes ``k``), which would
    let an address that is not in the domain compare equal to one that is.
    """
    raw = user_info.get("email")
    email = raw.strip() if isinstance(raw, str) else ""
    if not email or not email.isascii():
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, EMAIL_INVALID_DETAIL, SSO_EMAIL)
    email = email.lower()
    local, _, domain = email.rpartition("@")
    if not local or not domain:
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, EMAIL_INVALID_DETAIL, SSO_EMAIL)
    expected = normalise_domain(config.org_domain)
    if not expected or domain != expected:
        raise SSORefusal(status.HTTP_403_FORBIDDEN, EMAIL_DOMAIN_DETAIL, SSO_DOMAIN)
    # psycopg2 refuses a NUL, and an address is never shortened: a shortened
    # one could be another person's (#662).
    if "\x00" in email:
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, EMAIL_INVALID_DETAIL, SSO_EMAIL)
    if len(email) > EMAIL_MAX:
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, EMAIL_TOO_LONG_DETAIL, SSO_EMAIL)
    return email


#: NUL and the lone surrogates U+D800-U+DFFF (``json.loads`` makes one from
#: ``"\\ud800"``): the characters the database cannot store. One character
#: class, so a search cannot backtrack.
_UNSTORABLE_CHARS = re.compile("[\x00\ud800-\udfff]")


def _display_name(value: Any) -> Optional[str]:
    """A name a provider sent, as a new account stores it: text only, without
    NUL or surrogates, stripped and cut to ``NAME_MAX`` characters; ``None``
    when nothing is left (#662)."""
    if not isinstance(value, str):
        return None
    return _UNSTORABLE_CHARS.sub("", value).strip()[:NAME_MAX].strip() or None


def _usable_external_id(value: Any) -> bool:
    """Text the ``external_id`` column can store and compare."""
    return (
        isinstance(value, str)
        and len(value) <= EXTERNAL_ID_MAX
        and not contains_unstorable_text(value)
    )


def _is_verified_claim(value: Any) -> bool:
    """``email_verified`` as providers send it: the JSON boolean, or the string.

    Google's own example ID token carries ``"true"``. Exactly ``True`` or
    ``"true"``; not ``1`` (which ``== True`` in Python), ``"True"`` or anything else.
    """
    return value is True or (isinstance(value, str) and value == "true")


async def verified_email(
    config: SSOConfig,
    provider_key: str,
    id_claims: Dict[str, Any],
    user_info: Dict[str, Any],
    access_token: str,
    http_client: Any = None,
) -> Dict[str, Any]:
    """The user info a sign-in may provision with: an email the provider verified.

    Returns ``user_info`` with ``email`` (and, for OpenID Connect providers,
    ``sub``) replaced by the values the provider vouches for:

    * okta -- the ID token's ``email``, with ``email_verified`` true.
    * google -- the ID token's ``email``, with ``email_verified`` true and
      ``hd`` (the Workspace domain) equal to the email's domain: Google is
      authoritative for an address only for its own Workspace domains.
    * github -- no ID token; ``GET /user/emails``: a verified address in the
      configuration's domain -- the primary one if it is one of them, otherwise
      the only one, otherwise refused.
    * azure_ad -- :func:`_entra_user_info`: the ID token's ``email``, only
      with ``xms_edov`` the JSON boolean ``true``; and the groups.
    * anything else -- refused (microsoft and onelogin are refused before
      this by :func:`require_supported_provider`).

    For OpenID Connect providers the user info's ``sub`` must equal the ID
    token's (OIDC Core s.5.3.2). ``email_verified`` must be the boolean
    ``true`` or the exact string ``"true"`` (:func:`_is_verified_claim`).
    """
    checked = dict(user_info)
    if provider_key == "azure_ad":
        return _entra_user_info(config, id_claims, checked)
    if provider_key in ("okta", "google"):
        if str(user_info.get("sub") or "") != str(id_claims.get("sub") or "") or not (
            id_claims.get("sub")
        ):
            raise SSORefusal(
                status.HTTP_400_BAD_REQUEST, IDENTITY_MISMATCH_DETAIL, SSO_ACCOUNT
            )
        if not _is_verified_claim(id_claims.get("email_verified")):
            raise SSORefusal(
                status.HTTP_403_FORBIDDEN, EMAIL_UNVERIFIED_DETAIL, SSO_UNVERIFIED
            )
        email = id_claims.get("email")
        if provider_key == "google":
            hd = id_claims.get("hd")
            domain = email.rpartition("@")[2].lower() if isinstance(email, str) else ""
            if not isinstance(hd, str) or hd.lower() != domain:
                raise SSORefusal(
                    status.HTTP_403_FORBIDDEN, EMAIL_DOMAIN_DETAIL, SSO_DOMAIN
                )
        checked["email"] = email
        checked["sub"] = str(id_claims["sub"])
        return checked
    if provider_key == "github":
        checked["email"] = await _github_verified_email(
            config, access_token, http_client
        )
        return checked
    raise SSORefusal(
        status.HTTP_400_BAD_REQUEST, UNSUPPORTED_PROVIDER_DETAIL, SSO_FAILED
    )


def _entra_user_info(
    config: SSOConfig, id_claims: Dict[str, Any], checked: Dict[str, Any]
) -> Dict[str, Any]:
    """The user info an ``azure_ad`` sign-in may provision with.

    In this order:

    * the user info's ``sub`` must equal the ID token's (``sso_account``);
    * an ``idp`` claim that is not the token's ``iss`` is a guest of the
      tenant, whose account lives elsewhere (``sso_account``);
    * the ID token must carry an ``email`` (``sso_email``);
    * ``xms_edov`` must be the JSON boolean ``true``: Entra's statement that
      the email's domain is one the tenant has verified. Absent, false, the
      string ``"true"`` or anything else is ``sso_unverified``.

    The groups are the ID token's ``groups`` (object IDs; strings only), in
    place of the user info's. A token with too many groups to carry names
    ``groups`` in ``_claim_names`` instead: that is logged, and the sign-in
    goes on with no groups, so an existing account keeps its role.
    """
    subject = id_claims.get("sub")
    if not subject or str(checked.get("sub") or "") != str(subject):
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, IDENTITY_MISMATCH_DETAIL, SSO_ACCOUNT
        )
    idp = id_claims.get("idp")
    if idp is not None and idp != id_claims.get("iss"):
        raise SSORefusal(status.HTTP_403_FORBIDDEN, ENTRA_GUEST_DETAIL, SSO_ACCOUNT)
    email = id_claims.get("email")
    if not isinstance(email, str) or not email.strip():
        raise SSORefusal(status.HTTP_400_BAD_REQUEST, EMAIL_INVALID_DETAIL, SSO_EMAIL)
    if id_claims.get("xms_edov") is not True:
        raise SSORefusal(
            status.HTTP_403_FORBIDDEN, EMAIL_UNVERIFIED_DETAIL, SSO_UNVERIFIED
        )

    groups = id_claims.get("groups")
    if groups is None:
        names = id_claims.get("_claim_names")
        if isinstance(names, dict) and "groups" in names:
            logger.warning(
                "Microsoft Entra ID sent no groups for a sign-in through SSO "
                "config %s: the account is in more groups than a token "
                "carries, so its role is left as it is",
                config.id,
            )
    checked["groups"] = (
        [group for group in groups if isinstance(group, str)]
        if isinstance(groups, list)
        else []
    )
    checked["email"] = email
    checked["sub"] = str(subject)
    return checked


_GITHUB_EMAILS_URL = "https://api.github.com/user/emails"


async def _github_verified_email(
    config: SSOConfig, access_token: str, http_client: Any = None
) -> str:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        if http_client is not None:
            response = await http_client.get(_GITHUB_EMAILS_URL, headers=headers)
            entries = response.json() if hasattr(response, "json") else response
        else:
            import requests  # type: ignore

            # A blocking client: in a worker thread, so the wait for GitHub
            # (up to the timeout) holds up only this request.
            resp = await run_in_threadpool(
                requests.get,
                _GITHUB_EMAILS_URL,
                headers=headers,
                timeout=10,
                allow_redirects=False,
            )
            if resp.is_redirect:
                raise requests.HTTPError("emails endpoint redirected", response=resp)
            resp.raise_for_status()
            entries = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise _refusal("OIDC userinfo fetch failed", exc) from None

    domain = normalise_domain(config.org_domain)
    candidates = [
        entry
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
        and entry.get("verified") is True
        and isinstance(entry.get("email"), str)
        and entry["email"].strip().rpartition("@")[2].lower() == domain
    ]
    primary = [entry for entry in candidates if entry.get("primary") is True]
    if primary:
        return primary[0]["email"]
    if len(candidates) == 1:
        return candidates[0]["email"]
    raise SSORefusal(status.HTTP_403_FORBIDDEN, EMAIL_UNVERIFIED_DETAIL, SSO_UNVERIFIED)


def provision_user(
    db: Session,
    user_info: Dict[str, Any],
    config: SSOConfig,
) -> User:
    """Find or create (JIT provision) a User from SSO user_info.

    - The email must be in the configuration's ``org_domain``, exactly (no
      subdomains): one configuration per domain.
    - Looks the user up by email, case-insensitively; more than one match is
      refused rather than guessed.
    - A superuser account is refused (``sso_account``), before anything about
      it is changed: superuser accounts sign in with a password. Each place
      that mints an SSO session or hand-off code gets its account from here,
      directly or through the hand-off code (``test_sso_sign_in_sites.py``).
    - An existing user's role changes only when one of their groups matches
      the configuration's ``role_mapping``. A sign-in with no matching group
      leaves the role as it is; to demote someone through SSO, map one of
      their groups to ``viewer``. ``is_superuser`` is never changed. A change
      writes one ``role_assign`` audit entry by ``system:sso-sync``.
    - A new user gets the mapped role, or ``viewer``, and one ``user_create``
      audit entry by the new account.

    Returns the existing or newly-created User object.
    """
    email = _sso_email(user_info, config)
    groups = user_info.get("groups", []) or []
    mapped = mapped_role(config, groups)

    matches = db.query(User).filter(func.lower(User.email) == email).limit(2).all()
    if len(matches) > 1:
        raise SSORefusal(status.HTTP_409_CONFLICT, EMAIL_AMBIGUOUS_DETAIL, SSO_ACCOUNT)
    if matches:
        existing_user = matches[0]
        if existing_user.is_superuser:
            logger.warning(
                "SSO sign-in refused for account %s: superuser accounts sign "
                "in with a password (SSO config %s)",
                existing_user.id,
                config.id,
            )
            raise SSORefusal(
                status.HTTP_403_FORBIDDEN, SUPERUSER_ACCOUNT_DETAIL, SSO_ACCOUNT
            )
        new_role = UserRole(mapped) if mapped is not None else None
        if new_role is not None and existing_user.role != new_role:
            # Recorded as ``role_assign`` by ``system:sso-sync``, with the
            # values read before the change. The entry rides in a savepoint:
            # if it cannot be written the role change still applies, one
            # ERROR is logged, and it is not retried (the next sign-in finds
            # the role already equal and writes nothing).
            before = role_value(existing_user)
            existing_user.role = new_role
            AuditService.record_in_savepoint(
                db,
                actor=SYSTEM_SSO_SYNC,
                action=ActionType.ROLE_ASSIGN,
                entity_type=EntityType.USER,
                entity_id=existing_user.id,
                entity_name=existing_user.username or str(existing_user.id),
                before=before,
                after=role_value(existing_user),
                reason="SSO groups changed",
            )
            db.commit()
            db.refresh(existing_user)
        return existing_user

    # JIT provisioning. The account is found by email only, never by the
    # provider's subject: a row created earlier under the same subject keeps
    # its own email, and a sign-in under another email is refused rather than
    # handed that row or crashing on the unique column (#122).
    external_id = user_info.get("sub") or user_info.get("name_id")
    # Checked before the lookup, which psycopg2 fails on a NUL or a surrogate.
    if external_id and not _usable_external_id(external_id):
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST, IDENTITY_UNUSABLE_DETAIL, SSO_ACCOUNT
        )
    if external_id and db.query(User).filter(User.external_id == external_id).first():
        raise SSORefusal(status.HTTP_409_CONFLICT, IDENTITY_TAKEN_DETAIL, SSO_ACCOUNT)
    role = UserRole(mapped) if mapped else UserRole.VIEWER

    # Derive a username from email local part + random suffix to avoid collisions
    local_part = email.split("@")[0].replace(".", "_").replace("+", "_")[:40]
    username = f"{local_part}_{uuid.uuid4().hex[:8]}"

    raw = user_info.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    name = user_info.get("name")
    name_parts = name.split() if isinstance(name, str) else []
    first_name = (
        _display_name(user_info.get("first_name"))
        or _display_name(raw.get("given_name"))
        or (_display_name(name_parts[0]) if name_parts else None)
    )
    last_name = (
        _display_name(user_info.get("last_name"))
        or _display_name(raw.get("family_name"))
        or (_display_name(" ".join(name_parts[1:])) if len(name_parts) > 1 else None)
    )

    new_user = User(
        username=username,
        email=email,
        hashed_password=None,  # No password for SSO users
        is_active=True,
        is_superuser=False,
        role=role,
        first_name=first_name,
        last_name=last_name,
        external_id=external_id,
    )
    db.add(new_user)
    # The new account's ``user_create`` entry rides in a savepoint: the
    # account is created even if the entry cannot be written.
    db.flush()
    AuditService.record_in_savepoint(
        db,
        actor=new_user,
        action=ActionType.USER_CREATE,
        entity_type=EntityType.USER,
        entity_id=new_user.id,
        entity_name=new_user.username or str(new_user.id),
        after=audit_identity(audit_snapshot(EntityType.USER, new_user)),
        reason="first SSO sign-in",
    )
    db.commit()
    db.refresh(new_user)
    return new_user


def mapped_role(config: SSOConfig, groups: List[str]) -> Optional[str]:
    """The role the first group with a mapping maps to, or ``None`` if none does."""
    mapping: Dict[str, str] = config.role_mapping or {}
    for group in groups or []:
        role = mapping.get(group)
        if role:
            return role.lower()
    return None


def map_role(config: SSOConfig, groups: List[str]) -> str:
    """Map a list of IdP group names to a platform role string.

    The ``role_mapping`` JSONB on ``SSOConfig`` maps group names to role strings,
    e.g. ``{"admins": "admin", "devs": "developer"}``.

    Priority: first matching group wins.  Falls back to ``"viewer"`` when no
    group matches (or mapping is empty / absent). This is the role for a NEW
    account; an existing account keeps its role unless a group matches
    (:func:`provision_user`).
    """
    return mapped_role(config, groups) or "viewer"


# ---------------------------------------------------------------------------
# The OIDC login's state (#66)
# ---------------------------------------------------------------------------
#
# The login route used to mint a random state and remember it in a
# process-local dictionary. That state was bound to no browser -- any
# callback carrying any unredeemed state was accepted, so an attacker could
# complete a login with their own code in a victim's browser -- it did not
# survive more than one API task, and the route that filled the dictionary is
# unauthenticated.
#
# Now the server holds nothing. The login route sets a signed, short-lived
# cookie in the browser that started the login; the callback accepts only a
# `state` that matches the one inside that cookie. The cookie also carries the
# PKCE verifier, so a code intercepted on its way back is useless without it,
# and names the SSO configuration the login was started for.

#: `__Host-`: the browser accepts it only with `Secure`, `Path=/` and no
#: `Domain`, so no other host -- a sibling subdomain included -- can set or
#: overwrite it.
OIDC_STATE_COOKIE = "__Host-experimently_oidc"

#: How long a started login stays redeemable.
OIDC_STATE_TTL_SECONDS = 600

#: The cookie outlives the login it carries by five minutes, so a callback
#: that arrives late still brings it -- and is told `sso_expired`, from the
#: cookie's own `exp`, rather than finding no cookie at all.
OIDC_STATE_COOKIE_MAX_AGE = OIDC_STATE_TTL_SECONDS + 300

#: Clock skew allowed on the cookie's `exp` and `iat`.
_STATE_LEEWAY_SECONDS = 30

_STATE_REQUIRED_CLAIMS = ["aud", "iat", "exp", "st", "cv", "nn", "cfg", "prv"]

_STATE_AUDIENCE = "experimently:oidc-state"


def _state_key() -> bytes:
    """The cookie's signing key: derived from SECRET_KEY, used for nothing else.

    A token signed with this key can never pass for an access token, and an
    access token can never pass for one of these, even though both are HS256
    under the same secret.
    """
    return hmac.new(
        core_settings.SECRET_KEY.encode("utf-8"),
        b"experimently:oidc-state:v1",
        hashlib.sha256,
    ).digest()


def pkce_challenge(verifier: str) -> str:
    """The S256 code challenge for *verifier* (RFC 7636 s.4.2)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class OIDCLoginStart:
    """What the login route needs: the URL's `state` and the cookie to set."""

    state: str
    code_verifier: str
    nonce: str
    cookie_value: str


@dataclass(frozen=True)
class OIDCLoginState:
    """What the callback gets back from a cookie that verified."""

    config_id: uuid.UUID
    provider: str
    code_verifier: str
    nonce: str


def start_oidc_login(
    config: SSOConfig,
    provider: str,
    *,
    return_to: Optional[str] = None,
    handoff: Optional[str] = None,
) -> OIDCLoginStart:
    """Mint the state, the PKCE verifier and the signed cookie that holds both.

    A login started from the dashboard also carries ``rt`` (the dashboard
    origin to return to -- an entry of ``dashboard_origins``, never a value
    rebuilt from the request) and ``hh`` (the hand-off hash the code minted at
    the callback is bound to). ``rt`` is what puts the callback in redirect
    mode.
    """
    state = secrets.token_urlsafe(32)
    # 64 random bytes -> 86 characters, inside RFC 7636's 43..128.
    verifier = secrets.token_urlsafe(64)
    nonce = secrets.token_urlsafe(32)
    now = int(time.time())
    claims = {
        "aud": _STATE_AUDIENCE,
        "iat": now,
        "exp": now + OIDC_STATE_TTL_SECONDS,
        "st": state,
        "cv": verifier,
        "nn": nonce,
        "cfg": str(config.id),
        "prv": provider,
    }
    if return_to is not None:
        claims["rt"] = return_to
    if handoff is not None:
        claims["hh"] = handoff
    cookie = jwt.encode(claims, _state_key(), algorithm="HS256")
    return OIDCLoginStart(
        state=state, code_verifier=verifier, nonce=nonce, cookie_value=cookie
    )


def _state_refusal(detail: str, sso_error: str = SSO_STATE) -> SSORefusal:
    return SSORefusal(status.HTTP_400_BAD_REQUEST, detail, sso_error)


def redeem_oidc_state(
    cookie_value: Optional[str], url_state: Optional[str]
) -> OIDCLoginState:
    """Accept a callback only from the browser that started this login.

    Refuses, with a fixed 400: no cookie; a cookie that does not verify, has
    expired or is not one of ours; and a URL `state` that is absent or is not
    the one in the cookie. Single use is the identity provider's side of it:
    an authorization code is redeemable once, and the callback expires the
    cookie whatever the outcome.
    """
    if not cookie_value:
        raise _state_refusal(
            "OIDC sign-in was not started in this browser, or its cookie was not sent"
        )
    try:
        claims = jwt.decode(
            cookie_value,
            _state_key(),
            algorithms=["HS256"],
            audience=_STATE_AUDIENCE,
            leeway=_STATE_LEEWAY_SECONDS,
            options={"require": _STATE_REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError:
        raise _state_refusal(
            "OIDC sign-in expired; start it again", SSO_EXPIRED
        ) from None
    except jwt.PyJWTError:
        raise _state_refusal("OIDC sign-in state is not valid") from None

    expected = str(claims["st"]).encode("utf-8")
    if not url_state or not hmac.compare_digest(url_state.encode("utf-8"), expected):
        raise _state_refusal("OIDC state does not match this browser's sign-in")
    try:
        config_id = uuid.UUID(str(claims["cfg"]))
    except ValueError:
        raise _state_refusal("OIDC sign-in state is not valid") from None
    return OIDCLoginState(
        config_id=config_id,
        provider=str(claims["prv"]),
        code_verifier=str(claims["cv"]),
        nonce=str(claims["nn"]),
    )


def peek_oidc_state(cookie_value: Optional[str]) -> Optional[Dict[str, Any]]:
    """The claims of a state cookie that is ours, expired or not; else None.

    Signature, audience and the required claims are checked; ``exp`` is not.
    Used only to learn where a dashboard sign-in returns to (``rt``), so that
    an expired one can still be sent back there as ``sso_expired``. Nothing is
    redeemed on the strength of this: the callback still relies on
    :func:`redeem_oidc_state`, which checks ``exp``.
    """
    if not cookie_value:
        return None
    try:
        return jwt.decode(
            cookie_value,
            _state_key(),
            algorithms=["HS256"],
            audience=_STATE_AUDIENCE,
            leeway=_STATE_LEEWAY_SECONDS,
            options={"require": _STATE_REQUIRED_CLAIMS, "verify_exp": False},
        )
    except jwt.PyJWTError:
        return None


# ---------------------------------------------------------------------------
# The dashboard hand-off (C2b)
# ---------------------------------------------------------------------------
#
# A dashboard sign-in does not put the access token in a URL. The callback
# redirects to `{dashboard}/sso/complete#code=<hand-off code>`: a 60-second
# JWT naming the user and `hh`, the SHA-256 of a 32-byte secret the dashboard
# generated and kept in this tab's sessionStorage. The dashboard then POSTs
# `{code, secret}` to `/exchange` for the token. A code read out of browser
# history is dead after 60 s and useless without the secret, which leaves the
# browser only in that POST body. It is not single-use within its 60 s (the
# server keeps no state); the secret binding is what stops replay by anyone
# who can read history.

HANDOFF_TTL_SECONDS = 60
_HANDOFF_AUDIENCE = "experimently:sso-handoff"
#: `secret` and `hh`: unpadded base64url of 32 bytes.
_B64URL_32_BYTES = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_HANDOFF_CODE_LENGTH = 2048

HANDOFF_REFUSED_DETAIL = "This sign-in could not be completed; start it again"


def _handoff_key() -> bytes:
    """The hand-off code's signing key: derived from SECRET_KEY, used for nothing else."""
    return hmac.new(
        core_settings.SECRET_KEY.encode("utf-8"),
        b"experimently:sso-handoff:v1",
        hashlib.sha256,
    ).digest()


def is_handoff_value(value: Any) -> bool:
    """True for exactly 43 base64url characters: the shape of `secret` and `hh`."""
    return isinstance(value, str) and bool(_B64URL_32_BYTES.fullmatch(value))


def handoff_hash(secret: str) -> str:
    """``hh`` for *secret*: unpadded base64url(SHA-256(the 32 decoded bytes)).

    The bytes, not the base64 text, are hashed; the dashboard computes the
    same value with Web Crypto.
    """
    if not is_handoff_value(secret):
        raise ValueError("secret must be 43 base64url characters")
    raw = base64.urlsafe_b64decode(secret + "=")
    digest = hashlib.sha256(raw).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def issue_handoff_code(user_id: uuid.UUID, hh: str) -> str:
    """The code the callback puts in the dashboard's URL fragment."""
    now = int(time.time())
    claims = {
        "aud": _HANDOFF_AUDIENCE,
        "iat": now,
        "exp": now + HANDOFF_TTL_SECONDS,
        "sub": str(user_id),
        "hh": hh,
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(claims, _handoff_key(), algorithm="HS256")


def redeem_handoff_code(code: Any, secret: Any) -> uuid.UUID:
    """The user id a hand-off code names, if *secret* is the one it is bound to.

    Refuses with a fixed 400: a code that is not a string of at most 2048
    characters; a secret that is not 43 base64url characters; a code whose
    signature, audience or ``exp`` (no leeway) does not verify; and a secret
    whose hash is not the code's ``hh`` (compared in constant time, as bytes).
    """
    refused = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=HANDOFF_REFUSED_DETAIL
    )
    # ASCII first: a JSON body can carry a lone surrogate ("\ud800"), and
    # PyJWT's utf-8 encode of it raises UnicodeEncodeError, not PyJWTError.
    if (
        not isinstance(code, str)
        or not code
        or len(code) > MAX_HANDOFF_CODE_LENGTH
        or not code.isascii()
    ):
        raise refused
    if not is_handoff_value(secret):
        raise refused
    try:
        claims = jwt.decode(
            code,
            _handoff_key(),
            algorithms=["HS256"],
            audience=_HANDOFF_AUDIENCE,
            leeway=0,
            options={"require": ["aud", "exp", "sub", "hh", "jti"]},
        )
    except jwt.PyJWTError:
        raise refused from None
    expected = claims.get("hh")
    if not isinstance(expected, str) or not hmac.compare_digest(
        handoff_hash(secret).encode("ascii"), expected.encode("utf-8")
    ):
        raise refused
    try:
        return uuid.UUID(str(claims["sub"]))
    except ValueError:
        raise refused from None


def build_oidc_authorization_url(
    config: SSOConfig,
    provider_key: str,
    redirect_uri: str,
    state: str,
    code_verifier: str,
    nonce: Optional[str] = None,
) -> str:
    """Build the authorization URL to redirect the user to the OIDC provider.

    Always with a PKCE S256 challenge (RFC 9700 s.2.1.1). A provider that does
    not support PKCE ignores the parameters.
    """
    meta = _OIDC_PROVIDERS.get(provider_key)
    if not meta:
        raise SSORefusal(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown OIDC provider '{provider_key}'",
            SSO_FAILED,
        )

    auth_url = _provider_endpoint(config, meta, "authorization_endpoint")

    params = {
        "client_id": config.entity_id or "",
        "response_type": "code",
        "scope": meta.get("scope", "openid email profile"),
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": pkce_challenge(code_verifier),
        "code_challenge_method": "S256",
    }
    if nonce and uses_id_token(provider_key):
        params["nonce"] = nonce
    return f"{auth_url}?{urlencode(params)}"
