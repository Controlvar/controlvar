"""``before`` and ``after`` compare two moments, whatever mix of formats names them.

The reference says both sides are an ISO 8601 string or a Unix timestamp. A
string with a ``Z`` (or an offset) names a moment on its own; a string with no
zone, a date alone and a timestamp are read as UTC. Mixing a zoned value with
an unzoned one used to compare a naive date with an aware one, which raises
``TypeError``; the branch caught it and answered ``False``, so a rule such as
``signup_at after "2026-01-01T00:00:00Z"`` never held for a user whose app sent
a timestamp.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.core.rules_engine import apply_operator
from backend.app.schemas.targeting_rule import OperatorType

pytestmark = [pytest.mark.unit, pytest.mark.regression]

AFTER = OperatorType.AFTER
BEFORE = OperatorType.BEFORE

# 2026-01-01T00:00:00Z is 1767225600 seconds after the epoch.
MIDNIGHT_Z = "2026-01-01T00:00:00Z"
MIDNIGHT_EPOCH = 1767225600
ONE_AM_EPOCH = 1767229200

# (actual, expected): the actual value is one hour after the expected one.
MIXED_AFTER = [
    pytest.param(ONE_AM_EPOCH, MIDNIGHT_Z, id="epoch-vs-Z"),
    pytest.param("2026-01-01T01:00:00", MIDNIGHT_Z, id="zoneless-vs-Z"),
    pytest.param("2026-01-01T01:00:00Z", MIDNIGHT_EPOCH, id="Z-vs-epoch"),
    pytest.param(
        "2026-01-01T01:00:00+00:00", "2026-01-01T00:00:00", id="offset-vs-zoneless"
    ),
    pytest.param(
        "2026-01-01T02:00:00+01:00",
        "2026-01-01T00:00:00",
        id="plus-one-offset-vs-zoneless",
    ),
    pytest.param("2026-01-02", "2026-01-01T00:00:00Z", id="date-vs-Z"),
    pytest.param("2026-01-01T01:00:00", MIDNIGHT_EPOCH, id="zoneless-vs-epoch"),
]


@pytest.mark.parametrize(("later", "earlier"), MIXED_AFTER)
def test_mixed_formats_compare_as_moments(later, earlier):
    assert apply_operator(AFTER, later, earlier) is True
    assert apply_operator(BEFORE, earlier, later) is True
    assert apply_operator(AFTER, earlier, later) is False
    assert apply_operator(BEFORE, later, earlier) is False


@pytest.mark.parametrize(
    ("actual", "expected"),
    [
        pytest.param(MIDNIGHT_EPOCH, MIDNIGHT_Z, id="epoch-equals-Z"),
        pytest.param("2026-01-01T00:00:00", MIDNIGHT_Z, id="zoneless-equals-Z"),
        pytest.param("2026-01-01T01:00:00+01:00", MIDNIGHT_Z, id="offset-equals-Z"),
        pytest.param("2026-01-01", MIDNIGHT_EPOCH, id="date-equals-epoch"),
    ],
)
def test_equal_moments_are_neither_before_nor_after(actual, expected):
    assert apply_operator(AFTER, actual, expected) is False
    assert apply_operator(BEFORE, actual, expected) is False


@pytest.mark.parametrize(
    ("later", "earlier"),
    [
        pytest.param(ONE_AM_EPOCH, MIDNIGHT_EPOCH, id="epoch-epoch"),
        pytest.param(
            "2026-01-01T01:00:00", "2026-01-01T00:00:00", id="zoneless-zoneless"
        ),
        pytest.param("2026-01-01T01:00:00Z", MIDNIGHT_Z, id="Z-Z"),
        pytest.param(
            "2026-01-01T02:00:00+01:00", "2025-12-31T23:00:00-01:00", id="offset-offset"
        ),
    ],
)
def test_same_format_pairs_keep_their_answers(later, earlier):
    assert apply_operator(AFTER, later, earlier) is True
    assert apply_operator(BEFORE, earlier, later) is True
    assert apply_operator(AFTER, earlier, later) is False
    assert apply_operator(BEFORE, later, earlier) is False


def test_a_value_that_is_not_a_date_is_still_false():
    assert apply_operator(AFTER, "not a date", MIDNIGHT_Z) is False
    assert apply_operator(AFTER, MIDNIGHT_EPOCH, "not a date") is False


def test_answers_do_not_depend_on_the_host_time_zone():
    """A timestamp and a zoneless string are read as UTC, not as the host's clock.

    Runs in a child process because the C library reads ``TZ`` once.
    """
    root = Path(__file__).resolve().parents[4]
    code = (
        "from backend.app.core.rules_engine import apply_operator\n"
        "from backend.app.schemas.targeting_rule import OperatorType as O\n"
        f"z = {MIDNIGHT_Z!r}\n"
        f"assert apply_operator(O.AFTER, {ONE_AM_EPOCH}, z) is True\n"
        f"assert apply_operator(O.AFTER, {MIDNIGHT_EPOCH}, z) is False\n"
        f"assert apply_operator(O.BEFORE, {MIDNIGHT_EPOCH}, z) is False\n"
        "assert apply_operator(O.AFTER, '2026-01-01T01:00:00', z) is True\n"
        "assert apply_operator(O.AFTER, '2026-01-01T00:00:00', z) is False\n"
        "assert apply_operator(O.BEFORE, '2025-12-31T23:00:00', z) is True\n"
        "print('ok')\n"
    )
    env = {**os.environ, "TZ": "Asia/Tokyo"}
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
