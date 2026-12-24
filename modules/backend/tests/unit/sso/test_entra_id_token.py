"""Microsoft Entra ID (``azure_ad``) over OIDC: one tenant per configuration.

What this pins, without a database and without the network:

* the ID token is accepted only when it is signed (RS256) with the key the
  tenant's key set holds under its ``kid``: another key, ``alg`` ``none``, a
  key in the token's own header, no ``kid``, an unknown ``kid`` and no key
  set are refused (``signature``); a key set that cannot be used never
  raises anything but the refusal; ``azure_ad`` is the only provider whose
  signature is checked;
* the key set is fetched from the configured tenant's keys URL, a literal of
  its own, once for each call, with no redirect followed and the module's
  timeout; anything but a 200 with a non-empty ``keys`` list is refused
  (``keys``); every other provider fetches nothing;
* the ID token's ``iss`` and ``tid`` are the configured tenant's, at
  ``verify_id_token``: a token from another tenant, the personal-account
  tenant included, is refused; ``microsoft`` (``common``) accepts no issuer;
* the endpoints are Microsoft's, built from the configured tenant and module
  constants that are string literals; the issuer and the save-time pattern
  have their own literals, and the keys URL its own constant, so moving the
  sign-in address to a local provider leaves all three as they are in
  production; no test changes the provider table, and only the files listed
  here replace ``verify_id_token``, ``id_token_keys`` or ``ENTRA_KEYS_URL``;
* a configuration is saved only as one tenant's (a GUID client ID, the
  tenant's issuer as ``sso_url``, a client secret), in every environment;
  one saved earlier that is not is refused at sign-in;
* the email is taken only when ``xms_edov`` is the JSON boolean ``true``;
  a guest and a ``sub`` that differs from the user info's are refused; the
  groups are the ID token's object IDs, and a group overage is logged and
  leaves the role as it is.
"""

from __future__ import annotations

import ast
import json
import logging
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from backend.app.core.config import settings as core_settings
from modules.backend.app.models.sso_config import SSOConfig, SSOProviderType
from modules.backend.app.services import sso_service

REPO = Path(__file__).resolve().parents[5]
SERVICE = Path(sso_service.__file__)

#: Microsoft's tenant for personal accounts: public, the same everywhere.
CONSUMER_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
#: Microsoft's other tenant ID for personal accounts: public too.
MSA_TENANT = "f8cdef31-a31e-4b4a-93e4-5f571e91255a"


def _guid() -> str:
    return str(uuid.uuid4())


def _issuer(tenant: str) -> str:
    return f"https://login.microsoftonline.com/{tenant}/v2.0"


def _config(tenant: str, client_id: str, **values: Any) -> SimpleNamespace:
    """An ``azure_ad`` configuration as a sign-in reads it."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        org_domain=values.pop("org_domain", "acme.example"),
        provider_type=SSOProviderType.AZURE_AD,
        entity_id=client_id,
        sso_url=values.pop("sso_url", _issuer(tenant)),
        client_secret=values.pop("client_secret", "value-for-the-test"),
        role_mapping=values.pop("role_mapping", {}),
        is_active=True,
    )


def _rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: rsa.RSAPrivateKey, kid: str) -> Dict[str, Any]:
    """*key*'s public half as a key set entry, under *kid*."""
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**public, "kid": kid, "use": "sig"}


#: The tenant's signing key, and its key set as Microsoft publishes one.
TENANT_KEY = _rsa_key()
TENANT_KID = "tenant-kid"
KEYS: Dict[str, Any] = {"keys": [_jwk(TENANT_KEY, TENANT_KID)]}
#: A key the tenant's key set does not hold.
FOREIGN_KEY = _rsa_key()


def _token(
    claims: Dict[str, Any],
    key: Any = TENANT_KEY,
    headers: Optional[Dict[str, Any]] = None,
) -> str:
    """An ID token as the token endpoint returns it: RS256, signed with *key*
    (the tenant's) under ``kid`` ``tenant-kid`` unless *headers* says else."""
    return jwt.encode(
        claims,
        key,
        algorithm="RS256",
        headers={"kid": TENANT_KID, **(headers or {})},
    )


def _unsigned(claims: Dict[str, Any], header: Dict[str, Any]) -> str:
    """A JWT with *header* as it is and no signature."""

    def part(value: Dict[str, Any]) -> str:
        return jwt.utils.base64url_encode(json.dumps(value).encode()).decode()

    return f"{part(header)}.{part(claims)}."


def _claims(tenant: str, client_id: str, **overrides: Any) -> Dict[str, Any]:
    claims: Dict[str, Any] = {
        "iss": _issuer(tenant),
        "tid": tenant,
        "aud": client_id,
        "exp": int(time.time()) + 300,
        "nonce": "n-1",
        "sub": "pairwise-subject",
        "oid": _guid(),
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


@pytest.fixture
def tenant() -> str:
    return _guid()


@pytest.fixture
def client_id() -> str:
    return _guid()


# ---------------------------------------------------------------------------
# The tenant: the ID token's iss and tid are the configured tenant's
# ---------------------------------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("which", ["another", "consumers"])
def test_an_entra_token_from_another_tenant_is_refused(tenant, client_id, which):
    """A token whose ``iss`` and ``tid`` name a tenant other than the one the
    configuration's ``sso_url`` names is refused, whichever tenant it is."""
    other = _guid() if which == "another" else CONSUMER_TENANT
    config = _config(tenant, client_id)
    token = _token(_claims(other, client_id))
    with pytest.raises(HTTPException) as refused:
        sso_service.verify_id_token(config, "azure_ad", token, "n-1", keys=KEYS)
    assert refused.value.status_code == 400
    assert refused.value.detail == "OIDC ID token was not accepted (iss)"
    assert getattr(refused.value, "sso_error", None) == "sso_failed"


def test_a_token_from_the_configured_tenant_is_accepted(tenant, client_id):
    config = _config(tenant, client_id)
    claims = sso_service.verify_id_token(
        config, "azure_ad", _token(_claims(tenant, client_id)), "n-1", keys=KEYS
    )
    assert (claims["iss"], claims["tid"]) == (_issuer(tenant), tenant)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        # The tenant's issuer, and another tenant's tid.
        ("tid", "tid"),
        ("no-tid", "tid"),
        # The tenant's own tid, under its other issuer form.
        ("v1-issuer", "iss"),
        ("no-iss", "iss"),
        ("aud", "aud"),
        ("nonce", "nonce"),
        ("exp", "exp"),
    ],
)
def test_each_claim_must_be_the_configured_tenants_and_clients(
    tenant, client_id, change, reason
):
    overrides = {
        "tid": {"tid": _guid()},
        "no-tid": {"tid": None},
        "v1-issuer": {"iss": f"https://sts.windows.net/{tenant}/"},
        "no-iss": {"iss": None},
        "aud": {"aud": _guid()},
        "nonce": {"nonce": "another-logins"},
        "exp": {"exp": int(time.time()) - 3600},
    }[change]
    config = _config(tenant, client_id)
    with pytest.raises(HTTPException) as refused:
        sso_service.verify_id_token(
            config,
            "azure_ad",
            _token(_claims(tenant, client_id, **overrides)),
            "n-1",
            keys=KEYS,
        )
    assert refused.value.detail == f"OIDC ID token was not accepted ({reason})"


