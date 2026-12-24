"""The candidate gate's stack variables and stack.sh, with no stack: refusals happen before any socket.

``stack.sh``, ``reproduce.py`` and ``candidates.config.ts`` refuse to start
unless ``PLAYWRIGHT_API_URL``, ``PLAYWRIGHT_BASE_URL``, ``PLAYWRIGHT_PORT``
and ``POSTGRES_PORT`` are set, on loopback, and off the development ports
unless ``GITHUB_ACTIONS`` is exactly ``true``
(tests/personas/agent/stack_env.py; candidate-env.ts is the same rule for the
config, run on the same cases by frontend/src/tests/candidate-env.test.ts).

Here: the rule on every case of stack-env-cases.json; ``reproduce.py`` and
``stack.sh`` run as processes with the API URL unset, with it on
127.0.0.1:8000 and ``GITHUB_ACTIONS`` unset, and with ``DATABASE_URI`` or
``SQLALCHEMY_DATABASE_URI`` on 5432, each refused with nothing else started
(reproduce.py's sockets replaced by a trap, stack.sh's every tool replaced by
a recorder); stack.sh hands the API and the seed the database it checked and
the sign-in bypass off, whatever the environment or a checkout's ``.env.dev``
says; and stack.sh installs no operating-system package.

Reads files and starts short-lived local processes: no database, no network.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
AGENT = REPO_ROOT / "tests" / "personas" / "agent"
CASES = json.loads((AGENT / "stack-env-cases.json").read_text("utf-8"))

if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import stack_env  # the path is set first

pytestmark = pytest.mark.unit

#: The plants every component must refuse before any socket opens.
PLANTS = [
    pytest.param(
        {"PLAYWRIGHT_API_URL": None},
        "PLAYWRIGHT_API_URL is not set",
        id="api-url-unset",
    ),
    pytest.param(
        {"PLAYWRIGHT_API_URL": "http://127.0.0.1:8000"},
        "PLAYWRIGHT_API_URL port 8000 is a development port",
        id="api-url-on-8000",
    ),
    pytest.param(
        {
            "DATABASE_URI": "postgresql://postgres:postgres@127.0.0.1:5432/experimentation"
        },
        "DATABASE_URI port 5432 is not POSTGRES_PORT 57800",
        id="database-uri-on-5432",
    ),
    pytest.param(
        {
            "SQLALCHEMY_DATABASE_URI": "postgresql://postgres:postgres@localhost/experimentation"
        },
        "SQLALCHEMY_DATABASE_URI port 5432 is not POSTGRES_PORT 57800",
        id="sqlalchemy-database-uri-on-5432",
    ),
    pytest.param(
        {"POSTGRES_DB": "experimentation?port=5432"},
        "POSTGRES_DB is not a plain database name",
        id="database-name-with-a-query",
    ),
]


def case_env(changes: dict[str, Any]) -> dict[str, str]:
    env = dict(CASES["base"])
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


@pytest.mark.parametrize(
    "case", CASES["cases"], ids=[c["name"] for c in CASES["cases"]]
)
def test_the_rule_on_every_shared_case(case):
    assert stack_env.refusal(case_env(case["set"])) == case["refused"]


def test_the_typescript_rule_names_the_same_variables_and_ports():
    text = (AGENT / "candidate-env.ts").read_text("utf-8")
    ports = re.search(r"DEVELOPMENT_PORTS[^=]*= new Set\(\[([^\]]*)\]\)", text)
    assert ports, "candidate-env.ts: no DEVELOPMENT_PORTS"
    assert {int(p) for p in re.findall(r"[0-9]+", ports.group(1))} == set(
        stack_env.DEVELOPMENT_PORTS
    )
    required = re.search(r"REQUIRED = \[([^\]]*)\]", text)
    assert required and re.findall(r'"([A-Z_]+)"', required.group(1)) == list(
        stack_env.REQUIRED
    )
    urls = re.search(r"DATABASE_URLS = \[([^\]]*)\]", text)
    assert urls and re.findall(r'"([A-Z_]+)"', urls.group(1)) == list(
        stack_env.DATABASE_URLS
    )


def test_the_development_ports_are_the_ones_named():
    assert stack_env.DEVELOPMENT_PORTS == {
        5432,
        5433,
        6379,
        8000,
        3000,
        3001,
        3100,
        3200,
        3300,
    }


# ------------------------------------------------------------- as processes


def _process_env(
    changes: dict[str, Any], tmp_path: Path, path_dirs: list[Path]
) -> dict[str, str]:
    env = {
        "HOME": str(tmp_path),
        "PATH": os.pathsep.join([*map(str, path_dirs), "/usr/bin", "/bin"]),
        "LANG": "C",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.update(case_env(changes))
    for name in ("GITHUB_ACTIONS", "CI"):
        env.pop(name, None)
    return env


def _recorders(tmp_path: Path, names: list[str]) -> tuple[Path, Path]:
    """A directory of commands that each append their name and arguments to calls.log and fail."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    for name in names:
        tool = bin_dir / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\nexit 1\n', "utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    return bin_dir, calls


