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
import dataclasses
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
        "max_stolen_permille": 10,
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
        (lambda c: c.update(max_stolen_permille="5"), "neither a whole number nor"),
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
        "thread_siblings": fx.SMT,
        "cpu_split": sl.layout(fx.SMT),
        "window_ms": [1_000_000, 1_600_000],
        "ticks": [METRICS, SAFETY],
        "unclear": [],
        "cpu": _cpu(3),
        "pg_samples_ms_active_waiting_on_commit": [[1_000_000, 1, 0]] * 300,
    }


METRICS, SAFETY = ([n, 1_000_000, 1_600_000, "success"] for n in ("metrics", "safety"))
RULING = "NEEDS A RULING"
NO_TICK = "no metrics tick started and ended inside the load"


def _cpu(stolen, sampled=True):
    thread = {"busy_permille": 500, "steal_permille": 0}
    threads = dict.fromkeys(se.THREADS, thread)
    threads["cpu1"] = {**thread, "steal_permille": stolen}
    return {"sampled": sampled, "samples": 600, "cpu": {}, "threads": threads}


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


def _verdict(jobs: Path, revision: str = REVISION, *chosen: str):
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
            *chosen,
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
        ({"ticks": [METRICS]}, "no safety check finished during the run"),
        ({"ticks": [METRICS, [*SAFETY[:2], 999_999, "success"]]}, "no safety check"),
        ({"ticks": [METRICS, [*SAFETY[:2], 1_600_001, "success"]]}, "no safety check"),
        ({"ticks": [METRICS, [*SAFETY[:3], "failed"]]}, "no safety check finished"),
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


@pytest.mark.parametrize(
    "facts, words",
    [
        ({"ticks": [["metrics", 999_999, 1_100_000, "success"]]}, NO_TICK),
        ({"ticks": [["metrics", 1_500_000, 1_600_001, "success"]]}, NO_TICK),
        ({"ticks": [["metrics", 1_100_000, 0, "running"]]}, NO_TICK),
        ({"ticks": [["safety", 1_100_000, 1_200_000, "success"]]}, NO_TICK),
        ({"cpu": _cpu(0, sampled=False)}, "stolen CPU were not recorded"),
        ({"cpu": {**_cpu(0), "samples": 8}}, "8 CPU samples in a 10 s window"),
        ({"rows": _each(60, start_lag_us="9000")}, "started requests late"),
        ({"rows": lambda rows: rows[:5]}, "evaluate_get: no request was measured"),
        ({"cpu_split": runs.PE_SPLIT, "thread_siblings": fx.INTERLEAVED}, "the layout"),
    ],
)
def test_a_run_that_says_nothing_about_the_api_is_invalid(jobs, facts, words):
    _tamper(jobs / "load-job-evaluate-2", **facts)
    code, found, said = _verdict(jobs)
    states = [run["state"] for run in found["steps"]["evaluate"]["runs"]]
    assert (code, states) == (1, ["valid", "INVALID", "valid"])
    assert "evaluate run 2: INVALID; " in said and words in said


@pytest.mark.parametrize(
    "facts, state, usable",
    [
        ({"revision": "x", "api_restarts": 1}, "INVALID", False),
        ({"api_restarts": 1, "unclear": ["x"]}, "MISS", False),
        ({"api_restarts": 1, "ticks": [], "cpu": _cpu(0, False)}, "MISS", False),
        ({"unclear": ["x"], "ticks": [], "cpu": _cpu(0, False)}, RULING, False),
        ({"cpu": "not what it is"}, RULING, False),
        ({"dropped": 9, "rows": _each(60, start_lag_us="9000")}, "valid", True),
        ({"dropped": 9, "rows": lambda rows: rows[:5]}, "valid", True),
        ({"stored_rows": dict.fromkeys(sl.STORED, 0)}, "valid", False),
        ({"pg_samples_ms_active_waiting_on_commit": []}, "valid", True),
    ],
    ids="foreign restart dead ruling unread late none unstored waits".split(),
)
def test_the_first_thing_wrong_decides_what_a_run_is(jobs, facts, state, usable):
    one = (jobs / "load-job-evaluate-1").rename(jobs.parent / "one")
    _tamper(one, **facts)
    code, found, said = _verdict(one, REVISION, "--steps=evaluate", "--runs=1")
    (run,) = found["steps"]["evaluate"]["runs"]
    assert (code, run["state"], run["usable"]) == (int(not usable), state, usable)
    assert f"evaluate run 1: {state}; " in said
    assert ("; only 0 samples of commit waits" in said) == ("pg_samples" in str(facts))


