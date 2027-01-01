# What Controlvar does today

The main capabilities of Controlvar, one line each, grouped by area; each line links the page that explains it.
**(beta)** marks a capability its own page calls beta; each route's level is in [API stability](api/stability.md). **(full profile)** marks a capability of the optional modules ([Modules & Profiles](getting-started/modules.md)).
What Controlvar does not do is in [Limitations](getting-started/limitations.md), and what is planned, Now, Next and Later, is in the [roadmap](https://github.com/Controlvar/controlvar/blob/main/ROADMAP.md).

## Experiments and statistics

- [A/B and multivariate experiments](guides/user-guide.md#creating-an-experiment): the server assigns each user a variant, and the same user always gets the same one.
- [Frequentist results](api/endpoints.md#how-results-are-judged): judged at the experiment's confidence level, with Benjamini-Hochberg (the default) or Bonferroni correction across its variants.
- [Sequential testing](api/sequential-testing.md) (beta): mSPRT with always-valid confidence intervals, so you can read results at any time.
- [Bayesian analysis](api/bayesian.md): each variant's chance to be best, the expected loss of choosing it, and a stopping recommendation.
- [CUPED](api/cuped.md) (beta): narrower intervals from each user's pre-experiment history, for conversion and mean metrics, on the results page and through the API.
- [Winsorization](api/cuped.md#winsorization): every results view of a revenue, count, duration or custom metric caps each user's total at the percentile you choose before it compares the variants.
- [Traffic coverage](api/endpoints.md#traffic-coverage-beta) (beta, API only): an experiment enrols a share of its eligible users, from 1 to 100%.
- [Guardrails](guides/user-guide.md#guardrails-beta) (beta): a metric's harm threshold, checked while the experiment runs, that alerts or pauses the experiment when a treatment does worse than the control.
- [Metric library](guides/user-guide.md#metric-library-beta) (beta): metrics you define once and pick when you create an experiment.
- [Visual experiments](guides/visual-experiments.md) (beta): text, images and styles changed on a page of your site in the visual editor, with no code.
- [Sample size planning](statistics/power-analysis.md): the Power Calculator and guided setup before an experiment, and the results page's Sample Size tab during it.
- [Multi-armed bandits](api/multi-armed-bandit.md): new users go more often to the variants that perform better.
- [Mutual exclusion groups and a global holdout](api/mutual-exclusion-groups.md): a user joins at most one experiment of a group, and the holdout keeps a share of new users out of every experiment (its results are beta).
- [Breakdowns](api/dimensional-analysis.md): results by a user attribute such as device or country, flagged when the effect differs between segments.
- [Results for one saved segment](api/dimensional-analysis.md#results-for-one-saved-segment) (beta, exploratory): an experiment's results counted only for the users in one ID-list segment.
- [Interaction detection](api/interaction-detection.md): a scan for running experiments that share users, and a test of one pair of them (beta).
- [Live results](websocket-streaming.md): a WebSocket that sends an experiment's results every 30 seconds by default.
- [Scheduling](guides/user-guide.md#creating-an-experiment): start and end dates that the scheduler acts on, and a scheduled resume after a pause.
- [Balanced split within groups](guides/balance-within-groups.md) (beta): each group of users, by an attribute or a saved segment, gets the experiment's split among themselves, with results for each group.
- [Split URL experiments](api/split-url.md) (full profile, beta): each variant is its own page, and your server or edge sends each visitor to theirs.
- [CloudFront edge router](api/split-url.md#the-cloudfront-edge-router) (full profile, beta): on AWS, a CloudFront distribution you deploy in front of your site sends each visitor of a split URL experiment to their page.
- [Warehouse analysis](api/warehouse-analytics.md) (full profile, beta): an experiment's analysis run on tables in your own Snowflake, BigQuery, Amazon Redshift or Databricks warehouse.
- [LLM experiments](llm-evaluation/overview.md): users split between model variants, with an optional LLM judge that scores the answers.

## Feature flags and rollouts

- [Feature flags](feature-flags/create.md): on or off for each user, or serving a string, number or JSON value instead.
- [Rollout percentage](feature-flags/create.md): a flag is on for a share of users, and a targeting rule can give the users it matches their own share.
- [Flag environments](feature-flags/environments.md) (beta): a flag has its own settings in production, staging and development, and a promotion copies its status, rollout percentage, targeting rules and split from one into another.
- [Environment API keys](feature-flags/environments.md#keys-and-environments) (beta): an API key belongs to one environment and is answered that environment's flags; experiments and event tracking take production keys only.
- [Multi-way flags](feature-flags/multi-way.md): a string, number or JSON flag serves one of 3 to 10 values by weight, or a targeting rule's own value.
- [Flag prerequisites](feature-flags/create.md#optional-require-other-flags) (beta): a flag is on for a user only while each flag it requires gives that user what it requires.
- [Approvals](feature-flags/environments.md#approvals-beta) (beta): in an environment that requires approval, a change to what it serves waits until another user approves it.
- [Rollout schedules](feature-flags/rollouts.md): a flag's percentage raised in stages, each started at its date or by hand.
- [Rollout guardrails](feature-flags/rollouts.md#guardrails-beta) (beta): a schedule's harm thresholds on conversion metrics, checked while it runs, that alert or roll the flag back.
- [Alert hooks](feature-flags/safety.md#alert-hooks-beta) (beta): an alert from your own monitoring rolls back the flags a hook covers.
- [Moving flags in and out](feature-flags/moving-flags.md) (beta): flags and segments exported as one document, LaunchDarkly and Unleash exports converted, and an import that dry runs first.
- [Flag relay](self-hosting/flag-relay.md) (beta): answers your applications' flag checks beside them from the server's ruleset, also while it cannot reach the server.
- [Safety monitoring](feature-flags/safety.md): each active flag's error rate and latency checked against your thresholds, and an automatic rollback on a breach when you turn that on.
- [Turning a flag off](feature-flags/kill-switch.md): the server answers off from the next evaluation, and each SDK once its cached answer expires.
- [Stale flags](feature-flags/stale-flags.md): the flag list marks a flag that looks ready to remove, and says why; listing changes no flag.
- [Archiving and deleting a flag](feature-flags/create.md#archived-flags): an archived flag answers every evaluation as off and can be unarchived; a delete removes it for good; the dashboard does both.
- [Slack alerts](api/alerting.md): a message when the safety monitor rolls a flag back, a rollout stage advances, a guardrail is breached (beta), or the scheduler starts, resumes or completes an experiment.

## Targeting and segments

- [Targeting rules](Enhanced_Rules_Engine_Reference.md): more than 20 operators, including semantic versions, geo-distance and time windows, answered the same way for flags and experiments.
- [Experiment eligibility](api/endpoints.md#assign-user-to-experiment): a new user whom the global holdout, an exclusion group or the experiment's targeting keeps out gets the control variant, and no assignment is recorded for them.
- [Segments](guides/segments.md): a named group of users, by rules or by an uploaded list of user ids, that a flag or an experiment can target (adding and removing ids is beta).
- [Linking a visitor's ids](guides/identity.md) (beta): once your backend links an anonymous id to a known one, both get the same assignment in each experiment.

## SDKs and the MCP server

- [16 SDKs](sdk-guide.md#sdk-status) for experiment assignment, flag evaluation and event tracking; 13 of them run against a live API in CI.
- [Released SDKs](sdk-guide.md#sdk-status): the JavaScript, React, React Native, Python, Java and .NET SDKs and the OpenFeature providers are on npm, PyPI, Maven Central or NuGet, and the Go SDK installs by module path.
- [Local evaluation](sdk/local-evaluation.md) (beta): the JavaScript and Python SDKs answer flags in a server process from a downloaded ruleset, with no request per evaluation.
- [Exposure hook](sdk/exposure-hook.md): the JavaScript, Python, Go, React, React Native, Java and .NET SDKs call your function when a user is enrolled, so you can send the exposure to your analytics tool.
- [The MCP server](mcp-server.md): an AI assistant starts it on your computer to read your flags, experiments and results with your API key; it changes no flag or experiment.

## The dashboard

- [Guided setup](guides/experiment-wizard.md): an A/B or multivariate experiment in five steps, with an optional sample-size estimate.
- [The results page](guides/user-guide.md#reading-results): each variant's users, the planned sample reached, the leading variant and the sample ratio check.
- [Effect size and intervals](guides/user-guide.md#reading-results): the results table gives each variant's effect size, its own interval, and the interval of its change from the control.
- [Results as CSV](guides/user-guide.md#exporting-results): the results page saves an experiment's variant rows as a CSV file.
- [Bayesian priors at creation](guides/user-guide.md#creating-an-experiment): the prior alpha and beta, loss threshold and credible level, set when you create an experiment with Bayesian analysis on.
- [Rollout schedule settings](feature-flags/rollouts.md#in-the-dashboard): a schedule's dates, maximum percentage and minimum stage duration, set when you create it and edited while it is a draft or paused.
- [Experiment pages](guides/dashboard-and-api.md): start, pause, resume and complete an experiment, clone it, and edit, schedule or delete a draft.
- [Administration](guides/dashboard-and-api.md): users and their roles, API keys, and the audit log, which downloads as CSV or JSON (the download is beta).
- [What has a screen and what is API only](guides/dashboard-and-api.md), capability by capability.

## Self-hosting and deployment

- [Docker Compose](https://github.com/Controlvar/controlvar/blob/main/deploy/compose/README.md): one host, on the published images; it builds nothing.
- [Kubernetes](self-hosting/kubernetes.md): a Helm chart, which CI installs on a kind cluster.
- [AWS CDK](self-hosting/cdk.md): stacks that provision the API, the dashboard and their data stores in your AWS account.
- [AWS installer](self-hosting/aws-install.md) (beta): one command that runs the CDK steps for you, for the core profile in us-west-2.
- [Signed releases](self-hosting/releases.md#verifying-what-you-pulled): each image is signed with cosign and carries an SBOM, and you can verify both.
- [Two profiles](getting-started/modules.md): core, and full with the optional modules; `GET /api/v1/modules` says which one is running.
- [Upgrading Docker Compose](https://github.com/Controlvar/controlvar/blob/main/deploy/compose/README.md): move a running stack to a newer release and keep its database; CI rehearses it from the previous release's images.
- [Demo mode](getting-started/environment-setup.md#demo-mode): `DEMO_MODE=true` makes the API read-only for a public demo install, off by default.
- [Monitoring](self-hosting/monitoring.md): Prometheus metrics at `/metrics`, structured logs and health probes.
- [Data retention](self-hosting/data-retention.md) (beta): `EVENT_AND_ASSIGNMENT_RETENTION_DAYS` deletes the assignments and events of experiments that ended long enough ago, and is off by default.

## Security, roles and audit

- [Four built-in roles](rbac/README.md): Admin, Developer, Analyst, Viewer.
- [Custom roles and grants](api/rbac.md) (full profile): roles beyond the four, and permissions granted to one user, optionally until a date.
- [Audit log](api/audit-logging.md): the changes people make through the API to flags, experiments, segments, rollout schedules, API keys, users and settings, and no API edits or deletes an entry.
- [Signed audit events and compliance reports](api/compliance.md) (full profile): HMAC-signed events, SOC 2 and ISO 27001 reports, and an audit export.
- [API keys](security/api-keys.md): shown once and stored hashed, with scopes for local evaluation and the MCP server.
- [Two-step sign-in](auth/two-factor.md): with local sign-in, an account can turn on a second step, a code from an authenticator app or a recovery code after the password.
- [Erasing one app user's data](api/erase-user-data.md) (beta): a superuser deletes everything Controlvar stores under one `user_id` your app sent.
- [Single sign-on](auth/sso.md) (full profile): SAML 2.0 and OIDC providers, Microsoft Entra ID among them (beta), with an account created at a user's first sign-in and roles mapped from the provider's groups.
- [HIPAA module](hipaa/overview.md) (full profile): PHI encryption, a PHI access log and BAA records.
- [Workspaces](workspaces/overview.md) (full profile): users grouped into teams; a workspace role does not decide access to experiments and flags.
