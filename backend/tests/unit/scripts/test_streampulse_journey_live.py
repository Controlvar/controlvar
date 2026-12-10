"""The StreamPulse traffic generator's live journey mode (``--scenario NAME``).

A journey run takes no default URL, is bounded by ``--max-ticks`` (one session per
device), sends device n as ``streampulse-l<seed>-<n:06d>`` from that device's own random
stream, paces arrivals by the scenario's rhythm, stays under 4,000 requests a minute,
sends no start-up probe, stops with exit 5 on a device the server drops, and with
``--ledger`` records every tracking request and its answer in ledger v1. Each test runs
the generator against a fake API and a fake clock, with a URL nothing listens on and a
placeholder key.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections import Counter

import pytest

from backend.tests.unit.scripts import streampulse_journey as sj

pytestmark = [pytest.mark.unit]

traffic = sj.traffic
BASELINE = sj.BASELINE
#: How far two per-arm rates may be apart: 3.29 standard errors of their difference
#: (two-sided 99.9%), with the rate pooled.
Z_BOUND = 3.29


def call_user(call: tuple) -> str:
    """The device a logged call was for."""
    _, kind, args = call
    return args[0][0]["user_id"] if kind == "batch" else args[1]


def first_calls(api: sj.FakeApi) -> dict[str, float]:
    """Each device's first call time (its first flag evaluation)."""
    seen: dict[str, float] = {}
    for at, kind, args in api.calls:
        if kind == "evaluate_flag":
            seen.setdefault(args[1], at)
    return seen


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------


def test_journey_mode_without_an_api_url_is_refused_and_sends_nothing():
    argv = [
        "--scenario",
        "baseline",
        "--seed",
        "1",
        "--api-key",
        sj.APP_KEY,
        "--max-ticks",
        "5",
    ]
    code, _, err, api = sj.run(argv)
    assert code == 2 and "no default URL" in err, err
    assert api.made_with == [] and api.calls == []


@pytest.mark.parametrize(
    "argv,needle",
    [
        (
            ["--scenario", "nope", "--seed", "1"],
            "the scenarios are: baseline, adoption",
        ),
        (sj.live_argv()[:2] + sj.live_argv()[4:], "needs --seed"),
        (sj.live_argv(ticks=0), "--max-ticks above 0"),
        (sj.live_argv("--duration", "60"), "--duration does not take --scenario"),
        (sj.live_argv("--dry-run"), "--dry-run does not take --scenario"),
        (sj.live_argv("--devices", "10"), "--devices does not take --scenario"),
        (
            sj.live_argv("--population-seed", "3"),
            "--population-seed does not take --scenario",
        ),
        (
            sj.live_argv("--incident", "android12"),
            "--incident does not take --scenario",
        ),
        (sj.live_argv("--clock-speed", "0.5"), "--clock-speed is 1-10080"),
        (sj.live_argv("--clock-speed", "10081"), "--clock-speed is 1-10080"),
        (sj.live_argv("--clock-speed", "nan"), "--clock-speed is 1-10080"),
        (sj.live_argv("--clock-speed", "inf"), "--clock-speed is 1-10080"),
        (sj.live_argv("--rate", "7"), "over the 4,000 a minute ceiling"),
        (
            sj.live_argv("--rate", "1", "--clock-speed", "7"),
            "over the 4,000 a minute ceiling",
        ),
        (
            sj.live_argv("--exclusion-group", "G"),
            "--exclusion-group goes with --plan-out",
        ),
        (
            ["--seed", "1", "--ledger", "L", "--api-key", sj.APP_KEY],
            "--ledger needs --scenario",
        ),
        (
            ["--clock-speed", "2", "--api-key", sj.APP_KEY],
            "--clock-speed needs --scenario",
        ),
        (
            ["--backfill-days", "3", "--plan-out", "P", "--exclusion-group", "G"],
            "--backfill-days, --plan-out, --exclusion-group needs --scenario",
        ),
    ],
)
def test_an_incomplete_or_too_fast_journey_run_is_refused(argv, needle):
    code, _, err, api = sj.run(argv)
    assert code == 2 and needle in err, err
    assert api.made_with == [] and api.calls == []


DEFAULT_ARGV = [
    "--api-url",
    sj.API_URL,
    "--api-key",
    sj.APP_KEY,
    "--max-ticks",
    "1",
    "--no-probe",
]


