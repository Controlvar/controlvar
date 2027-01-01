#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""A fixed rate against an API image built from a branch, and a verdict (#2745).

``scripts/scale_run.py`` finds the highest rate a *release* keeps up with. This
asks one question of a *branch*: does it hold a stated rate within stated
limits? ``tests/scale/load.json`` holds the rates, the windows and the limits,
and is the only place they are written. Nothing here is for publication: every
file says so, and ``scale_evidence.py`` refuses all of them.

It runs the same stack, generator, CPU layout and request checks as
scale_run.py, whose code it uses. What differs: the api image is the one the
workflow built from the branch (its revision label must be that commit), there
are more flags, some of them with a latency safety check, and the rate is fixed.

    scale_load.py plan     --branch B                the jobs and B's commit
    scale_load.py image                              the name compose.yml gives
                                                     the api image
    scale_load.py fixtures --work W                  the flags, the safety
                                                     checks and the preload
    scale_load.py run      --work W --out O --step S --rep N --revision SHA
    scale_load.py verdict  --jobs D --out F --revision SHA
    scale_load.py compare  --before F --after F      two verdicts side by side

``run`` exits 0 when it measured, whatever it measured: only ``verdict``
judges. ``verdict`` works every number out again from the request rows, and
fails (exit 1) unless every run of every gate is there and within its limits,
and stored the rows of every evaluation it sent. ``compare`` exits 1 when the
two cannot be compared: other limits, or runners with other CPU models.
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import re
import signal
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]


