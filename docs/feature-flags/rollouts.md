# Gradual Rollouts

A gradual rollout raises a feature flag's rollout percentage over time, in controlled stages.
Instead of flipping a flag from 0% to 100% in one step, you roll out to 10%, watch for
problems, expand to 50%, confirm everything is healthy, then go to 100%.

---

## What a Rollout Schedule Is

A rollout schedule is a plan attached to a feature flag. It defines:

- a sequence of **stages**, each with a target rollout percentage;
- a **trigger type** for each stage: time-based (the scheduler starts it at its
  `start_date`, once the stages before it are complete) or manual (it starts only when you
  advance it);
- optional start and end dates for the whole schedule.

The platform's background scheduler processes active schedules every 15 minutes
(`ROLLOUT_CHECK_INTERVAL_MINUTES`) and starts a time-based stage once its `start_date` has
passed and every stage before it is complete. Once the schedule's `end_date` has passed, the
scheduler passes the schedule over: no stage starts or completes by itself, and the schedule
stays `active`.

A stage changes only the flag's rollout percentage. On a flag with a
[split](multi-way.md), the users a stage adds get a value of the split, and nobody else's value
changes. An SDK evaluating locally asks the server about such a flag, so a stage reaches a user
it has already cached once that answer expires, 300 s by default, in every release, not at the
next ruleset refresh (see
[Turning a Flag Off](kill-switch.md#local-evaluation-javascript-and-python-beta)).

---

## Environments

A rollout schedule runs in production: each stage sets the flag's production rollout percentage,
and a stage never changes the flag's staging or development settings. In Staging and Development
the flag's page shows no schedule and says
`Rollout schedules, safety monitoring and experiments run in Production only.` Promoting a flag into Production copies its status, rollout percentage,
targeting rules and split, and leaves its schedules as they are, so the next stage that starts sets the
rollout percentage again. See [Flag environments](environments.md#what-runs-in-production-only).

Where production [requires approval](environments.md#approvals-beta), a schedule cannot be
activated or resumed, a stage cannot be advanced by hand, and an active schedule and its stages
cannot be changed: each answers 403. An active schedule's time-based stages still advance on their
own, and a schedule can still be created, paused, cancelled and deleted. To start
one, follow
[Starting a schedule in a protected Production](environments.md#starting-a-schedule-in-a-protected-production).

---

## In the Dashboard

A flag's page has a **Rollout schedule** section. Users who may change the flag create and run
a schedule there: ADMIN and DEVELOPER, and in the full profile anyone whose custom role or
direct grant gives `feature_flag (update)`. Everyone else sees the schedule and its stages, and
changes nothing.

- **Create a rollout schedule** is offered when the flag has no schedule that is a draft,
  active or paused. It takes a name and the stages, in order: each has a name, a target
  percentage and how it starts, when you advance it (manual) or at a set time (time-based).
  From the second stage on, once the form has a guardrail, a stage can also start when its
  guardrails show no breach (metric-based).
- A time-based stage's start time is optional. You pick it in your browser's time zone, the
  form shows it back in UTC, and it is sent in UTC.
- Before it sends anything, the form checks the whole list of stages: each has a name, each
  target is a whole number from 0 to 100 and at most the schedule's maximum, and no target is
  below the one before it.
- A new schedule is a draft: nothing changes for users until you activate it.
- **Activate** starts a draft, **Pause** stops an active schedule and **Resume** starts it
  again, and **Cancel schedule** ends it for good. The page asks before each of these but
  Pause.
- While the schedule is a draft or paused, **Edit stages** changes, adds or removes its
  pending stages. A stage that has started cannot be changed there.
- On an active schedule, **Start stage** starts the first pending stage when it is manual and
  no stage is in progress, and **Complete stage** completes the manual stage in progress and
  starts the next one at once, unless that one is metric-based (see
  [Manual Advancement](#manual-advancement)). No other stage is offered.
- When something has changed since the page loaded (a stage started, or another schedule of
  the flag became active), the page says so; reload it to see the rollout as it is.
- A schedule has four settings of its own, in the **Schedule settings** group of the form: a
  start date, an end date, a maximum percentage and a minimum stage duration in whole hours.
  The dates are in UTC, the maximum is 100% and there is no minimum until you change them. On
  a draft or paused schedule, **Edit stages** shows them too, with **Save schedule settings**.
- The form refuses an end date that is not after the start date, a stage target above the
  maximum, and a maximum or a minimum outside its range, before it sends anything. A maximum
  below a stage's target is refused by the API too, and the page then says to lower that
  stage's target first.
- The form's **Guardrails (beta)** group sets the schedule's [guardrails](#guardrails-beta): each
  has a name, an event, a threshold, an action (**Alert only**, the default, or **Alert and roll
  back**) and the users each group needs (1000 by default), with **+ Add guardrail** up to 10.
  On create they are sent with the stages.
- **Fill a guardrail from the library** lists the
  [metric library](../guides/user-guide.md#metric-library-beta)'s conversion metrics that have
  no conversion window, and adds a guardrail with the library metric's name, event and whether
  lower is better; you set its threshold, action (**Alert only** first) and users. The
  guardrail is a copy: it keeps no link to the library metric, so a later change to that metric
  does not change it.
- On a draft or paused schedule, **Edit stages** shows them with **Save guardrails**, which
  sends every guardrail in the form and replaces all the stored ones: each starts again, not
  checked yet, and one that has acted can act again. **Edit stages** offers the metric-based
  trigger once the guardrails are saved.
- The form also refuses a metric-based first stage, a metric-based stage on a schedule with no
  guardrail, and removing the stage before a metric-based one when that would leave it first.
- The schedule lists each guardrail with its state in words and when it was last checked, and
  each metric-based stage says what it waits for.
- To move past a pending metric-based stage that stays not measured: **Pause**, **Edit
  stages**, change its trigger to manual and save the stage, **Resume**, then **Start stage**.
  A stage in progress changes its trigger through the API.

---

## Creating a Rollout Schedule via API

Run these in one terminal, in order, against the stack from the
[Quick Start](../getting-started/quick-start.md). Each step uses the shell variables set by
the ones before it.

**URLs.** The collection URL ends with a slash (`/api/v1/rollout-schedules/`). Without it
the API answers `307 Temporary Redirect`, which `curl` doesn't follow, so nothing happens
and nothing is printed.

### Step 1: Log in

Changing a flag's rollout takes a user who may change feature flags, such as one with the ADMIN
or DEVELOPER role:

```{.bash exec}
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)

curl -s localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | jq .role
```
<!-- expect: "ADMIN" -->

It prints `"ADMIN"`.

### Step 2: Create the flag

A schedule belongs to a flag. This creates one, switched on at 0%, and saves its id in
`$FLAG_ID` (see [Creating Feature Flags](create.md) for the details):

```{.bash exec}
FLAG=$(curl -s -X POST localhost:8000/api/v1/feature-flags/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"key": "new-checkout-flow", "name": "New Checkout Flow", "rollout_percentage": 0, "is_active": true}')
FLAG_ID=$(jq -r .id <<<"$FLAG")

jq '{key, status, rollout_percentage}' <<<"$FLAG"
```
<!-- expect: "status": "active" -->
<!-- expect: "rollout_percentage": 0 -->

It prints `"status": "active"` and `"rollout_percentage": 0`.

### Step 3: Create the rollout schedule

This schedule has three stages:

1. **Initial Canary**, 10%, manual: you start it when you're ready.
2. **Expanded Rollout**, 50%, time-based, with a `start_date` a week from now. It comes after
   a manual stage, so it does not start by itself (see [Trigger Types](#trigger-types)).
3. **Full Rollout**, 100%, manual: a human approval gate before everyone gets the feature.

Dates are UTC, in ISO 8601 form. The first two lines work them out from today with `jq`, so
the example always uses dates in the future. In your own schedule you can write them out
(`2027-01-08T00:00:00Z`). The command saves the schedule's id in `$SCHEDULE_ID`, and the
first stage's in `$CANARY_ID`:

```{.bash exec}
WEEK1=$(jq -nr 'now + 7*86400 | todate')
WEEK4=$(jq -nr 'now + 28*86400 | todate')

SCHEDULE=$(curl -s -X POST localhost:8000/api/v1/rollout-schedules/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  --data @- <<EOF
{
  "name": "New Checkout Flow Gradual Rollout",
  "description": "Roll out the new checkout to all users over 4 weeks",
  "feature_flag_id": "$FLAG_ID",
  "end_date": "$WEEK4",
  "max_percentage": 100,
  "min_stage_duration": 24,
  "stages": [
    {
      "name": "Initial Canary",
      "description": "First 10%: watch error rates",
      "stage_order": 1,
      "target_percentage": 10,
      "trigger_type": "manual"
    },
    {
      "name": "Expanded Rollout",
      "description": "Expand to 50%: confirm stability",
      "stage_order": 2,
      "target_percentage": 50,
      "trigger_type": "time_based",
      "start_date": "$WEEK1"
    },
    {
      "name": "Full Rollout",
      "description": "100%: manual gate for final approval",
      "stage_order": 3,
      "target_percentage": 100,
      "trigger_type": "manual"
    }
  ]
}
EOF
)
SCHEDULE_ID=$(jq -r .id <<<"$SCHEDULE")
CANARY_ID=$(jq -r '.stages[] | select(.stage_order == 1) | .id' <<<"$SCHEDULE")

jq -c '{status, stages: [.stages[] | {stage_order, target_percentage, trigger_type, status}]}' <<<"$SCHEDULE"
```
<!-- expect: "status":"draft" -->
<!-- expect: "trigger_type":"manual","status":"pending" -->

The API answers `201 Created`. A new schedule is a `draft`, and every stage is `pending`:

```json
{"status":"draft","stages":[{"stage_order":1,"target_percentage":10,"trigger_type":"manual","status":"pending"},{"stage_order":2,"target_percentage":50,"trigger_type":"time_based","status":"pending"},{"stage_order":3,"target_percentage":100,"trigger_type":"manual","status":"pending"}]}
```

The response also carries the schedule's `id`, `feature_flag_id`, `owner_id`, dates and
settings, and each stage's `id`. A schedule is refused with `422` when its target
percentages decrease in `stage_order` order (whatever order the list is in), when a target is
above `max_percentage`, when two stages have the same stage order or the orders leave a
gap, or when a stage order is above 1000. The orders need not start at 1: 5, 6, 7 is
accepted.

`min_stage_duration` is a whole number of hours from 0 to 8760, or `null` for no minimum;
any other value is refused with `422`. A schedule's `end_date` must be after its
`start_date`, or the request is refused with `422`. A date or time with no zone is read as
UTC, so `2027-01-08T00:00:00` and `2027-01-08T00:00:00Z` are the same moment, and a
schedule's `start_date` and `end_date` may mix the two forms.

### Step 4: Activate the schedule

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/rollout-schedules/$SCHEDULE_ID/activate \
  -H "Authorization: Bearer $TOKEN" | jq .status
```
<!-- expect: "active" -->

It prints `"active"`. From now until the schedule's `end_date`, the scheduler starts a
time-based stage once its `start_date` has passed and every stage before it is complete.
Activating a schedule doesn't change the flag: it is still at 0%.

A flag has one active schedule at a time: activating a schedule while another schedule of
the same flag is active answers `409`, and nothing changes. Pause or cancel the other one
first.

### Changing a schedule

`PUT /api/v1/rollout-schedules/{schedule_id}` does not take `stages`; add a stage with
`POST .../stages` and change one with `PUT .../stages/{stage_id}`. A request that contains
`stages`, with any value including `null` and `[]`, is refused with `422`, and nothing is
changed. A `PUT` that would leave the end date not after the start date, the stored one
included, is refused with `422` too, and so is a `min_stage_duration` outside 0 to 8760;
`null` clears it. `null` for `name`, `max_percentage` or `status`, and on
`PUT .../stages/{stage_id}` for a stage's `name`, `stage_order`, `target_percentage` or
`trigger_type`, is refused with `422` naming the field, and nothing is changed. A field
left out keeps its value.

---

## Rollout Stages

### Target Percentage

Each stage has a `target_percentage`: the rollout percentage the flag is set to when that
stage starts. Percentages must not decrease from one stage to the next in `stage_order`, and
none may be above the schedule's `max_percentage`. Every change is checked: a create that
breaks this answers `422`; adding a stage, changing a pending stage's target or order, or
lowering `max_percentage` answers `409`, and nothing is changed.

- Valid: 10 → 50 → 100.
- Invalid: 10 → 50 → 25.

### Trigger Types

| Trigger Type | Description |
|--------------|-------------|
| `time_based` | Before the schedule's `end_date`, the stage starts by itself once its `start_date` has passed and every stage before it is complete; with no `start_date`, on the scheduler's first pass after that. The scheduler completes it no sooner than 24 hours after it starts, or the hours its `trigger_configuration` gives as `duration`. |
| `manual` | The stage starts only when you advance it. |
| `metric_based` | The stage starts, or completes, at a scheduler check where every guardrail of its schedule shows no breach (see [Metric-based stages](#metric-based-stages)). |

`trigger_configuration.duration` is a number of hours from 0 to 8760; if it is missing the
default is 24. Any other value, a string, `null` or a boolean included, is refused with
`422`, on create, on adding a stage and on changing one. The rest of `trigger_configuration`
is not checked.

The scheduler never completes a manual stage, so **a time-based stage after a manual stage
never starts by itself**. Advance the manual stage a second time to move on (see
[Manual Advancement](#manual-advancement)).

### Stage Lifecycle

```text
pending → in_progress → completed
```

When a stage starts, it becomes `in_progress` and the flag's rollout percentage is set to
the stage's target. When the scheduler starts the next stage, the previous one becomes
`completed`.

A stage that has completed or failed cannot be changed. A stage in progress keeps its target
and its place in the order: a `PUT` that changes `target_percentage` or `stage_order` answers
`409`. Its trigger, start date, name and description can still be changed, and editing it
does not restart its clock (see [Time-Based Triggers](#time-based-triggers)). A new stage, or
a pending stage you move, goes after every stage that has started; placing it at or before
one answers `409`.

---

## Time-Based Triggers

For `time_based` stages, set a `start_date` in UTC, in ISO 8601 form:

```json
{
  "trigger_type": "time_based",
  "start_date": "2027-01-08T00:00:00Z"
}
```

The scheduler checks every 15 minutes, so a stage set for 09:00 UTC may not start until
09:15. Plan your schedule with this buffer in mind.

A `start_date` with a zone, `Z` or an offset such as `-08:00`, is stored as that moment in
UTC; one with no zone is taken as UTC. So `2027-01-08T00:00:00Z`, `2027-01-07T16:00:00-08:00`
and `2027-01-08T00:00:00` are the same moment. Responses give stage dates in UTC with no zone
(`2027-01-08T00:00:00`).

A stage's response carries `started_at`: the time the stage actually started, in UTC, or
`null` until it starts (and for a stage that finished before the field existed, or that the
previous release started during the upgrade to the release that added it, which keeps `null`
while it runs and after). It is read-only; a request that sends it is ignored. A time-based stage completes once
`trigger_configuration.duration` hours (24 if absent) have passed since `started_at`, and the
schedule's `min_stage_duration` is measured from it too. `start_date` is different: it is the
earliest a time-based stage may start. Editing a stage in progress does not change
`started_at`; changing its `duration` moves its completion time.

Pausing a schedule does not stop a stage's clock: a time-based stage whose duration passed
while the schedule was paused completes on the scheduler's first pass after you resume it.

---

## Guardrails (beta)

A schedule's `guardrails` are harm thresholds on conversion metrics, set on create or on a
`PUT`, through the API or the flag page's schedule form ([In the Dashboard](#in-the-dashboard)).
While the schedule is active, the
rollout scheduler checks them on each run, every 15 minutes by default. Each check compares the
users the percentage rollout served the flag to with the users it did not serve it to, from the
start of the stage in progress, or of the last completed stage when none is in progress.

```json
{"guardrails": [{"name": "Checkout", "event_name": "purchase", "max_harm_percent": 2, "action": "roll_back"}]}
```

| Field | Value |
|---|---|
| `name` | Required, 1 to 100 characters with no control character or `<`, `>`, `&`, and each guardrail of a schedule has its own. |
| `event_name` | Required, 1 to 100 characters: the event a user converts with. |
| `metric_type` | `conversion`, the default and the only type for now. |
| `lower_is_better` | `false` by default; `true` makes a higher rate with the flag on the harm. |
| `max_harm_percent` | Required: how much worse with the flag on than off the rate may be, as a percentage of the off group's rate, from 0 to 100. |
| `action` | `alert`, the default, or `roll_back`. |
| `min_users` | The users each group needs before the guardrail is measured, from 100 to 1,000,000; 1000 by default. |

A schedule takes at most 10. A `PUT` that sends `guardrails` replaces all of them, each not
checked yet; a `PUT` that leaves them out keeps them, and `null` answers `422`. Only a draft or
paused schedule takes them; an active one answers `400`. A guardrail read with `GET` can be sent
back as it is.

A rollout guardrail's rollback is separate from the error-rate rule of
[safety monitoring](safety.md#which-errors-count): it counts the evaluations and events of every
production key, browser and mobile keys included. A guardrail does not replace the error-rate
check.

A user is compared when the server evaluated the flag for them in the window and the percentage
rollout decided the answer: they are in the flag's on group if any of those answers was on, and
in its off group otherwise. Users a targeting rule matched are not compared. A user converted
when an event named `event_name` was received after their first evaluation in the window. Each
stage's users are compared from that stage's start.

Each check writes the guardrail's `state`, `reason`, `checked_at`, `measured_stage_id` and
`reading`, with the states and reasons of an experiment's guardrail
([Guardrails](../guides/user-guide.md#guardrails-beta)) and one more reason,
`evaluated_locally`: the flag is evaluated in your app, by local evaluation or a relay, whose
counts name no user, so the groups cannot be compared. A breach, and each new reason the
guardrail is not measured, writes a `guardrail_breached` or `guardrail_not_measured` audit entry
on the flag and sends one alert ([Alerting](../api/alerting.md#rollout-guardrail-alerts-beta)).

With `roll_back`, the first breach acts once, and `action_result` says what it did:

- `rolled_back`: automatic rollbacks are on, so the flag is rolled back to its safety
  configuration's `rollback_percentage` (0, which turns it off, by default), as a
  [safety rollback](safety.md#what-a-rollback-changes) does, with trigger type `guardrail`, and
  the schedule is paused.
- `nothing_to_roll_back`: the flag is already at or below that percentage; the schedule is
  paused.
- `automatic_rollbacks_off`: automatic rollbacks are off; the schedule is paused and the flag is
  kept.
- `failed`: the rollback failed and nothing changed; it is tried again at the next check.

Resuming the schedule does not make a guardrail that has acted act again; each guardrail that has
not acted is checked afresh and may act once. To have one act again, pause the schedule and send
its `guardrails` again.

How often a harm is caught was measured: in 2,000 generated rollouts at a 10% stage of 200,000
users, checked every 15 minutes for 14 days, a 5% conversion rate falling to 4.5% with the flag
on was caught in 1,291, with `max_harm_percent` 0. With no difference, 24 of the 2,000 were
breached in each direction. With several guardrails, the chance that one of them breaches with no
harm is higher.

### Metric-based stages

A `metric_based` stage starts, or completes, at a check where every guardrail of its schedule was
measured on the stage that ran last and shows no breach. A guardrail not measured, for any
reason, holds it, and so does one that the check did not reach. A metric-based stage moves only
to the schedule's own next stage. A schedule with a metric-based stage needs at least one
guardrail, and its first stage cannot be metric-based: a create, a `PUT` that sends
`guardrails: []`, a stage added or changed, and an activation that would break either answer
`422` ([the messages](../api/endpoints.md#a-rollout-schedules-guardrails-beta)). To move past a
stage that stays not measured, change its trigger to `manual`, then advance it.

---

## Manual Advancement

Advance a manual stage to start it. This starts the canary:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/rollout-schedules/stages/$CANARY_ID/advance \
  -H "Authorization: Bearer $TOKEN" | jq '{name, status}'

curl -s localhost:8000/api/v1/feature-flags/$FLAG_ID \
  -H "Authorization: Bearer $TOKEN" | jq .rollout_percentage
```
<!-- expect: "status": "in_progress" -->
<!-- expect: 10 -->

The stage is `in_progress`, and the flag is now at `10`%.

Advancing a manual stage that is in progress completes it and starts the next stage at once,
whatever that stage's `start_date`. A metric-based next stage is not started: it stays pending
until its schedule's guardrails show no breach, and the flag stays at the completed stage's
percentage. The advance takes effect at once, and the schedule must be active. Only a manual
stage can be advanced; advancing any other answers `400`. To advance a metric-based stage by
hand, change its trigger to `manual` first. Stages start in `stage_order`, one at a time:
advancing a pending stage while
another stage is in progress, or before every earlier stage has completed, answers `409`, and
nothing changes. A manual advance is not held back by `min_stage_duration`.
`min_stage_duration` (in hours) applies only to the stages the scheduler starts.

Manual stages are recommended for the final rollout to 100%: they serve as a human approval
gate before full deployment.

---

## Pausing a Schedule

If you observe problems during a rollout, pause the schedule to stop the automatic stages:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/rollout-schedules/$SCHEDULE_ID/pause \
  -H "Authorization: Bearer $TOKEN" | jq .status
```
<!-- expect: "paused" -->

It prints `"paused"`. Pausing does not change the flag's current rollout percentage; it only
stops future stage transitions. A [safety rollback](safety.md#what-a-rollback-changes) pauses
the flag's active schedule the same way, and so does a [guardrail](#guardrails-beta); it stays
paused until you resume it. When you have investigated and resolved the issue, resume the
schedule by activating it again:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/rollout-schedules/$SCHEDULE_ID/activate \
  -H "Authorization: Bearer $TOKEN" | jq .status
```
<!-- expect: "active" -->

It prints `"active"`. Resuming answers `409` while another schedule of the flag is active.

---

## Monitoring Progress

### View Schedule Status

```{.bash exec}
curl -s localhost:8000/api/v1/rollout-schedules/$SCHEDULE_ID \
  -H "Authorization: Bearer $TOKEN" \
  | jq -c '{status, stages: [.stages[] | {name, target_percentage, status}]}'
```
<!-- expect: "name":"Initial Canary","target_percentage":10,"status":"in_progress" -->

```json
{"status":"active","stages":[{"name":"Initial Canary","target_percentage":10,"status":"in_progress"},{"name":"Expanded Rollout","target_percentage":50,"status":"pending"},{"name":"Full Rollout","target_percentage":100,"status":"pending"}]}
```

In the dashboard, the flag's page shows the schedule under **Rollout schedule**: its
status, its name, and each stage with its trigger, target percentage and status. The
**Rollout percentage** below it is the flag's percentage now.

To list every schedule for a flag, filter the collection by `feature_flag_id`:

```{.bash exec}
curl -s "localhost:8000/api/v1/rollout-schedules/?feature_flag_id=$FLAG_ID" \
  -H "Authorization: Bearer $TOKEN" | jq .total
```
<!-- expect: 1 -->

It prints `1`. The response is `{"items": [...], "total", "skip", "limit"}`.

---

## Cancelling a Schedule

To stop a rollout entirely:

```{.bash exec}
curl -s -X POST localhost:8000/api/v1/rollout-schedules/$SCHEDULE_ID/cancel \
  -H "Authorization: Bearer $TOKEN" | jq .status
```
<!-- expect: "cancelled" -->

It prints `"cancelled"`. The flag's current rollout percentage is not changed. To roll back,
change the flag itself (see [Creating Feature Flags](create.md)), or use a
[safety rollback](safety.md#manual-rollback): a rollback to 0% turns the flag off and pauses
its schedule. For a string, number or json flag, every user then gets its off value. A rollback
to 1–100% lowers only the global rollout percentage and pauses the schedule too: a user it takes
away gets the off value, and a user the flag stays on for keeps the value they had, a split's
included.

---

## Common Gotchas

- Rollout percentages must not decrease across stages.
- You cannot delete stages from an active schedule: cancel the schedule first.
- Stage orders must be sequential (1, 2, 3, with no gaps), and no higher than 1000.
- Time-based `start_date` values are in UTC. The dashboard's picker takes your time zone and
  sends UTC.
- Manual stages must be advanced explicitly: they never start by themselves, even after the
  schedule's `end_date`.
- A flag has one active schedule at a time; activating or resuming a second answers `409`.
- A stage that has completed or failed cannot be changed, and one in progress keeps its
  target and order.
- A manual advance takes effect at once, whatever `min_stage_duration` says, but only for the
  next stage in `stage_order`.
