"""The API freezes the objects made while it starts (#2795).

Under the test profile the lifespan returns before the freeze, so nothing in
this process can show it: each test starts a process of its own, as development
does, on an empty throwaway database.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg2
import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
LINE = re.compile(r"(\d+) start-up objects frozen in process (\d+)")

#: Runs the real lifespan and prints what the collector holds while it serves.
#: The threshold keeps the automatic collections from freeing the first cycle.
SCRIPT = """
import asyncio, gc, json, weakref
from backend.app.main import app, lifespan
from backend.app.models.base import Base

class Node:
    pass

def cycle():
    node = Node()
    node.me = node
    return weakref.ref(node)

async def main():
    thresholds = gc.get_threshold()
    gc.set_threshold(10**9)
    kept = gc.get_threshold()
    before = cycle()
    async with lifespan(app):
        seen = {
            "frozen": gc.get_freeze_count(),
            "tracked": len(gc.get_objects()),
            "garbage_made_before": before() is not None,
            "enabled": gc.isenabled() and gc.get_threshold() == kept,
            "mappers_configured": all(m.configured for m in Base.registry.mappers),
        }
        gc.set_threshold(*thresholds)
        later = cycle()
        gc.collect()
        seen["garbage_made_later"] = later() is not None
    print("SEEN " + json.dumps(seen))

asyncio.run(main())
"""


@pytest.fixture
def environment():
    """A development process's environment, on a throwaway empty database."""
    server = {
        "host": os.environ.get("POSTGRES_SERVER", "localhost"),
        "port": os.environ.get("POSTGRES_PORT", "5432"),
        "user": os.environ.get("POSTGRES_USER", "postgres"),
        "password": os.environ.get("POSTGRES_PASSWORD", "postgres"),
    }
    name = f"startup_freeze_{uuid.uuid4().hex[:12]}"
    admin = psycopg2.connect(**server, dbname="postgres")
    admin.autocommit = True
    dropped = {"APP_ENV", "TESTING", "POSTGRES_SCHEMA"}
    try:
        with admin.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE "{name}"')
        yield {
            **{k: v for k, v in os.environ.items() if k not in dropped},
            "ENVIRONMENT": "development",
            "POSTGRES_SERVER": server["host"],
            "POSTGRES_PORT": server["port"],
            "POSTGRES_USER": server["user"],
            "POSTGRES_PASSWORD": server["password"],
            "POSTGRES_DB": name,
        }
    finally:
        with admin.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


@pytest.mark.regression
def test_a_serving_process_has_frozen_its_start_up_objects(environment):
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    (line,) = [x for x in done.stdout.splitlines() if x.startswith("SEEN ")]
    seen = json.loads(line.removeprefix("SEEN "))
    # Most of the heap is set aside, not a part of it taken too early.
    assert seen["frozen"] > seen["tracked"], seen
    assert seen["mappers_configured"] is True, seen
    # A cycle made while starting was freed, not frozen for ever.
    assert seen["garbage_made_before"] is False, seen
    # The collector still runs, as often as before, and frees what is made afterwards.
    assert seen["enabled"] is True, seen
    assert seen["garbage_made_later"] is False, seen


def test_every_worker_freezes_its_own_objects(environment, tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    log = tmp_path / "api.log"
    argv = ["-m", "uvicorn", "backend.app.main:app", "--workers", "2"]
    with log.open("w") as out:
        server = subprocess.Popen(
            [sys.executable, *argv, "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=environment,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 120
        frozen: dict[str, int] = {}
        while len(frozen) < 2 and time.monotonic() < deadline:
            assert server.poll() is None, log.read_text()[-3000:]
            time.sleep(0.5)
            frozen = {pid: int(n) for n, pid in LINE.findall(log.read_text())}
    finally:
        # A server that died early has no group left: keep the assertion's log.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(server.pid, signal.SIGTERM)
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)
            server.wait(timeout=30)
    assert len(frozen) == 2, log.read_text()[-3000:]
    assert str(server.pid) not in frozen
    assert all(count > 100_000 for count in frozen.values()), frozen