def test_a_run_with_more_stolen_cpu_than_the_limit_is_invalid(jobs, config):
    _tamper(jobs / "load-job-evaluate-2", cpu=_cpu(10))
    code, _, said = _verdict(jobs)
    assert "evaluate run 2: valid; API cpu0; PostgreSQL cpu1, nginx cpu1" in said
    assert code == 0 and "stolen CPU 10 per mille" in said
    _tamper(jobs / "load-job-evaluate-2", cpu=_cpu(11))
    said = _verdict(jobs)[2]
    assert "evaluate run 2: INVALID; " in said and "mille, at most 10\n" in said
    unset = {**config, "max_stolen_permille": None}
    sl.CONFIG.write_text(json.dumps(unset), "utf-8")
    _tamper(jobs / "load-job-evaluate-2", config=unset)
    assert "stolen CPU 11 per mille (limit unset)" in _verdict(jobs)[2]


def test_fewer_runs_than_the_method_s_are_recorded_and_never_pass(jobs):
    """One artifact lands straight in the path: a calibration, or the last of three."""
    one = (jobs / "load-job-evaluate-1").rename(jobs.parent / "one")
    code, found, said = _verdict(one, REVISION, "--steps=evaluate", "--runs=1")
    assert (code, found["verdict"]) == (0, "recorded"), said
    assert found["steps"]["evaluate"]["runs"][0]["problems"] == []
    three = _verdict(one, REVISION, "--steps=evaluate")[1]["steps"]["evaluate"]["runs"]
    assert [run["state"] for run in three] == ["valid", RULING, RULING]
    found = _verdict(jobs, REVISION, "--steps=evaluate_and_polls")[1]
    assert (found["verdict"], len(found["steps"])) == ("pass", 1)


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
    assert "evaluate run 3: NEEDS A RULING; " in said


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
    _tamper(jobs / "load-job-double-1", api_restarts=1)
    assert _verdict(jobs)[0] == 0
    shutil.rmtree(jobs / "load-job-double-1")
    code, found, said = _verdict(jobs)
    assert (code, found["verdict"]) == (1, "pass")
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


def test_single_runs_on_one_cpu_model_and_core_sharing_are_paired(jobs):
    """Not as a whole, but run by run; the threads' numbers do not matter."""
    unknown = jobs / "load-job-evaluate_and_polls-2"
    _tamper(unknown, cpu_model="")

    def change():
        for directory in jobs.iterdir():
            _tamper(directory, cpu_model="AMD EPYC 7763" * (directory != unknown))
        model = "AMD EPYC 9V45 96-Core Processor"
        for run, seen in (("evaluate-2", fx.INTERLEAVED), ("double-1", fx.NO_SMT)):
            cores = {"thread_siblings": seen, "cpu_split": sl.layout(seen)}
            _tamper(jobs / f"load-job-{run}", cpu_model=model, **cores)
        _tamper(jobs / "load-job-evaluate_and_polls-1", cpu_model=model, ticks=[])
        nothing = dict.fromkeys(sl.STORED, 0)
        _tamper(jobs / "load-job-evaluate-3", cpu_model=model, stored_rows=nothing)
        _tamper(jobs / "load-job-evaluate-1", cpu_model=model, unclear=["x"])

    code, said = _compare(jobs, change)
    assert code == 1 and "different CPU models" in said
    assert "shared cores differently (2 physical cores, 4 physical cores)" in said
    assert "not comparable: not every run was valid, with an API that" in said
    assert [line for line in said.splitlines() if line.startswith("pair: ")] == [
        "pair: evaluate, run 1 before and run 2 after, both on AMD EPYC 9V45 "
        "96-Core Processor, 2 physical cores"
    ]


def test_runs_that_share_cores_as_the_others_do_are_comparable(jobs):
    def renumber():
        split = sl.layout(fx.INTERLEAVED)
        for directory in jobs.iterdir():
            _tamper(directory, thread_siblings=fx.INTERLEAVED, cpu_split=split)

    assert _compare(jobs, renumber)[0] == 0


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
CROSSED = {"cpu0": "0,3", "cpu1": "1-2", "cpu2": "1-2", "cpu3": "0,3"}