@pytest.mark.parametrize("which", ["configured", "another", "consumers", "none"])
def test_the_issuer_comes_from_the_configuration_never_the_token(
    tenant, client_id, which
):
    tid = {
        "configured": tenant,
        "another": _guid(),
        "consumers": CONSUMER_TENANT,
        "none": None,
    }[which]
    config = _config(tenant, client_id)
    assert sso_service.expected_issuers(config, "azure_ad", {"tid": tid}) == {
        f"https://login.microsoftonline.com/{tenant}/v2.0"
    }


@pytest.mark.parametrize("tid", ["configured", CONSUMER_TENANT, None])
def test_microsoft_common_accepts_no_token(tenant, client_id, tid):
    """``microsoft`` stays refused, and names no tenant: no issuer at all."""
    tid = tenant if tid == "configured" else tid
    config = SimpleNamespace(
        id=uuid.uuid4(),
        provider_type=SSOProviderType.MICROSOFT,
        entity_id=client_id,
        sso_url=_issuer(tenant),
    )
    assert sso_service.expected_issuers(config, "microsoft", {"tid": tid}) == set()
    with pytest.raises(HTTPException) as refused:
        sso_service.verify_id_token(
            config, "microsoft", _token(_claims(tenant, client_id, tid=tid)), "n-1"
        )
    assert refused.value.detail == "OIDC ID token was not accepted (iss)"


# ---------------------------------------------------------------------------
# The signature: a key from the tenant's key set, under the token's kid
# ---------------------------------------------------------------------------


def _verify(tenant: str, client_id: str, token: str, keys: Any = KEYS) -> Dict:
    return sso_service.verify_id_token(
        _config(tenant, client_id), "azure_ad", token, "n-1", keys=keys
    )


def _refused_reason(tenant: str, client_id: str, token: str, keys: Any = KEYS) -> str:
    """The reason ``verify_id_token`` names in its refusal of *token*."""
    with pytest.raises(HTTPException) as refused:
        _verify(tenant, client_id, token, keys)
    assert refused.value.status_code == 400
    assert refused.value.sso_error == "sso_failed"
    detail = refused.value.detail
    prefix = "OIDC ID token was not accepted ("
    assert detail.startswith(prefix) and detail.endswith(")"), detail
    return detail[len(prefix) : -1]


def test_a_token_signed_by_a_key_outside_the_set_is_refused(tenant, client_id):
    """One claims dict and one header, signed twice: with the tenant's key it
    is accepted, with another key under the same ``kid`` it is refused, and
    the refusal names the signature."""
    claims = _claims(tenant, client_id)
    assert _verify(tenant, client_id, _token(claims))["tid"] == tenant
    other = _token(claims, key=FOREIGN_KEY)
    assert jwt.get_unverified_header(other) == jwt.get_unverified_header(_token(claims))
    assert _refused_reason(tenant, client_id, other) == "signature"


def test_a_token_with_alg_none_is_refused(tenant, client_id):
    token = _unsigned(
        _claims(tenant, client_id), {"alg": "none", "typ": "JWT", "kid": TENANT_KID}
    )
    assert _refused_reason(tenant, client_id, token) == "signature"


@pytest.mark.parametrize("keys", [None, {}, {"keys": {}}, [], "keys"])
def test_without_a_key_set_nothing_is_accepted(tenant, client_id, keys):
    """No key set, or one of another shape: refused, however good the token."""
    token = _token(_claims(tenant, client_id))
    assert _refused_reason(tenant, client_id, token, keys) == "signature"


def test_a_key_in_the_tokens_own_header_is_not_used(tenant, client_id):
    """A token that carries its own key (``jwk``), signed with that key, under
    the tenant key's ``kid``: refused."""
    token = _token(
        _claims(tenant, client_id),
        key=FOREIGN_KEY,
        headers={"jwk": _jwk(FOREIGN_KEY, TENANT_KID)},
    )
    assert _refused_reason(tenant, client_id, token) == "signature"


@pytest.mark.parametrize(
    "headers",
    [{"kid": None}, {"kid": "a-kid-the-set-lacks"}],
    ids=["no kid", "an unknown kid"],
)
def test_a_kid_that_names_no_key_of_the_set_is_refused(tenant, client_id, headers):
    claims = _claims(tenant, client_id)
    if headers["kid"] is None:
        token = jwt.encode(claims, TENANT_KEY, algorithm="RS256")
        assert "kid" not in jwt.get_unverified_header(token)
    else:
        token = _token(claims, headers=headers)
    assert _refused_reason(tenant, client_id, token) == "signature"


