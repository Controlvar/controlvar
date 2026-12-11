# Slack & Email Alerting

The platform sends a Slack message for each event in the table below. Email is sent only by the test route described on this page.

Notification failure is always non-fatal — if a Slack message or email cannot be sent, the platform operation that triggered it continues normally and the failure is logged.

---

## Supported Channels

| Channel | Provider | Configuration |
|---------|----------|--------------|
| Slack | Slack Block Kit via `slack_sdk` | `SLACK_BOT_TOKEN`, `SLACK_DEFAULT_CHANNEL` |
| Email | SendGrid (preferred) or SMTP fallback | `SENDGRID_API_KEY` or SMTP settings |

---

## Event Types

| Event | Slack | Email | Description |
|-------|-------|-------|-------------|
| Safety rollback | ✅ | ❌ | Feature flag auto-rolled back due to error rate or latency threshold |
| Scheduled experiment change | ✅ | ❌ | The scheduler started, resumed or completed an experiment; the start, pause and complete routes send nothing |
| Rollout stage advance | ✅ | ❌ | Rollout schedule progressed to next stage |
| Metric guardrail (beta) | ✅ | ❌ | A metric's guardrail was breached, or could not be measured; see below |
| Rollout guardrail (beta) | ✅ | ❌ | A rollout schedule's guardrail was breached, could not be measured, or acted; see below |

### Metric guardrail alerts (beta)

