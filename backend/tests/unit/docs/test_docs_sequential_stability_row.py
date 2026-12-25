"""docs/api/stability.md's rows for #2513 and #2514 are there, name their
engines, and state the counts their regression files pin.

The page's rule ("Beta numbers on a stable route"): a fix that changes the
sequential analysis's numbers gets a row in the table of changed stable
operations naming all three operations, and bumps ``ENGINE_VERSION``.

* #2513's row names engine 1.23.0, the version it shipped in: it is a dated
  statement, so it is keyed to that literal and stays when the engine moves
  on.  Its numbers come from ``test_sequential_many_looks.py``: each is read
  from the page and compared with the value that file holds (``EXACT``, the
  Agresti-Caffo measurements ``SHIPPED_UP_AT_50_50`` and
  ``SHIPPED_DOWN_AT_9_TO_1``, the bands, the cells).
* #2514's row names engine 1.24.0, the version it shipped in, keyed to that
  literal in the same way (the engine moved on to 1.25.0, #2598).  Its
  numbers come from ``test_sequential_large_tau.py`` (``EXACT``,
  ``STORED_APPLIED``, ``CONVERSION_MOVED``, the limits and the band).
* #2627's row names engine 1.26.0, keyed the same way, and every field of
  the sequential block that moves when an experiment's days stop at its end
  date, the live stream's ``days_running`` too, and says the results serve no
  answer cached before the upgrade.

So a row left at another engine version, a number edited on the page alone,
or a re-pinned count the row does not follow fails here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

import pytest

from backend.tests.unit.stats_validation import test_sequential_large_tau as large
from backend.tests.unit.stats_validation import test_sequential_many_looks as many

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
STABILITY_PAGE = REPO_ROOT / "docs" / "api" / "stability.md"

#: The engine #2513's row shipped in.
ENGINE_OF_2513 = "1.23.0"
#: The engine #2514's row shipped in.
ENGINE_OF_2514 = "1.24.0"
#: The engine #2627's row shipped in.
ENGINE_OF_2627 = "1.26.0"

#: The three operations whose sequential analysis #2513 and #2514 changed.
OPERATIONS = (
    "`GET /api/v1/results/{experiment_id}/sequential`",
    "`GET /api/v1/results/{experiment_id}`",
    "`GET /api/v1/experiments/{experiment_id}/results`",
)

_NUMBER = r"(\d{1,3}(?:,\d{3})*)"


def _number(text: str) -> int:
    return int(text.replace(",", ""))


def _rows(version: str) -> List[str]:
    """The page's table rows that carry the engine *version*."""
    marker = f"(engine {version})"
    return [
        line
        for line in STABILITY_PAGE.read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and marker in line
    ]


def _row(version: str = ENGINE_OF_2513) -> str:
    rows = _rows(version)
    assert len(rows) == 1, (
        f"docs/api/stability.md has {len(rows)} rows with (engine {version}); "
        "there must be exactly one"
    )
    return rows[0]


def _find(pattern: str, row: str) -> List[int]:
    found = re.findall(pattern, row)
    assert len(found) == 1, (pattern, found)
    groups = found[0] if isinstance(found[0], tuple) else (found[0],)
    return [_number(group) for group in groups]


def _names_the_three_operations(row: str, changed_by: str) -> None:
    operations, by = (cell.strip() for cell in row.split(" | ")[:2])
    assert by == changed_by
    assert [op for op in OPERATIONS if op in operations] == list(OPERATIONS)


# ---------------------------------------------------------------------------
# #2513 (engine 1.23.0)
# ---------------------------------------------------------------------------


def test_one_row_names_the_engine_2513_shipped_in_and_the_three_operations():
    _names_the_three_operations(_row(), f"#2513 (engine {ENGINE_OF_2513})")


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


# ---------------------------------------------------------------------------
# #2514 (engine 1.24.0)
# ---------------------------------------------------------------------------


def test_one_row_names_the_engine_2514_shipped_in_and_the_three_operations():
    _names_the_three_operations(
        _row(ENGINE_OF_2514), f"#2514 (engine {ENGINE_OF_2514})"
    )


def test_the_row_states_the_two_limits():
    (conversion, mean) = re.findall(
        r"applies at most (0\.\d+) of a conversion metric's stored "
        r"`sequential_testing_config\.tau_squared`, and at most (0\.\d+), the "
        r"default, of a revenue, count, duration or custom metric's",
        _row(ENGINE_OF_2514),
    )[0]
    assert (float(conversion), float(mean)) == (
        large.CONVERSION_TAU_SQUARED_LIMIT,
        large.MEAN_TAU_SQUARED_LIMIT,
    )


