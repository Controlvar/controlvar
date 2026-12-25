"""The user guide's worked example of decision criteria agrees with ``decide``.

The example (docs/guides/user-guide.md, "Decision criteria") gives a start, a
target and a minimum runtime, then a table of three moments: when, the users in
each arm, how many bought in each, the verdict and its sentence; then the
effect's interval on the first moment and a contrast at the last. Its numbers
are pinned by ``backend/tests/unit/services/test_decision_worked_example.py``,
but that test does not read the page, so the page and its claims registry
could be edited together to say something else. Here the page is read back,
every number is fed to ``decide`` (with the real metric result and
sample-ratio check), and what it answers must be what the page says.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Tuple

import pytest

from backend.app.services.decision import Criteria, DecisionInputs, Target, decide
from backend.app.services.srm_service import compute_srm
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)

pytestmark = [pytest.mark.unit]

PAGE = Path(__file__).resolve().parents[4] / "docs/guides/user-guide.md"
CONTROL = "c0000000-0000-4000-8000-000000000001"
TREATMENT = "c0000000-0000-4000-8000-000000000002"

INTRO = re.compile(
    r"starts on (?P<weekday>\w+) (?P<day>\d+) (?P<month>\w+) (?P<year>\d{4}) at "
    r"(?P<time>\d\d:\d\d) UTC, with a target of \+(?P<target>\d+)% and a "
    r"(?P<days>\d+)-day minimum\. Its control converts at (?P<control>\d+)% and "
    r"(?P<name>\w+) at (?P<treatment>\d+)% \((?P<lift>[+\-][\d.]+%)\) throughout:"
)
ROW = re.compile(
    r"^\| (?P<day>\d+) (?P<month>\w+), (?P<time>\d\d:\d\d) UTC \| (?P<users>[\d,]+) "
    r"\| (?P<control>[\d,]+), (?P<treatment>[\d,]+) \| `(?P<verdict>\w+)` "
    r"\| (?P<sentence>.+?) \|$",
    flags=re.MULTILINE,
)
EITHER = re.compile(r"the effect is not decided either \((?P<interval>[^)]+)\)")
CONTRAST = re.compile(
    r"Had \w+ bought (?P<bought>[\d,]+) of (?P<users>[\d,]+) \((?P<rate>[\d.]+)%\), "
    r"even the best end of its interval, (?P<best>[+\-][\d.]+%), would fall short of "
    r"the target, and the verdict would be (?P<verdict>\w+)\."
)


def _number(text: str) -> int:
    return int(text.replace(",", ""))


def _example() -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index("**A worked example.**")
    return text[start : text.index("To roll back,", start)]


def _prose(example: str) -> str:
    """The example's text with its lines joined and its backticks taken out."""
    return re.sub(r"\s+", " ", example.replace("`", ""))


def _moment(day: str, month: str, year: str, time: str) -> datetime:
    return datetime.strptime(f"{day} {month} {year} {time}", "%d %B %Y %H:%M").replace(
        tzinfo=timezone.utc
    )


def _decide(
    intro: Any, now: datetime, control: Tuple[int, int], treatment: Tuple[int, int]
) -> Any:
    """``decide`` for the page's experiment at ``now``: (users, bought) per arm."""
    metric = SimpleNamespace(
        id="c0000000-0000-4000-8000-000000000009",
        name="Purchase",
        event_name="purchase",
        metric_type="conversion",
        is_primary=True,
        minimum_sample_size=100,
        lower_is_better=False,
    )
    result = binomial_metric_result(
        [
            (BinomialVariant(CONTROL, "control", True), *control),
            (BinomialVariant(TREATMENT, intro["name"], False), *treatment),
        ],
        0.05,
        "benjamini_hochberg",
        metric=metric,
    )
    srm = compute_srm(
        {CONTROL: control[0], TREATMENT: treatment[0]}, {CONTROL: 50, TREATMENT: 50}
    )
    criteria = Criteria(
        target=Target("relative", int(intro["target"]) / 100),
        min_runtime_days=int(intro["days"]),
    )
    start = _moment(intro["day"], intro["month"], intro["year"], intro["time"])
    return decide(
        DecisionInputs(
            criteria=criteria,
            status="active",
            start_date=start,
            end_date=None,
            now=now,
            total_users=control[0] + treatment[0],
            metrics=[result],
            sample_size_adequate=min(control[0], treatment[0]) >= 100,
            minimum_sample_size=100,
            srm=srm.to_dict(),
        )
    )


def _effect(decision: Any) -> str:
    return next(r["sentence"] for r in decision.reasons if r["code"] == "effect")


def test_the_page_says_what_decide_answers():
    example = _example()
    prose = _prose(example)
    intro = INTRO.search(prose)
    assert intro, "the example's opening sentence is not in the expected words"
    start = _moment(intro["day"], intro["month"], intro["year"], intro["time"])
    assert start.strftime("%A") == intro["weekday"]

    rows = list(ROW.finditer(example))
    assert len(rows) == 3, [row.group(0) for row in rows]
    decisions = []
    for row in rows:
        users = _number(row["users"])
        control = (users, _number(row["control"]))
        treatment = (users, _number(row["treatment"]))
        assert round(100 * control[1] / users) == int(intro["control"]), row["day"]
        assert round(100 * treatment[1] / users) == int(intro["treatment"]), row["day"]
        now = _moment(row["day"], row["month"], intro["year"], row["time"])
        decision = _decide(intro, now, control, treatment)
        assert (decision.verdict, decision.sentence) == (
            row["verdict"],
            row["sentence"],
        ), f"{row['day']} {row['month']}"
        assert intro["lift"] in _effect(decision), row["day"]
        decisions.append((decision, control))

    either = EITHER.search(prose)
    assert either, "the first moment's interval is not given"
    assert f"(interval {either['interval']})" in _effect(decisions[0][0])

    contrast = CONTRAST.search(prose)
    assert contrast, "the contrast is not in the expected words"
    users, bought = _number(contrast["users"]), _number(contrast["bought"])
    assert f"{100 * bought / users:.1f}" == contrast["rate"]
    last = rows[-1]
    kept = _decide(
        intro,
        _moment(last["day"], last["month"], intro["year"], last["time"]),
        decisions[-1][1],
        (users, bought),
    )
    assert kept.verdict == contrast["verdict"]
    assert f"best end of the interval, {contrast['best']}," in kept.sentence
