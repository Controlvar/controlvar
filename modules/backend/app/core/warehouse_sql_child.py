"""The process that checks one metric's SQL, and may be stopped while it does.

It limits itself, reads one request from stdin as JSON, writes one answer to
stdout as JSON and ends.  :mod:`modules.backend.app.core.warehouse_sql_check`
starts it, and nothing else may import the gate (a test follows the imports).

A request is ``{"operation", "sql", "dialect", "metric_type"}``, where the
operation is a key of :data:`OPERATIONS`.  An answer has one key: ``checked``,
``refused`` or ``internal``.  Arguments and other keys are not read.
"""

from __future__ import annotations

import json
import os
import resource
import signal
import sys
from typing import Any, Callable, Final, Mapping

from modules.backend.app.core.warehouse_identifiers import WarehouseQueryRefused
from modules.backend.app.core.warehouse_sql_gate import (
    check_metric_sql,
    recheck_stored_metric_sql,
)
from modules.backend.app.core.warehouse_sql_types import (
    EXIT_OUT_OF_MEMORY,
    CheckedMetricSql,
    MetricSqlRefused,
)

CPU_SECONDS: Final = 5
MEMORY_BYTES: Final = 384 * 1024 * 1024

OPERATIONS: Final[Mapping[str, Callable[..., CheckedMetricSql]]] = {
    "check": check_metric_sql,
    "recheck": recheck_stored_metric_sql,
}


def _limit(which: int, soft: int, hard: int) -> None:
    """Set a limit, or keep a lower one the process was started with."""
    given = resource.getrlimit(which)[1]
    if given != resource.RLIM_INFINITY:
        soft, hard = min(soft, given), min(hard, given)
    resource.setrlimit(which, (soft, hard))


def limit_this_process() -> None:
    """Bound the CPU time and the memory, and give way to other processes.

    At the CPU limit the kernel ends the process; at the memory limit an
    allocation fails.  macOS refuses to set a memory limit, so it has none.
    """
    os.nice(10)
    _limit(resource.RLIMIT_CORE, 0, 0)
    _limit(resource.RLIMIT_CPU, CPU_SECONDS, CPU_SECONDS + 1)
    if sys.platform != "darwin":
        _limit(resource.RLIMIT_AS, MEMORY_BYTES, MEMORY_BYTES)


def end_with_the_parent() -> None:
    """End about half a second after the process that started this one, at most.

    A long step inside a C function delays it.  The CPU limit still ends that.
    """
    parent = os.getppid()

    def look(*_: object) -> None:
        if os.getppid() != parent:
            os._exit(1)

    signal.signal(signal.SIGALRM, look)
    signal.setitimer(signal.ITIMER_REAL, 0.5, 0.5)


def answer(request: Mapping[str, Any]) -> dict[str, Any]:
    """Run the request's operation; give its result as JSON can hold it."""
    texts = (request[key] for key in ("sql", "dialect", "metric_type"))
    try:
        checked = OPERATIONS[request["operation"]](*texts)
    except MetricSqlRefused as refused:
        said = {k: getattr(refused, k) for k in ("reason", "construct", "line")}
        return {"refused": {**said, "sentence": str(refused)}}
    except WarehouseQueryRefused:
        return {"internal": True}
    return {"checked": {**vars(checked), "tables": sorted(checked.tables)}}


def main() -> None:
    limit_this_process()
    end_with_the_parent()
    try:
        written = json.dumps(answer(json.loads(sys.stdin.buffer.read()))).encode()
    except MemoryError:
        os._exit(EXIT_OUT_OF_MEMORY)
    sys.stdout.buffer.write(written)
    sys.stdout.buffer.flush()
    # Not sys.exit(): taking a large tree apart first would cost CPU time.
    os._exit(0)


if __name__ == "__main__":
    main()
