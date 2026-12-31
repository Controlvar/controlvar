# API Endpoints Documentation

This document describes the API's main endpoints, with examples. Every route is listed in the API's own reference at `/api/v1/docs`.

## Authentication and Authorization

### Overview
The API uses two types of authentication:
1. OAuth2 Bearer tokens for user authentication
2. API keys for client applications

The examples on this page run in one terminal, in order, against the
[Quick Start](../getting-started/quick-start.md) stack. Each uses the shell variables set by
the ones before it (`$TOKEN`, `$KEY`, `$EXP_ID`).

### OAuth2 Authentication

**1. Obtain an access token.** `POST /api/v1/auth/token` takes a form. With
`AUTH_PROVIDER=local` (the default) its `username` is the account's email address. This
signs in as the Quick Start stack's administrator and saves the token in `$TOKEN`:

```{.bash exec}
TOKEN=$(curl -s -X POST "http://localhost:8000/api/v1/auth/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d 'username=admin@demo.com&password=Demo1234!' | jq -r .access_token)
```

**2. Use the access token:**

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/users/me" \
  -H "Authorization: Bearer $TOKEN" | jq .email
```
<!-- expect: "admin@demo.com" -->

It prints `"admin@demo.com"`. If it prints `null`, the sign-in failed and `$TOKEN` holds
no token.

### API Key Authentication

API keys are used by client applications for the tracking and feature flag evaluation
endpoints. A key that carries the `mcp:read` scope can also list feature flags and
experiments and read an experiment and its results (see
[Scopes](../security/api-keys.md#scopes)).

**1. Obtain an API key.** Any signed-in user can create one, whatever their role (see
[API Keys](../security/api-keys.md)), and an API key writes tracking data. The full key is
shown only in this response. This
creates one and saves it in `$KEY`:

```{.bash exec}
KEY=$(curl -s -X POST "http://localhost:8000/api/v1/api-keys" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "My application"}' | jq -r .key)

printf '%s\n' "${KEY:0:5}"
```
<!-- expect: eptk_ -->

It prints `eptk_`, the start of every key.

**2. Use the API key:**

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/feature-flags/user/123" \
  -H "X-API-Key: $KEY" | jq .
```
<!-- expect: "new_dashboard_ui": true -->
<!-- expect: "beta_features": true -->

It prints each flag's answer for user `123`; on the Quick Start stack both of its flags are
on for that user: `"new_dashboard_ui": true` and `"beta_features": true`.

### Authorization Levels
1. **Regular Users**:
   - Can access their own data
   - Cannot access admin endpoints

   - Feature flags are by permission, not ownership: ADMIN and DEVELOPER may read, create,
     change and delete any flag; ANALYST and VIEWER may read any flag and, by their role,
     change none. In the full profile a custom role or direct grant can add
     `feature_flag (create)`, `(update)` or `(delete)`, and then admits any flag
   - Experiments: reading an experiment and its results under
     `/api/v1/experiments/{experiment_id}` needs the role's READ on experiments (all four
     roles hold it); who owns the experiment is not considered. ADMIN and DEVELOPER may create
     experiments, clone any experiment, and update, start, pause, complete, archive,
     unarchive or annotate (`metadata`) any experiment, schedule any experiment, record a
     decision on any experiment (beta), and
     delete any experiment in DRAFT. ANALYST and VIEWER change no experiment by their role, including
     one they own. In the full profile a custom role or direct grant can add these:
     `experiment (create)` creates and clones, `experiment (update)` updates, starts,
     pauses, completes, archives, unarchives, annotates, schedules and records a decision
     (beta), and `experiment (delete)` deletes a draft

2. **Superusers**:
   - Can access all user data
   - Can manage all experiments
   - Can access admin endpoints
   - Can create other users
   - Can erase one app user's data (beta)

## Usage Examples

### 1. User Registration and Authentication