@pytest.mark.regression
@pytest.mark.parametrize("rate", ["nan", "inf", "-inf", "-1", "0"])
@pytest.mark.parametrize("journey", [False, True], ids=["default", "journey"])
def test_a_rate_that_is_not_a_finite_number_above_0_is_refused(rate, journey):
    """--rate nan passed the old ``<= 0`` check and ran unpaced in default mode."""
    argv = (sj.live_argv() if journey else DEFAULT_ARGV) + [f"--rate={rate}"]
    code, _, err, api = sj.run(argv)
    assert code == 2 and "--rate must be > 0 and finite" in err, err
    assert api.made_with == [] and api.calls == []


def test_the_rate_ceiling_and_clock_speed_bounds_are_inclusive():
    # 6.6 sessions a second x 10 requests x 60 s = 3,960 a minute.
    code, _, err, api = sj.run(sj.live_argv("--rate", "6.6", ticks=3))
    assert code == 0, err
    code, _, err, api = sj.run(
        sj.live_argv("--rate", "0.0006", "--clock-speed", "10080", ticks=2)
    )
    assert code == 0, err
    assert len(api.users()) == 2


# ---------------------------------------------------------------------------
# Devices, arrivals and pacing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ticks", [1, 37])
def test_max_ticks_k_sends_exactly_k_new_devices_and_no_start_up_probe(ticks):
    code, out, err, api = sj.run(sj.live_argv(seed=4, ticks=ticks))
    assert code == 0, err
    assert api.users() == [
        traffic.journey_device_id("l", 4, n) for n in range(1, ticks + 1)
    ]
    assert len(api.calls) == traffic.REQUESTS_PER_SESSION * ticks
    assert not {call_user(c) for c in api.calls} & {
        d.device_id for d in traffic.PRESET_DEVICES
    }
    assert api.made_with == [(sj.API_URL, sj.APP_KEY)]
    assert f"ticks={ticks} " in out and f"devices={ticks} " in out
    assert "Device presets" not in out


def test_a_seed_gives_the_same_devices_and_each_device_draws_from_its_own_stream():
    _, _, _, one = sj.run(sj.live_argv(ticks=30))
    _, _, _, two = sj.run(sj.live_argv(ticks=30))
    _, _, _, other = sj.run(sj.live_argv(seed=2, ticks=30))
    assert [c[1:] for c in one.calls] == [c[1:] for c in two.calls]
    assert [c[1:] for c in one.calls] != [c[1:] for c in other.calls]
    # Device 17 alone sends exactly what device 17 of the whole run sent.
    alone = sj.FakeApi()
    client = traffic.JourneyClient(
        alone, traffic.RateGuard(lambda: 0.0, lambda s: None)
    )
    walk = traffic.Walk.from_scenario(BASELINE)
    origin = int(sj.LIVE_START.timestamp())
    arrivals = BASELINE.rhythm.arrivals(
        traffic.random.Random("1:arrivals"), 3.0, origin
    )
    at = [next(arrivals) for _ in range(17)][-1]
    traffic.run_journey_session(
        client, BASELINE, walk, 1, 17, at - origin, traffic.Stats()
    )
    user = traffic.journey_device_id("l", 1, 17)
    in_run = [c[1:] for c in one.calls if call_user(c) == user]
    assert in_run and [c[1:] for c in alone.calls] == in_run


def test_a_devices_attributes_are_drawn_from_its_own_stream_and_sent_with_every_call():
    _, _, _, api = sj.run(sj.live_argv(ticks=20))
    for n in range(1, 21):
        device_id = traffic.journey_device_id("l", 1, n)
        drawn = traffic.random_device(
            traffic.random.Random(f"1:{device_id}"), device_id
        )
        contexts = [
            args[2]
            for _, kind, args in api.calls
            if kind != "batch" and args[1] == device_id
        ]
        assert len(contexts) == 9 and all(c == drawn.attributes() for c in contexts), (
            device_id
        )


