# Core Concepts

This guide explains the fundamental concepts you need to understand before working with the platform. Whether you are a product manager designing experiments, an engineer integrating feature flags, or an analyst reading results, this reference will clarify what each term means and how the pieces fit together.

---

## Feature Flags

A feature flag (also called a feature toggle or feature switch) is a configuration key that controls whether a piece of functionality is visible or active for a given user. Instead of deploying code to enable or disable a feature, you change a flag value at runtime — no deployment required.

### On/Off Flags

The simplest type. A boolean value controls whether the feature is shown at all.

```text
dark-mode: true   →  show dark theme
dark-mode: false  →  show light theme
```

Common uses: gradual rollouts, kill switches, beta programs, maintenance mode.

### Several Experiences

A flag serves on or off, or a string, a number or a JSON value with an off value. A string, number or JSON flag can also give the users it is on for one of 3 to 10 values by weight (a split), or a matched targeting rule's own value. A split measures nothing: to measure which value does better, run a multivariate experiment instead. Each of its variants carries a `configuration`, which `POST /api/v1/tracking/assign` returns.

### Why Use Feature Flags

- Deploy code that is hidden behind a flag before it is ready to ship
- Roll out to a small percentage of users first, then expand gradually
- Turn off a problematic feature without a code deploy ([how long it takes](../feature-flags/kill-switch.md))
- Enable features for internal testers before public launch
- Target features to specific segments (premium users, US users, mobile users)

---

## Experiments / A/B Tests

An experiment (also called an A/B test or controlled experiment) is the process of splitting users into groups, exposing each group to a different version of a feature, and measuring which version performs better on a defined metric.

### Hypothesis

Every experiment starts with a hypothesis: a precise, falsifiable statement of what you expect to happen and why.

Good hypothesis: "Changing the checkout CTA button from blue to green will increase checkout completion rate by 5% because green creates stronger visual contrast against the white background."

A good hypothesis specifies the change, the expected direction, the magnitude, and the reason.

### Control vs Treatment

- **Control**: the existing experience, unchanged. Serves as the baseline.
- **Treatment** (or **Variant**): the new experience you are testing.

