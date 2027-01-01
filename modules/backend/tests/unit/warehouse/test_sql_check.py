"""The process that checks a metric's SQL, and the API's side of it.

The checks themselves are tested in ``test_sql_gate.py``.  macOS refuses to set a
memory limit, so its two tests are skipped on a Mac, but never where ``CI`` is set.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import pytest
import yaml
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from modules.backend.app.core import warehouse_sql_check as check
from modules.backend.app.core import warehouse_sql_child as child
from modules.backend.app.core import warehouse_sql_gate as gate
from modules.backend.app.core.warehouse_sql_types import (
    CHECK_FAILURES,
    EXIT_OUT_OF_MEMORY,
    REFUSALS,
    CheckedMetricSql,
    MetricSqlRefused,
    SqlCheckFailed,
)
from modules.backend.tests.unit.warehouse.sql_gate_cases import (
    ACCEPTED,
    ACCEPTED_CONTROLS,
    REFUSED,
    metric,
)

pytestmark = pytest.mark.unit

DIALECT = {"dialect": "bigquery", "metric_type": "mean"}
ROOT = Path(check.__file__).parents[4]
PROOF = ROOT / "tests" / "warehouse" / "sql_child_proof.py"
proof = SimpleNamespace(**runpy.run_path(str(PROOF)))

linux_only = pytest.mark.skipif(
    sys.platform == "darwin" and not os.environ.get("CI"),
    reason="macOS refuses to set a memory limit",
)


def script(source: str, *arguments: str) -> tuple[str, ...]:
    """The command of a child that only runs ``source``."""
    return (sys.executable, "-c", "import os, signal, sys, time\n" + source, *arguments)


def run(
    checker: check.SqlChecker,
    sql: str = metric(),
    user_id: str = "u",
    session: Session | None = None,
    stored: bool = False,
) -> CheckedMetricSql:
    return checker.check(
        sql, "bigquery", "mean", user_id=user_id, session=session, stored=stored
    )


def failure(call: Callable[[], object]) -> str:
    with pytest.raises(SqlCheckFailed) as failed:
        call()
    assert (failed.value.status, str(failed.value)) == CHECK_FAILURES[failed.value.code]
    assert failed.value.__cause__ is failed.value.__context__ is None
    return failed.value.code


def cpu_used(checker: check.SqlChecker) -> float:
    return checker._used[-1][2]


def test_what_a_caller_is_told():
    assert CHECK_FAILURES == {
        "sql_check_stopped": (
            422,
            "This SQL takes too long to check. Simplify it, or put part of it in a view.",
        ),
        "sql_check_busy": (503, "Controlvar is busy checking other SQL. Try again."),
        "sql_check_allowance": (
            429,
            "You have used your SQL checking time. Try again in a few minutes.",
        ),
        "internal": (500, "The SQL could not be checked."),
    }


def same(sql: str, metric_type: str, operation: str = "check") -> None:
    """What the gate answers comes back whole from the child's JSON."""
    request = {"operation": operation, "sql": sql, "dialect": "bigquery"}
    request = json.loads(json.dumps({**request, "metric_type": metric_type}))
    read = check._read_answer(json.dumps(child.answer(request)).encode(), "bigquery")
    try:
        assert read == child.OPERATIONS[operation](sql, "bigquery", metric_type)
    except MetricSqlRefused as refused:
        assert isinstance(read, MetricSqlRefused)
        assert (str(read), vars(read)) == (str(refused), vars(refused))


def test_every_case_is_answered_the_same():
    for case in ACCEPTED + ACCEPTED_CONTROLS + REFUSED:
        same(case.sql, getattr(case, "metric_type", "mean"))
    same(metric("a  + b"), "mean", "recheck")
    same(metric("\ud800"), "mean")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(gate, "sqlglot", None)
        request = {"operation": "check", "sql": "x"} | DIALECT
        assert child.answer(request) == {"internal": True}
    assert check._read_answer(b'{"internal": true}', "bigquery") is None


ANSWER = child.answer({"operation": "check", "sql": metric()} | DIALECT)["checked"]
REFUSAL = {"reason": "empty", "sentence": REFUSALS["empty"]}