SESSION_FINDING = {
    "id": "F-1",
    "kind": "bug",
    "title": "a planted finding",
    "oracle_id": "probe.oracle",
    "oracle_kind": "api_state",
    "candidate": "1.candidate.ts",
    "expected": "3",
    "base_sha": "0" * 40,
    "failed_on_sha": "0" * 40,
}
SESSION_CANDIDATE = """\
import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("a planted candidate", async ({ developer }) => {
  await checkApiState(developer.api, "probe.oracle", { path: "/api/v1/experiments", pick: "length" }, 3);
});
"""

#: Run reproduce.py with every way to open a socket replaced by a trap.
NO_SOCKET = """\
import runpy, socket, sys
def trap(*args, **kwargs):
    sys.stderr.write("a socket was opened\\n")
    raise SystemExit(99)
socket.socket = trap
socket.create_connection = trap
socket.socketpair = trap
sys.argv = [sys.argv[1], *sys.argv[2:]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@pytest.mark.parametrize(("changes", "reason"), PLANTS)
def test_reproduce_refuses_before_any_socket_or_process(tmp_path, changes, reason):
    session = tmp_path / "session"
    (session / "findings").mkdir(parents=True)
    (session / "candidates").mkdir()
    (session / "findings" / "F-1.json").write_text(json.dumps(SESSION_FINDING), "utf-8")
    (session / "candidates" / "1.candidate.ts").write_text(SESSION_CANDIDATE, "utf-8")
    bin_dir, calls = _recorders(tmp_path, ["bash", "node", "npx", "curl", "psql"])
    out = tmp_path / "out"
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            NO_SOCKET,
            str(AGENT / "reproduce.py"),
            "--session",
            str(session),
            "--out",
            str(out),
        ],
        env=_process_env(changes, tmp_path, [bin_dir]),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stderr) == (
        2,
        f"reproduce.py: refused: {reason}\n",
    ), done
    assert not calls.exists(), calls.read_text("utf-8")
    assert not out.exists()


def test_reproduce_starts_the_stack_when_the_variables_are_good(tmp_path):
    """The unplanted case: the same command reaches stack.sh (here a recorder) and stops there."""
    session = tmp_path / "session"
    (session / "findings").mkdir(parents=True)
    (session / "candidates").mkdir()
    (session / "findings" / "F-1.json").write_text(json.dumps(SESSION_FINDING), "utf-8")
    (session / "candidates" / "1.candidate.ts").write_text(SESSION_CANDIDATE, "utf-8")
    bin_dir, calls = _recorders(tmp_path, ["bash"])
    done = subprocess.run(
        [
            sys.executable,
            str(AGENT / "reproduce.py"),
            "--session",
            str(session),
            "--out",
            str(tmp_path / "out"),
        ],
        env=_process_env({}, tmp_path, [bin_dir]),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2, done
    assert done.stdout.startswith("REFUSED TO START: "), done
    assert calls.read_text("utf-8").splitlines() == [f"bash {AGENT / 'stack.sh'} reset"]


#: A stand-in for node: records how the gate ran Playwright, then writes the
#: recorded red report and a helper's oracle log where the gate said to.
FAKE_NODE = """\
import json, os, sys
from pathlib import Path
record = Path(os.environ["FAKE_RECORD"])
stage = Path(os.environ["CANDIDATES_DIR"])
with record.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                             "stage": sorted(p.name for p in stage.iterdir())}) + "\\n")
Path(os.environ["CANDIDATE_REPORT"]).write_text(
    Path(os.environ["FAKE_REPORT"]).read_text("utf-8"), "utf-8")
