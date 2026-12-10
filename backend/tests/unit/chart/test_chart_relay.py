"""The flag relay in the Helm chart (``relay.enabled``, templates/relay.yaml).

Off by default: a default install renders nothing of it, so it neither pulls
nor names the relay's image, and turning it on adds exactly its Deployment and
ClusterIP Service and changes nothing else. On, it runs the image as the
image's own user, keeps its ruleset in a 0700 directory an init container makes
inside an emptyDir (the relay refuses the emptyDir's root itself), connects to
the API Service while sending publicBaseUrl's host, takes its key only from an
existing Secret, and is ready only while it holds a ruleset.

Gated as ``test_chart_render`` is, on its switch and helm, and with its
rendering helpers: the ``chart`` job runs these with its pinned helm and fails
on any skip.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

import pytest
import yaml

from backend.tests.unit.chart.test_chart_render import (
    API_REPOSITORY,
    CHART,
    CI_VALUES,
    FULLNAME,
    HELM,
    PUBLIC_BASE_URL,
    RELAY_ON,
    RELEASE,
    REPO_ROOT,
    VERSION,
    _sets,
    container,
    containers,
    env_of,
    one,
    pod_spec,
    refused,
    render,
)
from backend.tests.unit.chart.test_chart_render import pytestmark as _render_marks

pytestmark = list(_render_marks)

DOCKERFILE = REPO_ROOT / "relay" / "Dockerfile"
#: values.yaml names the relay's repository; it is the API's plus `-relay`
#: (test_relay_chart_kind.py holds that against release.yml and compose).
RELAY_REPOSITORY = f"{API_REPOSITORY}-relay"
RELAY = f"{FULLNAME}-relay"
#: The Secret RELAY_ON names.
SECRET = "relay-key"


def _dockerfile_env() -> Dict[str, str]:
    """The ENV of relay/Dockerfile's last stage, the image that runs."""
    stage = DOCKERFILE.read_text(encoding="utf-8").split("\nFROM ")[-1]
    joined = stage.replace("\\\n", " ")
    env: Dict[str, str] = {}
    for line in joined.splitlines():
        if line.startswith("ENV "):
            env.update(re.findall(r"([A-Z_][A-Z0-9_]*)=(\S+)", line))
    return env


def _relay_objects(docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        d
        for d in docs
        if (d["metadata"].get("labels") or {}).get("app.kubernetes.io/component")
        == "relay"
    ]


def _relay(*extra: str, profile: str = "core") -> Dict[str, Any]:
    return one(render(profile, *RELAY_ON, *extra), "Deployment", RELAY)


# ---------------------------------------------------------------------------
# off by default
# ---------------------------------------------------------------------------