def test_with_the_adoption_scenario_each_device_sends_the_version_of_its_arrival():
    """At a clock speed of one week a minute the run's clock covers two weeks: 3.2.1 is
    rare at first and common at the end, and a device that drew 3.2.1 runs 3.2.0 before
    its upgrade."""
    time = sj.FakeTime()
    argv = sj.live_argv(
        "--rate", "0.0003", "--clock-speed", "10080", ticks=400, scenario="adoption"
    )
    code, _, err, api = sj.run(argv, time=time)
    assert code == 0, err
    versions: dict[str, set] = {}
    for _, kind, args in api.calls:
        if kind != "batch":
            versions.setdefault(args[1], set()).add(args[2]["app_version"])
    assert all(len(v) == 1 for v in versions.values())
    order = [next(iter(versions[u])) for u in api.users()]
    early, late = order[:60], order[-60:]
    assert early.count("3.2.1") <= 3 and late.count("3.2.1") >= 40, (early, late)
    origin = int(sj.LIVE_START.timestamp())
    arrivals = BASELINE.rhythm.arrivals(
        traffic.random.Random("1:arrivals"), 0.0003, origin
    )
    for n, user in enumerate(api.users(), 1):
        at = next(arrivals)
        drawn = traffic.random_device(traffic.random.Random(f"1:{user}"), user)
        draw = traffic.random.Random(f"1:{user}:upgrade").random()
        lag = sj.ADOPTION.adoption.lag(draw)
        upgraded = lag is not None and at - origin >= lag * 86400
        expected = (
            "3.2.1"
            if upgraded
            else ("3.2.0" if drawn.app_version == "3.2.1" else drawn.app_version)
        )
        assert order[n - 1] == expected, (user, order[n - 1], expected)


@pytest.mark.parametrize("rate,speed", [(2.0, 1.0), (0.5, 4.0), (0.01, 600.0)])
def test_each_device_is_sent_when_the_rhythm_and_rate_say(rate, speed):
    """Device n goes at the start plus (arrival n - the clock's start) / clock speed, the
    arrivals drawn at --rate sessions a second of the run's clock."""
    time = sj.FakeTime()
    code, _, err, api = sj.run(
        sj.live_argv("--rate", f"{rate:g}", "--clock-speed", f"{speed:g}", ticks=40),
        time=time,
    )
    assert code == 0, err
    origin = int(sj.LIVE_START.timestamp())
    arrivals = BASELINE.rhythm.arrivals(
        traffic.random.Random("1:arrivals"), rate, origin
    )
    due = [1000.0 + (next(arrivals) - origin) / speed for _ in range(40)]
    sent = list(first_calls(api).values())
    assert sent == pytest.approx(due, abs=1e-6), (sent[:5], due[:5])


def test_the_rate_guard_lets_no_more_than_its_limit_through_in_any_minute_and_skips_nothing():
    time = sj.FakeTime()
    guard = traffic.RateGuard(time.clock, time.sleep, limit=5)
    sent = []
    for _ in range(12):
        guard.wait()
        sent.append(time.now)
    assert len(sent) == 12 and guard.waits > 0
    for at in sent:
        assert sum(at - 60 < other <= at for other in sent) <= 5, sent
    assert sent[5] == pytest.approx(sent[0] + 60)


def test_a_journey_run_waits_at_the_ceiling_rather_than_dropping_a_device(monkeypatch):
    monkeypatch.setattr(traffic, "RATE_CEILING_PER_MINUTE", 60)
    # 0.1 sessions a second x 10 x 60 = 60 a minute at the peak: allowed, and the
    # devices' bursts reach the ceiling.
    time = sj.FakeTime()
    code, _, err, api = sj.run(sj.live_argv("--rate", "0.1", ticks=300), time=time)
    assert code == 0, err
    assert len(api.users()) == 300
    times = [at for at, _, _ in api.calls]
    worst = max(sum(at - 60 < other <= at for other in times) for at in times)
    assert worst == 60, worst


# ---------------------------------------------------------------------------
# Live traffic and the plan agree
# ---------------------------------------------------------------------------


