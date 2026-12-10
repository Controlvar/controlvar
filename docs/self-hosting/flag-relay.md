# Flag relay (beta)

The flag relay runs beside your applications and passes their SDK requests on to the
Controlvar server. Each request keeps the application's own API key, and the application gets
the server's answer.

For now the relay only forwards: it answers no flag check itself, so while it cannot reach the
server every request it forwards is answered `502` or `504`. A local-evaluation SDK that already
holds the ruleset keeps answering from it, as it does when it cannot reach the server. The relay
runs from source; there is no image of it yet.

## What it forwards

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
| `GET /api/v1/feature-flags/evaluate/{flag_key}` | Forwards it | `502` or `504` |
| `POST /api/v1/feature-flags/evaluate/{flag_key}` | Forwards it | `502` or `504` |
| `GET /api/v1/feature-flags/user/{user_id}` | Forwards it | `502` or `504` |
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
server's own limit and sentence.

## Run it

In a clone of this repository, with Python 3.11:

```{.bash skip reason="checkout: installs the relay's three packages in a clone of this repository"}
python3.11 -m venv .venv-relay
.venv-relay/bin/pip install -r relay/requirements.txt
```

Then start it with your server's URL:

```{.bash skip reason="server: forwards every request to your Controlvar server"}
cd relay && CONTROLVAR_API_URL=https://controlvar.example.com ../.venv-relay/bin/python -m controlvar_relay
```

It listens on `127.0.0.1:8081` until you stop it. It has no rate limit of its own: put it behind
your proxy, as you do the API.

## Settings

The relay reads these from its environment when it starts.

| Setting | Default | What it is |
|---|---|---|
| `CONTROLVAR_API_URL` | none: required | The server's URL, `http://` or `https://` with a host and an optional port. |
| `RELAY_SERVER_HOST` | the host and port of `CONTROLVAR_API_URL` | The `Host` header every request to the server carries ([The Host header](#the-host-header)). |
| `RELAY_LISTEN` | `127.0.0.1:8081` | The address and port the relay listens on. |
| `RELAY_TIMEOUT_SECONDS` | `10` | How long it waits for each step of a request to the server: connecting, sending, reading the answer. |
| `CORS_ORIGINS` | empty: no CORS headers | The sites a browser may call it from, separated by commas ([Browsers](#browsers)). |

A value it cannot use stops it before it listens, with one of these lines on standard error and
exit status 2:

| Setting | Line |
|---|---|
| `CONTROLVAR_API_URL` | `CONTROLVAR_API_URL is required: the Controlvar server's URL, such as https://controlvar.example.com.` |
| `CONTROLVAR_API_URL` | `CONTROLVAR_API_URL must be an http:// or https:// URL with no user, path, query or fragment.` |
| `RELAY_SERVER_HOST` | `RELAY_SERVER_HOST must be a host name with an optional port, such as controlvar.example.com, with no scheme, path, user or space.` |
| `RELAY_LISTEN` | `RELAY_LISTEN must be a host and a port, such as 127.0.0.1:8081.` |
| `RELAY_TIMEOUT_SECONDS` | `RELAY_TIMEOUT_SECONDS must be a number of seconds above 0, such as 10.` |
| `CORS_ORIGINS` | `CORS_ORIGINS may not contain *: list the sites instead.` |
| `CORS_ORIGINS` | `CORS_ORIGINS must be origins such as https://app.example.com, separated by commas, with no path.` |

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
`sdk:ruleset` scope gets the server's `403` there, as it does from the server.

## The Host header

The relay connects to `CONTROLVAR_API_URL` and sends that URL's host and port as `Host`. A server
whose `PUBLIC_BASE_URL` is set answers only on that host, or on `ALLOWED_HOSTS` when that is set,
so a relay that reaches it by another name, such as `http://api:8000` inside Docker Compose, gets
`400` `Invalid host header` for every request. Set `RELAY_SERVER_HOST` to the host the server
answers on, such as `controlvar.example.com`: the relay still connects to `CONTROLVAR_API_URL`.
Set it rather than adding the relay's name to the server's `ALLOWED_HOSTS`, which replaces the
host `PUBLIC_BASE_URL` gives.

## Users' addresses and rate limits

The relay adds each connection's address to the end of `X-Forwarded-For`, after any the request
already carried. The API believes that header only from the proxies it trusts
([Users' addresses behind a proxy](proxies.md)). When it trusts the relay, it counts each
application's requests by the application's own address; otherwise every request through the
relay counts as the relay's, and the applications behind it share one address's SDK rate limit.

## Browsers

A browser SDK can call the relay only from a site `CORS_ORIGINS` lists. The relay answers that
site's preflight itself, allowing `GET` and `POST`, the `Content-Type` and `X-API-Key` headers,
and no credentials. Any other site gets no CORS header, so the browser keeps the answer from the
page. The server's own CORS headers are not passed on.

## Logs

The relay logs one line per request: the method, the path as the table above writes it, the
status and the time taken, such as
`GET /api/v1/feature-flags/evaluate/{flag_key} 200 12.3 ms`. A path not in the table is written
`(not listed)`. No line holds a flag key or user id from the path, the query or the API key.

## Troubleshooting

| What you see | What to do |
|---|---|
| `400` `Invalid host header` on every request | The server answers only on its own host: set `RELAY_SERVER_HOST` ([The Host header](#the-host-header)). |
| `404` `The flag relay does not answer or forward this path. Send it to the Controlvar server.` | The path is not in the table, or not with that method: send it to the server. |
| `413` `Request body larger than 5242880 bytes` | Send less than 5 MiB in one request, as to the server. |
| `502` `The flag relay could not reach the Controlvar server. Nothing was sent.` | Nothing reached the server: it is down, or `CONTROLVAR_API_URL` is wrong. Sending the request again is safe. |
| `504` `The Controlvar server did not answer the flag relay in time. The request may have been stored.` | The request may have reached the server: send an event again only with its `event_id` ([How events count](../guides/how-events-count.md#sending-an-event-again)). |
| The visual editor does not open on your page | The relay answers the editor's sign-in `404`: set the script's `data-api-url` to the server, not the relay ([Visual experiments](../sdk/visual.md)). |
