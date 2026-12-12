"""``demo/quiet-local.sh`` stops the demo's live traffic and seeds ShopLab again.

``demo/setup-local.sh`` starts three traffic sources: the ShopLab and
StreamPulse traffic generators and the live event simulator. The script stops
each by its pid file, with ``demo/teardown-local.sh``'s check that the pid is
still the process setup-local.sh started, waits a bounded time, then looks for
each source's command line in the process table and fails, naming it, if one
is still running. Only then does it seed ShopLab again, without history and
with the same app key: an empty key stops it before the reset, a different one
after the seed.

The real script runs here in a temporary checkout, with a fake
``venv/bin/python`` that records its calls and plays the seed's part with the
key file, a ``python`` first on ``PATH`` that fails (the script must never
reach it), and stand-in sources whose command lines hold the real commands.
Local processes only, each one reaped as soon as it exits and killed at the
end.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
QUIET = REPO_ROOT / "demo" / "quiet-local.sh"
SETUP = REPO_ROOT / "demo" / "setup-local.sh"
TEARDOWN = REPO_ROOT / "demo" / "teardown-local.sh"

KEY = "eptk_shoplab_storefront_key_0123456789"
OTHER_KEY = "eptk_shoplab_another_key_9876543210"
#: The script's last line when it has done everything.
LAST_LINE = (
    "No live traffic is running, and ShopLab is seeded again without its history."
)
#: The three sources: pid file name, and the command line setup-local.sh runs.
SOURCES = {
    "shoplab-simulator": "demo/shoplab/simulator/traffic.py",
    "streampulse-simulator": "demo/streampulse/simulator/traffic.py",
    "simulator": "backend/scripts/simulate_live_events.py",
}
RESET = "backend/scripts/seed_shoplab.py --reset"
SEED = "backend/scripts/seed_shoplab.py --no-history"

#: The checkout's venv python: records each call and plays the seed's part
#: (the reset removes the key file; the seed writes the key it is given, or
#: QUIET_TEST_NEW_KEY when set, as a seed that made a new one would).
FAKE_VENV_PYTHON = """#!/bin/sh
printf '%s\\n' "$*" >> "$QUIET_TEST_CALLS"
case "$*" in
  "backend/scripts/seed_shoplab.py --reset")
    rm -f demo/shoplab/.api_key
    printf '%s\\n' 'Resetting ShopLab data...'
    ;;
  "backend/scripts/seed_shoplab.py --no-history")
    printf '%s\\n' "${QUIET_TEST_NEW_KEY:-$SHOPLAB_API_KEY}" > demo/shoplab/.api_key
    printf '%s\\n' 'ShopLab Seeding Complete!'
    ;;
  *)
    exit 2
    ;;
