# SDK contract tests

Three layers keep the SDKs honest: the golden vectors, the ruleset vectors and the
value vectors (offline, against the SDKs in this tree), the published local evaluators
(against the releases on npm and PyPI), and the live contract (against a
running backend).

## 1. Golden vectors (offline)

`golden-vectors.json` fixes the MD5 consistent-hash function every SDK exports
(`{userId}:{flagKey}` → first 4 bytes little-endian ÷ 2^32). `hash_contract.py` runs each SDK's
**own** exported function against it -- not a copy of the algorithm -- through a thin harness per
SDK in `harness/`, and does every comparison itself: the hash (within 1e-10, less than one bucket),
the MD5 digest where the SDK exports one, the rollout inclusions, and exactly 9 hash vectors and
2 rollout vectors answered by each SDK.

| SDK | What runs | Needs |
| --- | --- | --- |
| `python` | `controlvar.consistent_hash` / `md5_hex` from `sdk/python` | python |
| `js` | `consistentHash` / `md5Hex` from the built package (`npm ci && npm run build` in `sdk/js`) | node |
| `edge` | `hashUser` / `md5Hex` from the built package (`sdk/edge`) | node |
| `react-native` | `hashUser` from `src/hash.ts`, loaded with node's type stripping (the package ships source) | node 22 |
| `go` | `ConsistentHash`, compiled from `sdk/go` through a `replace` directive | go |

`--list` names every other `sdk/` directory and why this job does not run it (iOS needs
CommonCrypto, Android a Kotlin build; their own hash tests run in `sdk-unit-tests.yml`), and fails
on a directory it does not classify. These run in the `SDK Contract Tests` job of the PR gate, one
step per SDK, and need no backend. The pytest run is the comparison's own tests.

```bash
python tests/sdk-contract/hash_contract.py --list
python -m pytest tests/sdk-contract -q -o addopts=""
python tests/sdk-contract/hash_contract.py python js edge react-native go
```

The hash is a utility only, and it is not the function the server buckets flag rollouts with. Since the
September 2026 SDK rewiring assignment and flag evaluation are decided by the backend; the one exception is
the opt-in, server-side local evaluation of the JavaScript and Python SDKs (below), which reproduces the
server's own `md5-mod100-v1` flag bucketing, not this hash.

## Ruleset vectors (server-side local evaluation, #226)

`ruleset-vectors.json` is the differential corpus for SDKs that evaluate flags locally from
`GET /api/v1/sdk/ruleset` (beta). It is **generated from the server**, never written by hand:
`backend/scripts/generate_ruleset_vectors.py` builds each corpus flag's ruleset entry with the
server's ruleset builder and runs the server's own flag evaluator for every case. The first
command rewrites the file; the second exits 1 if it is stale.

```bash
python -m backend.scripts.generate_ruleset_vectors
python -m backend.scripts.generate_ruleset_vectors --check
```

What it holds:

- `ruleset`: a complete ruleset document, as the endpoint serves it, for the corpus flags;
- `local_operators`: the one list of operators an SDK may evaluate itself (every other operator,
  and the legacy list shape, makes a flag `"evaluation": "remote"`); each SDK checks its own list
  against this one;
- `max_safe_integer` and `whitespace_code_points`: the numeric and whitespace limits of the local
  domain (a number of greater magnitude, or `is_null` on a string containing one of those code
  points, is answered by the server);
