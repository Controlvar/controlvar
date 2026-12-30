# Bayesian Experimentation API

When an experiment has Bayesian analysis turned on, its results carry a Bayesian block
beside the frequentist statistics: a posterior for each variant, the probability that
each is best, the expected loss of choosing it, and a stopping recommendation.

---

## Overview

When the experiment's primary metric is a conversion metric, the platform fits a
**Beta-Binomial model** to each variant's conversions. A conversion is a user: the users
assigned to the variant with at least one conversion event, so a user who purchases three
times counts once, as in `GET /results/{id}`.

- **Posterior** parameters (`alpha`, `beta`), updated from the prior with the observed
  conversions and non-conversions, and the posterior mean.
- **Credible interval** (equal-tailed: at 95%, the 2.5th and 97.5th percentiles of the
  posterior) at the configured level, 95% by default.
- **Probability to be best**: the share of Monte Carlo draws in which this variant has the
  highest rate.
- **Expected loss**: how much conversion rate you would give up, on average, by choosing
  this variant if it is not the best.
- **A decision** from the stopping rules below.

For a ratio metric (beta), each variant's posterior is Normal, centred on the variant's
ratio with the ratio's standard error as its standard deviation. Other metrics are
analysed [as below](#a-revenue-count-duration-or-custom-metric).

The Monte Carlo seed is derived from the experiment id, the UTC day and the number of
samples, and echoed in the response as `seed`, so two requests on the same day return the
same numbers.

### A revenue, count, duration or custom metric

When the primary metric is a revenue, count, duration or custom metric, the analysis
compares its mean per assigned user, on the values the results read for it. A user's
value is the total of their events' values, or for a count metric their number of
events, counted within the metric's conversion window when it has one; a user with
none is 0. The response says `"analysis": "mean"`, where a conversion metric's says
`"proportion"`, and `metric_id` names the metric. When the experiment stores the method
`winsorization`, each user's value is capped first, at the cap of every variant's users,
and `winsorization` says how (see [Winsorization](cuped.md#winsorization)); it is `null`
otherwise.

Each variant's posterior is a Student-t with N − k degrees of freedom (N the users of
every variant, k the variants), centred on the variant's mean per user with scale
√(s²p / n). It is the posterior of a Normal model whose variance the variants share,
under the reference prior (flat on each mean and on log σ). The stored `alpha` and
`beta` are not read: `family` is `"student_t"`, with `alpha` and `beta` `null`. With
many users it is the Normal N(ȳ, s²p / n); with few it is wider. Here `s²p` is the
variance per user pooled over every variant, and `n` the variant's users. The posterior
mean, the credible interval and the expected loss are in the metric's unit.

For such a metric `loss_threshold` and `rope` are fractions of the control's mean per
user: the winner's expected loss must be below `loss_threshold` times the absolute
value of the control's mean, and each bound of the ROPE is multiplied by it too, so the
decision is the same in any unit. With the default 0.001 and a control at 12.40 per
user, the expected loss must be below 0.0124. While the control's mean is 0 neither
rule can fire: the decision is `CONTINUE` and `decision_reason` is
`"control_mean_zero"`. While a variant has fewer than 2 users, or no user's value
differs from their variant's mean, `variant_results` is empty and `decision` is `null`.

The variance is pooled because, when most users have 0 and a few have a lot, a
variant's own variance moves with its mean, and at an uneven split that calls false
winners far more often. With the pooled variance, 2,000 generated A/A experiments on
such revenue call at most 73 winners for either variant at 5,000 against 5,000 users,
20,000 against 20,000, 600 against 5,400, 5,400 against 600 and 6,000 against 54,000.

---

## Reading the Bayesian results

### GET /api/v1/results/{experiment_id}/bayesian

Returns the Bayesian block on its own, always freshly computed. Anyone who may view the
experiment can read it. An experiment that hasn't turned Bayesian analysis on answers `200` with
`"is_enabled": false`; an experiment that doesn't exist answers `404`.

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

It prints `"ADMIN"`. This reads the Bayesian block of the demo data's
`checkout_button_color` experiment, saving its id in `$EXP_ID` first:

```{.bash exec}
EXP_ID=$(curl -s localhost:8000/api/v1/experiments/ \
  -H "Authorization: Bearer $TOKEN" \
  | jq -r '.items[] | select(.key == "checkout_button_color") | .id')

curl -s localhost:8000/api/v1/results/$EXP_ID/bayesian \
  -H "Authorization: Bearer $TOKEN" | jq '{is_enabled, decision, variant_results}'
```
<!-- expect: "is_enabled": false -->
<!-- expect: "decision": null -->

It prints `"is_enabled": false`, with no decision and no variant results, because the
demo experiment hasn't turned Bayesian analysis on.

`GET /api/v1/results/{experiment_id}` embeds the same block as `bayesian_results`, which is
`null` when the experiment hasn't turned it on.

---

## Turning Bayesian analysis on

Set `bayesian_enabled` to `true` on `POST /api/v1/experiments/`, or with
`PUT /api/v1/experiments/{experiment_id}` while the experiment is a draft, and optionally a
`bayesian_config`. Once the experiment has left draft neither can be changed, by anyone, a
superuser included: on an active experiment the `PUT` answers `400` with
`"Cannot update bayesian_enabled for experiments in active status"` (or `bayesian_config`)
for a superuser and `"Cannot update experiments in active status"` for anyone else who may
change experiments. To use
other settings, clone the experiment (`POST /api/v1/experiments/{experiment_id}/clone`): the
copy is a new experiment, a draft, and takes them. In the dashboard,
the new-experiment form's **Also analyse the primary metric with Bayesian statistics** checkbox
sends `bayesian_enabled: true`, and **Advanced Bayesian settings** under it sets the prior
alpha, prior beta, loss threshold and credible level. The form sends those four, with
`prior_family` `"beta"`, as a `bayesian_config` only when one of them differs from its default,
and never sends a `rope`.
Turning it on without a config stores the defaults in the table below. This creates an
experiment with Bayesian analysis on, prints the stored settings, and saves its id in
`$BAYES_ID`:

```{.bash exec}
BAYES=$(curl -s -X POST localhost:8000/api/v1/experiments/ \
  -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{
    "name": "Checkout Button Bayesian Test",
    "hypothesis": "Green button increases conversion rate",
    "bayesian_enabled": true,
    "bayesian_config": {
      "prior_family": "beta",
      "alpha": 1.0,
      "beta": 1.0,
      "loss_threshold": 0.001,
      "rope": [-0.005, 0.005],
      "credible_level": 0.95
    },
    "variants": [
      {"name": "control", "is_control": true, "traffic_allocation": 50},
      {"name": "treatment", "traffic_allocation": 50}
    ],
    "metrics": [
      {"name": "Checkout", "event_name": "checkout_completed", "is_primary": true}
    ]
  }')
BAYES_ID=$(echo "$BAYES" | jq -r .id)

echo "$BAYES" | jq '{bayesian_enabled, bayesian_config, bayesian_decision}'
```
<!-- expect: "bayesian_enabled": true -->
<!-- expect: "loss_threshold": 0.001 -->
<!-- expect: "bayesian_decision": null -->

It prints `"bayesian_enabled": true`, the stored config with `"loss_threshold": 0.001`,
and `"bayesian_decision": null`, because nothing has been analysed yet. The experiment
response carries all three fields. `bayesian_decision` is read-only: a request that sends
it is answered as if it had not.

**`bayesian_config` Object**

| Field | Type | Default | Description |
|---|---|---|---|
| `prior_family` | `string` | `beta` | Stored only: `beta`, `normal` or `gamma` are accepted; a conversion metric is analysed as Beta-Binomial whatever it says, a revenue, count, duration or custom metric as [above](#a-revenue-count-duration-or-custom-metric), and a ratio metric (beta) with a Normal posterior |
| `alpha` | `float` | `1.0` | Prior alpha (> 0), for a conversion metric only |
| `beta` | `float` | `1.0` | Prior beta (> 0), for a conversion metric only |
| `loss_threshold` | `float` | `0.001` | Expected loss the leading variant must be below to be declared the winner (> 0); it also needs a probability to be best of at least 0.975 (see [the decision values](#bayesiandecision-values)). For a conversion metric, a difference in conversion rate; for a revenue, count, duration or custom metric, a fraction of the control's mean per user; for a ratio metric (beta), a fraction of the control's ratio |
| `rope` | `[float, float]` | `null` | Region of Practical Equivalence, `[lower, upper]` with `lower < upper`: for a conversion metric, on the difference in conversion rate; for a revenue, count, duration or custom metric, each bound a fraction of the control's mean per user; for a ratio metric (beta), each bound a fraction of the control's ratio |
| `credible_level` | `float` | `0.95` | Credible interval level, between 0 and 1 |

A config that fails these checks is refused with `422`, and the error's `loc` names the
field, for example `["body", "bayesian_config", "alpha"]`. So is a `PUT` to a draft that
sends `"bayesian_config": null` while Bayesian analysis stays on; to turn it off and clear the
config, send `"bayesian_enabled": false` with it.

---

## An enabled experiment's results

For an experiment with Bayesian analysis on, the endpoint answers with a result per
variant. This reads the one just created:

```{.bash exec}
curl -s localhost:8000/api/v1/results/$BAYES_ID/bayesian \
  -H "Authorization: Bearer $TOKEN" \
  | jq '{is_enabled, variants: [.variant_results[].variant_key]}'
```
<!-- expect: "is_enabled": true -->
<!-- expect: "control" -->
<!-- expect: "treatment" -->

It prints `"is_enabled": true` and one result for each variant, `"control"` and
`"treatment"`. The new experiment has no traffic yet, so each posterior is still the
prior. With traffic, the full response looks like this; the numbers are illustrative:

```json
{
  "is_enabled": true,
  "metric_id": "3f1c2a90-5b7e-4d1a-9c8e-2f6b0d4e7a11",
  "analysis": "proportion",
  "decision": "CONTINUE",
  "decision_reason": null,
  "variant_results": [
    {
      "variant_key": "control",
      "posterior": {
        "family": "beta",
        "alpha": 598.0,
        "beta": 4224.0,
        "mean": 0.1240,
        "credible_interval_lower": 0.1149,
        "credible_interval_upper": 0.1335
      },
      "probability_to_be_best": 0.0277,
      "expected_loss": 0.0132,
      "bayes_factor": null
    },
    {
      "variant_key": "treatment",
      "posterior": {
        "family": "beta",
        "alpha": 658.0,
        "beta": 4139.0,
        "mean": 0.1372,
        "credible_interval_lower": 0.1276,
        "credible_interval_upper": 0.1470
      },
      "probability_to_be_best": 0.9723,
      "expected_loss": 0.00007,
      "bayes_factor": null
    }
  ],
  "seed": 1873460932,
  "n_samples": 100000,
  "engine_version": "1.2.0"
}
```

---

## `BayesianDecision` values

The rules are checked in this order:

| Value | When |
|---|---|
| `STOP_WINNER` | The variant most likely to be best has a probability to be best of at least **0.975**, and its expected loss is below `loss_threshold` (for a mean or a ratio metric (beta), times the absolute value of the control's mean or ratio). For a conversion metric, every variant also needs at least 10 users who converted and 10 who did not ([below](#too-little-data)). |
| `STOP_EQUIVALENT` | `rope` is set, and for every other variant the probability that its difference from the best lies inside the ROPE is above 0.95. For a conversion metric, every variant also needs at least 10 users who converted and 10 who did not. |
| `CONTINUE` | Neither of the above. `decision_reason` says when neither rule was applied: `too_little_data` for a conversion metric with a variant under that minimum, `control_mean_zero` for a mean whose control's mean is 0, or a ratio metric (beta) whose control's ratio is 0; otherwise it is `null`. |

The decision is a recommendation: nothing stops the experiment or changes its status.
`STOP_FUTILE` is defined but no rule returns it.

The example response above answers `CONTINUE`: the treatment's expected loss, 0.00007, is
below the default `loss_threshold`, but its probability to be best, 0.9723, is under 0.975.

### Too little data

For a conversion metric, neither rule is applied while any variant has fewer than 10 users
who converted or fewer than 10 users who did not: the decision is `CONTINUE` and
`decision_reason` is `"too_little_data"`, whatever the probability to be best and the
expected loss say. A variant with no users, or with no conversions, is under the minimum
whatever the prior, so it is never named the winner. A `rope` decision needs the minimum
too. The minimum is not configurable: `bayesian_config` has no field for it, and a key that
looks like one is ignored. A revenue, count, duration or custom metric has its own minimum
([above](#a-revenue-count-duration-or-custom-metric)) and does not read this one. Nor does
a ratio metric (beta): while a variant has fewer than 2 users, a denominator total of 0 or
no spread, `variant_results` is empty and `decision` is `null`.

Without it, at an uneven split with few conversions the prior alone could carry the smaller
variant over 0.975. Of 2,000 generated A/A experiments at a 1/99 split and a 1% rate, with
10 users in the smaller variant, 209 named a winner, every one the smaller variant, where
the bound for a 5% rate is 131; with 20 users against 1,980 at a 0.05% rate, 1,513 did.
With the minimum, 2,000 generated A/A experiments per cell at 1/99, 2/98, 5/95 and 50/50
splits, at rates from 0.05% to 5% and in either direction, call at most 122 winners in all,
within that bound, and none while the smaller variant expects 2 conversions or fewer. Above
5 expected conversions only the 1% rate at the three uneven splits was run. The minimum
does not balance them between the variants: once the smaller variant expects 5 or more
conversions, the variant the prior favours (the smaller for a higher-is-better metric, the
larger for lower-is-better) takes up to 87 of 2,000, and the other up to 49.

The cost is a delay: no difference, however large, stops the decision while a variant is
under the minimum. At a 50/50 split, of 2,000 generated experiments each, 5% against 15%
with 100 users per variant now stops in 5, where the rule without the minimum stopped in
1,355, and with 300 users per variant in 1,864, where it stopped in 1,977. 1% against 2%
stops in 260 at 1,000 users per variant where it stopped in 903, in 1,128 at 1,500 where
1,291, and in 1,467 at 2,000 where 1,472. At a 90/10 split of 10,000 users, a
lower-is-better 2% against 1.4% stops in 266 where it stopped in 496. Two identical
variants at a 0.2% rate with a `rope` of ±0.005 read `STOP_EQUIVALENT` in 0 of 500
generated experiments at 2,000 users per variant, where the rule without the minimum read
it in 450, and in 149 at 5,000 per variant, where it read it in 483.

The minimum counts users, not the prior's pseudo-counts. Once every variant has 10 of each
outcome, a prior far from the base rate still pulls each variant's probability to be best
toward it. An experiment's stored `bayesian_decision`, saved by an earlier release, keeps
its value until the next `POST /api/v1/experiments/{experiment_id}/decision` that computes
the results afresh, and past days' analysis snapshots keep the decision they recorded.

### Reading the decision

- **Read the decision once, at the planned sample size.** Like a fixed-horizon p-value,
  the decision assumes a single look. For an
  experiment you want to monitor continuously, use the sequential analysis
  ([`GET /results/{id}/sequential`](sequential-testing.md)), which is built for repeated
  looks.
- **The 0.975 threshold is deliberately not configurable.** `bayesian_config` has no field
  for it.
- A smaller `loss_threshold` makes the
  rule stricter; a larger one cannot make it looser than the 0.975 probability allows.

---

## Error Responses

| Status | Meaning |
|---|---|
| `401 Unauthorized` | Missing or invalid bearer token |
| `404 Not Found` | The experiment doesn't exist |
| `500 Internal Server Error` | The computation failed; `detail` is `Could not compute the Bayesian results (request ID: <id>).`, where `<id>` is the response's `X-Request-ID`, and the full error is in the server log under that ID |
