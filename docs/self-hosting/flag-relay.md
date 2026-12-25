# Flag relay (beta)

The flag relay runs beside your applications. It answers their flag checks from the Controlvar
server's ruleset, also while it cannot reach the server, and passes their other SDK requests on to
the server. Each request it passes on keeps the application's own API key, and the application
gets the server's answer.

It answers a flag check only for an API key the server accepts, and only when it can be sure of
the server's answer; it forwards every other check to the server. From Controlvar 0.51.0 it also
answers a flag with a split, a rule with its own value or a prerequisite; with an older server it
forwards those, and `/health` says `ruleset_schema` `1`. A flag the server's ruleset leaves to the
server ([what stays with the server](../api/endpoints.md#the-flag-rulesets-second-format-beta)) is
forwarded, so while the relay cannot reach the server it gets `502` or `504`. The relay runs from
source, or beside the server in Docker Compose or the Helm chart, from the image
`ghcr.io/controlvar/controlvar-relay`. That image is published with each release from 0.51.0 on,
signed, at the release's version.

## What it answers and forwards

| Path | Relay | While the server is down |
|---|---|---|
| `POST /api/v1/tracking/assign` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/assign/batch` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/track` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/events` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/batch` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/alias` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/errors` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/errors/batch` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/evaluations` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/visual` | Forwards it | `502` or `504` |
| `POST /api/v1/tracking/visual/preview` | Forwards it | `502` or `504` |
| `GET /api/v1/tracking/assignments/{user_id}` | Forwards it | `502` or `504` |
| `GET /api/v1/feature-flags/evaluate/{flag_key}` | Answers it from the ruleset, or forwards it | Answered from the ruleset it holds, or `502` or `504` |
| `POST /api/v1/feature-flags/evaluate/{flag_key}` | Answers it from the ruleset, or forwards it | Answered from the ruleset it holds, or `502` or `504` |
| `GET /api/v1/feature-flags/user/{user_id}` | Answers it from the ruleset, or forwards it | Answered from the ruleset it holds, or `502` or `504` |
| `GET /api/v1/sdk/ruleset` | Forwards it | `502` or `504` |
| `POST /api/v1/visual-editor/tickets/claim` | Answers `404`: the visual editor signs in at the server | `404` |

Any other path, or a listed path with another method, is answered `404`
([Troubleshooting](#troubleshooting)), and the server never sees it.

The relay sends the server one request for each request it forwards, never sends it again, and
follows no redirect: a `429` comes back with its `Retry-After`. The method, path, query and body
reach the server unchanged, and of the request's headers only `X-API-Key`, `Content-Type`,
`Accept`, `If-None-Match` and `User-Agent`. The server's answer comes back with its status, body
and headers, except the headers that describe the connection; a compressed answer comes back
decompressed. A request body larger than 5 MiB (5,242,880 bytes) is answered `413`, with the
server's own limit and sentence. An answer larger than 8 MiB (8,388,608 bytes) is not passed on:
the relay answers `502`. Nor is one compressed more than once, or with anything but gzip or deflate.

## Flag checks it answers itself

The relay asks the server for its ruleset (`GET /api/v1/sdk/ruleset?schema=2`) and for the list of
API keys the server accepts (`GET /api/v1/sdk/relay/keys`), and answers a flag check itself when all
of these hold:

- it holds both, and they are no older than `RELAY_MAX_STALE_SECONDS` when that is set;
- the request carries one `X-API-Key`, and the key is in the list and not past its expiry;
- the server would take the request as it is: a user id of 1 to 255 characters, a `context` that
  is a JSON object within the server's limits, and nothing else in the query or body;
- the ruleset answers the flag: for `GET /api/v1/feature-flags/user/{user_id}`, every active flag.

Its answer is the server's: the same `enabled`, `value`, `value_type` and `reason`, in the same
body. Anything else is forwarded, and the server answers it: the relay never answers `401` or
`403` itself. A key the relay's list does not hold yet, such as one created since its last poll,
is forwarded until the next poll.

It asks for the ruleset's second format, schema 2 (beta), in which a flag with a split, a rule with
its own value or a prerequisite is listed for local evaluation
([the ruleset's second format](../api/endpoints.md#the-flag-rulesets-second-format-beta)). A server
older than 0.51.0 sends the first format, schema 1, and the relay reads whichever it gets: when the
server is upgraded, or rolled back, the relay follows at its next poll and logs the change once,
such as `ruleset schema 2, was 1`. A flag whose entry holds anything the relay does not know, as a
newer server's may, is forwarded, and so is every flag that requires it. So is a flag whose
prerequisites form a cycle, a chain of more than 3 links or reach more than 20 flags, which only a
direct database write can leave.

`GET /api/v1/sdk/ruleset` is always forwarded: the relay never serves its own copy, and the server
decides which keys may have it.

## Run it

In a clone of this repository, with Python 3.11:

```{.bash skip reason="checkout: installs the relay's three packages and the Python SDK in a clone of this repository"}
python3.11 -m venv .venv-relay
.venv-relay/bin/pip install -r relay/requirements.txt ./sdk/python
```

Then start it with your server's URL and the relay's key:

```{.bash skip reason="server: polls your Controlvar server and forwards requests to it"}
cd relay && CONTROLVAR_API_URL=https://controlvar.example.com CONTROLVAR_SERVER_KEY=... ../.venv-relay/bin/python -m controlvar_relay
```

It listens on `127.0.0.1:8081` until you stop it. It has no rate limit of its own: put it behind
your proxy, as you do the API. It serves at most 128 connections at once and answers `503` to
more.

To run it in Docker Compose beside the server instead, turn on its `relay` profile as
[Flag relay (beta)](https://github.com/Controlvar/controlvar/blob/main/deploy/compose/README.md#flag-relay-beta)
in the Compose README says. In Kubernetes, turn on `relay.enabled` in the Helm chart as
[Flag relay (beta)](kubernetes.md#flag-relay-beta) in the Kubernetes guide says.

## Its key

`CONTROLVAR_SERVER_KEY` is an API key with the `sdk:ruleset` scope, in the environment the relay
serves, whose owner can change feature flags. The relay sends it only on its own requests to the
server, never on an application's. Keep it as you keep the API's own secrets, and give the
`sdk:ruleset` scope only to keys that stay on your servers: it reads every flag's rules.

A relay serves one environment, its key's: it answers only for keys of that environment, and
forwards a key of another one.

## Point an SDK at it

Give the SDK the relay's address where you would give it the server's, and keep each
application's own API key. Each SDK's page names the option: [JavaScript](../sdk/javascript.md),
[Python](../sdk/python.md), [Go](../sdk/go.md), [Java](../sdk/java.md), [.NET](../sdk/dotnet.md),
[Ruby](../sdk/ruby.md), [PHP](../sdk/php.md), [Elixir](../sdk/elixir.md),
[React](../sdk/react.md), [React Native](../sdk/react-native.md), [Android](../sdk/android.md),
[iOS](../sdk/ios.md), [Flutter](../sdk/flutter.md), [Edge](../sdk/edge.md) and
[OpenFeature](../sdk/openfeature.md). Serve the relay at the root of an origin of its own, as the
server is: some SDKs, such as Go, take an origin only.

A local-evaluation SDK fetches its ruleset through the relay, so it answers flags itself as it
does against the server ([Local evaluation](../sdk/local-evaluation.md)). A key without the
`sdk:ruleset` scope gets the server's `403` there, as it does from the server. A flag such an SDK
sends to the server goes to the relay, which answers it or forwards it.

## How old its answers can be

The relay asks the server again every 30 seconds, give or take 10% (`RELAY_REFRESH_INTERVAL_SECONDS`,
at least 5 seconds), so a flag it answers itself serves a change within 33 seconds. An SDK in
server mode behind it keeps an answer for its cache lifetime, so it serves the change within 5
minutes 33 seconds with the defaults ([Turning a flag off](../feature-flags/kill-switch.md)). A
local-evaluation SDK fetches the server's ruleset through the relay and keeps its own 33 seconds.

While the relay cannot reach the server it answers from the ruleset and key list it last got, with
no time limit unless `RELAY_MAX_STALE_SECONDS` is set, and asks again later each time, up to 5
minutes apart, so once the server answers again a change can take up to 5 minutes more. Past
`RELAY_MAX_STALE_SECONDS` it answers no flag check itself and forwards every one. If the server
refuses the relay's key (`401` or `403`) or has no route the relay asks (`404`), the relay drops
both, forwards every check, and asks again every 10 minutes.

## While the server is down

Nobody can turn a flag off while the server is down: the switch, the API and safety rollbacks run
on the server. The relay answers the flag checks it can, from what it holds, and every request it
forwards gets `502` or `504`. A key the server stops accepting meanwhile keeps getting the relay's
answers until the relay reaches the server again; while the relay can reach it, until its next
poll. A key created meanwhile is forwarded, and gets `502` or `504`.

## The data directory

With `RELAY_DATA_DIR` set, the relay keeps the ruleset and the key list there and reads them back
when it starts, so a relay restarted while the server is down answers as before, its answers as
old as the files. Each file is written whole, with mode 0600; a file the relay cannot use is named
in its log and left out. It keeps one file for the ruleset, of the format it holds. The files hold
every flag's rules, with the values in them, the values its split and rules serve and the flags it
requires, and the hashes of the environment's API keys: keep the directory as you keep the key.
Without it the relay keeps nothing, and after a restart answers no flag check itself until it
reaches the server. The image uses `/var/lib/controlvar-relay`, with mode 0700 and owned by the
user it runs as, 10001. The Helm chart mounts an `emptyDir` there and keeps the files in a 0700
directory inside it, so they outlast a restart of the relay's container but not a new pod.

## Reports

The server counts every flag check it answers, and safety monitoring divides the errors
applications report by that count. Every minute, and once more when it stops, the relay sends the
server the number of checks it answered itself (`POST /api/v1/tracking/evaluations`, under its own
key); a check it forwards is counted by the server. Each report is sent once. The server records at
most 100,000 a minute for one key and flag, so above about 1,667 checks a second of one flag
through one relay the rest are not counted, and that flag's error rate reads higher than it is: an
automatic rollback can come sooner. A relay whose key is not a production key gets every count
back as `environment`, because the server records counts in production only; that is expected.

## Health

| Path | Answer |
|---|---|
| `GET /health/live` | `200` while the relay runs |
| `GET /health/ready` | `200` while it holds a ruleset and a key list it may answer from, stale ones included; otherwise `503` |
| `GET /health` | `200` with the fields below, or `503` when `status` is `no_ruleset` |

| Field | What it is |
|---|---|
| `status` | `ok`; `stale` when the last poll failed and it answers from what it holds; `no_ruleset` when it has nothing it may answer from |
| `flag_environment` | The environment its key belongs to |
| `ruleset_schema` | The ruleset's format: `2` from Controlvar 0.51.0 and later, `1` from an older server |
| `ruleset_version` | The ruleset's version, its ETag |
| `ruleset_age_seconds` | Seconds since the server last confirmed the ruleset |
| `keys_age_seconds` | Seconds since the server last confirmed the key list |
| `last_refresh_at` | When a poll last succeeded |
| `last_error` | The last poll's failure, one of the sentences under [Troubleshooting](#troubleshooting), or `null` |
| `local_flags` | Active flags it can answer itself |
| `remote_flags` | Active flags it forwards |
| `answered_locally` | Flag checks it answered since it started |
| `forwarded_unlisted_key` | Flag checks it forwarded because their key was not in its list |
| `reports` | Checks it reported: `accepted`; not recorded, by the server's reason: `ceiling`, `environment`, `unknown_flag`; and `failed`, never delivered |

No field holds a key, part of one, a user id, a query or the server's URL. The health paths take no
key, so anyone who can reach the relay can read them.

## The Host header

The relay connects to `CONTROLVAR_API_URL` and sends that URL's host and port as `Host`. A server
whose `PUBLIC_BASE_URL` is set answers only on that host, or on `ALLOWED_HOSTS` when that is set,
so a relay that reaches it by another name, such as `http://api:8000` inside Docker Compose, gets
`400` `Invalid host header` for every request. Set `RELAY_SERVER_HOST` to the host the server
answers on, such as `controlvar.example.com`: the relay still connects to `CONTROLVAR_API_URL`.
Set it rather than adding the relay's name to the server's `ALLOWED_HOSTS`, which replaces the
host `PUBLIC_BASE_URL` gives. The Helm chart sets it to `publicBaseUrl`'s host.

## Settings

The relay reads these from its environment when it starts.

| Setting | Default | What it is |
|---|---|---|
| `CONTROLVAR_API_URL` | none: required | The server's URL, `http://` or `https://` with a host and an optional port. |
| `CONTROLVAR_SERVER_KEY` | none: required | The relay's own API key ([Its key](#its-key)). |
| `RELAY_SERVER_HOST` | the host and port of `CONTROLVAR_API_URL` | The `Host` header every request to the server carries ([The Host header](#the-host-header)). |
| `RELAY_LISTEN` | `127.0.0.1:8081` | The address and port the relay listens on. |
| `RELAY_TIMEOUT_SECONDS` | `10` | How long it waits for each step of a request to the server: connecting, sending, reading the answer. |
| `RELAY_REFRESH_INTERVAL_SECONDS` | `30` | How often it asks the server for the ruleset and the key list ([How old its answers can be](#how-old-its-answers-can-be)). |
| `RELAY_MAX_STALE_SECONDS` | none: no limit | How old a ruleset or key list it still answers from may be. |
| `RELAY_DATA_DIR` | none: nothing kept | A directory for the ruleset and the key list ([The data directory](#the-data-directory)). |
| `CORS_ORIGINS` | empty: no CORS headers | The sites a browser may call it from, separated by commas ([Browsers](#browsers)). |

A value it cannot use stops it before it listens, with one of these lines on standard error and
exit status 2:

| Setting | Line |
|---|---|
| `CONTROLVAR_API_URL` | `CONTROLVAR_API_URL is required: the Controlvar server's URL, such as https://controlvar.example.com.` |
| `CONTROLVAR_API_URL` | `CONTROLVAR_API_URL must be an http:// or https:// URL with no user, path, query or fragment.` |
| `CONTROLVAR_SERVER_KEY` | `CONTROLVAR_SERVER_KEY is required: an API key with the sdk:ruleset scope, in the environment this relay serves.` |
| `CONTROLVAR_SERVER_KEY` | `CONTROLVAR_SERVER_KEY must be an API key: printable ASCII with no space.` |
| `RELAY_SERVER_HOST` | `RELAY_SERVER_HOST must be a host name with an optional port, such as controlvar.example.com, with no scheme, path, user or space.` |
| `RELAY_LISTEN` | `RELAY_LISTEN must be a host and a port, such as 127.0.0.1:8081.` |
| `RELAY_TIMEOUT_SECONDS` | `RELAY_TIMEOUT_SECONDS must be a number of seconds above 0, such as 10.` |
| `RELAY_REFRESH_INTERVAL_SECONDS` | `RELAY_REFRESH_INTERVAL_SECONDS must be a number of seconds of at least 5, such as 30.` |
| `RELAY_MAX_STALE_SECONDS` | `RELAY_MAX_STALE_SECONDS must be a number of seconds no lower than RELAY_REFRESH_INTERVAL_SECONDS.` |
| `RELAY_DATA_DIR` | `RELAY_DATA_DIR must be an existing directory, not a link, that the relay's user owns and can write and that group and others cannot write.` |
| `CORS_ORIGINS` | `CORS_ORIGINS may not contain *: list the sites instead.` |
| `CORS_ORIGINS` | `CORS_ORIGINS must be origins such as https://app.example.com, separated by commas, with no path.` |

## Users' addresses and rate limits

The relay adds each connection's address to the end of `X-Forwarded-For`, after any the request
already carried. The API believes that header only from the proxies it trusts
([Users' addresses behind a proxy](proxies.md)). When it trusts the relay, it counts each
application's requests by the application's own address; otherwise every request through the
relay counts as the relay's, and the applications behind it share one address's SDK rate limit. A
flag check the relay answers itself never reaches the server, so neither the server's rate limits
nor its `DEMO_MODE`, which refuses `POST /api/v1/feature-flags/evaluate/{flag_key}`, apply to it.

## Browsers

A browser SDK can call the relay only from a site `CORS_ORIGINS` lists. The relay answers that
site's preflight itself, allowing `GET` and `POST`, the `Content-Type` and `X-API-Key` headers,
and no credentials. Any other site gets no CORS header, so the browser keeps the answer from the
page. The server's own CORS headers are not passed on.

## Logs

The relay logs one line per request: the method, the path as the table above writes it, the
status, `local` when the relay answered the request itself or `forwarded` when it sent it to the
server, and the time taken, such as
`GET /api/v1/feature-flags/evaluate/{flag_key} 200 local 0.4 ms`. A path not in the table is
written `(not listed)`. A failed poll or report is logged with its path and the status or the
error. No line holds a flag key or user id from the path, the query or an API key.

When `RELAY_DATA_DIR` is not set it says so when it starts:
`RELAY_DATA_DIR is not set: the relay keeps nothing on disk, so after a restart it answers no flag check itself until it reaches the server.`

## Troubleshooting

| What you see | What to do |
|---|---|
| `400` `Invalid host header` on every request | The server answers only on its own host: set `RELAY_SERVER_HOST` ([The Host header](#the-host-header)). |
| `404` `The flag relay does not answer or forward this path. Send it to the Controlvar server.` | The path is not in the table, or not with that method: send it to the server. |
| `404` `The flag relay does not answer or forward this path. Send it to the Controlvar server.` for a user id that holds `/` | The relay passes on no path segment that holds a slash, encoded or not, so it refuses `GET /api/v1/feature-flags/user/{user_id}` and `GET /api/v1/tracking/assignments/{user_id}` for that id. Ask the server for that user, or ask the relay for each flag with `GET /api/v1/feature-flags/evaluate/{flag_key}?user_id=`, which takes the id in the query. |
| `413` `Request body larger than 5242880 bytes` | Send less than 5 MiB in one request, as to the server. |
| `502` `The flag relay could not reach the Controlvar server. Nothing was sent.` | Nothing reached the server: it is down, or `CONTROLVAR_API_URL` is wrong. Sending the request again is safe. |
| `502` `The Controlvar server's answer is larger than 8388608 bytes, the most the flag relay passes on.` | Ask the server for less, or ask it directly. |
| `502` `The Controlvar server's answer is compressed more than once, or not with gzip or deflate, so the flag relay does not pass it on.` | Something between the relay and the server compressed the answer: point `CONTROLVAR_API_URL` at the server. |
| `503` from the relay | More than 128 connections at once: put the relay behind your proxy, or run more than one. |
| `504` `The Controlvar server did not answer the flag relay in time. The request may have been stored.` | The request may have reached the server: send an event again only with its `event_id` ([How events count](../guides/how-events-count.md#sending-an-event-again)). |
| The visual editor does not open on your page | The relay answers the editor's sign-in `404`: set the script's `data-api-url` to the server, not the relay ([Visual experiments](../sdk/visual.md)). |
| `/health` `last_error`: `The Controlvar server does not accept CONTROLVAR_SERVER_KEY (401): it is unknown, revoked or expired, or its owner is inactive.` | Give the relay a key the server accepts ([Its key](#its-key)). It forwards every check until then, and asks again every 10 minutes. |
| `last_error`: `The Controlvar server refused CONTROLVAR_SERVER_KEY (403): it needs the sdk:ruleset scope and an owner who can change feature flags.` | Give the key that scope, or use a key of a user who can change flags. |
| `last_error`: `The Controlvar server answered 404 to the relay's poll: the flag relay needs Controlvar 0.50.0 or later.` | Upgrade the server. |
| `last_error`: `The Controlvar server sent a ruleset in a format this relay does not read: upgrade the relay.` | Run the relay from the server's own release. |
| `/health` `ruleset_schema` is `1` | The server is older than 0.51.0: flags with a split, a rule with its own value or a prerequisite are forwarded. Upgrade the server. |
| `last_error`: `The Controlvar server refused the relay's Host header (400): set RELAY_SERVER_HOST to the host the server answers on.` | See [The Host header](#the-host-header). |
| `last_error`: `The Controlvar server answered 429 to the relay's poll: the relay waits for its Retry-After.` | The relay shares the server's rate limit with what else runs at its address ([Users' addresses and rate limits](#users-addresses-and-rate-limits)). |
| `last_error`: `The relay could not reach the Controlvar server.` | The server is down, or `CONTROLVAR_API_URL` is wrong. The relay answers from what it holds. |
| `last_error`: `The Controlvar server did not answer the relay's poll in time.` | The server is slow or the network is: see `RELAY_TIMEOUT_SECONDS`. |
| `last_error`: `The Controlvar server answered the relay's poll with an error.` | Look in the server's logs. The relay answers from what it holds. |
| `last_error`: `The Controlvar server's answer to the relay's poll is not a valid document.` | Something between the relay and the server changed the answer: point `CONTROLVAR_API_URL` at the server. |
| `last_error`: `The Controlvar server's answer to the relay's poll is larger than the relay reads.` | The ruleset or the key list is larger than 8 MiB. |
| `last_error`: `The relay's poll failed before it had an answer.` | Look in the relay's log for the error. |
| The log line `A file in RELAY_DATA_DIR is not used: it is not a regular file of the relay's own with mode 0600, or holds no valid document.` | The relay starts without it and writes a new one at its next poll. |
| The log line `A file in RELAY_DATA_DIR could not be written or removed; the relay goes on with what it holds in memory.` | Check the directory's space and permissions. |
