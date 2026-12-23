"""A fake OIDC provider, run in its own process by ``test_sso_oidc_flow.py``.

Okta-shaped (``{sso_url}/v1/authorize``, ``/v1/token``, ``/v1/userinfo``) and
strict where a real provider is strict, because those are the properties the
flow test is about:

* ``/v1/authorize`` requires a PKCE S256 challenge and redirects back to the
  ``redirect_uri`` with a code and the ``state`` it was given.
* ``/v1/token`` redeems a code once, only with the verifier whose S256 is that
  code's challenge, only for the same ``redirect_uri``, and only with the
  client's credentials (Basic, as authlib sends them, or in the form, as the
  ``requests`` branch does). Anything else is ``400 invalid_grant``.
* ``/v1/userinfo`` answers only for an access token it issued.
* The token response carries an ID token with ``iss`` (its own base URL, as
  an Okta custom authorization server's is its ``sso_url``), ``aud`` (the
  client), ``exp`` and the ``nonce`` the authorize request carried -- unless
  ``FAKE_OIDC_ID_TOKEN`` says to misbehave: ``wrong-nonce``, ``wrong-iss``,
  ``wrong-aud``, ``expired`` or ``none``; or to vouch for the wrong person:
  ``unverified-email``, ``other-domain`` (the ID token's email is at another
  domain), ``userinfo-email-differs`` (user info names another address than
  the ID token) or ``sub-mismatch`` (user info's ``sub`` differs).
* Modes for the dashboard sign-in's error table (C2b): ``access-denied``
  (``/v1/authorize`` redirects back with ``error=access_denied`` and the
  state, and issues no code); ``no-email`` (the ID token and the user info
  carry NO email, and the ID token drops ``email_verified`` too -- the API
  refuses that as unverified, ``sso_unverified``); ``empty-email``,
  ``non-ascii-email`` and ``malformed-email`` (``email_verified`` true, and the
  email is ``""``, has a non-ASCII character, or has no ``@`` -- the API
  refuses those as invalid, ``sso_email``).
* ``GET /_mode?set=<mode>`` changes the mode of a running provider, so one
  process serves every journey of a browser test.
* ``GET /_calls`` lists the path of every request it has answered, in order,
  but those to ``/_mode``, ``/_calls`` and (in the Entra shape)
  ``/_rotate``: a test can see that nothing asked for another path.

Microsoft Entra ID shape: with ``FAKE_OIDC_ENTRA_TENANT`` set to a tenant ID
it serves exactly ``/<tenant>/oauth2/v2.0/authorize``,
``/<tenant>/oauth2/v2.0/token``, ``/oidc/userinfo`` (Graph's) and
``/<tenant>/discovery/v2.0/keys`` (the tenant's signing keys), and answers
404 to any other path. It makes an RSA key and its ``kid`` at start; the
keys path serves that one public key, and the ID token is an RS256 JWT
signed with it. ``GET /_rotate`` replaces the key and its ``kid`` (the keys
path then serves only the new one) and answers both ``kid``s. Its ID token
carries ``iss`` ``https://login.microsoftonline.com/<tenant>/v2.0`` (the real
string, not this provider's address), ``tid``, ``oid``, ``email``,
``xms_edov`` true and ``groups`` (``FAKE_OIDC_GROUPS``); its user info
carries no groups. Its modes, besides ``wrong-nonce``, ``wrong-aud``,
``expired``, ``none``, ``access-denied``, ``sub-mismatch`` and ``no-email``
(no ``email`` in the ID token or the user info):

* ``other-tenant`` -- ``iss`` and ``tid`` name another tenant (made at start);
  ``consumer-tenant`` -- Microsoft's personal-account tenant;
* ``wrong-iss`` -- ``iss`` is the tenant's other issuer form,
  ``https://sts.windows.net/<tenant>/``; ``other-tid`` -- ``iss`` is the
  tenant's and ``tid`` another tenant's;
* ``edov-false``, ``edov-absent``, ``edov-string`` -- ``xms_edov`` false,
  missing, or the string ``"true"``;
* ``guest`` -- an ``idp`` claim naming another tenant's issuer;
  ``guest-empty-idp`` -- an empty ``idp``; ``guest-v1-issuer`` -- an ``idp``
  that is the tenant's other issuer form;
* ``overage`` -- no ``groups``; ``_claim_names`` names them, and
  ``_claim_sources`` points at a path of this provider that answers 404;
* the signature, each with the same claims: ``foreign-key`` -- signed with
  another RSA key (made at start) under the tenant key's ``kid``;
  ``alg-none`` -- ``alg`` ``none`` and no signature; ``no-kid`` -- signed
  with the tenant key, no ``kid`` in the header; ``other-kid`` -- signed with
  the tenant key under a ``kid`` the keys path does not serve.
* the token answer, each after a right exchange: ``id-token-lone-surrogate``
  -- the ID token ends in a lone surrogate (U+D800); ``token-response-list``,
  ``token-response-null``, ``token-response-string`` -- a JSON list, ``null``
  or a string in place of the token response;
* claims in a token signed with the tenant key: ``iss-list``, ``iss-object``
  -- ``iss`` is a list holding the tenant's issuer, or an object;
  ``nonce-lone-surrogate`` -- the ``nonce`` ends in a lone surrogate.

The RSA keys need ``cryptography``, imported in the Entra shape only: the
Okta shape is the standard library alone.

Usage: ``python fake_oidc_provider.py <client_id> <client_secret> <email>
[--port N]``. Prints ``READY <port>`` once it is listening; without
``--port`` it listens on a free port.

Where it listens and what it calls itself, all optional, so that it can stand
in for a provider another container or a browser reaches over https:

* ``FAKE_OIDC_BIND`` -- the IPv4 address it listens on (default ``127.0.0.1``).
* ``FAKE_OIDC_TLS_CERT`` and ``FAKE_OIDC_TLS_KEY`` -- PEM files; with both set
  it serves https and nothing else, with neither plain http (the default).
  One without the other is refused at start.
* ``FAKE_OIDC_ISSUER`` -- its issuer, the ``sso_url`` an SSO configuration
  names, e.g. ``https://localhost:28443/oauth2/default``. The ID token's
  ``iss`` is this value verbatim and the endpoints are under its path
  (``/oauth2/default/v1/authorize`` and so on); ``/_mode`` stays at the root.
  The default is ``<http or https>://<FAKE_OIDC_BIND>:<port>``, so with
  nothing set it is ``http://127.0.0.1:<port>``. Set it when binding a
  wildcard address such as ``0.0.0.0``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import secrets
import ssl
import sys
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlparse

CLIENT_ID, CLIENT_SECRET, EMAIL = sys.argv[1], sys.argv[2], sys.argv[3]
ID_TOKEN_MODE = os.environ.get("FAKE_OIDC_ID_TOKEN", "good")
#: The user info's `groups` (the Entra shape: the ID token's): FAKE_OIDC_GROUPS,
#: comma-separated (default none).
GROUPS = [g for g in os.environ.get("FAKE_OIDC_GROUPS", "").split(",") if g]
BIND = os.environ.get("FAKE_OIDC_BIND", "127.0.0.1")
TLS_CERT = os.environ.get("FAKE_OIDC_TLS_CERT", "")
TLS_KEY = os.environ.get("FAKE_OIDC_TLS_KEY", "")
ISSUER = os.environ.get("FAKE_OIDC_ISSUER", "")  # the default needs the port
#: The issuer's path, under which every endpoint but /_mode is served.
PREFIX = ""
#: Where this provider is: ``<http or https>://<FAKE_OIDC_BIND>:<port>``.
BASE = ""

#: The Microsoft Entra ID shape: the tenant ID its paths and tokens name.
ENTRA_TENANT = os.environ.get("FAKE_OIDC_ENTRA_TENANT", "").lower()
#: Microsoft's tenant for personal accounts: public, the same everywhere.
CONSUMER_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
#: Another tenant, and the account's object ID: made at start.
OTHER_TENANT = str(uuid.uuid4())
OBJECT_ID = str(uuid.uuid4())

_codes: dict[str, dict[str, str]] = {}
_tokens: set[str] = set()
_calls: list[str] = []
_lock = threading.Lock()
#: The Entra shape's signing key and its ``kid`` (``key``, ``kid``), and the
#: key ``foreign-key`` signs with (``foreign``): made at start, the first two
#: again at each ``/_rotate``.
_entra_keys: dict = {}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _rsa_key():
    """A new 2048-bit RSA private key. The Entra shape only."""
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _new_entra_key() -> None:
    """Make the tenant's signing key and its ``kid``, replacing any before."""
    key, kid = _rsa_key(), secrets.token_urlsafe(12)
    with _lock:
        _entra_keys.update(key=key, kid=kid)


