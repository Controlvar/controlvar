# Roadmap

This file is for anyone deciding whether to use Controlvar or to contribute to it. It says where
the project is heading, in three horizons: **Now**, **Next** and **Later**. There are no dates.
Each theme has a goal and links the public issues that carry its work; an item with no issue yet
has no link.

It is a plan, not a promise, and the order can change; what people running Controlvar report
weighs most. We aim to review it monthly, and each update comes with a short note on what changed
and why. An item is removed when it is done or stops earning its place, and the note says why.

## Now

**Goal: what the first users hit gets fixed, and the cheapest gaps close.** An item in Now can move
to Next if something more urgent comes up.

- **What you report comes first.** A bug reported by someone running Controlvar comes before
  everything else on this page.
- **Dashboard sign-in through the Cognito Hosted UI (beta), checked against a real user pool**
  ([#708](https://github.com/Controlvar/controlvar/issues/708)).
- **Warehouse analysis on Databricks**
  ([#1605](https://github.com/Controlvar/controlvar/issues/1605)).
- **SDKs on their registries:** an SDK that installs from a clone today is published to its
  registry when someone asks for it, with the exposure hook. The JavaScript and Python SDKs gain
  the `alias` call in their next releases.
- **Ratio, funnel and retention metrics, an activation metric, and delay and lookback windows**
  ([#2599](https://github.com/Controlvar/controlvar/issues/2599)).

## Next

**Goal: a team can move its flags and experiments here and run them the way it already does, with
the guardrails it expects.**

- **Dashboard screens** for what only the API does today
  ([#2285](https://github.com/Controlvar/controlvar/issues/2285)), next a flag's evaluations,
  latency and error log ([#2275](https://github.com/Controlvar/controlvar/issues/2275)) and tags
  ([#2280](https://github.com/Controlvar/controlvar/issues/2280)).
- **Guardrails on revenue, count and duration metrics** that pause an experiment or roll a flag
  back ([#2218](https://github.com/Controlvar/controlvar/issues/2218)).

## Later

**Goal: depth for larger teams, and for teams whose data lives in a warehouse.**

- Events from Segment or RudderStack counted as conversions.
- API keys that belong to a service, not a person
  ([#657](https://github.com/Controlvar/controlvar/issues/657)), and a Terraform provider.
- One owner tier: the admin role and superuser access tied together
  ([#758](https://github.com/Controlvar/controlvar/issues/758)); and SCIM provisioning.
- Warehouse analysis (beta, full profile) works today on Snowflake, BigQuery and Amazon Redshift. It
  gains Athena ([#908](https://github.com/Controlvar/controlvar/issues/908)) and ClickHouse, and
  intervals and the impact for mean metrics.
- Workspaces that keep teams' experiments and flags apart, not only group people.
- Holdout results for mean metrics ([#835](https://github.com/Controlvar/controlvar/issues/835)).
- Quantile metrics, and metrics defined from dbt models.
- Streaming flag changes to the relay.
- Local evaluation in more server SDKs, including segments and the advanced operators.
- Changes through the MCP server, under the same role checks, with a person approving risky ones.
- PagerDuty, and more Slack events, when people ask for them.
- The one-command AWS installer out of beta
  ([#1299](https://github.com/Controlvar/controlvar/issues/1299)).
- Scheduled flag changes beyond rollout schedules.

## What we won't do

- **No paid or proprietary feature tier.** Controlvar is an open-source project. Shipped code stays
  open source: the core, the optional modules and the dashboard under Apache-2.0, the client SDKs
  under MIT. Everything on this page lands in that code, SCIM included.
- **No product analytics or session replay.** Controlvar sends exposures to the tools that do this,
  and its warehouse analysis (beta) reads your own tables.
- **Not planned unless users ask:** interleaving, switchbacks, contextual bandits, an AI-assisted
  visual editor, post-stratification, and effects for a rules segment's members beyond breakdowns.
- **No dates on this page.** A date we cannot keep is worse than none.

## How to influence it

- **Open an issue** that describes the problem you are trying to solve, before the solution.
- **Add a 👍** to the issues that matter to you. Reactions inform priority; they are not a queue.
- To contribute code or documentation, see [CONTRIBUTING.md](CONTRIBUTING.md).

## What changed

**After 0.52.0.** Releases 0.48.0 to 0.51.0 finished most of Next, so these items leave the page:

- flag delivery: the flag relay (beta) and multi-way flags;
- release workflow: flag environments with approvals (beta) and flag prerequisites;
- statistics: the metric library (beta), and every results view of a mean metric, with CUPED
  (beta) and winsorization;
- also: SAML sign-in from the dashboard, linking a visitor's ids (beta), data retention and erasing
  one person's data (beta), moving flags in and out (beta), and rollback on an outside alert
  (beta).

Microsoft Entra ID sign-in (beta) is merged and ships in the next release. The visual editor
(beta) leaves Now: the dashboard offers it from 0.51.0. Cognito sign-in stays, narrowed to a check
against a real user pool. Guardrails stay for what is left: those on revenue, count and duration
metrics that pause an experiment or roll a flag back. Dashboard screens now link the open umbrella
issue, #2285. The MCP item loses its link: #1607, now closed, was the issue for the read-only
server. Ratio, funnel and retention metrics, an activation metric, and delay and lookback windows
join Now (#2599), so retention metrics leave What we won't do, and the Later line keeps quantile
metrics and metrics defined from dbt models.