#: Key sets that hold the tenant's key, but not as the one usable key under
#: its kid: each is refused.
UNUSABLE_SETS: Dict[str, Callable[[Dict[str, Any]], List[Any]]] = {
    "the kid twice": lambda key: [key, key],
    "an encryption key": lambda key: [{**key, "use": "enc"}],
    "another key type": lambda key: [{**key, "kty": "EC"}],
    "no modulus": lambda key: [{k: v for k, v in key.items() if k != "n"}],
    "entries that are not objects": lambda key: ["key", 7, None, [key]],
    "a key with its private members": lambda key: [
        {
            **jwt.algorithms.RSAAlgorithm.to_jwk(FOREIGN_KEY, as_dict=True),
            "kid": key["kid"],
            "use": "sig",
        }
    ],
}


@pytest.mark.parametrize("which", sorted(UNUSABLE_SETS))
def test_a_key_set_with_no_one_usable_key_is_refused_never_raises(
    tenant, client_id, which
):
    """Each refusal is the 400 naming the signature: no entry of a key set
    makes ``verify_id_token`` raise anything else."""
    keys = {"keys": UNUSABLE_SETS[which](KEYS["keys"][0])}
    token = _token(_claims(tenant, client_id))
    assert _refused_reason(tenant, client_id, token, keys) == "signature"


def test_entries_that_are_not_objects_are_skipped(tenant, client_id):
    keys = {"keys": ["key", 7, None, [], *KEYS["keys"]]}
    claims = _verify(tenant, client_id, _token(_claims(tenant, client_id)), keys)
    assert claims["tid"] == tenant


def test_the_signature_is_checked_only_for_azure_ad():
    """The providers that refuse an ID token for its signature are exactly
    ``azure_ad``: each provider is given a token whose signature nothing
    could verify, and no key set."""
    token = _unsigned({"sub": "x"}, {"alg": "none", "typ": "JWT", "kid": "k"})
    refused_for_the_signature = set()
    for provider in sso_service._OIDC_PROVIDERS:
        config = SimpleNamespace(
            id=uuid.uuid4(),
            provider_type=SSOProviderType(provider),
            entity_id="client",
            sso_url=_issuer(_guid()),
        )
        try:
            sso_service.verify_id_token(config, provider, token, "n-1")
        except HTTPException as exc:
            if exc.detail == "OIDC ID token was not accepted (signature)":
                refused_for_the_signature.add(provider)
    assert refused_for_the_signature == {"azure_ad"}


# ---------------------------------------------------------------------------
# The key set: fetched from the tenant's keys URL, once for each call
# ---------------------------------------------------------------------------


#: httpx's own client class, before any test replaces it.
_ASYNC_CLIENT = httpx.AsyncClient


class _KeySet:
    """``httpx.AsyncClient`` as ``id_token_keys`` builds it, answered in
    process (``httpx.MockTransport``): each client's arguments and each
    request's URL are recorded."""

    def __init__(self, monkeypatch, answer: Callable[[httpx.Request], Any]):
        self.clients: List[Dict[str, Any]] = []
        self.urls: List[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.urls.append(str(request.url))
            return answer(request)

        def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            self.clients.append(kwargs)
            return _ASYNC_CLIENT(
                *args, transport=httpx.MockTransport(handler), **kwargs
            )

        monkeypatch.setattr(sso_service.httpx, "AsyncClient", client)


def _answers_keys(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=KEYS)


def _keys_url(tenant: str) -> str:
    return f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"


async def test_the_key_set_is_the_configured_tenants_fetched_once(
    tenant, client_id, monkeypatch
):
    """Unpatched: one GET to the keys URL, a literal of its own with the
    stored tenant; no redirect followed; the module's timeout."""
    fetched = _KeySet(monkeypatch, _answers_keys)
    keys = await sso_service.id_token_keys(_config(tenant, client_id), "azure_ad")
    assert keys == KEYS
    assert fetched.urls == [_keys_url(tenant)]
    assert fetched.clients == [
        {"timeout": sso_service.ENTRA_KEYS_TIMEOUT_SECONDS, "follow_redirects": False}
    ]
    assert sso_service.ENTRA_KEYS_TIMEOUT_SECONDS == 10


async def test_moving_the_authority_does_not_move_the_keys_url(
    tenant, client_id, monkeypatch
):
    """With the sign-in address moved, the key set is still fetched from the
    keys URL's own literal: the URL actually requested."""
    monkeypatch.setattr(sso_service, "ENTRA_AUTHORITY", "http://127.0.0.1:9")
    monkeypatch.setattr(
        sso_service, "ENTRA_USERINFO_URL", "http://127.0.0.1:9/oidc/userinfo"
    )
    fetched = _KeySet(monkeypatch, _answers_keys)
    await sso_service.id_token_keys(_config(tenant, client_id), "azure_ad")
    assert fetched.urls == [_keys_url(tenant)]


async def test_each_call_fetches_the_key_set_again(tenant, client_id, monkeypatch):
    fetched = _KeySet(monkeypatch, _answers_keys)
    config = _config(tenant, client_id)
    for _ in range(3):
        await sso_service.id_token_keys(config, "azure_ad")
    assert fetched.urls == [_keys_url(tenant)] * 3


def _refuse_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def _time_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


#: Each answer of the keys URL that is not a key set: refused (``keys``).
NOT_A_KEY_SET: Dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "a 500": lambda r: httpx.Response(500, json={"error": "server_error"}),
    "a 404": lambda r: httpx.Response(404, json=KEYS),
    "a 204": lambda r: httpx.Response(204),
    "a 302 to a key set": lambda r: httpx.Response(
        302, headers={"Location": "https://keys.example/keys"}
    ),
    "HTML": lambda r: httpx.Response(200, text="<html>sign in</html>"),
    "not JSON in a JSON type": lambda r: httpx.Response(
        200, headers={"Content-Type": "application/json"}, content=b"{"
    ),
    "a list": lambda r: httpx.Response(200, json=KEYS["keys"]),
    "an empty list": lambda r: httpx.Response(200, json={"keys": []}),
    "keys that are an object": lambda r: httpx.Response(200, json={"keys": {}}),
    "no keys": lambda r: httpx.Response(200, json={"jwks_uri": "x"}),
    "a refused connection": _refuse_connection,
    "a timeout": _time_out,
}