def test_an_answer_the_gate_cannot_give_is_none():
    for said, whole in (
        ({"checked": ANSWER}, True),
        ({"checked": ANSWER | {"gate_version": 2}}, False),
        ({"checked": ANSWER | {"tables": [["a", 1]]}}, False),
        ({"checked": ANSWER | {"tables": ["abc"]}}, False),
        ({"refused": REFUSAL}, True),
        ({"refused": REFUSAL | {"sentence": "zq"}}, False),
    ):
        read = check._read_answer(json.dumps(said).encode(), "bigquery")
        assert (read is not None) == whole, said
    assert check._read_answer(b"[" * 100_000, "bigquery") is None


def test_a_real_child_answers():
    checker = check.SqlChecker()
    checked = run(checker)
    assert checked == gate.check_metric_sql(metric(), "bigquery", "mean")
    assert run(checker, checked.normalized, stored=True) == checked
    for sql, stored, reason in (
        (metric("evil(a)"), False, "function_not_allowed"),
        (metric("a  + b"), True, "written_differently"),
        ("\ud800", False, "character_not_allowed"),
        # Larger than a pipe holds, and one character over each limit.
        ("\U0001f600" * 50_000, False, "too_long"),
        (" " * 60_001, True, "too_long"),
    ):
        with pytest.raises(MetricSqlRefused) as refused:
            run(checker, sql, stored=stored)
        assert refused.value.reason == reason
    assert run(checker, metric().ljust(20_000)) == checked


def report() -> dict:
    return json.loads(check._run_child(proof.stand_in("report"), proof.REQUEST).output)


def test_the_child_limits_itself(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "zq_secret")
    monkeypatch.setenv("POSTGRES_PASSWORD", "zq_secret")
    seen = report()
    assert seen["RLIMIT_CPU"] == [5, 6]
    assert seen["RLIMIT_CORE"] == [0, 0]
    assert seen["nice"] >= 10
    # The last two are set by Python and by macOS, not by us.
    added = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert set(seen["environment"]) - added == {"PATH", "PYTHONPATH"}


@linux_only
def test_the_child_limits_its_memory():
    assert report()["RLIMIT_AS"] == [384 * 1024 * 1024] * 2


def test_an_endless_check_is_stopped(caplog):
    checker = check.SqlChecker(proof.stand_in("endless"))
    assert failure(lambda: run(checker, "zq_mark")) == "sql_check_stopped"
    assert cpu_used(checker) < 7
    assert f"exit status {-signal.SIGXCPU}," in caplog.text
    assert "zq_mark" not in caplog.text
    assert [record.levelname for record in caplog.records] == ["WARNING"]


@linux_only
def test_a_check_that_wants_too_much_memory_is_stopped(caplog):
    checker = check.SqlChecker(proof.stand_in("hungry"))
    assert failure(lambda: run(checker)) == "sql_check_stopped"
    assert f"exit status {EXIT_OUT_OF_MEMORY}," in caplog.text


def test_a_child_that_only_waits_is_stopped(monkeypatch):
    """It uses no CPU time, so only the parent's deadline ends it."""
    monkeypatch.setattr(check, "CHILD_SECONDS", 0.3)
    for source in ("time.sleep(99)", "os.close(1); time.sleep(99)"):
        checker = check.SqlChecker(script(source))
        assert failure(lambda: run(checker)) == "sql_check_stopped"


@pytest.mark.parametrize(
    "source",
    [
        "raise ValueError('zq_mark')",
        "",
        "os.kill(os.getpid(), signal.SIGSEGV)",
        'print(\'{"checked": {"normalized": "SEL\')',
        "print('[]')",
        'print(\'{"refused": {"reason": "zq", "sentence": "Write a SELECT statement."}}\')',
        'print(\'{"checked": {"dialect": "bigquery", "normalized": "a",'
        ' "sha256": "b", "tables": [], "gate_version": 1}}\')',
        "while True: os.write(1, b'zq_mark' * 9000)",
    ],
    ids="crash silent signal half shape reason changed endless_output".split(),
)
def test_a_child_that_gives_no_whole_answer_is_internal(source, caplog, capfd):
    checker = check.SqlChecker(script("sys.stdin.read()\n" + source))
    assert failure(lambda: run(checker, "zq_mark")) == "internal"
    assert "(internal)" in caplog.text
    assert [record.levelname for record in caplog.records] == ["ERROR"]
    assert "zq_mark" not in caplog.text + capfd.readouterr().err
    (read,) = re.findall(r"(\d+) bytes read", caplog.text)
    assert int(read) <= check.MAX_ANSWER_BYTES + 65536