def _entra_key_set() -> dict:
    """The keys path's answer: the tenant key's public half, as a JWK."""
    with _lock:
        key, kid = _entra_keys["key"], _entra_keys["kid"]
    numbers = key.public_key().public_numbers()

    def uint(value: int) -> str:
        return _b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))

    return {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "kid": kid,
                "n": uint(numbers.n),
                "e": uint(numbers.e),
            }
        ]
    }


def _entra_id_token(nonce: str) -> str:
    """The Entra shape's ID token: an RS256 JWT, per mode (the signature modes)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    with _lock:
        key, kid = _entra_keys["key"], _entra_keys["kid"]
    head = {"alg": "RS256", "typ": "JWT", "kid": kid}
    if ID_TOKEN_MODE == "foreign-key":
        key = _entra_keys["foreign"]
    elif ID_TOKEN_MODE == "alg-none":
        head["alg"] = "none"
    elif ID_TOKEN_MODE == "no-kid":
        del head["kid"]
    elif ID_TOKEN_MODE == "other-kid":
        head["kid"] = "a-kid-the-keys-path-does-not-serve"
    signing_input = (
        f"{_b64(json.dumps(head).encode())}."
        f"{_b64(json.dumps(_entra_claims(nonce)).encode())}"
    )
    if ID_TOKEN_MODE == "alg-none":
        return f"{signing_input}."
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    if ID_TOKEN_MODE == "id-token-lone-surrogate":
        # The token answer carries it as the JSON escape "\ud800".
        return f"{signing_input}.{_b64(signature)}\ud800"
    return f"{signing_input}.{_b64(signature)}"


_INVALID_EMAILS = {
    "empty-email": "",
    # U+212A KELVIN SIGN, which str.lower() folds to an ASCII "k".
    "non-ascii-email": "\u212aelvin@" + EMAIL.rpartition("@")[2],
    "malformed-email": "no-at-sign",
}


def _entra_claims(nonce: str) -> dict:
    """The ID token's claims in the Microsoft Entra ID shape, per mode."""
    tenant = ENTRA_TENANT
    if ID_TOKEN_MODE == "other-tenant":
        tenant = OTHER_TENANT
    elif ID_TOKEN_MODE == "consumer-tenant":
        tenant = CONSUMER_TENANT
    claims: dict = {
        "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
        "tid": tenant,
        "sub": f"sub-{EMAIL}",
        "oid": OBJECT_ID,
        "aud": CLIENT_ID,
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
        "nonce": nonce,
        "email": EMAIL,
        "xms_edov": True,
        "groups": GROUPS,
    }
    if ID_TOKEN_MODE == "wrong-iss":
        claims["iss"] = f"https://sts.windows.net/{ENTRA_TENANT}/"
    elif ID_TOKEN_MODE == "other-tid":
        claims["tid"] = OTHER_TENANT
    elif ID_TOKEN_MODE == "edov-false":
        claims["xms_edov"] = False
    elif ID_TOKEN_MODE == "edov-absent":
        del claims["xms_edov"]
    elif ID_TOKEN_MODE == "edov-string":
        claims["xms_edov"] = "true"
    elif ID_TOKEN_MODE == "guest":
        claims["idp"] = f"https://sts.windows.net/{OTHER_TENANT}/"
    elif ID_TOKEN_MODE == "guest-empty-idp":
        claims["idp"] = ""
    elif ID_TOKEN_MODE == "guest-v1-issuer":
        claims["idp"] = f"https://sts.windows.net/{ENTRA_TENANT}/"
    elif ID_TOKEN_MODE == "overage":
        del claims["groups"]
        claims["_claim_names"] = {"groups": "src1"}
        claims["_claim_sources"] = {
            "src1": {"endpoint": f"{BASE}/v1.0/users/{OBJECT_ID}/getMemberObjects"}
        }
    elif ID_TOKEN_MODE == "no-email":
        del claims["email"]
    elif ID_TOKEN_MODE == "wrong-nonce":
        claims["nonce"] = "not-this-logins-nonce"
    elif ID_TOKEN_MODE == "wrong-aud":
        claims["aud"] = "another-client"
    elif ID_TOKEN_MODE == "expired":
        claims["exp"] = int(time.time()) - 3600
    elif ID_TOKEN_MODE == "iss-list":
        claims["iss"] = [claims["iss"]]
    elif ID_TOKEN_MODE == "iss-object":
        claims["iss"] = {"iss": claims["iss"]}
    elif ID_TOKEN_MODE == "nonce-lone-surrogate":
        claims["nonce"] = nonce + "\ud800"
    return claims