def test_a_default_install_renders_nothing_of_the_relay():
    result = subprocess.run(
        [str(HELM), "template", RELEASE, str(CHART), "-f", str(CI_VALUES["core"])],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert RELAY_REPOSITORY not in result.stdout
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    assert _relay_objects(docs) == []
    assert not [d for d in docs if d["metadata"]["name"] == RELAY]


def test_the_default_render_is_byte_for_byte_the_chart_without_the_relay(tmp_path):
    """The relay's template adds nothing when it is off: the chart rendered
    with its defaults equals the same chart with templates/relay.yaml deleted,
    and equals relay.enabled=false given explicitly."""
    copy = tmp_path / "chart"
    shutil.copytree(CHART, copy)
    (copy / "templates" / "relay.yaml").unlink()

    def rendered(chart: Path, *extra: str) -> str:
        result = subprocess.run(
            [
                str(HELM),
                "template",
                RELEASE,
                str(chart),
                "-f",
                str(CI_VALUES["core"]),
                *extra,
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    default = rendered(CHART)
    assert default == rendered(copy)
    assert default == rendered(CHART, "--set", "relay.enabled=false")


def test_turning_it_on_adds_its_deployment_and_service_and_changes_nothing_else():
    for profile in CI_VALUES:
        off = render(profile, "--set", "relay.enabled=false")
        on = render(profile, *RELAY_ON)
        added = _relay_objects(on)
        assert sorted((d["kind"], d["metadata"]["name"]) for d in added) == [
            ("Deployment", RELAY),
            ("Service", RELAY),
        ]
        assert [d for d in on if d not in added] == off, profile


def test_the_full_ci_values_turn_it_on():
    """So the chart job's kubeconform and kind's server dry run read it."""
    relay = one(render("full"), "Deployment", RELAY)
    key = env_of(container(relay, "relay"))["CONTROLVAR_SERVER_KEY"]
    assert key["valueFrom"]["secretKeyRef"]["name"] == SECRET


# ---------------------------------------------------------------------------
# the image
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("profile", sorted(CI_VALUES))
def test_the_image_is_its_repository_at_app_version_without_a_profile(profile):
    relay = _relay(profile=profile)
    for c in containers(relay):
        assert c["image"] == f"{RELAY_REPOSITORY}:{VERSION}", c["name"]
    assert [c["name"] for c in containers(relay)] == ["data-dir", "relay"]


def test_a_profile_tag_does_not_reach_the_relay():
    relay = _relay("--set-string", "image.tag=core-9.9.9")
    assert container(relay, "relay")["image"] == f"{RELAY_REPOSITORY}:{VERSION}"


def test_a_digest_pins_the_relay_image():
    digest = "sha256:" + "b" * 64
    relay = _relay("--set-string", f"image.relay.digest={digest}")
    for c in containers(relay):
        assert c["image"] == f"{RELAY_REPOSITORY}@{digest}", c["name"]


# ---------------------------------------------------------------------------
# settings and key
# ---------------------------------------------------------------------------


def test_the_environment_is_exactly_the_relays_settings():
    relay = container(_relay(), "relay")
    assert "envFrom" not in relay
    data_dir = _dockerfile_env()["RELAY_DATA_DIR"]
    assert env_of(relay) == {
        "CONTROLVAR_API_URL": {
            "name": "CONTROLVAR_API_URL",
            "value": f"http://{FULLNAME}-api:8000",
        },
        "RELAY_SERVER_HOST": {
            "name": "RELAY_SERVER_HOST",
            "value": urlparse(PUBLIC_BASE_URL).hostname,
        },
        "RELAY_DATA_DIR": {"name": "RELAY_DATA_DIR", "value": f"{data_dir}/ruleset"},
        "CONTROLVAR_SERVER_KEY": {
            "name": "CONTROLVAR_SERVER_KEY",
            "valueFrom": {
                "secretKeyRef": {"name": SECRET, "key": "CONTROLVAR_SERVER_KEY"}
            },
        },
    }


def test_a_staleness_limit_is_passed_only_when_set():
    relay = container(_relay("--set", "relay.maxStaleSeconds=600"), "relay")
    assert env_of(relay)["RELAY_MAX_STALE_SECONDS"]["value"] == "600"
    assert "RELAY_MAX_STALE_SECONDS" not in env_of(container(_relay(), "relay"))


def test_a_large_staleness_limit_from_a_values_file_is_whole_seconds(tmp_path):
    """A values file gives YAML numbers to the template as floats, which
    `quote` alone writes as 2.592e+06."""
    values = tmp_path / "stale.yaml"
    values.write_text("relay:\n  maxStaleSeconds: 2592000\n", encoding="utf-8")
    relay = container(_relay("-f", str(values)), "relay")
    assert env_of(relay)["RELAY_MAX_STALE_SECONDS"]["value"] == "2592000"


def test_it_calls_the_api_service():
    docs = render("core", *RELAY_ON)
    service = one(docs, "Service", f"{FULLNAME}-api")
    (port,) = [p["port"] for p in service["spec"]["ports"]]
    api_url = env_of(container(one(docs, "Deployment", RELAY), "relay"))[
        "CONTROLVAR_API_URL"
    ]
    assert api_url["value"] == f"http://{service['metadata']['name']}:{port}"


@pytest.mark.parametrize(
    "url, extra",
    [
        ("https://controlvar.example.com", ()),
        ("http://flags.internal.example.org:8080", ("--set", "ingress.enabled=false")),
    ],
)
def test_the_host_it_sends_is_public_base_urls_and_the_api_allows_no_more(url, extra):
    """The relay sends publicBaseUrl's host name (the API compares the name,
    not the port); the API's allow-list is what it is with the relay off."""
    given = ("--set-string", f"publicBaseUrl={url}", *extra)
    on = render("core", *given, *RELAY_ON)
    off = render("core", *given)
    relay = env_of(container(one(on, "Deployment", RELAY), "relay"))
    assert relay["RELAY_SERVER_HOST"]["value"] == urlparse(url).hostname
    config = f"{FULLNAME}-config"
    assert one(on, "ConfigMap", config)["data"] == one(off, "ConfigMap", config)["data"]
    assert "ALLOWED_HOSTS" not in one(on, "ConfigMap", config)["data"]


def test_extra_allowed_hosts_are_not_widened_by_the_relay():
    given = ("--set-string", "allowedHosts[0]=*.internal.example.com")
    config = f"{FULLNAME}-config"
    on = one(render("core", *given, *RELAY_ON), "ConfigMap", config)["data"]
    off = one(render("core", *given), "ConfigMap", config)["data"]
    assert on["ALLOWED_HOSTS"] == off["ALLOWED_HOSTS"]


def test_the_key_is_required_and_named_by_the_schema_and_by_the_template():
    error = refused("core", "--set", "relay.enabled=true")
    assert "/relay/existingSecret" in error, error
    error = refused("core", "--set", "relay.enabled=true", "--skip-schema-validation")
    assert "relay.existingSecret is required" in error, error


# ---------------------------------------------------------------------------
# the data directory and the user
# ---------------------------------------------------------------------------


def test_one_user_the_images_owns_the_data_directory():
    relay = _relay()
    spec = pod_spec(relay)
    assert spec["securityContext"]["runAsUser"] == 10001
    assert spec["securityContext"]["runAsGroup"] == 10001
    assert spec["securityContext"]["fsGroup"] == 10001
    assert spec["securityContext"]["runAsNonRoot"] is True
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^USER 10001:10001$", text, re.M)
    for c in containers(relay):
        context = c["securityContext"]
        assert "runAsUser" not in context and "runAsGroup" not in context, c["name"]
        assert context["readOnlyRootFilesystem"] is True, c["name"]


def test_the_relay_uses_a_0700_directory_made_inside_the_volume():
    relay = _relay()
    mount = _dockerfile_env()["RELAY_DATA_DIR"]
    init = container(relay, "data-dir")
    serving = container(relay, "relay")
    data_dir = env_of(serving)["RELAY_DATA_DIR"]["value"]
    assert init["command"] == ["mkdir", "-p", "-m", "0700", data_dir]
    assert data_dir != mount and data_dir.startswith(mount + "/")
    for c in (init, serving):
        assert c["volumeMounts"] == [{"name": "data", "mountPath": mount}], c["name"]
    assert pod_spec(relay)["volumes"] == [{"name": "data", "emptyDir": {}}]


# ---------------------------------------------------------------------------
# probes, Service, scheduling
# ---------------------------------------------------------------------------


def test_ready_only_with_a_ruleset_and_live_while_it_serves():
    relay = container(_relay(), "relay")
    assert relay["readinessProbe"]["httpGet"]["path"] == "/health/ready"
    assert relay["livenessProbe"]["httpGet"]["path"] == "/health/live"
    assert relay["startupProbe"]["httpGet"]["path"] == "/health/live"
    port = _dockerfile_env()["RELAY_LISTEN"].rsplit(":", 1)[1]
    assert relay["ports"] == [
        {"name": "http", "containerPort": int(port), "protocol": "TCP"}
    ]
    for probe in ("readinessProbe", "livenessProbe", "startupProbe"):
        assert relay[probe]["httpGet"]["port"] == "http"
        assert "httpHeaders" not in relay[probe]["httpGet"], probe


def test_the_service_is_cluster_internal_and_the_ingress_does_not_route_to_it():
    docs = render("core", *RELAY_ON)
    service = one(docs, "Service", RELAY)
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["ports"] == [
        {"name": "http", "port": 8081, "targetPort": "http", "protocol": "TCP"}
    ]
    assert service["spec"]["selector"]["app.kubernetes.io/component"] == "relay"
    backends = {
        p["backend"]["service"]["name"]
        for d in docs
        if d["kind"] == "Ingress"
        for rule in d["spec"]["rules"]
        for p in rule["http"]["paths"]
    }
    assert backends == {f"{FULLNAME}-api", f"{FULLNAME}-web"}


def test_one_pod_by_default_rolled_with_no_gap():
    relay = _relay()
    assert relay["spec"]["replicas"] == 1
    assert relay["spec"]["strategy"] == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1},
    }
    resources = container(relay, "relay")["resources"]
    assert resources["limits"]["memory"] == "512Mi"


def test_it_mounts_no_token_and_runs_on_amd64_only():
    spec = pod_spec(_relay())
    assert spec["automountServiceAccountToken"] is False
    assert spec["nodeSelector"] == {"kubernetes.io/arch": "amd64"}


# ---------------------------------------------------------------------------
# the schema
# ---------------------------------------------------------------------------

REFUSALS = [
    ("unknown relay key", {"relay.replicas": 2}, "'replicas' not allowed"),
    ("relay enabled as a string", {"relay.enabled": "yes"}, "/relay/enabled"),
    ("zero relay replicas", {"relay.replicaCount": 0}, "/relay/replicaCount"),
    (
        "staleness under the refresh",
        {"relay.maxStaleSeconds": 10},
        "/relay/maxStaleSeconds",
    ),
    (
        "relay digest not sha256",
        {"image.relay.digest": "md5:abc"},
        "/image/relay/digest",
    ),
    ("unknown relay image key", {"image.relay.tag": "x"}, "'tag' not allowed"),
]


@pytest.mark.parametrize(
    "overrides, path",
    [(o, p) for _, o, p in REFUSALS],
    ids=[label for label, _, _ in REFUSALS],
)
def test_the_schema_refuses(overrides, path):
    error = refused("core", *_sets(overrides))
    assert "values don't meet the specifications of the schema" in error, error
    assert path in error, error