def test_plan_and_live_traffic_convert_alike_per_arm():
    """Each arm's primary-metric rate in a 28-day plan and in 8,000 live devices at seed
    1 are within Z_BOUND standard errors of each other: one walk, one set of rates."""
    planned = sj.plan_arm_rates(sj.plan_lines(sj.plan_text(days=28)))
    code, _, err, api = sj.run(sj.live_argv(ticks=8000))
    assert code == 0, err
    answers = {}
    for _, kind, args in api.calls:
        if kind == "assign":
            answer = sj.FakeApi().assign(*args)
            if answer["assigned"]:
                answers[args[1], args[0]] = answer["variant_name"]
    metrics = traffic._scenarios.ARM_METRICS
    converted = {
        (e["user_id"], e["experiment_key"])
        for e in api.bodies()
        if "experiment_key" in e and e["event_name"] == metrics[e["experiment_key"]]
    }
    live = sj.arm_rates(answers, converted)
    assert set(live) == set(planned)
    gaps = {}
    for arm, (n1, k1) in planned.items():
        n2, k2 = live[arm]
        pooled = (k1 + k2) / (n1 + n2)
        if pooled in (0.0, 1.0):
            gaps[arm] = 0.0 if k1 / n1 == k2 / n2 else float("inf")
            continue
        error = (pooled * (1 - pooled) * (1 / n1 + 1 / n2)) ** 0.5
        gaps[arm] = round(abs(k1 / n1 - k2 / n2) / error, 2)
    assert max(gaps.values()) <= Z_BOUND, gaps


#: A seed-1 live journey run of 1,000 devices against ``FakeApi``: every call in the
#: order sent, its kind and arguments (bodies and contexts included, no times), one
#: canonical JSON line each. The count, the sha256 of all the lines, and a 16-hex sha256
#: per 500 lines.
LIVE_CALLS_SEED_1 = 10000
LIVE_SHA256_SEED_1 = "1d03c5e5c01ed4f4869e1db8eef935762426c8fa8ebd92919edcf84e25ac1185"
LIVE_CHUNKS_SEED_1 = [
    "71cf77950b3197ff",
    "49a44cbbeb9b6d0f",
    "25084818e98de409",
    "24702d43daaa2e6b",
    "8e15f5af05cee1be",
    "ef9500e186a313dc",
    "9e54fad569237072",
    "7f79895592e36652",
    "99905bb0cc908d10",
    "dac6f2f5352f1dd8",
    "4daa34a4bc376909",
    "84843090d803d314",
    "060ce3156bca841f",
    "96b850dd7d912956",
    "39344298c4069b89",
    "6c5c1dcda97aedbd",
    "1cf4febd1719e0ce",
    "e13993b7f3bc2f7e",
    "41f0b46f24eae11d",
    "f327efe8f825d235",
]
LIVE_CHUNK = 500


def live_stream(api: sj.FakeApi) -> list[str]:
    return [
        json.dumps([kind, *args], sort_keys=True, separators=(",", ":"))
        for _, kind, args in api.calls
    ]


def _sha(lines: list[str]) -> str:
    return hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()


def test_the_live_journey_stream_at_seed_1_is_pinned():
    """Any change to what live journey traffic sends (a rate, a draw, a body, a
    context) moves this, as the plan's pins do for history: the per-arm bound above is
    too wide to see a few points."""
    code, _, err, api = sj.run(sj.live_argv(ticks=1000))
    assert code == 0, err
    lines = live_stream(api)
    chunks = [
        _sha(lines[start : start + LIVE_CHUNK])[:16]
        for start in range(0, len(lines), LIVE_CHUNK)
    ]
    if (len(lines), _sha(lines)) != (LIVE_CALLS_SEED_1, LIVE_SHA256_SEED_1):
        first = next(
            (i for i, (a, b) in enumerate(zip(chunks, LIVE_CHUNKS_SEED_1)) if a != b),
            min(len(chunks), len(LIVE_CHUNKS_SEED_1)),
        )
        line = lines[first * LIVE_CHUNK][:600] if first < len(chunks) else "(none)"
        pytest.fail(
            f"the live stream moved: {len(lines)} calls (pinned {LIVE_CALLS_SEED_1});"
            f" first differing chunk {first}, whose first call is now {line}"
        )
    assert chunks == LIVE_CHUNKS_SEED_1