- `cases`: `(flag, user_id, context) → expected {enabled, reason}`, each marked `must_local` or
  not, and `counts`. A case of a string, number or json flag (#1497) also carries
  `expected_value`: the `value` the evaluate endpoint answers, the flag's `on_value` when
  `expected.enabled` is true and its `off_value` otherwise. It sits beside `expected`, not in it,
  so an SDK that does not read values compares `expected` as before.

The property an SDK must show: for **every** case it either defers to the server or returns
exactly `expected`, and for every `must_local` case it answers locally with exactly `expected`.
`counts.must_local` is the number of such cases, so an SDK that defers everything fails. An SDK
that reads values also returns exactly `expected_value` (compared as JSON: `1` is not `true`)
whenever it answers a value flag's case locally.

The value flags are each value type (`string`, `number`, `json`) as each kind of ruleset entry:
active and local (the entry carries `value_type`, `on_value` and `off_value`), active and remote
(no value: the SDK asks the server), inactive and archived (the entry carries `value_type` and
`off_value`). A boolean flag's entry carries no value field, exactly as before #1497.
`test_sdk_ruleset_vectors.py` asserts every type appears as every kind, from the file itself.

Which SDKs run it: the JavaScript SDK (`sdk/js/__tests__/evaluator.test.ts` runs its evaluator over
every case and pins the local count, the operator list and the whitespace list against this file;
`sdk/js/__tests__/local.test.ts` runs the cases through the public client), and the Python SDK
(`sdk/python/tests/test_evaluator.py` and `test_local.py`, the same checks). They run in the `js` and
`python` jobs of `SDK Unit Tests`, which every change under `tests/sdk-contract/` triggers.

Contexts are listed in their key order, which matters: the server flattens nested objects
first-writer-wins. No context relies on the order of integer-like keys, which JavaScript objects
reorder.

`backend/tests/unit/services/test_sdk_ruleset_vectors.py` fails when the file is stale (it
regenerates it in-process, with no database and no `.git`), pins the counts and the operator list,
and runs a reference local evaluator over the file. A change to the rules engine, the targeting
adapter or the flag service that moves any answer fails there until the file is regenerated.

`ruleset-vectors-2.json` is the same for ruleset schema 2 (`GET /api/v1/sdk/ruleset?schema=2`,
beta), written by the same script with `--schema 2` (and checked with `--schema 2 --check`). It
holds the corpus above plus flags only schema 2 needs: split flags, rules' own values and
prerequisites are local entries there, so their cases can be `must_local`, and a cycle, a chain of
four links, 21 prerequisites, a missing or remote prerequisite and a boolean flag required by value
are remote. `ruleset-vectors.json` does not change with it. No SDK reads it:
`test_sdk_ruleset_vectors_2.py` runs a reference evaluator of schema 2 over it, and
`test_published_ruleset_schema_2.py` checks that every published release refuses it by its format.
The flag relay (`relay/`) is the one reader of schema 2: `relay/tests/test_schema_2.py` sends
every case through the relay and requires each `must_local` case answered without the server,
with the file's answer and value, and every other case forwarded once.
`backend/tests/smoke/test_ruleset_vectors_readers.py` pins the files that name it and fails for
any package under `sdk/` or `relay/` that declares schema 2 without a test that reads it.

## Value vectors (typed getters, #1810)

`value-vectors.json` says what a typed getter (`getStringValue`, `getNumberValue`,
`getJsonValue`; Python `get_string_value` and the rest) returns for each answer of
`GET /api/v1/feature-flags/evaluate/{key}`, and whether it passes the reason to `onError(err,
'value')`. Each vector has a `response` (status and body), the `getter`, the `default` it is given,
`expect` (`"default"`, or the value it returns), `error_code` (`TYPE_MISMATCH`, `INVALID_RESPONSE`,
or `null`, which is not compared: a 404 or a 503 carries each SDK's own transport code) and
`reported`. It is **generated**, never edited by hand:

```bash
python -m backend.scripts.generate_value_vectors
python -m backend.scripts.generate_value_vectors --check
```

- `served` (42): bodies the server builds, by the evaluate route's own `evaluation_answer` from
  in-memory flags (each value type on and off, a boolean flag, falsy values, an inactive flag, a
  stored value outside the value rules, a split's value and a rule's own value of each type), and
  the route's 404 for an unknown key. Their `expect`,
  `error_code` and `reported` come from the generator's case table (the flag's stored values and
  the getter's type), not from the bodies and not from any SDK.
- `malformed` (14): answers no current server sends, written in the generator: a server from
  before flag values (neither `value` nor `value_type`), a value that does not match its
  `value_type`, an unknown `value_type`, a number beyond 2^53-1, a 503.

The JavaScript SDK (`sdk/js/__tests__/value-vectors.test.ts`), the Python SDK
(`sdk/python/tests/test_value_vectors.py`), the React SDK (`sdk/react/src/__tests__/valueVectors.test.ts`),
the React Native SDK (`sdk/react-native/__tests__/valueVectors.test.ts`), the Java SDK
(`sdk/java/core/src/test/java/com/controlvar/sdk/ValueVectorsTest.java`) and the .NET SDK
(`sdk/dotnet/tests/Controlvar.Tests/ValueVectorsTests.cs`) each answer every vector in one test
that counts the vectors it answered and checked and requires 56, so an empty file fails instead
of running nothing. They run in the `js`, `python`, `react`, `react-native`, `java` and `dotnet`
jobs of `SDK Unit Tests` (the .NET one on all three of its test legs). The Go SDK does not read this
file: its getters are methods of an evaluation result with no error channel, and it answers four of
the malformed vectors differently (no `value_type`; a number beyond 2^53-1; json `7` and json `"x"`,
decoded into an `any`), none of which a server sends.

`backend/tests/unit/services/test_sdk_value_vectors.py` fails when the file is stale (in-process,
no database, no `.git`), pins 42 and 14, checks that every served body as the server builds it
now carries what its case expects, and that the generator loads nothing from under `sdk/`.
`backend/tests/integration/api/test_flag_values_api.py` checks that both evaluate routes answer
with `evaluation_answer` and that the 404 body is the route's.

## 2. Published local evaluators (#1497)

The SDKs in this tree are not the only ones reading the ruleset. Every release already on a
registry with a local evaluator keeps reading what the server sends, and a document it cannot read
is dropped whole: it keeps answering from its last ruleset, so a later kill switch never reaches
it, and nothing on the server says so. `published-sdks.json` pins each such release by URL and
digest (npm `@controlvar/js-sdk` and PyPI `controlvar`, from 0.1.1 on; the file is the list),
with a declared `expectation`: `accepted` for every one today.

`test_published_ruleset.py` (G1) downloads each one (`published_sdks.py`: three attempts, five
seconds apart), checks the digest before unpacking it and on every later load, refuses an archive
with an absolute path, a `..` or a link in it, and unpacks only the evaluator's code into a fresh
directory. A harness (`harness/published_js_ruleset.cjs` under node, required by absolute path;
`harness/published_python_ruleset.py` under `python -I -S` with only the extraction on
`sys.path`) runs it in its own process from an empty working directory, and the test requires:

- identity: every SDK module it loaded is inside the verified extraction;
- outcome: driven through a baseline document, then `ruleset-vectors.json`'s `ruleset` plus a
  sentinel flag, then the sentinel turned off, it loads the server's ruleset (its version moves)
  and the sentinel answers `{enabled: false, reason: "inactive"}`. A release that refuses the
  format passes only if its pin says `format-refused`, which is a decision taken in that file;
- answers: every case is DEFER or exactly the server's `{enabled, reason}`, and the cases it
  answers locally are exactly the `must_local` ones (1337 today; the count is logged). Where a
  release returns a `value` (0.3.0 does) it must equal the case's `expected_value` as JSON, or
  `enabled` for a boolean flag; 0.1.1 and 0.2.0 read none (a value flag reaches them as on or
  off) and are compared on `enabled` and `reason` alone.

Every run also plants a defect into the inputs, against the same releases, and checks the
failure by its text: P1 a malformed flag, a string percentage (fails, naming the flag; an unknown `evaluation` is deferred to the server by 0.3.0, not refused), P2 a rule with no
integer percentage, P3 a percentage of `50.0` (fails for Python, passes for JavaScript, whose
`JSON.parse` makes it 50), P4 schema 2 under `accepted` (fails; passes under `format-refused`),
P5 keys the releases do not know at every level (passes), P6 the same files loaded from outside
the verified extraction (fails on identity), P7 one expected answer flipped, P8 a wrong digest
(fails before anything is unpacked), P9 a rule that serves "B" on a flag whose on value is "A"
(fails for 0.3.0, which returns the value, naming the case; passes for 0.1.1 and 0.2.0).

`backend/tests/integration/api/test_ruleset_published_sdk_compat.py` (G2) does the same for the
pinned Python releases with the route's own response bytes: a DEVELOPER creates flags of every shape
through the API, the releases load `GET /api/v1/sdk/ruleset`, answer exactly as `/evaluate`
does, and both kill switches (deactivate, and a safety rollback to 0%) reach them.

There is no skip. With no network or no node the tests fail and say so. They run wherever
`pytest tests/sdk-contract` runs: the SDK Contract Tests job, core-build's `vectors` step,
nightly-qa, and rc-evidence at a release tag.

`published_versions_check.py` lists every version on both registries, reads each file's member
names (no extraction, no import), and fails when a release with a local evaluator is not pinned,
or a pin is not the registry's file and digest. It runs in nightly-qa and rc-evidence, not on pull
requests: a publish would otherwise turn every open pull request red until the pin lands. A new
release with a local evaluator is added to `published-sdks.json` after it is published.

```bash
python -m pytest tests/sdk-contract/test_published_ruleset.py -o addopts="" -q
python tests/sdk-contract/published_versions_check.py
```

## 3. Live contract (against a running backend)

`live/run_live_contract.py` runs every SDK's `contract_smoke` entry point against a real backend
and checks the JSON it prints: a sticky assignment (`control` / `treatment`), a flag evaluation
(`enabled: true`), one tracked event with an experiment key, and one key-less event that fans out
to the cached assignment and flag. The smokes of the SDKs in `ATTRIBUTE_SDKS` (`js` and
`react-native`, #1520; `java` and `dotnet`, #1718 and #1719; `android`, #2017; and
`python`, #1897) also evaluate the seed's `sdk_contract_targeted` flag (0% rollout, one rule, `plan` equals `pro`, at 100%) for
one user with `{"plan": "pro"}` and then, with nothing cached,
`{"plan": "free"}`, and must report `"targeted": {"pro": true, "free": false, "reason":
"targeting_rule"}`; an SDK that drops the attributes is answered by the 0% rollout and its row
fails with `targeted.pro=False (seeded rule plan=pro)`. As with `EXPOSURE_SDKS`, an SDK not listed
may not report it, and CI runs every listed SDK with `--strict`, so a missing toolchain fails the
row instead of skipping it. Before the SDKs it checks `GET /api/v1/sdk/ruleset` once: the
seed's plain key gets 403, its `sdk:ruleset` key gets the ruleset with `sdk_contract_flag` in it,
and sending the ETag back gets 304 (the `ruleset (server)` row; `CONTROLVAR_LOCAL_API_KEY`
overrides the scoped key). Then, also once, that a key answers its own flag environment (the
`ruleset (staging)` row, #2011): the seed configures `sdk_contract_flag` off and
`sdk_contract_targeted` on in staging, the other way round from production, and its two staging
keys must be answered that, by the evaluate route and by the ruleset, while the production key is
answered production's by the evaluate route. The SDK rows use the production keys. Then, also
once, the seed's two multi-way flags (the `multiway (server)` row, #2012): the evaluate route must
answer three users of `sdk_contract_multiway` (on at 100%, a split of `red`, `green` and `blue`
weighted 34/33/33) three distinct values, each the one the seed picked the user for with the
server's own split function, and a user with `{"plan": "pro"}` the value of
`sdk_contract_rule_value`'s rule, `pro-copy`; `/feature-flags/user/{id}` must answer both flags
with booleans. A server that serves the on value in place of the split's fails the row with
`3 users got 1 distinct value; expected 3`. After the SDKs,
each SDK with a local mode runs its local smoke with the seed's `sdk:ruleset` key (the
`python (local)` and `js (local)` rows): the runner reads the database before and after, through the backend's own
`SafetyService.get_error_metrics`, and requires no new per-user evaluation row (no evaluate call),
the safety denominator grown by exactly the local evaluations, and the counted error count by
exactly the errors the smoke reported with the `sdk:ruleset` key. It then reports one error with the
seed's plain key and requires that it is stored but not counted (`error_count` +0,
`uncounted_error_count` +1): only reports sent with a server-side key count toward automatic
rollback. The runner therefore needs the backend's Python environment and `POSTGRES_*`.

The runner also gives every smoke that `sdk:ruleset` key as `CONTROLVAR_LOCAL_API_KEY` (and a decoy
under the former name), because `POST /api/v1/tracking/alias` needs a server-side key. With it the
smokes of the SDKs in `ALIAS_SDKS` (`js` and `python`, #449) link two ids: a new client assigns a
fresh anonymous id, links it to a fresh known id twice (`created` true, then false), sends one
key-less event under the known id before anything assigned it, then assigns the known id, which must
be answered the anonymous id's variant. The runner then reads the database and requires one
assignment row among the two ids, held by the anonymous id, and the event stored once, under the
anonymous id, with the experiment and that variant. An SDK that does not copy the anonymous id's
keys to the known id fails with `alias: 0 tagged events (experiment_id NULL)`, and a server that
does not follow the link when it receives the event with `alias: event variant NULL`. As with
`EXPOSURE_SDKS`, an SDK not listed may not report it.

The smokes of the SDKs in `MULTIWAY_SDKS` (`js`, `react`, `react-native`, `java` and `dotnet`, the
SDKs with typed getters, #2012) read the two multi-way flags with their string getter:
`sdk_contract_multiway` for each user the runner gives in `CONTRACT_MULTIWAY_USERS`
(comma-separated, the seed's three), and `sdk_contract_rule_value` for one user with
`{"plan": "pro"}`. They report `"multiway": {"users": {<user>: <value>, ...}, "rule": <value>}`,
and the runner requires each user's value of the split and the rule's own value: a getter that
falls back fails with `multiway.users['mw-user-1']='smoke-default' (expected 'green', the split's
value for the user)`. As with `EXPOSURE_SDKS`, an SDK not listed may not report it.

Last come the published releases (#1497 and #2012; `PUBLISHED_LOCAL`: the
`js 0.2.0 (published, local)`, `python 0.2.0 (published, local)` and
`python 0.3.0 (published, multi-way)` rows). Each is downloaded and checked by digest as in
section 2, and its own client runs in local mode against this server
(`harness/published_js_live.cjs`, `harness/published_python_live.py`): it must load the ruleset
the server serves and answer the seed's three value flags (`sdk_contract_value_string`,
`_number`, `_json`) locally as on. The runner then signs in as the seed's DEVELOPER and turns
them off through the API; within one refresh (5 seconds, 0.2.0's shortest) each must answer
`inactive`, still locally. The flags are turned back on afterwards, and the seed turns them back
on if a run stopped in between. The 0.3.0 row reads `sdk_contract_multiway` instead, for the first
of the seed's users: its ruleset entry is `remote`, so the release must answer it from the server
(`source` `server`) with the server's value of the split, and, once the runner turns the flag off,
`inactive` locally with the off value within one refresh. A ruleset that gave the flag a local
entry would have the release serve every user the on value, locally, and fails the row. These rows
need the network (npm and PyPI) and, for js, node.

```bash
source venv/bin/activate
export APP_ENV=development POSTGRES_SERVER=localhost POSTGRES_DB=experimentation POSTGRES_SCHEMA=experimentation

python backend/scripts/seed_sdk_contract.py
uvicorn backend.app.main:app --port 8000 &
python tests/sdk-contract/live/run_live_contract.py
python tests/sdk-contract/live/run_live_contract.py --sdk go --sdk python --strict
```

- `python backend/scripts/seed_sdk_contract.py`: experiment sdk_contract_ab, flag sdk_contract_flag, a string, a number and a json flag, the targeted flag sdk_contract_targeted (0%, rule plan=pro at 100%), the multi-way flags sdk_contract_multiway (100%, a split of three values) and sdk_contract_rule_value (0%, the same rule with a value of its own), API keys -> live/.api_key, live/.api_key_local (sdk:ruleset), and the same two of the staging environment -> live/.api_key_staging, live/.api_key_local_staging, with staging's settings for the two flags; runs only with ENVIRONMENT development or test, like the demo seeds
- `uvicorn backend.app.main:app --port 8000 &`: or ./demo/setup-local.sh
- `python tests/sdk-contract/live/run_live_contract.py`: all SDKs whose toolchain is installed

Each SDK documents its smoke command in its README; the runner's `MANIFEST` lists them. Missing
toolchains are skipped (reported as `SKIP`) unless `--strict` is given. The seeded API key can be
overridden with `CONTROLVAR_API_KEY`, the backend with `CONTROLVAR_API_URL` (the runner still reads
the former names, `EXPERIMENTLY_API_KEY` and `EXPERIMENTLY_API_URL`, when these are not set).
A local run of the runner needs the seed's scoped key (`live/.api_key_local`); without it the `js` and `python` rows fail on `alias`.

Three entries need no toolchain beyond node or a JVM, but get there differently from the rest:

| SDK | How it runs under the contract |
| --- | --- |
| `react` | `sdk/react/examples/contract_smoke.mjs` drives the SSR entry point (`ServerClient`) plus `ExperimentationClient` for tracking, under plain node — no DOM, no React render. `trackEvent` never throws, so the smoke wraps `fetch` and fails on any tracking call that did not return 2xx. |
| `react-native` | A Jest test (`sdk/react-native/examples/contract_smoke.test.ts`, `jest.contract.config.js`) under `testEnvironment: node` with the in-memory AsyncStorage mock — no device, emulator or Metro. The package ships no build output, so Jest's ts-jest transform is the build. Jest owns stdout, so the report is written to `.contract_smoke.json` and the MANIFEST command `cat`s it. |
| `android` | `sdk/android/jvm/` compiles the Android SDK's Kotlin sources for a plain JVM (they touch no `android.*` API) with Maven, and `sdk/android/examples/contract_smoke.sh` runs the smoke from that build — no Android SDK, no emulator. The same module runs the SDK's 78 unit tests: `cd sdk/android/jvm && ./mvnw clean test`. |

Contract details (endpoints, bodies, fan-out rule, smoke output format) live in
`docs/sdk-guide.md` ("Endpoint contract").

**The fan-out rule includes held-out answers.** An assignment the server answered with
`"assigned": false` (the global holdout, a mutual exclusion group or targeting turned the user
away) is cached like any other, and a key-less `track()` fans out to it. Holdout results
(`GET /api/v1/holdout/{id}/results`, #445) depend on this: they count a held-out user's events
exactly as everyone else's, so an SDK that dropped `assigned: false` answers from the fan-out would
leave the holdout group without events and report a difference that is not there. The JavaScript
SDK pins it (`fans out to an assignment the global holdout answered`, in
`sdk/js/__tests__/client.test.ts`).
