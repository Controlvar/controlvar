# Sequential Testing & Early Stopping

Sequential testing lets you continuously monitor experiment results and stop as soon as you have enough evidence — without inflating your false positive rate.

---

## Methods

### mSPRT (mixture Sequential Probability Ratio Test)

The method the analysis uses. Computes a likelihood ratio (`lambda_ratio`) that accumulates evidence for an effect:

- `lambda_ratio >= 1/alpha` → strong evidence for an effect, in either direction (`stop_for_effect`); the direction decides whether to ship (see [Reading a stop decision](#reading-a-stop-decision))
- Otherwise → continue collecting data (`continue`)

The mSPRT has no futility boundary, so the analysis never tells you to stop for
futility. An experiment that is running well past its expected duration is flagged
with the advisory `at_risk`, which is not evidence that there is no effect.

The `always_valid_p_value` can be interpreted like a standard p-value at any point without inflating Type I error.

Each call answers from the counts at that look only, so the p-value, the interval and the recommended action are not remembered between looks and can move back: a later look can show a larger p-value, an interval that includes 0 again and `continue` after `stop_for_effect`.

`lambda_ratio` is computed in log space and capped at the largest finite double
(about 1.8 × 10³⁰⁸), so an overwhelming difference, such as 10% against 11% with
ten million users per arm, still reports a finite number and can stop.

### Always-Valid Confidence Intervals (Confidence Sequences)

A confidence sequence is a confidence interval that is valid at every sample size simultaneously. The interval shrinks as more data is collected.

It is the same mSPRT turned into an interval (the normal-mixture confidence sequence
of Johari et al. 2017 and Howard et al. 2021), on the difference in conversion rates
(treatment minus control), with the same alpha and `tau_squared`:

```text
estimate ± sqrt( V (V + τ²) / τ² · (2 ln(1/α) + ln((V + τ²) / V)) )
```

where the estimate is the observed difference in rates and V is the larger of two
variances of that difference. One is the Agresti-Caffo variance: one conversion and one
non-conversion are added to each arm, `p̃ = (conversions + 1) / (users + 2)`, and
`V_AC = p̃_c (1 − p̃_c) / (n_c + 2) + p̃_t (1 − p̃_t) / (n_t + 2)`. The other is the
pooled variance, `V_pool = (SS_c + SS_t) / (n_c + n_t − 2) · (1/n_c + 1/n_t)`, where an
arm's `SS = conversions × (users − conversions) / users`; it is used only when the two
arms have more than 2 users between them. The mSPRT uses the same V. Because the interval and the stop decision share V, τ² and α, they cannot
disagree: 0 is outside the interval exactly when `can_stop` is `true`. At a 10%
conversion rate, α = 0.05 and the default τ² = 0.001, the half-width is about 0.041
at 1,000 users per arm, 0.0136 at 10,000 and 0.00055 at 10 million. A difference in rates cannot leave `[-1, 1]`, so the interval is clipped to
that range: with 10 users per arm at a 50% rate the formula gives about ±4.35, and
the response reports `[-1, 1]`. Clipping changes neither the stop decision nor
coverage, because 0 and the true difference always lie inside `[-1, 1]`. While an
arm has no users, nothing bounds the effect: the interval is `[-1, 1]`, the whole
range of a difference in rates, and `can_stop` is `false`. An arm in which every
user has the same outcome (nobody converts, or everybody does) still gets a finite
interval: 0 of 500 against 0 of 500 gives about ±0.0093 around 0 and cannot stop,
while 0 of 500 against 500 of 500 can.

### A revenue, count, duration or custom metric

When the primary metric is a revenue, count, duration or custom metric, the analysis
compares its mean per assigned user, on the values the results read for it. A user's
value is the total of their events' values, or for a count metric their number of
events, counted within the metric's conversion window when it has one; a user with
none is 0. The response says `"analysis": "mean"`, where a conversion metric's says
`"proportion"`, and `metric_id` names the metric. When the experiment stores the method
`winsorization`, each user's value is capped first, at the cap of the control's and the
treatment's users together, and `winsorization` says how (see
[Winsorization](cuped.md#winsorization)); it is `null` otherwise.

The estimate is the treatment's mean minus the control's, and V is
`s²p (1/n_c + 1/n_t)`, where `s²p` is the variance per user pooled over both arms. The
mixing variance is `tau_squared` times `s²p`: for a mean, `tau_squared` is a multiple of
the per-user variance, so the answer is the same in any unit. The interval is in the
metric's unit and is not clipped. While either arm has fewer than 2 users, or no user's
value differs from their arm's mean, nothing is measured: `lambda_ratio` is `1`,
`can_stop` is `false` and `confidence_sequence` is `null`.

The variance is pooled because, when most users have 0 and a few have a lot, an arm's
own variance moves with its mean, which at an uneven split stops A/A experiments far
more often than α. With the pooled variance, 2,000 generated A/A experiments on such
revenue, read 20 times, stop within α at 600 against 5,400 users, 5,400 against 600,
6,000 against 54,000, 3,000 against 3,000 and 20,000 against 20,000.

### The limit on `tau_squared`

The analysis applies at most 0.01 of a conversion metric's stored `tau_squared`, and at
most 0.001, the default, of a revenue, count, duration or custom metric's. A larger stored
value is kept as it is and analysed at the limit, and while `analysis_status` is `"beta"`
`analysis_notice` names both values: "The stored mixing parameter (tau²) is 1.0; the analysis
used 0.01, the most it applies to this metric."

The stop decision is most permissive where V is about 0.12 times τ². At the default that is
thousands of users per arm; at τ² = 1 it is an arm's first few users, where the normal
approximation behind the mSPRT does not hold, and A/A experiments read that often were told
to stop far more often than α. With the limit, A/A experiments with τ² stored at 0.1 or 1,
at 1:1, 9:1 and 99:1, stay within the 99.9% band for chance in each direction, 2,000
simulated per case. Above the limit a larger τ² no longer speeds up a very large effect in a
small experiment.

### Alpha Spending (not computed yet)

A group-sequential design with planned interim analyses (O'Brien-Fleming or Pocock
alpha spending) is not implemented: `alpha_spending` is
always an empty list. `spending_function` and `planned_looks` are still accepted and
stored. The mSPRT above stays valid however often you read the results, so no
planned-looks table is needed to use it.

---

## Turning it on

Sequential testing is set on the experiment, when you create it
(`POST /api/v1/experiments/`) or while it is a draft (`PUT /api/v1/experiments/{id}`);
once it has left draft neither field can be changed (see [Permissions](#permissions)):

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `sequential_testing_enabled` | bool | `false` | Turns the analysis on |
| `sequential_testing_config.method` | `msprt` \| `always_valid` | `msprt` | `always_valid` is an alias of `msprt`: the analysis is mSPRT with a confidence sequence, reports `"method": "msprt"`, and says so in `analysis_notice` |
| `sequential_testing_config.alpha` | float | `0.05` | The significance level, above 0 and at most 0.2. The stopping boundary is 1/alpha. A value outside the range is refused with `422` |
| `sequential_testing_config.tau_squared` | float | `0.001` | The mSPRT mixing parameter, above 0 and at most 1. For a revenue, count, duration or custom metric, a multiple of the per-user variance. The analysis uses at most 0.01 of it for a conversion metric and at most 0.001 for any other metric ([The limit on `tau_squared`](#the-limit-on-tau_squared)) |
| `sequential_testing_config.spending_function` | `obrien_fleming` \| `pocock` | `obrien_fleming` | Accepted and stored; no alpha-spending table is computed yet |
| `sequential_testing_config.planned_looks` | int | `10` | Accepted and stored (1–100); no alpha-spending table is computed yet |

The sequential analysis uses its own `alpha`. It does not follow the experiment's
stored `confidence_level` or `correction_method`, which judge the fixed-horizon results
([How results are judged](endpoints.md#how-results-are-judged)).

In the dashboard, tick **Also test the primary metric sequentially (beta)** when you create
the experiment: it is on guided setup's Estimate step and in the single-page form's
**Analysis settings**. While it is ticked, **Advanced sequential settings** sets
**Significance level (alpha)** (0.05 by default) and **Mixing parameter (tau²)** (0.001 by
default). The dashboard sends `sequential_testing_enabled: true`, and
`sequential_testing_config` only when alpha or tau² has left its default, as those two keys;
the API stores the other three at their defaults.

On a draft's page, **Sequential testing (beta)** turns sequential testing on or off and
changes alpha and tau², for anyone who may change the experiment (see
[Permissions](#permissions)). Turning it off sends `sequential_testing_enabled: false` alone,
with no configuration. A change of alpha or tau² sends `sequential_testing_config` with all
five fields: the two typed, and the stored `method`, `spending_function` and `planned_looks`.

Of the five fields the API stores, only `alpha` and `tau_squared` change the analysis,
`tau_squared` up to its [limit](#the-limit-on-tau_squared): `method` has one value
(`always_valid` is an alias of `msprt`), and `spending_function` and `planned_looks` change
nothing yet. So the dashboard offers those two, and keeps the other three as they are stored.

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

It prints `"ADMIN"`. This creates an experiment of its own, on the `checkout_completed`
event, with sequential testing on and five planned looks, saves its id in `$EXP_ID` and
starts it:

```{.bash exec}
EXP_ID=$(curl -s -X POST localhost:8000/api/v1/experiments/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{
    "name": "Checkout Sequential Test",
    "hypothesis": "Green button increases conversion rate",
    "sequential_testing_enabled": true,
    "sequential_testing_config": {"spending_function": "obrien_fleming", "planned_looks": 5},
    "variants": [
      {"name": "control", "is_control": true, "traffic_allocation": 50},
      {"name": "treatment", "traffic_allocation": 50}
    ],
    "metrics": [
      {"name": "Checkout", "event_name": "checkout_completed", "is_primary": true}
    ]
  }' | jq -r .id)

curl -s -X POST localhost:8000/api/v1/experiments/$EXP_ID/start \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{status, sequential_testing_enabled, planned_looks: .sequential_testing_config.planned_looks}'
```
<!-- expect: "status": "active" -->
<!-- expect: "sequential_testing_enabled": true -->
<!-- expect: "planned_looks": 5 -->

It prints `"status": "active"`, `"sequential_testing_enabled": true` and
`"planned_looks": 5`. The experiment has no users yet, so the requests below read an
analysis with nothing to weigh: `lambda_ratio` is `1` and the interval is `[-1, 1]`.

---

## API Reference

### GET /api/v1/results/{experiment_id}/sequential

Returns the full sequential analysis for an experiment, on its primary metric: the control
against the treatment created first, so an experiment with three or more variants compares
only that one, and the same one on every call. The response names the two:
`control_variant_id` and `control_variant_name`, `treatment_variant_id` and
`treatment_variant_name`. Each pair is null when the experiment has no such variant.
It takes one optional query parameter, `alpha`: the significance level for this request, above 0
and at most 0.2, which overrides the stored `sequential_testing_config.alpha` (default
`0.05`); a value outside the range answers `422`. Anyone who may view the experiment can read it. It answers `404` with
`"Sequential testing is not enabled for this experiment"` when it is off, and
`"Experiment not found"` when there is no such experiment.

```{.bash exec}
curl -s localhost:8000/api/v1/results/$EXP_ID/sequential \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{method, boundary: .msprt_result.boundary, evidence_strength: .msprt_result.evidence_strength, recommended_action, at_risk, alpha_spending, analysis_status}'

curl -s "localhost:8000/api/v1/results/$EXP_ID/sequential?alpha=0.01" \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{boundary_at_alpha_001: .msprt_result.boundary}'
```
<!-- expect: "method": "msprt" -->
<!-- expect: "boundary": 20 -->
<!-- expect: "evidence_strength": -->
<!-- expect: "recommended_action": -->
<!-- expect: "at_risk": -->
<!-- expect: "alpha_spending": [] -->
<!-- expect: "analysis_status": "beta" -->
<!-- expect: "boundary_at_alpha_001": 100 -->

It prints `"method": "msprt"`, the boundary `20.0` (that is 1/α at the default α of
0.05), the strength of the evidence so far, the recommended action, the advisory
`at_risk`, an empty `alpha_spending` and `"analysis_status": "beta"`. The second request
asks for α = 0.01, so its boundary is `100.0`. With traffic, a full response looks like
this, abridged; the numbers are illustrative:

```json
{
  "method": "msprt",
  "metric_id": "3f1c2a90-5b7e-4d1a-9c8e-2f6b0d4e7a11",
  "analysis": "proportion",
  "msprt_result": {
    "lambda_ratio": 5.73,
    "always_valid_p_value": 0.174,
    "can_stop": false,
    "evidence_strength": "inconclusive",
    "boundary": 20.0
  },
  "confidence_sequence": {
    "lower": -0.0015,
    "upper": 0.0215,
    "width": 0.0230,
    "sample_size": 30000
  },
  "evidence_trajectory": [
    {"sample_size": 30000, "lambda_ratio": 5.73, "always_valid_p_value": 0.174, "can_stop": false}
  ],
  "alpha_spending": [],
  "long_running_risk": {
    "is_at_risk": false,
    "expected_duration_days": 30,
    "actual_duration_days": 14,
    "risk_ratio": 0.467,
    "recommendation": "Experiment is on track. No action needed."
  },
  "recommended_action": "continue",
  "at_risk": false,
  "analysis_status": "beta",
  "analysis_notice": "Beta: the stop/continue decision is mSPRT alone, at the significance level shown by the boundary (1/alpha). alpha_spending is always empty: the planned-looks (alpha-spending) table is not computed yet. https://github.com/Controlvar/controlvar/issues/232"
}
```

`analysis_status` is `"beta"` while part of the analysis is not computed yet (here the
alpha-spending table), and
`analysis_notice` then says what; when the status is `"ga"` the notice is `null`. If the
experiment's method is stored as `always_valid`, the notice adds that it is an alias of
`msprt`.

**Evidence Strength Values**

| Value | Meaning |
|-------|---------|
| `strong_for_effect` | Clear effect detected, better or worse: the sign of the `confidence_sequence` decides whether to ship (see [Reading a stop decision](#reading-a-stop-decision)) |
| `moderate_for_effect` | Trending toward an effect, in either direction — consider continuing for confirmation |
| `inconclusive` | Not enough data yet — continue |
| `moderate_for_null` | Trending toward no effect |
| `strong_for_null` | Evidence leans strongly toward no effect. Not a stopping rule |

**Recommended Actions**

| Value | Meaning |
|-------|---------|
| `stop_for_effect` | The mSPRT crossed its boundary (1/alpha): stop, there is an effect, which may be an improvement or a harm |
| `continue` | Keep running — not enough evidence yet |
| `stop_for_futility` | Kept in the value set, but not returned by the current analysis: the mSPRT has no futility boundary. A long-running experiment is flagged with `at_risk` instead |

#### Reading a stop decision

The mSPRT is a two-sided test: `stop_for_effect` and `strong_for_effect` mean the
effect is not zero, whichever way it points. A treatment that is worse than the
control crosses the boundary exactly as a better one does. The response has no separate
"worse" value, so read the direction from the `confidence_sequence`, which is the
difference, treatment minus control, in rates or, for a mean metric, in means:

| `confidence_sequence` | Metric where higher is better | Metric where lower is better (`lower_is_better`) |
|-----------------------|-------------------------------|---------------------------------------------------|
| `lower` and `upper` both above 0 | Better: shipping is justified | Worse: do not ship |
| `lower` and `upper` both below 0 | Worse: do not ship | Better: shipping is justified |
| the interval includes 0 | The direction is not clear; this should not happen with `stop_for_effect` | Same |

For example, 10% against 13% and 10% against 7% at 10,000 users per arm both answer
`stop_for_effect` with `strong_for_effect`. The first has a `confidence_sequence` of
0.0157 to 0.0443, the second -0.0427 to -0.0173 (at the default α and τ²; they are not
mirror images, because the variance is larger at 13%). With a higher-is-better
metric the first is a win and the second is a harm. The dashboard's banner follows this
table for a conversion metric: it reads "Ready to stop" in green only for a change in the
better direction, "Stop" in red for the other, each naming the treatment and the control
the response names ("the variant" when it does not name both), and a neutral message
when the interval includes 0. It follows it for a mean metric too when
the response says `"analysis": "mean"`, and shows the interval as amounts per user.

An older server compared every metric as the share of users who sent its event and does
not send `analysis`. For its `duration`, `count`, `revenue` or `custom` metric the
dashboard's banner does not judge the direction: it shows "Significant change detected —
direction unknown" and leaves the call to you.

### In the results response

`GET /api/v1/results/{experiment_id}` and `GET /api/v1/experiments/{experiment_id}/results`
carry the same analysis as `sequential_testing`, computed by the same code as
`/sequential` without `alpha`: the primary metric, the control against the treatment
created first, named by the same four fields, at the stored
`sequential_testing_config.alpha`. The `alpha` parameter
exists only on `/sequential`, and the results routes' `confidence_level` and
`correction_method` do not change this block. It is `null` when sequential testing is
off. It is also `null` when the analysis could not be computed: the API logs a warning
and the rest of the response is unaffected.

It is cached with the rest of the results: for up to 5 minutes for a running experiment
and 24 hours otherwise. A change to `sequential_testing_enabled` or
`sequential_testing_config`, which can be made only while the experiment is a draft
(see [Permissions](#permissions)), therefore shows here only when the cached
answer is cleared or expires, not immediately: starting the experiment clears it,
and so does `POST /api/v1/results/{experiment_id}/invalidate-cache`;
`/sequential` is not cached. The request below passes `use_cache=false` for that reason:

```{.bash exec}
curl -s "localhost:8000/api/v1/results/$EXP_ID?use_cache=false" \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{embedded_method: .sequential_testing.method, embedded_boundary: .sequential_testing.msprt_result.boundary}'
```
<!-- expect: "embedded_method": "msprt" -->
<!-- expect: "embedded_boundary": 20 -->

It prints `"embedded_method": "msprt"` and the boundary `20.0`, the same as the first
`/sequential` request above.

---

## Permissions

Changing an experiment's sequential testing
settings is a change to the experiment, decided by permission and by the experiment's state,
not by who created it. Set them when you create the experiment, as above, or with
`PUT /api/v1/experiments/{id}` while the experiment is a draft. ADMIN and DEVELOPER may
change experiments, and in the full profile so may anyone whose custom role or direct grant
gives `experiment (update)`; for anyone else that `PUT` answers `403` with
`"You don't have permission to update experiments"`. Once the experiment has left draft,
nobody can change them, a superuser included, even to the values they already have: on an
active experiment the `PUT` answers `400` with
`"Cannot update sequential_testing_enabled for experiments in active status"` (or
`sequential_testing_config`) for a superuser and `"Cannot update experiments in active status"`
for anyone else who may change experiments. To use other settings, clone the experiment
(`POST /api/v1/experiments/{id}/clone`): the copy is a new experiment, a draft, and takes them.
In the dashboard, a draft's page offers these settings only to people who may change the
experiment; everyone else, and everyone once it has left draft, sees them read-only.

---

## Common Mistakes

**Long-running risk is informational only.** An experiment flagged `at_risk` (the same value as `long_running_risk.is_at_risk`) may still be producing valid results. It means the experiment is running well past its expected duration or collecting samples slowly, not that there is no effect.

**Choose the configuration before the experiment starts.** Choose `alpha` and `tau_squared`
while it is a draft. Once it is running, the `PUT` that would change
`sequential_testing_enabled` or `sequential_testing_config` answers `400` for anyone who may
change experiments, a superuser included, so the analysis keeps the settings it started with,
a `tau_squared` above its limit analysed at the limit.
