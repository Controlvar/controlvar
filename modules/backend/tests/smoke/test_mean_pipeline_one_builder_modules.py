"""A mean metric's per-user values are read in one place: the modules' twin.

``backend/tests/smoke/test_mean_pipeline_one_builder.py`` holds the scan, its
rules and the entries for ``backend/app`` and ``backend/scripts``; a core file
may not name a module's path, so this one runs the same scan over
``modules/backend/app`` with that tree's entries. ``HOMES`` (each name's one
definition) is the core's: every name is defined there, so a def of one here
is a site. The warehouse metric query is admitted for rule (c) only: its SQL
sums each unit's ``metric_value`` in the warehouse.
"""

from __future__ import annotations

import pathlib

import pytest

from backend.tests.smoke.test_mean_pipeline_one_builder import (
    HOMES,
    C,
    Pairs,
    arms_parameters,
    raw_counts,
    scan_tree,
    stale_allowed,
    table_shape,
    unclassified,
    unrefused,
)

pytestmark = [pytest.mark.smoke]

REPO = pathlib.Path(__file__).resolve().parents[4]
ROOTS = ("modules/backend/app",)

#: ``<path>::<qualname>`` -> the pairs admitted there.
ALLOWED: dict[str, Pairs] = {
    "modules/backend/app/services/warehouse_query_builder.py::build_metric_query": (
        frozenset({(C, "sum")})
    ),
}

#: Each statistic in this tree that takes the arms: none.
CHECKED: dict[str, tuple[str, bool]] = {}

#: What the scan sees here with no entry at all (see the core's RAW_COUNTS).
RAW_COUNTS = {"a": 0, "b": 0, "c": 1, "d": 0, "forms": 0}


def _scan():
    return scan_tree(REPO, ROOTS)


def test_each_root_is_scanned():
    scan = _scan()
    for root in ROOTS:
        assert scan.files[root] > 0, f"scanned 0 files under {root}"


def test_no_unclassified_site():
    found = unclassified(_scan().sites, HOMES, ALLOWED)
    assert found == [], "\n".join(
        [
            *found,
            "Per-user values of a mean metric are read by "
            "mean_arms.prepare_mean_arms: read them there, or classify the site "
            "in ALLOWED.",
        ]
    )


def test_no_stale_entry():
    problems = stale_allowed(_scan(), HOMES, ALLOWED)
    assert problems == [], "\n".join(problems)


def test_the_table_keeps_its_shape():
    assert table_shape(ALLOWED, ROOTS) == []


def test_each_statistic_on_the_arms_refuses_other_types():
    assert unrefused(REPO, CHECKED) == []


def test_every_parameter_annotated_with_the_arms_is_checked():
    unchecked = sorted(arms_parameters(REPO, ROOTS) - set(CHECKED))
    assert unchecked == [], unchecked


def test_the_raw_counts_per_rule():
    assert raw_counts(_scan().sites) == RAW_COUNTS
