"""chart-kind's kind cluster takes a free host port for the Ingress's 443 on CI.

Some GitHub-hosted runners already hold host port 443 when a job starts, and
``kind create cluster`` then fails at ``docker run`` binding it (#2637).
Nothing in the job sends HTTPS through the Ingress, so the workflow passes
``KIND_HTTPS_PORT=free`` and ``do_cluster`` maps 443 to the first free host
port from 8443 (``free_host_port``). Host port 80 stays: the guide's
first-admin block reaches ``$PUBLIC_BASE_URL``, which carries no port. Run by
hand, with ``KIND_HTTPS_PORT`` unset, the cluster maps 80 and 443 as before.

Run as shell, the script's own functions extracted, with ``kind``,
``kubectl``, ``curl`` and ``sudo`` stubbed: no Docker and no cluster. The
chart-kind job is the real gate.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import socket
import subprocess
import sys
import textwrap
from typing import Dict, Iterator, Tuple

import pytest

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "chart_kind.sh"
MANIFEST = b"ingress-nginx manifest\n"


def _function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"(?m)^{name}\(\) {{ .*}}\n", text) or re.search(
        rf"(?ms)^{name}\(\) {{\n.*?^}}\n", text
    )
    assert match, f"{name}() not found in {SCRIPT}"
    return match.group(0)


def _harness(call: str) -> str:
    parts = [
        "set -euo pipefail",
        'WORK="$TMPDIR/work"',
        "CLUSTER=chart-kind",
        "KIND_NODE_IMAGE=kindest/node:test",
        "INGRESS_NGINX_MANIFEST_URL=https://example.invalid/deploy.yaml",
        f"INGRESS_NGINX_MANIFEST_SHA256={hashlib.sha256(MANIFEST).hexdigest()}",
    ]
    functions = ("say", "fail", "sha256_of", "free_host_port", "listeners")
    parts += [_function(f) for f in (*functions, "do_cluster")]
    return "\n".join(parts) + "\n" + call + "\n"


def _stub(bindir: pathlib.Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> Iterator[Tuple[pathlib.Path, Dict[str, str]]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "work").mkdir()
    # kind: keeps the config it was given, exits $KIND_RC. curl: writes the
    # manifest to its -o file. sudo: logs what it was asked to run.
    _stub(
        bindir,
        "kind",
        """\
        printf 'kind %s\\n' "$*" >>"$LOG"
        while [ $# -gt 0 ]; do
            if [ "$1" = --config ]; then cp "$2" "$TMPDIR/kind-config.yaml"; fi
            shift
        done
        exit "${KIND_RC:-0}"
        """,
    )
    _stub(bindir, "kubectl", 'printf "kubectl %s\\n" "$*" >>"$LOG"\n')
    _stub(
        bindir,
        "curl",
        f"""\
        while [ $# -gt 0 ]; do
            if [ "$1" = -o ]; then printf '{MANIFEST.decode().strip()}\\n' >"$2"; fi
            shift
        done
        """,
    )
    _stub(bindir, "sudo", 'printf "sudo %s\\n" "$*" >>"$LOG"\n')
    (bindir / "python3").symlink_to(sys.executable)
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "TMPDIR": str(tmp_path),
        "LOG": str(tmp_path / "calls.log"),
    }
    yield tmp_path, env


def _run(
    sandbox: Tuple[pathlib.Path, Dict[str, str]], call: str, **extra: str
) -> subprocess.CompletedProcess:
    _, env = sandbox
    return subprocess.run(
        ["bash", "-c", _harness(call)],
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _host_ports(tmp_path: pathlib.Path) -> Dict[int, int]:
    """containerPort -> hostPort, from the config kind was given."""
    text = (tmp_path / "kind-config.yaml").read_text(encoding="utf-8")
    pairs = re.findall(r"containerPort: (\d+)\n\s+hostPort: (\d+)", text)
    return {int(c): int(h) for c, h in pairs}


def test_free_host_port_skips_a_port_that_is_listened_on(sandbox):
    """The chooser never returns a port something holds: with a listener on
    the first port it would try, it answers a later one."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        result = _run(sandbox, f"free_host_port {port}")
    assert result.returncode == 0, result.stderr
    chosen = int(result.stdout.strip())
    assert chosen != port
    assert port < chosen < port + 100


def test_by_hand_the_ingress_keeps_host_ports_80_and_443(sandbox):
    result = _run(sandbox, "do_cluster")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _host_ports(sandbox[0]) == {80: 80, 443: 443}


def test_free_maps_443_to_a_free_port_from_8443_and_keeps_80(sandbox):
    result = _run(sandbox, "do_cluster", KIND_HTTPS_PORT="free")
    assert result.returncode == 0, result.stdout + result.stderr
    ports = _host_ports(sandbox[0])
    assert ports[80] == 80
    assert 8443 <= ports[443] < 8543
    assert f"host port 80 (http) and {ports[443]} (https)" in result.stdout


def test_a_failed_cluster_names_what_holds_its_ports(sandbox):
    """kind cannot bind: the phase prints what listens on 80 and the port it
    asked for, then fails naming both."""
    result = _run(sandbox, "do_cluster", KIND_HTTPS_PORT="9443", KIND_RC="1")
    assert result.returncode == 1
    calls = (sandbox[0] / "calls.log").read_text(encoding="utf-8").splitlines()
    assert "sudo -n ss -ltnp ( sport = :80 or sport = :443 )" in calls
    assert "sudo -n ss -ltnp ( sport = :80 or sport = :9443 )" in calls
    assert not any(c.startswith("kubectl") for c in calls), calls
    assert "::error::kind create cluster failed" in result.stdout
