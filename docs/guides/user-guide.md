---
title: User Guide, running experiments and feature flags
description: "A guide for product managers, experimenters and analysts: create, run and read experiments and feature flags, and use the advanced statistical methods (some beta)."
---

# User Guide

Guide for product managers, experimenters, and analysts using Controlvar.

---

## Accessing the Platform

You'll need an account with one of the following roles:

| Role | What You Can Do |
|------|----------------|
| **ADMIN** | Create, change, schedule and delete any experiment ([which actions have a screen](dashboard-and-api.md)); create and manage any feature flag |
| **DEVELOPER** | Create, change, schedule and delete any experiment ([which actions have a screen](dashboard-and-api.md)); create and manage any feature flag |
| **ANALYST** | View all experiments, results, and reports, and every feature flag, and change no experiment or flag; like every role, create an API key, which writes tracking data |
| **VIEWER** | View every experiment and its results, and every feature flag, and change no experiment or flag; like every role, create an API key, which writes tracking data |

The ADMIN role does not, by itself, open the dashboard's Users, API Keys, Safety settings
or Roles pages, manage user accounts, or change a flag's per-flag safety config or roll it
back: those need the separate, superuser account flag (`is_superuser`), which an ADMIN account
may or may not have. Through the API, the ADMIN role alone may manage other users' API keys and
custom Roles ([details](../rbac/README.md)). A superuser can do all of the above regardless of role. Contact your platform admin
to request access, a role change, or superuser access.

### What the dashboard does not do yet

[What the dashboard does, and what is API only](dashboard-and-api.md) lists, row by row, what
has a screen and what works through the API only, with the guide for each.

### Request time-outs

The dashboard gives up on a request when the API has not started to answer within 30 seconds:
120 seconds for results, for the audit-log export and for warehouse connection and source
checks, and 31 minutes for a warehouse preview. A read that times out says the API did not
answer. A change that times out says the request may or may not have been carried out, because
the API may still finish it: reload the page and check before you try again.

Two things the deadline does not cover. First, it ends when the API starts to answer, so a
response that begins and then stalls while its body arrives (a download or export that stops
partway) is not timed out, and the page can keep waiting. Second, only the places that were
checked show the time-out wording: some other error messages put the underlying message inside
their own fixed sentence, so a time-out there can read as an ordinary failure. User deletion is
fixed; the others were not audited one by one.

If you raise `WAREHOUSE_MAX_QUERY_TIMEOUT_SECONDS` above 1800, the dashboard still gives up on a
warehouse preview after 31 minutes.

---

## Experiments

### Creating an Experiment

**Experiments → + New Experiment** opens *guided setup*, five short steps. Your answers
stay in this browser tab until you press **Create Experiment**; reloading starts over.
If you prefer every field on one page, choose **Use the single-page form (advanced)** —
your answers carry over.

**Step 1: Type**

Choose **A/B Test**, **Multivariate** or **Bandit**; a bandit also asks for its **Optimization
algorithm**. In the full profile, **Split URL** is offered after them, and asks for each
variant's page on the Variants step. **Visual**, offered last, asks only for a name and a page
of your site, then opens the visual editor on that page
([Guided experiment builder](experiment-wizard.md)).

**Step 2: Details**

- **Name**: Descriptive name, e.g., "Homepage CTA Button Color Q1 2026"
- **Key**: generated from the name until you edit it, e.g., `homepage_cta_button_color_q1_2026` — your code passes this as `experiment_key`
- **Description**: Background context, links to design doc, Jira ticket
- **Hypothesis**: "Changing the CTA button from blue to green will increase click-through rate by 10%"

Then choose what to measure. Mark one metric as the **primary metric** (the one you decide
on); any others are tracked alongside it.

A conversion metric's results report the share of users who sent the metric's event; a revenue,
count, duration or custom metric's report its mean per assigned user. A **Funnel (beta)** metric's
report the share of assigned users who did each of its steps in order.

The metric's **event name** must match exactly what your engineers track in code (e.g., `checkout_complete`).

For a funnel, type an event name for each step in its place, 2 to 6 of them, in order: **+ Add step**
adds one. A funnel takes no guardrail, and cannot be a bandit's primary metric. The dashboard also
refuses a funnel as the primary metric with sequential testing on.

Each metric has an optional **Conversion window in hours (beta, optional)**. Blank sends none; a
whole number from 1 to 8,760 is sent as the metric's `conversion_window_hours`, and the help under
the box says it in days too, so 168 reads *7 days (168 hours)*. Anything else is refused, naming the
metric, and the box takes focus.