lines = [
    {"id": "probe.ready", "kind": "api_state", "pass": True, "expected": "1",
     "actual": "1", "helper": "checkApiState", "auth": True},
    {"id": "shape.oracle", "kind": "api_state", "pass": False, "expected": "1",
     "actual": "2", "helper": "checkApiState", "auth": True},
]
Path(os.environ["PERSONAS_ORACLE_LOG"]).write_text(
    "".join(json.dumps(line) + "\\n" for line in lines), "utf-8")
"""


def test_the_gate_runs_each_staged_candidate_on_a_reset_stack_with_its_own_files(
    tmp_path,
):
    """reproduce.py as a process, with stack.sh and node stood in for: the order
    of resets, runs and health checks, the command, and the files it hands over."""
    session = tmp_path / "session"
    (session / "findings").mkdir(parents=True)
    (session / "candidates").mkdir()
    finding = {**SESSION_FINDING, "oracle_id": "shape.oracle"}
    (session / "findings" / "F-1.json").write_text(json.dumps(finding), "utf-8")
    (session / "candidates" / "1.candidate.ts").write_text(
        SESSION_CANDIDATE.replace("probe.oracle", "shape.oracle"), "utf-8"
    )
    (session / "candidates" / "2.candidate.ts").write_text(SESSION_CANDIDATE, "utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    bash = bin_dir / "bash"
    bash.write_text(f'#!/bin/sh\necho "bash $*" >> "{calls}"\nexit 0\n', "utf-8")
    node = bin_dir / "node"
    node.write_text(f"#!{sys.executable}\n{FAKE_NODE}", "utf-8")
    for tool in (bash, node):
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    env = _process_env({}, tmp_path, [bin_dir])
    env["FAKE_RECORD"] = str(tmp_path / "node.log")
    env["FAKE_REPORT"] = str(
        REPO_ROOT
        / "backend"
        / "tests"
        / "unit"
        / "personas"
        / "recorded"
        / "gate"
        / "oracle.json"
    )
    out = tmp_path / "out"
    done = subprocess.run(
        [
            sys.executable,
            str(AGENT / "reproduce.py"),
            "--session",
            str(session),
            "--out",
            str(out),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done
    assert (
        done.stdout.splitlines()[0]
        == "F-1: REPRODUCED: 2 of 2 red at ORACLE[shape.oracle]"
    )
    stack = f"bash {AGENT / 'stack.sh'}"
    assert calls.read_text("utf-8").splitlines() == [
        f"{stack} reset",
        f"{stack} health",
        f"{stack} reset",
        f"{stack} health",
    ]
    runs = [
        json.loads(ln) for ln in (tmp_path / "node.log").read_text("utf-8").splitlines()
    ]
    assert len(runs) == 2
    for run in runs:
        assert run["argv"][1:] == [
            "test",
            "--config",
            str(AGENT / "candidates.config.ts"),
            "--retries=0",
            "--workers=1",
        ]
        assert Path(run["cwd"]).resolve() == (REPO_ROOT / "frontend").resolve()
        assert run["stage"] == ["1.candidate.ts"]
    assert (out / "F-1" / "run1" / "report.json").is_file()
    assert (out / "F-1" / "run2" / "oracle-log.jsonl").is_file()


def _stack_sh(
    tmp_path: Path,
    changes: dict[str, Any],
    command: str = "up",
    api_running: bool = False,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    tools = [
        "curl",
        "node",
        "npx",
        "nohup",
        "psql",
        "pg_ctl",
        "uvicorn",
        "kill",
        "lsof",
        "nc",
    ]
    bin_dir, calls = _recorders(tmp_path, tools if api_running else [*tools, "ps"])
    if api_running:
        # A pid file, and a process table in which it is stack.sh's API.
        (tmp_path / "stack").mkdir()
        (tmp_path / "stack" / "api.pid").write_text("4242\n", "utf-8")
        ps = bin_dir / "ps"
        ps.write_text(
            "#!/bin/sh\n"
            f'echo "ps $*" >> "{calls}"\n'
            "echo 'python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 57801'\n",
            "utf-8",
        )
        ps.chmod(ps.stat().st_mode | stat.S_IXUSR)
    # The interpreter runs only the environment check, the address parse and
    # the database URL; anything after them (the database above all) is
    # recorded, with the database variables it was given, and fails.
    python = bin_dir / "python-recorder"
    python.write_text(
        "#!/bin/sh\n"
        f'echo "python $*" >> "{calls}"\n'
        'echo "$2 DATABASE_URI=${DATABASE_URI-} SQLALCHEMY_DATABASE_URI=${SQLALCHEMY_DATABASE_URI-}'
        f' DEV_AUTH_BYPASS=${{DEV_AUTH_BYPASS-}}" >> "{tmp_path / "database.log"}"\n'
        'case "$1" in\n'
        f'  */stack_env.py) exec "{sys.executable}" "$@" ;;\n'
        '  */stack_db.py) case "$2" in api-bind|database-uri)'
        f' exec "{sys.executable}" "$@" ;; esac ;;\n'
        "esac\n"
        "exit 1\n",
        "utf-8",
    )
    python.chmod(python.stat().st_mode | stat.S_IXUSR)
    env = _process_env(changes, tmp_path, [bin_dir])
    env["PYTHON"] = str(python)
    env["STACK_DIR"] = str(tmp_path / "stack")
    done = subprocess.run(
        ["bash", str(AGENT / "stack.sh"), command],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return done, calls.read_text("utf-8").splitlines() if calls.exists() else []


@pytest.mark.parametrize(("changes", "reason"), PLANTS)
@pytest.mark.parametrize("command", ["up", "reset", "health", "down"])
def test_stack_sh_refuses_before_anything_else_runs(tmp_path, changes, reason, command):
    done, calls = _stack_sh(tmp_path, changes, command)
    assert (done.returncode, done.stderr) == (2, f"stack.sh: refused: {reason}\n"), done
    assert calls == [f"python {AGENT / 'stack_env.py'} stack.sh"]
    assert not (tmp_path / "stack").exists()


def test_stack_sh_goes_on_when_the_variables_are_good(tmp_path):
    """The unplanted case: past the check, stack.sh reaches the API's address,
    the database URL and the export."""
    done, calls = _stack_sh(tmp_path, {}, "up")
    assert calls[:3] == [
        f"python {AGENT / 'stack_env.py'} stack.sh",
        f"python {AGENT / 'stack_db.py'} api-bind",
        f"python {AGENT / 'stack_db.py'} database-uri",
    ]
    assert done.returncode != 0
    assert done.stderr.splitlines()[-1].startswith("stack.sh: "), done


#: The database stack-env-cases.json's base names, as stack.sh hands it on.
CHECKED_DATABASE = "postgresql://postgres:postgres@127.0.0.1:57800/experimentation"


def _handed_on(tmp_path: Path, changes: dict[str, Any]) -> dict[str, str]:
    """The database variables stack.sh gives the Python it runs after its checks
    (here ``stack_db.py ready``, reached by ``health`` on a running API)."""
    done, _ = _stack_sh(tmp_path, changes, "health", api_running=True)
    lines = (tmp_path / "database.log").read_text("utf-8").splitlines()
    ready = [line.split(" ")[1:] for line in lines if line.startswith("ready ")]
    assert ready, (done, lines)
    return {
        name: value
        for name, _, value in (item.partition("=") for item in ready[0])
        if value
    }


def test_stack_sh_hands_on_the_checked_database_and_no_bypass(tmp_path):
    handed = _handed_on(
        tmp_path,
        {
            "DEV_AUTH_BYPASS": "true",
            # Accepted by the check (loopback, POSTGRES_PORT), and still replaced.
            "DATABASE_URI": "postgresql://other:other@localhost:57800/other",
        },
    )
    assert handed == {
        "DATABASE_URI": CHECKED_DATABASE,
        "SQLALCHEMY_DATABASE_URI": CHECKED_DATABASE,
        "DEV_AUTH_BYPASS": "false",
    }


#: A checkout's .env.dev naming the developer's own database, with the bypass on.
ENV_DEV = (
    "DATABASE_URI=postgresql://postgres:postgres@localhost:5432/experimentation\n"
    "SQLALCHEMY_DATABASE_URI=postgresql://postgres:postgres@localhost:5432/experimentation\n"
    "DEV_AUTH_BYPASS=true\n"
)

#: The database the seed and the API would use, and whether the bypass is on;
#: building the engine opens no connection.
RESOLVE = (
    "from backend.app.core.config import settings\n"
    "from backend.app.db.session import engine\n"
    "print(engine.url.host, engine.url.port, engine.url.database, settings.DEV_AUTH_BYPASS)\n"
)


@pytest.mark.parametrize(
    ("under_stack_sh", "expected"),
    [
        # The plant, alone: .env.dev is read, so the plant is live.
        (False, "localhost 5432 experimentation True"),
        (True, "127.0.0.1 57800 experimentation False"),
    ],
    ids=["env-dev-alone", "env-dev-under-stack-sh"],
)
def test_a_checkout_s_env_dev_cannot_move_the_database_or_turn_the_bypass_on(
    tmp_path, under_stack_sh, expected
):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".env.dev").write_text(ENV_DEV, "utf-8")
    # stack.sh's own exports, with the base case's database port.
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(REPO_ROOT),
        "ENVIRONMENT": "development",
        "AUTH_PROVIDER": "local",
        "POSTGRES_SERVER": "127.0.0.1",
        "POSTGRES_PORT": CASES["base"]["POSTGRES_PORT"],
        "POSTGRES_DB": "experimentation",
        "POSTGRES_SCHEMA": "experimentation",
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": "postgres",
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": "1",
    }
    if under_stack_sh:
        run = tmp_path / "run"
        run.mkdir()
        env.update(_handed_on(run, {}))
    done = subprocess.run(
        [sys.executable, "-c", RESOLVE],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == expected


# ------------------------------------------------------------- installs nothing

#: A token that installs an operating-system package or asks for root.
_FORBIDDEN = re.compile(
    r"\b(?:sudo|doas|apt-get|aptitude|apt|dpkg|yum|dnf|apk|brew|snap|pip3? install)\b"
    r"|--with-deps|\bplaywright\s+install(?:-deps)?\b|\binstall-deps\b"
)


def stack_problems(text: str) -> list[str]:
    return [f"stack.sh: forbidden {m.group(0)}" for m in _FORBIDDEN.finditer(text)]


def test_stack_sh_installs_no_package_and_asks_for_no_root():
    assert stack_problems((AGENT / "stack.sh").read_text("utf-8")) == []


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("sudo true", "stack.sh: forbidden sudo"),
        ("apt-get install -y libnss3", "stack.sh: forbidden apt-get"),
        ("apt install -y libnss3", "stack.sh: forbidden apt"),
        (
            "npx playwright install --with-deps chromium",
            "stack.sh: forbidden playwright install",
        ),
        (
            "(cd frontend && npx playwright install-deps)",
            "stack.sh: forbidden playwright install-deps",
        ),
        ("./install-deps.sh", "stack.sh: forbidden install-deps"),
    ],
)
def test_each_install_step_in_stack_sh_is_refused(line, expected):
    text = (
        (AGENT / "stack.sh")
        .read_text("utf-8")
        .replace("set -euo pipefail\n", f"set -euo pipefail\n{line}\n")
    )
    assert expected in stack_problems(text)
