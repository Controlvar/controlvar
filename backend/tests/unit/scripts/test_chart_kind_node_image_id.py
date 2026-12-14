"""chart-kind compares each pod's imageID with the ID kind's node gave the image.

``scripts/chart_kind.sh`` asserts that the api and web pods run the images
this job loaded, not a registry's (``assert_images``).  It recorded the
expected IDs with ``docker image inspect --format '{{.Id}}'`` on the host.
With Docker's classic image store that is the image's config digest, which
is also what the kind node's runtime, and so a pod's ``imageID``, reports.
With the containerd image store (Docker 29.4.2 on the ubuntu-26.04 runner) it
is a different digest: from 2026-10-29 every chart-kind job on main read its
own pods as "runs sha256:..., not the image this job built" (#1434).

Now ``load``, ``upgrade-next`` and ``upgrade-previous`` also record the ID the
node gives each image right after ``kind load`` (``node_image_id``: ``crictl
inspecti`` in the node, the first repo digest if there is one, else the image
ID), as ``api_node=``/``web_node=``, and ``assert_images`` compares with those.
The host IDs stay as ``api=``/``web=``: ``upgrade-previous`` reads this PR's
revisions through ``api=`` with ``docker``, which accepts the host's ID.

``kind load`` returns once the node has imported the image, but crictl reads
the runtime's own image list, which containerd updates a moment later: on
2026-12-14 two attempts of one pull request's core job each found no image
on the node straight after a load that had succeeded.  So the read waits up
to ``NODE_IMAGE_WAIT`` seconds (30), loads the image once more if the node
still has none, reads again, and prints what the node holds before giving up.

Run as shell, the script's own functions extracted, with ``docker``, ``kind``,
``kubectl`` and ``sleep`` stubbed: no cluster.  The cluster job is the real
gate.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import textwrap

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

ROOT = pathlib.Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "chart_kind.sh"

API = "ghcr.io/example/api"
WEB = "ghcr.io/example/web"
HOST_API = "sha256:" + "a" * 64
HOST_WEB = "sha256:" + "b" * 64
NODE_API = "sha256:" + "c" * 64
NODE_WEB = "sha256:" + "d" * 64
OTHER = "sha256:" + "e" * 64

#: The functions each harness extracts: the read, and the load that uses it.
READ = ("node_image_id", "node_image_read")
LOAD = ("app_version", *READ, "do_load")
#: crictl's reads in one wait: at 0, 2, ..., 30 seconds.
READS_PER_WAIT = 16


def _function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"(?m)^{name}\(\) {{ .*}}\n", text) or re.search(
        rf"(?ms)^{name}\(\) {{\n.*?^}}\n", text
    )
    assert match, f"{name}() not found in {SCRIPT}"
    return match.group(0)


def _harness(*functions: str, call: str) -> str:
    parts = [
        "set -euo pipefail",
        "PROFILE=core",
        'WORK="$TMPDIR/work"',
        'CHART_DIR="$TMPDIR/chart"',
        "CLUSTER=chart-kind",
        f"API_REPO={API}",
        f"WEB_REPO={WEB}",
    ]
    parts += [_function(f) for f in ("say", "fail", *functions)]
    return "\n".join(parts) + "\n" + call + "\n"


def _stub(bindir: pathlib.Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> tuple[pathlib.Path, dict[str, str]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "work").mkdir()
    (tmp_path / "chart").mkdir()
    (tmp_path / "chart" / "Chart.yaml").write_text(
        'name: chart\nappVersion: "0.37.0"\n', encoding="utf-8"
    )
    # docker: `image inspect` answers the host's ID for the ref; `exec` is the
    # node's crictl, answering $NODE_JSON_<API|WEB> (empty: no such image).
    # Its first $NODE_LATE_<API|WEB> reads find nothing, and with
    # $NODE_AFTER_RELOAD=<API|WEB> it finds nothing until `kind load` has
    # named that image. Other execs in the node (ctr, journalctl) answer empty.
    _stub(
        bindir,
        "docker",
        f"""\
        printf 'docker %s\\n' "$*" >>"$LOG"
        ref="${{@: -1}}"
        case "$1 $2" in
            "image inspect")
                case "$ref" in {API}:*) echo {HOST_API} ;; {WEB}:*) echo {HOST_WEB} ;; esac ;;
            "exec chart-kind-control-plane")
                case "$ref" in
                    {API}:*) key=API; json="$NODE_JSON_API" ;;
                    {WEB}:*) key=WEB; json="$NODE_JSON_WEB" ;;
                    *) exit 0 ;;
                esac
                n=$(( $(cat "$TMPDIR/reads_$key" 2>/dev/null || echo 0) + 1 ))
                echo "$n" >"$TMPDIR/reads_$key"
                late="NODE_LATE_$key"
                [ "$n" -gt "${{!late:-0}}" ] || exit 1
                if [ "${{NODE_AFTER_RELOAD:-}}" = "$key" ] && [ ! -e "$TMPDIR/loaded_$key" ]; then
                    exit 1
                fi
                [ -n "$json" ] || exit 1
                printf '%s\\n' "$json" ;;
        esac
        """,
    )
    _stub(
        bindir,
        "kind",
        f"""\
        printf 'kind %s\\n' "$*" >>"$LOG"
        # Real kind prints its progress on standard output.
        echo "Image: \\"${{@: -1}}\\" not yet present on node, loading..."
        for arg in "$@"; do
            case "$arg" in {API}:*) : >"$TMPDIR/loaded_API" ;; {WEB}:*) : >"$TMPDIR/loaded_WEB" ;; esac
        done
        """,
    )
    _stub(bindir, "sleep", 'printf \'sleep %s\\n\' "$*" >>"$LOG"\n')
    # kubectl: the pods' "<image> <imageID>" lines, from $PODS.
    _stub(bindir, "kubectl", "printf '%s' \"$PODS\"\n")
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "LOG": str(tmp_path / "calls.log"),
        "API_IMAGE": "local/api:pr",
        "WEB_IMAGE": "local/web:pr",
        "NODE_JSON_API": f'{{"status": {{"id": "{NODE_API}", "repoDigests": []}}}}',
        "NODE_JSON_WEB": f'{{"status": {{"id": "{NODE_WEB}", "repoDigests": []}}}}',
        "PODS": "",
    }
    return tmp_path, env


def _run(script: str, cwd: pathlib.Path, env: dict[str, str]):
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    log = pathlib.Path(env["LOG"])
    return result, log.read_text(encoding="utf-8") if log.exists() else ""


def _images(tmp: pathlib.Path) -> pathlib.Path:
    path = tmp / "work" / "images.txt"
    path.write_text(
        f"api={HOST_API}\nweb={HOST_WEB}\napi_repo={API}\nweb_repo={WEB}\n"
        f"api_node={NODE_API}\nweb_node={NODE_WEB}\n",
        encoding="utf-8",
    )
    return path


def _pods(api_id: str, web_id: str) -> str:
    return (
        f"{API}:core-0.37.0 {api_id}\n"
        f"{API}:core-0.37.0 {api_id}\n"
        f"{WEB}:core-0.37.0 {web_id}\n"
    )


def test_pods_running_the_loaded_images_pass_when_the_host_ids_differ(sandbox):
    # The containerd-image-store case: the host's IDs are not the node's. The
    # old comparison with api=/web= failed here on every run (#1434).
    tmp, env = sandbox
    _images(tmp)
    env["PODS"] = _pods(NODE_API, NODE_WEB)
    result, _ = _run(_harness("assert_images", call="assert_images ns"), tmp, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "every api/web container runs this job's images" in result.stdout


@pytest.mark.parametrize(
    ("api_id", "web_id", "image"),
    [
        (OTHER, NODE_WEB, f"{API}:core-0.37.0 runs {OTHER}"),
        (NODE_API, OTHER, f"{WEB}:core-0.37.0 runs {OTHER}"),
        # The host's ID is not the loaded image as the node knows it.
        (HOST_API, NODE_WEB, f"{API}:core-0.37.0 runs {HOST_API}"),
    ],
)
def test_a_pod_running_any_other_image_fails(sandbox, api_id, web_id, image):
    tmp, env = sandbox
    _images(tmp)
    env["PODS"] = _pods(api_id, web_id)
    result, _ = _run(_harness("assert_images", call="assert_images ns"), tmp, env)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"::error::{image}, not the image this job built" in result.stdout


def test_images_without_node_ids_fail_closed(sandbox):
    tmp, env = sandbox
    (tmp / "work" / "images.txt").write_text(
        f"api={HOST_API}\nweb={HOST_WEB}\napi_repo={API}\nweb_repo={WEB}\n",
        encoding="utf-8",
    )
    env["PODS"] = _pods(HOST_API, HOST_WEB)
    result, _ = _run(_harness("assert_images", call="assert_images ns"), tmp, env)
    assert result.returncode != 0
    assert "no api_node image id" in result.stderr


def test_load_records_the_node_ids_after_loading(sandbox):
    tmp, env = sandbox
    result, log = _run(_harness(*LOAD, call="do_load"), tmp, env)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = (tmp / "work" / "images.txt").read_text(encoding="utf-8").splitlines()
    assert lines == [
        f"api={HOST_API}",
        f"web={HOST_WEB}",
        f"api_repo={API}",
        f"web_repo={WEB}",
        f"api_node={NODE_API}",
        f"web_node={NODE_WEB}",
    ]
    calls = log.splitlines()
    load = calls.index(
        f"kind load docker-image --name chart-kind {API}:core-0.37.0 {WEB}:core-0.37.0"
    )
    read = calls.index(
        f"docker exec chart-kind-control-plane crictl inspecti -o json {API}:core-0.37.0"
    )
    assert load < read, log


def test_the_node_id_is_the_first_repo_digest_when_there_is_one(sandbox):
    tmp, env = sandbox
    digest = f"{API}@sha256:" + "f" * 64
    env["NODE_JSON_API"] = (
        f'{{"status": {{"id": "{NODE_API}", "repoDigests": ["{digest}", "x"]}}}}'
    )
    result, _ = _run(_harness(*READ, call=f"node_image_id {API}:core-0.37.0"), tmp, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == digest + "\n"


def test_load_fails_closed_when_the_node_has_no_such_image(sandbox):
    # A reference the node never holds still fails, after the waits and the
    # one extra load, and the job's log says what the node does hold.
    tmp, env = sandbox
    env["NODE_JSON_WEB"] = ""
    result, log = _run(_harness(*LOAD, call="do_load"), tmp, env)
    assert result.returncode != 0
    assert f"no image id on the kind node for {WEB}:core-0.37.0" in result.stderr
    assert not (tmp / "work" / "images.txt").exists()
    calls = log.splitlines()
    web_read = f"docker exec chart-kind-control-plane crictl inspecti -o json {WEB}:core-0.37.0"
    assert calls.count(web_read) == 2 * READS_PER_WAIT, log
    assert (
        calls.count(f"kind load docker-image --name chart-kind {WEB}:core-0.37.0") == 1
    )
    assert "docker exec chart-kind-control-plane ctr -n k8s.io images ls -q" in calls
    assert f"the kind node still has no image {WEB}:core-0.37.0" in result.stderr


def test_an_image_the_node_lists_late_is_read_without_a_second_load(sandbox):
    # The race of 2026-12-14: the load succeeded, the first reads found nothing.
    tmp, env = sandbox
    env["NODE_LATE_API"] = "3"
    result, log = _run(
        _harness(*READ, call=f"node_image_id {API}:core-0.37.0"), tmp, env
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == NODE_API + "\n"
    calls = log.splitlines()
    assert (
        calls.count(
            f"docker exec chart-kind-control-plane crictl inspecti -o json {API}:core-0.37.0"
        )
        == 4
    )
    assert calls.count("sleep 2") == 3
    assert not any(c.startswith("kind load") for c in calls), log


def test_an_image_still_missing_after_the_wait_is_loaded_once_more(sandbox):
    tmp, env = sandbox
    env["NODE_AFTER_RELOAD"] = "API"
    result, log = _run(
        _harness(*READ, call=f"node_image_id {API}:core-0.37.0"), tmp, env
    )
    assert result.returncode == 0, result.stderr
    # Only the ID on standard output: the caller reads it as the ID.
    assert result.stdout == NODE_API + "\n"
    calls = log.splitlines()
    reload = calls.index(f"kind load docker-image --name chart-kind {API}:core-0.37.0")
    read = f"docker exec chart-kind-control-plane crictl inspecti -o json {API}:core-0.37.0"
    assert calls[:reload].count(read) == READS_PER_WAIT, log
    assert calls[reload + 1 :].count(read) == 1, log
    assert (
        f"the kind node has no image {API}:core-0.37.0 yet: loading it once more"
        in result.stderr
    )


def test_the_wait_is_bounded_by_node_image_wait(sandbox):
    tmp, env = sandbox
    env["NODE_JSON_API"] = ""
    env["NODE_IMAGE_WAIT"] = "4"
    result, log = _run(
        _harness(*READ, call=f"node_image_id {API}:core-0.37.0"), tmp, env
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    read = f"docker exec chart-kind-control-plane crictl inspecti -o json {API}:core-0.37.0"
    # Reads at 0, 2 and 4 seconds, twice: before and after the extra load.
    assert log.splitlines().count(read) == 6, log
