---
title: Flag environments, production, staging and development
description: "A flag has its own settings in production, staging and development, and every API key is answered those of its environment: configure, test and promote a flag before it reaches your users."
---

# Flag Environments (beta)

A flag has settings in three environments, `production`, `staging` and `development`: whether it
is on, its rollout percentage and its targeting rules. Every API key belongs to one of them and is
answered that environment's settings, so a change can be made and tested in staging before any
production user gets it. Environments are in beta: their routes and the dashboard may change.

The commands on this page run as written against the stack from the
[Quick Start](../getting-started/quick-start.md), in one terminal, top to bottom. Each one uses the
shell variables set by the ones before it.

## What an environment is

- The environments are `production`, `staging` and `development`, and there are no others.
  They are lower case in the API and capitalised in the dashboard: Production, Staging and
  Development.
- **Production's settings are the flag's own.** They are what the flag's page and
  `PUT /api/v1/feature-flags/{id}` have always changed, and every API key made before environments
  existed is a production key.
- In staging and development a flag is off until someone configures it there: with no settings it
  is off, at 0%, with no rules.
- A flag's key, name, description, `value_type`, `on_value` and `off_value` are the flag's, and are the same in every
  environment. A string, number or json flag's split, and the values its targeting rules serve,
  are each environment's, as its rules are.
- An archived flag is off in every environment, whatever its settings there.
- A user who is inside a rollout percentage in one environment is inside the same percentage in
  every environment.
- The environment of a flag is not the deployment setting `ENVIRONMENT`: an installation whose
  `ENVIRONMENT` is `development` still answers its flags from production, until a key says
  otherwise.

Log in, then list the environments:

```{.bash exec}
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)

curl -s localhost:8000/api/v1/environments -H "Authorization: Bearer $TOKEN" | jq -c '[.[].key]'
```
<!-- expect: ["production","staging","development"] -->

It prints `["production","staging","development"]`. Any signed-in user can read the list.

## Keys and environments

A key belongs to one environment, chosen when it is created and never changed: to move a key, create
a new one and delete the old. A key made without an `environment` is a production key.

This creates a flag, then a key for staging and one for production, and prints the `environment`
of each key from the create response:

```{.bash exec}
FLAG=$(curl -s -X POST localhost:8000/api/v1/feature-flags/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"key": "checkout-banner", "name": "Checkout banner", "rollout_percentage": 100}')
FLAG_ID=$(jq -r .id <<<"$FLAG")

curl -s -X PUT localhost:8000/api/v1/feature-flags/$FLAG_ID \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"is_active": true}' | jq -c '{status, rollout_percentage}'

STAGING=$(curl -s -X POST localhost:8000/api/v1/api-keys \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name": "checkout staging", "environment": "staging"}')
STAGING_KEY=$(jq -r .key <<<"$STAGING")
jq -c '{name, environment}' <<<"$STAGING"

PRODUCTION=$(curl -s -X POST localhost:8000/api/v1/api-keys \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name": "checkout production"}')
PRODUCTION_KEY=$(jq -r .key <<<"$PRODUCTION")
jq -c '{name, environment}' <<<"$PRODUCTION"
```
<!-- expect: {"status":"active","rollout_percentage":100} -->
<!-- expect: {"name":"checkout staging","environment":"staging"} -->
<!-- expect: {"name":"checkout production","environment":"production"} -->

The flag is on in production. The create response, and the list of keys, name each key's
`environment`; check it before you hand a key out. `environment` takes `production`, `staging` or
`development`, and anything else, `null` included, answers `422`.

An evaluation answers the settings of the environment of the key that asks. The staging key has no
settings for the flag yet, so it is answered off, and the production key is answered on:

```{.bash exec}
curl -s "localhost:8000/api/v1/feature-flags/evaluate/checkout-banner?user_id=u-1" \
  -H "X-API-Key: $STAGING_KEY" | jq -c '{enabled, reason}'

curl -s "localhost:8000/api/v1/feature-flags/evaluate/checkout-banner?user_id=u-1" \
  -H "X-API-Key: $PRODUCTION_KEY" | jq -c '{enabled, reason}'
```
<!-- expect: {"enabled":false,"reason":"inactive"} -->
<!-- expect: {"enabled":true,"reason":"rollout"} -->

The routes that answer a key's environment are the flag evaluation routes,
`GET` and `POST /api/v1/feature-flags/evaluate/{flag_key}` and
`GET /api/v1/feature-flags/user/{user_id}`, and the ruleset, `GET /api/v1/sdk/ruleset`, which has a
version of its own in each environment. An SDK that evaluates locally with a staging key evaluates
staging's rules. An answer has the fields it always had.