def _scale_run() -> Any:
    name = "scale_run"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "scripts" / "scale_run.py"
        )
        if spec is None or spec.loader is None:
            raise SystemExit("cannot load scripts/scale_run.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


sr = _scale_run()
se, ss = sr.se, sr.ss
Refused, Failed = sr.Refused, sr.Failed

CONFIG = ROOT / "tests" / "scale" / "load.json"
SCHEMA = "controlvar-scale-load/1"
NOTICE = "not for publication: a branch under a fixed rate on a shared CI runner"
RESULTS, ROWS = "load.json", "rows.csv.gz"
#: The two requests a step may mix: the ones a server-side SDK makes.
REQUESTS = ("evaluate_get", "ruleset")
#: The latency check's threshold (ms). Far over any request's timeout: the
#: check runs its queries at every tick and never finds the flag unhealthy.
LATENCY_THRESHOLD_MS = 60_000
#: The raw_metrics rows by type, and all of them. One evaluation stores a
#: flag_evaluation row, a latency row and, when a rule matched, a rule_match row.
STORED = ("flag_evaluation", "latency", "rule_match", "all")
STORED_SQL = (
    "SELECT concat_ws('|',"
    " count(*) FILTER (WHERE metric_type::text = 'flag_evaluation'),"
    " count(*) FILTER (WHERE metric_type::text = 'latency'),"
    " count(*) FILTER (WHERE metric_type::text = 'rule_match'),"
    " count(*)) FROM {schema}.raw_metrics"
)
#: The share of a step's scheduled requests its window must hold.
MIN_SENT_PERMILLE = 990
_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


# ---------------------------------------------------------------------------
# The method file
# ---------------------------------------------------------------------------
def _whole(value: Any, low: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def config_problems(config: Any) -> List[str]:
    """Why load.json is not a method: an unknown or missing key included."""
    top = ("runs", "flags", "latency_checked_flags", "settle_s", "warmup_s")
    top += ("gap_s", "max_errors", "max_dropped")
    if not isinstance(config, dict) or set(config) != {*top, "steps"}:
        return [f"the keys are not {', '.join((*top, 'steps'))}"]
    problems = [f"{k} is not a whole number" for k in top if not _whole(config[k])]
    if not problems and not (1 <= config["runs"] <= 9 and config["flags"] >= 2):
        problems.append("runs is 1 to 9, and flags at least 2")
    steps = config["steps"]
    if not isinstance(steps, dict) or not steps:
        return [*problems, "steps is empty"]
    keys = {"gate", "rate_milli_rps", "measure_s", "mix", "limits_ms"}
    for name, step in steps.items():
        if not re.fullmatch(r"[a-z_]{1,40}", name):
            problems.append(f"{name!r} is not a step's name")
        if not isinstance(step, dict) or set(step) != keys:
            problems.append(f"{name}: the keys are not {', '.join(sorted(keys))}")
            continue
        if not isinstance(step["gate"], bool):
            problems.append(f"{name}: gate is not true or false")
        if not _whole(step["rate_milli_rps"], 1) or not _whole(step["measure_s"], 1):
            problems.append(f"{name}: the rate and the window are whole, from 1")
        mix, limits = step["mix"], step["limits_ms"]
        if (
            not isinstance(mix, dict)
            or not set(mix) <= set(REQUESTS)
            or not all(_whole(weight, 1) for weight in mix.values())
            or sum(mix.values()) != 100
        ):
            problems.append(f"{name}: the mix does not weigh {REQUESTS} to 100")
            continue
        wanted = set(mix) if step["gate"] else set()
        if not isinstance(limits, dict) or set(limits) != wanted:
            problems.append(f"{name}: a gate limits each request it sends, others none")
        elif not all(
            isinstance(limit, dict)
            and limit
            and set(limit) <= {"p95", "p99"}
            and all(_whole(value, 1) for value in limit.values())
            for limit in limits.values()
        ):
            problems.append(f"{name}: a limit is p95, p99 or both, in whole ms")
    if not any(isinstance(s, dict) and s.get("gate") is True for s in steps.values()):
        problems.append("no step is a gate")
    return problems


def load_config() -> Dict[str, Any]:
    config = se.loads(CONFIG.read_text(encoding="utf-8"))
    problems = config_problems(config)
    if problems:
        raise Refused(f"{CONFIG.name}: " + "; ".join(problems))
    return config


def runs_of(config: Mapping[str, Any], name: str) -> int:
    """A gate is measured ``runs`` times; a recorded step once."""
    return config["runs"] if config["steps"][name]["gate"] else 1


def method_for(config: Mapping[str, Any], name: str) -> Dict[str, Any]:
    """scale_run.py's method with this step's windows, rate and mix, which it
    reads from the smoke block. Its timeout, virtual users and validity rules
    stay config.json's."""
    step = config["steps"][name]
    method = se.load_config(se.CONFIG, "smoke")
    method["smoke"] = {
        "settle_s": config["settle_s"],
        "measure_s": step["measure_s"],
        "gap_s": config["gap_s"],
        "warmup_s": config["warmup_s"],
        "rates_milli_rps": [step["rate_milli_rps"]],
        "mix": dict(step["mix"]),
    }
    return method


# ---------------------------------------------------------------------------
# plan, image, fixtures
# ---------------------------------------------------------------------------
def branch_commit(branch: str, io: Any) -> str:
    """The commit at the tip of *branch* of this repository. A branch only:
    never a fork's commit, a tag or an abbreviated name."""
    if not _BRANCH.fullmatch(branch) or ".." in branch or branch.endswith("/"):
        raise Refused(f"{branch!r} is not a branch name")
    ref = f"refs/heads/{branch}"
    result = io.run(
        ["git", "-C", str(ROOT), "ls-remote", "origin", ref], ss.child_env()
    )
    if result.returncode != 0:
        raise Failed(f"git ls-remote exited {result.returncode}")
    lines = [line.split("\t") for line in (result.stdout or b"").decode().splitlines()]
    shas = [line[0] for line in lines if len(line) == 2 and line[1] == ref]
    if len(shas) != 1 or not _SHA.fullmatch(shas[0]):
        raise Refused(f"this repository has no branch {branch!r}")
    return shas[0]


def cmd_plan(branch: str, io: Any) -> int:
    config = load_config()
    jobs = [
        {"step": name, "rep": rep}
        for name in config["steps"]
        for rep in range(1, runs_of(config, name) + 1)
    ]
    io.say("matrix=" + json.dumps({"include": jobs}, separators=(",", ":")))
    io.say(f"revision={branch_commit(branch, io)}")
    return 0


def api_image_name() -> str:
    """What compose.yml names the api image: the branch's image is built under
    this name, so the shipped Compose file starts it unchanged."""
    version = sr.compose_version(sr.COMPOSE_FILE.read_text(encoding="utf-8"))
    return f"ghcr.io/controlvar/controlvar:core-{version}"


def arm_latency_checks(work: Path, count: int, io: Any) -> None:
    """A latency safety check on the first *count* flags, through the API."""
    values = ss.own_env(work)
    fixtures = json.loads((work / "fixtures.json").read_text(encoding="utf-8"))
    keys = (fixtures["flags"]["rule"] + fixtures["flags"]["plain"])[:count]
    if len(keys) != count:
        raise Refused(f"{count} flags to check, and only {len(keys)} exist")
    api = ss.signed_in(values, io)
    metrics = {"p95_latency": {"critical_threshold": LATENCY_THRESHOLD_MS}}
    for key in keys:
        found = [
            item
            for item in ss._items(
                api.call("GET", f"/api/v1/feature-flags/?search={key}&limit=200")
            )
            if item.get("key") == key
        ]
        if len(found) != 1:
            raise Failed(f"the flag {key} was found {len(found)} times")
        path = f"/api/v1/safety/feature-flags/{found[0]['id']}"
        api.call(
            "POST",
            f"{path}/config",
            {"feature_flag_id": found[0]["id"], "enabled": True, "metrics": metrics},
        )
        seen = [
            m.get("name")
            for m in (api.call("GET", f"{path}/check") or {}).get("metrics", [])
            if (m.get("details") or {}).get("measured") is True
        ]
        if seen != ["p95_latency"]:
            raise Failed(f"the safety check of {key} measures {seen}")
    io.say(f"latency safety checks: {count} flags")


def cmd_fixtures(work: Path, io: Any) -> int:
    config = load_config()
    preload = se.load_config()["preload"]
    argv = ["fixtures", "--work", str(work), "--flags", str(config["flags"])]
    for option, key in (
        ("--users", "users"),
        ("--events", "events"),
        ("--raw-metrics", "raw_metrics"),
    ):
        argv += [option, str(preload[key])]
    code = ss.main(argv, io)
    if code == 0:
        arm_latency_checks(work, config["latency_checked_flags"], io)
    return code


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------
class Load(sr.Measurement):
    """One run of one step: scale_run.py's stack, generator and scrapes, with
    the api image checked against the branch's commit, not a release's."""

    def __init__(self, work, out, name, rep, revision, io) -> None:
        self.config = load_config()
        self.name = name
        self.revision = revision
        super().__init__(
            work, out, method_for(self.config, name), se.SMOKE_ONLY, rep, io, False
        )

    def stack(self) -> Any:
        ids = {n: self.docker.service(n) for n in sr.STACK_SERVICES}
        seen = {n: self.docker.inspect(ids[n]) for n in sr.STACK_SERVICES}
        image = self.docker.inspect(seen["api"]["Image"], "image")
        labels = (image.get("Config") or {}).get("Labels") or {}
        built = labels.get("org.opencontainers.image.revision", "")
        environment = sr.container_env(seen["api"])
        workers = sr.web_workers(self.docker.call(["docker", "top", ids["api"]]))
        networks = sorted(seen["web"]["NetworkSettings"]["Networks"])
        problems = []
        if built != self.revision:
            problems.append(
                f"the api runs an image of {built or 'no commit'}, not {self.revision}"
            )
        if environment.get("ENVIRONMENT") != "production":
            problems.append("the stack does not run as production")
        if workers != self.method["expected_web_concurrency"]:
            problems.append(f"the api runs {workers} workers")
        if len(networks) != 1:
            problems.append(f"web is on {len(networks)} networks")
        if problems:
            raise Refused("; ".join(problems))
        return sr.Stack(
            ids=ids,
            split={n: sr.cpuset(seen[n], n) for n in sr.STACK_SERVICES},
            network=networks[0],
            postgres_image=seen["postgres"]["Image"],
            api_image=image["Id"],
            system_under_test={},
            environment=environment,
        )

    def restarts(self, stack: Any) -> int:
        return int(self.docker.inspect(stack.ids["api"])["RestartCount"])

    def stored(self, stack: Any) -> Dict[str, int]:
        """The raw_metrics rows by type, counted in the stack's own postgres:
        before the load and after it, never during it."""
        answer = self.docker.call(
            [
                "docker",
                "exec",
                stack.ids["postgres"],
                "sh",
                "-c",
                'exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" '
                '-d "$POSTGRES_DB" -c "$1"',
                "sh",
                STORED_SQL.format(schema=ss.SCHEMA),
            ]
        ).strip()
        counts = answer.split("|")
        if len(counts) != len(STORED) or not all(c.isdigit() for c in counts):
            raise Failed(f"the stored rows came back as {answer[:120]!r}")
        return dict(zip(STORED, map(int, counts)))

    def measure(self) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
        stack = self.stack()
        host = self.host(str(sr.GENERATOR_THREAD))
        split = {**stack.split, "generator": str(sr.GENERATOR_THREAD)}
        split["pg_sampler"] = str(sr.SAMPLER_THREAD)
        problems = sr.isolation_problems(split, host["thread_siblings"])
        if problems:
            raise Refused("; ".join(problems))
        self.io.pin(sr.DRIVER_THREAD)
        flags = self.fixtures["flags"]
        found = len(flags["rule"]) + len(flags["plain"])
        if found != self.config["flags"]:
            raise Refused(f"{found} flags are loaded, not {self.config['flags']}")
        etag, limit = self.ruleset_facts()
        self.docker.call(["docker", "pull", "--quiet", sr.K6_IMAGE])
        rate = self.config["steps"][self.name]["rate_milli_rps"]
        self.warm_up(stack, rate, etag)
        self.io.sleep(self.config["gap_s"])
        window = se.ranges(self.method)
        directory = self.out / "step"
        restarts = self.restarts(stack)
        stored = self.stored(stack)
        before = self.metrics(stack)
        self.k6(
            stack,
            directory,
            scenario=self.scenario,
            step=1,
            milli_rps=rate,
            seconds=window["settle_s"] + window["measure_s"],
            settle_s=window["settle_s"],
            etag=etag,
        )
        code = self.finish_k6(directory)
        if code not in (0, sr.K6_THRESHOLDS_FAILED):
            raise Failed(f"k6 exited {code}: see {directory / 'k6.log'}")
        self.io.sleep(sr.DRAIN_S)
        began = self.io.now_ms()
        try:
            after = self.metrics(stack)
        except Failed as error:
            # An API too busy to answer is a result: wait for it, and keep it.
            if f"exited {sr.CURL_TIMED_OUT}:" not in str(error):
                raise
            after, _ = self.metrics_after_overload(stack, began)
        records = sr.read_records((directory / "k6.csv").read_text(encoding="utf-8"))
        (directory / "k6.csv").unlink()
        rows = sr.to_rows(records)
        summary = sr.k6_summary((directory / "summary.json").read_text("utf-8"))
        problems = sr.k6_counts_problems(
            summary, len(rows), sr.measured_count(rows, window["settle_s"]), code
        )
        if problems:
            raise Failed("; ".join(problems))
        now = self.stored(stack)
        first, last = se.metric_sums(before), se.metric_sums(after)
        presence, ticks = se.scheduler_ticks(before, after)
        facts = {
            "schema": SCHEMA,
            "notice": NOTICE,
            "step": self.name,
            "rep": self.rep,
            "revision": self.revision,
            "config": self.config,
            "cpu_model": host["cpu_model"],
            "sdk_rate_limit_per_minute": limit,
            "dropped": summary["dropped"],
            "limiter_fallbacks": se.counter_delta(first, last, se.REQUIRED_SERIES),
            "api_restarts": self.restarts(stack) - restarts,
            "stored_rows": {kind: now[kind] - stored[kind] for kind in STORED},
            "scheduler_metrics": presence,
            "scheduler_ticks": ticks,
        }
        return facts, rows


def cmd_run(work: Path, out: Path, name: str, rep: int, revision: str, io: Any) -> int:
    config = load_config()
    if name not in config["steps"] or not 1 <= rep <= runs_of(config, name):
        raise Refused(f"{name!r} run {rep} is not in {CONFIG.name}")
    if not _SHA.fullmatch(revision):
        raise Refused(f"{revision!r} is not a commit")
    if not io.linux:
        raise Refused("run measures on Linux only: it reads /proc")
    load = Load(work, out, name, rep, revision, io)
    try:
        facts, rows = load.measure()
    finally:
        load.cleanup()
    (out / RESULTS).write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8")
    data = sr.rows_text(rows).encode("utf-8")
    (out / ROWS).write_bytes(gzip.compress(data, mtime=0))
    table, problems = judge_run(config, name, rep, revision, facts, rows)
    for line in (*describe(name, rep, table), *problems):
        io.say(line)
    io.say("measured; the verdict job judges it")
    return 0


# ---------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------
def judge_run(
    config: Mapping[str, Any],
    name: str,
    rep: int,
    revision: str,
    facts: Mapping[str, Any],
    rows: Sequence[Mapping[str, str]],
) -> Tuple[Dict[str, Dict[str, int]], List[str]]:
    """One run's numbers, from its rows, and every reason it does not pass."""
    step = config["steps"][name]
    method = se.load_config(se.CONFIG, "smoke")
    expect = {**se.expectations(method, ("control", "treatment"))}
    expect["flags"] = config["flags"]
    problems: List[str] = []
    for key, wanted in (
        ("schema", SCHEMA),
        ("notice", NOTICE),
        ("step", name),
        ("rep", rep),
        ("revision", revision),
        ("config", config),
    ):
        if facts.get(key) != wanted:
            problems.append(f"its {key} is not this run's")
    limit = method["sdk_rate_limit_per_minute"]
    for key, wanted in (
        ("dropped", config["max_dropped"]),
        ("limiter_fallbacks", 0),
        ("api_restarts", 0),
    ):
        value = facts.get(key)
        if not _whole(value) or value > wanted:
            problems.append(f"{key}: {value}, at most {wanted}")
    if facts.get("sdk_rate_limit_per_minute") != limit:
        problems.append(f"the rate limiter was not at {limit} a minute")
    ticks = facts.get("scheduler_ticks")
    ticks = ticks if isinstance(ticks, dict) else {}
    if step["gate"] and not ticks.get("safety", {}).get("success"):
        problems.append("no safety check finished during the run")
    bad = sorted(n for n, t in ticks.items() if t.get("failed") or t.get("partial"))
    if bad:
        problems.append(f"failed scheduler ticks: {', '.join(bad)}")

    # An evaluation whose rows could not be stored is answered all the same, so
    # only the rows say that the run did the writes it is there to measure.
    # Every evaluation sent counts, those before the window too.
    sent = [r for r in rows if r["scenario"] == "evaluate_get"]
    matched = sum(1 for r in sent if r["flag_class"] == "rule")
    wanted_rows = dict(zip(STORED, (len(sent), len(sent), matched)))
    wanted_rows["all"] = 2 * len(sent) + matched
    if facts.get("stored_rows") != wanted_rows:
        problems.append(
            f"stored rows {facts.get('stored_rows')}, and the {len(sent)} evaluations "
            f"sent store {wanted_rows}"
        )

    settle = config["settle_s"] * 1_000_000
    window = [r for r in rows if se._number(r, "sent_offset_us") >= settle]
    other = sorted({r["scenario"] for r in window} - set(step["mix"]))
    if other:
        problems.append(f"requests that are not the step's: {', '.join(other)}")
    late = se.percentile(sorted(se._number(r, "start_lag_us") for r in window), 99)
    most = method["validity"]["max_start_lag_p99_us"]
    if late > most:
        problems.append(
            f"the generator started requests late (p99 {late} us, at most {most}): "
            "the run does not measure the API"
        )
    table: Dict[str, Dict[str, int]] = {}
    for request, weight in step["mix"].items():
        mine = [r for r in window if r["scenario"] == request]
        kinds = [se.judge(request, r, expect) for r in mine]
        latencies = sorted(se._number(r, "latency_us") for r in mine)
        table[request] = entry = {
            "requests": len(mine),
            "errors": sum(1 for kind in kinds if kind),
            "rejected_by_the_limiter": sum(1 for r in mine if r["status"] == "429"),
            **{f"p{p}_us": se.percentile(latencies, p) for p in (50, 95, 99)},
        }
        scheduled = step["rate_milli_rps"] * step["measure_s"] * weight // 100_000
        if not mine:
            problems.append(f"{request}: no request was measured")
            continue
        if len(mine) * 1000 < scheduled * MIN_SENT_PERMILLE:
            problems.append(f"{request}: {len(mine)} requests of {scheduled}")
        if entry["rejected_by_the_limiter"]:
            problems.append(
                f"{request}: the rate limiter refused "
                f"{entry['rejected_by_the_limiter']} requests"
            )
        if entry["errors"] > config["max_errors"]:
            problems.append(f"{request}: {entry['errors']} errors")
        unlimited = sum(
            1 for r in mine if not r["error"] and r["rate_limit"] != str(limit)
        )
        if unlimited:
            problems.append(
                f"{request}: {unlimited} answers without the limiter's limit"
            )
        for which, most_ms in step["limits_ms"].get(request, {}).items():
            took = entry[f"{which}_us"]
            if took > most_ms * 1000:
                problems.append(
                    f"{request}: {which} {took / 1000:.1f} ms, at most {most_ms}"
                )
    return table, problems


def describe(name: str, rep: int, table: Mapping[str, Mapping[str, int]]) -> List[str]:
    return [
        f"{name} run {rep}, {request}: {t['requests']} requests, {t['errors']} errors, "
        f"p50 {t['p50_us'] / 1000:.1f} ms, p95 {t['p95_us'] / 1000:.1f} ms, "
        f"p99 {t['p99_us'] / 1000:.1f} ms"
        for request, t in table.items()
    ]


def read_job(directory: Path) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    facts = json.loads((directory / RESULTS).read_text(encoding="utf-8"))
    if not isinstance(facts, dict):
        raise Refused(f"{RESULTS} is not an object")
    text = gzip.decompress((directory / ROWS).read_bytes()).decode("utf-8")
    return facts, se.read_rows(text)


def verdict(config: Mapping[str, Any], revision: str, jobs: Path) -> Dict[str, Any]:
    """Every run named by load.json, judged. A run that is missing, cannot be
    read or is another's is a failed run: nothing passes for want of evidence."""
    steps: Dict[str, Any] = {}
    for name, step in config["steps"].items():
        runs = []
        for rep in range(1, runs_of(config, name) + 1):
            table: Dict[str, Dict[str, int]] = {}
            cpu = UNKNOWN_CPU
            try:
                facts, rows = read_job(jobs / f"load-job-{name}-{rep}")
                cpu = _cpu(facts.get("cpu_model"))
                table, problems = judge_run(config, name, rep, revision, facts, rows)
            except FileNotFoundError:
                problems = ["no results: the run did not finish"]
            except (Refused, OSError, EOFError, ValueError, KeyError) as error:
                problems = [f"unreadable results: {type(error).__name__}: {error}"]
            runs.append(
                {"rep": rep, "cpu_model": cpu, "requests": table, "problems": problems}
            )
        passed = all(not run["problems"] for run in runs)
        word = ("pass" if passed else "fail") if step["gate"] else "recorded"
        steps[name] = {"verdict": word, "runs": runs}
    gates = [n for n, s in config["steps"].items() if s["gate"]]
    ok = bool(gates) and all(steps[name]["verdict"] == "pass" for name in gates)
    return {
        "schema": SCHEMA,
        "notice": NOTICE,
        "revision": revision,
        "config": config,
        "verdict": "pass" if ok else "fail",
        "steps": steps,
    }


def cmd_verdict(jobs: Path, out: Path, revision: str, io: Any) -> int:
    if not _SHA.fullmatch(revision):
        raise Refused(f"{revision!r} is not a commit")
    found = verdict(load_config(), revision, jobs)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    io.say(f"{NOTICE}\nrevision {revision}")
    for name, step in found["steps"].items():
        for run in step["runs"]:
            io.say(f"{name} run {run['rep']}: on {run['cpu_model']}")
            for line in describe(name, run["rep"], run["requests"]):
                io.say(line)
            for problem in run["problems"]:
                io.say(f"{name} run {run['rep']}: {problem}")
        io.say(f"{name}: {step['verdict'].upper()}")
    models = cpu_models(found)
    if len(models) > 1:
        io.say(
            f"the runs had different CPU models ({', '.join(models)}): their numbers "
            "are not comparable with each other"
        )
    io.say(f"verdict: {found['verdict'].upper()}")
    return 0 if found["verdict"] == "pass" else 1


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------
UNKNOWN_CPU = "an unknown CPU"


def _cpu(value: Any) -> str:
    """A runner's CPU model as the run recorded it, if it is a plain name."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9 ()@.,_+-]{1,120}", value):
        return value
    return UNKNOWN_CPU


def cpu_models(found: Mapping[str, Any]) -> List[str]:
    return sorted({r["cpu_model"] for s in found["steps"].values() for r in s["runs"]})


def cmd_compare(before: Path, after: Path, io: Any) -> int:
    """Two dispatches' numbers, run by run, and whether they can be compared."""
    both = [json.loads(path.read_text(encoding="utf-8")) for path in (before, after)]
    if any(not isinstance(f, dict) or f.get("schema") != SCHEMA for f in both):
        raise Refused("these are not two verdicts of scale_load.py")
    io.say(NOTICE)
    reasons = []
    if both[0]["revision"] == both[1]["revision"]:
        reasons.append("they measured the same commit")
    if both[0]["config"] != both[1]["config"]:
        reasons.append("they were judged by different limits")
    for when, found in zip(("before", "after"), both):
        io.say(f"{when}: {found['revision']}, {found['verdict'].upper()}")
        for name, step in found["steps"].items():
            for run in step["runs"]:
                io.say(f"{when}, {name} run {run['rep']}: on {run['cpu_model']}")
                for line in describe(name, run["rep"], run["requests"]):
                    io.say(f"{when}, {line}")
    models = sorted({*cpu_models(both[0]), *cpu_models(both[1])})
    if len(models) > 1 or UNKNOWN_CPU in models:
        reasons.append(f"their runs had different CPU models ({', '.join(models)})")
    for reason in reasons:
        io.say(f"the two are not comparable: {reason}")
    if not reasons:
        io.say(f"the two are comparable: every run was on {models[0]}")
    return 1 if reasons else 0


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------
def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="scale_load.py", description="A branch under a fixed rate (#2745)."
    )
    commands = top.add_subparsers(dest="command", required=True)
    commands.add_parser("image", help="the api image's name in compose.yml")
    plan = commands.add_parser("plan", help="the jobs, and the branch's commit")
    plan.add_argument("--branch", required=True)
    fixtures = commands.add_parser("fixtures", help="flags, safety checks, preload")
    fixtures.add_argument("--work", type=Path, required=True)
    run = commands.add_parser("run", help="measure one step once")
    run.add_argument("--work", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--step", required=True)
    run.add_argument("--rep", type=int, required=True)
    run.add_argument("--revision", required=True)
    judge = commands.add_parser("verdict", help="judge every run")
    judge.add_argument("--jobs", type=Path, required=True)
    judge.add_argument("--out", type=Path, required=True)
    judge.add_argument("--revision", required=True)
    compare = commands.add_parser("compare", help="two verdicts side by side")
    compare.add_argument("--before", type=Path, required=True)
    compare.add_argument("--after", type=Path, required=True)
    return top


def main(argv: Optional[Sequence[str]] = None, io: Any = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "fixtures":
            return cmd_fixtures(ss.work_dir(args.work), io or ss.Io())
        io = io or sr.Io()
        if args.command == "image":
            io.say(api_image_name())
            return 0
        if args.command == "plan":
            return cmd_plan(args.branch, io)
        if args.command == "compare":
            return cmd_compare(args.before, args.after, io)
        if args.command == "verdict":
            return cmd_verdict(args.jobs, args.out, args.revision, io)
        signal.signal(signal.SIGTERM, sr._interrupt)
        return cmd_run(
            ss.work_dir(args.work),
            args.out.resolve(),
            args.step,
            args.rep,
            args.revision,
            io,
        )
    except (Refused, ss.Refused) as err:
        print(f"refusing: {err}", file=sys.stderr)
        return 2
    except (Failed, ss.Failed) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