!!! note "Cognito only"
    The password-reset and token-refresh endpoints (`POST /api/v1/auth/forgot-password`,
    `/reset-password` and `/refresh`) are available only when `AUTH_PROVIDER=cognito`.
    The sign-up and confirmation endpoints (`POST /api/v1/auth/signup` and `/confirm`)
    also need `COGNITO_SELF_SIGNUP_ENABLED=true`; without it they answer 404 and an
    administrator creates users ([Adding a user](../cognito_integration.md#adding-a-user)).
    With any other provider, including the default `local`, all five answer 404. With
    `local`, sign in with `POST /api/v1/auth/login`; an administrator creates accounts
    and resets passwords.

    The dashboard signs in with Cognito through the Hosted UI when
    `COGNITO_DOMAIN` is set (beta: tested against a stand-in, not a real user pool). Sign in through the API with
    `POST /api/v1/auth/token`. SSO sign-in needs `AUTH_PROVIDER=local`.

Step 1: Register a new user:

Only with `COGNITO_SELF_SIGNUP_ENABLED=true` and a user pool that allows self sign-up; otherwise see [Adding a user](../cognito_integration.md#adding-a-user).

```{.bash skip reason="idp: needs a Cognito user pool that allows self sign-up"}
curl -X POST "http://localhost:8000/api/v1/auth/signup" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "john.doe",
    "email": "john@example.com",
    "password": "SecurePass123!",
    "given_name": "John",
    "family_name": "Doe"
  }'
```

Step 2: Confirm registration:

```{.bash skip reason="idp: needs the code Cognito sent to the new user"}
curl -X POST "http://localhost:8000/api/v1/auth/confirm" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "john.doe",
    "confirmation_code": "123456"
  }'
```

Step 3: Login to get access token:

```{.bash skip reason="idp: signs in the Cognito user the two steps above create"}
curl -X POST "http://localhost:8000/api/v1/auth/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d 'username=john.doe&password=SecurePass123!'
```

With the default `local` provider, sign in as in [OAuth2 Authentication](#oauth2-authentication)
above.

### 2. Managing Experiments

Step 1: List experiments:

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/experiments/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" | jq -r '.items[].name'
```
<!-- expect: Checkout Button Color -->

On the Quick Start stack it prints its three demo experiments, among them
`Checkout Button Color`.

Step 2: Create a new experiment. It needs at least one variant and one metric, though a
visual experiment (one sent with `visual_config`) may be created without metrics, and
`experiment_type` is `a_b`, `mv`, `split_url` or `bandit`. `key` is what the tracking API
and the SDKs call it by:

```{.bash exec}
EXP=$(curl -s -X POST "http://localhost:8000/api/v1/experiments/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Button Color Test",
    "key": "button_color_test",
    "description": "Testing different button colors",
    "hypothesis": "Red buttons will have higher click rates",
    "experiment_type": "a_b",
    "variants": [
      {"name": "control", "is_control": true, "traffic_allocation": 50, "configuration": {"color": "blue"}},
      {"name": "red", "traffic_allocation": 50, "configuration": {"color": "red"}}
    ],
    "metrics": [{"name": "Purchase", "event_name": "purchase", "is_primary": true}],
    "targeting_rules": {
      "logical_operator": "AND",
      "groups": [
        {
          "logical_operator": "AND",
          "conditions": [
            {"attribute": "country", "operator": "in", "value": ["US", "CA"]},
            {"attribute": "browser", "operator": "in", "value": ["chrome", "firefox"]}
          ]
        }
      ]
    }
  }')
EXP_ID=$(jq -r .id <<<"$EXP")

jq '{key, status, experiment_type}' <<<"$EXP"
```
<!-- expect: "key": "button_color_test" -->
<!-- expect: "status": "draft" -->
<!-- expect: "experiment_type": "a_b" -->

Each metric's `name` may appear once in an experiment, compared exactly: case and spaces
count, so `Revenue` and `revenue` are two metrics. A list that repeats a name answers 422 at
`["body", "metrics"]`, and nothing is written. The `msg` gives the 0-based positions of the
first repeated pair and never the name, for example `duplicate metric name; each name may
appear once per experiment (first seen at metrics[0], repeated at metrics[2])`.
`PUT /api/v1/experiments/{experiment_id}` gives the same answer, and refuses an empty
`metrics` list with 422 as a create does; leaving `metrics` out, or sending `null`, leaves the
metrics as they are.

A new experiment is a `draft`. Its dates are not part of the create request: schedule it
with `PUT /api/v1/experiments/{experiment_id}/schedule`, or start it now:

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/experiments/$EXP_ID/start" \
  -H "Authorization: Bearer $TOKEN" | jq -r .status
```
<!-- expect: active -->

It prints `active`.

Step 3: Get experiment results. The path takes the experiment's id, a UUID:

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/experiments/$EXP_ID/results" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" | jq '{experiment_name, status, variants: [.metrics[0].variants[] | {variant_name, sample_size}]}'
```
<!-- expect: "experiment_name": "Button Color Test" -->
<!-- expect: "status": "active" -->
<!-- expect: "variant_name": "control" -->
<!-- expect: "variant_name": "red" -->
<!-- expect: "sample_size": 0 -->

Nobody is assigned yet, so each variant's `sample_size` is `0`.

### 3. Feature Flag Management

Step 1: List feature flags:

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/feature-flags/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" | jq -r '.items[].key'
```
<!-- expect: beta_features -->

On the Quick Start stack it prints its two demo flags, `new_dashboard_ui` and
`beta_features`.

Step 2: Create a feature flag:

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/feature-flags/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "key": "new_checkout_flow",
    "name": "New Checkout Flow",
    "description": "Rolling out new checkout experience",
    "is_active": true,
    "rollout_percentage": 50,
    "targeting_rules": {
      "logical_operator": "AND",
      "groups": [
        {
          "logical_operator": "AND",
          "conditions": [
            {"attribute": "country", "operator": "in", "value": ["US"]},
            {"attribute": "plan", "operator": "equals", "value": "premium"}
          ]
        }
      ]
    }
  }' | jq '{key, status, rollout_percentage}'
```
<!-- expect: "key": "new_checkout_flow" -->
<!-- expect: "status": "active" -->
<!-- expect: "rollout_percentage": 50 -->

Step 3: Get feature flags for a user (client-side):

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/feature-flags/user/123" \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" | jq .
```
<!-- expect: "new_checkout_flow": true -->

The answer now includes the new flag, `"new_checkout_flow": true`. User `123` sends no
`country` or `plan`, so the flag's rule does not match and its 50% rollout decides, which
turns it on for this user.

### 4. Tracking Events

Step 1: Assign a user to an experiment (sticky; every call for an enrolled user records that the user saw the experiment):

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/tracking/assign" \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d '{"experiment_key": "button_color_test", "user_id": "123", "context": {"country": "US", "browser": "chrome"}}' \
  | jq '{variant_name, assigned, reason}'
```
<!-- expect: "variant_name": "control" -->
<!-- expect: "assigned": true -->
<!-- expect: "reason": "assigned" -->

The experiment created above targets `country` US or CA and `browser` chrome or firefox,
so the `context` says both. User `123` is enrolled in `control`. A user whose context does
not match gets the control with `"assigned": false` and `"reason": "targeting"`, and
no assignment and no view event are recorded for them.

Step 2: Track a conversion for that experiment (variant is resolved from the assignment):

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/tracking/track" \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "event_type": "purchase",
    "user_id": "123",
    "experiment_key": "button_color_test",
    "value": 99.99,
    "metadata": {"product_id": "ABC123", "payment_method": "credit_card"}
  }' | jq '{event_name, user_id, value}'
```
<!-- expect: "event_name": "purchase" -->
<!-- expect: "value": 99.99 -->

It prints the stored event: `"event_name": "purchase"`, user `123`, `"value": 99.99`.

Step 3: Get user assignments:

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/tracking/assignments/123" \
  -H "X-API-Key: $KEY" | jq '.[] | {experiment_name, variant_name}'
```
<!-- expect: "experiment_name": "Button Color Test" -->
<!-- expect: "variant_name": "control" -->

It prints the one assignment made above: `Button Color Test`, `control`.

### 5. Admin Operations

Step 1: List all users (superuser only):

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/admin/users" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" | jq -r '.items[].email'
```
<!-- expect: admin@demo.com -->

On the Quick Start stack it prints its four demo accounts, newest first, ending with
`admin@demo.com`.

Step 2: Create a new user (superuser only):

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/users/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "jane.smith",
    "email": "jane@example.com",
    "password": "SecurePass123!",
    "full_name": "Jane Smith",
    "is_active": true,
    "is_superuser": false
  }' | jq '{username, email, role}'
```
<!-- expect: "username": "jane.smith" -->
<!-- expect: "role": "VIEWER" -->

It prints the new account. Its `role` is `VIEWER`; change it with
`PATCH /api/v1/admin/users/{user_id}` ([below](#change-a-users-role-or-active-status-admin)).

## Rate Limiting and API Constraints

### Rate Limits
Limits are counted per client address and per path: most routes allow 300 requests a
minute to each path from one address, and a path with an id in it, such as
`/api/v1/experiments/{experiment_id}`, counts separately for each id.
Behind a proxy, the client address is the one the proxy reports, when the API is set to
believe it ([Users' addresses behind a proxy](../self-hosting/proxies.md)).
AI design (`POST /api/v1/ai/design`) allows 10 a minute, and AI results
interpretation (`POST /api/v1/ai/interpret/{experiment_id}`) 10 a minute for every
experiment id together. For the other routes with a limit of their own, see
[Rate limiting](api-docs-guide.md#rate-limiting) in the API Documentation Guide. Over a limit
the API answers `429` with a
`Retry-After` header (see [Rate Limiting](#3-rate-limiting) below).

### Request Size Limits
- Maximum request body size: 5 MiB (5,242,880 bytes); a larger body is answered `413`, with or without a `Content-Length` header
- A targeting `context` has limits of its own, below
- An event's `metadata` on `/tracking/track`, `/tracking/batch` and `/tracking/events` has limits
  of its own: 16,384 bytes and 64 levels ([Track Event](#track-event))

### Number Fields
A number field (`"type": "number"` in the OpenAPI document) in the body or the query that is
given NaN, Infinity, -Infinity or a number too large for a double such as `1e400`, quoted or
not, answers 422 with `"type": "finite_number"` at its place:
`{"type": "finite_number", "loc": ["query", "mde"], "msg": "Input should be a finite number"}`.
That holds on every route, including the power calculator's, which need no sign-in. A field that
takes only a JSON number answers `"type": "float_type"` to any string, these four included. A
tracking event's `value` keeps its own refusals ([Track Event](#track-event)).

### Targeting Context Limits
The routes that take a targeting `context` hold it to two limits before it is matched against
any rule: `GET` and `POST /api/v1/feature-flags/evaluate/{flag_key}`,
`GET /api/v1/feature-flags/user/{user_id}`, `POST /api/v1/tracking/assign`, each user's
`context` in `POST /api/v1/tracking/assign/batch`, and `POST /api/v1/tracking/visual` (beta).
`POST /api/v1/segments/{segment_id}/evaluate`
and `POST /api/v1/segments/bulk-evaluate` hold their `user_context` to the same limits.

| Limit | At most | `detail` of the 422 |
|---|---|---|
| Depth: every JSON object and array is a level, the context itself the first (`{"a": 1}` is 1 level, `{"a": [1]}` and `{"a": {"b": 1}}` are 2) | 10 levels | `Targeting context nested more than 10 levels deep` |
| Size: the context as compact JSON (no spaces) in UTF-8 | 8,192 bytes | `Targeting context larger than 8192 bytes` |

- Depth is checked first, so a context over both limits answers the depth `detail`.
- On a `GET`, the `context` parameter is held to 8,192 bytes as sent (its JSON text after URL
  decoding, spaces included) before it is parsed, and a parameter nested too deeply to parse
  answers the depth 422.
- In the batch, every user's context is checked before the first user is assigned. One over a limit
  refuses the whole request with 422, its `detail` prefixed with the user's position
  (`users[3]: Targeting context larger than 8192 bytes`), and nobody is assigned.
- A refused request is not evaluated or assigned, and nothing is recorded for it.
- A `POST` body nested too deeply to parse at all answers 400 (`There was an error parsing
  the body`), as before.

Every context in the SDKs' shared test vectors is a few hundred bytes at most and no more than
three levels deep.

### Pagination
- List endpoints that page take `skip` and `limit` parameters
- The feature flags list is ordered by creation time, oldest first (ties by `id`), so
  paging with `skip` reads each flag once unless flags are created or deleted meanwhile
- The default and the largest `limit` differ by route (the experiments list: 100, at most
  500; the feature flags list: 100, at most 9223372036854775807). The API's OpenAPI
  document, `GET /api/v1/openapi.json`, gives each route's default `limit` and its maximum;
  a bound of 9223372036854775807 is given as `"format": "int64"`
- `skip` (and `offset`, where a route takes it instead) is at most 9223372036854775807, the
  largest offset PostgreSQL takes; a larger one answers 422 and nothing is read
- `page`, where a route takes it, is from 1 to 9223372036854775808, and the page must start
  within the largest offset: `(page - 1)` times the route's `limit` (or its `page_size`) at
  most 9223372036854775807. Otherwise the route answers 422 at `["query", "page"]`

A `skip` one past the largest:

```{.bash exec}
curl -s "http://localhost:8000/api/v1/feature-flags/?skip=9223372036854775808" \
  -H "Authorization: Bearer $TOKEN" | jq -c '.detail[0] | {loc, type}'
```
<!-- expect: {"loc":["query","skip"],"type":"less_than_equal"} -->

A page that starts past it, though `page` and `limit` are each in range:

```{.bash exec}
curl -s "http://localhost:8000/api/v1/audit-logs/?page=4611686018427387905&limit=2" \
  -H "Authorization: Bearer $TOKEN" | jq -r '.detail[0].msg'
```
<!-- expect: (page - 1) * limit must be at most 9223372036854775807 -->

### Caching
- `GET /api/v1/experiments/{experiment_id}` and its `daily-results` and `segmented-results` are cached for 3,600 seconds (an hour) when `CACHE_ENABLED` is on (it is off by default). A change to the experiment clears its cached detail; its cached daily and segmented results stay until they expire
- Feature flags are not cached: the flag list and a flag's detail are read from the database on every request, whatever `CACHE_ENABLED` says
- `GET /api/v1/results/{experiment_id}` and `GET /api/v1/experiments/{experiment_id}/results` are cached for 5 minutes while the experiment is running, and for 24 hours otherwise, whenever Redis is reachable. Starting, pausing, resuming, completing or archiving the experiment, by hand or by the scheduler, clears its cached results

## Authentication Endpoints

!!! note "Cognito only"
    The password-reset and token-refresh endpoints (`POST /api/v1/auth/forgot-password`,
    `/reset-password` and `/refresh`) are available only when `AUTH_PROVIDER=cognito`.
    The sign-up and confirmation endpoints (`POST /api/v1/auth/signup` and `/confirm`)
    also need `COGNITO_SELF_SIGNUP_ENABLED=true`; without it they answer 404 and an
    administrator creates users ([Adding a user](../cognito_integration.md#adding-a-user)).
    With any other provider, including the default `local`, all five answer 404. With
    `local`, sign in with `POST /api/v1/auth/login`; an administrator creates accounts
    and resets passwords.

    The dashboard signs in with Cognito through the Hosted UI when
    `COGNITO_DOMAIN` is set (beta: tested against a stand-in, not a real user pool). Sign in through the API with
    `POST /api/v1/auth/token`. SSO sign-in needs `AUTH_PROVIDER=local`.

### Sign Up
- **Endpoint**: `POST /api/v1/auth/signup`
- **Description**: Register a new user
- **Request Body**:
  ```json
  {
    "username": "string",
    "password": "string",
    "email": "string",
    "given_name": "string",
    "family_name": "string"
  }
  ```
- **Response**: 201 Created
  ```json
  {
    "user_id": "string",
    "confirmed": false,
    "message": "string"
  }
  ```

### Confirm Sign Up
- **Endpoint**: `POST /api/v1/auth/confirm`
- **Description**: Confirm user registration with verification code
- **Request Body**:
  ```json
  {
    "username": "string",
    "confirmation_code": "string"
  }
  ```
- **Response**: 200 OK
  ```json
  {
    "message": "Account confirmed successfully. You can now sign in.",
    "confirmed": true
  }
  ```

### Login
- **Endpoint**: `POST /api/v1/auth/token`
- **Description**: OAuth2 compatible token login
- **Request Body**: Form data
  - username: string (with `AUTH_PROVIDER=local`, the user's email address)
  - password: string
- With `AUTH_PROVIDER=local`: The email address is matched whatever its letter case (A–Z), and every casing of it counts toward the same failed attempts.
- **Response**: 200 OK
  ```json
  {
    "access_token": "string",
    "token_type": "bearer",
    "expires_in": 43200,
    "user": {"id": "uuid", "email": "string", "username": "string", "role": "ADMIN"}
  }
  ```

### Get User Info
- **Endpoint**: `GET /api/v1/auth/me`
- **Description**: Get current user information
- **Headers**: Authorization: Bearer {token}
- **Response**: 200 OK
  ```json
  {
    "id": "uuid",
    "email": "string",
    "username": "string",
    "full_name": "string",
    "role": "ADMIN",
    "is_superuser": true,
    "is_active": true,
    "auth_provider": "local"
  }
  ```
- **Fields**: `email`, `username` and `full_name` may be `null`.

## User Management Endpoints

### List Users
- **Endpoint**: `GET /api/v1/users/`
- **Description**: List users (all for superusers, self for regular users)
- **Headers**: Authorization: Bearer {token}
- **Query Parameters**:
  - skip: int (default: 0)
  - limit: int (default: 100, max: 100)
- **Response**: 200 OK
  ```json
  {
    "items": [
      {
        "id": "string",
        "username": "string",
        "email": "string",
        "full_name": "string",
        "is_active": true,
        "is_superuser": false,
        "role": "VIEWER",
        "created_at": "datetime",
        "updated_at": "datetime",
        "last_login": "datetime",
        "preferences": {}
      }
    ],
    "total": 100,
    "skip": 0,
    "limit": 100
  }
  ```
- **Fields**: `full_name` is the first and last name joined by a space (or
  whichever one is set), and `null` when neither is. `email`, `role`,
  `last_login` and `preferences` may be `null`.

### Create User
- **Endpoint**: `POST /api/v1/users/`
- **Description**: Create new user (superuser only)
- **Headers**: Authorization: Bearer {token}
- **Request Body**:
  ```json
  {
    "username": "string",
    "email": "string",
    "password": "string",
    "full_name": "string",
    "is_active": true,
    "is_superuser": false
  }
  ```
- **Password**: at least 8 characters and at most 72 bytes (UTF-8), with an
  upper-case letter, a lower-case letter and a digit. Anything else is a 422.
- **Response**: 201 Created
- **Errors**: 409 "Email already registered" when another account holds the
  email address in any letter case (`Pat.Lee@example.com` and
  `pat.lee@example.com` are the same address here). 409 "Username already
  registered" when another account has the username.

### Get User
- **Endpoint**: `GET /api/v1/users/{user_id}`
- **Description**: Get user by ID
- **Headers**: Authorization: Bearer {token}
- **Path Parameters**:
  - user_id: string (UUID)
- **Response**: 200 OK
  ```json
  {
    "id": "string",
    "username": "string",
    "email": "string",
    "full_name": "string",
    "is_active": true,
    "is_superuser": false,
    "created_at": "datetime",
    "updated_at": "datetime"
  }
  ```
- **Errors**: 400 "Invalid user ID format" when `{user_id}` is not a UUID (a
  caller who is not a superuser gets 403 first). 403 "Not enough permissions"
  when a caller who is not a superuser asks for another account. 404 "User not
  found".

### Update User
- **Endpoint**: `PUT /api/v1/users/{user_id}`
- **Description**: Update a user. A superuser may update any user and every
  field. Anyone else may update only their own account (another user's is a
  403), may not change its email address or username, and has `is_active`
  and `is_superuser` ignored.
- **Headers**: Authorization: Bearer {token}
- **Request Body**: `username` and `email` are required. A user who is not a
  superuser sends the account's current values; they are accepted only if the
  username is exactly the stored one and the email address is the stored one
  as `EmailStr` parses it (it lower-cases the domain, not the part before the
  `@`), and they are not written.
  ```json
  {
    "username": "string",
    "email": "user@example.com",
    "full_name": "string",
    "password": "string"
  }
  ```
- **Password**: `password` sets **another** account's password: a superuser's
  reset, which needs no old password. It follows the same rules as a new
  account's (see Create User); a weaker one, or `""`, is a 422. Leave it out,
  or send `null`, to keep the password as it is. Your own password is changed
  with `POST /api/v1/users/me/password` (below), which asks for the current
  one; sending your own `password` here is a 403 for every caller,
  superusers included. `PUT /api/v1/admin/users/{user_id}` treats `password`
  the same way.
- **Your own access**: a superuser cannot remove their own superuser access or
  deactivate their own account here; another superuser does it. The request is
  refused when it would change your own `is_superuser` or `is_active` from
  `true` to `false`, and nothing in it is written, other fields included.
  Resending the stored values (`true`) is accepted, so a client that reads the
  account and sends it back with an edit is not refused.
- **During a concurrent change**: a request that turns off another superuser's
  `is_superuser` or `is_active` first waits for any change in progress to an
  active superuser's account, then checks that you are still an active
  superuser. If another administrator has just deactivated or deleted your
  account, the answer is 400 "Inactive user"; if they have just removed your
  superuser access, 403 "Not enough permissions". Nothing is written either
  way. The wait is at most 5 seconds; a request that would wait longer answers
  500 and writes nothing.
- **Audit log**: a change to `is_superuser` is recorded as `role_assign`, with
  the role and superuser flag before and after, and a change to `is_active` as
  `user_deactivate` or `user_activate`, in the same transaction as the change.
  A change to `username`, `email`, `full_name` or `password` is recorded as
  one `user_update`: the username before and after, the other fields by name
  only. If the entry cannot be written, nothing is saved.
- **Response**: 200 OK, the user as in Get User
- **Errors**: 400 "You can't remove your own superuser access. Ask another
  administrator to do it." when a superuser's request would turn off their own
  `is_superuser`. 400 "You can't deactivate your own account." when it would
  turn off their own `is_active`; when both would change, the answer is the
  first. 403 "Only an administrator can change an account's email address
  or username." when a user who is not a superuser sends a different email
  address or username. Administrators change them with
  `PUT /api/v1/admin/users/{user_id}`. 403 "To change your own password, use
  POST /api/v1/users/me/password, which asks for your current password." when
  the request sets the caller's own password.
  409 "Email already registered" when a superuser sets an email address that
  another account holds in any letter case. Changing only the letter case of
  the account's own address is accepted, and resending the stored address
  unchanged is never refused. 409 "Username already registered" when a
  superuser sets a username another account has. 400 "Invalid user ID format"
  when `{user_id}` is not a UUID, `me` included: `GET /api/v1/users/me`
  returns your account and its `id`.

### Delete User
- **Endpoint**: `DELETE /api/v1/users/{user_id}`
- **Description**: A superuser deletes any account but their own. Anyone else
  deletes only their own account (another user's is a 403).
- **Headers**: Authorization: Bearer {token}
- **During a concurrent change**: deleting an account that is an active
  superuser first waits for any change in progress to an active superuser's
  account, then checks that you are still an active superuser. If another
  administrator has just deactivated or deleted your account, the answer is
  400 "Inactive user"; if they have just removed your superuser access, 403
  "Not enough permissions". Nothing is written either way. The wait is at most
  5 seconds; a request that would wait longer answers 500 and writes nothing.
- **Response**: 204 No Content
- **Errors**: 400 "Superusers cannot delete themselves" when a superuser
  deletes their own account. 403 "Not enough permissions" when anyone else
  deletes another account. 404 "User not found". 400 "Invalid user ID format"
  when `{user_id}` is not a UUID, `me` included: `GET /api/v1/users/me`
  returns your account and its `id`.

### Change Your Password
- **Endpoint**: `POST /api/v1/users/me/password`
- **Description**: Change your own password. Available when `AUTH_PROVIDER`
  is `local`; otherwise the route answers 404 before the body is validated
  against the schema. Changing the password signs out every session of the
  account: every token issued before the change answers 401, the one that
  sent the request included, and a sign-in that has not finished starts
  again. An administrator can also end every session of an account by
  setting `is_active` to `false`.
- **Headers**: Authorization: Bearer {token}
- **Request Body**: `new_password` follows the same rules as a new account's.
  ```json
  {
    "current_password": "string",
    "new_password": "string"
  }
  ```
- **Response**: 200 with what `POST /api/v1/auth/login` answers (a new
  `access_token`, `token_type`, `expires_in` and `user`): use that token from
  then on. For an account with two-step sign-in on, or required for its role,
  204 No Content instead: every session has ended, this one too, and it signs
  in again.
- **Errors**: 403 when `current_password` is missing or incorrect ("The
  current password is incorrect."), or when the account has no password of
  its own; 422 when `new_password` breaks the rules; 423 with `Retry-After`
  after too many wrong current passwords (the same count as failed logins,
  10 within 15 minutes by default); 429 after 5 requests a minute from one
  address. A wrong current password is a 403, not a 401: the session is
  still signed in. The runnable example is in
  [Authentication](auth.md#change-your-own-password).

## Experiment Endpoints

### List Experiments
- **Endpoint**: `GET /api/v1/experiments/`
- **Description**: List experiments with filtering and pagination
- **Headers**: Authorization: Bearer {token}
- **Query Parameters**:
  - status_filter: string (optional)
  - skip: int (default: 0)
  - limit: int (default: 100, max: 500)
  - search: string (optional)
  - sort_by: string (default: "created_at")
  - sort_order: string (default: "desc")
- **Response**: 200 OK
  ```json
  {
    "items": [
      {
        "id": "string",
        "name": "string",
        "description": "string",
        "status": "string",
        "created_at": "datetime",
        "updated_at": "datetime"
      }
    ],
    "total": 100,
    "skip": 0,
    "limit": 100
  }
  ```

### Get Experiment
- **Endpoint**: `GET /api/v1/experiments/{experiment_id}`
- **Description**: Get experiment details
- **Headers**: Authorization: Bearer {token}
- **Path Parameters**:
  - experiment_id: string (UUID)
- **Response**: 200 OK
  ```json
  {
    "id": "string",
    "name": "string",
    "description": "string",
    "status": "string",
    "created_at": "datetime",
    "updated_at": "datetime"
  }
  ```

### Get Experiment Results
- **Endpoint**: `GET /api/v1/experiments/{experiment_id}/results`
- **Description**: Get experiment results and analysis. The same payload as
  `GET /api/v1/results/{experiment_id}` with no options: the experiment's
  stored `correction_method` and `confidence_level` (see
  [How results are judged](#how-results-are-judged)).
- **Headers**: Authorization: Bearer {token}
- **Path Parameters**:
  - experiment_id: string (UUID)
- **Response**: 200 OK. The top-level fields are `experiment_id`, `experiment_name`,
  `status`, `start_date`, `end_date`, `computed_at`, `correction_method`,
  `confidence_level`, `metrics` (one entry per metric, each with a `variants` list),
  `summary`, `sample_size_adequate`, `srm`, `sequential_testing`, `bayesian_results` and
  `breakdown`. An excerpt:
  ```json
  {
    "experiment_id": "string (UUID)",
    "experiment_name": "string",
    "status": "active",
    "metrics": [
      {
        "metric_name": "string",
        "variants": [
          {"variant_name": "control", "sample_size": 0}
        ]
      }
    ]
  }
  ```

### How results are judged

Each experiment stores a `correction_method` (`none`, `bonferroni` or
`benjamini_hochberg`) and a `confidence_level` (0.80 to 0.99). A new
experiment gets `benjamini_hochberg` at `0.95` unless `POST
/api/v1/experiments/` names others; experiments created before these fields
existed were given the same defaults. Both are returned by every experiment
response.

- `GET /api/v1/results/{experiment_id}`, its alias
  `GET /api/v1/experiments/{experiment_id}/results`,
  `GET /api/v1/results/{experiment_id}/sample-size`, the data export and the
  experiment report use the stored values, and so does the interaction test
  of `GET /api/v1/interactions/{exp_a_id}/{exp_b_id}` (beta): the correction
  across one experiment's treatments, and the level for `is_significant`.
  `?correction_method=` and
  `?confidence_level=` on the first and third apply to that request only; the
  response's `correction_method` and `confidence_level` say what the numbers
  were computed under. `?correction_method=none` shows the uncorrected
  numbers.
- With one treatment the correction changes no decision on a metric that is
  not a funnel: `adjusted_p_value` equals `p_value`, and `is_significant`, the
  winner and the summary are the same as with `none`. A funnel metric's steps
  are corrected together, so it can change a decision on a funnel even with
  one treatment. With two or more treatments it can: a treatment with
  `p_value` 0.035 has `adjusted_p_value` 0.071 under `benjamini_hochberg`
  when the other treatment's p-value is higher, and is not significant at
  0.95.
- Both fields can be changed with `PUT /api/v1/experiments/{experiment_id}`
  only while the experiment is a `draft`. After that nobody can change them,
  a superuser included, and re-sending the stored value is refused as well
  (`Cannot update correction_method for experiments in active status`). An
  experiment that was already running when these fields were added keeps
  `benjamini_hochberg` for good; `?correction_method=none` on its results
  shows the numbers it showed before. A clone is a draft and starts with its
  source's values.
- Not affected: the breakdown (`?breakdown=`) applies its own Bonferroni
  correction over segments, and sequential testing uses its own `alpha`.
  CUPED follows the stored level and applies the stored correction.
- `GET /api/v1/results/{experiment_id}/segments/{segment_id}` (beta), the
  results for one ID-list segment's users, takes `?correction_method=` and
  `?confidence_level=` as the results route does and applies the correction
  across each metric's treatments within the segment
  ([Results for one saved segment](dimensional-analysis.md#results-for-one-saved-segment)).

### The difference from the control, its intervals and the impact

Each treatment of each metric in `metrics` carries its difference from the
control. `absolute_difference` is in the unit of `mean`: for a metric analysed
as a proportion, the difference of the shares of users who converted,
computed from `conversions` and `sample_size` (0.012 is 1.2 percentage
points); for one analysed as a mean, the difference per assigned user.
`absolute_difference_ci` is its interval, `relative_improvement_pct_ci` the
interval of `relative_improvement_pct`, and `incremental_impact` with
`incremental_impact_ci` the difference and its interval times the treatment's
own `sample_size`. The control's are all null.

The intervals are at the response's `confidence_level` and are not adjusted
for multiple comparisons. For a proportion the difference's interval is
Newcombe's, built from each variant's Wilson score interval; for a mean it is
Welch's. The relative change's interval is the MOVER-R interval on the same
per-variant limits (Fieller's interval, for a mean), so the three intervals
agree on whether 0 is inside.

`is_significant` is decided by the test, not by an interval. With two or more
treatments under a correction, or a funnel metric, an interval can exclude 0
on a treatment that is not significant. For a proportion, near the threshold, the interval and
Fisher's exact test can disagree either way: 128 of 1,000 against 100 of
1,000 is not significant (p 0.057) while its interval runs from +0.0001
to +0.056, and 3 of 50 against 18 of 100 is significant (p 0.049) while its
interval reaches +0.00003. For a mean, the test is a permutation test of
Welch's t (`statistical_test_used` `permutation_t_test`, engine 1.13.0) while
the interval is Welch's, so the two can disagree either way, most often when
the variants' sizes are very different.

For a proportion, `relative_improvement_pct_ci` is null only when an arm has no
users or the control has no conversions. The ratio is taken over values of 0
and above, so the lower end is never below -100%, and at low counts the
interval is wide: a
treatment with 6 converting users out of 200 against a control with 2 out of
200 gives -34.2% to +1,206.3% at 0.95. For a mean it is null when
`absolute_difference_ci` is, when the control's mean is 0, and when the
control's mean plus or minus its margin reaches 0, where Fieller's set of
ratios is unbounded. `absolute_difference_ci` is null only when
`absolute_difference` is, or for a mean when neither variant's values vary.

The impact is a plain number over the treatment's own assigned users:
converting users for a proportion, the total of the per-user values for a
mean, with no currency or unit and no projection to other users or a later
period.

### The planned effect

A metric's `expected_effect` is the minimum detectable effect to plan the
sample for, as a relative change: `0.10` means 5% → 5.5%. The primary
metric's is what `GET /api/v1/results/{experiment_id}/sample-size` and the
results page's Planned sample plan for when the request sends no `mde`; the
response's `mde_source` is then `experiment`. A value that is not above 0 and
below 1 (`0`, `1.5`, a negative number) is stored as sent but not used: the
plan is for `0.05` and `mde_source` is `default`. A secondary metric's
`expected_effect` is not read. A clone keeps it. A `PUT` that sends `metrics`
replaces them, so a metric resent without `expected_effect` no longer has one.

### A metric's conversion window (beta)

A metric's `conversion_window_hours`, sent on create or on a draft's `PUT`,
makes it count each user's events only within that many hours of their
assignment, for any metric type
([Conversion window](../guides/how-events-count.md#conversion-window)). It is a
whole number from 1 to 8760 (365 days); `null`, or leaving it out, means no
window. Anything else answers 422 at
`["body", "metrics", i, "conversion_window_hours"]` with Pydantic's own
message: `0` and `8761` with `greater_than_equal` and `less_than_equal`, and
`1.5`, `true` and `"24"` with `int_type`. Every experiment response carries it,
a clone keeps it, and it cannot be changed once the experiment leaves draft
(`400`). A `PUT` that sends `metrics` replaces them, so a metric resent without
`conversion_window_hours` no longer has one. It also drops the experiment's
cached results, so when that reaches the cache the next read is counted with
the new windows. When the cache cannot be reached at that moment, a warning is
logged and an answer it holds is served until it expires.

In the results, each metric carries the `conversion_window_hours` its numbers
were counted with, and each of its variants `open_window_users`: how many of
the variant's assigned users had less than the full window, at the
experiment's `end_date` once it is completed, or archived with an `end_date`
at or before `computed_at`, and at `computed_at` while it is a draft or
active. Both are `null` for a metric with no window, and `open_window_users`
also while the experiment is paused, or archived without such an `end_date`.

### A funnel metric (beta)

A metric with `metric_type` `funnel` is the share of a variant's assigned users
who sent 2 to 6 events in order. Its `definition` lists them as `steps`, and
its `event_name` is the first:

```json
{"name": "Checkout funnel", "metric_type": "funnel", "event_name": "view_item", "is_primary": true, "definition": {"steps": ["view_item", "add_to_cart", "purchase"]}}
```

[Funnel steps](../guides/how-events-count.md#funnel-steps) says which users did
a step. A funnel without its `definition`, with fewer than 2 or more than 6
steps, with a step the same as the one before it, or with an `event_name` other
than its first step's answers 422 at the field. On a draft's `PUT`, a funnel
sent without `definition` keeps the steps of the stored funnel of the same
name.

In the results, a funnel's `funnel_steps` lists its steps in order. Each step's
`variants` carry the fields a metric's do: `conversions` is the users who did
the step and every step before it, and `mean` their share of all the variant's
assigned users, compared with the control's. The metric's own `variants` are
the last step's, and the winner, the recommendation and the decision criteria
read them. With a correction method, the p-values of every step and every
treatment are adjusted together.

`share_of_previous_step`, on a step's variants, is the users who did the step
over the users who did the one before it. It has no p-value and no interval,
because it is not a randomised comparison: the variant also changes who does
the step before. It is null for the first step, and when nobody did the step
before.

A funnel cannot have a guardrail or be a bandit's lead metric, and a funnel
lead metric takes no absolute `target_effect` and no `bayesian_config.rope`:
each answers 422. The views of one metric (sample size, sequential, Bayesian,
CUPED, daily and segment) answer 422 for a funnel, with `unavailable_reason`
`metric_kind_not_analysed`.

### An activation event (beta)

`activation_event_name`, sent on create or on a draft's `PUT`, is the name of an
event, 1 to 100 characters. With one, the results count only the assigned users
who sent it, each from their first one at or after their assignment
([Activation event](../guides/how-events-count.md#activation-event)). Left out
of a create, or `null`, the results count every assigned user. Every experiment
response carries it as stored, and a clone copies it. On a draft's `PUT`, left
out keeps it and `null` removes it; a `PUT` that sends it clears the
experiment's cached results.

| Sent | Answer |
|---|---|
| An event that a metric of the experiment counts: its event, a ratio's numerator or denominator, or a funnel's step, on create, or on a draft's `PUT` that sends either | 422 naming the metric |
| It with a bandit `optimization_type`, on create, or on a draft's `PUT` that sends either | 422: `A bandit experiment cannot have an activation event. Send activation_event_name: null with the bandit, or keep optimization_type fixed.` |
| An empty name, or one that starts with `reserved::` | 422 at `["body", "activation_event_name"]` |
| It, even the stored value or `null`, once the experiment has left draft | 400 `Cannot update activation_event_name for experiments in <status> status` |

In the results, `activation` names the event and gives `assigned_users` and
`activated_users`, in all and per variant. `summary.total_users` and each
metric's `sample_size` are the activated users. `srm` runs on the assigned and
on the activated users: `srm.population` says which of the two it shows,
`assigned` when that check warns or nobody activated, else `activated`. Either
one failing makes the recommendation `INCONCLUSIVE`.

| View | With an activation event |
|---|---|
| Results, sample size, sequential, Bayesian, CUPED, daily, live stream, export | Count the activated users |
| A metric's guardrail | Reads every assigned user |
| Breakdowns, balanced groups, one saved segment's results, `/segmented-results/` | 422 with `unavailable_reason` `activation_event_not_applied` |
| Interaction detection | Its rows are not tested, with the same `unavailable_reason` |
| Warehouse analysis | Not applied: every unit in the assignment source counts |

### A metric's guardrail (beta)

A metric's `guardrail`, sent on create, on a draft's `PUT` or in the visual editor's save
(`PATCH /visual-editor/sessions/current/experiment`), is a harm threshold the experiment
scheduler checks while the experiment is active
([Guardrails](../guides/user-guide.md#guardrails-beta)). It takes three keys:
`max_harm_percent`, a number from 0 to 100; `action`, `alert` (the default) or `pause`; and
`min_users`, a whole number from 100 to 1,000,000, 1000 by default. `null`, or leaving it out,
means none. Every experiment response carries it with its last check: `state`, `reason`,
`checked_at`, `reading`, `acted_at` and `action_result`. A guardrail read with `GET` can be sent
back as it is: those six keys are dropped, and any other key answers 422. A clone copies the
three settings with a fresh state, and they cannot be changed once the experiment leaves draft
(`400`). A `PUT` that sends `metrics` replaces them, so a metric resent without `guardrail` no
longer has one.

Each refusal answers 422 at the field, with one sentence that does not repeat what was sent:

| Sent | Message |
|---|---|
| `action` `roll_back` | An experiment's guardrail can alert or pause; roll_back is a rollout schedule's. |
| `action` `pause` on a revenue, count, duration or custom metric | A guardrail on a revenue, count, duration or custom metric can only alert for now. |
| A guardrail on a funnel metric | A funnel metric cannot have a guardrail for now. |
| A guardrail on a bandit experiment, on create, or on a draft's update that sends `metrics` or `optimization_type` | A bandit experiment cannot have a guardrail. |
| `max_harm_percent` outside 0 to 100, or `true` | max_harm_percent must be a finite number from 0 to 100 |
| `min_users` outside 100 to 1,000,000, or not a whole number (`true`, `1000.0`, `"1000"`) | min_users must be an integer from 100 to 1,000,000 |

### A metric's library link (beta)

A metric's `library_metric_id`, sent on create or on a draft's `PUT`, records
the library metric it was copied from ([Metric library](#metric-library-beta)).
It is a record only: the experiment keeps the fields it is sent, and changing
or archiving the library metric never changes this metric. It must name a
library metric, archived ones included; any other id answers 422 at
`["body", "metrics", i, "library_metric_id"]` with
`no library metric has this id`, and nothing is saved. Two metrics may name
the same one. Every experiment response carries it, `null` for a metric with
none, a clone keeps it, and it cannot be changed once the experiment leaves
draft (`400`). A `PUT` that sends `metrics` replaces them, so a metric resent
without `library_metric_id` no longer has one. No result reads it.

### Balancing the split within groups (beta)

`balance_within`, sent on create or on a draft's `PUT`, gives each group of
users the experiment's split among themselves: with
`{"attribute": "tier", "values": ["gold", "silver"]}`, each new user is
balanced within the group of their `context.tier`. With
`{"segments": ["<segment id>", ...]}`, 1 to 10 saved segments, each new user is
balanced within the first listed segment they belong to, or `other` when they
belong to none. Every experiment response
carries it, `null` when the experiment balances nothing, and a clone copies it.
It answers 422 at `["body", "balance_within"]` for a bandit, a split URL
experiment, or a split whose shares are not all multiples of 5, and at
`["body", "balance_within", "segments"]` for a segment that does not exist, is
archived or inactive, or whose rules are not valid; a clone answers 409 when a
segment it would balance within cannot be used. See
[Balance the split within groups](../guides/balance-within-groups.md).

### Traffic coverage (beta)

`coverage_percentage`, sent on create or on a `PUT`, is the share of eligible users
the experiment enrols: a whole number from 1 to 100, and 100 when a create leaves it out.
A new user who passes the global holdout, the experiment's mutual exclusion group and its
targeting rules is enrolled only when a hash of their id and the experiment's `key` falls
inside it; anyone else gets 200 OK with the control variant, `assigned: false` and
`reason: "coverage"`, and no assignment and no view event are recorded for them. While a
measurable [global holdout](mutual-exclusion-groups.md#global-holdout) is active, the user is
still recorded for its results. A user who already has an assignment keeps it. Every experiment
response carries it, and a clone copies it.

Any other value answers 422 at `["body", "coverage_percentage"]`, and nothing is created or
changed:

- `0`: `Coverage must be at least 1. To stop enrolling users, pause the experiment.`
- `101`, `10.5`, `10.0`, `"10"`, `true`, and `null` on create: `Coverage must be a whole
  number from 1 to 100.`
- `null` on a `PUT`: `coverage_percentage cannot be null`.

Who may change it is every role that may update experiments, a superuser no more than the
others:

| Status | A `PUT` with `coverage_percentage` |
|---|---|
| `draft` | Any value, with any other fields |
| `active`, `paused` | Only on its own, and not lower than the stored value; an equal value is accepted |
| `completed`, `archived` | Refused |

Each refusal is a 400:

- lower than the stored value: `coverage_percentage can only be raised once the experiment
  has started; it is 50. People already in the experiment keep their variant, so a lower
  value would take nobody out. Pause or complete the experiment to stop enrolling.`
- with another field, `status` included: `While the experiment is active, coverage_percentage
  can be changed only on its own; send it without other fields.`
- completed or archived: `coverage_percentage can be changed only while the experiment is
  draft, active or paused; it is completed.`

Each names the stored value or status. Raising it enrols more users and moves nobody:
everyone already in keeps their variant, and each user it adds gets the variant the split
gives them at 100. The rule is checked again on the experiment as stored when the change is
written, so a start, a completion or another raise that lands first decides the answer.

### Decision criteria (beta)

`decision_criteria`, sent on create or on a draft's `PUT`, says how the
experiment's results are judged: an object with `target_effect`, `null` or
`{"kind": "relative", "value": 0.05}` (`kind` `relative` or `absolute`), and
`min_runtime_days`, a whole number of days. The results decide from it and say
how in `summary.decision`. A key
left out is stored with its default, no target and a 7-day minimum, which
`GET /api/v1/experiments/decision-defaults` (beta) answers to any role that may
read experiments. Left out or `null` on a create, the experiment has none, and
its results answer as they do without them. Every experiment response carries
it as stored, `null` when there are none, and a clone copies it with the
experiment's `optimization_type`.

A relative target is a fraction of the control's mean (`0.05` is +5%); an
absolute one is in the lead metric's unit, a share of users for a conversion
metric (`0.02` is 2 percentage points).

| Sent | Answer |
|---|---|
| `min_runtime_days` that is not a whole number from 0 to 365 (`true`, `7.0`, `-1`, `366`) | 422 at `["body", "decision_criteria", "min_runtime_days"]` |
| `target_effect.value` that is not a number above 0 (`0`, `-0.02`, `true`, `"0.05"`, `NaN`, an infinity), a relative one above 10, or an absolute one above 1e9 | 422 at `["body", "decision_criteria", "target_effect", "value"]` |
| A key it does not name, at either level | 422 at that key, `extra_forbidden` |
| An absolute `target_effect.value` above 1 when the lead metric is a conversion metric, on create, or on a draft's `PUT` that sends the criteria or new metrics | 422 at `["body", "decision_criteria"]` |
| Criteria on a bandit, on create, or on a draft's `PUT` that sends them | 422 at `["body", "decision_criteria"]`: `A bandit experiment cannot have decision criteria. Send decision_criteria: null with the bandit, or keep optimization_type fixed.` |
| A bandit `optimization_type`, sent without `decision_criteria` to a draft that has criteria | The same 422, at `["body", "optimization_type"]` |
| `decision_criteria`, even the stored value or `null`, once the experiment has left draft | 400 `Cannot update decision_criteria for experiments in <status> status` |

A refused request stores nothing. On a draft, `null` removes them, and a bandit
sent with `decision_criteria: null` is taken. A `PUT` that sends them clears the
experiment's cached results, so the next read is decided from the criteria
just stored.

### Unarchive Experiment (beta)
- **Endpoint**: `POST /api/v1/experiments/{experiment_id}/unarchive`
- **Description**: Move an archived experiment that has a `start_date`, and an
  `end_date` at or before now, to `completed`. Only its status changes, and it can
  be archived again. Written to the audit log as `experiment_update` with the
  reason `unarchive`.
- **Refused**: any other archived experiment answers 400 with the detail `Only an
  experiment with a start date and a past end date can be unarchived. Clone it to
  run it again.` An experiment never comes back running: it always comes back
  `completed`. One that is not archived answers 400 with `Experiment is not
  archived`. A refusal changes nothing.
- **Never completed**: two archived experiments also come back. One archived while
  active or paused comes back at once: archiving it set its `end_date` to that
  moment. One an earlier version archived while active or paused kept the
  `end_date` it had: it comes back once that has passed, and never without one. A
  draft given both dates and archived before it started comes back `completed`
  with no assignments.
- **Headers**: Authorization: Bearer {token}
- **Permissions**: the same as archive: ADMIN and DEVELOPER, superusers, and in the
  full profile anyone whose custom role or direct grant gives `experiment (update)`;
  anyone else gets 403
- **Response**: 200 OK, the experiment, as archive answers it
- **Errors**: 400 as above, 403 without permission to change experiments, 404 for an
  unknown experiment

### Record a decision (beta)
- **Endpoint**: `POST /api/v1/experiments/{experiment_id}/decision`
- **Description**: Record a decision on an experiment: ship one treatment, or keep
  the control. Recording changes nothing else: not the experiment's status, its
  variants' traffic or who is assigned. To stop the experiment, complete it.
- **Body**: `{"choice": "ship", "variant_id": "<treatment id>", "note": "<why>"}`.
  `choice` is `ship` or `keep_control`. `variant_id` is required for `ship` and is
  `null` or left out for `keep_control`. `note` is optional, at most 1,000
  characters.
- **The verdict at that moment**: the record carries the verdict the results answer
  when it is recorded, read as `GET /api/v1/experiments/{experiment_id}/results`
  reads it, a cached answer included: `verdict` (the results'
  `summary.recommendation`), `verdict_variant_id` (the variant a `SHIP_VARIANT`
  verdict ships), the `criteria` and `reasons` of `summary.decision` (`null` and
  empty for an experiment without decision criteria), `engine_version` and
  `computed_at`.
- **Stored**: as the experiment's latest decision, replacing any earlier one, and as
  an `experiment_decision` entry in the audit log, whose `reason` is the note. The
  two are written together or not at all. The experiment's own responses do not
  carry the record.
- **Refused**: a draft or archived experiment answers 400 `Cannot record a decision
  for experiments in <status> status`. A `variant_id` that is the control or none of
  the experiment's variants answers 422 at `["body", "variant_id"]`. A key the body
  does not name, a note over 1,000 characters, and NUL or an unpaired surrogate in
  the note answer 422. When the results cannot be computed, the answer is their own
  500, `Could not compute the experiment's results`. A refusal records nothing.
- **Headers**: Authorization: Bearer {token}
- **Permissions**: the same as complete and archive: ADMIN and DEVELOPER, superusers,
  and in the full profile anyone whose custom role or direct grant gives
  `experiment (update)`; anyone else gets 403
- **Response**: 200 OK, the decision as recorded
- **Errors**: 400 and 422 as above, 403 without permission to change experiments,
  404 for an unknown experiment

### Metric library (beta)

A library metric is a metric defined once, to be copied into experiments: its
`name`, `description`, `event_name`, `metric_type`, `lower_is_better`,
`conversion_window_hours`, `delay_hours`, `lookback_hours` and `definition`.
Picking one copies it: send the experiment's metric
with those fields and the library metric's id
([A metric's library link](#a-metrics-library-link-beta)). Changing or
archiving a library metric changes no experiment: each keeps its copy.

| Endpoint | What it does |
|---|---|
| `GET /api/v1/metric-library` | Library metrics by name, case ignored, and `total`, how many match: `include_archived` (default `false`), `search` (part of the name, case ignored, matched literally) and `limit` (1 to 500, default 100). Each carries `experiment_count` |
| `POST /api/v1/metric-library` | Create one (201) |
| `GET /api/v1/metric-library/uses` | With `library_metric_id`, the metrics copied from it; with `experiment_id`, that experiment's metrics copied from any |
| `GET /api/v1/metric-library/{id}` | One library metric, archived or not |
| `PATCH /api/v1/metric-library/{id}` | Change it; `archived: true` archives it and `archived: false` restores it |

- **Headers**: Authorization: Bearer {token}
- **Permissions**: the experiments': every role lists and reads the library
  and its uses. Creating needs `experiment (create)`, and changing, archiving
  and restoring `experiment (update)`: ADMIN and DEVELOPER, and in the full
  profile anyone whose custom role or direct grant gives them; anyone else
  gets 403
- **Body**: `name` (1 to 100 characters, with no control character and none of
  `<`, `>` and `&`, and not only spaces), `event_name` (1 to 100 characters),
  `description`, `metric_type` (default `conversion`), `lower_is_better`
  (default `false`), and `conversion_window_hours`, `delay_hours`,
  `lookback_hours` and `definition` (as a metric's). A field a
  library metric does not have, such as `is_primary` or `event_value_path`,
  answers 422. A `PATCH` changes only the fields it sends: `null` clears
  `description`, `conversion_window_hours`, `delay_hours`, `lookback_hours`
  and `definition` and answers 422 for the others, and an empty body changes
  nothing. A metric type that needs a field, as a ratio or a funnel
  needs its `definition`, answers 422 when it is cleared
- **Names**: no two library metrics that are not archived have the same name,
  ignoring case and the spaces around it, so `Revenue` and ` revenue ` are one
  name. An archived library metric's name is free. A create, a rename or a
  restore onto a name that is taken answers 409 with
  `{"detail": {"code": "library_metric_name_taken", "message": "A library metric that is not archived already has this name."}}`,
  and nothing changes
- **Archive, not delete**: there is no `DELETE` (405). An archived library
  metric keeps its uses and can be restored
- **Uses**: exactly one of `library_metric_id` and `experiment_id` (422
  otherwise; 404 when it names nothing). Each use gives the experiment's id,
  name and status, the metric's id and name, its `library_metric_id`, and
  `differing_fields`: the copied fields whose value the metric no longer
  shares with the library metric, in the order above, empty when the copy
  matches. At most 1000, by experiment name, with `total`
- **Errors**: 403 without permission, 404 for an unknown library metric, 405
  for `DELETE`, 409 for a name that is taken, and 422 as above or for a
  `search` with a control character
- **Audit**: `library_metric_create`, `library_metric_update`,
  `library_metric_archive` and `library_metric_restore`, one entry per change
  ([Audit logging](audit-logging.md))

## Feature Flag Endpoints

### List Feature Flags
- **Endpoint**: `GET /api/v1/feature-flags/`
- **Description**: List feature flags with filtering and pagination. Every role can list
  every flag.
- **Headers**: Authorization: Bearer {token}
- **Query Parameters**:
  - status: string (optional): `ACTIVE`, `INACTIVE` or `ARCHIVED`, in upper case (each
    item's own `status` is lower case)
  - skip: int (default: 0; 0 to 9223372036854775807)
  - limit: int (default: 100; 0 to 9223372036854775807, and `0` answers no items)
  - search: string (optional): matches part of the name or the key, in any case
- **Response**: 200 OK. `total` counts every flag that matches `status` and `search`, not
  only the ones on this page.
  ```json
  {
    "items": [
      {
        "id": "string (UUID)",
        "key": "string",
        "name": "string",
        "description": "string or null",
        "status": "active",
        "is_active": true,
        "rollout_percentage": 0,
        "targeting_rules": null,
        "default_value": false,
        "value_type": "boolean",
        "on_value": true,
        "off_value": false,
        "tags": null,
        "owner_id": "string (UUID) or null",
        "created_at": "datetime",
        "updated_at": "datetime"
      }
    ],
    "total": 1,
    "skip": 0,
    "limit": 100
  }
  ```

### Get User Feature Flags
- **Endpoint**: `GET /api/v1/feature-flags/user/{user_id}`
- **Description**: Get all feature flags evaluated for a user
- **Headers**: X-API-Key: {api_key}
- **Path Parameters**:
  - user_id: string, 1 to 255 characters
- **The user id in the path**: percent-encode it (`team/42` is `team%2F42`); the SDKs do.
  Everything after `/user/` is the id, so `/user/team/42` also asks for `team/42`, and a
  trailing slash is part of the id. An empty id answers 422.
- **Query Parameters**:
  - context: object (optional), URL-encoded JSON; at most 8,192 bytes and 10 levels deep
    ([Targeting Context Limits](#targeting-context-limits))
- **Response**: 200 OK
  ```json
  {
    "feature_flag_key": true,
    "another_flag": false
  }
  ```

A flag whose stored rules the server cannot read (only a direct database write leaves one) answers
`false`, and the other flags are unaffected.

### Archived Flags
An archived flag stays archived until it is unarchived:

| Request | On an archived flag |
|---|---|
| `PUT /api/v1/feature-flags/{id}` with `"is_active": true` | 400, flag unchanged |
| `POST /api/v1/feature-flags/{id}/activate` | 400, flag unchanged |
| `POST /api/v1/feature-flags/{id}/enable` | 400, flag unchanged |
| `POST /api/v1/feature-flags/{id}/toggle` | 400, flag unchanged |
| `POST /api/v1/feature-flags/bulk-toggle`, `"action": "enable"` | 200; that flag's result has `"success": false` and the same sentence in `error`; the other flags are processed |
| `PUT` with `"is_active": false`, `/deactivate`, `/disable`, bulk `disable` | 200, still archived |
| `POST /api/v1/feature-flags/{id}/unarchive` | 200, now inactive |

Each 400 carries the detail `This flag is archived. Unarchive it before turning it on.`

### Unarchive Feature Flag (beta)
- **Endpoint**: `POST /api/v1/feature-flags/{flag_id}/unarchive`
- **Description**: Move an archived flag to inactive. It is not turned on; do that
  separately. A flag that is not archived is returned unchanged. Written to the audit
  log as `feature_flag_update` (`ARCHIVED` to `INACTIVE`).
- **Headers**: Authorization: Bearer {token}
- **Permissions**: ADMIN and DEVELOPER, and in the full profile anyone whose custom role or
  direct grant gives `feature_flag (update)`; anyone else gets 403
- **Response**: 200 OK, the flag (the same shape as `GET /api/v1/feature-flags/{flag_id}`)
- **Errors**: 403 without permission to change flags, 404 for an unknown flag

### Flag environments (beta)
A flag has settings of its own in `production`, `staging` and `development`: whether it is on,
its rollout percentage and its targeting rules. Production's are the flag's own. In staging and
development a flag is off until someone configures it there.

| Endpoint | What it does |
|---|---|
| `GET /api/v1/environments` | The three environments, each with `requires_approval` and `approver_role` |
| `PUT /api/v1/environments/{environment}` | Turn approval for flag changes on or off there, and say who approves. A superuser only |
| `GET /api/v1/feature-flags/{flag_id}/environments` | The flag's settings in each |
| `GET /api/v1/feature-flags/{flag_id}/environments/{environment}` | Its settings in one |
| `GET /api/v1/environments/{environment}/feature-flag-settings?flag_id={id}` | Several flags' settings in one: `flag_id` 1 to 100 times; an id that names no flag has no entry |
| `PUT /api/v1/feature-flags/{flag_id}/environments/{environment}` | Change its settings in one |
| `POST /api/v1/feature-flags/{flag_id}/environments/{target}/promote` | Copy its settings into `target` from the environment the body names |

- **Headers**: Authorization: Bearer {token}
- **Permissions**: any signed-in user may read. Changing and promoting need ADMIN or DEVELOPER,
  and in the full profile anyone whose custom role or direct grant gives
  `feature_flag (update)`; anyone else gets 403
- **Settings**: `{"environment", "status", "is_active", "rollout_percentage", "targeting_rules", "configured", "updated_at"}`.
  `configured` is `false` for a flag nobody has configured in staging or development. An
  archived flag's `status` is `archived` in every environment
- **PUT body**: `{"is_active", "rollout_percentage", "targeting_rules", "split"}`, each optional;
  only the fields sent change, and `targeting_rules: null` clears the rules, `split: null` the
  split. A change to `production` is
  the one `PUT /api/v1/feature-flags/{flag_id}` makes, except where the environment requires
  approval
- **Promote body**: `{"from": environment}`. `is_active`, `rollout_percentage`,
  `targeting_rules` and `split` are copied, all four together, and nothing else: not the flag's
  value type, on value and off value, its rollout schedules or its safety configuration
- **Errors**: 400 for `is_active: true` on an archived flag; 403 without permission to change
  flags; 404 for an unknown flag; 409 when the environment requires approval and the flag already
  has a change waiting there; 422 for a name that is not an environment, for a field the
  routes do not read, for rules a flag update refuses, or for `from` naming the target; 500 when
  the change cannot be saved with its audit entry, and then nothing is changed
- **202**: where the environment requires approval and the change would change what it serves,
  the `PUT` and the promotion apply nothing and answer `{"approval_request": {...}}`, the request
  with the status `pending`. A change that would change nothing answers 200 as before
- **Approval setting body**: `{"requires_approval", "approver_role"}`, each optional; only the fields
  sent change. `approver_role` is `ADMIN` or `DEVELOPER`, who approves besides superusers. The
  answer is the environment as stored: `{"key", "name", "default", "requires_approval", "approver_role"}`.
  An empty body, or values the environment already has, change nothing and write no audit entry. A
  request that is waiting stays waiting, and an approver of the stored role decides it
- **Approval setting errors**: 403 `Not enough permissions` for anyone but a superuser; 422 for an
  unknown field, a null or a value that is not allowed; 500 when the setting cannot be saved with
  its audit entry, and then nothing is changed. The change is recorded as `environment_policy_update`
- Archiving a flag with bulk toggle turns it off in staging and development too; unarchiving it
  leaves it off there

### Approval requests (beta)
Where an environment [requires approval](../feature-flags/environments.md#approvals-beta), a change
to what it serves is filed as an approval request, and an approver applies it later.

| Endpoint | Who may call it | What it does |
|---|---|---|
| `GET /api/v1/approval-requests` | any signed-in user | A page of requests, newest first |
| `GET /api/v1/approval-requests/{request_id}` | any signed-in user | One request |
| `POST /api/v1/approval-requests/{request_id}/approve` | an approver for the request's environment: a superuser, an ADMIN, and under a `DEVELOPER` policy a DEVELOPER; never the requester | Applies the change now |
| `POST /api/v1/approval-requests/{request_id}/reject` | the same | Rejects it; nothing is applied |
| `POST /api/v1/approval-requests/{request_id}/cancel` | the requester or a superuser | Cancels it; nothing is applied |

- **Headers**: Authorization: Bearer {token}
- **List query**: `status` (`pending`, the default, `applied`, `rejected`, `cancelled` or
  `failed`), `environment`, `feature_flag_id` and `limit` (1 to 100, default 50). The answer is
  `{"items", "total", "limit"}`: the newest `limit` matches, and `total` counts every match
- **A request carries**: `id`, `feature_flag_id`, `flag_key`, `environment`, `status`,
  `requested_at`, `decided_at`, `decision_comment`, `can_approve` and `can_cancel`, the last two
  for the caller. Who asked is `requested_by` and `requested_by_email`, who decided
  `decided_by` and `decided_by_email`. They are filled for whoever may read the whole audit log,
  who asked also for the requester and for that environment's approvers, who decided also for the
  decider, and are `null` for everyone else
- **Summary**: every answer about a request carries `summary`, the change to each of `is_active`,
  `rollout_percentage`, `targeting_rules` and `split` as `{"before", "after"}`, `null` for a
  setting the request leaves as it was; the rules and the split are only `none` or `set`. A list
  item carries no more; an answer about one request also carries `changes`, the settings it sends,
  and `base`, the environment's settings when it was requested
- **Approve body**: `{"comment"}`, optional, up to 2,000 characters. The answer is the request,
  now `applied`. It applies only while the environment still has the settings the request was made
  against: otherwise the request is `failed` and the answer is 409. A change refused now (the
  flag archived since: 400; rules, a split or a segment that cannot be used: 422) fails the
  request too
- **Reject body**: `{"comment"}`, the reason, 1 to 2,000 characters and required. The answer is the
  request, now `rejected`
- **Cancel**: no body. The answer is the request, now `cancelled`
- **Errors**:
  - 401 without a sign-in.
  - 403 for someone who may not decide: `Only an approver for <environment> can approve or reject this change: a user with the ADMIN role, or a superuser.`
  - A custom role or direct grant is not an approver, and under a `DEVELOPER` policy that text names `the DEVELOPER or ADMIN role`.
  - 403 for the requester: `You requested this change. Another approver must approve it.`
  - 403 for anyone but the requester or a superuser who cancels: `Only the user who requested this change, or a superuser, can cancel it.`
  - 404 for an unknown request.
  - 409 for a request that is not pending: `This approval request is already <status>.`
  - 409 when approving after the environment's settings changed: `This flag's settings in <environment> changed after the request was made, so the request failed and nothing was applied. Request the change again.`
  - 422 for a missing or too long reason.
  - 500 when the decision cannot be saved with its audit entry, and then nothing is changed.
- A request, its decision and an applied change are in the audit log as `approval_request_create`,
  `approval_request_approve`, `approval_request_reject`, `approval_request_cancel` and
  `approval_request_fail`; see [Audit logging](audit-logging.md#action-types)

### Flag prerequisites (beta)
A flag can require other flags. It is on for a user only while each flag it requires is on for
that user, and serves the value named where there is one; otherwise the user gets its off value
and `reason: "prerequisite"`. The list belongs to the flag and applies in every environment: each
requirement is checked in the environment of the API key that asks.

| Endpoint | What it does |
|---|---|
| `GET /api/v1/feature-flags/{flag_id}/prerequisites` | The flags it requires, and the keys of the flags that require it |
| `PUT /api/v1/feature-flags/{flag_id}/prerequisites` | Replace the flags it requires; `[]` clears them |

- **Headers**: Authorization: Bearer {token}
- **Permissions**: any signed-in user may read. Setting them needs ADMIN or DEVELOPER, and in the
  full profile anyone whose custom role or direct grant gives `feature_flag (update)`; anyone else
  gets 403
- **PUT body**: `{"prerequisites": [...]}`, at most 10 entries, each
  `{"key": "<flag key>", "is": "on"}` or `{"key": "<flag key>", "value": <value>}`, never both
- **Response**: 200 OK, the list as stored and the keys of the flags that require this one, both
  sorted by key
  ```json
  {"prerequisites": [{"key": "new-checkout", "is": "on"}, {"key": "plan", "value": "pro"}],
   "required_by": ["checkout-banner"]}
  ```
- **A value**: the flag required must be on for the user and serve that value. A boolean flag can
  only be required to be on. A value is checked against the flag's value type, is never its off
  value, and is one it serves while on in some environment now: its on value, a value of its
  split, or a rule's own value
- **Errors**: 403 without permission to change flags; 404 `{"detail": "Feature flag not found"}`
  for an unknown flag; 422 for a body of another shape; 500 when the change cannot be saved with
  its audit entry, and then nothing is changed

An entry that cannot be stored answers 422 at its place (`loc` ends with the entry's index and
`key` or `value`), with one of these messages, none of which repeats a key that was sent:

| Message | When |
|---|---|
| `listed twice` | The key is earlier in the list |
| `no flag has this key` | No flag has the key |
| `a flag cannot be its own prerequisite` | The key is the flag's own |
| `a boolean flag can only be required to be on: send "is": "on"` | A value for a boolean flag |
| `this is the flag's off value, which it serves while it is off, so it cannot be required: send "is": "on" or a value it serves while it is on` | The flag's off value |
| `the flag does not serve this value in any environment now` | Any other value it does not serve |

A list that would break a limit answers 409 with `detail` `{"code", "message", "path"}`, the keys
read from the stored flags, and changes nothing:

| `code` | When |
|---|---|
| `prerequisite_cycle` | A flag would require itself, directly or through other flags |
| `prerequisite_too_deep` | A chain of prerequisites through this flag would be longer than 3 links (A requires B, B requires C and C requires D is 3) |
| `prerequisite_reach` | A flag would reach more than 20 flags through prerequisites |

An archived flag can be required: it is off everywhere, so the flags that require it are off.
Sending the stored list changes nothing and writes no audit entry; a change writes one
`feature_flag_update` entry, saved with it, with the keys required before and after and
`changed_fields` naming `prerequisites`. A change to a flag,
approved or not, also changes the flags that require it: turning it off turns them off.

**Deleting a flag that other flags require** answers 409 and deletes nothing:

```json
{"detail": {"code": "flag_is_prerequisite",
            "message": "This flag is a prerequisite of 1 flag. Remove it from their prerequisites first.",
            "feature_flags": [{"id": "…", "key": "checkout-banner", "name": "Checkout banner",
                               "environments": ["production"]}]}}
```

Each of `feature_flags` is a flag that requires it, by key; `environments` are the ones it is on
in now. Remove the flag from their prerequisites, then delete it. Turning it off or archiving it
is allowed, and keeps those flags off.

**Upgrading.** Add prerequisites only once every API task runs this release: a release before
0.50.0 serves a flag without checking its prerequisites.

### The flag ruleset's second format (beta)
- **Endpoint**: `GET /api/v1/sdk/ruleset?schema=2`
- **Description**: The ruleset a server-side SDK evaluates flags from
  ([Local evaluation](../sdk/local-evaluation.md)) has two formats. With no `schema`, or
  `schema=1`, the route answers schema 1, the format the SDKs read, exactly as before the
  parameter. With `schema=2` it answers schema 2, in which a string, number or json flag with a
  split or with a rule's own value, and a flag that requires other flags, are local entries
  rather than remote ones.
- **Headers**: `X-API-Key: {api_key}`, a key with the `sdk:ruleset` scope: the keys that get
  schema 1 get schema 2, and no others.
- **Schema 2 adds**: `split_bucketing` (`md5-mod100-split-v1`) to the document, and to a local
  entry `split` (each value and its whole-number weight, in stored order), a `value` on each rule
  and `default_rule` that has one of its own, and `prerequisites` (each `{"key", "is": "on"}` or
  `{"key", "value"}`, sorted by key). Each is there only when the flag has one. A flag that
  requires others stays remote when one of them, directly or through another, is remote or
  missing, when a boolean flag is required by value, when its prerequisites form a cycle, a chain
  of more than 3 links or reach more than 20 flags, or when it has a requirement it cannot read.
- **ETag**: each format has its own, and one format's never answers 304 to the other's request
- **Errors**: anything but exactly one `1` or one `2` (`3`, `02`, `2.0`, an empty value, or
  `schema` given twice, even with the same value) answers 422 with
  `{"detail": "The ruleset schema must be 1 or 2."}`, after the key's 401 or 403. `Schema=2` is
  another parameter: it is ignored, and the answer is schema 1.
- The published SDKs ask for schema 1, and each one refuses a schema 2 document by its format.

## Tracking Endpoints

All tracking endpoints use API-key authentication (`X-API-Key`). They address experiments and flags by
their public `key`, except `POST /api/v1/tracking/events`, which takes ids. They use the same `SDK_RATE_LIMIT_PER_MINUTE` limit (default 6000/min), counted per client address and per path, so each flag key, user id or other id in a path is its own counter; the exception is
`POST /api/v1/tracking/assign/batch`, which has its own limit of 60 requests a minute.

### Assign User to Experiment
- **Endpoint**: `POST /api/v1/tracking/assign`
- **Description**: Return the user's variant for an ACTIVE experiment. Sticky per user; bandit experiments
  route new users by the current `BanditState` weights. Every call for an enrolled user records a view
  event (the user saw the experiment): the first call and every later sticky call alike.
- **Eligibility**: a new user is first checked against the global holdout, the experiment's mutual
  exclusion group, its targeting rules (evaluated against `context`) and, last, its
  [traffic coverage](#traffic-coverage-beta). An ineligible user still gets
  200 OK with the control variant, `assigned: false` and `reason` set to `holdout`, `mutual_exclusion`,
  `targeting` or `coverage`; no assignment and no view event are recorded for them. While a measurable
  [global holdout](mutual-exclusion-groups.md#global-holdout) is active, the user is still recorded for
  its results. A user who already has an assignment keeps it.
- **An experiment that is not ACTIVE**: a draft, or a paused, completed or archived experiment, answers
  every user, enrolled or not, with 200 OK, its control variant, `assigned: false` and `reason` set to
  its status: `draft`, `paused`, `completed` or `archived`. Nothing is recorded. Users who were
  assigned keep their assignment, so when a paused experiment is started again each of them gets
  their variant back. A draft with no control variant answers 404.
- **Balanced experiments**: for an experiment that balances within groups, a new user's variant also
  depends on the users of their group assigned before them; the group is read from the top level of
  `context` ([Balancing the split within groups](#balancing-the-split-within-groups-beta)).
- **Headers**: X-API-Key: {api_key}
- **Body**: `{"experiment_key": string, "user_id": string, "context": object?}`; `context` at most
  8,192 bytes and 10 levels deep ([Targeting Context Limits](#targeting-context-limits))
- **Response**: 200 OK
  ```json
  {
    "experiment_key": "string",
    "user_id": "string",
    "variant_id": "uuid",
    "variant_name": "string",
    "is_control": false,
    "configuration": {},
    "assigned": true,
    "reason": "assigned"
  }
  ```
  `assigned` is `false` when the user was not enrolled; `reason` is `assigned`, `holdout`,
  `mutual_exclusion`, `targeting` or `coverage`, or the status of an experiment that is not ACTIVE.
- **Errors**: 404 when no experiment has that key (`No experiment has the key 'checkout'.`), or for a
  draft with no control variant; 422 when `context` is over a [limit](#targeting-context-limits)

### Assign a List of Users to an Experiment (beta)
- **Endpoint**: `POST /api/v1/tracking/assign/batch`
- **Description**: Assign up to 1,000 users to an ACTIVE experiment in one request. Each user gets
  what `POST /api/v1/tracking/assign` would give them, with the bandit weights read at the start of
  the request: the same eligibility checks for a new user (global holdout, mutual exclusion group,
  targeting rules against that user's `context`, traffic coverage) and the same sticky answer for
  a user already assigned. Users are processed in the order sent, and each new assignment is saved on its own.
  Only assignments are recorded: the user's first `POST /api/v1/tracking/assign` (from an SDK, when
  they actually see the experiment) records the view. Assigned users count in the experiment's
  results from the moment they are assigned, and for a bandit experiment they count as pulls.
  See [Assign a customer list to an experiment](../guides/assign-customer-list.md).
- **Headers**: `X-API-Key: {api_key}`, a key with the `sdk:ruleset` scope whose owner can change
  feature flags and experiments: an ADMIN, a DEVELOPER, a superuser, or in the full profile anyone
  whose custom roles or direct grants give `feature_flag (update)` and `experiment (update)`.
  That scope also lets the key download every feature flag's targeting
  rules (`GET /api/v1/sdk/ruleset`), so keep the key on a server; see
  [Scopes](../security/api-keys.md#scopes).
- **Body**: `{"experiment_key": string, "users": [{"user_id": string, "context": object?}]}`
  - `users`: 1 to 1,000 entries; each `user_id` 1 to 255 characters and different from every other
    in the request.
  - Unknown fields are refused, in the body and in each user.
  - Each user's `context`: at most 8,192 bytes and 10 levels deep
    ([Targeting Context Limits](#targeting-context-limits)).
- **Response**: 200 OK
  ```json
  {
    "experiment_key": "spring-email",
    "variants": {
      "7b0a1a2e-4c3d-4f5e-8a9b-0c1d2e3f4a5b": {"name": "control", "is_control": true, "configuration": {"subject": "Spring sale"}},
      "c41f9e10-2b7a-4d8e-9f01-3a5b6c7d8e9f": {"name": "urgent", "is_control": false, "configuration": {"subject": "48 hours left"}}
    },
    "assignments": [
      {"user_id": "cust-001", "variant_id": "c41f9e10-2b7a-4d8e-9f01-3a5b6c7d8e9f", "assigned": true, "reason": "assigned"},
      {"user_id": "cust-002", "variant_id": "7b0a1a2e-4c3d-4f5e-8a9b-0c1d2e3f4a5b", "assigned": false, "reason": "holdout"}
    ],
    "counts": {"assigned": 1, "holdout": 1, "mutual_exclusion": 0, "targeting": 0, "coverage": 0}
  }
  ```
  `assignments` is in request order, one entry per user. `assigned: false` means the user was not
  enrolled and no assignment was recorded for them; `variant_id` is then the control, the experience to
  show them, and `reason` says why: `holdout` (the user is in the global holdout),
  `mutual_exclusion` (the user is enrolled in, or hashed to, another experiment of the same mutual
  exclusion group), `targeting` (the user's `context` does not match the experiment's targeting
  rules) or `coverage` (the user is outside the experiment's
  [traffic coverage](#traffic-coverage-beta)). `counts` always has all five keys, and they add up
  to the number of users sent.
- **Errors**: see the table below. A 409 or a 500 may follow partial assignment: the users before the
  failure are assigned. Send the same request again; that is safe, because assignments are sticky.
  Any other 4xx assigns nobody.
- **Rate limit**: 60 requests a minute per client address, counted separately from the other
  tracking routes (60 × 1,000 = 60,000 users a minute). Over it the API answers 429 with
  `Retry-After: 60`; wait that long before sending again.

| Status | When | `detail` |
|---|---|---|
| 401 | no key | `API key missing` |
| 401 | an unknown, expired or revoked key | `Invalid API Key` |
| 401 | the key's owner is inactive | `Invalid API Key` |
| 403 | the key lacks the scope | `This API key does not have the 'sdk:ruleset' scope. Create a key with the 'sdk:ruleset' scope for server-side SDK use.` |
| 403 | the key's owner can no longer change feature flags: given `feature_flag (update)` neither by their role nor, in the full profile, by a custom role or direct grant | `This key's owner can no longer change feature flags, so the key is refused for server-side SDK use.` |
| 403 | the key's owner can change feature flags but not experiments; nobody is assigned | `This key's owner cannot change experiments, so the key cannot assign users in a batch, and nobody was assigned. Use a server-side key whose owner can change experiments.` |
| 404 | no ACTIVE experiment has that key | `Active experiment with key 'spring-email' not found` |
| 409 | the experiment was paused, completed or deleted (or its variants changed) during the request | `The experiment changed during the request. Users earlier in the list may already be assigned; resending the same request is safe.` |
| 422 | `users` is empty | loc `["body","users"]`, msg `List should have at least 1 item after validation, not 0` |
| 422 | more than 1,000 users | loc `["body","users"]`, msg `at most 1,000 users per request; split the list` |
| 422 | a `user_id` appears twice | loc `["body","users",4,"user_id"]`, msg `duplicate user_id; each user may appear once per request (first seen at users[1])` |
| 422 | a `user_id` empty or over 255 characters, an unknown field, or text the database cannot store | pydantic's message at the field's loc |
| 422 | a user's `context` over a [limit](#targeting-context-limits) | `users[3]: Targeting context nested more than 10 levels deep` or `users[3]: Targeting context larger than 8192 bytes`, with that user's position |
| 429 | over 60 requests a minute | `Too Many Requests. Please slow down and retry after a moment.`, with `Retry-After` |
| 500 | anything else | `Could not assign the users to the experiment (request ID: <id>).` |

A 422 names positions and fields, never the ids that were sent.

### Track Event
- **Endpoint**: `POST /api/v1/tracking/track`
- **Description**: Record one event. `experiment_key` and `feature_flag_key` are both optional.
  An event with no key is stored as history and counts in no experiment's results; tag outcome
  events. A key that is given but not found answers 404.
  While the experiment is running (ACTIVE), the event is tagged with the variant the user is
  assigned to. An event for a draft, paused, completed or archived experiment is stored with the
  experiment and no variant, so it counts in no variant's results.
  An event for a user who is not yet assigned is stored with no variant too, and counts in no
  variant's results even after the user is assigned: assign the user first
  ([How events count](../guides/how-events-count.md)).
  `event_type` is free text (SDKs send the event name); `event_name` defaults to `event_type`. Metrics count
  events by `event_name`: a metric with `event_name: "purchase"` counts every `purchase` event.
  Which metrics read `value`: a revenue, duration or custom metric adds it up per user; a count
  metric counts the event and does not read it; a conversion metric does not read it.
  `event_id` names one occurrence of the event: text of up to 255 characters, compared exactly;
  missing, `null` and `""` mean none. An event sent again with the same `event_id`, user,
  experiment, flag and event name is not stored again; see
  [How events count](../guides/how-events-count.md#sending-an-event-again).
  Event names that start with `reserved::` are reserved: an event whose `event_type` or
  `event_name` starts with it (compared exactly, case-sensitive) is refused, with 422 from
  `/tracking/track` and `/tracking/events` and an entry in `errors` from `/tracking/batch`,
  and nothing is stored for it.
- **Event limits**: `metadata` may nest at most 64 levels,
  every JSON object and array a level and the object itself the first, so `{"a": {"b": 1}}` is 2
  levels. `/tracking/track`, `/tracking/batch` and `/tracking/events` also hold it to 16,384 bytes
  as compact JSON (no spaces, characters not escaped) in UTF-8, and check depth first. Over either
  limit `/tracking/track` and `/tracking/events` answer 422 and `/tracking/batch` reports the entry
  in `errors`; nothing is stored for the event, even when one with that `event_id` is already
  stored, and events stored before the limits are not changed. `/tracking/events` accepts
  `properties` as well as `metadata`, with the same limits. A refusal on `/tracking/track` and
  `/tracking/batch` reads `Invalid event: properties not valid` for either limit, `properties`
  being what the stored event calls `metadata`; `/tracking/events` names the field and the limit.
  A `timestamp` at the very edge of the date
  range whose UTC offset moves it past 0001-01-01 or 9999-12-31 answers 422 too. `/tracking/batch`
  and `/tracking/events` hold events to the same limits; in a batch the entry is reported in
  `errors` and the others are stored.
- **Numbers**: `value` must be a finite number from -1e12 to 1e12, both included. Another value
  answers 422 (`Invalid event: value not valid`) and nothing is stored. Every other number in the
  body, in `metadata` for example, must be finite. NaN, Infinity and -Infinity, and a number too
  large for a double such as `1e400`, answer 422 with `"type": "finite_number"` at their place in
  the body, and nothing is stored. This query lists, per experiment, the events already stored
  whose `value` is outside that range, NaN and the infinities included (the schema is
  `experimentation` unless `POSTGRES_SCHEMA` names another):

    ```sql
    SELECT experiment_id, count(*) FROM experimentation.events WHERE abs(value) > 1e12 GROUP BY 1;
    ```

- **Headers**: X-API-Key: {api_key}
- **Body**: `{"event_type": string, "event_name": string?, "user_id": string, "experiment_key": string?, "feature_flag_key": string?, "value": number?, "metadata": object?, "timestamp": datetime?, "event_id": string?}`
- **Response**: 200 OK (the stored event, with `"duplicate": false` and the `event_id` sent, or null); 200 OK with `"duplicate": true` for an event already stored with that `event_id`: `id` is the stored event's, every other field is this request's, and nothing is written; 404 a key that was given was not found; 422 invalid body, an `event_id` that is not text or is over 255 characters among them

### Batch Track Events
- **Endpoint**: `POST /api/v1/tracking/batch`
- **Description**: Record up to 100 events (same shape as `/track`) in one request. An entry with no
  key is stored as history, not refused; an entry whose key is not found is reported in `errors`.
  Each entry is tagged with a variant as `/track` tags it: only while its experiment is running.
  An entry already stored with its `event_id` (an earlier request's, or an earlier entry of this
  one) counts in `success_count` and in `duplicate_count`, and nothing is written for it.
- **Numbers**: as on `/track`. An entry whose `value` is outside -1e12 to 1e12 is reported in
  `errors` and the others are stored. A non-finite number anywhere in a `/batch` body refuses the
  whole request and stores none of its events, while a `value` outside -1e12 to 1e12 fails only
  its own entry.
- **Response**: 200 OK `{"success_count": int, "failure_count": int, "duplicate_count": int, "errors": [...]|null}`; 422 above 100 events, or one entry invalid (its `event_id` among them), and none is stored. An entry that is valid as a request but refused when its event is built (metadata nested too deep or larger than 16,384 bytes, an edge `timestamp`, a key not found) is reported in `errors` and the others are stored

### Track Event by Ids
- **Endpoint**: `POST /api/v1/tracking/events`
- **Description**: Same as `/track` but keyed by internal ids (`experiment_id`, `variant_id`, `feature_flag_id`);
  `event_name` is required. It stores the `variant_id` it is given, whatever the experiment's status.
  It takes `event_id` as `/track` does, and the same event sent through either route is stored
  once.
- **Numbers**: as on `/track`; a `value` outside -1e12 to 1e12 answers 422 at `["body", "value"]`.
- **Headers**: X-API-Key: {api_key}
- **Response**: 200 OK (the stored event, or `"duplicate": true` as from `/track`); 404 an id names no stored row, and nothing is stored: the detail names
  each such field, for example `No experiment has that experiment_id.`; 422 invalid body, or an id that is not a UUID

### Get User Assignments
- **Endpoint**: `GET /api/v1/tracking/assignments/{user_id}`
- **Description**: Get user's experiment assignments
- **Headers**: X-API-Key: {api_key}
- **Path Parameters**:
  - user_id: string
- **The user id in the path**: percent-encode it (`team/42` is `team%2F42`); the SDKs do.
  Everything after `/assignments/` is the id, so `/assignments/team/42` also asks for
  `team/42`, and a trailing slash is part of the id. An empty id answers 422. An id with no
  assignments answers `[]`.
- **Query Parameters**:
  - active_only: boolean (default: true). `false` also lists ended experiments'
    assignments, but none of an experiment whose assignments were deleted by age
    ([Data Retention](../self-hosting/data-retention.md)).
- **Response**: 200 OK
  ```json
  [
    {
      "id": "string (UUID)",
      "user_id": "string",
      "experiment_id": "string (UUID)",
      "experiment_name": "string",
      "variant_id": "string (UUID)",
      "variant_name": "string",
      "is_control": true,
      "created_at": "datetime"
    }
  ]
  ```
- **Linked ids**: for an id linked to another as one person
  ([below](#link-an-anonymous-id-to-a-known-user-id-beta)), the list holds the person's
  assignments, one per experiment (the one stored first), each with `user_id` the id in the path.

### Link an Anonymous Id to a Known User Id (beta)
- **Endpoint**: `POST /api/v1/tracking/alias`
- **Description**: Record that an anonymous id and a known user id are one person, from your
  backend, when you learn who the visitor is. From then on the tracking routes answer either id
  as that person: in each experiment the assignment stored first among the person's ids answers
  for all of them, and an id with no assignment of its own gets no second one. An event either id
  sends to an experiment is stored under the id that holds that assignment and counts for it
  ([How events count](../guides/how-events-count.md#ids-linked-as-one-person)). Nothing recorded
  before the link is moved or changed, and flags are not linked.
- **Rules**: an anonymous id is linked to one user id and never moved to another. Links are one
  level deep: an id that has anonymous ids linked to it is not itself linked, and nothing is
  linked to an id linked as an anonymous id. A user id has at most 100 anonymous ids. The two ids
  are compared exactly.
- **Headers**: `X-API-Key: {api_key}`, a server-side key: one with the `sdk:ruleset` scope whose
  owner can change feature flags, which is an ADMIN, a DEVELOPER, a superuser, or in the full
  profile anyone whose custom roles or direct grants give `feature_flag (update)`. Unlike batch
  assignment, the owner need not be able to change experiments. See
  [Scopes](../security/api-keys.md#scopes).
- **Body**: `{"anonymous_id": string, "user_id": string}`, each 1 to 255 characters. The ids go in
  the body only, never in the path.
- **Response**: 200 OK
  ```json
  {"anonymous_id": "visitor-7f3a92", "user_id": "customer-1042", "created": true}
  ```
  `created` is `false` when that exact link already exists, and then nothing is written.
- **Errors**: see the table below. Nothing is written for any of them, and no `detail` names
  either id.
- **Rate limit**: the tracking routes' limit, `SDK_RATE_LIMIT_PER_MINUTE` a minute per client
  address and path.

| Status | When | `detail` |
|---|---|---|
| 401 | no key | `API key missing` |
| 401 | an unknown, expired or revoked key, or one whose owner is deactivated | `Invalid API Key` |
| 403 | the key lacks the scope | `This API key does not have the 'sdk:ruleset' scope. Create a key with the 'sdk:ruleset' scope for server-side SDK use.` |
| 403 | the key's owner can no longer change feature flags | `This key's owner can no longer change feature flags, so the key is refused for server-side SDK use.` |
| 409 | the `anonymous_id` is linked to a different `user_id` | `That anonymous_id is already linked to a different user_id. An anonymous_id can be linked to one user_id.` |
| 409 | the `anonymous_id` has ids linked to it | `That anonymous_id already has other ids linked to it, so it cannot itself be linked. Links are one level deep; check that the two ids are not swapped.` |
| 409 | the `user_id` is linked as an anonymous id | `That user_id is itself linked to another user_id, so nothing can be linked to it. Links are one level deep; link to the user_id it is linked to, or check that the two ids are not swapped.` |
| 409 | the `user_id` already has 100 anonymous ids | `That user_id already has 100 anonymous_ids linked to it, the most allowed, so this anonymous_id was not linked.` |
| 422 | the two ids are equal | loc `["body"]`, msg `anonymous_id and user_id must differ.` |
| 422 | either id is exactly `anonymous` or `anon` | loc `["body","anonymous_id"]` or `["body","user_id"]`, msg `must identify one visitor or customer: 'anonymous' and 'anon' are placeholders shared by many and cannot be linked` |
| 422 | an id missing, empty or over 255 characters, or text the database cannot store | pydantic's message at the field's loc |
| 429 | over the limit | `Too Many Requests. Please slow down and retry after a moment.`, with `Retry-After` |
| 500 | anything else | `Could not link the two ids (request ID: <id>).` |

Only `anonymous` and `anon` are refused as placeholders: `Anonymous`, `ANON` or `anonymous-1` is
an id like any other, so send each visitor's own id.

## Admin Endpoints

### List Users (Admin)
- **Endpoint**: `GET /api/v1/admin/users`
- **Description**: List all users, newest first (superuser only)
- **Headers**: Authorization: Bearer {token}
- **Query Parameters**:
  - skip: int (default: 0)
  - limit: int (default: 100, max: 100)
  - search: string (optional, at most 100 characters). Lists only the users
    whose username, email, first name or last name contains the term, ignoring
    letter case. The term is matched literally: `%`, `_` and `\` are ordinary
    characters, not wildcards. Leading and trailing spaces are ignored, and an
    empty or all-space term lists every user. `total` counts the matching
    users, so `skip`/`limit` page through the matches. A term matching nothing
    answers 200 with `"items": []` and `"total": 0`. Each column is matched
    on its own, so `Jane Smith` does not match a first name `Jane` and last
    name `Smith`; search for either part.
- **Errors**: 422 when `search` is longer than 100 characters or contains a
  NUL character.
- **Response**: 200 OK
  ```json
  {
    "items": [
      {
        "id": "string",
        "username": "string",
        "email": "string",
        "full_name": "string",
        "is_active": true,
        "is_superuser": false,
        "role": "VIEWER",
        "created_at": "datetime",
        "updated_at": "datetime",
        "last_login": "datetime",
        "preferences": {}
      }
    ],
    "total": 100,
    "skip": 0,
    "limit": 100
  }
  ```
- **Fields**: `full_name` is the first and last name joined by a space (or
  whichever one is set), and `null` when neither is. `email`, `role`,
  `last_login` and `preferences` may be `null`.

### Update User (Admin)
- **Endpoint**: `PUT /api/v1/admin/users/{user_id}`
- **Description**: Update any user, including `is_superuser` (superuser only)
- **Headers**: Authorization: Bearer {token}
- **Request Body**: as Update User; `password` is treated the same way
- **In the dashboard**: the Edit user dialog calls it for a name, username,
  email, superuser flag or new password, with the username and email every time.
- **Your own access**: a superuser cannot remove their own superuser access or
  deactivate their own account here; another superuser does it. The request is
  refused when it would change your own `is_superuser` or `is_active` from
  `true` to `false`, and nothing in it is written, other fields included.
  Resending the stored values (`true`) is accepted, so a client that reads the
  account and sends it back with an edit is not refused.
- **During a concurrent change**: a request that turns off another superuser's
  `is_superuser` or `is_active` first waits for any change in progress to an
  active superuser's account, then checks that you are still an active
  superuser. If another administrator has just deactivated or deleted your
  account, the answer is 400 "Inactive user"; if they have just removed your
  superuser access, 403 "Not enough permissions". Nothing is written either
  way. The wait is at most 5 seconds; a request that would wait longer answers
  500 and writes nothing.
- **Audit log**: a change to `is_superuser` is recorded as `role_assign`, with
  the role and superuser flag before and after, and a change to `is_active` as
  `user_deactivate` or `user_activate`, in the same transaction as the change.
  A change to `username`, `email`, `full_name` or `password` is recorded as
  one `user_update`: the username before and after, the other fields by name
  only. If the entry cannot be written, nothing is saved.
- **Response**: 200 OK, the user
- **Errors**: 400 "You can't remove your own superuser access. Ask another
  administrator to do it." when the request would turn off your own
  `is_superuser`. 400 "You can't deactivate your own account." when it would
  turn off your own `is_active`; when both would change, the answer is the
  first. 404 "User not found". 409 "Email already registered" when the
  request sets an email address that another account holds in any letter
  case. Changing only the letter case of the account's own address is
  accepted, and resending the stored address unchanged is never refused.
  409 "Username already registered" when the request sets a username another
  account has.

### Change a User's Role or Active Status (Admin)
- **Endpoint**: `PATCH /api/v1/admin/users/{user_id}`
- **Stability**: beta (`x-stability: beta`); the shape may still change.
- **Description**: Change another account's role, its active status, or both
  (superuser only). The dashboard's Edit user dialog calls it for a changed role or
  active status.
- **Headers**: Authorization: Bearer {token}
- **Request Body**: only the keys to change, at least one of them:
  ```json
  {
    "role": "ANALYST",
    "is_active": false
  }
  ```
  - `role`: `ADMIN`, `DEVELOPER`, `ANALYST` or `VIEWER`, in any letter case.
  - `is_active`: `false` deactivates the account, `true` reactivates it.
  - `null` is refused, and so is any other key (`is_superuser`, `username`,
    `password`, ...): 422. Use `PUT` above for those.
- **Response**: 200 OK, the user. Sending the values the account already has
  changes nothing and still answers 200.
- **Deactivating a user**: they can no longer sign in, requests with a token
  they already hold are refused, and **the API keys they created stop
  working, including keys your applications use**. To see which, list every
  user's keys with `GET /api/v1/api-keys?all=true` and keep those whose
  `user_id` is this user's `id`; the dashboard's Edit user dialog does this when
  you clear **Active**.
- **During a concurrent change**: deactivating an account that is a superuser
  first waits for any change in progress to an active superuser's account,
  then checks that you are still an active superuser. If another administrator
  has just deactivated or deleted your account, the answer is 400 "Inactive
  user"; if they have just removed your superuser access, 403 "Not enough
  permissions". Nothing is written either way. The wait is at most 5 seconds;
  a request that would wait longer answers 500 and writes nothing.
- **Errors**:
  - 400 "You can't change your own role. Ask another administrator to do it."
  - 400 "You can't deactivate your own account."
  - 400 "Inactive user" when your own account was deactivated or deleted
    while the request was in flight.
  - 403 "Not enough permissions" for an account that is not a superuser,
    whatever its role, including one whose superuser access was removed
    while the request was in flight.
  - 404 "User not found".
  - 409 "Roles on this deployment come from Cognito groups and are updated on
    every request. Change this user's group in Cognito instead." when
    `AUTH_PROVIDER=cognito` and `SYNC_ROLES_ON_LOGIN` is on (the default) and
    the request changes `role`. Changing `is_active` is still accepted there.
  - 422 for a body that is empty, has an unknown key, a `null`, or a role
    outside the four above.
- Every change is recorded in the audit log, in the same transaction as the
  change: a role change as `role_assign`, with the role and superuser flag
  before and after, and an active-status change as `user_deactivate` or
  `user_activate`. If the entry cannot be written, nothing is saved.

### Delete User (Admin)
- **Endpoint**: `DELETE /api/v1/admin/users/{user_id}`
- **Description**: Delete user (superuser only)
- **Headers**: Authorization: Bearer {token}
- **Path Parameters**:
  - user_id: string (UUID)
- **During a concurrent change**: deleting an account that is an active
  superuser first waits for any change in progress to an active superuser's
  account, then checks that you are still an active superuser. If another
  administrator has just deactivated or deleted your account, the answer is
  400 "Inactive user"; if they have just removed your superuser access, 403
  "Not enough permissions". Nothing is written either way. The wait is at most
  5 seconds; a request that would wait longer answers 500 and writes nothing.
- **Response**: 204 No Content
- **Errors**: 400 "Cannot delete your own user account" when the account is
  your own. 404 "User not found".

### Erase One App User's Data (Admin, beta)
- **Endpoint**: `POST /api/v1/admin/app-users/erase`
- **Description**: Delete every row stored under one `user_id` your app sent
  (superuser only); dashboard accounts are not touched.
- **Headers**: Authorization: Bearer {token}
- **Request Body**: `{"user_id": "user-to-erase"}`, 1 to 255 characters,
  matched exactly; any other field answers 422.
- **Response**: 200 with `receipt_id`, `complete`, `ids_erased` and `deleted`
  (rows per table). `complete: false` means send the same request again.
- **Errors**: 401 with no token or with an API key alone; 403 "Not enough
  permissions" for anyone but a superuser; 422 for a body tracking could not
  store; 500 when the erase could not be recorded (nothing erased) or failed
  part way (send the request again).
- See [Erase one app user's data](erase-user-data.md) for what is and is not
  deleted, and what results look like afterwards.

## Error Responses

All endpoints may return the following error responses:

### 400 Bad Request
```json
{
  "detail": "Error message"
}
```

### 401 Unauthorized
```json
{
  "detail": "Could not validate credentials"
}
```

### 403 Forbidden
```json
{
  "detail": "Not enough permissions"
}
```

### 404 Not Found
```json
{
  "detail": "Experiment not found"
}
```

The detail names what was not found. A path the API does not have answers
`{"detail": "Not Found"}`.

### 500 Internal Server Error

The SDK routes that store data answer a failure to store it with JSON: a fixed sentence
followed by the request ID, never the error itself.

```json
{
  "detail": "Could not store the event (request ID: 3f2c9a7e-5b1d-4c8e-9f0a-6d2b1e4c7a90)."
}
```

| Route | `detail` |
|---|---|
| `POST /api/v1/tracking/assign` | `Could not assign the user to the experiment (request ID: <id>).` |
| `POST /api/v1/tracking/assign/batch` | `Could not assign the users to the experiment (request ID: <id>).` |
| `POST /api/v1/tracking/track`, `POST /api/v1/tracking/events` | `Could not store the event (request ID: <id>).` |
| `POST /api/v1/tracking/errors` | `Could not store the error report (request ID: <id>).` |
| `POST /api/v1/tracking/errors/batch` (the whole batch) | `Could not store the error reports (request ID: <id>).` |

The ID is the response's `X-Request-ID`. When that value is not 1 to 128 characters of
`A-Z a-z 0-9 . _ : -`, it is left out and the sentence simply ends: `Could not store the event.`

The two batch routes answer 200 and list each item they could not store in `errors`. An item
refused for its own content (an unknown key, an invalid event) keeps the message saying why; an
item the server failed to store has `error` set to `Could not store this event (request ID: <id>).`
(`/tracking/batch`) or `Could not store this error report (request ID: <id>).`
(`/tracking/errors/batch`).

Any other unhandled error answers with a plain-text body, not JSON:

```text
Internal Server Error
```

It carries the usual CORS headers, so a dashboard on another origin can read it, and an
`X-Request-ID` header: search the API log for that id to find the traceback. The body never
includes the error's details.

## Error Handling Examples

### 1. Authentication Errors

Invalid credentials:

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/auth/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=wrong@example.com&password=wrong_password" | jq .
```
<!-- expect: "detail": "Invalid email or password" -->

Response (401 Unauthorized):

```json
{
  "detail": "Invalid email or password"
}
```

The same message answers an unknown address, a wrong password and an inactive account.

An expired or invalid token:

```{.bash exec}
curl -s -X GET "http://localhost:8000/api/v1/users/me" \
  -H "Authorization: Bearer expired_token" | jq .
```
<!-- expect: "detail": "Could not validate credentials" -->

Response (401 Unauthorized):

```json
{
  "detail": "Could not validate credentials"
}
```

### 2. Validation Errors

Invalid experiment creation:

```{.bash exec}
curl -s -X POST "http://localhost:8000/api/v1/experiments/" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "",
    "experiment_type": "INVALID_TYPE"
  }' | jq -c '.detail[] | {loc, msg}'
```
<!-- expect: {"loc":["body","name"],"msg":"String should have at least 1 character"} -->
<!-- expect: {"loc":["body","experiment_type"],"msg":"Input should be 'a_b', 'mv', 'split_url' or 'bandit'"} -->
<!-- expect: {"loc":["body","variants"],"msg":"Field required"} -->
<!-- expect: {"loc":["body","metrics"],"msg":"Field required"} -->

Both fields are invalid on purpose: `name` is empty and `experiment_type` is not a type.
The request also leaves out `variants` and `metrics`, which are required, so the response
lists four errors, one per field.

Response (422 Unprocessable Entity), shortened to the first two errors:

```json
{
  "detail": [
    {
      "type": "string_too_short",
      "loc": ["body", "name"],
      "msg": "String should have at least 1 character",
      "ctx": {"min_length": 1}
    },
    {
      "type": "enum",
      "loc": ["body", "experiment_type"],
      "msg": "Input should be 'a_b', 'mv', 'split_url' or 'bandit'",
      "ctx": {"expected": "'a_b', 'mv', 'split_url' or 'bandit'"}
    }
  ]
}
```

### 3. Rate Limiting

Too many requests. One experiment's URL, `/api/v1/experiments/{experiment_id}`, allows
300 requests a minute from one address, so the 301st inside a minute is refused. `curl`'s
`[1-301]` sends the request 301 times (the `n` parameter is ignored), and `uniq -c` counts
each status:

```{.bash exec}
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/experiments/$EXP_ID?n=[1-301]" | sort | uniq -c
```
<!-- expect: 200 -->
<!-- expect: 429 -->

It prints `300 200` and `1 429`. Until the minute is over, every request to that URL is
refused, with a `Retry-After` header giving the seconds to wait:

```{.bash exec}
curl -s -i -X GET "http://localhost:8000/api/v1/experiments/$EXP_ID" \
  -H "Authorization: Bearer $TOKEN"
```
<!-- expect: 429 Too Many Requests -->
<!-- expect: retry-after: 60 -->
<!-- expect: Too Many Requests. Please slow down and retry after a moment. -->

Response (429 Too Many Requests):

```json
{
  "detail": "Too Many Requests. Please slow down and retry after a moment."
}
```

## Targeting Rules and Experiment Types

### Targeting Rules

`targeting_rules` uses the shape the dashboard's rule builder writes: groups of
conditions, each condition an `attribute`, an `operator` and a `value`.

```json
{
  "logical_operator": "OR",
  "groups": [
    {
      "logical_operator": "AND",
      "conditions": [
        {"attribute": "country", "operator": "in", "value": ["US", "CA"]},
        {"attribute": "device_type", "operator": "equals", "value": "mobile"}
      ]
    },
    {
      "logical_operator": "AND",
      "conditions": [
        {"attribute": "plan", "operator": "in", "value": ["premium", "beta"]}
      ]
    }
  ]
}
```

- `logical_operator` is `AND`, `OR` or `NOT` (any case), at the top level and
  on each group. Left out, it is `AND`.
- The operators are `equals`, `not_equals`, `contains`, `not_contains`,
  `starts_with`, `ends_with`, `greater_than`, `less_than`,
  `greater_than_or_equal`, `less_than_or_equal`, `in`, `not_in`, `regex`,
  `is_null`, `is_not_null`, `semver_eq`, `semver_gt`, `semver_lt`,
  `semver_gte`, `semver_lte`, `geo_within_radius`, `time_window`,
  `array_contains`, `array_intersects`, `in_segment` and `not_in_segment`
  (below).
- An experiment's rules may carry a top-level `rollout_percentage`, a number
  from 0 to 100: that share of the users who match is admitted. Which users
  is decided by the rules' top-level `id` (text, at most 100 characters):
  two rules with the same `id` and percentage admit the same users.
- When rules with a `rollout_percentage` below 100 and no `id` are stored on
  an experiment that is started for the first time (from `draft`, by
  `POST /start` or by its scheduled `start_date`), the experiment's own id is
  stored as their `id`, so each experiment admits its own share of users.
  The same happens when such rules are saved on a `paused` experiment whose
  stored rules admitted everyone they matched. A `PUT` whose rules have no
  `id` keeps the stored one. An `id` you send is never replaced, and
  resuming a `paused` experiment changes nothing: an experiment started
  without an `id` before this behaviour existed keeps admitting the users it
  admitted then. Cloning an experiment drops an `id` equal to the source
  experiment's own id, so the clone is given its own when it first starts;
  any other `id` is copied.
- `null`, `{}` and `{"groups": []}` mean no targeting: every user is eligible.

**`in_segment`, `not_in_segment`.** `{"attribute": "segment", "operator": "in_segment", "value": "<segment id>"}`.
One segment per condition; to match any of several, put one condition per segment in an `OR`
group. A ruleset can use at most 10 different segments. A user is a member of an ID-list segment
when the user the flag or experiment is evaluated for (the request's `user_id`) is in its list,
and of a rules segment when the attributes sent with the request match its rules; in a segment's
rules, `user_id` is that same user, whatever the context says. Membership is decided by the
server from its own records: nothing in the context you send makes a user a member. A condition
on the attribute `segment` with any other operator, such as `equals`, compares the context value
as before. Saving rules that name a segment that is unknown, inactive or archived, or whose rules
are not valid, answers 422, and a segment condition in a native `default_rule` (returned without
its conditions being evaluated) is refused. When the server cannot decide a user's membership of
a segment the rules name (a flag unarchived after its segment was archived, a segment rule whose
pattern cannot be evaluated for this context), it does not guess: the flag answers
`enabled: false` with `reason: "error"` and the experiment does not enrol the user
(`reason: "targeting"`), whichever of the two operators the condition uses. Flags that use a
segment are always evaluated by the server, never by an SDK's local evaluation.
A segment condition requires nothing from the context. A user who lacks an attribute is not
refused outright: on experiments, as on flags, they fail only the conditions on that attribute
(`is_null` passes), so another `OR` branch can still enrol them, and they match a `NOT` group on
that attribute (a user with no `country` matches `NOT (country equals US)`, but not
`country not_equals US`). Users already assigned to an experiment keep their assignment.

See [Segments](../guides/segments.md#target-a-flag-or-an-experiment-at-a-segment).

`POST /api/v1/experiments/` and `PUT /api/v1/experiments/{experiment_id}` answer
422 for experiment rules that would not be applied as written: a list of rules, a flat object such as
`{"country": ["US"]}`, an unknown key, `groups` together with `rules`,
`logical_operator` without `groups`, a group with no conditions, an unknown
operator or logical operator, a value the operator cannot use, a list
operator with more than 1,000 values, and more than 1,000 groups and conditions
in all (rules, groups and conditions for native rules). The message names the
place, for example `groups[0].conditions[1].operator: unknown operator`, and
never repeats the submitted value. Rules over the size limit read `at most 1000
groups and conditions are allowed`, or `at most 1000 rules, groups and
conditions are allowed` for native rules.

Cloning an experiment copies its stored rules as they are, without this check,
so an experiment created before the check keeps rules it would now refuse. The
one exception is a segment: a clone whose rules name a segment that is not
active, or whose rules are not valid, answers 409 and creates nothing.

`POST /api/v1/feature-flags/` and `PUT /api/v1/feature-flags/{flag_id}` answer
422 for flag rules on the same terms. A flag's rules are also refused for a
top-level `name`, and for native rules without `rules` (a `default_rule` on its
own, which the flag evaluator does not read). A problem with the rules as a
whole reads `targeting rules: <reason>`, for example `targeting rules: unknown
key`. A flag's stored rules are not re-checked and are evaluated as before, but
a `PUT` that sends back stored rules the API now refuses answers 422; leave
`targeting_rules` out of the request instead.
`python -m backend.scripts.check_targeting_rules` lists the flags whose stored
rules are refused. See
[Add targeting rules](../feature-flags/create.md#add-targeting-rules).

An experiment's targeting can be changed only while it is `draft` or `paused`,
whatever the caller's role, superusers included:

- `draft`: `targeting_rules` may be sent with any other field.
- `paused`: `targeting_rules` must be the only field in the request; together
  with anything else the request is refused with 400.
- `active`, `completed`, `archived`: any request that includes
  `targeting_rules` is refused with 400, even when the value equals the stored
  one. The detail names the state, for example `Targeting can be changed only
  while the experiment is draft or paused; it is active.` Pause the experiment,
  change the targeting, then start it again.

People already assigned keep their variant. The new rules decide for everyone
not yet in the experiment, including people turned away before the change,
once the experiment is started again.

### Updating an experiment

Every field of `PUT /api/v1/experiments/{experiment_id}` is optional: a field
left out keeps its value. `name`, `status`, `experiment_type`,
`sequential_testing_enabled`, `optimization_type`, `correction_method`,
`confidence_level` and `coverage_percentage` cannot be set to `null`;
such a request is refused with 422, nothing is changed, and the message names
the field, for example `name cannot be null`. `name` is at most 100
characters, as on create. Other fields, such as `description`, may still be
sent as `null`.

A refusal because of the experiment's state is a 400 whose detail names the
state; a 403 means the caller's role may not update experiments, and is
decided before the state is looked at. Outside `draft`, only a superuser may
change an experiment's other fields (`Cannot update experiments in active
status`), apart from `targeting_rules` on a `paused` experiment and
`coverage_percentage` on an `active` or `paused` one, each sent on its own by any
role that may update experiments ([Traffic coverage](#traffic-coverage-beta)),
and `variants`, `metrics`, `correction_method`, `confidence_level`,
`balance_within`, `variance_reduction_config`, `sequential_testing_enabled`,
`sequential_testing_config`, `bayesian_enabled`, `bayesian_config`,
`optimization_type`, `decision_criteria` and `activation_event_name` cannot be changed by anyone, even
to the value already stored (`Cannot update variants
for experiments in active status`); a request that includes several is refused
naming the first of them in that order. To change one of those for a running
experiment, clone it (`POST /api/v1/experiments/{experiment_id}/clone`): the
copy is a new experiment, a draft, and takes the change. `start_date` and
`end_date` are not fields of this request, so a body that names them changes
neither.

`schedule` is not accepted by this endpoint. A request that contains it, with
any value including `null` or `{}`, is refused with 422, nothing is changed,
and the error is on `["body", "schedule"]` with the message `schedule is not
applied by this endpoint; use PUT /api/v1/experiments/{experiment_id}/schedule`.
Schedule an experiment with `PUT /api/v1/experiments/{experiment_id}/schedule`.
A visual draft takes no start date there: a `start_date` other than `null` is
refused with 400, because it starts only with `POST /start`; an `end_date` is
accepted, and `{"start_date": null}` clears a start date.

### An experiment's status

An experiment's status changes only through its lifecycle endpoints, whatever
the caller's role, superusers included:

- `POST /api/v1/experiments/{experiment_id}/start`: `draft` or `paused` to
  `active`. It checks for at least two variants, a control variant and at
  least one metric, and sets `start_date` to now when it has none. A draft
  started before its scheduled `start_date` starts now, and its `start_date`
  is set to now; a scheduled `end_date` is kept. An experiment with no
  `start_date` whose `end_date` has passed is refused with 400 and nothing is
  changed; set a later `end_date`, or clear it with `null`, through
  `PUT /api/v1/experiments/{experiment_id}/schedule` and start it again. A
  split URL experiment is also refused with 400 when its `split_url_config`
  is missing or cannot split; see
  [Starting a split URL experiment](split-url.md#starting-a-split-url-experiment).
  A visual draft (one with `visual_config`) starts only with the body
  `{"design_etag": "..."}`, the `design_etag` that
  `GET /api/v1/experiments/{experiment_id}` returned: without it the start is
  refused with 400, and with a different one (its design changed after it was
  read) with 409, and nothing is changed.
- `POST /api/v1/experiments/{experiment_id}/pause`: `active` to `paused`.
- `POST /api/v1/experiments/{experiment_id}/complete`: `active` or `paused` to
  `completed`, and sets `end_date` to now. An experiment that an earlier
  version started before its scheduled start can still have a `start_date`
  after now; complete sets it to one microsecond before the new `end_date`.
- `POST /api/v1/experiments/{experiment_id}/archive`: any status but
  `archived` to `archived`. From `active` or `paused` it also sets `end_date` to
  now, replacing a scheduled one, as complete does.
- `POST /api/v1/experiments/{experiment_id}/unarchive` (beta): `archived` to
  `completed`, only for an experiment with a `start_date` and an `end_date` at or
  before now.

`PUT /api/v1/experiments/{experiment_id}` does not change it. A `status` equal
to the current one is accepted and changes nothing, so an experiment fetched
with `GET` can be sent back as it is. Any other value is refused with 422,
nothing is changed, and the error is on `["body", "status"]` with the message
`status changes through POST /api/v1/experiments/{id}/start, /pause, /complete
or /archive; it cannot be set by an update.`

`POST /api/v1/experiments/` always creates a `draft`. `status` may be left out
or sent as `"draft"`; any other value is refused with 422 and nothing is
created.

### Experiment Types

`experiment_type` is one of these, in lower case; anything else is a 422:

| Value | What it is |
|---|---|
| `a_b` | An A/B test (the default) |
| `mv` | A multivariate test, with several variants |
| `split_url` | Each variant is a URL; see [Server-Side Split URL Testing](#server-side-split-url-testing) |
| `bandit` | A multi-armed bandit, which shifts traffic towards the better variants; see [Multi-Armed Bandit](multi-armed-bandit.md) |

Every type takes the same `variants`, each with a `name`, a `traffic_allocation` and an
optional `configuration`. The allocations must add up to 100, and one variant must be the
control (`"is_control": true`):

```json
{
  "experiment_type": "a_b",
  "variants": [
    {"name": "control", "is_control": true, "traffic_allocation": 50, "configuration": {"color": "blue"}},
    {"name": "red", "traffic_allocation": 50, "configuration": {"color": "red"}}
  ]
}
```

A feature flag is not an experiment type: flags have their own endpoints, under
[Feature Flag Endpoints](#feature-flag-endpoints).

## SDK Usage

The SDKs call the tracking and evaluation endpoints above for you. Their own pages show how
to install each one and the methods it has:

- [Python SDK](../sdk/python.md)
- [JavaScript SDK](../sdk/javascript.md), and [React SDK](../sdk/react.md) for its hooks
- Every other SDK is listed in the [SDK Integration Guide](../sdk-guide.md)

---

## Advanced Analytics Endpoints

### Sequential Testing

See [Sequential Testing Guide](sequential-testing.md) for full documentation.

```text
GET /api/v1/results/{experiment_id}/sequential
```
Returns mSPRT analysis, always-valid confidence intervals, an early stopping recommendation and the advisory `at_risk` flag. `alpha_spending` is always empty: no planned-looks table is computed yet.

**Query params:** `alpha` (above 0 and at most 0.2; overrides the experiment's stored `sequential_testing_config.alpha`, default `0.05`)

`GET /api/v1/results/{experiment_id}` and `GET /api/v1/experiments/{experiment_id}/results` embed the same analysis, at the stored `alpha`, as `sequential_testing`: `null` when sequential testing is off or the analysis could not be computed, and cached with the results ([In the results response](sequential-testing.md#in-the-results-response)).

---

### Sample Size

See [Statistical Power Analysis](../statistics/power-analysis.md#during-the-experiment-the-sample-size-tab) for the method.

```text
GET /api/v1/results/{experiment_id}/sample-size
```
Returns the users each variant needs to detect a relative lift of `mde` over the baseline on the
primary metric (a two-sided two-proportion test; for a revenue, count, duration or custom metric a
two-sided z-test on the mean per assigned user), the smallest variant's users so far, the power
they give at that MDE, and every input used with where it came from.

**Query params** (all optional; send only what you want to change):

| Parameter | Default | Range |
|---|---|---|
| `baseline_conversion_rate` | the control variant's observed rate so far | above 0, below 1; not for a revenue, count, duration or custom metric |
| `baseline_mean` | the control's mean per assigned user so far, users with none counted as 0 | any finite number but 0; a revenue, count, duration or custom metric only, with `baseline_std_dev` |
| `baseline_std_dev` | the control's standard deviation per assigned user so far | above 0; with `baseline_mean` |
| `mde` | the primary metric's `expected_effect` when it is above 0 and below 1, else `0.05` (relative: 12% → 12.6%) | above 0, below 1 |
| `confidence_level` | the experiment's stored `confidence_level` | 0.80 to 0.99 |
| `power_target` | `0.80` | 0.50 to 0.99 |
| `correction_method` | the experiment's stored `correction_method` | `none`, `bonferroni`, `benjamini_hochberg`; the last two plan each comparison at `alpha / (variants - 1)` |

**Response** (`SampleSizeResult`): `required_sample_size_per_variant`, `current_sample_size_per_variant`
(the smallest variant), `is_adequate`, `achieved_power`, `baseline_rate`, `baseline_source`
(`observed` or `request`), `baseline_users`, `mde`, `mde_source` (`request`, `experiment` or
`default`), `mde_absolute`, `confidence_level`, `alpha`
(per comparison), `comparisons`, `correction_method`, `power_target`, `metric_id`, `metric_name`,
`metric_type`, `analysed_as` (`conversion`, or `mean` for a revenue, count, duration or custom
metric, whose baseline is `baseline_mean` and `baseline_std_dev` and whose `baseline_rate` is
`null`), `winsorization` (for such a metric of an experiment that stores the method
`winsorization`, how its observed baseline was capped: see
[Winsorization](cuped.md#winsorization)), `guide_only_reasons` (why a fixed sample
size is only a guide here: `adaptive_allocation`, `unequal_allocation`, `sequential_testing`,
`bayesian`) and `unavailable_reason`. `days_to_significance` and `projected_completion_date` are always `null`.

With nothing to plan from, the answer is still **200**: `required_sample_size_per_variant`,
`achieved_power` and `baseline_rate` are `null`, and `unavailable_reason` is one of
`no_metric`, `no_control_data`, `no_control_conversions`, `rate_at_boundary` (every control user
converted), `effect_out_of_range` (the observed rate raised by `mde` reaches 100%),
`effect_too_small` (the observed baseline raised by `mde` changes too little for the size to be a
finite number), `control_mean_zero` (a mean whose control mean so far is 0) or
`control_std_dev_zero` (a mean whose control values so far do not vary, or only one control
user so far). A
`baseline_conversion_rate` that `mde` raises to 100% or more answers **422**, and so does one that
`mde` changes too little for the size to be a finite number; so do `baseline_mean` or
`baseline_std_dev` sent alone, either of them for a metric that is not a mean,
`baseline_conversion_rate` for one that is, a `baseline_mean` of 0, two that give no finite size,
and a value that is not a finite number. An unknown experiment answers **404**, whatever the other
parameters.

---

### CUPED Variance Reduction

See [CUPED Guide](cuped.md) for full documentation.

```text
GET /api/v1/results/{experiment_id}/cuped
```
Returns, for each metric and each treatment, the effect against the control adjusted for each user's own events before assignment, with the variance reduction and the share of users with history: a conversion metric's change in its conversion rate, a revenue, count, duration or custom metric's in its mean per assigned user. History counts only if the server received it before the user was assigned.

It takes no query parameters: the method comes from the experiment's `variance_reduction_config`, the interval from its stored `confidence_level` and `corrected_p_value` from its stored `correction_method`. A comparison that cannot be computed is listed with `unavailable_reason`.

---

### Dimensional Analysis / Segment Breakdown

See [Dimensional Analysis Guide](dimensional-analysis.md) for full documentation.

```text
GET /api/v1/experiments/{experiment_id}/segmented-results/{segment_by}
```
Returns counts per segment of `segment_by`, variant and metric, with no significance test;
an experiment in `draft` answers `400`. A revenue, count, duration or custom metric also
carries `analysis` `mean`, and its variants `mean`, their mean per assigned user in the
segment. The breakdown with a test per segment is
`GET /api/v1/results/{experiment_id}?breakdown=` (see the guide).

**Query params:** `metric_id` (one metric only), `skip_cache` (default `false`)

---

### Balanced Groups (beta)

See [Balance the split within groups](../guides/balance-within-groups.md#results-by-group) for
full documentation.

```text
GET /api/v1/results/{experiment_id}/balanced-groups
```
Returns an experiment that balances its split within groups by the group each user was balanced
in: one row per group, one estimate per treatment over the groups (`overall`, or `null` with a
`reason`), `merged_groups`, `users_outside_blocks`, `unknown_share` and `engine_version`. It takes
no query parameters and is computed on each request. An experiment that does not balance within
groups answers **409**.

---

### Multi-Armed Bandit

See [Multi-Armed Bandit Guide](multi-armed-bandit.md) for full documentation.

```text
GET  /api/v1/bandit/{experiment_id}           — Current variant weights and stats
GET  /api/v1/bandit/{experiment_id}/history   — Past weight updates, newest first
POST /api/v1/bandit/{experiment_id}/update    — Trigger weight recalculation (DEVELOPER+)
PUT  /api/v1/bandit/{experiment_id}/weights   — Override weights manually (ADMIN)
```

---

### Interaction Detection

See [Interaction Detection Guide](interaction-detection.md) for full documentation.

```text
GET /api/v1/interactions/scan                  — Overlap of every pair of active experiments
GET /api/v1/interactions/{exp_a_id}/{exp_b_id} — Pairwise analysis (beta: overlap, and an interaction test on each primary metric)
```

Access: ANALYST, DEVELOPER or ADMIN (VIEWER returns 403).

---

## Platform Management Endpoints

### Mutual Exclusion Groups

See [Mutual Exclusion Groups Guide](mutual-exclusion-groups.md) for full documentation.

```text
GET    /api/v1/mutual-exclusion-groups                              — List groups
POST   /api/v1/mutual-exclusion-groups                              — Create group (DEVELOPER+)
GET    /api/v1/mutual-exclusion-groups/{group_id}                   — Get group
PUT    /api/v1/mutual-exclusion-groups/{group_id}                   — Update group (DEVELOPER+)
DELETE /api/v1/mutual-exclusion-groups/{group_id}                   — Archive group (ADMIN)
POST   /api/v1/mutual-exclusion-groups/{group_id}/experiments       — Add experiment
DELETE /api/v1/mutual-exclusion-groups/{group_id}/experiments/{eid} — Remove experiment
```

---

### Global Holdout

See [Mutual Exclusion Groups Guide](mutual-exclusion-groups.md) for full documentation.

```text
GET  /api/v1/holdout              — Get active holdout
GET  /api/v1/holdout/all          — List all holdouts (ADMIN)
POST /api/v1/holdout              — Create holdout (ADMIN)
PUT  /api/v1/holdout/{id}         — Update holdout (ADMIN)
GET  /api/v1/holdout/check/{uid}  — Check if user is in holdout
GET  /api/v1/holdout/{id}/results — Holdout vs everyone else for one metric (beta)
```

---

### Warehouse analysis (beta)

The full profile serves the warehouse analysis routes under
`/api/v1/warehouse/analysis`; every other path under `/api/v1/warehouse`
answers 404. Which warehouses are available is on
[Warehouse analysis](warehouse-analytics.md).

---

### Rollout Schedules

```text
POST   /api/v1/rollout-schedules/                     — Create schedule
GET    /api/v1/rollout-schedules/                     — List schedules
GET    /api/v1/rollout-schedules/{id}                 — Get schedule
PUT    /api/v1/rollout-schedules/{id}                 — Update schedule
DELETE /api/v1/rollout-schedules/{id}                 — Delete schedule
POST   /api/v1/rollout-schedules/{id}/activate        — Activate
POST   /api/v1/rollout-schedules/{id}/pause           — Pause
POST   /api/v1/rollout-schedules/{id}/cancel          — Cancel
POST   /api/v1/rollout-schedules/{id}/stages          — Add stage
PUT    /api/v1/rollout-schedules/stages/{stage_id}    — Update stage
DELETE /api/v1/rollout-schedules/stages/{stage_id}    — Delete stage
POST   /api/v1/rollout-schedules/stages/{stage_id}/advance — Manual advance
```

#### A rollout schedule's guardrails (beta)

A schedule's `guardrails`, sent on create or on a `PUT` of a draft or paused schedule, are harm
thresholds the rollout scheduler checks while the schedule is active
([Guardrails](../feature-flags/rollouts.md#guardrails-beta)). Each takes `name` and
`event_name` (each required, 1 to 100 characters), `metric_type` (`conversion`, the default),
`lower_is_better` (`false` by default), `max_harm_percent` (required, from 0 to 100), `action`
and `min_users` (from 100 to 1,000,000, 1000 by default). `action` is `alert` (the default) or
`roll_back`. A rollout guardrail's rollback is separate from the error-rate rule of safety
monitoring: it counts the evaluations and events of every production key, browser and mobile
keys included. A guardrail does not replace the error-rate check.

Every schedule response carries `guardrails`, `[]` for none, each with `id` and its last check:
`state`, `reason`, `checked_at`, `measured_stage_id`, `reading`, `acted_at` and `action_result`
(`rolled_back`, `nothing_to_roll_back`, `automatic_rollbacks_off` or `failed`). A guardrail read
with `GET` can be sent back as it is: those keys are dropped, and any other key answers 422. A
`PUT` that sends `guardrails` replaces them all, and one that leaves them out keeps them.

| Sent | Answer |
|---|---|
| `action` `pause` | 422: A rollout schedule's guardrail can alert or roll back; pause is an experiment's. |
| `metric_type` other than `conversion` | 422: A rollout schedule's guardrail takes a conversion metric only for now. |
| An eleventh guardrail | 422: A rollout schedule takes at most 10 guardrails. |
| Two guardrails with one name | 422: Each guardrail of a schedule needs its own name. |
| `name` with a control character or `<`, `>`, `&` | 422: name must not contain a control character or any of < > &. |
| `guardrails: null` on a `PUT` | 422: guardrails cannot be null; leave it out to keep it |
| `guardrails` on a `PUT` of a schedule that is not a draft or paused | 400: Pause the schedule to change its guardrails. |
| A metric-based stage on a schedule with no guardrail, on create, a `PUT` that sends `guardrails: []`, a stage added or changed, or `/activate` | 422: A metric-based stage needs a guardrail on its schedule. |
| A metric-based first stage, the same ways | 422: A schedule's first stage cannot be metric-based. |

`POST /api/v1/rollout-schedules/stages/{stage_id}/advance` on a manual stage in progress
completes it and leaves a metric-based next stage pending. On a stage that is not manual it
answers 400: Only a manual stage can be advanced. To advance a metric-based stage by hand, change
its trigger to manual first.

A `flag_evaluation` row's value is 1 when the percentage rollout decided the answer and it was
on, 0 when it was off, and none when a targeting rule, an inactive flag or an error decided it.
So a `flag_evaluation` aggregate of `GET /api/v1/metrics/aggregated` has, as `sum_value`, the
number of those on answers, and as `min_value` and `max_value` 0 or 1, or null when it counts no
such answer.

---

### Audit Logs & Bulk Toggle

See [Audit Logging Guide](audit-logging.md) for full documentation.

```text
GET  /api/v1/audit-logs/                  — Query audit logs
GET  /api/v1/audit-logs/entity/{entity_type}/{entity_id}
                                          — Entries for one entity (ADMIN, ANALYST)
GET  /api/v1/audit-logs/user/{user_id}    — Entries for one actor
GET  /api/v1/audit-logs/stats             — Aggregate stats (ADMIN, ANALYST)
GET  /api/v1/audit-logs/stream            — SSE real-time stream
POST /api/v1/feature-flags/bulk-toggle    — Bulk enable/disable/archive (DEVELOPER+;
                                            any other role: 403 for the whole request);
                                            enable refuses archived flags one by one
GET  /api/v1/feature-flags/{id}/history   — Flag change history
```

ADMIN and ANALYST, and in the full profile anyone whose custom role or direct grant gives
`audit_log (read)`, read other users' audit entries too; anyone else reads only their own
entries on the list, user, stream and history routes. See
[Permissions](audit-logging.md#permissions).

In a bulk toggle, an id that is not a UUID is a failed result with `flag_key` "unknown" and the
error "Not a valid feature flag id", and every other id in the list gets its own result.

---

### Safety Monitoring

See [Safety Monitoring](../feature-flags/safety.md).

```text
GET  /api/v1/safety/settings                              — Global settings (any signed-in user)
POST /api/v1/safety/settings                              — Create/update global settings (superuser)
GET  /api/v1/safety/feature-flags/{flag_id}/config        — Per-flag safety config (defaults when none)
POST /api/v1/safety/feature-flags/{flag_id}/config        — Create/update per-flag config (rollback_percentage 0–100, else 422; 0 = off)
GET  /api/v1/safety/feature-flags/{flag_id}/check         — Run the safety check now
POST /api/v1/safety/feature-flags/{flag_id}/rollback      — Manual rollback (?percentage=0&reason=...; percentage 0–100, else 422; 0 = off for every user, schedule paused) (superuser)
POST /api/v1/safety/alerts/{hook_id}                      — An outside monitor's alert to an alert hook: the hook's token in X-Controlvar-Alert-Token, no sign-in (401 alike for every wrong token or id)
POST /api/v1/safety/alert-hooks                           — Create an alert hook (beta; superuser); the answer shows its token once
GET  /api/v1/safety/alert-hooks[/{hook_id}]               — List the alert hooks, or read one (beta; superuser)
PATCH|DELETE /api/v1/safety/alert-hooks/{hook_id}         — Change or delete an alert hook (beta; superuser)
```

[Alert Hooks (beta)](../feature-flags/safety.md#alert-hooks-beta) says what an alert does.

---

### Audience Segments

```text
POST   /api/v1/segments                  — Create segment (DEVELOPER+)
GET    /api/v1/segments                  — List segments (?status=active|inactive|archived)
GET    /api/v1/segments/{id}             — Get segment
PUT    /api/v1/segments/{id}             — Update segment (DEVELOPER+; 409: in use, below)
DELETE /api/v1/segments/{id}             — Archive segment: sets status archived (DEVELOPER+; 409: in use)
POST   /api/v1/segments/{id}/evaluate    — Is this user context a member? (409: stored rules not valid)
POST   /api/v1/segments/bulk-evaluate    — One user context against up to 50 segments
GET    /api/v1/segments/{id}/experiments — Experiments and flags whose rules mention the segment's id, and experiments that balance within it
POST   /api/v1/segments/{id}/preview     — Estimate the share of users the rules in the body match
POST   /api/v1/segments/{id}/members        — Add user IDs to an id_list segment (beta; DEVELOPER+)
POST   /api/v1/segments/{id}/members/remove — Remove user IDs from an id_list segment (beta; DEVELOPER+)
```

`{id}` is the segment's UUID; any other text answers 422.

A segment's `kind` is `rules` (the default: users whose attributes match its rules) or
`id_list` (users whose `user_id` is in its list; see
[below](#segments-made-from-a-list-of-user-ids-beta)). It is set on create and never
changed.

**Segment rules use the targeting rule format** that flag and experiment targeting use,
and are checked when saved:

```json
{"logical_operator": "AND",
 "groups": [{"logical_operator": "AND",
             "conditions": [{"attribute": "country", "operator": "equals", "value": "US"},
                            {"attribute": "plan", "operator": "in", "value": "pro, team"}]}]}
```

The operators are the flag operators listed under
[Add targeting rules](../feature-flags/create.md#add-targeting-rules) (`equals`, `in`,
`regex`, `semver_gte`, ...), except `in_segment` and `not_in_segment`: a segment cannot
refer to a segment. A segment needs at least one group, and every group at least
one condition. It holds at most 20 groups, 50 conditions, 10 `regex` conditions and 1,000
list values in total. `POST` and `PUT /api/v1/segments` answer 422 for anything else, with
`loc` `["body", "rules"]` and a fixed message naming the place and the reason, for example
`groups[0].conditions[0].operator: unknown operator` or `rules: unknown key`. The message
never repeats the submitted rules. Saved rules are returned exactly as sent.

A user is a member when the rules match the `user_context` sent to evaluate, evaluated as
a feature flag evaluates the same rules: `{"user": {"country": "US"}}` and
`{"user.country": "US"}` both answer a rule on `country`. `matched_rules` lists each
condition, in any group, that the context satisfies on its own, as
`"<attribute> <operator> <value>"`; it is empty when the user is not a member. A `regex`
condition that cannot be evaluated makes the user not a member.

Evaluate and bulk-evaluate hold `user_context` to the
[Targeting Context Limits](#targeting-context-limits): at most 8,192 bytes and 10 levels deep.
Over either, they answer 422 with the same `detail` as the flag routes, and no segment is
evaluated. Bulk-evaluate checks its one `user_context` once, whatever the number of segments.

**Estimating a segment's size.** `POST /api/v1/segments/{id}/preview` estimates how many users the rules in its body match,
from the attributes users sent as `context` to `POST /api/v1/tracking/assign`. Every assign
call records an exposure that carries those attributes. The preview reads the exposures of
the last 30 days, newest first, and takes each user's latest one. It evaluates the rules, as
evaluate does, against up to `sample_size` users (10 to 10,000, default 1,000) whose latest
exposure carries attributes. Nothing is copied or stored for it: it reads the exposures where
they are, and they are kept as long as other events are. Any role that can read segments
may preview; the answer is counts and a share, never a stored attribute value.

```{.bash exec}
SEGMENT=$(curl -s -X POST "http://localhost:8000/api/v1/segments" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "US users", "rules": {"groups": [{"conditions": [{"attribute": "country", "operator": "equals", "value": "US"}]}]}}' | jq -r .id)

curl -s -X POST "http://localhost:8000/api/v1/segments/$SEGMENT/preview?sample_size=1000" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "US users", "rules": {"groups": [{"conditions": [{"attribute": "country", "operator": "equals", "value": "US"}]}]}}' | jq .
```
<!-- expect: "source": "exposure_metadata" -->

On a stack with traffic, the answer looks like this:

```json
{"estimated_percentage": 34.0, "sample_size": 1000, "matched": 340,
 "source": "exposure_metadata", "window_days": 30,
 "sampled_since": "2026-11-06T09:12:45.120391+00:00", "ended_by": "sample_size",
 "users_without_context": 42, "reason": null}
```

- `sample_size` in the request is a maximum. In the answer it is the number of users
  evaluated, and `matched` is how many of them the rules match.
- `estimated_percentage` is `matched` divided by `sample_size`, as a percentage to two
  decimals.
- `ended_by` says what ended the read: `sample_size` (enough users were found), `cap` (the
  read takes at most 5 exposures per user asked for, and never more than 50,000), or
  `window` (every exposure of the last 30 days was read). `sampled_since` is the time of the
  oldest exposure read, and `window_days` is always 30.
- `users_without_context` counts the users read whose latest exposure carried no
  attributes, because their SDK sent no `context`; they are not in `sample_size`. If most
  callers send none, it is the larger number.
- With no user with attributes, `estimated_percentage` is `null` and `reason` is
  `no_exposures_with_context`. With 1 to 29, it is `null` and `reason` is `too_few_users`;
  `sample_size` and `matched` are still given. This is a floor on the estimate's quality.

**It is not a random sample.** Unless `ended_by` is `window`, the users are the ones seen
most recently, since `sampled_since`, which on a busy site can be minutes ago. So the sample
leans toward users who call assign often and toward the time of day. Use it as a sanity
check and an order of magnitude: rules that match none of 1,000 recent users usually name an
attribute that is misspelt or not sent. It counts only users who reached
`/tracking/assign`: a user assigned only through `/tracking/assign/batch` has no exposure,
and a visitor whose SDK sends attributes only after sign-in is counted from then on. It takes
each user's latest attributes, not their first exposure's, so a user whose attributes
changed is counted by the new ones. An exposure dated more than 5 minutes after the server's
clock is not read, nor one whose stored attributes are longer than 8,192 bytes as PostgreSQL
prints them. PostgreSQL prints a space after each colon and comma, which assign's own
8,192-byte limit does not count, so attributes that assign accepted close to that limit may
not be read.

The read has 5 seconds in all. It fetches rows from the database in batches and gives each
fetch only the time left, so PostgreSQL stops it at 5 seconds however many fetches it has
made, and the preview then answers 503 with a fixed message. A large events table with few
exposures can take that long. The preview also refuses, before any query, `regex`
conditions times `sample_size` above 500 and conditions plus groups times `sample_size`
above 50,000, at `loc` `["query", "sample_size"]`.

**A segment in use cannot be archived or made inactive.** Flags and experiments target a
segment with `in_segment` / `not_in_segment` ([Targeting Rules](#targeting-rules)).
`DELETE /api/v1/segments/{id}`, and a `PUT` that sets `status` to `inactive` or `archived`,
answer 409 and change nothing while a flag that is not archived (a disabled one included), or
an experiment that is draft, active or paused, has a rule naming the segment, or while such an
experiment balances within the segment
([Balancing the split within groups](#balancing-the-split-within-groups-beta)):

```json
{"detail": {"code": "segment_in_use",
            "message": "This segment is used by 1 feature flag and 2 experiments. Remove it from their targeting rules first.",
            "feature_flags": [{"id": "...", "key": "checkout-v2", "name": "Checkout v2"}],
            "experiments": [{"id": "...", "key": "pricing-page", "name": "Pricing page", "status": "paused"}]}}
```

A stored row that mentions the segment's id but whose rules cannot be read is listed too. So is
a flag whose staging or development rules name the segment
([Flag environments](#flag-environments-beta)); it carries `environments`, every environment
whose rules do.

#### Upgrading: segment rules

Releases before this check stored segment rules in a format of their own,
`{"operator": "and", "conditions": [{"attribute", "operator": "eq", "value"}]}`, which
nothing checked: a condition the engine did not understand was skipped, and a segment left
with no condition matched every user. That format is now refused when saved.

**Segments already stored are left as they are.** Their rules are kept and returned by
`GET` unchanged, but they are not evaluated: `POST /api/v1/segments/{id}/evaluate` answers
**409** with the detail `Segment rules not valid: ...`, and bulk-evaluate answers `false`
for that segment. The same holds for a stored segment with no groups, an empty group or an
unknown operator. A `PUT` that leaves `rules` out (to rename one, say) still succeeds.

To list them, run `python -m backend.scripts.check_targeting_rules` from the repository
root against the API's database settings. Beside its flag lines it prints one line per
segment that is not archived and whose rules are not valid,
`segment <id> <name> <place> rules not valid: <reason>`, writes nothing, and exits 0
(2 when it cannot read the database). Rewrite each listed segment's rules in the format
above with `PUT /api/v1/segments/{id}`.

A flag or an experiment whose targeting rules name such a segment (with `in_segment` or
`not_in_segment`) is not evaluated against it: the flag answers `enabled: false` with
`reason: "error"`, and a new user is not assigned (`reason: "targeting"`). Creating or
updating a flag or an experiment that names one answers `422`.

#### Segments made from a list of user IDs (beta)

Create the segment with `kind` `id_list` and no `rules`:

```json
{"name": "Enterprise pilot", "kind": "id_list"}
```

Sending `rules` with `id_list`, or leaving them out with `rules`, answers 422. The answer
carries `"kind": "id_list"` and `"rules": null`, and `GET /api/v1/segments/{id}` adds
`member_count`, how many IDs the list holds (it is `null` for a rules segment and in the
list route). A `PUT` that sends `kind`, or `rules` for an id list, answers 422; renaming one
works as for any segment.

Add and remove IDs with the member routes, which are beta (`x-stability: beta`):

```json
POST /api/v1/segments/{id}/members          {"add": ["user-123", "user-456"]}
→ 200 {"added": 2, "already_members": 0, "member_count": 2}

POST /api/v1/segments/{id}/members/remove   {"remove": ["user-123", "user-999"]}
→ 200 {"removed": 1, "not_members": 1, "member_count": 1}
```

- **Limits.** 1 to 10,000 IDs per request, each a string of 1 to 255 characters, matched
  exactly (not trimmed, not case-folded). A segment holds at most 1,000,000 IDs. Send a
  longer list in chunks of 10,000.
- **Sending the same IDs again is safe.** An ID already in the segment is counted in
  `already_members` and left alone; removing one that is not there is counted in
  `not_members`. An ID repeated within one request counts once, so `added +
  already_members` (or `removed + not_members`) is the number of distinct IDs sent.
- **Refusals.** 422 with `loc` `["body", "add"]` (or `"remove"`) and a fixed message that
  never repeats an ID: `add: at least 1 ID is required`, `add: at most 10,000 IDs per
  request`, `add[17]: an ID is 1 to 255 characters`. Any other field in the body answers
  422 (`{"ids": [...]}` is refused, not ignored). A request that would take the segment
  past 1,000,000 answers 422 `this segment would have 1,000,250 members; a segment holds at
  most 1,000,000` and adds nothing. A rules segment answers 409 `members can be added only
  to an id_list segment` (`removed only from` on remove), an archived one 409 `this
  segment is archived; its members cannot be changed`, an unknown one 404.
- **Who.** Users who may change experiments: DEVELOPER and ADMIN, and in the full profile
  anyone whose custom role or direct grant gives `experiment (update)`; anyone else gets 403.
  Each change writes one
  `segment_update` audit entry with the counts, never the IDs.

`POST /api/v1/segments/{id}/evaluate` answers an id list on `user_context.user_id`: the user
is a member when it is a string in the list, and `matched_rules` is empty. A context with no
`user_id`, or a `user_id` that is not a string, is not a member. Bulk-evaluate answers the
same way. Preview takes rules, so it answers 422 for a body with none.

---

### Notifications & Alerting

See [Alerting Guide](alerting.md) for full documentation.

```text
GET  /api/v1/notifications/preferences         — Get my preferences
PUT  /api/v1/notifications/preferences         — Update my preferences
GET  /api/v1/notifications/admin/preferences   — List all (ADMIN)
GET  /api/v1/notifications/delivery-log        — Delivery history (ADMIN)
POST /api/v1/notifications/test                — Send test notification (DEVELOPER+)
```

---

### AI Endpoints and the MCP Manifest

See [The MCP Server and the AI Endpoints](../mcp-server.md) for full documentation. The
MCP server is a separate program on your computer that calls this API with your API key.
Nothing on this API answers an MCP client, and the manifest only lists the server's tools.
Call the endpoints over HTTP.

```text
POST /api/v1/ai/design                    — AI experiment design suggestion
POST /api/v1/ai/interpret/{experiment_id} — AI results interpretation
GET  /api/v1/ai/sample-size               — Sample size calculator
GET  /api/v1/ai/templates                 — List experiment templates
GET  /api/v1/ai/templates/{id}            — Get template
GET  /api/v1/mcp/manifest                 — The MCP server's tools (no sign-in)
```

---

### Scheduler Health

```text
GET  /api/v1/scheduler/health           — Health summary for every scheduler
GET  /api/v1/scheduler/health/{name}    — Health of one scheduler
GET  /api/v1/scheduler/{name}/history   — Recent run history for one scheduler
POST /api/v1/scheduler/notify/test      — Send a test notification
```

In the dashboard, Admin → Scheduler has a **Send a test notification through the scheduler's webhook** button, for superusers. It says whether the test was sent, was refused by the webhook, or was skipped because no webhook is set.

---

### ETL / Glue Jobs

```text
POST /api/v1/etl/jobs/run               — Trigger an ETL job run
GET  /api/v1/etl/jobs/{run_id}/status   — Status of one run
POST /api/v1/etl/crawler/run            — Trigger the Glue crawler
GET  /api/v1/etl/crawler/status         — Crawler status
POST /api/v1/etl/partitions/add         — Register a date's 24 hourly partitions
```

`POST /api/v1/etl/query` has been removed and answers 404.

These routes act only on the Glue names the deployment configured. Any other
name answers **404** with a fixed `detail`, and Glue is not called:

| Route | Parameter | Accepted value | Otherwise |
|---|---|---|---|
| `GET .../jobs/{run_id}/status` | `job_name` | `GLUE_ETL_JOB_NAME` or `GLUE_METRICS_JOB_NAME` | `"Unknown ETL job"` |
| `GET .../crawler/status`, `POST .../crawler/run` | `crawler_name` | `GLUE_CRAWLER_NAME`, the default when omitted | `"Unknown crawler"` |
| `POST .../partitions/add` | `database`, `table` | `GLUE_DATABASE` and `GLUE_EVENTS_TABLE` | `"Unknown Glue table"` |

`POST .../jobs/run` takes a `job_type`, not a name. A setting left empty
configures nothing, so with it empty its routes answer 404 for every name, as
does `jobs/run` for a job type whose job is unset. A run that Glue does not
have answers 404 `"Job run not found"`.

`POST .../partitions/add?database=...&table=...&date=YYYY-MM-DD` registers the
24 hourly partitions (`year`, `month`, `day`, `hour`) of that date under the
Glue table's own storage location, and answers **201** with the 24 partitions
only when Glue registered every one of them or already had it. Re-running a
date is safe: hours already registered are accepted. Otherwise:

| Status | `detail` | When |
|---|---|---|
| 404 | `"Unknown Glue table"` | `database` or `table` is not the configured pair. Glue is not called |
| 422 | `"date must be a calendar date in YYYY-MM-DD format"` | `date` is anything else, such as `2026-10`, `2026-1-01` or `2026-13-45`. Glue is not called |
| 404 | `"Glue table not found. Run the crawler first."` | the configured table is not in the Glue catalog yet |
| 500 | `"Could not read the Glue table (request ID: ...)."` | Glue refused to read the table, or the table has no storage location |
| 500 | `"Could not register the partitions (request ID: ...)."` | Glue refused to register at least one partition for a reason other than it already existing. Some hours may already be registered; fix the cause and re-run the date |

The cause of a 500 is in the server log under the request ID, not in the
response.

The API reaches Glue in the region named by `AWS_DEFAULT_REGION`, never
`AWS_REGION`. With it unset, the job, crawler and partitions routes answer
500. See [AWS integration: Glue](../integrations/aws.md#glue-the-etl-routes).

---

### Real-time DynamoDB Counters

```text
GET  /api/v1/counters/{experiment_id}              — Get experiment counters
POST /api/v1/counters/{experiment_id}/increment    — Increment counter
POST /api/v1/counters/{experiment_id}/reset        — Reset counters (ADMIN)
POST /api/v1/counters/bulk                         — Bulk counter update
```

On the two routes that take `{experiment_id}`, the path is what is written:
the body's `experiment_id` must equal it, and a request where they disagree is
answered **400** rather than written somewhere else.

`bulk` takes no `{experiment_id}` **by design**: each of its up-to-100
increments names its own experiment, so one call may span several and there is
no single experiment for the URL to name.

---

## Additional Endpoints

The following endpoints extend the core API. See the dedicated reference pages linked below for full request/response schemas, authentication requirements, and code examples.

---

### Compliance Audit Logging

See [Compliance API Reference](compliance.md) for full documentation.

ADMIN or ANALYST for the listing and the reports; ADMIN for the export.

```text
GET /api/v1/compliance/audit-events                — List audit events (paginated, filterable; every profile)
GET /api/v1/compliance/reports/soc2                — SOC 2 report, default period 365 days (compliance module)
GET /api/v1/compliance/reports/iso27001            — ISO 27001 report, default period 730 days (compliance module)
GET /api/v1/compliance/export                      — Download as JSON or CSV (ADMIN; compliance module)
```

**Query parameters for `audit-events`**: `page`, `limit`, `action`, `resource_type`, `actor_id`, `start_time`, `end_time`

**Query parameters for `export`**: `format` (`json`|`csv`), `start_time`, `end_time`

With the compliance module, each event is signed with HMAC-SHA256 and the signature is in its `hmac_signature` field; the report checks them. See [Compliance API Reference](compliance.md) for what is recorded.

---

### Third-Party Integrations

See [Integrations API Reference](integrations.md) for full documentation.

Read (the list and the get) needs the **ADMIN** or **DEVELOPER** role; create, update and delete need **ADMIN**. An ANALYST or a VIEWER is refused with `403` on every one of them. A configuration is addressed by its type (`jira`, `salesforce` or `github`), not by an id.

**Integration CRUD**:

```text
POST   /api/v1/integrations                      — Create integration (ADMIN)
GET    /api/v1/integrations                      — List integrations (ADMIN or DEVELOPER)
GET    /api/v1/integrations/{integration_type}   — Get integration details (ADMIN or DEVELOPER)
PUT    /api/v1/integrations/{integration_type}   — Update integration config (ADMIN)
DELETE /api/v1/integrations/{integration_type}   — Delete integration (ADMIN)
```

**Webhook receivers**:

```text
POST /api/v1/integrations/webhooks/jira        — Receive Jira issue events
POST /api/v1/integrations/webhooks/salesforce  — Receive Salesforce JSON (Flow/Apex callout)
POST /api/v1/integrations/webhooks/github      — Receive GitHub events (HMAC-SHA256 validated)
```

Supported `IntegrationType` values: `jira`, `salesforce`, `github` (lower case, in the body and in the path).

---

### Bayesian Experimentation

See [Bayesian API Reference](bayesian.md) for full documentation.

Bayesian analysis is enabled per experiment with two fields on the standard experiment
create/update request body. The experiment response carries both, plus `bayesian_decision`:

| Field | Type | Description |
|---|---|---|
| `bayesian_enabled` | `boolean` | Computes Bayesian results for this experiment. Turning it on without a config stores the defaults |
| `bayesian_config` | `object` | `prior_family`, `alpha`, `beta`, `loss_threshold`, `rope`, `credible_level`; see [the `bayesian_config` object](bayesian.md#turning-bayesian-analysis-on). An invalid value is refused with `422` |
| `bayesian_decision` | `string` | Response only: the latest recommendation, `CONTINUE`, `STOP_WINNER`, `STOP_EQUIVALENT` or `STOP_FUTILE`. Nothing stops the experiment on it |

When `bayesian_enabled` is `true`, `GET /api/v1/results/{experiment_id}` embeds a
`bayesian_results` block, and `GET /api/v1/results/{experiment_id}/bayesian` returns it on
its own: a posterior, credible interval, probability to be best and expected loss for each
variant, and the decision.

---

### Server-Side Split URL Testing

See [Split URL API Reference](split-url.md) for full documentation.

Split URL experiments use `experiment_type: split_url` and carry a `split_url_config` in the request body. Your server or edge asks the API where to send each visitor, and redirects them: how to set it up is on the [Split URL API Reference](split-url.md).

**Experiment management** uses the existing experiment CRUD endpoints with `experiment_type=split_url`:

```text
POST /api/v1/experiments/              — Create split URL experiment (set experiment_type=split_url)
PUT  /api/v1/experiments/{id}          — Update split URL config
GET  /api/v1/experiments/{id}          — Returns split_url_config in response
```

**Split URL-specific endpoints**:

```text
GET  /api/v1/tracking/split-url/routes                     — Every active split URL experiment's control host and path (API key, beta)
POST /api/v1/tracking/split-url/assign                     — Where to send one visitor: redirect, with the variant's URL, or serve (API key, beta)
GET  /api/v1/experiments/{experiment_id}/split-url/preview — The URL a visitor id gets now, recording nothing (dev/QA)
```

Query parameters for preview: `user_id` (required). The preview answers the visitor's stored
variant, or the variant a new visitor with that id would get, as the assign route does,
without recording anything. For an id linked to another by `POST /api/v1/tracking/alias`, it
reads that id's own stored variant or hash, not its person's as the assign route does.

**`SplitUrlConfig` schema** (`split_url_config` field):

```json
{
  "variants": [
    { "name": "Control",   "url": "https://example.com/page-v1", "traffic_allocation": 50 },
    { "name": "Treatment", "url": "https://example.com/page-v2", "traffic_allocation": 50 }
  ]
}
```

At least two URL variants, with `traffic_allocation` values (0-100) that sum to 100.
In a `split_url` experiment the URL variants name the experiment's variants one to one,
with the same allocations, and each `url` is an absolute `http://` or `https://` URL; see
[Validation Rules](split-url.md#validation-rules).
`cookie_name` and `cookie_ttl_days` (default 30) are optional, stored, and read by nothing.
