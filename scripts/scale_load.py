#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Controlvar authors
# SPDX-License-Identifier: Apache-2.0
"""A fixed rate against an API image built from a branch, and a verdict (#2745).

``scripts/scale_run.py`` finds the highest rate a *release* keeps up with. This
asks one question of a *branch*: does it hold a stated rate within stated
limits? ``tests/scale/load.json`` holds the rates, the windows and the limits,
and is the only place they are written. Nothing here is for publication: every
file says so, and ``scale_evidence.py`` refuses all of them.

It runs the same stack, generator and request checks as scale_run.py, whose
code it uses. What differs: the CPU layout follows the VM's hardware-thread
pairs, a whole metrics tick falls inside the load, the api image is the one the
workflow built from the branch (its revision label must be that commit), there
are more flags, some of them with a latency safety check, and the rate is fixed.

    scale_load.py plan     --branch B [--steps S] [--runs N]
                                                     the jobs and B's commit
    scale_load.py image                              the name compose.yml gives
                                                     the api image
    scale_load.py fixtures --work W                  the flags, the safety
                                                     checks and the preload
    scale_load.py run      --work W --out O --step S --rep N --revision SHA
    scale_load.py verdict  --jobs D --out F --revision SHA [--steps S] [--runs N]
    scale_load.py compare  --before F --after F      two verdicts side by side

``run`` exits 0 when it measured, whatever it measured: only ``verdict``
judges. ``verdict`` works every number out again from the request rows, and
fails (exit 1) unless every run of every gate is there and within its limits,
and stored the rows of every evaluation it sent. A gate given fewer runs than
load.json's is recorded, never passed, and still fails on a run that is not usable:
invalid, with nothing stored, with an API that restarted, or in need of a ruling.
``compare`` exits 1 when the two cannot be compared as a whole (other limits, CPU
models or core sharing, or an unusable run), and still pairs the single runs that can.
"""

from __future__ import annotations

import argparse
import dataclasses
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
SCHEMA = "controlvar-scale-load/2"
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
#: The metrics scheduler's pause between two ticks (a test holds it to the API's).
METRICS_EVERY_MS = 15 * 60 * 1000
#: Every tick since the API started. A tick's row is written when it ends, so one
#: still running is read from its advisory lock, taken by the session's last query.
TICKS_SQL = (
    "SELECT concat_ws('|', name, floor(extract(epoch FROM began) * 1000)::bigint,"
    " coalesce(floor(extract(epoch FROM ended) * 1000)::bigint, 0), status) FROM ("
    "SELECT scheduler_name AS name, started_at AS began, completed_at AS ended, status"
    " FROM {schema}.scheduler_runs UNION ALL"
    " SELECT n, a.query_start, NULL, 'running' FROM"
    f" unnest(ARRAY{sorted(se.SCHEDULERS)}) AS n"
    " JOIN pg_locks l ON l.locktype = 'advisory' AND l.granted AND l.objid::bigint ="
    " (hashtext('experimently.scheduler.' || n)::bigint & 4294967295)"
    " JOIN pg_stat_activity a ON a.pid = l.pid) AS ticks ORDER BY began"
)
#: The database sampler's text, counting the backends that wait for a commit's
#: write-ahead log instead of every IO wait.
COMMIT_WAITS_SQL = sr.PG_SAMPLER_SQL.replace(
    sr.PG_IO_WAIT, "wait_event IN ('WALSync', 'WALWrite')"
)
_COLLECTION = re.compile(r"scale-gc\|([0-9]{13})\|([0-9]{1,12})")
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
    others = ("max_stolen_permille", "steps")
    if not isinstance(config, dict) or set(config) != {*top, *others}:
        return [f"the keys are not {', '.join((*top, *others))}"]
    problems = [f"{k} is not a whole number" for k in top if not _whole(config[k])]
    limit = config["max_stolen_permille"]
    if limit is not None and not _whole(limit):
        problems.append("max_stolen_permille is neither a whole number nor null")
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


