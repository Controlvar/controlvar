# Live Results over WebSocket

## Overview

EP-058 adds a WebSocket endpoint that streams experiment result snapshots to
connected clients.

## Backend

### WebSocket Endpoint

```text
ws://localhost:8000/api/v1/ws/experiments/{experiment_id}/results
```

On connect the server sends an initial snapshot. Then it sends a fresh one every 30
seconds (`RESULTS_STREAM_INTERVAL_SECONDS`, read when the API starts), whatever the client
sends in between. The socket needs an
access token; see [Authentication](#authentication) below for the three ways to send it.

Run the commands on this page in one terminal, in order, against the stack from the
[Quick Start](getting-started/quick-start.md). Each uses the shell variables set by the
ones before it. Log in first:

```{.bash exec}
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)

curl -s localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | jq .role
```
<!-- expect: "ADMIN" -->

It prints `"ADMIN"`. This saves the id of the demo data's `checkout_button_color`
experiment in `$EXP_ID`:

```{.bash exec}
EXP_ID=$(curl -s localhost:8000/api/v1/experiments/ \
  -H "Authorization: Bearer $TOKEN" \
  | jq -r '.items[] | select(.key == "checkout_button_color") | .id')

echo "$EXP_ID" | wc -c
```
<!-- expect: 37 -->

It prints `37`, the length of an id and its newline.

`curl` alone can show
the first snapshot: it sends the upgrade request with the token as the subprotocol, then
prints what arrives until `--max-time` stops it three seconds later. That stop is exit
code 28, which the block accepts. The frame header that `curl` prints with the snapshot is
binary, so `grep` reads the output as bytes (`LC_ALL=C grep -a`) and picks out the event,
status and variant keys:

```{.bash exec}
{ curl -s -N --http1.1 --max-time 3 \
    -H 'Connection: Upgrade' \
    -H 'Upgrade: websocket' \
    -H 'Sec-WebSocket-Version: 13' \
    -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
    -H "Sec-WebSocket-Protocol: experimently.bearer, $TOKEN" \
    localhost:8000/api/v1/ws/experiments/$EXP_ID/results || [ $? -eq 28 ]; } \
  | LC_ALL=C grep -aoE '"(event|status|key)": "[a-z_]*"'
```
<!-- expect: "event": "results_update" -->
<!-- expect: "status": "active" -->
<!-- expect: "key": "blue_button" -->
<!-- expect: "key": "green_button" -->

It prints `"event": "results_update"`, the experiment's `"status": "active"`, and its two
variants, `blue_button` and `green_button`. The whole snapshot has the shape below.

### Client Message Protocol

| Client sends                  | Server responds                |
|-------------------------------|--------------------------------|
| `{"action": "ping"}`          | `{"event": "pong"}`            |
| `{"action": "refresh"}`       | Fresh snapshot (same shape)    |
| Any unknown action            | Ignored (no crash)             |

### Snapshot Schema

```json
{
  "event": "results_update",
  "experiment_id": "uuid-string",
  "timestamp": "2026-03-07T12:00:00+00:00",
  "status": "active",
  "metric_name": "Purchase",
  "analysis": "proportion",
  "winsorization": null,
  "variants": [
    {
      "key": "control",
      "name": "Control",
      "participant_count": 500,
      "conversion_count": 50,
      "conversion_rate": 0.10,
      "relative_lift": 0.0,
      "p_value": null,
      "is_control": true
    },
    {
      "key": "variant_b",
      "name": "Variant B",
      "participant_count": 500,
      "conversion_count": 72,
      "conversion_rate": 0.144,
      "relative_lift": 0.44,
      "p_value": 0.033531,
      "is_control": false
    }
  ],
  "total_participants": 1000,
  "days_running": 7,
  "is_significant": true
}
```

`metric_name` is the metric the snapshot reads: the experiment's primary metric, else its
first. `analysis` says how the variants are compared.

For a conversion metric (`analysis` `proportion`), `p_value` is an unadjusted, two-sided
pooled two-proportion z-test of the variant against the control, computed from each arm's
own participants and conversions (the arms need not be the same size). It is `null` for the
control, and for a variant whose test is undefined (a control with no participants, fewer
than 5 variant participants, or a pooled rate of 0 or 1: no conversions in the two arms
together, or every participant converted).

For a revenue, count, duration or custom metric (`analysis` `mean`), each variant also
carries `mean`, its mean per assigned user of the metric's values, a user with none counting
0, from the values the results read (the conversion window included). `relative_lift` is the
difference of the means over the absolute value of the control's mean (0.0 when the control's
mean is 0), and `p_value` is Welch's t-test of the variant's values against the control's,
unadjusted. It is
`null` for the control, and when either arm has fewer than 2 users or no value differs.
`conversion_count` and `conversion_rate` stay the users who sent the metric's event.
`is_significant` is a variant's `p_value` below 0.05, whichever the test.

`winsorization` is how each user's total of such a metric was capped when the experiment
stores `variance_reduction_config.method` `winsorization`, at the cap of the snapshot's own
users (see [Winsorization](api/cuped.md#winsorization)); it is `null` for a conversion metric
and under any other method.

### HTTP Companion Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/v1/ws/experiments/{id}/results/subscribers` | Active subscriber count |
| `GET` | `/api/v1/ws/active-experiments` | All experiments with active subscribers |

Both are informational and need no token. With the `curl` connection above closed,
nobody is subscribed:

```{.bash exec}
curl -s localhost:8000/api/v1/ws/experiments/$EXP_ID/results/subscribers | jq .subscriber_count
curl -s localhost:8000/api/v1/ws/active-experiments
```
<!-- expect: 0 -->
<!-- expect: {"active_experiments":[]} -->

It prints `0`, then `{"active_experiments":[]}`.

## Results Dashboard Integration

In the dashboard, the **⚡ Live** tab of an experiment's results page shows this stream.

## Authentication

The stream requires the same credentials as the HTTP API. The token is validated
before the socket is registered; a missing or invalid token is answered with an
accepted-then-closed socket, close code **4401**, so browser clients can tell
"unauthorized" from a network failure and must not reconnect with the same token.

A caller who may not view the experiment is answered the same way, with close code
**4403**. Reconnecting cannot help, so the dashboard stops retrying and reports that the
server refused the stream (code 4403).

Ways to present the token, in order of preference:

1. **Subprotocol** (what the dashboard uses):
   `new WebSocket(url, ['experimently.bearer', token])`. The server echoes
   `experimently.bearer` as the accepted subprotocol. This keeps the token out of
   URLs and therefore out of access logs.
2. **`Authorization: Bearer <token>` header** for non-browser clients.
3. **`?token=<token>` query parameter**, supported for compatibility only. URLs are
   written to proxy access logs, so prefer 1 or 2.

`frontend/src/hooks/useExperimentStream.ts` stops reconnecting and reports
`status: 'unauthorized'` on close code 4401.

The HTTP companion endpoints (subscriber counts, active experiments) are read-only
and informational.
