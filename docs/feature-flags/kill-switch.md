# Turning a Flag Off

Turning a flag off is the kill switch: the switch on the flag's page, `"is_active": false` (or
`POST …/deactivate`), or a safety rollback to 0%. The server's answer changes at once: from the
next evaluation it answers `enabled: false` with `reason: "inactive"`, and it keeps no cache of
flags. Each client, though, keeps serving an answer it already has until that answer expires. The
same goes for any change to a flag: its rollout percentage, its rules, a rollback to a lower
percentage.

## Environments

A flag has settings in each [environment](environments.md), and turning it off changes the
settings of one. The switch on a flag's page turns it off in the environment the page shows.
`"is_active": false` on `PUT /api/v1/feature-flags/{id}`, `POST …/deactivate` and a safety
rollback to 0% turn it off in production. Production stays on when the flag is turned off in
staging, and staging stays as it was when it is turned off in production. Archiving a flag turns
it off in every environment. The times below hold in every environment.

Where production [requires approval](environments.md#approvals-beta), `"is_active": false` on the
`PUT`, `POST …/deactivate` and the other on and off routes answer 403 to everyone, superusers
included, and turn nothing off. The dashboard's switch then files a request instead. The way to
turn the flag off without an approval is a superuser's safety rollback to 0% (**Roll back to 0%** on
the flag's page in Production), or a superuser turning approval off.

## How long each client takes

With the defaults, every client below serves the change within 5 minutes, the next time your code
asks it for the flag, except the edge SDK: 1 minute, or about 2 with a KV store, plus the store's
own propagation time (an instance can copy a KV entry up to 60 seconds old into its memory for
another 60); and a React Native app that restarts: up to 10 minutes. It gives the unexpired answer
it stored a new cache lifetime when it first asks after the restart, unless `offlineFallback` is
off.

The server-mode JavaScript and Python SDKs ask the API again only after their cache lifetime ends,
not before; a flag turned off is therefore served for at most that lifetime after the switch.

| SDK | Cache lifetime (default) | Clear it from your code |
|---|---|---|
| JavaScript | `cacheTtlMs` (300000 ms) | `clearCache()` |
| React | `config.cacheTtlMs` (300000 ms) | `client.clearCache()`, with `client` from `useExperimentation()` |
| React Native | `cacheTtlMs` (300000 ms) | `clearCache()`, and `clearStorage()` for the copy in AsyncStorage |
| Python | `cache_ttl_seconds` (300) | `clear_cache()` |
| Go | `WithCacheTTL` (5m); 0 or less never expires | none: create a new client |
| Java | `cacheTtlMs` (300000); Spring `experimentation.cache-ttl-seconds` (300) | `clearCache()`, `invalidateCache(userId, key)` |
| .NET | `CacheTtlSeconds` (300) | `ClearCache()` |
| Ruby | `cache_ttl` (300) | `clear_cache` |
| PHP | `cacheTtl` (300); 0 never expires; never past the PHP process | `clearCache()` |
| Elixir | `:cache_ttl` (300) | `clear_cache(client)` |
| iOS | `cacheTTL` (300 seconds) | `clearCache()` |
| Android | `cacheTtlMs` (300000) | `clearCache()`, `invalidateCache(userId, key)` |
| Flutter | `cacheTtl` (5 minutes) | `clearCache()` |
| Edge | `cacheTtlMs` (60000 ms); with a KV store, `kvTtlSeconds` on Cloudflare (`cacheTtlMs` in seconds, at least 60) or `kvTtlMs` on Deno (`cacheTtlMs`) | `clearCache()` (this instance's memory only) |
| OpenFeature provider (JavaScript, Python) | the provider's `cacheTtlMs` (300000 ms) / `cache_ttl` (300), passed to the SDK | `provider.client.clearCache()` / `provider.client.clear_cache()` |

**A React or React Native component already on screen does not ask again.** It keeps the answer it
rendered until it mounts again (a screen opened anew, a reloaded page or a restarted app), so a
screen a navigator keeps mounted does not ask again until then; the SDKs neither poll nor stream.
Nothing reaches a screen that is already open until it mounts the component again.

A server-rendered React page that uses a [bootstrap](../sdk/react.md#start-from-the-servers-answers-bootstrap) shows the answer the server had when it rendered the page, then the answer its own request gets; if that request fails, it keeps the rendered answer.

## Local evaluation (JavaScript and Python, beta)

The SDK refreshes the ruleset every 30 seconds, give or take 10% (`refreshIntervalMs` /
`refresh_interval_seconds`, at least 5 seconds), so a flag it answers locally serves the change
within 33 seconds. A flag it sends to the server (see
[what the server still evaluates](../sdk/local-evaluation.md#what-is-evaluated-locally)) follows
the cache lifetime above.

A flag with a [split](multi-way.md) or a rule's own value is one the SDK sends to the server, in
every release. Turning it off (the switch, or a safety rollback to 0%) makes it a flag the SDK
answers locally, so it reaches every release at the next refresh. Any other change to it (its
weights, the rollout percentage, a safety rollback to 1–99%, its rules) reaches a user the SDK has
already cached once that answer expires, in every release.

A flag that requires other flags ([prerequisites](../api/endpoints.md#flag-prerequisites-beta))
is also one the SDK sends to the server while it is on. Turning off a flag it requires reaches it
once its cached answer expires (5 minutes by default), not at the next refresh: turn the flag that
requires it off too if it must stop sooner.

## Through a flag relay (beta)

A [flag relay](../self-hosting/flag-relay.md) asks the server for the ruleset every 30 seconds,
give or take 10% (`RELAY_REFRESH_INTERVAL_SECONDS`, at least 5 seconds), so a flag it answers
itself serves the change within 33 seconds. An SDK in server mode behind it keeps that answer for
its cache lifetime: within 5 minutes 33 seconds with the defaults. A local-evaluation SDK pointed
at a relay fetches the server's ruleset through it, so its own 33 seconds hold.

## While a client cannot reach the API

| Client | What it serves |
|---|---|
| React Native, iOS | The last answer it stored for that user and flag, with no time limit, also after the app restarts (`offlineFallback` / `enableOfflineFallback`, on by default). A flag turned off while a device is offline stays on there until the device reaches the API once. Turn the fallback off if serving off is safer than serving a stale on. |
| Android, Flutter | The same, from the offline store: in memory by default, so until the app's process ends; across restarts with a persistent store (a `SharedPreferences` adapter on Android, `SharedPreferencesOfflineStore` on Flutter). |
| A React page rendered with a bootstrap | The answer it was rendered with, until it is reloaded, or for the life of a shared cache entry that serves it. |
| Every other SDK | The cached answer until its lifetime ends; then the call fails, and the SDK answers as for any failure (see its page). |
| Local evaluation | The last ruleset it loaded, with no time limit unless you set `maxStaleMs` / `max_stale_seconds`. A failed refresh is tried again later each time, up to 5 minutes apart, so once the API answers again a change can take up to 5 minutes more. A 401, 403 or 404 drops the ruleset at once: every flag then goes to the server, and the ruleset is asked for again every 10 minutes. |
| A flag relay | Its answers from the last ruleset it got, with no time limit unless you set `RELAY_MAX_STALE_SECONDS`, also after a restart when it keeps `RELAY_DATA_DIR`. A failed poll is tried again later each time, up to 5 minutes apart, so once the API answers again a change can take up to 5 minutes more. A 401, 403 or 404 drops the ruleset at once: every flag check then goes to the server, and the relay asks again every 10 minutes. |

With `@controlvar/js-sdk` 0.2.0 or `controlvar` 0.2.0 and earlier, set `cacheTtlMs` /
`cache_ttl_seconds` (5 minutes by default) lower if these limits must hold: once those versions
stop evaluating a flag locally (`maxStaleMs` / `max_stale_seconds` passed, the ruleset dropped,
`close()`), a user they answered locally keeps that answer from their cache for up to that lifetime.

## Making it faster

| Your app | Set | A change arrives within |
|---|---|---|
| Local evaluation (JavaScript, Python) | `refreshIntervalMs: 5000` / `refresh_interval_seconds=5` | 5.5 seconds, for a flag the SDK answers locally |
| Server mode, behind a flag relay | `RELAY_REFRESH_INTERVAL_SECONDS=5` and a 5-second cache lifetime | 10.5 seconds, for a flag the relay answers itself |
| Server mode, straight to the server | a shorter cache lifetime | that lifetime |
| Edge with a KV store | a shorter `cacheTtlMs` | `cacheTtlMs` plus the KV entry's lifetime, at least 60 seconds on Cloudflare, plus the store's propagation time |

These hold while the server can be reached, the next time your code asks for the flag; add the time
the requests take. A React Native app that restarts can take one cache lifetime more. You can also
clear the cache from your code when you know a flag changed.

A shorter cache lifetime has costs:

- **More requests.** Each user and flag asks again once per lifetime, and each SDK path, such as one
  flag's evaluate route, takes 6,000 requests a minute per IP address by default
  (`SDK_RATE_LIMIT_PER_MINUTE`): with a 5-second lifetime, about 500 users who ask constantly. Past
  that the server answers `429`: React Native, iOS, Android and Flutter serve the last answer they
  stored, and the other SDKs answer as for any failure.
- **A less sensitive automatic rollback.** In server mode the same errors are divided by more
  evaluations, so `error_rate` reads lower: up to 60 times lower with 5 seconds in place of 5
  minutes. Set the threshold on `error_count` instead, which does not change with how often the flag
  is evaluated (see [What the error rate divides by](safety.md#what-the-error-rate-divides-by)).
- **Conversions and exposures.** The lifetime covers experiment assignments too. Each time one
  expires and your code asks again, the server records another exposure. Except in the JavaScript,
  Python and React SDKs, an event tracked without a key after the user's entries expire is not sent:
  pass the experiment key.

## Safety rollbacks

A safety rollback changes the flag on the server like any other change, and reaches clients on the
same timetable. A rollback to 0% turns the flag off, and everyone gets the off value. A rollback to
1–100% lowers only the global rollout percentage: a user it takes away gets the off value, and a
user the flag stays on for keeps the value they had, a [split](multi-way.md)'s included. The safety monitor looks for a breach every 5 minutes by default
(`SAFETY_CHECK_INTERVAL_MINUTES`), so from a breach to every client serving the rolled-back answer
can take that long plus the client's time above.
