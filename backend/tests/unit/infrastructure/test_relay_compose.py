"""The flag relay in the production compose file, and the job that runs it.

``deploy/compose/compose.yml`` carries a ``relay`` service under the ``relay``
profile: a default install neither starts nor pulls it, so a release whose
relay image is not published yet still installs. Turned on, it must run as
the image's own user on a named volume at the image's data directory, start
while the API is down (no ``depends_on``, no required setting), publish on
loopback only, and report ready only while it holds a ruleset.

The image name is spelled the way ``.github/workflows/release.yml`` derives
it (``relay_image=${image}-relay``), so a rename is one decision.

``.github/workflows/compose-production.yml`` turns the profile on with the
README's own ``.env`` lines and checks the relay against a running stack:
these tests pin what that job does, read from its parsed steps with comment
lines removed, since only CI runs Docker. ``scripts/check_compose_config.py``'s
relay checks are run here on resolved projects written out by hand; the job
runs them on ``docker compose config``.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List
from urllib.parse import urlparse

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPOSE_DIR = REPO_ROOT / "deploy" / "compose"
COMPOSE = COMPOSE_DIR / "compose.yml"
ENV_EXAMPLE = COMPOSE_DIR / ".env.example"
GENERATOR = COMPOSE_DIR / "generate-env.sh"
README = COMPOSE_DIR / "README.md"
DOCKERFILE = REPO_ROOT / "relay" / "Dockerfile"
RELAY_SETTINGS_PY = REPO_ROOT / "relay" / "controlvar_relay" / "settings.py"
CONFIG_CHECK = REPO_ROOT / "scripts" / "check_compose_config.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "compose-production.yml"
RELEASE = WORKFLOWS / "release.yml"

DEFAULT_SERVICES = {"postgres", "redis", "api", "web"}
LEG = "Flag relay under its profile, with the server stopped"
REMAINS = "Nothing of the project remains"
#: The variables that hold a secret in the leg: each is masked on the line
#: after the one that makes it, and is used only in these forms.
SECRET_USES = {
    "token": ['printf \'Authorization: Bearer %s\\n\' "$token" > "$work/auth.h"'],
    "server_key": [
        'printf \'%s=%s\\n\' CONTROLVAR_SERVER_KEY "$server_key" >> "$ENV_FILE"'
    ],
    "client_key": ['printf \'X-API-Key: %s\\n\' "$client_key" > "$work/client.h"'],
}
#: An `.env` line the leg appends: `printf '%s=%s\n' NAME "value" >> "$ENV_FILE"`.
APPEND = re.compile(
    r"""^printf '%s=%s\\n' ([A-Z_][A-Z0-9_]*) "([^"]*)" >> "\$ENV_FILE"$"""
)


@pytest.fixture(scope="module")
def services() -> Dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


@pytest.fixture(scope="module")
def relay(services) -> Dict[str, Any]:
    assert "relay" in services, "compose.yml has no relay service"
    return services["relay"]


def _strings(value: Any) -> Iterator[str]:
    """Every string in a parsed YAML value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _repository(image: str) -> str:
    """The repository of an image line's value: ghcr.io names no port."""
    return image.split(":", 1)[0]


def _dockerfile_instructions(name: str) -> List[str]:
    """Each instruction *name* of relay/Dockerfile's last stage (the image
    that runs), continuation lines joined."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    lines = text.split("\nFROM ")[-1].splitlines()
    found = []
    for index, line in enumerate(lines):
        if line.startswith(name + " "):
            joined = line
            while joined.endswith("\\"):
                index += 1
                joined = joined[:-1] + " " + lines[index].strip()
            found.append(joined)
    assert found, f"relay/Dockerfile's last stage has no {name} instruction"
    return found


def _dockerfile_env() -> Dict[str, str]:
    """The image's environment: every ENV of the stage that runs."""
    env: Dict[str, str] = {}
    for instruction in _dockerfile_instructions("ENV"):
        env.update(re.findall(r"([A-Z_][A-Z0-9_]*)=(\S+)", instruction))
    return env


# -- the name ------------------------------------------------------------------


