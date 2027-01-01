"""The process that checks a metric's SQL, held to its limits on Linux.

tests/warehouse/sql_child_proof.sh runs this inside the full image, beside the
running API.  The unit tests use its stand-ins and its query too.

With ``--without-limits`` the process does not limit itself, and the checks have
to fail.  The exit status is 4 when one did; 1 is a fault in this file.
"""

import json
import sys
import time

#: A child like the real one, but for what its one operation does.  It is source
#: text given to ``python -c`` from here: the product has no such switch.
STAND_IN = """
import json, os, resource, sys
from modules.backend.app.core import warehouse_sql_child as child

def endless(*_):
    while True:
        pass

def hungry(*_):
    held = []
    for _ in range(50):
        held.append(b"x" * 8_000_000)
    raise SystemExit("400 MB were given")

def report(*_):
    names = ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_CORE")
    seen = {name: resource.getrlimit(getattr(resource, name)) for name in names}
    seen |= {"nice": os.nice(0), "environment": sorted(os.environ)}
    os.write(1, json.dumps(seen).encode())
    os._exit(0)

operation, limited = sys.argv[1:]
if limited == "no":
    child.limit_this_process = lambda: None
child.OPERATIONS = {"check": globals()[operation]}
child.main()
"""
REQUEST = b'{"operation": "check", "sql": "", "dialect": "", "metric_type": ""}'
MEGABYTE = 1024 * 1024


def stand_in(operation: str, limited: bool = True) -> tuple[str, ...]:
    """The command of a child whose check is ``operation`` of :data:`STAND_IN`."""
    flag = "yes" if limited else "no"
    return (sys.executable, "-P", "-B", "-c", STAND_IN, operation, flag)


def realistic_sql(length: int = 20_000) -> str:
    """An analyst's query of ``length`` characters: a CTE for each kind of order."""
    kinds, query = [], ""
    while True:
        n = len(kinds)
        kinds.append(
            f"orders_{n} AS (\n"
            "  SELECT o.user_id, o.created_at, o.amount,\n"
            "    CASE WHEN o.currency = 'EUR' THEN o.amount * 1.1 ELSE o.amount END AS usd,\n"
            "    ROW_NUMBER() OVER (PARTITION BY o.order_id ORDER BY o.updated_at DESC) AS rn\n"
            "  FROM `acme-prod`.shop.orders AS o\n"
            "  LEFT JOIN `acme-prod`.shop.refunds AS r ON r.order_id = o.order_id\n"
            f"  WHERE o.kind = 'kind_{n}' AND r.order_id IS NULL\n"
            "    AND o.created_at >= :window_start AND o.created_at < :window_end\n"
            "    AND o.status IN ('paid', 'shipped', 'delivered')\n)"
        )
        rows = (
            "SELECT user_id AS unit_id, created_at AS event_at, COALESCE(usd, 0) AS value\n"
            f"FROM orders_{i} WHERE rn = 1"
            for i in range(len(kinds))
        )
        longer = "WITH " + ",\n".join(kinds) + "\n" + "\nUNION ALL\n".join(rows)
        if len(longer) > length:
            return query.ljust(length)
        query = longer


def main(limited: bool) -> int:
    from modules.backend.app.core import warehouse_sql_check as check

    failed = []

    def expect(name: str, passed: bool, seen: object) -> None:
        print(f"{'ok    ' if passed else 'FAILED'} {name}: {seen}", flush=True)
        if not passed:
            failed.append(name)

    def run(operation: str) -> check._Ended:
        return check._run_child(stand_in(operation, limited), REQUEST)

    def code(ended: check._Ended) -> str:
        try:
            check._result(ended, "bigquery")
        except check.SqlCheckFailed as failure:
            return failure.code
        return "an answer"

    seen = json.loads(run("report").output or b"{}")
    for name, limits in (
        ("RLIMIT_CPU", [5, 6]),
        ("RLIMIT_AS", [384 * MEGABYTE] * 2),
        ("RLIMIT_CORE", [0, 0]),
        ("nice", 10),
    ):
        expect(f"{name} is {limits}", seen.get(name) == limits, seen.get(name))
    # Python sets LC_CTYPE itself when it starts without a locale.
    given = set(seen.get("environment", ["nothing read"])) - {"LC_CTYPE"}
    expect("its environment", given == {"PATH", "PYTHONPATH"}, sorted(given))

    ended = run("endless")
    stopped = code(ended) == "sql_check_stopped" and ended.cpu_seconds < 7
    expect("an endless check ends at 5 s of CPU", stopped, ended)
    ended = run("hungry")
    stopped = code(ended) == "sql_check_stopped"
    expect("a check that wants 400 MB is stopped", stopped, ended)
    if not limited:
        return 4 if failed else 0

    for name, sql, most in (
        ("start-up, with a query of one line", realistic_sql(1_200).rstrip(), 1.0),
        ("a realistic query of 20,000 characters", realistic_sql(), 2.5),
    ):
        request = json.dumps(
            {"operation": "check", "sql": sql}
            | {"dialect": "bigquery", "metric_type": "mean"}
        ).encode()
        cpu, wall = [], []
        for _ in range(5):
            start = time.monotonic()
            ended = check._run_child(check.CHILD_COMMAND, request)
            wall.append(time.monotonic() - start)
            cpu.append(ended.cpu_seconds)
            check._result(ended, "bigquery")  # Raises unless it was accepted.
        used = f"{min(cpu):.2f} s of CPU in {min(wall):.2f} s, the best of 5"
        expect(f"{name} needs at most {most} s of CPU", min(cpu) <= most, used)
    return 4 if failed else 0


if __name__ == "__main__":
    sys.exit(main(limited="--without-limits" not in sys.argv))
