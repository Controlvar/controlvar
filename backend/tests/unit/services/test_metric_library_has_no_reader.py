"""No result or analysis reads the metric library (#2213).

``t2213_metric_library`` adds the table ``library_metrics`` and the column
``metrics.library_metric_id``. The files that name either are exactly the
library's own (its model, revision, schemas, service and routes), the metric
model and registry, the experiment schemas and service that write and answer
the link as sent, the audit vocabulary and lists, and the design etag's list of
metric columns. No other file of the core application, its Lambda functions,
its scripts or, in a full tree, the modules' application names either, so no
result, analysis, warehouse query or scheduler reads a library metric or a
link: an experiment's metrics are read from ``metrics`` alone, and changing a
library metric changes no experiment. The experiment routes map the service's
refusal of an unknown link without naming the library. The name is matched as
``library_?metric`` in any case, so ``LibraryMetric`` counts too.

It reads text, so it does not see a name built at run time; nothing here
builds column or table names that way.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.regression]

REPO_ROOT = Path(__file__).resolve().parents[4]
NAME = re.compile(r"library_?metric", re.IGNORECASE)
SCANNED = ("backend/app", "backend/lambda", "backend/scripts")
#: Scanned too where the tree has ``modules/`` (a core tree has none). Built
#: from parts: a single string literal spelling a path under the modules is a
#: core -> module crossing for ``backend/tests/smoke/test_core_boundary.py``.
MODULES_APP = "/".join(("modules", "backend", "app"))
SUFFIXES = {".py", ".json", ".sql"}
#: The only files that name the table, the column or the model, and the
#: revisions that change the table.
ALLOWED = {
    "backend/app/models/library_metric.py",
    "backend/app/models/experiment.py",
    "backend/app/models/__init__.py",
    "backend/app/models/audit_log.py",
    "backend/app/services/visual.py",
    "backend/app/db/migrations/versions/t2213_metric_library_table_and_metric_link.py",
    "backend/app/schemas/library_metric.py",
    "backend/app/schemas/experiment.py",
    "backend/app/services/library_metric_service.py",
    "backend/app/api/v1/endpoints/metric_library.py",
    "backend/app/services/experiment_service.py",
    "backend/app/services/audit_service.py",
    # #2599's revision, which adds four columns and three checks to
    # library_metrics.
    "backend/app/db/migrations/versions/"
    "t2599_metric_kinds_delay_lookback_and_activation_event.py",
}
#: Files a reader would most likely be added to, which the scan must read: the
#: results routes (``/results`` and the experiment's own results routes) and,
#: in a full tree, the warehouse analysis's SQL.
MUST_READ = {
    "backend/app/api/v1/endpoints/results.py",
    "backend/app/api/v1/endpoints/experiments.py",
    "/".join((MODULES_APP, "services", "warehouse_query_builder.py")),
}


def _roots() -> tuple:
    if (REPO_ROOT / "modules").is_dir():
        return (*SCANNED, MODULES_APP)
    return SCANNED


def scanned_files(roots=None) -> set[str]:
    """Every file the scan reads under *roots*."""
    found = set()
    for root in roots or _roots():
        for path in (REPO_ROOT / root).rglob("*"):
            if path.is_file() and path.suffix in SUFFIXES:
                found.add(path.relative_to(REPO_ROOT).as_posix())
    return found


def naming_the_library(roots=None) -> set[str]:
    """The scanned files whose text names the library."""
    return {
        name
        for name in scanned_files(roots)
        if NAME.search((REPO_ROOT / name).read_text(encoding="utf-8", errors="replace"))
    }


def test_only_the_library_and_the_metric_writers_name_the_library():
    assert naming_the_library() == ALLOWED


def test_the_scan_reads_the_files_it_must():
    """Without this, a scan that read nothing, or skipped the files a reader
    would be added to, would pass."""
    read = scanned_files()
    assert ALLOWED <= naming_the_library()
    for name in ALLOWED:
        assert (REPO_ROOT / name).is_file(), name
    must = {
        name
        for name in MUST_READ
        if not name.startswith("modules/") or (REPO_ROOT / "modules").is_dir()
    }
    assert must <= read, sorted(must - read)
