# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""A branch at a fixed rate: scripts/scale_load.py and tests/scale/load.json.

The verdict is the part that can be wrong in silence, so it is given recorded
runs: whole ones, which pass, and the same runs with one thing wrong, each of
which must fail and say why. ``run`` is driven end to end in test_scale_run.py's
FakeWorld. Nothing here runs Docker, k6 or a stack.
"""

from __future__ import annotations

import copy
import gzip
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.tests.unit.scripts import scale_evidence_fixtures as fx
from backend.tests.unit.scripts import test_scale_run as runs
from backend.tests.unit.scripts import test_scale_stack as stacks

REPO_ROOT = fx.REPO_ROOT


def _load():
    name = "scale_load_under_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, REPO_ROOT / "scripts" / "scale_load.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


sl = _load()
se, ss = sl.se, sl.ss
pytestmark = pytest.mark.unit

REVISION = fx.sha("branch")


# ---------------------------------------------------------------------------
# The method file
# ---------------------------------------------------------------------------
def test_the_committed_rates_and_limits():
    """The limits a run is judged by, pinned: changing one to make a run pass
    is a change to this test."""
    config = sl.load_config()
    steps = config.pop("steps")
    assert config == {
        "runs": 3,
        "flags": 500,
        "latency_checked_flags": 10,
        "settle_s": 10,
        "warmup_s": 30,
        "gap_s": 10,
        "max_errors": 0,
        "max_dropped": 0,
    }
    evaluations = {"p95": 80, "p99": 200}
    assert {name: step["limits_ms"] for name, step in steps.items()} == {
        "evaluate": {"evaluate_get": evaluations},
        "evaluate_and_polls": {"evaluate_get": evaluations, "ruleset": {"p95": 200}},
        "double": {},
    }
    assert {name: step["gate"] for name, step in steps.items()} == {
        "evaluate": True,
        "evaluate_and_polls": True,
        "double": False,
    }
    assert {step["measure_s"] for step in steps.values()} == {600}
    # Each request's own rate, in milli-requests a second.
    assert {
        name: {
            request: step["rate_milli_rps"] * weight // 100
            for request, weight in step["mix"].items()
        }
        for name, step in steps.items()
    } == {
        "evaluate": {"evaluate_get": 83300},
        "evaluate_and_polls": {"evaluate_get": 83300, "ruleset": 20825},
        "double": {"evaluate_get": 167000, "ruleset": 41750},
    }


@pytest.mark.parametrize(
    "change, words",
    [
        (lambda c: c.pop("runs"), "the keys are not"),
        (lambda c: c.update(note="x"), "the keys are not"),
        (lambda c: c.update(runs=0), "runs is 1 to 9"),
        (lambda c: c.update(max_errors=-1), "max_errors is not a whole number"),
        (lambda c: c.update(steps={}), "steps is empty"),
        (
            lambda c: c["steps"]["evaluate"]["limits_ms"].clear(),
            "a gate limits each request",
        ),
        (
            lambda c: c["steps"]["evaluate"]["limits_ms"].update(evaluate_get={}),
            "a limit is p95, p99 or both",
        ),
        (
            lambda c: c["steps"]["evaluate"]["mix"].update(evaluate_get=99),
            "does not weigh",
        ),
        (
            lambda c: [s.update(gate=False, limits_ms={}) for s in c["steps"].values()],
            "no step is a gate",
        ),
    ],
)
def test_a_method_file_that_could_pass_on_nothing_is_refused(change, words):
    config = sl.load_config()
    assert sl.config_problems(config) == []
    change(config)
    assert words in "; ".join(sl.config_problems(config))


# ---------------------------------------------------------------------------
# The verdict, on recorded runs
# ---------------------------------------------------------------------------
@pytest.fixture
def config(tmp_path, monkeypatch) -> Dict[str, Any]:
    """The committed method with a 10 s window, so that a recorded run is about
    a thousand rows; its rates and limits are the committed ones."""
    short = sl.load_config()
    for step in short["steps"].values():
        step["measure_s"] = 10
    path = tmp_path / "load.json"
    path.write_text(json.dumps(short), "utf-8")
    monkeypatch.setattr(sl, "CONFIG", path)
    return short


def _rows(config, name) -> List[Dict[str, str]]:
    step = config["steps"][name]
    rate, unit = se.rate_pair(step["rate_milli_rps"])
    count = se.scheduled_count(rate, unit, config["settle_s"] + step["measure_s"])
    requests = [r for r, weight in step["mix"].items() for _ in range(weight)]
    rows = []
    for i in range(count):
        request = requests[(i * 21) % 100]
        facts = {"flag_count": str(config["flags"])} if request == "ruleset" else {}
        rows.append(
            fx.row(
                request,
                i,
                latency_us=20_000 + i % 900,
                sent_offset_us=i * unit * 1000 // rate,
                **facts,
            )
        )
    return rows


def _stored(rows, **changes) -> Dict[str, int]:
    """What the evaluations of *rows* store: two rows each, and a third when a
    rule matched."""
    sent = [r for r in rows if r["scenario"] == "evaluate_get"]
    matched = len([r for r in sent if r["reason"] == "targeting_rule"])
    kinds = {
        "flag_evaluation": len(sent),
        "latency": len(sent),
        "rule_match": matched,
        "all": 2 * len(sent) + matched,
    }
    return {**kinds, **changes}


def _facts(config, name, rep) -> Dict[str, Any]:
    return {
        "schema": sl.SCHEMA,
        "notice": sl.NOTICE,
        "step": name,
        "rep": rep,
        "revision": REVISION,
        "config": config,
        "cpu_model": "AMD EPYC 9V45 96-Core Processor",
        "sdk_rate_limit_per_minute": 10_000_000,
        "dropped": 0,
        "limiter_fallbacks": 0,
        "api_restarts": 0,
        "stored_rows": _stored(_rows(config, name)),
        "scheduler_metrics": "present",
        "scheduler_ticks": fx.ticks(safety={"success": 2}),
    }


def _write(directory: Path, facts, rows) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "load.json").write_text(json.dumps(facts), "utf-8")
    text = sl.sr.rows_text(rows).encode()
    (directory / "rows.csv.gz").write_bytes(gzip.compress(text, 1))


@pytest.fixture
def jobs(config, tmp_path) -> Path:
    """Every run of a dispatch in which nothing went wrong."""
    base = tmp_path / "jobs"
    for name in config["steps"]:
        rows = _rows(config, name)
        for rep in range(1, sl.runs_of(config, name) + 1):
            _write(base / f"load-job-{name}-{rep}", _facts(config, name, rep), rows)
    return base


def _verdict(jobs: Path, revision: str = REVISION):
    out = jobs.parent / "verdict.json"
    said = io.StringIO()
    code = sl.main(
        [
            "verdict",
            "--jobs",
            str(jobs),
            "--out",
            str(out),
            "--revision",
            revision,
        ],
        sl.sr.Io(out=said),
    )
    return code, json.loads(out.read_text("utf-8")), said.getvalue()


def _tamper(directory: Path, rows=None, **facts) -> None:
    """Change a recorded run: *rows* edits the measured rows in place, or
    returns the ones to keep."""
    kept, recorded = sl.read_job(directory)
    stored = kept["stored_rows"]
    if facts.get("stored_rows") == "one short":
        less = stored["latency"] - 1, stored["all"] - 1
        facts["stored_rows"] = {**stored, "latency": less[0], "all": less[1]}
    elif facts.get("stored_rows") == "one of another type":
        other = {
            "latency": stored["latency"] - 1,
            "rule_match": stored["rule_match"] + 1,
        }
        facts["stored_rows"] = {**stored, **other}
    kept.update(facts)
    if rows is not None:
        recorded = rows(recorded) or recorded
    _write(directory, kept, recorded)


def _measured(rows):
    return [r for r in rows if int(r["sent_offset_us"]) >= 10_000_000]


def _slow(request, permille, latency_us):
    """*permille* of the measured *request* rows take *latency_us*."""

    def change(rows):
        mine = [r for r in _measured(rows) if r["scenario"] == request]
        for row in mine[: len(mine) * permille // 1000]:
            row["latency_us"] = str(latency_us)

    return change


def _each(count, **fields):
    def change(rows):
        for row in _measured(rows)[:count]:
            row.update(fields)

    return change


def test_whole_runs_within_the_limits_pass(jobs):
    code, found, said = _verdict(jobs)
    assert code == 0, said
    assert found["verdict"] == "pass"
    assert {name: step["verdict"] for name, step in found["steps"].items()} == {
        "evaluate": "pass",
        "evaluate_and_polls": "pass",
        "double": "recorded",
    }
    assert [len(step["runs"]) for step in found["steps"].values()] == [3, 3, 1]
    assert found["notice"] == sl.NOTICE and said.startswith("not for publication")
    assert found["revision"] == REVISION
    polls = found["steps"]["evaluate_and_polls"]["runs"][0]["requests"]
    assert (
        polls["evaluate_get"]["requests"] > 820 and polls["ruleset"]["requests"] > 200
    )


@pytest.mark.parametrize(
    "change, words",
    [
        # Over a limit: 6% of the evaluations over 80 ms, 2% over 200 ms.
        (
            {"rows": _slow("evaluate_get", 60, 90_000)},
            "evaluate_get: p95 90.0 ms, at most 80",
        ),
        (
            {"rows": _slow("evaluate_get", 20, 210_000)},
            "evaluate_get: p99 210.0 ms, at most 200",
        ),
        # Zero requests: none at all, or only before the window.
        ({"rows": lambda rows: rows[:1]}, "evaluate_get: no request was measured"),
        (
            {"rows": lambda rows: [r for r in rows if r not in _measured(rows)]},
            "evaluate_get: no request was measured",
        ),
        ({"rows": lambda rows: rows[:-20]}, "requests of 833"),
        # The limiter refused requests, or was not there.
        (
            {"rows": _each(1, status="429", reason="")},
            "the rate limiter refused 1 requests",
        ),
        ({"rows": _each(1, rate_limit="")}, "1 answers without the limiter's limit"),
        ({"limiter_fallbacks": 1}, "limiter_fallbacks: 1, at most 0"),
        ({"sdk_rate_limit_per_minute": 6000}, "the rate limiter was not at 10000000"),
        # Errors: a wrong status, a wrong answer, a timeout, a drop, a restart.
        ({"rows": _each(1, status="500", reason="")}, "evaluate_get: 1 errors"),
        ({"rows": _each(1, reason="inactive")}, "evaluate_get: 1 errors"),
        (
            {"rows": _each(1, status="0", error="timeout", rate_limit="")},
            "evaluate_get: 1 errors",
        ),
        ({"dropped": 1}, "dropped: 1, at most 0"),
        ({"dropped": None}, "dropped: None, at most 0"),
        ({"api_restarts": 1}, "api_restarts: 1, at most 0"),
        # Not the run it says it is, or judged by other limits.
        ({"revision": fx.sha("another")}, "its revision is not this run's"),
        ({"config": {}}, "its config is not this run's"),
        ({"rep": 3}, "its rep is not this run's"),
        ({"schema": "controlvar-scale-results/1"}, "its schema is not this run's"),
        # The evaluations were answered and not stored: none, one row short, or
        # the right number of the wrong rows; or nobody counted.
        (
            {"stored_rows": dict.fromkeys(sl.STORED, 0)},
            "stored rows {'flag_evaluation': 0, 'latency': 0, 'rule_match': 0, 'all': 0}",
        ),
        ({"stored_rows": "one short"}, "evaluations sent store"),
        ({"stored_rows": "one of another type"}, "evaluations sent store"),
        ({"stored_rows": None}, "stored rows None"),
        # The load the gate asks for was not there.
        ({"scheduler_ticks": {}}, "no safety check finished during the run"),
        (
            {"scheduler_ticks": fx.ticks(safety={"success": 1, "failed": 1})},
            "failed scheduler ticks: safety",
        ),
        ({"rows": _each(60, start_lag_us="9000")}, "started requests late"),
        ({"rows": _each(1, scenario="track")}, "requests that are not the step's"),
    ],
)
def test_one_thing_wrong_in_one_run_fails_the_verdict(jobs, change, words):
    _tamper(jobs / "load-job-evaluate-2", **change)
    code, found, said = _verdict(jobs)
    assert code == 1
    assert found["verdict"] == "fail"
    assert found["steps"]["evaluate"]["verdict"] == "fail"
    (run,) = [r for r in found["steps"]["evaluate"]["runs"] if r["problems"]]
    assert run["rep"] == 2
    assert words in "; ".join(run["problems"])
    assert words in said and said.endswith("verdict: FAIL\n")
    # The other gate is judged on its own.
    assert found["steps"]["evaluate_and_polls"]["verdict"] == "pass"


def test_slow_polls_fail_their_gate_and_leave_the_evaluations_gate(jobs):
    """60 s and the polling interval are two decisions."""
    _tamper(jobs / "load-job-evaluate_and_polls-1", rows=_slow("ruleset", 60, 250_000))
    code, found, _ = _verdict(jobs)
    assert code == 1
    assert found["steps"]["evaluate"]["verdict"] == "pass"
    assert found["steps"]["evaluate_and_polls"]["verdict"] == "fail"
    problems = found["steps"]["evaluate_and_polls"]["runs"][0]["problems"]
    assert problems == ["ruleset: p95 250.0 ms, at most 200"]


def test_a_step_with_no_polls_in_it_fails(jobs):
    _tamper(
        jobs / "load-job-evaluate_and_polls-3",
        rows=lambda rows: [r for r in rows if r["scenario"] != "ruleset"],
    )
    code, _, said = _verdict(jobs)
    assert code == 1
    assert "ruleset: no request was measured" in said


@pytest.mark.parametrize("missing", ["run", "load.json", "rows.csv.gz", "every run"])
def test_missing_results_fail(jobs, missing):
    if missing == "every run":
        shutil.rmtree(jobs)
    elif missing == "run":
        shutil.rmtree(jobs / "load-job-evaluate-3")
    else:
        (jobs / "load-job-evaluate-3" / missing).unlink()
    code, found, said = _verdict(jobs)
    assert code == 1
    assert found["steps"]["evaluate"]["verdict"] == "fail"
    assert "evaluate run 3: no results: the run did not finish" in said


@pytest.mark.parametrize(
    "name, data",
    [
        ("load.json", b""),
        ("load.json", b"[]"),
        ("rows.csv.gz", b"not gzip"),
        ("rows.csv.gz", gzip.compress(b"scenario\nevaluate_get\n")),
        ("rows.csv.gz", gzip.compress(b"x" * 1000)[:-9]),
    ],
)
def test_results_that_cannot_be_read_fail(jobs, name, data):
    (jobs / "load-job-evaluate-1" / name).write_bytes(data)
    code, _, said = _verdict(jobs)
    assert code == 1
    assert "evaluate run 1: unreadable results" in said


def test_the_recorded_step_never_decides(jobs):
    shutil.rmtree(jobs / "load-job-double-1")
    code, found, said = _verdict(jobs)
    assert code == 0
    assert found["steps"]["double"]["verdict"] == "recorded"
    assert "double run 1: no results" in said


def test_a_verdict_for_another_commit_fails(jobs):
    assert _verdict(jobs, fx.sha("main"))[0] == 1


def _on(jobs, *models) -> None:
    for directory, model in zip(sorted(jobs.iterdir()), models * 7):
        _tamper(directory, cpu_model=model)


def test_the_verdict_names_each_run_s_cpu_model_and_says_when_they_differ(jobs):
    _, found, said = _verdict(jobs)
    assert "evaluate run 2: on AMD EPYC 9V45 96-Core Processor\n" in said
    assert "not comparable" not in said
    _on(jobs, "AMD EPYC 7763", "AMD EPYC 9V45")
    code, found, said = _verdict(jobs)
    # The limits hold whatever the runner: this is a remark, not a failure.
    assert code == 0
    assert "(AMD EPYC 7763, AMD EPYC 9V45): their numbers are not comparable" in said


def _compare(jobs, change=None, revision=fx.sha("fix")):
    """The recorded runs as "before", and the same runs of another commit, with
    *change* made to them, as "after"."""
    _verdict(jobs)
    before = jobs.parent / "before.json"
    (jobs.parent / "verdict.json").rename(before)
    for directory in jobs.iterdir():
        _tamper(directory, revision=revision)
    if change is not None:
        change()
    _verdict(jobs, revision)
    out = io.StringIO()
    argv = ["--before", str(before), "--after", str(jobs.parent / "verdict.json")]
    code = sl.main(["compare", *argv], sl.sr.Io(out=out))
    return code, out.getvalue()


def test_two_dispatches_on_one_cpu_model_are_comparable(jobs):
    code, said = _compare(jobs)
    assert code == 0, said
    assert "before, evaluate run 1, evaluate_get:" in said
    assert "after, double run 1, ruleset:" in said
    assert said.endswith("every run was on AMD EPYC 9V45 96-Core Processor\n")


@pytest.mark.parametrize(
    "model",
    ["AMD EPYC 7763", None, "x\n::error::y"],
    ids=["another", "unrecorded", "not-a-name"],
)
def test_two_dispatches_on_different_cpu_models_are_not_comparable(jobs, model):
    code, said = _compare(jobs, lambda: _on(jobs, model))
    assert code == 1
    assert "the two are not comparable: their runs had different CPU models" in said
    assert "::error::" not in said


def test_two_verdicts_of_one_commit_or_other_limits_are_not_comparable(
    jobs, config, monkeypatch
):
    code, said = _compare(jobs, revision=REVISION)
    assert code == 1 and "they measured the same commit" in said

    def other_limits():
        sl.CONFIG.write_text(json.dumps({**config, "max_errors": 1}), "utf-8")

    code, said = _compare(jobs, other_limits, fx.sha("third"))
    assert code == 1 and "they were judged by different limits" in said


def test_compare_takes_only_verdicts(jobs, capsys):
    path = str(jobs / "load-job-evaluate-1" / "load.json")
    (jobs.parent / "x.json").write_text("{}", "utf-8")
    argv = ["compare", "--before", str(jobs.parent / "x.json"), "--after", path]
    assert sl.main(argv) == 2
    assert "not two verdicts" in capsys.readouterr().err


def test_the_publication_path_refuses_what_this_writes(jobs):
    for text in (
        (jobs / "load-job-evaluate-1" / "load.json").read_text("utf-8"),
        json.dumps(_verdict(jobs)[1]),
    ):
        with pytest.raises(se.Refused):
            se.load_results(text)


# ---------------------------------------------------------------------------
# run, in test_scale_run.py's fake world
# ---------------------------------------------------------------------------
class World(runs.FakeWorld):
    """FakeWorld, with a raw_metrics table: every evaluation k6 sends stores its
    rows, unless ``stores`` is False. ``drops`` and ``restarts`` happen during
    the step, and ``fallbacks`` are counted in it."""

    def __init__(self, tmp, *, stores=True, drops=0, restarts=0, fallbacks=0, **world):
        super().__init__(tmp, **world)
        self.stores, self.drops = stores, drops
        self.restarts, self.fallbacks = restarts, fallbacks
        # The preload's rows are there before anything is measured.
        self.stored = dict(zip(sl.STORED, (400_000, 400_000, 200_000, 1_000_000)))
        self.stepped = False

    def start_k6(self, argv):
        ident = super().start_k6(argv)
        out = next(a for a in argv if a.endswith(":/out")).rsplit(":", 1)[0]
        if self.stores:
            sent = sl.sr.read_records((Path(out) / "k6.csv").read_text("utf-8"))
            for kind, count in _stored(sent).items():
                self.stored[kind] += count
        if "SCALE_STEP=1" in argv:
            self.stepped = True
            self.restart_count += self.restarts
            if self.drops:
                summary = Path(out) / "summary.json"
                counted = json.loads(summary.read_text("utf-8"))
                summary.write_text(json.dumps({**counted, "dropped": self.drops}))
                self.k6["code"] = sl.sr.K6_THRESHOLDS_FAILED
        return ident

    def run(self, argv, env):
        if argv[:3] == ["docker", "exec", runs.ID["postgres"]]:
            self.calls.append(list(argv))
            assert argv[-1] == sl.STORED_SQL.format(schema=ss.SCHEMA)
            return self.done("|".join(str(n) for n in self.stored.values()) + "\n")
        done = super().run(argv, env)
        if self.stepped and self.fallbacks and argv[-1].endswith("/metrics"):
            zero, some = b"fallbacks_total 0.0", b"fallbacks_total %d.0"
            done.stdout = done.stdout.replace(zero, some % self.fallbacks)
        return done


def _measure(tmp_path, config, name="evaluate_and_polls", rep=1, **world):
    world = World(tmp_path, **{"revision": REVISION, "tick_in_step": 1, **world})
    work = runs._work(tmp_path)
    fixtures = copy.deepcopy(runs.FIXTURES)
    keys = [f"scale_flag_{i:03d}" for i in range(config["flags"])]
    fixtures["flags"] = {"rule": keys[:250], "plain": keys[250:]}
    (work / "fixtures.json").write_text(json.dumps(fixtures), "utf-8")
    out = tmp_path / "jobs" / f"load-job-{name}-{rep}"
    code = sl.main(
        [
            "run",
            "--work",
            str(work),
            "--out",
            str(out),
            "--step",
            name,
            "--rep",
            str(rep),
            "--revision",
            REVISION,
        ],
        world.io(),
    )
    return code, out, world


def test_a_run_measures_the_step_and_its_files_are_what_the_verdict_reads(
    tmp_path, config
):
    code, out, world = _measure(tmp_path, config)
    assert code == 0, world.out.getvalue()
    facts, rows = sl.read_job(out)
    table, problems = sl.judge_run(
        config, "evaluate_and_polls", 1, REVISION, facts, rows
    )
    # The fake API's ruleset holds 100 flags, and load.json asks for 500: the
    # one thing wrong, and the run still exits 0 for the verdict to say so.
    polls = table["ruleset"]["requests"]
    assert polls > 200
    assert problems == [f"ruleset: {polls} errors"]
    assert facts["scheduler_ticks"]["safety"]["success"] == 1
    started = [c for c in world.calls if c[:5] == runs_generator()]
    variables = [
        dict(a.split("=", 1) for a in c if a.startswith("SCALE_")) for c in started
    ]
    assert [v["SCALE_DURATION_S"] for v in variables] == ["30", "20"]
    assert {(v["SCALE_RATE"], v["SCALE_TIME_UNIT_MS"]) for v in variables} == {
        ("833", "8000")
    }
    assert json.loads(variables[-1]["SCALE_MIX"]) == {"evaluate_get": 80, "ruleset": 20}


@pytest.mark.parametrize(
    "world, fact, value, words",
    [
        ({"drops": 3}, "dropped", 3, "dropped: 3, at most 0"),
        ({"restarts": 1}, "api_restarts", 1, "api_restarts: 1, at most 0"),
        ({"fallbacks": 2}, "limiter_fallbacks", 2, "limiter_fallbacks: 2, at most 0"),
        (
            {"stores": False},
            "stored_rows",
            dict.fromkeys(sl.STORED, 0),
            "stored rows {'flag_evaluation': 0",
        ),
    ],
    ids=["drops", "restart", "fallbacks", "nothing-stored"],
)
def test_what_goes_wrong_during_a_run_is_recorded_and_judged(
    tmp_path, config, world, fact, value, words
):
    """The run measured it: it exits 0, its facts say so, and it does not pass."""
    code, out, seen = _measure(tmp_path, config, name="evaluate", **world)
    assert code == 0, seen.out.getvalue()
    facts, rows = sl.read_job(out)
    assert facts[fact] == value
    _, problems = sl.judge_run(config, "evaluate", 1, REVISION, facts, rows)
    assert len(problems) == 1 and words in problems[0]


def test_the_rows_are_counted_around_the_step_and_not_during_it(tmp_path, config):
    """After the warm-up, whose evaluations are stored too, and before the step;
    then when the step is over."""
    code, out, world = _measure(tmp_path, config, name="evaluate")
    assert code == 0
    order = [
        "count" if call[:3] == ["docker", "exec", runs.ID["postgres"]] else "k6"
        for call in world.calls
        if call[:3] == ["docker", "exec", runs.ID["postgres"]]
        or call[:5] == runs_generator()
    ]
    assert order == ["k6", "count", "k6", "count"]
    facts, rows = sl.read_job(out)
    assert sl.judge_run(config, "evaluate", 1, REVISION, facts, rows)[1] == []


def runs_generator() -> List[str]:
    return ["docker", "run", "-d", "--name", sl.sr.GENERATOR_NAME]


@pytest.mark.parametrize(
    "world, words",
    [
        ({"revision": fx.sha("release")}, "the api runs an image of"),
        ({"environment": "development"}, "does not run as production"),
    ],
)
def test_a_stack_that_is_not_the_branch_s_is_refused(
    tmp_path, config, capsys, world, words
):
    code, out, _ = _measure(tmp_path, config, **world)
    assert code == 2
    assert words in capsys.readouterr().err
    assert not out.exists()


def test_a_run_outside_the_method_is_refused(tmp_path, config, capsys):
    assert _measure(tmp_path / "a", config, rep=4)[0] == 2
    assert _measure(tmp_path / "b", config, name="double", rep=2)[0] == 2
    assert _measure(tmp_path / "c", config, name="triple")[0] == 2


# ---------------------------------------------------------------------------
# plan, image, fixtures
# ---------------------------------------------------------------------------
def _plan(branch, answer="", code=0):
    calls: List[List[str]] = []

    def run(argv, env):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, code, answer.encode(), b"")

    out = io.StringIO()
    status = sl.main(["plan", f"--branch={branch}"], sl.sr.Io(run=run, out=out))
    return status, out.getvalue(), calls


def test_the_plan_is_every_run_and_the_branch_s_one_commit():
    status, said, calls = _plan("perf/x", f"{REVISION}\trefs/heads/perf/x\n")
    assert status == 0
    matrix, revision = said.splitlines()
    assert revision == f"revision={REVISION}"
    jobs = json.loads(matrix.removeprefix("matrix="))["include"]
    assert [(j["step"], j["rep"]) for j in jobs] == [
        *(("evaluate", rep) for rep in (1, 2, 3)),
        *(("evaluate_and_polls", rep) for rep in (1, 2, 3)),
        ("double", 1),
    ]
    assert calls[0][-2:] == ["origin", "refs/heads/perf/x"]


@pytest.mark.parametrize(
    "branch", ["", "-x", "--upload-pack=x", "a b", "a..b", "a\nb", "a*", "$(id)", "a/"]
)
def test_a_name_that_is_not_a_branch_never_reaches_git(branch):
    status, _, calls = _plan(branch)
    assert (status, calls) == (2, [])


@pytest.mark.parametrize(
    "answer",
    ["", f"{REVISION}\trefs/heads/other\n", "abc\trefs/heads/perf/x\n"],
)
def test_a_branch_that_is_not_here_is_refused(answer):
    assert _plan("perf/x", answer)[0] == 2


def test_the_image_has_the_name_compose_yml_gives_the_api():
    import yaml

    out = io.StringIO()
    assert sl.main(["image"], sl.sr.Io(out=out)) == 0
    compose = yaml.safe_load(sl.sr.COMPOSE_FILE.read_text("utf-8"))
    named = compose["services"]["api"]["image"]
    # The profile variable takes its default, core.
    default = re.sub(r"\$\{[A-Z_]{1,40}:-(core)\}", r"\1", named)
    assert out.getvalue().strip() == default != named
    # Compose pulls only an image that is missing, so the built one is used.
    assert "pull_policy" not in compose["services"]["api"]


class SafetyApi(stacks.FakeApi):
    """test_scale_stack.py's API, with the per-flag safety routes."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.configs: Dict[str, Any] = {}
        self.measured = True

    def handle(self, method, path, body, headers) -> tuple:
        prefix = "/api/v1/safety/feature-flags/"
        if not path.startswith(prefix):
            return super().handle(method, path, body, headers)
        ident, _, action = path.removeprefix(prefix).partition("/")
        if (method, action) == ("POST", "config"):
            from backend.app.schemas.safety import FeatureFlagSafetyConfigCreate

            FeatureFlagSafetyConfigCreate.model_validate(body)
            self.configs[ident] = body
            return self._json(200, body)
        assert (method, action) == ("GET", "check")
        names = self.configs[ident]["metrics"]
        return self._json(
            200,
            {
                "metrics": [
                    {"name": n, "details": {"measured": self.measured}} for n in names
                ]
            },
        )