class TestName:
    """One name, derived the way the release derives it."""

    def test_the_relays_repository_is_the_apis_plus_relay(self, services, relay):
        api = _repository(services["api"]["image"])
        assert _repository(services["web"]["image"]) == f"{api}-web"
        assert _repository(relay["image"]) == f"{api}-relay"

    @pytest.mark.skipif(not RELEASE.is_file(), reason="this tree has no workflows")
    def test_the_release_derives_the_same_suffixes(self):
        text = RELEASE.read_text(encoding="utf-8")
        assert 'echo "web_image=${image}-web"' in text
        assert 'echo "relay_image=${image}-relay"' in text

    def test_the_line_carries_this_version_and_the_marker(self):
        version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        lines = [
            line.strip()
            for line in COMPOSE.read_text(encoding="utf-8").splitlines()
            if "ghcr.io/controlvar/controlvar-relay" in line
            and not line.lstrip().startswith("#")
        ]
        assert lines == [
            f"image: ghcr.io/controlvar/controlvar-relay:{version} "
            "# x-release-please-version"
        ]

    def test_the_readme_spells_it_as_compose_does(self, relay):
        assert _repository(relay["image"]) in README.read_text(encoding="utf-8")


# -- the profile ---------------------------------------------------------------


class TestProfile:
    def test_the_default_profile_is_the_four_services(self, services):
        default = {name for name, svc in services.items() if not svc.get("profiles")}
        assert default == DEFAULT_SERVICES

    def test_the_relay_is_in_the_relay_profile_only(self, services, relay):
        assert relay.get("profiles") == ["relay"]
        profiled = sorted(name for name, svc in services.items() if svc.get("profiles"))
        assert profiled == ["relay"], profiled


# -- the service ---------------------------------------------------------------


class TestService:
    def test_no_setting_is_required(self, relay):
        """A `${NAME:?}` or `${NAME?}` here is interpolated in every install,
        the relay's profile on or off, and would refuse a default `up`."""
        required = [
            s for s in _strings(relay) if re.search(r"\$\{[A-Z_][A-Z0-9_]*:?\?", s)
        ]
        assert not required, required

    def test_no_user_and_nothing_it_waits_for(self, relay):
        assert "user" not in relay, "the image's own user owns the data directory"
        assert "depends_on" not in relay, "the relay must start while the API is down"

    def test_the_environment(self, relay):
        assert relay["environment"] == {
            "CONTROLVAR_API_URL": "http://api:8000",
            "CONTROLVAR_SERVER_KEY": "${CONTROLVAR_SERVER_KEY:-}",
            "RELAY_SERVER_HOST": "${RELAY_SERVER_HOST:-}",
            "RELAY_MAX_STALE_SECONDS": "${RELAY_MAX_STALE_SECONDS:-}",
        }

    def test_the_host_setting_is_the_relays_own(self):
        text = RELAY_SETTINGS_PY.read_text(encoding="utf-8")
        assert re.search(r'^HOST_SETTING = "RELAY_SERVER_HOST"$', text, re.M)

    def test_the_volume_is_named_and_at_the_images_data_directory(self, relay):
        data_dir = _dockerfile_env()["RELAY_DATA_DIR"]
        assert data_dir == "/var/lib/controlvar-relay"
        assert relay["volumes"] == [f"relay_data:{data_dir}"]
        compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        assert compose["volumes"]["relay_data"] is None, "a plain named volume"

    def test_the_image_user_owns_the_data_directory(self):
        """The data directory the volume is first filled from is 0700 and the
        user's the image runs as, the one the relay accepts."""
        data_dir = _dockerfile_env()["RELAY_DATA_DIR"]
        text = DOCKERFILE.read_text(encoding="utf-8")
        assert f"install -d -o 10001 -g 10001 -m 0700 {data_dir}" in text
        assert re.search(r"^USER 10001:10001$", text, re.M)

    def test_the_port_defaults_to_loopback(self, relay):
        listen = _dockerfile_env()["RELAY_LISTEN"]
        assert listen == "0.0.0.0:8081"
        port = listen.rsplit(":", 1)[1]
        assert relay["ports"] == [
            f"${{RELAY_BIND:-127.0.0.1}}:${{RELAY_PORT:-{port}}}:{port}"
        ]

    @pytest.mark.skipif(not RELEASE.is_file(), reason="this tree has no workflows")
    def test_it_asks_for_the_one_built_platform(self, relay):
        env = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["env"]
        built = [p.strip() for p in str(env["RELAY_PLATFORMS"]).split(",") if p.strip()]
        assert len(built) == 1, (
            "the relay image is built for more than one platform: remove its "
            "`platform:` from compose.yml"
        )
        assert relay.get("platform") == built[0]

    def test_it_restarts_unless_stopped(self, relay):
        assert relay.get("restart") == "unless-stopped"

    def test_every_setting_is_in_the_example(self, relay):
        example = ENV_EXAMPLE.read_text(encoding="utf-8")
        names = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", "\n".join(_strings(relay))))
        names.add("COMPOSE_PROFILES")
        missing = sorted(
            n for n in names if not re.search(rf"^#\s*{n}=", example, re.M)
        )
        assert not missing, missing
        assert re.search(r"^#\s*COMPOSE_PROFILES=relay$", example, re.M)