#: The Entra shape's token answers that are not a JSON object, by mode: each
#: is sent in place of the token response, after a right exchange.
_ENTRA_TOKEN_ANSWERS: dict = {
    "token-response-list": ["access_token"],
    "token-response-null": None,
    "token-response-string": "access_token",
}


def _id_token(nonce: str) -> str:
    """The Okta shape's ID token: an HS256 JWT, whose signature the API does
    not check, by design. The Entra shape's is :func:`_entra_id_token`."""
    if ENTRA_TENANT:
        return _entra_id_token(nonce)
    claims = _okta_claims(nonce)
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = hmac.new(b"fake-provider-key", f"{head}.{body}".encode(), hashlib.sha256)
    return f"{head}.{body}.{_b64(sig.digest())}"


def _okta_claims(nonce: str) -> dict:
    """The ID token's claims in the Okta shape, per mode."""
    claims = {
        "iss": ISSUER,
        "sub": f"sub-{EMAIL}",
        "aud": CLIENT_ID,
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
        "nonce": nonce,
        "email": EMAIL,
        "email_verified": True,
    }
    if ID_TOKEN_MODE == "wrong-nonce":
        claims["nonce"] = "not-this-logins-nonce"
    elif ID_TOKEN_MODE == "wrong-iss":
        claims["iss"] = "https://someone-else.example.com"
    elif ID_TOKEN_MODE == "wrong-aud":
        claims["aud"] = "another-client"
    elif ID_TOKEN_MODE == "expired":
        claims["exp"] = int(time.time()) - 3600
    elif ID_TOKEN_MODE == "unverified-email":
        claims["email_verified"] = False
    elif ID_TOKEN_MODE == "other-domain":
        claims["email"] = "someone@elsewhere.example"
    elif ID_TOKEN_MODE == "no-email":
        del claims["email"]
        del claims["email_verified"]
    elif ID_TOKEN_MODE in _INVALID_EMAILS:
        claims["email"] = _INVALID_EMAILS[ID_TOKEN_MODE]
    return claims


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the test's output clean
        pass

    def _send(self, status: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self, error: str, description: str) -> None:
        self._send(400, {"error": error, "error_description": description})

    def _endpoint(self, path: str) -> str:
        """``path`` without the issuer's path; "" when it is not under it."""
        if not PREFIX:
            return path
        return path[len(PREFIX) :] if path.startswith(PREFIX + "/") else ""

    def _kind(self, path: str) -> str:
        """``authorize``, ``token``, ``userinfo`` or (Entra) ``keys``; "" for
        any other path."""
        if ENTRA_TENANT:
            return {
                f"/{ENTRA_TENANT}/oauth2/v2.0/authorize": "authorize",
                f"/{ENTRA_TENANT}/oauth2/v2.0/token": "token",
                "/oidc/userinfo": "userinfo",
                f"/{ENTRA_TENANT}/discovery/v2.0/keys": "keys",
            }.get(path, "")
        return {
            "/v1/authorize": "authorize",
            "/v1/token": "token",
            "/v1/userinfo": "userinfo",
        }.get(self._endpoint(path), "")

    def _user_info(self) -> dict:
        info = {"sub": f"sub-{EMAIL}", "email": EMAIL, "name": "Fake User"}
        if ID_TOKEN_MODE == "no-email":
            del info["email"]
        elif ID_TOKEN_MODE == "userinfo-email-differs":
            info["email"] = "not-" + EMAIL
        elif ID_TOKEN_MODE == "sub-mismatch":
            info["sub"] = "someone-else"
        # Graph's user info carries no groups; Okta's does.
        return info if ENTRA_TENANT else {**info, "groups": GROUPS}

    def do_GET(self) -> None:
        global ID_TOKEN_MODE
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/_mode":
            if query.get("set"):
                ID_TOKEN_MODE = query["set"]
            return self._send(200, {"mode": ID_TOKEN_MODE})
        if url.path == "/_calls":
            with _lock:
                return self._send(200, {"calls": list(_calls)})
        if ENTRA_TENANT and url.path == "/_rotate":
            old = _entra_keys["kid"]
            _new_entra_key()
            return self._send(200, {"old": old, "kid": _entra_keys["kid"]})
        with _lock:
            _calls.append(url.path)
        kind = self._kind(url.path)
        if kind == "keys":
            return self._send(200, _entra_key_set())
        if kind == "authorize":
            if query.get("client_id") != CLIENT_ID:
                return self._refuse("unauthorized_client", "unknown client")
            if query.get("response_type") != "code":
                return self._refuse("unsupported_response_type", "code only")
            if query.get("code_challenge_method") != "S256" or not query.get(
                "code_challenge"
            ):
                return self._refuse("invalid_request", "PKCE S256 is required")
            if ID_TOKEN_MODE == "access-denied":
                target = (
                    query["redirect_uri"]
                    + "?"
                    + urlencode(
                        {"error": "access_denied", "state": query.get("state", "")}
                    )
                )
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            code = secrets.token_urlsafe(16)
            with _lock:
                _codes[code] = {
                    "challenge": query["code_challenge"],
                    "redirect_uri": query["redirect_uri"],
                    "nonce": query.get("nonce", ""),
                }
            target = (
                query["redirect_uri"]
                + "?"
                + urlencode({"code": code, "state": query.get("state", "")})
            )
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if kind == "userinfo":
            auth = self.headers.get("Authorization", "")
            with _lock:
                known = auth.startswith("Bearer ") and auth[7:] in _tokens
            if not known:
                return self._send(401, {"error": "invalid_token"})
            return self._send(200, self._user_info())
        return self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        with _lock:
            _calls.append(path)
        if self._kind(path) != "token":
            return self._send(404, {"error": "not_found"})
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}

        client_id, client_secret = form.get("client_id"), form.get("client_secret")
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            client_id, _, client_secret = (
                base64.b64decode(auth[6:]).decode().partition(":")
            )
        if (client_id, client_secret) != (CLIENT_ID, CLIENT_SECRET):
            return self._send(401, {"error": "invalid_client"})

        with _lock:
            entry = _codes.pop(form.get("code", ""), None)
        if entry is None:
            return self._refuse("invalid_grant", "unknown or already used code")
        if form.get("redirect_uri") != entry["redirect_uri"]:
            return self._refuse("invalid_grant", "redirect_uri mismatch")
        verifier = form.get("code_verifier")
        if not verifier or _s256(verifier) != entry["challenge"]:
            return self._refuse("invalid_grant", "PKCE verification failed")
        if ENTRA_TENANT and ID_TOKEN_MODE in _ENTRA_TOKEN_ANSWERS:
            return self._send(200, _ENTRA_TOKEN_ANSWERS[ID_TOKEN_MODE])

        token = secrets.token_urlsafe(16)
        with _lock:
            _tokens.add(token)
        body = {"access_token": token, "token_type": "Bearer", "expires_in": 3600}
        if ID_TOKEN_MODE != "none":
            body["id_token"] = _id_token(entry["nonce"])
        return self._send(200, body)


def main() -> None:
    global BASE, ISSUER, PREFIX
    if bool(TLS_CERT) != bool(TLS_KEY):
        sys.exit("FAKE_OIDC_TLS_CERT and FAKE_OIDC_TLS_KEY: set both or neither")
    if ISSUER:
        issuer = urlparse(ISSUER)
        if issuer.scheme not in ("http", "https") or not issuer.netloc:
            sys.exit(f"FAKE_OIDC_ISSUER must be an http(s) URL, not {ISSUER!r}")
        PREFIX = issuer.path.rstrip("/")
    port = 0
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    server = http.server.ThreadingHTTPServer((BIND, port), Handler)
    if TLS_CERT:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(TLS_CERT, TLS_KEY)
        # The handshake happens on the connection's first read, in its own
        # thread, so a client that connects and says nothing blocks no other.
        server.socket = context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
    if ENTRA_TENANT:
        _new_entra_key()
        _entra_keys["foreign"] = _rsa_key()
    scheme = "https" if TLS_CERT else "http"
    BASE = f"{scheme}://{BIND}:{server.server_port}"
    if not ISSUER:
        ISSUER = BASE
    print(f"READY {server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
