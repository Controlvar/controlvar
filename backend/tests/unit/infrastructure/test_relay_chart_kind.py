"""The flag relay on kind: the chart-kind job's `relay` phase, and one image name.

``scripts/chart_kind.sh relay`` (run by ``.github/workflows/chart-kind.yml``)
installs a release with the relay off, then turns it on with the guide's flags
and a key made through the API, and checks the relay against the API: with the
API up, scaled to 0, after the relay's container restarts and in a new pod.
Only CI has a cluster, so these tests pin what the phase does, read from the
script with comment lines removed and continued lines joined: its order, its
checks, its trap, and every line that touches the administrator's password,
the sign-in token or the two keys (an allow-list, not a list of what to
refuse). The scope is ``do_relay`` and every function it calls.

The relay's image name is one constant: the chart's repository is the API's
plus ``-relay``, as release.yml derives it and as compose and its checker
spell it.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest
import yaml

from backend.tests.unit.chart.test_chart_render import CHART

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "chart_kind.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "chart-kind.yml"
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
COMPOSE = REPO_ROOT / "deploy" / "compose" / "compose.yml"
CONFIG_CHECK = REPO_ROOT / "scripts" / "check_compose_config.py"
POLLS = REPO_ROOT / "relay" / "controlvar_relay" / "polls.py"

PHASE = "do_relay"
RUN = "bash scripts/chart_kind.sh relay"
#: do_relay and every function it calls: the phase's whole scope.
SCOPE = {
    "do_relay",
    "app_version",
    "node_image_id",
    "node_image_read",
    "say",
    "fail",
    "relay_forward",
    "relay_unforward",
    "relay_restore",
    "relay_read",
    "relay_health",
    "relay_stat",
    "relay_stop",
    "relay_ready",
}
#: The only commands run inside the relay's container.
EXECS = [
    'kubectl exec -n "$RELAY_NS" "$1" -c relay -- python -c \'import os, sys; '
    "s = os.stat(sys.argv[1]); "
    'print("%d:%d %o" % (s.st_uid, s.st_gid, s.st_mode & 0o777))\' "$2"',
    'kubectl exec -n "$RELAY_NS" "$1" -c relay -- python -c \'import http.client, '
    'sys; c = http.client.HTTPConnection("127.0.0.1", 8081, timeout=5); '
    'c.request("GET", sys.argv[1]); r = c.getresponse(); print(r.status); '
    'print(r.read().decode())\' "$2"',
    'kubectl exec -n "$RELAY_NS" "$1" -c relay -- python -c \'import os, signal; '
    "os.kill(1, signal.SIGTERM)'",
]
#: Every line of do_relay that names the keys directory, in order.
KEYS_LINES = [
    'RELAY_KEYS="$WORK/relay-keys"',
    'rm -rf "$RELAY_KEYS"',
    'mkdir -m 0700 "$RELAY_KEYS" "$RELAY_KEYS/install"',
    'printf \'%s\' "$admin_password" >"$RELAY_KEYS/install/FIRST_SUPERUSER_PASSWORD"',
    "openssl rand -hex 32 | tr -d '\\n' >\"$RELAY_KEYS/install/$name\"",
    "printf '%s' relay >\"$RELAY_KEYS/install/POSTGRES_USER\"",
    'kubectl create secret generic relay-install --namespace "$ns" '
    '--from-file="$RELAY_KEYS/install"',
    'jq -n --arg email "$ADMIN" --rawfile password '
    '"$RELAY_KEYS/install/FIRST_SUPERUSER_PASSWORD" '
    "'{email: $email, password: $password}' >\"$RELAY_KEYS/sign-in.json\"",
    "code=$(curl -s -o \"$RELAY_KEYS/token.json\" -w '%{http_code}' -X POST "
    "-H \"Host: $public_host\" -H 'content-type: application/json' "
    '-d @"$RELAY_KEYS/sign-in.json" "$api/api/v1/auth/login")',
    'token=$(jq -er .access_token "$RELAY_KEYS/token.json")',
    'printf \'Authorization: Bearer %s\\n\' "$token" >"$RELAY_KEYS/auth.h"',
    'server_key=$(curl -sf -X POST -H "Host: $public_host" -H @"$RELAY_KEYS/auth.h" '
    "-H 'content-type: application/json' "
    '-d \'{"name":"chart-kind-relay","scopes":["sdk:ruleset"]}\' '
    '"$api/api/v1/api-keys" | jq -er .key)',
    'printf \'%s\' "$server_key" >"$RELAY_KEYS/server.key"',
    'client_key=$(curl -sf -X POST -H "Host: $public_host" -H @"$RELAY_KEYS/auth.h" '
    "-H 'content-type: application/json' "
    '-d \'{"name":"chart-kind-relay-client"}\' "$api/api/v1/api-keys" | jq -er .key)',
    'printf \'X-API-Key: %s\\n\' "$client_key" >"$RELAY_KEYS/client.h"',
    "code=$(curl -s -o \"$WORK/relay-flag-made.json\" -w '%{http_code}' -X POST "
    '-H "Host: $public_host" -H @"$RELAY_KEYS/auth.h" '
    "-H 'content-type: application/json' -d @\"$WORK/relay-flag.json\" "
    '"$api/api/v1/feature-flags/")',
    "code=$(curl -s -o \"$WORK/relay-direct.json\" -w '%{http_code}' "
    '-H "Host: $public_host" -H @"$RELAY_KEYS/client.h" "$api$evaluate")',
    'kubectl create secret generic relay-key --namespace "$ns" '
    '--from-file=CONTROLVAR_SERVER_KEY="$RELAY_KEYS/server.key"',
    "code=$(curl -s -o \"$WORK/relay-relayed.json\" -w '%{http_code}' "
    '-H @"$RELAY_KEYS/client.h" "$relay$evaluate")',
    "code=$(curl -s -o \"$WORK/relay-stopped.json\" -w '%{http_code}' "
    '-H @"$RELAY_KEYS/client.h" "$relay$evaluate")',
    "code=$(curl -s -o \"$WORK/relay-restarted.json\" -w '%{http_code}' "
    '-H @"$RELAY_KEYS/client.h" "$relay$evaluate")',
    "code=$(curl -s -o \"$WORK/relay-new.json\" -w '%{http_code}' "
    '-H @"$RELAY_KEYS/client.h" "$relay$evaluate")',
    'rm -rf "$RELAY_KEYS"',
    '[ ! -e "$RELAY_KEYS" ] || fail "$RELAY_KEYS remains"',
]
#: The trap's one line naming it, and the script's own empty start.
KEYS_RESTORE = '[ -z "$RELAY_KEYS" ] || rm -rf "$RELAY_KEYS"'
KEYS_TOP = "RELAY_KEYS="
#: Each secret's uses besides the line that makes it and its mask.
SECRET_USES = {
    "admin_password": [
        'printf \'%s\' "$admin_password" >"$RELAY_KEYS/install/FIRST_SUPERUSER_PASSWORD"'
    ],
    "token": ['printf \'Authorization: Bearer %s\\n\' "$token" >"$RELAY_KEYS/auth.h"'],
    "server_key": ['printf \'%s\' "$server_key" >"$RELAY_KEYS/server.key"'],
    "client_key": ['printf \'X-API-Key: %s\\n\' "$client_key" >"$RELAY_KEYS/client.h"'],
}
#: Never in the scope: tracing, a Secret read back, an encoded value, a verbose
#: request, a diff that shows a body, the environment of a process.
REFUSED = [
    (r"\bset\s+-\w*[xv]", "set -x or -v"),
    (r"\bset\s+-o\s+(xtrace|verbose)\b", "set -o xtrace or verbose"),
    (r"\bxtrace\b|\bPS4\b|\bBASH_XTRACEFD\b|\bSHELLOPTS\b", "tracing"),
    (r"\bbash\s+-\w*x", "bash -x"),
    (r"\bget\s+secrets?\b", "kubectl get secret"),
    (r"\bbase64\b", "base64"),
    (r"\bcurl\b.*\s(-v|--verbose)\b|--trace", "curl -v or --trace"),
    (r"\bdiff\b", "diff (cmp -s says only whether answers differ)"),
    (r"\bprintenv\b|/proc\b|\bos\.environ\b", "a process's environment"),
    (r"--from-literal", "a value on kubectl's command line"),
    (r"\bkubectl\b[^|;&]*\s(debug|cp|attach)\b", "kubectl debug, cp or attach"),
    (
        r"(^|[;&|(]\s*)(env|set|export|declare|typeset)\s*($|[;&|)>])",
        "a bare env, set, export or declare (every variable)",
    ),
    (r"\b(declare|typeset|local|readonly|export)\s+-\w*p\b", "variables printed"),
]
#: The only lines of the scope that name a Secret.
SECRET_LINES = [
    'kubectl create secret generic relay-install --namespace "$ns" '
    '--from-file="$RELAY_KEYS/install"',
    'kubectl create secret generic relay-key --namespace "$ns" '
    '--from-file=CONTROLVAR_SERVER_KEY="$RELAY_KEYS/server.key"',
]
SECRET_WORD = re.compile(r"\bsecrets?\b", re.I)
#: A line that names the keys directory or one of the files in it.
KEYS_NAMED = re.compile(
    r"RELAY_KEYS|relay-keys|token\.json|server\.key|auth\.h|client\.h"
    r"|sign-in\.json|SUPERUSER_PASSWORD"
)


def _logical(lines: List[str]) -> List[str]:
    """Lines stripped, without comment or blank lines, `\\`-continued lines
    joined into one."""
    joined: List[str] = []
    pending = ""
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1].rstrip() + " "
            continue
        joined.append(pending + line)
        pending = ""
    assert not pending, f"a continued line ends the text: {pending!r}"
    return joined


def _functions() -> Dict[str, List[str]]:
    """Each function of chart_kind.sh: its body's logical lines."""
    found: Dict[str, List[str]] = {}
    name = None
    body: List[str] = []
    for line in SCRIPT.read_text(encoding="utf-8").splitlines():
        one_line = re.match(r"^([a-z_][a-z0-9_]*)\(\) \{ (.*); \}$", line)
        if name is None and one_line:
            found[one_line.group(1)] = _logical([one_line.group(2)])
            continue
        opened = re.match(r"^([a-z_][a-z0-9_]*)\(\) \{$", line)
        if name is None and opened:
            name, body = opened.group(1), []
            continue
        if name is not None:
            if line == "}":
                found[name] = _logical(body)
                name = None
            else:
                body.append(line)
    assert name is None, f"{name}() is not closed"
    return found