Pass a staging key to an SDK as its API key setting (`apiKey` in the JavaScript SDK, `api_key` in
the Python SDK), as you would a production key: nothing else in your setup changes.

Experiments and event tracking run in production only. The routes that assign users and record
events (for example `/tracking/assign`, `/assign/batch`, `/alias`, `/track`, `/events`, `/batch`
and `/visual`) refuse a staging or development key with `403`, and write nothing. Error and evaluation reports are
not refused; see below:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/tracking/track \
  -H "X-API-Key: $STAGING_KEY" \
  -H 'content-type: application/json' \
  -d '{"event_type": "conversion", "event_name": "purchase", "user_id": "u-1"}' | jq -r .detail
```
<!-- expect: This API key belongs to the staging environment. Experiments and event tracking run in production only; use a production key. -->

It prints `This API key belongs to the staging environment. Experiments and event tracking run in production only; use a production key.`

A staging or development key cannot carry the `mcp:read` scope, because the routes it opens read
production only. An error report sent with such a key is stored and is in no safety number, and an
evaluation count sent with one answers `accepted: 0` and is not recorded. See
[Safety monitoring](safety.md#which-errors-count).

In the dashboard, **Admin → API Keys → Create API Key** and **Your API keys** both offer an
**Environment**, Production first, and both lists show each key's environment. Each checks the
create response, and a key whose response does not name the environment asked for is revoked and an
error is shown; if the revoke fails, the error says which key is left.

## Changing a flag in an environment

`GET /api/v1/feature-flags/{flag_id}/environments` lists the flag's settings in each environment,
and `PUT /api/v1/feature-flags/{flag_id}/environments/{environment}` changes them in one. The body
takes `is_active`, `rollout_percentage` and `targeting_rules`, each optional: only the fields sent
change, and `"targeting_rules": null` clears the rules. A string, number or json flag's body also
takes `split` ([Multi-way flags](multi-way.md)), and `"split": null` removes it. Anyone signed in can read; changing needs
the permission to change flags: the ADMIN and DEVELOPER roles, and in the full profile anyone whose
custom role or direct grant gives `feature_flag (update)`. A `PUT` to `production` is the change
`PUT /api/v1/feature-flags/{flag_id}` makes, except where an environment
[requires approval](#approvals-beta): the `PUT` to it then files a request and answers `202`, and
the stable route answers `403`.

This turns the flag on in staging at 100%. The development settings are as they were, and the
production key is still answered on:

```{.bash exec}
curl -s -X PUT localhost:8000/api/v1/feature-flags/$FLAG_ID/environments/staging \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"is_active": true, "rollout_percentage": 100}' | jq -c '{environment, status, rollout_percentage, configured}'

curl -s "localhost:8000/api/v1/feature-flags/evaluate/checkout-banner?user_id=u-1" \
  -H "X-API-Key: $STAGING_KEY" | jq -c '{enabled, reason}'

curl -s localhost:8000/api/v1/feature-flags/$FLAG_ID/environments/development \
  -H "Authorization: Bearer $TOKEN" | jq -c '{environment, status, configured}'
```
<!-- expect: {"environment":"staging","status":"active","rollout_percentage":100,"configured":true} -->
<!-- expect: {"enabled":true,"reason":"rollout"} -->
<!-- expect: {"environment":"development","status":"inactive","configured":false} -->

`configured` is `false` for a flag nobody has configured in that environment. A name that is not
an environment answers the standard `422`:

```{.bash exec}
curl -s -X PUT localhost:8000/api/v1/feature-flags/$FLAG_ID/environments/qa \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"is_active": true}' | jq -r '.detail[0].msg'
```
<!-- expect: Input should be 'production', 'staging' or 'development' -->

It prints `Input should be 'production', 'staging' or 'development'`. The routes, their errors and
their permissions are in [API endpoints](../api/endpoints.md#flag-environments-beta).

## In the dashboard

The flag list and a flag's page have an **Environment** switch: Development, Staging and
Production. Production is marked **Live** beside it, and for anyone who may change flags its page says
`You are editing Production. Changes affect live users.` The environment is in the page's address,
as `?env=staging`, so a reload or a copied link opens the same one. Where an environment
[requires approval](#approvals-beta), the page differs, as that section says.

- A save in Staging or Development reads **Save changes in Staging** (or Development), and changes
  that environment only. A save in Production changes the flag as it always has, unless
  Production requires approval.
- A flag with no settings in Staging or Development shows **Off**, with
  `Not configured in Staging`.
- **Compare environments** shows the flag's status, rollout and targeting rules in Development,
  Staging and Production side by side.
- A flag's value type, on value and off value, and archiving or deleting it, apply in every
  environment, so the dashboard offers them in Production only. New flags are created in Production.

## Promotion

Promotion copies a flag's settings from one environment into another:
`POST /api/v1/feature-flags/{flag_id}/environments/{target}/promote`, with the body
`{"from": "<environment>"}`. It needs the permission that changing a flag needs. It copies the
status, the rollout percentage, the targeting rules and the split, all together. It does not copy the flag's
`value_type`, `on_value` or `off_value`, its rollout schedules or their stage state, or its safety
settings. A source nobody has configured copies off.
A promotion into the environment it copies from answers `422`, and a promotion of an archived flag
leaves it archived.

This copies staging's settings into development:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/feature-flags/$FLAG_ID/environments/development/promote \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"from": "staging"}' | jq -c '{environment, status, rollout_percentage, configured}'
```
<!-- expect: {"environment":"development","status":"active","rollout_percentage":100,"configured":true} -->