Each time the experiment scheduler finds a metric's guardrail breached, or not measured for a new
reason, it sends one Slack message and, with `NOTIFICATION_WEBHOOK_URL` set, one webhook event:
`guardrail_breached` or `guardrail_not_measured`. A guardrail that pauses its experiment says so
in the same event, with `action_result` `paused`; there is no event of its own. The event's
`metadata` is `experiment_id`, `experiment_name`, `metric_name`, `guardrail_id`, `state`,
`reason`, `action`, `action_result` and `reading`, and its `message` is the Slack message. A send
that fails is not sent again. These messages carry the metric's numbers, such as each group's
users and mean, to the channel and the address you configured. See
[Guardrails](../guides/user-guide.md#guardrails-beta).

### Rollout guardrail alerts (beta)

A rollout schedule's guardrail alerts the same way, from the rollout scheduler: one Slack message
and one `guardrail_breached` or `guardrail_not_measured` event each time it is found breached, or
not measured for a new reason, and one when it acts. The event's `metadata` is
`feature_flag_id`, `feature_flag_key`, `rollout_schedule_id`, `rollout_schedule_name`,
`guardrail_id`, `guardrail_name`, `event_name`, `state`, `reason`, `action`, `action_result` and
`reading`. When it rolls the flag back, a `safety_rollback` event follows with the safety
monitor's metadata keys, `metric`, `value`, `threshold` and `error_rate` null, and
`source: "guardrail"`, `guardrail_id` and `guardrail_name`; there is no second Slack message.
These messages carry each group's users and conversion rate. See
[Guardrails](../feature-flags/rollouts.md#guardrails-beta).

---

## Configuration

These are settings of the API process: put them in its environment (on the Quick Start
stack, the `api` service's `environment:` in `docker-compose.yml`), then restart it.
Both channels are off until you turn them on.

| Setting | What it does |
|---------|--------------|
| `SLACK_ENABLED` | `true` turns Slack messages on; the default is `false`. |
| `SLACK_BOT_TOKEN` | The bot token messages are sent with. |
| `SLACK_DEFAULT_CHANNEL` | The channel every event's message goes to (default `#platform-alerts`). |
| `EMAIL_ENABLED` | `true` turns email on; the default is `false`. |
| `SENDGRID_API_KEY` | Email goes through SendGrid with this key; when it is empty, through SMTP. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` | The SMTP server (port 587 by default). |
| `SMTP_CA_FILE` | The path, inside the API container, of a PEM certificate file used instead of the operating-system certificate store for SMTP. Empty by default. |
| `EMAIL_FROM_ADDRESS`, `EMAIL_FROM_NAME` | The sender of every email. |
| `NOTIFICATION_ADMIN_EMAILS` | A JSON array of addresses. No notification is sent to them. |

`NOTIFICATION_ADMIN_EMAILS` is a JSON array. A plain comma-separated list stops the API
from starting, with `error parsing value for field "NOTIFICATION_ADMIN_EMAILS"`.

---

## Email through SMTP

When both `SMTP_USERNAME` and `SMTP_PASSWORD` are set, the API requires STARTTLS and
checks the server's certificate before signing in. The certificate must be valid for
`SMTP_HOST` and trusted by the operating-system certificate store in the API image,
or by `SMTP_CA_FILE` when set. TLS 1.2 or later is required.

Setting `SMTP_CA_FILE` also requires verified STARTTLS without a login. With neither
complete credentials nor a CA file, the existing session behavior is unchanged:
no STARTTLS or login is attempted. A username or password alone does not enable login.
Whitespace-only `SMTP_CA_FILE` values count as blank. No setting turns verification
off when credentials or a CA file require it.

For a private certificate authority or an explicitly trusted self-signed certificate,
set `SMTP_CA_FILE` to a PEM file readable by the API's runtime user (uid 1001).
It replaces the default SMTP trust store; include both sets of certificates in the
file if both are needed. A mounted trust file can change independently of an API release.
File checks happen when sending. A missing, unreadable or unusable file prevents
the connection; the send returns false and the API logs an error naming `SMTP_CA_FILE`.

For Compose, add the file mount and setting to the API service in your deployment
configuration, then recreate that service:

```yaml
services:
  api:
    environment:
      SMTP_CA_FILE: /etc/smtp/relay-ca.pem
    volumes:
      - ./relay-ca.pem:/etc/smtp/relay-ca.pem:ro
```

For Helm, use a derived API image containing the readable PEM file and set
`SMTP_CA_FILE` through the chart's existing environment settings. The chart has no
dedicated CA-file volume setting. Port 465 with implicit TLS is not supported.

Test with an administrator or developer token and an explicit recipient:

```{.bash skip reason="server: needs an operator-configured SMTP relay and recipient"}
curl -s -X POST localhost:8000/api/v1/notifications/test \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"channel":"email","recipient":"operator@example.com"}'
```

Read the response's `success` field: HTTP 200 alone does not confirm delivery.
If it is false, check the API log, the STARTTLS port (usually 587), certificate
identity and trust, and the container-local file path and permissions. A failure
after the server accepts the message can leave delivery uncertain; check the relay
before retrying.

## Notification Preferences API

Each user can store which events they want to be notified about, a Slack channel of their
own and another email address. The preferences are stored and returned; sending does not
read them, so every event's Slack message goes to `SLACK_DEFAULT_CHANNEL`. Only the test
notification below can name another channel.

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

### GET /api/v1/notifications/preferences

Returns the current user's preferences, creating the defaults the first time:

```{.bash exec}
curl -s localhost:8000/api/v1/notifications/preferences \
  -H "Authorization: Bearer $TOKEN" | jq '{notify_experiment_started, notify_rollout_advanced, slack_channel}'
```
<!-- expect: "notify_experiment_started": true -->
<!-- expect: "notify_rollout_advanced": false -->
<!-- expect: "slack_channel": null -->

It prints the defaults: notified when an experiment starts, not when a rollout advances,
and no channel of your own. The full response:

```json
{
  "notify_experiment_started": true,
  "notify_experiment_completed": true,
  "notify_safety_rollback": true,
  "notify_rollout_advanced": false,
  "slack_channel": null,
  "email_override": null,
  "id": "e99a2406-2fb5-455d-8082-47024f676fee",
  "user_id": "2658dd18-4167-4803-9aff-a3ffb1f603ce",
  "created_at": "2026-09-26T22:51:27.531187",
  "updated_at": "2026-09-26T22:51:27.531187"
}
```

---

### PUT /api/v1/notifications/preferences

Changes the fields you send and leaves the others as they are. This turns on rollout
notifications and sends your Slack alerts to `#my-team-alerts`:

```{.bash exec}
curl -s -X PUT localhost:8000/api/v1/notifications/preferences \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"notify_rollout_advanced": true, "slack_channel": "#my-team-alerts"}' \
  | jq '{notify_rollout_advanced, slack_channel}'
```
<!-- expect: "notify_rollout_advanced": true -->
<!-- expect: "slack_channel": "#my-team-alerts" -->

It prints the two changed values. The fields are `notify_experiment_started`,
`notify_experiment_completed`, `notify_safety_rollback`, `notify_rollout_advanced`,
`slack_channel` and `email_override`; any other field is ignored.

---

### GET /api/v1/notifications/admin/preferences

Lists every user's preferences. Requires the ADMIN role.

In the dashboard, Admin → Notifications shows them under **Everyone's settings**, and the delivery log, to an ADMIN who is also a superuser. Anyone else who opens that page reads that both need the ADMIN role.

---

### GET /api/v1/notifications/delivery-log

Lists the notification delivery log, most recent first. Requires the ADMIN role. No notification is written to it, so it is empty.

**Query Parameters**

| Parameter | Type | Description |
|-----------|------|-------------|
| `page` | int | Page number (default: 1) |
| `limit` | int | Results per page (default: 20, max: 100) |
| `event_type` | string | Filter by event type |
| `status` | string | Filter by delivery status: `sent`, `failed`, `skipped` |

```{.bash exec}
curl -s "localhost:8000/api/v1/notifications/delivery-log?status=failed" \
  -H "Authorization: Bearer $TOKEN" | jq '{total, page, limit}'
```
<!-- expect: "total": 0 -->

It prints `"total": 0`.

---

### POST /api/v1/notifications/test

Sends a test notification, to check a channel's settings. Requires the DEVELOPER or
ADMIN role. `channel` is `slack`, `email` or `webhook`; `recipient` is optional (a Slack
channel or an email address) and `message` defaults to "Test notification from
Controlvar":

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/notifications/test \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"channel": "slack"}' | jq .success
```
<!-- expect: false -->

On the Quick Start stack it prints `false`, because Slack is not configured there.

---

## Permissions

| Action | Minimum Role |
|--------|-------------|
| View own preferences | Any authenticated user |
| Update own preferences | Any authenticated user |
| Send test notification | DEVELOPER |
| View all preferences / delivery log | ADMIN |

---

## Troubleshooting

**Slack messages not arriving**
1. Confirm that `SLACK_ENABLED` is `true` in the API's environment
2. Ensure the bot is invited to `SLACK_DEFAULT_CHANNEL` (`/invite @your-bot`)

**Emails not arriving**
1. Confirm that `EMAIL_ENABLED` is `true`
2. Check the spam folder, and add the `EMAIL_FROM_ADDRESS` domain to the allowlist
