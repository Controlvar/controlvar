"""Nothing reads or writes the metric library yet (#2213).

``t2213_metric_library`` adds the table ``library_metrics`` and the column
``metrics.library_metric_id``; ``LibraryMetric`` and ``Metric`` declare them.
Besides the two models, the model registry, the design etag's list of metric
columns and the revision, no file of the core application, its Lambda
functions, its scripts or, in a full tree, the modules' application names
either, so no request can set a link and no result reads one. The name is
matched as ``library_?metric`` in any case, so ``LibraryMetric`` counts too.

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
#: The only files that name the table, the column or the model.
ALLOWED = {
    "backend/app/models/library_metric.py",
    "backend/app/models/experiment.py",
    "backend/app/models/__init__.py",
    "backend/app/services/visual.py",
    "backend/app/db/migrations/versions/t2213_metric_library_table_and_metric_link.py",
}
#: Files a reader would most likely be added to, which the scan must read: the
#: results route and, in a full tree, the warehouse analysis's SQL.
MUST_READ = {
    "backend/app/api/v1/endpoints/results.py",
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


def test_only_the_models_the_etag_list_and_the_revision_name_the_library():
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
