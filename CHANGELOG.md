# Changelog

Notable changes to Experimently. Dates are release dates.

This file is written by hand, and is a carry-over from when this repository
was published by exporting a private one: release-please ran there, and its
commit links pointed at hashes this repository does not contain, because the
export rewrote history. Development moved here on 2026-09-25, so that no
longer applies and release-please can generate this file directly. Until it
does, entries below 0.2.2 are hand-written and the links in them are the
reason why.

## [0.54.0](https://github.com/Controlvar/controlvar/compare/v0.53.0...v0.54.0) (2027-01-02)


### Features

* **experiments:** an activation event limits the results to the users who sent it ([#2789](https://github.com/Controlvar/controlvar/issues/2789)) ([1400db7](https://github.com/Controlvar/controlvar/commit/1400db710631e6af185a9144dbed84e38ce33500))
* **metrics:** delay and lookback windows, and retention metrics ([#2731](https://github.com/Controlvar/controlvar/issues/2731)) ([f191f47](https://github.com/Controlvar/controlvar/commit/f191f475464a381b57e7b8ad11af955951411ea4))
* **metrics:** funnel metrics, each step compared over every assigned user ([#2788](https://github.com/Controlvar/controlvar/issues/2788)) ([7f2964c](https://github.com/Controlvar/controlvar/commit/7f2964cb29c708e4c7e2f3b4bd483796ec64db83))
* **metrics:** ratio metrics with a delta-method interval ([#2732](https://github.com/Controlvar/controlvar/issues/2732)) ([63929d7](https://github.com/Controlvar/controlvar/commit/63929d799716b76aae5477de44b27dff92766b96))


### Bug Fixes

* **api:** the API documents no longer give engine_version a default ([#2793](https://github.com/Controlvar/controlvar/issues/2793)) ([3d53e83](https://github.com/Controlvar/controlvar/commit/3d53e83f5ee783bf8cdde83118282740641a0ce5))
* **dashboard:** a rollback says apps can keep the old answer for up to 5 minutes ([#2761](https://github.com/Controlvar/controlvar/issues/2761)) ([90f00f9](https://github.com/Controlvar/controlvar/commit/90f00f9542fdc27054cef32fdec033a344874bdc))
* **dashboard:** say so when a value is newer than the dashboard ([#2762](https://github.com/Controlvar/controlvar/issues/2762)) ([bb230fc](https://github.com/Controlvar/controlvar/commit/bb230fcb80b589e0e078d687a36f406d9d3330c5))
* **dashboard:** say when a beta label is about the numbers ([#2760](https://github.com/Controlvar/controlvar/issues/2760)) ([aefad86](https://github.com/Controlvar/controlvar/commit/aefad8676776d84609fde45a9b15ffc1031e34a8))
* **dashboard:** say when a rollback has made a holdout's measured difference too small ([#2766](https://github.com/Controlvar/controlvar/issues/2766)) ([066be93](https://github.com/Controlvar/controlvar/commit/066be935476789a52017d508065169d597225e80))
* **holdout:** name early events as a cause when holdout results find none in the window ([#2765](https://github.com/Controlvar/controlvar/issues/2765)) ([cb2eafe](https://github.com/Controlvar/controlvar/commit/cb2eafe0a8786278827ec6e64ae1729087eae4a3))
* **scheduler:** run the bandit update once per interval however many API processes there are ([#2763](https://github.com/Controlvar/controlvar/issues/2763)) ([85e07bb](https://github.com/Controlvar/controlvar/commit/85e07bb96cca98d1da7a45b721d491d6d8f18c2d))
* **stats:** the Bayesian stopping rule needs 10 of each outcome in every variant ([#2781](https://github.com/Controlvar/controlvar/issues/2781)) ([2effb92](https://github.com/Controlvar/controlvar/commit/2effb92a78175b3d59d262febdb82d41e4331750))
* **warehouse:** a change to a saved Snowflake warehouse is kept while its new key is tested ([#2784](https://github.com/Controlvar/controlvar/issues/2784)) ([25aa596](https://github.com/Controlvar/controlvar/commit/25aa596653b19653f52d9c0db20b1d96bc045bc1))
* **warehouse:** an edit of a source and its validation no longer overwrite each other ([#2776](https://github.com/Controlvar/controlvar/issues/2776)) ([8d21bc8](https://github.com/Controlvar/controlvar/commit/8d21bc85bf98a28f8527f9d8cb067e98297cc83d))
* **warehouse:** publish a source's table as nullable in the API schema ([#2764](https://github.com/Controlvar/controlvar/issues/2764)) ([b28e3a0](https://github.com/Controlvar/controlvar/commit/b28e3a0d16d2b21b8e5a62e8943becf87e7b5063))


### Documentation

* **holdout:** say when a user is first seen and what excluded_users counts ([#2782](https://github.com/Controlvar/controlvar/issues/2782)) ([5f23496](https://github.com/Controlvar/controlvar/commit/5f234965ba15cca1d028acae7817a01bcd38ee54))
* how to run a factorial experiment ([#2743](https://github.com/Controlvar/controlvar/issues/2743)) ([f634f04](https://github.com/Controlvar/controlvar/commit/f634f0470592c09e08f64117f34be944375ad303))
* **stability:** what a beta feature must pass to become stable ([#2768](https://github.com/Controlvar/controlvar/issues/2768)) ([5d52304](https://github.com/Controlvar/controlvar/commit/5d52304e81bf5413c7b1a18327c587afab907ef6))

## [0.53.0](https://github.com/Controlvar/controlvar/compare/v0.52.0...v0.53.0) (2026-12-29)


### ⚠ BREAKING CHANGES

* **tracking:** event names that start with reserved:: are refused ([#2628](https://github.com/Controlvar/controlvar/issues/2628))

### Features

* **dashboard:** label the visual editor beta ([#2646](https://github.com/Controlvar/controlvar/issues/2646)) ([ca35cb8](https://github.com/Controlvar/controlvar/commit/ca35cb87bd91adff589e5901245213cacba75fcc))
* **dashboard:** record a ship or keep-control decision from the results page (beta) ([#2660](https://github.com/Controlvar/controlvar/issues/2660)) ([7f052da](https://github.com/Controlvar/controlvar/commit/7f052da6648abc1e26e07857797c7ecfc5b587ba))
* **dashboard:** show a metric type this dashboard does not know as read-only and refuse to save it ([#2611](https://github.com/Controlvar/controlvar/issues/2611)) ([4b36b36](https://github.com/Controlvar/controlvar/commit/4b36b36b4897ab96bc38bff875781f4834bdcdc7))
* **dashboard:** show the decision and each check on the results page, and set the criteria in the wizard ([#2656](https://github.com/Controlvar/controlvar/issues/2656)) ([1600b2b](https://github.com/Controlvar/controlvar/commit/1600b2b14d009e434cf940ec02b36d75d0d344a5))
* **dashboard:** the Databricks warehouse form ([#2739](https://github.com/Controlvar/controlvar/issues/2739)) ([13b9df0](https://github.com/Controlvar/controlvar/commit/13b9df0fad39d2941e8793e6b67c814f014294cb))
* **experiments:** add the decision criteria and decision record columns (schema only) ([10e3cc3](https://github.com/Controlvar/controlvar/commit/10e3cc3c001e8bc3b8979c62133f720210598569))
* **experiments:** record a ship or keep-control decision with a note (beta) ([#2658](https://github.com/Controlvar/controlvar/issues/2658)) ([116d97e](https://github.com/Controlvar/controlvar/commit/116d97e99cb4dff3e174e965efa533d52db6e672))
* **experiments:** set decision criteria on create and on a draft, and copy them on clone ([#2650](https://github.com/Controlvar/controlvar/issues/2650)) ([03737d6](https://github.com/Controlvar/controlvar/commit/03737d66f4498929fe962d2a1716dedddb7c01f5))
* **metrics:** add the columns for metric kinds, delay and lookback windows, and an experiment's activation event (schema only) ([91964d5](https://github.com/Controlvar/controlvar/commit/91964d599a0331aedb2d2dc035d17266c37f85cc))
* **results:** an experiment with decision criteria is decided from them, with every check ([#2648](https://github.com/Controlvar/controlvar/issues/2648)) ([77e4e79](https://github.com/Controlvar/controlvar/commit/77e4e79eb5f619ff8973d1e858292f1ba8417a2a))
* **sso:** sign in with Microsoft Entra ID, one tenant per configuration (beta) ([#2619](https://github.com/Controlvar/controlvar/issues/2619)) ([e8ff05c](https://github.com/Controlvar/controlvar/commit/e8ff05c2355e44ac55bce0570940295c6b9adc14))
* **tracking:** event names that start with reserved:: are refused ([#2628](https://github.com/Controlvar/controlvar/issues/2628)) ([122db4e](https://github.com/Controlvar/controlvar/commit/122db4e644df64e0e59e481ba5feb4db2cca5ffc))
* **warehouse:** enable Databricks (live run wl-databricks-20261227T010338Z-e215b854) ([#2740](https://github.com/Controlvar/controlvar/issues/2740)) ([0943c22](https://github.com/Controlvar/controlvar/commit/0943c223c2e199af57b06003e9eb4f5a5d09c0fa))
* **warehouse:** the Databricks warehouse type, its API and its migration ([#2737](https://github.com/Controlvar/controlvar/issues/2737)) ([bc17214](https://github.com/Controlvar/controlvar/commit/bc17214dc729094dd7b59362919ec6333a1a8452))


### Bug Fixes

* **api-keys:** an expires_at sent with Z or an offset is stored as that moment, whatever the database session's time zone ([#2625](https://github.com/Controlvar/controlvar/issues/2625)) ([3ff574e](https://github.com/Controlvar/controlvar/commit/3ff574e1c465bdd7321cbcfae31d3c01aa9f6a16))
* **api:** a user id containing a slash is answered on the user-flags and assignments routes ([#2647](https://github.com/Controlvar/controlvar/issues/2647)) ([a4bede1](https://github.com/Controlvar/controlvar/commit/a4bede174ef06c668c6fe40c8b77d29fc8a0e249))
* **api:** an API key expiry or rollout schedule date whose UTC instant is outside years 1-9999 answers 422 ([#2607](https://github.com/Controlvar/controlvar/issues/2607)) ([60e271a](https://github.com/Controlvar/controlvar/commit/60e271a6628b2d27b06241f0173fd7242acd6bba))
* **audit:** record decision criteria when an experiment is created and when a draft changes them ([#2661](https://github.com/Controlvar/controlvar/issues/2661)) ([967bfa9](https://github.com/Controlvar/controlvar/commit/967bfa9c904c8e9587b98e4f5053c58940c7a729))
* **dashboard:** a superuser can roll a flag back to 0% from its page while Production needs approval ([#2643](https://github.com/Controlvar/controlvar/issues/2643)) ([3ed9c5e](https://github.com/Controlvar/controlvar/commit/3ed9c5ed32d592a28590e4beb2dfd7060651a6e7))
* **dashboard:** keep keyboard focus and contrast, and reflow at 320 px ([#2606](https://github.com/Controlvar/controlvar/issues/2606)) ([352c7f9](https://github.com/Controlvar/controlvar/commit/352c7f9cca774472799c6b8b4e6308261e9f1bc7))
* **dashboard:** line up rollout stage rows, show select options in full, and keep variant configuration words intact ([#2654](https://github.com/Controlvar/controlvar/issues/2654)) ([4a309dc](https://github.com/Controlvar/controlvar/commit/4a309dcf7b5db5b4f472063fa26bdbd98eea5b7c))
* **dashboard:** no mid-word breaks in approvals, show p &lt; 0.001, a filter line for a person's history, every experiment in the group picker, 320 px on two pages, and a cache note when a flag is off ([#2722](https://github.com/Controlvar/controlvar/issues/2722)) ([aaaeab5](https://github.com/Controlvar/controlvar/commit/aaaeab5416097a635e0085fd8c8d08a0af2efe4a))
* **dashboard:** say a rollback pauses a schedule only when there is one, and show read-only roles a plain holdout field ([#2655](https://github.com/Controlvar/controlvar/issues/2655)) ([8fbd445](https://github.com/Controlvar/controlvar/commit/8fbd4456a9643360102ae6c2fa42cf50febe2d1a))
* **dashboard:** the Experiments list shows every experiment, not only the newest 100 ([#2640](https://github.com/Controlvar/controlvar/issues/2640)) ([d5bf019](https://github.com/Controlvar/controlvar/commit/d5bf019db78c18df56cda3d60d5e2bb701a17f0a))
* **dashboard:** the Feature Flags list shows every flag, not only the first 100 ([#2631](https://github.com/Controlvar/controlvar/issues/2631)) ([1ef1d3f](https://github.com/Controlvar/controlvar/commit/1ef1d3f4753c22c357f5e27bcfd8e411c4b5f19d))
* **demo:** the rollout story names the critical error rate when the safety monitor acts within a round ([#2742](https://github.com/Controlvar/controlvar/issues/2742)) ([27a848c](https://github.com/Controlvar/controlvar/commit/27a848c3cb0e68e3208ac5f2f078877e3ac8f4ae))
* **demo:** the StreamPulse demo fits a 390 px phone screen ([#2653](https://github.com/Controlvar/controlvar/issues/2653)) ([645bcee](https://github.com/Controlvar/controlvar/commit/645bcee0fff1ae130dcdfdeba71d063249e37559))
* **experiments:** archiving a running experiment records its end date ([#2605](https://github.com/Controlvar/controlvar/issues/2605)) ([d795886](https://github.com/Controlvar/controlvar/commit/d7958865ad8acd38e56fea7039da7313b953fa6c))
* **flags:** bulk-toggle reports an id that is not a UUID as a failed result ([#2673](https://github.com/Controlvar/controlvar/issues/2673)) ([6d18df9](https://github.com/Controlvar/controlvar/commit/6d18df98579f94064da05528d02cf0b5c23113f4))
* **results:** an ended experiment's Bayesian decision no longer reads Continue, and the sample ratio line no longer says the split matches ([#2724](https://github.com/Controlvar/controlvar/issues/2724)) ([05bd2a5](https://github.com/Controlvar/controlvar/commit/05bd2a55a49946ccea2cea0368e2342090e7f736))
* **results:** an experiment's duration counts the days it has run, not the days to its scheduled end ([#2620](https://github.com/Controlvar/controlvar/issues/2620)) ([730356c](https://github.com/Controlvar/controlvar/commit/730356cae966888ff46857ba33c5562644bbd360))
* **results:** the daily series of a running experiment ends today, not on its scheduled end date ([#2621](https://github.com/Controlvar/controlvar/issues/2621)) ([81f813d](https://github.com/Controlvar/controlvar/commit/81f813d03b488322338c4ca695323b2271e19b98))
* **results:** the live and sequential days of an ended experiment stop at its end date ([#2651](https://github.com/Controlvar/controlvar/issues/2651)) ([001fc66](https://github.com/Controlvar/controlvar/commit/001fc66310a9a3f76578a410b8e1b5ce06260e3c))
* **results:** the sequential analysis names the variant it tests and the control ([#2652](https://github.com/Controlvar/controlvar/issues/2652)) ([84907f4](https://github.com/Controlvar/controlvar/commit/84907f432f66b023cbbd35823eb302dbee06403a))
* **sso:** an OIDC ID token whose expiry is not a finite number is refused ([#2618](https://github.com/Controlvar/controlvar/issues/2618)) ([1479d51](https://github.com/Controlvar/controlvar/commit/1479d51868f002c1576c34b1a190cf9541c17c86))
* **sso:** OIDC sign-in refuses a malformed answer from the token endpoint with 400 instead of a server error ([#2617](https://github.com/Controlvar/controlvar/issues/2617)) ([fef4ae1](https://github.com/Controlvar/controlvar/commit/fef4ae1197a7ccf3d2a15ec9381077e70a077c60))
* **warehouse:** dashboard runs use the experiment's confidence level and correction ([#2730](https://github.com/Controlvar/controlvar/issues/2730)) ([6f744d4](https://github.com/Controlvar/controlvar/commit/6f744d477460386f8c0bf168362663acbd566642))
* **warehouse:** Databricks reads a refused statement's SQL state from the field it is sent in ([#2718](https://github.com/Controlvar/controlvar/issues/2718)) ([f2ca186](https://github.com/Controlvar/controlvar/commit/f2ca186eca9d2bd634e0309ac2a031e6e1509b30))
* **warehouse:** Databricks statements wait on the server and are cancelled there ([#2603](https://github.com/Controlvar/controlvar/issues/2603)) ([cb5b1c6](https://github.com/Controlvar/controlvar/commit/cb5b1c670dda05b05c807f6088accd05aad1b93d))


### Documentation

* **api:** mark the results' decision field beta, and list two changed answers ([#2738](https://github.com/Controlvar/controlvar/issues/2738)) ([9c118fb](https://github.com/Controlvar/controlvar/commit/9c118fbf3e98eca20d4a6430edf47dc25f1dbc00))
* **audit:** list alert_hook among the entity_type filter's values ([#2668](https://github.com/Controlvar/controlvar/issues/2668)) ([c298215](https://github.com/Controlvar/controlvar/commit/c2982150aa818e279bccf6b2ae587c4f3394490b))
* bring the roadmap up to date with 0.48.0 to 0.52.0 ([#2645](https://github.com/Controlvar/controlvar/issues/2645)) ([d5f63cc](https://github.com/Controlvar/controlvar/commit/d5f63cc8d2e3f9df3cd087dc5feeb0ce30b8fe7b))
* correct the status statements that lag 0.51.0 and 0.52.0 ([#2638](https://github.com/Controlvar/controlvar/issues/2638)) ([6ba36b2](https://github.com/Controlvar/controlvar/commit/6ba36b234c46f867c98b64f30ac165e2dd8509fd))
* **experiments:** describe recording a decision ([#2662](https://github.com/Controlvar/controlvar/issues/2662)) ([19e877b](https://github.com/Controlvar/controlvar/commit/19e877bd3bd623af30f0bbc0c768bac1f8889c04))
* **experiments:** explain decision criteria, and seed them on two demo experiments ([#2657](https://github.com/Controlvar/controlvar/issues/2657)) ([7518211](https://github.com/Controlvar/controlvar/commit/751821101e307e2f752b669947af495afb116d74))
* **experiments:** pin the worked example's numbers to the page, and correct the MCP winner sentence ([#2659](https://github.com/Controlvar/controlvar/issues/2659)) ([726d4e6](https://github.com/Controlvar/controlvar/commit/726d4e63bd6876b1b601cb118c9914b7c38c8efe))
* list what shipped in 0.48.0 to 0.52.0, and document alert hooks ([#2639](https://github.com/Controlvar/controlvar/issues/2639)) ([906201f](https://github.com/Controlvar/controlvar/commit/906201f1ff75eb0b358e7d261acdde700bfc82d0))
* the SDK quick starts use keys the demo seed creates, and the guides state the CORS, version and assign-first rules ([#2721](https://github.com/Controlvar/controlvar/issues/2721)) ([cf43bbe](https://github.com/Controlvar/controlvar/commit/cf43bbe6a72e8fe35fe5fbd358bd738c1364864d))
* warehouse analysis (beta) runs on Snowflake, BigQuery and Amazon Redshift today ([#2716](https://github.com/Controlvar/controlvar/issues/2716)) ([d91b0f7](https://github.com/Controlvar/controlvar/commit/d91b0f7cac2b126233c3653ba7d2a120b0e88c9a))


### Build System

* the licence check accepts "BSD-3-Clause AND MIT" ([#2749](https://github.com/Controlvar/controlvar/issues/2749)) ([b240964](https://github.com/Controlvar/controlvar/commit/b240964610c488433ce1d3a9723f41a0cdccb3cb))

## [0.52.0](https://github.com/Controlvar/controlvar/compare/v0.51.0...v0.52.0) (2026-12-19)


### ⚠ BREAKING CHANGES

* **experiments:** `PUT /api/v1/experiments/{id}` answers 400 for a body carrying `optimization_type` once the experiment has left draft, even the stored value; clone the experiment to change it.

### Features

* **demo:** a ShopLab landing page scenario for traffic generator history plans ([#2592](https://github.com/Controlvar/controlvar/issues/2592)) ([893ed70](https://github.com/Controlvar/controlvar/commit/893ed70aa65529d933381512f87fc3cd6d9def44))
* **demo:** ShopLab landing pages split on its server by a split URL test ([#2593](https://github.com/Controlvar/controlvar/issues/2593)) ([b05a912](https://github.com/Controlvar/controlvar/commit/b05a91212ed6f7a48e51ebb24c839b56d389ee19))


### Bug Fixes

* **api:** POST evaluate answers for a flag whose key is activate, deactivate or unarchive ([#2588](https://github.com/Controlvar/controlvar/issues/2588)) ([e2cfd70](https://github.com/Controlvar/controlvar/commit/e2cfd70892213e3ca47bfee1ff5c0025b6a509cf))
* **dashboard:** holdout results lead with the interval that stays valid ([#2596](https://github.com/Controlvar/controlvar/issues/2596)) ([670c829](https://github.com/Controlvar/controlvar/commit/670c8298bb962b71d26ec66df98d614c54d9918a))
* **experiments:** optimization_type is fixed once an experiment leaves draft ([#2602](https://github.com/Controlvar/controlvar/issues/2602)) ([b78f235](https://github.com/Controlvar/controlvar/commit/b78f23515b07973a4096eb7dd817894aaa879640))
* **holdout:** the global holdout's always-valid interval keeps its error rate in each direction when read often ([#2586](https://github.com/Controlvar/controlvar/issues/2586)) ([3efdb8d](https://github.com/Controlvar/controlvar/commit/3efdb8dd094ff402b7194b99db6769a4605484c0))
* **metrics:** aggregates catch up after the scheduler was stopped ([#2590](https://github.com/Controlvar/controlvar/issues/2590)) ([44d64d5](https://github.com/Controlvar/controlvar/commit/44d64d57155375de578d9b687f3ce965001d2c0f))
* **metrics:** aggregates keep complete buckets in every time zone ([#2589](https://github.com/Controlvar/controlvar/issues/2589)) ([d598196](https://github.com/Controlvar/controlvar/commit/d598196289f1a1bd9f4fc14dbe043876a62e31ac))
* **metrics:** one key for the all-time total aggregate in every time zone ([#2597](https://github.com/Controlvar/controlvar/issues/2597)) ([eb81603](https://github.com/Controlvar/controlvar/commit/eb81603a105f8b6ed766002cbe73484b32f56637))
* **results:** the daily series counts each assignment on its UTC day ([#2595](https://github.com/Controlvar/controlvar/issues/2595)) ([574a083](https://github.com/Controlvar/controlvar/commit/574a083e37bb2639736ce76405dc44d916e8c27d))
* **results:** the sequential early-stop advice keeps its error rate at a large tau_squared ([#2600](https://github.com/Controlvar/controlvar/issues/2600)) ([b089a50](https://github.com/Controlvar/controlvar/commit/b089a508de448d78a7ea230dfc88e02c29bd289f))
* **sdk:** Python local evaluation keeps refreshing after a Retry-After that is not a finite number ([#2582](https://github.com/Controlvar/controlvar/issues/2582)) ([6bd8f79](https://github.com/Controlvar/controlvar/commit/6bd8f790ee6a7f5bb6391a7d3d15e8d802a2f091))
* **sdk:** the iOS, React Native and Flutter SDKs refuse an empty user id before sending ([#2587](https://github.com/Controlvar/controlvar/issues/2587)) ([e2fe078](https://github.com/Controlvar/controlvar/commit/e2fe078d21bba7ede9e73b2f5fb6787d29566788))
* **warehouse:** request the Databricks scope sql:restricted-query (not available yet) ([#2601](https://github.com/Controlvar/controlvar/issues/2601)) ([54d3b0b](https://github.com/Controlvar/controlvar/commit/54d3b0b49b002d96bb688760dd84dd420b7171a4))


### Documentation

* **architecture:** the technical guide says experiments accept the native targeting-rules shape too ([#2574](https://github.com/Controlvar/controlvar/issues/2574)) ([49fda72](https://github.com/Controlvar/controlvar/commit/49fda72d8baa5e98ee0e2f508c0c7afb6f7b6e1f))
* **use-cases:** a landing page split test guide, walked with its answer key ([#2594](https://github.com/Controlvar/controlvar/issues/2594)) ([8846f03](https://github.com/Controlvar/controlvar/commit/8846f03b0161742ac7539f8cafe74e17e6ab93e9))

## [0.51.0](https://github.com/Controlvar/controlvar/compare/v0.50.0...v0.51.0) (2026-12-14)


### ⚠ BREAKING CHANGES

* **api:** GET /api/v1/feature-flags/evaluate/{flag_key} answers 422 for an empty user_id, as POST does; it answered 200 and, with a production key, recorded the evaluation under the empty id. SDKs that send an empty id (Python, React, React Native, .NET EvaluateFlagAsync, Edge, Elixir, Flutter, iOS, PHP, Ruby) now get an error, the flag off or your default. JavaScript, Go, Java, Android and OpenFeature refuse an empty id before sending, as before. With their offline fallback on, the default, the iOS, React Native and Flutter SDKs instead keep serving an answer they stored for the empty id before the upgrade. iOS and React Native keep it until the stored answers are cleared, Flutter for the life of the process with its default in-memory store, or indefinitely with SharedPreferencesOfflineStore. Deleting the flag no longer removes that answer, because the 422 comes before the 404. iOS and Flutter give no error. React Native gives none until the stored answer is older than its cacheTtlMs (5 minutes by default), then reports one to onError on every call. A later change to the flag, a kill switch or a safety rollback included, does not reach those users. To fix it, send a non-empty id (one per install, for example) and clear the stored answers with clearOfflineCache on iOS and Flutter or clearStorage on React Native.
* **sso:** The SAML ACS, `POST /api/v1/auth/sso/saml/{config_id}/acs`, answers 303 to the dashboard instead of 200 with a JSON token, and `SAMLLoginResponse` is removed from the API document. A SAML sign-in started from the identity provider's portal is refused. Without python3-saml the ACS answers 501 and the dashboard does not start a SAML sign-in, in development and test too.

### Features

* **api:** check which page origins the visual editor accepts (not offered yet) ([#2473](https://github.com/Controlvar/controlvar/issues/2473)) ([957f1ce](https://github.com/Controlvar/controlvar/commit/957f1cec5b71e0cc559cc50ebf6d265e35f1a24e))
* **api:** export every flag and segment as one versioned document (beta) ([#2548](https://github.com/Controlvar/controlvar/issues/2548)) ([11ab4c4](https://github.com/Controlvar/controlvar/commit/11ab4c45f424dde3d7513f96b9dc651fc428497a))
* **api:** import a flag document, with a dry run first (beta) ([#2549](https://github.com/Controlvar/controlvar/issues/2549)) ([9eec69b](https://github.com/Controlvar/controlvar/commit/9eec69b1c14bd5d65054c07dbae1ccf89006a1f2))
* **api:** the flag ruleset in schema 2 (beta) on request, with split flags, rule values and prerequisites as local entries ([#2465](https://github.com/Controlvar/controlvar/issues/2465)) ([4c1a45d](https://github.com/Controlvar/controlvar/commit/4c1a45df22fec06e463644baf043dde9bbf0b6a7))
* **api:** visitor country from the CDN in front of the API ([#2565](https://github.com/Controlvar/controlvar/issues/2565)) ([41fbe40](https://github.com/Controlvar/controlvar/commit/41fbe4010e75fd1b913ce14cb0484c5a3f92ac13))
* **dashboard:** a visual experiment's results by website details, and the tag for its site (not offered yet) ([#2519](https://github.com/Controlvar/controlvar/issues/2519)) ([479fec8](https://github.com/Controlvar/controlvar/commit/479fec82d2a9b9a81a3ee0fca78e5c456de4c089))
* **dashboard:** create a visual experiment and open the visual editor ([#2564](https://github.com/Controlvar/controlvar/issues/2564)) ([4fc2f91](https://github.com/Controlvar/controlvar/commit/4fc2f91d00e8304708233c9a64d0a608c5ab837f))
* **dashboard:** fill a rollout schedule's guardrail from the metric library (beta) ([#2557](https://github.com/Controlvar/controlvar/issues/2557)) ([4ec98e2](https://github.com/Controlvar/controlvar/commit/4ec98e23b75fbcc5c14614dfc45dd34f55ef42bc))
* **dashboard:** manage the metric library, and add a metric from it (beta) ([d1b8a9e](https://github.com/Controlvar/controlvar/commit/d1b8a9e8055373cf8f36e507535cbf5ed0ac9c0f))
* **dashboard:** refresh the results page on demand ([#2472](https://github.com/Controlvar/controlvar/issues/2472)) ([fdecd21](https://github.com/Controlvar/controlvar/commit/fdecd21a78b878cdc3eb006f3b44a86b663e0ffa))
* **dashboard:** sequential testing settings at create, and on or off with its alpha on a draft ([#2518](https://github.com/Controlvar/controlvar/issues/2518)) ([6ae8c72](https://github.com/Controlvar/controlvar/commit/6ae8c72097fff69fc35146624212230460645d06))
* **dashboard:** set and see guardrails on a metric and on a rollout schedule (beta) ([#2556](https://github.com/Controlvar/controlvar/issues/2556)) ([6f308c4](https://github.com/Controlvar/controlvar/commit/6f308c489c91dff978721fa8290d23bfbaa163f7))
* **dashboard:** the dashboard image serves the visual editor's page script and its picker (not offered yet) ([#2463](https://github.com/Controlvar/controlvar/issues/2463)) ([bd29667](https://github.com/Controlvar/controlvar/commit/bd29667c71b6bf43534a88b5cbc93944c3f07063))
* **dashboard:** the power calculator plans a mean metric's sample size ([#2503](https://github.com/Controlvar/controlvar/issues/2503)) ([73e31fb](https://github.com/Controlvar/controlvar/commit/73e31fbc33d41f25c57d7dfe82bbecda4267aaf4))
* **dashboard:** the results summary says how a mean's totals were capped, and the wizard how a mean is planned ([#2507](https://github.com/Controlvar/controlvar/issues/2507)) ([274dd42](https://github.com/Controlvar/controlvar/commit/274dd42bd15e4ff965acbae9dd5505c2b513b46a))
* **dashboard:** turn CUPED or winsorization on when creating an experiment or on a draft ([#2517](https://github.com/Controlvar/controlvar/issues/2517)) ([c0f1aca](https://github.com/Controlvar/controlvar/commit/c0f1aca7e9e9724a7484eb313284fe05617d1410))
* **db:** add the alert_hooks table (schema only) ([195f102](https://github.com/Controlvar/controlvar/commit/195f1024fd059da4d6af513c4469f34a237b2abb))
* **db:** add the guardrails table (schema only) ([c632f2d](https://github.com/Controlvar/controlvar/commit/c632f2d5ce561140c4fcec3694334c95e5923c67))
* **demo:** ShopLab history plans with returning shoppers and whale orders ([#2537](https://github.com/Controlvar/controlvar/issues/2537)) ([10b33c3](https://github.com/Controlvar/controlvar/commit/10b33c384fd846b63274434677f3bc85f405ba1f))
* **demo:** ShopLab traffic generator rhythm, named scenarios and history plans ([#2474](https://github.com/Controlvar/controlvar/issues/2474)) ([cf7e6a3](https://github.com/Controlvar/controlvar/commit/cf7e6a30bbe5c2f3cd311a2186f0d595253474ad))
* **demo:** StreamPulse traffic generator rhythm, named scenarios and history plans ([#2535](https://github.com/Controlvar/controlvar/issues/2535)) ([62fb756](https://github.com/Controlvar/controlvar/commit/62fb756fa51c946a400e3f12419b21151861a510))
* **experiments:** a guardrail on an experiment metric alerts or pauses it (beta) ([#2497](https://github.com/Controlvar/controlvar/issues/2497)) ([bb3c75d](https://github.com/Controlvar/controlvar/commit/bb3c75d81ffca8da7cf0b74748470228387ae411))
* **experiments:** set an experiment's traffic coverage through the API, and raise it while it runs (beta) ([#2467](https://github.com/Controlvar/controlvar/issues/2467)) ([198c301](https://github.com/Controlvar/controlvar/commit/198c301d99a46928d90565d774ac5d43a04ab1be))
* **flags:** approval request list items carry a change summary (beta) ([#2466](https://github.com/Controlvar/controlvar/issues/2466)) ([27d31b6](https://github.com/Controlvar/controlvar/commit/27d31b69fcc6be38c3c334b9a176b5232e7ba32b))
* **flags:** let a superuser require approval for flag changes in an environment (beta) ([#2501](https://github.com/Controlvar/controlvar/issues/2501)) ([23d80b1](https://github.com/Controlvar/controlvar/commit/23d80b1cf075f3a881ec165d5acde3217f6970a0))
* **import:** convert a LaunchDarkly file into a flag document (beta) ([#2550](https://github.com/Controlvar/controlvar/issues/2550)) ([c37702e](https://github.com/Controlvar/controlvar/commit/c37702e3501389941858ec16171cebfd04b0c0a6))
* **import:** convert an Unleash file into a flag document (beta) ([#2551](https://github.com/Controlvar/controlvar/issues/2551)) ([4fefad6](https://github.com/Controlvar/controlvar/commit/4fefad676a6230f15f859a0158401ab1861f0093))
* **metrics:** add the metric library API and each metric's library link (beta) ([47c7856](https://github.com/Controlvar/controlvar/commit/47c78563cc03285585e0afea210264b18d809412))
* **metrics:** add the metric library table and each metric's library link (schema only) ([24540b5](https://github.com/Controlvar/controlvar/commit/24540b52f78b01de88e4886eaa428ab089ccf964))
* **relay:** run the flag relay beside the server in Docker Compose, under a relay profile ([#2488](https://github.com/Controlvar/controlvar/issues/2488)) ([5e7e6c5](https://github.com/Controlvar/controlvar/commit/5e7e6c507646ccd7f6367e14477cb049fbbaa163))
* **relay:** run the flag relay in the Helm chart, off by default ([#2523](https://github.com/Controlvar/controlvar/issues/2523)) ([9ccfce7](https://github.com/Controlvar/controlvar/commit/9ccfce74983d3168393b9ddcb036785a56942941))
* **relay:** the flag relay answers split flags, rules' own values and prerequisites itself, from ruleset schema 2 ([#2524](https://github.com/Controlvar/controlvar/issues/2524)) ([cef5380](https://github.com/Controlvar/controlvar/commit/cef5380868f48b6b92b9ccec545ed9c2be79d9dd))
* **relay:** the flag relay's image is published from this release on, signed and attested ([#2567](https://github.com/Controlvar/controlvar/issues/2567)) ([909aca8](https://github.com/Controlvar/controlvar/commit/909aca8028e1f24945e66117812d1f91ace1b266))
* **results:** add the guardrail check and its A/A battery (no caller yet) ([#2471](https://github.com/Controlvar/controlvar/issues/2471)) ([0e2c0ad](https://github.com/Controlvar/controlvar/commit/0e2c0adfc2993c80497c1ef50a6905b6bda39011))
* **results:** CUPED adjusts a revenue, count, duration or custom metric for each user's history ([#2509](https://github.com/Controlvar/controlvar/issues/2509)) ([3c4c9b8](https://github.com/Controlvar/controlvar/commit/3c4c9b8bd0fa90fe7bfd3e575046303f6caa1247))
* **results:** the Live tab and the breakdowns of a revenue, count, duration or custom metric read its values ([#2495](https://github.com/Controlvar/controlvar/issues/2495)) ([4d9eb91](https://github.com/Controlvar/controlvar/commit/4d9eb91f799dc937cd1e422490bfe03ad5c94012))
* **results:** the sample size and the daily series of a revenue, count, duration or custom metric read its values ([#2470](https://github.com/Controlvar/controlvar/issues/2470)) ([cc8c7dd](https://github.com/Controlvar/controlvar/commit/cc8c7dd374491b3c36d407fb3d000e469d5275dc))
* **results:** winsorization caps each user's total of a revenue, count, duration or custom metric ([#2506](https://github.com/Controlvar/controlvar/issues/2506)) ([3119ee9](https://github.com/Controlvar/controlvar/commit/3119ee981e51ac95711248c8b9cc44d196cf5b76))
* **retention:** delete an ended experiment's assignments and events, with holds and an audit record (not called yet) ([#2502](https://github.com/Controlvar/controlvar/issues/2502)) ([f113c63](https://github.com/Controlvar/controlvar/commit/f113c635506d0278fcf58944da84fd78bf110101))
* **retention:** delete ended experiments' assignments and events after a set number of days (EVENT_AND_ASSIGNMENT_RETENTION_DAYS, off by default) ([#2552](https://github.com/Controlvar/controlvar/issues/2552)) ([051dfbd](https://github.com/Controlvar/controlvar/commit/051dfbdda4bac55aa9a4918ffeab37f33ed41617))
* **rollouts:** a rollout schedule's guardrails roll a flag back or hold a metric-based stage (beta) ([#2534](https://github.com/Controlvar/controlvar/issues/2534)) ([0e9fb44](https://github.com/Controlvar/controlvar/commit/0e9fb44fe7eb0ee72cb28e482da967f4f9492806))
* **safety:** an alert hook can cover flags by tag (beta) ([#2528](https://github.com/Controlvar/controlvar/issues/2528)) ([523dc5c](https://github.com/Controlvar/controlvar/commit/523dc5c60c44f116ba5cef97bbcc40c8166149fa))
* **safety:** roll covered flags back when an outside alert arrives (beta) ([#2516](https://github.com/Controlvar/controlvar/issues/2516)) ([14b84d8](https://github.com/Controlvar/controlvar/commit/14b84d80061d359fcde4b5e52084e3117c0d4b7f))
* **sso:** sign in with SAML from the dashboard ([#2464](https://github.com/Controlvar/controlvar/issues/2464)) ([0588e77](https://github.com/Controlvar/controlvar/commit/0588e7780abb6cd08aa199820eb898658f460849))
* **sso:** store the OIDC client secret encrypted ([#2491](https://github.com/Controlvar/controlvar/issues/2491)) ([fee9653](https://github.com/Controlvar/controlvar/commit/fee9653985abb3c9c7fbe2b3f7bba2fc20f3c28d))
* **warehouse:** Databricks client, sign-in and egress (not available yet) ([#2498](https://github.com/Controlvar/controlvar/issues/2498)) ([b456877](https://github.com/Controlvar/controlvar/commit/b45687747ad8b77e42d5116ccda5b9277992710f))
* **warehouse:** Databricks SQL dialect and identifier rules (not available yet) ([#2494](https://github.com/Controlvar/controlvar/issues/2494)) ([bc1c1dc](https://github.com/Controlvar/controlvar/commit/bc1c1dcd1ff1ee5892f0fcebbea8cf986dff6d26))


### Bug Fixes

* **api:** a flag change checks the caller's role before it validates the path and body or looks up the flag ([#2554](https://github.com/Controlvar/controlvar/issues/2554)) ([b273364](https://github.com/Controlvar/controlvar/commit/b2733645b298180bc462126f81c2d09ebb05ed87))
* **api:** a role that may not change segments gets 403 first, as flags and experiments do ([#2475](https://github.com/Controlvar/controlvar/issues/2475)) ([5f90f79](https://github.com/Controlvar/controlvar/commit/5f90f79ced99eb589bbede7d3f26012d35ba7dcf))
* **api:** GET evaluate refuses an empty user_id with 422, as POST does ([#2522](https://github.com/Controlvar/controlvar/issues/2522)) ([7e45343](https://github.com/Controlvar/controlvar/commit/7e453431b52ee2a665612b628f369d8d52a8b2d4))
* **experiments:** a design save that removes the CUPED covariate's metric is refused ([#2555](https://github.com/Controlvar/controlvar/issues/2555)) ([6b53ce6](https://github.com/Controlvar/controlvar/commit/6b53ce61065706ef195c4ecc9dc020fae1739b2b))
* **logging:** keep alert hook tokens out of logged query strings under any name ([#2526](https://github.com/Controlvar/controlvar/issues/2526)) ([370959b](https://github.com/Controlvar/controlvar/commit/370959bea8da58375d048f84bef3311c937ca169))
* **results:** an ended experiment with no assignments, no difference or a winner below the minimum is inconclusive ([#2397](https://github.com/Controlvar/controlvar/issues/2397)) ([5b5a587](https://github.com/Controlvar/controlvar/commit/5b5a587bfe9e635f25eaedc0af205fee12ca14bc))
* **results:** the sequential early-stop advice keeps its error rate at uneven splits ([#2521](https://github.com/Controlvar/controlvar/issues/2521)) ([6298304](https://github.com/Controlvar/controlvar/commit/6298304abfe0432c01e34b77e8ce8dd02d246a55))
* **safety:** a rollback with nothing to lower still pauses the flag's rollout schedules ([#2545](https://github.com/Controlvar/controlvar/issues/2545)) ([375d8ee](https://github.com/Controlvar/controlvar/commit/375d8ee316510bb30abd563bc033fec12d995357))
* **safety:** alerts carrying their hook's token keep their own rate-limit counter ([#2525](https://github.com/Controlvar/controlvar/issues/2525)) ([2118d1d](https://github.com/Controlvar/controlvar/commit/2118d1d8f3ecf67b040ece263eb180fe36637a33))


### Dependencies

* **backend:** drop the unused orjson pin ([#2527](https://github.com/Controlvar/controlvar/issues/2527)) ([4077a40](https://github.com/Controlvar/controlvar/commit/4077a409a21951d29ee18872e49ecf49f8aae458))


### Documentation

* **flags:** approvals for flag changes in protected environments (beta) ([#2531](https://github.com/Controlvar/controlvar/issues/2531)) ([c960886](https://github.com/Controlvar/controlvar/commit/c960886b43e1a63df2835195ac0edcdce2394624))
* **flags:** one page for moving flags in and out of Controlvar (beta) ([#2558](https://github.com/Controlvar/controlvar/issues/2558)) ([3682b47](https://github.com/Controlvar/controlvar/commit/3682b47ab10d9e7a695b1803983f2e07528e0834))
* **relay:** a page for the flag relay (beta) ([#2563](https://github.com/Controlvar/controlvar/issues/2563)) ([61dea9b](https://github.com/Controlvar/controlvar/commit/61dea9bba4880e0c3fa6162abe80ff254f6e998c))
* **use-cases:** a one-page purchase flow guide with CUPED, walked with its answer key ([#2544](https://github.com/Controlvar/controlvar/issues/2544)) ([7042d41](https://github.com/Controlvar/controlvar/commit/7042d41ba3297fc5f7e90abc6d42c92e1bc27365))
* **use-cases:** a version-gated rollout guide, walked with its answer key ([#2540](https://github.com/Controlvar/controlvar/issues/2540)) ([9cdd308](https://github.com/Controlvar/controlvar/commit/9cdd308145fd3756e8845430dd03d5e2995c01d0))


### Build System

* **relay:** an image for the flag relay, built and checked on every pull request and in release rehearsals, not published yet ([#2462](https://github.com/Controlvar/controlvar/issues/2462)) ([fd2e9ca](https://github.com/Controlvar/controlvar/commit/fd2e9ca82a4554d17b50832f6473cc31ccec6600))

## [0.50.0](https://github.com/Controlvar/controlvar/compare/v0.49.0...v0.50.0) (2026-12-05)


### ⚠ BREAKING CHANGES

* **sso:** `SAML_SP_ENTITY_ID` and `SAML_SP_ACS_URL` are removed. A deployment that still sets either starts, logs a warning naming it, and ignores its value. Each SAML configuration's entity ID is `{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/metadata` and its ACS URL `{PUBLIC_BASE_URL}/api/v1/auth/sso/saml/{config_id}/acs`: register both with its identity provider. Without `PUBLIC_BASE_URL`, the metadata and the ACS answer 501.

### Features

* **api:** GET /api/v1/sdk/relay/keys (beta), the key list a flag relay checks client keys against ([#2392](https://github.com/Controlvar/controlvar/issues/2392)) ([531dfe5](https://github.com/Controlvar/controlvar/commit/531dfe51f1b7601a32980fd8ac7ff7564b979d0e))
* **dashboard:** a visual draft's page changes, and Start with a confirm (not offered yet) ([#2390](https://github.com/Controlvar/controlvar/issues/2390)) ([204a940](https://github.com/Controlvar/controlvar/commit/204a9407c031f90e9a11d3f7c948206bc0736ce3))
* **dashboard:** edit a page visually and save it as a variant (not offered yet) ([#2394](https://github.com/Controlvar/controlvar/issues/2394)) ([d1810e0](https://github.com/Controlvar/controlvar/commit/d1810e09bd73e148cc85c06a3f5320c254154023))
* **dashboard:** set a feature flag's safety configuration on its page ([#2396](https://github.com/Controlvar/controlvar/issues/2396)) ([162b203](https://github.com/Controlvar/controlvar/commit/162b203255f1b66b565e05edcacef331d262273c))
* **dashboard:** set a flag's prerequisites on its page ([#2459](https://github.com/Controlvar/controlvar/issues/2459)) ([adb0681](https://github.com/Controlvar/controlvar/commit/adb0681b4cefac5f55638c65f9d5a6499145a5a8))
* **dashboard:** set a visual experiment's audience, split and goals on the page (not offered yet) ([#2401](https://github.com/Controlvar/controlvar/issues/2401)) ([448db80](https://github.com/Controlvar/controlvar/commit/448db80250b804c42c89af40c04687296d9bf7b4))
* **dashboard:** show flag changes that wait for approval, and an approval requests page (cannot be turned on yet) ([#2460](https://github.com/Controlvar/controlvar/issues/2460)) ([6632e85](https://github.com/Controlvar/controlvar/commit/6632e85250c46a72a0fadd60ff87355e246fe65b))
* **experiments:** store each experiment's traffic coverage and check it at assignment (100 for every experiment for now) ([#2448](https://github.com/Controlvar/controlvar/issues/2448)) ([1fbaf62](https://github.com/Controlvar/controlvar/commit/1fbaf629d2cba8f75314ae4481f9f254bd98fd64))
* **flags:** evaluate a flag's prerequisites (none can be set yet) ([#2400](https://github.com/Controlvar/controlvar/issues/2400)) ([7e46f98](https://github.com/Controlvar/controlvar/commit/7e46f989915cbef3d8008fe90f2df8fc1c6d1814))
* **flags:** hold or refuse flag changes where an environment requires approval (cannot be turned on yet) ([#2404](https://github.com/Controlvar/controlvar/issues/2404)) ([2d69daf](https://github.com/Controlvar/controlvar/commit/2d69daf983d2b7015540f141cbb2759264390993))
* **flags:** set a flag's prerequisites through the API (beta) ([#2456](https://github.com/Controlvar/controlvar/issues/2456)) ([173c456](https://github.com/Controlvar/controlvar/commit/173c4562f5830bd8f1abb3041128f1c1337db9b7))
* **flags:** store flag approval settings and requests (schema only) ([#2386](https://github.com/Controlvar/controlvar/issues/2386)) ([204536b](https://github.com/Controlvar/controlvar/commit/204536b4eee599a88ab68bb608477b9460b766d0))
* **flags:** store the flags each flag requires (schema only) ([#2391](https://github.com/Controlvar/controlvar/issues/2391)) ([5c0b585](https://github.com/Controlvar/controlvar/commit/5c0b5857dbad52b8e72ece63861eb7edde6ce99f))
* **relay:** a flag relay (beta) that forwards SDK requests to the server, run from source ([#2411](https://github.com/Controlvar/controlvar/issues/2411)) ([66c3d36](https://github.com/Controlvar/controlvar/commit/66c3d360dbc12a64ac2ea3209c14f22c2194c341))
* **relay:** the flag relay answers flag checks from the server's ruleset, also while the server is down ([#2458](https://github.com/Controlvar/controlvar/issues/2458)) ([d416f41](https://github.com/Controlvar/controlvar/commit/d416f41fa7f01397991b60b7d2ef9875edaccd19))
* **results:** the Bayesian analysis of a revenue, count, duration or custom metric compares its means ([#2399](https://github.com/Controlvar/controlvar/issues/2399)) ([fb2d3fb](https://github.com/Controlvar/controlvar/commit/fb2d3fbcd48d486f1991754cda05851cadde8ddc))
* **results:** the sequential analysis of a revenue, count, duration or custom metric compares its means ([#2393](https://github.com/Controlvar/controlvar/issues/2393)) ([5189702](https://github.com/Controlvar/controlvar/commit/51897028ae0f91f15bff4655744409d615a9eb17))
* **scripts:** load a generated history plan into a development database ([#2409](https://github.com/Controlvar/controlvar/issues/2409)) ([c1ab0d7](https://github.com/Controlvar/controlvar/commit/c1ab0d7115ff41678eae9c4a1f220f5ad1a99f09))
* **sso:** each SAML configuration gets its own service provider entity ID and ACS URL ([#2402](https://github.com/Controlvar/controlvar/issues/2402)) ([b71a741](https://github.com/Controlvar/controlvar/commit/b71a741acb1feb2da95e3fdb31918bfd1388e0af))


### Bug Fixes

* **api:** a role that may not change flags or experiments gets 403 first, as flag create does ([#2435](https://github.com/Controlvar/controlvar/issues/2435)) ([ed2b4b2](https://github.com/Controlvar/controlvar/commit/ed2b4b2ff4547edddc597113866017eb023284b8))
* **audit:** changing a user's name, email, username or password writes an audit entry ([#2432](https://github.com/Controlvar/controlvar/issues/2432)) ([47bb45a](https://github.com/Controlvar/controlvar/commit/47bb45afeac31e0e67c6d0eba246d09344aa2474))
* **experiments:** a clone and a design save keep the CUPED covariate on its metric ([#2455](https://github.com/Controlvar/controlvar/issues/2455)) ([5e55aa2](https://github.com/Controlvar/controlvar/commit/5e55aa2ac0e61764cd754846fb7a96e7ed41af1e))
* **results:** with no primary metric, every analysis reads the metric the results list first ([#2403](https://github.com/Controlvar/controlvar/issues/2403)) ([1ff2689](https://github.com/Controlvar/controlvar/commit/1ff2689efe3ae4f5bb68c6500fde0b3bcd4906d8))
* **safety:** a rollback re-reads the flag before it decides ([#2454](https://github.com/Controlvar/controlvar/issues/2454)) ([4a5a12d](https://github.com/Controlvar/controlvar/commit/4a5a12d22be8a52b0fc67f356e5122f3629c969e))
* **targeting:** experiment rules hold at most 1,000 groups and conditions, as flag rules do ([#2433](https://github.com/Controlvar/controlvar/issues/2433)) ([33260e3](https://github.com/Controlvar/controlvar/commit/33260e37530d8cf1b37b54ba6f1678f0d29ebc4f))
* **targeting:** flag and experiment rules hold at most 10 regex conditions, as segments do ([#2429](https://github.com/Controlvar/controlvar/issues/2429)) ([da7f9f9](https://github.com/Controlvar/controlvar/commit/da7f9f9abece16f76750a5578f4858c3fe563eab))


### Dependencies

* **backend:** bump semver to 3.2.0 ([#2428](https://github.com/Controlvar/controlvar/issues/2428)) ([7e73012](https://github.com/Controlvar/controlvar/commit/7e73012902b1921749b77894bcaaf6767f1529d9))
* **sdk:** bump fast-xml-parser to 5.12.0 in the React Native SDK's dev tree ([#2443](https://github.com/Controlvar/controlvar/issues/2443)) ([ee94ef5](https://github.com/Controlvar/controlvar/commit/ee94ef5b8de40112998c8b440a59205b274d9017))
* **sdk:** bump minimatch to 11.0.1 in the visual SDK's dev tree ([#2412](https://github.com/Controlvar/controlvar/issues/2412)) ([d7e845f](https://github.com/Controlvar/controlvar/commit/d7e845fa387585a96f9db810e9a91df64d41eb31))


### Documentation

* **api:** say how an exclusion group picks each user's experiment ([#2408](https://github.com/Controlvar/controlvar/issues/2408)) ([7e6e674](https://github.com/Controlvar/controlvar/commit/7e6e67497a309cb684a9e4e061fc73c8e5200b94))
* **auth:** the dashboard signs in with Cognito through the Hosted UI (beta) ([#2452](https://github.com/Controlvar/controlvar/issues/2452)) ([cd41442](https://github.com/Controlvar/controlvar/commit/cd41442df640be8642829531abd5bbfcf9daecd3))
* **ci:** fuzz.yml notes that the explicit seed applies under deterministic mode ([#2442](https://github.com/Controlvar/controlvar/issues/2442)) ([cdc17ff](https://github.com/Controlvar/controlvar/commit/cdc17ffb5e95de0680598eb03a7174bf0e36f59d))
* list the prerequisite reason everywhere the evaluate reasons are listed ([#2457](https://github.com/Controlvar/controlvar/issues/2457)) ([578bd8d](https://github.com/Controlvar/controlvar/commit/578bd8d570eb75fa1906a96e2fc6ae30f609c658))

## [0.49.0](https://github.com/Controlvar/controlvar/compare/v0.48.0...v0.49.0) (2026-11-30)


### ⚠ BREAKING CHANGES

* **api:** creating an experiment whose variant `configuration` holds an unpaired surrogate in a top-level key answers 422, where it answered 201 and stored the key with three U+FFFD characters in its place. No other accepted body changes.
* **api:** saving flag targeting rules whose native rule `id` or `default_rule` `id` is longer than 255 characters answers 422 on `POST /api/v1/feature-flags/`, `PUT /api/v1/feature-flags/{flag_id}`, `PUT /api/v1/feature-flags/{flag_id}/environments/{environment}` and `POST /api/v1/feature-flags/{flag_id}/environments/{target}/promote`, where it answered 201 or 200; on both `PUT`s it also comes before the 403 and the 404 such a body used to get. A flag stored with such an id keeps answering 500 to the production evaluations that reach that rule until the id is shortened.
* **api:** GET and POST /api/v1/feature-flags/evaluate/{flag_key} and GET /api/v1/feature-flags/user/{user_id} answer 422 for a user_id longer than 255 characters, where a production key got 500, a staging or development key 200, and /user with no flag on 200 {}. GET and POST evaluate answer 422 for a user_id holding NUL (500 with a production key, 200 with a staging or development key). For an unknown flag, the 422 comes before the 404.
* **api:** saving targeting rules with a native semantic_version value that is a version followed by a newline answers 422, where it was accepted. Stored rules are evaluated as before.
* **auth:** UserMe.email and UserMe.username may be null (GET /api/v1/auth/me, POST /api/v1/auth/login, POST /api/v1/auth/token, POST /api/v1/auth/mfa/verify, POST /api/v1/auth/mfa/enroll/confirm, POST /api/v1/users/me/password).
* **api:** UVICORN_TIMEOUT_KEEP_ALIVE, which uvicorn already read, must now be a whole number of seconds above 60, written in the digits 0-9 (at most five digits). Any other value stops the API at start-up with a line that names it. Unset, it is 65. Behind a proxy whose idle timeout is 65 s or more, set it above that.

### Features

* **api-keys:** create an API key for an environment ([#2140](https://github.com/Controlvar/controlvar/issues/2140)) ([cb55b58](https://github.com/Controlvar/controlvar/commit/cb55b58175b2d9e5712f96121d03214e99926ba2))
* **api:** the visual editor session reads and sets a draft's audience, split, metrics and goals (not offered yet) ([#2192](https://github.com/Controlvar/controlvar/issues/2192)) ([896595e](https://github.com/Controlvar/controlvar/commit/896595ea403cc85a65023d5fa8b26e66635a0e6e))
* **dashboard:** an Archived filter on the experiments list ([#2340](https://github.com/Controlvar/controlvar/issues/2340)) ([59af67c](https://github.com/Controlvar/controlvar/commit/59af67c48f6a235566dc6c74065b2a4af0c71ad4))
* **dashboard:** check one user id against the global holdout ([#2315](https://github.com/Controlvar/controlvar/issues/2315)) ([bfdd83a](https://github.com/Controlvar/controlvar/commit/bfdd83a1578f02bf07d177e4c7d3020293943bab))
* **dashboard:** edit a flag's split and a rule's own value in each environment ([#2178](https://github.com/Controlvar/controlvar/issues/2178)) ([7b20207](https://github.com/Controlvar/controlvar/commit/7b202075c2e566246fa7da9be3317468f7be1198))
* **dashboard:** edit a user's name, username, email, superuser flag and password ([#2365](https://github.com/Controlvar/controlvar/issues/2365)) ([e970700](https://github.com/Controlvar/controlvar/commit/e970700d05b7a64e753fe5fb2636f50be2458721))
* **dashboard:** environment switcher and per-environment flag pages ([#2141](https://github.com/Controlvar/controlvar/issues/2141)) ([88b5804](https://github.com/Controlvar/controlvar/commit/88b5804284d8e284c8d4614edf1a18e801e7d843))
* **dashboard:** every user's notification settings and a test through the scheduler's webhook ([#2317](https://github.com/Controlvar/controlvar/issues/2317)) ([836d21e](https://github.com/Controlvar/controlvar/commit/836d21ee2775060fca50f64edf6e0148ed4a4b57))
* **dashboard:** History links from a flag, an experiment and a user to the audit log ([#2333](https://github.com/Controlvar/controlvar/issues/2333)) ([5ef8849](https://github.com/Controlvar/controlvar/commit/5ef8849f7816e2befd32019ccc9812ed2921c4ca))
* **dashboard:** pick elements on your page in the visual editor (not offered yet) ([#2367](https://github.com/Controlvar/controlvar/issues/2367)) ([ffb0d0b](https://github.com/Controlvar/controlvar/commit/ffb0d0b8f31d414333287b08dbc8408e57d3b903))
* **dashboard:** promote a flag's settings from one environment to the next ([#2144](https://github.com/Controlvar/controlvar/issues/2144)) ([677ecd0](https://github.com/Controlvar/controlvar/commit/677ecd005646aa1d300d95f69b9d63a3e0240d1c))
* **dashboard:** schedule a paused experiment's resume from its page ([#2307](https://github.com/Controlvar/controlvar/issues/2307)) ([59820f5](https://github.com/Controlvar/controlvar/commit/59820f51d0a33386d1a2243cc87de1ed0bc419b0))
* **dashboard:** set a metric's conversion window, and the results say who had less than the full window ([#2195](https://github.com/Controlvar/controlvar/issues/2195)) ([779a7ec](https://github.com/Controlvar/controlvar/commit/779a7ec888f95d9b497e29c75150d8912ee80ff7))
* **dashboard:** unarchive an experiment from its page ([#2356](https://github.com/Controlvar/controlvar/issues/2356)) ([22c0387](https://github.com/Controlvar/controlvar/commit/22c0387470d547d396639293c98b25dbf121864f))
* **dashboard:** write notes and learnings on an experiment ([#2316](https://github.com/Controlvar/controlvar/issues/2316)) ([577806b](https://github.com/Controlvar/controlvar/commit/577806b93e813a3a3f2b0602608575f0b6416732))
* **experiments:** a metric takes an optional conversion window in hours (beta) ([#2194](https://github.com/Controlvar/controlvar/issues/2194)) ([f54d8f0](https://github.com/Controlvar/controlvar/commit/f54d8f0512b50bb8e0c6d3f17aa0cdc794875f48))
* **experiments:** unarchive an experiment that has ended (beta) ([#2341](https://github.com/Controlvar/controlvar/issues/2341)) ([283bfd7](https://github.com/Controlvar/controlvar/commit/283bfd7afbae1a20a76433c5e30398a969341522))
* **flags:** add beta routes to change and promote a flag per environment ([#2131](https://github.com/Controlvar/controlvar/issues/2131)) ([338e3a9](https://github.com/Controlvar/controlvar/commit/338e3a97d672d0ebd247e27e66b56ff16ed56681))
* **flags:** add flag environment settings and api_keys.environment (schema only) ([#2117](https://github.com/Controlvar/controlvar/issues/2117)) ([df0513a](https://github.com/Controlvar/controlvar/commit/df0513abd94af5bf79fdbffc6f7731b5d9f28c5a))
* **flags:** answer each API key route for the key's environment ([#2122](https://github.com/Controlvar/controlvar/issues/2122)) ([9c0f045](https://github.com/Controlvar/controlvar/commit/9c0f045130a760b8439ada981645e1c8b9476e76))
* **flags:** serve multi-way splits on the read path (nothing sets one yet) ([#2156](https://github.com/Controlvar/controlvar/issues/2156)) ([d8ff8c8](https://github.com/Controlvar/controlvar/commit/d8ff8c8613cdd7d8f23883b53206018bcbac3923))
* **flags:** set a flag's split and a rule's own value through the API ([#2177](https://github.com/Controlvar/controlvar/issues/2177)) ([aabffb9](https://github.com/Controlvar/controlvar/commit/aabffb918ec9c4d7fa6b0e146031f778936d6568))
* **flags:** store multi-way flag splits (schema only) ([#2145](https://github.com/Controlvar/controlvar/issues/2145)) ([cad7704](https://github.com/Controlvar/controlvar/commit/cad7704bd53d63a41c63a35a04de46bece9c9588))
* **results:** count a metric's events only within a window after assignment (nothing sets one yet) ([e668fa2](https://github.com/Controlvar/controlvar/commit/e668fa267cdcc9128d0a84d265d1ab9c755b29d0))
* **results:** store a conversion window on each metric (schema only) ([b8d005a](https://github.com/Controlvar/controlvar/commit/b8d005a92b6fcc040964e00662d24db78a4b9711))
* **sdk:** the visual script records click and page-view goals (not offered yet) ([#2174](https://github.com/Controlvar/controlvar/issues/2174)) ([dd229db](https://github.com/Controlvar/controlvar/commit/dd229db6d0f877554fe7f3ee6704bfd7131092a7))
* **sdk:** the visual script sends a visitor's device, browser, language and campaign (not offered yet) ([#2165](https://github.com/Controlvar/controlvar/issues/2165)) ([4a1f1fd](https://github.com/Controlvar/controlvar/commit/4a1f1fdd0185f48f84445c9624c6d6b0a368cd66))
* **site:** show the Controlvar logo in the header and footer ([#2136](https://github.com/Controlvar/controlvar/issues/2136)) ([35657b5](https://github.com/Controlvar/controlvar/commit/35657b5c525ecdd6ffab6fe8e18374afb0717b86))
* **site:** the homepage says what Controlvar is and what is specific to it ([#2130](https://github.com/Controlvar/controlvar/issues/2130)) ([94cb874](https://github.com/Controlvar/controlvar/commit/94cb874a8de25d62737bc3916b2abbc029ab26ab))
* **sso:** add the sso_saml_requests table (modules_0006_saml_requests) ([#2337](https://github.com/Controlvar/controlvar/issues/2337)) ([406e521](https://github.com/Controlvar/controlvar/commit/406e5215b6dbbb4c3ce8b896907dd92837ed94ac))


### Bug Fixes

* **admin:** the notifications page shows the error when a read fails ([#2250](https://github.com/Controlvar/controlvar/issues/2250)) ([40eb2d4](https://github.com/Controlvar/controlvar/commit/40eb2d45f3fe858a0f31dde95d921a808223d340))
* **api:** a native flag rule id longer than 255 characters is refused on save ([#2190](https://github.com/Controlvar/controlvar/issues/2190)) ([8f7e5ad](https://github.com/Controlvar/controlvar/commit/8f7e5adac145195dcfc6dc360184a82017682e16))
* **api:** a NUL or an unpaired surrogate in a flag's targeting rules or tags answers 422 ([#2170](https://github.com/Controlvar/controlvar/issues/2170)) ([3a2c73d](https://github.com/Controlvar/controlvar/commit/3a2c73d404af97bd03b729ac4bae9b9e8dec41b2))
* **api:** a NUL or an unpaired surrogate in a holdout, group, user, settings, flag or rollout schedule answers 422 ([#2203](https://github.com/Controlvar/controlvar/issues/2203)) ([a48c608](https://github.com/Controlvar/controlvar/commit/a48c6089773bac81eae25e073c0e492b9bb394ad))
* **api:** a NUL or an unpaired surrogate in a segment's name, description or rules answers 422 ([#2185](https://github.com/Controlvar/controlvar/issues/2185)) ([440190d](https://github.com/Controlvar/controlvar/commit/440190d3b6181eb8658d9b49edf4231a5ec6d738))
* **api:** a NUL or an unpaired surrogate in an experiment, a flag's safety settings or a new API key answers 422 ([#2193](https://github.com/Controlvar/controlvar/issues/2193)) ([c035aee](https://github.com/Controlvar/controlvar/commit/c035aee7608aacd9e4f1bf570ec49bdf1e7bd891))
* **api:** a NUL or an unpaired surrogate in the global safety settings answers 422 ([#2223](https://github.com/Controlvar/controlvar/issues/2223)) ([d87e9c8](https://github.com/Controlvar/controlvar/commit/d87e9c86499e27ff93280f323ea278fe96085afa))
* **api:** error examples in the OpenAPI document show the {"detail": ...} body the API sends ([#2364](https://github.com/Controlvar/controlvar/issues/2364)) ([59d0c14](https://github.com/Controlvar/controlvar/commit/59d0c146523a82c2828af8ff48e2b3dfd8919328))
* **api:** evaluating a flag refuses a user_id longer than 255 characters with 422 ([#2188](https://github.com/Controlvar/controlvar/issues/2188)) ([8b495c8](https://github.com/Controlvar/controlvar/commit/8b495c8c0f8c679e07786b314df28d0abe78159b))
* **api:** targeting rules refuse a native version value that ends in a line break ([#2169](https://github.com/Controlvar/controlvar/issues/2169)) ([6e8ee87](https://github.com/Controlvar/controlvar/commit/6e8ee87e9de60d03b7fbd4d14b339003d2f78ec6))
* **api:** the API keeps an idle connection open 65 s by default, longer than the AWS load balancer's 60 s ([#2107](https://github.com/Controlvar/controlvar/issues/2107)) ([#2118](https://github.com/Controlvar/controlvar/issues/2118)) ([72c9ac8](https://github.com/Controlvar/controlvar/commit/72c9ac81dfdb12595ed8f7245264fe9528dacd7a))
* **api:** the batch assignment route's description says it runs in a worker thread ([#2146](https://github.com/Controlvar/controlvar/issues/2146)) ([8ce4a24](https://github.com/Controlvar/controlvar/commit/8ce4a24ac1faa7a260504b84399c75d37070e5f0))
* **audit:** a flag update's compliance event records only the status changes that happened ([#2111](https://github.com/Controlvar/controlvar/issues/2111)) ([e7d04f7](https://github.com/Controlvar/controlvar/commit/e7d04f72552a20a5706cf2142209594cb77d6b4d))
* **auth:** an account with no email address or username no longer makes sign-in and /auth/me answer 500 ([#2119](https://github.com/Controlvar/controlvar/issues/2119)) ([4301d78](https://github.com/Controlvar/controlvar/commit/4301d7879446bb0b9c28280a49c0a40e602e6416))
* **dashboard:** a role that cannot create sees the 403 view on /experiments/new ([#2239](https://github.com/Controlvar/controlvar/issues/2239)) ([ae55bc6](https://github.com/Controlvar/controlvar/commit/ae55bc68940e2ddb744e75977650d79e0598bace))
* **dashboard:** admin and shared components use grey and red text that meets AA contrast ([#2338](https://github.com/Controlvar/controlvar/issues/2338)) ([73e5562](https://github.com/Controlvar/controlvar/commit/73e55620c9173b3d3c9a222ed55cf2eaccf1f5c0))
* **dashboard:** admin Notifications keeps the admin layout and Send Test says why it failed ([#2346](https://github.com/Controlvar/controlvar/issues/2346)) ([4486e85](https://github.com/Controlvar/controlvar/commit/4486e856a9f9d21c45e57bfbea450ceae6d7dca1))
* **dashboard:** admin scheduler page shows what the API sends ([#2164](https://github.com/Controlvar/controlvar/issues/2164)) ([5e8a0ba](https://github.com/Controlvar/controlvar/commit/5e8a0ba10908624bb219171b71ef77714681048c))
* **dashboard:** Archive's confirmation no longer says the experiment is hidden ([#2297](https://github.com/Controlvar/controlvar/issues/2297)) ([86dd96f](https://github.com/Controlvar/controlvar/commit/86dd96fea765161fbb1947b5e88ca4a8243a0d52))
* **dashboard:** give the Role Management page one h1 ([#2377](https://github.com/Controlvar/controlvar/issues/2377)) ([4648764](https://github.com/Controlvar/controlvar/commit/4648764f3d580cb7a58b9f3aae626f30721750d0))
* **dashboard:** keep focus on the flag switch and Save while they run ([#2167](https://github.com/Controlvar/controlvar/issues/2167)) ([c6bec29](https://github.com/Controlvar/controlvar/commit/c6bec29c13181ee38606b6953873d0a1516cbd8e))
* **dashboard:** offer Send Test only to those it accepts, and give each page one h1 ([#2342](https://github.com/Controlvar/controlvar/issues/2342)) ([ac964bf](https://github.com/Controlvar/controlvar/commit/ac964bffb140035611aaa9ec090d83f618a5e024))
* **dashboard:** safety page no longer says "No feature flags yet" when every check failed ([#2355](https://github.com/Controlvar/controlvar/issues/2355)) ([09ccad4](https://github.com/Controlvar/controlvar/commit/09ccad4330c4e1adc8fcbed91037e2bf1864e0fb))
* **dashboard:** scrolling boxes on the experiment and results pages take Tab ([#2228](https://github.com/Controlvar/controlvar/issues/2228)) ([e6bcd46](https://github.com/Controlvar/controlvar/commit/e6bcd4646ba27e06453a281e0b80b4fc71797319))
* **dashboard:** targeting conditions stay readable at phone width ([#2376](https://github.com/Controlvar/controlvar/issues/2376)) ([9697f48](https://github.com/Controlvar/controlvar/commit/9697f48b3b18988beebc2ac0897baeb66e3fb082))
* **dashboard:** the admin sidebar stacks above the content at phone width ([#2350](https://github.com/Controlvar/controlvar/issues/2350)) ([e5b5e94](https://github.com/Controlvar/controlvar/commit/e5b5e94b6f1d5c8d0c7524e3fdb3d4c8f6d62f78))
* **dashboard:** the experiment, segment and exclusion-group pages have a heading while loading, on error and when not found ([#2339](https://github.com/Controlvar/controlvar/issues/2339)) ([c4187bb](https://github.com/Controlvar/controlvar/commit/c4187bb3a6d9a0f17dbb1d3605a9849617d43ed6))
* **dashboard:** the flag page fits a phone; contrast and link fixes ([#2186](https://github.com/Controlvar/controlvar/issues/2186)) ([152504c](https://github.com/Controlvar/controlvar/commit/152504ccb4f76fead2f1bb5691afc0bcb9fbf186))
* **dashboard:** the flag page's loading, error and not-found states have a heading ([#2210](https://github.com/Controlvar/controlvar/issues/2210)) ([cb3dce7](https://github.com/Controlvar/controlvar/commit/cb3dce73fb56485158ea9ec91a0cc49b018139a9))
* **dashboard:** the live results panel and the breakdown tables use grey text that meets AA contrast ([#2305](https://github.com/Controlvar/controlvar/issues/2305)) ([bd5c31c](https://github.com/Controlvar/controlvar/commit/bd5c31ca1c02faa02bd798ea99dcc3dadfd6253b))
* **dashboard:** the new-experiment form, design edit and experiment page fit 320 px ([#2227](https://github.com/Controlvar/controlvar/issues/2227)) ([1251f74](https://github.com/Controlvar/controlvar/commit/1251f746b18b0c0ef3f4e011ae53564903b303d6))
* **dashboard:** the remaining admin grey text and the required-field asterisks meet AA contrast ([#2318](https://github.com/Controlvar/controlvar/issues/2318)) ([f154825](https://github.com/Controlvar/controlvar/commit/f15482535836f23d8b754f924f12533c63984af7))
* **dashboard:** tie the notification override labels to their inputs ([#2323](https://github.com/Controlvar/controlvar/issues/2323)) ([7255984](https://github.com/Controlvar/controlvar/commit/7255984805ac0b28f904d4bb6122454e44a5420c))
* **dashboard:** underline flag page links, darken amber confirm buttons ([#2166](https://github.com/Controlvar/controlvar/issues/2166)) ([9eda49e](https://github.com/Controlvar/controlvar/commit/9eda49eb6d5a05e5a6549a893aa1e1f7183d4464))
* **db:** the bootstrap command answers --help without a database ([#2351](https://github.com/Controlvar/controlvar/issues/2351)) ([7bab60e](https://github.com/Controlvar/controlvar/commit/7bab60efcce394edb59a4e1f7c0e2e59df1a623e))
* **demo:** the live simulator keeps Checkout Button Color at 50/50 ([#2345](https://github.com/Controlvar/controlvar/issues/2345)) ([f4070d7](https://github.com/Controlvar/controlvar/commit/f4070d7ddeaa528250a6177cd33704d4512a64c7))
* **demo:** the StreamPulse rollout story names the route the script calls ([#2347](https://github.com/Controlvar/controlvar/issues/2347)) ([4d873b6](https://github.com/Controlvar/controlvar/commit/4d873b69bd525e4deb54a13fd08e7f4f3a021f13))
* **export:** experiments, variants and flags are exported in a fixed order, by creation time then id ([#2260](https://github.com/Controlvar/controlvar/issues/2260)) ([6238451](https://github.com/Controlvar/controlvar/commit/62384517c07706e3b36c4bba4ca7f0a9a42af328))
* **logging:** the tracking and error-report routes log a database error's class and code, not its message ([#2115](https://github.com/Controlvar/controlvar/issues/2115)) ([5852667](https://github.com/Controlvar/controlvar/commit/58526679267aba7ff9c2474d21b756c2fa11fa1b))
* **mcp:** evaluate_feature_flag user_id limit is the API's 255 ([#2219](https://github.com/Controlvar/controlvar/issues/2219)) ([1f91f07](https://github.com/Controlvar/controlvar/commit/1f91f07a52ea1ad849a431e504a263fc9864c2cf))
* **metrics:** require an active account on the metrics routes, and a superuser to start an aggregation ([#2291](https://github.com/Controlvar/controlvar/issues/2291)) ([3f96fdc](https://github.com/Controlvar/controlvar/commit/3f96fdc1ca20cb8c14d8d9732bae90181087e81c))
* **notifications:** Slack notifications show &, &lt; and &gt; in names and reasons as typed ([#2266](https://github.com/Controlvar/controlvar/issues/2266)) ([66945f8](https://github.com/Controlvar/controlvar/commit/66945f80d4be860a09135c7422130a4fc3f489a4))
* **rc-evidence:** the release evidence runs the cited browser tests and judges them by name ([#2142](https://github.com/Controlvar/controlvar/issues/2142)) ([6f5197e](https://github.com/Controlvar/controlvar/commit/6f5197e13ca5132cf8e8b331881bd37a01e20fea))
* **results:** conversion-window notice shows &lt;1% and &gt;99% instead of 0% and 100% ([#2247](https://github.com/Controlvar/controlvar/issues/2247)) ([2e7ffbf](https://github.com/Controlvar/controlvar/commit/2e7ffbf869b0b3bb224a38dde940c142e4b16915))
* **results:** screen readers read the primary and lower-is-better tags as separate words ([#2255](https://github.com/Controlvar/controlvar/issues/2255)) ([44bb1c9](https://github.com/Controlvar/controlvar/commit/44bb1c982033ae18687dea944645f5a814f94fe6))
* **results:** starting, pausing, resuming, completing or archiving an experiment clears its cached results ([#2238](https://github.com/Controlvar/controlvar/issues/2238)) ([0ea9ce9](https://github.com/Controlvar/controlvar/commit/0ea9ce956ccfbd24312987243875658ab53dc845))
* **results:** the daily and segmented results caches are keyed by the engine version, so an upgrade does not serve the previous engine's answer ([#2261](https://github.com/Controlvar/controlvar/issues/2261)) ([a46ad1f](https://github.com/Controlvar/controlvar/commit/a46ad1ffd376a4c9c449f0cda5ab8934c137312d))
* **results:** the daily trend answers for the primary metric when no metric is named ([#2224](https://github.com/Controlvar/controlvar/issues/2224)) ([5cad8d0](https://github.com/Controlvar/controlvar/commit/5cad8d0fb951d4a85b41ceb65e6149c6b9249162))
* **rules:** before and after compare a timestamp, a date and a zoned time as moments ([#2379](https://github.com/Controlvar/controlvar/issues/2379)) ([a7cf1c1](https://github.com/Controlvar/controlvar/commit/a7cf1c102e2535cf8faf540346e6c5b8d99881d2))
* **sdk:** leaving a page before its call is answered no longer pauses the visual script (not offered yet) ([#2200](https://github.com/Controlvar/controlvar/issues/2200)) ([5dcd365](https://github.com/Controlvar/controlvar/commit/5dcd3651c07e667ffcb46105ddc7c5ce853a5d92))
* **sdk:** the JavaScript SDK's timeoutMs also covers the response body (unreleased) ([#2375](https://github.com/Controlvar/controlvar/issues/2375)) ([c0da6dc](https://github.com/Controlvar/controlvar/commit/c0da6dc95a4017bb583dd621b0e227150bb05560))
* **sdk:** the OpenFeature JS provider type-checks with a client and no apiKey ([#2349](https://github.com/Controlvar/controlvar/issues/2349)) ([0c7313a](https://github.com/Controlvar/controlvar/commit/0c7313a60a045f2ea8ea2f12b418cd3dd617e4a3))
* **sdk:** the React SDK's timeoutMs also covers the response body (unreleased) ([#2378](https://github.com/Controlvar/controlvar/issues/2378)) ([5a4ac7e](https://github.com/Controlvar/controlvar/commit/5a4ac7ebef6350239c509f74a77346acd9ff096c))
* **site:** homepage sentences quoted from the docs say beta when the capability page does ([#2121](https://github.com/Controlvar/controlvar/issues/2121)) ([3537c20](https://github.com/Controlvar/controlvar/commit/3537c2087a65bb869ac2456f5843f56a49d36703))
* **sso:** single sign-on does not sign in superuser accounts ([#2259](https://github.com/Controlvar/controlvar/issues/2259)) ([3da63e9](https://github.com/Controlvar/controlvar/commit/3da63e907c532142a5128f9e3ccb4f16a842b03c))
* **warehouse:** a Snowflake preview of a window with no rows answers 0 rows ([#2149](https://github.com/Controlvar/controlvar/issues/2149)) ([0c7968b](https://github.com/Controlvar/controlvar/commit/0c7968b2903c81ab02c254e5fad8d37db13b62e2))
* **workspaces:** each member's role select has a name, and the workspace pages use grey text that meets AA contrast ([#2306](https://github.com/Controlvar/controlvar/issues/2306)) ([c286a3f](https://github.com/Controlvar/controlvar/commit/c286a3f16ba0adb7da5e9909980e2a15c1103a11))


### Performance

* **export:** the data export reads experiment results in batches ([#2132](https://github.com/Controlvar/controlvar/issues/2132)) ([483326e](https://github.com/Controlvar/controlvar/commit/483326e89e1a257db47042516a29872208eb07f1))


### Dependencies

* **frontend:** bump 14 patch and minor packages, with the Playwright 1.65 launch list ([#2168](https://github.com/Controlvar/controlvar/issues/2168)) ([f7ff2f2](https://github.com/Controlvar/controlvar/commit/f7ff2f228fa84f4e24be5298e1ebf5448de195d9))


### Documentation

* **admin:** the audit log filter comment says the API filters by user id ([#2249](https://github.com/Controlvar/controlvar/issues/2249)) ([84a195e](https://github.com/Controlvar/controlvar/commit/84a195e686dd7f9553e99cf9ad96ee0094cf9f82))
* **api:** an inactive key owner is refused with 401 on the batch assignment route ([#2134](https://github.com/Controlvar/controlvar/issues/2134)) ([3300744](https://github.com/Controlvar/controlvar/commit/330074490c46ff51ad4f9f326adb7fed57442b0f))
* **api:** the dimensional analysis guide no longer says large effects rarely reach significance ([#2303](https://github.com/Controlvar/controlvar/issues/2303)) ([684728b](https://github.com/Controlvar/controlvar/commit/684728bb3ef9051406bf56f1908646d18e5e5886))
* **claims:** classify the technical guide's units against tests ([#2292](https://github.com/Controlvar/controlvar/issues/2292)) ([12634e1](https://github.com/Controlvar/controlvar/commit/12634e168b4d8d830e69859c6a2fbcbbb1388bae))
* **claims:** name what verifies each unit of the user guide ([#2248](https://github.com/Controlvar/controlvar/issues/2248)) ([c0c95f6](https://github.com/Controlvar/controlvar/commit/c0c95f669d6ddff4f8655561750eff08051bf335))
* correct three sentences in the migrations guide ([#2264](https://github.com/Controlvar/controlvar/issues/2264)) ([3ee35a8](https://github.com/Controlvar/controlvar/commit/3ee35a8a50121a2c3a2aae3c21e108fd47de8075))
* **feature-flags:** a guide to multi-way flags, and the pages a split changes ([#2184](https://github.com/Controlvar/controlvar/issues/2184)) ([f0919fe](https://github.com/Controlvar/controlvar/commit/f0919fefce577485f1b93b248e8dabf40b080f07))
* **feature-flags:** environments guide and the corrections it needs ([#2157](https://github.com/Controlvar/controlvar/issues/2157)) ([4212d84](https://github.com/Controlvar/controlvar/commit/4212d84b275a33ff40a55c1f10a2f43b5d688d7f))
* label the 14 unlabelled code fences text ([#2324](https://github.com/Controlvar/controlvar/issues/2324)) ([91ba07f](https://github.com/Controlvar/controlvar/commit/91ba07fa37f634d2e853faed7a024decb26cf4cb))
* list every API-only gap in the dashboard guide, one row each ([#2299](https://github.com/Controlvar/controlvar/issues/2299)) ([2dc6a16](https://github.com/Controlvar/controlvar/commit/2dc6a16450b2e66007248c5c9ae1bf157a0668a5))
* name every enabled warehouse and the real SSO route prefix ([#2357](https://github.com/Controlvar/controlvar/issues/2357)) ([36e74da](https://github.com/Controlvar/controlvar/commit/36e74da8d1e66736cc44ec7bd30db800c061f86a))
* name what verifies each unit of the alerting page ([#2344](https://github.com/Controlvar/controlvar/issues/2344)) ([9d7a829](https://github.com/Controlvar/controlvar/commit/9d7a829ea82a17c19cea7fc8810bacb3f66a2141))
* name what verifies each unit of the API documentation guide page ([#2319](https://github.com/Controlvar/controlvar/issues/2319)) ([ae3633b](https://github.com/Controlvar/controlvar/commit/ae3633b98d090d7d43c24449e5cbc542ecd13437))
* name what verifies each unit of the API keys guide ([#2230](https://github.com/Controlvar/controlvar/issues/2230)) ([ccb51bd](https://github.com/Controlvar/controlvar/commit/ccb51bd8f942c78cf2e4c45ef54f2c220d1c5919))
* name what verifies each unit of the audit logging guide ([#2251](https://github.com/Controlvar/controlvar/issues/2251)) ([39ed3ff](https://github.com/Controlvar/controlvar/commit/39ed3ffff38038af7d32470c331317c3281e6668))
* name what verifies each unit of the authentication API guide ([#2286](https://github.com/Controlvar/controlvar/issues/2286)) ([74352ce](https://github.com/Controlvar/controlvar/commit/74352ce2b6d0735ee5edcc28ee2e004c6ef94b19))
* name what verifies each unit of the authentication user guide ([#2288](https://github.com/Controlvar/controlvar/issues/2288)) ([2cdce0a](https://github.com/Controlvar/controlvar/commit/2cdce0a0d2059b4df304a7a752b84c3d5d4ecd7d))
* name what verifies each unit of the AWS integration guide ([#2296](https://github.com/Controlvar/controlvar/issues/2296)) ([e928633](https://github.com/Controlvar/controlvar/commit/e928633d81235d525939b93ac71d536b6a70e195))
* name what verifies each unit of the compliance audit trail API page ([#2308](https://github.com/Controlvar/controlvar/issues/2308)) ([117e7ff](https://github.com/Controlvar/controlvar/commit/117e7ffb81d9d5fca1a99d70a7ec0e3716e17a93))
* name what verifies each unit of the CUPED page and one bandit line ([#2327](https://github.com/Controlvar/controlvar/issues/2327)) ([910ce28](https://github.com/Controlvar/controlvar/commit/910ce2899ffcc5a86ee7fa2ca57942f03bdf0a4a))
* name what verifies each unit of the customer-list assignment guide ([#2310](https://github.com/Controlvar/controlvar/issues/2310)) ([d53a359](https://github.com/Controlvar/controlvar/commit/d53a359327889328e9d5b62a991a8455cfab43f6))
* name what verifies each unit of the data export guide ([#2258](https://github.com/Controlvar/controlvar/issues/2258)) ([7330d17](https://github.com/Controlvar/controlvar/commit/7330d17b3f810c5219ffb64672bec5f1b3da9eab))
* name what verifies each unit of the database migrations guide ([#2289](https://github.com/Controlvar/controlvar/issues/2289)) ([58a9b05](https://github.com/Controlvar/controlvar/commit/58a9b05bf11a9a44671e3cccb58cc5797d7a7cd4))
* name what verifies each unit of the database migrations page ([#2254](https://github.com/Controlvar/controlvar/issues/2254)) ([aa79f5d](https://github.com/Controlvar/controlvar/commit/aa79f5d9d783c05fc67c5d4350ec5cd0f6953dfb))
* name what verifies each unit of the dimensional analysis guide ([#2272](https://github.com/Controlvar/controlvar/issues/2272)) ([93381f4](https://github.com/Controlvar/controlvar/commit/93381f4e3504b2bdae50116d0aaeeda2801de121))
* name what verifies each unit of the experiment wizard and HIPAA pages ([#2320](https://github.com/Controlvar/controlvar/issues/2320)) ([3d5c799](https://github.com/Controlvar/controlvar/commit/3d5c799254cb7baccde67968586e5a22bedf6d56))
* name what verifies each unit of the FDR correction guide ([#2271](https://github.com/Controlvar/controlvar/issues/2271)) ([4c93e18](https://github.com/Controlvar/controlvar/commit/4c93e18015e79b248a7ee196c97dc6a24b109dd2))
* name what verifies each unit of the flag-creation guide ([#2229](https://github.com/Controlvar/controlvar/issues/2229)) ([8254d7d](https://github.com/Controlvar/controlvar/commit/8254d7d390bf7bf4695f8a3d1fe6688ac42b8164))
* name what verifies each unit of the GitHub integration guide ([#2290](https://github.com/Controlvar/controlvar/issues/2290)) ([7c7bb70](https://github.com/Controlvar/controlvar/commit/7c7bb70f473c075dcb12589fabb0db5003018eeb))
* name what verifies each unit of the integrations API guide ([#2295](https://github.com/Controlvar/controlvar/issues/2295)) ([39691cf](https://github.com/Controlvar/controlvar/commit/39691cf84bb0e601739a058e395e4a3246425f37))
* name what verifies each unit of the interaction detection guide ([#2270](https://github.com/Controlvar/controlvar/issues/2270)) ([18ea628](https://github.com/Controlvar/controlvar/commit/18ea628869abf0ac09dc3bc73d709397f7631af0))
* name what verifies each unit of the LLM evaluation overview and quickstart pages ([#2330](https://github.com/Controlvar/controlvar/issues/2330)) ([68e40ef](https://github.com/Controlvar/controlvar/commit/68e40ef033bdb22b82bcba07dfd0810ea6c3e095))
* name what verifies each unit of the load testing page ([#2331](https://github.com/Controlvar/controlvar/issues/2331)) ([e38cda3](https://github.com/Controlvar/controlvar/commit/e38cda37e2cd83d748e666eae18ce44eea8a1807))
* name what verifies each unit of the logging standards page ([#2322](https://github.com/Controlvar/controlvar/issues/2322)) ([6bc9cc8](https://github.com/Controlvar/controlvar/commit/6bc9cc8add07bfeff8de8359b17b874f2453a906))
* name what verifies each unit of the multi-armed bandit page ([#2311](https://github.com/Controlvar/controlvar/issues/2311)) ([7f17126](https://github.com/Controlvar/controlvar/commit/7f171265077404ff22074302f5dc46382dea71a5))
* name what verifies each unit of the mutual exclusion groups guide ([#2287](https://github.com/Controlvar/controlvar/issues/2287)) ([a1d6ed8](https://github.com/Controlvar/controlvar/commit/a1d6ed8d4b54c17ad10c43d2d2e19f09010f2c0c))
* name what verifies each unit of the power analysis guide ([#2231](https://github.com/Controlvar/controlvar/issues/2231)) ([ae4d481](https://github.com/Controlvar/controlvar/commit/ae4d48162e37b3bc16cd4fba80a9b32d1c63b83f))
* name what verifies each unit of the RBAC API reference ([#2252](https://github.com/Controlvar/controlvar/issues/2252)) ([06df659](https://github.com/Controlvar/controlvar/commit/06df659e3e40ce870da26f6efc817c7795a1d49d))
* name what verifies each unit of the RBAC overview ([#2312](https://github.com/Controlvar/controlvar/issues/2312)) ([031c048](https://github.com/Controlvar/controlvar/commit/031c04806663a360327308eb1165b077549e5121))
* name what verifies each unit of the rollout guide ([#2199](https://github.com/Controlvar/controlvar/issues/2199)) ([d7e8387](https://github.com/Controlvar/controlvar/commit/d7e8387adb5737122ae14568b833647908db6d51))
* name what verifies each unit of the rules reference and API README pages ([#2329](https://github.com/Controlvar/controlvar/issues/2329)) ([7f00a00](https://github.com/Controlvar/controlvar/commit/7f00a000a930a0a59475272d68da0de2e92a3b2e))
* name what verifies each unit of the Salesforce integration guide ([#2300](https://github.com/Controlvar/controlvar/issues/2300)) ([706f92f](https://github.com/Controlvar/controlvar/commit/706f92f448f1e9dadabcacbcb5e2ff20c216d865))
* name what verifies each unit of the security README and hardening pages ([#2325](https://github.com/Controlvar/controlvar/issues/2325)) ([f5a28f8](https://github.com/Controlvar/controlvar/commit/f5a28f87a88edf6af773e24dca37590c8bc5e4ba))
* name what verifies each unit of the segments guide ([#2309](https://github.com/Controlvar/controlvar/issues/2309)) ([7028c88](https://github.com/Controlvar/controlvar/commit/7028c880b2f783e9de1298613528824ae47c98fe))
* name what verifies each unit of the sequential testing page ([#2314](https://github.com/Controlvar/controlvar/issues/2314)) ([00e11cf](https://github.com/Controlvar/controlvar/commit/00e11cf0baf72fcf7dd7d44c67d642dcfb009fa7))
* name what verifies each unit of the split-url, auth flow and post-stratification pages ([#2332](https://github.com/Controlvar/controlvar/issues/2332)) ([6f5c4fb](https://github.com/Controlvar/controlvar/commit/6f5c4fb687a00195b0d3d7b6c6ebbb9b5df19f42))
* name what verifies each unit of the SSO guide page ([#2321](https://github.com/Controlvar/controlvar/issues/2321)) ([e156c03](https://github.com/Controlvar/controlvar/commit/e156c03347e694c8ffe7cfd02bfa14be2719e44a))
* name what verifies each unit of the warehouse analysis page ([#2328](https://github.com/Controlvar/controlvar/issues/2328)) ([508908d](https://github.com/Controlvar/controlvar/commit/508908d5a921d3fb61f82b0a4abc8e5bd79fdbe4))
* name what verifies each unit of the websocket streaming page ([#2326](https://github.com/Controlvar/controlvar/issues/2326)) ([1ae6d72](https://github.com/Controlvar/controlvar/commit/1ae6d727db235ba8a783865f37659d6f519108a0))
* name what verifies each unit of the workspaces overview ([#2313](https://github.com/Controlvar/controlvar/issues/2313)) ([0a968c7](https://github.com/Controlvar/controlvar/commit/0a968c7e2d7f7d500a318178fbc377f09c598adf))
* name what verifies units of the migrations, logging and warehouse pages ([#2343](https://github.com/Controlvar/controlvar/issues/2343)) ([81fe0a6](https://github.com/Controlvar/controlvar/commit/81fe0a61a5f3fbb5fbccd26f7771481282104ebb))
* **rbac:** every signed-in role can read the safety settings ([#2220](https://github.com/Controlvar/controlvar/issues/2220)) ([38bbe47](https://github.com/Controlvar/controlvar/commit/38bbe477c7860a54fcfbeb923300c019be38cc82))
* **readme:** use absolute links throughout ([#2410](https://github.com/Controlvar/controlvar/issues/2410)) ([467bc32](https://github.com/Controlvar/controlvar/commit/467bc3270e8799aaab33ab7732c2477c869499ca))
* **roadmap:** the approved wording, and links to the issues now filed ([#2222](https://github.com/Controlvar/controlvar/issues/2222)) ([4011153](https://github.com/Controlvar/controlvar/commit/4011153e3071ff2b4f9f747e02cd475757557ae2))
* **roadmap:** the Now list drops what 0.48.0 finished ([#2112](https://github.com/Controlvar/controlvar/issues/2112)) ([9dbd397](https://github.com/Controlvar/controlvar/commit/9dbd39723e8203416bccf21f554f8f8649ed6ce0))
* say the Dependabot auto-merge workflow is disabled ([#2197](https://github.com/Controlvar/controlvar/issues/2197)) ([0fc6060](https://github.com/Controlvar/controlvar/commit/0fc6060c35676a1357d8dd95ce11d964c0ff601f))
* say why some API-only rows have no screen, each reason tested ([#2369](https://github.com/Controlvar/controlvar/issues/2369)) ([bd1f3b1](https://github.com/Controlvar/controlvar/commit/bd1f3b1f15a098847e2479eaf3fc275e57688bc3))
* **sdk:** list the contract smoke's targeted flag key and report entry ([#2263](https://github.com/Controlvar/controlvar/issues/2263)) ([f4cdacd](https://github.com/Controlvar/controlvar/commit/f4cdacdcb0de2b604306053b5add2f2bf46e84dc))
* **sdk:** READMEs list every contract-smoke variable and every Python constructor parameter ([#2353](https://github.com/Controlvar/controlvar/issues/2353)) ([6520f42](https://github.com/Controlvar/controlvar/commit/6520f424461939c0570ae46a2010850990946e57))
* **sdk:** say a split flag serves the value its split gives, in the SDK comments ([#2196](https://github.com/Controlvar/controlvar/issues/2196)) ([5c022d7](https://github.com/Controlvar/controlvar/commit/5c022d73ed190c9ff5ef2d53033bbd19d4e4496d))
* **sdk:** the contract-smoke "It prints" lines list every key the runner requires ([#2348](https://github.com/Controlvar/controlvar/issues/2348)) ([a0aba25](https://github.com/Controlvar/controlvar/commit/a0aba259058ca7a71b97302f5f926e975628d1a0))
* **statistics:** the FDR guide's example names the ranks that fail their threshold ([#2302](https://github.com/Controlvar/controlvar/issues/2302)) ([ea8c634](https://github.com/Controlvar/controlvar/commit/ea8c6347c29184a14428535ed226a2f7cb491e08))
* the bandit scheduler reads PostgreSQL first, then the DynamoDB counters ([#2362](https://github.com/Controlvar/controlvar/issues/2362)) ([179eb5d](https://github.com/Controlvar/controlvar/commit/179eb5d61f7a8e637ad7e7c7da595f9552230de6))

## [0.48.0](https://github.com/Controlvar/controlvar/compare/v0.47.0...v0.48.0) (2026-11-23)


### ⚠ BREAKING CHANGES

* **results:** a mean metric's recommendation on a running or completed experiment can change at the upgrade, because its p-value now comes from a permutation test. With an uneven split, a SHIP_VARIANT can become CONTINUE_TESTING, or the other way round. The analysis engine becomes version 1.13.0: cached results are recomputed, and analysis snapshots keep the version they were computed with.
* **auth:** `POST /api/v1/users/me/password` answers 200 with a new access token (the login response) for an account that signs in with its password alone. It answers 204, as before, for an account with two-step sign-in on or required for its role. Every token issued before the change stops working, including the one that sent it. Use the returned token, or sign in again after a 204.
* **api:** The six /api/v1/wizard operations (POST and GET /api/v1/wizard/drafts, GET /api/v1/wizard/drafts/{draft_id}, PUT /api/v1/wizard/drafts/{draft_id}/step, POST /api/v1/wizard/drafts/{draft_id}/submit and POST /api/v1/wizard/validate), deprecated since 0.15.0, are removed and answer 404. Create an experiment with POST /api/v1/experiments/, as the dashboard's guided setup does, and size it with GET /api/v1/experiments/analysis/sample-size.

### Features

* **android-sdk:** each event carries an event_id, so a re-sent request is stored once ([#2086](https://github.com/Controlvar/controlvar/issues/2086)) ([0ec55c7](https://github.com/Controlvar/controlvar/commit/0ec55c7abc3b5f9ac3589449b7ec9b9b04ef912f))
* **api:** a one-time sign-in for the visual editor, scoped to one draft ([#1545](https://github.com/Controlvar/controlvar/issues/1545)) ([#2097](https://github.com/Controlvar/controlvar/issues/2097)) ([e4b24a3](https://github.com/Controlvar/controlvar/commit/e4b24a393a943979ffbb9364fd6dcb88bf4fa332))
* **api:** a superuser can erase one app user's data (beta) ([#2087](https://github.com/Controlvar/controlvar/issues/2087)) ([8281e67](https://github.com/Controlvar/controlvar/commit/8281e67f41ad48b8dd79e5b8935aaa39a474898b))
* **api:** remove the deprecated wizard endpoints ([#537](https://github.com/Controlvar/controlvar/issues/537)) ([#2082](https://github.com/Controlvar/controlvar/issues/2082)) ([4f611b5](https://github.com/Controlvar/controlvar/commit/4f611b513c7db941517ff213da2706a14e2d2231))
* **auth:** ask local accounts for a second step at sign-in ([#1992](https://github.com/Controlvar/controlvar/issues/1992)) ([ddf5395](https://github.com/Controlvar/controlvar/commit/ddf53952ede8fd30c7d457faa78e15e704b06a52))
* **auth:** changing a password signs out the user's other sessions ([#501](https://github.com/Controlvar/controlvar/issues/501)) ([#2083](https://github.com/Controlvar/controlvar/issues/2083)) ([37c90b6](https://github.com/Controlvar/controlvar/commit/37c90b68d6081ec728f76b11aecd845226323144))
* **auth:** require two-step sign-in for chosen roles ([#2010](https://github.com/Controlvar/controlvar/issues/2010)) ([373744b](https://github.com/Controlvar/controlvar/commit/373744b30da154ce4be4b08126996d0bef076f45))
* **auth:** setting up two-step sign-in asks for your current password ([#2008](https://github.com/Controlvar/controlvar/issues/2008)) ([8471781](https://github.com/Controlvar/controlvar/commit/8471781dfd0423439aad9dcb0b48f2c82af9da7f))
* **bandit:** a bandit's weight history in the API (beta) ([#2000](https://github.com/Controlvar/controlvar/issues/2000)) ([5023032](https://github.com/Controlvar/controlvar/commit/5023032de3d02fe4b700252091137f72890cfd63))
* **dashboard:** a bandit's weight history on the experiment page ([#2016](https://github.com/Controlvar/controlvar/issues/2016)) ([fb67dac](https://github.com/Controlvar/controlvar/commit/fb67dacdcae700f3cd2a0d576146772dbe4404c4))
* **dashboard:** an admin sets a bandit's weights by hand ([#2002](https://github.com/Controlvar/controlvar/issues/2002)) ([8d0e2d8](https://github.com/Controlvar/controlvar/commit/8d0e2d8eafb6fdee99e03da8467168e480bd2fe7))
* **dashboard:** create a bandit experiment from the new-experiment form ([#1999](https://github.com/Controlvar/controlvar/issues/1999)) ([c5c9acc](https://github.com/Controlvar/controlvar/commit/c5c9acc9935f5e98c25fe1610ac684debff62408))
* **dashboard:** create a split URL experiment from the new-experiment form (full profile) ([#2077](https://github.com/Controlvar/controlvar/issues/2077)) ([487520c](https://github.com/Controlvar/controlvar/commit/487520cf2084e74909d9ed86bce6c7926e134d12))
* **dashboard:** CUPED-adjusted results on the results page (beta) ([#1998](https://github.com/Controlvar/controlvar/issues/1998)) ([4c53619](https://github.com/Controlvar/controlvar/commit/4c53619d7fb74b7c1b20381efe3a70a076848544))
* **dashboard:** list the API keys that stop working when you deactivate a user ([#2078](https://github.com/Controlvar/controlvar/issues/2078)) ([1e0410d](https://github.com/Controlvar/controlvar/commit/1e0410d789626c2c55c08bde91d915d7843119a5))
* **dashboard:** one in-page confirm component moves focus in, cancels on Escape and gives focus back ([#2020](https://github.com/Controlvar/controlvar/issues/2020)) ([572cb4f](https://github.com/Controlvar/controlvar/commit/572cb4fb9e528e1c4836aa36535dc62e98862e01))
* **dashboard:** results for one saved segment's members ([#2006](https://github.com/Controlvar/controlvar/issues/2006)) ([21c3935](https://github.com/Controlvar/controlvar/commit/21c3935ecabd002c5b1028a279172b651ffcd06e))
* **dashboard:** the interactions page, with the scan and the pair test (beta) ([#2003](https://github.com/Controlvar/controlvar/issues/2003)) ([10d5a19](https://github.com/Controlvar/controlvar/commit/10d5a19ca221eb0524d9ab86c10b5cd231718956))
* **dashboard:** the other confirm panels use the in-page confirm component ([#2073](https://github.com/Controlvar/controlvar/issues/2073)) ([7105479](https://github.com/Controlvar/controlvar/commit/7105479795b58706ce3b00c520978907b345d76f))
* **dashboard:** two-step sign-in on the account page and at sign-in ([#1995](https://github.com/Controlvar/controlvar/issues/1995)) ([8e95b2a](https://github.com/Controlvar/controlvar/commit/8e95b2abc3107211c045936ad787ed9e34bef294))
* **db:** add the identity_aliases table (schema only) ([#2080](https://github.com/Controlvar/controlvar/issues/2080)) ([723cc97](https://github.com/Controlvar/controlvar/commit/723cc97b8052e3e62e76510b191d854dbfd08e40))
* **dotnet-sdk:** track sends an event id, so a retried event is stored once ([#1987](https://github.com/Controlvar/controlvar/issues/1987)) ([9f93c63](https://github.com/Controlvar/controlvar/commit/9f93c63fe220c4393060e7131f9b0772895ab69d))
* **elixir-sdk:** each event carries an event_id, so a re-sent request is stored once ([#2095](https://github.com/Controlvar/controlvar/issues/2095)) ([99350da](https://github.com/Controlvar/controlvar/commit/99350da7ed4f1f9f0c88887ed4264ce026c44f26))
* **infra:** the CDK app can require two-step sign-in for chosen roles ([#2060](https://github.com/Controlvar/controlvar/issues/2060)) ([caaafcf](https://github.com/Controlvar/controlvar/commit/caaafcfb01e19055d00ce07e455c17efc88d56c2))
* **results:** results for one saved segment's members (beta route) ([#1997](https://github.com/Controlvar/controlvar/issues/1997)) ([0b7e3cc](https://github.com/Controlvar/controlvar/commit/0b7e3cc5481a49a081d552fcdb13f68de6efabf8))
* **sdk:** a browser script applies visual changes before the page shows ([#1545](https://github.com/Controlvar/controlvar/issues/1545)) ([#2088](https://github.com/Controlvar/controlvar/issues/2088)) ([38fed2d](https://github.com/Controlvar/controlvar/commit/38fed2d2db93c8e9e1e13168104b455f8d451c9f))
* **sdk:** add alias to the JavaScript and Python SDKs (unreleased) ([#2100](https://github.com/Controlvar/controlvar/issues/2100)) ([1deb425](https://github.com/Controlvar/controlvar/commit/1deb425d73c8224b9ea85aa5eea18c65a894f3ac))
* **sdk:** the React and React Native SDKs send an event id, so a retried event is stored once ([#1985](https://github.com/Controlvar/controlvar/issues/1985)) ([9baa90c](https://github.com/Controlvar/controlvar/commit/9baa90c6637a1e66b83dc9df42988f811de2960f))
* **sdk:** version 0.2.0 of the React, React Native, Java and .NET SDKs ([#2058](https://github.com/Controlvar/controlvar/issues/2058)) ([8d4b408](https://github.com/Controlvar/controlvar/commit/8d4b408cbb5c3563a1670887848495da6466111d))
* **site:** controlvar.com gets a sitemap, a canonical address and a descriptive title ([#2050](https://github.com/Controlvar/controlvar/issues/2050)) ([537a391](https://github.com/Controlvar/controlvar/commit/537a3919d3772a951a896c6a74dead2f48465c49))
* **tracking:** add POST /api/v1/tracking/alias to link an anonymous id to a known id (beta) ([#2098](https://github.com/Controlvar/controlvar/issues/2098)) ([cbcd377](https://github.com/Controlvar/controlvar/commit/cbcd377ebfb3a1ebdcf4a7b106e0992c8c19dea8))
* **tracking:** resolve identity links on assign and events (no route writes one yet) ([#2085](https://github.com/Controlvar/controlvar/issues/2085)) ([7d257f2](https://github.com/Controlvar/controlvar/commit/7d257f23178488b9057e47e1e282a8d5bc2c8e34))
* **warehouse:** enable Amazon Redshift (live run wl-redshift-20261118T011715Z-6b77b53f) ([#2053](https://github.com/Controlvar/controlvar/issues/2053)) ([b9887a6](https://github.com/Controlvar/controlvar/commit/b9887a62b281166de422acea586d9ef4f24c70f5))


### Bug Fixes

* **android-sdk:** a 404 removes the stored offline answer and reports the flag as not found ([#2046](https://github.com/Controlvar/controlvar/issues/2046)) ([8d0dd8b](https://github.com/Controlvar/controlvar/commit/8d0dd8bf25308993b56df49bdd2b2bcbf7d3f032))
* **api:** leave post-stratification out of the API document until it is available ([#963](https://github.com/Controlvar/controlvar/issues/963)) ([#2081](https://github.com/Controlvar/controlvar/issues/2081)) ([86721d7](https://github.com/Controlvar/controlvar/commit/86721d7c46d35118ffcdef094d9ba52dbb3bc754))
* **audit:** a feature flag change is saved with its audit entries or not at all ([#2079](https://github.com/Controlvar/controlvar/issues/2079)) ([f09a300](https://github.com/Controlvar/controlvar/commit/f09a30058dde18e6a493488c20e5464bb7c4b9b9))
* **audit:** a rollout schedule change is saved with its audit entry or not at all ([#2099](https://github.com/Controlvar/controlvar/issues/2099)) ([01703b8](https://github.com/Controlvar/controlvar/commit/01703b8e1a9cd8a316f96735adae69774ea3b83b))
* **audit:** saving the safety settings writes an audit entry ([#1982](https://github.com/Controlvar/controlvar/issues/1982)) ([ac14a22](https://github.com/Controlvar/controlvar/commit/ac14a229c7aeb4a225c91c4a3b971ef990051726))
* **auth:** Cognito calls time out after a few seconds ([#2072](https://github.com/Controlvar/controlvar/issues/2072)) ([da66e16](https://github.com/Controlvar/controlvar/commit/da66e165123efe8b6f19c1ec0eba8aa781144ad8))
* **bandit:** read converting users from PostgreSQL first, not DynamoDB conversion events ([#2076](https://github.com/Controlvar/controlvar/issues/2076)) ([ddd479d](https://github.com/Controlvar/controlvar/commit/ddd479d3c4fe68c837ad701af075cc4730daafd5))
* **dashboard:** a late rollback result no longer shows in another flag's dialog ([#1993](https://github.com/Controlvar/controlvar/issues/1993)) ([f1c6a15](https://github.com/Controlvar/controlvar/commit/f1c6a15a1874d6057596a491415348b6b80cf4d7))
* **dashboard:** every sign-in page applies the same check to the next path ([#2052](https://github.com/Controlvar/controlvar/issues/2052)) ([108710f](https://github.com/Controlvar/controlvar/commit/108710f18c3c9eecaea56a4ec01d25b206ba1fcf))
* **dashboard:** no sideways scroll on a phone, safety-check units, and four wording fixes ([#1988](https://github.com/Controlvar/controlvar/issues/1988)) ([7d84469](https://github.com/Controlvar/controlvar/commit/7d84469685617102a5fe75a926a11821836f5dd1))
* **db:** database errors are logged without the statement's parameter values ([#2036](https://github.com/Controlvar/controlvar/issues/2036)) ([d0fdf35](https://github.com/Controlvar/controlvar/commit/d0fdf356332129ec52e551909f7122584f887718))
* **deps:** postcss-selector-parser 6.1.5 in the dashboard, including under @tailwindcss/typography ([#1984](https://github.com/Controlvar/controlvar/issues/1984)) ([3859b1e](https://github.com/Controlvar/controlvar/commit/3859b1ed7a637bb763be83820c4d5e8440c66ae2))
* **deps:** postcss-selector-parser 6.1.5 in the StreamPulse demo ([#1983](https://github.com/Controlvar/controlvar/issues/1983)) ([9cc7db1](https://github.com/Controlvar/controlvar/commit/9cc7db1d2263db8d2867f574a893087a55f113e2))
* **feature-flags:** flag evaluation no longer handles requests one at a time ([#2104](https://github.com/Controlvar/controlvar/issues/2104)) ([668063b](https://github.com/Controlvar/controlvar/commit/668063bd8f484c4242a655503a1c52518489cb6b))
* **infra:** cdk destroy of the Fargate stack works in one run whatever target group is live ([#2071](https://github.com/Controlvar/controlvar/issues/2071)) ([dae7332](https://github.com/Controlvar/controlvar/commit/dae73327e9000b66301413c8120c9ae1f411d612))
* **infra:** remove the CloudWatch dashboards that graph metrics nothing publishes ([#2005](https://github.com/Controlvar/controlvar/issues/2005)) ([0e7e4ce](https://github.com/Controlvar/controlvar/commit/0e7e4ce25d93871123b920851ce9d3fde3cc3b7e))
* **notifications:** email sends time out instead of waiting for ever ([#2034](https://github.com/Controlvar/controlvar/issues/2034)) ([27151c6](https://github.com/Controlvar/controlvar/commit/27151c631c39471d8eabce2c479f5941f2f91669))
* **results:** a mean metric's p-value comes from a permutation test, so identical variants at an uneven split no longer name a winner about 3x too often ([#2041](https://github.com/Controlvar/controlvar/issues/2041)) ([#2084](https://github.com/Controlvar/controlvar/issues/2084)) ([15ebde6](https://github.com/Controlvar/controlvar/commit/15ebde68b4c43de3f0cbf0aae714f36002a6038e))
* **results:** the heterogeneous-effects banner no longer fires when the effect is the same in every segment (engine 1.12.0) ([#1981](https://github.com/Controlvar/controlvar/issues/1981)) ([b5e9248](https://github.com/Controlvar/controlvar/commit/b5e9248ea272cc3383e10522e56f121e9b37c90f))
* **sdk:** the Android SDK sends the user's attributes when it evaluates a flag ([#2074](https://github.com/Controlvar/controlvar/issues/2074)) ([9448fb3](https://github.com/Controlvar/controlvar/commit/9448fb391688f66101d1c67266a48ff4fcd194ec))
* **sdk:** the Edge SDK sends the user's attributes when it evaluates a flag ([#2043](https://github.com/Controlvar/controlvar/issues/2043)) ([15291cf](https://github.com/Controlvar/controlvar/commit/15291cf7921215f20400dbe005ca3384a3ede8ef))
* **sdk:** the Elixir SDK sends the user's attributes when it evaluates a flag ([#2044](https://github.com/Controlvar/controlvar/issues/2044)) ([df64f75](https://github.com/Controlvar/controlvar/commit/df64f75afc23c53715ac5fa9f2fceb8ee47ad00c))
* **sdk:** the Flutter SDK sends the user's attributes when it evaluates a flag ([#2062](https://github.com/Controlvar/controlvar/issues/2062)) ([b54fc0a](https://github.com/Controlvar/controlvar/commit/b54fc0a73f54b8b5bc57177c0763c31155b9b02f))
* **sdk:** the iOS SDK sends the user's attributes when it evaluates a flag ([#2045](https://github.com/Controlvar/controlvar/issues/2045)) ([10dcca7](https://github.com/Controlvar/controlvar/commit/10dcca7834774a12f8f813379548a9709399c0f2))
* **sdk:** the PHP SDK sends the user's attributes when it evaluates a flag ([#2037](https://github.com/Controlvar/controlvar/issues/2037)) ([f280816](https://github.com/Controlvar/controlvar/commit/f280816a29722c41deb63a5ae1f04e337fe60e04))
* **sdk:** the Ruby SDK sends the user's attributes when it evaluates a flag ([#2035](https://github.com/Controlvar/controlvar/issues/2035)) ([5370cca](https://github.com/Controlvar/controlvar/commit/5370ccab413bb0e89781c2a84fad3f403816e8f9))
* **site:** the homepage and docs hub say which features are beta ([#2049](https://github.com/Controlvar/controlvar/issues/2049)) ([1bf9613](https://github.com/Controlvar/controlvar/commit/1bf96132616aa3d3ba175f80c87fc097077ec382))
* **tracking:** event tracking and error reports are no longer handled one at a time ([#2103](https://github.com/Controlvar/controlvar/issues/2103)) ([d0b3b5f](https://github.com/Controlvar/controlvar/commit/d0b3b5f35c43208eb80a2655e737bc36d6d3ba9c))
* **tracking:** POST /tracking/assign no longer handles assignments one at a time ([#2102](https://github.com/Controlvar/controlvar/issues/2102)) ([734c82f](https://github.com/Controlvar/controlvar/commit/734c82f1a1aa0e2c99b6df46c1f23d8e9319bebd))
* **warehouse:** Redshift accepts the analysis SQL (SUBSTRING, DATEADD on a timestamp) ([#1996](https://github.com/Controlvar/controlvar/issues/1996)) ([c128cfe](https://github.com/Controlvar/controlvar/commit/c128cfef8585b00c0dc512a4e5cc9268bfa5d408))
* **workspaces:** a workspace slug must match the whole pattern ([#2031](https://github.com/Controlvar/controlvar/issues/2031)) ([4e8e902](https://github.com/Controlvar/controlvar/commit/4e8e9029087de5d90d86c3031fa19880d1da5505))


### Documentation

* **claims:** the bandit page's three jest targets name the whole it.each title ([#2059](https://github.com/Controlvar/controlvar/issues/2059)) ([74666ab](https://github.com/Controlvar/controlvar/commit/74666abb1833d0297d125251fefc60a7100f5772))
* **guides:** add a guide to linking a visitor's ids at sign-in ([#2101](https://github.com/Controlvar/controlvar/issues/2101)) ([6b3ad79](https://github.com/Controlvar/controlvar/commit/6b3ad7965805bfa6331624e5d890964bd6855025))
* **limitations:** list the SDKs that read a flag's value ([#2105](https://github.com/Controlvar/controlvar/issues/2105)) ([26174f1](https://github.com/Controlvar/controlvar/commit/26174f15d94060230303dcb8fc3948b440e6d50d))
* link previews, logo and favicon on the docs site ([#2075](https://github.com/Controlvar/controlvar/issues/2075)) ([82b813e](https://github.com/Controlvar/controlvar/commit/82b813e17ed351c7e7c1ca0594a9cd8bb77c79eb))
* mark CUPED, sequential testing and the SSO routes as beta ([#2032](https://github.com/Controlvar/controlvar/issues/2032)) ([ba87d64](https://github.com/Controlvar/controlvar/commit/ba87d64fa39616c2361b1ad9ab39ba1fe3e203e1))
* page descriptions and robots.txt for search ([#2061](https://github.com/Controlvar/controlvar/issues/2061)) ([e09dfac](https://github.com/Controlvar/controlvar/commit/e09dfacc94b42c6a682bb991a5dc9c88fd99a1a8))
* **roadmap:** name Slack accurately, and point contributors to where to start ([#2089](https://github.com/Controlvar/controlvar/issues/2089)) ([a20452e](https://github.com/Controlvar/controlvar/commit/a20452e164be27bc6f58a3c5c5020b83b9201045))
* **sdk:** a key-less track() does not report entries a 200 answer refuses ([#1994](https://github.com/Controlvar/controlvar/issues/1994)) ([34f0fc3](https://github.com/Controlvar/controlvar/commit/34f0fc3f194a37f9be002933b674670226673a69))
* the capabilities page lists what shipped through 0.47.0 ([#1980](https://github.com/Controlvar/controlvar/issues/1980)) ([31a8c19](https://github.com/Controlvar/controlvar/commit/31a8c196f69a76c715d0613afb4d776270339e6e))
* the limitations page names the SDKs whose error reports reach safety rollback ([#2051](https://github.com/Controlvar/controlvar/issues/2051)) ([4f82358](https://github.com/Controlvar/controlvar/commit/4f8235838316fb71d5c42c60fe02859d074e2c66))
* the roadmap drops five finished items, notes 0.47.0 first steps ([#1977](https://github.com/Controlvar/controlvar/issues/1977)) ([517080c](https://github.com/Controlvar/controlvar/commit/517080c1cc80bb9c4d580984e1e6df2a7abfb93b))

## [0.47.0](https://github.com/Controlvar/controlvar/compare/v0.46.0...v0.47.0) (2026-11-14)


### ⚠ BREAKING CHANGES

* **api:** A number field in a request body given "NaN", "Infinity", "-Infinity" or a number too large for a double such as "1e400" as a string, or a number query parameter given one of them, now answers 422 with `"type": "finite_number"` at that field, on signed-in routes and on the anonymous power calculator alike. These accepted one or more of them before: `POST /api/v1/power/plan` (`runtime_days`) and `GET /api/v1/power/curve` (`mde`), which answered 200; `PUT /api/v1/bandit/{experiment_id}/weights` (`weights`); `POST /api/v1/experiments/` and `PUT /api/v1/experiments/{experiment_id}` (`metrics[].expected_effect`); `POST /api/v1/llm-experiments/{experiment_id}/evaluate` (`business_metric_value`); `PUT /api/v1/llm-experiments/{experiment_id}/variants/{variant_id}` (`temperature`, `traffic_split`); `POST /api/v1/results/{experiment_id}/fdr-correction` (`p_values`); `POST /api/v1/safety/settings` (`default_metrics`) and `POST /api/v1/safety/feature-flags/{feature_flag_id}/config` (`metrics`), in `warning_threshold` and `critical_threshold`; and `POST /api/v1/ai/interpret/{experiment_id}` (`p_value`, `relative_improvement_pct`). Where a field already refused such a value with a 422 (a range check, or the fixed text of `GET /api/v1/ai/sample-size`, `GET /api/v1/experiments/analysis/sample-size`, `POST /api/v1/utils/utils/sample-size` and the `baseline_std` of `POST /api/v1/power/sample-size`), the status is unchanged and the 422 now carries `finite_number` at the field. A field that takes only a JSON number, a warehouse run's `confidence_level` or a metric source's `cap_value`, keeps answering `float_type` to any string, these included. A tracking event's `value` keeps its own refusals, and a bare NaN or Infinity in a JSON body was already refused ([#1630](https://github.com/Controlvar/controlvar/issues/1630)). The OpenAPI document does not change.

### Features

* **api:** a page asks which visual changes and goals its visitor gets, and preview links ([#1545](https://github.com/Controlvar/controlvar/issues/1545)) ([#1945](https://github.com/Controlvar/controlvar/issues/1945)) ([32184c5](https://github.com/Controlvar/controlvar/commit/32184c514cfb1a261bdb00a0bd38038687f65e80))
* **api:** a visual experiment stores its page changes, pages and goals ([#1545](https://github.com/Controlvar/controlvar/issues/1545)) ([#1940](https://github.com/Controlvar/controlvar/issues/1940)) ([b8109e5](https://github.com/Controlvar/controlvar/commit/b8109e586e7ebeb30cea6b4582574e618b77f3e8))
* **auth:** store two-step sign-in secrets for local accounts ([#1948](https://github.com/Controlvar/controlvar/issues/1948)) ([119f37f](https://github.com/Controlvar/controlvar/commit/119f37f5a287a3f71138976723336d736a26a039))
* **dashboard:** delete a feature flag ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([#1951](https://github.com/Controlvar/controlvar/issues/1951)) ([27a13cd](https://github.com/Controlvar/controlvar/commit/27a13cdc219901f940244fce694359f648f48167))
* **dashboard:** show each balanced group's results ([#448](https://github.com/Controlvar/controlvar/issues/448)) ([#1952](https://github.com/Controlvar/controlvar/issues/1952)) ([2567fcb](https://github.com/Controlvar/controlvar/commit/2567fcb49747c5165423635ad80398f7e71ba9bc))
* **dotnet-sdk:** typed value getters and OnError, from the next published version ([#1966](https://github.com/Controlvar/controlvar/issues/1966)) ([7c3ba6e](https://github.com/Controlvar/controlvar/commit/7c3ba6e1fd5fab60c4dbf54f6e2fabb7ff22a3d4))
* **infra:** the API task role may assume customer warehouse roles ([#1955](https://github.com/Controlvar/controlvar/issues/1955)) ([edd0f56](https://github.com/Controlvar/controlvar/commit/edd0f5625d1593fc155cec58a67cb8b11e9558da))
* **java-sdk:** typed value getters and an error listener, from the next published version ([#1947](https://github.com/Controlvar/controlvar/issues/1947)) ([24d63f5](https://github.com/Controlvar/controlvar/commit/24d63f5210f1a7e1070c56e4daad011c25e028bc))
* **react-native-sdk:** useFlagValue and typed getters, from the next published version ([#1949](https://github.com/Controlvar/controlvar/issues/1949)) ([4861ab7](https://github.com/Controlvar/controlvar/commit/4861ab7b31b3e054207e3676bd4f6e6124a8ae77))
* **react-sdk:** useFlagValue reads a string, number or JSON flag, from the next published version ([#1946](https://github.com/Controlvar/controlvar/issues/1946)) ([c7520f9](https://github.com/Controlvar/controlvar/commit/c7520f934be4e67c07bbb546bc944b4fd1ef730a))
* **site:** link the live read-only demo from the homepage, README and docs ([#1925](https://github.com/Controlvar/controlvar/issues/1925)) ([ed53aa1](https://github.com/Controlvar/controlvar/commit/ed53aa14ad40ea8f53316c915b7d4b9a303ea8e6))
* **warehouse:** Amazon Redshift client (ships disabled) ([#1954](https://github.com/Controlvar/controlvar/issues/1954)) ([0f38abb](https://github.com/Controlvar/controlvar/commit/0f38abbe5ab49efc5a564cf045d562e107d3fd09))
* **warehouse:** Amazon Redshift connector type (ships disabled, no client) ([#1943](https://github.com/Controlvar/controlvar/issues/1943)) ([f333d51](https://github.com/Controlvar/controlvar/commit/f333d5139846ad5bc83d284f2abbe88f82fe727f))


### Bug Fixes

* **api-keys:** scopes over 255 characters answer 422, not 500 ([#1944](https://github.com/Controlvar/controlvar/issues/1944)) ([7f4539b](https://github.com/Controlvar/controlvar/commit/7f4539b07b98704c220912ed03bb0fd3d171f576))
* **api:** a number field given NaN, Infinity or 1e400 answers 422 ([#1742](https://github.com/Controlvar/controlvar/issues/1742)) ([455c74c](https://github.com/Controlvar/controlvar/commit/455c74ce69e2e6fa79a1ae6bc1e321f4c54b04f5))
* **api:** deprecate post-stratification in the API document ([#963](https://github.com/Controlvar/controlvar/issues/963)) ([#1963](https://github.com/Controlvar/controlvar/issues/1963)) ([dcd5f2e](https://github.com/Controlvar/controlvar/commit/dcd5f2ebb4da18abe0d49061a360a1a0ea12d641))
* **dashboard:** a winner over a control with no conversions says better ([#1962](https://github.com/Controlvar/controlvar/issues/1962)) ([9096bb2](https://github.com/Controlvar/controlvar/commit/9096bb2b23524a9c9aadba444240402378f50ccc))
* **integrations:** refuse a last_error over 1,024 characters with 422 ([#1938](https://github.com/Controlvar/controlvar/issues/1938)) ([2e40c3b](https://github.com/Controlvar/controlvar/commit/2e40c3bbb80740ee968c66ff673f85f6711c52b1))
* **site:** end the homepage's closing line at "in the repository" ([#1929](https://github.com/Controlvar/controlvar/issues/1929)) ([c36a3cb](https://github.com/Controlvar/controlvar/commit/c36a3cb0d92d094636b9412bba494d154d6ba28f))
* **site:** plainer wording for nine homepage lines and the books sentence ([#1931](https://github.com/Controlvar/controlvar/issues/1931)) ([2e79b96](https://github.com/Controlvar/controlvar/commit/2e79b966647bfd6c69cf96f07d7630a86dd98796))


### Dependencies

* dnspython 2.9.2 and opentelemetry 1.45.2 ([#1953](https://github.com/Controlvar/controlvar/issues/1953)) ([fbb033a](https://github.com/Controlvar/controlvar/commit/fbb033a38a79e2a5fca1619801a5ff170b74edb4))


### Documentation

* link the Controlvar books from the contributing guide ([#1941](https://github.com/Controlvar/controlvar/issues/1941)) ([290bd92](https://github.com/Controlvar/controlvar/commit/290bd9297cfb01850a7b6b06bbaa312fecf6a68c))
* the Admin role is not a superuser ([#1967](https://github.com/Controlvar/controlvar/issues/1967)) ([71128a4](https://github.com/Controlvar/controlvar/commit/71128a403887811a4c2e116d753070f5d1182524))

## [0.46.0](https://github.com/Controlvar/controlvar/compare/v0.45.0...v0.46.0) (2026-11-13)


### ⚠ BREAKING CHANGES

* **tracking:** Event `metadata` (`properties` on `/events`) larger than 16,384 bytes as compact JSON in UTF-8 is refused, where it was stored up to the 5 MiB body limit: `/track` answers 422 (`Invalid event: properties not valid`), `/events` answers 422 at `["body", "properties"]` (or `"metadata"`), and `/batch` reports the entry in `errors` and stores the others.

### Features

* **api:** demo mode, a read-only switch for public demo installs ([79998fe](https://github.com/Controlvar/controlvar/commit/79998fe0a2aee0aabc47841de322d9514e45133b))
* **dashboard:** archive and unarchive a feature flag ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([1a3fb1b](https://github.com/Controlvar/controlvar/commit/1a3fb1b0e4816378ca530887ce3438db0ee482db))
* **dashboard:** demo mode banner, one-click entry and read-only notes ([#1918](https://github.com/Controlvar/controlvar/issues/1918)) ([ab17771](https://github.com/Controlvar/controlvar/commit/ab17771eab203558b51a66ebaaeb8621d6d14188))
* **dashboard:** download an experiment's results as CSV ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([#1908](https://github.com/Controlvar/controlvar/issues/1908)) ([bb6231c](https://github.com/Controlvar/controlvar/commit/bb6231c04c9a55c3ad53aaa8adcc535f5907eb3a))
* **dashboard:** edit a rollout schedule's dates, maximum and minimum stage duration ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([#1905](https://github.com/Controlvar/controlvar/issues/1905)) ([8d20f30](https://github.com/Controlvar/controlvar/commit/8d20f303f90f8e82b40c55bf5a1481bc1f964814))
* **dashboard:** effect size and each variant's interval in the results table ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([#1904](https://github.com/Controlvar/controlvar/issues/1904)) ([1353d4f](https://github.com/Controlvar/controlvar/commit/1353d4f6a9a350a7ee4e8d9e6b006ea629af06fd))
* **dashboard:** set Bayesian priors when creating an experiment ([#442](https://github.com/Controlvar/controlvar/issues/442)) ([#1912](https://github.com/Controlvar/controlvar/issues/1912)) ([5c41838](https://github.com/Controlvar/controlvar/commit/5c4183811370922baaa9b034ddd978ba730e7c89))
* **deploy:** a recipe for a read-only public demo box ([#1921](https://github.com/Controlvar/controlvar/issues/1921)) ([915b569](https://github.com/Controlvar/controlvar/commit/915b5692ac3fa0b9178647dd26f9bd9e6a3c82c3))
* **site:** books and walkthroughs pages, hero B, and a shorter homepage and docs hub ([e634136](https://github.com/Controlvar/controlvar/commit/e63413682ca56fbb1e906b65ae253e11ed503135))
* **site:** link what Controlvar does and the roadmap from the docs hub, footer and homepage ([#1916](https://github.com/Controlvar/controlvar/issues/1916)) ([2a8c990](https://github.com/Controlvar/controlvar/commit/2a8c990011e683bb3d06684b024b10b6929bc81d))
* **tracking:** an event's metadata is refused over 16,384 bytes ([#1085](https://github.com/Controlvar/controlvar/issues/1085)) ([b2b0106](https://github.com/Controlvar/controlvar/commit/b2b01065ea09433b54ee8750bc83265b30de75a4))


### Bug Fixes

* **api:** the API does not start without its request-ID and metrics middleware ([#1898](https://github.com/Controlvar/controlvar/issues/1898)) ([f9afda2](https://github.com/Controlvar/controlvar/commit/f9afda21891d17c9f31c372def2cffeae216b802))
* **auth:** POST /auth/confirm takes five attempts a minute, as sign-up does ([#1900](https://github.com/Controlvar/controlvar/issues/1900)) ([46147ab](https://github.com/Controlvar/controlvar/commit/46147abb68389f00637f0f6798c6e9adf6145153))
* **cdk:** the Redis subnet group name is valid for the prod and demo environments ([#1914](https://github.com/Controlvar/controlvar/issues/1914)) ([b748cb7](https://github.com/Controlvar/controlvar/commit/b748cb7d94f950fb09e43e5720b5c878296adaec))
* **ci:** unit tests pass in rc-evidence's shards (child test runs no longer inherit the shard) ([#1922](https://github.com/Controlvar/controlvar/issues/1922)) ([25b1496](https://github.com/Controlvar/controlvar/commit/25b14968e24fdbdc70641c504808cabad79a433f))
* **export:** experiments_with_winners counts experiments with a winner ([#1907](https://github.com/Controlvar/controlvar/issues/1907)) ([32149d5](https://github.com/Controlvar/controlvar/commit/32149d5463460d01a1213e0c76686d5de4322812))
* **results:** a significant win over a control with no conversions names the winner (engine 1.11.0) ([#1924](https://github.com/Controlvar/controlvar/issues/1924)) ([73cb943](https://github.com/Controlvar/controlvar/commit/73cb943c527cb6dd74e22aa6a8eeb071794a8401))
* **site:** a not-found page, one footer, wrapping code, and the power calculator as hero ([a1f89cb](https://github.com/Controlvar/controlvar/commit/a1f89cb19780a7a4b1bc78b9ab75b83ffb239634))
* **targeting:** an unreadable stored rule set affects only its own flag or segment ([#1674](https://github.com/Controlvar/controlvar/issues/1674)) ([#1899](https://github.com/Controlvar/controlvar/issues/1899)) ([fbbf02f](https://github.com/Controlvar/controlvar/commit/fbbf02f0643fd63ede85c8aba7998ffd0dcc6600))


### Documentation

* **cdk:** known issue: prod and demo deploys fail at the Redis stack until 0.46.0 ([#1915](https://github.com/Controlvar/controlvar/issues/1915)) ([764d792](https://github.com/Controlvar/controlvar/commit/764d7928feb944e2c848872c3b573b7246d5797b))

## [0.45.0](https://github.com/Controlvar/controlvar/compare/v0.44.1...v0.45.0) (2026-11-10)


### ⚠ BREAKING CHANGES

* **experiments:** PUT /api/v1/experiments/{experiment_id} answers 400 and changes nothing to a request that includes variance_reduction_config, sequential_testing_enabled, sequential_testing_config, bayesian_enabled or bayesian_config once the experiment has left draft, for every role, a superuser included; a superuser's detail is "Cannot update <field> for experiments in <status> status" (#580's). A superuser's such request used to answer 200. Set them while the experiment is a draft, or clone the experiment and set them on the copy.
* **api:** sort_by values that are not a column of Experiment (foo, Name, Created_At) answered 200 and were ignored; they now answer 422.

### Features

* **admin:** the API key and Invite User dialogs move onto the shared Dialog ([#1850](https://github.com/Controlvar/controlvar/issues/1850)) ([4a649b8](https://github.com/Controlvar/controlvar/commit/4a649b893f4bc1c172d10dd5ecc0d4c061309eec))
* **auth:** server side of dashboard sign-in through the Cognito Hosted UI ([#1841](https://github.com/Controlvar/controlvar/issues/1841)) ([078e673](https://github.com/Controlvar/controlvar/commit/078e6737e3e49e61116bb5d37740dff596de339b))
* **dashboard:** balance the split within groups on a draft ([#1873](https://github.com/Controlvar/controlvar/issues/1873)) ([f5f76a9](https://github.com/Controlvar/controlvar/commit/f5f76a95e47a87a1109da9682b6dafd785c9b38d))
* **dashboard:** show stale flags and filter to them ([#1852](https://github.com/Controlvar/controlvar/issues/1852)) ([a28c5fe](https://github.com/Controlvar/controlvar/commit/a28c5fe0ee5b4e179ad6b05e80260bf1bb6b61de))
* **dashboard:** sign in through the Cognito Hosted UI ([#708](https://github.com/Controlvar/controlvar/issues/708)) ([#1849](https://github.com/Controlvar/controlvar/issues/1849)) ([a7b1c9e](https://github.com/Controlvar/controlvar/commit/a7b1c9ee12245d833c0e8576376ad1a114a15e4c))
* **experiments:** balance the split within a group as visitors arrive ([#448](https://github.com/Controlvar/controlvar/issues/448)) ([#1853](https://github.com/Controlvar/controlvar/issues/1853)) ([b519a7a](https://github.com/Controlvar/controlvar/commit/b519a7ae99bec4cd200bae300476f048d9b5a046))
* **experiments:** balance within saved segments ([#448](https://github.com/Controlvar/controlvar/issues/448)) ([#1870](https://github.com/Controlvar/controlvar/issues/1870)) ([667c96a](https://github.com/Controlvar/controlvar/commit/667c96a668c48d006753939bf120ed418f387e6b))
* **feature-flags:** mark stale flags in the flag list API and the MCP server ([#1842](https://github.com/Controlvar/controlvar/issues/1842)) ([bc43401](https://github.com/Controlvar/controlvar/commit/bc43401d1077dcb32738b6ce9144a96159f4a5a2))
* **frontend:** one shared dialog that keeps focus inside and returns it ([#369](https://github.com/Controlvar/controlvar/issues/369)) ([#1845](https://github.com/Controlvar/controlvar/issues/1845)) ([afb9747](https://github.com/Controlvar/controlvar/commit/afb974791ec5a92b7f17eac6c62ba236c5503a83))
* **frontend:** seven more overlays move onto the shared Dialog ([#1847](https://github.com/Controlvar/controlvar/issues/1847)) ([a452bdc](https://github.com/Controlvar/controlvar/commit/a452bdc5c94488b1f76b6e1b01a94b0fa0eb640a))
* **frontend:** the safety rollback and warehouse delete confirms move onto the shared Dialog ([#1856](https://github.com/Controlvar/controlvar/issues/1856)) ([bf3268b](https://github.com/Controlvar/controlvar/commit/bf3268b1b41a007b4c1d58a538b7cef0b511d545))
* **infra:** Cognito Hosted UI sign-in settings in the CDK, Helm and compose, off by default ([#1851](https://github.com/Controlvar/controlvar/issues/1851)) ([835127e](https://github.com/Controlvar/controlvar/commit/835127ef4545d6e727650586b65f4588e82f5133))
* **results:** per-group and stratified results for a balanced experiment ([#448](https://github.com/Controlvar/controlvar/issues/448)) ([#1874](https://github.com/Controlvar/controlvar/issues/1874)) ([d5d9e61](https://github.com/Controlvar/controlvar/commit/d5d9e6197609aa1eb633dd9aa8dd9a4133b74bda))
* **segments:** the preview estimates from recent exposure contexts ([#830](https://github.com/Controlvar/controlvar/issues/830)) ([#1879](https://github.com/Controlvar/controlvar/issues/1879)) ([fa2ffac](https://github.com/Controlvar/controlvar/commit/fa2ffacd5b8b63ccf964c3c0aa45abf2c6daf94d))


### Bug Fixes

* **api:** a date with a UTC offset beyond 15:59 answers 422 instead of 500 ([#1827](https://github.com/Controlvar/controlvar/issues/1827)) ([54c7a26](https://github.com/Controlvar/controlvar/commit/54c7a26d9ae04427b99544f341e358266d06cd6f))
* **api:** a feature flag key ending in a newline is refused ([#1875](https://github.com/Controlvar/controlvar/issues/1875)) ([0956fc4](https://github.com/Controlvar/controlvar/commit/0956fc4cbb900dacc95b0e9153d815dad8b11669))
* **api:** a request-body date with a UTC offset beyond 15:59 answers 422 instead of 500 ([#1846](https://github.com/Controlvar/controlvar/issues/1846)) ([43e1ddf](https://github.com/Controlvar/controlvar/commit/43e1ddf17b9bda2938f3bfd4d66e9e6674367879))
* **api:** bound skip, page and offset at the database limit ([#1001](https://github.com/Controlvar/controlvar/issues/1001)) ([#1867](https://github.com/Controlvar/controlvar/issues/1867)) ([f8c9599](https://github.com/Controlvar/controlvar/commit/f8c9599f52579c9e4e4304e8738cd208234b479b))
* **api:** refuse a wrong-typed body value with 422 ([#957](https://github.com/Controlvar/controlvar/issues/957)) ([#1884](https://github.com/Controlvar/controlvar/issues/1884)) ([e6693ea](https://github.com/Controlvar/controlvar/commit/e6693ea96c9caf225b643974be51011a536f54c2))
* **api:** sort_by on the experiment list accepts exactly the table's columns ([#1840](https://github.com/Controlvar/controlvar/issues/1840)) ([b31a305](https://github.com/Controlvar/controlvar/commit/b31a30508ec6d44ddf632c1b22ddbaa86fd750d3))
* **audit:** a design save names the variants and metrics it changed ([#1782](https://github.com/Controlvar/controlvar/issues/1782)) ([#1872](https://github.com/Controlvar/controlvar/issues/1872)) ([7172a3e](https://github.com/Controlvar/controlvar/commit/7172a3e8e5b37cfe72d1f316ebef2eaeaf5b58f5))
* **audit:** an experiment's update entry names its CUPED, sequential and Bayesian settings ([#1866](https://github.com/Controlvar/controlvar/issues/1866)) ([7d39e6e](https://github.com/Controlvar/controlvar/commit/7d39e6e4935a24fb7fa94053ff250452b326639c))
* **auth:** a first Cognito sign-in needs a verified email ([#1833](https://github.com/Controlvar/controlvar/issues/1833)) ([c34c1b5](https://github.com/Controlvar/controlvar/commit/c34c1b5c8b6969e3a003908db46108169986f6c2))
* **dashboard:** the new-experiment Review names a segment instead of showing its id ([#1835](https://github.com/Controlvar/controlvar/issues/1835)) ([bf00a39](https://github.com/Controlvar/controlvar/commit/bf00a390af203f30202f68ada88bdc60cfd4baed))
* **experiments:** analysis settings are fixed once an experiment leaves draft ([#1865](https://github.com/Controlvar/controlvar/issues/1865)) ([e816040](https://github.com/Controlvar/controlvar/commit/e8160404d11b2d3d98643a9dcde681392a826202))
* **feature-flags:** the flag list answers 422 for a skip or limit it cannot page with ([#1858](https://github.com/Controlvar/controlvar/issues/1858)) ([ed9878e](https://github.com/Controlvar/controlvar/commit/ed9878e6446585394370d4e3a5b9fb26f9b0756f))
* **js-sdk:** keep the key-less track() record for ever when cacheTtlMs never expires ([#1877](https://github.com/Controlvar/controlvar/issues/1877)) ([d23b774](https://github.com/Controlvar/controlvar/commit/d23b77488fa5b444dcfed89389aa50b58cb823d3))
* **logging:** hold the AWS SDK's loggers at WARNING, as the HTTP client's are ([#1848](https://github.com/Controlvar/controlvar/issues/1848)) ([c586e43](https://github.com/Controlvar/controlvar/commit/c586e437571ae4adb034eb427c05650859da43f5))
* **metrics:** the summary counts the window asked for when the database server's time zone is not UTC ([#1855](https://github.com/Controlvar/controlvar/issues/1855)) ([918d107](https://github.com/Controlvar/controlvar/commit/918d107f17698c614d5dc7599da66d1b7d4d2142))
* **monitoring:** dashboards graph only published metrics, and one failed audit write raises an alarm ([#1861](https://github.com/Controlvar/controlvar/issues/1861)) ([0234201](https://github.com/Controlvar/controlvar/commit/023420174a3378f31c9faf30d2fa65db40421f26))
* **rbac:** a grant whose body user_id differs from the path is refused ([#1789](https://github.com/Controlvar/controlvar/issues/1789)) ([#1882](https://github.com/Controlvar/controlvar/issues/1882)) ([37cbd4a](https://github.com/Controlvar/controlvar/commit/37cbd4ac3a1fca29964ccf94f3494dc0e4813489))
* **results:** the results routes admit callers by the experiment page's rule ([#1839](https://github.com/Controlvar/controlvar/issues/1839)) ([03f5639](https://github.com/Controlvar/controlvar/commit/03f5639911b135787725cddc8dab3ef6c7688e88))
* **rollout:** a null for a required schedule or stage field answers 422 instead of 500 ([#1829](https://github.com/Controlvar/controlvar/issues/1829)) ([6573204](https://github.com/Controlvar/controlvar/commit/65732046f36ef609b95f5667082b8c7ad6277aa1))
* **scripts:** verify_release_gate.sh says Release Gate is still running instead of asking for a dispatch ([#1860](https://github.com/Controlvar/controlvar/issues/1860)) ([92fd01a](https://github.com/Controlvar/controlvar/commit/92fd01a384befd040f729973ff9b48db6945c95c))
* **sdk:** SPDX licence metadata for the Python packages, and no Dependabot floor bumps ([#1883](https://github.com/Controlvar/controlvar/issues/1883)) ([8e479ee](https://github.com/Controlvar/controlvar/commit/8e479ee5e1f015739d5925b26821b70da58c98e0))
* **sdk:** the React and Python SDKs keep the key-less track() record while their cache never expires ([#1880](https://github.com/Controlvar/controlvar/issues/1880)) ([c6791b4](https://github.com/Controlvar/controlvar/commit/c6791b44af1a80aab5d5f6eb73e5e6f7cf02bf5e))
* **warehouse:** the unrecognised-error text points at a Troubleshooting section that exists ([#1809](https://github.com/Controlvar/controlvar/issues/1809)) ([#1838](https://github.com/Controlvar/controlvar/issues/1838)) ([15e03a0](https://github.com/Controlvar/controlvar/commit/15e03a0f9f7f9d4eb5ebe8a43672cdce6041688d))


### Dependencies

* **fuzz:** certifi 2026.10.x in the fuzz constraints ([#1869](https://github.com/Controlvar/controlvar/issues/1869)) ([d03d8c7](https://github.com/Controlvar/controlvar/commit/d03d8c7a332ff80bc57ed9abdd9ed0ddfc601790))
* **tests:** move to moto 5, which drops python-jose ([#1862](https://github.com/Controlvar/controlvar/issues/1862)) ([1fbb1e2](https://github.com/Controlvar/controlvar/commit/1fbb1e250ef1c7b1ed402d83adf71d8f98a8c7ba))


### Documentation

* a page listing what Controlvar does today, linked from the docs home and the README ([#1854](https://github.com/Controlvar/controlvar/issues/1854)) ([7800b18](https://github.com/Controlvar/controlvar/commit/7800b185c039f6ebc9dea83dded58623a9f1886b))
* **ci:** the react-native advisory and issue comments state what was measured ([#1881](https://github.com/Controlvar/controlvar/issues/1881)) ([272cf14](https://github.com/Controlvar/controlvar/commit/272cf1480a253b2e2d3462e02a005f877cc4320c))
* **compose:** an upgrade procedure for the Compose install ([#1843](https://github.com/Controlvar/controlvar/issues/1843)) ([3b9a550](https://github.com/Controlvar/controlvar/commit/3b9a550abae06dc1488f10d87516c4c6ff772bd2))
* **experiments:** the CUPED, sequential and results-journey examples set their analysis settings before start ([#1832](https://github.com/Controlvar/controlvar/issues/1832)) ([2d274b8](https://github.com/Controlvar/controlvar/commit/2d274b8605b1b4f4c2d493c72ac52b2cf78cd5bd))
* publish the product roadmap ([#1830](https://github.com/Controlvar/controlvar/issues/1830)) ([25a8b8c](https://github.com/Controlvar/controlvar/commit/25a8b8c2161f416e35a5ebaa93398e2ba230877d))
* **site:** link the Controlvar books from the site, the docs and the README ([#1864](https://github.com/Controlvar/controlvar/issues/1864)) ([3c13e68](https://github.com/Controlvar/controlvar/commit/3c13e68d81a04625cf4da6cb14faa2325270e0dd))

## [0.44.1](https://github.com/Controlvar/controlvar/compare/v0.44.0...v0.44.1) (2026-11-08)


### Bug Fixes

* **api:** a clone of a split URL experiment can start, and metadata with a NUL answers 422 ([#1788](https://github.com/Controlvar/controlvar/issues/1788)) ([6b4bee0](https://github.com/Controlvar/controlvar/commit/6b4bee0a6e873e65867e917f99141e8e2252fcc6))
* **api:** sample-size, user-id and permission-grant mistakes answer 4xx, not 500 ([#1790](https://github.com/Controlvar/controlvar/issues/1790)) ([89245dc](https://github.com/Controlvar/controlvar/commit/89245dcbb0eb117106d26dd79ef1a4684a30c9b6))
* **api:** the OpenAPI document no longer allows null for a flag's on_value and off_value ([#1791](https://github.com/Controlvar/controlvar/issues/1791)) ([145640f](https://github.com/Controlvar/controlvar/commit/145640fccaf3712ebc25f3308d0c1230227b52c6))
* **auth:** an http SSO URL is refused when a SAML configuration is saved ([#1792](https://github.com/Controlvar/controlvar/issues/1792)) ([e676e14](https://github.com/Controlvar/controlvar/commit/e676e147796c7bb43ebd453043a8a5f2384be17f))
* **dashboard:** a failed breakdown shows an error and a Try again button ([#1825](https://github.com/Controlvar/controlvar/issues/1825)) ([db08fa4](https://github.com/Controlvar/controlvar/commit/db08fa4e33b1dec0b5030ae3ced292cd916fbcdb))
* **dashboard:** a segment condition shows the segment's name ([#1785](https://github.com/Controlvar/controlvar/issues/1785)) ([11bdd0d](https://github.com/Controlvar/controlvar/commit/11bdd0df34fa2e291e807c5225c0ef74a8bdb6bd))
* **dashboard:** a session check cannot undo a sign-out, and an unreadable answer is an error ([#1822](https://github.com/Controlvar/controlvar/issues/1822)) ([ae5fb7f](https://github.com/Controlvar/controlvar/commit/ae5fb7ff183eb1a83764a41a0f416758c6ee01b1))
* **dashboard:** an emptied traffic share takes the number typed, and Review lists who can join ([#1780](https://github.com/Controlvar/controlvar/issues/1780)) ([9d9f3fa](https://github.com/Controlvar/controlvar/commit/9d9f3fa4db18817c2a1202369606e56efa028357))
* **dashboard:** archived flags read Archived; SRM caution on Ready to stop; split URL copy ([#1779](https://github.com/Controlvar/controlvar/issues/1779)) ([0c575a8](https://github.com/Controlvar/controlvar/commit/0c575a84466ffed8857ec0668c5ddaa777ae3d38))
* **dashboard:** the rule builder suggests the attribute names the docs document (device_type) ([#1777](https://github.com/Controlvar/controlvar/issues/1777)) ([66bea46](https://github.com/Controlvar/controlvar/commit/66bea46d895d15c4993b912f7e71bf3ef7739793))
* **dev:** make down stops the profile services ([#1786](https://github.com/Controlvar/controlvar/issues/1786)) ([1208a19](https://github.com/Controlvar/controlvar/commit/1208a19255df22621c5198cc4a2aa7f7697e8b55))
* **installer:** Ctrl-C always stops the certificate and stack waits, and uninstall claims only what it shows ([#1794](https://github.com/Controlvar/controlvar/issues/1794)) ([a06e7f8](https://github.com/Controlvar/controlvar/commit/a06e7f8776dadd7c726d9a078a61215f1513aa8b))
* **results:** a breakdown counts each user in one segment, so its rows add up to the totals ([#1793](https://github.com/Controlvar/controlvar/issues/1793)) ([f7f94ec](https://github.com/Controlvar/controlvar/commit/f7f94ecff99d02cc6b4552939840366f715ff9f5))


### Documentation

* **audit:** an experiment's variants and metrics are not yet named in an audit entry ([#1783](https://github.com/Controlvar/controlvar/issues/1783)) ([f1ae1ed](https://github.com/Controlvar/controlvar/commit/f1ae1ed75199081f7a86b9d3dad1dfdca0845352))
* **claims:** name each jest test by its exact title, and test the installer's release claim ([#1821](https://github.com/Controlvar/controlvar/issues/1821)) ([a2fb9ca](https://github.com/Controlvar/controlvar/commit/a2fb9cad43dec17820667ba1d27b69273d5d42ab))
* **security:** a browser key answers for any user id; use ids that do not identify a person ([#1784](https://github.com/Controlvar/controlvar/issues/1784)) ([5228876](https://github.com/Controlvar/controlvar/commit/5228876681caf68318df34b410a46a6ca47f1b54))

## [0.44.0](https://github.com/Controlvar/controlvar/compare/v0.43.2...v0.44.0) (2026-11-08)


### ⚠ BREAKING CHANGES

* **api:** the tracking routes answer 422 where they answered 200 for a body holding NaN, Infinity or a number too large for a double, and for an event value outside -1e12 to 1e12. One non-finite number anywhere in a /batch body refuses the whole request and stores none of its events; a value outside the range fails only its own entry.

### Features

* **sdk:** version 0.3.0 of the JavaScript and Python SDKs ([#1770](https://github.com/Controlvar/controlvar/issues/1770)) ([09d815e](https://github.com/Controlvar/controlvar/commit/09d815ea18273982d710fb444ba76f05a18bc5c6))


### Bug Fixes

* **api:** daily and segmented experiment results no longer hold up other requests ([#1768](https://github.com/Controlvar/controlvar/issues/1768)) ([93726b9](https://github.com/Controlvar/controlvar/commit/93726b909ec312c1f9c7edff28cc840962307106))
* **api:** dashboard use during sustained overload no longer stops the API for good ([#1816](https://github.com/Controlvar/controlvar/issues/1816)) ([fa64976](https://github.com/Controlvar/controlvar/commit/fa649762daa5eae9176ee656668c30e26279943f))
* **api:** deleting a flag removes its metrics and error logs set-wise ([#1750](https://github.com/Controlvar/controlvar/issues/1750)) ([cb10af3](https://github.com/Controlvar/controlvar/commit/cb10af3132d6887f08d4e1a91b583c696250c29c))
* **api:** GET /api/v1/experiments/{id}/results no longer holds up other requests ([#1763](https://github.com/Controlvar/controlvar/issues/1763)) ([0b0c96b](https://github.com/Controlvar/controlvar/commit/0b0c96b1f9d919d8ebe171dca9bd3f0ad762ed22))
* **api:** refuse NaN, Infinity and out-of-range event values in request bodies with 422 ([#1765](https://github.com/Controlvar/controlvar/issues/1765)) ([67c3f67](https://github.com/Controlvar/controlvar/commit/67c3f67a26baf6cab63704b8d33700aca4a060ee))
* **rc-evidence:** read build logs in two GETs, not through gh, and say why a read fails ([#1764](https://github.com/Controlvar/controlvar/issues/1764)) ([c545eb7](https://github.com/Controlvar/controlvar/commit/c545eb75ca868dba2cc0e8a0661b9c231bde850d))
* **scale:** count the request k6 sends at t=0, and allow fewer 499s than timeouts ([#1773](https://github.com/Controlvar/controlvar/issues/1773)) ([695e51c](https://github.com/Controlvar/controlvar/commit/695e51c74b2a3dc12cb8bf747f55c1648be9eedb))


### Documentation

* **audit:** the audit and rollback pages say what is recorded and where ([#1743](https://github.com/Controlvar/controlvar/issues/1743)) ([5761b52](https://github.com/Controlvar/controlvar/commit/5761b524648e68229844306ff14a53040350db98))
* **mcp:** connect a client with npx @controlvar/mcp-server@0.1.0 ([#1800](https://github.com/Controlvar/controlvar/issues/1800)) ([38f1b9e](https://github.com/Controlvar/controlvar/commit/38f1b9e08bc0b106956efdacf3b89e98dc19e756))
* **sdk:** send experiment exposures to Segment, GA4, Amplitude, Mixpanel or RudderStack ([#1799](https://github.com/Controlvar/controlvar/issues/1799)) ([aefb277](https://github.com/Controlvar/controlvar/commit/aefb277587247125af62577c107575d31791fdb7))
* **sdk:** the React, React Native, OpenFeature, MCP, Go, .NET and Java SDKs are published ([#1802](https://github.com/Controlvar/controlvar/issues/1802)) ([67b6786](https://github.com/Controlvar/controlvar/commit/67b67866e21eeb36704519262793e3b4336bb9f7))

## [0.43.2](https://github.com/Controlvar/controlvar/compare/v0.43.1...v0.43.2) (2026-11-05)


### Bug Fixes

* **api:** a failed audit write logs the error's type, as the other audit paths do ([#1745](https://github.com/Controlvar/controlvar/issues/1745)) ([806e17e](https://github.com/Controlvar/controlvar/commit/806e17efdc1a37e98aec6e0b2b75ff6361b65bfd))
* **api:** the API no longer pauses for about 30 seconds at a time under sustained overload ([#1766](https://github.com/Controlvar/controlvar/issues/1766)) ([38a792a](https://github.com/Controlvar/controlvar/commit/38a792a84fdbbbdb10990e03be14eb490153bd15))
* **api:** under sustained overload the API keeps answering ([#1767](https://github.com/Controlvar/controlvar/issues/1767)) ([b411bcf](https://github.com/Controlvar/controlvar/commit/b411bcf40a1d70798af2527cd59b616668ba1a19))
* **python-sdk:** track and get_variant refuse NaN and Infinity instead of sending them ([#1760](https://github.com/Controlvar/controlvar/issues/1760)) ([cb1e6c5](https://github.com/Controlvar/controlvar/commit/cb1e6c5ef1bf7593c6035956c9b95d0670d054b6))
* **react-native-sdk:** a deleted flag is answered as off, not from the stored answer ([#1749](https://github.com/Controlvar/controlvar/issues/1749)) ([6084edf](https://github.com/Controlvar/controlvar/commit/6084edf94e6d30e6b1b881c04bd6887d12aea972))


### Documentation

* **flags:** archived and deleted flags say what each evaluation answers ([#1752](https://github.com/Controlvar/controlvar/issues/1752)) ([66c607f](https://github.com/Controlvar/controlvar/commit/66c607f7e82db42fd1ca91ac577da931bd7c28d1))

## [0.43.1](https://github.com/Controlvar/controlvar/compare/v0.43.0...v0.43.1) (2026-11-05)


### Bug Fixes

* **api:** the SDK ruleset route keeps answering under sustained overload ([#1754](https://github.com/Controlvar/controlvar/issues/1754)) ([e132666](https://github.com/Controlvar/controlvar/commit/e1326660b56ee178d18604847a6f1fefce2db55f))

## [0.43.0](https://github.com/Controlvar/controlvar/compare/v0.42.0...v0.43.0) (2026-11-04)


### ⚠ BREAKING CHANGES

* **api:** GET /api/v1/scheduler/{name}/history answers 422 for a limit of 0, a negative limit or a limit above 1,000.

### Features

* **scale:** each step records the scheduler ticks that ended in the gap before it ([#1708](https://github.com/Controlvar/controlvar/issues/1708)) ([8e3f750](https://github.com/Controlvar/controlvar/commit/8e3f7502b831e51a3703254c3c92dca192ca7542))


### Bug Fixes

* **api:** bound the scheduler history limit to 1..1000 ([#1485](https://github.com/Controlvar/controlvar/issues/1485)) ([6e3075e](https://github.com/Controlvar/controlvar/commit/6e3075e2ec10fd493226021ac8a72839a4240958))
* **api:** the feature-flag list pages in a stable order (oldest first) ([#1732](https://github.com/Controlvar/controlvar/issues/1732)) ([dbafee7](https://github.com/Controlvar/controlvar/commit/dbafee71e62f919146da8c2450984c076d565325))
* **ci:** the junit skip check counts a test file skipped at collection ([#1707](https://github.com/Controlvar/controlvar/issues/1707)) ([c6d2583](https://github.com/Controlvar/controlvar/commit/c6d258302b5239d85e5610dfc297e16ae6325180))
* **dashboard:** the API keys dialog works with a keyboard and a screen reader ([#1733](https://github.com/Controlvar/controlvar/issues/1733)) ([02af45a](https://github.com/Controlvar/controlvar/commit/02af45a8d54fdd65bc5df60b4480b74c2f297790))
* **sdk:** local evaluation asks the server after it discards a ruleset instead of answering from the cache ([#1712](https://github.com/Controlvar/controlvar/issues/1712)) ([141b788](https://github.com/Controlvar/controlvar/commit/141b78813594806099c7c283644a043d74706d6b))
* **sdk:** the .NET SDK sends the attributes it is given when it evaluates a flag ([#1722](https://github.com/Controlvar/controlvar/issues/1722)) ([7b4e538](https://github.com/Controlvar/controlvar/commit/7b4e538c59103f5f4f174809b0eaef809dec834d))
* **sdk:** the Java SDK sends the user's attributes when it evaluates a flag ([#1723](https://github.com/Controlvar/controlvar/issues/1723)) ([6b517e7](https://github.com/Controlvar/controlvar/commit/6b517e7e6ba021b57d00e8bfc15440b377da5f23))
* **sdk:** the JS OpenFeature provider reports SPLIT, not CACHED, for a server answer after local evaluation defers ([#1717](https://github.com/Controlvar/controlvar/issues/1717)) ([abc003e](https://github.com/Controlvar/controlvar/commit/abc003e4eb06fd73ec0bed542ccc4e4d7d3d31a5))


### Documentation

* **api:** the stability table records [#1485](https://github.com/Controlvar/controlvar/issues/1485)'s scheduler history bounds ([#1610](https://github.com/Controlvar/controlvar/issues/1610)) ([0a4266c](https://github.com/Controlvar/controlvar/commit/0a4266c78ee5224658cdd4609a15292075bcbd4e))
* **deploy:** a teardown stopped by a listener still in use completes ([57cca60](https://github.com/Controlvar/controlvar/commit/57cca6030d5b9776add08f6c098ec7b423beb979))
* **deploy:** a teardown stopped by a listener still in use completes when run again ([#1734](https://github.com/Controlvar/controlvar/issues/1734)) ([57cca60](https://github.com/Controlvar/controlvar/commit/57cca6030d5b9776add08f6c098ec7b423beb979))
* **results:** a false winner is named more often on skewed revenue with a lopsided split ([#1740](https://github.com/Controlvar/controlvar/issues/1740)) ([f9ab953](https://github.com/Controlvar/controlvar/commit/f9ab953d77ad5f2862df793efa5d1bdfa82d8aa6))
* **results:** winsorization is stored but applied by no results view ([#1739](https://github.com/Controlvar/controlvar/issues/1739)) ([9eabe14](https://github.com/Controlvar/controlvar/commit/9eabe14c063502eb2e3bd262bd9bf6fbc2ccf4ec))

## [0.42.0](https://github.com/Controlvar/controlvar/compare/v0.41.0...v0.42.0) (2026-11-03)


### Features

* **dashboard:** your own API keys ([#1623](https://github.com/Controlvar/controlvar/issues/1623)) ([1e1de4f](https://github.com/Controlvar/controlvar/commit/1e1de4f4b8c8b26ab33439df34de130de92d4c01))
* **scale:** each step records which scheduler ticks ran during it ([#1705](https://github.com/Controlvar/controlvar/issues/1705)) ([dcce5d1](https://github.com/Controlvar/controlvar/commit/dcce5d195bbfb2260c9aef8b289dc1fd28a6d3ca))


### Bug Fixes

* **scheduler:** the safety check no longer pauses the API while it runs ([#1702](https://github.com/Controlvar/controlvar/issues/1702)) ([4de1334](https://github.com/Controlvar/controlvar/commit/4de1334bd3d4716d9ded1324d47da367c7826258))


### Documentation

* **events:** an /events event counts once its user is assigned to that variant ([#1699](https://github.com/Controlvar/controlvar/issues/1699)) ([333d129](https://github.com/Controlvar/controlvar/commit/333d1294130a2166cf9a98e790039c0d2eaa9d25))
* **kill-switch:** a client asks again only when its cache ends ([#1700](https://github.com/Controlvar/controlvar/issues/1700)) ([d2bad20](https://github.com/Controlvar/controlvar/commit/d2bad20722ac34e958c8dade06bcd206d9571819))

## [0.41.0](https://github.com/Controlvar/controlvar/compare/v0.40.0...v0.41.0) (2026-11-03)


### ⚠ BREAKING CHANGES

* **api:** Saving targeting rules now answers 422 for a native between whose bounds the engine cannot read (flags and experiments), and for a dashboard-shape time_window it cannot read or a dashboard-shape greater_than, greater_than_or_equal, less_than or less_than_or_equal value that is NaN or an integer too large for a float (flags, experiments, the wizard, segments and the segment preview); a geo number too large for a float answers 422 instead of 500. Stored rules answer as before and check_targeting_rules lists them.

### Features

* **dashboard:** offer the mcp:read scope when creating an API key ([#1622](https://github.com/Controlvar/controlvar/issues/1622)) ([e16eb6c](https://github.com/Controlvar/controlvar/commit/e16eb6cae180c69ec76aa87d4798c35c094c8cf6))


### Bug Fixes

* **api:** targeting rules refuse a between whose bounds cannot be read, a dashboard time window the engine cannot read, and a geo number or a dashboard number comparison too large for a float ([#1677](https://github.com/Controlvar/controlvar/issues/1677)) ([ce8d09c](https://github.com/Controlvar/controlvar/commit/ce8d09c52c87e76c57b6e6198b6ba3f06fb4b637))
* **api:** the MCP manifest lists the tools the MCP server offers ([#1676](https://github.com/Controlvar/controlvar/issues/1676)) ([912b148](https://github.com/Controlvar/controlvar/commit/912b1487a7326e476f8fe7763a274111766116f1))
* **api:** the metrics scheduler aggregates off the event loop, so the API keeps answering during its tick ([#1692](https://github.com/Controlvar/controlvar/issues/1692)) ([e019b03](https://github.com/Controlvar/controlvar/commit/e019b033e43229ff66363ac896a79246fbf84227))
* **api:** tracking answers 422, not 500, for an edge timestamp or over-deep metadata ([#1684](https://github.com/Controlvar/controlvar/issues/1684), [#1685](https://github.com/Controlvar/controlvar/issues/1685)) ([#1686](https://github.com/Controlvar/controlvar/issues/1686)) ([d67adb7](https://github.com/Controlvar/controlvar/commit/d67adb7c4df2a6d60625552a7ff177a85791721d))
* **experiments:** the new-experiment estimate plans with the experiment's correction ([#1665](https://github.com/Controlvar/controlvar/issues/1665)) ([e5d90ae](https://github.com/Controlvar/controlvar/commit/e5d90ae9840d406ba881aaf545bd7144e285c8f5))
* **scale:** a confirming step past saturation is recorded as failing after the API recovers, not an incomplete run ([#1691](https://github.com/Controlvar/controlvar/issues/1691)) ([084d7a3](https://github.com/Controlvar/controlvar/commit/084d7a3453bbd214031bfbbeba3fb77636dd4b17))

## [0.40.0](https://github.com/Controlvar/controlvar/compare/v0.39.0...v0.40.0) (2026-11-03)


### ⚠ BREAKING CHANGES

* **api:** a native-shape `time_window` without `start` or `end` that the engine can read (`days`, `start_time` and `end_time`, or `start_date` and `end_date`) is accepted on `POST /api/v1/feature-flags/`, `PUT /api/v1/feature-flags/{flag_id}`, `POST /api/v1/experiments/` and `PUT /api/v1/experiments/{experiment_id}`, where it answered 422 `not valid`; a native window the engine cannot read answers 422 with `unreadable time window; give days (0 to 6), start_time and end_time (HH:MM), or start_date and end_date (YYYY-MM-DD); a timezone must be a name such as Europe/Paris`. Stored native rules holding a window without `start` or `end` were ignored as a whole and are now evaluated, so their answers change on upgrade: a flag whose window can be read applies all of its stored rules where it served its global rollout, so a flag at 0% turns on for the users those rules select and a sibling rule that was ignored starts applying; a flag whose window cannot be read (`{}`, `{"days": [7]}`, `{"start": "09:00"}`) answers off with reason `error` for each user whose evaluation reaches it, where it served its global rollout, so a flag at 100% turns off for every user when the window is in the rule evaluated first; an experiment that made no new user eligible now enrols the new users its rules match (where its window cannot be read, a new user who reaches it is still not eligible); and `GET /api/v1/sdk/ruleset` serves such a flag for remote evaluation, where it served it for local evaluation with no rules, except that when the window is only in `default_rule` and the rules are otherwise local it serves the flag locally with its rules and its `default_rule`, which now applies to every user no rule matches (a user at rollout 0 whom no rule matches turns on). A flag that is `INACTIVE` or `ARCHIVED` answers off, reason `inactive`, before and after. Users already assigned keep their variant. Dashboard-shape rules and segments are not affected. To list the flags and experiments concerned, with each flag's status, run `python -m backend.scripts.check_targeting_rules --time-window-changes` from the new image, with the API's database settings, before it takes traffic.
* **api:** Targeting rules with a value the evaluator cannot read are refused with 422 on POST and PUT /api/v1/feature-flags, POST and PUT /api/v1/experiments, POST and PUT /api/v1/segments and POST /api/v1/segments/{segment_id}/preview, and the wizard's POST /api/v1/wizard/drafts/{draft_id}/submit reports the refusal in errors: a before or after value that cannot be read as a date or a Unix timestamp a date can hold, an array_length value that cannot be read as a whole number (or between without whole-number min and max), a geo_distance radius that is missing, below 0 or not a number, a percentage_bucket value that cannot be read as a number (experiments), a native gt, gte, lt or lte value that cannot be read as a number, and a dashboard-shape geo_within_radius value that carries a comparison (other than lte in the object, or any fifth item of the list or the text), which was dropped so the rule meant within the radius. Stored rules answer as before; run python -m backend.scripts.check_targeting_rules to list those a save would now refuse, since a request that sends them back unchanged is refused until they are corrected.
* **rbac:** in the full profile, custom roles and direct permission grants now take effect: a user may do what their built-in role allows plus what their custom roles and unexpired direct grants hold, in every permission check. They only add, and they hold only experiment and feature_flag create, read, update, delete and list, and audit_log read; `experiment (create)` also lets the holder read the global holdout and manage exclusion groups. Administration (users, custom roles and grants, other users' API keys, holdouts, exclusion-group status, safety settings) and the compliance audit events, reports and exports still depend on the built-in role or the superuser flag. Custom role assignments and direct grants made before this release do not take effect and are not listed: assign the role (`POST /api/v1/rbac/roles/assign`) or make the grant (`POST /api/v1/rbac/users/{user_id}/grant`) again for each one to keep. The migration `modules_0004_rbac_activation` logged those that existed when it ran; any made after it ran were not logged. Roles are assigned and grants made through the API; the dashboard's Roles page defines roles. `GET /api/v1/rbac/users/{user_id}/permissions` shows what the permission checks allow and lists only custom roles that take effect. An API key with the `sdk:ruleset` scope works while its owner can change feature flags, which a custom role or direct grant of `feature_flag (update)` now also gives; `POST /api/v1/tracking/assign/batch` also needs the key's owner to be able to change experiments, and otherwise answers 403 and assigns nobody. For the four built-in roles nothing changes. Downgrading the modules schema below `modules_0004_rbac_activation` after this release makes every assignment and grant inactive again. The core profile is unchanged. See docs/api/rbac.md.
* **rollouts:** PUT /api/v1/rollout-schedules/{schedule_id} answers 422 for a request that contains `stages` (a list, [] or null), where it answered 200 without applying the stages; add or change stages with POST /api/v1/rollout-schedules/{schedule_id}/stages and PUT /api/v1/rollout-schedules/stages/{stage_id}. `min_stage_duration` outside 0 to 8760 hours is refused with 422 on POST /api/v1/rollout-schedules/ and PUT /api/v1/rollout-schedules/{schedule_id}, where a negative value or one above 8760 was stored, and a value of 2147483648 or more answered 500. A PUT that makes the end date not after the start date now answers 422, where it answered 500. A rollout stage's `trigger_configuration.duration` must be a number of hours from 0 to 8760 on POST /api/v1/rollout-schedules/, POST /api/v1/rollout-schedules/{schedule_id}/stages and PUT /api/v1/rollout-schedules/stages/{stage_id}; a string, null, a boolean, NaN or a number outside the range answers 422, where a string, null or a number above 8760 was accepted and the stage never completed, a negative number or `false` was accepted and the stage completed at once, `true` was read as one hour, and NaN answered 500; a stage without `duration` keeps its 24-hour default. Schedules and stages already stored are read back unchanged. To list the schedules with a `min_stage_duration` outside the range, run `SELECT id, min_stage_duration FROM experimentation.rollout_schedules WHERE min_stage_duration < 0 OR min_stage_duration > 8760;` on the API's database (the scheduler treats a negative value as no minimum). To list the pending or in-progress time-based stages whose stored `duration` is not a number from 0 to 8760, run this in psql on the API's database: `SELECT s.id FROM experimentation.rollout_stages s WHERE s.trigger_type = 'TIME_BASED' AND s.status IN ('PENDING','IN_PROGRESS') AND s.trigger_configuration ? 'duration' AND CASE jsonb_typeof(s.trigger_configuration -> 'duration') WHEN 'number' THEN (s.trigger_configuration ->> 'duration')::numeric NOT BETWEEN 0 AND 8760 ELSE true END;` Correct each with PUT /api/v1/rollout-schedules/stages/{stage_id}.
* **api:** an event can carry an event_id, and one sent again with it is stored once ([#1543](https://github.com/Controlvar/controlvar/issues/1543)) (#1640)
* **rbac:** in the full profile, `POST /api/v1/rbac/roles`, `PUT /api/v1/rbac/roles/{role_name}` and `POST /api/v1/rbac/users/{user_id}/grant` refuse with 422 (`"type": "not_grantable"`) any permission other than `experiment` and `feature_flag` create, read, update, delete and list, and `audit_log` read, where every resource and action was accepted; nothing is written. No permission check reads the others. Roles and grants already stored read back unchanged; a `PUT` that sends such a role's permissions back answers 422 until the refused ones are removed, and `DELETE /api/v1/rbac/users/{user_id}/grant/{resource}` still deletes a grant of any resource.
* **split-url:** the split URL preview now answers the variant an assignment would give, and split URL experiments honour the global holdout.
* **rollouts:** A rollout stage that has completed or failed now refuses every change, and a stage in progress refuses a change to `target_percentage` or `stage_order`, with 409; before, both were accepted (`stage_order` on a stage in progress answered 400). A stage in progress still accepts a new trigger, start date, name and description. These also answer 409 now, where they were accepted: adding a stage, or changing a pending stage's target or order, so that a target decreases in `stage_order` or exceeds `max_percentage`; adding a stage, or moving a pending stage, at or before a stage that has started ([#1536](https://github.com/Controlvar/controlvar/issues/1536)); lowering `max_percentage` below a stage's target; activating or resuming a schedule while another schedule of the same flag is active; and advancing a pending stage while another stage is in progress or an earlier one has not completed. Create judges the targets in `stage_order` order, whatever the list order, and still answers 422. Stored schedules are not changed. To find those that break a rule, in the schema `POSTGRES_SCHEMA` names (experimentation by default), flags with more than one active schedule: `SELECT feature_flag_id, count(*) FROM experimentation.rollout_schedules WHERE status = 'ACTIVE' GROUP BY feature_flag_id HAVING count(*) > 1;` schedules with more than one stage in progress: `SELECT rollout_schedule_id, count(*) FROM experimentation.rollout_stages WHERE status = 'IN_PROGRESS' GROUP BY rollout_schedule_id HAVING count(*) > 1;` schedules whose targets go down in `stage_order`: `SELECT DISTINCT a.rollout_schedule_id FROM experimentation.rollout_stages a JOIN experimentation.rollout_stages b ON b.rollout_schedule_id = a.rollout_schedule_id AND a.stage_order < b.stage_order AND a.target_percentage > b.target_percentage;` Pause or cancel all but one active schedule per flag; a schedule whose offending stage has completed can only be cancelled and created again. Schedules with a pending stage at or before a started one, which the scheduler would start next and so move the flag backwards: `SELECT DISTINCT p.rollout_schedule_id FROM experimentation.rollout_stages p JOIN experimentation.rollout_stages s ON s.rollout_schedule_id = p.rollout_schedule_id AND p.status = 'PENDING' AND s.status IN ('IN_PROGRESS','COMPLETED','FAILED') AND p.stage_order <= s.stage_order;` Pause such a schedule and delete the stray stage; add it again after the started stages only if its target is at least as high as theirs (a lower target is refused, because the targets would then decrease); then resume.
* **api:** Targeting rules that use an operator, comparison, distance unit or time window their evaluator never matches are refused with 422 on create and update of flags, experiments and segments. Stored rules answer as before; run `python -m backend.scripts.check_targeting_rules` to list those a save would now refuse.
* **experiments:** PUT /api/v1/experiments/{experiment_id} answers 422 for `metrics: []`, where it removed every metric, and for two metrics with the same name, where it answered 500; POST /api/v1/experiments/ answers 422 for two metrics with the same name, where it answered 400 `Something went wrong while creating the experiment`, so a client that matches on that 400 must match 422 at ["body", "metrics"]. Names are compared exactly, so "Revenue" and "revenue" are still two metrics. `metrics` left out or null on a PUT still leaves the metrics unchanged. Experiments already left with no metrics are not changed and cannot be started; to list them, run `SELECT e.id FROM experimentation.experiments e WHERE NOT EXISTS (SELECT 1 FROM experimentation.metrics m WHERE m.experiment_id = e.id);` on the API's database.
* **self-hosting:** FORWARDED_ALLOW_IPS names the proxies whose X-Forwarded-For the API believes. The API now always believes 127.0.0.1, ::1 and the networks its container is directly attached to, and FORWARDED_ALLOW_IPS adds to those. Until this release the image believed 127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16 when FORWARDED_ALLOW_IPS was unset, and a value replaced that list; a value you already set is kept, and the container's networks are added to it. The API counts its rate limits per the address it resolves and writes that address on its access lines. Docker Compose: a TLS proxy on the same host that connects to 127.0.0.1, as the README sets up, needs nothing. A proxy on another machine needs FORWARDED_ALLOW_IPS=<its address> in .env, and a proxy in a container on a Docker network of its own needs that network's subnet, with this release's compose.yml, which now passes FORWARDED_ALLOW_IPS to the API (the previous one dropped it, so a value already in .env now takes effect). Helm: api.forwardedAllowIps now defaults to 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16, so an install that did not set it behaves as before. Upgrade the chart together with the image: under an earlier chart a newer image believes only the pod's own network. An empty value is now refused: upgrade with --reset-then-reuse-values, not --reuse-values, which can keep an earlier chart's empty value, and if your values set it to "", give it a network. The Kubernetes guide shows how to narrow it to your ingress controller's pod network. AWS (CDK): run cdk deploy for the Fargate stack from this release before deploying its image; the stack sets FORWARDED_ALLOW_IPS to the VPC's range, 10.0.0.0/16. Behind any other proxy, set FORWARDED_ALLOW_IPS to the proxy's addresses or network. It is a comma-separated list of IP addresses and networks. An entry that is neither, such as 10.0.0.5/16 or a host name, now stops the API at start-up with a line naming it, where it used to be accepted and match nothing. `*` is refused, and staging and production refuse 0.0.0.0/0 and ::/0. The API logs what it believes at start-up, on a line beginning "[entrypoint] trusted proxies". To check after upgrading, count the addresses on the API's access lines as docs/self-hosting/proxies.md shows: one private address on every line is a proxy the setting does not cover.
* **api:** a split URL experiment's URL variants must match its variants, and a configuration that can never split is refused ([#1560](https://github.com/Controlvar/controlvar/issues/1560))
* **results:** count, duration and custom metrics are analysed by their values ([#1509](https://github.com/Controlvar/controlvar/issues/1509))

### Features

* **api:** an event can carry an event_id, and one sent again with it is stored once ([#1543](https://github.com/Controlvar/controlvar/issues/1543)) ([#1640](https://github.com/Controlvar/controlvar/issues/1640)) ([95e624b](https://github.com/Controlvar/controlvar/commit/95e624be7c7ecc5d98ee6e513209698f9557ae39))
* **api:** read flags and experiments with an mcp:read API key ([#1619](https://github.com/Controlvar/controlvar/issues/1619)) ([98805f3](https://github.com/Controlvar/controlvar/commit/98805f3785c581e2f046477bd37375b7adce4116))
* **dashboard:** an interval on the change and the impact over the variant's users ([#1538](https://github.com/Controlvar/controlvar/issues/1538)) ([4049764](https://github.com/Controlvar/controlvar/commit/40497642ac3432a3a680f37f1b83e4f81c26193f))
* **dashboard:** set a flag's value type and its two values ([#1531](https://github.com/Controlvar/controlvar/issues/1531)) ([4a52647](https://github.com/Controlvar/controlvar/commit/4a5264702350333d595946252ff719b55257933e))
* **db:** feature flags store a value type and two values ([#1508](https://github.com/Controlvar/controlvar/issues/1508)) ([9be67b2](https://github.com/Controlvar/controlvar/commit/9be67b2359eae6e0d602a0beeb7146174c9edfe9))
* **db:** warehouse metric sources gain a lower-is-better column ([#1547](https://github.com/Controlvar/controlvar/issues/1547)) ([899070e](https://github.com/Controlvar/controlvar/commit/899070ea984013ada3f87abd61dff1e17a15d072))
* **dotnet-sdk:** OnExposure, called once per experiment exposure ([#1661](https://github.com/Controlvar/controlvar/issues/1661)) ([a2b8f93](https://github.com/Controlvar/controlvar/commit/a2b8f934a9e82af100a2b374c2a79a417bcf055b))
* **flags:** a flag can serve a string, number or JSON value ([#1514](https://github.com/Controlvar/controlvar/issues/1514)) ([9f3a591](https://github.com/Controlvar/controlvar/commit/9f3a59154acc413a7bda7105a16de3992dc1f50e))
* **go-sdk:** typed flag values on EvalResult ([#1530](https://github.com/Controlvar/controlvar/issues/1530)) ([d48e06c](https://github.com/Controlvar/controlvar/commit/d48e06c83d50626dfa25a3f59722fa9341e6c227))
* **go-sdk:** WithOnExposure, called once per experiment exposure ([#1636](https://github.com/Controlvar/controlvar/issues/1636)) ([f19ccc9](https://github.com/Controlvar/controlvar/commit/f19ccc950eb177a78301749744f5799b310dfaac))
* **java-sdk:** each event carries an event_id, so a re-sent request is stored once ([#1648](https://github.com/Controlvar/controlvar/issues/1648)) ([46e6a44](https://github.com/Controlvar/controlvar/commit/46e6a44a95d9d9a30c575c54ffab4228cc6a6de8))
* **java-sdk:** ExposureListener, called once per experiment exposure ([#1638](https://github.com/Controlvar/controlvar/issues/1638)) ([1ec1c08](https://github.com/Controlvar/controlvar/commit/1ec1c08dcc8e6cb5020279ebe1ba698a6e1d9844))
* **js-sdk:** onExposure, called once per experiment exposure, from the next published version ([#1554](https://github.com/Controlvar/controlvar/issues/1554)) ([a2d551e](https://github.com/Controlvar/controlvar/commit/a2d551ef463924c322554475635e0763a56fba7f))
* **js-sdk:** track() takes an eventId, so an event sent again is stored once ([#1655](https://github.com/Controlvar/controlvar/issues/1655)) ([26d9a3d](https://github.com/Controlvar/controlvar/commit/26d9a3da5c25329712808af0cd36d662bc6ac6fb))
* **js-sdk:** typed flag values, local evaluation included, from the next published version ([#1539](https://github.com/Controlvar/controlvar/issues/1539)) ([7cb8e77](https://github.com/Controlvar/controlvar/commit/7cb8e77ec2bc97a76fa04d19c2fdf6fe66e74c6e))
* **openfeature-python:** typed resolution and attributes ([#1550](https://github.com/Controlvar/controlvar/issues/1550)) ([c4967ad](https://github.com/Controlvar/controlvar/commit/c4967ad19eba6fc0da66f949f4fe3582443d92fd))
* **openfeature:** the JS provider resolves string, number and object values and sends attributes ([#1549](https://github.com/Controlvar/controlvar/issues/1549)) ([3a94006](https://github.com/Controlvar/controlvar/commit/3a940064e9272700998c142fc77aa51769ad5360))
* **python-sdk:** on_exposure, called once per experiment exposure, from the next published version ([#1635](https://github.com/Controlvar/controlvar/issues/1635)) ([044be91](https://github.com/Controlvar/controlvar/commit/044be91105ad4fc007d8cc3785376c7505edd016))
* **python-sdk:** track() takes an event_id, so an event sent again is stored once ([#1656](https://github.com/Controlvar/controlvar/issues/1656)) ([2f7d7f0](https://github.com/Controlvar/controlvar/commit/2f7d7f075f5a5f2ef6cd0908ea297f56fa21e839))
* **python-sdk:** typed flag values, local evaluation included, from the next published version ([#1541](https://github.com/Controlvar/controlvar/issues/1541)) ([ce0a24b](https://github.com/Controlvar/controlvar/commit/ce0a24bdaa6c644adc6be19ab8288f79cbc0b3ee))
* **rbac:** custom roles and direct permission grants take effect ([#1654](https://github.com/Controlvar/controlvar/issues/1654)) ([3a6eb77](https://github.com/Controlvar/controlvar/commit/3a6eb77533e95051160fa1ae168020a89ea0ba69))
* **rbac:** migration modules_0004_rbac_activation adds an activation-time column to custom role assignments and direct grants ([#1606](https://github.com/Controlvar/controlvar/issues/1606)) ([20bc1a5](https://github.com/Controlvar/controlvar/commit/20bc1a54d2c7b82b8988ddeb38d9ba9c4a9d0aca))
* **rbac:** the audit log records custom role and grant changes, and permissions no check reads are refused ([#1601](https://github.com/Controlvar/controlvar/issues/1601)) ([667f496](https://github.com/Controlvar/controlvar/commit/667f496ebf9a00b8379f75182cc1d987932ac40a))
* **react-native-sdk:** onExposure, called once per experiment exposure ([#1650](https://github.com/Controlvar/controlvar/issues/1650)) ([8ffa172](https://github.com/Controlvar/controlvar/commit/8ffa172b983f2cc63e1178653374911b403e3069))
* **react-sdk:** bootstrap, so a server-rendered page starts with the server's answers and does not flicker ([#1518](https://github.com/Controlvar/controlvar/issues/1518)) ([7c035e9](https://github.com/Controlvar/controlvar/commit/7c035e97f1525973b2af998a9d2cff6b81812769))
* **react-sdk:** onExposure, called once per experiment exposure and never during a server render ([#1642](https://github.com/Controlvar/controlvar/issues/1642)) ([73cb30c](https://github.com/Controlvar/controlvar/commit/73cb30cdde3f984fc75e4817fecf022adf554b3c))
* **results:** an interval on the lift for conversion and mean metrics, and the incremental impact ([#1517](https://github.com/Controlvar/controlvar/issues/1517)) ([ec7b3b8](https://github.com/Controlvar/controlvar/commit/ec7b3b8a8574b8aca08e653d5ddc0bb3f7345f54))
* **results:** count, duration and custom metrics are analysed by their values ([#1509](https://github.com/Controlvar/controlvar/issues/1509)) ([a0c1aa1](https://github.com/Controlvar/controlvar/commit/a0c1aa1d0be0576cecb4bbcd85dd23afc5b19632))
* **sdk:** the Controlvar MCP server, read-only over stdio (not yet published) ([#1628](https://github.com/Controlvar/controlvar/issues/1628)) ([c350912](https://github.com/Controlvar/controlvar/commit/c3509122a32a983e22b1a94c372b85f815ad6799))
* **sdk:** the ruleset carries flag values for local evaluation (beta) ([#1524](https://github.com/Controlvar/controlvar/issues/1524)) ([cfd3942](https://github.com/Controlvar/controlvar/commit/cfd39420efd1d64ca8da86ac6c1b807c76ae5542))
* **site:** the homepage names the AWS installer beta and how a revenue metric is analysed ([#1481](https://github.com/Controlvar/controlvar/issues/1481)) ([6e1a71f](https://github.com/Controlvar/controlvar/commit/6e1a71fa2bf021181509a5f0333bab4f273d8778))
* **site:** the homepage shows the product, with screenshots, how it works and a video grid ([#1486](https://github.com/Controlvar/controlvar/issues/1486)) ([ad96a80](https://github.com/Controlvar/controlvar/commit/ad96a8011bf14b80294c5e74b596677d352fad29))
* **split-url:** an opt-in CloudFront edge router, deployed as its own CDK app, sends visitors to their split URL variant ([#1633](https://github.com/Controlvar/controlvar/issues/1633)) ([14747dd](https://github.com/Controlvar/controlvar/commit/14747dd051e3535b782115b86f04899f879690b3))
* **split-url:** your server or edge asks where to send each split URL visitor, and their conversions count for that variant ([#1615](https://github.com/Controlvar/controlvar/issues/1615)) ([7609eb6](https://github.com/Controlvar/controlvar/commit/7609eb6b36fa3a82dd682d30632e4aae645ec79c))


### Bug Fixes

* **api:** a native time window saves without start and end, and check_targeting_rules lists the stored rules whose answer changes ([#1670](https://github.com/Controlvar/controlvar/issues/1670)) ([62d8dd8](https://github.com/Controlvar/controlvar/commit/62d8dd869b85162711d023b5c8cbf017777d872e))
* **api:** a split URL experiment's URL variants must match its variants, and a configuration that can never split is refused ([#1560](https://github.com/Controlvar/controlvar/issues/1560)) ([ab50675](https://github.com/Controlvar/controlvar/commit/ab50675f623bce3077e4b0a3256a920e5ece937c))
* **api:** list status filters accept any case and answer 422 for an unknown value ([#955](https://github.com/Controlvar/controlvar/issues/955)) ([#1574](https://github.com/Controlvar/controlvar/issues/1574)) ([0e91b16](https://github.com/Controlvar/controlvar/commit/0e91b167be865cb66b270306fd5aeeb642efdc62))
* **api:** targeting rules refuse a value the evaluator cannot read and a dashboard geo comparison it ignores ([#1671](https://github.com/Controlvar/controlvar/issues/1671)) ([8176d3a](https://github.com/Controlvar/controlvar/commit/8176d3a1b01002dbf9711636afad6657c13fd0df))
* **api:** targeting rules refuse an operator, comparison, distance unit or time window their evaluator never matches ([#1204](https://github.com/Controlvar/controlvar/issues/1204)) ([#1595](https://github.com/Controlvar/controlvar/issues/1595)) ([a7e44f1](https://github.com/Controlvar/controlvar/commit/a7e44f1797324adfc95cedff8598ff9081e754d3))
* **api:** the "Rate limit exceeded" warning keeps client_ip, path and limit in JSON logs ([#1576](https://github.com/Controlvar/controlvar/issues/1576)) ([9e0c2f1](https://github.com/Controlvar/controlvar/commit/9e0c2f196a4d3024858f6a93df70b3c8ff519d11))
* **api:** the error log and metric routes return stored rows instead of 500 ([#1627](https://github.com/Controlvar/controlvar/issues/1627)) ([b42e591](https://github.com/Controlvar/controlvar/commit/b42e5910015f19d0806cea04aa7ea040841dbc0f))
* **api:** the error log refuses a date it cannot use with 422 instead of 500 ([#1624](https://github.com/Controlvar/controlvar/issues/1624)) ([07067bd](https://github.com/Controlvar/controlvar/commit/07067bd3eccb55f55302ea228c879c9c0b688a42))
* **api:** the metrics summary refuses a date it cannot use with 422 instead of 500 ([#1572](https://github.com/Controlvar/controlvar/issues/1572)) ([0547975](https://github.com/Controlvar/controlvar/commit/0547975e1739c55a7b0a463f956dd82b64653816))
* **api:** the SDK ruleset schema gives value_type as an open string ([#1557](https://github.com/Controlvar/controlvar/issues/1557)) ([53994d2](https://github.com/Controlvar/controlvar/commit/53994d29c2819515332aed01247cbdfbe6973742))
* **api:** the segment list pages in a stable order ([#272](https://github.com/Controlvar/controlvar/issues/272)) ([#1591](https://github.com/Controlvar/controlvar/issues/1591)) ([51df19a](https://github.com/Controlvar/controlvar/commit/51df19a1539f16df4bbd5a22515ebcb98dc0d3b6))
* **api:** write the context query parameter to logs as [redacted] ([#1555](https://github.com/Controlvar/controlvar/issues/1555)) ([d8e5925](https://github.com/Controlvar/controlvar/commit/d8e5925ddda5b505a7f5e02b86d9aea85127ce1a))
* **audit:** redact sensitive fields inside nested arrays ([#1488](https://github.com/Controlvar/controlvar/issues/1488)) ([f0174e1](https://github.com/Controlvar/controlvar/commit/f0174e16e63d9d8440400cc0e373489f761abd09))
* **bandits:** a lower-is-better primary metric moves traffic to the arm with fewer conversions ([#1504](https://github.com/Controlvar/controlvar/issues/1504)) ([70a93c4](https://github.com/Controlvar/controlvar/commit/70a93c44bd0c93682c169a014b9fd9855ae35c82))
* **compose:** both compose files pass WAREHOUSE_CREDENTIALS_KEYS and the LLM provider keys, empty by default ([#1253](https://github.com/Controlvar/controlvar/issues/1253), [#256](https://github.com/Controlvar/controlvar/issues/256)) ([#1573](https://github.com/Controlvar/controlvar/issues/1573)) ([6749349](https://github.com/Controlvar/controlvar/commit/6749349b6e043ebdc43e2682190bed9ed50e10f6))
* **dashboard:** a refused rollout change says what changed, and a stage target above the schedule's maximum is caught before saving (Refs [#1460](https://github.com/Controlvar/controlvar/issues/1460)) ([#1581](https://github.com/Controlvar/controlvar/issues/1581)) ([078eb63](https://github.com/Controlvar/controlvar/commit/078eb63b6c18be9b428ccae37af4a306a87db489))
* **dashboard:** logging out signs out at once, and the next sign-in starts fresh ([#1006](https://github.com/Controlvar/controlvar/issues/1006)) ([#1577](https://github.com/Controlvar/controlvar/issues/1577)) ([9218a71](https://github.com/Controlvar/controlvar/commit/9218a71d0f23d4c98b3cc2b67f037e3e8990c969))
* **dashboard:** requests give up after 30 seconds, and a write that timed out says it may have been saved ([#1040](https://github.com/Controlvar/controlvar/issues/1040)) ([#1592](https://github.com/Controlvar/controlvar/issues/1592)) ([57d7045](https://github.com/Controlvar/controlvar/commit/57d70458ace8735f2f19183af7f5b19987b3365c))
* **dashboard:** tables scroll instead of clipping on a phone, and the checklist's SDK link is underlined ([#1532](https://github.com/Controlvar/controlvar/issues/1532), [#1533](https://github.com/Controlvar/controlvar/issues/1533)) ([#1589](https://github.com/Controlvar/controlvar/issues/1589)) ([194c085](https://github.com/Controlvar/controlvar/commit/194c085af9cf4a8ded7830ddf66f501d74f7ff99))
* **dashboard:** the experiment form flags a version left at 0% of traffic ([#1424](https://github.com/Controlvar/controlvar/issues/1424)) ([#1584](https://github.com/Controlvar/controlvar/issues/1584)) ([42d5622](https://github.com/Controlvar/controlvar/commit/42d56228350585de4c8031924f0b52c389cbc31b))
* **dashboard:** the Roles page saves a custom role, and the Users page opens a user's recorded permissions ([#1634](https://github.com/Controlvar/controlvar/issues/1634)) ([cd350f4](https://github.com/Controlvar/controlvar/commit/cd350f43604c7dc31170fded99f9ff245d691c2b))
* **deploy:** refuse an API task definition without a usable FORWARDED_ALLOW_IPS ([#1585](https://github.com/Controlvar/controlvar/issues/1585)) ([3529dc6](https://github.com/Controlvar/controlvar/commit/3529dc60c8e112c050c5c325b77692326efded9f))
* **experiments:** duplicate metric names and an empty metric list answer 422 on create and update ([#1461](https://github.com/Controlvar/controlvar/issues/1461)) ([#1575](https://github.com/Controlvar/controlvar/issues/1575)) ([588aacc](https://github.com/Controlvar/controlvar/commit/588aacc6036a3b241b889246ab2e619cdbb3f73c))
* **experiments:** variants keep their order when one request inserts several ([#1503](https://github.com/Controlvar/controlvar/issues/1503)) ([5350a03](https://github.com/Controlvar/controlvar/commit/5350a03efd8025ccad3b5153b340cc4f11128752))
* **frontend:** describe Multivariate card as A/B/n versions instead of combinations ([#1490](https://github.com/Controlvar/controlvar/issues/1490)) ([36583c8](https://github.com/Controlvar/controlvar/commit/36583c864035ea01c7a9157d864e7a25307ffef1))
* **frontend:** include src/types in Tailwind content globs for Analyst role chip ([#1491](https://github.com/Controlvar/controlvar/issues/1491)) ([12b1848](https://github.com/Controlvar/controlvar/commit/12b184863df50d2ab5094cd8da74de5a93796072))
* **frontend:** name only confidence level and correction in analysis lock subline ([#1489](https://github.com/Controlvar/controlvar/issues/1489)) ([5884896](https://github.com/Controlvar/controlvar/commit/5884896dc9cdf2df7e73de55487c922b91475c29))
* **frontend:** resolve low-contrast text and prohibited ARIA attribute on feature flag page ([#1492](https://github.com/Controlvar/controlvar/issues/1492)) ([10c3e81](https://github.com/Controlvar/controlvar/commit/10c3e81833603c4de7e87ea9c674477020800a86))
* **go-sdk:** EvaluateFlag sends the user's attributes as context ([#1546](https://github.com/Controlvar/controlvar/issues/1546)) ([4e06e59](https://github.com/Controlvar/controlvar/commit/4e06e59d61431bbb4e71d0da131c7ecd46608eef))
* **installer:** an interrupt during the deploy step is always reported as an interruption ([#1563](https://github.com/Controlvar/controlvar/issues/1563)) ([78c4207](https://github.com/Controlvar/controlvar/commit/78c420793c7fc47ab9461e329b3855a98d0afd55))
* **mcp:** configuration errors never echo a value shaped like a key, and the consumer check reports a child that exits early ([#1660](https://github.com/Controlvar/controlvar/issues/1660)) ([6201c16](https://github.com/Controlvar/controlvar/commit/6201c160045def665855563db7569dc3f086b973))
* **metrics:** label requests by route, not by the path a client sent ([#1611](https://github.com/Controlvar/controlvar/issues/1611)) ([385516c](https://github.com/Controlvar/controlvar/commit/385516c7eef21cb716a015395ea8e1f355d912d7))
* **power:** plan a mean or ratio metric from its real mean, not one below 1 ([#1664](https://github.com/Controlvar/controlvar/issues/1664)) ([52473ab](https://github.com/Controlvar/controlvar/commit/52473ab70aba7a373a99011720c697cd9b4baa57))
* **react-native-sdk:** flag evaluation sends the user's attributes, so targeting rules match as in the JavaScript SDK ([#1629](https://github.com/Controlvar/controlvar/issues/1629)) ([9c60089](https://github.com/Controlvar/controlvar/commit/9c600891d12099b5a933f5c8dd6d95ea46d328e4))
* **react-sdk:** the ssr entry the docs name exists, so a server component can import ServerClient ([#1637](https://github.com/Controlvar/controlvar/issues/1637)) ([e326b75](https://github.com/Controlvar/controlvar/commit/e326b75ebdcd7016d7b352cc8d4d7c8f642bc14a))
* **rollouts:** a stage date sent with Z or an offset is stored in UTC, whatever the database session's time zone ([#1462](https://github.com/Controlvar/controlvar/issues/1462)) ([#1583](https://github.com/Controlvar/controlvar/issues/1583)) ([dbb2c60](https://github.com/Controlvar/controlvar/commit/dbb2c60c203c8952beb58f85d5255ed070471a7d))
* **rollouts:** a stage's clock starts when the stage starts, and editing it no longer restarts it ([#1528](https://github.com/Controlvar/controlvar/issues/1528)) ([#1632](https://github.com/Controlvar/controlvar/issues/1632)) ([e7235df](https://github.com/Controlvar/controlvar/commit/e7235df8dabfca0ece6b9f4d4d850255d9134edd))
* **rollouts:** one active schedule per flag, stage targets checked on every change, stages start in order, and a started stage keeps its target and order ([#1460](https://github.com/Controlvar/controlvar/issues/1460)) ([#1604](https://github.com/Controlvar/controlvar/issues/1604)) ([ac8c015](https://github.com/Controlvar/controlvar/commit/ac8c0159121fc602b9064cf606b32bf45403de2c))
* **rollouts:** schedule writes refuse an end not after its start, stages on update, and a min_stage_duration or stage duration that is not 0-8760 hours ([#962](https://github.com/Controlvar/controlvar/issues/962), [#1086](https://github.com/Controlvar/controlvar/issues/1086), [#1529](https://github.com/Controlvar/controlvar/issues/1529), [#1534](https://github.com/Controlvar/controlvar/issues/1534), [#1535](https://github.com/Controlvar/controlvar/issues/1535)) ([#1626](https://github.com/Controlvar/controlvar/issues/1626)) ([615c275](https://github.com/Controlvar/controlvar/commit/615c27516b782f799e36af2ffe9835e45a56550c))
* **scale:** a step that drops iterations measures the requests sent in its window ([#1668](https://github.com/Controlvar/controlvar/issues/1668)) ([7d80e1a](https://github.com/Controlvar/controlvar/commit/7d80e1a7ea7cacb9ce84f441326068cdc49c95cf))
* **sdk:** keep the keyless track() record as long as the cache lifetime ([#1501](https://github.com/Controlvar/controlvar/issues/1501)) ([a5090dd](https://github.com/Controlvar/controlvar/commit/a5090dd52eea24a2b37e6542c364e41d724e6d6a))
* **sdk:** request error messages name the path without its query string ([#1556](https://github.com/Controlvar/controlvar/issues/1556)) ([61fabf4](https://github.com/Controlvar/controlvar/commit/61fabf48d48ca7342c48a0a069b54e74af60a70d))
* **self-hosting:** trust X-Forwarded-For from the API's own network and FORWARDED_ALLOW_IPS, not all private ranges ([#1580](https://github.com/Controlvar/controlvar/issues/1580)) ([9df7c98](https://github.com/Controlvar/controlvar/commit/9df7c98f1c2a934eb010f77de597ed8581f9cf65))
* **site:** check the public site in a browser, and let a keyboard reach the code block ([#1480](https://github.com/Controlvar/controlvar/issues/1480)) ([f944ede](https://github.com/Controlvar/controlvar/commit/f944edebb54b86f0ba1c6998efa612d6f9cc9a0f))
* **split-url:** the preview body decides on the role alone ([#1548](https://github.com/Controlvar/controlvar/issues/1548)) ([ed8425f](https://github.com/Controlvar/controlvar/commit/ed8425fc289f8fc19ed94227d6cd50d46163ba60))
* **warehouse:** a metric source can be marked lower is better, and its analyses' winner follows it ([#1559](https://github.com/Controlvar/controlvar/issues/1559)) ([1cbe286](https://github.com/Controlvar/controlvar/commit/1cbe2862657b923c9d691ea261246e49aa2c8d58))


### Documentation

* **api:** SDK rate limits are counted per path ([#1569](https://github.com/Controlvar/controlvar/issues/1569)) ([fda804f](https://github.com/Controlvar/controlvar/commit/fda804f4a453a67106db1932ed4ec76285057e93))
* **auth:** the SSO sign-in errors list sso_timed_out, and a caller's abort is pinned through the body read (Refs [#1040](https://github.com/Controlvar/controlvar/issues/1040)) ([#1600](https://github.com/Controlvar/controlvar/issues/1600)) ([e5a77ca](https://github.com/Controlvar/controlvar/commit/e5a77ca4c0c2deee124b2ca1901b3b40fe6e0fd2))
* **claude:** the release pull request's checks wait for approval; it still merges with --admin after the diff check ([#1567](https://github.com/Controlvar/controlvar/issues/1567)) ([0e3ffab](https://github.com/Controlvar/controlvar/commit/0e3ffab7cb9589ad9585443cb7e6fc0a54801595))
* contributors learn why their checks wait for approval, and the template asks for a reason instead of a label ([#1566](https://github.com/Controlvar/controlvar/issues/1566)) ([be00778](https://github.com/Controlvar/controlvar/commit/be007789f6bbac51fcf13b86bea37acd4c870f5d))
* **guides:** how events count ([#1553](https://github.com/Controlvar/controlvar/issues/1553)) ([6163729](https://github.com/Controlvar/controlvar/commit/61637296e42ecc6e40772bf4939bd69c80382e0f))
* how long turning a flag off takes to reach each client, each number tied to its SDK's default ([#1519](https://github.com/Controlvar/controlvar/issues/1519)) ([#1593](https://github.com/Controlvar/controlvar/issues/1593)) ([a524dd5](https://github.com/Controlvar/controlvar/commit/a524dd592ec88e0ef3cb7205758261ee565bcc0e))
* **readme:** link the website and docs, show the dashboard, start from the published images ([#1495](https://github.com/Controlvar/controlvar/issues/1495)) ([bfa9a5c](https://github.com/Controlvar/controlvar/commit/bfa9a5cdd4d4d5e9ad32b2b857223d289e5dbbce))
* **safety:** say what the error rate divides by ([#1568](https://github.com/Controlvar/controlvar/issues/1568)) ([d2c787c](https://github.com/Controlvar/controlvar/commit/d2c787c14a5afa7ad171ee1a9d128f0a6a8de8d6))
* **self-hosting:** back up and restore the Compose stack ([#1505](https://github.com/Controlvar/controlvar/issues/1505)) ([6e7837b](https://github.com/Controlvar/controlvar/commit/6e7837b07910ef9a4ec320967f5ee366380b0331))


### Build System

* **dotnet-sdk:** the .NET SDK is 0.1.0, targets net8.0 and netstandard2.1, and sdk-release can push it to NuGet ([#1522](https://github.com/Controlvar/controlvar/issues/1522)) ([cb0bb2d](https://github.com/Controlvar/controlvar/commit/cb0bb2dca7e5d8659fec34bbe519b9a3c2ca1a4d))
* **java-sdk:** the Java SDK is 0.1.0, and sdk-release can upload it to Maven Central for validation ([#1516](https://github.com/Controlvar/controlvar/issues/1516)) ([f742ff5](https://github.com/Controlvar/controlvar/commit/f742ff5888e7a1f04a0307678587462bc513737c))
* **react-native-sdk:** the React Native package is ready for a first release at 0.1.0 ([#1639](https://github.com/Controlvar/controlvar/issues/1639)) ([21045e7](https://github.com/Controlvar/controlvar/commit/21045e7173cfbc9b00ce34244f1f6b249820c39e))
* **sdk:** the React and OpenFeature packages are ready for a first release at 0.1.0 ([#1631](https://github.com/Controlvar/controlvar/issues/1631)) ([369685b](https://github.com/Controlvar/controlvar/commit/369685be77adb4592d9904f8a17de332c94e2d15))

## [0.39.0](https://github.com/Controlvar/controlvar/compare/v0.38.0...v0.39.0) (2026-10-30)


### Features

* **dashboard:** create and run a feature flag's rollout schedule ([#1465](https://github.com/Controlvar/controlvar/issues/1465)) ([ab3c128](https://github.com/Controlvar/controlvar/commit/ab3c128a2c33a92d7d1cb6c80c69d2c63a8187f3))
* **dashboard:** create, activate and end the global holdout, and read its results (beta) ([#1475](https://github.com/Controlvar/controlvar/issues/1475)) ([ba7dbf7](https://github.com/Controlvar/controlvar/commit/ba7dbf7fa7021e727a5224de5c9405c14b402454))
* **dashboard:** edit a draft experiment's variants and metrics ([#1468](https://github.com/Controlvar/controlvar/issues/1468)) ([7140c71](https://github.com/Controlvar/controlvar/commit/7140c71e58c125c6246a7be3841a79105490f2ab))
* **dashboard:** guided setup turns on sequential testing (beta) ([#1463](https://github.com/Controlvar/controlvar/issues/1463)) ([b3fc517](https://github.com/Controlvar/controlvar/commit/b3fc5172ca87e3489102560e4b12de65058fc0d3))
* **dashboard:** manage exclusion groups, and add an experiment to one ([#1473](https://github.com/Controlvar/controlvar/issues/1473)) ([9f21fa8](https://github.com/Controlvar/controlvar/commit/9f21fa85b38734363015e7af3a5c962765bf207a))
* **dashboard:** schedule a draft experiment's start and end dates ([#1471](https://github.com/Controlvar/controlvar/issues/1471)) ([2d19351](https://github.com/Controlvar/controlvar/commit/2d19351aa2189019be4b84e8787e3d771c3b3f22))


### Bug Fixes

* **api:** a duplicate exclusion group or holdout name answers 409 ([#1467](https://github.com/Controlvar/controlvar/issues/1467)) ([4bb6bcd](https://github.com/Controlvar/controlvar/commit/4bb6bcde6c57498af4071fdccb8946f43ecbb99d))
* **api:** the experiment page shows a group change or a scheduled start at once when caching is on ([#1474](https://github.com/Controlvar/controlvar/issues/1474)) ([55b2909](https://github.com/Controlvar/controlvar/commit/55b290982a3d8e15edcecab9c2b931713330afc0))
* **dashboard:** no light-grey text on the experiment form and page ([#1477](https://github.com/Controlvar/controlvar/issues/1477)) ([f50190f](https://github.com/Controlvar/controlvar/commit/f50190f8e044f796a8180d4880ea2cc73a590e0a))
* **dashboard:** the experiment page says "Starts" for a start still ahead, and shows whether sequential testing is on ([#1450](https://github.com/Controlvar/controlvar/issues/1450)) ([c27a304](https://github.com/Controlvar/controlvar/commit/c27a304612799c316b955c6352b3c74d0d405d5e))
* **dashboard:** the experiment page shows its exclusion group and the global holdout, read-only ([#1452](https://github.com/Controlvar/controlvar/issues/1452)) ([982041c](https://github.com/Controlvar/controlvar/commit/982041c2e9681f5983260b3a3a61c6391bf45fb3))
* **deps:** joserfc 1.7.6, for GHSA-9pg5-8c7x-5hfx ([#1476](https://github.com/Controlvar/controlvar/issues/1476)) ([314bd3e](https://github.com/Controlvar/controlvar/commit/314bd3e75f068ac3ef727ec0fcb6a6a812174ca9))
* **scheduler:** a scheduled draft that cannot start stays a draft ([#1464](https://github.com/Controlvar/controlvar/issues/1464)) ([522fdc9](https://github.com/Controlvar/controlvar/commit/522fdc9916a6f9f81dca263b9a4a469e052dba40))
* **site:** one header on every page, with a phone menu ([#1472](https://github.com/Controlvar/controlvar/issues/1472)) ([fd26ece](https://github.com/Controlvar/controlvar/commit/fd26ece15a67f9c4eed5ca44489a88c5bb121e4a))
* **site:** shared links show a preview card (Open Graph and Twitter tags, /og.png) ([#1470](https://github.com/Controlvar/controlvar/issues/1470)) ([d18d32f](https://github.com/Controlvar/controlvar/commit/d18d32f7d1635c1ed67e52bc0401e5b1e241d928))

## [0.38.0](https://github.com/Controlvar/controlvar/compare/v0.37.0...v0.38.0) (2026-10-29)


### Features

* **dashboard:** a revenue metric reads as revenue per user, with its difference and interval ([#1406](https://github.com/Controlvar/controlvar/issues/1406)) ([4421a06](https://github.com/Controlvar/controlvar/commit/4421a0627a988a40fbbc46dff25891e02ee116ea))
* **results:** a revenue metric is analysed as its mean per assigned user ([#1400](https://github.com/Controlvar/controlvar/issues/1400)) ([7024eeb](https://github.com/Controlvar/controlvar/commit/7024eeb8a7ef969516b6e42c195e7c2564956066))
* **sdk:** the JavaScript and Python SDKs report errors to safety monitoring ([#1364](https://github.com/Controlvar/controlvar/issues/1364)) ([6f827f9](https://github.com/Controlvar/controlvar/commit/6f827f98582779fb902320062901be5b948e8b83))
* **sdk:** version 0.2.0 of the JavaScript and Python SDKs ([#1421](https://github.com/Controlvar/controlvar/issues/1421)) ([fc5c6b2](https://github.com/Controlvar/controlvar/commit/fc5c6b2c3b07c454cf0983a3391e83619aa5e733))


### Bug Fixes

* **ci:** the docs journeys raise one alarm issue when the report cannot decide ([#1395](https://github.com/Controlvar/controlvar/issues/1395)) ([fd78a90](https://github.com/Controlvar/controlvar/commit/fd78a90d531d5d399b79610f49acbde6678d6a25))
* **ci:** the docs-journeys report retries every read and names what fails ([#1382](https://github.com/Controlvar/controlvar/issues/1382)) ([5b42f12](https://github.com/Controlvar/controlvar/commit/5b42f128a2afd835f7fecf357c7cabf6ded6487f))
* **dashboard:** better and worse follow lower_is_better; the form sets it ([#1393](https://github.com/Controlvar/controlvar/issues/1393)) ([d535bef](https://github.com/Controlvar/controlvar/commit/d535bef008b72d2b6e13676519538f6dc09385c4))
* **demo:** assign each experiment where it is used; keep off-list clicks off the sort bandit ([#1403](https://github.com/Controlvar/controlvar/issues/1403)) ([dd15c90](https://github.com/Controlvar/controlvar/commit/dd15c9021303915676bc66a987e1a824ac9b7fa1))
* **demo:** simulators keep the StreamPulse lift, date nothing ahead, and match the app ([#1398](https://github.com/Controlvar/controlvar/issues/1398)) ([a23b0fc](https://github.com/Controlvar/controlvar/commit/a23b0fcc29372bfe19a5f23950e703d702d4c215))
* **demo:** the rollout story waits for the safety monitor's rollback ([#1404](https://github.com/Controlvar/controlvar/issues/1404)) ([cd9eddf](https://github.com/Controlvar/controlvar/commit/cd9eddf31a1ee9c5e002877a3427d083060174d0))
* **installer:** uninstall counts the cache's automatic backup with what AWS is still clearing ([#1399](https://github.com/Controlvar/controlvar/issues/1399)) ([83c2095](https://github.com/Controlvar/controlvar/commit/83c2095a03f24cd918060f419298bfb731af4f4e))
* **sdk:** an event tracked without a key is still sent after the SDK's cache expires ([#1358](https://github.com/Controlvar/controlvar/issues/1358)) ([940fdf1](https://github.com/Controlvar/controlvar/commit/940fdf1bacc80df9022cb4c1aa7716a4557f5ac0))
* **stats:** a mean arm whose values are all equal gets a result, not result_invalid ([#1387](https://github.com/Controlvar/controlvar/issues/1387)) ([00c498a](https://github.com/Controlvar/controlvar/commit/00c498a29331ef27d618b3f18076b7cf3af646c5))
* **stats:** the winner and recommendation follow a metric's lower_is_better ([#1383](https://github.com/Controlvar/controlvar/issues/1383)) ([a6cced6](https://github.com/Controlvar/controlvar/commit/a6cced6d4be24f2d51bd47f3e579b78b73dbbd9b))
* **tracking:** a paused or completed experiment answers control with a reason, not 404 ([#1362](https://github.com/Controlvar/controlvar/issues/1362)) ([0caf581](https://github.com/Controlvar/controlvar/commit/0caf5810805027386345af8ed639a70e329a0dd3))
* **tracking:** events for a paused or completed experiment count in no arm ([#1359](https://github.com/Controlvar/controlvar/issues/1359)) ([a50c469](https://github.com/Controlvar/controlvar/commit/a50c4693af11cdf3ebd2e7bacb2b610b9c65aa95))


### Dependencies

* authlib 1.9.1 for CVE-2026-96760, dnspython 2.9.0 for CVE-2026-114605, sqlglot 30.23.0 ([#1325](https://github.com/Controlvar/controlvar/issues/1325)) ([e775ead](https://github.com/Controlvar/controlvar/commit/e775eade0583112e324d98455f7dd6ea09eb0816))


### Documentation

* **api:** name CUPED's variance divisor and state the history rule exactly ([#1420](https://github.com/Controlvar/controlvar/issues/1420)) ([9bfcc47](https://github.com/Controlvar/controlvar/commit/9bfcc477886459161231b8d2f993c808a2090db2))
* **api:** the Bayesian example's numbers follow its posteriors ([#1409](https://github.com/Controlvar/controlvar/issues/1409)) ([341e7cf](https://github.com/Controlvar/controlvar/commit/341e7cf71072cd84cbcb77fcb8c148e976536faa))
* **demo:** StreamPulse targets devices through the web SDK; native SDKs send no attributes yet ([#1371](https://github.com/Controlvar/controlvar/issues/1371)) ([daa687e](https://github.com/Controlvar/controlvar/commit/daa687e3b58eddd3b648c4e77a048eb55171acc8))
* **guide:** say no guardrail verdict is produced; Breakdowns of a revenue metric ([#1414](https://github.com/Controlvar/controlvar/issues/1414)) ([4596352](https://github.com/Controlvar/controlvar/commit/459635228bb6c89feca06ff3b6bbf65ea5225fec))
* **guides:** guided examples, every step walked nightly by a journey ([#1417](https://github.com/Controlvar/controlvar/issues/1417)) ([05f5794](https://github.com/Controlvar/controlvar/commit/05f5794713e45cb864d1752eb8fd9d4afc30e41b))
* **guides:** guided examples: Buy now arms, the reload rule, CUPED ([#1430](https://github.com/Controlvar/controlvar/issues/1430)) ([56a3f5d](https://github.com/Controlvar/controlvar/commit/56a3f5d7ab6aeef7a8737b21577deddf4bcf9c28))
* **sdk:** no SDK page says a paused or completed experiment answers 404 ([#1370](https://github.com/Controlvar/controlvar/issues/1370)) ([34ae5d1](https://github.com/Controlvar/controlvar/commit/34ae5d1a42eba5b9f00a4f6a544b272d5b5c7f8d))
* **sdk:** the provider and edge pages say where a track without a key goes ([#1431](https://github.com/Controlvar/controlvar/issues/1431)) ([1f8b41c](https://github.com/Controlvar/controlvar/commit/1f8b41c4cccb1a9032c30c4729a7db746927d6c3))

## [0.37.0](https://github.com/Controlvar/controlvar/compare/v0.36.4...v0.37.0) (2026-10-27)


### Features

* **installer:** install and uninstall on AWS with one command (beta) ([#1311](https://github.com/Controlvar/controlvar/issues/1311)) ([facb778](https://github.com/Controlvar/controlvar/commit/facb778961a1050998811cb2c93012f5b8d0dcc5))


### Documentation

* **self-hosting:** the beta AWS installer page ([#1384](https://github.com/Controlvar/controlvar/issues/1384)) ([21a3f5b](https://github.com/Controlvar/controlvar/commit/21a3f5b6f369b394b42c5b6373ba7e148d8d3fd7))

## [0.36.4](https://github.com/Controlvar/controlvar/compare/v0.36.3...v0.36.4) (2026-10-23)


### Bug Fixes

* **email:** SMTP email checks the server's certificate, and SMTP_CA_FILE names a private CA ([#1329](https://github.com/Controlvar/controlvar/issues/1329)) ([297b9b7](https://github.com/Controlvar/controlvar/commit/297b9b7aa4306eabb7ec33d09e7bfd9e5edce479))

## [0.36.3](https://github.com/Controlvar/controlvar/compare/v0.36.2...v0.36.3) (2026-10-22)


### Dependencies

* bump next to 16.4.1 (GHSA-2464-fhr4-w9xw, GHSA-673q-mjm6-r5xr, GHSA-p3m5-59mp-jv5r) ([fdc21d0](https://github.com/Controlvar/controlvar/commit/fdc21d016d436820f78fdf7cc5aaa07730c61cfe))

## [0.36.2](https://github.com/Controlvar/controlvar/compare/v0.36.1...v0.36.2) (2026-10-21)


### Bug Fixes

* **infra:** every CDK environment runs the API with staging or production settings ([#1308](https://github.com/Controlvar/controlvar/issues/1308)) ([6b69d27](https://github.com/Controlvar/controlvar/commit/6b69d27087f7f6ae35b46faaaf567be53d845d78))


### Dependencies

* bump certifi to 2026.10.19 (GHSA-6q48-6c7w-9gw2) ([#1309](https://github.com/Controlvar/controlvar/issues/1309)) ([c47aeb2](https://github.com/Controlvar/controlvar/commit/c47aeb2553788370e783d23d9f1ddba1f483015e))


### Documentation

* **compose:** open the dashboard at localhost and point SDKs at it ([#1300](https://github.com/Controlvar/controlvar/issues/1300)) ([b46908c](https://github.com/Controlvar/controlvar/commit/b46908ceff23331ae72989ac108f4f975078ac14))
* **self-hosting:** the by-hand AWS guide, corrected from an end-to-end run ([#1310](https://github.com/Controlvar/controlvar/issues/1310)) ([a8e420e](https://github.com/Controlvar/controlvar/commit/a8e420e7334135acf6ebaa06eef594053f91ee40))

## [0.36.1](https://github.com/Controlvar/controlvar/compare/v0.36.0...v0.36.1) (2026-10-18)


### Bug Fixes

* **docs:** name every compose profile in the getting-started teardown ([#1286](https://github.com/Controlvar/controlvar/issues/1286)) ([f2d64f4](https://github.com/Controlvar/controlvar/commit/f2d64f4b8f07bf38e7853f4f965e7971d970e1f0))

## [0.36.0](https://github.com/Controlvar/controlvar/compare/v0.35.0...v0.36.0) (2026-10-17)


### ⚠ BREAKING CHANGES

* **sdk:** the SDK packages are published as `@controlvar/*` on npm and `controlvar` / `controlvar-openfeature` on PyPI, and Python code imports from `controlvar` and `controlvar_openfeature`. The Go module path is `github.com/controlvar/controlvar/sdk/go`; the Java and Android coordinates are `com.controlvar:*`. The edge SDK's `baseUrl` is required.

### Features

* **sdk:** publish the SDKs as Controlvar packages ([#1280](https://github.com/Controlvar/controlvar/issues/1280)) ([ea739ed](https://github.com/Controlvar/controlvar/commit/ea739edace88f9e60cf6f22aeeb5a3a60f8b7b4a))


### Documentation

* name the demo apps' addresses on the compose stack page ([#1279](https://github.com/Controlvar/controlvar/issues/1279)) ([1cc19ae](https://github.com/Controlvar/controlvar/commit/1cc19ae2fceb536b01e2ad6e3955206f247f3603))

## [0.35.0](https://github.com/Controlvar/controlvar/compare/v0.34.4...v0.35.0) (2026-10-17)


### ⚠ BREAKING CHANGES

* Experimently is now Controlvar. New images are ghcr.io/controlvar/controlvar and ghcr.io/controlvar/controlvar-web. The ghcr.io/getexperimently/... images stay where they are; their floating :core and :full tags stay at 0.34.4 and receive no further releases, including security fixes, so pin the new path. Docker Compose keeps its project name and database user, so an upgrade with the new compose.yml keeps its data. The Helm chart is named controlvar; upgrade with your existing release name and every object, the database volume included, keeps its name. Signatures of new images name github.com/Controlvar/controlvar; releases.md gives the identity for each version. The MCP manifest gives the name controlvar. See docs/self-hosting/upgrading-to-controlvar.md.

### Features

* rename the project to Controlvar ([#1277](https://github.com/Controlvar/controlvar/issues/1277)) ([9217740](https://github.com/Controlvar/controlvar/commit/9217740982ec6c6d9f038caefdfd14b98b50092b))

## [0.34.4](https://github.com/getexperimently/experimently/compare/v0.34.3...v0.34.4) (2026-10-16)


### Bug Fixes

* **compose:** the demo-profile command seeds ShopLab and StreamPulse ([#1275](https://github.com/getexperimently/experimently/issues/1275)) ([8da4338](https://github.com/getexperimently/experimently/commit/8da4338ead4449f68d594fd1405f4ef9897b3a53))
* **compose:** the self-hosting compose file starts on Apple Silicon ([#1269](https://github.com/getexperimently/experimently/issues/1269)) ([ef74e34](https://github.com/getexperimently/experimently/commit/ef74e347e24372e5bbf90b87e4c06bab16940e99))
* **docker:** docker compose exec commands in the api container work on Apple M4 ([#1271](https://github.com/getexperimently/experimently/issues/1271)) ([5fcc81c](https://github.com/getexperimently/experimently/commit/5fcc81c9f62f8f34f507ae56e7639b85b921e097))

## [0.34.3](https://github.com/getexperimently/experimently/compare/v0.34.2...v0.34.3) (2026-10-16)


### Bug Fixes

* **dashboard:** the experiment wizard saves the minimum detectable effect it sized the test with ([#1259](https://github.com/getexperimently/experimently/issues/1259)) ([06a564b](https://github.com/getexperimently/experimently/commit/06a564b9e557e0ca93118fe301ddc4e7b4d3bc5f))
* **results:** the Planned sample plans with the effect saved with the experiment ([#1260](https://github.com/getexperimently/experimently/issues/1260)) ([0c97732](https://github.com/getexperimently/experimently/commit/0c977325a9aeef0f0a1960a1a93011077cd59d27))

## [0.34.2](https://github.com/getexperimently/experimently/compare/v0.34.1...v0.34.2) (2026-10-15)


### Bug Fixes

* **demo:** StreamPulse says when its flag decisions are fetched, not "every 5 s" ([#1250](https://github.com/getexperimently/experimently/issues/1250)) ([7b59d5a](https://github.com/getexperimently/experimently/commit/7b59d5a04ba39eb1374f6dcc416b41c7132792e2))

## [0.34.1](https://github.com/getexperimently/experimently/compare/v0.34.0...v0.34.1) (2026-10-15)


### Bug Fixes

* **dashboard:** the results page says the planned sample is reached only when it is met ([#1245](https://github.com/getexperimently/experimently/issues/1245)) ([3ef693d](https://github.com/getexperimently/experimently/commit/3ef693d01ce2adc36c2479f7ddea6e4351fedb5d))

## [0.34.0](https://github.com/getexperimently/experimently/compare/v0.33.0...v0.34.0) (2026-10-15)


### ⚠ BREAKING CHANGES

* **api:** a feature flag's dashboard-shaped `targeting_rules` with more than 1,000 groups and conditions in all are refused with 422 on `POST /api/v1/feature-flags/` and `PUT /api/v1/feature-flags/{flag_id}` (`targeting rules: at most 1000 groups and conditions are allowed`), where any size was accepted. Flags already stored above the limit are read and evaluated as before, and a `PUT` that leaves `targeting_rules` out still succeeds; a `PUT` that sends such rules back answers 422 until they are cut down. To list stored flags above the limit, run `python -m backend.scripts.check_targeting_rules` with the API's database settings. Experiment and segment targeting are unchanged. ([#1243](https://github.com/getexperimently/experimently/issues/1243))

### Bug Fixes

* **api:** dashboard-shaped flag targeting rules hold at most 1,000 groups and conditions ([#1243](https://github.com/getexperimently/experimently/issues/1243)) ([e3b9514](https://github.com/getexperimently/experimently/commit/e3b9514df714b559fcaac7f1a0c6f7e42be6ac51))
* **api:** the per-process rate-limit fallback forgets keys whose window has emptied ([#1241](https://github.com/getexperimently/experimently/issues/1241)) ([01eae34](https://github.com/getexperimently/experimently/commit/01eae34d677d25926073aafde99858c9d6e1c36c))
* **demo:** ShopLab's products page loads on a direct visit ([#1237](https://github.com/getexperimently/experimently/issues/1237)) ([89fb7c0](https://github.com/getexperimently/experimently/commit/89fb7c095399fe090a4c6024f81b3ce670d11c89))
* **segments:** the segment-usage lookup answers an error when its query fails, not an empty list ([#1240](https://github.com/getexperimently/experimently/issues/1240)) ([cfec004](https://github.com/getexperimently/experimently/commit/cfec004c0ae9f1e8d7f7cf9cdb04225565f70793))

## [0.33.0](https://github.com/getexperimently/experimently/compare/v0.32.0...v0.33.0) (2026-10-14)


### ⚠ BREAKING CHANGES

* **api:** a split URL variant's `traffic_allocation` outside 0 to 100 is refused with 422 on create and update, where only the sum was checked; a `PUT` that sends back a stored configuration with such a value answers 422 until the value is corrected, and the split URL preview of one answers 409.

### Upgrade notes

* **targeting (#1232):** experiment targeting now answers `array_length` as flag targeting does: it honours `additional_value` (`gt`, `gte`, `lt`, `lte`, `between`) and counts the length of text and objects, where before it compared the exact length of a list. It also no longer refuses a whole rule set because a condition carries `attribute_type`; the condition is answered from the value, as on flags. So the enrolment of NEW users into an experiment with such a condition may change, in either direction: most conditions now enrol more users, and most conditions wrapped in `NOT` now enrol fewer (before, a `NOT` around `array_length` enrolled nearly everyone). Users already assigned keep their variant, and reverting this release does not unassign users enrolled in the meantime. Feature-flag answers do not change. Rules written in the dashboard are not affected: the dashboard does not store `array_length` or `attribute_type`. To list the experiments concerned, run `python -m backend.scripts.check_targeting_rules --enrolment-changes` with the API's database settings.

### Bug Fixes

* **api:** a split URL variant's traffic_allocation must be 0 to 100, and the CUPED covariate description says what the code does ([#1230](https://github.com/getexperimently/experimently/issues/1230)) ([f7ef181](https://github.com/getexperimently/experimently/commit/f7ef18136e2773bfd4d35e587624c297720e9567))
* core-build fails when a step is stopped, the snapshot test reads the UTC day, and doc_claims judges a row by its own excerpt ([#1228](https://github.com/getexperimently/experimently/issues/1228)) ([3abe528](https://github.com/getexperimently/experimently/commit/3abe528c2632d967e3d2363e2aac574f854fb59e))
* **docs:** the evaluate route, the OpenFeature providers and the Android SDK describe what the API answers ([#1235](https://github.com/getexperimently/experimently/issues/1235)) ([935ebad](https://github.com/getexperimently/experimently/commit/935ebad3a0518adfcb064268fef67ed28bc8ce2c))
* **logging:** the HTTP client's request lines no longer put warehouse hosts in the API log ([#1234](https://github.com/getexperimently/experimently/issues/1234)) ([fb435d7](https://github.com/getexperimently/experimently/commit/fb435d72cbfeab754c141ece07820094c3057967))
* **targeting:** a json_path value that cannot be parsed does not match, and is not logged as an error ([#1229](https://github.com/getexperimently/experimently/issues/1229)) ([a8d8519](https://github.com/getexperimently/experimently/commit/a8d851907037c12fee85e51875bb299710f753ad))
* **targeting:** experiments answer array_length and attribute_type conditions as flags do ([#1232](https://github.com/getexperimently/experimently/issues/1232)) ([05a2a6d](https://github.com/getexperimently/experimently/commit/05a2a6d3196181a5164096a3e5b17157765b5635))

## [0.32.0](https://github.com/getexperimently/experimently/compare/v0.31.1...v0.32.0) (2026-10-14)


### ⚠ BREAKING CHANGES

* **llm:** LLM evaluation: a `POST /api/v1/llm-experiments/{experiment_id}/judge` entry whose judge call fails, or whose reply has no JSON score from 0 to 1, now has `score: null` and `error` set (`call_failed` or `no_score`) instead of a score of 0.5, and a judge run that fails clears the evaluation's earlier stored score. In `GET /api/v1/llm-experiments/{experiment_id}/results`, `p_value` and `effect_size` are null when neither variant's values vary (they were 1.0 and 0.0). Scores stored before the upgrade are unchanged, and an earlier failed call still reads as 0.5: run the judge again to re-score.

### Upgrade notes

* **safety (#1217):** a rollback no longer creates a safety configuration. A flag that had none stays on the global default thresholds after a rollback, and its row in `safety_rollback_records` has a null `safety_config_id`. Flags that an earlier version moved off the defaults stay off them until a later release repairs them (#1206 stays open for that). While this release deploys, tasks of the previous release keep running their safety monitor through the approval wait, the canary and the bake, and a rollback they run in that time can still move a flag off the defaults.

### Bug Fixes

* **demo:** the demo seed writes safety thresholds the safety check reads ([#1212](https://github.com/getexperimently/experimently/issues/1212)) ([456593d](https://github.com/getexperimently/experimently/commit/456593d6aaf60ab4bb68bdb6b10a4ea61cb24173))
* **llm:** a judge call that fails or returns no score leaves the evaluation unscored, and the results count them ([#1219](https://github.com/getexperimently/experimently/issues/1219)) ([8b5789a](https://github.com/getexperimently/experimently/commit/8b5789a6fede2fd632cb91980c589e73d8ae45df))
* **llm:** experiment results compute the exact Welch p-value at every sample size ([#1209](https://github.com/getexperimently/experimently/issues/1209)) ([7b1089c](https://github.com/getexperimently/experimently/commit/7b1089cedf890acd5b17d806dea14885d3a335c2))
* **llm:** the winner is chosen on one metric for every variant, and the results say which ([#1216](https://github.com/getexperimently/experimently/issues/1216)) ([3fb4768](https://github.com/getexperimently/experimently/commit/3fb476837666021d2048b4ce8b15f8e01b36d520))
* **metrics:** the metrics summary's error rate counts only the errors safety monitoring counts ([#1215](https://github.com/getexperimently/experimently/issues/1215)) ([68115e4](https://github.com/getexperimently/experimently/commit/68115e44bb6c687e4f21cb1910a54dda060c8078))
* **results:** the live results stream sends a snapshot every interval, whatever the client sends ([#1211](https://github.com/getexperimently/experimently/issues/1211)) ([89773d1](https://github.com/getexperimently/experimently/commit/89773d1241adc54ec9f89305954a91f165110661))
* **safety:** a rollback leaves a flag without its own safety configuration on the global defaults ([#1217](https://github.com/getexperimently/experimently/issues/1217)) ([e447b40](https://github.com/getexperimently/experimently/commit/e447b4053f51be26bae9a1f6a9ae56b7abf7802d))


### Documentation

* architecture, migrations, logging and load-testing pages, claims registered (D73 G5d) ([#1197](https://github.com/getexperimently/experimently/issues/1197)) ([b165baf](https://github.com/getexperimently/experimently/commit/b165baf0535a727535efdb792ff6e573d9a3d018))
* **aws:** the deployment and infrastructure pages, shrunk and claims registered (D73 G6) ([#1208](https://github.com/getexperimently/experimently/issues/1208)) ([c846ae6](https://github.com/getexperimently/experimently/commit/c846ae66de7d7c80b3e782c225932ea6da15964e))
* **demo:** the StreamPulse rollback story walked end to end (D73 DJ2) ([#1203](https://github.com/getexperimently/experimently/issues/1203)) ([4ec9043](https://github.com/getexperimently/experimently/commit/4ec9043e03f6efd87d2774d0ee465ffba520fe09))
* **development:** the contributor pages, shrunk and claims registered (D73) ([#1199](https://github.com/getexperimently/experimently/issues/1199)) ([36cca24](https://github.com/getexperimently/experimently/commit/36cca2462fb5d66f4653d2180781f9a663f2e2df))
* flag, rollout, operator reference and segment pages, claims registered (D73 G5a) ([#1200](https://github.com/getexperimently/experimently/issues/1200)) ([6c8228d](https://github.com/getexperimently/experimently/commit/6c8228d566f0278eae16cd72dcd178b942f2f723))
* register the front door to its tests, with a Limitations page ([#1195](https://github.com/getexperimently/experimently/issues/1195)) ([6894265](https://github.com/getexperimently/experimently/commit/689426518e21b6afcc0b9305410155091b1a1014))
* safety monitoring, local evaluation, endpoints and technical guide, claims registered (D73 G8) ([#1201](https://github.com/getexperimently/experimently/issues/1201)) ([e745882](https://github.com/getexperimently/experimently/commit/e745882917c880896f58a49c213c5f20e7bd0ae7))

## [0.31.1](https://github.com/getexperimently/experimently/compare/v0.31.0...v0.31.1) (2026-10-13)


### Bug Fixes

* **dashboard:** the first-run card reaches a first assignment, and the docs hub is registered ([#1185](https://github.com/getexperimently/experimently/issues/1185)) ([8d27a10](https://github.com/getexperimently/experimently/commit/8d27a1011accc0fe8bf22c703342e8542236d590))


### Documentation

* correct and register the API, sign-in, roles, HIPAA and integration pages ([#1182](https://github.com/getexperimently/experimently/issues/1182)) ([7eb0f22](https://github.com/getexperimently/experimently/commit/7eb0f2228c326315782529831896a5dfc4a6b231))
* **demo:** register the demo guide and both demo READMEs to their tests and journeys ([#1180](https://github.com/getexperimently/experimently/issues/1180)) ([ebc87be](https://github.com/getexperimently/experimently/commit/ebc87bea870c4433c3237539bfaf62634338f94f))
* experiments and statistics pages, claims registered (D73 G5b) ([#1191](https://github.com/getexperimently/experimently/issues/1191)) ([6d822b0](https://github.com/getexperimently/experimently/commit/6d822b07de508314b1a80c9925183617e18e5ef0))
* five false stories fixed in every in-scope document, and a sweep that refuses them ([#1175](https://github.com/getexperimently/experimently/issues/1175)) ([23a0269](https://github.com/getexperimently/experimently/commit/23a0269ced01bafee87a09f6ee1a5f1d98cc68be))
* register the published SDK pages and the MCP page, with a test for every claim they keep ([#1181](https://github.com/getexperimently/experimently/issues/1181)) ([0c4f237](https://github.com/getexperimently/experimently/commit/0c4f237a5e7df4b8c76587f35b3f71df71cca71b))
* **sdk:** the unpublished SDK pages say what each client does ([#1196](https://github.com/getexperimently/experimently/issues/1196)) ([1504af5](https://github.com/getexperimently/experimently/commit/1504af50985dbbbaf9fa6281a8b9443df640d833))
* **self-hosting:** compose and chart READMEs, and the local self-hosting pages registered to their tests ([#1186](https://github.com/getexperimently/experimently/issues/1186)) ([ac43a95](https://github.com/getexperimently/experimently/commit/ac43a954c9b524a97b0cb747d130946ecb581af7))

## [0.31.0](https://github.com/getexperimently/experimently/compare/v0.30.0...v0.31.0) (2026-10-13)


### ⚠ BREAKING CHANGES

* **api:** POST /api/v1/segments/{segment_id}/evaluate and POST /api/v1/segments/bulk-evaluate answer 422 for a user_context nested more than 10 levels deep (objects and arrays both count) or larger than 8,192 bytes as compact UTF-8 JSON, where they used to accept it. A body nested too deeply to parse still answers 400. The limits and the detail are those of the flag evaluation routes; send only the attributes the segment's rules use.

### Bug Fixes

* **api:** segment evaluate and bulk-evaluate refuse a user_context over 8,192 bytes or 10 levels deep ([9f9d512](https://github.com/getexperimently/experimently/commit/9f9d5124ff3d03c2fdf437d06f8e93e784ec86dc))

## [0.30.0](https://github.com/getexperimently/experimently/compare/v0.29.0...v0.30.0) (2026-10-13)


### ⚠ BREAKING CHANGES

* **api:** GET and POST /api/v1/feature-flags/evaluate/{flag_key}, GET /api/v1/feature-flags/user/{user_id}, POST /api/v1/tracking/assign and POST /api/v1/tracking/assign/batch answer 422 for a targeting context nested more than 10 levels deep (objects and arrays both count) or larger than 8,192 bytes as compact UTF-8 JSON, where they used to accept it. On the GET routes the context parameter is held to 8,192 bytes as sent. The batch refuses the whole request and assigns nobody. A POST body nested too deeply to parse still answers 400. The contexts the SDKs send are far smaller; if you call the API directly with a larger context, send only the attributes your targeting rules use.

### Bug Fixes

* **api:** flag evaluation and assignment refuse a targeting context over 8,192 bytes or 10 levels deep ([a382e14](https://github.com/getexperimently/experimently/commit/a382e14a26ddde214288c71ccb7e33dfe2469075))
* **demo:** setup-local.sh prepares a new database with the bootstrap ([#1167](https://github.com/getexperimently/experimently/issues/1167)) ([f357788](https://github.com/getexperimently/experimently/commit/f3577884ecd473763b430ecbcf5696a24317ecea))


### Documentation

* remove the fifteen wrong-product pages ([#1170](https://github.com/getexperimently/experimently/issues/1170)) ([3bfbd74](https://github.com/getexperimently/experimently/commit/3bfbd746de822a9737ace15607e2cc90c3831d6d))

## [0.29.0](https://github.com/getexperimently/experimently/compare/v0.28.2...v0.29.0) (2026-10-12)


### ⚠ BREAKING CHANGES

* **safety:** Safety monitoring: automatic rollback now counts error reports sent with a server-side key (scope `sdk:ruleset`) and server-side evaluation failures. Reports sent with other keys are still stored and shown, but no longer trigger a rollback. If your browser or mobile clients report errors and you rely on automatic rollback, send those reports through your server with a server-side key. Do not put that key in an app: it can also download every flag's targeting rules.

### Features

* **safety:** only error reports sent with an sdk:ruleset key count toward automatic rollback ([19cad21](https://github.com/getexperimently/experimently/commit/19cad2189b68e1e62dd78cde2df227d907209425))
* **showcase:** narration scripts and the voice step that makes their clips ([#1141](https://github.com/getexperimently/experimently/issues/1141)) ([d1b6ae3](https://github.com/getexperimently/experimently/commit/d1b6ae374a016c6f79f80bf0d9c99004ce79c097))
* **showcase:** the feature-flag rollout walkthrough ([#1143](https://github.com/getexperimently/experimently/issues/1143)) ([88abd25](https://github.com/getexperimently/experimently/commit/88abd250b4d8108f4438c3f36b7987891d27d1ee))
* **showcase:** the first-experiment walkthrough ([#1124](https://github.com/getexperimently/experimently/issues/1124)) ([5bf4ea9](https://github.com/getexperimently/experimently/commit/5bf4ea96bd43e9301a8896cdf4cd2057a68be93a))


### Bug Fixes

* **docs:** Self-Hosting leads to the self-hosting stack, and the development stack listens on 127.0.0.1 only ([#1154](https://github.com/getexperimently/experimently/issues/1154)) ([3bf2ae7](https://github.com/getexperimently/experimently/commit/3bf2ae71bd1f568f81fb4d261ca90fd1c15251e9))
* **results:** the early-stopping banner says whether a significant change is better or worse ([#1152](https://github.com/getexperimently/experimently/issues/1152)) ([36b8140](https://github.com/getexperimently/experimently/commit/36b8140c8e9ea7a9336738694cfdb777e743cf11))
* **results:** the Live tab's p-value pools each arm's own counts ([#1151](https://github.com/getexperimently/experimently/issues/1151)) ([7c573ec](https://github.com/getexperimently/experimently/commit/7c573ecf1e4b5dcef82cc2c07a9659b33711db82))
* **seeds:** the contract seed refuses to run outside development, like the other demo seeds ([#1153](https://github.com/getexperimently/experimently/issues/1153)) ([c0710a5](https://github.com/getexperimently/experimently/commit/c0710a542db2c5139e69e5fc0f59da2cc40ed314))
* **showcase:** video 2's headlines say "a 12.1% lift" and "split about evenly" ([#1139](https://github.com/getexperimently/experimently/issues/1139)) ([28c67a5](https://github.com/getexperimently/experimently/commit/28c67a59a6d51ab75541f83284c84769bc0f3bbe))
* **targeting:** a number or date too large to compare is handled like a pattern condition that cannot be evaluated ([#1165](https://github.com/getexperimently/experimently/issues/1165)) ([37eb02b](https://github.com/getexperimently/experimently/commit/37eb02bfdbcc67625464387a749f7150e82c9548))
* **targeting:** experiments answer semver and geo rules the same way flags do ([#1155](https://github.com/getexperimently/experimently/issues/1155)) ([784bdd9](https://github.com/getexperimently/experimently/commit/784bdd9ae9c2fa7d40ea80dd979bee3c7d21b16c))
* **targeting:** one time_window implementation for flags and experiments, and an unreadable window matches nobody ([#1158](https://github.com/getexperimently/experimently/issues/1158)) ([93e6fb4](https://github.com/getexperimently/experimently/commit/93e6fb480914fdbed0078d71670636d3b6154136))

## [0.28.2](https://github.com/getexperimently/experimently/compare/v0.28.1...v0.28.2) (2026-10-11)


### Bug Fixes

* **dashboard:** times the API sends without a zone are shown as UTC converted to local time ([#1135](https://github.com/getexperimently/experimently/issues/1135)) ([988fd98](https://github.com/getexperimently/experimently/commit/988fd985d60822200d39fc92770df46ac6eb7091))
* **safety:** the rollback reason says above or below by the threshold's comparison, in the metric's units ([#1129](https://github.com/getexperimently/experimently/issues/1129)) ([14af9dd](https://github.com/getexperimently/experimently/commit/14af9dd669e5f32ee0a752723beba494e1a459f6))

## [0.28.1](https://github.com/getexperimently/experimently/compare/v0.28.0...v0.28.1) (2026-10-11)


### Bug Fixes

* **power:** the runtime estimate uses the unrounded users per variant per day ([#1122](https://github.com/getexperimently/experimently/issues/1122)) ([25c803d](https://github.com/getexperimently/experimently/commit/25c803d19a7f655d6714629ae763508ff89889a9))

## [0.28.0](https://github.com/getexperimently/experimently/compare/v0.27.0...v0.28.0) (2026-10-10)


### Features

* **infra:** the stacks no longer create the two DynamoDB tables nothing uses ([#1111](https://github.com/getexperimently/experimently/issues/1111)) ([45a579a](https://github.com/getexperimently/experimently/commit/45a579ace4761b9f0d948241b296ab040b5647fa))


### Bug Fixes

* **ai:** the sample-size answer's days to significance count every variant's users ([#1104](https://github.com/getexperimently/experimently/issues/1104)) ([3b913e4](https://github.com/getexperimently/experimently/commit/3b913e43dbd581855b094a7de2c7ccc03a9b4c09))
* **fuzz:** graphql-core goes back to 3.2.13, which hypothesis-graphql accepts ([#1108](https://github.com/getexperimently/experimently/issues/1108)) ([a5cec59](https://github.com/getexperimently/experimently/commit/a5cec5998e17cd1125ea4e6b8b7fb1105a1fa28c))
* **safety:** the automatic rollback alert carries the measured value and threshold ([#1105](https://github.com/getexperimently/experimently/issues/1105)) ([e3a53e0](https://github.com/getexperimently/experimently/commit/e3a53e00dc5ce42a4bffd3e3ab73200eb55fb881))


### Documentation

* the integration pages' setup and inbound webhook examples run as written ([#1101](https://github.com/getexperimently/experimently/issues/1101)) ([bf3ad9e](https://github.com/getexperimently/experimently/commit/bf3ad9e4a68a1cbf9b1ca0a06611307d64cee6c9))
* the migration and load-testing pages run as written ([#1097](https://github.com/getexperimently/experimently/issues/1097)) ([2599366](https://github.com/getexperimently/experimently/commit/25993661ddc3a38d9066cd229926c50872d0ee5c))

## [0.27.0](https://github.com/getexperimently/experimently/compare/v0.26.4...v0.27.0) (2026-10-08)


### Features

* **showcase:** capture the getting-started walkthrough from a local stack ([#1079](https://github.com/getexperimently/experimently/issues/1079)) ([6b4580d](https://github.com/getexperimently/experimently/commit/6b4580dfa52800c0d235a76f75f8a46a39bb9beb))
* **showcase:** render captured walkthroughs into captioned 1080p MP4s with subtitle files and a review page ([#1077](https://github.com/getexperimently/experimently/issues/1077)) ([d29a941](https://github.com/getexperimently/experimently/commit/d29a941cb600700f1bdb2dfed37884ff21aabe76))


### Bug Fixes

* **auth:** an http SSO URL is refused when an Okta configuration is saved ([#1095](https://github.com/getexperimently/experimently/issues/1095)) ([eb692fb](https://github.com/getexperimently/experimently/commit/eb692fb737c33534caa924ba030d389d4234c608))
* **dashboard:** the web container's access log leaves query strings out ([#1099](https://github.com/getexperimently/experimently/issues/1099)) ([7b73405](https://github.com/getexperimently/experimently/commit/7b7340530614a807cee3e4508523ac351c10a095))
* **logging:** the API log leaves sign-in and token query values out ([#1094](https://github.com/getexperimently/experimently/issues/1094)) ([7c377a0](https://github.com/getexperimently/experimently/commit/7c377a08bb8fa7c0a492ec19a35abf8c1dbb3ecb))


### Documentation

* the API reference, compliance, RBAC and technical guide pages run as written ([#1090](https://github.com/getexperimently/experimently/issues/1090)) ([1672943](https://github.com/getexperimently/experimently/commit/1672943b364eff1bc990c76046ac322b196cdd86))
* verify a release and describe the MCP manifest as they are, both run by Doc Examples ([#1084](https://github.com/getexperimently/experimently/issues/1084)) ([77e7594](https://github.com/getexperimently/experimently/commit/77e75943d6247d82b6ab55a071480c41b91c2219))

## [0.26.4](https://github.com/getexperimently/experimently/compare/v0.26.3...v0.26.4) (2026-10-07)


### Bug Fixes

* **dashboard:** a superuser's header fits on one line at 1280 px ([#1073](https://github.com/getexperimently/experimently/issues/1073)) ([979f3c8](https://github.com/getexperimently/experimently/commit/979f3c8b402ccdc37444f43ec0224f4b7dc83809))
* four small corrections (flag list 403 path, sample-size meter text, split-URL docs, a stale follow-up) ([#1062](https://github.com/getexperimently/experimently/issues/1062)) ([863c097](https://github.com/getexperimently/experimently/commit/863c097174c66b5f048281b7dae7eb69187cd76c))
* **rollouts:** stage_order is bounded, and an out-of-range value answers 422 ([#1081](https://github.com/getexperimently/experimently/issues/1081)) ([969493f](https://github.com/getexperimently/experimently/commit/969493f4795adc07c544e8d6c60faa59eb6a048a))
* **safety:** the automatic rollback reason rounds the measured value ([#1071](https://github.com/getexperimently/experimently/issues/1071)) ([c03e40e](https://github.com/getexperimently/experimently/commit/c03e40e07306435f8eeaf30a9b3d3593dc7eb4a3))


### Dependencies

* take the backend patch and minor updates except SQLAlchemy and FastAPI, which wait until after launch ([#1063](https://github.com/getexperimently/experimently/issues/1063)) ([126d696](https://github.com/getexperimently/experimently/commit/126d69666f3871ddbbf13c1225b8126027d41d6f))


### Documentation

* the inventory maps every AWS page to the step that exercises it, and checks workflow pages against their paths ([#1082](https://github.com/getexperimently/experimently/issues/1082)) ([429c4eb](https://github.com/getexperimently/experimently/commit/429c4ebd9f6097420e6aa399cc970a2c42a93d5b))

## [0.26.3](https://github.com/getexperimently/experimently/compare/v0.26.2...v0.26.3) (2026-10-07)


### Bug Fixes

* **dashboard:** roles pages say custom roles and grants do not yet change access, and the one-release results notice is gone ([#1058](https://github.com/getexperimently/experimently/issues/1058)) ([b504830](https://github.com/getexperimently/experimently/commit/b50483059c470eb4713d706cb264e6aabe6b0d3e))
* **dashboard:** the admin summary, workspace member counts and the rollout stage label show the right values ([#1055](https://github.com/getexperimently/experimently/issues/1055)) ([7cabb65](https://github.com/getexperimently/experimently/commit/7cabb65156a2ca5c58a9554dbc927e1c2f4b62b7))
* **infra:** the API error-log alarm counts lines whose JSON level is error or critical ([#1056](https://github.com/getexperimently/experimently/issues/1056)) ([4bcbeb7](https://github.com/getexperimently/experimently/commit/4bcbeb7b53f55e1052ad9c5926e2da47b8db1960))
* the split-URL docs, the LLM key settings and time-zone-dependent experiment dates ([#1061](https://github.com/getexperimently/experimently/issues/1061)) ([a0eb8a5](https://github.com/getexperimently/experimently/commit/a0eb8a5de70fa79657bd508d60e14a32a6989e21))


### Documentation

* correct statements that do not match the product (claims pass) ([#1059](https://github.com/getexperimently/experimently/issues/1059)) ([05dfd2f](https://github.com/getexperimently/experimently/commit/05dfd2f96258a3447ad9e95f4af75422803ca035))

## [0.26.2](https://github.com/getexperimently/experimently/compare/v0.26.1...v0.26.2) (2026-10-07)


### Bug Fixes

* **ai:** AI design and results interpretation stop after 30 seconds and have their own rate limit ([#1043](https://github.com/getexperimently/experimently/issues/1043)) ([5460961](https://github.com/getexperimently/experimently/commit/5460961b619820fc20ec568943ca5493c9757350))
* **api:** apply one request body size limit (5 MiB, 413) to every route ([#1052](https://github.com/getexperimently/experimently/issues/1052)) ([9ff5466](https://github.com/getexperimently/experimently/commit/9ff546619bf3ab09aaf90fc986f2177346e446c7))

## [0.26.1](https://github.com/getexperimently/experimently/compare/v0.26.0...v0.26.1) (2026-10-07)


### Bug Fixes

* **api:** an API-key request keeps its database connection after recording the key's use ([#1036](https://github.com/getexperimently/experimently/issues/1036)) ([013b8be](https://github.com/getexperimently/experimently/commit/013b8beb736c62381b9d4d47ae35d1c600360521))

## [0.26.0](https://github.com/getexperimently/experimently/compare/v0.25.4...v0.26.0) (2026-10-07)


### Features

* **runbooks:** a tested script points the application at a restored database ([#1017](https://github.com/getexperimently/experimently/issues/1017)) ([79ed116](https://github.com/getexperimently/experimently/commit/79ed116943956810421c9f52897efe69f78344ea))


### Bug Fixes

* **api:** health checks and the results cache stop holding the API when Redis is down ([#1023](https://github.com/getexperimently/experimently/issues/1023)) ([8dc3d68](https://github.com/getexperimently/experimently/commit/8dc3d68b21741feecd9c570c439877a73ba3e9f4))
* **dashboard:** grey text meets the contrast minimum, and the nightly browser suite stops hiding failures ([#1015](https://github.com/getexperimently/experimently/issues/1015)) ([b61fe43](https://github.com/getexperimently/experimently/commit/b61fe43d14d9358fe550246bc08cdc54d5549f08))
* **dashboard:** the power calculator's fields and figures have accessible names ([#1031](https://github.com/getexperimently/experimently/issues/1031)) ([e4ea52d](https://github.com/getexperimently/experimently/commit/e4ea52d15abfcaf2314f07feae8764d2ef49865a))
* **tracking:** concurrent first assignments for one user on different processes answer the stored assignment ([#1033](https://github.com/getexperimently/experimently/issues/1033)) ([91ccdbc](https://github.com/getexperimently/experimently/commit/91ccdbcd78ed763d542e07fc8bdb4617c8707451))


### Documentation

* **runbooks:** key rotation and the database restore step say what works ([#1012](https://github.com/getexperimently/experimently/issues/1012)) ([0ea49d4](https://github.com/getexperimently/experimently/commit/0ea49d42ffcf5f7a9aaef07ff34a560272f3642b))

## [0.25.4](https://github.com/getexperimently/experimently/compare/v0.25.3...v0.25.4) (2026-10-06)


### Bug Fixes

* **power:** planning advice is always the built-in advice ([#1011](https://github.com/getexperimently/experimently/issues/1011)) ([4c54916](https://github.com/getexperimently/experimently/commit/4c54916f5af162eb4103d197146d0700a9006e81))
* **tracking:** an event naming an id that does not exist answers 404, not 500 ([#1010](https://github.com/getexperimently/experimently/issues/1010)) ([7e78203](https://github.com/getexperimently/experimently/commit/7e782033d361e3ff2ba68708d0aaf7586ca87c06))

## [0.25.3](https://github.com/getexperimently/experimently/compare/v0.25.2...v0.25.3) (2026-10-06)


### Bug Fixes

* **ci:** the weekly load test seeds what it calls and records every request ([#992](https://github.com/getexperimently/experimently/issues/992)) ([1a2028a](https://github.com/getexperimently/experimently/commit/1a2028ae686b0d79c6ae04af6ff682422bc5f1e2))
* **power:** very large integers are refused with 422, not 500 ([#1005](https://github.com/getexperimently/experimently/issues/1005)) ([023fabf](https://github.com/getexperimently/experimently/commit/023fabfe14fa4068c169421ffd3089b5f4401196))
* **publish-guard:** drop the stale sample-ratio claim rule ([#999](https://github.com/getexperimently/experimently/issues/999)) ([18c4b95](https://github.com/getexperimently/experimently/commit/18c4b959d88fa822682605951b601cb6174cdb4a))


### Documentation

* **frontend:** the dashboard dev server is on port 3100 ([#998](https://github.com/getexperimently/experimently/issues/998)) ([e59e058](https://github.com/getexperimently/experimently/commit/e59e058d6e7bd9ada5b1963bfa100b33b244b129))
* **infrastructure:** the network page describes the CDK stack that exists ([#997](https://github.com/getexperimently/experimently/issues/997)) ([5e97304](https://github.com/getexperimently/experimently/commit/5e97304bc1c7a075f86e619c94addeb6db849e0c))
* **integrations:** the GitHub, Salesforce and FAQ pages name the integration by type and ADMIN-only changes ([#994](https://github.com/getexperimently/experimently/issues/994)) ([6fbdbcd](https://github.com/getexperimently/experimently/commit/6fbdbcd1bc85cab23968372030a9a25c2eb9c304))

## [0.25.2](https://github.com/getexperimently/experimently/compare/v0.25.1...v0.25.2) (2026-10-06)


### Bug Fixes

* **ci:** the load-test runner fails when it measured nothing ([#981](https://github.com/getexperimently/experimently/issues/981)) ([be3e83c](https://github.com/getexperimently/experimently/commit/be3e83ca016738b879c181b2a64c0a37cdbf390d))


### Dependencies

* sharp 0.35.5 in the dashboard and both demo apps ([#988](https://github.com/getexperimently/experimently/issues/988)) ([5e8f7a6](https://github.com/getexperimently/experimently/commit/5e8f7a6e5f99cc838076d4184283f5d3c7c0f1d1))


### Documentation

* **integrations:** the secret-rotation recipe and the roles table say what the API does ([#987](https://github.com/getexperimently/experimently/issues/987)) ([c645216](https://github.com/getexperimently/experimently/commit/c6452162632beb822e712661810fdad0e95dc86a))

## [0.25.1](https://github.com/getexperimently/experimently/compare/v0.25.0...v0.25.1) (2026-10-06)


### Bug Fixes

* **experiments:** an experiment started before its scheduled start can be completed ([#980](https://github.com/getexperimently/experimently/issues/980)) ([5471d82](https://github.com/getexperimently/experimently/commit/5471d82331d4915cc31d3ff68cb9c8712c93520f))
* **experiments:** starting a draft whose end date has passed answers a clear 4xx instead of 500 ([#972](https://github.com/getexperimently/experimently/issues/972)) ([1576f69](https://github.com/getexperimently/experimently/commit/1576f6910c7333b46a5cea9012636714e6cc6281))
* **safety:** a flag's safety config refuses a null enabled or metrics, and a stored null no longer breaks its reads ([#969](https://github.com/getexperimently/experimently/issues/969)) ([c6e0f08](https://github.com/getexperimently/experimently/commit/c6e0f081d82f1a858e111c86db62aa5d8b8a71d4))

## [0.25.0](https://github.com/getexperimently/experimently/compare/v0.24.0...v0.25.0) (2026-10-06)


### ⚠ BREAKING CHANGES

* **integrations:** integration responses no longer carry the values of stored secrets. `encrypted_config` carries only the connection settings, and `stored_secrets` names the other keys. `PUT /api/v1/integrations/{integration_type}` merges `encrypted_config` key by key instead of replacing it; a key sent as `null` is removed.

### Bug Fixes

* **integrations:** integration settings no longer return stored secrets ([#968](https://github.com/getexperimently/experimently/issues/968)) ([7dda975](https://github.com/getexperimently/experimently/commit/7dda97537abac2a4d713c11811c61c60f489dc1d))

## [0.24.0](https://github.com/getexperimently/experimently/compare/v0.23.2...v0.24.0) (2026-10-06)


### Features

* **experiments:** the experiment read names its owner ([#944](https://github.com/getexperimently/experimently/issues/944)) ([3ab4d8a](https://github.com/getexperimently/experimently/commit/3ab4d8a21c632e1ddcf355bc237dcb2907b30b39))


### Bug Fixes

* **users:** removing a user's account keeps the segments and rollout schedules it created ([#946](https://github.com/getexperimently/experimently/issues/946)) ([d905fea](https://github.com/getexperimently/experimently/commit/d905feaec630ffa31e6da293b026a3515aac1bb7))


### Documentation

* **quick-start:** the from-source dashboard runs on port 3100 ([#947](https://github.com/getexperimently/experimently/issues/947)) ([91e8d30](https://github.com/getexperimently/experimently/commit/91e8d30350907b56b47a1a7b2cf2ab6d405bab0b))

## [0.23.2](https://github.com/getexperimently/experimently/compare/v0.23.1...v0.23.2) (2026-10-06)


### Bug Fixes

* **dashboard:** a flag whose rules use NOT groups is shown as stored, with an accurate note ([#940](https://github.com/getexperimently/experimently/issues/940)) ([fe7cb52](https://github.com/getexperimently/experimently/commit/fe7cb522cf025793e3f85ddde1382fdbebe2b3cb))
* **dashboard:** flag screens offer create, toggle and save only to roles that may change flags ([#934](https://github.com/getexperimently/experimently/issues/934)) ([850923f](https://github.com/getexperimently/experimently/commit/850923f2894a182f604693231b3a283fb3443fac))
* **dashboard:** skip the sequential call when it is off, point non-superusers at the API-key route, article fix ([#930](https://github.com/getexperimently/experimently/issues/930)) ([4e0c51c](https://github.com/getexperimently/experimently/commit/4e0c51c6d7b97826e322c01ae6795a57ab15853d))
* **dashboard:** the header collapses to the menu button below 1280 px ([#938](https://github.com/getexperimently/experimently/issues/938)) ([1a2d787](https://github.com/getexperimently/experimently/commit/1a2d787b416476903af553ecc1b34e5c5ffc5cd1))
* **experiments:** an experiment whose creator's account was removed still reads and lists ([#935](https://github.com/getexperimently/experimently/issues/935)) ([cd1012b](https://github.com/getexperimently/experimently/commit/cd1012b664a7ab0435a6b7e86e799f4e450185d4))
* **results:** sequential analysis compares the control against the same treatment arm on every call ([#933](https://github.com/getexperimently/experimently/issues/933)) ([44ac4f4](https://github.com/getexperimently/experimently/commit/44ac4f4b7c7a9c51f20f58b00c48a54f230c31b3))


### Dependencies

* werkzeug 3.1.9 and source-map-js 1.2.2 in the shipped closures; a dated exception for python-jose in the test closure ([#932](https://github.com/getexperimently/experimently/issues/932)) ([ce3b7c8](https://github.com/getexperimently/experimently/commit/ce3b7c8939f490e0f656afb978e7a6614d3f8e3e))


### Documentation

* **bayesian:** the credible interval is equal-tailed ([#931](https://github.com/getexperimently/experimently/issues/931)) ([97e159a](https://github.com/getexperimently/experimently/commit/97e159ac486029d631629d56429a7aa471e3342e))

## [0.23.1](https://github.com/getexperimently/experimently/compare/v0.23.0...v0.23.1) (2026-10-05)


### Bug Fixes

* **dashboard:** the Audit Log page opens for every role the audit API serves ([#925](https://github.com/getexperimently/experimently/issues/925)) ([e4fcf3e](https://github.com/getexperimently/experimently/commit/e4fcf3e00aed41c735a524d3dda732c71ad23401))
* **results:** the results response carries the sequential block when sequential testing is enabled ([#928](https://github.com/getexperimently/experimently/issues/928)) ([4001db7](https://github.com/getexperimently/experimently/commit/4001db7e9e2f4bc3b702dcaac9414f1d1e478f58))


### Documentation

* **rbac:** the role tables say which actions need a superuser ([#924](https://github.com/getexperimently/experimently/issues/924)) ([242fd79](https://github.com/getexperimently/experimently/commit/242fd796c2292578c6ccffd29d725fb37403d444))

## [0.23.0](https://github.com/getexperimently/experimently/compare/v0.22.1...v0.23.0) (2026-10-05)


### Features

* **dashboard:** a page to change your own password ([#912](https://github.com/getexperimently/experimently/issues/912)) ([ba93aab](https://github.com/getexperimently/experimently/commit/ba93aabc42173d5ef414fab22c9ecb91e5fbfdb8))
* **warehouse:** BigQuery is available, after a passing check against a real account ([#906](https://github.com/getexperimently/experimently/issues/906)) ([bc977ff](https://github.com/getexperimently/experimently/commit/bc977ff6109986f0aa558411e514de7c19ed04f4))


### Bug Fixes

* **api:** the API reference pages render (/api/v1/docs, /api/v1/redoc) ([#911](https://github.com/getexperimently/experimently/issues/911)) ([b401db1](https://github.com/getexperimently/experimently/commit/b401db1314501546b7075333228fd511d6819bb3))
* **flags:** deleting a feature flag keeps its events ([#907](https://github.com/getexperimently/experimently/issues/907)) ([bcb6c3c](https://github.com/getexperimently/experimently/commit/bcb6c3c2a11f4d03d4e06e1c572ba8c3f0ad504c))
* **holdout:** holdout and exclusion-group admin routes accept ADMIN only, as documented ([#910](https://github.com/getexperimently/experimently/issues/910)) ([6cf1bc3](https://github.com/getexperimently/experimently/commit/6cf1bc35a1b9bf78f32bc8bb485d0047db726880))
* **results:** the sequential interval keeps its coverage when arms are split unequally ([#913](https://github.com/getexperimently/experimently/issues/913)) ([06d91a7](https://github.com/getexperimently/experimently/commit/06d91a71768603d4514b947e790af88695237939))
* **targeting:** a missing attribute makes only its own condition false on experiments ([#914](https://github.com/getexperimently/experimently/issues/914)) ([8512163](https://github.com/getexperimently/experimently/commit/851216319ea6afc44553f3eacc09673b7d174be0))

## [0.22.1](https://github.com/getexperimently/experimently/compare/v0.22.0...v0.22.1) (2026-10-05)


### Bug Fixes

* **warehouse:** BigQuery accepts the analysis query (AVG names its column) ([#901](https://github.com/getexperimently/experimently/issues/901)) ([1d9c557](https://github.com/getexperimently/experimently/commit/1d9c557ec529f731b4f90d057c48c85741fd5de4))

## [0.22.0](https://github.com/getexperimently/experimently/compare/v0.21.0...v0.22.0) (2026-10-05)


### Features

* **audit:** a Cognito sign-in is recorded ([#895](https://github.com/getexperimently/experimently/issues/895)) ([708d4e8](https://github.com/getexperimently/experimently/commit/708d4e836a8295b85c1e658bc8b645cc227dcbf6))
* **audit:** module changes are recorded: roles, workspace members, SSO sign-in and accounts ([#884](https://github.com/getexperimently/experimently/issues/884)) ([3c4fd48](https://github.com/getexperimently/experimently/commit/3c4fd486eb1a8770718ca00cb37a394a051e092c))
* **dashboard:** a bandit experiment's page shows its current traffic weights ([#885](https://github.com/getexperimently/experimently/issues/885)) ([7051cb7](https://github.com/getexperimently/experimently/commit/7051cb7611c5ac3de79198cabaf4675c6035d749))
* **dashboard:** a Segments page, CSV upload of user ids, and a segment picker in targeting rules ([#881](https://github.com/getexperimently/experimently/issues/881)) ([e92e43c](https://github.com/getexperimently/experimently/commit/e92e43c438738121d30e8a4889083643ef956094))
* **dashboard:** clone an experiment, and edit or delete a draft ([#890](https://github.com/getexperimently/experimently/issues/890)) ([c804bdc](https://github.com/getexperimently/experimently/commit/c804bdc31fceb14cb57a0c3240571934d62efa6d))
* **dashboard:** results show the sample-ratio check and the Bayesian analysis ([#887](https://github.com/getexperimently/experimently/issues/887)) ([54fcfb6](https://github.com/getexperimently/experimently/commit/54fcfb6e1d1d1f4a676f40b45ed3c492855b4a9b))
* **dashboard:** set each variant's configuration, and turn on Bayesian analysis, when creating an experiment ([#882](https://github.com/getexperimently/experimently/issues/882)) ([b057fa1](https://github.com/getexperimently/experimently/commit/b057fa117b1c54ecd1b0fba2c0759fd8083545f4))
* **deploy:** a rollback ends with one verdict line, chosen by a written precedence table ([#875](https://github.com/getexperimently/experimently/issues/875)) ([2988c8a](https://github.com/getexperimently/experimently/commit/2988c8a50ed9829ba88edbf707b3f118c0eed8d5))
* **holdout:** results for a holdout (beta) ([#866](https://github.com/getexperimently/experimently/issues/866)) ([a3f04eb](https://github.com/getexperimently/experimently/commit/a3f04eb313d3995800176fa618c483113a2b48c3))
* **interactions:** remove GET /interactions/{a}/{b}/novelty, which never computed a result; novelty detection is not offered ([ee1d2e1](https://github.com/getexperimently/experimently/commit/ee1d2e15e1e5f6ea4489d9fa855158056286ceb3))
* **interactions:** test whether two overlapping experiments' effects interact (beta) ([ee1d2e1](https://github.com/getexperimently/experimently/commit/ee1d2e15e1e5f6ea4489d9fa855158056286ceb3))
* **site:** the footer names who built it and links the repository ([#867](https://github.com/getexperimently/experimently/issues/867)) ([ed3e4aa](https://github.com/getexperimently/experimently/commit/ed3e4aa36f914035fe1cca1231bd4b5cb355c4e1))
* **targeting:** flags and experiments can target a segment ([#871](https://github.com/getexperimently/experimently/issues/871)) ([6d4c7c3](https://github.com/getexperimently/experimently/commit/6d4c7c34befafdd9c77596f6336a1403c9dc1d95))
* **warehouse:** Snowflake is available, after a passing check against a real account ([#877](https://github.com/getexperimently/experimently/issues/877)) ([290f0aa](https://github.com/getexperimently/experimently/commit/290f0aac2a11e47f9a7595f962b86302a1a45d50))


### Bug Fixes

* **results:** the recommendation is INCONCLUSIVE when the sample-ratio check fails ([#883](https://github.com/getexperimently/experimently/issues/883)) ([6c6ec1d](https://github.com/getexperimently/experimently/commit/6c6ec1dda29bba66c212445e693d1a8ebad55a16))
* **warehouse:** VIEWER no longer reads warehouse analyses or previews (D50) ([#886](https://github.com/getexperimently/experimently/issues/886)) ([0a5ba71](https://github.com/getexperimently/experimently/commit/0a5ba711df457d3ccd022c90d1293b59d6f1fdd7))


### Documentation

* **dashboard:** one table says what the dashboard does and what is API-only, and a check keeps it true ([#889](https://github.com/getexperimently/experimently/issues/889)) ([781c2d9](https://github.com/getexperimently/experimently/commit/781c2d9b1d6c857068ca6707fa2b1cd87739eab3))
* **guide:** ADMIN and DEVELOPER may schedule and delete any experiment ([#878](https://github.com/getexperimently/experimently/issues/878)) ([0c56351](https://github.com/getexperimently/experimently/commit/0c56351794958ef49a792408719797a32baa59cb))
* **rbac:** custom roles and direct grants are stored and shown; no permission check reads them yet ([#893](https://github.com/getexperimently/experimently/issues/893)) ([d7e4c03](https://github.com/getexperimently/experimently/commit/d7e4c036fc6cfb350a355cfb7110ff010f5c234b))
* **sdk:** the JavaScript SDK installs from npm ([#868](https://github.com/getexperimently/experimently/issues/868)) ([a900cce](https://github.com/getexperimently/experimently/commit/a900ccec4deecb2d2f3089d36e998f46791c546b))
* **sdk:** the OpenFeature provider's README says it is not on npm yet ([#879](https://github.com/getexperimently/experimently/issues/879)) ([02acfcc](https://github.com/getexperimently/experimently/commit/02acfcc293114f5d1e92bcf2282fc1978ba43c46))

## [0.21.0](https://github.com/getexperimently/experimently/compare/v0.20.0...v0.21.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* **results:** `GET /results/{id}/cuped` uses each user's own events in the `covariate_lookback_days` (default 7) before their assignment as the covariate, instead of their position in the order of assignment, so `theta`, `variance_reduction_pct` and every `adjusted_*` value change for experiments set to `cuped` or `cuped_plus`. `metrics` has one entry per metric and treatment (`variant_id`, `variant_name`) instead of one for the first treatment; intervals use the experiment's `confidence_level`, and `corrected_p_value` applies its `correction_method`. A metric that cannot be computed is listed with `unavailable_reason` instead of being left out. `none` numbers are unchanged apart from the confidence level; `winsorization` on a conversion metric is listed with `winsorization_needs_mean_metric` instead of numbers that clipped every conversion to 0 below a 1% rate.

### Features

* **audit:** automatic changes record who made them: the schedulers, the safety monitor and Cognito sign-in ([#851](https://github.com/getexperimently/experimently/issues/851)) ([010d314](https://github.com/getexperimently/experimently/commit/010d314f39afdf305a25bf878edc2b61971748b9))
* **audit:** export the audit log as CSV or JSON, and label, filter and download it on the dashboard ([#861](https://github.com/getexperimently/experimently/issues/861)) ([c64ad44](https://github.com/getexperimently/experimently/commit/c64ad44e16073966c877c21db9ab3993bc0f55b2))
* **deploy:** api_serving.py --explain names why it answered as it did ([#862](https://github.com/getexperimently/experimently/issues/862)) ([23a92c6](https://github.com/getexperimently/experimently/commit/23a92c67ee953a4b7bf5aa997d5fa9da81b54616))
* **deploy:** the rollback's stop step records what it stopped and how its wait ended ([#864](https://github.com/getexperimently/experimently/issues/864)) ([45523d1](https://github.com/getexperimently/experimently/commit/45523d13dea4dfa90cf54022344e644c53b26d5c))
* **results:** CUPED adjusts for each user's own events before assignment ([#856](https://github.com/getexperimently/experimently/issues/856)) ([bb2f432](https://github.com/getexperimently/experimently/commit/bb2f4322bdbef82a14294cbd7739dbb197cd8928))
* **segments:** a segment can be a list of user ids, with routes to add and remove members ([#858](https://github.com/getexperimently/experimently/issues/858)) ([756885e](https://github.com/getexperimently/experimently/commit/756885e9de204cd46bc7fab2b1ba88d685fd9de4))


### Bug Fixes

* **interactions:** /scan answers 500 when its database reads fail ([#857](https://github.com/getexperimently/experimently/issues/857)) ([75dd8c1](https://github.com/getexperimently/experimently/commit/75dd8c1717c865fcadaa834cba9da97808c435ad))
* **warehouse:** read real Snowflake answers (Z offset, SHOW COLUMNS null?) ([#863](https://github.com/getexperimently/experimently/issues/863)) ([3d8a041](https://github.com/getexperimently/experimently/commit/3d8a041ba19210a3d73f1489b03d4b40d902c2b2))


### Documentation

* **sdk:** the Python SDK installs from PyPI ([#865](https://github.com/getexperimently/experimently/issues/865)) ([ba721e5](https://github.com/getexperimently/experimently/commit/ba721e5ca1bd12bb38a5bae042d8aae37784484d))

## [0.20.0](https://github.com/getexperimently/experimently/compare/v0.19.0...v0.20.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* **holdout:** the stable `PUT /api/v1/holdout/{holdout_id}` now refuses, with 422, a `holdout_percentage` different from the stored one once the holdout has been active (the same value is still accepted). It also refuses, with 422, `is_active: true` on a holdout that has been deactivated. `POST /api/v1/holdout` with `is_active: true` now deactivates the holdout that was active. A concurrent activation that the database's one-active index refuses answers 409. Accepted pre-launch under D30 and D48, on the T80 precedent (T126).

### Features

* **audit:** every core route that changes something records it in the audit log ([#846](https://github.com/getexperimently/experimently/issues/846)) ([9ea0248](https://github.com/getexperimently/experimently/commit/9ea0248d34ec5a67662ad192b4896f6c9602e457))
* **holdout:** record who each holdout covers, and fix its percentage once it is active ([#844](https://github.com/getexperimently/experimently/issues/844)) ([1ea1874](https://github.com/getexperimently/experimently/commit/1ea1874a270d34bc3e3f3bae9368672e9fc337ad))
* **tracking:** accept events that name no experiment or flag, as pre-experiment history ([#850](https://github.com/getexperimently/experimently/issues/850)) ([a308702](https://github.com/getexperimently/experimently/commit/a3087026e6fd955b3399a839517418d625c72f4b))
* **tracking:** assign up to 1,000 users to an experiment in one call ([#849](https://github.com/getexperimently/experimently/issues/849)) ([1c76c0d](https://github.com/getexperimently/experimently/commit/1c76c0d785c3dbfa2dab8f6426a5e7af176f1158))

## [0.19.0](https://github.com/getexperimently/experimently/compare/v0.18.0...v0.19.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* **experiments:** each experiment stores a `correction_method` and a `confidence_level`, and results for experiments with several treatments now use the stored correction: Benjamini-Hochberg at 0.95 unless an experiment is created with others. Existing experiments are backfilled to Benjamini-Hochberg at 0.95. `GET /results/{id}?correction_method=none` shows the earlier, uncorrected numbers. Both fields are locked once an experiment leaves draft, for every role. `adjusted_p_value` is now filled in (equal to `p_value`) for experiments with one treatment. The data export and the report follow the stored setting. CUPED and sequential testing do not follow the stored level.
* **segments:** segment rules must use the targeting rule format (`{"logical_operator", "groups": [{"conditions": [...]}]}`). The old `{"operator", "conditions"}` segment format is refused with 422 on `POST /api/v1/segments`, `PUT /api/v1/segments/{id}` and preview, and `POST /api/v1/segments/{id}/evaluate` answers 409 for a segment stored in that format (bulk-evaluate answers `false`). `{segment_id}` path parameters must be UUIDs.
* **workspaces:** the workspace API-key routes are removed and answer 404 (platform API keys are unchanged); workspace create and update refuse `plan` with 422, and workspace responses no longer carry plan limits or counts.

### Features

* **dashboard:** set and see each experiment's confidence level and correction ([#845](https://github.com/getexperimently/experimently/issues/845)) ([b7e4621](https://github.com/getexperimently/experimently/commit/b7e46216c299f0b56eaa398e4802b9b7db67a4c5))
* **experiments:** each experiment stores its correction method and confidence level (Benjamini-Hochberg, 95% by default) ([#843](https://github.com/getexperimently/experimently/issues/843)) ([f4bd9ea](https://github.com/getexperimently/experimently/commit/f4bd9eac5d929aac821311b2c8966de1265b8b57))
* **workspaces:** remove workspace API keys and plan limits ([#829](https://github.com/getexperimently/experimently/issues/829)) ([c3320b1](https://github.com/getexperimently/experimently/commit/c3320b18b22fd140ec6d192024f000a55cfb2196))


### Bug Fixes

* **audit:** flag status changes answer 200 and keep their audit entry when the audit write fails ([#841](https://github.com/getexperimently/experimently/issues/841)) ([2cc53d1](https://github.com/getexperimently/experimently/commit/2cc53d1257330a0d15cea019dd37b0216fbc15ee))
* **deploy:** the rollback verify step reads the active task set's own counts ([#833](https://github.com/getexperimently/experimently/issues/833)) ([da74042](https://github.com/getexperimently/experimently/commit/da74042442ca5450e287816c24bd168feee7cf33))
* **segments:** segment rules use the targeting rule format and are checked when saved ([#840](https://github.com/getexperimently/experimently/issues/840)) ([f86a004](https://github.com/getexperimently/experimently/commit/f86a004fdb861d1ae4a3924fa2d9c556fb5c6fee))
* **site:** the marketing homepage shows a contact address, and a privacy page exists ([#824](https://github.com/getexperimently/experimently/issues/824)) ([7a371d9](https://github.com/getexperimently/experimently/commit/7a371d92fa0e89e0d0a384519b80ef6d5a3c0fd9))


### Documentation

* **api:** the 429 text and the assign response match what the API sends ([#832](https://github.com/getexperimently/experimently/issues/832)) ([f852d43](https://github.com/getexperimently/experimently/commit/f852d43db966133b1f57f7ae93ea0420a56bf057))
* **demo:** the audit page claims only what it records ([#839](https://github.com/getexperimently/experimently/issues/839)) ([ee013fc](https://github.com/getexperimently/experimently/commit/ee013fc0210da31742352a2f13bafe755f8a5d24))
* **deploy:** the API's running counts are the PRIMARY task set's own ([#842](https://github.com/getexperimently/experimently/issues/842)) ([136e3de](https://github.com/getexperimently/experimently/commit/136e3deb5c1151080b9475a53515a9395df6ad0d))
* **holdout:** say what a global holdout does today ([#836](https://github.com/getexperimently/experimently/issues/836)) ([e21327f](https://github.com/getexperimently/experimently/commit/e21327f4ba47cd09861dd6f05a6772e084b53bd5))

## [0.18.0](https://github.com/getexperimently/experimently/compare/v0.17.0...v0.18.0) (2026-10-04)


### ⚠ BREAKING CHANGES

* **etl:** POST /api/v1/etl/partitions/add answers 500 when Glue refuses to read the table or register the partitions, 404 "Glue table not found" when the configured table is not in the catalog, and 422 for a date that is not YYYY-MM-DD; it previously answered 201.
* **api:** GET /api/v1/edge/bootstrap and GET /api/v1/openfeature/flags are removed and answer 404. Use GET /api/v1/sdk/ruleset (an API key with the sdk:ruleset scope) for server-side local evaluation, or GET /api/v1/feature-flags/evaluate/{flag_key}; experiments: POST /api/v1/tracking/assign.
* **api:** feature-flag targeting rules refuse unknown keys at every level ([#747](https://github.com/getexperimently/experimently/issues/747))

### Features

* **api:** remove the deprecated edge bootstrap and OpenFeature flag listings ([#770](https://github.com/getexperimently/experimently/issues/770)) ([ca9c05a](https://github.com/getexperimently/experimently/commit/ca9c05a66b2b95466c12d6f5d55f6a16da8a92ba))
* **deploy:** the API canary holds 10% of traffic for 15 minutes before the full shift ([#796](https://github.com/getexperimently/experimently/issues/796)) ([e7e85ad](https://github.com/getexperimently/experimently/commit/e7e85adbea687a94728f985b8b45a5a4e5b0a739))
* **deploy:** warn when the deployment group's config differs from the stack's ([#806](https://github.com/getexperimently/experimently/issues/806)) ([74b2461](https://github.com/getexperimently/experimently/commit/74b24616c2157234083803656370e7fc9b1bb544))


### Bug Fixes

* **api:** feature-flag targeting rules refuse unknown keys at every level ([#747](https://github.com/getexperimently/experimently/issues/747)) ([6480426](https://github.com/getexperimently/experimently/commit/6480426f4104b4ed021c4d10343097789f5065d3))
* **api:** the rate limiter goes back to Redis after an outage ([#813](https://github.com/getexperimently/experimently/issues/813)) ([134b108](https://github.com/getexperimently/experimently/commit/134b108439c9578b65efec72fe8b8e097ec2af8b))
* **api:** user fields longer than their columns answer 422 ([#753](https://github.com/getexperimently/experimently/issues/753)) ([1c746ae](https://github.com/getexperimently/experimently/commit/1c746aeb2730a83709ad11bf0d749379ead86aa7))
* **auth:** local sign-in matches the email address whatever its letter case ([#745](https://github.com/getexperimently/experimently/issues/745)) ([873529c](https://github.com/getexperimently/experimently/commit/873529c02cb194a4ea2718545d0a9aa87d9a2693))
* **ci:** the chart upgrade test falls back to the previous release while the newest one's images are publishing ([#762](https://github.com/getexperimently/experimently/issues/762)) ([4bfc5a2](https://github.com/getexperimently/experimently/commit/4bfc5a28d2bd8b1b37adbddf6a67207185b38b6b))
* **deploy:** a rollback's result reports what is serving when its own steps did not finish ([#766](https://github.com/getexperimently/experimently/issues/766)) ([2ed2e94](https://github.com/getexperimently/experimently/commit/2ed2e9464e5ae229f5577cdc8b4e434e9f079f9a))
* **deploy:** after stopping a deployment, the rollback waits for CodeDeploy's own revert before creating its own ([#797](https://github.com/getexperimently/experimently/issues/797)) ([2fe9da1](https://github.com/getexperimently/experimently/commit/2fe9da1e0e725d867bef4d9e586ed3893c320032))
* **deploy:** the CodeDeploy alarm override carries an alarm list ([#781](https://github.com/getexperimently/experimently/issues/781)) ([97343e7](https://github.com/getexperimently/experimently/commit/97343e70bd94b7112d5f51ccc004c57481afdbc8))
* **deploy:** the deploy policy grants the tagging that a pre-migration snapshot needs ([#746](https://github.com/getexperimently/experimently/issues/746)) ([8b835fa](https://github.com/getexperimently/experimently/commit/8b835fa19ff2911325b68c91bddd0b00b2228d7c))
* **deploy:** the migration workflow refuses relative and whole-graph targets ([#764](https://github.com/getexperimently/experimently/issues/764)) ([3b7655d](https://github.com/getexperimently/experimently/commit/3b7655d15b22e4d22b048308e479e0a56ef889a1))
* **deps:** build-only CSS tooling is a dev dependency, so the production audit reads what ships ([#757](https://github.com/getexperimently/experimently/issues/757)) ([d997866](https://github.com/getexperimently/experimently/commit/d99786662606184e7fac2a8a19bbefa4c62b1db1))
* **etl:** adding partitions reports a refused catalog write instead of answering 201 ([#769](https://github.com/getexperimently/experimently/issues/769)) ([7d565b8](https://github.com/getexperimently/experimently/commit/7d565b8ae64138891c7a363a4a2e7879af056b32))
* **infra:** the deploy policy allows the CodeDeploy revision lookup a rollback needs ([#756](https://github.com/getexperimently/experimently/issues/756)) ([5b48b76](https://github.com/getexperimently/experimently/commit/5b48b7656bc83292f7d256e1ccbaf8d20cbe3659))
* **infra:** the load balancer keeps its route to the API tasks when green is live ([76b14a8](https://github.com/getexperimently/experimently/commit/76b14a86a54138fa7e6d7f6e898f24c36d23cf0c))
* **sdk:** the OpenFeature provider publishes with an npm range for the JS SDK ([#778](https://github.com/getexperimently/experimently/issues/778)) ([998e84b](https://github.com/getexperimently/experimently/commit/998e84b88fa6e95abb6f4630acb2a2b414996f3b))
* **sdk:** the OpenFeature providers are versioned 0.1.0 like the SDKs they wrap ([#751](https://github.com/getexperimently/experimently/issues/751)) ([0789d9f](https://github.com/getexperimently/experimently/commit/0789d9f829c37e5569c90bf3f15eacd1c2a0217b))
* **site:** the homepage and docs hub describe what ships today ([#771](https://github.com/getexperimently/experimently/issues/771)) ([ce3ab0c](https://github.com/getexperimently/experimently/commit/ce3ab0c9586a45ccd5fac5cca68deca9fdd57c95))


### Documentation

* **auth:** the user guide describes how a password is actually reset ([#765](https://github.com/getexperimently/experimently/issues/765)) ([fd522c4](https://github.com/getexperimently/experimently/commit/fd522c459e45fe233c397f6069842619c7127bd8))
* **claude:** release, release-PR, rollback, mypy and URL notes match the repo ([#793](https://github.com/getexperimently/experimently/issues/793)) ([0d7a34c](https://github.com/getexperimently/experimently/commit/0d7a34c5a9258bc0209500b7858bd3e322abf3cd))
* **deploy:** preview a stack deploy with the same pins, and stop if it touches an ingress or egress rule ([#804](https://github.com/getexperimently/experimently/issues/804)) ([7779b17](https://github.com/getexperimently/experimently/commit/7779b172df1b27864c15d2b2499df5afb52fb712))
* **deploy:** secret rotation and the restore restart use CodeDeploy, which controls the API service ([#812](https://github.com/getexperimently/experimently/issues/812)) ([19ecfdb](https://github.com/getexperimently/experimently/commit/19ecfdbe564435ad9bd5664e7a5354a7fe42d887))
* **deploy:** undo a migration before rolling the API back, and say there is no supported downgrade after ([#763](https://github.com/getexperimently/experimently/issues/763)) ([f13a7f3](https://github.com/getexperimently/experimently/commit/f13a7f3198c3f8073ac61209dbcf9d2d599b2475))
* rollback and restore wording, the issue chooser link, and three statements match what runs ([#803](https://github.com/getexperimently/experimently/issues/803)) ([c75ec3a](https://github.com/getexperimently/experimently/commit/c75ec3a0a920b77589a2e2480719df89ffa0c683))
* SDK versions, CI coverage, DCO, the API start command and the warehouse routes match the code ([#791](https://github.com/getexperimently/experimently/issues/791)) ([3f98293](https://github.com/getexperimently/experimently/commit/3f98293624f121abb4aacd246b1337fc63c0e833))
* **self-hosting:** point the hostname at the load balancer after cdk deploy ([#752](https://github.com/getexperimently/experimently/issues/752)) ([fe38c48](https://github.com/getexperimently/experimently/commit/fe38c483c80d8d4c1c9206faa4344039110a69b4))

## [0.17.0](https://github.com/getexperimently/experimently/compare/v0.16.2...v0.17.0) (2026-10-02)


### ⚠ BREAKING CHANGES

* **api:** feature-flag targeting rules are validated when saved ([#743](https://github.com/getexperimently/experimently/issues/743))
* **flags:** a legacy targeting condition with an operator outside eq/ne/gt/lt/contains/in no longer matches ([#740](https://github.com/getexperimently/experimently/issues/740))
* **safety:** A safety rollback to 0% now turns the flag off for every user, including users matched by a targeting rule, and pauses the flag's rollout schedule. A rollback to 1–100% still lowers only the global rollout. This supersedes the #706 note that rule-matched users keep the flag.
* **events:** event times stored with a non-UTC offset are rewritten to the same instant in UTC (+00:00). The downgrade cannot restore the original offsets, so take a snapshot before upgrading. Do not kill a long-running migration: it commits batch by batch and the next upgrade resumes it. A converting user's first-conversion day in the daily results can move by one day; totals do not change.
* **safety:** rollback_percentage on the safety config and the rollback route's percentage parameter accept 0–100; other values now answer 422. A stored value outside that range is clamped when used.
* **api:** During a concurrent change by another administrator, PUT /api/v1/admin/users/{id}, PUT /api/v1/users/{id}, both DELETE routes and PATCH /api/v1/admin/users/{id} can answer 400 "Inactive user" or 403 "Not enough permissions" instead of 200/204. A database lock wait on these routes is bounded; a request that waits longer answers 500.
* **api:** an archived feature flag can no longer be turned on directly. `PUT /api/v1/feature-flags/{id}` with `is_active: true`, `POST /api/v1/feature-flags/{id}/activate`, `POST /api/v1/feature-flags/{id}/enable` and `POST /api/v1/feature-flags/{id}/toggle` answered 200 and made an archived flag ACTIVE. They now answer 400 with the detail "This flag is archived. Unarchive it before turning it on." and leave the flag archived. `POST /api/v1/feature-flags/bulk-toggle` with `enable` reports an archived flag with `success: false` and that sentence as its error, and processes the other flags. `POST /api/v1/feature-flags/{id}/deactivate`, `/disable` and bulk-toggle `disable` used to move an archived flag to INACTIVE; they now answer 200 and leave it ARCHIVED. The way out is the new beta route `POST /api/v1/feature-flags/{id}/unarchive`, which moves an archived flag to INACTIVE.
* **api:** PUT /api/v1/admin/users/{id} and PUT /api/v1/users/{id} refuse, with 400, a request that removes the caller's own superuser access or deactivates the caller's own account. Resending the stored values is unchanged.
* **api:** a feature flag created without `is_active` is now off; send `"is_active": true` to create it on. Flag create and update refuse unknown fields with 422, refuse an explicit null on `key`, `name`, `is_active`, `rollout_percentage` and `default_value`, and refuse a `status` that differs from the flag's. `default_value` accepts only `false`; `true` answers 422. Flag responses no longer carry `rules` (use `targeting_rules`), `variants`, `metrics` or `last_evaluated`, and `owner_id` is null rather than the string `"None"` when the flag has no owner. A safety rollback still lowers only the global rollout percentage: users matched by a targeting rule keep the flag ([#629](https://github.com/getexperimently/experimently/issues/629)).
* **auth:** under AUTH_PROVIDER=cognito, POST /api/v1/auth/signup and /api/v1/auth/confirm answer 404 unless COGNITO_SELF_SIGNUP_ENABLED=true.
* **results:** on GET /api/v1/results/{experiment_id}/sample-size, `required_sample_size_per_variant`, `achieved_power` and `baseline_rate` may now be null (200 with `unavailable_reason` when there is nothing to plan from). When `baseline_conversion_rate` is omitted the plan now starts from the control variant's observed rate instead of a fixed 0.1, and `current_sample_size_per_variant` is the smallest variant instead of the total divided by two. `SampleSizeResult` gains the required fields `alpha` and `comparisons`, and `guide_only_reasons` among the new optional ones.
* **auth:** under AUTH_PROVIDER=cognito, a sign-in is linked to its account by the Cognito user ID, stored as users.external_id = "cognito:<sub>". An account that has the Cognito username but is not linked is not used: this covers accounts created by earlier Cognito sign-ins, accounts with a password on the platform, and accounts linked to another identity. Until an administrator links it (docs/cognito_integration.md, "Linking an existing account"), the sign-in answers 401. A first sign-in from an identity with no email address, or with an address another account already has in any letter case, is refused. Roles come from the groups in the user's access token (the cognito:groups claim), so a group change takes effect at the user's next access token. ```
* **auth:** COGNITO_USER_POOL_ID and COGNITO_CLIENT_ID are both required under AUTH_PROVIDER=cognito; with either unset every sign-in is refused. A token issued to a different app client is refused.
* **users:** an upgrade refuses while two accounts' email addresses differ only in letter case. Nothing is changed; resolve the accounts it names by id with docs/self-hosting/migrations.md#email-addresses-that-differ-only-in-case, then run the upgrade again.
* **experiments:** PUT /api/v1/experiments/{id} answers 400 instead of 403 when the experiment's state does not allow the change; 403 now means only that the caller's role may not update experiments. `schedule` on PUT /api/v1/experiments/{id} is refused with 422 whatever its value; schedule an experiment with PUT /api/v1/experiments/{id}/schedule.
* **users:** POST /api/v1/users/, PUT /api/v1/users/{id} and PUT /api/v1/admin/users/{id} answer 409 "Email already registered" when another account holds the address in any letter case (previously a case variant was accepted).
* **experiments:** DELETE /api/v1/experiments/{id} on a non-DRAFT experiment answers 400 (was 403), same detail; a caller without permission still gets 403.
* **users:** UserResponse.email may be null (GET/PUT /api/v1/users/{id}, GET /api/v1/users/, GET /api/v1/users/me, GET /api/v1/admin/users, GET/PUT /api/v1/admin/users/{id}).
* **experiments:** PUT /api/v1/experiments/{id}/schedule on a DRAFT experiment now keeps a start_date or end_date the request omits; send null to clear it (previously an omitted date was cleared). schedule.time_zone must be an IANA zone name of at most 64 characters, on /schedule and inside PUT /api/v1/experiments/{id}; anything else answers 422 (on PUT /experiments/{id} an unknown name was previously accepted and ignored).
* **experiments:** each experiment's partial rollout admits its own users ([#587](https://github.com/getexperimently/experimently/issues/587))
* **analysis:** `POST /api/v1/results/{experiment_id}/post-stratification` now answers 501 "not available yet" for every existing experiment (unknown experiment 404, malformed body 422, unchanged) and is marked beta.

### Features

* **api:** PATCH /api/v1/admin/users/{id} changes a user's role or active status (beta) ([#670](https://github.com/getexperimently/experimently/issues/670)) ([ba87486](https://github.com/getexperimently/experimently/commit/ba874869064c8f7cd1e5954cbcedad158ca0eae3))
* **api:** the feature-flag create and update contract: new flags start off, unknown fields answer 422, one flag response ([#706](https://github.com/getexperimently/experimently/issues/706)) ([b16cd83](https://github.com/getexperimently/experimently/commit/b16cd83770be4f60f852e971daee27ad76818348))
* **db:** feature flags store a default_value, false on every row ([#698](https://github.com/getexperimently/experimently/issues/698)) ([35facd1](https://github.com/getexperimently/experimently/commit/35facd133a15c7c64222328870e0358bb1ba82fb))
* **sdk:** the JS and Python SDKs are 0.1.0 beta and carry repository metadata ([#616](https://github.com/getexperimently/experimently/issues/616)) ([fca2ade](https://github.com/getexperimently/experimently/commit/fca2ade4c22bd00f4e56cc46c1db328e5459aed5))


### Bug Fixes

* **analysis:** post-stratification answers 501 instead of made-up numbers; event times compare in UTC ([#577](https://github.com/getexperimently/experimently/issues/577)) ([53208ff](https://github.com/getexperimently/experimently/commit/53208ff27d3f0422b6bf7d3994547a2a400f4491))
* **api:** a duplicate flag key answers 409, and the flag collection answers without a trailing slash ([#650](https://github.com/getexperimently/experimently/issues/650)) ([d4eade9](https://github.com/getexperimently/experimently/commit/d4eade9f63c7d03b0b410b339cf73290806704ea))
* **api:** a superuser cannot remove their own superuser access or deactivate themselves through PUT ([#712](https://github.com/getexperimently/experimently/issues/712)) ([f31bd84](https://github.com/getexperimently/experimently/commit/f31bd84d206c26e887741bc202bcc97d79854a5f))
* **api:** an archived flag refuses to be turned on until it is unarchived ([#716](https://github.com/getexperimently/experimently/issues/716)) ([3536b94](https://github.com/getexperimently/experimently/commit/3536b949982f50cc9ed53a96a7a6efa013e75017))
* **api:** experiment create retries a taken generated key ([#597](https://github.com/getexperimently/experimently/issues/597)) ([8651f66](https://github.com/getexperimently/experimently/commit/8651f66b6abea6274203db2cadc4575e032e404d))
* **api:** feature-flag targeting rules are validated when saved ([#743](https://github.com/getexperimently/experimently/issues/743)) ([69ab586](https://github.com/getexperimently/experimently/commit/69ab58636ea95b7058612511a0c930c229383b32))
* **api:** the admin user list filters by a search term ([#676](https://github.com/getexperimently/experimently/issues/676)) ([ded4f0f](https://github.com/getexperimently/experimently/commit/ded4f0f55207cfeb64848ef87feced9bdfd23c19))
* **api:** the flag list and detail are always read from the database ([#680](https://github.com/getexperimently/experimently/issues/680)) ([27dd7be](https://github.com/getexperimently/experimently/commit/27dd7bee91c32df57ba3ca082b150e9396046d71))
* **api:** the OpenFeature flag list no longer fails on a stored non-object targeting value ([#739](https://github.com/getexperimently/experimently/issues/739)) ([f4ef5eb](https://github.com/getexperimently/experimently/commit/f4ef5eb5dbb30747e145bbeea46ca8db1a6b9ba2))
* **api:** toggling an active flag turns it off ([#677](https://github.com/getexperimently/experimently/issues/677)) ([0632d4f](https://github.com/getexperimently/experimently/commit/0632d4f4c8b8be68ee2ac3bbb65689a91319ecce))
* **api:** two superusers acting on each other cannot leave none active ([#723](https://github.com/getexperimently/experimently/issues/723)) ([e21e336](https://github.com/getexperimently/experimently/commit/e21e336923d079f6da7866eb76d9729e0ba86615))
* **assignment:** remove the undeployed Lambda assignment copy, which did not enforce mutual exclusion or holdout ([#606](https://github.com/getexperimently/experimently/issues/606)) ([1599459](https://github.com/getexperimently/experimently/commit/1599459c95408ff8ed3c70c5b7360ef0ac3be1a8))
* **auth:** a Cognito sign-in is linked to its account by the Cognito user ID, not the username ([#683](https://github.com/getexperimently/experimently/issues/683)) ([f982dbd](https://github.com/getexperimently/experimently/commit/f982dbd093fc0bb7263171c3677bde19edfab8bc))
* **auth:** a Cognito sign-in that Cognito answers with a challenge gets 401 instead of 500 ([#701](https://github.com/getexperimently/experimently/issues/701)) ([f1b950a](https://github.com/getexperimently/experimently/commit/f1b950a37312fc606f4c56c070405f3ae39f4873))
* **auth:** Cognito sign-in accepts only access tokens issued to the configured user pool and app client ([#671](https://github.com/getexperimently/experimently/issues/671)) ([6dcc67d](https://github.com/getexperimently/experimently/commit/6dcc67d1b82848ffd973d4ff08a52330b9cde052))
* **auth:** sign-up and confirmation answer 404 under Cognito unless COGNITO_SELF_SIGNUP_ENABLED is set ([#705](https://github.com/getexperimently/experimently/issues/705)) ([a667823](https://github.com/getexperimently/experimently/commit/a6678237968c70d057abb3c0a38d124289077a7c))
* **bandit:** the PostgreSQL fallback counts converting users, as /results does ([#576](https://github.com/getexperimently/experimently/issues/576)) ([27cd938](https://github.com/getexperimently/experimently/commit/27cd938f8e9abc007301a6a67a765e831b55813e))
* **dashboard:** a failed sample-size request no longer blanks the results page, and the Overview card says what its check is ([#695](https://github.com/getexperimently/experimently/issues/695)) ([20fdc18](https://github.com/getexperimently/experimently/commit/20fdc18b6e8c130b847d719a42b9cab345100a3a))
* **dashboard:** an administrator can edit a user's role and active status ([#681](https://github.com/getexperimently/experimently/issues/681)) ([a8b62f0](https://github.com/getexperimently/experimently/commit/a8b62f00f0e99b584be11d8d6eac6ab82cd020a1))
* **dashboard:** saving a flag never erases targeting rules the editor cannot show ([#741](https://github.com/getexperimently/experimently/issues/741)) ([5664d87](https://github.com/getexperimently/experimently/commit/5664d87162b824224fe8cb9e2c923bde942b073c))
* **dashboard:** the admin user list pages and searches, and three pages send the parameters their API reads ([#679](https://github.com/getexperimently/experimently/issues/679)) ([bc51ac5](https://github.com/getexperimently/experimently/commit/bc51ac58d4d37c0ca0250a31b4259256c3e2794c))
* **dashboard:** the safety rollback dialog is keyboard-usable and the safety card shows when a flag is off ([#731](https://github.com/getexperimently/experimently/issues/731)) ([f4aa7fe](https://github.com/getexperimently/experimently/commit/f4aa7fe77019428f9fea035c30c2ceee5a3f9411))
* **deploy:** the secrets preflight checks each task definition's secret references, not names ([#643](https://github.com/getexperimently/experimently/issues/643)) ([a8d5ab9](https://github.com/getexperimently/experimently/commit/a8d5ab9ee3910afc032550d088f232f708141510))
* **deps:** THIRD_PARTY_LICENSES.md records brace-expansion 1.1.21 ([#586](https://github.com/getexperimently/experimently/issues/586)) ([d194404](https://github.com/getexperimently/experimently/commit/d194404a63f71f011e865978d6606ac421f524a4))
* **docker:** the dashboard image takes Alpine's package updates at build time ([#582](https://github.com/getexperimently/experimently/issues/582)) ([c391282](https://github.com/getexperimently/experimently/commit/c391282d325e6462ad779a746bf7954eb792c172))
* **etl:** the status routes read only the configured job and crawler names ([#661](https://github.com/getexperimently/experimently/issues/661)) ([a23880e](https://github.com/getexperimently/experimently/commit/a23880e07a30a738280ddd31b431fbb977820b62))
* **events:** stored event times are rewritten to UTC, so old and new events sort together ([#728](https://github.com/getexperimently/experimently/issues/728)) ([dc08602](https://github.com/getexperimently/experimently/commit/dc086023298d444f7fce25d4cc2441326d2dce42))
* **experiments:** a clone of an experiment with a long name is shortened to fit ([#672](https://github.com/getexperimently/experimently/issues/672)) ([2a6c728](https://github.com/getexperimently/experimently/commit/2a6c72871a6995838e4dfe37182bae90a6c14360))
* **experiments:** a cloned experiment gets its own key ([#618](https://github.com/getexperimently/experimently/issues/618)) ([cc3d98c](https://github.com/getexperimently/experimently/commit/cc3d98cd396a99d7d1538c4c69ab3059d7b50719))
* **experiments:** a cloned experiment keeps its analysis settings ([#608](https://github.com/getexperimently/experimently/issues/608)) ([47e8ae2](https://github.com/getexperimently/experimently/commit/47e8ae2e9bbbff32a73720d5a469c69999c69ee1))
* **experiments:** a schedule update keeps the fields it omits and refuses an unknown time zone ([#594](https://github.com/getexperimently/experimently/issues/594)) ([b0786ec](https://github.com/getexperimently/experimently/commit/b0786ecb4bb469671a84036662187d1a811c57af))
* **experiments:** deleting a non-draft experiment answers 400, not 403 ([#604](https://github.com/getexperimently/experimently/issues/604)) ([f7c3d06](https://github.com/getexperimently/experimently/commit/f7c3d06cf70dea9d5f524b33e61081014f6ae2bf))
* **experiments:** each experiment's partial rollout admits its own users ([#587](https://github.com/getexperimently/experimently/issues/587)) ([dfa6689](https://github.com/getexperimently/experimently/commit/dfa6689bae73c479b9bd8a917895395978018fce))
* **experiments:** PUT /experiments/{id} refuses a schedule and answers 400 when the state refuses the change ([#654](https://github.com/getexperimently/experimently/issues/654)) ([e714340](https://github.com/getexperimently/experimently/commit/e7143408e172a4db4498c94d29eebcf93052932f))
* **experiments:** sample-size routes refuse a size that is not finite with 422 ([#732](https://github.com/getexperimently/experimently/issues/732)) ([f8b27ad](https://github.com/getexperimently/experimently/commit/f8b27ad855f9006692b43df638b1d512a5326a38))
* **experiments:** the sample-size estimate is right at every significance and power the wizard offers ([#696](https://github.com/getexperimently/experimently/issues/696)) ([ea66160](https://github.com/getexperimently/experimently/commit/ea66160f1057839a3d28f80e4fd98101f5651b8b))
* **experiments:** the wizard estimate uses the same formula as the results page ([#702](https://github.com/getexperimently/experimently/issues/702)) ([dfd4b10](https://github.com/getexperimently/experimently/commit/dfd4b10cc6e5f0178fe9ab6f182c4300543e1302))
* **flags:** a legacy targeting condition with an operator outside eq/ne/gt/lt/contains/in no longer matches ([#740](https://github.com/getexperimently/experimently/issues/740)) ([eac6366](https://github.com/getexperimently/experimently/commit/eac6366006d11f7fd032628660671ade149a12d2))
* **infra:** the API task may use the Glue job, crawler and catalog it is told about ([#678](https://github.com/getexperimently/experimently/issues/678)) ([5232d69](https://github.com/getexperimently/experimently/commit/5232d699da7fce7d4cd3cd527fe10364d3008142))
* **infra:** the reference Cognito user pool accepts administrator-created users only ([#626](https://github.com/getexperimently/experimently/issues/626)) ([7ff66d4](https://github.com/getexperimently/experimently/commit/7ff66d4e1cc0b6d8266e354c0fac5731de48b998))
* **results:** a Bayesian winner needs P(best) of at least 0.975 ([#596](https://github.com/getexperimently/experimently/issues/596)) ([38c1437](https://github.com/getexperimently/experimently/commit/38c143766e0a49c847b995ef0ccf909bb03dd43b))
* **results:** intervals and significance use the requested confidence level ([#584](https://github.com/getexperimently/experimently/issues/584)) ([5e3b5cf](https://github.com/getexperimently/experimently/commit/5e3b5cf67edac5c1e889008ea86b4aacf60be192))
* **results:** results show one significance decision and no misleading units ([#583](https://github.com/getexperimently/experimently/issues/583)) ([33b021b](https://github.com/getexperimently/experimently/commit/33b021b5d17a369a750bda6078bca8232f2cfc22))
* **results:** the Sample Size tab plans from the experiment's own control rate ([#703](https://github.com/getexperimently/experimently/issues/703)) ([9eb8957](https://github.com/getexperimently/experimently/commit/9eb89570814d7665f246998d4d7ef23b13b480c2))
* **results:** the sequential confidence sequence narrows and agrees with the stop decision ([#590](https://github.com/getexperimently/experimently/issues/590)) ([d687de3](https://github.com/getexperimently/experimently/commit/d687de3bf1984d6d10ba785e056e56ccebe64f00))
* **rollouts:** a paused rollout schedule is never advanced by a tick or an advance already in flight ([#722](https://github.com/getexperimently/experimently/issues/722)) ([2cc9667](https://github.com/getexperimently/experimently/commit/2cc9667384cd63d3862bbe67b05f488619f8ec0d))
* **rollouts:** one failing schedule no longer stops the rest of the tick ([#599](https://github.com/getexperimently/experimently/issues/599)) ([ea2aee5](https://github.com/getexperimently/experimently/commit/ea2aee5856840b2f40fa1ce6728dffe1e4206770))
* **safety:** a manual rollback records who ran it ([#721](https://github.com/getexperimently/experimently/issues/721)) ([12b582b](https://github.com/getexperimently/experimently/commit/12b582bf173d2c35618f3cd3575f38fcdf9876bc))
* **safety:** a safety rollback to 0% turns the flag off for every user and pauses its rollout schedule ([#729](https://github.com/getexperimently/experimently/issues/729)) ([9551029](https://github.com/getexperimently/experimently/commit/955102909df8bbe1e4a762e6465c3f134834fbc9))
* **safety:** rollback percentages outside 0–100 are refused ([#725](https://github.com/getexperimently/experimently/issues/725)) ([289d8b6](https://github.com/getexperimently/experimently/commit/289d8b64032e188d8e60c41d4da434ca49a809a6))
* **scheduler:** one failing experiment no longer undoes the rest of the tick ([#592](https://github.com/getexperimently/experimently/issues/592)) ([f9f1e79](https://github.com/getexperimently/experimently/commit/f9f1e79131ac7c8ac85a9e99bd946614960d8bde))
* **sdk:** the OpenFeature Python provider accepts the 0.1 Python SDK ([#686](https://github.com/getexperimently/experimently/issues/686)) ([60f38e7](https://github.com/getexperimently/experimently/commit/60f38e763dd3d0591f57c767f7d8e21cd8ac16ce))
* **sso:** sign-in fits long names and refuses an email address too long to store ([#713](https://github.com/getexperimently/experimently/issues/713)) ([72c7916](https://github.com/getexperimently/experimently/commit/72c79160968524c48d4ed688fed9d40912f3f5d6))
* **tests:** role-client scan sees direct overrides; drop dead init_db; fix SSO is_enforced text ([#628](https://github.com/getexperimently/experimently/issues/628)) ([25c9a85](https://github.com/getexperimently/experimently/commit/25c9a85695951359a4b46c9401f328277752f62d))
* **users:** a duplicate username answers 409, and the dashboard's experiment delete sends experiment_key ([#623](https://github.com/getexperimently/experimently/issues/623)) ([a9293f0](https://github.com/getexperimently/experimently/commit/a9293f001ba0d8730edbf795e8b784c053efbb65))
* **users:** an account with no email address no longer makes the user endpoints answer 500 ([#600](https://github.com/getexperimently/experimently/issues/600)) ([179d2bf](https://github.com/getexperimently/experimently/commit/179d2bffcbdc71e5697698bf334a87a77f88983b))
* **users:** creating or updating an account with another account's email address in different letter case answers 409 ([#612](https://github.com/getexperimently/experimently/issues/612)) ([9be6751](https://github.com/getexperimently/experimently/commit/9be6751bcf5afae1a777165ffb28b20d40f2a685))
* **users:** email addresses are unique regardless of letter case, and an upgrade refuses while two accounts differ only in case ([#653](https://github.com/getexperimently/experimently/issues/653)) ([54437d2](https://github.com/getexperimently/experimently/commit/54437d26b31541581e0dc8d0d83684645fe42d58))
* **users:** GET /users/me returns the caller's role ([#710](https://github.com/getexperimently/experimently/issues/710)) ([a0c2af9](https://github.com/getexperimently/experimently/commit/a0c2af93025853b439b74f138de610dd29656485))


### Documentation

* **api:** two flag route descriptions no longer mention a cache ([#690](https://github.com/getexperimently/experimently/issues/690)) ([d8eeb09](https://github.com/getexperimently/experimently/commit/d8eeb09d725194a3ad194d8c4f2933e3ecfde369))
* **auth:** the dashboard does not sign in under AUTH_PROVIDER=cognito; use the API ([#711](https://github.com/getexperimently/experimently/issues/711)) ([11449da](https://github.com/getexperimently/experimently/commit/11449da666b7c0b99fcf559fe72cd5a0f2dca5b8))
* **safety:** a rollback lowers the global rollout; users matched by a targeting rule keep the flag ([#634](https://github.com/getexperimently/experimently/issues/634)) ([67e50df](https://github.com/getexperimently/experimently/commit/67e50df0e00ed8df057058b7f7ff72b72db5b74c))
* **site:** correct SDK, AWS and capability claims on the landing page ([#645](https://github.com/getexperimently/experimently/issues/645)) ([4002103](https://github.com/getexperimently/experimently/commit/400210374a10b63091c337b0296d428d7aa33a00))
* state what the dashboard, the native SDKs and sign-in do today ([#625](https://github.com/getexperimently/experimently/issues/625)) ([f3ec955](https://github.com/getexperimently/experimently/commit/f3ec9553f251089e03bd058052dab07578b6e93b))


### Build System

* make venv installs the modules' requirements in a full checkout ([#585](https://github.com/getexperimently/experimently/issues/585)) ([38bca26](https://github.com/getexperimently/experimently/commit/38bca266b28fa327c82e9dc30329af7162edca64))

## [0.16.2](https://github.com/getexperimently/experimently/compare/v0.16.1...v0.16.2) (2026-10-01)


### Bug Fixes

* **api:** audit-log filters name the accepted values in their 400 ([#568](https://github.com/getexperimently/experimently/issues/568)) ([af712b1](https://github.com/getexperimently/experimently/commit/af712b1fe95c5f9e8939913f9ec2e8819f05b969))
* **api:** unexpected errors answer a fixed message with the request ID ([#567](https://github.com/getexperimently/experimently/issues/567)) ([d19741a](https://github.com/getexperimently/experimently/commit/d19741adda67ba6fdbd2e9699a4ed1ff09a6e390))

## [0.16.1](https://github.com/getexperimently/experimently/compare/v0.16.0...v0.16.1) (2026-10-01)


### Bug Fixes

* **api:** ETL job and crawler failures answer a fixed message with the request ID ([#563](https://github.com/getexperimently/experimently/issues/563)) ([cb791e2](https://github.com/getexperimently/experimently/commit/cb791e2f8d46f419379df33394272fd0db7e828b))
* **api:** wizard steps and experiment numbers out of range answer 422 ([#562](https://github.com/getexperimently/experimently/issues/562)) ([00e6dc7](https://github.com/getexperimently/experimently/commit/00e6dc716f4f00893f9e9a7d8282e3b650799d63))

## [0.16.0](https://github.com/getexperimently/experimently/compare/v0.15.0...v0.16.0) (2026-10-01)


### ⚠ BREAKING CHANGES

* **api:** an experiment's status changes only through start, pause, complete and archive ([#553](https://github.com/getexperimently/experimently/issues/553))
* **api:** experiment targeting rules are validated on create ([#539](https://github.com/getexperimently/experimently/issues/539))
* **api:** an experiment's targeting can be changed only while it is draft or paused ([#538](https://github.com/getexperimently/experimently/issues/538))

### Features

* **dashboard:** see and change who can join an experiment ([#556](https://github.com/getexperimently/experimently/issues/556)) ([3572180](https://github.com/getexperimently/experimently/commit/3572180f36d74cfaae38819bbbe37f9aa2e10935))


### Bug Fixes

* **api:** an experiment update refuses null for required fields ([#550](https://github.com/getexperimently/experimently/issues/550)) ([be77284](https://github.com/getexperimently/experimently/commit/be772847ca09f3c23d6d86c9d86f629a5cce2446))
* **api:** an experiment's status changes only through start, pause, complete and archive ([#553](https://github.com/getexperimently/experimently/issues/553)) ([d5fdea5](https://github.com/getexperimently/experimently/commit/d5fdea57c63967cc4f4b12183168bafcd09a40ae))
* **api:** an experiment's targeting can be changed only while it is draft or paused ([#538](https://github.com/getexperimently/experimently/issues/538)) ([63c4184](https://github.com/getexperimently/experimently/commit/63c4184b2cb4467576c5cac8daf4b6fa7bf28cae))
* **api:** experiment and results errors answer a fixed message with the request ID ([#545](https://github.com/getexperimently/experimently/issues/545)) ([15ab23b](https://github.com/getexperimently/experimently/commit/15ab23b10457fdc0b1c1590351c415c026c46779))
* **api:** experiment metric fields over their length answer 422 ([#555](https://github.com/getexperimently/experimently/issues/555)) ([0029f17](https://github.com/getexperimently/experimently/commit/0029f17f59c8c0f0bf70938111335621032a71ef))
* **api:** experiment metrics keep their type and can be replaced by name ([#561](https://github.com/getexperimently/experimently/issues/561)) ([3a33ddd](https://github.com/getexperimently/experimently/commit/3a33dddc1d6adb9e8e80fc14c00dab9b2052fbcb))
* **api:** experiment targeting rules are validated on create ([#539](https://github.com/getexperimently/experimently/issues/539)) ([33bd440](https://github.com/getexperimently/experimently/commit/33bd440bdf4ef6156622c9f8855baf6df6409a0d))
* **api:** SDK routes answer 422 for a NUL or unpaired surrogate in the path ([#548](https://github.com/getexperimently/experimently/issues/548)) ([8ab4df6](https://github.com/getexperimently/experimently/commit/8ab4df6266fb54a55398718d753d0bd0379a56b8))
* **api:** tracking requests with NUL or unpaired surrogate characters answer 422 ([#546](https://github.com/getexperimently/experimently/issues/546)) ([79e728a](https://github.com/getexperimently/experimently/commit/79e728acbc8280bb0e13c29f046425a555175f8a))

## [0.15.0](https://github.com/getexperimently/experimently/compare/v0.14.0...v0.15.0) (2026-09-30)


### ⚠ BREAKING CHANGES

* **api:** experiment targeting rules are validated on update ([#532](https://github.com/getexperimently/experimently/issues/532))

### Features

* **analysis:** mean-metric results from sufficient statistics ([#510](https://github.com/getexperimently/experimently/issues/510)) ([748839d](https://github.com/getexperimently/experimently/commit/748839d67759ab13509ac7531cbd50c3c5c61ae0))
* **warehouse:** mean metrics are analysed in warehouse runs ([#522](https://github.com/getexperimently/experimently/issues/522)) ([332b8db](https://github.com/getexperimently/experimently/commit/332b8db514fb3c47aaa4976ac9fb2abbb9be1b6d))


### Bug Fixes

* **api:** bad sample-size input answers 422, not 500 ([#528](https://github.com/getexperimently/experimently/issues/528)) ([59d5beb](https://github.com/getexperimently/experimently/commit/59d5beb911f9eaf0b03610d9ace2311ba87e945f))
* **api:** experiment targeting rules are validated on update ([#532](https://github.com/getexperimently/experimently/issues/532)) ([679eb40](https://github.com/getexperimently/experimently/commit/679eb40359658294479d900d6a1db92a99e77ee5))
* **api:** wizard drafts are per user; the wizard endpoints are deprecated ([#530](https://github.com/getexperimently/experimently/issues/530)) ([1307b7f](https://github.com/getexperimently/experimently/commit/1307b7f071e9a411f3904f045fbb27fab8e4d3c7))
* **deps:** PyJWT 2.15.1 ([#534](https://github.com/getexperimently/experimently/issues/534)) ([fef205b](https://github.com/getexperimently/experimently/commit/fef205b6df9ae0772a9f76325b0b57e23f3ac6e2))
* **deps:** urllib3 2.8.0 in both image locks ([#527](https://github.com/getexperimently/experimently/issues/527)) ([af54af2](https://github.com/getexperimently/experimently/commit/af54af2dc2d9be1ae7afa59203ba2755dcc84e94))

## [0.14.0](https://github.com/getexperimently/experimently/compare/v0.13.0...v0.14.0) (2026-09-30)


### ⚠ BREAKING CHANGES

* **users:** a client that changes the signed-in user's own password must use `POST /api/v1/users/me/password` with `current_password` and `new_password`. Sending your own `password` to `PUT /api/v1/users/{user_id}` or `PUT /api/v1/admin/users/{user_id}` now returns 403. An empty or weak `password` on those routes returns 422. `PUT /api/v1/admin/users/{user_id}` now resets another user's password.
* **infra:** API tasks no longer run migrations; the deploy's migration task does ([#499](https://github.com/getexperimently/experimently/issues/499))

### Features

* **infra:** API tasks no longer run migrations; the deploy's migration task does ([#499](https://github.com/getexperimently/experimently/issues/499)) ([a6401ec](https://github.com/getexperimently/experimently/commit/a6401ec81aa8e430493ff58a80ea34b94d738a53))


### Bug Fixes

* **api:** validation errors no longer repeat the submitted values ([#509](https://github.com/getexperimently/experimently/issues/509)) ([756e1f4](https://github.com/getexperimently/experimently/commit/756e1f4d114a5b27eacf9babab3c75432538c220))
* **bootstrap:** a first-admin password longer than 72 bytes is refused with a clear message ([#506](https://github.com/getexperimently/experimently/issues/506)) ([69eb5ca](https://github.com/getexperimently/experimently/commit/69eb5cafa7d0fd43df0406216c1490a790c564de))
* **demo:** the setup and teardown scripts and the rollout story work as documented ([#491](https://github.com/getexperimently/experimently/issues/491)) ([6088458](https://github.com/getexperimently/experimently/commit/6088458ab9bc1e239b9049b649c1ba557fc19eec))
* **docker:** the backend image installs the current OpenSSL packages ([#514](https://github.com/getexperimently/experimently/issues/514)) ([27fbaa7](https://github.com/getexperimently/experimently/commit/27fbaa70ccff390c69b1284d2e3f726421ab910c))
* **docs:** the doc-examples runner measures teardown and survives a dropped connection ([#494](https://github.com/getexperimently/experimently/issues/494)) ([baac924](https://github.com/getexperimently/experimently/commit/baac924f93f0a76df17b5a35361a4bcb846ca9f5))
* **infra:** the API task is given the counters table name and access to it ([#488](https://github.com/getexperimently/experimently/issues/488)) ([3b84714](https://github.com/getexperimently/experimently/commit/3b8471464809c9d12809d8ad34d8658ab46e893d))
* **users:** changing your own password requires the current password ([#516](https://github.com/getexperimently/experimently/issues/516)) ([34dae20](https://github.com/getexperimently/experimently/commit/34dae2085e76cabadb6ed7cdc0d20ec7e75ae283))


### Documentation

* **api:** /edge/bootstrap is deprecated in favour of the ruleset route ([#495](https://github.com/getexperimently/experimently/issues/495)) ([1cbadfd](https://github.com/getexperimently/experimently/commit/1cbadfdd48d0a6fca2cf44d5d834f0ec43978c7e))
* links to the API docs point at /api/v1/docs ([#493](https://github.com/getexperimently/experimently/issues/493)) ([3633da6](https://github.com/getexperimently/experimently/commit/3633da6e8fe3bf778e8dc6d70df6a7e8a08c5202))

## [0.13.0](https://github.com/getexperimently/experimently/compare/v0.12.0...v0.13.0) (2026-09-30)


### Features

* **api:** a setting for how often the experiment scheduler runs ([#486](https://github.com/getexperimently/experimently/issues/486)) ([d127407](https://github.com/getexperimently/experimently/commit/d127407b84f58539e32a1c4f6363a6466775302a))
* **db:** experiments gain a nullable resume_at column ([#477](https://github.com/getexperimently/experimently/issues/477)) ([2ea6580](https://github.com/getexperimently/experimently/commit/2ea65803d35c48ece136902a8ce5f80f847693cc))


### Bug Fixes

* **api:** a warehouse run's SQL is returned to analysts and above ([#468](https://github.com/getexperimently/experimently/issues/468)) ([94654a6](https://github.com/getexperimently/experimently/commit/94654a6accf19de3b4f79fc77f08f82fe5e2824a))
* **api:** admins and developers can schedule and delete any experiment ([#469](https://github.com/getexperimently/experimently/issues/469)) ([9c9715c](https://github.com/getexperimently/experimently/commit/9c9715ca30809f5df0442cb3ba2b0495f05a7411))
* **api:** audit records for experiment and flag changes are saved ([#475](https://github.com/getexperimently/experimently/issues/475)) ([b275b26](https://github.com/getexperimently/experimently/commit/b275b26bb78ba0ad3f3294dc41373e9893cb480d))
* **assignment:** mutual exclusion holds when a sibling experiment is activated ([#478](https://github.com/getexperimently/experimently/issues/478)) ([edb5071](https://github.com/getexperimently/experimently/commit/edb5071639b8dc973ae5f44ae72fae47825c7d41))
* **dashboard:** the View SQL button appears only for roles that can see it ([#472](https://github.com/getexperimently/experimently/issues/472)) ([04b8b4a](https://github.com/getexperimently/experimently/commit/04b8b4a4ccf5d4b19e6eb41343894a130d7d22c0))
* **experiments:** a paused experiment stays paused until it is started or a resume is scheduled ([#485](https://github.com/getexperimently/experimently/issues/485)) ([b363453](https://github.com/getexperimently/experimently/commit/b363453a6c2130cee562dded326caa8135fb11bd))


### Documentation

* CLAUDE.md states the bandit source rule and drops a note about a removed function ([#463](https://github.com/getexperimently/experimently/issues/463)) ([817cd8a](https://github.com/getexperimently/experimently/commit/817cd8ab2473781ce822a423640d939d32e7daaa))

## [0.12.0](https://github.com/getexperimently/experimently/compare/v0.11.0...v0.12.0) (2026-09-29)


### Features

* **dashboard:** run a warehouse analysis and read its results (beta) ([#421](https://github.com/getexperimently/experimently/issues/421)) ([2b5931a](https://github.com/getexperimently/experimently/commit/2b5931a1bef76ce6dc088a7ee9f9813f5ccfe599))
* **dashboard:** warehouse connections and metric sources (beta) ([#420](https://github.com/getexperimently/experimently/issues/420)) ([ca44cef](https://github.com/getexperimently/experimently/commit/ca44cef8c626e9552ef883765cc7b0bfc311df6e))
* **deploy:** refuse a deploy while an API 5xx alarm is firing ([#366](https://github.com/getexperimently/experimently/issues/366)) ([1366f1d](https://github.com/getexperimently/experimently/commit/1366f1dab9230012ead9d692315c42fbb86ff592))
* **sdk:** the JavaScript SDK evaluates flags locally from the ruleset (beta) ([#368](https://github.com/getexperimently/experimently/issues/368)) ([4263f60](https://github.com/getexperimently/experimently/commit/4263f60a90e54a3b193a1e64d73ec0bcf96eb8f6))
* **sdk:** the Python SDK evaluates flags locally from the ruleset (beta) ([#374](https://github.com/getexperimently/experimently/issues/374)) ([817963a](https://github.com/getexperimently/experimently/commit/817963a626f76fca5cf783ef77240563c52a7173))
* **warehouse:** BigQuery connector, disabled until verified ([#371](https://github.com/getexperimently/experimently/issues/371)) ([4137f8a](https://github.com/getexperimently/experimently/commit/4137f8a001126966ee0a193b3a3a2253a9e3af8d))
* **warehouse:** Snowflake connector with key-pair sign-in, disabled until verified ([#380](https://github.com/getexperimently/experimently/issues/380)) ([d9f2f91](https://github.com/getexperimently/experimently/commit/d9f2f91da9398a6cb1926d90e9604f43038864f7))
* **warehouse:** warehouse analyses for proportion metrics with SRM (beta) ([#412](https://github.com/getexperimently/experimently/issues/412)) ([01a96fc](https://github.com/getexperimently/experimently/commit/01a96fc297541ff022b514f87690864abbb902ac))


### Bug Fixes

* **api:** a failed lookup in a batch no longer fails the items after it ([#414](https://github.com/getexperimently/experimently/issues/414)) ([c3bbaca](https://github.com/getexperimently/experimently/commit/c3bbacab036e29c147e196a3719c0230ad1a505f))
* **api:** analysts and viewers can read every experiment's results, and change none ([#460](https://github.com/getexperimently/experimently/issues/460)) ([86aa27a](https://github.com/getexperimently/experimently/commit/86aa27a57a6b723de4bad78a2c36db0c5e6f0ea0))
* **api:** creating an experiment whose key is taken answers 409 with a plain message ([#395](https://github.com/getexperimently/experimently/issues/395)) ([90d48f4](https://github.com/getexperimently/experimently/commit/90d48f4177c7d2e42f0c42edd32dcdfbdbb8845d))
* **api:** experiment owners and permitted roles can open an experiment again ([#451](https://github.com/getexperimently/experimently/issues/451)) ([7342f48](https://github.com/getexperimently/experimently/commit/7342f48aec23197a8495297c91f0943d6ccc8410))
* **api:** experiment routes work with the cache enabled ([#437](https://github.com/getexperimently/experimently/issues/437)) ([ae5f091](https://github.com/getexperimently/experimently/commit/ae5f091e60e7d1fb3a83599aaf40f7d90005292d))
* **api:** feature-flag routes work with the flag cache enabled ([#427](https://github.com/getexperimently/experimently/issues/427)) ([493e782](https://github.com/getexperimently/experimently/commit/493e7824448306f3c3a9a7b4453ddaf07d382ed2))
* **api:** integer bounds in the API description fit a JSON number ([#462](https://github.com/getexperimently/experimently/issues/462)) ([d5f852b](https://github.com/getexperimently/experimently/commit/d5f852b241e73edfc6ef8bf1f5302c0ad2276796))
* **api:** tracking and error-report failures answer a short message with the request ID ([#411](https://github.com/getexperimently/experimently/issues/411)) ([9e96ba5](https://github.com/getexperimently/experimently/commit/9e96ba58b89c860a57d5af06e0a2c452ef25d7c2))
* **auth:** Cognito-only auth routes answer 404 when AUTH_PROVIDER is not cognito ([#397](https://github.com/getexperimently/experimently/issues/397)) ([e8a16f8](https://github.com/getexperimently/experimently/commit/e8a16f82c4c4177a598e6d2f81efcbdb50803c07))
* **bandit:** a partial DynamoDB count no longer replaces the complete PostgreSQL count ([#430](https://github.com/getexperimently/experimently/issues/430)) ([fb3f629](https://github.com/getexperimently/experimently/commit/fb3f629c3e9f1ea8348da57350ee77bf45c62758))
* **ci:** regression-guard no longer fails without a merge base or blocks on a cancelled run ([#418](https://github.com/getexperimently/experimently/issues/418)) ([d2c0afc](https://github.com/getexperimently/experimently/commit/d2c0afc9c3a73664450c029f67ebc2b3204d63d1))
* **dashboard:** creating an experiment keeps your answers on a sign-in or key error ([#415](https://github.com/getexperimently/experimently/issues/415)) ([6fd886c](https://github.com/getexperimently/experimently/commit/6fd886c3e3e9a170fa21e1669720a2e827b2e93f))
* **dashboard:** show the request ID once when the error message already includes it ([#403](https://github.com/getexperimently/experimently/issues/403)) ([da58d9a](https://github.com/getexperimently/experimently/commit/da58d9a906326f393db14f77d3b02b11f2aaf82a))
* **dashboard:** the experiment page offers changes only to roles that can make them ([#461](https://github.com/getexperimently/experimently/issues/461)) ([3e6bf38](https://github.com/getexperimently/experimently/commit/3e6bf3800ad3753469c7d4b73bdd46d965d9dbf8))
* **deploy:** rollback fails loudly when a stopped deployment does not finish ([bc7bb07](https://github.com/getexperimently/experimently/commit/bc7bb0764fe908d6bff5618dc1f76624b84a6089))
* **logging:** evaluation and assignment no longer log the user id ([#365](https://github.com/getexperimently/experimently/issues/365)) ([a254b59](https://github.com/getexperimently/experimently/commit/a254b59e53f86aa607150541721edb3a90069112))
* **rules:** contains_all and contains_any do not match a non-list attribute instead of raising ([#423](https://github.com/getexperimently/experimently/issues/423)) ([a66db26](https://github.com/getexperimently/experimently/commit/a66db263dc682de10cbe4a0a7f4aed207a6b06cf))
* **sdk:** the OpenFeature provider takes @openfeature/server-sdk as a peer dependency ([#367](https://github.com/getexperimently/experimently/issues/367)) ([2b1d6b2](https://github.com/getexperimently/experimently/commit/2b1d6b2c97d30edf0736618331abb832bf8c6004))
* **tests:** the rollout schedule API tests use the configured database ([#360](https://github.com/getexperimently/experimently/issues/360)) ([e45d7c1](https://github.com/getexperimently/experimently/commit/e45d7c156b98c4cefadfd2bb249b63b0cb496438))
* **workspaces:** show the invitation link after creating it, and fill in the invitation page ([#381](https://github.com/getexperimently/experimently/issues/381)) ([33a1a71](https://github.com/getexperimently/experimently/commit/33a1a71723da86ab792fa1a42c2f261826723688))
* **workspaces:** the invitation preview shows the invited address in full only to that account ([#372](https://github.com/getexperimently/experimently/issues/372)) ([59536d9](https://github.com/getexperimently/experimently/commit/59536d949eec42867b7d06aa95a368d320efc591))


### Dependencies

* **backend:** pytest 9 and pytest-asyncio 1.3 ([#359](https://github.com/getexperimently/experimently/issues/359)) ([f7f8de8](https://github.com/getexperimently/experimently/commit/f7f8de8cb5b866e7c096d0f34b5b9929a8c40f76))


### Documentation

* **deploy:** disaster-recovery.md describes what the CDK actually creates ([bc7bb07](https://github.com/getexperimently/experimently/commit/bc7bb0764fe908d6bff5618dc1f76624b84a6089))
* **llm:** the quickstart's completion steps are secret skips, not bug [#196](https://github.com/getexperimently/experimently/issues/196) ([bc7bb07](https://github.com/getexperimently/experimently/commit/bc7bb0764fe908d6bff5618dc1f76624b84a6089))
* pages describe the infrastructure the stacks actually create ([bc7bb07](https://github.com/getexperimently/experimently/commit/bc7bb0764fe908d6bff5618dc1f76624b84a6089))
* the FAQ describes dashboard deploys, and shell examples paste cleanly into zsh ([#422](https://github.com/getexperimently/experimently/issues/422)) ([664eab1](https://github.com/getexperimently/experimently/commit/664eab1cbe9cdccb61517020effc80fe5da31905))
* the secrets-management rotation steps render as a code block again ([#459](https://github.com/getexperimently/experimently/issues/459)) ([ddb2d31](https://github.com/getexperimently/experimently/commit/ddb2d311dff11981e5585e59dd407c6aa5e4f749))

## [0.11.0](https://github.com/getexperimently/experimently/compare/v0.10.0...v0.11.0) (2026-09-28)


### ⚠ BREAKING CHANGES

* **warehouse:** warehouse analysis tables; saved warehouse connections are removed ([#322](https://github.com/getexperimently/experimently/issues/322))
* **api:** a staging or production API with neither `CORS_ORIGINS` nor `BACKEND_CORS_ORIGINS` set no longer allows the localhost origins. A browser client on another origin (a local dashboard or demo app, or a site running the browser SDK) needs its origin in `CORS_ORIGINS` (Helm: `corsOrigins`), or in `DASHBOARD_ORIGINS` for a dashboard on its own host. Cross-origin responses no longer carry `Access-Control-Allow-Credentials`. Development and test are unchanged.
* **api:** POST /api/v1/openfeature/evaluate and POST /api/v1/openfeature/bulk-evaluate are removed and now answer 404. They could not evaluate an existing flag (they read a FeatureFlag.enabled attribute the model does not have), and neither provider called them. The OpenFeature providers use GET /api/v1/feature-flags/evaluate/{key} and are unaffected. GET /api/v1/openfeature/flags is deprecated and unchanged.

### Features

* **modules:** a bounded outbound layer for warehouse connectors ([#321](https://github.com/getexperimently/experimently/issues/321)) ([24b9958](https://github.com/getexperimently/experimently/commit/24b995842073fa52abdbc0cbb56bdd757125abdd))
* **tracking:** record locally evaluated flags so safety monitoring keeps its denominator (beta) ([#226](https://github.com/getexperimently/experimently/issues/226)) ([#296](https://github.com/getexperimently/experimently/issues/296)) ([8a64d22](https://github.com/getexperimently/experimently/commit/8a64d22725c91e5ee144e52cb8d47f8d06cf54ae))
* **warehouse:** warehouse analysis tables; saved warehouse connections are removed ([#322](https://github.com/getexperimently/experimently/issues/322)) ([5c5720f](https://github.com/getexperimently/experimently/commit/5c5720fd3776bc2867cf910f5ffdc850c2509401))


### Bug Fixes

* **analysis:** count converting users without joining events to assignments ([#356](https://github.com/getexperimently/experimently/issues/356)) ([bcd4a01](https://github.com/getexperimently/experimently/commit/bcd4a011bf4328b2ba3c7f14add9b2812556982b))
* **analysis:** every endpoint counts converting users, not conversion events ([#337](https://github.com/getexperimently/experimently/issues/337)) ([ca3e7b9](https://github.com/getexperimently/experimently/commit/ca3e7b9dc8395e5ee3940ba2ba05bc49aa2c97bb))
* **api:** remove the OpenFeature evaluate routes, which never returned a result, and deprecate /openfeature/flags ([#345](https://github.com/getexperimently/experimently/issues/345)) ([2373367](https://github.com/getexperimently/experimently/commit/2373367b8b8bbf18be9bf6b57cefafa2b4fb1be3))
* **api:** staging and production allow only configured browser origins ([#349](https://github.com/getexperimently/experimently/issues/349)) ([07a408c](https://github.com/getexperimently/experimently/commit/07a408c9bcd481933867e28425e6f8893a412004))
* **deploy:** workflow runs never print the AWS account ID ([#311](https://github.com/getexperimently/experimently/issues/311)) ([1812f6e](https://github.com/getexperimently/experimently/commit/1812f6e966a739f7b957ce88be63cc161dba1a1f))
* **sso:** SAML sign-in errors carry a fixed message, and the docs say SAML sign-in is not available yet ([#346](https://github.com/getexperimently/experimently/issues/346)) ([91f7e0f](https://github.com/getexperimently/experimently/commit/91f7e0f515527db511325125afc6adc582ce333b))
* **workspaces:** an invite can be accepted only by the account it was sent to ([#348](https://github.com/getexperimently/experimently/issues/348)) ([d5ec4ae](https://github.com/getexperimently/experimently/commit/d5ec4ae4efb8ff696203214f1e11e74b6c93de8b))

## [0.10.0](https://github.com/getexperimently/experimently/compare/v0.9.0...v0.10.0) (2026-09-28)


### ⚠ BREAKING CHANGES

* **users:** Non-superusers now get 403 when a PUT /api/v1/users/{id} request changes email or username. Administrators change them through /api/v1/admin/users/{id}.

### Features

* **dashboard:** results show the beta notice the API sends ([#314](https://github.com/getexperimently/experimently/issues/314)) ([eceba3f](https://github.com/getexperimently/experimently/commit/eceba3f156324869a3be9389ffda5a6ea22f8c24))
* **infra:** alarms email a required address, and the rollback alarms announce themselves ([#308](https://github.com/getexperimently/experimently/issues/308)) ([9e50305](https://github.com/getexperimently/experimently/commit/9e503053eb8a11044806e171b965c8ec5f403291))
* **infra:** staging runs one small Redis node ([#301](https://github.com/getexperimently/experimently/issues/301)) ([c400adc](https://github.com/getexperimently/experimently/commit/c400adc5a35b853e7c8d5d2101138ee13772a7e4))
* **modules:** a key-list setting and helper for encrypting stored credentials ([#317](https://github.com/getexperimently/experimently/issues/317)) ([4a08a34](https://github.com/getexperimently/experimently/commit/4a08a3487f261de760e8b5a7048d4902c884dbdf))
* **sdk:** assignments carry whether the user was enrolled and why ([#315](https://github.com/getexperimently/experimently/issues/315)) ([c9b3023](https://github.com/getexperimently/experimently/commit/c9b3023e1ef8f38a223032bbb81ecd235275c1a1))


### Bug Fixes

* **api-keys:** only roles that can change flags can create server-side evaluation keys ([#305](https://github.com/getexperimently/experimently/issues/305)) ([3d459e2](https://github.com/getexperimently/experimently/commit/3d459e2cf156fd0776e71d1c0f8724ec00ae9194))
* **config:** the API starts only with an explicit ENVIRONMENT, and a weak first-admin password is refused outside development ([#310](https://github.com/getexperimently/experimently/issues/310)) ([9d27c3f](https://github.com/getexperimently/experimently/commit/9d27c3f95cf8c2acca44a1a61f48f61dc1d232a9))
* **users:** only a superuser can change a user's email or username ([#340](https://github.com/getexperimently/experimently/issues/340)) ([03b0c20](https://github.com/getexperimently/experimently/commit/03b0c2066d41bfeb1ea25720eec7c57362696b0c))

## [0.9.0](https://github.com/getexperimently/experimently/compare/v0.8.0...v0.9.0) (2026-09-28)


### ⚠ BREAKING CHANGES

* **modules:** remove the warehouse endpoints and the ad-hoc ETL query endpoint ([#318](https://github.com/getexperimently/experimently/issues/318))

### Bug Fixes

* **deploy:** workflow AWS sessions last as long as the job can ([#302](https://github.com/getexperimently/experimently/issues/302)) ([cbf1db8](https://github.com/getexperimently/experimently/commit/cbf1db81b7c7a6c85d60e3333a4080b474681467))
* **modules:** remove the warehouse endpoints and the ad-hoc ETL query endpoint ([#318](https://github.com/getexperimently/experimently/issues/318)) ([fdfae20](https://github.com/getexperimently/experimently/commit/fdfae2047f7a48df27a06e2f3bc46c15be071685))

## [0.8.0](https://github.com/getexperimently/experimently/compare/v0.7.0...v0.8.0) (2026-09-27)


### Features

* **chart:** a Helm chart for self-hosting, with render-time checks ([#257](https://github.com/getexperimently/experimently/issues/257)) ([70a5db3](https://github.com/getexperimently/experimently/commit/70a5db39b92f8edc454fec53fc704e05e0092b9c))
* **deploy:** a production compose file that runs the published images ([#252](https://github.com/getexperimently/experimently/issues/252)) ([634da12](https://github.com/getexperimently/experimently/commit/634da12ad9c828498db9fb25f1b73fda0f6298f8))


### Bug Fixes

* **api-keys:** one scope parser, and the dashboard stops offering scopes nothing enforces ([#243](https://github.com/getexperimently/experimently/issues/243)) ([8f4e507](https://github.com/getexperimently/experimently/commit/8f4e507af196866e5fc4c916ced7698b099bf2bb))
* **api:** a rejected Host names the setting that fixes it, and the dashboard explains it ([#274](https://github.com/getexperimently/experimently/issues/274)) ([1eaf65c](https://github.com/getexperimently/experimently/commit/1eaf65c973232d399e8cbba6c6ff5e993713e0e3))
* **api:** Bayesian analysis can be enabled through the experiments API ([#254](https://github.com/getexperimently/experimently/issues/254)) ([24b6215](https://github.com/getexperimently/experimently/commit/24b621580676f2c57d4754479fd3afaba6a9255e))
* **api:** CUPED and interaction analysis say what they compute, and are marked beta ([#280](https://github.com/getexperimently/experimently/issues/280)) ([bc770f0](https://github.com/getexperimently/experimently/commit/bc770f0855296f9a6303252aaf50cdbf006ea000))
* **api:** production start-up lists every missing setting at once ([#277](https://github.com/getexperimently/experimently/issues/277)) ([74371a0](https://github.com/getexperimently/experimently/commit/74371a0f2f6fe13c95f2b52866ed95ed9c10aaad))
* **api:** results breakdowns name each variant and know which is the control ([#276](https://github.com/getexperimently/experimently/issues/276)) ([4b3643e](https://github.com/getexperimently/experimently/commit/4b3643e7e515cb7eeffc2141ef7895543dd8a1a4))
* **api:** sequential analysis honours alpha and stops returning a planned-looks table it does not compute ([#282](https://github.com/getexperimently/experimently/issues/282)) ([860d891](https://github.com/getexperimently/experimently/commit/860d891da7621840eddd02747e6dd4e3f24f9af3))
* **config:** TESTING cannot be combined with a staging or production environment, and the image refuses ENVIRONMENT=test ([#284](https://github.com/getexperimently/experimently/issues/284)) ([c885f02](https://github.com/getexperimently/experimently/commit/c885f023fbba1d9c7f2c7a7a63b8c08078465a38))
* **db:** an older image meeting a newer database says so, and never advises deleting alembic_version rows ([#250](https://github.com/getexperimently/experimently/issues/250)) ([2232cc2](https://github.com/getexperimently/experimently/commit/2232cc29b33528e03d602257cb695ecbc2722ff2))
* **deploy:** a transient AWS error no longer ends a rollback mid-wait ([#215](https://github.com/getexperimently/experimently/issues/215)) ([#224](https://github.com/getexperimently/experimently/issues/224)) ([5944322](https://github.com/getexperimently/experimently/commit/5944322b2b40b272973bb59aa1c15c94d72c202d))
* **deps:** the API image includes the Anthropic and OpenAI SDKs its LLM features import ([#253](https://github.com/getexperimently/experimently/issues/253)) ([8059755](https://github.com/getexperimently/experimently/commit/80597554d95c8538a57aeb900d142a16881f7fec))
* **infra:** Aurora uses an orderable engine version and valid memory settings ([#300](https://github.com/getexperimently/experimently/issues/300)) ([71932b4](https://github.com/getexperimently/experimently/commit/71932b40c17078778a652e8411ca88f98996f2cb))
* **llm:** the Gemini provider calls the REST API instead of a package the image does not ship ([#275](https://github.com/getexperimently/experimently/issues/275)) ([b1db69f](https://github.com/getexperimently/experimently/commit/b1db69fdad1ffe761448d7f5e6d559a8ba9f5057))
* **redis:** every Redis client uses REDIS_PASSWORD ([#248](https://github.com/getexperimently/experimently/issues/248)) ([76cca1a](https://github.com/getexperimently/experimently/commit/76cca1ad8aa40442f56f22ed611bfe04977a709f))
* **release:** release notes and image labels describe what is actually published ([#246](https://github.com/getexperimently/experimently/issues/246)) ([eb6cc53](https://github.com/getexperimently/experimently/commit/eb6cc5362c83a95d24b831e34b20a9d5a323e12c))
* **rules:** evaluation no longer logs user attribute values ([#273](https://github.com/getexperimently/experimently/issues/273)) ([5e687d8](https://github.com/getexperimently/experimently/commit/5e687d8be2b14edbadd8e42e7ac68af60a68ed67))
* **safety:** count errors in the database, and time and size-bound client error reports ([#306](https://github.com/getexperimently/experimently/issues/306)) ([fd9c419](https://github.com/getexperimently/experimently/commit/fd9c419ecdc7c14e21b52527ac251d4f736b65f0))
* **seed:** demo seeds run only in development and test ([#249](https://github.com/getexperimently/experimently/issues/249)) ([c8ecdc3](https://github.com/getexperimently/experimently/commit/c8ecdc3bab8acfb2a512cafb65fe7e7437e0fd72))
* **test:** the data seeder fails loudly and reports what the platform stored ([#245](https://github.com/getexperimently/experimently/issues/245)) ([6df9e10](https://github.com/getexperimently/experimently/commit/6df9e1017df462298379464423742954f9889a9f))
* **workspaces:** enforce owner-only role changes and scope key operations to their workspace ([#266](https://github.com/getexperimently/experimently/issues/266)) ([9454dde](https://github.com/getexperimently/experimently/commit/9454ddee827da51fd94918bcf183ea9ebf0f8691))


### Documentation

* **workspaces:** describe workspaces as grouping, not an access boundary ([#262](https://github.com/getexperimently/experimently/issues/262)) ([a350ba2](https://github.com/getexperimently/experimently/commit/a350ba20e429ba453895f1ca6cfeb236eb46d77f))

## [0.7.0](https://github.com/getexperimently/experimently/compare/v0.6.0...v0.7.0) (2026-09-27)


### ⚠ BREAKING CHANGES

* **rules:** regex targeting conditions (`regex` in the dashboard, `match_regex` in the rules engine) now use RE2 syntax (https://github.com/google/re2/wiki/Syntax), which differs from Python's:
    - `\w`, `\d`, `\s` and `\b` match ASCII only.
    - `$` matches only at the very end of the value, not before a final
    newline.
    - These are refused: lookahead and lookbehind, backreferences, `\Z`,
    `(?x)`, `(?u)`, `(?a)`, `\N{...}`, counted repetitions over 1000, and
    very large Unicode repetitions such as `[\p{L}\p{N}]{1,300}`.
    - Values longer than 256 characters are not evaluated.

    When a stored pattern is refused, or a value is longer than 256 characters
    or cannot be encoded as UTF-8, the rules holding it are not applied: the
    feature flag evaluates disabled with reason "error" (no fall-through to its
    rollout percentage), the user is ineligible for the experiment and gets the
    control variant, and the user is not a member of the segment.

    After upgrading, run `python -m backend.scripts.check_regex_rules` to list
    stored patterns that RE2 refuses or that use `\w`, `\d`, `\s`, `\b` or `$`.

### Bug Fixes

* **api:** export endpoints share one limit of 10 requests a minute per client ([#261](https://github.com/getexperimently/experimently/issues/261)) ([00870e4](https://github.com/getexperimently/experimently/commit/00870e4870ff3e13e0a2ac2265f5ba5e4f8efb84))
* **api:** exports carry the same results as the results API, and the report honours format=csv ([#259](https://github.com/getexperimently/experimently/issues/259)) ([c11a4a0](https://github.com/getexperimently/experimently/commit/c11a4a04415a4d23f50dec796f1ac757e27b8648))
* **rules:** regex conditions use RE2 syntax ([#260](https://github.com/getexperimently/experimently/issues/260)) ([5a3c940](https://github.com/getexperimently/experimently/commit/5a3c940dae073e377fe994bcd628c6436220e435))
* **segments:** audience preview rejects oversized rulesets ([#268](https://github.com/getexperimently/experimently/issues/268)) ([b654656](https://github.com/getexperimently/experimently/commit/b6546563856cf511173c292d751ce8247b5d2c1b))

## [0.6.0](https://github.com/getexperimently/experimently/compare/v0.5.0...v0.6.0) (2026-09-27)


### Features

* **deploy:** an ECS rolling rollout script that cannot mistake a circuit-breaker rollback for success ([#69](https://github.com/getexperimently/experimently/issues/69)) ([#172](https://github.com/getexperimently/experimently/issues/172)) ([38e8d14](https://github.com/getexperimently/experimently/commit/38e8d14e11990a6969157f2a2bb7e46570270fe2))
* **docs:** every documentation page with a shell example is under the runner's contract (E0a-1) ([#179](https://github.com/getexperimently/experimently/issues/179)) ([b16c2ab](https://github.com/getexperimently/experimently/commit/b16c2ab4d5dc646df3b87b800d1c709d0c270d0b))


### Bug Fixes

* **api:** audit log reads follow the role table ([#258](https://github.com/getexperimently/experimently/issues/258)) ([c1f559a](https://github.com/getexperimently/experimently/commit/c1f559a3572a49b332786b050968671ae6b3ef11))
* **api:** experiments report their bandit optimization type ([#197](https://github.com/getexperimently/experimently/issues/197)) ([#204](https://github.com/getexperimently/experimently/issues/204)) ([5ef8513](https://github.com/getexperimently/experimently/commit/5ef851324a8f347975cd2c38a3fdb27f5268ed6f))
* **api:** record when an API key was last used ([#198](https://github.com/getexperimently/experimently/issues/198)) ([#206](https://github.com/getexperimently/experimently/issues/206)) ([14d42ec](https://github.com/getexperimently/experimently/commit/14d42ec182c1b150744fb34c19b4e029769399fe))
* **deploy:** a crash in the serving check reads as "could not tell", not "not yet" ([#182](https://github.com/getexperimently/experimently/issues/182)) ([827671c](https://github.com/getexperimently/experimently/commit/827671ca12709ff8418ccd8b1118bbfb4e8ff88a))
* **deploy:** Rollback never reports success it did not achieve, and never stops CodeDeploy's own rollback ([#148](https://github.com/getexperimently/experimently/issues/148) PR-1) ([#214](https://github.com/getexperimently/experimently/issues/214)) ([18cf907](https://github.com/getexperimently/experimently/commit/18cf907559054e4357202c00713d067e16483869))


### Documentation

* deployment examples that do the wrong thing when pasted into zsh ([#98](https://github.com/getexperimently/experimently/issues/98), part) ([#187](https://github.com/getexperimently/experimently/issues/187)) ([ce5e7ad](https://github.com/getexperimently/experimently/commit/ce5e7ad63e66a5e15f8ff60c74314b197406ddbe))
* more API pages run their examples (Stream E batch 4) ([#223](https://github.com/getexperimently/experimently/issues/223)) ([dbad65e](https://github.com/getexperimently/experimently/commit/dbad65e59a02cf50541c7b27f53caef033156ff3))
* replace the internal incident-response plan with a short page for self-hosters ([#189](https://github.com/getexperimently/experimently/issues/189)) ([bf8ea56](https://github.com/getexperimently/experimently/commit/bf8ea560fe7ea7d8536bc7fea716ccb11a948ac3))
* the demo READMEs are under the documentation checks (Stream E batch 2) ([#194](https://github.com/getexperimently/experimently/issues/194)) ([4ca6b79](https://github.com/getexperimently/experimently/commit/4ca6b799f13036ea30b2690cb1b5055277e01fbf))
* the first integration pages run their examples (Stream E batch 3) ([#199](https://github.com/getexperimently/experimently/issues/199)) ([3b63f03](https://github.com/getexperimently/experimently/commit/3b63f033fd32f2787ee756b5a0d7644ac1d16af2))
* the front-door pages run their examples (Stream E batch 1) ([#188](https://github.com/getexperimently/experimently/issues/188)) ([29d2a8c](https://github.com/getexperimently/experimently/commit/29d2a8cd29c665b767241e27810edc9d27ba39b1))

## [0.5.0](https://github.com/getexperimently/experimently/compare/v0.4.0...v0.5.0) (2026-09-26)


### Features

* **deploy:** check and pin the dashboard's running digest before cdk deploy ([#69](https://github.com/getexperimently/experimently/issues/69)) ([#170](https://github.com/getexperimently/experimently/issues/170)) ([837cc4f](https://github.com/getexperimently/experimently/commit/837cc4fb13ffe216ffcf571e1e71a18edf06ef46))
* **deploy:** deploy, migrate and roll back staging or prod from one path ([#138](https://github.com/getexperimently/experimently/issues/138), [#71](https://github.com/getexperimently/experimently/issues/71), [#70](https://github.com/getexperimently/experimently/issues/70), [#73](https://github.com/getexperimently/experimently/issues/73), [#140](https://github.com/getexperimently/experimently/issues/140), [#144](https://github.com/getexperimently/experimently/issues/144)) ([#160](https://github.com/getexperimently/experimently/issues/160)) ([d23964c](https://github.com/getexperimently/experimently/commit/d23964c9f41e2ad28d8a8b21f4afbc5409770ef7))
* **deploy:** the forward deploy shifts traffic and completes ([#143](https://github.com/getexperimently/experimently/issues/143)) ([#171](https://github.com/getexperimently/experimently/issues/171)) ([dbaadd2](https://github.com/getexperimently/experimently/commit/dbaadd2ea1190e37ccba197b095a6586b604b71f))


### Documentation

* close the two code fences left open at end of file ([#95](https://github.com/getexperimently/experimently/issues/95), [#96](https://github.com/getexperimently/experimently/issues/96)) ([#163](https://github.com/getexperimently/experimently/issues/163)) ([9ac7513](https://github.com/getexperimently/experimently/commit/9ac7513b998fef9fc389b0db58c2d766421c0ad9))
* example lines that do the wrong thing when pasted into zsh ([#98](https://github.com/getexperimently/experimently/issues/98), part) ([#176](https://github.com/getexperimently/experimently/issues/176)) ([1e48fe6](https://github.com/getexperimently/experimently/commit/1e48fe685e19fe3cb932a34f24164d14531260a4))
* name the language of every unlabelled code fence (Stream E pre) ([#175](https://github.com/getexperimently/experimently/issues/175)) ([2e32527](https://github.com/getexperimently/experimently/commit/2e32527604e4fd76d04e61b11ef7bc2f913ffd0c))
* remove the page about the maintainers' agent tooling ([#174](https://github.com/getexperimently/experimently/issues/174)) ([000afce](https://github.com/getexperimently/experimently/commit/000afced384d59542c54fee97a97cddac42d1db7))
* remove the Route 53 page, which describes hosting the marketing site ([#173](https://github.com/getexperimently/experimently/issues/173)) ([d782a46](https://github.com/getexperimently/experimently/commit/d782a46e97f834db8d32566d269a41b3c7f1e62b))
* say which packages are not published yet, and how to install from source ([#177](https://github.com/getexperimently/experimently/issues/177)) ([82c4511](https://github.com/getexperimently/experimently/commit/82c4511f9dc838f691483dd2af60143d3a591aac))
* the CDK runs the dashboard service; correct the pages that say it does not ([#69](https://github.com/getexperimently/experimently/issues/69), [#167](https://github.com/getexperimently/experimently/issues/167)) ([#169](https://github.com/getexperimently/experimently/issues/169)) ([a14ba38](https://github.com/getexperimently/experimently/commit/a14ba3864b5936a60395ccf4aa4841562c51bffb))

## [0.4.0](https://github.com/getexperimently/experimently/compare/v0.3.0...v0.4.0) (2026-09-26)


### ⚠ BREAKING CHANGES

* **infra:** an environment deployed before this change cannot be updated in place -- the ECS cluster rename changes an export the fargate stack imports, and CloudFormation refuses that. For each such environment: `cdk destroy --exclusively experimentation-fargate-<env>`, delete the log groups /ecs/experimentation-backend-<env> and /ecs/experimentation-dashboard-<env> that the old template retained, then `cdk deploy experimentation-compute-<env>`, `cdk deploy experimentation-fargate-<env>`, and `cdk deploy --all`. The analytics stack is not destroyed. See docs/self-hosting/cdk.md, "Moving an environment deployed before the rename".

### Features

* **infra:** dashboard ECS service and ALB path routing ([#69](https://github.com/getexperimently/experimently/issues/69)) ([#145](https://github.com/getexperimently/experimently/issues/145)) ([cdd8abc](https://github.com/getexperimently/experimently/commit/cdd8abce5bfdb74bbbd88a75adef2e05466a2b28))


### Bug Fixes

* **api:** the feature-flag list and detail no longer return 500 under production settings ([#152](https://github.com/getexperimently/experimently/issues/152)) ([d74dd4b](https://github.com/getexperimently/experimently/commit/d74dd4b85bf85e11add30fe391fcfc647f20f0af))
* **infra:** deployed tasks reach Aurora ([#78](https://github.com/getexperimently/experimently/issues/78), [#146](https://github.com/getexperimently/experimently/issues/146)) ([#156](https://github.com/getexperimently/experimently/issues/156)) ([8e2df8a](https://github.com/getexperimently/experimently/commit/8e2df8ac29db07f1990bf7fb518ce4474dd15273))
* **infra:** deployed tasks reach Redis over TLS ([#147](https://github.com/getexperimently/experimently/issues/147)) ([#159](https://github.com/getexperimently/experimently/issues/159)) ([1c32bbc](https://github.com/getexperimently/experimently/commit/1c32bbc40cd8b545a77bbd58bd67d66703b68458))
* **infra:** environments neither collide nor leave billed residue ([#139](https://github.com/getexperimently/experimently/issues/139), [#142](https://github.com/getexperimently/experimently/issues/142)) ([#157](https://github.com/getexperimently/experimently/issues/157)) ([3519958](https://github.com/getexperimently/experimently/commit/35199583b01c22a3b5089572ed13f257c2041a7c))
* **sso:** org_domain is normalised on write; docs/auth/sso.md describes the SSO that exists ([#151](https://github.com/getexperimently/experimently/issues/151)) ([9ae7ebd](https://github.com/getexperimently/experimently/commit/9ae7ebd3b0556ce7a0ea6edf8e7e07cbb7ea1d3f))

## [0.3.0](https://github.com/getexperimently/experimently/compare/v0.2.7...v0.3.0) (2026-09-26)


### Features

* **sso:** sign in with SSO from the dashboard ([#66](https://github.com/getexperimently/experimently/issues/66)) ([#135](https://github.com/getexperimently/experimently/issues/135)) ([aba5780](https://github.com/getexperimently/experimently/commit/aba57803f66033d2c8e390719bc2dcb8dadde4e5))


### Bug Fixes

* **sso:** accept email_verified sent as the string "true" ([#134](https://github.com/getexperimently/experimently/issues/134)) ([518eb93](https://github.com/getexperimently/experimently/commit/518eb9352d8a6c746f8611035ef6e7c3bcbe9958))

## [0.2.7](https://github.com/getexperimently/experimently/compare/v0.2.6...v0.2.7) (2026-09-26)


### Bug Fixes

* **api:** CORS origins are normalised, so BACKEND_CORS_ORIGINS matches ([#126](https://github.com/getexperimently/experimently/issues/126)) ([#132](https://github.com/getexperimently/experimently/issues/132)) ([db54023](https://github.com/getexperimently/experimently/commit/db540235582f8c747773da8392c28cdf2e205f3d))
* **sso:** OIDC sign-in bound to the browser that started it, with PKCE and a verified email ([#66](https://github.com/getexperimently/experimently/issues/66)) ([#129](https://github.com/getexperimently/experimently/issues/129)) ([0274a21](https://github.com/getexperimently/experimently/commit/0274a21d5dc9476180fda57a22922c5401eb65c6))

## [0.2.6](https://github.com/getexperimently/experimently/compare/v0.2.5...v0.2.6) (2026-09-26)


### Bug Fixes

* **api:** unhandled 500s carry CORS and request-id headers ([#72](https://github.com/getexperimently/experimently/issues/72)) ([#118](https://github.com/getexperimently/experimently/issues/118)) ([ab18a43](https://github.com/getexperimently/experimently/commit/ab18a433ed0df33f6e3a0b16fc0f90fe75304f92))
* **dashboard:** say "server error" with a request id, not "can't reach the API" ([#117](https://github.com/getexperimently/experimently/issues/117)) ([beffdf7](https://github.com/getexperimently/experimently/commit/beffdf79b36f042876face40f539d29cf56a9c6b))
* **sso:** signing in no longer changes an existing account's role or provisions outside the configured domain ([#128](https://github.com/getexperimently/experimently/issues/128)) ([32ecbab](https://github.com/getexperimently/experimently/commit/32ecbabf098c495b4bcf5d0612c4a4c460ab3205))
* **sso:** token-exchange and userinfo errors no longer echo provider or connection text ([#116](https://github.com/getexperimently/experimently/issues/116)) ([b8ba9ec](https://github.com/getexperimently/experimently/commit/b8ba9ecf03de8c303adec5d8de1eee6702217f71))


### Documentation

* **deploy:** describe the AWS deployment that exists ([#69](https://github.com/getexperimently/experimently/issues/69)) ([#124](https://github.com/getexperimently/experimently/issues/124)) ([ddf2c0b](https://github.com/getexperimently/experimently/commit/ddf2c0b20c1e2a232ae1d56bcd190745363c8e73))

## [0.2.5](https://github.com/getexperimently/experimently/compare/v0.2.4...v0.2.5) (2026-09-25)


### Bug Fixes

* **docs:** feature-flags/create.md describes the real flag contract ([#103](https://github.com/getexperimently/experimently/issues/103)) ([d0fb6d7](https://github.com/getexperimently/experimently/commit/d0fb6d73e9c7dbb1bb10109d2680401b33245744))
* **docs:** the quick-start runs as written, and pastes into zsh ([#99](https://github.com/getexperimently/experimently/issues/99)) ([d77c18e](https://github.com/getexperimently/experimently/commit/d77c18e9d9f76b4469ba42f61d29034492175c21))


### Documentation

* **feature-flags:** describe flag access by role, not ownership ([#104](https://github.com/getexperimently/experimently/issues/104)) ([d99c154](https://github.com/getexperimently/experimently/commit/d99c1545887d872aaaee06fc5e7b500ca4732da5))
* plan, review and sign-off before building ([#89](https://github.com/getexperimently/experimently/issues/89)) ([399bcce](https://github.com/getexperimently/experimently/commit/399bccedd9acb34765643b9ed69e14788126f287))

## [0.2.4](https://github.com/getexperimently/experimently/compare/v0.2.3...v0.2.4) (2026-09-25)


### Bug Fixes

* **feature-flags:** record the creator as owner and apply one access rule to every flag change ([#101](https://github.com/getexperimently/experimently/issues/101)) ([1fbd549](https://github.com/getexperimently/experimently/commit/1fbd5495d36b8bc7d68825f130414f17e3abc43c))

## [0.2.3](https://github.com/getexperimently/experimently/compare/v0.2.2...v0.2.3) (2026-09-25)


### Bug Fixes

* **security:** refuse a request whose Host header is not one of ours ([#61](https://github.com/getexperimently/experimently/issues/61)) ([2970ff7](https://github.com/getexperimently/experimently/commit/2970ff7a5aa95901983dde2cd8de8f33e3ae7d87))
* **security:** stop trusting every peer's X-Forwarded-* headers ([#62](https://github.com/getexperimently/experimently/issues/62)) ([db82ecc](https://github.com/getexperimently/experimently/commit/db82eccb2bdc3fdcff675893bc2071fc71e2cf13))
* **sso:** bound the OIDC state store ([#63](https://github.com/getexperimently/experimently/issues/63)) ([8764277](https://github.com/getexperimently/experimently/commit/876427705565367406a17c865ba8d92c11f32c08))
* **sso:** build the OIDC redirect_uri from configuration, not the request ([#59](https://github.com/getexperimently/experimently/issues/59)) ([e7a2f03](https://github.com/getexperimently/experimently/commit/e7a2f03bf55d304518ef7b46e481d5c8240cb8c5))


### Documentation

* the public changelog ([e5abf96](https://github.com/getexperimently/experimently/commit/e5abf96a182dd6cce3e0c765235b980fdeb0bea9))

## 0.2.0 — 2026-09-24

The first public release.

### Assignment now agrees across every implementation

The API and the Lambda assigned the same user to different variants. Both now
use one consistent hash — MD5 of `{user_id}:{key}`, first four bytes read
little-endian, divided by 2^32 — pinned to the golden vectors in
`tests/sdk-contract/golden-vectors.json` that the SDKs are tested against.
Verified over 2,000 users with zero differing buckets.

If you ran an earlier build, **assignments may change on upgrade** for users
the two paths disagreed about. Results gathered before and after are not
directly comparable for an experiment that was live across the upgrade.

### Security

- `gunicorn` 21.2.0 → 22.0.0, closing two request-smuggling advisories.
- Cleared the critical `handlebars` advisory and every high-severity one in
  the SDK lockfiles.
- Two security groups that were open to the whole internet are closed.
- The experiments list endpoint enforces the LIST permission.

### Deployment

- The CDK dependency cycle is broken, and a real `cdk synth` runs on every
  pull request rather than a stubbed one.
- Rollbacks go through CodeDeploy, and a traffic shift is approved rather than
  assumed.
- Resource names are deterministic and consistent across trees — the ECS
  cluster, the ECR repository and one Glue catalog instead of two.
- The published images no longer include an arm64 build that could not run.

### Dashboard

- A public homepage at `/`, with every dashboard route still behind
  authentication.
- A rate-limited login now reads as a rate-limited login rather than a dead
  API.

### Documentation

Every documentation link in the dashboard pointed at a site that had never
been built. The docs now resolve, and the tree they point into has been
checked: no broken links or anchors, no API endpoint that does not exist, and
no code example importing something that is not there.

## 0.1.0

Internal only; never published.
