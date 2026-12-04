"""What the demo seeds and traffic generators produce by default, as digests.

``test_demo_default_output.py`` holds the output of both seeds' history and both
traffic generators, at fixed seeds, to ``golden/demo_default_output.json``.
The raw output is about 38 MB, so the golden keeps per stream the item count,
the byte count, the sha256 of the whole stream and a 16-hex sha256 of every
``CHUNK`` items, plus the three dry runs verbatim.

Streams (one canonical JSON line per item):

* ``shoplab-traffic``: ``demo/shoplab/simulator/traffic.py`` with ``--seed 1
  --max-visitors 1000``, every call it makes to a recording client;
* ``streampulse-traffic-off`` and ``streampulse-traffic-android12``:
  ``demo/streampulse/simulator/traffic.py`` with ``--seed 1 --max-ticks 1000``
  and each incident mode, the start-up probe of the five preset devices
  included;
* ``shoplab-history`` and ``streampulse-history``: every row each seed's
  ``seed_history`` adds with its default number of users, for the experiments
  its ``seed_experiments`` builds. A row is every mapped column the seed set:
  a column left empty is left out, so a new nullable column on the model does
  not move the golden, while any value the seed writes, or stops writing, does.

The recording client never touches the network. It logs each call with its
arguments (never the constructor's) and answers from
``sha256(f"{key}:{user}")``, with no random draw, so the generator's own
random stream is the only one in the output.

The history is dated from ``FIXED_NOW``: in this process only, each seed
module's ``now_utc`` is rebound to return it. Neither seed's source changes,
and a default run reads the clock as before.

The generators edit ``sys.path`` when loaded, so this runs in its own
interpreter::

    python -B -m backend.tests.unit.scripts.demo_golden --print
    python -B -m backend.tests.unit.scripts.demo_golden --write
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[4]
GOLDEN = Path(__file__).resolve().parent / "golden" / "demo_default_output.json"
SHOPLAB_TRAFFIC = REPO_ROOT / "demo" / "shoplab" / "simulator" / "traffic.py"
STREAMPULSE_TRAFFIC = REPO_ROOT / "demo" / "streampulse" / "simulator" / "traffic.py"

FIXED_NOW = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
CHUNK = 500
MARKER = "DEMO-GOLDEN "
#: Never a reachable server, and keys no server holds: the recording client
#: stands in for the network, and these only satisfy the generators' checks.
API_URL = "http://127.0.0.1:58109"
APP_KEY = "golden-key"
SERVER_KEY = "golden-server-key"
VISITORS = 1000
TICKS = 1000
PRESETS = 5
#: The StreamPulse incident modes pinned, named here rather than read from the
#: generator: a mode added later leaves the golden as it is, while a mode
#: removed or renamed fails (the generator refuses the name).
INCIDENT_MODES = ("off", "android12")
NAMESPACE = uuid.UUID("6f1f2b8e-3a51-4c8e-9d2a-5b7c0e4a9d10")

STREAMS = (
    "shoplab-traffic",
    "streampulse-traffic-off",
    "streampulse-traffic-android12",
    "shoplab-history",
    "streampulse-history",
)
DRY_RUNS = ("shoplab", "streampulse", "streampulse-android12")


def canonical(item: Any) -> str:
    return json.dumps(item, sort_keys=True, separators=(",", ":"), default=str)


def _bucket(text: str, size: int) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16) % size


def _weighted(text: str, weights: dict[str, int]) -> str:
    roll = _bucket(text, sum(weights.values()))
    for name, weight in weights.items():
        if roll < weight:
            return name
        roll -= weight
    raise AssertionError(weights)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Recording clients
# ---------------------------------------------------------------------------
class _Recorder:
    def __init__(self) -> None:
        self.items: list[str] = []

    def log(self, *call: Any) -> None:
        self.items.append(canonical(list(call)))

    def factory(self) -> Callable[..., "_Recorder"]:
        """What ``main`` calls as ``client_factory``; its arguments are dropped."""
        return lambda *args, **kwargs: self


class ShopLabRecorder(_Recorder):
    def __init__(self, variants: dict[str, dict[str, int]]) -> None:
        super().__init__()
        self.variants = variants

    def assign(self, key: str, user_id: str, context: dict) -> dict:
        self.log("assign", key, user_id, context)
        return {"variant_name": _weighted(f"{key}:{user_id}", self.variants[key])}

    def evaluate_flag(self, key: str, user_id: str) -> dict:
        self.log("evaluate_flag", key, user_id)
        return {"enabled": _bucket(f"{key}:{user_id}", 2) == 0}

    def batch(self, events: list) -> dict:
        self.log("batch", events)
        return {"success_count": len(events), "failure_count": 0}


class StreamPulseRecorder(_Recorder):
    """Equal splits over the generator's variants, a 2% holdout and the profile
    screen's exclusion group, all from hashes of the device id."""

    def __init__(
        self, variants: dict[str, dict[str, dict]], wrapped: str, badges: str
    ) -> None:
        super().__init__()
        self.variants = variants
        self.wrapped = wrapped
        self.badges = badges

    def evaluate_flag(self, key: str, user_id: str, context: dict) -> dict:
        self.log("evaluate_flag", key, user_id, context)
        return {"enabled": _bucket(f"{key}:{user_id}", 2) == 0, "reason": "rollout"}

    def assign(self, key: str, user_id: str, context: dict) -> dict:
        self.log("assign", key, user_id, context)
        split = self.variants[key]
        name = _weighted(f"{key}:{user_id}", dict.fromkeys(split, 1))
        wrapped_side = _bucket(f"exclusion:{user_id}", 2) == 0
        if _bucket(f"holdout:{user_id}", 100) < 2:
            assigned, reason = False, "holdout"
        elif (key == self.wrapped and not wrapped_side) or (
            key == self.badges and wrapped_side
        ):
            assigned, reason = False, "mutual_exclusion"
        else:
            assigned, reason = True, "assigned"
        return {
            "variant_name": name,
            "assigned": assigned,
            "reason": reason,
            "configuration": split[name],
        }

    def batch(self, events: list) -> dict:
        self.log("batch", events)
        return {"success_count": len(events), "failure_count": 0}

    def report_error(self, report: dict) -> dict:
        self.log("report_error", report)
        return {}

    def report_errors(self, reports: list) -> dict:
        self.log("report_errors", reports)
        return {}


