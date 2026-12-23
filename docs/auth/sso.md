# SSO Guide

!!! info "Part of the `sso` module"
    SSO / SAML / OIDC is one of the optional modules -- present in the **full profile**, absent from the core one. A core deployment does not serve these routes. See [Modules and profiles](../getting-started/modules.md) for what each profile includes and how to run the full one.

The `sso` module adds Single Sign-On (SSO) through SAML 2.0, OpenID Connect (OIDC) and OAuth 2 providers; it is part of the full profile and, like every module, Apache-2.0. An administrator creates one **SSO configuration** per email domain; users of that domain then sign in through the identity provider (IdP) instead of with a password.

SSO sign-in needs `AUTH_PROVIDER=local`. When `AUTH_PROVIDER` is `cognito`, an SSO sign-in does
not sign the user in ([#707](https://github.com/Controlvar/controlvar/issues/707)).

!!! info "SAML sign-in starts from the dashboard"
    A SAML sign-in starts at the dashboard's **Sign in with SSO**, as an OIDC one does. A sign-in started from the identity provider's own portal is refused.

---

## Supported Providers

A configuration's `provider_type` is one of `saml`, `google`, `github`, `okta`, `microsoft`, `azure_ad` and `onelogin`.

| `provider_type` | Protocol | Signs in from | Groups for `role_mapping` |
|---|---|---|---|
| `okta` | OpenID Connect | the dashboard's **Sign in with SSO** | the `groups` claim of Okta's user info |
| `google` | OpenID Connect | the dashboard's **Sign in with SSO** | none |
| `github` | OAuth 2 | the dashboard's **Sign in with SSO** | none |
| `saml` | SAML 2.0 | the dashboard's **Sign in with SSO** (not the identity provider's portal) | the `groups` attribute of the assertion |
| `azure_ad` (Microsoft Entra ID, beta) | OpenID Connect | the dashboard's **Sign in with SSO** | the `groups` claim of the ID token: group object IDs |
| `microsoft`, `onelogin` | -- | **not supported yet** | -- |

The providers `microsoft` and `onelogin` are **not supported yet**: signing in through a configuration of one of those types is refused. `azure_ad` signs in the accounts of one Microsoft Entra ID tenant: see [Microsoft Entra ID](#microsoft-entra-id).

Google and GitHub send no groups, so a `role_mapping` has no effect on their sign-ins: see [Group-to-Role Mapping](#group-to-role-mapping).

---

## Overview

1. A user signs in from the dashboard, through a SAML 2.0, OIDC or OAuth 2 provider.
2. The platform checks what comes back: that an OIDC sign-in was started in this browser and its ID token, or that a SAML response is signed by the configured IdP and answers a sign-in started from the dashboard.
3. It takes an email address the provider vouches for, and accepts it only in the configuration's own domain.
4. It finds the account with that email address, or creates one (JIT provisioning), and applies `role_mapping`.

---

## What to Register with the Identity Provider

`PUBLIC_BASE_URL` is the origin users reach the service at, for example `https://app.example.com`. The URLs below are built from it, and an IdP compares them exactly, so set it before registering them.

| Provider | Register | Value |
|---|---|---|
| `okta`, `google`, `github` | the redirect URI (Okta: *Sign-in redirect URI*; Google: *Authorized redirect URI*; GitHub: *Authorization callback URL*) | `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/{provider_type}/callback`, e.g. `https://app.example.com/api/v1/auth/sso/oidc/google/callback` |
| `azure_ad` | the redirect URI of the app registration's *Web* platform | `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/azure_ad/callback` |
| `saml` | the ACS URL (Assertion Consumer Service; *Single sign-on URL* in Okta, *Reply URL* in Microsoft Entra ID) | `{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/acs`, where `config_id` is the `id` the configuration was created with |
| `saml` | the SP entity ID (*Audience URI* in Okta, *Identifier* in Microsoft Entra ID) | `{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/metadata` |
| `saml` | the SP metadata URL, for an IdP that reads metadata | the same URL as the SP entity ID |

When `PUBLIC_BASE_URL` is not set, the OIDC redirect URI is built from the request's own scheme and `Host` instead, which behind a proxy is usually not the URL the IdP has registered.

Each SAML configuration has its own entity ID and ACS URL, built from `PUBLIC_BASE_URL` and the configuration's `id`, never from the request, so two configurations never share them. They change when `PUBLIC_BASE_URL` changes, and a configuration deleted and created again has a new `id`: register the new values with the IdP.

The SP metadata document, `GET /api/v1/auth/sso/saml/{config_id}/metadata`, advertises the configuration's entity ID and ACS URL, the HTTP-POST binding, `WantAssertionsSigned="true"`, `AuthnRequestsSigned="false"` and the `emailAddress` name ID format, and no single logout service. It carries a `validUntil` two days ahead, so an IdP that re-reads the metadata fetches it again. It answers only while the configuration is active.

**SAML needs `PUBLIC_BASE_URL`.** Without it, the metadata and the ACS answer 501 in every environment, with a detail that starts `SAML single sign-on needs PUBLIC_BASE_URL`, and the API logs an error. That includes a staging or production deployment that sets `ALLOWED_HOSTS` and not `PUBLIC_BASE_URL`.

To set up a SAML configuration:

1. Create it with `is_active: false`; it needs none of the IdP's values yet. The response carries its `id`.
2. Register its ACS URL and SP entity ID, above, with the IdP.
3. Set the IdP's `entity_id`, `sso_url` and `x509_certificate`, and `is_active: true`, with `PUT /api/v1/auth/sso/configs/{config_id}`.

### Upgrading from `SAML_SP_ENTITY_ID` and `SAML_SP_ACS_URL`

These two settings are gone. A deployment that still sets either one, in the environment or in the API's `.env.dev`, `.env.test` or `.env.prod` file, starts, logs one warning at start-up for each one it finds, and does not read it. Register each SAML configuration's own ACS URL and SP entity ID, above, with its IdP.

---

## Trying it on the Docker Compose stack

`docker-compose.yml` starts the core profile, and its `api` service passes on only the variables it names, so a `PUBLIC_BASE_URL` set in the shell or in a `.env` file never reaches the API. Start the full profile with an override file that sets it. Save this next to `docker-compose.yml` as `compose.sso.yml`:

```yaml
services:
  api:
    environment:
      PUBLIC_BASE_URL: http://localhost:${FRONTEND_HOST_PORT:-3000}
```

Then start the stack with both files:

```{.bash skip reason="idp: the sign-in this stack is for needs an identity-provider tenant"}
EXPERIMENTLY_PROFILE=full docker compose -f docker-compose.yml -f compose.sso.yml up -d --wait
```

- `PUBLIC_BASE_URL` is the dashboard's address, `http://localhost:3000` with the default ports: the dashboard's container passes `/api/` on to the API, so the sign-in starts and ends there. Register `http://localhost:3000/api/v1/auth/sso/oidc/okta/callback` with the identity provider (for `okta`).
- `DASHBOARD_ORIGINS` is not needed: the dashboard is served from `PUBLIC_BASE_URL`.
- `ENVIRONMENT` stays `development`, the compose file's default, and the provider's `sso_url` must be `https`. The sign-in's cookie is `Secure`; Chrome accepts it from `http://localhost`.

The dashboard at `http://localhost:3000/login` then shows **Sign in with SSO**. Create the configuration as an administrator (below, with `http://localhost:8000` for `https://app.example.com`), and sign in with an address in its domain.

---

## Signing In from the Dashboard

When the API lists the `sso` module (`GET /api/v1/modules`), the dashboard's sign-in page shows **Sign in with SSO**. The user enters their **Work email** and chooses **Continue with SSO**; the dashboard sends only the email's domain.

1. The dashboard makes a random 32-byte secret, keeps it in the tab's `sessionStorage`, and navigates to `GET /api/v1/auth/sso/login?domain=<domain>&return_to=<dashboard origin>&handoff=<base64url SHA-256 of the secret>`.
2. The API finds the active configuration for the domain and redirects to its provider. An OIDC provider returns to the same callback it always has, `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/{provider}/callback`: nothing changes in the identity provider's registration. For SAML, the API sends the IdP's `sso_url` an unsigned authentication request (HTTP-Redirect binding) and keeps the dashboard origin and the hand-off hash itself; the IdP posts its response to the configuration's ACS URL.
3. The callback, or for SAML the ACS, redirects to `<dashboard>/sso/complete#code=<hand-off code>`. The code is valid for 60 seconds and is bound to the tab's secret. The access token itself never appears in a URL.
4. `/sso/complete` sends the code and the secret to `POST /api/v1/auth/sso/exchange` and receives the same session a password sign-in returns.

A browser's history keeps `/sso/complete#code=...`. That code expires after 60 seconds, and without the secret held by the tab that started the sign-in it cannot be exchanged.

A SAML sign-in started from the identity provider's own portal answers no sign-in started here, and is refused with `sso_unsolicited`. A domain with more than one active OIDC configuration cannot sign in until an administrator removes the extra ones; the API logs a warning naming them, and the user sees `sso_not_configured`.

### What the user sees when a sign-in fails

The browser returns to `<dashboard>/login?sso_error=<code>` and the sign-in page explains what happened. The identity provider's own error text is never shown, only its OAuth error code (for example `access_denied`).

| `sso_error` | When |
|---|---|
| `sso_expired` | the sign-in took more than 10 minutes |
| `sso_state` | the callback did not carry the cookie of a sign-in this browser started, or its `state` did not match; also a hand-off code that was refused; for SAML, a response to a sign-in that is not in progress here, was already used, or belongs to another configuration |
| `sso_unsolicited` | a SAML sign-in was started from the identity provider's portal, not from the dashboard |
| `sso_idp_error` | the provider returned an OAuth `error` (the page shows the code, e.g. `access_denied`), or a signed SAML response whose status was not Success (the page may show a code such as `authn_failed`) |
| `sso_email` | the provider sent no usable email address, or one longer than 100 characters |
| `sso_unverified` | the provider has not verified the email address (see [Accounts and email addresses](#jit-user-provisioning)) |
| `sso_domain` | the email address is not in the configuration's domain |
| `sso_account` | the account needs an administrator: more than one account has the email, the identity is already linked to another account, or the provider's identifier for the account (`sub`, or the SAML Name ID) is longer than 255 characters or not valid text; or the account is a superuser account, which signs in with a password. A superuser account with no password must have one set by another superuser (`PUT /api/v1/admin/users/{id}`) before it can sign in. |
| `sso_inactive` | the account is deactivated |
| `sso_not_configured` | no active configuration for the domain, or more than one; or the configuration was deactivated or deleted during the sign-in; for SAML, also no `PUBLIC_BASE_URL`, no `python3-saml`, or a configuration without `sso_url` |
| `sso_saml_only` | no longer sent; a link that still carries it shows a message to start again |
| `sso_failed` | anything else, including a provider that is not supported yet and a SAML response that does not pass a check below |
| `sso_rate_limited` | the dashboard's own code: the exchange was rate-limited |
| `sso_unreachable` | the dashboard's own code: the API could not be reached |
| `sso_timed_out` | the dashboard's own code: the sign-in request got no answer within its deadline (30 seconds); the page says "Sign-in did not finish: the API did not answer within 30 seconds. Try again in a moment." |

For `sso_failed`, `sso_account` and `sso_email` the page shows a Request ID when the API sent one; search the API log for it. A refusal in the callback or the ACS is logged at WARNING with its `sso_error`, status, detail and request ID, and an unexpected error at ERROR with its traceback. The API log writes the callback's query values (the provider's `code` and `state`, and anything else it sends) as `[redacted]`.

### Where the dashboard is: `DASHBOARD_ORIGINS`

`return_to` must be one of the dashboard origins the API accepts. These are:

- `DASHBOARD_ORIGINS`: optional, comma-separated or a JSON array, for example `https://app.example.com`. The first entry is the primary one.
- `PUBLIC_BASE_URL`'s origin.
- In `ENVIRONMENT=development` only: `http://localhost:3100` (`npm run dev`) and `http://localhost:3000` (the dashboard container).

The CORS list is not used here, because it also names the demo apps and any site running an SDK.

**Set `DASHBOARD_ORIGINS` when the dashboard is not served from `PUBLIC_BASE_URL`**, for example when `PUBLIC_BASE_URL` is `https://api.example.com` and the dashboard is `https://app.example.com`. Otherwise every dashboard sign-in is refused with 400. Every `DASHBOARD_ORIGINS` entry is also added to the CORS allow-list, so the dashboard's own API calls work from that origin. In staging and production, the API logs a warning at startup when `DASHBOARD_ORIGINS` is empty and `PUBLIC_BASE_URL`'s host starts with `api.`.

A callback that arrives without the sign-in's cookie, or with a cookie the API did not issue, cannot say which dashboard it came from. It is sent to the primary dashboard origin (the first `DASHBOARD_ORIGINS` entry, otherwise `PUBLIC_BASE_URL`'s origin) at `/login?sso_error=sso_state`. **Development only:** when neither `DASHBOARD_ORIGINS` nor `PUBLIC_BASE_URL` is set, there is no primary origin, and such a callback is answered with a JSON 400 instead of a redirect.

### Signing in without the dashboard

The older `GET /api/v1/auth/sso/oidc/{provider}/login` still works without `return_to`, for API and CLI callers. Its optional `org_domain` parameter is compared with the stored `org_domain` exactly, so pass it lower-case; without it, the first active configuration of that provider is used. Its callback answers JSON: `access_token`, `token_type`, `user_id`, `email`, `role` and `provider`.

**A SAML sign-in starts only from the dashboard.** The ACS always answers 303 to the dashboard, never JSON, so there is no SAML sign-in for API and CLI callers. A deactivated account is refused with `sso_inactive`, as the OIDC sign-in refuses it.

---

## API Endpoints

All paths are under `/api/v1`. Three of them, `GET /api/v1/auth/sso/login`, `POST /api/v1/auth/sso/exchange` and `POST /api/v1/auth/sso/saml/{config_id}/acs`, are **beta**: each is marked `x-stability: beta`, so its request and response may still change. The configuration endpoints need a signed-in user whose role is `admin`, or a superuser; any other signed-in user gets 403.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/v1/auth/sso/saml/{config_id}/metadata` | SP metadata XML to give to the IdP |
| `POST` | `/api/v1/auth/sso/saml/{config_id}/acs` | ACS: the IdP POSTs the SAML response here (HTTP-POST binding, form field `SAMLResponse`); it answers 303 to the dashboard |
| `GET` | `/api/v1/auth/sso/login` | Starts a dashboard sign-in, OIDC or SAML: `domain`, `return_to` and `handoff` are all required, and a missing or malformed one is a 400. Rate-limited to 30 a minute |
| `POST` | `/api/v1/auth/sso/exchange` | Exchanges a dashboard sign-in's hand-off code and secret for a session (`{access_token, token_type, user}`); rate-limited like the password login, 10 a minute |
| `GET` | `/api/v1/auth/sso/oidc/{provider}/login` | Starts an OIDC sign-in for API and CLI callers (the callback answers JSON) |
| `GET` | `/api/v1/auth/sso/oidc/{provider}/callback` | The OIDC redirect URI registered with the provider |
| `POST` | `/api/v1/auth/sso/configs` | Create an SSO configuration (admin only) |
| `GET` | `/api/v1/auth/sso/configs` | List SSO configurations (admin only) |
| `GET` | `/api/v1/auth/sso/configs/{config_id}` | Retrieve an SSO configuration (admin only) |
| `PUT` | `/api/v1/auth/sso/configs/{config_id}` | Update an SSO configuration; only the fields sent are changed (admin only) |
| `DELETE` | `/api/v1/auth/sso/configs/{config_id}` | Delete an SSO configuration (admin only) |

A configuration is returned without its `client_secret`.

---

## Creating an SSO Configuration

The examples use `https://app.example.com` for `PUBLIC_BASE_URL` and an administrator's access token in `$ADMIN_TOKEN`. Sign in as an administrator to get one:

```{.bash skip reason="fragment: the address, the email and the password are your deployment's"}
ADMIN_TOKEN=$(curl -s -X POST https://app.example.com/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@example.com", "password": "your-password"}' | jq -r .access_token)
```

### Configuration Fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `org_name` | `string` | Yes | Human-readable organization name |
| `org_domain` | `string` | Yes | The email domain this configuration signs in, e.g. `acme.com`. See below |
| `provider_type` | `string` | Yes | `saml`, `google`, `github`, `okta` or `azure_ad` (`microsoft` and `onelogin` are accepted but not supported yet) |
| `entity_id` | `string` | Yes | SAML: the IdP's entity ID, which must equal the `Issuer` of its assertions. OIDC and OAuth 2: the **client ID** |
| `sso_url` | `string` | SAML, Okta, `azure_ad` | SAML: the IdP's single sign-on URL. Okta: the authorization server, e.g. `https://acme.okta.com/oauth2/default`. `azure_ad`: `https://login.microsoftonline.com/<directory (tenant) ID>/v2.0`. Not used by `google` and `github`. Must be `https` |
| `x509_certificate` | `string` | SAML | The IdP's signing certificate, base64, with or without the `BEGIN`/`END CERTIFICATE` lines |
| `client_secret` | `string` | OIDC, OAuth 2 | The client secret. Never returned by the API |
| `role_mapping` | `object` | No | IdP group name to platform role; default `{}`. See [Group-to-Role Mapping](#group-to-role-mapping) |
| `is_active` | `boolean` | No | Default `true`. `false` stops every sign-in through this configuration |
| `is_enforced` | `boolean` | No | Default `false`. Stored and returned, but it has no effect: password sign-in is not blocked |

`org_domain` is stored normalised: surrounding spaces and a leading `@` removed, lower-cased, so `" @Acme.COM"` is stored as `acme.com`. There is one configuration per domain: creating a second configuration for a domain, or changing a configuration's `org_domain` to another configuration's, is refused with 409 `An SSO configuration already exists for this domain`, whatever the case or spacing of either. An `org_domain` that is empty once normalised is refused with 400 `org_domain is required`.

`client_secret` is stored encrypted, with a key derived from `SECRET_KEY`. It can be at most 1024 characters: a longer one is refused with 400 `client_secret is longer than 1024 characters`. After `SECRET_KEY` changes, enter each OIDC configuration's client secret again: until then its sign-ins end with `sso_failed`.

A configuration written by an earlier release keeps its `org_domain` as it was typed until an update sets `org_domain`; sign-in already compares it normalised.

### SAML Configuration

```{.bash skip reason="idp: needs a SAML identity provider's entity ID and certificate"}
curl -X POST https://app.example.com/api/v1/auth/sso/configs \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "org_name": "Acme Corp",
    "org_domain": "acme.com",
    "provider_type": "saml",
    "entity_id": "http://www.okta.com/exk1234567890",
    "sso_url": "https://acme.okta.com/app/acme_controlvar/exk1234567890/sso/saml",
    "x509_certificate": "MIIC...",
    "role_mapping": {
      "controlvar-admins": "admin",
      "developers": "developer",
      "analysts": "analyst"
    }
  }'
```

The response carries the configuration's `id`: the ACS URL to register is `https://app.example.com/api/v1/auth/sso/saml/<id>/acs`, and the SP entity ID `https://app.example.com/api/v1/auth/sso/saml/<id>/metadata`.

A SAML configuration can be active only with the IdP's `entity_id`, `sso_url` and `x509_certificate`. Creating one, or an update that leaves one, active without any of them answers 400 in every environment, naming each one missing (`missing: sso_url, x509_certificate`), and nothing is saved. An empty value is missing. An inactive SAML configuration saves without them.

A SAML configuration's `sso_url` must be `https` when it is saved: creating one, or an update that sets `sso_url` or `provider_type`, with another scheme is answered 400 `SAML single sign-on URL must use https; check this SSO configuration's sso_url`, in every environment except `test`. An update that sends neither, such as one that changes only `org_name` or `is_active`, is not checked, so a configuration stored earlier with an `http` URL can still be renamed or switched off.

### OIDC Configuration

```{.bash skip reason="idp: needs a Google OAuth client"}
curl -X POST https://app.example.com/api/v1/auth/sso/configs \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "org_name": "Acme Corp",
    "org_domain": "acme.com",
    "provider_type": "google",
    "entity_id": "123456789-abc.apps.googleusercontent.com",
    "client_secret": "GOCSPX-..."
  }'
```

---

## Provider-Specific Setup

### Okta (OIDC)

1. In Okta, create an **OIDC - OpenID Connect** app integration of type **Web Application**, with the **Authorization Code** grant.
2. Set the **Sign-in redirect URI** to `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/okta/callback`.
3. Create the configuration with `provider_type: "okta"`, the **Client ID** as `entity_id`, the **Client secret** as `client_secret`, and the authorization server's URL as `sso_url`: `https://acme.okta.com/oauth2/default` for the default custom authorization server, or `https://acme.okta.com/oauth2` for the org authorization server. The ID token's `iss` must be that URL (the org URL, `https://acme.okta.com`, for the org authorization server).
4. For `role_mapping`, configure the authorization server to put a `groups` claim in the user info; the sign-in asks for the `groups` scope.

### Google Workspace (OIDC)

1. In Google Cloud, create an OAuth client ID of type **Web application** (**APIs & Services → Credentials**).
2. Add the authorized redirect URI `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/google/callback`.
3. Create the configuration with `provider_type: "google"`, the **Client ID** as `entity_id` and the **Client secret** as `client_secret` (see [OIDC Configuration](#oidc-configuration)).

Only accounts of the Google Workspace domain that equals `org_domain` can sign in: a personal Google account is refused. Google sends no groups, so every new account is a `viewer`.

### GitHub (OIDC)

GitHub is OAuth 2, not OpenID Connect; it has no ID token.

1. In GitHub, create an OAuth App (**Settings → Developer settings → OAuth Apps**, for a user or an organization).
2. Set the **Authorization callback URL** to `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/github/callback`.
3. Create the configuration with `provider_type: "github"`, the **Client ID** as `entity_id` and a client secret as `client_secret`.

The email address is taken from GitHub's list of the user's verified addresses (see below), not from the public profile. GitHub sends no groups or teams, so every new account is a `viewer`.

### Microsoft Entra ID

Beta. `provider_type` `azure_ad` is Microsoft Entra ID over OpenID Connect. Its tests use a local stand-in for Microsoft Entra ID, not a real tenant. A configuration signs in the accounts of one tenant.

1. In Microsoft Entra ID, register an application for the accounts of your own directory only (single tenant).
2. Add the redirect URI `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/azure_ad/callback` to its *Web* platform.
3. Create a client secret and copy its **Value**.
4. Add the `email` and `xms_edov` optional claims to the ID token, under the application's **Token configuration**. For `role_mapping`, also add the groups claim to the ID token there.
5. Create the configuration with `provider_type: "azure_ad"`, the **Application (client) ID** as `entity_id`, `https://login.microsoftonline.com/<Directory (tenant) ID>/v2.0` as `sso_url`, and the secret's **Value** as `client_secret`.

```{.bash skip reason="idp: needs a Microsoft Entra ID tenant and an app registration in it"}
curl -X POST https://app.example.com/api/v1/auth/sso/configs \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "org_name": "Acme Corp",
    "org_domain": "acme.com",
    "provider_type": "azure_ad",
    "entity_id": "<Application (client) ID>",
    "sso_url": "https://login.microsoftonline.com/<Directory (tenant) ID>/v2.0",
    "client_secret": "<Value of the client secret>",
    "role_mapping": {"<Object ID of a group>": "developer"}
  }'
```

Saving any other `sso_url` is answered 400, in every environment: `common`, `organizations` and `consumers`, the tenant of Microsoft personal accounts, a domain name in place of the tenant ID, and another cloud's address. So is an `entity_id` that is not a GUID, and a configuration without `client_secret`. `sso_url` and `entity_id` are stored lower-cased. A stored `sso_url` or `entity_id` in any other form, upper case or one an earlier release saved, starts no sign-in (`sso_failed`) until the configuration is saved again.

The ID token's signature is checked against the signing keys Microsoft publishes for the tenant: a token signed with any other key is refused with `sso_failed`. The API fetches the tenant's keys from `login.microsoftonline.com` at each sign-in.

The ID token's `iss` must be `https://login.microsoftonline.com/<tenant ID>/v2.0` and its `tid` that tenant ID, both the configured tenant's. A personal Microsoft account and an account of another tenant are refused with `sso_failed`, and a guest of the tenant with `sso_account`.

The email address is the ID token's `email`, taken only when `xms_edov` is `true`: Microsoft Entra ID's statement that the tenant has verified the email's domain. Otherwise the sign-in is refused with `sso_unverified`.

`role_mapping` keys are group object IDs, not group names. The groups come from the ID token, never from another request to Microsoft. An account in more groups than the token can carry gets none in it: the API logs a warning and an existing account keeps its role.

---

## JIT User Provisioning

Users who authenticate via SSO for the first time are provisioned with a platform account automatically. There is no setting to turn this off; to stop sign-ins through a configuration, set its `is_active` to `false`.

A sign-in is accepted only for an email address in the configuration's `org_domain`, exactly: `bob@acme.com` for `acme.com`, but not `bob@eu.acme.com` or `bob@acme.io`. Use one configuration per domain. The comparison ignores case and surrounding spaces. An existing account is matched by email address, ignoring case; if more than one account matches, the sign-in is refused. Single sign-on does not sign in superuser accounts; they sign in with a password.

The email address must be one the identity provider has verified:

| Provider | Where the email comes from | Required |
|---|---|---|
| Okta | the ID token's `email` | `email_verified` is `true` (the JSON boolean, or the string `"true"`) |
| Google | the ID token's `email` | `email_verified` is `true` (the JSON boolean, or the string `"true"`), and `hd` (the Google Workspace domain) equals the email's domain. A personal Google account has no `hd`, so it cannot sign in. |
| GitHub | `GET /user/emails` | a verified address in `org_domain`: the primary one if it is in the domain, otherwise the only one in the domain. The public profile email is not used. |
| Microsoft Entra ID | the ID token's `email` | `xms_edov` is `true` (the JSON boolean only), and the account is not a guest of the tenant |
| SAML | the Name ID if it contains `@`, otherwise the `email` attribute, otherwise the `emailaddress` claim | the assertion's signature (see [SAML Assertion Validation](#saml-assertion-validation)) |

For Okta, Google and Microsoft Entra ID, the user info's `sub` must also equal the ID token's.

An account already linked to the same identity under a different email address is not reused: that sign-in is refused, and an administrator resolves it.

A new account is created with no password and these fields; an existing account's name is not changed by a sign-in:

| Platform Field | SAML Source | OIDC / OAuth 2 Source |
|----------------|-------------|-------------|
| `email` | as above, lower-cased | as above, lower-cased |
| `first_name` | the `firstName` attribute | the user info's `given_name`, else the first word of `name` |
| `last_name` | the `lastName` attribute | the user info's `family_name`, else the rest of `name` |
| `role` | from the `groups` attribute via `role_mapping`, else `viewer` | from the user info's `groups` (Microsoft Entra ID: the ID token's) via `role_mapping`, else `viewer` |

A `first_name` or `last_name` longer than 100 characters is shortened to its first 100. An email address longer than 100 characters, the most an account can hold, is never shortened: the sign-in is refused with `sso_email`.

### Upgrading

After upgrading from an earlier release, review the accounts created by SSO sign-in (accounts with no password set) and their roles, and remove any you do not recognise.

---

## Group-to-Role Mapping

The `role_mapping` field maps the group names the IdP sends to platform roles.

```json
{
  "role_mapping": {
    "controlvar-admins": "admin",
    "developers":          "developer",
    "data-analysts":       "analyst",
    "contractors":         "viewer"
  }
}
```

Rules:

- The values are `admin`, `developer`, `analyst` and `viewer`, in any case.
- Keys are matched exactly, including case, against the group names the IdP sends.
- The user's groups are read in the order the IdP sends them, and the **first** one that has a mapping decides the role. It is not the highest-privilege one, and the order of `role_mapping` does not matter.
- A new user in no mapped group receives the `viewer` role.
- An existing user's role changes only when one of their groups is in the mapping. A sign-in with no mapped group leaves the role as it is, so removing someone from every mapped group does not demote them: to demote someone through SSO, map one of their groups to `viewer`. Superuser status is never changed by a sign-in.
- A role changed in the dashboard (Admin → Users → Edit) lasts until the user's next sign-in through a group in `role_mapping`, which replaces it.
- Groups come from SAML assertions, from Okta and from Microsoft Entra ID, which sends group object IDs. Google and GitHub send none, so for them the mapping never applies: new users are `viewer`, and existing users keep their role.

---

## Security

### State Tokens and CSRF Protection

Starting an OIDC sign-in sets a signed, `HttpOnly`, `SameSite=Lax` cookie, `__Host-experimently_oidc`, in the browser that started it, and sends the provider a random `state` and a PKCE S256 challenge. The callback is accepted only with that cookie and the `state` inside it, so a callback link made in another browser -- an attacker's own login -- is refused before its code is exchanged. The cookie also carries the PKCE verifier, so an intercepted code cannot be redeemed without it. The sign-in expires after 10 minutes. The cookie is kept 5 minutes longer, so a callback that arrives late still carries it and is reported as expired (`sso_expired`) rather than as a sign-in from another browser. Every callback expires the cookie, and the provider refuses a second use of a code. The API keeps no sign-in state of its own, so any API task can finish a sign-in another one started.

The login also sends a `nonce`, and the ID token in the token endpoint's response must carry it, together with this client in `aud`, the provider's own `iss`, and an `exp` that has not passed. Except for Microsoft Entra ID, the ID token's signature is not checked. It comes straight from the token endpoint over TLS, which OpenID Connect Core §3.1.3.7 allows in place of a signature check. For the same reason, every provider endpoint must use `https`: an Okta configuration whose `sso_url` is not `https` is refused when it is created or updated (400) and at sign-in, in every environment except `test`. (`google` and `github` do not use `sso_url`, and it is not checked for them.) GitHub is OAuth 2, not OpenID Connect, and has no ID token.

Because the cookie is `Secure`, serve the API over HTTPS. Browsers that treat `http://localhost` as a secure context (Chrome and Firefox do) also accept it there, for development.

The cookie and the dashboard's hand-off code are signed with keys derived from `SECRET_KEY`.

### SAML Assertion Validation

SAML needs the `python3-saml` library, which the full profile's image installs from `modules/requirements.lock`. Before a response signs anyone in, the ACS checks:

- a signature on the response or on the assertion, made with the configured `x509_certificate`; a SHA-1 signature or digest is refused;
- the `Issuer` equals the configuration's `entity_id`;
- the response's `InResponseTo` names a sign-in started from the dashboard for this configuration, less than 10 minutes ago, and not used before: each sign-in is accepted once;
- each `AudienceRestriction` names the configuration's SP entity ID, and there is at least one;
- each bearer `SubjectConfirmationData` carries the same `InResponseTo`, a `Recipient` equal to the configuration's ACS URL and a `NotOnOrAfter`;
- the `Destination`, when present, equals the ACS URL;
- `NotBefore` and `NotOnOrAfter`, with 5 minutes of clock skew allowed on the `Conditions` and none on the `SubjectConfirmationData`.

Until the signature has been checked, every refusal is `sso_failed`. The reason is in the API log.

Only the HTTP-POST binding is accepted. Sign-in is SP-initiated: `GET /api/v1/auth/sso/login` sends the authentication request, and a response that answers none is refused (`sso_unsolicited`). No cookie is needed when the IdP posts the response back: the hand-off code is bound to the secret the starting tab holds.

Without `python3-saml`, the ACS answers 501 in every environment and the dashboard does not start a SAML sign-in (`sso_not_configured`). The metadata also answers 501, except in `ENVIRONMENT=development` and `test`, where a minimal document is served.

An identity provider vouches for its users: whoever administers the IdP that a configuration names can sign in as any account whose email address is in the configuration's domain, except a superuser account. Create a configuration only for an IdP your organisation runs.

### Certificate Rotation

The configuration holds one certificate. When the IdP switches to a new signing certificate, update `x509_certificate` with `PUT /api/v1/auth/sso/configs/{config_id}` at the same time; assertions signed with the other certificate are refused until the two agree.

---

## Environment Variables

| Variable | What it does |
|---|---|
| `PUBLIC_BASE_URL` | The origin users reach the service at, e.g. `https://app.example.com`. The OIDC redirect URI and each SAML configuration's entity ID and ACS URL are built from it; see [What to Register](#what-to-register-with-the-identity-provider). Without it SAML answers 501. Staging and production refuse to start without it or `ALLOWED_HOSTS` |
| `DASHBOARD_ORIGINS` | Where a dashboard sign-in may return to, when that is not `PUBLIC_BASE_URL`; see [`DASHBOARD_ORIGINS`](#where-the-dashboard-is-dashboard_origins) |
| `SECRET_KEY` | Signs the sign-in cookie and the hand-off code (through derived keys), and sessions |
| `ENVIRONMENT` | `development` adds the `localhost` dashboard origins and serves the SAML metadata without `python3-saml`; `test` also serves that metadata and allows `http` provider endpoints |

There are no environment variables for a provider's client ID or secret: they are fields of the configuration. The `OIDC_GOOGLE_*`, `OIDC_GITHUB_*` and `OIDC_MICROSOFT_*` settings exist but nothing reads them.

```{.bash skip reason="fragment: deployment settings; the values are examples"}
PUBLIC_BASE_URL=https://app.example.com
```

---

## Troubleshooting

### The identity provider refuses the redirect URI (`redirect_uri_mismatch`)

- The redirect URI registered with the provider must be exactly `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/{provider_type}/callback`. Check `PUBLIC_BASE_URL`: no path and no trailing slash.

### Every dashboard sign-in answers 400 "return_to is not a dashboard origin this API accepts"

- The dashboard's origin is neither `PUBLIC_BASE_URL`'s origin nor listed in `DASHBOARD_ORIGINS`. Set `DASHBOARD_ORIGINS` to the origin shown in the browser's address bar, with no path and no trailing slash, for example `https://app.example.com`.

### "OIDC sign-in was not started in this browser, or its cookie was not sent" (`sso_state`)

- The callback arrived at a different host from the one the sign-in started on. The cookie belongs to one host: the login and the callback must both be on `PUBLIC_BASE_URL`'s host.
- The browser blocked the cookie, or the API is served over plain `http` from a host other than `localhost`: the cookie is `Secure`.
- The same message, or "OIDC state does not match this browser's sign-in", when the callback link was opened in another browser, or opened twice.

### "OIDC sign-in expired; start it again" (`sso_expired`)

- More than 10 minutes passed between starting the sign-in and returning from the provider.

### "OIDC provider endpoints must use https; check this SSO configuration's sso_url"

- An Okta configuration's `sso_url` is `http://`. Use the `https` URL of the authorization server.
- Creating or updating an Okta configuration with an `sso_url` that is not `https` is answered 400 with this message.

### "SAML single sign-on URL must use https; check this SSO configuration's sso_url"

- Creating or updating a SAML configuration with an `sso_url` that is not `https` is answered 400 with this message. Use the https single sign-on URL your IdP gives.

### "OIDC ID token was not accepted (iss)"

- Okta: `sso_url` is not the authorization server that issued the token. For the default custom server it is `https://acme.okta.com/oauth2/default`; for the org server, `https://acme.okta.com/oauth2`. The other reasons in brackets are `missing`, `malformed`, `aud`, `azp`, `exp` and `nonce`; for `aud`, check that `entity_id` is the client ID.
- Microsoft Entra ID: the account signed in at a tenant other than the one `sso_url` names, or is a personal Microsoft account. `tid` in brackets means the same.

### "This single sign-on provider is not supported yet"

- The configuration's `provider_type` is `microsoft` or `onelogin`. Use a supported provider type: `okta`, `google`, `github`, `azure_ad` or `saml`.

### "The identity provider has not verified this account's email address" (`sso_unverified`)

- Okta or Google sent `email_verified` other than `true`, or GitHub has no verified address in `org_domain` (or more than one, none of them primary).
- Microsoft Entra ID sent `xms_edov` other than `true`: add the `xms_edov` optional claim to the ID token, and check that the tenant has verified the email's domain.

### "A Microsoft Entra ID configuration needs entity_id, …"

- Creating or updating an `azure_ad` configuration is answered 400 with this message unless `entity_id` is the application (client) ID, `sso_url` is `https://login.microsoftonline.com/<directory (tenant) ID>/v2.0`, and it has a `client_secret`. The same message, as `sso_failed`, at sign-in for a stored `sso_url` or `entity_id` in any other form, such as one an earlier release saved: save the configuration again.

### "Microsoft Entra ID signed in a guest of this tenant; …" (`sso_account`)

- The account is a guest in the tenant, whose own account is elsewhere. Only the tenant's own accounts sign in.

### "OIDC ID token was not accepted (keys)"

- Microsoft Entra ID: the API could not fetch the tenant's signing keys, or what it fetched held none. Allow outbound HTTPS from the API to `login.microsoftonline.com`. If the API reaches the internet through a proxy, allow that host there, and make sure the API trusts the certificate authority of any proxy that inspects TLS.

### "OIDC ID token was not accepted (signature)"

- Microsoft Entra ID: the API accepts an ID token only when it is signed with a key Microsoft publishes for the tenant that `sso_url` names. Add the optional claims under the application's **Token configuration**; do not give the application a claims-mapping policy or a signing key of its own.

### Every Microsoft Entra ID sign-in ends with `sso_failed`

- Set `client_secret` to the client secret's **Value**, not its **Secret ID**. A client secret expires: create a new one and update `client_secret`.
- For a refused ID token, the reason is in brackets in the API log: see the entries for `(keys)`, `(signature)` and `(iss)` above.

### A Microsoft Entra ID sign-in does not come back from Microsoft

- `entity_id` must be the application's **Application (client) ID**, not its **Object ID**.
- The application's *Web* platform must have the redirect URI `{PUBLIC_BASE_URL}/api/v1/auth/sso/oidc/azure_ad/callback` exactly, with the API's `PUBLIC_BASE_URL`.
- Check the application's API permissions and admin consent, and, if it requires users to be assigned to it, that the user is.

### "This account's email is not in the domain this single sign-on is configured for" (`sso_domain`)

- The email's domain is not exactly `org_domain` (a subdomain is a different domain), or a Google account's Workspace domain (`hd`) is not the email's domain.

### "An SSO configuration already exists for this domain"

- Another configuration has the same `org_domain`, ignoring case, surrounding spaces and a leading `@`. List the configurations and update or delete that one.

### "The SAML response was refused" (`sso_failed`)

The ACS refused the response. The user sees `sso_failed` with a Request ID; the API log line `SAML response refused:` for that request ID names the check that failed. Check, in this order:

- `x509_certificate` is the IdP's current signing certificate, and the IdP signs the response or the assertion with SHA-256.
- `entity_id` is exactly the `Issuer` the IdP sends.
- The IdP posts to the configuration's own ACS URL and sends its SP entity ID as the audience, as the metadata names them. After a change of `PUBLIC_BASE_URL`, or for a configuration created again, register the new values.
- The assertion is not encrypted: turn assertion encryption off at the IdP.
- The API's clock is right: more than 5 minutes of skew fails.

### "SAML single sign-on needs PUBLIC_BASE_URL: …"

- `PUBLIC_BASE_URL` is not set, so the metadata and the ACS answer 501, in every environment. Set it to the URL users reach the service at, restart the API, and register each SAML configuration's ACS URL and SP entity ID with its IdP.

### "An active SAML configuration needs the identity provider's entity_id, sso_url and x509_certificate; missing: …"

- The configuration was saved active without the values named after `missing:`. Save it with `is_active: false` until the IdP has given them; see [What to Register](#what-to-register-with-the-identity-provider).

### A warning at start-up names `SAML_SP_ENTITY_ID` or `SAML_SP_ACS_URL`

- The setting is still set, in the environment or the API's `.env.dev`, `.env.test` or `.env.prod` file, and is ignored: each SAML configuration's values come from `PUBLIC_BASE_URL`. Remove it.

### "This SAML response answers no sign-in started here: start it from the dashboard" (`sso_unsolicited`)

- The user started the sign-in from the identity provider's portal or app tile. Start it from the dashboard's **Sign in with SSO**. To keep the tile, point it at the dashboard's sign-in page.
- An IdP whose Name ID is not an email address (Entra's SAML default is the user principal name) gets `sso_email` instead: send the email address as the Name ID, or as an `email` attribute.

### "SAML single sign-on is not available in this deployment: …"

- `python3-saml` is not installed, or cannot be imported, so the ACS answers 501 and the dashboard does not start a SAML sign-in, in every environment. The full profile's image installs it; a hand-built environment needs it from `modules/requirements.txt`, and it needs the `xmlsec1` and `libxml2` libraries.

### "SSO config '…' is not active"

- The SAML configuration's `is_active` is `false`; its ACS and metadata answer 404.

### A user has the wrong role

- Check that the `role_mapping` keys exactly match the group names the IdP sends, including case. Use a SAML tracer browser extension to see a SAML assertion's `groups`.
- The first of the user's groups that has a mapping decides, in the order the IdP sends them.
- An existing user whose groups match nothing keeps their role.
- Google and GitHub send no groups.

### A domain's users are not offered SSO

- `org_domain` must be exactly the domain part of their email address; there are no wildcards.
- The configuration must be active (`is_active: true`): `GET /api/v1/auth/sso/configs/{config_id}`.
- A SAML configuration also needs `PUBLIC_BASE_URL`, `python3-saml` and its `sso_url`; without any of them the user sees `sso_not_configured`, and the API log says which.