# ---------------------------------------------------------------------------
# Dropped devices, timestamps, the ledger
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "api_kwargs,code,needle,ledger_says",
    [
        (
            {"fail": 429, "attempts": 3},
            5,
            "answered 429 after 3 attempt(s)",
            "1 device dropped",
        ),
        ({"failure_count": 1}, 5, "did not store 1 of", "1 device dropped"),
        ({"fail": 400}, 5, "answered 400", "1 device dropped"),
        ({"fail": 0}, 4, "Cannot reach", "got no answer"),
        ({"fail": 401}, 2, "API key", "the run stopped: the API answered 401"),
    ],
)
def test_a_dropped_device_stops_the_run_and_its_ledger_says_so(
    api_kwargs, code, needle, ledger_says, tmp_path
):
    """The run stops at the first dropped device, and the ledger's end lists why, so the
    ledger alone shows the run failed. The fake API allows 50 calls: a drop path that
    carried on fails here at once instead of looping."""
    time = sj.FakeTime()
    api = sj.FakeApi(time=time, max_calls=50, **api_kwargs)
    ledger_path = tmp_path / "ledger.jsonl"
    got, _, err, _ = sj.run(
        sj.live_argv("--ledger", str(ledger_path), ticks=20), api=api, time=time
    )
    assert got == code and needle in err, err
    if code == 5:
        assert "1 device dropped" in err and "refusing to report" in err
    assert len(api.users()) == 1, "the run stopped at the first dropped device"
    text = ledger_path.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in text.splitlines()]
    assert lines[-1]["kind"] == "end"
    assert ledger_says in " ".join(lines[-1]["errors"]), lines[-1]
    with pytest.raises(sj.ledger.LedgerRefused, match=re.escape(ledger_says)):
        sj.ledger_records(text)
    answered = [r for r in lines if r["kind"] in ("assign", "batch")]
    if api_kwargs.get("fail"):
        assert [r["status"] for r in answered] == [api_kwargs["fail"]]
        assert [r["attempts"] for r in answered] == [api_kwargs.get("attempts", 1)]
        assert lines[-1]["counts"]["429"] == (1 if api_kwargs["fail"] == 429 else 0)
    elif "fail" in api_kwargs:
        assert answered == []  # no answer came, so none is recorded
    else:
        assert [r["failure_count"] for r in answered if r["kind"] == "batch"] == [1]


class InterruptedApi(sj.FakeApi):
    """Stopped by hand (Ctrl-C) as the first batch goes out."""

    def batch(self, events: list) -> dict:
        raise KeyboardInterrupt


def test_an_interrupted_run_exits_130_and_its_ledger_says_so(tmp_path):
    time = sj.FakeTime()
    api = InterruptedApi(time=time, max_calls=50)
    path = tmp_path / "ledger.jsonl"
    code, out, _, _ = sj.run(
        sj.live_argv("--ledger", str(path), ticks=5), api=api, time=time
    )
    assert code == 130 and "interrupted" in out
    with pytest.raises(sj.ledger.LedgerRefused, match="the run was interrupted"):
        sj.ledger_records(path.read_text(encoding="utf-8"))


def test_a_server_error_refuses_the_ledger_and_closes_it(tmp_path):
    time = sj.FakeTime()
    api = sj.FakeApi(time=time, fail=503, max_calls=50)
    path = tmp_path / "ledger.jsonl"
    code, _, err, _ = sj.run(
        sj.live_argv("--ledger", str(path), ticks=5), api=api, time=time
    )
    assert code == 5 and "the ledger refused the run" in err, err
    last = path.read_text(encoding="utf-8").splitlines()[-1]
    assert '"kind":"end"' in last and "503" in last
    with pytest.raises(sj.ledger.LedgerRefused, match="the run was refused"):
        sj.ledger_records(path.read_text(encoding="utf-8"))