Or add a metric from the [metric library](#metric-library-beta), which copies one you defined once.

**Step 3: Variants**

Every experiment needs a control; mark one variant as it:

| Variant | Is Control | Traffic % |
|---------|-----------|-----------|
| Control (Blue Button) | ✅ | 50% |
| Treatment (Green Button) | — | 50% |

The traffic split must add up to exactly 100%.

For multivariate tests, add more variants:

| Variant | Is Control | Traffic % |
|---------|-----------|-----------|
| Control | ✅ | 34% |
| Green Button | — | 33% |
| Red Button | — | 33% |

To test several changes together, such as a colour and a text, see
[Factorial experiments](#factorial-experiments).

Each variant can also carry a **configuration**: a JSON object your app receives with the
assignment, so code can read values instead of branching on the variant's name. Open
**Configuration (JSON, optional)** under the variant and type an object, for example:

```json
{"button_color": "green", "button_text": "Buy now"}
```

Leave it empty when the variant name is enough; the variant then has no configuration (`null`,
not `{}`). The form refuses anything that is not a JSON object, such as a list, a string or text
that does not parse, and shows the problem under the field; **Next** and **Create Experiment**
open the field and move to it. The dashboard accepts up to 16,384 bytes (UTF-8) per
configuration; the API accepts larger ones. `POST /api/v1/tracking/assign`, which the SDKs
call, returns the configuration as saved, and the experiment's page shows it in the variants
table.

Only want to test on specific users? Add targeting rules on the same step:

- Country is in [US, CA]
- Subscription plan is "premium"
- Account age is greater than 30 days

Users who don't match targeting rules are excluded from the experiment entirely.

Every condition needs an attribute, an operator and (for most operators) a value. If one is
missing, **Create Experiment** stops and the problem is shown beside the targeting rules; a
condition the server cannot apply is reported there too.

**Step 4: How results will be judged, and an estimate**

First, **How results will be judged**. These two settings are saved with the experiment and
cannot be changed after it starts:

- **Confidence level**: 90%, 95% (recommended) or 99%. At 95%, a variant is significant when
  its p-value is below 0.05.
- **Correction for several variants**: Benjamini-Hochberg (recommended), Bonferroni (stricter)
  or None. It only matters with three or more variants, or for a funnel metric, whose steps
  are corrected together: each extra variant or step is another chance for one to look like a
  winner by luck. Benjamini-Hochberg keeps the share of false winners
  among the variants called significant at about 5% (at 95% confidence); Bonferroni keeps the
  chance of even one false winner at 5% and needs more users. The correction applies to the
  variants of each metric (and the steps of a funnel), not across metrics.

Below them, **Also analyse the primary metric with Bayesian statistics** is off by default. Turned
on, the results also carry a Bayesian analysis of the primary metric (the probability that each
variant is the best); the frequentist results and the recommendation do not change. Under it,
**Advanced Bayesian settings** opens to the prior alpha, prior beta, loss threshold and credible
level, each at its default (1.0, 1.0, 0.001 and 0.95); they are sent only when one of them is
changed. A value the API would refuse is named under its field, and nothing is created until it
is fixed. Like the two settings above, Bayesian analysis and its settings are saved with the
experiment and cannot be changed after it starts. For what each setting does, see
[Bayesian analysis](../api/bayesian.md).

The single-page form has the same settings in a collapsed **Analysis settings** section,
whose title shows the current values.

After them, **Decision criteria (beta)** sets the experiment's
[decision criteria](#decision-criteria), saved with it and fixed once it starts:

- **Smallest lift worth shipping (%)**: the target, empty by default. Empty, any significant
  improvement can ship once the other checks are met. Set, a variant ships when it is significant
  and its measured lift reaches it. A variant whose true lift is exactly this ships about half the
  time however long the test runs, so set it below the lift you expect.
- **Run for at least (days)**: 7 by default; whole calendar days from the start, pauses included,
  from 0 to 365.

The metrics' guardrails are listed under them, read-only, or None. **Next** refuses a value the API
would refuse, at its field. A bandit has no decision criteria, and a line says so. The single-page
form shows the same fields in a section of their own.

Then **Activation event (optional, beta)**: an event name, or empty to count every assigned user.
With one, the results count only the users who sent it, from their first one. Pick an event users
send before they can see the change; [Activation event](how-events-count.md#activation-event) says
why. An event one of the metrics counts is refused at the field, and a bandit has none. It is saved
with the experiment and fixed once it starts; on a draft, the experiment's page changes or removes
it.

Then, optionally, the estimate. Enter your baseline conversion rate and the smallest change
worth detecting — a *relative* change, so 5% on a 12% baseline means 12% → 12.6% — and press
**Calculate estimate**. With two variants, at 80% power and 95% confidence that example needs 47,036 users per
variant. Add your daily users to see roughly how many days that takes. The smallest change
worth detecting (the minimum detectable effect) is saved with the experiment, and the results
page's **Planned sample** plans for it; leave it blank and the results page plans for 5%. An
effect below 0.1%, or of 100% or more, cannot be saved, and **Next** says so. The rest of the
estimate is a guide and is not saved: the results page plans from the control variant's own
conversion rate, at 80% power. For a revenue, count, duration or custom primary metric, the
results page plans from the control's mean and standard deviation per assigned user instead,
and the estimate says that it plans a conversion rate. The estimate plans at 1 − the confidence
level and uses the correction chosen above, as the results page's **Sample Size** tab does. With three or more
variants and Bonferroni or Benjamini-Hochberg, each comparison with the control is planned at
that level ÷ (variants − 1): with three variants the example needs 56,961 users per variant.
With None, each comparison is planned at the full level, the same as the results.
Benjamini-Hochberg is planned at the same level as Bonferroni and gives the same estimate.
That is cautious: Benjamini-Hochberg finds every winner Bonferroni finds, so it may need fewer
users. For a funnel primary metric with a correction, the estimate does not allow for the
correction across the funnel's steps, so a funnel can need more users than shown.

**Step 5: Review and create**

Check the summary, including each variant's configuration and the **Analysis** row (for example
"95% confidence · Benjamini-Hochberg correction", with "· Bayesian analysis on" when it is on),
use **Edit** to go back to any step, then press **Create Experiment**.
The **Sample size** row says exactly what is saved: the minimum detectable effect, if you
entered one, and nothing else from the estimate.
The **Decision criteria** row says the criteria in one sentence, for example "At least 7 days; no
target: any significant improvement on Conversion can ship once the other checks are met." for a
primary metric named Conversion.
The experiment is created as a draft and you land on its page. If the server's answer did not
carry the decision criteria sent, the draft's page says they were not saved.

**Then: start the experiment**

Click **Start** on the experiment's page. The status changes to `ACTIVE`.

You can also schedule automatic start and end dates. On a draft's page, **Schedule** opens a
**Start** and an **End (optional)** picker in your browser's time zone, and shows under each
the time it will be saved as, in your zone and in UTC. **Save dates** sends only the dates you
changed, and **Remove** clears one. The page refuses a start or an end in the past, and an end
less than an hour after the start, before it sends anything. Through the API, this is
`PUT /api/v1/experiments/{experiment_id}/schedule`,
on a `DRAFT` experiment, with the token of a user who may change experiments, such as an
ADMIN or DEVELOPER. The experiment activates at
`start_date` and completes at `end_date`, which must be at least an hour later. The scheduler
checks every 15 minutes by default (`EXPERIMENT_SCHEDULER_INTERVAL_MINUTES`), so it can start
or complete up to that much later. A draft that
is not ready to start (it needs two variants, a control and a metric, a visual experiment
needs page changes in a variant, and a split URL experiment needs a valid `split_url_config`)
stays a draft until it is. A date you leave out of the request is left as it is, and `null` clears it. A date written without a
UTC offset is read in `time_zone`, an IANA name such as `America/Los_Angeles` (default
`UTC`); a date with an offset, like the ones below, keeps it. Dates are stored in UTC.
The experiment's page shows these dates in your browser's time zone, as "Starts" and "Ends"
until the experiment has started or ended, then as "Started" and "Ended", and as "Start date"
and "End date" once it is archived.
Clicking **Start** before the scheduled start starts the experiment right away: its start date
becomes the time you clicked, and a scheduled end date is kept.

```{.bash skip reason="server: needs a running API, a signed-in token in TOKEN and a draft experiment's id in EXPERIMENT_ID"}
curl -s -X PUT "localhost:8000/api/v1/experiments/$EXPERIMENT_ID/schedule" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"start_date": "2026-11-02T09:00:00Z", "end_date": "2026-11-16T09:00:00Z"}'
```

### Metric library (beta)

The metric library holds metrics you define once and pick when you create an experiment. **Experiments → Metric library** lists them, each with the number of experiments that use it.

**New library metric** asks for a name, an optional description, the event name (for a funnel, its steps), the type, whether lower is better, and an optional conversion window. In the metrics step of guided setup, in the single-page form, and in a draft's **Edit variants and metrics**, **Add a metric from the library** loads the library when you press it and adds the metric you choose as a new row. Picking copies it: the row holds the library metric's fields and a link to it, and every field stays editable. The row says **From the library** and, once you change its event name, steps, type, direction or window, **Changed here**. A library metric with the same name as one of the experiment's metrics is shown as "(already added)". A rollout schedule's guardrail can be filled from the library too: see [Gradual rollouts](../feature-flags/rollouts.md#in-the-dashboard).

Changing or archiving a library metric changes no experiment that uses it. A draft that wants the new version removes the metric and picks it again; a started experiment keeps what it has. The experiment's page names the library metric each linked metric came from, and says which of its event name, type, direction and window now differ, with both values.

A library metric's page shows when it was last changed, and by whom for users who can read everyone's audit log entries. It lists the experiments that use it, with their status. Saving a change asks first when an experiment uses it. **Archive** takes it out of the picker, and **Restore** puts it back. A name that another library metric that is not archived has is refused.

Users with permission to create experiments create library metrics, and users with permission to change experiments change, archive and restore them: the ADMIN and DEVELOPER roles, and a custom role or grant that holds it. Every role that reads experiments reads the library.

---

### Pausing and Stopping

**Pause**: Temporarily halt assignment of new users. Existing assignments are preserved. While the experiment is paused, every user gets the control variant (apps see `assigned: false` and the reason `paused`); when you start it again, each user who was assigned gets their variant back. An app using an SDK keeps showing the answer it cached during the pause for up to the SDK's cache time, 5 minutes by default. Use when you need to investigate anomalies or if there's a critical bug.

A paused experiment stays paused until you click **Start** again. Nothing resumes it
behind your back: not the scheduler, and not a restart of the service.

To have it resume by itself at a set time, schedule a resume *after* pausing: the same
`PUT /api/v1/experiments/{experiment_id}/schedule` call, where `start_date` is the time
to resume at. It is stored as `resume_at` (returned with the experiment); the experiment's own
start date does not move. On a paused experiment:

- `"start_date": null` cancels a scheduled resume;
- a field you leave out is left as it is, as on a draft;
- `end_date` must be later than the experiment's start date and, with a resume scheduled,
  at least an hour after the resume time.

In the dashboard, a paused experiment's page has **Schedule resume**, which opens one **Resume at** picker in your browser's time zone. **Remove** cancels a scheduled resume, and the page shows the time as **Resumes**.

Starting, completing or archiving the experiment cancels a scheduled resume, and so does
any other change of status.

**Complete**: Stop the experiment. Use when you have sufficient data and are ready to make a decision. Existing data is preserved.

From then on every user gets the control variant, with the reason `completed`. So ship the winning
experience first: put it in your code, or behind a feature flag at 100%, deploy it, then complete
the experiment, and remove the experiment call afterwards.

**Archive**: a completed experiment's page offers **Archive**, then asks you to confirm.
An archived experiment keeps its results. Its page offers **Unarchive**, to the people who may
change experiments, when it has a start date and an end date; it comes back Completed, and can be
archived again. Unarchive refuses an experiment with no start date, and one whose end date is
missing or still ahead: clone it to run it again. Archiving a running or paused experiment through
the API sets its end date to that moment, as **Complete** does, so it can be unarchived at once.
The Experiments list's **Archived** filter shows archived experiments.

Events the SDKs send while an experiment is paused, completed or archived (through
`/tracking/track` and `/tracking/batch`) are stored, but they count in no variant's results.

Use the **Sample Size** tab to confirm the smallest variant has reached the planned sample
before deciding. Do not stop the experiment the first time a p-value drops below 0.05: decide at
the planned sample size.

### Notes and learnings

An experiment's page has a **Notes and learnings** section, for what ran, what you saw and what to do next. Everyone who can open the experiment reads it, in every status. The **Notes** and **Learnings** fields are offered to anyone with permission to change experiments, which the ADMIN and DEVELOPER roles have.

They are the `notes` and `learnings` keys of the experiment's metadata. `POST /api/v1/experiments/{experiment_id}/metadata` with `{"notes": "..."}` merges the keys it is sent and leaves the others as they are, so saving one field never changes the other, nor a key you set through the API, which the page shows read-only.

---

### Reading Results

Open the experiment from **Experiments** and choose **View results** (it cannot be chosen
while the experiment is a draft), or go to http://localhost:3000/results/EXPERIMENT_ID.

To follow one result from a visitor's click to this page on the demo stack, see [Guided examples](guided-examples.md#ab-test).

Which events count, and which do not, is on [How events count](how-events-count.md).

**Refresh results** computes the results on screen again from the data stored now, and the line
beside it shows when they were computed.

The recorded walkthrough of this section makes its experiment in guided setup, then clears its
decision criteria through the API while it is a draft (`PUT /api/v1/experiments/{experiment_id}`
with `{"decision_criteria": null}`), so its results page shows the recommendation as for an
experiment without criteria. An experiment made in guided setup keeps its criteria, a 7-day
minimum and no target unless you change them, and its results page shows a decision card in place
of the recommendation; see [Experiment Summary Card](#experiment-summary-card).

#### Experiment Summary Card

For an experiment with [decision criteria](#decision-criteria), a **Decision** section takes the
place of the recommendation and its reason, and the card works out nothing itself: it shows the
API's verdict and sentences. Its first line is the verdict with the sentence of the check that
decided it, and ", and N more" when other checks are not met either, for example "Continue testing:
Enough users: video_hero 1,973 of 2,000 per variant (27 more)." A count follows, such as "3 of 4
checks met", then each check not met with its state in words (Not met or Not assessed), its
sentence and what is missing, as in "Missing: 27 more users in video_hero". A runtime not met says
when it will be, and a guardrail's check when it was last checked. The checks met are folded under
a line that counts them, for example "The 3 checks met". A ship names the winner; while the
verdict is Continue testing, a significantly better variant is named as in "Leading: video_hero
(not a winner until every check is met)". A **Criteria:** line says the criteria on the metric
they judge, for example "Criteria: At least 7 days; a variant ships at a lift of at least 0.5
percentage points on Checkout." The planned sample card is then labelled "Planned sample (for the
planned effect)". While the verdict is Continue testing, a variant given 0% of the traffic is
named, with why the decision cannot be reached. An experiment without criteria, and a saved
segment, keep the card described below.

Shows at a glance:
- **Status**: Active / Completed
- **Duration**: Whole days from the start to now, or to the end date if it has passed; paused
  days count
- **Total Users**: Participants across all variants; with an activation event, the activated users
- **Activated users (beta)**, for an experiment with an
  [activation event](how-events-count.md#activation-event): how many of the assigned users sent it,
  the event, and how many users of each variant are left out of every metric
- **Planned sample**: *Reached* when the smallest variant has the planned sample per variant
  in the plan the **Sample Size** tab shows before you change anything, for example "4,000 of 3,000
  per variant"; otherwise *Not yet*, with the progress, for example "203 of 69,410 per
  variant". With no rate to plan from yet it reads *Not yet* with "0 per variant, no plan yet".
  The line under the cards names the effect the plan is for and the control rate it starts
  from: "To detect a 10% lift on the control's 5.01%. The 10% was set when the experiment was
  created." for an effect saved with the experiment, or "To detect a 5% lift (the default: no
  effect was saved with this experiment) on the control's 10%." when none was. Changing the
  inputs on the tab does not change the card, and the card's "See the Sample Size tab for how
  the plan is calculated, or to try another effect." link opens the tab.
- **Shipping floor**: a variant is recommended for shipping only once every variant has at
  least the primary metric's minimum sample size (100 users unless the metric sets another):
  until then a significantly better variant is shown as *Leading*, and the recommendation is
  CONTINUE TESTING, with the reason "Not every variant has reached the minimum sample size
  yet". Once the experiment is completed or archived, it is INCONCLUSIVE instead, with the
  reason "This experiment ended before every variant reached the minimum sample size, so this
  result is not enough to ship on. Clone it to test again." *Planned sample* is the sample in
  the plan the Sample Size tab shows before you change anything, while the recommendation
  uses its own minimum of 100 users per variant, so SHIP VARIANT beside a *Planned sample* of
  *Not yet* is not a contradiction.
- **Recommendation**: SHIP VARIANT / KEEP CONTROL / CONTINUE TESTING / INCONCLUSIVE
- **Impact on the primary metric**: one line per treatment, its impact with its interval, for
  example "One page: +124 converting users (95% CI +40 to +208)", followed by ", not
  significant" when the treatment is not significant. When the sample-ratio check fails, the
  same warning as on a leading variant follows the lines.
- **Analysis**: the confidence level and correction the results use, which are the
  experiment's own settings. For example "95% confidence · Benjamini-Hochberg correction for
  the 2 comparisons with the control on each metric" ("up to 3" when the metrics differ, as a
  funnel beside a conversion metric does), or, with one treatment and no funnel, "one comparison
  with the control on each metric, so no correction is needed". When the experiment stores the
  method `winsorization` and its primary metric is a revenue, count, duration or custom metric,
  the line ends with how the primary metric's totals were capped, for example "· each user's
  total capped at 52.40 (95th percentile, winsorization)", or that they were not.

To see the uncorrected numbers for an experiment with a correction, ask
the API with `?correction_method=none` (`GET /api/v1/results/{experiment_id}`).

#### Sample Ratio Check

The results page compares how many users each variant received with its traffic allocation (a
chi-square test of the assignment counts). If they differ by more than chance allows
(p < 0.001), a notice above the tabs says so, with each variant's users and the number expected.
The recommendation is then **INCONCLUSIVE**, and a "Leading" variant and the Bayesian analysis
carry a warning. So does the stopping banner on the **Sequential** tab, whatever it recommends.
A mismatch usually means assignment or tracking is broken, so do not use the
numbers for a decision until you find out why.

With an activation event, the check runs on the assigned users and on the activated users, and the
notice is about the assigned users when their split is off, else about the activated ones. A
mismatch among activated users only can also mean the change moved who sends the activation event.
The **Breakdowns** tab and the saved-segment picker are then replaced by a line that says they are
not computed for such an experiment, and every other tab says it counts activated users.

When the check finds no mismatch, one line below the summary card says so, with the threshold and
the check's p-value. That is not proof that the split matches: a split that is off, for example
after some of one variant's users were deleted, can still give a p-value above the threshold, the
more easily the fewer users there are. Nothing is shown for a bandit, which moves traffic on
purpose, for an experiment with no users yet, or when the check could not be run; that is not a
pass. The API returns the check as `srm` in `GET /api/v1/results/{experiment_id}`.

#### Conversion window

For each metric with a conversion window, a line below the sample ratio check says how many users
had less than the full window. While the experiment runs, it gives the users still inside their
window when the results were computed, that time in UTC, and each variant's share. Once the
experiment is completed, or archived with an end, it gives the users who had less than the window
before it ended, and says a pause may have left more users short. While it is paused, or archived
with no end, it gives no count, and says that events sent while the experiment is paused or archived
are not counted. The summary card names the primary metric's window, for example *Conversion
window: events in the 7 days (168 hours) from each user's assignment count.*, and the metric's rows
in the table are tagged *within 7 days*.

#### Bayesian Analysis

For an experiment with Bayesian analysis on, the end of the **Overview** tab shows a Bayesian
analysis of the primary metric: its decision (*Continue*, *Stop: a winner is clear*, *Stop: the
variants are equivalent* or *Stop: a meaningful difference is unlikely*) and, for each variant,
the chance it is the best, the expected loss, the posterior mean and the credible interval. On a
completed or archived experiment, which takes no more users, *Continue* reads *No stopping rule
met, and this experiment has ended*. For a conversion metric, while a variant has fewer than 10
users who converted or fewer than 10 who did not, no stopping rule is applied, and a line under
the decision says so. It is a second analysis and does not change the
recommendation. When Bayesian analysis is on but the results carry none, a line says it could not
be computed. The method is described in [Bayesian analysis](../api/bayesian.md).

#### Recommendation Meanings

| Recommendation | Meaning | Action |
|----------------|---------|--------|
| **SHIP VARIANT** | Treatment is significantly better | Deploy the treatment to all users |
| **KEEP CONTROL** | Control is significantly better | Do not ship the treatment |
| **CONTINUE TESTING** | Not enough data yet | Wait for more data before deciding |
| **INCONCLUSIVE** | These results cannot support a decision, and more data will not change that: the sample-ratio check failed, or the experiment is completed or archived with no assignments stored, with no significant difference, or with a significantly better variant but not every variant at the minimum sample size. The reason says which | Do not ship on these results. After a failed check, find and fix the cause of the uneven split, then run the experiment again. For an ended experiment, clone it to test again, and if its assignments have been deleted, use the results you saved |

For an experiment with decision criteria, the recommendation is the verdict from them, as
[Decision criteria](#decision-criteria) says: SHIP VARIANT only once every check of the treatment
it ships is met (with several treatments, another treatment's effect may still be not met or not
assessed), and KEEP CONTROL also when a guardrail is breached or every treatment is below the
target.

#### Decision criteria

An experiment's decision criteria (beta) say how its results are judged: a target effect, the
smallest lift worth shipping, or none, and a minimum runtime in whole days. In the dashboard,
guided setup and the single-page form set them under **Decision criteria (beta)**, and a draft's
page shows the same fields with **Save decision criteria**; once the experiment has started, it
shows them in words. Through the API they are `decision_criteria` on a create or on a draft's `PUT`
([Decision criteria](../api/endpoints.md#decision-criteria-beta)): a key left out takes its
default, no target and 7 days, and both are stored. Once the experiment has left draft they cannot
be changed, a clone copies them, and a bandit cannot have them. An experiment without them is
decided as before, and its results' `summary.decision` is `null`.

With them, `summary.recommendation` is the verdict from the criteria,
`summary.recommendation_reason` the sentence of the check that decided it, and `summary.decision`
lists every check: the sample ratio, each guardrail, the runtime, the users and each treatment's
effect, with what was measured, what is needed, what is missing and a sentence.
`GET /api/v1/results/{experiment_id}`, its alias `GET /api/v1/experiments/{experiment_id}/results`
(which the MCP server reads), the export and the report give that one verdict.

The first rule that holds decides:

1. The sample-ratio check fails: `INCONCLUSIVE`, whatever the other checks say.
2. A guardrail is breached: `KEEP_CONTROL`, to roll back.
3. The runtime is below the minimum: `CONTINUE_TESTING`, with the days left and when they are
   up, for example "Runtime: 3 of 7 days; 4 more days, from 2026-11-09 00:00 UTC."
4. Every treatment is below the target: `KEEP_CONTROL`. With a target, a treatment is below it
   when even the best end of its interval falls short of it; with none, when it is significantly
   worse than the control.
5. The sample-ratio check could not be computed while users are assigned: `CONTINUE_TESTING`.
6. A variant has fewer users than the primary metric's minimum sample size: `CONTINUE_TESTING`.
7. A guardrail is not measured yet: `CONTINUE_TESTING`.
8. A treatment reaches the target: `SHIP_VARIANT`. It is significant and improving, and its
   estimate is at or above the target; with no target, any significant improvement is enough.
9. Otherwise `CONTINUE_TESTING`: the interval still includes the target.

The runtime counts whole calendar days from the start to now, or to the end date once it has
passed, pauses included, and it is not met while no user is assigned. Once the experiment is
completed or archived, a verdict that would continue testing is what an ended experiment answers
without criteria, usually `INCONCLUSIVE`, and a runtime cut short says so: "Runtime: this
experiment ran 3 of 7 days before it ended."

With sequential testing on, the first treatment's effect is read from its always-valid confidence
sequence, a relative target being that share of the control's observed mean, and each other
treatment is not assessed: "Sequential testing compares the control with the first treatment
only." Such an experiment with three or more variants is `INCONCLUSIVE` once it ends undecided.

A saved segment's results are not decided from the criteria: their `summary.decision` is `null`.
Criteria that cannot be read, and a decision that cannot be computed, are `INCONCLUSIVE` with a
fixed reason. `has_winner` and `winning_variant_id` keep their meaning, so a significantly better
variant is reported as the winner before its checks are met; it is not recommended for shipping
until they are.

**Choosing a target.** A relative target is a share of the control's value
(`{"kind": "relative", "value": 0.05}` is +5%); an absolute one is in the primary metric's unit
(0.02 is 2 points for a conversion metric). Set it below the lift you expect: a variant whose true
lift is exactly the target ships about half the time, and more users do not change that, because
its estimate falls below the target the other half.

**A worked example.** An A/B test on Purchase starts on Monday 2 November 2026 at 00:00 UTC, with
a target of +5% and a 7-day minimum. Its control converts at 12% and `one_page` at 13% (+8.3%)
throughout:

| Read on | Users per arm | Bought (control, one_page) | Verdict | Its sentence |
|---|---|---|---|---|
| 5 November, 12:00 UTC | 3,000 | 360, 390 | `CONTINUE_TESTING` | Runtime: 3 of 7 days; 4 more days, from 2026-11-09 00:00 UTC. |
| 9 November, 00:00 UTC | 7,000 | 840, 910 | `CONTINUE_TESTING` | one_page is not decided: +8.3% (interval -0.8 to +18.3%); the interval still includes the target. |
| 16 November, 00:00 UTC | 14,000 | 1,680, 1,820 | `SHIP_VARIANT` | one_page reaches the target: +8.3% (interval +1.8 to +15.3%), significant, against the target of +5.0%. |

On 5 November the effect is not decided either (-5.2 to +23.9%), but the runtime comes first. Had
`one_page` bought 1,640 of 14,000 (11.7%), even the best end of its interval, +4.1%, would fall
short of the target, and the verdict would be `KEEP_CONTROL`.

To roll back, record Keep control and complete the experiment: from then on every user gets the
control variant.

#### Recording a decision

Once the experiment has started, record what you decided with
`POST /api/v1/experiments/{experiment_id}/decision` (beta): `{"choice": "ship", "variant_id":
"<a treatment's id>"}`, or `{"choice": "keep_control"}` with no `variant_id`, each with an
optional `note` of up to 1,000 characters. ADMIN and DEVELOPER users, and custom roles that may
change experiments, can record one. A draft or archived experiment answers 400, and a
`variant_id` that is not one of the experiment's treatments 422. Recording changes nobody's
traffic and not the experiment's status: ship the variant in your code, and to roll back, complete
the experiment as well. Each record writes one audit entry, `experiment_decision`, with the note as
its reason, and the choice, the variant, the verdict, the criteria and the state of each check at
that moment (each check's code and status, counted by status when they would not fit).

#### Metric Comparison Table

For each metric and variant pair:

| Column | Meaning |
|--------|---------|
| **Sample Size** | Users assigned to this variant |
| **Value** | Conversion rate for this variant: the share of its users who sent the metric's event. For a revenue metric, revenue per user: each user's event values added up, averaged over every user assigned to the variant (0 for a user with none), as a plain number with no currency. A count metric reads events per user (how many times each user sent the event), a duration metric duration per user and a custom metric value per user, averaged the same way, with no unit |
| **Effect size** | How large the difference from the control is, in a standardised unit: Cohen's h for a rate, Cohen's d for an average. It is written to two places with the label the server gives it (negligible, small, medium or large), e.g. 0.32 (small). The control's row reads Control. |
| **Interval (95%)** | This variant's own rate or average with its confidence interval, headed with the experiment's confidence level (Interval (99%) at 99%). A variant with fewer than 2 users reads Not enough data yet. When every user of a variant has the same value, for example none converted, it reads No interval: all 200 users have the same value (with its own user count), because the interval is built from how much users differ, and they do not. The interval of the change is in the Change column. |
| **Change** | Relative change vs. control (e.g., +12.3%). A significant change also says *better* or *worse* in the metric's direction, so a fall is better when lower is better. A treatment's Change cell shows the change from the control, its confidence interval, and the difference with its interval. For a metric whose control's average is too uncertain around 0 to bound the relative change, the cell says so in place of the interval. For a conversion metric the difference is in percentage points; for a revenue, count, duration or custom metric it is the difference per user with its confidence interval, e.g. +1.19 per user (95% CI −0.47 to +2.84). Every interval on a row is marked *unadjusted* when the p-value beside it is adjusted |
| **Impact** | The difference times the treatment's own assigned users (converting users, events, or the total of the values sent), with its interval. It is not projected beyond those users and has no currency or unit. |
| **p-value** | Probability the difference is due to chance (lower = more confident). Headed **Adjusted p-value** when a correction applies and a metric has two or more treatments with a p-value, or is a funnel: the p-value after the experiment's correction, with the unadjusted value beneath it. A footnote under the table names the correction. |
| **Significance** | (adjusted) p-value < (1 - confidence level), e.g., < 0.05 for 95% confidence |

The table shows the effect size and the interval that `GET /api/v1/results/{experiment_id}`
returns for each variant as `effect_size`, `effect_size_label` (negligible / small / medium /
large) and `confidence_interval`.

**Green** = significantly better in the metric's direction
**Red** = significantly worse in the metric's direction
**Gray** = not statistically significant

The words *better* and *worse* in the cell say the same as the colour, so colour is never the
only signal.

A funnel metric's row shows its last step, and the rows under it every step in order, whatever the
table is sorted by. Each step is the share of all the variant's assigned users who reached it,
compared with the control's. Under it, in grey, is the share *of the previous step*, with no p-value
and no colour: it is not a randomised comparison, because the variant also changes who does the
step before. For example, with 1,000 users in each variant:

| Step | Control | Treatment |
|---|---|---|
| 1. `view_item` | 500 users, 50.0% | 500 users, 50.0% |
| 2. `add_to_cart` | 150 users, 15.0% (30% of the previous step) | 200 users, 20.0% (40% of the previous step) |
| 3. `purchase` | 75 users, 7.5% (50% of the previous step) | 90 users, 9.0% (45% of the previous step) |

More of the treatment's users buy, 9.0% against 7.5%, although a smaller share of those who added to
the cart does. With a correction, the p-values of every step and every variant are adjusted together.

Under the table, a revenue, count, duration or custom metric has a footnote saying what its value
per user is. If users sent a revenue, duration or custom metric's event but every user's total
value is 0, a note says so: send the amount, duration or number in the event's `value` field, not
in its properties.

A metric marked lower is better (`lower_is_better`), such as a guardrail, is listed like any other
metric, with its users and conversions. The results page gives no guardrail verdict: the
recommendation follows the primary metric alone, so a significant rise in a lower-is-better
secondary metric does not change it. A metric's guardrail (beta) is checked by the scheduler
instead, as the next section says.

#### Guardrails (beta)

A metric's guardrail is a harm threshold that the experiment scheduler checks on each run while
the experiment is active, every 15 minutes by default. In the dashboard, tick **Guardrail (beta)**
on the metric's row when you create the experiment, in either view, or in a draft's **Edit
variants and metrics**, then give the threshold, the action and the users each variant needs; a
draft's save sends each guardrail back unchanged unless you change it there. Through the API it is
set on create or on a draft's `PUT` ([A metric's guardrail](../api/endpoints.md#a-metrics-guardrail-beta)).
The experiment page's Metrics card shows each metric's guardrail, its state in words and when it
was last checked.

- `max_harm_percent`, from 0 to 100: how much worse than the control a treatment may be, as a
  percentage of the control's value per user. Worse is higher for a lower-is-better metric, and
  lower otherwise.
- `min_users`, from 100 to 1,000,000, 1000 by default: the users every variant needs before the
  guardrail is measured.
- `action`: `alert`, the default, or `pause`. A guardrail on a revenue, count, duration or custom
  metric can only alert for now.

A bandit experiment cannot have a guardrail. Each check reads the variants as the results do and
gives the guardrail a `state`. It is `breached` when a treatment's always-valid interval of the
difference from the control lies wholly beyond the threshold on the worse side, and `no_breach`
otherwise. It is `not_measured` with one of these reasons:

- `not_checked_yet`: the first check runs within 15 minutes.
- `too_few_users`: a variant has fewer users than `min_users`.
- `no_recent_events`: the server received no event of the metric in the 24 hours before the
  check; the time an event says it happened is not read.
- `no_comparison_group`: there is no control or no treatment with users to compare.
- `control_is_zero`: the control's value is 0.
- `no_variance`: every user in a group has the same value, so the groups cannot be compared yet.
- `check_failed`: the last check could not be computed; it runs again at the next check.

The threshold is a share of the control's value, so while that value is 0 the guardrail reads not
measured whatever the treatments do. On a lower-is-better metric such as an error rate, a
treatment's rise is therefore not compared until the control has some. The alert gives each
treatment's users and value, so a rise shows there.

Each time a guardrail's state and reason change to `breached` or to a not-measured reason, one
audit entry is written and one alert is sent to the Slack channel and webhook that are set up
([Alerting](../api/alerting.md)); a failed send is not sent again. `no_breach` sends
nothing. A `pause` guardrail pauses the whole experiment, every variant, the first time it is
breached, with an `experiment_pause` audit entry naming it. It acts once: after you start the
experiment again it stays `breached` and does not pause it again. To measure again, clone the
experiment: a clone copies the guardrail with a fresh state.

Every event your production keys send counts, browser and mobile keys included.

Detection was measured per guardrail and per treatment, on 2,000 generated experiments per case,
checked every 15 minutes for 14 days. With no difference between the groups and
`max_harm_percent` 0, at 20,000 users per group, 19 to 29 were breached in each direction. A 20%
fall in revenue per user at 20,000 users per group, with `max_harm_percent` 2, was caught in
1,104. A fall in a 5% conversion rate to 4.5%, with 20,000 users in the treatment and 180,000 in
the control and `max_harm_percent` 0, was caught in 1,291.
With several guardrails or treatments, the chance that one of them breaches with no harm is
higher.

#### Results for one saved segment

**Show results for**, above the summary card, narrows the summary card and the **Overview** tab
to the members of one saved ID-list segment (beta). It lists ID-list segments only; inactive and
archived ones are named so. The choice is not saved: a reload shows all users again.

The results for a segment are exploratory. The card shows **Exploratory** in place of the
recommendation, with no winner and no leading variant: decide on the results for all users. The
sample ratio check runs twice, once for all users and once inside the segment.

The other tabs and the CSV download always show all users, and each says so while a segment is
chosen. The Bayesian analysis is not computed for a segment. How the numbers are counted is in
[Results for one saved segment](../api/dimensional-analysis.md#results-for-one-saved-segment).

#### Trend Chart

Shows the primary metric over time for each variant: its conversion rate, or for a revenue,
count, duration or custom metric its mean per user, in the metric's own units and headed by what
it is ("Daily Trends — revenue per user"). Two modes:
- **Cumulative**: Running total from experiment start (recommended — smooths noise)
- **Daily**: Day-by-day rate (useful for detecting novelty effects or day-of-week patterns)

For a mean, the chart's caption says the same as this: Cumulative is the revenue per user (or
events, duration or value per user) of the users assigned so far, from their events so far, users
with none counted as 0; its last point is the mean on the Overview. Daily is the day's increase in
their total, over the users assigned that day.

#### Sample Size

The **Sample Size** tab shows the planned sample size: how many users each variant needs to
detect the smallest lift you care about, and how far the experiment has got. It labels that
number "Planned sample (for the planned effect)".

**Calculated from.** Every number the plan uses is shown, with where it came from:

- **Baseline conversion rate**: the rate observed in the control variant on the primary metric
  so far ("Observed in control so far: 11.8% (2,140 users)"), or the rate you typed ("Entered by
  you").
- For a revenue, count, duration or custom metric, **Baseline revenue per user** (or events,
  duration or value per user) and **Standard deviation per user** in its place: the control's mean
  and standard deviation per user so far, users with none counted as 0 ("Observed in control so
  far: 12.40 per user, standard deviation 58.20, over 4,812 users"), or the two you typed. Enter
  both, or neither.
- **Minimum detectable effect**: the effect saved with the experiment ("Set when this experiment
  was created"), or 5% relative when none was saved ("Default — no effect was saved with this
  experiment"), unless you change it. Relative means 12% → 12.6%, not 17%. The saved effect is
  the primary metric's `expected_effect` (see
  [The planned effect](../api/endpoints.md#the-planned-effect)).
- **Power** (80%, 90% or 95%) and **significance** (always two-sided, which is what the
  results test): 1 − the experiment's confidence level unless you choose 5%, 1% or 10%. A level
  set through the API, such as 92%, shows as "8% (this experiment's setting)".
- **Correction**, for three or more variants: the experiment's correction unless you choose
  another. Bonferroni or Benjamini-Hochberg plans each comparison with the control at
  significance ÷ (variants − 1).

Change any of them and press **Recalculate**.

**Progress** is the smallest variant: "Smallest variant: 20,000 of 47,036 (43%)", then either
"43% of planned sample" or "Planned sample reached". The power shown is the power to detect your
planned lift at the current size, not the effect seen so far.

The tab also says when:

- **no users have been assigned yet**, or there is no rate to plan from (no control conversions,
  or every control user converted): type the rate you expect;
- **the metric is not a conversion**: a revenue, count, duration or custom metric's plan is for
  its mean per user, as its results are: "5% means 12.40 → 13.02". With no mean to plan from (the
  control's mean so far is 0, or its values do not vary, or there is only one control user so far)
  the tab says so: type the values you expect;
- **a fixed sample size is a guide only**: a bandit, an uneven split, sequential testing or
  Bayesian analysis.

The **Planned sample** card on the Overview shows the same progress, for the plan the tab shows
before you change anything.

The tab loads its numbers separately from the rest of the page. If they cannot be loaded,
the tab says so and offers **Try again**; the Overview and the other tabs still work.

---

## Feature Flags

Feature flags let you control which users see a feature without deploying new code.

### Creating a Feature Flag

Navigate to **Feature Flags → New Flag**:

- **Key**: Identifier used in code, e.g., `new-checkout-flow`
- **Name**: Human-readable name
- **Description**: What this flag controls

### Controlling Rollout

**Manual rollout:**

Open the flag, move the **Rollout percentage** slider to the desired value and press **Save Changes**.

| Percentage | Meaning |
|------------|---------|
| 0% | No user outside a targeting rule gets the feature |
| 5% | 1 in 20 users sees the feature |
| 50% | Half of users |
| 100% | All users see the feature |

**Who gets the feature?**
The platform uses a deterministic hash of the user's ID. The same user always gets the same result (sticky assignment). This means:
- If you set 5%, the same 5% of users will consistently see the feature
- If you increase to 50%, the original 5% are still included (plus 45% more)

**Adding targeting rules:**

Optionally restrict to specific users:
- Enable only for users in the US
- Only for users on the "enterprise" plan
- Only for users who signed up before a certain date

Every condition needs an attribute, an operator and (for most operators) a value. If one is
missing, **Create Feature Flag** or **Save Changes** stops and the problem is shown beside the
targeting rules; a condition the server cannot apply is reported there too.

Rules written through the API in a shape the rule builder cannot show are displayed
read-only. Saving other changes, such as the rollout percentage, leaves them as they are;
**Replace rules** starts again with the builder.

### Scheduled Rollouts

For gradual rollouts on a schedule:

On the flag's page, **Create a rollout schedule** under **Rollout schedule** takes a name and
the stages, in order, and **Activate** starts it (see
[Rollouts](../feature-flags/rollouts.md#in-the-dashboard)). Through the API, create one with
`POST /api/v1/rollout-schedules/` (the stages go in its `stages` list; see
[Rollouts](../feature-flags/rollouts.md) for the full contract), then start it with
`POST /api/v1/rollout-schedules/{schedule_id}/activate`. A schedule like this one:

| Stage | Target % | Trigger Type | Start Date |
|-------|----------|-------------|-----------|
| Stage 1 | 5% | Time-based | Apr 1, 2026 |
| Stage 2 | 25% | Time-based | Apr 8, 2026 |
| Stage 3 | 100% | Manual | — |

The platform automatically advances time-based stages. A manual stage waits until you
advance it: **Start stage** or **Complete stage** on the flag's page, or
`POST /api/v1/rollout-schedules/stages/{stage_id}/advance`.

[Guided examples](guided-examples.md#rollout) points to a staged rollout with an automatic rollback that runs on the demo stack.

### Disabling / Rolling Back

To disable a flag, turn it off with the switch at the top of its page; it then
shows **Not serving**. The server answers off now; an app that already has an answer can keep it,
usually for up to 5 minutes (see [Turning a Flag Off](../feature-flags/kill-switch.md)). Setting the rollout percentage to 0 is not the same: users matched by a
targeting rule keep the flag.

If you have safety monitoring configured, the platform can roll the flag back automatically when
its error rate or latency breaches a threshold. Automatic rollback is off on a fresh database; the
demo seeds turn it on, and `seed_streampulse.py` turns it back on. A superuser turns it on with
**Enable automatic rollbacks** in **Admin → Safety**. A rollback to 0% turns the
flag off for every user and pauses its rollout schedule (see
[Safety Monitoring](../feature-flags/safety.md#what-a-rollback-changes)).

### Archived Flags

An archived flag is retired: every evaluation answers it as off, with its off value. It cannot be turned on until it is
unarchived: the API refuses every request that would turn it on with "This flag is
archived. Unarchive it before turning it on." Turning it off succeeds and changes
nothing. To archive a flag, open its page and choose **Archive**, then confirm; an archived
flag's page offers **Unarchive**, and an unarchived flag comes back inactive (off). Both need
permission to change feature flags, which the ADMIN and DEVELOPER roles have; through the API
they are a bulk toggle with `archive` and `POST /api/v1/feature-flags/{id}/unarchive` (beta).
The dashboard shows an archived flag as **Archived**, with no on/off switch, and the flag list
has an **Archived** filter. See [Archived flags](../feature-flags/create.md#archived-flags).

---

## Analytics & Reporting

### Viewing All Experiments

**Experiments list** shows all experiments with their name, status, type, number of
variants and creation date.

Filter by status: All / Draft / Active / Paused / Completed / Archived.

### Exporting Results

On an experiment's results page, **Download CSV** saves its variant rows as a CSV file.
The file covers the primary metric only, with the experiment's saved correction and
confidence level, and has no adjusted p-value.

Through the API:
- **CSV export**: `GET /api/v1/export/variants` downloads per-variant results as CSV
  (`?format=json` for JSON); see [Data Export](../api/data-export.md)
- **Full results**: `GET /api/v1/results/{experiment_id}` returns JSON with all statistics

---

## Advanced Statistical Methods

### Sequential Testing — Stop Experiments Early

Standard A/B tests require a fixed sample size decided upfront. Sequential testing lets you monitor results continuously and stop as soon as you have enough evidence — without inflating your false positive rate.

When sequential testing is on for an experiment, its results page has a **Sequential** tab.
The tab names the variant it tests and the control. With three or more variants it tests
only the earliest variant other than the control; the Overview compares each variant with
the control.
The API route is:
```text
GET /api/v1/results/{experiment_id}/sequential
```

The experiment's own page says whether sequential testing is on.

The platform uses **mSPRT** (mixture Sequential Probability Ratio Test). When `recommended_action` is `stop_for_effect`, it is safe to stop: there is an effect, but it may be a harm, so the sign of the confidence sequence and the metric's `lower_is_better` decide whether to ship. An experiment running well past its expected duration is flagged `at_risk`; that is advisory, not a reason to conclude there is no effect. See the [Sequential Testing Guide](../api/sequential-testing.md) for details.

For an experiment with [decision criteria](#decision-criteria), the tab's stopping banner adds "The decision also needs: …" with what the checks other than the effect still miss, in the API's words.

---

### CUPED — Reach Significance Faster

CUPED reduces result noise by adjusting for each user's own events in the days before they were assigned; how much depends on how well that history predicts the outcome.

**When to use it:** When your users sent the metric's event before the experiment (returning customers who bought before, say). Send that history to the tracking API with no experiment key, before you start the experiment: history the server receives after a user was assigned is ignored for that user.

For an experiment whose method is `cuped` or `cuped_plus`, the results page has a **CUPED (beta)** tab: each metric's change with and without CUPED (a conversion rate in percentage points, a revenue, count, duration or custom metric in its own unit per user), how much the variance shrank, and the share of users with history. The method is chosen under **Variance reduction (beta)** when the experiment is created, or under **CUPED and winsorization** on its page while it is a draft, where its history is chosen too; the API sets it as well. The same numbers are at:
```text
GET /api/v1/results/{experiment_id}/cuped
```

See the [CUPED Guide](../api/cuped.md) for sending history and reading the result.

---

### Dimensional Analysis — Did the Effect Vary by Segment?

After an experiment concludes, use dimensional analysis to understand whether the treatment worked differently for different groups (mobile vs desktop, new vs returning users, etc.).

**Important:** Segment findings are always exploratory. Use them to generate hypotheses for follow-up experiments, not as final conclusions.

Access via the **Breakdowns** tab on any experiment results page, which reads
`GET /api/v1/results/{experiment_id}?breakdown={dimension}`. The same segments, as counts
with no significance test, are at the route below, where `segment_by` is the dimension,
such as `device`:
```text
GET /api/v1/experiments/{experiment_id}/segmented-results/{segment_by}
```

See the [Dimensional Analysis Guide](../api/dimensional-analysis.md).

For a revenue, count, duration or custom metric, each segment's value is its mean per assigned
user, a user with none counting 0, and the column is headed with it, such as **Revenue per
user**; each treatment is compared with the control by Welch's t-test.

For an experiment that balances its split within groups, the **Breakdowns** tab opens on its
balanced groups, from `GET /api/v1/results/{experiment_id}/balanced-groups` (beta); see
[Balance the split within groups](balance-within-groups.md#on-the-results-page).

---

### Multi-Armed Bandit — Maximize Conversions During the Experiment

A bandit experiment automatically shifts traffic toward the better-performing variant as data accumulates. Use this when maximizing conversions during the experiment matters more than getting precise effect size estimates.

In the dashboard, choose **Bandit** as the experiment type and pick the **Optimization algorithm**; through the API, set `optimization_type` to `thompson_sampling`, `ucb1`, or `epsilon_greedy` when creating an experiment. The algorithm is chosen while the experiment is a draft. Until the first weight update, new users are split by the variants' allocations. See the [Multi-Armed Bandit Guide](../api/multi-armed-bandit.md).

A bandit experiment's page has a **Current traffic weights** panel: each variant's share of new
users, with its pulls, successes and conversion rate, and when the weights were last computed.
Every role can read it. An Admin or a superuser can also set the weights by hand with **Set weights
by hand**, as whole percentages that add up to 100; while the experiment is active, the bandit
replaces them at its next update. It loads once and again when you
press **Refresh**. Before the first update it says so, and new users follow each variant's
starting allocation until then. Under it, **Weight history** lists the bandit's past updates, newest first, when you open it.

---

### Interaction Detection — Are Your Experiments Interfering?

When multiple experiments run simultaneously on overlapping user populations, they can distort each other's results. Run an interaction scan to find the pairs that share users, then ask the pair route whether one experiment's effect differs across the other's arms (beta). The scan measures overlap only.

In the dashboard, open **Experiments** and then **Interactions**: **Scan active experiments** lists the
pairs that share many users, and the **Pair test** (beta) tests any two experiments. It needs the
ANALYST, DEVELOPER or ADMIN role. Through the API:
```text
GET /api/v1/interactions/scan
GET /api/v1/interactions/{exp_a_id}/{exp_b_id}
```

If the scan finds a high-risk pair that you did not mean to overlap (unlike a [factorial](#factorial-experiments)), add the experiments to a [Mutual Exclusion Group](../api/mutual-exclusion-groups.md) to prevent overlap in future runs. See the [Interaction Detection Guide](../api/interaction-detection.md).

### Factorial Experiments

A factorial experiment tests two or more changes (factors) together, such as a button's colour and
its text. A full factorial runs every combination of them. There is no factorial experiment type:
run one in either of these ways.

| | One experiment per factor | One variant per combination |
|---|---|---|
| Set up | An experiment for the colour and another for the text, over the same users | One **Multivariate** experiment; you add a variant for each combination |
| Two colours and two texts | Two experiments with two variants each | Four variants: the control, the new colour, the new text, and both |
| The results show | Each factor's own effect, averaged over the other's variants | Each combination against the control |
| Whether the factors interact | The [pair test](../api/interaction-detection.md) (beta), on conversion metrics | Not tested |

Choose one experiment per factor to learn what each change does, and one variant per combination
to find out which combinations beat the control.

With one experiment per factor:

- Do not put the experiments in the same [mutual exclusion group](../api/mutual-exclusion-groups.md):
  no user would then see both changes.
- Run both over the same period, with the same targeting and full traffic coverage, and assign every
  user to both, so that all the combinations are seen.
- Give both the same conversion event as the primary metric.
- Set no activation event (beta) on either: the pair test does not apply one, and leaves the pair
  untested.
- The pair test needs at least 100 users in each combination, and at least 25 expected converters and
  25 expected non-converters there: 500 users at a 5% conversion rate.
- Finding an interaction as large as a change's own effect takes about four times the users of an A/B
  test for that effect; one half as large, about sixteen times. At a 10% rate, a 2-point interaction
  needs about 7,700 users in each combination for an 80% chance of finding it, more if the changes
  raise the rate. No interaction found is weak evidence that there is none.
- The two experiments' own results and the pair test are three separate tests. At 95% confidence, when
  nothing is real, at least one gives a false alarm about 14% of the time.
- If the pair test finds an interaction, do not choose from the averages: two changes can each win on
  average and do worse together than one of them alone. Compare each change's lift with and without
  the other: see
  [When an interaction is found](../api/interaction-detection.md#when-an-interaction-is-found).
- Send each outcome for both experiments: an event sent to `POST /api/v1/tracking/track` counts only for
  the experiment its `experiment_key` names, and with no key it counts for neither.
- With three or more factors, the pair test takes two experiments at a time.

With one variant per combination, leave [sequential testing](#sequential-testing-stop-experiments-early)
off: with three or more variants it tests only one of them against the control.

---

## Getting Help

- **API Documentation**: http://localhost:8000/api/v1/docs
- **Technical Guide**: See [Technical Guide](../architecture/technical-guide.md) for implementation details
- **Issues**: https://github.com/Controlvar/controlvar/issues
