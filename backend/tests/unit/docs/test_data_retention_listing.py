"""The Data Retention page's listing query is the one a test runs (#2042).

``backend/tests/unit/core/test_event_and_assignment_retention_setting.py``
runs ``LISTING_SQL`` against PostgreSQL beside a deletion run, and checks that
it lists exactly what the run deletes at N, N + 1 and N + 2 days. That file
reads no page, so this one, which runs on a docs-only pull request, holds the
page's one ``sql`` block to that text, character for character. The constant
is read from the file with ``ast``: nothing is imported, and no database is
needed.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
PAGE = REPO_ROOT / "docs" / "self-hosting" / "data-retention.md"
RUNNER = (
    REPO_ROOT
    / "backend"
    / "tests"
    / "unit"
    / "core"
    / "test_event_and_assignment_retention_setting.py"
)

_SQL_BLOCK = re.compile(r"^```sql\n(.*?)^```\n", re.M | re.S)


def _listing_sql() -> str:
    tree = ast.parse(RUNNER.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and [getattr(t, "id", None) for t in node.targets] == ["LISTING_SQL"]
            and isinstance(node.value, ast.Constant)
        ):
            return node.value.value
    raise AssertionError(f"no LISTING_SQL string in {RUNNER.name}")


@pytest.mark.regression
def test_the_pages_listing_is_the_query_the_test_runs():
    blocks = _SQL_BLOCK.findall(PAGE.read_text(encoding="utf-8"))
    assert blocks == [_listing_sql()]
