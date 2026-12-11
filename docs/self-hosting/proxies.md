# Users' addresses behind a proxy

The API counts its rate limits per user address and writes that address on its
access lines. Behind a proxy, every connection the API receives comes from the
proxy, so the API reads the user's address from the `X-Forwarded-For` header the
proxy adds. It believes that header only from the proxies below.

## The setting

- The API always believes 127.0.0.1, ::1 and the networks its container is
  directly attached to. In Docker Compose that covers the dashboard container and
  a TLS proxy on the same host that connects to 127.0.0.1.
- `FORWARDED_ALLOW_IPS` adds proxies to that: IP addresses and networks,
  separated by commas, `10.0.0.5,10.0.0.0/16`. Write a network with its host bits
  zero, `10.0.0.0/16`, not `10.0.0.5/16`. Host names are not accepted. Unset or
  empty adds none.
- Set it in the container's environment. The entrypoint reads it there, not from
  `.env.prod`. Do not pass `--forwarded-allow-ips` in the container's command: the
  entrypoint adds its own after it, and that one wins.
- The API logs what it believes when it starts, for example:
  `[entrypoint] trusted proxies: 127.0.0.1 ::1; this container's networks: 172.19.0.0/16; FORWARDED_ALLOW_IPS: (none)`.
  When it cannot read its networks from `/proc`, the line begins
  `[entrypoint] WARNING`, and it believes 127.0.0.1, ::1 and the setting's entries
  only.
- An entry that is not an address or a network stops the container at start-up,
  with a line that names the entry's position, for example:
  `FORWARDED_ALLOW_IPS entry 2 ('10.0.0.5/16') is an address with a mask, which matches no proxy. Write the network, 10.0.0.0/16, or the address alone, 10.0.0.5.`
- `*` is refused in every environment. `0.0.0.0/0` and `::/0` believe the header
  from every connection, not only your proxy's, and staging and production refuse
  them.

## By install