An experiment can have one control and one or more treatments. With two variants (control + one treatment) it is called an A/B test. With more than two variants it is called an A/B/n test or multivariate test. The variants can be the combinations of several changes, as in a factorial experiment: see [Factorial experiments](../guides/user-guide.md#factorial-experiments).

### Statistical Significance

Statistical significance tells you whether a difference between control and treatment is larger than random noise would usually produce. It is expressed as a p-value: the probability of seeing results as extreme as these if there were no true effect.

- **p-value < 0.05**: a difference this large would appear less than 5% of the time if there were no true effect. Standard threshold for most experiments.
- **p-value < 0.01**: a difference this large would appear less than 1% of the time if there were no true effect. Use for high-stakes decisions.

A result is statistically significant when p < your chosen alpha threshold (usually 0.05).

A revenue, count, duration or custom metric's p-value comes from a permutation test of Welch's t statistic, so these rates hold when both variants have the same distribution (an A/A test), at every split measured, a lopsided split on zero-inflated, right-skewed revenue included. A variant that is no better but changes the shape of the values is not covered: see [Limitations](limitations.md#experiments-and-results) for what was measured. A running experiment's p-value near 0.05 can move by about ±0.015 between refreshes as data arrives, because each new count re-draws the permutations. With the same data, every request, process and day gives the same p-value.

**Important**: statistical significance does not tell you the effect is large or meaningful. Always check effect size alongside p-value.

### Decision Criteria

An experiment's decision criteria (beta) say in advance how it is judged: a **target effect**, the smallest lift worth shipping, or none, and a **minimum runtime** in days. With them, the results recommend shipping a treatment only once every check is met: the sample ratio matches the split, no guardrail is breached or unmeasured, the minimum runtime has passed, every variant has the primary metric's minimum sample size, and the treatment is significant with its estimate at or above the target. The target is not the minimum detectable effect, which sizes the planned sample. See [Decision criteria](../guides/user-guide.md#decision-criteria).

---

## Variants

A variant is one of the possible experiences in an experiment. A running experiment has at least two variants:

- **Control variant**: the baseline experience (usually what users see today)
- **Treatment variant(s)**: the new experience(s) you are testing

Each variant is assigned a **traffic weight** — the fraction of the experiment's enrolled users who will be shown that variant. The weights must add up to exactly 100%; anything else is refused with `422` ("Traffic allocations must sum to 100% (currently 90%)"). To keep users out of an experiment, use targeting rules, the global holdout, or its traffic coverage (beta).

### Variants vs Feature Flags

A feature flag controls access to a feature for a user. A variant controls which version of a feature a user sees within an experiment. Experiments are temporary; feature flags are often permanent configuration.

---

## Metrics

A metric is the measurable outcome you use to evaluate whether a variant is better or worse than the control.

### Metric Types

| Type | Description | Example |
|------|-------------|---------|
| **Conversion** | Binary: did the event happen or not? | Clicked button, completed checkout, signed up |
| **Revenue** | The amount on each user's events, as revenue per user | Order total sent as the `value` of `purchase` |
| **Count** | How many times each user sends the event, as events per user | Articles read: one `article_read` event each |
| **Duration** | Time each user spends, added up, as duration per user | Seconds watched sent as the `value` of `watch_session` |
| **Custom** | A number each user's events add up to, as value per user | Points sent as the `value` of `points_earned` |
| **Funnel** (beta) | Did the user do 2 to 6 events, in order? | Viewed an item, added it to the cart, bought it |

A conversion metric is analysed as the share of assigned users who sent its event. A revenue, count, duration or custom metric is analysed as its mean per assigned user, compared with a permutation test of Welch's t: for a count metric each user's value is the number of the metric's events they sent, whatever their `value`; for a revenue, duration or custom metric it is the total of those events' `value`; a user with none counts as 0. So a duration metric is time spent per assigned user, not the time one event takes. A funnel metric is analysed as the share of assigned users who did each step in order, and its last step is the metric's result. See [Limitations](limitations.md).

### Primary vs Secondary Metrics

Each experiment should have exactly one **primary metric** — the north star for your ship/no-ship decision. All other metrics are **secondary** and used to check for unexpected side effects.

Example: primary = checkout completion rate; secondary = cart abandonment rate, revenue per user, customer support contacts.

### Guardrail Metrics

A guardrail metric is a secondary metric that must not get worse by more than a threshold. A metric's guardrail (beta), set on the metric's row in the dashboard or through the API, is that threshold: `max_harm_percent`, a percentage of the control's value per user. The scheduler checks it while the experiment runs, and it alerts, or pauses the experiment, when a treatment is confidently worse than that. See [Guardrails](../guides/user-guide.md#guardrails-beta).

Example guardrail: "Support ticket rate must not increase by more than 5%": a lower-is-better metric with `max_harm_percent` 5.

---

## User Bucketing

User bucketing is the process of assigning each user to a variant. The platform uses consistent hash-based bucketing.

### Consistent Hash Assignment

The assignment is computed as a deterministic hash of `experiment_key + user_id`. This means:

- The same `user_id` always gets the same variant for a given experiment (sticky assignment). A person known by two ids, such as a visitor who signs in, is two users until your backend links the ids with `POST /api/v1/tracking/alias` (beta): see [Limitations](limitations.md).
- The API stores each assignment, and a user who already has one gets it back unchanged, even if the weights have changed since
- Sticky assignment survives server restarts, cache clears, and SDK reinitializations

The hash puts each user in one of 100 buckets, numbered 0 to 99, and the traffic weights divide the buckets between the variants in order: with 50% control and 50% treatment, buckets 0–49 get control and buckets 50–99 get treatment. A multi-armed bandit experiment places new users by the bandit's current weights instead.

### Why Consistent Bucketing Matters

Without consistent bucketing, a user could see the control variant on Monday and the treatment variant on Wednesday. This would contaminate your results and create a confusing user experience.

---

## Variant Weights vs Rollout Percentage

These two concepts are related but distinct:

### Variant Weights (Experiments)

An experiment's traffic coverage (beta) decides what share of eligible users is assigned, and the variant weights decide how they are split. Targeting rules, a mutual exclusion group and the global holdout also leave users out.

### Rollout Percentage (Feature Flags)

Rollout percentage is the fraction of users for whom a feature flag evaluates to `true` (enabled). A feature flag at 10% rollout means 10% of users see the feature and 90% do not.

Unlike variant weights, a rollout percentage is usually increased over time as confidence grows.

---

## Targeting Rules

Targeting rules define which users are eligible for an experiment, and which users a feature flag's rules turn on. In an experiment, a new user who does not match the rules is not assigned: the API answers with the control variant and `"assigned": false`, records no assignment, and the user does not count in the results. For a feature flag, a user no rule matches gets the flag's rollout percentage.

### Attribute-Based Rules

Rules are evaluated against user attributes that your application passes to the platform at evaluation time.

```text
country IN [US, CA, GB]
plan EQUALS premium
account_age_days GREATER_THAN 30
app_version SEMVER_GTE 3.0.0
email ENDS_WITH @company.com
```

### Combining Rules

Rules can be combined using AND (all must match), OR (at least one must match), and NOT (inverts the result).

```text
AND:
  country IN [US, CA]
  plan EQUALS enterprise
  account_age_days GREATER_THAN 14
```

This would target enterprise users in the US or Canada who have had their account for at least two weeks.

### Common Targeting Attributes

| Attribute | Type | Example |
|-----------|------|---------|
| `user_id` | string | Target a specific beta tester |
| `country` | string | Geographic targeting |
| `plan` | string | Subscription tier |
| `account_age_days` | number | Target new vs returning users |
| `app_version` | semver | Target specific app versions |
| `device_type` | string | Mobile vs desktop |
| `email` | string | Target internal users by domain |
| `tags` | array | A list of labels, such as beta or staff |

---

## Environments

An API key belongs to one flag environment, `production`, `staging` or `development`, and is answered that environment's feature flags. Experiments and event tracking run in production only. To test experiments in staging before they reach production users, run staging and production as separate deployments. [Flag environments](../feature-flags/environments.md) says how to configure, test and promote a flag in each.

### Staging vs Production deployments

| Deployment | Purpose |
|-------------|---------|
| **staging** | Test experiment logic, SDK integration, and targeting rules before launch |
| **production** | Live experiments and flags serving real users |

Each deployment has its own database, so its feature flag states and experiment assignments are its own. A feature flag that is 100% enabled in staging has no effect in production unless you also enable it there.

### Environment Variables

Your SDK client is initialized with an API key, which is stored in the database of the deployment it was created on, so a key created on staging is unknown to a separate production deployment. Use separate API keys for staging and production to prevent accidental cross-environment leakage.

---

## Glossary

| Term | Definition |
|------|-----------|
| **A/B test** | Experiment comparing two variants (control and treatment) |
| **A/B/n test** | Experiment comparing more than two variants |
| **Alpha (α)** | The significance threshold; probability of a false positive you are willing to accept (typically 0.05). For a revenue, count, duration or custom metric it holds when both variants have the same distribution (an A/A test), at every split measured; a variant that changes the shape of the values is not covered: see [Limitations](limitations.md#experiments-and-results) |
| **Bucketing** | The process of assigning users to variants |
| **Confidence interval** | Range of values within which the true effect size likely falls |
| **Control** | The baseline variant; typically the existing experience |
| **Conversion rate** | Fraction of users who completed a defined action |
| **Covariate** | In CUPED, the pre-experiment data used to adjust a result: here, whether the user sent the metric's event before being assigned |
| **CUPED** | Controlled-experiment Using Pre-Experiment Data; a variance reduction technique |
| **Decision criteria** | How an experiment's results are judged (beta): a target effect, or none, and a minimum runtime in days |
| **Effect size** | The magnitude of the difference between variants |
| **Experiment** | A controlled test that assigns users to variants and measures outcomes |
| **Feature flag** | A runtime configuration key that controls feature visibility |
| **Guardrail metric** | A secondary metric that must not get worse by more than a threshold, a percentage of the control's value; its guardrail (beta) alerts or pauses the experiment |
| **Holdout** | A percentage of new users kept out of all experiments, to compare with everyone else. Users already assigned keep their assignments, and feature flags ignore it |
| **Hypothesis** | A falsifiable statement predicting what will happen in an experiment and why |
| **MAB** | Multi-Armed Bandit; an adaptive experiment that shifts traffic toward better-performing variants |
| **MDE** | Minimum Detectable Effect; the smallest improvement worth measuring |
| **Metric** | A measurable outcome used to evaluate experiment results |
| **Minimum runtime** | The fewest whole calendar days an experiment with decision criteria runs before it can be decided, pauses included |
| **Mutual exclusion group** | A set of experiments configured so users are enrolled in at most one at a time |
| **p-value** | Probability of observing results as extreme as these if there were no true effect |
| **Primary metric** | The single metric that determines the ship/no-ship decision |
| **Rollout percentage** | Fraction of users for whom a feature flag is enabled |
| **Segment** | A subset of users defined by shared attributes |
| **Statistical significance** | p-value below the chosen alpha threshold |
| **Target effect** | The smallest lift worth shipping; with decision criteria, a treatment ships only when its estimate reaches it |
| **Targeting rule** | An attribute-based condition that determines experiment eligibility |
| **Traffic weight** | The share of an experiment's users a variant gets; the weights add up to 100% |
| **Treatment** | A non-control variant in an experiment |
| **Variant** | One of the possible experiences in an experiment |