@pytest.mark.parametrize("answer", sorted(NOT_A_KEY_SET))
async def test_a_keys_url_that_answers_no_key_set_is_refused(
    tenant, client_id, monkeypatch, caplog, answer
):
    """The fixed 400 (``sso_failed``) naming ``keys``; the log names ``keys``
    and the exception's class, and nothing from the answer."""
    config = _config(tenant, client_id)
    fetched = _KeySet(monkeypatch, NOT_A_KEY_SET[answer])
    with caplog.at_level(logging.WARNING, logger=sso_service.logger.name):
        with pytest.raises(HTTPException) as refused:
            await sso_service.id_token_keys(config, "azure_ad")
    assert refused.value.status_code == 400
    assert refused.value.detail == "OIDC ID token was not accepted (keys)"
    assert refused.value.sso_error == "sso_failed"
    assert fetched.urls == [_keys_url(tenant)]
    (line,) = [
        r.getMessage() for r in caplog.records if r.name == sso_service.logger.name
    ]
    assert line.startswith(f"OIDC ID token refused for SSO config {config.id}: keys (")
    for value in ("keys.example", "sign in", "server_error", tenant):
        assert value not in line


@pytest.mark.parametrize("provider", ["google", "okta", "github", "microsoft"])
async def test_other_providers_fetch_no_key_set(
    tenant, client_id, monkeypatch, provider
):
    fetched = _KeySet(monkeypatch, _answers_keys)
    config = _config(tenant, client_id)
    assert await sso_service.id_token_keys(config, provider) is None
    assert (fetched.clients, fetched.urls) == ([], [])


@pytest.mark.parametrize(
    "sso_url",
    ["https://login.microsoftonline.com/common/v2.0", None, "{issuer}/"],
)
async def test_a_configuration_naming_no_tenant_fetches_no_key_set(
    tenant, client_id, monkeypatch, sso_url
):
    fetched = _KeySet(monkeypatch, _answers_keys)
    if sso_url:
        sso_url = sso_url.format(issuer=_issuer(tenant))
    config = _config(tenant, client_id, sso_url=sso_url)
    with pytest.raises(HTTPException) as refused:
        await sso_service.id_token_keys(config, "azure_ad")
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    assert (fetched.clients, fetched.urls) == ([], [])


# ---------------------------------------------------------------------------
# The endpoints: Microsoft's, from the tenant and literal constants
# ---------------------------------------------------------------------------


async def _urls(config, monkeypatch) -> Dict[str, str]:
    """The authorization, token, user info and keys URLs a sign-in through
    *config* uses."""
    fetched = _KeySet(monkeypatch, _answers_keys)
    await sso_service.id_token_keys(config, "azure_ad")
    authorize = sso_service.build_oidc_authorization_url(
        config, "azure_ad", "https://app.example/cb", "s", "v" * 43, "n"
    )
    poster = AsyncMock()
    poster.post.return_value = MagicMock(json=MagicMock(return_value={}))
    await sso_service.exchange_oidc_code(
        config,
        "c",
        "https://app.example/cb",
        code_verifier="v" * 43,
        http_client=poster,
    )
    getter = AsyncMock()
    getter.get.return_value = MagicMock(json=MagicMock(return_value={"sub": "s"}))
    await sso_service.get_oidc_user_info(config, "at", http_client=getter)
    (keys,) = fetched.urls
    return {
        "authorize": authorize.split("?", 1)[0],
        "token": poster.post.await_args.args[0],
        "userinfo": getter.get.await_args.args[0],
        "keys": keys,
    }


async def test_the_endpoints_and_the_issuer_are_microsofts(
    tenant, client_id, monkeypatch
):
    """Unpatched, against strings typed here: the three endpoints, the keys
    URL and the issuer."""
    config = _config(tenant, client_id)
    assert await _urls(config, monkeypatch) == {
        "authorize": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        "token": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "userinfo": "https://graph.microsoft.com/oidc/userinfo",
        "keys": f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
    }
    assert sso_service.expected_issuers(config, "azure_ad", {}) == {
        f"https://login.microsoftonline.com/{tenant}/v2.0"
    }
    for url in (await _urls(config, monkeypatch)).values():
        assert "{" not in url and "}" not in url


async def test_the_two_constants_move_the_endpoints_and_nothing_else(
    tenant, client_id, monkeypatch
):
    """How the sign-in tests reach their local provider: the issuer they
    accept, the keys URL and the ``sso_url`` a configuration is saved with
    stay Microsoft's (the tests move the keys URL with its own patch)."""
    monkeypatch.setattr(sso_service, "ENTRA_AUTHORITY", "http://127.0.0.1:9")
    monkeypatch.setattr(
        sso_service, "ENTRA_USERINFO_URL", "http://127.0.0.1:9/oidc/userinfo"
    )
    config = _config(tenant, client_id)
    assert await _urls(config, monkeypatch) == {
        "authorize": f"http://127.0.0.1:9/{tenant}/oauth2/v2.0/authorize",
        "token": f"http://127.0.0.1:9/{tenant}/oauth2/v2.0/token",
        "userinfo": "http://127.0.0.1:9/oidc/userinfo",
        "keys": _keys_url(tenant),
    }
    assert sso_service.expected_issuers(config, "azure_ad", {}) == {_issuer(tenant)}
    assert sso_service.entra_tenant(f"http://127.0.0.1:9/{tenant}/v2.0") is None
    with pytest.raises(HTTPException):
        sso_service.checked_entra_values(
            {
                "provider_type": SSOProviderType.AZURE_AD,
                "entity_id": client_id,
                "sso_url": f"http://127.0.0.1:9/{tenant}/v2.0",
                "client_secret": "value-for-the-test",
            }
        )


