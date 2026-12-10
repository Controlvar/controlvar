"""docs/api/stability.md's row for #2513 is there, names the running engine,
and states the counts its regression file pins.

The page's rule ("Beta numbers on a stable route"): a fix that changes the
sequential analysis's numbers gets a row in the table of changed stable
operations naming all three operations, and bumps ``ENGINE_VERSION``.  The
row's numbers come from ``test_sequential_many_looks.py``: each is read from
the page and compared with the value that file holds (``EXACT``, the
Agresti-Caffo measurements ``SHIPPED_UP_AT_50_50`` and
``SHIPPED_DOWN_AT_9_TO_1``, the bands, the cells), so a row left at another
engine version, a number edited on the page alone, or a re-pinned count the
row does not follow fails here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

import pytest

from backend.app.core.stats_engine import ENGINE_VERSION
from backend.tests.unit.stats_validation import test_sequential_many_looks as many

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
STABILITY_PAGE = REPO_ROOT / "docs" / "api" / "stability.md"

#: The three operations whose sequential analysis #2513 changed.
OPERATIONS = (
    "`GET /api/v1/results/{experiment_id}/sequential`",
    "`GET /api/v1/results/{experiment_id}`",
    "`GET /api/v1/experiments/{experiment_id}/results`",
)

_NUMBER = r"(\d{1,3}(?:,\d{3})*)"


def _number(text: str) -> int:
    return int(text.replace(",", ""))


def _rows() -> List[str]:
    """The page's table rows that carry the running engine's version."""
    marker = f"(engine {ENGINE_VERSION})"
    return [
        line
        for line in STABILITY_PAGE.read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and marker in line
    ]


def _row() -> str:
    rows = _rows()
    assert len(rows) == 1, (
        f"docs/api/stability.md has {len(rows)} rows with "
        f"(engine {ENGINE_VERSION}); the #2513 row must name the running engine"
    )
    return rows[0]


def _find(pattern: str, row: str) -> List[int]:
    found = re.findall(pattern, row)
    assert len(found) == 1, (pattern, found)
    groups = found[0] if isinstance(found[0], tuple) else (found[0],)
    return [_number(group) for group in groups]


def test_one_row_names_the_running_engine_and_the_three_operations():
    row = _row()
    operations, changed_by = (cell.strip() for cell in row.split(" | ")[:2])
    assert changed_by == f"#2513 (engine {ENGINE_VERSION})"
    assert [op for op in OPERATIONS if op in operations] == list(OPERATIONS)


def test_the_aa_counts_are_the_regression_files():
    """ "in one simulation of 2,000 such experiments at a 9:1 split read 1,344
    times, 112 were told to stop for the smaller arm being lower, where the
    99.9% band for chance is 73 in each direction; with the larger variance,
    15." """
    paths, looks, shipped, band, now = _find(
        rf"in one simulation of {_NUMBER} such experiments at a 9:1 split read "
        rf"{_NUMBER} times, {_NUMBER} were told to stop for the smaller arm being "
        rf"lower, where the 99\.9% band for chance is {_NUMBER} in each "
        rf"direction; with the larger variance, {_NUMBER}\.",
        _row(),
    )
    cell = "aa_9to1_small_treatment"
    assert (
        many.CELLS[cell].small_share == 0.1
        and many.CELLS[cell].small_arm == "treatment"
    )
    assert (paths, looks) == (many.PATHS, many.CELLS[cell].looks)
    assert shipped == many.SHIPPED_DOWN_AT_9_TO_1[cell]
    assert band == many.MAX_ONE_SIDED
    assert now == many.EXACT[cell][1]


def test_the_power_counts_at_an_even_split_are_the_regression_files():
    """ "10% against 11.5% read 1,344 times stops for the effect in 1,439
    where the old variance stopped 1,440; 10% against 11% read 1,344 times in
    686 where it stopped 686; and 1% against 3% read 20 times in 1,882 where it
    stopped 1,882." """
    found = _find(
        rf"10% against 11\.5% read {_NUMBER} times stops for the effect in "
        rf"{_NUMBER} where the old variance stopped {_NUMBER}; 10% against 11% "
        rf"read {_NUMBER} times in {_NUMBER} where it stopped {_NUMBER}; and 1% "
        rf"against 3% read {_NUMBER} times in {_NUMBER} where it stopped "
        rf"{_NUMBER}\.",
        _row(),
    )
    cells = (
        "power_1to1_10_to_11_5",
        "power_1to1_10_to_11",
        "power_1to1_1_to_3_20_looks",
    )
    expected = []
    for cell in cells:
        expected += [
            many.CELLS[cell].looks,
            many.EXACT[cell][0],
            many.SHIPPED_UP_AT_50_50[cell],
        ]
    assert found == expected


def test_the_power_count_at_nine_to_one_is_the_regression_files():
    """ "10% against 8% stops 1,098 of 2,000, where the old variance, measured
    once on the same simulation, stopped 1,406" """
    now, paths, shipped = _find(
        rf"10% against 8% stops {_NUMBER} of {_NUMBER}, where the old variance, "
        rf"measured once on the same simulation, stopped {_NUMBER},",
        _row(),
    )
    cell = "power_9to1_10_to_8_small_worse"
    assert now == many.EXACT[cell][1]
    assert now >= many.SMALL_ARM_WORSE_FLOOR
    assert paths == many.PATHS
    assert shipped == many.SHIPPED_DOWN_AT_9_TO_1[cell]


def test_the_row_states_the_default_tau_squared_it_was_measured_at():
    (tau,) = re.findall(r"This holds at the default `tau_squared` \((0\.\d+)\)", _row())
    assert float(tau) == many.TAU_SQUARED