In the dashboard, a flag in Development offers **Promote to Staging**, and a flag in Staging offers
**Promote to Production**; Production offers nothing. The dialog lists **Status**,
**Rollout percentage**, **Targeting rules** and, for a string, number or json flag, **Split** as
they are in the target now and as they will be, and says what is not copied. A promotion into
Production has a second step before it is sent.

## What runs in production only

Rollout schedules, safety monitoring and experiments run in Production only.

- A rollout schedule changes the flag's production rollout percentage and nothing in staging or
  development. See [Gradual rollouts](rollouts.md#environments).
- Safety monitoring counts production's errors and evaluations, and a rollback changes production
  only. See [Safety monitoring](safety.md#environments).
- Experiments and event tracking take production keys only, as above.

Turning a flag off follows its environment too: see [Turning a flag off](kill-switch.md#environments).

Other flag routes read a flag's settings in staging and development as well. Archiving a flag with
bulk toggle turns it off there too, and unarchiving it leaves it off. A flag that is on in staging
or development is not [stale](stale-flags.md). A segment that a flag's staging or development rules
use is in use, and is listed with the environments that use it.

## Approvals (beta)

A superuser can require approval for flag changes in an environment. There, a change to what the
environment serves waits for an approver, and nothing changes until another user approves it.
Approvals are in beta: their routes and the dashboard may change. No environment requires approval
until a superuser turns it on.

### What is held

In an environment that requires approval, these wait for an approver: turning the flag on or off,
its rollout percentage, its targeting rules, its split, and a promotion into the environment. The
flag's name, description and tags are never held.

The environment `PUT` and the promotion file the change as an approval request. They answer `202`
with the request, `{"approval_request": …}` with the status `pending`, and apply nothing. A change
that would change nothing is saved as before, and so is one in an environment that does not require
approval. While a change waits, another to the same flag in the same environment answers `409`.

Everything else that would change what such an environment serves is refused with `403`, and
nothing is changed:

| What | Where it is refused | Answer |
|---|---|---|
| A changed serving setting on `PUT /api/v1/feature-flags/{flag_id}`, and `activate`, `deactivate`, `toggle`, `enable` and `disable`, whatever the flag's status | Production requires approval | `Production requires approval for flag changes. Request this change with PUT /api/v1/feature-flags/<id>/environments/production; it applies when an approver approves it. Nothing was changed.` |
| Creating a flag with `is_active: true` | Production requires approval | `Production requires approval for flag changes. Create the flag off, then request turning it on there. Nothing was created.` |
| A flag's key, values, prerequisites, archiving and deletion | any environment requires approval | `A flag's key, values, prerequisites, archiving and deletion apply in every environment and cannot be sent for approval yet, so they are refused while an environment requires approval (<environments>). A superuser can turn approval off. Nothing was changed.` |
| A rollout schedule's activation, resuming and manual stage advance, and a change to an active schedule or its stages | Production requires approval | `Production requires approval for flag changes, so a rollout schedule cannot be activated, resumed, advanced by hand or changed while it is active. A superuser can turn approval off. Nothing was changed.` |

A stable `PUT` that sends a changed serving setting is refused whole, even with a new name. A name,
description or tags alone apply. Bulk toggle reports the same refusals as each flag's `error`.
With only Staging requiring approval, Production's changes apply as before.

The flag document import (`POST /api/v1/feature-flags/import`, beta) cannot send a change for
approval, so it refuses the rows an environment would hold, with the reason `approval_required`:
a flag it would create on in an environment that requires approval, and a replace that changes what
such an environment serves. While any environment requires approval, it also refuses a replace of a
flag's values, archiving or prerequisites, a created flag with prerequisites, and a replace of a
segment. An apply with such a row answers `409` and imports nothing, for superusers too
([Data export](../api/data-export.md#post-apiv1feature-flagsimport-beta)).

### Who approves

A superuser approves, and so does a user with the environment's approver role: **Admins and
superusers**, or **Developers, admins and superusers**. A custom role or a direct grant never gives
approval. Nobody approves their own request, superusers included. The audit log records who
requested a change and who approved it.

| Request | Who | Refused with |
|---|---|---|
| Approve or reject | an approver, never the requester; no custom role or grant makes one | `Only an approver for <environment> can approve or reject this change: a user with the ADMIN role, or a superuser.` |
| Approve or reject your own request | nobody | `You requested this change. Another approver must approve it.` |
| Cancel | the requester or a superuser | `Only the user who requested this change, or a superuser, can cancel it.` |
| Approve a request that is not pending | nobody | `This approval request is already <status>.` |
| Approve after the environment's settings changed | nobody | `This flag's settings in <environment> changed after the request was made, so the request failed and nothing was applied. Request the change again.` |
| Request a second change | nobody | `This flag already has a change waiting for approval in <environment> (approval request <id>). Nothing was changed.` |

Under a Developers policy the first of these names `the DEVELOPER or ADMIN role`, and a custom role or
direct grant still approves nothing.

Approving applies the change at once, as the approver, and only while the environment still has the
settings the request was made against. A safety rollback or any other change in between changes
them, so the request fails and an approval never puts back a value that was rolled back. Rejecting
needs a reason. A request is `pending` until it is `applied`, `failed`, `rejected` or `cancelled`.
Turning approval off leaves a waiting request waiting: its approvers are those the setting names.

Who asked and who decided are shown to anyone who may read the whole audit log. Who asked is also
shown to that environment's approvers and to the requester, and who decided to the one who decided.
Anyone else sees `Another user`.

### In the dashboard

A superuser sets it in **Admin → Environments**. Each environment has **Require approval for flag
changes** and **Who can approve**. Turning approval on asks first, and lists what the API then
refuses. Turning it off, and changing who approves, ask nothing.

Where an environment requires approval, the **Environment** switch names it `Production (approval
required)` and shows **Approval required** beside it, and Production's page says
`You are editing Production. Changes need approval before they reach live users.`

- The on and off switch reads **Request turning on** or **Request turning off**, and Save reads
  **Request change in Production**. Both go to the environment `PUT`.
- After a request, the page shows the values being served and says
  `Sent for approval. Production is unchanged until an approver approves it.` A banner shows the
  waiting request, who asked and when (UTC), with **Cancel request**.
- While a request waits, the request buttons do nothing and say
  `A change to this flag is waiting for approval in Production.`
- A promotion into the environment reads **Request promotion to Production**.
- A key, values, prerequisites, archiving and deletion, and a rollout schedule's controls, show
  the refusal's words from the table above.
- The flag list links **Approval requests (n pending)**. Its page, `/feature-flags/approvals`, has
  a table with the columns Flag, Environment, Change, Requested by, Requested (UTC), Status and
  Actions. **Approve** asks `Approving applies this change to Production now.` **Reject** needs a
  reason of up to 2,000 characters, which is shown on the row.

### What is never held

Safety rollbacks apply at once: the safety monitor's, and a superuser's, from the flag's page or
**Admin → Safety**. So does an active schedule's time-based stage. A production request filed
before a rollback then fails when it is approved, and the rollback stands.

### The API

| Endpoint | What it does |
|---|---|
| `GET /api/v1/approval-requests` | Lists requests, newest first. Any signed-in user |
| `GET /api/v1/approval-requests/{request_id}` | Reads one |
| `POST /api/v1/approval-requests/{request_id}/approve` | Applies the change |
| `POST /api/v1/approval-requests/{request_id}/reject` | Rejects it, with a required `comment` |
| `POST /api/v1/approval-requests/{request_id}/cancel` | Cancels it |
| `PUT /api/v1/environments/{environment}` | Turns approval on or off, and sets who approves. A superuser only |

The routes, their bodies and their errors are in
[API endpoints](../api/endpoints.md#approval-requests-beta).

### Known limits

- A flag's key, values, prerequisites, archiving and deletion cannot be sent for approval. While
  any environment requires approval they are refused.
- While Production requires approval, its rollout schedules cannot be activated, resumed or advanced
  by hand, and an active one cannot be changed.
- **Segment edits change what a protected environment serves without approval.** A segment edit
  also moves the flags that require a flag using the segment.
- Look in **Approval requests** for new requests.

### Starting a schedule in a protected Production

Either request each percentage change, or have a superuser turn approval off, activate the
schedule, and turn approval on again. The schedule's time-based stages then advance on their own.
A manual stage cannot be completed while Production requires approval.

### A one-person install

When nobody else can approve, a superuser turns approval off for the change, which is audited, and
turns it on again. A superuser's own request cannot be approved by that superuser, so cancel the
request that waited (**Cancel request**), or the next change to that flag answers `409`.

### Turning a flag off in an emergency

A superuser turns the flag off with **Roll back to 0%** on the flag's page in Production, or turns
approval off. Apps follow as for any change: see
[How long each client takes](kill-switch.md#how-long-each-client-takes). The rollback needs no approval, is recorded in the flag's audit history and
turns the flag off for every user. Its global rollout percentage goes to 0%, so the flag comes back
at 0% when it is turned on again. Through the API it is the
[manual rollback](safety.md#manual-rollback). **Admin → Safety** offers **Roll back** only for a
flag that is on and in warning or critical. Where Production requires approval, the on and off
routes and the stable `PUT` refuse everyone, superusers included.

## Upgrading to 0.51.0

**Approvals for flag changes (beta).** A superuser can require approval for flag changes in
production, staging or development (**Admin → Environments**). There, turning a flag on or off,
changing its rollout percentage, targeting rules or split, or promoting into it creates an approval
request, and nothing changes until another user with the approver role approves it; nobody approves
their own change. Safety rollbacks apply at once. While production requires approval, the stable
flag routes answer 403 for such a change; while any environment requires it, a flag's key,
values, prerequisites, archiving and deletion are refused; while production requires approval, a
rollout schedule cannot be activated, resumed, advanced by hand or changed while active. Segment
edits are not held. Upgrading changes nothing: approvals are off in every environment until a
superuser turns them on.

- Turn approval on only once every API task runs 0.51.0.
- Rolling the API back below 0.50.0 stops approval being enforced. Turn approval off in every
  environment before rolling the API back below 0.51.0.
- Downgrading the database below `t2013_flag_approvals` deletes every approval setting and every
  pending request. Their audit entries stay. See
  [the rollback runbook](../deployment/rollback-runbook.md#rolling-back-past-flag-approvals).

## Upgrading to 0.49.0

**Environments (beta).** A flag now has a production, a staging and a development configuration,
and every API key belongs to one environment. Upgrading changes nothing: your flags, rollout
schedules and safety settings are your production environment, every existing API key is a
production key, and SDKs get the same answers with no change. In staging and development every flag
is off until you configure or promote it. Safety monitoring, rollout schedules and experiments run
in production only. Nothing to do.

### A task still running 0.48.0

While a task still runs 0.48.0 against the upgraded database, during a rolling upgrade and after
any rollback of the API alone below 0.49.0, that task has no concept of environments. It treats a
staging or development key as a production key. It serves that key production's configuration. It
counts that key's server-side error reports, its failed evaluations and its evaluation counts in
production's safety numbers (error reports sent with a client-side key are stored but not counted,
as today), which can trigger or dilute a production rollback. It writes that key's assignments and
events into production experiments. After a rollback this lasts until someone acts; the rollback
runbook's 0.49.0 step removes those keys.

A key created through a task still running 0.48.0 is a production key, even when the request asks
for `staging` or `development`: 0.48.0 ignores the field, and its response carries no
`environment`. Check `environment` in the create response. The dashboard checks it, revokes a key
whose response does not match, and shows an error.

A flag that such a task archives keeps its staging and development settings as they were. They
answer off while the flag is archived, because an archived flag is off everywhere, and they answer
as before once the flag is unarchived, which can turn the flag back on in staging or development.
Check them with `GET /api/v1/feature-flags/{flag_id}/environments` after unarchiving.

To roll back, follow
[Rolling back past flag environments](../deployment/rollback-runbook.md#rolling-back-past-flag-environments).
[Migrations](../self-hosting/migrations.md#t2011_flag_environments-adds-each-flags-staging-and-development-settings)
says what the database downgrade loses and how the upgrade waits for its locks.