def test_the_aa_counts_at_a_large_tau_squared_are_the_regression_files():
    """ "in one simulation of 2,000 A/A experiments at a 9:1 split, 2,000 users
    at a 10% rate read 1,344 times with tau_squared stored at 1, 128 were told
    to stop for the smaller arm being higher and 1 for it being lower (measured
    once), where the 99.9% band for chance is 73 in each direction; at the
    limit, 2 and 6." """
    paths, users, looks, up, down, band, now_up, now_down = _find(
        rf"in one simulation of {_NUMBER} A/A experiments at a 9:1 split, "
        rf"{_NUMBER} users at a 10% rate read {_NUMBER} times with `tau_squared` "
        rf"stored at 1, {_NUMBER} were told to stop for the smaller arm being "
        rf"higher and {_NUMBER} for it being lower \(measured once\), where the "
        rf"99\.9% band for chance is {_NUMBER} in each direction; at the limit, "
        rf"{_NUMBER} and {_NUMBER}\.",
        _row(ENGINE_OF_2514),
    )
    name = "aa_9to1_10pct_2k_users"
    cell = large.CELLS[name]
    assert (cell.small_share, cell.small_arm, cell.p_control) == (
        0.1,
        "treatment",
        0.10,
    )
    assert large.STORED[name] == 1.0
    assert (paths, users, looks) == (large.PATHS, cell.users, cell.looks)
    assert (up, down) == large.STORED_APPLIED[name]
    assert band == large.MAX_ONE_SIDED
    assert (now_up, now_down) == large.EXACT[name][:2]


def test_the_moved_answers_are_the_regression_files():
    found = _find(
        rf"Of {_NUMBER} random count sets above the limit, {_NUMBER} that showed "
        rf'`"continue"` now show a stop and {_NUMBER} the reverse, the evidence '
        rf"label changed in {_NUMBER}, and `always_valid_p_value` fell in "
        rf"{_NUMBER} and rose in {_NUMBER}\.",
        _row(ENGINE_OF_2514),
    )
    assert tuple(found) == large.CONVERSION_MOVED


def test_the_power_counts_at_a_large_tau_squared_are_the_regression_files():
    """ "50% against 60% at 2,000 users with tau_squared stored at 0.1 stops for
    the effect in 1,914 of 2,000 where the stored value stopped 1,818 (measured
    once)" and "50% against 80% at 60 users read after every user, stored at
    1, stops for the effect in 392 where the stored value stopped 996
    (measured once)" """
    row = _row(ENGINE_OF_2514)
    users, now, paths, stored = _find(
        rf"50% against 60% at {_NUMBER} users with `tau_squared` stored at 0\.1 "
        rf"stops for the effect in {_NUMBER} of {_NUMBER} where the stored value "
        rf"stopped {_NUMBER} \(measured once\)",
        row,
    )
    name = "power_1to1_50_to_60_2k_users"
    assert (users, paths) == (large.CELLS[name].users, large.PATHS)
    assert now == large.EXACT[name][0] >= large.POWER_FLOOR[name]
    assert stored == large.STORED_APPLIED[name][0]

    users, now, stored = _find(
        rf"50% against 80% at {_NUMBER} users read after every user, stored at 1, "
        rf"stops for the effect in {_NUMBER} where the stored value stopped "
        rf"{_NUMBER} \(measured once\)",
        row,
    )
    name = "power_1to1_50_to_80_60_users"
    cell = large.CELLS[name]
    assert users == cell.users == cell.looks
    assert large.STORED[name] == 1.0
    assert now == large.EXACT[name][0] >= large.POWER_FLOOR[name]
    assert stored == large.STORED_APPLIED[name][0]


# ---------------------------------------------------------------------------
# #2627 (engine 1.26.0)
# ---------------------------------------------------------------------------

#: What moves when an ended experiment's days stop at its end date: the five
#: fields of the sequential block, and the live stream's days.
FIELDS_OF_2627 = (
    "`at_risk`",
    "`long_running_risk.actual_duration_days`",
    "`risk_ratio`",
    "`long_running_risk.is_at_risk`",
    "`long_running_risk.recommendation`",
    "`days_running`",
)


def test_one_row_names_the_engine_2627_shipped_in_and_the_three_operations():
    _names_the_three_operations(
        _row(ENGINE_OF_2627), f"#2627 (engine {ENGINE_OF_2627})"
    )


def test_the_2627_row_names_every_field_that_moved_and_the_cache():
    row = _row(ENGINE_OF_2627)
    assert [field for field in FIELDS_OF_2627 if field not in row] == []
    assert "`/results` serves no answer cached before the upgrade." in row