@pytest.fixture(scope="module")
def image_check() -> Dict[str, Any]:
    """relay/Dockerfile's HEALTHCHECK: its flags and its command."""
    (line,) = _dockerfile_instructions("HEALTHCHECK")
    flags = dict(re.findall(r"--([a-z-]+)=(\S+)", line.split(" CMD ", 1)[0]))
    command = json.loads(line.split(" CMD ", 1)[1])
    return {"flags": flags, "command": command}


class TestHealthcheck:
    """The image's own check, on ready instead of live (and nothing else)."""

    def test_it_is_the_images_command_reading_ready(self, relay, image_check):
        (live,) = [part for part in image_check["command"] if "/health/live" in part]
        assert live.count("/health/live") == 1
        expected = [
            part.replace("/health/live", "/health/ready")
            for part in image_check["command"]
        ]
        assert relay["healthcheck"]["test"] == ["CMD", *expected]

    def test_its_timings_are_the_images(self, relay, image_check):
        flags = image_check["flags"]
        check = relay["healthcheck"]
        assert set(check) == {"test", "interval", "timeout", "start_period", "retries"}
        assert check["interval"] == flags["interval"]
        assert check["timeout"] == flags["timeout"]
        assert check["start_period"] == flags["start-period"]
        assert str(check["retries"]) == flags["retries"]

    def test_it_carries_no_key(self, relay):
        text = " ".join(relay["healthcheck"]["test"])
        for needle in ("KEY", "X-API-Key", "Authorization", "Bearer"):
            assert needle not in text, needle


