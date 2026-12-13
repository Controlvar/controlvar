#!/usr/bin/env python3
"""Check the production compose file the way compose itself reads it.

``backend/tests/unit/infrastructure/test_production_compose.py`` reads
``deploy/compose/compose.yml`` as YAML. This runs ``docker compose config``,
so the checks see real interpolation -- which is where a secret with a ``:-``
default, or a YAML error that compose reports with the same exit status as a
missing secret, would actually show.

Given a complete ``.env`` (``--env-file``), it asserts:

1. the resolved project builds nothing and runs exactly the published api and
   web images at ``--version`` plus the pinned postgres and redis;
2. only ``web`` publishes a port;
3. for each required setting, a copy of the ``.env`` with it removed, and one
   with it set empty, is refused -- and the refusal NAMES that setting (the
   exit status alone is not evidence: a YAML error also exits 15);
4. an empty ``.env`` is refused naming a required setting;
5. each optional feature key (``FEATURE_KEYS``: #1253, #256) reaches the api
   service empty from a copy of the ``.env`` that does not set it, and with
   its value from a copy that does. The shell's variables are not passed to
   compose, so the value can only have come from the file.
6. so does each optional setting in ``PASSED_SETTINGS``: FORWARDED_ALLOW_IPS,
   the proxies the API believes besides its own network, the Cognito user
   pool, app client and Hosted UI domain (#708), and the roles that must use
   two-step sign-in, LOCAL_AUTH_2FA_REQUIRED_ROLES (#1812), whose empty value
   the API reads as no role.
7. with the ``relay`` profile (``COMPOSE_PROFILES=relay`` in a copy of the
   ``.env``, as a reader turns it on), the flag relay joins: five images, the
   relay's ``ghcr.io/controlvar/controlvar-relay`` at ``--version`` among
   them, nothing built, ``relay`` and ``web`` the only services publishing a
   port, the relay's on ``127.0.0.1:8081`` while ``RELAY_BIND`` and
   ``RELAY_PORT`` are unset, the API at ``http://api:8000``, and each setting
   in ``RELAY_SETTINGS`` empty unless the ``.env`` sets it. Checks 1-2 read a
   copy of the ``.env`` without ``COMPOSE_PROFILES``: the default profile.

No value from the ``.env`` or the resolved file is printed: an operator's
``.env`` holds real keys, and the resolved file holds them in clear.

Usage::

    python scripts/check_compose_config.py --env-file deploy/compose/.env
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "compose" / "compose.yml"

REQUIRED = (
    "SECRET_KEY",
    "FIRST_SUPERUSER",
    "FIRST_SUPERUSER_PASSWORD",
    "POSTGRES_PASSWORD",
    "PUBLIC_BASE_URL",
)

#: Optional: each turns a feature on when it is set, and compose.yml passes it
#: to the api as ``${NAME:-}``. ``backend/tests/unit/infrastructure/
#: test_compose_feature_keys.py`` holds this list to the one the tests derive.
FEATURE_KEYS = (
    "WAREHOUSE_CREDENTIALS_KEYS",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
)

#: Optional settings that are not feature keys, passed to the api the same
#: way, ``${NAME:-}``: empty unless ``.env`` sets them.
PASSED_SETTINGS = (
    "FORWARDED_ALLOW_IPS",
    "COGNITO_USER_POOL_ID",
    "COGNITO_CLIENT_ID",
    "COGNITO_DOMAIN",
    "LOCAL_AUTH_2FA_REQUIRED_ROLES",
    "EVENT_AND_ASSIGNMENT_RETENTION_DAYS",
)

#: The flag relay's profile, and what the relay service must resolve to.
RELAY_PROFILE = "relay"
RELAY_REPO = "ghcr.io/controlvar/controlvar-relay"
RELAY_API_URL = "http://api:8000"
#: Its settings from ``.env``, each passed ``${NAME:-}``: empty unless set.
RELAY_SETTINGS = (
    "CONTROLVAR_SERVER_KEY",
    "RELAY_SERVER_HOST",
    "RELAY_MAX_STALE_SECONDS",
)
#: Where the relay listens on the host while ``.env`` leaves them unset.
RELAY_BIND_SETTINGS = ("RELAY_BIND", "RELAY_PORT")
RELAY_DEFAULT_BIND = ("127.0.0.1", "8081", 8081)


def expected_images(profile: str, version: str, relay: bool) -> dict:
    """The image of each service compose resolves, with or without the relay."""
    images = {
        "postgres": "postgres:16-alpine",
        "redis": "redis:7-alpine",
        "api": f"ghcr.io/controlvar/controlvar:{profile}-{version}",
        "web": f"ghcr.io/controlvar/controlvar-web:{profile}-{version}",
    }
    if relay:
        images[RELAY_PROFILE] = f"{RELAY_REPO}:{version}"
    return images


def project_failures(services: dict, images: dict) -> list[str]:
    """Checks 1-2 (and 7's share of them) on resolved *services*: exactly
    *images*, nothing built, and only the services that should publish a
    port. Names and images only: nothing from an environment is printed."""
    failures = []
    found = {name: svc.get("image") for name, svc in services.items()}
    if found != images:
        failures.append(f"images are {found}, expected {images}")
    for name, svc in services.items():
        if "build" in svc:
            failures.append(f"service {name} has build: {svc['build']}")
    published = sorted(name for name, svc in services.items() if svc.get("ports"))
    expected = sorted(n for n in ("web", RELAY_PROFILE) if n in images)
    if published != expected:
        failures.append(f"services publishing ports: {published}, expected {expected}")
    return failures


def relay_failures(services: dict, given: dict) -> list[str]:
    """Check 7 on the relay service of a resolved project: its port while
    ``.env`` leaves RELAY_BIND and RELAY_PORT unset, its API URL, and each
    of ``RELAY_SETTINGS`` empty unless *given* sets it (``feature_key_failures``'
    rule). Names only, never a value."""
    relay = services.get(RELAY_PROFILE)
    if relay is None:
        return [f"the {RELAY_PROFILE} profile resolves no {RELAY_PROFILE} service"]
    failures = []
    ports = relay.get("ports") or []
    bound = [
        (str(p.get("host_ip")), str(p.get("published")), p.get("target"))
        for p in ports
        if isinstance(p, dict)
    ]
    if bound != [RELAY_DEFAULT_BIND]:
        failures.append(
            f"the relay publishes {bound}, expected [{RELAY_DEFAULT_BIND}] by default"
        )
    env = relay.get("environment") or {}
    if env.get("CONTROLVAR_API_URL") != RELAY_API_URL:
        failures.append(f"the relay's CONTROLVAR_API_URL is not {RELAY_API_URL}")
    failures.extend(
        problem.replace("the api service", "the relay service")
        for problem in feature_key_failures(env, given, RELAY_SETTINGS)
    )
    return failures


def feature_key_failures(
    api_env: dict, given: dict, names: tuple = FEATURE_KEYS
) -> list[str]:
    """What is wrong with the feature keys (or *names*) on the resolved api
    service.

    *given* maps each key the ``.env`` sets to its value; a key it does not
    set must arrive as the empty string. No value is ever printed: an
    operator's ``.env`` holds real keys.
    """
    failures = []
    for name in names:
        if name not in api_env:
            failures.append(f"{name} is not passed to the api service")
        elif name in given and api_env[name] != given[name]:
            failures.append(f"{name} on the api service is not the value .env sets")
        elif name not in given and api_env[name] != "":
            failures.append(
                f"{name} on the api service is not empty, and .env does not set it"
            )
    return failures


def compose_config(env_file: Path, *args: str) -> subprocess.CompletedProcess:
    """``docker compose config`` with ONLY *env_file* -- no shell variables.

    A variable exported in the calling shell would satisfy ``${VAR:?}`` and
    turn every refusal check below into a false pass, so the environment is
    reduced to what docker itself needs.
    """
    keep = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "--env-file", str(env_file)]
        + ["config", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def read_env(path: Path) -> list[tuple[str, str]]:
    pairs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            pairs.append((name.strip(), value))
    return pairs


def write_env(path: Path, pairs: list[tuple[str, str]]) -> None:
    path.write_text("".join(f"{k}={v}\n" for k, v in pairs), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument(
        "--version",
        default=(ROOT / "VERSION").read_text(encoding="utf-8").strip(),
        help="the version the image lines must carry (default: VERSION)",
    )
    args = parser.parse_args()
    failures: list[str] = []

    pairs = read_env(args.env_file)
    settings = dict(pairs)
    missing = [name for name in REQUIRED if not settings.get(name)]
    if missing:
        print(
            f"error: --env-file lacks {missing}; it must be complete", file=sys.stderr
        )
        return 2
    profile = settings.get("EXPERIMENTLY_PROFILE") or "core"

    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.env"

        # 1-2. The resolved project, in the default profile: a copy of the
        # .env without COMPOSE_PROFILES, which compose reads from the file.
        write_env(probe, [(k, v) for k, v in pairs if k != "COMPOSE_PROFILES"])
        result = compose_config(probe, "--format", "json")
        if result.returncode != 0:
            print(
                f"error: docker compose config failed:\n{result.stderr}",
                file=sys.stderr,
            )
            return 1
        services = json.loads(result.stdout)["services"]
        failures.extend(
            project_failures(
                services, expected_images(profile, args.version, relay=False)
            )
        )
        images = {name: svc.get("image") for name, svc in services.items()}
        print(f"resolved images: {sorted(images.values())}")

        # 7. The relay profile, as a reader turns it on: COMPOSE_PROFILES in
        # the .env, with RELAY_BIND and RELAY_PORT left out (the default port),
        # without and then with each relay setting.
        relay_base = [
            (k, v)
            for k, v in pairs
            if k not in ("COMPOSE_PROFILES", *RELAY_BIND_SETTINGS, *RELAY_SETTINGS)
        ] + [("COMPOSE_PROFILES", RELAY_PROFILE)]
        relay_markers = {
            name: f"set-in-the-env-file-{n}" for n, name in enumerate(RELAY_SETTINGS, 1)
        }
        for description, probe_pairs, given in (
            ("relay profile, relay settings not in .env", relay_base, {}),
            (
                "relay profile, relay settings in .env",
                relay_base + list(relay_markers.items()),
                relay_markers,
            ),
        ):
            write_env(probe, probe_pairs)
            resolved = compose_config(probe, "--format", "json")
            if resolved.returncode != 0:
                failures.append(
                    f"{description}: docker compose config failed: "
                    f"{resolved.stderr.strip()}"
                )
                continue
            relay_services = json.loads(resolved.stdout)["services"]
            problems = project_failures(
                relay_services, expected_images(profile, args.version, relay=True)
            ) + relay_failures(relay_services, given)
            failures.extend(f"{description}: {problem}" for problem in problems)
            if not problems:
                relay_images = sorted(s.get("image") for s in relay_services.values())
                print(
                    f"ok  {description}: {len(relay_images)} images "
                    f"{relay_images}; the relay on "
                    f"{RELAY_DEFAULT_BIND[0]}:{RELAY_DEFAULT_BIND[1]}"
                )

        # 3-4. The refusals, each naming its setting.
        cases = []
        for name in REQUIRED:
            cases.append(
                (f"{name} unset", [(k, v) for k, v in pairs if k != name], name)
            )
            cases.append(
                (f"{name} empty", [(k, "" if k == name else v) for k, v in pairs], name)
            )
        cases.append(("an empty .env", [], None))
        for description, probe_pairs, name in cases:
            write_env(probe, probe_pairs)
            refused = compose_config(probe)
            named = [
                n
                for n in REQUIRED
                if f"required variable {n} is missing" in refused.stderr
            ]
            if refused.returncode == 0:
                failures.append(f"{description}: compose config succeeded")
            elif (name and named != [name]) or (not name and not named):
                failures.append(
                    f"{description}: refused, but not naming "
                    f"{name or 'a required setting'}: {refused.stderr.strip()}"
                )
            else:
                print(f"ok  {description}: refused naming {named[0]}")

        # 5-6. The feature keys and the passed settings: empty when the .env
        # leaves them out, and its value when it sets them.
        for label, names in (
            ("feature keys", FEATURE_KEYS),
            ("passed settings", PASSED_SETTINGS),
        ):
            base = [(k, v) for k, v in pairs if k not in names]
            markers = {
                name: f"set-in-the-env-file-{n}" for n, name in enumerate(names, 1)
            }
            for description, probe_pairs, given in (
                (f"{label} not in .env", base, {}),
                (f"{label} in .env", base + list(markers.items()), markers),
            ):
                write_env(probe, probe_pairs)
                resolved = compose_config(probe, "--format", "json")
                if resolved.returncode != 0:
                    failures.append(
                        f"{description}: docker compose config failed: "
                        f"{resolved.stderr.strip()}"
                    )
                    continue
                api = json.loads(resolved.stdout)["services"]["api"]
                problems = feature_key_failures(
                    api.get("environment") or {}, given, names
                )
                failures.extend(f"{description}: {problem}" for problem in problems)
                if not problems:
                    arrived = "with the value .env sets" if given else "empty"
                    print(f"ok  {description}: each reaches the api {arrived}")

    for failure in failures:
        print(f"error: {failure}", file=sys.stderr)
    if failures:
        return 1
    print("production compose config: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