#: The three addresses, each with the string literal it is assigned.
CONSTANTS = {
    "ENTRA_AUTHORITY": "https://login.microsoftonline.com",
    "ENTRA_USERINFO_URL": "https://graph.microsoft.com/oidc/userinfo",
    "ENTRA_KEYS_URL": "https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
}


def _service() -> ast.Module:
    return ast.parse(SERVICE.read_text(encoding="utf-8"))


def _names(node: ast.AST) -> set:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
    }


def _targets(node: ast.AST) -> List[ast.AST]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
        return [node.target]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return [node.target]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [item.optional_vars for item in node.items if item.optional_vars]
    if isinstance(node, ast.Delete):
        return list(node.targets)
    return []


def test_the_three_constants_are_string_literals_assigned_once():
    """In the service, each is one module-level assignment of a string
    literal, and nothing else assigns it; no other application file names
    one."""
    tree = _service()
    writes: Dict[str, List[ast.AST]] = {name: [] for name in CONSTANTS}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            assert not set(node.names) & set(CONSTANTS), ast.unparse(node)
        for target in _targets(node):
            for name in _names(target) & set(CONSTANTS):
                writes[name].append(node)
    values = {}
    for name, nodes in writes.items():
        assert len(nodes) == 1, (name, [ast.unparse(n) for n in nodes])
        (node,) = nodes
        assert node in tree.body, name
        assert isinstance(node, ast.Assign), ast.unparse(node)
        assert isinstance(node.value, ast.Constant), ast.unparse(node)
        values[name] = node.value.value
    assert values == CONSTANTS
    for root in (REPO / "backend" / "app", REPO / "modules" / "backend" / "app"):
        for path in root.rglob("*.py"):
            if path.resolve() == SERVICE.resolve():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert not [c for c in CONSTANTS if c in text], path


#: Calls that change a mapping or an attribute when one of their arguments
#: names what they change: monkeypatch's and unittest.mock's, and setattr.
_PATCHERS = {"setattr", "setitem", "delitem", "delattr", "patch", "dict", "object"}
#: A dict's own methods that change it.
_MUTATORS = {"update", "pop", "popitem", "clear", "setdefault", "__setitem__"}


def _mentions(node: ast.AST, name: str) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id == name:
            return True
        if isinstance(n, ast.Attribute) and n.attr == name:
            return True
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and name in n.value:
            return True
    return False


