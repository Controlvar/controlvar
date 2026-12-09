"""What the metric library's schema adds to the code (#2213), for the tests that
copy this tree and take it out to stand for the release before it.

``t2213_metric_library``'s file, the model module ``library_metric.py``, its
entry in ``CORE_MODEL_MODULES``, and ``Metric.library_metric_id`` with its
comment. Without them the copy names neither the table nor the column, as the
release before them did. The design etag's ``DESIGN_METRIC_COLUMNS_WHEN_SET``
keeps the column's name: without the column it reads null and hashes nothing,
as before. Each pattern is a whole statement and is found exactly once; if one
is not found, the test that uses this says so rather than testing the wrong
tree. No git: a copy made by ``scripts/core_build.sh`` has no ``.git``.
"""

from __future__ import annotations

import re
from pathlib import Path

REVISION = "t2213_metric_library"

#: The model module the copy loses.
MODEL = ("models", "library_metric.py")

#: The file under ``backend/app``: what is removed from it.
ADDED = {
    ("models", "experiment.py"): (
        re.compile(
            r"(?ms)^    # The library metric this metric was copied from \(#2213\).*?"
            r"^    library_metric_id = Column\(UUID\(as_uuid=True\), nullable=True\)\n"
        ),
    ),
    ("models", "__init__.py"): (re.compile(r'(?m)^    "library_metric",\n'),),
}


def without_the_metric_library(tree: Path) -> None:
    """Remove the revision, the model and the column from the copy at
    *tree*."""
    app = tree / "backend" / "app"
    (revision_file,) = (app / "db" / "migrations" / "versions").glob(f"{REVISION}_*.py")
    revision_file.unlink()
    app.joinpath(*MODEL).unlink()
    for parts, additions in ADDED.items():
        module = app.joinpath(*parts)
        source = module.read_text(encoding="utf-8")
        for addition in additions:
            source, found = addition.subn("", source)
            assert found == 1, f"{found} matches of {addition.pattern}: update it"
        module.write_text(source, encoding="utf-8")