@pytest.mark.regression
@pytest.mark.parametrize(
    "siblings, threads",
    [
        (fx.SMT, "011123"),
        (fx.INTERLEAVED, "022213"),
        (CROSSED, "033312"),
        (fx.NO_SMT, "011123"),
    ],
)
def test_the_layout_follows_the_pairs_the_vm_reports(siblings, threads):
    names = ("api", "postgres", "web", "redis", "pg_sampler", "generator")
    split = sl.layout(siblings)
    assert split == dict(zip(names, threads))
    assert sl.sr.isolation_problems(split, siblings) == []


@pytest.mark.parametrize(
    "siblings",
    [
        dict.fromkeys(se.THREADS, "0-3"),
        {"cpu0": "0-1", "cpu1": "0-1"},
        {**fx.NO_SMT, "cpu2": "2-3", "cpu3": "2-3"},
        {**fx.SMT, "cpu1": "1"},
        {**fx.INTERLEAVED, "cpu1": "1,5", "cpu3": "3,7"},
    ],
)
def test_threads_that_leave_the_generator_no_core_are_refused(siblings):
    with pytest.raises(sl.Refused, match="no physical core is free for the load"):
        sl.layout(siblings)


class World(runs.FakeWorld):
    """FakeWorld, with a raw_metrics table: every evaluation k6 sends stores its
    rows, unless ``stores`` is False. ``drops`` and ``restarts`` happen during
    the step, and ``fallbacks`` are counted in it. The API's metrics ticks take
    a second and come 15 minutes after each other's end. It started ``age`` seconds
    ago. What breaks: ``unmoved`` and ``kept`` (a container stays where it was),
    ``silent`` (no collections), ``dbless`` and ``crash`` (k6) from the step on."""

    def __init__(self, tmp, *, stores=True, drops=0, restarts=0, fallbacks=0, **world):
        for name in "unmoved kept silent tickless reset early dbless crash".split():
            setattr(self, name, world.pop(name, None))
        age, self.pins = world.pop("age", 60), []
        super().__init__(tmp, **world)
        self.cpus = {runs.ID[n]: "1" for n in runs.ID} | {runs.ID["api"]: "0"}
        self.first_tick = self.now - age * 1000
        self.ticks_ended.append(("safety", self.now, 950))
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
        if f"SCALE_STEP={0 if self.early else 1}" in argv:
            self.restart_count += self.restarts
            if self.restarts or self.reset:
                self.ticks_ended.clear()
        if "SCALE_STEP=1" in argv:
            self.stepped = True
            self.k6["code"] = self.crash or 0
            if self.drops:
                summary = Path(out) / "summary.json"
                counted = json.loads(summary.read_text("utf-8"))
                summary.write_text(json.dumps({**counted, "dropped": self.drops}))
                self.k6["code"] = sl.sr.K6_THRESHOLDS_FAILED
        return ident

    def io(self):
        return dataclasses.replace(super().io(), pin=self.pins.append)

    def read(self, path):
        for name, ident in runs.ID.items():
            if path == f"/proc/{runs.PIDS[ident]}/status":
                cpus = "1" if name == self.kept else self.cpus[ident]
                return f"Name:\tx\nCpus_allowed:\tf\nCpus_allowed_list:\t{cpus}\n"
        return super().read(path)

    def inspect(self, ref):
        (seen,) = super().inspect(ref)
        cpus = self.cpus.get(ref, seen["HostConfig"]["CpusetCpus"])
        return [{**seen, "HostConfig": {"CpusetCpus": cpus}}]

    def ticks(self):
        rows, start = [], self.first_tick
        while not self.tickless and start <= self.now:
            ended = start + 1000 if start + 1000 <= self.now else 0
            tick = f"{start}|{ended}|{'success' if ended else 'running'}"
            rows += [f"metrics|{tick}", f"safety|{tick}"]
            start += 1000 + sl.METRICS_EVERY_MS
        return "\n".join(rows) + "\n"

    def run(self, argv, env):
        if argv[:3] == ["docker", "exec", runs.ID["postgres"]]:
            self.calls.append(list(argv))
            if argv[-1] == sl.TICKS_SQL.format(schema=ss.SCHEMA):
                return self.done(self.ticks())
            assert argv[-1] == sl.STORED_SQL.format(schema=ss.SCHEMA)
            if self.dbless and self.stepped:
                return self.done(code=2)
            return self.done("|".join(str(n) for n in self.stored.values()) + "\n")
        if argv[:3] == ["docker", "update", "--cpuset-cpus"]:
            if argv[4] != runs.ID.get(self.unmoved):
                self.cpus[argv[4]] = argv[3]
            return self.done(argv[4])
        if argv[:2] == ["docker", "logs"] and argv[-1] == runs.ID["api"]:
            self.calls.append(list(argv))
            line = "" if self.silent else "{}\nscale-gc|1793600000000|54321\n"
            return self.done(stderr=line)
        if argv[:2] == ["docker", "logs"] and argv[-1] == runs.ID["postgres"]:
            line = "2026-11-02 07:00:00 UTC [27] LOG:  checkpoint starting: time\n"
            return self.done("ready\n", stderr=line)
        done = super().run(argv, env)
        if self.stepped and self.fallbacks and argv[-1].endswith("/metrics"):
            zero, some = b"fallbacks_total 0.0", b"fallbacks_total %d.0"
            done.stdout = done.stdout.replace(zero, some % self.fallbacks)
        return done