def _changes_to(source: str, name: str) -> List[str]:
    """Each statement or call in *source* that writes to *name*: an
    assignment to it, a patch naming it, or a mutating method on it."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if any(_mentions(t, name) for t in _targets(node)):
            found.append(ast.unparse(node))
        if isinstance(node, ast.Call):
            func = node.func
            called = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            arguments = [*node.args, *(k.value for k in node.keywords)]
            if called in _PATCHERS and any(_mentions(a, name) for a in arguments):
                found.append(ast.unparse(node))
            if (
                isinstance(func, ast.Attribute)
                and called in _MUTATORS
                and _mentions(func.value, name)
            ):
                found.append(ast.unparse(node))
    return found


def _changes_to_the_table(source: str) -> List[str]:
    """Each statement or call in *source* that writes to ``_OIDC_PROVIDERS``."""
    return _changes_to(source, "_OIDC_PROVIDERS")


@pytest.mark.parametrize(
    "line",
    [
        'monkeypatch.setitem(sso_service._OIDC_PROVIDERS, "azure_ad", {})',
        'monkeypatch.setattr(sso_service, "_OIDC_PROVIDERS", {})',
        "patch.dict(sso_service._OIDC_PROVIDERS, {'azure_ad': {}})",
        'patch("modules.backend.app.services.sso_service._OIDC_PROVIDERS", {})',
        'sso_service._OIDC_PROVIDERS["azure_ad"]["token_endpoint"] = "x"',
        'sso_service._OIDC_PROVIDERS["azure_ad"].update(token_endpoint="x")',
    ],
)
def test_the_table_check_finds_each_way_of_changing_it(line):
    """The positive control of the check below: each of these is found."""
    assert len(_changes_to_the_table(line)) >= 1, line
    # A read of the table is not a change.
    assert _changes_to_the_table('sso_service._OIDC_PROVIDERS["okta"]["scope"]') == []


def _test_files() -> List[Path]:
    return [
        path
        for root in (REPO / "modules" / "backend" / "tests", REPO / "backend" / "tests")
        for path in sorted(root.rglob("*.py"))
    ]


def test_no_test_changes_the_provider_table():
    """A sign-in test reaches its local provider the way production reaches
    Microsoft: through a configuration and the constants, never by giving a
    provider other endpoints."""
    readers = 0
    offences = []
    for path in _test_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "_OIDC_PROVIDERS" not in text:
            continue
        readers += 1
        offences += [f"{path}: {o}" for o in _changes_to_the_table(text)]
    assert offences == []
    # Tests do read the table (the scopes); the check looked at them.
    assert readers >= 2


#: The test files that replace a part of the signature check, and how many
#: times: exactly these. The four that replace ``verify_id_token`` sign in
#: through providers whose signature is not checked; the Entra sign-in tests
#: point ``ENTRA_KEYS_URL`` at their local provider and its stand-ins.
REPLACED: Dict[str, Dict[str, int]] = {
    "verify_id_token": {
        "modules/backend/tests/integration/api/test_routes_database_off_the_event_loop.py": 1,
        "modules/backend/tests/integration/api/test_sso_api.py": 1,
        "modules/backend/tests/integration/api/test_sso_dashboard_sign_in.py": 1,
        "modules/backend/tests/integration/api/test_sso_long_values.py": 1,
    },
    "id_token_keys": {},
    "ENTRA_KEYS_URL": {
        "modules/backend/tests/integration/sso/test_entra_sign_in.py": 2,
    },
}


@pytest.mark.parametrize(
    ("line", "name"),
    [
        (
            'monkeypatch.setattr(sso_service, "verify_id_token", stub)',
            "verify_id_token",
        ),
        (
            "patch.object(sso_service, 'verify_id_token', return_value={})",
            "verify_id_token",
        ),
        (
            'patch("modules.backend.app.services.sso_service.id_token_keys")',
            "id_token_keys",
        ),
        ("sso_service.id_token_keys = stub", "id_token_keys"),
        (
            'setattr(sso_service, "ENTRA_KEYS_URL", "http://127.0.0.1:9")',
            "ENTRA_KEYS_URL",
        ),
    ],
)
def test_the_replacement_check_finds_each_way_of_replacing_one(line, name):
    """The positive control of the check below."""
    assert len(_changes_to(line, name)) == 1, line
    assert _changes_to(f"sso_service.{name}", name) == []


def test_only_the_listed_tests_replace_a_part_of_the_signature_check():
    found: Dict[str, Dict[str, int]] = {name: {} for name in REPLACED}
    for path in _test_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for name in REPLACED:
            if name in text and _changes_to(text, name):
                found[name][path.relative_to(REPO).as_posix()] = len(
                    _changes_to(text, name)
                )
    assert found == REPLACED


# ---------------------------------------------------------------------------
# Saving a configuration: one tenant's, in every environment
# ---------------------------------------------------------------------------


def _db() -> MagicMock:
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.first.return_value = None
    return db


def _data(tenant: str, client_id: str, **changes: Any) -> Dict[str, Any]:
    data = {
        "org_name": "Acme",
        "org_domain": "acme.example",
        "provider_type": SSOProviderType.AZURE_AD,
        "entity_id": client_id,
        "sso_url": _issuer(tenant),
        "client_secret": "value-for-the-test",
        "role_mapping": {},
        "is_enforced": False,
        "is_active": True,
    }
    data.update(changes)
    return data


@pytest.fixture(params=["development", "test", "production"])
def environment(request, monkeypatch) -> str:
    """The rule has no exemption: each case runs in each environment."""
    monkeypatch.setattr(core_settings, "ENVIRONMENT", request.param)
    return request.param


#: sso_url values that name no single tenant's issuer, each with what is wrong.
REFUSED_SSO_URLS = {
    "common": "https://login.microsoftonline.com/common/v2.0",
    "organizations": "https://login.microsoftonline.com/organizations/v2.0",
    "consumers": "https://login.microsoftonline.com/consumers/v2.0",
    "a domain name": "https://login.microsoftonline.com/acme.onmicrosoft.com/v2.0",
    "another cloud": "https://login.microsoftonline.us/{tenant}/v2.0",
    "another cloud's host": "https://login.chinacloudapi.cn/{tenant}/v2.0",
    "the v1 issuer": "https://sts.windows.net/{tenant}/",
    "no version": "https://login.microsoftonline.com/{tenant}",
    "a trailing slash": "https://login.microsoftonline.com/{tenant}/v2.0/",
    "a trailing newline": "https://login.microsoftonline.com/{tenant}/v2.0\n",
    "a path after it": "https://login.microsoftonline.com/{tenant}/v2.0/x",
    "http": "http://login.microsoftonline.com/{tenant}/v2.0",
    "a port": "https://login.microsoftonline.com:443/{tenant}/v2.0",
    "a query": "https://login.microsoftonline.com/{tenant}/v2.0?x=1",
    "a short GUID": "https://login.microsoftonline.com/9188040d-6c67/v2.0",
    "the personal-account tenant": _issuer(CONSUMER_TENANT),
    "the other personal-account tenant": _issuer(MSA_TENANT),
    "a personal-account tenant in upper case": _issuer(MSA_TENANT).upper(),
    "a non-ASCII letter": "https://login.mİcrosoftonline.com/{tenant}/v2.0",
    "nothing": "",
    "none": None,
}


@pytest.mark.parametrize("what", sorted(REFUSED_SSO_URLS))
def test_an_sso_url_that_names_no_single_tenant_is_refused(
    tenant, client_id, environment, what
):
    url = REFUSED_SSO_URLS[what]
    url = url.format(tenant=tenant) if isinstance(url, str) else url
    db = _db()
    with pytest.raises(HTTPException) as refused:
        sso_service.create_sso_config(db, _data(tenant, client_id, sso_url=url))
    assert refused.value.status_code == 400
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "entity_id",
    [
        "",
        None,
        "my-app",
        "{client}-x",
        "{client}\n",
        "00000000000000000000000000000000",
    ],
)
def test_an_entity_id_that_is_not_a_client_id_is_refused(
    tenant, client_id, environment, entity_id
):
    if isinstance(entity_id, str):
        entity_id = entity_id.format(client=client_id)
    db = _db()
    with pytest.raises(HTTPException) as refused:
        sso_service.create_sso_config(db, _data(tenant, client_id, entity_id=entity_id))
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    db.commit.assert_not_called()


@pytest.mark.parametrize("secret", [None, "", "   "])
def test_a_configuration_without_a_client_secret_is_refused(
    tenant, client_id, environment, secret
):
    db = _db()
    with pytest.raises(HTTPException) as refused:
        sso_service.create_sso_config(
            db, _data(tenant, client_id, client_secret=secret)
        )
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    db.commit.assert_not_called()


def test_one_tenants_configuration_is_saved_lower_cased(tenant, client_id, environment):
    db = _db()
    saved = sso_service.create_sso_config(
        db,
        _data(
            tenant,
            client_id,
            sso_url=_issuer(tenant).upper(),
            entity_id=client_id.upper(),
        ),
    )
    assert (saved.sso_url, saved.entity_id) == (_issuer(tenant), client_id)
    db.commit.assert_called_once()


def _stored(tenant: str, client_id: str, **values: Any) -> SSOConfig:
    config = SSOConfig(
        org_name="Acme",
        org_domain="acme.example",
        provider_type=values.pop("provider_type", SSOProviderType.AZURE_AD),
        entity_id=values.pop("entity_id", client_id),
        sso_url=values.pop("sso_url", _issuer(tenant)),
        client_secret=values.pop("client_secret", "value-for-the-test"),
        role_mapping={},
        is_enforced=False,
        is_active=True,
    )
    config.id = uuid.uuid4()
    return config


@pytest.mark.parametrize(
    ("stored", "update"),
    [
        # A switch to azure_ad keeps an Okta sso_url: refused.
        (
            {
                "provider_type": SSOProviderType.OKTA,
                "sso_url": "https://acme.okta.example",
            },
            {"provider_type": SSOProviderType.AZURE_AD},
        ),
        # entity_id alone.
        ({}, {"entity_id": "my-app"}),
        # sso_url alone.
        ({}, {"sso_url": "https://login.microsoftonline.com/common/v2.0"}),
        # A rename of a configuration stored before the rule.
        (
            {"sso_url": "https://login.microsoftonline.com/organizations/v2.0"},
            {"org_name": "Renamed"},
        ),
        # No secret stored, and none sent.
        ({"client_secret": None}, {"is_active": False}),
        # An empty secret sent.
        ({}, {"client_secret": ""}),
    ],
)
def test_an_update_is_judged_on_the_configuration_it_would_leave(
    tenant, client_id, environment, stored, update
):
    config = _stored(tenant, client_id, **stored)
    before = (config.provider_type, config.sso_url, config.entity_id)
    db = _db()
    db.first.return_value = config
    with pytest.raises(HTTPException) as refused:
        sso_service.update_sso_config(db, config.id, update)
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    assert (config.provider_type, config.sso_url, config.entity_id) == before
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "update",
    [{"org_name": "Renamed"}, {"is_active": False}, {"role_mapping": {"g": "admin"}}],
)
def test_an_update_of_one_tenants_configuration_is_saved(
    tenant, client_id, environment, update
):
    """A stored secret counts: an update need not send it again."""
    config = _stored(tenant, client_id)
    db = _db()
    db.first.return_value = config
    sso_service.update_sso_config(db, config.id, update)
    db.commit.assert_called_once()
    assert (config.sso_url, config.entity_id) == (_issuer(tenant), client_id)


def test_switching_to_one_tenants_values_is_saved(tenant, client_id, environment):
    config = _stored(
        tenant,
        client_id,
        provider_type=SSOProviderType.OKTA,
        sso_url="https://acme.okta.example",
        entity_id="okta-client",
    )
    db = _db()
    db.first.return_value = config
    sso_service.update_sso_config(
        db,
        config.id,
        {
            "provider_type": SSOProviderType.AZURE_AD,
            "sso_url": _issuer(tenant).upper(),
            "entity_id": client_id,
        },
    )
    db.commit.assert_called_once()
    assert (config.provider_type, config.sso_url) == (
        SSOProviderType.AZURE_AD,
        _issuer(tenant),
    )


@pytest.mark.regression
@pytest.mark.parametrize(
    "what",
    [
        "common",
        "a trailing slash",
        "no sso_url",
        "an upper-case sso_url",
        "an upper-case tenant ID",
        "an upper-case host",
        "the personal-account tenant",
        "the other personal-account tenant",
        "an entity_id that is no GUID",
        "an upper-case client ID",
        "no entity_id",
    ],
)
def test_a_configuration_saved_before_the_rule_is_refused_at_sign_in(
    tenant, client_id, what
):
    """Only the exact form a save stores signs in: anything else stored, an
    upper-case ``sso_url`` included, builds no URL and names no issuer, so
    nothing is sent anywhere: ``sso_failed``."""
    config = _config(tenant, client_id)
    if what == "common":
        config.sso_url = "https://login.microsoftonline.com/common/v2.0"
    elif what == "a trailing slash":
        config.sso_url = _issuer(tenant) + "/"
    elif what == "no sso_url":
        config.sso_url = None
    elif what == "an upper-case sso_url":
        config.sso_url = _issuer(tenant).upper()
    elif what == "an upper-case tenant ID":
        config.sso_url = _issuer(tenant.upper())
    elif what == "an upper-case host":
        config.sso_url = _issuer(tenant).replace("login.", "LOGIN.")
    elif what == "the personal-account tenant":
        config.sso_url = _issuer(CONSUMER_TENANT)
    elif what == "the other personal-account tenant":
        config.sso_url = _issuer(MSA_TENANT)
    elif what == "an entity_id that is no GUID":
        config.entity_id = "my-app"
    elif what == "an upper-case client ID":
        config.entity_id = client_id.upper()
    else:
        config.entity_id = None
    with pytest.raises(HTTPException) as refused:
        sso_service.build_oidc_authorization_url(
            config, "azure_ad", "https://app.example/cb", "s", "v" * 43, "n"
        )
    assert refused.value.status_code == 400
    assert refused.value.detail == sso_service.ENTRA_CONFIG_DETAIL
    assert refused.value.sso_error == "sso_failed"
    if (
        "sso_url" in what
        or "tenant" in what
        or "host" in what
        or what
        in (
            "common",
            "a trailing slash",
        )
    ):
        assert sso_service.stored_entra_tenant(config.sso_url) is None
        assert sso_service.expected_issuers(config, "azure_ad", {}) == set()


def test_azure_ad_is_a_supported_provider_and_microsoft_and_onelogin_are_not():
    sso_service.require_supported_provider("azure_ad")
    for provider in ("microsoft", "onelogin"):
        with pytest.raises(HTTPException) as refused:
            sso_service.require_supported_provider(provider)
        assert refused.value.detail == sso_service.UNSUPPORTED_PROVIDER_DETAIL


# ---------------------------------------------------------------------------
# The email, the account and the groups
# ---------------------------------------------------------------------------


def _id_claims(tenant: str, **overrides: Any) -> Dict[str, Any]:
    claims = {
        "iss": _issuer(tenant),
        "tid": tenant,
        "sub": "pairwise-subject",
        "oid": _guid(),
        "email": "bob@acme.example",
        "xms_edov": True,
        "groups": [],
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


async def _user_info(config, id_claims, user_info=None) -> Dict[str, Any]:
    return await sso_service.verified_email(
        config,
        "azure_ad",
        id_claims,
        user_info if user_info is not None else {"sub": "pairwise-subject"},
        "at",
    )


async def test_the_email_is_taken_when_entra_says_the_tenant_owns_its_domain(
    tenant, client_id
):
    info = await _user_info(
        _config(tenant, client_id),
        _id_claims(tenant),
        {"sub": "pairwise-subject", "email": "someone-else@acme.example"},
    )
    assert info["email"] == "bob@acme.example"
    assert info["sub"] == "pairwise-subject"


@pytest.mark.regression
@pytest.mark.parametrize("edov", [False, None, "true", "True", 1, "1", "yes", [True]])
async def test_an_email_entra_has_not_said_the_tenant_owns_is_refused(
    tenant, client_id, edov
):
    """``xms_edov`` must be the JSON boolean ``true``: absent, false, the
    string ``"true"`` and anything else are ``sso_unverified``."""
    with pytest.raises(HTTPException) as refused:
        await _user_info(_config(tenant, client_id), _id_claims(tenant, xms_edov=edov))
    assert refused.value.status_code == 403
    assert refused.value.detail == sso_service.EMAIL_UNVERIFIED_DETAIL
    assert refused.value.sso_error == "sso_unverified"


@pytest.mark.parametrize("email", [None, "", "   ", 42])
async def test_a_token_without_an_email_is_sso_email(tenant, client_id, email):
    with pytest.raises(HTTPException) as refused:
        await _user_info(_config(tenant, client_id), _id_claims(tenant, email=email))
    assert refused.value.sso_error == "sso_email"


@pytest.mark.parametrize(
    "idp",
    [
        "https://sts.windows.net/{other}/",
        "live.com",
        "{consumers}",
        # Empty is not the tenant's own issuer: a guest, not a member.
        "",
        "https://sts.windows.net/{tenant}/",
        "{iss}/",
        "{ISS}",
    ],
)
async def test_a_guest_of_the_tenant_is_refused(tenant, client_id, idp):
    idp = idp.format(
        other=_guid(),
        consumers=_issuer(CONSUMER_TENANT),
        tenant=tenant,
        iss=_issuer(tenant),
        ISS=_issuer(tenant).upper(),
    )
    with pytest.raises(HTTPException) as refused:
        await _user_info(_config(tenant, client_id), _id_claims(tenant, idp=idp))
    assert refused.value.status_code == 403
    assert refused.value.detail == sso_service.ENTRA_GUEST_DETAIL
    assert refused.value.sso_error == "sso_account"


async def test_an_idp_claim_naming_the_tenant_itself_is_a_member(tenant, client_id):
    info = await _user_info(
        _config(tenant, client_id), _id_claims(tenant, idp=_issuer(tenant))
    )
    assert info["email"] == "bob@acme.example"


@pytest.mark.parametrize(
    ("token_sub", "info_sub"),
    [("pairwise-subject", "another"), ("pairwise-subject", ""), (None, "x"), ("", "")],
)
async def test_the_user_infos_subject_must_be_the_tokens(
    tenant, client_id, token_sub, info_sub
):
    with pytest.raises(HTTPException) as refused:
        await _user_info(
            _config(tenant, client_id),
            _id_claims(tenant, sub=token_sub),
            {"sub": info_sub},
        )
    assert refused.value.detail == sso_service.IDENTITY_MISMATCH_DETAIL
    assert refused.value.sso_error == "sso_account"


async def test_the_groups_are_the_tokens_object_ids_not_the_user_infos(
    tenant, client_id
):
    first, second = _guid(), _guid()
    info = await _user_info(
        _config(tenant, client_id),
        _id_claims(tenant, groups=[first, 7, {"id": second}, second]),
        {"sub": "pairwise-subject", "groups": ["from-user-info"]},
    )
    assert info["groups"] == [first, second]


@pytest.mark.parametrize("groups", [None, "one-group", {"id": "x"}])
async def test_groups_that_are_not_a_list_are_none(tenant, client_id, groups):
    info = await _user_info(
        _config(tenant, client_id), _id_claims(tenant, groups=groups)
    )
    assert info["groups"] == []


async def test_a_group_overage_is_logged_and_leaves_no_groups(
    tenant, client_id, caplog
):
    config = _config(tenant, client_id)
    claims = _id_claims(
        tenant,
        groups=None,
        _claim_names={"groups": "src1"},
        _claim_sources={"src1": {"endpoint": "https://graph.example/x"}},
    )
    with caplog.at_level(logging.WARNING, logger=sso_service.logger.name):
        info = await _user_info(config, claims)
    assert info["groups"] == []
    lines = [
        r.getMessage() for r in caplog.records if r.name == sso_service.logger.name
    ]
    assert len(lines) == 1, lines
    assert "more groups than a token carries" in lines[0]
    assert str(config.id) in lines[0]
    # No account and no group value in the line.
    for value in (claims["email"], claims["sub"], claims["oid"], "src1"):
        assert value not in lines[0]


async def test_no_groups_and_no_overage_logs_nothing(tenant, client_id, caplog):
    with caplog.at_level(logging.WARNING, logger=sso_service.logger.name):
        info = await _user_info(
            _config(tenant, client_id), _id_claims(tenant, groups=None)
        )
    assert info["groups"] == []
    assert [r for r in caplog.records if r.name == sso_service.logger.name] == []


def test_a_mapped_group_object_id_gives_its_role(tenant, client_id):
    group = _guid()
    config = _config(tenant, client_id, role_mapping={group: "developer"})
    assert sso_service.mapped_role(config, ["another", group]) == "developer"
    assert sso_service.mapped_role(config, []) is None