def chosen(config: Any, steps: Optional[str], runs: Optional[int]) -> Dict[str, int]:
    """The steps of one dispatch and how often each runs: load.json's, or fewer."""
    names = (steps or "").split() or list(config["steps"])
    if len(set(names)) != len(names) or not set(names) <= set(config["steps"]):
        raise Refused(f"the steps {steps!r} are not among {' '.join(config['steps'])}")
    if runs is not None and not 1 <= runs <= config["runs"]:
        raise Refused(f"{runs} runs, not 1 to {config['runs']}")
    return {n: min(runs or config["runs"], runs_of(config, n)) for n in names}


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


def cmd_plan(branch: str, asked: Mapping[str, int], io: Any) -> int:
    jobs = [
        {"step": name, "rep": rep}
        for name, count in asked.items()
        for rep in range(1, count + 1)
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
def layout(siblings: Mapping[str, str]) -> Dict[str, str]:
    """Each container's hardware thread, from the pairs the VM reports: the API on
    cpu0, the rest of the stack on its sibling, and the generator and the sampler on
    the other core. Without pairs, each thread is a core and the order is the same."""
    threads = set(range(len(se.THREADS)))
    sound = set(siblings) == set(se.THREADS) and not se.siblings_problems(siblings)
    cores = {frozenset(se._cpus(text)) for text in siblings.values()}
    even = {len(core) for core in cores} in ({1}, {2})
    if not (sound and even and set().union(*cores) == threads):
        raise Refused(
            "no physical core is free for the load generator: the VM reports siblings "
            f"{' '.join(sorted(set(siblings.values()))) or 'none'}"
        )
    other = min(se._cpus(siblings["cpu0"]) - {0} or {1})
    sampler, generator = sorted(threads - {0, other})
    own = {"api": "0", "pg_sampler": str(sampler), "generator": str(generator)}
    return {**dict.fromkeys(se.CONTAINERS, str(other)), **own}


class Load(sr.Measurement):
    """One run of one step: scale_run.py's stack, generator and scrapes, with
    the api image checked against the branch's commit, not a release's."""

    def __init__(self, work, out, name, rep, revision, io) -> None:
        self.config = load_config()
        self.name = name
        self.revision = revision
        self.unclear: List[str] = []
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

    def lay_out(self, stack: Any, split: Mapping[str, str]) -> None:
        """Move the stack to *split*, and ask Docker and the kernel where it is."""
        for name in sr.STACK_SERVICES:
            self.docker.call(
                ["docker", "update", "--cpuset-cpus", split[name], stack.ids[name]]
            )
            seen = self.docker.inspect(stack.ids[name])
            status = self.io.read(f"/proc/{int(seen['State']['Pid'])}/status")
            allowed = re.findall(r"(?m)^Cpus_allowed_list:\s*(\S+)$", status)
            found = {sr.cpuset(seen, name), *(allowed or ["unknown"])}
            if found != {split[name]}:
                raise Refused(
                    f"{se.NAMES[name]} runs on cpu{' and cpu'.join(sorted(found))} "
                    f"after docker update, not on cpu{split[name]}"
                )
            stack.split[name] = split[name]

    def ticks(self, stack: Any) -> List[List[Any]]:
        """Each tick's scheduler, start, end (0: still running) and status."""
        text = self.query(stack, TICKS_SQL.format(schema=ss.SCHEMA))
        lines = [line.split("|") for line in text.split()]
        return [[name, int(a), int(b), status] for name, a, b, status in lines]

    def wait_for_the_metrics_tick(self, stack: Any) -> None:
        """Sleep until the next metrics tick is due in the middle of the window.
        The API's first tick runs as it starts, and each later one a fixed pause
        after the one before it."""
        ended = [tick[2] for tick in self.ticks(stack) if tick[0] == "metrics"]
        if not ended or not max(ended):
            raise Refused("no metrics tick has finished since the API started")
        window = se.ranges(self.method)
        before = window["warmup_s"] + window["gap_s"] + window["settle_s"]
        start = max(ended) + METRICS_EVERY_MS
        start -= (before + window["measure_s"] // 2) * 1000
        while start < self.io.now_ms():
            start += METRICS_EVERY_MS
        wait = (start - self.io.now_ms()) // 1000
        self.io.say(f"waiting {wait} s, for the load to contain a metrics tick")
        self.io.sleep(wait)

    def collections(self, stack: Any, since: int, until: int) -> List[List[int]]:
        """The API's full garbage collections: when each ended (ms), and its us."""
        times = ["--since", sr.utc(since), "--until", sr.utc(until)]
        log = self.docker.output(["docker", "logs", *times, stack.ids["api"]])
        return [[int(at), int(us)] for at, us in _COLLECTION.findall(log)]

    def query(self, stack: Any, sql: str) -> str:
        """One query in the stack's own postgres container."""
        return self.docker.call(
            [
                "docker",
                "exec",
                stack.ids["postgres"],
                "sh",
                "-c",
                'exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" '
                '-d "$POSTGRES_DB" -c "$1"',
                "sh",
                sql,
            ]
        ).strip()

    def stored(self, stack: Any) -> Dict[str, int]:
        """The raw_metrics rows by type: before the load and after it, never
        during it."""
        answer = self.query(stack, STORED_SQL.format(schema=ss.SCHEMA))
        counts = answer.split("|")
        if len(counts) != len(STORED) or not all(c.isdigit() for c in counts):
            raise Failed(f"the stored rows came back as {answer[:120]!r}")
        return dict(zip(STORED, map(int, counts)))

    def measure(self) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
        stack = self.stack()
        if self.io.cpu_count() != len(se.THREADS):
            raise Refused(f"the VM has {self.io.cpu_count()} hardware threads, not 4")
        host = self.host("0")
        siblings = host["thread_siblings"]
        split = layout(siblings)
        self.lay_out(stack, split)
        self.generator_thread = int(split["generator"])
        self.sampler_thread = self.driver_thread = int(split["pg_sampler"])
        problems = sr.isolation_problems(split, siblings)
        if problems:
            raise Refused("; ".join(problems))
        self.io.pin(self.driver_thread)
        if not self.collections(stack, 0, self.io.now_ms()):
            raise Refused("the api logs no collections: start the stack with up --load")
        flags = self.fixtures["flags"]
        found = len(flags["rule"]) + len(flags["plain"])
        if found != self.config["flags"]:
            raise Refused(f"{found} flags are loaded, not {self.config['flags']}")
        etag, limit = self.ruleset_facts()
        self.docker.call(["docker", "pull", "--quiet", sr.K6_IMAGE])
        rate = self.config["steps"][self.name]["rate_milli_rps"]
        self.sampler_sql = COMMIT_WAITS_SQL
        self.start_sampler(stack)
        for name in ("api", "postgres"):
            pid = int(self.docker.inspect(stack.ids[name])["State"]["Pid"])
            group = sr.cgroup_dir(self.io.read(f"/proc/{pid}/cgroup"))
            self.sampler.register(name, group)
        self.sampler.start()
        self.wait_for_the_metrics_tick(stack)
        restarts, before = self.restarts(stack), self.metrics(stack)
        self.warm_up(stack, rate, etag)
        self.io.sleep(self.config["gap_s"])
        window = se.ranges(self.method)
        directory = self.out / "step"
        stored = self.stored(stack)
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
            self.unclear.append(f"k6 exited {code}: see {directory / 'k6.log'}")
        self.io.sleep(sr.DRAIN_S)
        after = self.attempt(self.last_scrape, stack)
        records = sr.read_records((directory / "k6.csv").read_text(encoding="utf-8"))
        (directory / "k6.csv").unlink()
        rows = sr.to_rows(records)
        # Written at once: what breaks after this leaves the numbers there are.
        data = sr.rows_text(rows).encode("utf-8")
        (self.out / ROWS).write_bytes(gzip.compress(data, mtime=0))
        summary = sr.k6_summary((directory / "summary.json").read_text("utf-8"))
        self.unclear += sr.k6_counts_problems(
            summary, len(rows), sr.measured_count(rows, window["settle_s"]), code
        )
        now = self.attempt(self.stored, stack)
        self.sampler.stop()
        begin = sr.scenario_start(records) + window["settle_s"] * 1000
        end = begin + window["measure_s"] * 1000
        sampled = self.docker.output(["docker", "logs", sr.SAMPLER_NAME])
        log = self.docker.output(["docker", "logs", stack.ids["postgres"]])
        restarts = self.restarts(stack) - restarts
        presence, ticks, fallbacks = "absent", {}, None
        if after:
            try:
                first, last = se.metric_sums(before), se.metric_sums(after)
                presence, ticks = se.scheduler_ticks(before, after)
                fallbacks = se.counter_delta(first, last, se.REQUIRED_SERIES)
            except Refused as error:
                self.unclear.append(f"after the load: {error}")
        facts = {
            "schema": SCHEMA,
            "notice": NOTICE,
            "step": self.name,
            "rep": self.rep,
            "revision": self.revision,
            "config": self.config,
            "cpu_model": host["cpu_model"],
            "thread_siblings": siblings,
            "cpu_split": split,
            "window_ms": [begin, end],
            "cpu": self.cpu(begin, end),
            "cpu_every_10_s": [
                {"at_ms": at, **self.cpu(at, min(at + 10_999, end))}
                for at in range(begin, end, 10_000)
            ],
            "ticks": self.attempt(self.ticks, stack) or [],
            "full_collections_ms_us": self.collections(stack, begin, end),
            "pg_samples_ms_active_waiting_on_commit": [
                sample for sample in sr.pg_samples(sampled) if begin <= sample[0] <= end
            ],
            "checkpoints": [x[:400] for x in log.splitlines() if "checkpoint" in x],
            "sdk_rate_limit_per_minute": limit,
            "dropped": summary["dropped"],
            "limiter_fallbacks": fallbacks,
            "api_restarts": restarts,
            "unclear": self.unclear,
            "stored_rows": now and {kind: now[kind] - stored[kind] for kind in STORED},
            "scheduler_metrics": presence,
            "scheduler_ticks": ticks,
        }
        return facts, rows

    def cpu(self, begin: int, end: int) -> Dict[str, Any]:
        """Each thread's busy and stolen time, and the API's and PostgreSQL's CPU:
        no figure for a counter that went backwards, as /proc/stat's iowait can."""
        readings = self.sampler.between(begin, end)
        names = ((), ("api",), ("postgres",))
        try:
            seen = [sr.cpu_window(readings, begin, end, name) for name in names]
        except Refused:
            seen = [sr.CpuWindow(False, len(readings), {}, {})]
        cpu = {name: v for w in seen if w.sampled for name, v in w.cpu.items()}
        return {**dataclasses.asdict(seen[0]), "cpu": cpu}

    def last_scrape(self, stack: Any) -> str:
        began = self.io.now_ms()
        try:
            return self.metrics(stack)
        except Failed as error:
            # An API that is only slow is a result: wait for its answer.
            if f"exited {sr.CURL_TIMED_OUT}:" not in str(error):
                raise
            return self.metrics_after_overload(stack, began)[0]

    def attempt(self, read: Any, *args: Any) -> Any:
        """What *read* returns, or None and its error in ``unclear``, for a ruling."""
        try:
            return read(*args)
        except (Failed, Refused) as error:
            self.unclear.append(f"after the load: {error}")
            return None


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
        load.sampler.stop()
        load.cleanup()
    (out / RESULTS).write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8")
    table, problems = judge_run(config, name, rep, revision, facts, rows)
    found = conditions(config, facts, problems)
    for line in (*describe(name, rep, table), *problems, *found["reasons"]):
        io.say(line)
    io.say("measured; the verdict job judges it")
    return 0


# ---------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------
UNREADABLE = (Refused, OSError, EOFError, ValueError, LookupError)
UNREADABLE += (TypeError, AttributeError)
VALID, INVALID, MISS, RULING = "valid", "INVALID", "MISS", "NEEDS A RULING"
UNREAD = {"layout": "unknown", "cores": "unknown", "stolen_permille": None, "notes": ""}
UNREAD |= {"state": RULING, "reasons": [], "usable": False}


class Foreign(Refused):
    """The files are another run's."""


class Unmeasured(str):
    """A problem that says the API was not measured."""


def conditions(config: Any, facts: Any, problems: Sequence[str]) -> Dict[str, Any]:
    """What a run was measured under, and its state: the API restarted (a miss), what
    happened is unclear (a person rules on it), it did not measure the API (invalid),
    or valid, in that order. A ``usable`` one can be set beside another run's."""
    invalid = [p for p in problems if isinstance(p, Unmeasured)]
    seconds = config["steps"][facts["step"]]["measure_s"]
    method = se.load_config(se.CONFIG, "smoke")
    least = seconds * method["validity"]["min_sample_permille"]
    split, siblings = facts["cpu_split"], facts["thread_siblings"]
    pairs = ", ".join(sorted({str(text) for text in siblings.values()}))
    text = (
        f"API cpu{split['api']}; PostgreSQL cpu{split['postgres']}, nginx "
        f"cpu{split['web']}, Redis cpu{split['redis']}; load generator "
        f"cpu{split['generator']}, sampler cpu{split['pg_sampler']}; siblings {pairs}"
    )
    if split != layout(siblings):
        invalid.append(f"the layout is not the one for its VM: {text}")
    cpu, limit = facts["cpu"], config["max_stolen_permille"]
    stolen = [t["steal_permille"] for t in cpu["threads"].values()]
    stolen = max(stolen) if cpu["sampled"] else None
    if stolen is None:
        invalid.append("busy and stolen CPU were not recorded")
    elif limit is not None and stolen > limit:
        invalid.append(f"stolen CPU: {stolen} per mille, at most {limit}")
    if cpu["samples"] * sr.CPU_SAMPLE_S * 1000 < least:
        invalid.append(f"{cpu['samples']} CPU samples in a {seconds} s window")
    waits = len(facts.get("pg_samples_ms_active_waiting_on_commit") or [])
    few = waits * sr.PG_SAMPLE_S * 1000 < least
    begin, end = facts["window_ms"]
    if not any(
        name == "metrics" and begin <= started and 0 < ended <= end
        for name, started, ended, _ in facts["ticks"]
    ):
        invalid.append("no metrics tick started and ended inside the load")
    unclear, restarts = facts["unclear"], facts["api_restarts"]
    state = MISS if restarts else RULING if unclear else INVALID if invalid else VALID
    return {
        "layout": text,
        # What a layout shares; the numbers of its threads are only names.
        "cores": f"{len(set(siblings.values()))} physical cores",
        "stolen_permille": stolen,
        "state": state,
        "reasons": [*unclear, *invalid],
        "notes": f"; only {waits} samples of commit waits" if few else "",
        "usable": state == VALID and bool((facts["stored_rows"] or {}).get("all")),
    }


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
        if facts[key] != wanted:
            raise Foreign(f"its {key} is not this run's")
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
    # The counters span the warm-up too; the recorded times tell the window's ticks.
    begin, end = facts["window_ms"]
    ended = {(t[0], t[3]) for t in facts["ticks"] if begin <= t[2] <= end}
    if step["gate"] and ("safety", "success") not in ended:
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
    # A run that dropped requests is a miss, whatever else was late or empty.
    kind = str if facts.get("dropped") else Unmeasured
    late = se.percentile(sorted(se._number(r, "start_lag_us") for r in window), 99)
    most = method["validity"]["max_start_lag_p99_us"]
    if late > most:
        text = kind(
            f"the generator started requests late (p99 {late} us, at most {most}): "
            "the run does not measure the API"
        )
        problems.append(text)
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
            problems.append(kind(f"{request}: no request was measured"))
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


def job_directory(jobs: Path, name: str, rep: int) -> Path:
    """Where a run's files are. download-artifact puts a single artifact straight
    into *jobs*: those are this run's only if they name its step and its rep."""
    directory = jobs / f"load-job-{name}-{rep}"
    if directory.exists() or not (jobs / RESULTS).exists():
        return directory
    facts = json.loads((jobs / RESULTS).read_text(encoding="utf-8"))
    return jobs if (facts["step"], facts["rep"]) == (name, rep) else directory


def verdict(config: Any, revision: str, jobs: Path, asked: Any) -> Dict[str, Any]:
    """Every run that was asked for, judged. A run that is missing, cannot be
    read or is another's is a failed run: nothing passes for want of evidence."""
    steps: Dict[str, Any] = {}
    for name, count in asked.items():
        runs = []
        for rep in range(1, count + 1):
            table: Dict[str, Dict[str, int]] = {}
            cpu = UNKNOWN_CPU
            found: Dict[str, Any] = dict(UNREAD)
            try:
                facts, rows = read_job(job_directory(jobs, name, rep))
                cpu = _cpu(facts.get("cpu_model"))
                table, problems = judge_run(config, name, rep, revision, facts, rows)
                found = conditions(config, facts, problems)
            except Foreign as error:
                problems, found["state"] = [str(error)], INVALID
            except FileNotFoundError:
                problems = ["no results: the run did not finish"]
            except UNREADABLE as error:
                problems = [f"unreadable results: {type(error).__name__}: {error}"]
            runs.append(
                {"rep": rep, "cpu_model": cpu, "requests": table, "problems": problems}
                | found
            )
        passed = all(run["state"] == VALID and not run["problems"] for run in runs)
        whole = config["steps"][name]["gate"] and count == config["runs"]
        word = ("pass" if passed else "fail") if whole else "recorded"
        steps[name] = {"verdict": word, "runs": runs}
    words = {step["verdict"] for step in steps.values()} - {"recorded"}
    word = "fail" if "fail" in words else "pass" if words else "recorded"
    return {
        "schema": SCHEMA,
        "notice": NOTICE,
        "revision": revision,
        "config": config,
        "verdict": word,
        "steps": steps,
    }


def cmd_verdict(jobs: Path, out: Path, revision: str, asked: Any, io: Any) -> int:
    if not _SHA.fullmatch(revision):
        raise Refused(f"{revision!r} is not a commit")
    config = load_config()
    found = verdict(config, revision, jobs, asked)
    limit = config["max_stolen_permille"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    io.say(f"{NOTICE}\nrevision {revision}")
    for name, step in found["steps"].items():
        for run in step["runs"]:
            io.say(f"{name} run {run['rep']}: on {run['cpu_model']}")
            io.say(
                f"{name} run {run['rep']}: {run['state']}; {run['layout']}; "
                f"stolen CPU {run['stolen_permille']} per mille "
                f"(limit {'unset' if limit is None else limit}){run['notes']}"
            )
            for line in describe(name, run["rep"], run["requests"]):
                io.say(line)
            for problem in dict.fromkeys(run["reasons"] + run["problems"]):
                io.say(f"{name} run {run['rep']}: {problem}")
        io.say(f"{name}: {step['verdict'].upper()}")
    models = cpu_models(found)
    if len(models) > 1:
        io.say(
            f"the runs had different CPU models ({', '.join(models)}): their numbers "
            "are not comparable with each other"
        )
    io.say(f"verdict: {found['verdict'].upper()}")
    runs = [run for step in found["steps"].values() for run in step["runs"]]
    every = found["verdict"] == "pass" or all(run["usable"] for run in runs)
    ruling = any(run["state"] == RULING for run in runs)
    return 0 if every and not ruling and found["verdict"] != "fail" else 1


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


def pairs_of(both: Sequence[Mapping[str, Any]]) -> List[str]:
    """Each usable run before beside one usable run after, of the same step, CPU model
    and core sharing; a run is in one pair at most."""
    lines, kind = [], ("usable", "cpu_model", "cores")
    for name, step in both[0]["steps"].items():
        left = list(both[1]["steps"].get(name, {"runs": []})["runs"])
        for run in step["runs"]:
            same = [r for r in left if all(r[k] == run[k] for k in kind)]
            if same and run["usable"] and run["cpu_model"] != UNKNOWN_CPU:
                left.remove(same[0])
                text = f"pair: {name}, run {run['rep']} before and run {same[0]['rep']}"
                lines.append(
                    f"{text} after, both on {run['cpu_model']}, {run['cores']}"
                )
    return lines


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
    pairs = [] if reasons else pairs_of(both)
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
    runs = [r for f in both for s in f["steps"].values() for r in s["runs"]]
    cores = sorted({run["cores"] for run in runs})
    if len(cores) > 1:
        reasons.append(f"their runs shared cores differently ({', '.join(cores)})")
    if not all(run["usable"] for run in runs):
        reasons.append("not every run was valid, with an API that stored its rows")
    for line in pairs:
        io.say(line)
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
    plan.add_argument("--steps", help="some of load.json's, space-separated")
    plan.add_argument("--runs", type=int, help="fewer runs of each gate")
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
    judge.add_argument("--steps", help="as given to plan")
    judge.add_argument("--runs", type=int, help="as given to plan")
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
            asked = chosen(load_config(), args.steps, args.runs)
            return cmd_plan(args.branch, asked, io)
        if args.command == "compare":
            return cmd_compare(args.before, args.after, io)
        if args.command == "verdict":
            asked = chosen(load_config(), args.steps, args.runs)
            return cmd_verdict(args.jobs, args.out, args.revision, asked, io)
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
