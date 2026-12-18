# Landing page split test: a newsletter list made after launch biases the comparison

A growth team tests a redesigned landing page as a split URL test on 4,286 visitors: the test
passes its sample ratio check and the redesign brings more newsletter signups, but inside the
newsletter list marketing uploads afterwards the split no longer matches, because the redesign
made more of the subscribers.

App: ShopLab, the demo storefront that comes with Controlvar.

The steps below are the landing-page-split-test journey, run nightly by CI on the stack
`./demo/setup-local.sh` starts, with its live traffic stopped
([the workflow](https://github.com/Controlvar/controlvar/blob/main/.github/workflows/docs-journeys.yml)).
Each step says what to do and what you will see.

## The problem

The storefront's landing page, `/promo`, leads with an offer and puts its newsletter signup box
below it. The growth team thinks a redesign that puts the signup box first, `/promo-b`, will bring
more newsletter signups. Two weeks in, marketing wants to know how its newsletter subscribers
responded, and uploads its list to see.

## Who runs it

- A growth PM designs the test and makes the decision.
- A developer builds the redesign at `/promo-b` and the split on ShopLab's server: when a visitor
  asks for `/promo`, the server asks Controlvar for the visitor's variant and sends a visitor in
  the redesign to `/promo-b`.
- Marketing exports its newsletter list and uploads it as a saved segment.

## The design, and why

| Setting | Value | Why |
|---|---|---|
| Type | Split URL: `control` at `/promo`, `redesign` at `/promo-b` | the redesign is a page of its own, so the server sends each visitor to their variant's page |
| Variants | `control` (the offer first) and `redesign` (the signup box first), 50/50 | the control is the page the storefront has |
| Primary metric | Newsletter signup: the share of visitors who subscribe (`newsletter_signup`) | what the redesign is meant to move |
| Analysis | 95% confidence; Fisher's exact test on Newsletter signup | the product's test for a share |
| Length | 14 days | two full weeks, weekdays and weekends alike |

## Before you start {#before-you-start}

Run `./demo/setup-local.sh` from the repository root, as the
[demo guide on GitHub](https://github.com/Controlvar/controlvar/blob/main/demo/DEMO_GUIDE.md)
describes. It starts the API on http://localhost:8000, the dashboard on http://localhost:3100 and
ShopLab on http://localhost:3200, and starts the demo's traffic. Split URL testing needs the full
profile, which the demo runs. This use case reads the landing page test with no live traffic, from
a history plan of its own, so first stop the traffic and seed ShopLab again without its history.
From the repository root:

```{.bash skip reason="demo: stops the demo's live traffic and seeds ShopLab again"}
./demo/quiet-local.sh
```

It stops the three traffic sources `./demo/setup-local.sh` started
(`demo/shoplab/simulator/traffic.py`, `demo/streampulse/simulator/traffic.py` and
`backend/scripts/simulate_live_events.py`), checks that none is still running, and seeds ShopLab
again without its history and with the same app key. The API, the dashboard and the apps keep
running.

You will see `No live traffic is running, and ShopLab is seeded again without its history.`

## Steps

### 1. Create and start the experiment {#create}

*Your backend*

In the dashboard, the new-experiment form offers **Split URL** and asks for each variant's page
([Split URL testing](../api/split-url.md)). Here the experiment is created with the API, with the
demo administrator's token: admin@demo.com, with the password Demo1234!. Its key is
`shoplab_landing_page`, its variants are named as the URL variants, each with half the traffic,
and both pages are on ShopLab's own origin:

```{.bash skip reason="demo: creates and starts the landing page test on the demo stack"}
TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
EXP_ID="$(curl -s -X POST localhost:8000/api/v1/experiments/ -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"name": "ShopLab: Landing page redesign", "key": "shoplab_landing_page", "experiment_type": "split_url", "variants": [{"name": "control", "is_control": true, "traffic_allocation": 50}, {"name": "redesign", "is_control": false, "traffic_allocation": 50}], "metrics": [{"name": "Newsletter signup", "event_name": "newsletter_signup", "metric_type": "conversion", "is_primary": true}], "split_url_config": {"variants": [{"name": "control", "url": "http://localhost:3200/promo", "traffic_allocation": 50}, {"name": "redesign", "url": "http://localhost:3200/promo-b", "traffic_allocation": 50}]}}' | jq -r .id)"
curl -s -X POST "localhost:8000/api/v1/experiments/$EXP_ID/start" -H "Authorization: Bearer $TOKEN" | jq -r '.key + " " + .status'
```

You will see `shoplab_landing_page active`.

### 2. What a visitor sees {#visitor}

*App (ShopLab)*

With the test active and `CONTROLVAR_SERVER_API_KEY` set for ShopLab (its
[README](https://github.com/Controlvar/controlvar/blob/main/demo/shoplab/README.md) says how), a
visitor who opens http://localhost:3200/promo is split on ShopLab's server. A visitor in `control`
stays on `/promo`, which shows the offer, then the signup box. A visitor in `redesign` is sent to
`/promo-b`, which shows the signup box first. Pressing Subscribe counts `newsletter_signup` for the
test, for that visitor.

This use case sends no visitor through the page: its traffic is a history plan, so every number
below can be checked.

### 3. Write the history plan {#plan}

*Your backend*

The traffic generator writes 14 days of the landing page's traffic to a file, from its
`landing-newsletter` scenario at seed 1, and sends nothing:

```{.bash skip reason="demo: writes the landing page test's history plan"}
python demo/shoplab/simulator/traffic.py --scenario landing-newsletter --seed 1 --backfill-days 14 --plan-out /tmp/shoplab-landing-plan.jsonl
```

You will see `4286 assignments and 413 events, scenario landing-newsletter, seed 1, 14 days from 2026-01-05`.

Apart from the time it was written, the plan is the same on every run and every machine: it is made
on a fixed calendar whose day 0 is Monday 5 January 2026.

### 4. Load it {#load}

*Your backend*

Load the plan with the history loader, which is for a development database only:

```{.bash skip reason="demo: loads the history plan into the demo's database"}
python backend/scripts/load_demo_history.py --plan /tmp/shoplab-landing-plan.jsonl
```

It writes each visitor's assignment and exposure as the split URL assign route does, and each
signup as an event of the test, and moves every time in the plan by whole weeks, so that the plan's
last day is yesterday (UTC) or up to six days before it. It refuses an experiment that already has
assignments, so it runs once per experiment.

You will see `4286 assignments, 4699 events (exposures included)` for the landing page test and
`untagged history: 0 events`.

### 5. Upload the newsletter list {#list}

*Your backend*

Marketing's list is the visitors who subscribed. In the demo they are the plan's visitors with a
`newsletter_signup`; in your app, export it from your newsletter tool, one user ID per subscriber,
exactly the user ID your app sends when it assigns them. This creates the ID-list segment
"Newsletter subscribers" and adds them:

```{.bash skip reason="demo: uploads the plan's signups as an ID-list segment"}
TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
SEGMENT_ID="$(curl -s -X POST localhost:8000/api/v1/segments -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"name": "Newsletter subscribers", "kind": "id_list"}' | jq -r .id)"
jq -c -s '{add: ([.[] | select(.kind == "event" and .name == "newsletter_signup") | .user] | unique)}' /tmp/shoplab-landing-plan.jsonl | curl -s -X POST "localhost:8000/api/v1/segments/$SEGMENT_ID/members" -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d @- | jq -c .
```

You will see `{"added":413,"already_members":0,"member_count":413}`.

### 6. Pause the experiment {#pause}

*Your backend*

Find the experiment by a fragment of its name and pause it:

```{.bash skip reason="demo: pauses the landing page test on the demo stack"}
TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
EXP_ID="$(curl -s 'localhost:8000/api/v1/experiments/?search=Landing%20page%20redesign' -H "Authorization: Bearer $TOKEN" | jq -r '.items[] | select(.key == "shoplab_landing_page") | .id')"
curl -s -X POST "localhost:8000/api/v1/experiments/$EXP_ID/pause" -H "Authorization: Bearer $TOKEN" | jq -r '.key + " " + .status'
```

A paused split URL test serves every visitor the page they asked for and records nothing, and
pausing clears its cached results, so every step below reads one frozen state.

You will see `shoplab_landing_page paused`.

### 7. Check it against the answer key {#check}

*Your backend*

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/landing-page-split-test.toml --moment frozen --api-url http://localhost:8000 --profile full --plan /tmp/shoplab-landing-plan.jsonl
```

The answer key's `frozen` moment computes what the results must say from the plan, with copies of
the statistics written from the documentation rather than from the product, reads the results
uncached, and finds the list by its name.

You will see one line per row of the key and `3 of 3 assertions passed`: Newsletter signup, the
sample ratio check for all users, and the results for Newsletter subscribers.

### 8. Open the results {#overview}

*Dashboard*

Open http://localhost:3100/results/{id}, with the experiment's `id` (the search in step 6 gives
it). The dashboard asks you to sign in first: fill in Email and Password with the demo
administrator's and press Sign in, and it opens the results.

You will see `Ship Variant ✓` with its reason,
`redesign shows 78.6% improvement on Newsletter signup (p=0.0000).`, then
`Sample ratio check passed: the traffic split matches the allocation (p = 0.67).`, and on the
Overview tab:

| Variant | Visitors | Signed up | Change from the control, 95% interval |
|---|---|---|---|
| `control` | 2,129 | 6.90%, 147 | |
| `redesign` | 2,157 | 12.33%, 266 | +5.43 points (+78.6%), +3.67 to +7.19 points |

### 9. Show the results for the newsletter list {#segment}

*Dashboard*

In **Show results for**, above the summary card, choose Newsletter subscribers.

You will see `Exploratory: Newsletter subscribers only`, then
`Sample ratio check for all users passed: the traffic split matches the allocation (p = 0.67).`,
and inside the list
`Inside Newsletter subscribers, the traffic split does not match the allocation.`, with
`control: 147 users (expected 207)` and `redesign: 266 users (expected 207)`. The card shows
Exploratory in place of a recommendation.

## How the demo's traffic was generated {#traffic}

The traffic generator's `landing-newsletter` scenario (`demo/shoplab/simulator/scenarios.py`)
brings about 4,400 visitors over 14 days to the landing page. Each is assigned as they arrive, as
the split URL assign route assigns them, and the history plan leaves out the demo's global
holdout, 2% of users.

| What the scenario plants | Value |
|---|---|
| Split | `control` 50%, `redesign` 50% |
| Visitors who sign up for the newsletter | `control` 8%, `redesign` 14% |
| When they sign up | as the visit ends, 5 to 300 seconds after they arrive |

At seed 1, 4,363 visitors arrive, 77 of them are held out, and 4,286 are assigned. Nothing in the
scenario depends on the arm except the signup rate.

At seed 1, the sample ratio check passes for all users and fails inside the newsletter list. Both
hold, with at least 2,000 visitors in each arm, in 199 of seeds 1-200; seed 1 is the lowest. In
your app, real traffic replaces all of this.

## Read the result and decide {#decide}

Read them in this order:

- **The sample ratio, for all users.** The whole test passes its sample ratio check. 2,129 and
  2,157 visitors against 50/50 give p = 0.67, so the comparison can be read.
- **Newsletter signup.** `redesign` signs up 12.33% of its visitors against 6.90% for `control`:
  +5.43 points (+78.6%), with a 95% interval of +3.67 to +7.19 points, and p < 0.001. The
  recommendation is `Ship Variant ✓`, for the reason
  `redesign shows 78.6% improvement on Newsletter signup (p=0.0000).`
- **Newsletter subscribers.** Under **Show results for**, the card says Exploratory, and the
  sample ratio check for all users still passes. Inside the list it does not: 147 `control` and
  266 `redesign` subscribers, where a 50/50 split expects about 207 of each, p < 0.001. The notice
  names two causes: the list depends on something the experiment changed, or assignment or
  tracking fails for these users.
- **Why.** The way the list was made points to the first. It is made of signups, and the
  redesign's signup box made more subscribers, so the list is partly a result of the variant: its
  two sides are different people, and comparing them compares the arms on an outcome of the test.
  The check for all users gives no sign of a fault in the assignment.

The growth PM decides on the results for all users: the redesign brings more newsletter signups,
and the list's results are not used. From then on the team slices a test only by what was known
when each visitor was assigned, and confirms a finding about one group with a test that targets it.

## Pitfalls {#pitfalls}

- A list made after launch from something the test could change, such as a newsletter list, the
  buyers or the most active users, biases the comparison
  ([Results for one saved segment](../api/dimensional-analysis.md#results-for-one-saved-segment)).
- Results for a segment are exploratory: the correction covers the comparisons inside it, not the
  choice of segment, so read them for questions, never for the decision.
- These steps run once per demo stack: a second create answers `409`, because the key
  `shoplab_landing_page` is taken, and the loader refuses an experiment that already has
  assignments.
- A list is read when the results are: uploaded before the history is loaded, it shows that none of
  its IDs is assigned, and read after the load, it is counted.
- Results for a saved segment are in beta.

## What this use case covers {#covered}

- A split URL test created and started with the API ([Split URL testing](../api/split-url.md)).
- An ID-list segment, and the experiment's results for its members (beta)
  ([Results for one saved segment](../api/dimensional-analysis.md#results-for-one-saved-segment)).
- The sample ratio check, for all users and inside a saved segment
  ([Sample Ratio Check](../guides/user-guide.md#sample-ratio-check)).

Not covered:

- Live traffic through `/promo`: the history plan stands in for it, so no visitor is redirected
  here.
- A sample ratio mismatch for all users.
- An uneven split.
- A recording of these steps.