@pytest.fixture
def loaded(tmp_path):
    work = tmp_path / "scale-work"
    world = stacks.World()
    assert stacks._up(world, work) == 0
    values = ss.own_env(work)
    world.api = SafetyApi(values["FIRST_SUPERUSER"], values["FIRST_SUPERUSER_PASSWORD"])
    return world, work


def test_the_fixtures_are_500_flags_ten_with_a_latency_safety_check(loaded):
    world, work = loaded
    assert sl.main(["fixtures", "--work", str(work)], world.io()) == 0
    fixtures = json.loads((work / "fixtures.json").read_text("utf-8"))
    assert {k: len(v) for k, v in fixtures["flags"].items()} == {
        "rule": 250,
        "plain": 250,
    }
    assert len(world.api.flags) == 500
    checked = {world.api.flags[key]["id"] for key in fixtures["flags"]["rule"][:10]}
    assert set(world.api.configs) == checked
    for body in world.api.configs.values():
        assert body["enabled"] is True
        assert body["metrics"] == {"p95_latency": {"critical_threshold": 60_000}}


def test_a_safety_check_that_measures_nothing_stops_the_fixtures(loaded, capsys):
    world, work = loaded
    world.api.measured = False
    assert sl.main(["fixtures", "--work", str(work)], world.io()) == 1
    assert "measures []" in capsys.readouterr().err


def test_the_latency_check_is_one_the_platform_measures():
    from backend.app.services import safety_service

    assert "p95_latency" in safety_service._LATENCY_METRICS


def test_the_polls_are_spread_over_the_step():
    """Twenty polls in a hundred requests: never more than one in a row."""
    mix = sl.load_config()["steps"]["evaluate_and_polls"]["mix"]
    names = runs.lib(*[("mixScenario", i, mix) for i in range(200)])
    assert names.count("ruleset") == 40
    assert ("ruleset", "ruleset") not in set(zip(names, names[1:]))
