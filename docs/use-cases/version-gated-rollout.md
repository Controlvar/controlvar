# A version-gated rollout rolls itself back

A redesigned player crashes on Android 12 during a staged rollout: the safety monitor rolls the
flag back on its own, and the team serves the fixed build by its app version before it resumes
the rollout to everyone.

App: StreamPulse, a demo streaming app that ships with Controlvar (a phone drawn in a web page,
on the React SDK).

The steps below are the version-gated-rollout journey, run nightly by CI on the stack
`./demo/setup-local.sh` starts, after the other demo journeys
([the workflow](https://github.com/Controlvar/controlvar/blob/main/.github/workflows/docs-journeys.yml)).
Each step says what to do and what you will see.

## The problem

The app team has rebuilt the player. They want employees to use it first, then a growing share
of devices, and they want it pulled back without waiting for a person if it starts to crash.
When the crash is fixed in a new app version, they want that version to get the new player in
full while the rest of the rollout waits.

## Who runs it

- The release owner designs the rollout: the employee rule, the schedule and the safety limits.
- The app team builds the new player behind the flag `streampulse_player_v2`, and the app's
  server forwards its devices' crash reports.
- The safety monitor decides the rollback; the release owner decides to serve the fixed build
  and to resume.

## The design, and why

| Setting | Value | Why |
|---|---|---|
| Who gets it first | `employee equals true` → on | employees find the obvious problems before customers do |
| Rollout schedule | 5% → 25% → 50% → 100% | each stage widens the rollout only after the last one held |
| Safety limits | error rate warns above 2%, critical above 5% | crash reports ÷ flag evaluations, over the last 15 minutes |
| Rollback | to 5%, pausing the schedule | employees keep it by their rule, and no stage raises it again until someone resumes |
| The fixed build | `app_version semver_gte 3.2.1` → on | devices on the fixed build get it in full while the others wait |

## Before you start {#before-you-start}

Run `./demo/setup-local.sh` from the repository root, as the
[demo guide on GitHub](https://github.com/Controlvar/controlvar/blob/main/demo/DEMO_GUIDE.md)
describes. It starts the API on http://localhost:8000 and StreamPulse on http://localhost:3300,
seeds StreamPulse's flags, starts its traffic generator, and runs the safety monitor and the
rollout scheduler every minute (`SAFETY_CHECK_INTERVAL_MINUTES` and
`ROLLOUT_CHECK_INTERVAL_MINUTES`; the backend's defaults are 5 and 15). The story and the checks
below sign in as the demo administrator, admin@demo.com, with the password Demo1234!.

If the rollout story has already run on the stack, as it has in CI, start StreamPulse again from
its seed. From the repository root, with the venv active:

```{.bash skip reason="demo: resets StreamPulse on the stack demo/setup-local.sh started"}
pid="$(cat demo/.pids/streampulse-simulator.pid)"
if ps -o args= -p "$pid" | grep -qF demo/streampulse/simulator/traffic.py; then kill "$pid"; fi
while ps -o args= -p "$pid" | grep -qF demo/streampulse/simulator/traffic.py; do sleep 1; done
STREAMPULSE_API_KEY="$(cat demo/streampulse/.api_key)"
export STREAMPULSE_API_KEY
test -n "$STREAMPULSE_API_KEY" || exit 1
python backend/scripts/seed_streampulse.py --reset
python backend/scripts/seed_streampulse.py --no-history
test "$(cat demo/streampulse/.api_key)" = "$STREAMPULSE_API_KEY" || exit 1
nohup python demo/streampulse/simulator/traffic.py --rate 3 >> demo/.logs/streampulse-simulator.log 2>&1 &
printf '%s\n' "$!" > demo/.pids/streampulse-simulator.pid
kill -0 "$(cat demo/.pids/streampulse-simulator.pid)"
```

The reset deletes StreamPulse's flags, experiments and API keys, and the traffic generator stops
at the first request the API refuses, so the block stops the generator first. It seeds
StreamPulse again without history and with the same app key, which the open app and the
generator read, checks that the key is the same, and starts the generator again. If the key is
empty before the reset or different after it, the block stops there (`exit 1`, which, pasted into
a terminal, also closes that terminal's shell), so nothing after the check runs.

You will see `StreamPulse Seeding Complete!`, and the block exits 0.

## Steps

### 1. Wait for the first stage to complete {#start}

*Your backend*

Find the flag with `GET /api/v1/feature-flags/?search=streampulse_player_v2`, then read its
schedule with `GET /api/v1/rollout-schedules/?feature_flag_id={id}`, with the flag's `id`, each
with the demo administrator's token:
[Quick Start step 2](../getting-started/quick-start.md#step-2-log-in) shows how to get one.

The seed started stage 1, employees and 5%, two days ago, and stage 2 starts tomorrow. The
rollout scheduler completes a time-based stage 24 hours after it starts, so its first pass after
the seed completes stage 1 and leaves stage 2 pending.

You will see stage 1 `completed` and stage 2 `pending`, with the flag at 5%.

### 2. Open StreamPulse {#open-the-app}

*App (StreamPulse)*

Open http://localhost:3300.

You will see the phone, the Device panel with its presets, and the Powered by Controlvar panel
with each flag's answer.

### 3. Check the starting point {#employees-and-5}

*Your backend*

Check the stack against the answer key's first moment, `internal-5`:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment internal-5 --api-url http://localhost:8000 --profile full
```

You will see one line per row of the key and `9 of 9 assertions passed`. Then run the story's
step 1, which only reads:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 1
```

You will see the flag, its schedule, its safety configuration with
`rollback to 5%; automatic rollbacks globally ON`, its safety check, and where to look in the
dashboard and the app.

### 4. Look at an Android 12 phone {#android-12-phone}

*App (StreamPulse)*

Pick the preset Galaxy S10 · Android 12 · US · premium · app 3.1.0.

You will see `off: outside the rollout %` beside Player v2: this device's bucket is 5, and at 5%
only buckets 0 to 4 get the flag.

### 5. Widen the rollout to 25% {#quarter}

*Your backend*

Run the story's step 2, which advances the schedule to its second stage:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 2
```

You will see `Rollout 5% → 25%`. Then check the `quarter` moment:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment quarter --api-url http://localhost:8000 --profile full
```

You will see `8 of 8 assertions passed`.

### 6. The phone gets the new player {#android-12-phone-in}

*App (StreamPulse)*

Press Refresh now.

You will see `on: inside the rollout %` beside Player v2: bucket 5 is under 25.

### 7. Crash on Android 12 {#incident}

*Your backend*

Run the story's step 3. It runs the traffic generator's crash incident 90 seconds at a time:
Android 12 devices only, where 40% of those with Player v2 on crash when the player opens and
relaunch, each crash reported the way StreamPulse's server forwards it. With automatic rollbacks
on, it goes on until the flag is rolled back, at most 5 rounds:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 3
```

You will see `above the 5% critical threshold` in the line about the error rate: the flag is
critical now, or it was when the monitor rolled it back.

### 8. The safety monitor rolls it back {#rolled-back}

*Your backend*

Run the story's step 4, which waits for the safety monitor to roll the flag back to 5%, its
configuration's rollback percentage:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 4
```

The story rolls back by hand, as the demo administrator, only after two of the monitor's passes
have run without a rollback, or when no pass runs for 6 minutes. Then check the `rolled-back`
moment:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment rolled-back --api-url http://localhost:8000 --profile full
```

You will see `9 of 9 assertions passed`: Player v2 at 5% with the employee rule kept, the
schedule paused with stage 2 in progress, and the flag's latest rollback in its audit history,
from 25% to 5%, pausing the schedule.

### 9. The phone is back on the classic player {#android-12-phone-out}

*App (StreamPulse)*

Press Refresh now again.

You will see `off: outside the rollout %` beside Player v2.

### 10. Serve the fixed build {#fixed-build}

*Your backend*

The crash is fixed in app version 3.2.1. Run the story's step 5, which adds the rule
`app_version semver_gte 3.2.1` beside the employee rule:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 5
```

You will see `Added rule: app_version semver_gte 3.2.1 → 100% (kept: employee equals true)`.
Then check the `fixed-build` moment:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment fixed-build --api-url http://localhost:8000 --profile full
```

You will see `9 of 9 assertions passed`.

### 11. Update the phone to 3.2.1 {#android-12-phone-fixed}

*App (StreamPulse)*

Change App version to 3.2.1 and press Apply device.

You will see `on: matched a targeting rule` beside Player v2.

### 12. Resume the rollout at 50% {#half}

*Your backend*

Run the story's step 6. It waits until the flag is healthy again, its error rate over the last
15 minutes back at 5% or below, then resumes the schedule the rollback paused and advances it to
its third stage:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 6
```

You will see the rollout at 50% and
`Resumed the rollout schedule (the rollback in step 4 paused it).` Then check the `half` moment:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment half --api-url http://localhost:8000 --profile full
```

You will see `9 of 9 assertions passed`.

### 13. Roll out to everyone {#complete}

*Your backend*

Run the story's step 7, which advances the schedule to its last stage, completes it and removes
the rules, which no device needs at 100%:

```{.bash skip reason="demo: runs the rollout story against the demo stack"}
python demo/streampulse/simulator/rollout_story.py --step 7
```

You will see `Rollout is now 100%` and `Removed the targeting rules`. Then check the `complete`
moment:

```{.bash skip reason="demo: checks the demo stack against the answer key"}
export CONTROLVAR_JOURNEY_TOKEN="$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' -d '{"email":"admin@demo.com","password":"Demo1234!"}' | jq -r .access_token)"
export CONTROLVAR_JOURNEY_API_KEY="$(cat demo/streampulse/.api_key)"
python tests/ground_truth/journey_check.py tests/ground_truth/journeys/version-gated-rollout.toml --moment complete --api-url http://localhost:8000 --profile full
```

You will see `9 of 9 assertions passed`.

## How the demo's traffic was generated {#traffic}

The traffic generator `./demo/setup-local.sh` starts, `demo/streampulse/simulator/traffic.py`
with `--rate 3`, calls the public API with the app's key: 3 sessions a second, each from one of
its devices, evaluating StreamPulse's flags with the device's attributes as context. Its devices
keep the app version each drew: 3.1.0, 3.2.0 and 3.2.1 for 30%, 50% and 20% of them. Its
evaluations of Player v2 count toward that flag's error rate's denominator, so the incident's
crashes are measured against this traffic.

The curve below, version 3.2.1's adoption, is the generator's adoption scenario
(`--scenario adoption`), which its history plans use; the stack runs without it, so its devices
keep their 30/50/20 mix. In such a plan each device moves to 3.2.1 on the day its own draw meets
the curve, read straight between rows:

| Days after the release | Devices on 3.2.1 |
|---|---|
| 0 | 0% |
| 1 | 1% |
| 2 | 2% |
| 3 | 5% |
| 4 | 10% |
| 5 | 20% |
| 6 | 50% |
| 7 | 70% |
| 14 | 85% |
| 28 | 95% |
| 90 | 99% |

The answer key's adoption rows are that plan's day by day, held by unit tests rather than
walked here. In your app, real traffic replaces all of this.

## Read the result and decide {#decide}

Each check prints one line per row of the answer key, then `N of N assertions passed`, and exits
1 if any row fails. The key's moments, in order:

| Moment | After | Player v2 | Rules | Schedule | Rows |
|---|---|---|---|---|---|
| `internal-5` | the scheduler's first pass | 5% | employee | active, none in progress | 9 |
| `quarter` | story step 2 | 25% | employee | active, stage 2 in progress | 8 |
| `rolled-back` | story step 4 | 5% | employee | paused, stage 2 in progress | 9 |
| `fixed-build` | story step 5 | 5% | employee, app 3.2.1 or later | paused, stage 2 in progress | 9 |
| `half` | story step 6 | 50% | employee, app 3.2.1 or later | active, stage 3 in progress | 9 |
| `complete` | story step 7 | 100% | none | completed, none in progress | 9 |

The rollout failed at 25% and recovered. The rollback took the new player away from the devices
that crashed without a person acting, and employees kept it. Serving 3.2.1 by its version before
resuming gave the fixed build the new player at once while the older builds waited. Resume only
once the flag is healthy: the safety monitor would roll a critical flag straight back.

## Pitfalls {#pitfalls}

- A rollback to 0% turns the flag off for everyone, employees included; a rollback to 5% lowers
  only the global percentage, so devices a rule matches keep their rule's answer. See
  [What a rollback changes](../feature-flags/safety.md#what-a-rollback-changes).
- A rollback pauses the flag's active schedules, and no stage raises the flag again until you
  resume it, as the story's step 6 does.
- A crash report counts toward the error rate and a rollback only when your server forwards it
  with a server-side key, not when the app sends it itself; see
  [Which errors count](../feature-flags/safety.md#which-errors-count).
- A rate just over the limit can fall back under it between two of the monitor's passes, once the
  crashes stop and the steady traffic dilutes them, so the story keeps the incident going until
  the flag is rolled back.
- Only a manual stage can be advanced, so the story switches each time-based stage to manual
  before it advances it; see
  [Manual Advancement](../feature-flags/rollouts.md#manual-advancement).

## What this use case covers {#covered}

- Targeting rules on a device attribute and on the app version
  ([Targeting & Rules](../Enhanced_Rules_Engine_Reference.md)).
- A rollout schedule of four stages, paused and resumed
  ([Gradual Rollouts](../feature-flags/rollouts.md)).
- A flag's safety configuration and its automatic rollback
  ([Safety Monitoring](../feature-flags/safety.md)).

Not covered:

- When the check turns unhealthy, and who rolled back: the key asserts neither the error rate
  nor the moment it crosses 5%, and the `rolled-back` moment holds whether the monitor or the
  story rolled back.
- The rollback's Slack alert and webhook event, sent only where they are configured; see
  [Slack & Email](../api/alerting.md).
- Changing the rules in the dashboard: the story changes them through the API.
- Approvals: the story advances each stage as soon as it runs; a manual last stage is the
  approval gate [Gradual Rollouts](../feature-flags/rollouts.md#manual-advancement) recommends.
- A recording of these steps.
