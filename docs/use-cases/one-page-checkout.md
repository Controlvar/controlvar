# One-page checkout: CUPED narrows the interval on a small sample

A storefront tests a one-page checkout against its three-step one on 516 shoppers: the plain
interval on Purchase crosses 0, the interval CUPED gives by taking each shopper's purchases in the
week before into account does not, and the product still says to keep testing.

App: ShopLab, the demo storefront that comes with Controlvar.

The steps below are the one-page-checkout journey, run nightly by CI on the stack
`./demo/setup-local.sh` starts, with its live traffic stopped
([the workflow](https://github.com/Controlvar/controlvar/blob/main/.github/workflows/docs-journeys.yml)).
Each step says what to do and what you will see.

## The problem

The storefront's checkout has three steps, and the growth team thinks some shoppers give up before
the last one. They want to know whether a one-page checkout lifts the share of shoppers who buy
once they begin checkout. Only those shoppers are in the test, so it is small, and many of them are
returning shoppers whose purchases in the week before say a lot about whether they buy now.

## Who runs it

- A growth PM designs the test and makes the decision.
- The storefront team builds the one-page checkout behind the experiment `shoplab_checkout_flow`;
  the storefront assigns a shopper when they begin checkout.
- An analyst reads the results, with and without CUPED.

## The design, and why

| Setting | Value | Why |
|---|---|---|
| Variants | `standard` (3 steps, the control) and `one_page`, 50/50 | the control is the checkout the storefront has |
| Primary metric | Purchase: the share of shoppers who begin checkout and buy (`purchase`) | what the change is meant to move |
| Secondary metric | Order value: each shopper's purchases added up, averaged over every shopper in the arm | a shorter checkout should not lower what shoppers spend |
| Analysis | 95% confidence; Fisher's exact test on Purchase, a permutation test of Welch's t on Order value | the product's tests for a share and for a mean |
| CUPED | on Purchase and Order value, both from each shopper's purchases in the 7 days before they were assigned | a returning shopper's recent purchases predict whether they buy now, so taking them into account narrows the interval |

## Before you start {#before-you-start}

Run `./demo/setup-local.sh` from the repository root, as the
[demo guide on GitHub](https://github.com/Controlvar/controlvar/blob/main/demo/DEMO_GUIDE.md)
describes. It starts the API on http://localhost:8000, the dashboard on http://localhost:3100 and
ShopLab on http://localhost:3200, seeds ShopLab with 14 days of history, and starts the demo's
traffic. This use case reads the checkout test with no live traffic, from a history plan of its
own, so first stop the traffic and seed ShopLab again without its history. From the repository
root:

```{.bash skip reason="demo: stops the demo's live traffic and seeds ShopLab again"}
./demo/quiet-local.sh
```

It stops the three traffic sources `./demo/setup-local.sh` started
(`demo/shoplab/simulator/traffic.py`, `demo/streampulse/simulator/traffic.py` and
`backend/scripts/simulate_live_events.py`), checks that none is still running, and seeds ShopLab
again without its history and with the same app key, which the open storefront reads. The API, the
dashboard and the apps keep running.

You will see `No live traffic is running, and ShopLab is seeded again without its history.`

## Steps

### 1. Write the history plan {#plan}

*Your backend*

The traffic generator writes 14 days of the storefront's traffic to a file, from its
`checkout-returning` scenario at seed 1, and sends nothing:

```{.bash skip reason="demo: writes the checkout test's history plan"}
python demo/shoplab/simulator/traffic.py --scenario checkout-returning --seed 1 --backfill-days 14 --plan-out /tmp/shoplab-checkout-plan.jsonl
```

You will see `12099 assignments and 43494 events, scenario checkout-returning, seed 1, 14 days from 2026-01-05`.

Apart from the time it was written, the plan is the same on every run and every machine: it is made
on a fixed calendar whose day 0 is Monday 5 January 2026.

### 2. Load it {#load}

*Your backend*

Load the plan with the history loader, which is for a development database only:

```{.bash skip reason="demo: loads the history plan into the demo's database"}
python backend/scripts/load_demo_history.py --plan /tmp/shoplab-checkout-plan.jsonl
```

It moves every time in the plan by whole weeks, so that the plan's last day is yesterday (UTC) or
up to six days before it, and loads it in one transaction. It refuses an experiment that already
has assignments, which is why ShopLab was seeded again without its history first.

You will see `516 assignments, 1862 events (exposures included)` for the checkout test and
`untagged history: 244 events`.

### 3. Pause the experiment {#pause}

*Your backend*

Find the experiment with `GET /api/v1/experiments/?search=3%20steps%20vs%20one%20page` and pause
it with `POST /api/v1/experiments/{id}/pause`, with its `id`, each with the demo administrator's
token: [Quick Start step 2](../getting-started/quick-start.md#step-2-log-in) shows how to get one.
The demo administrator is admin@demo.com, with the password Demo1234!.

Pausing clears its cached results, and nothing visits the checkout after the plan, so every step
below reads one frozen state.

You will see the experiment `paused`.

### 4. Check it against the answer key {#check}

*Your backend*

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/one-page-checkout.toml --moment frozen --api-url http://localhost:8000 --profile full --plan /tmp/shoplab-checkout-plan.jsonl
```

The answer key's `frozen` moment computes what the results must say from the plan, with copies of
the statistics written from the documentation rather than from the product, and reads the results
uncached.

You will see one line per row of the key and `3 of 3 assertions passed`: Purchase, Order value and
CUPED on Purchase.

### 5. Open the results {#overview}

*Dashboard*

Open http://localhost:3100/login, fill in Email and Password with the demo administrator's, press
Sign in, then open http://localhost:3100/results/{id}, with the experiment's `id` from step 3.

You will see `Continue Testing` and
`No statistically significant difference on Purchase yet (516 users assigned).`, and on the
Overview tab:

| Metric | Variant | Users | Value | Change from the control, 95% interval |
|---|---|---|---|---|
| Purchase | `standard` | 251 | 56.97%, 143 bought | |
| Purchase | `one_page` | 265 | 64.53%, 171 bought | +7.56 points (+13.3%), −0.86 to +15.84 points |
| Order value | `standard` | 251 | 51.92 | |
| Order value | `one_page` | 265 | 77.88 | +25.96, −6.77 to +58.70 |

Purchase is not significant (p = 0.087). Order value is marked significant, with a p-value of about
0.03.

### 6. Open the CUPED tab {#cuped}

*Dashboard*

Press the CUPED (beta) tab.

You will see Purchase with CUPED: `one_page` at 64.85% against `standard` at 56.63%, a change of
+8.22 points with a 95% interval of +0.73 to +15.72 points, 20.8% variance reduction, 33.1% of
users with history, and significant (p = 0.032). Order value is adjusted too, as a mean per user:
a change of +26.90 per user with a 95% interval of −5.27 to +59.07, 2.6% variance reduction, and
not significant (p = 0.101).

### 7. Break it down by device {#devices}

*Your backend*

Read the results by the shopper's device with
`GET /api/v1/results/{id}?breakdown=device&use_cache=false`. The dashboard's Breakdowns tab offers
Platform, Country and User Tier; the traffic generator assigns each shopper with their device as
`device` in the context, which the API breaks down by name.

You will see three segments, and the warning that the difference varies between them by more than
chance usually produces:

| Device | `standard` bought | `one_page` bought |
|---|---|---|
| desktop | 84 of 141 | 87 of 150 |
| mobile | 53 of 93 | 71 of 97 |
| tablet | 6 of 17 | 13 of 18 |

None is significant at the breakdown's threshold of 0.0167, which is 0.05 divided by the three
segments.

## How the demo's traffic was generated {#traffic}

The traffic generator's `checkout-returning` scenario (`demo/shoplab/simulator/scenarios.py`)
brings 4,000 visitors over 14 days through the storefront, each assigned to the experiments of the
pages they reach, so only those who begin checkout are in this test. Its history plan leaves out
the demo's global holdout, 2% of users.

| What the scenario plants | Value |
|---|---|
| Shoppers who begin checkout and buy | `standard` 59.5%, `one_page` 66% |
| Returning shoppers with purchases 1 to 6.5 days before they begin checkout | 95% of those who buy now and 24% of those who do not (`standard`); 90.4% and 19.4% (`one_page`) |
| Those purchases | 1, 2 or 3 of them, weighted 70%, 20% and 10% |
| Orders | 85 at the median; one order in 200 is worth 50 times that |

The two arms' chances of history are chosen so that the history says nothing about the arm: it
goes with buying, as a habit formed before the test would. The generator draws each shopper's
device on its own, and the checkout's rates do not depend on it.

At seed 1, CUPED's interval on Purchase excludes 0 and the plain one crosses it. Both hold together
in 16 of seeds 1-200; the values were chosen so seed 1 shows the case. In your app, real traffic
replaces all of this.

## Read the result and decide {#decide}

Read them in this order:

- **The sample ratio.** The check finds no mismatch at the p < 0.001 threshold (p = 0.54), so the
  comparison can be read.
- **Purchase, without CUPED.** `one_page` is +7.6 points (+13.3%) above `standard`, but the 95%
  interval runs from −0.86 to +15.84 points: it crosses 0, and p = 0.087.
- **Purchase, with CUPED.** Taking each shopper's purchases in the 7 days before into account moves
  the change to +8.22 points and the interval to +0.73 to +15.72: it excludes 0, and p = 0.032.
  The CUPED interval is about 10% narrower: 14.99 points wide against 16.70. It narrows because a
  third of the shoppers (33.1%) had such history, and having it goes with buying. At most seeds of
  this scenario the pair does not appear, so this is not what CUPED usually does to the decision.
- **Order value.** `one_page` is +25.96 per shopper, with an interval of −6.77 to +58.70 that
  crosses 0, yet it is marked significant, with a p-value of about 0.03. One order of 4,250.00 is
  in `one_page`, and it alone adds 16.04 to that arm's average. That order widens Welch's interval,
  while the p-value comes from a permutation test that shuffles the users between the arms, and for
  a mean the two can disagree
  ([Limitations](../getting-started/limitations.md#experiments-and-results)). The permutation
  test's draws are seeded by the metric's and the variants' ids, so the p-value moves by up to about
  0.01 each time ShopLab is seeded again; the interval does not. Order value is a secondary
  metric, and one order carries most of its difference.
- **Devices.** The breakdown flags that the change differs between devices, and none of the three
  is significant at its threshold. The generator gives every device the same rates, so here the
  difference is chance: a breakdown is a lead to test again, not a result.
- **The recommendation.** `Continue Testing`: the recommendation reads Purchase without CUPED, and
  the Bayesian analysis reads the same unadjusted data. Purchase needs 2,000 users in each arm, and
  each arm has under 300, so with this few the product would say to keep testing even if the plain
  result were significant. The Bayesian analysis's draws change with the experiment and the day, so
  this guide quotes none of its numbers.

The growth PM decides to keep the experiment running and writes why in its Notes
([Notes and learnings](../guides/user-guide.md#notes-and-learnings)): CUPED's interval on Purchase
excludes 0 at this sample and the plain one does not, each arm is far below the 2,000 users
Purchase needs, and Order value's difference rests on one order.

## Pitfalls {#pitfalls}

- CUPED needs history from before each user's assignment: an event the server received after a
  user was assigned does not count for that user. See
  [Sending pre-experiment history](../api/cuped.md#sending-pre-experiment-history).
- The recommendation and the Bayesian analysis read the results without CUPED, so a narrower CUPED
  interval does not change the recommendation.
- One very large order moves a revenue metric's mean and widens its interval. Winsorization would
  cap each user's total, but only in an experiment whose method is winsorization instead of
  CUPED, so this one caps nothing
  ([Limitations](../getting-started/limitations.md#experiments-and-results)).
- A paused experiment's results are kept for a day once computed: read `/results` with
  `use_cache=false` if its data changed after it was paused.

## What this use case covers {#covered}

- CUPED on a conversion metric and a revenue metric ([CUPED](../api/cuped.md)).
- A conversion metric's interval, Newcombe's from each variant's Wilson interval, and a revenue
  metric's, Welch's ([API endpoints](../api/endpoints.md)).
- A breakdown by a context attribute through the API.
- A decision written in the experiment's Notes.

Not covered:

- A live tail: this use case reads the history alone, and visitors arriving after it would move the
  intervals.
- A flag for the checkout: ShopLab's checkout test has no flag, so nothing is rolled out here.
- A recording of these steps.
