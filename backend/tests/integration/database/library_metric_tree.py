"""What the metric library adds to the code (#2213), for the tests that copy
this tree and take it out to stand for the release before it.

``t2213_metric_library``'s file, the model module ``library_metric.py`` and
its entry in ``CORE_MODEL_MODULES``, ``Metric.library_metric_id`` with its
comment; the library's routes, schemas and service, the router's mount and
tag; the link on ``MetricBase`` and ``MetricResponse``, its check in the
experiment service and the writers' lines (clone, the service's dict); and the
audit lists' entries. Without them the copy names neither the table nor the
column, as the release before them did. Kept, as the release before had
nothing in their place: the design etag's ``DESIGN_METRIC_COLUMNS_WHEN_SET``
keeps the column's name (without the column it reads null and hashes
nothing), the audit vocabulary keeps the library's names, and the experiment
service keeps ``RequestFieldError``, which names nothing of the library.

Each pattern is a whole statement and is found exactly once; if one is not
found, the test that uses this says so rather than testing the wrong tree.
Then the copy's ``backend/app`` is read: only ``LEFT`` may name the library,
and nothing may name the library's module. No git: a copy made by
``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2213_metric_library"

#: The modules the copy loses, under ``backend/app``.
DELETED = (
    ("models", "library_metric.py"),
    ("api", "v1", "endpoints", "metric_library.py"),
    ("schemas", "library_metric.py"),
    ("services", "library_metric_service.py"),
)

#: The files under ``backend/app``: what is removed from each.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # The library metric this metric was copied from \(#2213\).*?"
            r"^    library_metric_id = Column\(UUID\(as_uuid=True\), nullable=True\)\n"
        ),
    ),
    ("models", "__init__.py"): (re.compile(r'(?m)^    "library_metric",\n'),),
    ("api", "api.py"): (
        re.compile(r"(?m)^    metric_library,\n"),
        re.compile(
            r"(?m)^    # #2213: the metric library \(beta\)\n"
            r"    router\.include_router\(\n"
            r"        metric_library\.router, "
            r'prefix="/metric-library", tags=\["Metric Library"\]\n'
            r"    \)\n"
        ),
        re.compile(
            r'(?m)^    \{\n        "name": "Metric Library",\n'
            r'        "description": "[^"\n]*",\n    \},\n'
        ),
    ),
    ("schemas", "experiment.py"): (
        re.compile(
            r"(?ms)^#: A metric's link to the library metric it was copied from "
            r"\(#2213\).*?^\)\n"
        ),
        re.compile(
            r"(?m)^    library_metric_id: Optional\[UUID\] = Field\(\n"
            r"        None, description=LIBRARY_METRIC_ID_DESCRIPTION\n"
            r"    \)\n"
            r"(?=\n    model_config)"
        ),
        re.compile(
            r"(?m)^    library_metric_id: Optional\[UUID\] = Field\(\n"
            r"        None, description=LIBRARY_METRIC_ID_DESCRIPTION\n"
            r"    \)\n"
            r"(?=    experiment_id: UUID4)"
        ),
    ),
    ("services", "experiment_service.py"): (
        re.compile(r"(?m)^from backend\.app\.services import library_metric_service\n"),
        re.compile(
            r"(?ms)^def _with_known_library_metrics\(.*?^    return checked\n\n\n"
        ),
        re.compile(
            r"(?m)^        # Each library metric a metric names exists, before "
            r"anything is written\.\n"
            r"        metrics_data = _with_known_library_metrics\(self\.db, "
            r"metrics_data\)\n"
        ),
        re.compile(
            r"(?m)^            # Each library metric a metric names exists, before "
            r"anything is written\.\n"
            r"            metrics_data = _with_known_library_metrics\(self\.db, "
            r"metrics_data\)\n"
        ),
        re.compile(
            r"(?m)^                library_metric_id=metric\.library_metric_id,\n"
        ),
        re.compile(
            r'(?m)^                    "library_metric_id": \(\n'
            r"                        str\(m\.library_metric_id\) if "
            r"m\.library_metric_id else None\n"
            r"                    \),\n"
        ),
    ),
    ("services", "audit_service.py"): (
        re.compile(
            r"(?ms)^    # A library metric \(#2213\): every copied field but the "
            r"description, and\n.*?^    \),\n"
        ),
        re.compile(r'(?m)^    EntityType\.LIBRARY_METRIC: \("description",\),\n'),
        re.compile(r'(?m)^                "library_metric_id",\n'),
        re.compile(
            r"(?m)^        ActionType\.LIBRARY_METRIC_[A-Z]+,\n(?:        ActionType\.LIBRARY_METRIC_[A-Z]+,\n){3}"
        ),
    ),
}

#: What names the library, as the no-reader scan reads it.
NAME = re.compile(r"library_?metric", re.IGNORECASE)
#: The library's routes' module, by its name.
MODULE = re.compile(r"\bmetric_library\b")
#: The files under ``backend/app`` of the copy that still name the library,
#: as the release before them did not: the etag's list of metric columns and
#: the audit vocabulary.
LEFT = {"services/visual.py", "models/audit_log.py"}


def _naming(app: Path, pattern) -> set:
    return {
        path.relative_to(app).as_posix()
        for path in app.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".json", ".sql")
        and pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    }


def without_the_metric_library(tree: Path) -> None:
    """Remove the revision, the library's modules and every line that names
    them from the copy at *tree*, then check that only ``LEFT`` names the
    library and nothing names its routes' module."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    for parts in DELETED:
        app.joinpath(*parts).unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
    left = _naming(app, NAME)
    assert left == LEFT, f"the copy still names the library in {sorted(left - LEFT)}"
    module = _naming(app, MODULE)
    assert module == set(), (
        f"the copy still names its routes' module in {sorted(module)}"
    )