@pytest.fixture(scope="module")
def functions() -> Dict[str, List[str]]:
    return _functions()


def _closure(functions: Dict[str, List[str]], start: str) -> Set[str]:
    """*start* and every function it calls, the trap's included: a name not
    part of a longer word, a variable, a path or a `key=value`."""
    reached = {start}
    todo = [start]
    while todo:
        for line in functions[todo.pop()]:
            for name in functions:
                if name not in reached and re.search(
                    rf"(?<![\w.$/-]){name}(?![\w.=/-])", line
                ):
                    reached.add(name)
                    todo.append(name)
    return reached


@pytest.fixture(scope="module")
def phase(functions) -> List[str]:
    return functions[PHASE]


@pytest.fixture(scope="module")
def scope(functions) -> List[str]:
    lines = []
    for name in sorted(_closure(functions, PHASE)):
        lines += functions[name]
    return lines


def _index(lines: List[str], text: str) -> int:
    found = [n for n, line in enumerate(lines) if text in line]
    assert found, f"the phase has no line with {text!r}"
    return found[0]


# -- the name --------------------------------------------------------------------


class TestName:
    def test_the_charts_relay_image_is_the_apis_plus_relay(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
        api = values["image"]["api"]["repository"]
        assert values["image"]["web"]["repository"] == f"{api}-web"
        assert values["image"]["relay"]["repository"] == f"{api}-relay"

    def test_the_chart_and_compose_spell_it_alike(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
        relay = values["image"]["relay"]["repository"]
        spec = importlib.util.spec_from_file_location(
            "check_compose_config", CONFIG_CHECK
        )
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        assert check.RELAY_REPO == relay
        compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        assert compose["services"]["relay"]["image"].split(":", 1)[0] == relay
        script = SCRIPT.read_text(encoding="utf-8")
        assert re.search(rf"^RELAY_REPO={re.escape(relay)}$", script, re.M)

    @pytest.mark.skipif(not RELEASE.is_file(), reason="this tree has no workflows")
    def test_the_release_derives_the_same_suffix(self):
        text = RELEASE.read_text(encoding="utf-8")
        assert 'echo "web_image=${image}-web"' in text
        assert 'echo "relay_image=${image}-relay"' in text

    def test_a_default_install_has_it_off(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
        assert values["relay"]["enabled"] is False
        assert values["relay"]["existingSecret"] == ""


# -- the workflow ------------------------------------------------------------------


@pytest.fixture(scope="module")
def workflow() -> Dict[str, Any]:
    if not WORKFLOW.is_file():
        pytest.skip("this tree has no .github/workflows")
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    document["on"] = document.pop(True, document.get("on"))
    return document


@pytest.fixture(scope="module")
def job(workflow) -> Dict[str, Any]:
    return workflow["jobs"]["chart-kind"]


class TestWorkflow:
    def test_a_change_to_the_relay_or_the_sdk_runs_it(self, workflow):
        paths = workflow["on"]["pull_request"]["paths"]
        assert "relay/**" in paths
        assert "sdk/python/**" in paths
        # A push to main and the nightly run on every change already.
        assert not (workflow["on"].get("push") or {}).get("paths")
        assert workflow["on"]["schedule"]

    def test_the_relay_is_built_from_its_dockerfile_reading_docker_smokes_cache(
        self, job
    ):
        steps = job["steps"]
        (build,) = [
            s for s in steps if (s.get("with") or {}).get("file") == "relay/Dockerfile"
        ]
        given = build["with"]
        assert given["context"] == "."
        assert given["load"] is True
        assert "push" not in given
        assert given["tags"] == job["env"]["RELAY_IMAGE"] == "chart-kind-relay:local"
        assert given["cache-from"] == "type=gha,scope=relay"
        assert "cache-to" not in given, "Docker Smoke alone writes the relay's cache"
        assert "VERSION=${{ steps.version.outputs.version }}" in given["build-args"]
        assert (
            "OS_PACKAGES_REFRESHED=${{ steps.os-packages.outputs.date }}"
            in (given["build-args"])
        )
        names = [s.get("name") for s in steps]
        assert names.index(build["name"]) < names.index(
            "Record the tools and image build time"
        )

    def test_the_phase_runs_after_the_guide_on_every_run(self, job):
        steps = job["steps"]
        runs = [s.get("run") for s in steps]
        relay = runs.index(RUN)
        assert runs.index("bash scripts/chart_kind.sh guide") < relay
        assert relay < runs.index("bash scripts/chart_kind.sh replicas")
        step = steps[relay]
        assert set(step) == {"name", "run"}, "no if, env or continue-on-error"

    def test_nothing_is_uploaded(self, workflow):
        for name, each in workflow["jobs"].items():
            for step in each.get("steps", []):
                assert "upload-artifact" not in str(step.get("uses", "")), name


# -- the phase --------------------------------------------------------------------


class TestPhase:
    def test_its_scope_is_these_functions(self, functions):
        assert _closure(functions, PHASE) == SCOPE

    def test_the_dispatcher_and_the_usage_name_it(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "    relay) phase relay do_relay ;;\n" in text
        assert re.search(r"usage: %s [a-z|-]*\|relay\|", text)

    def test_it_needs_the_relay_image(self, phase):
        assert phase[0] == ': "${RELAY_IMAGE:?}"'

    def test_the_order_of_its_checks(self, phase):
        order = [
            _index(phase, 'kind load docker-image --name "$CLUSTER" "$ref"'),
            _index(phase, 'relay_node=$(node_image_id "$ref")'),
            phase.index("trap relay_restore EXIT"),
            _index(phase, 'helm install "$release" "$CHART_DIR"'),
            _index(
                phase, 'fail "with the relay off the release has $n relay object(s)"'
            ),
            _index(phase, '| grep -c "$RELAY_REPO" || true)'),
            _index(phase, 'echo "::add-mask::$client_key"'),
            _index(phase, "jq -e '.enabled == true' \"$WORK/relay-direct.json\""),
            _index(phase, "kubectl create secret generic relay-key"),
            _index(phase, 'helm upgrade "$release" "$CHART_DIR"'),
            _index(phase, 'not the image this job built ($relay_node)"'),
            _index(phase, '[ "$data_dir" = "$mount" ]; then'),
            _index(phase, '[ "$mode" = "10001:10001 700" ] || fail'),
            _index(phase, "jq -e '.status == \"ok\"'"),
            _index(
                phase, 'cmp -s "$WORK/relay-direct.json" "$WORK/relay-relayed.json"'
            ),
            _index(phase, '-l "$api_selector" --replicas=0'),
            phase.index(
                '[ "$status" = stale ] || fail "with the API at 0 the relay\'s health '
                "is '$status', expected stale\""
            ),
            _index(phase, 'relay_read "$pod" /health/ready'),
            _index(
                phase, 'cmp -s "$WORK/relay-direct.json" "$WORK/relay-stopped.json"'
            ),
            _index(phase, '[ "$ready" = True ] || fail'),
            phase.index('relay_stop "$pod" || true'),
            _index(phase, '[ "$after" = "$((before + 1))" ] || fail'),
            _index(phase, '-o jsonpath=\'{.metadata.uid}\')" = "$uid" ] ||'),
            _index(phase, '.status == "stale" and .ruleset_version == $version'),
            _index(
                phase, 'cmp -s "$WORK/relay-direct.json" "$WORK/relay-restarted.json"'
            ),
            _index(phase, '[ "$answered" = "2 1" ] || fail'),
            phase.index('kubectl delete pod -n "$ns" "$pod" --wait=true'),
            _index(phase, '.status == "no_ruleset"'),
            _index(phase, '[ "$ready" = False ] || fail'),
            _index(phase, '-l "$api_selector" --replicas=1'),
            _index(phase, 'kubectl wait pod -n "$ns" "$new" --for=condition=Ready'),
            _index(phase, 'cmp -s "$WORK/relay-direct.json" "$WORK/relay-new.json"'),
            _index(phase, '[ "$answered" = 1 ] || fail'),
            phase.index("trap - EXIT"),
            _index(phase, 'helm uninstall "$release"'),
            _index(phase, 'kubectl delete namespace "$ns" --wait=true'),
            _index(phase, 'fail "namespace $ns remains"'),
        ]
        assert order == sorted(order), order

    def test_it_is_installed_off_then_turned_on_with_the_guides_flags(self, phase):
        (install,) = [line for line in phase if line.startswith("helm install ")]
        assert "relay." not in install
        assert "--set existingSecret=relay-install" in install
        (upgrade,) = [line for line in phase if line.startswith("helm upgrade ")]
        assert upgrade == (
            'helm upgrade "$release" "$CHART_DIR" --namespace "$ns" '
            "--reset-then-reuse-values --set relay.enabled=true "
            "--set relay.existingSecret=relay-key --wait --timeout 10m"
        )

    def test_its_objects_are_found_by_label(self, phase):
        for line in phase:
            assert not re.search(r"\$\{?release\}?-", line), line
            if re.search(r"kubectl get (pods|deployments?)\b", line):
                assert ' -l "$' in line, line
        assert (
            'relay_selector="app.kubernetes.io/component=relay,'
            'app.kubernetes.io/instance=$release"'
        ) in phase

    def test_the_restart_is_read_from_the_pod_never_from_an_exit_status(self, phase):
        stop = phase.index('relay_stop "$pod" || true')
        before = _index(phase, "before=$(kubectl get pod")
        assert before < stop
        assert "restartCount" in phase[before]
        uid = _index(phase, "uid=$(kubectl get pod")
        assert "{.metadata.uid}" in phase[uid]

    def test_the_waits_outlast_the_relays_back_off(self, phase):
        backoff = re.search(
            r"^MAX_BACKOFF_SECONDS = ([0-9.]+)$",
            POLLS.read_text(encoding="utf-8"),
            re.M,
        )
        assert backoff, "polls.py no longer names MAX_BACKOFF_SECONDS"
        line = phase[
            _index(phase, 'kubectl wait pod -n "$ns" "$new" --for=condition=Ready')
        ]
        timeout = int(re.search(r"--timeout=([0-9]+)s", line).group(1))
        assert timeout >= float(backoff.group(1)) + 120, (timeout, backoff.group(1))

    def test_the_health_is_read_without_failing_on_503(self, functions, scope):
        for line in scope:
            if "/health" in line and "curl" in line:
                assert "curl -s " in line and "curl -sf" not in line, line
        (read,) = functions["relay_health"]
        assert "http.client" in read and "urlopen" not in read

    def test_the_trap_puts_the_api_back_and_deletes_the_keys(self, functions, phase):
        assert functions["relay_restore"] == [
            "relay_unforward",
            'kubectl scale deployment -n "$RELAY_NS" --replicas=1 -l '
            '"app.kubernetes.io/component=api,app.kubernetes.io/instance=$RELAY_RELEASE" '
            "|| true",
            '[ -z "$RELAY_KEYS" ] || rm -rf "$RELAY_KEYS"',
        ]
        assert phase.index("trap relay_restore EXIT") < phase.index(
            'RELAY_KEYS="$WORK/relay-keys"'
        )
        assert _index(phase, '-l "$api_selector" --replicas=1') < phase.index(
            "trap - EXIT"
        )

    def test_the_port_forwards_are_stopped_by_their_own_pid(self, functions):
        forward = functions["relay_forward"]
        started = _index(forward, "kubectl port-forward")
        assert forward[started].endswith(" 2>&1 &")
        assert forward[started + 1] == "RELAY_FORWARD=$!"
        assert (
            'kill "$RELAY_FORWARD" 2>/dev/null || true' in functions["relay_unforward"]
        )


# -- secrets ----------------------------------------------------------------------


class TestSecrets:
    def test_nothing_in_scope_traces_reads_back_or_shows_a_secret(self, scope):
        for line in scope:
            for pattern, what in REFUSED:
                assert not re.search(pattern, line), f"{what}: {line}"
            if re.search(r"\bsecrets?\b", line):
                assert not re.search(r"(-o|--output)[ =]?(yaml|json|jsonpath)", line), (
                    line
                )
                assert "--dry-run" not in line, line
            if re.search(r"\bhelm\s+get\b", line):
                assert re.search(r"\|\s*grep -c\b", line), line

    def test_only_three_commands_run_inside_the_relay(self, scope):
        assert sorted(line for line in scope if "kubectl exec" in line) == sorted(EXECS)

    def test_the_only_lines_naming_a_secret_create_the_two(self, scope):
        """An allow-list: any other line that names a Secret (a `get`, a
        `describe`, any output format) fails here."""
        assert [line for line in scope if SECRET_WORD.search(line)] == SECRET_LINES

    def test_every_line_naming_the_keys_directory_is_listed(self, functions):
        def naming(lines: List[str]) -> List[str]:
            return [line for line in lines if KEYS_NAMED.search(line)]

        assert naming(functions[PHASE]) == KEYS_LINES
        assert naming(functions["relay_restore"]) == [KEYS_RESTORE]
        outside = [
            line
            for line in SCRIPT.read_text(encoding="utf-8").splitlines()
            if not line.startswith((" ", "\t", "#")) and naming([line])
        ]
        assert outside == [KEYS_TOP]
        others = [
            (name, line)
            for name, body in functions.items()
            if name not in (PHASE, "relay_restore")
            for line in naming(body)
        ]
        assert others == []

    def test_each_secret_is_masked_at_once_and_used_only_where_it_must_be(
        self, functions, phase
    ):
        for name, uses in SECRET_USES.items():
            named = [
                n
                for n, line in enumerate(phase)
                if re.search(rf"\$\{{?{name}\b", line) or line.startswith(f"{name}=")
            ]
            assert named, name
            made = named[0]
            assert phase[made].startswith(f"{name}=$("), phase[made]
            assert phase[made + 1] == f'echo "::add-mask::${name}"', (
                f"{name} is not masked on the line after the one that makes it"
            )
            others = [phase[n] for n in named if n not in (made, made + 1)]
            assert others == uses, f"{name} is used as {others}, expected {uses}"
            for function, body in functions.items():
                if function != PHASE:
                    assert not any(
                        re.search(rf"\${{?{name}\b", line) for line in body
                    ), (
                        function,
                        name,
                    )

    def test_the_relays_key_reaches_kubernetes_only_from_its_file(self, phase):
        secrets = [line for line in phase if "kubectl create secret" in line]
        assert secrets == [
            'kubectl create secret generic relay-install --namespace "$ns" '
            '--from-file="$RELAY_KEYS/install"',
            'kubectl create secret generic relay-key --namespace "$ns" '
            '--from-file=CONTROLVAR_SERVER_KEY="$RELAY_KEYS/server.key"',
        ]
        for line in phase:
            if line.startswith(("helm install ", "helm upgrade ")):
                assert "KEY" not in line and "$RELAY_KEYS" not in line, line

    def test_diagnose_reads_the_relays_logs_and_never_the_keys(self, functions):
        diagnose = functions["do_diagnose"]
        assert any(
            '"$RELAY_NS"' in line and line.startswith("for ns in") for line in diagnose
        )
        assert 'kubectl logs -n "$ns" "$pod" -c data-dir --tail=100' in diagnose
        assert 'kubectl logs -n "$ns" "$pod" -c relay --tail=100' in diagnose
        assert not [line for line in diagnose if KEYS_NAMED.search(line)]
        # A failed run keeps the release and both Secrets: diagnose names none.
        assert not [line for line in diagnose if SECRET_WORD.search(line)]
        for line in diagnose:
            for pattern, what in REFUSED:
                assert not re.search(pattern, line), f"{what}: {line}"
