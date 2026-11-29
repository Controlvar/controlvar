"""What the demo seeds and traffic generators produce by default is pinned.

``demo_golden.py`` regenerates, in its own interpreter, every call the two
traffic generators make for 1,000 ShopLab visitors and 1,000 StreamPulse
sessions in each incident mode, every row the two seeds' history adds, and the
three dry runs, and this file holds them to ``golden/demo_default_output.json``.
A change that keeps the defaults (a refactor, a new option that is off by
default) leaves the golden as it is. A change that moves a default output
fails here, naming the stream, the first chunk of ``CHUNK`` items that differs
and that chunk's first item as it is now; if the move is intended, regenerate
with ``python -B -m backend.tests.unit.scripts.demo_golden --write``.

The history is dated from ``FIXED_NOW``, which the helper puts in place of
each seed's ``now_utc``; the window test fails if it no longer reaches the
seed.
"""

from __future__ import annotations

import difflib
import functools
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from typing import Any

import pytest

from backend.tests.unit.scripts import demo_golden as dg

pytestmark = [pytest.mark.unit]

GOLDEN_LIMIT = 64 * 1024
HISTORY_ASSIGNMENTS = {"shoplab-history": 16_000, "streampulse-history": 15_000}


@functools.lru_cache(maxsize=1)
def regenerated() -> dict[str, Any]:
    env = {
        **os.environ,
        "PYTHONPATH": str(dg.REPO_ROOT),
        "APP_ENV": "test",
        "ENVIRONMENT": "test",
        "TESTING": "true",
    }
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "backend.tests.unit.scripts.demo_golden",
            "--print",
        ],
        cwd=dg.REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    lines = [line for line in result.stdout.splitlines() if line.startswith(dg.MARKER)]
    assert len(lines) == 1, result.stdout[-4000:] + result.stderr[-4000:]
    return json.loads(lines[0][len(dg.MARKER) :])


@functools.lru_cache(maxsize=1)
def golden() -> dict[str, Any]:
    return json.loads(dg.GOLDEN.read_text(encoding="utf-8"))


def stream_problem(
    name: str, want: dict[str, Any], got: dict[str, Any], firsts: list[str]
) -> str | None:
    if want == got:
        return None
    chunk = next(
        (
            index
            for index, (a, b) in enumerate(zip(want["chunks"], got["chunks"]))
            if a != b
        ),
        min(len(want["chunks"]), len(got["chunks"])),
    )
    start = chunk * dg.CHUNK
    end = min(start + dg.CHUNK, max(want["items"], got["items"])) - 1
    first = firsts[chunk][:1000] if chunk < len(firsts) else "(no such chunk now)"
    return (
        f"{name}: the default output moved. First differing chunk {chunk}, items"
        f" {start}-{end}; golden {want['items']} items ({want['bytes']} bytes), now"
        f" {got['items']} items ({got['bytes']} bytes). That chunk's first item now:"
        f" {first}"
    )


def test_the_golden_is_small_and_names_every_stream_and_dry_run():
    assert dg.GOLDEN.stat().st_size <= GOLDEN_LIMIT
    data = golden()
    assert tuple(data["streams"]) == tuple(sorted(dg.STREAMS))
    assert sorted(data["dry_runs"]) == sorted(dg.DRY_RUNS)
    assert data["fixed_now"] == dg.FIXED_NOW.isoformat()
    assert data["chunk"] == dg.CHUNK


def test_the_golden_holds_neither_placeholder_key():
    text = dg.GOLDEN.read_text(encoding="utf-8")
    assert dg.APP_KEY not in text
    assert dg.SERVER_KEY not in text


@pytest.mark.parametrize("name", dg.STREAMS)
def test_each_stream_is_the_golden(name):
    now = regenerated()
    problem = stream_problem(
        name,
        golden()["streams"][name],
        now["golden"]["streams"][name],
        now["firsts"][name],
    )
    assert problem is None, problem


@pytest.mark.parametrize("name", dg.DRY_RUNS)
def test_each_dry_run_is_the_golden(name):
    want = golden()["dry_runs"][name]
    got = regenerated()["golden"]["dry_runs"][name]
    diff = list(
        difflib.unified_diff(
            want.splitlines(), got.splitlines(), "golden", "now", lineterm="", n=1
        )
    )
    assert want == got, f"the {name} dry run moved:\n" + "\n".join(diff[:40])


def test_shoplab_sends_1000_visitors():
    visitors = regenerated()["facts"]["shoplab-visitors"]
    assert visitors == dg.VISITORS, (
        f"ShopLab sent {visitors} visitors, not {dg.VISITORS}"
    )


def test_streampulse_runs_1000_sessions_per_mode_and_only_the_incident_crashes():
    facts = regenerated()["facts"]
    assert facts["streampulse-ticks-off"] == dg.TICKS
    assert facts["streampulse-ticks-android12"] == dg.TICKS
    assert facts["streampulse-crash-reports-off"] == 0
    assert facts["streampulse-crash-reports-android12"] > 0


@pytest.mark.parametrize("name", sorted(HISTORY_ASSIGNMENTS))
def test_each_history_holds_every_seeded_assignment(name):
    assert regenerated()["facts"][name]["assignments"] == HISTORY_ASSIGNMENTS[name]


@pytest.mark.parametrize("name", sorted(HISTORY_ASSIGNMENTS))
def test_each_history_is_dated_from_the_injected_now(name):
    """Every assignment falls in the seed's window before ``FIXED_NOW``, and
    no event comes before the window. Events may come after ``FIXED_NOW``:
    StreamPulse's push and uninstall events follow their assignment by up to
    three days."""
    facts = regenerated()["facts"][name]
    start = dg.FIXED_NOW - timedelta(days=facts["history-days"])
    first = datetime.fromisoformat(facts["first-assignment"])
    last = datetime.fromisoformat(facts["last-assignment"])
    assert start <= first and last < dg.FIXED_NOW, (
        f"{name}: the injected now did not reach the seed. Assignments run from"
        f" {first} to {last}, not within [{start}, {dg.FIXED_NOW})."
    )
    assert datetime.fromisoformat(facts["first-event"]) >= start