def _main(module: Any, argv: list[str], client: _Recorder | None = None) -> str:
    """Run a generator's ``main``, always with a recording client; its printed text."""
    out = io.StringIO()
    factory = (client or _Recorder()).factory()
    with contextlib.redirect_stderr(io.StringIO()):
        code = module.main(
            argv, client_factory=factory, sleep=lambda seconds: None, out=out
        )
    assert code == 0, (argv, code, out.getvalue()[-2000:])
    return out.getvalue()


def _options() -> list[str]:
    return ["--api-url", API_URL, "--api-key", APP_KEY]


def traffic() -> tuple[dict[str, list[str]], dict[str, str], dict[str, Any]]:
    shoplab = _load("demo_golden_shoplab_traffic", SHOPLAB_TRAFFIC)
    streampulse = _load("demo_golden_streampulse_traffic", STREAMPULSE_TRAFFIC)
    streams: dict[str, list[str]] = {}
    facts: dict[str, Any] = {}

    recorder = ShopLabRecorder(shoplab.VARIANTS)
    argv = ["--seed", "1", "--max-visitors", str(VISITORS), "--rate", "1000"]
    _main(shoplab, argv + _options(), recorder)
    streams["shoplab-traffic"] = recorder.items
    facts["shoplab-visitors"] = sum(
        1
        for item in recorder.items
        if json.loads(item)[:2] == ["evaluate_flag", shoplab.NEW_SEARCH_FLAG]
    )

    for mode in INCIDENT_MODES:
        recorder = StreamPulseRecorder(
            streampulse.VARIANTS, streampulse.WRAPPED_KEY, streampulse.BADGES_KEY
        )
        argv = [
            "--seed",
            "1",
            "--max-ticks",
            str(TICKS),
            "--rate",
            "1000",
            "--incident",
            mode,
        ]
        _main(
            streampulse, argv + _options() + ["--server-api-key", SERVER_KEY], recorder
        )
        streams[f"streampulse-traffic-{mode}"] = recorder.items
        calls = [json.loads(item) for item in recorder.items]
        facts[f"streampulse-ticks-{mode}"] = (
            sum(1 for call in calls if call[:2] == ["assign", streampulse.PUSH_KEY])
            - PRESETS
        )
        facts[f"streampulse-crash-reports-{mode}"] = sum(
            1 if call[0] == "report_error" else len(call[1])
            for call in calls
            if call[0] in ("report_error", "report_errors")
        )

    dry_runs = {
        "shoplab": _main(shoplab, ["--dry-run", "--seed", "1"] + _options()),
        "streampulse": _main(streampulse, ["--dry-run", "--seed", "1"] + _options()),
        "streampulse-android12": _main(
            streampulse,
            ["--dry-run", "--seed", "1", "--incident", "android12"] + _options(),
        ),
    }
    return streams, dry_runs, facts


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------
class _NoRows:
    def filter(self, *args: Any, **kwargs: Any) -> "_NoRows":
        return self

    def first(self) -> None:
        return None

    def scalar(self) -> int:
        return 0


class _RecordingSession:
    """Takes what a seed function adds; a flush gives ids derived from names."""

    def __init__(self, app: str) -> None:
        self.app = app
        self.added: list[Any] = []

    def query(self, *args: Any) -> _NoRows:
        return _NoRows()

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def add_all(self, objs: list[Any]) -> None:
        self.added.extend(objs)

    def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", "absent") is not None:
                continue
            kind = type(obj).__name__
            if kind == "Experiment":
                obj.id = uuid.uuid5(NAMESPACE, f"{self.app}:experiment:{obj.key}")
            elif kind in ("Variant", "Metric"):
                obj.id = uuid.uuid5(
                    NAMESPACE, f"{self.app}:{kind}:{obj.experiment_id}:{obj.name}"
                )

    def commit(self) -> None:
        self.flush()

    def refresh(self, obj: Any) -> None:
        return None