esac
"""
#: Any ``python`` or ``python3`` on PATH: the script must never call one.
BARE_PYTHON = """#!/bin/sh
printf '%s\\n' "$0 $*" >> "$QUIET_TEST_BARE"
exit 1
"""
#: A stand-in source: its command line ends with the real command, it says
#: when it is ready, and with IGNORE_TERM it outlives SIGTERM.
SOURCE = """
import os, signal, time
if os.environ.get("IGNORE_TERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(os.environ["READY"], "w").write("ready")
while True:
    time.sleep(0.2)
"""


class Checkout:
    """A temporary checkout holding the real script, and what it started."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.root = tmp_path / "repo"
        (self.root / "demo" / ".pids").mkdir(parents=True)
        (self.root / "demo" / "shoplab").mkdir()
        (self.root / "demo" / "quiet-local.sh").write_text(QUIET.read_text())
        (self.root / "demo" / "shoplab" / ".api_key").write_text(KEY + "\n")
        venv = self.root / "venv" / "bin"
        venv.mkdir(parents=True)
        _executable(venv / "python", FAKE_VENV_PYTHON)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        _executable(self.bin / "python", BARE_PYTHON)
        _executable(self.bin / "python3", BARE_PYTHON)
        self.calls = tmp_path / "calls.log"
        self.bare = tmp_path / "bare.log"
        self.started: List[subprocess.Popen] = []

    def source(self, command: str, ignore_term: bool = False) -> subprocess.Popen:
        """A process whose command line holds *command*, once it is ready."""
        ready = self.tmp / f"ready-{len(self.started)}"
        env = {"PATH": "/usr/bin:/bin", "READY": str(ready)}
        if ignore_term:
            env["IGNORE_TERM"] = "1"
        process = subprocess.Popen(
            [sys.executable, "-c", SOURCE, command, "--rate", "3"],
            env=env,
            start_new_session=True,
        )
        self.started.append(process)
        deadline = time.monotonic() + 10
        while not ready.exists():
            assert time.monotonic() < deadline, f"{command} never started"
            time.sleep(0.05)
        return process

    def pid_file(self, name: str, pid: int) -> None:
        (self.root / "demo" / ".pids" / f"{name}.pid").write_text(f"{pid}\n")

    def run(self, **extra: str) -> Tuple[int, str, str]:
        """The script from the checkout's root; each source is reaped as soon
        as it exits, so a stopped one is never left as a zombie in the scan."""
        env: Dict[str, str] = {
            "PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "HOME": str(self.tmp),
            "QUIET_TEST_CALLS": str(self.calls),
            "QUIET_TEST_BARE": str(self.bare),
            "QUIET_LOCAL_WAIT_SECONDS": "5",
            **extra,
        }
        script = subprocess.Popen(
            ["bash", str(self.root / "demo" / "quiet-local.sh")],
            cwd=self.tmp,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 60
        while script.poll() is None:
            for process in self.started:
                process.poll()
            assert time.monotonic() < deadline, "the script did not end"
            time.sleep(0.05)
        out, err = script.communicate()
        return script.returncode, out, err

    def seed_calls(self) -> List[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def bare_calls(self) -> List[str]:
        return self.bare.read_text().splitlines() if self.bare.exists() else []

    def key(self) -> Optional[str]:
        path = self.root / "demo" / "shoplab" / ".api_key"
        return path.read_text().strip() if path.exists() else None


def _executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


def _gone(process: subprocess.Popen, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return process.poll() is not None


@pytest.fixture
def checkout(tmp_path: Path):
    made = Checkout(tmp_path)
    yield made
    for process in made.started:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=10)


def _three(checkout: Checkout, **ignore: bool) -> Dict[str, subprocess.Popen]:
    running = {}
    for name, command in SOURCES.items():
        running[name] = checkout.source(command, ignore_term=ignore.get(name, False))
        checkout.pid_file(name, running[name].pid)
    return running


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
def test_it_stops_the_three_sources_and_seeds_shoplab_again(checkout):
    running = _three(checkout)
    code, out, err = checkout.run()
    assert code == 0, out + err
    for name, process in running.items():
        assert _gone(process), f"{name} is still running"
        assert f"Stopping {name} (PID {process.pid})." in out
    assert checkout.seed_calls() == [RESET, SEED]
    assert checkout.key() == KEY
    assert out.splitlines()[-1] == LAST_LINE
    assert checkout.bare_calls() == [], "a bare python was called"
    assert KEY not in out + err, "the key was printed"


def test_with_nothing_running_it_only_seeds_shoplab_again(checkout):
    gone = subprocess.Popen(["true"])
    gone.wait(timeout=10)
    checkout.pid_file("simulator", gone.pid)
    code, out, err = checkout.run()
    assert code == 0, out + err
    assert "shoplab-simulator: no pid file; nothing to stop." in out
    assert "simulator: not running." in out
    assert checkout.seed_calls() == [RESET, SEED]
    assert out.splitlines()[-1] == LAST_LINE


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_a_pid_file_naming_another_process_leaves_it_running(checkout, name):
    """The pid file holds the pid of a process setup-local.sh did not start:
    it survives, and with no source running the script goes on."""
    other = checkout.source("an/unrelated/program.py")
    checkout.pid_file(name, other.pid)
    code, out, err = checkout.run()
    assert code == 0, out + err
    assert (
        f"{name} (PID {other.pid}) is not the process setup-local.sh started;"
        " leaving it running."
    ) in out
    assert other.poll() is None, "the unrelated process was stopped"
    assert checkout.seed_calls() == [RESET, SEED]


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_a_source_that_ignores_sigterm_fails_it_by_name(checkout, name):
    """The plant: a source outlives the stop. The script fails, naming its
    command, and seeds nothing."""
    running = _three(checkout, **{name: True})
    code, out, err = checkout.run(QUIET_LOCAL_WAIT_SECONDS="2")
    assert code == 1, out + err
    assert f"quiet-local: still running: {SOURCES[name]}" in err
    assert running[name].poll() is None
    assert checkout.seed_calls() == []
    assert LAST_LINE not in out


def test_a_source_with_no_pid_file_is_found_by_its_command_line(checkout):
    stray = checkout.source(SOURCES["streampulse-simulator"])
    code, out, err = checkout.run(QUIET_LOCAL_WAIT_SECONDS="1")
    assert code == 1, out + err
    assert "quiet-local: still running: demo/streampulse/simulator/traffic.py" in err
    assert stray.poll() is None, "a process with no pid file was stopped"
    assert checkout.seed_calls() == []


# ---------------------------------------------------------------------------
# The key guards
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("content", ["", "\n"], ids=["empty", "blank-line"])
def test_an_empty_key_stops_it_before_the_reset(checkout, content):
    (checkout.root / "demo" / "shoplab" / ".api_key").write_text(content)
    code, out, err = checkout.run()
    assert code != 0, out + err
    assert checkout.seed_calls() == [], "the reset ran with no key"
    assert LAST_LINE not in out


def test_a_missing_key_file_stops_it_before_the_reset(checkout):
    (checkout.root / "demo" / "shoplab" / ".api_key").unlink()
    code, out, err = checkout.run()
    assert code != 0, out + err
    assert checkout.seed_calls() == []


def test_a_key_the_seed_changed_fails_it_after_the_seed(checkout):
    code, out, err = checkout.run(QUIET_TEST_NEW_KEY=OTHER_KEY)
    assert code != 0, out + err
    assert checkout.seed_calls() == [RESET, SEED]
    assert LAST_LINE not in out
    assert KEY not in out + err and OTHER_KEY not in out + err


# ---------------------------------------------------------------------------
# The venv's python, and nothing else
# ---------------------------------------------------------------------------
def test_a_missing_venv_python_is_refused_before_anything_is_stopped(checkout):
    running = _three(checkout)
    (checkout.root / "venv" / "bin" / "python").unlink()
    code, out, err = checkout.run()
    assert code == 1, out + err
    assert "venv/bin/python is missing; run ./demo/setup-local.sh first." in err
    assert all(p.poll() is None for p in running.values()), "a source was stopped"
    assert checkout.bare_calls() == []


def _code_lines(path: Path) -> List[str]:
    return [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_every_python_call_is_the_venvs():
    """A later shell need not have the venv active, and the runner's own
    python has none of the seed's packages."""
    bare = [
        line
        for line in _code_lines(QUIET)
        if re.search(r"(^|[\s;|&(\"'])python3?(\s|$)", line)
    ]
    assert bare == []
    calls = [line.strip() for line in _code_lines(QUIET) if "seed_shoplab.py" in line]
    assert calls == [
        '"$PYTHON" backend/scripts/seed_shoplab.py --reset',
        '"$PYTHON" backend/scripts/seed_shoplab.py --no-history',
    ]
    assert 'PYTHON="$REPO_ROOT/venv/bin/python"' in QUIET.read_text()


def test_the_key_guards_are_in_order_around_the_reseed():
    lines = [line.strip() for line in _code_lines(QUIET)]
    start = lines.index('SHOPLAB_API_KEY="$(cat demo/shoplab/.api_key)"')
    assert lines[start : start + 6] == [
        'SHOPLAB_API_KEY="$(cat demo/shoplab/.api_key)"',
        "export SHOPLAB_API_KEY",
        'test -n "$SHOPLAB_API_KEY" || exit 1',
        '"$PYTHON" backend/scripts/seed_shoplab.py --reset',
        '"$PYTHON" backend/scripts/seed_shoplab.py --no-history',
        'test "$(cat demo/shoplab/.api_key)" = "$SHOPLAB_API_KEY" || exit 1',
    ]
    assert lines[-1] == f"printf '%s\\n' \"{LAST_LINE}\""


def test_it_prints_no_value_of_its_own():
    """The key is read into a variable and compared, never shown: no echo,
    trace, environment dump, tee or verbose flag anywhere in the script."""
    found = [
        line.strip()
        for line in _code_lines(QUIET)
        if re.search(
            r"(^|[\s;|&(])(echo|set -x|set -o xtrace|env|printenv|tee|declare -p)\b"
            r"|\s(-v|--verbose)(\s|$)",
            line,
        )
    ]
    assert found == []
    shown = [
        line
        for line in _code_lines(QUIET)
        if "SHOPLAB_API_KEY" in line and re.search(r"\bprintf\b", line)
    ]
    assert shown == []


# ---------------------------------------------------------------------------
# Its lists against setup-local.sh and teardown-local.sh
# ---------------------------------------------------------------------------
def _array(name: str) -> List[str]:
    text = QUIET.read_text(encoding="utf-8")
    found = re.search(rf"^{name}=\(\n(.*?)\n\)", text, re.S | re.M)
    assert found, f"no {name} array"
    return re.findall(r'"([^"]+)"', found.group(1))


def test_the_check_list_is_setup_locals_traffic_commands():
    """Every ``nohup python <script>`` setup-local.sh runs is a traffic source
    (the API runs as ``python -m uvicorn``, the apps under npm)."""
    started = re.findall(
        r"^\s*nohup python ([\w./-]+\.py)\b", SETUP.read_text(encoding="utf-8"), re.M
    )
    assert len(started) == 3, started
    assert sorted(_array("CHECK")) == sorted(started)


def test_the_stop_list_is_the_three_sources_by_teardowns_names():
    """Exactly the three sources' pid files, each with what teardown-local.sh
    expects under that name: never a web app's, which the demo still needs."""
    stop = dict(entry.split(" ", 1) for entry in _array("STOP"))
    assert stop == SOURCES
    teardown = dict(
        re.findall(
            r"^\s*([a-z-]+)\) printf '%s' '([^']+)' ;;$",
            TEARDOWN.read_text(encoding="utf-8"),
            re.M,
        )
    )
    for name, command in stop.items():
        assert teardown[name] == command, name
    assert sorted(stop.values()) == sorted(_array("CHECK"))
