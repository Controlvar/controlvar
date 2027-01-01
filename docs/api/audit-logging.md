# Audit Logging & Bulk Toggle

The audit log is a record of who changed what. No API edits or deletes an entry. It
records the changes people make through the API: creating, changing and deleting feature
flags and experiments, turning flags on and off, starting, pausing and completing
experiments, rollout schedule changes, API keys, holdouts, mutual exclusion groups,
segments, creating and deleting users, changes to a user's name, email address, username,
password, role, superuser flag or active status, signing in with a password or through
Cognito (`POST /auth/token`; a sign-in through the Cognito Hosted UI does not pass through
the API and is not recorded),
safety rollbacks, saves of the global safety settings, alert hooks created, changed and
deleted, and erasing one app user's data. In the full profile it also records custom roles defined, changed,
deleted, assigned and revoked, direct permissions granted and revoked, a workspace
member's role changes, and single sign-on (SSO) sign-ins.
[Action Types](#action-types) lists every action and when it is written.

It also records the changes the platform makes on its own: scheduled experiment starts and
ends, rollout stages the rollout scheduler starts, rollbacks the safety monitor makes, the
rollbacks and rollout schedule pauses an alert hook makes on an outside monitor's alert, a
user's first Cognito or SSO sign-in, and role changes Cognito group sync and SSO sign-in
make. Those role changes are written by a
[system actor](#changes-the-platform-makes-on-its-own). The Quick Start's demo data
includes a history written by the seed script, in the form the platform writes it.

Creating, changing and deleting a feature flag or an experiment is also recorded in a
separate table, the compliance audit trail, which `GET /api/v1/compliance/audit-events`
lists in every profile; see [Compliance Audit Trail](compliance.md#what-is-recorded) for
what it holds.

Run the commands on this page in one terminal, in order, against the stack from the
[Quick Start](../getting-started/quick-start.md). Each uses the shell variables set by the
ones before it. Log in first:

```{.bash exec}
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)

curl -s localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | jq .role
```
<!-- expect: "ADMIN" -->

It prints `"ADMIN"`.

---

## Bulk Feature Flag Toggle

Toggle several feature flags in one call. Each flag succeeds or fails on its own: the
call answers `200` with a result per flag, even when some of them fail. The changes and
their audit entries are saved together: if they cannot be saved, no flag is changed and
the call answers `500`.

These two flags give the call something to change. They are created on
(`"is_active": true`; a new flag is off otherwise). This saves their ids in `$DARK_ID`
and `$CHECKOUT_ID`:

```{.bash exec}
DARK_ID=$(curl -s -X POST localhost:8000/api/v1/feature-flags/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"key": "dark-mode", "name": "Dark mode", "is_active": true}' | jq -r .id)
CHECKOUT_ID=$(curl -s -X POST localhost:8000/api/v1/feature-flags/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"key": "new-checkout", "name": "New checkout", "is_active": true}' | jq -r .id)

echo "$DARK_ID $CHECKOUT_ID" | wc -w
```
<!-- expect: 2 -->

It prints `2`, one id per flag.

### POST /api/v1/feature-flags/bulk-toggle

`action` is `enable`, `disable` or `archive`, and `reason` is optional. This turns off
both flags, and a third id that doesn't exist:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/feature-flags/bulk-toggle \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{
    "flag_ids": ["'"$DARK_ID"'", "'"$CHECKOUT_ID"'", "00000000-0000-0000-0000-000000000000"],
    "action": "disable",
    "reason": "Checkout incident"
  }' | jq '{total, succeeded, failed, errors: [.results[].error]}'
```
<!-- expect: "total": 3 -->
<!-- expect: "succeeded": 2 -->
<!-- expect: "failed": 1 -->
<!-- expect: "Feature flag not found" -->

It prints `"succeeded": 2` and `"failed": 1`, with the error `"Feature flag not found"`
for the third id. The full response lists each flag's result, and the id of the audit
entry written for each flag that succeeded, including one that was already in the requested state:

```json
{
  "total": 3,
  "succeeded": 2,
  "failed": 1,
  "results": [
    {"flag_id": "851811d2-…", "flag_key": "dark-mode", "success": true, "error": null, "old_status": "ACTIVE", "new_status": "INACTIVE"},
    {"flag_id": "392fd547-…", "flag_key": "new-checkout", "success": true, "error": null, "old_status": "ACTIVE", "new_status": "INACTIVE"},
    {"flag_id": "00000000-0000-0000-0000-000000000000", "flag_key": "unknown", "success": false, "error": "Feature flag not found", "old_status": null, "new_status": null}
  ],
  "audit_log_ids": ["9d0a668c-…", "b0322b63-…"]
}
```

A caller who may not change flags (an ANALYST or VIEWER, unless a custom role or direct
grant gives them `feature_flag (update)`) gets 403
`"Not enough permissions to update this feature flag"` for the whole request, before its
body is validated: no flag is changed and no entry is written. A body sent as JSON that
does not parse, or that holds a number that is not finite, answers 422 before the
permission is checked.

---

## Audit Log API

### GET /api/v1/audit-logs/

Query the audit log with filters. The URL ends with a slash; without it the API answers
`307`.

**Query Parameters**

| Parameter | Type | Description |
|-----------|------|-------------|
| `entity_type` | string | `feature_flag`, `experiment`, `user`, `role`, `permission`, `safety_config`, `rollout_schedule`, `api_key`, `holdout`, `mutual_exclusion_group`, `segment`, `library_metric`, `app_user`, `environment`, `data_retention`, `alert_hook` |
| `entity_id` | UUID | Filter by specific entity ID |
| `action_type` | string | Filter by action (see Action Types below) |
| `user_id` | UUID | Filter by the user who performed the action |
| `from_date` | datetime | Entries at or after this time (ISO 8601) |
| `to_date` | datetime | Entries at or before this time (ISO 8601) |
| `page` | int | Page number, from 1 (default: 1) |
| `limit` | int | Page size (default: 50, max: 1000) |

An unknown `entity_type` or `action_type` answers `400`. This lists the two entries the
bulk toggle wrote:

```{.bash exec}
curl -s "localhost:8000/api/v1/audit-logs/?entity_type=feature_flag&action_type=toggle_disable" \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{total, entries: [.items[] | {entity_name, old_value, new_value, reason}]}'
```
<!-- expect: "total": 2 -->
<!-- expect: "old_value": "ACTIVE" -->
<!-- expect: "new_value": "INACTIVE" -->
<!-- expect: "reason": "Checkout incident" -->

It prints `"total": 2`, and for each flag its old and new status and the reason given.
One entry in full:

```json
{
  "user_email": "admin@demo.com",
  "action_type": "toggle_disable",
  "entity_type": "feature_flag",
  "entity_id": "851811d2-58aa-464b-9ebc-8cc3650f19ae",
  "entity_name": "Dark mode",
  "old_value": "ACTIVE",
  "new_value": "INACTIVE",
  "reason": "Checkout incident",
  "id": "9d0a668c-8ef3-4046-8fd5-49053afddb0a",
  "user_id": "2658dd18-4167-4803-9aff-a3ffb1f603ce",
  "timestamp": "2026-09-26T22:52:28.781081Z",
  "action_description": "disabled",
  "created_at": "2026-09-26T22:52:28.781394",
  "updated_at": "2026-09-26T22:52:28.781395"
}
```

The list also carries `page`, `limit` and `total_pages`.

---

### GET /api/v1/audit-logs/entity/{entity_type}/{entity_id}

Every entry recorded against one entity, most recent first. There is no fetch-one-by-id
route; query by entity, by actor (`/audit-logs/user/{user_id}`), or filter the collection
(`/audit-logs/`):

```{.bash exec}
curl -s localhost:8000/api/v1/audit-logs/entity/feature_flag/$DARK_ID \
  -H "Authorization: Bearer $TOKEN" | jq -r '.[].action_type'
```
<!-- expect: toggle_disable -->
<!-- expect: feature_flag_create -->

It prints the two entries for the dark-mode flag, newest first: `toggle_disable`, then
`feature_flag_create`.

---

### GET /api/v1/audit-logs/stats

Returns counts: the total, per action type, per entity type, and per user. `from_date` and
`to_date` narrow it:

```{.bash exec}
curl -s localhost:8000/api/v1/audit-logs/stats \
  -H "Authorization: Bearer $TOKEN" | jq '.action_counts.toggle_disable'
```
<!-- expect: 2 -->

It prints `2`. The whole response has the shape
`{"total_logs", "action_counts", "entity_counts", "most_active_users", "date_range"}`.

---

### GET /api/v1/audit-logs/export

Downloads every entry the filters match as one file, newest first. This route is beta: its
shape may still change (see [API stability](stability.md)). The URL has no trailing slash;
with one the API answers `307`.

It takes the list's filters (`user_id`, `entity_type`, `entity_id`, `action_type`,
`from_date`, `to_date`), with the same `400` refusals, plus `format`:

| `format` | File |
|----------|------|
| `json` (default) | `application/json`: an array of the list's entry objects, as shown above |
| `csv` | `text/csv; charset=utf-8`: a header row, then one row per entry |

The CSV columns are `id`, `timestamp`, `user_id`, `user_email`, `action_type`,
`action_description`, `entity_type`, `entity_id`, `entity_name`, `old_value`, `new_value`
and `reason`, in that order. Each cell is the same field's value in the JSON (empty for
`null`), quoted as RFC 4180 describes. Export cells are made safe for spreadsheets: a cell
that starts with `=`, `+`, `-`, `@`, a tab or a carriage return starts with an apostrophe
in the CSV. The JSON holds the stored text unchanged.

The file is named `audit-log-<UTC time>.<format>` in `Content-Disposition`, for example
`audit-log-20261004T090507Z.csv`. Entries written after the request arrived are not in it.

Who sees what is the list's rule: ADMIN, ANALYST and, in the full profile, anyone whose custom
role or direct grant gives `audit_log (read)` export other users' entries too; anyone else
exports only their own, whatever `user_id` they send. Exporting is not recorded in
the audit log.

**Check the count.** `X-Total-Count` is the number of entries the file holds. A download
that stops part-way can still look complete, a CSV especially, so compare the entries you
received with it before you use the file. This exports the two bulk-toggle entries as
JSON and compares:

```{.bash exec}
curl -s -D export-headers.txt -o audit-log.json \
  "localhost:8000/api/v1/audit-logs/export?entity_type=feature_flag&action_type=toggle_disable" \
  -H "Authorization: Bearer $TOKEN"
EXPECTED=$(grep -i '^x-total-count:' export-headers.txt | tr -d '\r' | awk '{print $2}')
RECEIVED=$(jq length audit-log.json)
printf 'expected %s, received %s\n' "$EXPECTED" "$RECEIVED"
```
<!-- expect: expected 2, received 2 -->

It prints `expected 2, received 2`. The same entries as CSV start with the header row:

```{.bash exec}
curl -s "localhost:8000/api/v1/audit-logs/export?format=csv&entity_type=feature_flag&action_type=toggle_disable" \
  -H "Authorization: Bearer $TOKEN" | sed -n 1p
```
<!-- expect: id,timestamp,user_id,user_email,action_type,action_description,entity_type,entity_id,entity_name,old_value,new_value,reason -->

To count the entries in a CSV, use a CSV parser: a quoted cell can hold a line break, so
counting lines can be wrong.

At most 50,000 entries fit in one export. When more match, the API answers `422`, says how
many match, and sends no file; narrow `from_date` and `to_date`, or filter by
`action_type` or `entity_type`. It never sends part of the entries. The export has its own
rate limit, 10 requests a minute per client address, apart from the
[data export](data-export.md) routes' limit.

The dashboard's Audit Log page (`/admin/audit`) is in the top navigation for every signed-in
role. It shows what `GET /api/v1/audit-logs/` returns for that user: other users' entries too
for ADMIN, ANALYST, superusers and, in the full profile, anyone whose custom role or direct
grant gives `audit_log (read)`; only their own entries for anyone else, who sees a note saying
so. Its **Download CSV** and **Download JSON** buttons export the same entries, with the
page's current filters. The page makes the same comparison, and when the counts differ it
says so and saves nothing.

A feature flag's page, an experiment's page and each row of the Users page have a **History**
link to this page, filtered to that item or person (`entity_type` and `entity_id`, or
`user_id`, in the address). The page then shows a "Showing changes to" line, or a
"Showing changes made by" line for a person, with a button that removes the filter. Everyone who
may open the page sees the links, and what they list is
narrowed as above. A **Person** box, for a person's id, is shown to those who read everyone's
entries. Both filters go to the downloads too.

---

## Action Types

Every action below is written by the route or the part of the platform named. A route
writes it with the signed-in user as the actor, after the change is saved, except a
route that changes a feature flag, a rollout schedule, two-step sign-in, or a user's
role, superuser flag, active status, name, email address, username or password, which
writes it in the same transaction as the change; the
[failure policy](#when-an-entry-can-be-missing) says what happens when an entry cannot be
written. An update records only the fields that changed, as
`old_value` and `new_value` JSON; a create records the new entity's identifying fields in
`new_value`, and a delete the old ones in `old_value`. Descriptions, hypotheses, targeting
rules, segment rules, variants, a flag's values, split and tags, the value a flag is
required to serve, metrics, an experiment's analysis
configurations
(`variance_reduction_config` for CUPED, `sequential_testing_config`, `bayesian_config`)
and a visual experiment's pages, goals and page changes (`visual_config`,
`visual_changes`) are never stored. A change to any of them, or to a user's name, email
address or password, is named in `new_value.changed_fields`.
Whether sequential testing and Bayesian analysis are on (`sequential_testing_enabled`,
`bayesian_enabled`) is stored as a value, in an experiment's create and delete entries too.
An experiment's decision criteria (`decision_criteria`, beta) are stored as a value, as the
experiment stores them, with a key the request left out at its default: in its create entry
(a clone's too) and its delete entry, and before and after in the entry of a draft's update
that changes them, also to `null`.
No entry holds a password, a token, any part of an API key, or a request body.

| Action Type | Entity | Written when |
|-------------|--------|--------------|
| `feature_flag_create` | `feature_flag` | `POST /feature-flags/`. A flag created with tags names them in `new_value.changed_fields`, never their text |
| `feature_flag_update` | `feature_flag` | `PUT /feature-flags/{id}`; `/unarchive`; bulk `archive`; every change to one of the flag's rollout schedules or stages (`reason` is `rollout schedule <change>`, such as `rollout schedule activated`) |
| `feature_flag_update` | `feature_flag` | `PUT /feature-flags/{id}/environments/production` and a promotion into production (beta), with what `PUT /feature-flags/{id}` records |
| `feature_flag_update` | `feature_flag` | `PUT /feature-flags/{id}/prerequisites` (beta) changes the flags a flag requires; the same list again writes none. `old_value` and `new_value` hold `prerequisites`, the keys of the flags required, only when those keys changed; `new_value.changed_fields` names `prerequisites` for every change, including one to the value a flag is required to serve |
| `feature_flag_update` | `feature_flag` | Bulk `archive` of a flag that was on in staging or development, which turns it off there: `old_value` and `new_value` are then `{"status", "environments"}`, with the `is_active` of each of those environments |
| `feature_flag_environment_update` | `feature_flag` | `PUT /feature-flags/{id}/environments/{environment}` (beta) changes a flag's settings in staging or development. `old_value` and `new_value` name the `environment` and what changed of `is_active`, `rollout_percentage` and `configured` (whether the flag had settings there); a change of rules is named in `changed_fields` |
| `feature_flag_promote` | `feature_flag` | `POST /feature-flags/{id}/environments/{target}/promote` (beta) copies a flag's settings from one environment into another. `old_value` and `new_value` are as for `feature_flag_environment_update`, with `from` and `to` |
| `approval_request_create` | `feature_flag` | `PUT /feature-flags/{id}/environments/{environment}` or a promotion (beta) files a change in an environment that requires approval. `new_value` is `{"approval_request", "environment", "changes"}`, with `from` for a promotion; rules and a split are named in `changed_fields`, never stored |
| `approval_request_approve`, `approval_request_reject`, `approval_request_cancel` | `feature_flag` | `POST /approval-requests/{id}/approve`, `/reject`, `/cancel` (beta). `old_value` names the request and its status `pending`, and `new_value` the request, its new status and what it changes. Approving also writes the applied change's own entries, with the approver as the actor and a `reason` that names the request |
| `approval_request_fail` | `feature_flag` | Approving a request that cannot be applied as it was reviewed: the environment's settings changed since, or the change is refused now. Nothing is applied, and the request's status becomes `failed` |
| `environment_policy_update` | `environment` | `PUT /environments/{environment}` (beta) turns approval on or off there, or changes who approves. `old_value` and `new_value` are `{"requires_approval", "approver_role"}`. A call that changes nothing writes no entry |
| `feature_flag_delete` | `feature_flag` | `DELETE /feature-flags/{id}`. When the flag had staging or development settings, `old_value` carries `environments`, each one's `is_active` and `rollout_percentage` |
| `feature_flag_activate`, `feature_flag_deactivate` | `feature_flag` | `/activate`, `/deactivate`, when the status changes |
| `toggle_enable`, `toggle_disable` | `feature_flag` | A flag is turned on or off (`/toggle`, `/enable`, `/disable`, or bulk `enable`/`disable`); `old_value` and `new_value` are the status |
| `experiment_create` | `experiment` | `POST /experiments/`, `/clone` (`reason` names the source) |
| `experiment_update` | `experiment` | `PUT /experiments/{id}`, `/schedule`, `/metadata`, `/archive`, `PUT /bandit/{id}/weights` (`reason` names the change, except for `PUT`) |
| `experiment_update` | `experiment` | `PUT /visual-editor/sessions/current/variants/{variant_id}/changes` (beta) saves a variant's page changes from the visual editor, and `PATCH /visual-editor/sessions/current/experiment` (beta) its audience, split, metrics or goals, one entry per save, the actor being the session's user; `reason` is `visual editor session` and the first 8 characters of the session's id |
| `experiment_delete` | `experiment` | `DELETE /experiments/{id}` |
| `experiment_start`, `experiment_pause`, `experiment_complete` | `experiment` | `/start` (also a resume), `/pause`, `/complete` |
| `experiment_decision` | `experiment` | `POST /experiments/{id}/decision` (beta) records a decision. `reason` is the note; `new_value` holds the choice, the variant, the verdict at that moment and the variant it ships, the decision criteria, each check in brief (counted by status when they would not fit), the engine version and when the results were computed |
| `experiment_preview_link_create` | `experiment` | `POST /experiments/{id}/visual/preview-links` (beta) makes a visual experiment's preview link; `new_value` is `{"variant_id", "expires_at"}`, never the link or its token |
| `experiment_preview_links_revoke` | `experiment` | `DELETE /experiments/{id}/visual/preview-links` (beta) ends the experiment's live preview links; `new_value` is `{"revoked"}`, how many were ended |
| `visual_editor_session_opened` | `experiment` | `POST /visual-editor/sessions` (beta) starts a visual editor session, the actor being the user who opened the editor link; `new_value` is `{"session_id"}`, never the session's token |
| `visual_editor_session_closed` | `experiment` | A visual editor session ends; `new_value` is `{"reason", "session_id", "session_user_id"}`. `reason` is `reopened` when `POST /experiments/{id}/visual/editor-tickets` (beta) opened the editor again, the actor being whoever opened it; `ticket_reused` when the session's editor link came back after it was used, the actor being `system:visual-editor`; `signed_out` for `DELETE /visual-editor/sessions/current` (beta), the actor being the session's user; and `started` when the experiment starts, the actor being whoever started it with `/start`, or `system:experiment-scheduler` |
| `visual_editor_ticket_reused` | `experiment` | An editor link that was already used came back to `POST /visual-editor/tickets/claim` (beta) or `POST /visual-editor/sessions` (beta), which closes the editor it opened; the actor is `system:visual-editor` and `new_value` is `{"link_user_id"}`, the user who opened the link |
| `api_key_create`, `api_key_revoke` | `api_key` | `POST /api-keys`, `DELETE /api-keys/{id}` |
| `holdout_create` | `holdout` | `POST /holdout`. With `is_active: true` it turns the active holdout off, and that holdout gets its own `holdout_deactivate` |
| `holdout_update`, `holdout_activate`, `holdout_deactivate` | `holdout` | `PUT /holdout/{id}`, one entry per kind of change. Activating a holdout turns any other active one off, and that holdout gets its own `holdout_deactivate`. An activate or deactivate entry also carries the `activated_at` or `deactivated_at` it set |
| `mutual_exclusion_group_create`, `mutual_exclusion_group_update`, `mutual_exclusion_group_archive` | `mutual_exclusion_group` | Create, `PUT`, and `DELETE` (which archives). Adding or removing an experiment is an update with `{"experiment_id": ...}` and the `reason` `experiment added` or `experiment removed`; from the visual editor (`PATCH /visual-editor/sessions/current/experiment`) the actor is the session's user and the `reason` is `visual editor session` and the first 8 characters of the session's id |
| `segment_create`, `segment_update`, `segment_archive` | `segment` | `POST /segments`, `PUT /segments/{id}`, `DELETE /segments/{id}` (which archives). Adding or removing members of an id list (`POST /segments/{id}/members`, `/members/remove`) is an update with the `reason` `members added` or `members removed` and `new_value` `{"added", "already_members", "member_count"}` or `{"removed", "not_members", "member_count"}`: the counts, never the user IDs |
| `library_metric_create`, `library_metric_update`, `library_metric_archive`, `library_metric_restore` | `library_metric` | `POST /metric-library` and `PATCH /metric-library/{id}` (beta), one entry per change: `library_metric_archive` or `library_metric_restore` when `archived` changes, carrying every other field that changed too, and otherwise `library_metric_update`. `old_value` and `new_value` hold each changed `name`, `event_name`, `metric_type`, `lower_is_better`, `conversion_window_hours`, `delay_hours`, `lookback_hours`, `definition` and `archived_at`; a changed description is named in `changed_fields`. A change that changes nothing writes none, and no experiment entry is written: a library metric's change reaches no experiment |
| `user_create`, `user_delete` | `user` | `POST /users/`; `DELETE /users/{id}` and `DELETE /admin/users/{id}`. Deleting your own account is recorded with no `user_id` |
| `role_assign` | `user` | A superuser changes a user's role or superuser flag (`PATCH /admin/users/{id}`, `PUT /admin/users/{id}`, `PUT /users/{id}`); `old_value` and `new_value` are `{"role", "is_superuser"}` |
| `user_activate`, `user_deactivate` | `user` | The same routes change a user's active status |
| `user_update` | `user` | `PUT /admin/users/{id}` or `PUT /users/{id}` changes a user's name, email address, username or password (a superuser setting another account's password): one entry per request. `old_value` and `new_value` hold `username` when it changed, and `entity_name` is the new one; `new_value.changed_fields` names `email`, `full_name` and `password`, never their values. `reason` is `password reset` when a password was set, else `profile changed`. A change to your own account is recorded the same way; `user_email` is the caller's address when the request arrived, also when the request changes it. A request that changes none of them writes none; a role or active status change in the same request writes its own entry |
| `user_2fa_enable`, `user_2fa_disable`, `user_2fa_recovery_used`, `user_2fa_recovery_regenerate` | `user` | An account's two-step sign-in is turned on (`new_value` is `{"recovery_codes": 10}`), turned off (`new_value` is `{"second_step"}`, `totp` or `recovery`), signs in or turns off with a recovery code (`new_value` is `{"recovery_codes_remaining"}`), or gets a new set of recovery codes (`POST /users/me/2fa/confirm`, `/disable`, `/recovery-codes`, and `POST /auth/mfa/verify` with a recovery code). The actor is the account itself |
| `user_2fa_reset` | `user` | A superuser's `DELETE /admin/users/{user_id}/2fa`, the actor being that superuser, or `python -m backend.app.db.two_factor_reset` (`--email`, or every account's with `--all --yes-reset-every-account`), the actor being `system:operator-cli`, deletes an account's two-step sign-in; `old_value` is `{"enabled"}`, `false` for an account that had started setting it up but not finished |
| `user_login` | `user` | Signing in with a password (`POST /auth/login`, or `POST /auth/token` with `AUTH_PROVIDER=local`); `new_value` is `{"provider": "local"}`. For an account with two-step sign-in on, the entry is written by the code step, `POST /auth/mfa/verify`, and `new_value` is `{"provider": "local", "second_step"}`, `totp` or `recovery`. A password change through `POST /users/me/password` that answers a new access token writes one too, with `new_value` `{"provider": "local", "via": "password_change"}`; a change that answers `204` writes none |
| `user_login` | `user` | Signing in through Cognito (`POST /auth/token` with the Cognito provider) as a user who already has an account; `new_value` is `{"provider": "cognito"}`. A user's first Cognito sign-in writes no `user_login`: their account is created by the first request they make with the token, which writes `user_create`. A sign-in through the Cognito Hosted UI does not pass through this API and writes nothing |
| `safety_rollback` | `feature_flag` | A safety rollback, manual (`POST /safety/feature-flags/{id}/rollback`, by the calling user), by the safety monitor, or by a rollout schedule's guardrail (beta), by the rollout scheduler. `new_value` is `{"trigger_type", "previous_percentage", "new_percentage", "deactivated", "paused_schedules"}`; `reason` is the rollback's reason. It appears in the flag's history |
| `feature_flag_update` | `feature_flag` | A safety rollback that finds nothing to lower but pauses the flag's active rollout schedules (`success: false`): one entry for the rollback, by the calling user or, with none, `system:safety-monitor`. `new_value` is `{"paused_schedules"}`; `reason` is `rollout schedule paused:` and the rollback's reason. No `safety_rollback` entry is written. An alert hook's pause (next row) writes one entry per schedule instead. A rollout schedule's guardrail (beta) does not reach it: with nothing to lower it pauses its own schedule, with its own entry (`rollout schedule paused by guardrail`, below) |
| `safety_rollback` | `feature_flag` | An alert hook's rollback (`POST /safety/alerts/{hook_id}`), by `system:alert-hook`, with `trigger_type` `alert_hook` and the `reason` `Alert <alert_id> from alert hook '<name>'`. A schedule the alert pauses on a flag with nothing to lower is a `feature_flag_update` by `system:alert-hook`, `reason` `rollout schedule paused:` and the same words. The alert's `title` is in neither |
| `alert_hook_create`, `alert_hook_update`, `alert_hook_delete` | `alert_hook` | `POST /safety/alert-hooks`, `PATCH /safety/alert-hooks/{id}` and `DELETE /safety/alert-hooks/{id}` (beta), by the calling superuser. `old_value` and `new_value` are `{"name", "environment", "flag_ids", "tags", "rollback_percentage", "is_active"}`, an update's only what changed; never the hook's token or its digest |
| `safety_config_update` | `safety_config` | `POST /safety/settings` saves the global safety settings; one entry per save, by the calling superuser, whether or not a value changed. `old_value` and `new_value` are `{"enable_automatic_rollbacks", "default_metrics"}`; `old_value` is empty when the save creates the settings. A refused or invalid save writes none. A flag's own safety config (`POST /safety/feature-flags/{id}/config`) writes none |
| `app_user_erase_started`, `app_user_erased` | `app_user` | `POST /admin/app-users/erase` (beta), by the calling superuser: one entry when the call starts, before anything is deleted, and one when it finishes, both with the response's `receipt_id` as `entity_id` and `app user` as `entity_name`. `app_user_erased`'s `new_value` is `{"deleted", "ids_erased", "complete"}`: counts only, never the id. A start entry with no finish entry: the call did not finish; some rows may be gone, or none. See [Erase one app user's data](erase-user-data.md#the-record) |
| `retention_delete_started`, `retention_deleted` | `data_retention` | A run of the deletion by age (`EVENT_AND_ASSIGNMENT_RETENTION_DAYS`, beta), by `system:data-retention`: one entry before it deletes anything, `new_value` `{"days", "cutoff", "experiments"}`, and one when it ends, `new_value` `{"deleted", "experiments", "complete"}`, both with the run's id as `entity_id` and `events and assignments` as `entity_name`: counts only. A run that finds nothing to delete writes neither. A start entry with no finish entry: the run did not finish; some rows may be gone, or none. A global holdout's results read the start entries (see [Keeping entries](#keeping-entries-and-deleted-users)). See [Data Retention](../self-hosting/data-retention.md#the-record) |
| `experiment_start`, `experiment_complete` | `experiment` | The experiment scheduler starts an experiment at its start date or scheduled resume, or completes it at its end date (also when `POST /experiments/schedules/process` runs it). `reason` is `scheduled start`, `scheduled resume` or `scheduled end` |
| `guardrail_breached`, `guardrail_not_measured` | `experiment` | The experiment scheduler's check of a metric's guardrail (beta) changes its state and reason to `breached`, or to `not_measured` with a reason other than `not_checked_yet`: one entry each time. `new_value` is `{"guardrail_id", "state", "reason"}`; `reason` names the guardrail's id and its metric |
| `experiment_pause` | `experiment` | A guardrail whose `action` is `pause` is breached and pauses the experiment, once. `reason` names the guardrail's id and its metric |
| `feature_flag_update` | `feature_flag` | The rollout scheduler starts a rollout stage and sets the flag's rollout percentage. `reason` is `rollout schedule stage started` |
| `guardrail_breached`, `guardrail_not_measured` | `feature_flag` | The rollout scheduler's check of a rollout schedule's guardrail (beta) changes its state and reason to `breached`, or to `not_measured` with a reason other than `not_checked_yet`: one entry each time. `new_value` is `{"guardrail_id", "rollout_schedule_id", "state", "reason"}`; `reason` names the guardrail's id and name and the schedule |
| `feature_flag_update` | `feature_flag` | A rollout schedule's guardrail (beta) pauses its schedule without rolling the flag back. `reason` starts `rollout schedule paused by guardrail`, names the guardrail's id and name, and ends `nothing_to_roll_back` or `automatic_rollbacks_off` |
| `user_create` | `user` | A user's first Cognito sign-in creates their account. The actor is the new user; `reason` is `first sign-in` |
| `role_assign` | `user` | Cognito group sync (`SYNC_ROLES_ON_LOGIN`) changes a user's role or superuser flag when they sign in; `old_value` and `new_value` are `{"role", "is_superuser"}` |

`/enable`, `/disable` and bulk toggle also record a request that leaves the status unchanged: one `toggle_enable` or `toggle_disable` entry (`feature_flag_update` for bulk `archive`), with `old_value` equal to `new_value`, such as `INACTIVE` and `INACTIVE` for a flag that was already off. `/activate` and `/deactivate` write nothing then.

With the modules installed (the full profile), these are written too:

| Action Type | Entity | Written when |
|-------------|--------|--------------|
| `role_assign` | `user` | `POST /rbac/roles/assign` gives a user a custom role they did not hold; `new_value` is `{"custom_role"}`, `reason` is `custom role assigned` |
| `role_unassign` | `user` | `POST /rbac/roles/revoke` takes away a custom role the user held; `old_value` is `{"custom_role"}`, `reason` is `custom role revoked` |
| `role_create` | `role` | `POST /rbac/roles` defines a custom role; `new_value` is `{"description", "permissions"}`, `reason` is `custom role created` |
| `role_update` | `role` | `PUT /rbac/roles/{role_name}` changes a custom role's description or permissions; `old_value` and `new_value` hold the fields that changed, `reason` is `custom role changed` |
| `role_delete` | `role` | `DELETE /rbac/roles/{role_name}` deletes a custom role; `old_value` is `{"description", "permissions", "assigned_users"}`, where `assigned_users` is how many users had it, `reason` is `custom role deleted` |
| `permission_grant` | `user` | `POST /rbac/users/{user_id}/grant` grants a user a direct permission; `new_value` is `{"resource", "actions", "expires_at", "grant_id", "reason"}`, its `reason` the one sent with the request, and the entry's `reason` is `direct permission granted` |
| `permission_revoke` | `user` | `DELETE /rbac/users/{user_id}/grant/{resource}` deletes the user's direct grants of that resource, when there is at least one; `old_value` is `{"resource", "count"}`, `reason` is `direct permission revoked` |
| `role_assign` | `user` | `PUT /workspaces/{id}/members/{user_id}` changes a member's workspace role; `old_value` and `new_value` are `{"workspace_id", "workspace_role"}`, `reason` is `workspace role changed` |
| `user_login` | `user` | An SSO sign-in: the SAML ACS (`POST /auth/sso/saml/{config_id}/acs`), the dashboard's `POST /auth/sso/exchange`, or the OIDC callback when it answers with a token; `new_value` is `{"provider": "sso"}` |
| `user_create` | `user` | A user's first SSO sign-in creates their account. The actor is the new user; `reason` is `first SSO sign-in` |
| `role_assign` | `user` | An SSO sign-in changes an existing user's role from a mapped group; `old_value` and `new_value` are `{"role", "is_superuser"}` (SSO never changes the superuser flag, so it is the same in both), `reason` is `SSO groups changed` |

A request that changes nothing (a custom role already held, a custom role update that
sends what is stored, a revoke with no grant to delete, a workspace role or SSO role
already equal) writes no entry. Adding or removing a workspace member, invites, SSO
configuration and the other module routes write none.

User changes record the superuser flag. A change to a user's name, email address,
username, password, role, superuser flag or active status is saved together with its
entry: if the entry cannot be written, the change is refused with a `500` and nothing is
saved, and sending the same request again once the problem is fixed writes it once.

`ActionType` also defines `user_logout`. You can filter on it, but nothing in this
release writes it. `role_unassign`, `role_create`, `role_update`, `role_delete`,
`permission_grant` and `permission_revoke` are written only with the modules installed.

### Changes the platform makes on its own

An entry the platform makes on its own has no `user_id`, and its `user_email` is one of
these reserved values:

| `user_email` | Written by |
|--------------|------------|
| `system:experiment-scheduler` | The experiment scheduler: scheduled starts, resumes and ends, each visual editor session a scheduled start closes, and each guardrail alert and guardrail pause |
| `system:rollout-scheduler` | The rollout scheduler: each rollout stage it starts, and each rollout guardrail alert, rollback and pause |
| `system:safety-monitor` | The safety monitor: each automatic rollback |
| `system:cognito-sync` | Cognito group sync: each role or superuser flag change |
| `system:sso-sync` | SSO sign-in (full profile): each role change from a mapped group |
| `system:operator-cli` | An operator's command, `python -m backend.app.db.two_factor_reset`: each account whose two-step sign-in it resets |
| `system:visual-editor` | The visual editor's sign-in: each editor link that came back after it was used, and each editor session that closes because of it |
| `system:alert-hook` | An alert hook: each flag it rolls back and each rollout schedule it pauses on an outside monitor's alert; `reason` names the alert and the hook |
| `system:data-retention` | The deletion by age (beta): the two entries of each run that deletes |

An entry is automatic only when `user_id` is empty **and** `user_email` is one of these
values. Deleting a user also empties `user_id` on their entries, but keeps their own
`user_email`, so those entries are never automatic. A manual rollback is recorded with the
user who asked for it.

### What is never recorded

[Action Types](#action-types) is the complete list: a change not listed there writes no
entry. No entry ever holds:

- reading anything: lists, reports, the audit log itself, or exporting it;
- failed sign-ins (there is no account to attach them to) or sign-outs;
- passwords or their hashes, tokens, or any part of an API key or its hash;
- two-step sign-in secrets, codes or recovery codes, or a wrong code (a wrong
  code writes a `two_factor_refused` log line with the account's id and the
  reason, never the code);
- request bodies, IP addresses or user agents;
- the contents of descriptions, hypotheses, targeting rules, segment rules, variants, a
  flag's values, split and tags, the value a flag is required to serve, metrics, an experiment's CUPED, sequential testing and Bayesian configurations, and a
  visual experiment's pages, goals and page changes (a change to one is named under
  `changed_fields`);
- error text;
- changes made directly in the database rather than through the platform.

### When an entry can be missing

Whether a change is kept when its entry cannot be written depends on where it is made:

| Where | If the entry cannot be written |
|-------|--------------------------------|
| A feature flag created, changed (in any environment), promoted, deleted, activated, deactivated, unarchived, toggled, enabled or disabled, or a bulk toggle | Nothing is saved and the response is `500` with a request ID; a bulk toggle saves none of its flags. Resend it once the problem is fixed |
| Rollout schedule and stage changes (recorded on the flag) | Nothing is saved and the response is `500`; resend it once the problem is fixed |
| An approval request filed, approved, rejected or cancelled, or the approval setting of an environment changed | Nothing is saved and the response is `500`: a request is not filed, or stays pending (an approved one with its change not applied), and the setting is as it was. Resend it once the problem is fixed |
| Any other route (the other route actions above) | The change is kept and the response is `2xx`; there is no entry |
| A change to a user's name, email address, username, password, role, superuser flag or active status | Nothing is saved and the response is `500`; resend it once the problem is fixed |
| Two-step sign-in turned on or off, a recovery code used or renewed, or a reset by `python -m backend.app.db.two_factor_reset` | Nothing is saved: the change and its entry are kept or lost together. The reset command says `Nothing was changed.` and exits with status 2 |
| A custom role defined, changed, deleted, assigned or revoked, or a direct permission granted or revoked (full profile) | The change is kept and the response is `2xx`; there is no entry. Unlike a change to a user's built-in role, it is not refused |
| A safety rollback, manual or by the safety monitor | The rollback is kept; there is no entry |
| The experiment scheduler | The start or end is kept; there is no entry, and **it is not written later** |
| The rollout scheduler | The stage does not start and the rollout percentage does not change; the next run tries both again |
| A first Cognito or SSO sign-in | The account is created; there is no entry |
| Cognito group sync | The role change is kept and the request succeeds; there is no entry, and **it is not written later**: the next request finds the role already changed and writes nothing |
| SSO sign-in changing a role | The role change is kept and the sign-in succeeds; there is no entry, and **it is not written later**: the next sign-in finds the role already changed and writes nothing |

While feature flag changes are refused this way, a superuser can still turn a flag off
with `POST /api/v1/safety/feature-flags/{feature_flag_id}/rollback?percentage=0`, and the
rollback is kept even when its entry cannot be written.

Each entry that cannot be written while its change is kept logs one ERROR line from the
API:

```text
Failed to create audit log for <action> on <entity type> <entity id> (<exception type>)
```

The AWS deployment counts those lines: `experimentation-api-audit-write-failed-<env>` goes
into alarm on the first one in any 5 minutes and emails `ALARM_EMAIL`, once that address
has [confirmed its subscription](../self-hosting/cdk.md#required-environment-variables).
It sends one email when it goes into alarm, not one per line, and each line also counts
toward `experimentation-api-error-logs-<env>`. To find which entries are missing, search
the log group `/ecs/experimentation-backend-<env>` for `Failed to create audit log`: each
line names the action and the entity of one missing entry. Nothing writes a missing entry
later. The API also counts these failures in a Prometheus counter,
`audit_write_failures_total`, but do not rely on it there: the AWS deployment does not
collect it.

A feature flag or rollout schedule change refused because its entry cannot be written
has no missing entry: it logs no `Failed to create audit log` line and does not count
toward `experimentation-api-audit-write-failed-<env>` or `audit_write_failures_total`. The
route logs `<operation> failed (AuditWriteFailed)` at ERROR instead, such as
`Feature flag toggle failed (AuditWriteFailed)`, and a create or an update also logs
`Error creating feature flag` or `Error updating feature flag` with the cause's type. A
rollout schedule or stage route logs
`Error <verb> rollout schedule: audit entry for feature_flag_update on feature_flag <flag id> could not be written (<cause type>)`
at ERROR instead, with `rollout stage` for a stage. `AuditWriteFailed` means only that the entry could not be written with the change: the
audit tables refused it, or the database stopped the request while it waited for a row
that another change held. These lines count toward
`experimentation-api-error-logs-<env>`, which goes into alarm at 10 error lines in 5
minutes, not on each refusal.

### Keeping entries, and deleted users

Nothing deletes audit entries: they are kept until someone removes them from the
database. Deleting a user empties `user_id` on their entries and keeps `user_email`, so a
deleted user's email address stays in the log, readable by everyone who reads every entry
(see [Permissions](#permissions)).

An ended measurable global holdout's results read the newest `retention_delete_started`
entry: a holdout activated before its `cutoff` answers `deleted_by_age`. Removing those entries
lifts that refusal.

---

## Recent Entries as a Stream (SSE)

`GET /api/v1/audit-logs/stream` sends the most recent entries as Server-Sent Events: one
`data:` line per entry, newest first, then a final `{"event": "end"}`, and closes. It does
not stay open for new entries. `limit` (default 50, max 100) and `entity_type` narrow it:

```{.bash exec}
curl -s -N "localhost:8000/api/v1/audit-logs/stream?limit=2&entity_type=feature_flag" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Accept: text/event-stream"
```
<!-- expect: data: {"id": -->
<!-- expect: "action_type": "toggle_disable" -->
<!-- expect: data: {"event": "end"} -->

It prints the two `toggle_disable` entries, then the end event:

```text
data: {"id": "b0322b63-…", "timestamp": "2026-09-26T22:52:28.784985+00:00", "user_email": "admin@demo.com", "action_type": "toggle_disable", "entity_type": "feature_flag", "entity_name": "New checkout", "old_value": "ACTIVE", "new_value": "INACTIVE"}

data: {"id": "9d0a668c-…", "timestamp": "2026-09-26T22:52:28.781081+00:00", "user_email": "admin@demo.com", "action_type": "toggle_disable", "entity_type": "feature_flag", "entity_name": "Dark mode", "old_value": "ACTIVE", "new_value": "INACTIVE"}

data: {"event": "end"}
```

---

## Feature Flag Change History

### GET /api/v1/feature-flags/{flag_id}/history

The audit entries for one flag, most recent first, with `limit` (default 50, max 200) and
`offset`:

```{.bash exec}
curl -s localhost:8000/api/v1/feature-flags/$CHECKOUT_ID/history \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{flag_key, total_changes, latest: .history[0] | {action_type, old_value, new_value, user_email}}'
```
<!-- expect: "flag_key": "new-checkout" -->
<!-- expect: "total_changes": 2 -->
<!-- expect: "action_type": "toggle_disable" -->

It prints `"total_changes": 2` (the flag's creation and the bulk toggle) and the latest
entry, the bulk toggle's: `toggle_disable`, from `ACTIVE` to `INACTIVE`, by
`admin@demo.com`.

---

## Permissions

ADMIN and ANALYST (and superusers), and in the full profile anyone whose custom role or
direct grant gives `audit_log (read)`, read other users' audit entries too. Anyone else reads
only the entries they made themselves.

| Route | ADMIN, ANALYST, or `audit_log (read)` | Anyone else |
|-------|----------------|-------------------|
| `GET /audit-logs/` | Every entry; `user_id` filters by any user | Own entries only; a `user_id` naming anyone else is replaced by their own |
| `GET /audit-logs/export` | Every entry; `user_id` filters by any user | Own entries only; a `user_id` naming anyone else is replaced by their own |
| `GET /audit-logs/user/{user_id}` | Any user | Their own id only; any other id is 403 |
| `GET /audit-logs/entity/{entity_type}/{entity_id}` | Every entry | 403 |
| `GET /audit-logs/stats` | Every entry | 403 |
| `GET /audit-logs/stream` | Every entry | Own entries only |
| `GET /feature-flags/{flag_id}/history` | Every entry | Own entries only; `total_changes` counts only those |

`POST /feature-flags/bulk-toggle` changes flags, so it follows the flag rule: ADMIN and
DEVELOPER may use it, and in the full profile so may anyone whose custom role or direct grant
gives `feature_flag (update)`; anyone else may not.