def test_no_child_stays_when_the_exchange_fails(monkeypatch):
    seen = []

    def interrupted(running, *_):
        seen.append(running.pid)
        raise KeyboardInterrupt

    monkeypatch.setattr(check, "_exchange", interrupted)
    checker = check.SqlChecker(script("time.sleep(99)"))
    with pytest.raises(KeyboardInterrupt):
        run(checker)
    assert gone(seen[0]) and not checker._slot.locked()


def test_an_answer_counts_only_if_the_child_ended_well():
    good = json.dumps(child.answer({"operation": "check", "sql": metric()} | DIALECT))
    source = "sys.stdin.read(); print(sys.argv[1], flush=True); os._exit({})"
    assert run(check.SqlChecker(script(source.format(0), good))).tables
    for command in (script(source.format(9), good), ("/nowhere/python",)):
        checker = check.SqlChecker(command)
        assert failure(lambda: run(checker)) == "internal"


PARENT = f"""
from {check.__name__} import _run_child
_run_child(sys.argv[1:], {proof.REQUEST!r})
"""
WAITS = f"""
import {child.__name__} as child
def wait(*_):
    print(os.getpid(), file=open(sys.argv[1], "w"), flush=True)
    time.sleep(99)
child.OPERATIONS = {{"check": wait}}
child.main()
"""


def until(passed: Callable[[], object]) -> None:
    for _ in range(600):
        if passed():
            return
        time.sleep(0.05)
    pytest.fail("not within 30 s")


def gone(pid: int) -> bool:
    return subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0


