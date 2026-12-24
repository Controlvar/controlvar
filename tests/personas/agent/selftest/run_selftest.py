"""The candidate gate's selftest: every planted session directory here, through reproduce.py on a stack.sh stack.

Each directory under selftest/ that holds an ``expected.json`` is a planted
session (findings/, candidates/, and sometimes known-noise.json), synthetic
and neutral, made to produce one verdict. ``expected.json`` says what the gate
must print for it, line for line::

    {"lines": ["F-1: NOT_REPRODUCED: 0 of 2 red", "gate: 1 findings: ..."],
     "lint": true,          # false: the gate runs it with the lint off
     "hook": null}          # "flaky" or "race": see HOOKS

The docs root of every planted session is ``--out``/docs, which holds each
page of selftest/docs (kept there as .txt) as .md. The gate's own
``stack.sh reset`` before each run starts the stack, and ``stack.sh down``
stops it at the end, whatever happened. For each directory it prints
``selftest: <dir> as expected`` or ``selftest: <dir> expected <X>, got <Y>``
(the first line that differs), then
``persona-gate-selftest: <n> dirs, <m> as expected``, and exits 1 unless every
directory was as expected. A stack the gate cannot reset (``REFUSED TO
START``) ends the run at that directory. A change to the gate that moves any
verdict (the helpers' polling, the retries, the stale-noise rule, the seed)
turns it red.

The stack's logs and pid go to ``--out``/stack. It refuses to start, before
any socket opens, unless the stack variables are set (stack_env.py).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
AGENT = HERE.parent
if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import reproduce  # noqa: E402  (the directory is put on the path first)
import stack_db  # noqa: E402
import stack_env  # noqa: E402

#: The planted findings' docs pages, kept as .txt (no page of the repository's
#: documentation); written out as .md in a docs root of the run's own.
PLANTED_DOCS = HERE / "docs"
DEVELOPER = "dev@demo.com"
#: The path the race plant's candidate reads, and nothing else does.
RACE_READ = "GET /api/v1/auth/me?selftest=race"
RACE_WAIT_S = 60


def _set_first_name(name: str) -> None:
    from psycopg2 import sql

    schema = os.environ.get("POSTGRES_SCHEMA", "experimentation")
    connection = stack_db.connect(os.environ.get("POSTGRES_DB", "experimentation"))
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("UPDATE {}.users SET first_name = %s WHERE email = %s").format(
                    sql.Identifier(schema)
                ),
                (name, DEVELOPER),
            )
    finally:
        connection.close()


def flaky(run_index: int, finding: dict[str, Any]) -> None:
    """Run 2 of 2 sees another name: the run index decides, not a clock."""
    if run_index == 2:
        _set_first_name("Flaked")


def race(run_index: int, finding: dict[str, Any]) -> None:
    """The write lands after the first read: the API's own log line of that read sets it off."""
    log = Path(os.environ["STACK_DIR"]) / "backend.log"
    start = log.stat().st_size if log.exists() else 0

    def watch() -> None:
        deadline = time.monotonic() + RACE_WAIT_S
        while time.monotonic() < deadline:
            if log.exists():
                with log.open("rb") as handle:
                    handle.seek(start)
                    if RACE_READ.encode() in handle.read():
                        _set_first_name("Raced")
                        return
            time.sleep(0.05)

    threading.Thread(target=watch, daemon=True).start()


HOOKS: dict[str, Callable[[int, dict[str, Any]], None]] = {"flaky": flaky, "race": race}


def planted() -> list[Path]:
    return sorted(p.parent for p in HERE.glob("*/expected.json"))


def compare(name: str, expected: list[str], got: list[str]) -> str | None:
    """None when equal, else the selftest's red line for the first difference."""
    if expected == got:
        return None
    for want, have in zip([*expected, "(nothing)"], [*got, "(nothing)"]):
        if want != have:
            prefix = want.split(": ", 1)[0] + ": "
            if want.startswith("F-") and have.startswith(prefix):
                want, have = want[len(prefix) :], have[len(prefix) :]
            return f"selftest: {name} expected {want}, got {have}"
    return f"selftest: {name} expected {len(expected)} lines, got {len(got)}"


def docs_root(out: Path) -> Path:
    """``out``/docs, holding each planted page as ``<name>.md``."""
    root = out / "docs"
    root.mkdir(parents=True, exist_ok=True)
    for page in sorted(PLANTED_DOCS.glob("*.txt")):
        (root / f"{page.stem}.md").write_text(
            page.read_text(encoding="utf-8"), encoding="utf-8"
        )
    return root


def run_one(directory: Path, out: Path, docs: Path) -> tuple[str | None, bool]:
    """The selftest's red line for ``directory`` (None when as expected), and whether the stack refused."""
    spec = json.loads((directory / "expected.json").read_text(encoding="utf-8"))
    noise_file = directory / "known-noise.json"
    known = (
        json.loads(noise_file.read_text(encoding="utf-8"))["entries"]
        if noise_file.exists()
        else None
    )
    hook = HOOKS[spec["hook"]] if spec.get("hook") else None
    session = reproduce.gate_session(
        directory,
        reproduce.StackRunner(out / "stack-logs"),
        out,
        docs_root=docs,
        lint_candidates=spec.get("lint", True),
        known_noise=known,
        after_reset=hook,
    )
    return compare(
        directory.name, spec["lines"], session.lines
    ), session.refused is not None


def _stop_stack(log: Path) -> None:
    with log.open("a", encoding="utf-8") as handle:
        subprocess.run(
            ["bash", str(AGENT / "stack.sh"), "down"],
            stdout=handle,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        )


def main(argv: list[str] | None = None) -> int:
    refused = stack_env.refusal(os.environ)
    if refused:
        sys.stderr.write(f"selftest: refused: {refused}\n")
        return 2
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--only", action="append", default=[], help="a planted directory's name"
    )
    args = parser.parse_args(argv)
    dirs = [d for d in planted() if not args.only or d.name in args.only]
    if not dirs:
        sys.stderr.write("selftest: no planted directory\n")
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    docs = docs_root(args.out)
    # The gate's first reset starts the stack; this stops it, whatever happens.
    os.environ["STACK_DIR"] = str(args.out / "stack")
    as_expected = 0
    try:
        for directory in dirs:
            red, stack_refused = run_one(directory, args.out / directory.name, docs)
            if red is None:
                as_expected += 1
                sys.stdout.write(f"selftest: {directory.name} as expected\n")
            else:
                sys.stdout.write(red + "\n")
            sys.stdout.flush()
            if stack_refused:
                break
    finally:
        _stop_stack(args.out / "stack-down.log")
    sys.stdout.write(
        f"persona-gate-selftest: {len(dirs)} dirs, {as_expected} as expected\n"
    )
    return 0 if as_expected == len(dirs) else 1


if __name__ == "__main__":
    sys.exit(main())