# -- scripts/check_compose_config.py, on resolved projects written here ----------


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("check_compose_config", CONFIG_CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _resolved(check, relay: bool, **changes: Any) -> Dict[str, Any]:
    """A project as `docker compose config --format json` resolves it."""
    images = check.expected_images("core", "1.2.3", relay=relay)
    services: Dict[str, Any] = {
        name: {"image": image} for name, image in images.items()
    }
    services["web"]["ports"] = [
        {"mode": "ingress", "host_ip": "127.0.0.1", "target": 8080, "published": "8080"}
    ]
    if relay:
        services["relay"].update(
            ports=[
                {
                    "mode": "ingress",
                    "host_ip": "127.0.0.1",
                    "target": 8081,
                    "published": "8081",
                    "protocol": "tcp",
                }
            ],
            environment={
                "CONTROLVAR_API_URL": "http://api:8000",
                "CONTROLVAR_SERVER_KEY": "",
                "RELAY_SERVER_HOST": "",
                "RELAY_MAX_STALE_SECONDS": "",
            },
        )
    for path, value in changes.items():
        service, _, key = path.partition("__")
        services[service][key] = value
    return services


class TestConfigCheck:
    def test_the_relay_settings_are_the_services(self, check, relay):
        passed = {
            name
            for name, value in relay["environment"].items()
            if value == f"${{{name}:-}}"
        }
        assert set(check.RELAY_SETTINGS) == passed
        assert check.RELAY_API_URL == relay["environment"]["CONTROLVAR_API_URL"]

    def test_the_default_profile_passes_with_four_images(self, check):
        services = _resolved(check, relay=False)
        assert len(services) == 4
        images = check.expected_images("core", "1.2.3", relay=False)
        assert check.project_failures(services, images) == []

    def test_the_relay_profile_passes_with_five_images(self, check):
        services = _resolved(check, relay=True)
        images = check.expected_images("core", "1.2.3", relay=True)
        assert len(images) == 5
        assert images["relay"] == "ghcr.io/controlvar/controlvar-relay:1.2.3"
        assert check.project_failures(services, images) == []
        assert check.relay_failures(services, {}) == []

    def test_a_relay_in_the_default_profile_fails(self, check):
        services = _resolved(check, relay=True)
        images = check.expected_images("core", "1.2.3", relay=False)
        assert check.project_failures(services, images)

    def test_no_relay_under_its_profile_fails(self, check):
        services = _resolved(check, relay=False)
        images = check.expected_images("core", "1.2.3", relay=True)
        assert check.project_failures(services, images)
        assert check.relay_failures(services, {})

    @pytest.mark.parametrize(
        "ports",
        [
            [{"host_ip": "0.0.0.0", "target": 8081, "published": "8081"}],
            [{"host_ip": "127.0.0.1", "target": 8081, "published": "18081"}],
            [],
        ],
    )
    def test_the_relay_off_loopback_or_its_port_fails(self, check, ports):
        services = _resolved(check, relay=True, relay__ports=ports)
        assert check.relay_failures(services, {})

    def test_another_api_url_fails(self, check):
        services = _resolved(check, relay=True)
        services["relay"]["environment"]["CONTROLVAR_API_URL"] = "http://web:8080"
        assert check.relay_failures(services, {})

    def test_a_setting_the_env_file_does_not_give_must_arrive_empty(self, check):
        services = _resolved(check, relay=True)
        services["relay"]["environment"]["RELAY_SERVER_HOST"] = "set"
        assert check.relay_failures(services, {})
        assert check.relay_failures(services, {"RELAY_SERVER_HOST": "set"}) == []

    def test_a_built_relay_fails(self, check):
        services = _resolved(check, relay=True, relay__build={"context": "."})
        images = check.expected_images("core", "1.2.3", relay=True)
        assert check.project_failures(services, images)

    def test_the_first_pass_is_the_default_profile_and_the_second_the_relays(self):
        """The passes main() runs on `docker compose config`, read from its
        source: only CI runs them."""
        main = CONFIG_CHECK.read_text(encoding="utf-8").split("\ndef main()", 1)[1]
        assert main.count("relay=False") == 1 and main.count("relay=True") == 1
        stripped = main.index('[(k, v) for k, v in pairs if k != "COMPOSE_PROFILES"]')
        default = main.index("expected_images(profile, args.version, relay=False)")
        relay = main.index("expected_images(profile, args.version, relay=True)")
        assert stripped < default < relay
        assert "relay_failures(relay_services, given)" in main

    def test_the_relay_pass_prints_its_images(self):
        """Each pass prints a line, so the job's log shows the five images
        CI resolved; a pass that checks in silence is not evidence."""
        main = CONFIG_CHECK.read_text(encoding="utf-8").split("\ndef main()", 1)[1]
        printed = (
            '            failures.extend(f"{description}: {problem}" for problem in problems)\n'
            "            if not problems:\n"
            '                relay_images = sorted(s.get("image") for s in relay_services.values())\n'
            "                print(\n"
            '                    f"ok  {description}: {len(relay_images)} images "\n'
        )
        assert printed in main
        assert main.index(printed) > main.index(
            "expected_images(profile, args.version, relay=True)"
        )

    def test_the_profile_is_set_in_the_env_file_not_on_the_command_line(self, check):
        """`--profile` is a flag of `docker compose` itself: after `config`,
        where compose_config() appends its arguments, compose refuses it."""
        text = CONFIG_CHECK.read_text(encoding="utf-8")
        assert "--profile" not in text
        assert '[("COMPOSE_PROFILES", RELAY_PROFILE)]' in text
        assert check.RELAY_PROFILE == "relay"


# -- the job --------------------------------------------------------------------


def _code(run: str) -> List[str]:
    """A step's script as lines, stripped, without comment or blank lines."""
    return [
        line.strip()
        for line in run.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


@pytest.fixture(scope="module")
def workflow() -> Dict[str, Any]:
    if not WORKFLOW.is_file():
        pytest.skip("this tree has no .github/workflows")
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps(workflow) -> List[Dict[str, Any]]:
    return workflow["jobs"]["compose-production"]["steps"]


@pytest.fixture(scope="module")
def leg(steps) -> List[str]:
    (step,) = [s for s in steps if s.get("name") == LEG]
    return _code(step["run"])


def _index(lines: List[str], text: str) -> int:
    found = [n for n, line in enumerate(lines) if text in line]
    assert found, f"the leg has no line with {text!r}"
    return found[0]


def _readme_lines() -> List[str]:
    text = README.read_text(encoding="utf-8")
    section = text.split("\n## Flag relay (beta)\n", 1)[1].split("\n## ", 1)[0]
    fences = re.findall(r"^```text\n(.*?)^```$", section, re.M | re.S)
    assert len(fences) == 1, "the section has not exactly one text block"
    assert "```bash" not in section, "a bash block would be one compose-upgrade runs"
    return fences[0].splitlines()


class TestJob:
    def test_both_events_watch_the_relay_and_the_sdk(self, workflow):
        events = workflow.get("on") or workflow.get(True)
        for event in ("pull_request", "push"):
            paths = events[event]["paths"]
            assert "relay/**" in paths, event
            assert "sdk/python/**" in paths, event

    def test_the_relay_is_built_from_its_dockerfile_reading_docker_smokes_cache(
        self, steps
    ):
        (build,) = [
            s for s in steps if (s.get("with") or {}).get("file") == "relay/Dockerfile"
        ]
        given = build["with"]
        assert given["context"] == "."
        assert given["tags"] == "controlvar-relay:compose"
        assert given["load"] is True
        assert given["cache-from"] == "type=gha,scope=relay"
        assert "cache-to" not in given, "Docker Smoke owns the relay's cache scope"
        assert "OS_PACKAGES_REFRESHED=" in given["build-args"]

    def test_the_leg_runs_after_the_production_facts_and_before_the_teardown(
        self, steps
    ):
        names = [s.get("name") for s in steps]
        assert names.index("Production facts") < names.index(LEG)
        assert names.index(LEG) < names.index("Tear down") < names.index(REMAINS)
        leg_step = steps[names.index(LEG)]
        assert "if" not in leg_step and "continue-on-error" not in leg_step

    def test_each_secret_is_masked_at_once_and_used_only_where_it_must_be(self, leg):
        for name, uses in SECRET_USES.items():
            named = [
                n
                for n, line in enumerate(leg)
                if re.search(rf"\$\{{?{name}\b", line) or line.startswith(f"{name}=")
            ]
            assert named, name
            made = named[0]
            assert leg[made].startswith(f"{name}=$("), leg[made]
            assert leg[made + 1] == f'echo "::add-mask::${name}"', (
                f"{name} is not masked on the line after the one that makes it"
            )
            others = [leg[n] for n in named if n not in (made, made + 1)]
            assert others == uses, f"{name} is used as {others}, expected {uses}"

    def test_nothing_prints_a_body_or_the_env_file(self, leg):
        for line in leg:
            assert not re.search(r"\bcat\b", line), line
            assert "config --format json >" not in line, line
            assert not re.search(r"\becho\b.*\$\(?\s*cat\b", line), line
        resolved = [line for line in leg if "config --format json" in line]
        assert resolved == [
            "relay_image=$(dc config --format json | jq -er .services.relay.image)"
        ]

    def test_the_leg_never_traces_its_commands(self, leg):
        """`set -x` would print every expanded line, the keys' and the
        token's among them, before or after their masks."""
        for line in leg:
            assert not re.search(r"\bset\s+(-\w*x|-o\s+xtrace)", line), line
            assert not re.search(r"\bBASH_XTRACEFD\b|\bSHELLOPTS\b", line), line

    def test_what_reads_the_token_the_env_file_and_the_resolved_file_is_listed(
        self, leg
    ):
        """Allow-lists, not denylists: every line naming the token's file,
        `.env` or `config` is one of these, so a `jq .` of the token before its
        mask, or a bare `config` with the key in `.env`, fails here."""
        token = [line for line in leg if "token.json" in line]
        assert token == [
            "code=$(curl -s -o \"$work/token.json\" -w '%{http_code}' -X POST "
            '-H "Host: $host" \\',
            'token=$(jq -er .access_token "$work/token.json")',
        ], token
        config = [line for line in leg if re.search(r"\bconfig\b", line)]
        assert config == [
            "services=$(dc config --services | sort | paste -sd' ' -)",
            "relay_image=$(dc config --format json | jq -er .services.relay.image)",
        ], config
        compose = [line for line in leg if "docker compose" in line]
        assert compose == ['dc() { docker compose -f "$PROD_COMPOSE" "$@"; }']
        env_file = [line for line in leg if ".env" in line or "ENV_FILE" in line]
        assert env_file == [
            "ENV_FILE=deploy/compose/.env",
            ". deploy/compose/.env",
            'printf \'%s=%s\\n\' COMPOSE_PROFILES "relay" >> "$ENV_FILE"',
            'printf \'%s=%s\\n\' CONTROLVAR_SERVER_KEY "$server_key" >> "$ENV_FILE"',
            '[ "$(stat -c %a "$ENV_FILE")" = "600" ] || fail ".env is no longer '
            'readable by its owner only"',
            'printf \'%s=%s\\n\' RELAY_SERVER_HOST "$host" >> "$ENV_FILE"',
        ], env_file

    def test_no_step_of_the_workflow_prints_the_env_file(self, workflow):
        """Outside the leg too: a step that showed `.env` (the logs on
        failure, say) would print every secret it holds."""
        reader = re.compile(
            r"\b(cat|head|tail|less|more|tee|bat|nl|od|xxd)\b[^|;&]*\.env\b"
        )
        for job_name, job in workflow["jobs"].items():
            for step in job.get("steps", []):
                for line in _code(str(step.get("run", ""))):
                    assert not reader.search(line), (
                        f"{job_name}: {step.get('name')}: {line}"
                    )

    def test_every_start_neither_builds_nor_pulls(self, leg):
        assert leg.count('dc() { docker compose -f "$PROD_COMPOSE" "$@"; }') == 1
        ups = [line for line in leg if re.search(r"\bdc up\b|compose .*\bup\b", line)]
        assert len(ups) >= 3, ups
        for line in ups:
            assert "--no-build --pull never" in line, line

    def test_the_build_is_retagged_to_the_name_compose_resolves(self, leg):
        resolved = _index(leg, "relay_image=$(dc config --format json")
        tagged = _index(leg, 'docker tag controlvar-relay:compose "$relay_image"')
        first_up = _index(leg, "dc up -d --wait")
        assert _index(leg, "COMPOSE_PROFILES") < resolved < tagged < first_up

    def test_the_host_is_refused_first_naming_the_setting(self, leg):
        assert (
            'host_refused=$(python3 -I -c \'import sys; sys.path.insert(0, "relay"); '
            "from controlvar_relay.settings import POLL_HOST_REFUSED; "
            "print(POLL_HOST_REFUSED)')"
        ) in leg
        assert re.search(
            r"^POLL_HOST_REFUSED = \($",
            RELAY_SETTINGS_PY.read_text(encoding="utf-8"),
            re.M,
        )
        key = _index(leg, 'CONTROLVAR_SERVER_KEY "$server_key" >>')
        refused = leg.index(
            "if dc up -d --wait --no-build --pull never --wait-timeout 90; then"
        )
        assert leg[refused + 1].startswith('fail "'), leg[refused + 1]
        assert leg[refused + 2] == "fi"
        sentence = _index(leg, '.status == "no_ruleset" and .last_error == $sentence')
        assert '--arg sentence "$host_refused"' in leg[sentence]
        host = _index(leg, 'RELAY_SERVER_HOST "$host" >>')
        assert key < refused < sentence < host

    def test_the_answers_with_the_api_up_stopped_and_after_a_restart(self, leg):
        order = [
            _index(leg, "jq -e '.enabled == true' \"$work/direct.json\""),
            _index(leg, 'cmp -s "$work/direct.json" "$work/relayed.json"'),
            _index(leg, "trap 'dc up -d --wait --no-build --pull never api' EXIT"),
            leg.index("dc stop api"),
            _index(leg, '[ "$status" = "stale" ] && break'),
            leg.index(
                '[ "$status" = "stale" ] || fail "with the API stopped the relay\'s '
                "health is '$status', expected stale\""
            ),
            _index(leg, '"$relay/health/ready"'),
            _index(leg, 'cmp -s "$work/direct.json" "$work/stopped.json"'),
            leg.index("dc restart relay"),
            _index(leg, '.status == "stale" and .ruleset_version == $version'),
            _index(leg, 'cmp -s "$work/direct.json" "$work/restarted.json"'),
            _index(leg, 'grep -cF "$local_line"'),
            leg.index("dc up -d --wait --no-build --pull never api"),
            leg.index("trap - EXIT"),
        ]
        assert order == sorted(order), order
        assert (
            'local_line="GET /api/v1/feature-flags/evaluate/{flag_key} 200 local"'
            in leg
        )
        counted = _index(leg, 'grep -cF "$local_line"')
        assert '[ "$answered" = "3" ] || fail' in leg[counted + 1]

    def test_the_health_is_read_without_failing_on_503(self, leg):
        for line in leg:
            if "/health" in line and "curl" in line:
                assert "curl -s " in line and "curl -sf" not in line, line

    def test_the_stop_checks_each_print_a_line(self, leg, steps):
        four = _index(leg, "dc config --services")
        assert leg[four + 1] == (
            '[ "$services" = "api postgres redis web" ] || fail '
            '"without the relay profile compose lists: $services"'
        )
        assert four < _index(leg, "COMPOSE_PROFILES")
        data_dir = _index(leg, "dc exec -T relay python -c")
        assert leg[data_dir + 1].startswith('[ "$data_dir" = "10001:10001 700" ]')
        port = leg.index("port=$(dc port relay 8081)")
        assert leg[port + 1].startswith('[ "$port" = "127.0.0.1:8081" ]')
        (remains,) = [s for s in steps if s.get("name") == REMAINS]
        assert remains.get("if") == "always()"
        code = _code(remains["run"])
        assert any("docker ps -aq --filter" in line for line in code)
        assert any("docker volume ls -q --filter" in line for line in code)

    def test_the_teardown_is_unchanged(self, steps):
        (teardown,) = [s for s in steps if s.get("name") == "Tear down"]
        assert (
            teardown["run"]
            == 'docker compose -f "$PROD_COMPOSE" down -v --remove-orphans'
        )
        assert teardown["if"] == "always()"

    def test_the_readme_lines_are_the_ones_the_job_appends(self, leg):
        readme = [line.split("=", 1) for line in _readme_lines()]
        appended = [APPEND.match(line).groups() for line in leg if APPEND.match(line)]
        assert [name for name, _ in readme] == [name for name, _ in appended]
        assert [name for name, _ in readme] == [
            "COMPOSE_PROFILES",
            "CONTROLVAR_SERVER_KEY",
            "RELAY_SERVER_HOST",
        ]
        given = dict(readme)
        done = dict(appended)
        assert given["COMPOSE_PROFILES"] == done["COMPOSE_PROFILES"] == "relay"
        assert done["CONTROLVAR_SERVER_KEY"] == "$server_key"
        assert done["RELAY_SERVER_HOST"] == "$host"
        # The README's host is the default PUBLIC_BASE_URL's, as the job's is
        # the generated one's.
        default_url = re.search(
            r"^public_base_url=\$\{PUBLIC_BASE_URL:-([^}]+)\}$",
            GENERATOR.read_text(encoding="utf-8"),
            re.M,
        ).group(1)
        assert given["RELAY_SERVER_HOST"] == urlparse(default_url).hostname
        assert any(
            line.startswith("host=$(python3 -c")
            and "urlparse(sys.argv[1]).hostname" in line
            and '"$PUBLIC_BASE_URL"' in line
            for line in leg
        )
