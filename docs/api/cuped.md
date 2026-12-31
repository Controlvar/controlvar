# CUPED Variance Reduction

CUPED (Controlled-experiment Using Pre-Experiment Data) narrows the interval around a
treatment effect by adjusting for what each user did before the experiment. How much it
narrows depends on how well that history predicts the outcome. The endpoint is
`GET /api/v1/results/{experiment_id}/cuped`. CUPED is **beta**: the endpoint is marked
`x-stability: beta`, so its request and response may still change. In the dashboard, the results page of an
experiment whose method is `cuped` or `cuped_plus` has a **CUPED (beta)** tab with these
numbers; its other tabs and `GET /results/{id}` show the unadjusted ones. The method is set
in the dashboard when the experiment is created, or on its page while it is a draft: see
[Choosing the method](#choosing-the-method).

Reference: Deng, Xu, Kohavi & Walker — *Improving the sensitivity of online controlled experiments by utilizing pre-experiment data* (WSDM 2013).

---

## How It Works

For each conversion metric, the outcome `Y` of a user is 1 if they converted after
assignment (counted exactly as `GET /results/{id}` counts them, so within the metric's
conversion window when it has one) and 0 otherwise. The
covariate `X` is 1 if the same user sent the metric's event in the `covariate_lookback_days`
before their assignment, and 0 if they did not. A user with no history stays in the
analysis with `X = 0`.

For a revenue, count, duration or custom metric, `Y` is the user's value as
`GET /results/{id}` reads it: the total of their events' values, or for a count metric their
number of events, within the conversion window when the metric has one, and 0 for a user
with none. `X` is read by the type of the metric whose event is the history: for a count
metric the number of the user's history events, for a revenue, duration or custom metric the
total of their values, for a conversion metric 1 or 0. A conversion metric's `X` is always 1
or 0, whatever the type of the metric whose event is the history. Each row's `analysis` says
which: `proportion` or `mean`.

Each arm's adjusted mean (for a conversion metric, its adjusted conversion rate) is:

```text
Y_adjusted = mean(Y) - θ × (mean(X) - overall mean(X))
```

Where:
- `θ` is the slope of `Y` on `X`, pooled within arms over every arm of the experiment: the
  `x` coefficient of the regression `Y ~ arm + X`
- with an [activation event](endpoints.md#an-activation-event-beta) (beta), the users are the activated ones and `Y` counts from their activation; `X` still reads history before the assignment
- `overall mean(X)` is the mean of `X` over all assigned users (for a conversion metric, the
  share with history), so the adjusted means stay on the outcome's scale

The adjusted effect is the treatment's adjusted mean minus the control's. Its variance is
each arm's residual variance over its size, so the more of the outcome the history
explains, the narrower the interval. Each residual variance is a sample variance, divided
by the arm's users minus 1.

What counts as history, per user:

- the event is the metric's own `event_name` (or that of `covariate_metric_id`, below),
  matched the way results match conversions: an experiment-view row never counts;
- it happened in `[assigned_at − covariate_lookback_days, assigned_at)`: an event at the
  moment of assignment is not history, and the metric's conversion window does not apply to
  history;
- it can carry any experiment key, any flag key, or none. For a conversion metric's `X` one
  event is enough; a user with three copies of the same purchase still has `X = 1`. A count
  or value `X` counts each stored event: a purchase stored once per key it was sent with
  counts that many times;
- **History counts only if the server received it before the user was assigned. Send
  history before you start the experiment. History the server receives after a user was
  assigned is ignored for that user.**

---

## Sending pre-experiment history

Send each user's past events to `POST /api/v1/tracking/track`, or 100 at a time to
`POST /api/v1/tracking/batch`, **without** an `experiment_key` or a `feature_flag_key`. Such
an event is stored as history: it counts in no experiment's results, only as CUPED history.
For each event:

- `user_id` is exactly the id the user will be assigned with (it is case-sensitive);
- `event_type` is the metric's `event_name`, for example `checkout_completed`;
- `timestamp` is when the event happened, in ISO 8601 (no offset means UTC). Without it the
  event is dated when it is received.

Send events from at least `covariate_lookback_days` before the planned start; anything older
is never read.

Events during the experiment still need the experiment's key, as they always have: an event
without one counts in no experiment's results.

The SDKs' `track()` without a key sends one event for each experiment and flag that SDK
answered for the user (in the last 24 hours for the JavaScript, Python and React SDKs, while
the answer is cached for the others), and those tagged events count as history for a later
experiment. **With nothing to attribute it to, the JavaScript, Python and React SDKs send the
event once with no key**, which stores it as history; the other SDKs send nothing then, which
is usual before a user's first assignment. Each result's `covariate_coverage_pct` shows how
many users had history.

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

It prints `"ADMIN"`. The examples use the demo data's `checkout_button_color` experiment,
whose primary metric counts `checkout_completed` events. The demo data already gives about
one user in ten a `checkout_completed` before their assignment. Sending an event takes an
API key, which this saves in `$KEY`, with the experiment's id in `$EXP_ID`; then it sends one
history event with no key:

```{.bash exec}
KEY=$(curl -s -X POST localhost:8000/api/v1/api-keys \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name": "CUPED history"}' | jq -r .key)
EXP_ID=$(curl -s localhost:8000/api/v1/experiments/ \
  -H "Authorization: Bearer $TOKEN" \
  | jq -r '.items[] | select(.key == "checkout_button_color") | .id')

curl -s -X POST localhost:8000/api/v1/tracking/track \
  -H "X-API-Key: $KEY" \
  -H 'content-type: application/json' \
  -d '{"event_type": "checkout_completed", "user_id": "returning-shopper-1", "timestamp": "2026-09-01T09:30:00Z"}' \
  | jq '{event_name, experiment_id}'
```
<!-- expect: "experiment_id": null -->

It prints `"experiment_id": null`: the event is stored as history, tagged with no
experiment.

---

## Choosing the method

The method is part of the experiment, in its `variance_reduction_config`, set when you
create it (`POST /api/v1/experiments/`) or while it is a draft
(`PUT /api/v1/experiments/{id}`); once it has left draft it cannot be changed (see
[Permissions](#permissions)):

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `method` | string | `none` | `none`, `cuped`, `cuped_plus` or `winsorization` |
| `covariate_metric_id` | string | `null` | The id of one of the experiment's metrics whose `event_name` is the history to read. By default each metric's own `event_name` |
| `covariate_lookback_days` | int | `7` | Days of history before each user's assignment, 1–90 |
| `winsorization_percentile` | float | `99.0` | With `method` `winsorization`, the percentile (50–100) of every assigned user's total that each user's total of a revenue, count, duration or custom metric is capped at. Read only then |

- `none` applies no adjustment: `theta` is `0` and the numbers are the unadjusted ones.
- `cuped` adjusts as described above.
- `cuped_plus` is currently computed as `cuped`: the response's top-level `method` says
  `cuped_plus`, and each row's `method` says `cuped`.
- `winsorization` caps each user's total of a revenue, count, duration or custom metric in
  every results view: see [Winsorization](#winsorization). This view compares such a metric
  on the capped totals without adjusting (`theta` is `0`), and lists a conversion metric
  with `unavailable_reason: "winsorization_needs_mean_metric"`.

In the dashboard, the new-experiment form has **Variance reduction (beta)** after its analysis
settings: **None**, **CUPED (beta)** with its **History before assignment (days)**, or
**Winsorization** with its **Cap at percentile**. A draft's page has a **CUPED and
winsorization** section that sets the same, and for CUPED its **History**: each metric's own
events, or one of the experiment's metrics. The section's form is offered to whoever may
change the experiment; everyone else reads the setting there. History is chosen on a draft's
page only, because a new experiment's metrics have no ids yet. Neither place offers
`cuped_plus`; one set through the API shows as **CUPED+ (computed as CUPED)** and is kept by
a save that chooses no other method. A design save and a clone keep a stored
`covariate_metric_id` on its metric: a design save moves it to the new metric with exactly the
same name, and a clone to its copy of that metric. A design save that leaves that metric out
or renames it (even by case or spaces) is refused under CUPED or CUPED+, and under any other
method sets History back to each metric's own events. After a design save or a clone it names
none of the experiment's metrics only when it named none before (an id set through the API,
say): the section then says so, and History has to be chosen again.

The demo data creates `checkout_button_color` with the method `cuped` and a 7-day
lookback. This reads the setting the experiment stores:

```{.bash exec}
curl -s localhost:8000/api/v1/experiments/$EXP_ID \
  -H "Authorization: Bearer $TOKEN" \
  | jq .variance_reduction_config
```
<!-- expect: "method": "cuped" -->
<!-- expect: "covariate_lookback_days": 7 -->

It prints `"method": "cuped"` and `"covariate_lookback_days": 7`, with the other two
fields at their defaults. A stack whose demo data an earlier release seeded may print
`null`: start it once with `SEED_FORCE=true`, which runs the demo seed again and sets a
missing setting, or seed a fresh database.

---

## Winsorization

With `method` `winsorization`, every results view of a revenue, count, duration or custom
metric caps each user's total before it compares the variants. The cap is the
`winsorization_percentile`-th percentile of every assigned user's total in the variants the
view reads, users with none counted as 0, interpolated linearly between the two nearest users
(numpy's default method). A total above the cap is set to it; a total
equal to it, below it or negative is unchanged, so at the 100th percentile nothing changes.
A count metric's total, its number of events, is capped the same way. A conversion metric is
not capped. Only `method` turns it on: every stored setting carries a
`winsorization_percentile`, 99.0 by default, which nothing else reads.

| View | Whose totals set the cap |
|------|--------------------------|
| `GET /api/v1/results/{experiment_id}`, the export, `/bayesian` | Every assigned user |
| `/sequential` | The control's and the treatment's users |
| `/sample-size` | Every assigned user, when the baseline is the control's so far; the plan reads the control's capped totals. A sent baseline reads none, and `winsorization` is `null` |
| `/daily`, `/daily-results` | Every assigned user's total by the last day; each user's total by each day is capped at it, so the last cumulative point is the capped mean the results report |
| `?breakdown=`, `/balanced-groups`, `/segmented-results/{segment_by}` | Every assigned user, so the rows add up to the capped results |
| `/segments/{segment_id}` | The segment's members |
| The live results stream | The snapshot's users |
| `/cuped` | Every assigned user, as the results; its rows are not adjusted for history |

Each of those answers carries `winsorization`, `null` for a conversion metric and under any
other method. A view with too few users still carries it, with `fewer_than_2_users`: one
with no control, or no treatment, a breakdown with no rows, or a daily series with no day
(an experiment never started), reads no variant.

| Field | Meaning |
|-------|---------|
| `applied` | `true` when the cap was computed and used; `clipped_users` counts the totals set to it (0 at the 100th percentile, or when no total is above it) |
| `percentile` | The stored `winsorization_percentile`; `null` under `config_invalid` |
| `cap` | The percentile, in the metric's unit; `null` when none was computed. Every role that reads results sees it, as it sees the mean and `std_dev` |
| `reason` | Why no cap was used; `null` when `applied` |
| `variants` | Per variant read: `variant_id`, `users_with_value` (its users with a total, whatever it is) and `clipped_users` (those set to `cap`; 0 when nothing was capped). Empty when the view read no variant |

| `reason` | Meaning |
|----------|---------|
| `cap_below_every_positive_value` | The cap is below every user's positive total, or no user has one yet: capping would set them all to one value |
| `fewer_than_2_users` | Fewer than 2 users in the variants the view read, all of them together, none when it read no variant (unlike this view's `fewer_than_2_units`, which counts each comparison's control and treatment) |
| `config_invalid` | The stored `variance_reduction_config` does not validate; the server logs it |

Whenever it is applied, the percentile caps its share of users, however few of them have a
total. With 15 buyers, spending 1 to 15, among 1,000 users, the 99th percentile is 5.01 and
10 of the 15 are capped. With 10 buyers it is 0.01, below every buyer, and nothing is: the
results page then says "Not capped: the 99th percentile of each user's total, counting users
with none as 0, is 0.01, below every user's positive total, so capping would set them all to
one value. A higher percentile can be set on a clone of the experiment."

An experiment that stored `winsorization` before engine 1.20.0 is capped from that version on,
started and ended ones included: see [API Stability](stability.md). This lists the ones that
have left draft, by key and status:
`curl -s 'localhost:8000/api/v1/experiments/?limit=500' -H "Authorization: Bearer $TOKEN" | jq -r '.items[] | select(.variance_reduction_config.method == "winsorization" and .status != "draft") | "\(.key) \(.status)"'`
(with more than 500 experiments, repeat with `skip=500`).

---

## API Reference

### GET /api/v1/results/{experiment_id}/cuped

Returns one comparison per metric and treatment, each against the control. It
takes no query parameters: the method comes from the experiment, the interval uses the
experiment's stored `confidence_level`, and `corrected_p_value` applies its stored
`correction_method` across the metric's treatments
([How results are judged](endpoints.md#how-results-are-judged)). Like the main results, the
view is fixed-horizon: do not stop an experiment the first time it looks significant. A
user who may view the experiment can read it; without that permission it answers `403`, and
an experiment that doesn't exist answers `404`. One computation of a revenue, count,
duration or custom metric runs at a time per API process, as for segment results; another
answers `503` with a `Retry-After` header, and an experiment whose metrics are all conversion
metrics is answered meanwhile.

```{.bash exec}
curl -s localhost:8000/api/v1/results/$EXP_ID/cuped \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{analysis_status, method, metrics: [.metrics[] | {metric_name, variant_name, covariate_coverage_pct, variance_reduction_pct, adjusted_effect, corrected_p_value}]}'
```
<!-- expect: "analysis_status": "ga" -->
<!-- expect: "method": "cuped" -->
<!-- expect: "variant_name": "green_button" -->

It prints `"analysis_status": "ga"`, `"method": "cuped"` and one comparison, for
`green_button` against `blue_button`. This checks that the history narrowed the interval:

```{.bash exec}
curl -s localhost:8000/api/v1/results/$EXP_ID/cuped \
  -H "Authorization: Bearer $TOKEN" \
  | jq '.metrics[0] | .variance_reduction_pct > 0 and .covariate_coverage_pct > 0'
```
<!-- expect: true -->

It prints `true`. The full response:

```json
{
  "experiment_id": "cc748188-56cb-4068-ae84-bd69d1c4a64e",
  "method": "cuped",
  "confidence_level": 0.95,
  "correction_method": "benjamini_hochberg",
  "covariate_lookback_days": 7,
  "metrics": [
    {
      "metric_id": "ca34ed90-3fda-402d-9cb0-9511e69574a8",
      "metric_name": "Checkout Completion",
      "variant_id": "da92fe7a-e520-4911-a3da-2aa644bc01fc",
      "variant_name": "green_button",
      "control_variant_id": "31986f72-fe9c-4140-9b55-e9408717376d",
      "control_sample_size": 15000,
      "treatment_sample_size": 15000,
      "adjusted_control_mean": 0.0799,
      "adjusted_treatment_mean": 0.0885,
      "adjusted_effect": 0.0086,
      "adjusted_se": 0.0030,
      "adjusted_p_value": 0.0042,
      "adjusted_ci_lower": 0.0027,
      "adjusted_ci_upper": 0.0145,
      "unadjusted_effect": 0.0091,
      "unadjusted_se": 0.0032,
      "corrected_p_value": 0.0042,
      "is_significant": true,
      "variance_reduction_pct": 12.69,
      "theta": 0.331,
      "covariate_event_name": "checkout_completed",
      "covariate_coverage_pct": 9.89,
      "unavailable_reason": null,
      "method": "cuped"
    }
  ],
  "computed_at": "2026-10-04T14:54:13.935435+00:00",
  "seed": null,
  "n_samples": null,
  "engine_version": "1.3.0",
  "analysis_status": "ga",
  "analysis_notice": null
}
```

**Response Fields**

| Field | Description |
|-------|-------------|
| `method` (top level) | The method the experiment is configured with |
| `confidence_level`, `correction_method` | The experiment's stored settings the numbers use |
| `covariate_lookback_days` | Days of history before each assignment that were read |
| `analysis` | `proportion` for a conversion metric, `mean` for a revenue, count, duration or custom metric, as in `GET /results/{id}` |
| `winsorization` | For a revenue, count, duration or custom metric under `winsorization`, how each user's total was capped: the object `GET /results/{id}` carries for the metric ([Winsorization](#winsorization)); `null` otherwise |
| `variant_id`, `variant_name`, `control_variant_id` | The treatment, and the control it is compared with |
| `control_sample_size`, `treatment_sample_size` | Users assigned to each, the same as `GET /results/{id}` |
| `adjusted_control_mean`, `adjusted_treatment_mean` | The two means, adjusted for history: conversion rates, or means per assigned user in the metric's unit |
| `adjusted_effect`, `adjusted_se` | Treatment minus control, adjusted, and its standard error |
| `adjusted_ci_lower`, `adjusted_ci_upper` | The adjusted effect's interval at `confidence_level` |
| `adjusted_p_value` | Two-sided p-value of the adjusted effect, before any correction |
| `corrected_p_value` | `adjusted_p_value` after `correction_method`, across the metric's treatments; `null` for `none` |
| `is_significant` | `corrected_p_value` (or `adjusted_p_value` when there is none) is below `1 − confidence_level` |
| `unadjusted_effect`, `unadjusted_se` | The same comparison without CUPED |
| `variance_reduction_pct` | `100 × (1 − adjusted variance / unadjusted variance)` of the effect. At *r* % the interval is √(1 − *r*/100) as wide: 36% means 80% as wide, worth about 1.56 times the users |
| `theta` | The slope of the outcome on history, pooled within arms. `0` when history does not vary within any arm (no user has it, or every user has the same), and for `none` and `winsorization` |
| `covariate_event_name` | The event read as history; `null` when none is read |
| `covariate_coverage_pct` | Share of this comparison's users (control and treatment), 0–100, with history |
| `unavailable_reason` | `null`, or why the comparison has no numbers (below) |
| `method` (each row) | The method actually computed: `cuped` when `cuped_plus` is configured |
| `analysis_status` | `ga`: the numbers are computed as described. `analysis_notice` is `null` |

In `GET /results/{id}`, `adjusted_p_value` is the p-value after the multiple-comparison
correction; here it is the p-value of the CUPED-adjusted effect before any correction, and
the corrected one is `corrected_p_value`.

Three things can surprise:

- **`variance_reduction_pct` can be negative.** `θ` is one slope pooled over every arm. If
  an arm's history relates to its outcome differently from the others' (a small arm, say),
  its adjusted variance can come out larger than its unadjusted one. The estimate is still
  valid; CUPED simply did not help that comparison.
- **Adding an arm changes the other arms' adjusted effects.** Because `θ` is pooled over
  every arm, a new treatment's users move `θ`, and with it every comparison's adjusted
  numbers. The unadjusted numbers do not move.
- **Coverage near 0 gives the unadjusted numbers.** With no history, `θ` is `0`,
  `variance_reduction_pct` is `0` and the adjusted effect equals the unadjusted one. That is
  not an error.

**`unavailable_reason`**

| Value | Meaning |
|-------|---------|
| `winsorization_needs_mean_metric` | The method is `winsorization`, which this view does not apply to a conversion metric |
| `fewer_than_2_units` | The control or this treatment has fewer than 2 assigned users |
| `no_variation` | Neither arm's outcome varies (in each arm nobody, or everybody, converted, or every user's value is the same): there is no standard error to compute |
| `no_residual_variation` | History predicts every user's outcome exactly in both arms, so the adjusted standard error would be 0 and no p-value can be given |
| `no_control_variant` / `no_treatment_variant` | The experiment has no control, or no treatment; the row has no variant |
| `covariate_metric_not_found` | `covariate_metric_id` is not one of the experiment's metrics (an id set through the API, or one stored before a design save kept it on its metric, say) |
| `metric_has_no_event_name` | The metric whose event is the history has no `event_name` |
| `result_invalid` | The counts were ones no sample could produce |

---

## Permissions

Anyone who may view the experiment can read the results. Changing an experiment's
`variance_reduction_config` is a change to the experiment, decided by permission and by the
experiment's state, not by who created it. Set it when you create the experiment, or with
`PUT /api/v1/experiments/{id}` while the experiment is a draft. ADMIN and DEVELOPER may
change experiments, and in the full profile so may anyone whose custom role or direct grant
gives `experiment (update)`; for anyone else that `PUT` answers `403` with
`"You don't have permission to update experiments"`. Once the experiment has left draft,
nobody can change it, a superuser included, even to the value it already has: on an active
experiment the `PUT` answers `400` with
`"Cannot update variance_reduction_config for experiments in active status"` for a superuser
and `"Cannot update experiments in active status"` for anyone else who may change
experiments. To use another method,
clone the experiment (`POST /api/v1/experiments/{id}/clone`): the copy is a new experiment,
a draft, and takes it.

A clone's `covariate_metric_id` names its own copy of the metric the original's names. A
draft's `PUT` that sends `metrics` keeps it on the new metric with exactly the same name.
Under `cuped` or `cuped_plus`, a `PUT` whose `metrics` leaves out or renames that metric
answers `422` at `["body", "metrics"]` with the type `covariate_metric_removed` and changes
nothing; to remove or rename it, send `variance_reduction_config` in the same request with
another `covariate_metric_id`, with `covariate_metric_id` `null`, or with another method.
Under `none` or `winsorization` it is accepted and stores `covariate_metric_id` as `null`.