def test_no_child_stays_when_the_api_is_killed(tmp_path):
    told = tmp_path / "pid"
    parent = subprocess.Popen(
        [*script(PARENT), *script(WAITS, str(told))],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    until(lambda: told.exists() and told.read_text().endswith("\n"))
    pid = int(told.read_text())
    try:
        assert not gone(pid)
        parent.kill()
        parent.wait()
        until(lambda: gone(pid))
    finally:
        if not gone(pid):
            os.kill(pid, signal.SIGKILL)


class Gated:
    """Stands in for the child: each check lasts until ``open`` is set."""

    def __init__(self) -> None:
        self.open = threading.Event()
        self.cpu_seconds = 0.0
        self.now = self.most = self.ran = 0

    def __call__(self, _command: object, request: bytes) -> check._Ended:
        self.now += 1
        self.most = max(self.most, self.now)
        assert self.open.wait(30)
        self.ran += 1
        self.now -= 1
        output = json.dumps(child.answer(json.loads(request))).encode()
        return check._Ended(output, 0, False, self.cpu_seconds)


@pytest.fixture
def gated(monkeypatch) -> Gated:
    stand_in = Gated()
    monkeypatch.setattr(check, "_run_child", stand_in)
    return stand_in


def start(checker: check.SqlChecker, said: list[object]) -> threading.Thread:
    def call() -> None:
        try:
            said.append(run(checker))
        except SqlCheckFailed as failed:
            said.append(failed.code)

    thread = threading.Thread(target=call)
    thread.start()
    return thread


def test_one_check_at_a_time_and_four_waiting(gated, monkeypatch):
    monkeypatch.setattr(check, "WAIT_SECONDS", 30.0)
    checker, said = check.SqlChecker(), []
    threads = [start(checker, said) for _ in range(5)]
    until(lambda: checker._waiting == 4 and gated.now == 1)
    assert failure(lambda: run(checker)) == "sql_check_busy"  # The fifth, at once.
    assert said == []
    gated.open.set()
    for thread in threads:
        thread.join(30)
    assert [type(one) for one in said] == [CheckedMetricSql] * 5
    assert (gated.ran, gated.most, checker._waiting) == (5, 1, 0)


def test_a_caller_waits_five_seconds_for_the_slot():
    checker, asked = check.SqlChecker(), []
    checker._slot = SimpleNamespace(acquire=lambda **how: asked.append(how))
    assert failure(lambda: run(checker)) == "sql_check_busy"
    assert asked == [{"blocking": False}, {"timeout": 5.0}]
    assert checker._waiting == 0


def test_the_childs_time_starts_when_the_slot_is_held(monkeypatch):
    deadlines, exchange = [], check._exchange
    monkeypatch.setattr(
        check, "_exchange", lambda *a: deadlines.append(a[2]) or exchange(*a)
    )
    monkeypatch.setattr(check, "WAIT_SECONDS", 30.0)
    checker, said = check.SqlChecker(), []
    with checker._slot:
        thread = start(checker, said)
        until(lambda: checker._waiting == 1)
        released = time.monotonic()
    thread.join(30)
    assert released + 10 <= deadlines[0] <= time.monotonic() + 10


def test_each_user_has_an_allowance_of_cpu_time(gated):
    now = [1000.0]
    checker = check.SqlChecker(clock=lambda: now[0])
    gated.open.set()
    gated.cpu_seconds = 20.0
    run(checker)
    now[0] += 300
    with pytest.raises(MetricSqlRefused):
        run(checker, "")  # A refusal has used its time too.
    run(checker)
    assert failure(lambda: run(checker)) == "sql_check_allowance"
    assert gated.ran == 3
    assert run(checker, user_id="another")
    now[0] += 299.9
    assert failure(lambda: run(checker)) == "sql_check_allowance"
    now[0] += 0.1  # The first is ten minutes old: 40 s are left in the window.
    assert run(checker)
    assert failure(lambda: run(checker)) == "sql_check_allowance"


def test_the_allowance_is_looked_at_again_after_the_wait(gated, monkeypatch):
    monkeypatch.setattr(check, "WAIT_SECONDS", 30.0)
    gated.cpu_seconds = 60.0
    checker, said = check.SqlChecker(), []
    threads = [start(checker, said) for _ in range(2)]
    until(lambda: checker._waiting == 1)
    gated.open.set()
    for thread in threads:
        thread.join(30)
    assert gated.ran == 1 and "sql_check_allowance" in said


def test_two_runs_of_ten_realistic_metrics_fit_in_the_allowance():
    """Measured on one check, the best of three, at the longest an author writes."""
    checker = check.SqlChecker()
    sql = proof.realistic_sql()
    assert len(sql) == 20_000 and len(sql.rstrip()) > 19_000
    stored = run(checker, sql).normalized
    used = []
    for _ in range(3):
        run(checker, stored, stored=True)
        used.append(cpu_used(checker))
    assert 20 * min(used) < check.ALLOWANCE_CPU_SECONDS


def test_a_caller_must_hold_no_transaction_and_no_event_loop(gated):
    gated.open.set()
    checker = check.SqlChecker()
    with Session(create_engine("sqlite://")) as session:
        session.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError, match="end the database transaction"):
            run(checker, session=session)
        session.rollback()
        assert run(checker, session=session)
        assert not session.in_transaction()

    async def on_the_loop() -> None:
        run(checker)

    with pytest.raises(RuntimeError, match="in a worker thread"):
        asyncio.run(on_the_loop())
    assert gated.ran == 1


def test_the_api_side_does_not_load_the_gate():
    source = (
        f"import sys, {check.__name__}\n"
        "print([m for m in sys.modules if 'sql_gate' in m or 'sql_child' in m])"
    )
    shown = subprocess.run(
        [sys.executable, "-c", source],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )
    assert shown.stdout == "[]\n", shown.stderr


def test_the_child_is_a_fixed_command_that_no_request_changes():
    command = (sys.executable, "-P", "-B", "-m", child.__name__)
    assert check.sql_checker._command == check.CHILD_COMMAND == command
    app = (ROOT / "modules" / "backend" / "app").rglob("*.py")
    product = "".join(path.read_text(encoding="utf-8") for path in app)
    assert re.findall(r"SqlChecker\(.*", product) == ["SqlChecker()"]
    assert set(child.OPERATIONS) == {"check", "recheck"}
    assert "argv" not in Path(child.__file__).read_text(encoding="utf-8")
    checker = check.SqlChecker((*command, "endless", "--without-limits"))
    assert run(checker)


def test_docker_smoke_runs_the_linux_proof():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pr-qa-gate.yml").read_text())
    steps = workflow["jobs"]["docker-smoke"]["steps"]
    (step,) = [s for s in steps if "sql_child_proof" in s.get("run", "")]
    assert step["run"].split()[:2] == ["bash", "tests/warehouse/sql_child_proof.sh"]
    assert set(step) == {"name", "run"}