def _row(obj: Any) -> dict[str, Any]:
    from sqlalchemy import inspect

    values = {
        attr.key: getattr(obj, attr.key) for attr in inspect(type(obj)).column_attrs
    }
    return {
        "_row": type(obj).__name__,
        **{k: v for k, v in values.items() if v is not None},
    }


def _history(
    app: str, seed: Any, build: Callable[[Any, Any], dict]
) -> tuple[list[str], dict[str, Any]]:
    from backend.app.models.assignment import Assignment
    from backend.app.models.event import Event
    from backend.app.models.experiment import Variant

    seed.now_utc = lambda: FIXED_NOW
    admin = SimpleNamespace(id=uuid.uuid5(NAMESPACE, f"{app}:admin"))
    setup = _RecordingSession(app)
    with contextlib.redirect_stdout(io.StringIO()):
        experiments = build(setup, admin)
        for experiment in experiments.values():
            experiment.variants = [
                obj
                for obj in setup.added
                if isinstance(obj, Variant) and obj.experiment_id == experiment.id
            ]
            assert experiment.variants, experiment.key
        session = _RecordingSession(app)
        seed.seed_history(session, experiments, seed.DEFAULT_HISTORY_USERS)
    assignments = [obj for obj in session.added if isinstance(obj, Assignment)]
    events = [obj for obj in session.added if isinstance(obj, Event)]
    assert len(assignments) + len(events) == len(session.added)
    assigned_at = [obj.created_at for obj in assignments]
    event_at = [datetime.fromisoformat(obj.created_at) for obj in events]
    facts = {
        "assignments": len(assignments),
        "history-days": seed.HISTORY_DAYS,
        "first-assignment": min(assigned_at).isoformat(),
        "last-assignment": max(assigned_at).isoformat(),
        "first-event": min(event_at).isoformat(),
        "last-event": max(event_at).isoformat(),
        "events-after-now": sum(1 for at in event_at if at >= FIXED_NOW),
    }
    return [canonical(_row(obj)) for obj in session.added], facts


def history() -> tuple[dict[str, list[str]], dict[str, Any]]:
    from backend.scripts import seed_shoplab, seed_streampulse

    group = SimpleNamespace(id=uuid.uuid5(NAMESPACE, "streampulse:exclusion-group"))
    streams: dict[str, list[str]] = {}
    facts: dict[str, Any] = {}
    streams["shoplab-history"], facts["shoplab-history"] = _history(
        "shoplab", seed_shoplab, seed_shoplab.seed_experiments
    )
    streams["streampulse-history"], facts["streampulse-history"] = _history(
        "streampulse",
        seed_streampulse,
        lambda db, admin: seed_streampulse.seed_experiments(db, admin, group),
    )
    return streams, facts


# ---------------------------------------------------------------------------
# Digests
# ---------------------------------------------------------------------------
def _text(items: list[str]) -> bytes:
    return "".join(item + "\n" for item in items).encode("utf-8")


def digest(items: list[str]) -> dict[str, Any]:
    return {
        "items": len(items),
        "bytes": len(_text(items)),
        "sha256": hashlib.sha256(_text(items)).hexdigest(),
        "chunks": [
            hashlib.sha256(_text(items[start : start + CHUNK])).hexdigest()[:16]
            for start in range(0, len(items), CHUNK)
        ],
    }


def generate() -> dict[str, Any]:
    """The golden, the first item of every chunk and the facts the tests check."""
    streams, dry_runs, facts = traffic()
    history_streams, history_facts = history()
    streams.update(history_streams)
    facts.update(history_facts)
    assert tuple(streams) == STREAMS and tuple(dry_runs) == DRY_RUNS
    golden = {
        "regenerate": "python -B -m backend.tests.unit.scripts.demo_golden --write",
        "fixed_now": FIXED_NOW.isoformat(),
        "chunk": CHUNK,
        "streams": {name: digest(items) for name, items in streams.items()},
        "dry_runs": dry_runs,
    }
    firsts = {name: items[::CHUNK] for name, items in streams.items()}
    return {"golden": golden, "firsts": firsts, "facts": facts}


def golden_text(golden: dict[str, Any]) -> str:
    return json.dumps(golden, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="demo_golden")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--print", action="store_true", help="print the golden, chunk heads and facts"
    )
    action.add_argument("--write", action="store_true", help=f"rewrite {GOLDEN.name}")
    args = parser.parse_args(argv)
    result = generate()
    if args.write:
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(golden_text(result["golden"]), encoding="utf-8")
        print(f"wrote {GOLDEN.relative_to(REPO_ROOT)}: {GOLDEN.stat().st_size} bytes")
    else:
        print(MARKER + json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