@pytest.fixture(autouse=True)
def _readings(monkeypatch):
    """A reading every second of the fake clock, not of the real one."""
    monkeypatch.setattr(sl.sr, "CpuSampler", runs.FakeSampler)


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


def test_a_run_waits_for_a_metrics_tick_and_records_its_conditions(tmp_path, config):
    code, out, seen = _measure(tmp_path, config, "evaluate", siblings=fx.INTERLEAVED)
    assert code == 0, seen.out.getvalue()
    facts, _ = sl.read_job(out)
    found = sl.conditions(config, facts, [])
    assert found["state"] == "valid" and "PostgreSQL cpu2" in found["layout"]
    begin, end = facts["window_ms"]
    assert end - begin == 10_000
    assert [t[0] for t in facts["ticks"]] == ["metrics", "safety"] * 2
    assert begin < facts["ticks"][2][1] < facts["ticks"][2][2] < end
    assert facts["full_collections_ms_us"] == [[1793600000000, 54321]]
    window = ["--since", sl.sr.utc(begin), "--until", sl.sr.utc(end)]
    assert ["docker", "logs", *window, runs.ID["api"]] in seen.calls
    assert len(facts["pg_samples_ms_active_waiting_on_commit"]) == 5
    assert "checkpoint starting" in facts["checkpoints"][0]
    assert facts["cpu"]["cpu"] == {"api": 400, "postgres": 200}
    assert facts["cpu"]["threads"]["cpu0"]["steal_permille"] == 0
    assert [w["at_ms"] for w in facts["cpu_every_10_s"]] == [begin]
    started = [c for c in seen.calls if c[:3] == ["docker", "run", "-d"]]
    pinned = {c[4]: c[c.index("--cpuset-cpus") + 1] for c in started}
    assert pinned == {sl.sr.SAMPLER_NAME: "1", sl.sr.GENERATOR_NAME: "3"}
    assert seen.pins == [1]
    sql = (tmp_path / "scale-work" / "pg_sampler.sql").read_text("utf-8")
    assert "wait_event IN ('WALSync', 'WALWrite')" in sql and "'IO'" not in sql


@pytest.mark.parametrize(
    "world, words",
    [
        ({"unmoved": "postgres"}, "PostgreSQL runs on cpu1 after docker update"),
        ({"kept": "redis"}, "Redis runs on cpu1 and cpu2 after docker update"),
        ({"nproc": 2}, "the VM has 2 hardware threads, not 4"),
        ({"silent": True}, "start the stack with up --load"),
        ({"tickless": True}, "no metrics tick has finished since the API started"),
        ({"refused_at": 1}, "exited 7: curl: (7) Failed to connect"),
    ],
    ids="docker-forgot kernel-disagrees two-threads no-gc-log no-tick refused".split(),
)
def test_a_stack_that_would_not_be_measured_as_planned_is_refused(
    tmp_path, config, capsys, world, words
):
    code, _, seen = _measure(tmp_path, config, siblings=fx.INTERLEAVED, **world)
    assert code == (1 if "refused_at" in world else 2)
    assert words in capsys.readouterr().err
    assert runs_generator() not in [call[:5] for call in seen.calls]


def test_the_wait_is_for_the_next_tick_the_load_can_still_contain(tmp_path, config):
    """The one 10 s away is too near; the one after it is not."""
    facts, _ = sl.read_job(_measure(tmp_path, config, "evaluate", age=891)[1])
    assert len(facts["ticks"]) == 2 * 3
    assert sl.conditions(config, facts, [])["state"] == "valid"