def test_a_live_ledger_passes_the_reader_and_the_event_contract(tmp_path):
    path = tmp_path / "ledger.jsonl"
    code, out, err, api = sj.run(sj.live_argv("--ledger", str(path), ticks=300))
    assert code == 0, err
    records = sj.ledger_records(path.read_text(encoding="utf-8"))
    start = records[0]
    assert start["source"].endswith("--scenario baseline") and start["seed"] == 1
    assert [e["exp"] for e in start["experiments"]] == list(traffic.EXPERIMENT_KEYS)
    assert {e["status"] for e in start["experiments"]} == {"active"}
    assert start["declared"] == {
        "app": "streampulse",
        "scenario": "baseline",
        "bandits": [],
    }
    planted = {
        (p["exp"], p["name"], p["event_name"]): p["rate"] for p in start["planted"]
    }
    assert planted[traffic.PUSH_KEY, "three_weekly", "notification_open"] == 0.27
    assert [p for p in start["planted"] if p["event_name"] == "share"][0][
        "of"
    ] == "wrapped_view"
    assert len(planted) == sum(
        len(t) for e in BASELINE.arm_rates.values() for t in e.values()
    )
    sent_assigns = [c for c in api.calls if c[1] == "assign"]
    sent_batches = [c for c in api.calls if c[1] == "batch"]
    counts = records[-1]["counts"]
    assert (counts["assign"], counts["batch"], counts["event"]) == (
        len(sent_assigns),
        len(sent_batches),
        len(api.bodies()),
    )
    assert counts["429"] == 0 and counts["flag"] == 0
    reasons = Counter(r["reason"] for r in records if r["kind"] == "assign")
    assert reasons["holdout"] > 0 and reasons["mutual_exclusion"] > 0
    expected = sj.contract.valid_events(records)
    assert expected.rate_limited == 0 and expected.rejected_events == 0
    for key in traffic.EXPERIMENT_KEYS:
        experiment = expected.experiments[key]
        assert (
            experiment.variant_mismatches == () and experiment.variant_conflicts == ()
        )
        assigned = sum(
            1
            for r in records
            if r["kind"] == "assign" and r["exp"] == key and r["assigned"]
        )
        assert experiment.total_users == assigned
    push = expected.experiments[traffic.PUSH_KEY]
    openers = {
        e["user_id"]
        for e in api.bodies()
        if e.get("experiment_key") == traffic.PUSH_KEY
        and e["event_name"] == "notification_open"
    }
    assert (
        sum(push.converting_users(v, "notification_open") for v in push.variants)
        == len(openers)
        > 0
    )


def test_no_body_or_assign_carries_a_timestamp():
    _, _, _, api = sj.run(sj.live_argv(ticks=200))
    assert api.bodies() and not [e for e in api.bodies() if "timestamp" in e]
    sent = [args for _, kind, args in api.calls if kind != "batch"]
    assert sent and not [a for a in sent if "timestamp" in a[2]]


def test_the_api_key_reaches_no_ledger_line_and_no_printed_text(tmp_path):
    path = tmp_path / "ledger.jsonl"
    code, out, err, api = sj.run(sj.live_argv("--ledger", str(path), ticks=50))
    assert code == 0, err
    text = path.read_text(encoding="utf-8")
    for where in (text, out, err):
        assert sj.APP_KEY not in where and sj.APP_KEY[:4] not in where
    assert api.made_with == [(sj.API_URL, sj.APP_KEY)]


def test_a_ledger_whose_key_it_cannot_register_is_refused_before_anything_is_sent(
    tmp_path,
):
    argv = sj.live_argv("--ledger", str(tmp_path / "l.jsonl"))
    argv[argv.index(sj.APP_KEY)] = "short"
    code, _, err, api = sj.run(argv)
    assert code == 2 and "at least 8 characters" in err, err
    assert api.made_with == [] and "short" not in err


def test_a_ledger_without_the_ground_truth_library_is_refused_naming_its_path(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(traffic, "GROUND_TRUTH_ROOT", tmp_path / "nowhere")
    code, _, err, api = sj.run(sj.live_argv("--ledger", str(tmp_path / "l.jsonl")))
    assert code == 2 and str(tmp_path / "nowhere" / "ground_truth") in err, err
    assert api.made_with == [] and not (tmp_path / "l.jsonl").exists()


def test_the_api_client_reports_each_requests_final_status_and_attempts(monkeypatch):
    import urllib.error

    answers = iter(
        [
            urllib.error.HTTPError(
                "u", 429, "Too Many", {"Retry-After": "0"}, io.BytesIO(b"{}")
            )
            for _ in range(3)
        ]
    )

    def urlopen(req, timeout):
        raise next(answers)

    monkeypatch.setattr(traffic.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(traffic.time, "sleep", lambda seconds: None)
    client = traffic.ApiClient(sj.API_URL, sj.APP_KEY)
    with pytest.raises(traffic.ApiError) as raised:
        client.assign(traffic.PUSH_KEY, "u-1", {})
    assert raised.value.status == 429
    assert (client.last_status, client.last_attempts) == (429, 3)

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"variant_name": "daily", "assigned": true}'

    monkeypatch.setattr(
        traffic.urllib.request, "urlopen", lambda req, timeout: Answer()
    )
    assert client.assign(traffic.PUSH_KEY, "u-1", {})["variant_name"] == "daily"
    assert (client.last_status, client.last_attempts) == (200, 1)