| Install | What to set |
|---|---|
| Docker Compose (`deploy/compose`) | Nothing for a TLS proxy on the same host that connects to 127.0.0.1. For one on another machine, its address in `.env`; for one in a container on a Docker network of its own, that network's subnet: see [Users' addresses](https://github.com/Controlvar/controlvar/blob/main/deploy/compose/README.md#users-addresses) in the Compose README. |
| Helm | `api.forwardedAllowIps`, by default the private ranges; you can narrow it to your ingress controller's pod network: see [Kubernetes (Helm)](kubernetes.md#users-addresses). |
| AWS (CDK) | Run `cdk deploy` for the Fargate stack before you deploy the image; the stack sets the VPC's range, `10.0.0.0/16` ([AWS CDK Deployment](cdk.md#users-addresses)). |
| The image behind another proxy | `FORWARDED_ALLOW_IPS`: the proxy's addresses or network, unless it is on a network the container is attached to. |

## Checking it

Each API request writes an access line whose `event` begins with the address the
API resolved. Count them for API requests, which leaves out the health checks.
For the image on its own, with the container's name in `API_CONTAINER`:

```{.bash skip reason="server: reads the logs of a running API container"}
docker logs "$API_CONTAINER" 2>&1 | grep '"uvicorn.access"' | grep ' /api/' \
  | sed -E 's/.*"event": "([^ ]*):[0-9]+ - .*/\1/' | sort | uniq -c | sort -rn | head
```

On Kubernetes, for the guide's release:

```{.bash skip reason="server: reads the logs of a running API pod"}
kubectl logs -n experimently deploy/experimently-api -c api | grep '"uvicorn.access"' \
  | grep ' /api/' | sed -E 's/.*"event": "([^ ]*):[0-9]+ - .*/\1/' | sort | uniq -c | sort -rn | head
```

The Compose README and [AWS CDK Deployment](cdk.md#users-addresses) give the same
count for their installs.

Each line is an address and the number of API requests from it. Your users'
addresses mean it works. If every request comes from one address that is a
proxy's, the setting does not cover that proxy, or the proxy in front of it sends
no `X-Forwarded-For`.

## Signs that it is wrong

- Signing in fails with "Too many attempts" for people who tried once.
- The dashboard, or an SDK, is answered `429 Too Many Requests` in ordinary use.
- Every access line shows the same address.

## Behind a CDN

A CDN in front of the API connects to it from the CDN's own addresses and adds each
visitor's address to `X-Forwarded-For`. Add the address ranges your CDN connects from
to the setting for your install above, so that the API resolves each visitor's own
address. Without them, every visitor resolves to an address of the CDN, and visitors
share one rate-limit count.

### Visitors' country

The API can record each visitor's country on the exposures of visual experiments, as
`web_country`, from a header the CDN adds: `CloudFront-Viewer-Country` from Amazon
CloudFront, or `CF-IPCountry` from Cloudflare. It is off unless both settings below are
set.

- `VISITOR_COUNTRY_HEADER` names that header, `CloudFront-Viewer-Country` or
  `CF-IPCountry`, in any mix of capitals; any other value stops the API at start-up,
  with a line that names the setting.
- `VISITOR_COUNTRY_SECRET` is a random value of at least 32 characters, each a letter, a
  digit or ASCII punctuation, with no spaces: `openssl rand -hex 32` makes one. Staging
  and production also refuse a placeholder.
- Setting only one of the two stops the API at start-up.
- Have the CDN add the header `X-Controlvar-CDN-Secret`, holding that value, to every
  request it sends to the API, and pass its country header on.
- Use HTTPS between the CDN and the API: the value is in every request.
- With the Helm chart, set both in `api.extraEnv`, or the secret from a Kubernetes Secret
  through `api.extraEnvFrom`. Docker Compose (`deploy/compose`) and the AWS (CDK) stacks
  do not pass these settings to the API.

On `POST /api/v1/tracking/visual`, the call a page's visual script makes, the API then
records the country only when the request carries `X-Controlvar-CDN-Secret` once,
holding that value, and the country header once, holding two capital letters other than
`XX`. Any other request is answered as before, without a country. A `web_country` the
page itself sends is dropped, as before. The API looks up no address: the country is
the one the CDN sent. An experiment's audience can then use `web_country`, and
`GET /api/v1/results/{experiment_id}?breakdown=web_country` breaks its results down by
it.

When it is on, the API logs one line at start-up naming the header; when it is off, it
logs nothing about it. It also logs, once per process, the first visual request that
comes without the CDN's value, and the first that carries the value but no country
header.

The `X-Controlvar-CDN-Secret` header shows that a request came through your CDN, not
that the CDN wrote the country header. Before you rely on the country, check it once
with a test experiment: send one visual request through your CDN, as the page's script
does, with your own country header holding `ZZ` (`CF-IPCountry: ZZ`, or
`CloudFront-Viewer-Country: ZZ`), then read the experiment's results with
`breakdown=web_country`. `ZZ` there means your CDN passes on the header a visitor sends:
unset both settings.

If no country is recorded, check that the CDN passes the header on: CloudFront sends
`CloudFront-Viewer-Country` to the API only when the distribution's origin request
policy includes it, and Cloudflare adds `CF-IPCountry` only while its IP geolocation is
on. On 2026-12-01, this had been tested only with requests carrying the headers a CDN
adds, never behind a real CloudFront or Cloudflare distribution.

## Idle connections

`UVICORN_TIMEOUT_KEEP_ALIVE` is how many seconds the API keeps an idle connection
open after a response; the entrypoint passes it to uvicorn as
`--timeout-keep-alive`. Unset or empty, it is 65, longer than the 60 seconds the
AWS load balancer keeps an idle connection open. Behind another proxy, set it
above that proxy's idle timeout: AWS lists a target keep-alive shorter than the
load balancer's idle timeout as a cause of 502 errors. A value that is not a
whole number from 61 to 99999, in at most five digits 0-9, stops the container
at start-up with a line that names it, even when the command passes its own
`--timeout-keep-alive`. With the Helm chart, set it in `api.extraEnv`.