@pytest.mark.parametrize(
    "world, state, words",
    [
        ({"restarts": 1}, "MISS", "api_restarts: 1, at most 0"),
        ({"restarts": 1, "early": True}, "MISS", "api_restarts: 1, at most 0"),
        ({"refused_at": 2}, RULING, "after the load: docker exec"),
        ({"silent_at": (2, 400_000)}, RULING, "did not answer /metrics within 300 s"),
        ({"reset": True}, RULING, "after the load: metrics: scheduler_tick"),
        ({"dbless": True}, RULING, "after the load: docker exec"),
        ({"crash": 107}, RULING, "k6 exited 107"),
        ({"crash": 99}, RULING, "k6 exited 99 with 0 dropped iterations"),
    ],
)
def test_what_breaks_under_load_keeps_the_numbers_and_never_passes(
    tmp_path, config, monkeypatch, world, state, words
):
    monkeypatch.setitem(runs.USAGE, "api", -1)
    code, out, _ = _measure(tmp_path, config, name="evaluate", **world)
    found = sl.verdict(config, REVISION, out.parent, {"evaluate": 1})
    (run,) = found["steps"]["evaluate"]["runs"]
    assert (code, run["state"], run["usable"]) == (0, state, False)
    assert words in "; ".join(run["reasons"] + run["problems"])
    assert run["requests"]["evaluate_get"]["requests"] > 800
    assert sl.read_job(out)[0]["cpu"]["cpu"] == {"postgres": 200}


def test_proc_stat_going_backwards_keeps_the_run_s_files(tmp_path, config, monkeypatch):
    monkeypatch.setitem(runs.TICKS, "cpu0", [-v for v in runs.TICKS["cpu0"]])
    code, out, _ = _measure(tmp_path, config, "evaluate")
    found = sl.conditions(config, sl.read_job(out)[0], [])
    assert (code, found["reasons"]) == (0, ["busy and stolen CPU were not recorded"])


def test_the_pause_between_metrics_ticks_is_the_api_s():
    from backend.app.core.metrics_scheduler import metrics_scheduler

    assert metrics_scheduler.interval_minutes * 60_000 == sl.METRICS_EVERY_MS


def test_the_api_s_python_logs_each_full_collection_and_no_other():
    import yaml

    compose = yaml.safe_load(ss.LOAD_OVERRIDE_FILE.read_text("utf-8"))
    (mount,) = compose["services"].pop("api").pop("volumes")
    source, target = mount.removesuffix(":ro").split(":")
    assert compose == {"services": {}}
    hook = (ss.COMPOSE_FILE.parent / source).resolve()
    python = re.match(r"/opt/venv/lib/python([\d.]+)/site-packages/\w+\.pth$", target)
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text("utf-8")
    assert f"ARG PYTHON_VERSION={python[1]}\n" in dockerfile
    code = (
        "import gc, site; gc.disable(); site.addsitedir(%r);"
        "gc.collect(0); gc.collect(1); gc.collect(); gc.collect()" % str(hook.parent)
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    )
    assert len(sl._COLLECTION.findall(done.stderr)) == 2, done.stderr
    assert done.stderr.count("\n") == 2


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
    assert len(problems) == 1 + ("restarts" in world) and words in problems[-1]


def test_the_rows_are_counted_around_the_step_and_not_during_it(tmp_path, config):
    """After the warm-up, whose evaluations are stored too, and before the step;
    then when the step is over."""
    code, out, world = _measure(tmp_path, config, name="evaluate")
    assert code == 0
    order = [
        "count" if call[-1] == sl.STORED_SQL.format(schema=ss.SCHEMA) else "k6"
        for call in world.calls
        if call[-1] == sl.STORED_SQL.format(schema=ss.SCHEMA)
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
def _plan(branch, answer="", code=0, *chosen):
    calls: List[List[str]] = []

    def run(argv, env):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, code, answer.encode(), b"")

    out = io.StringIO()
    status = sl.main(["plan", f"--branch={branch}", *chosen], sl.sr.Io(run, out=out))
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
    "chosen, jobs",
    [
        (["--steps=evaluate", "--runs=1"], "evaluate 1"),
        (["--steps=evaluate double", "--runs=2"], "evaluate 1 evaluate 2 double 1"),
        (["--steps=triple"], None),
        (["--steps=evaluate evaluate"], None),
        (["--runs=4"], None),
        (["--runs=0"], None),
    ],
)
def test_a_dispatch_chooses_its_steps_and_runs(chosen, jobs):
    status, said, _ = _plan("x", f"{REVISION}\trefs/heads/x\n", 0, *chosen)
    assert status == (0 if jobs else 2)
    if jobs:
        matrix = json.loads(said.splitlines()[0].removeprefix("matrix="))["include"]
        assert " ".join(f"{j['step']} {j['rep']}" for j in matrix) == jobs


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
