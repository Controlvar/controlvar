"""
Generate ``frontend/src/tests/fixtures/decision-blocks.json``: server-computed
results answers of experiments with decision criteria, for the dashboard's
decision card tests (#2598).

Every case is what ``GET /api/v1/results/{experiment_id}`` answers for the
counts and criteria given here: the metric comes from the results path's own
builder (``binomial_metric_result``, as ``AnalysisService`` calls it), the
sample-ratio check from ``compute_srm``, the verdict and its reasons from
``decide()`` (``backend/app/services/decision.py``) with the inputs
``AnalysisService._decided`` gives it, and the whole answer is serialised
through ``ExperimentResultsResponse`` as the API does. Nothing in a reason is
typed by hand, so a dashboard test that renders one of these is checking the
server's words, not words someone chose.

Every case is decided at the same moment, :data:`NOW`; the dashboard tests
render them with the clock set to another day, so a card that counted days
from the browser's clock would not show the server's sentence.

Usage (from the repository root, venv active):

    python -m backend.scripts.generate_decision_fixtures          # rewrite the file
    python -m backend.scripts.generate_decision_fixtures --check  # exit 1 on drift

``backend/tests/unit/scripts/test_decision_fixtures.py`` runs the same
comparison in every backend job (no database, no ``.git``): a change to
``decide()`` or to the results path that moves a sentence, a state or a number
fails it until the file is regenerated, and then the dashboard tests say
whether the card still reads right.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.app.schemas.results import ExperimentResultsResponse
from backend.app.services.decision import (
    UNREADABLE_REASON,
    Criteria,
    DecisionInputs,
    GuardrailState,
    SequentialInterval,
    Target,
    decide,
    elapsed_days,
    failed_decision,
)
from backend.app.services.srm_service import compute_srm
from backend.app.services.sufficient_stats_analysis import (
    BinomialVariant,
    binomial_metric_result,
)
from backend.scripts.generate_results_interval_fixtures import differences

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_PATH = (
    REPO_ROOT / "frontend" / "src" / "tests" / "fixtures" / "decision-blocks.json"
)

#: The moment every case is decided at.
NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)

#: Ids are derived from the case and variant names, so they never change.
_NAMESPACE = uuid.UUID("2598d3c1-5e0a-4c1d-9b7e-3a2c00002598")

#: ``(name, is_control, users, converting users, traffic allocation)``
Arm = Tuple[str, bool, int, int, int]

#: Fixture A of the plan's verification (V1-V3): 1,000/10,000 against 1,300/10,000.
ARMS_A: List[Arm] = [
    ("control", True, 10_000, 1_000, 50),
    ("treatment", False, 10_000, 1_300, 50),
]


def _id(*parts: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, "/".join(parts)))


def _day(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=timezone.utc)


def _guardrail(
    case: str,
    state: str,
    reason: Optional[str],
    *,
    checked_minutes_ago: Optional[int],
    reading: Optional[Dict[str, Any]] = None,
) -> GuardrailState:
    """A guardrail state as ``decide()`` reads it, built in memory. Nothing
    here reads or writes a table or an experiment's columns: the inventory
    tests (test_guardrails_revision.py, test_decision_columns_have_no_reader.py)
    scan this directory, so the metric's seed is its name and the criteria
    are ``decide()``'s own ``Criteria``."""
    return GuardrailState(
        metric_id=_id(case, "refunds-metric"),
        metric_name="Refunds",
        state=state,
        reason=reason,
        max_harm_percent=5.0,
        min_users=1_000,
        checked_at=(
            None
            if checked_minutes_ago is None
            else NOW - timedelta(minutes=checked_minutes_ago)
        ),
        reading=reading,
    )


def _results(
    case: str,
    *,
    arms: Sequence[Arm],
    criteria: Optional[Criteria],
    status: str = "active",
    start: datetime = _day(1),
    end: Optional[datetime] = None,
    minimum_sample_size: int = 100,
    guardrails: Optional[Sequence[GuardrailState]] = (),
    sequential: bool = False,
    interval: Optional[Callable[[str], SequentialInterval]] = None,
    unreadable: bool = False,
) -> Dict[str, Any]:
    """One results answer, as the API serialises it (``results``), and the
    names of the variants given 0% of the traffic (``zero_arms``), which the
    results page reads from the experiment."""
    level = 0.95
    metric = binomial_metric_result(
        [
            (BinomialVariant(_id(case, name), name, is_control), n, x)
            for name, is_control, n, x, _ in arms
        ],
        1.0 - level,
        "none",
        metric=SimpleNamespace(
            id=_id(case, "metric"),
            name="Checkout",
            metric_type="conversion",
            is_primary=True,
            lower_is_better=False,
        ),
    )
    total_users = sum(n for _, _, n, _, _ in arms)
    srm_result = compute_srm(
        {_id(case, name): n for name, _, n, _, _ in arms},
        {_id(case, name): allocation for name, _, _, _, allocation in arms},
    )
    srm = None if srm_result is None else srm_result.to_dict()
    sample_size_adequate = all(n >= minimum_sample_size for _, _, n, _, _ in arms)
    if unreadable:
        decision = failed_decision(UNREADABLE_REASON)
    else:
        assert criteria is not None
        first_treatment = next(name for name, is_control, *_ in arms if not is_control)
        decision = decide(
            DecisionInputs(
                criteria=criteria,
                status=status,
                start_date=start,
                end_date=end,
                now=NOW,
                total_users=total_users,
                metrics=[metric],
                sample_size_adequate=sample_size_adequate,
                minimum_sample_size=minimum_sample_size,
                srm=srm,
                guardrails=guardrails,
                sequential=sequential,
                interval=(
                    interval(_id(case, first_treatment))
                    if interval is not None
                    else None
                ),
            )
        )
    winner = metric.get("winning_variant_id")
    answer = {
        "experiment_id": _id(case, "experiment"),
        "experiment_name": f"Decision card: {case}",
        "status": status,
        "start_date": start,
        "end_date": end,
        "confidence_level": level,
        "correction_method": "none",
        "sample_size_adequate": sample_size_adequate,
        "computed_at": NOW,
        "summary": {
            "total_users": total_users,
            "total_events": sum(x for _, _, _, x, _ in arms),
            "total_conversions": sum(x for _, _, _, x, _ in arms),
            "duration_days": elapsed_days(start, end, NOW),
            "has_winner": winner is not None,
            "winning_variant_id": winner,
            "recommendation": decision.verdict,
            "recommendation_reason": decision.sentence,
            "decision": decision.block(None if unreadable else criteria, NOW),
        },
        "metrics": [metric],
        "srm": srm,
    }
    return {
        "results": ExperimentResultsResponse.model_validate(answer).model_dump(
            mode="json"
        ),
        "zero_arms": [name for name, _, _, _, allocation in arms if allocation <= 0],
    }


NO_TARGET_7_DAYS = Criteria(target=None, min_runtime_days=7)


def _absolute(points: float) -> Criteria:
    return Criteria(target=Target(kind="absolute", value=points), min_runtime_days=7)


#: ``(case id, what it shows, builder)``; the builder gets the case id.
Case = Tuple[str, str, Callable[[str], Dict[str, Any]]]

CASES: List[Case] = [
    (
        "enough_users",
        "Running, 9 days of 7, the treatment significantly better, held by the "
        "metric's 2,000 users per variant: video_hero 1,973 of 2,000 (27 more)",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 2_027, 240, 50),
                ("video_hero", False, 1_973, 330, 50),
            ],
            criteria=NO_TARGET_7_DAYS,
            minimum_sample_size=2_000,
        ),
    ),
    (
        "runtime_pending",
        "Running 3 days of 7: '4 more days', with ready_at",
        lambda c: _results(c, arms=ARMS_A, criteria=NO_TARGET_7_DAYS, start=_day(6)),
    ),
    (
        "keep_below_target",
        "Fixture A against a target of +6 points: every treatment below it, Keep control",
        lambda c: _results(c, arms=ARMS_A, criteria=_absolute(0.06)),
    ),
    (
        "ship",
        "Fixture A against a target of +0.5 points: Ship the treatment, every check met",
        lambda c: _results(c, arms=ARMS_A, criteria=_absolute(0.005)),
    ),
    (
        "straddles",
        "Fixture A against a target of +3.5 points: the interval still includes the target",
        lambda c: _results(c, arms=ARMS_A, criteria=_absolute(0.035)),
    ),
    (
        "sample_ratio_mismatch",
        "10,000 against 8,500 on a 50/50 split: Inconclusive on the sample ratio",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 10_000, 1_000, 50),
                ("treatment", False, 8_500, 1_105, 50),
            ],
            criteria=_absolute(0.005),
        ),
    ),
    (
        "guardrail_breached",
        "Fixture A with a breached guardrail: Keep control (roll back), with checked_at",
        lambda c: _results(
            c,
            arms=ARMS_A,
            criteria=_absolute(0.005),
            guardrails=[
                _guardrail(
                    c,
                    "breached",
                    None,
                    checked_minutes_ago=10,
                    reading={
                        "treatments": [
                            {
                                "variant_name": "treatment",
                                "breached": True,
                                "relative_difference_percent": 60.0,
                            }
                        ]
                    },
                )
            ],
        ),
    ),
    (
        "guardrail_not_measured",
        "Fixture A with a guardrail checked with too few users: held on it",
        lambda c: _results(
            c,
            arms=ARMS_A,
            criteria=_absolute(0.005),
            guardrails=[
                _guardrail(
                    c,
                    "not_measured",
                    "too_few_users",
                    checked_minutes_ago=4,
                    reading={
                        "control_users": 640,
                        "treatments": [{"variant_name": "treatment", "users": 610}],
                    },
                )
            ],
        ),
    ),
    (
        "ended_short",
        "Completed on day 3 of 7: Inconclusive, 'ran 3 of 7 days'",
        lambda c: _results(
            c,
            arms=ARMS_A,
            criteria=NO_TARGET_7_DAYS,
            status="completed",
            end=_day(4),
        ),
    ),
    (
        "unreadable",
        "Stored criteria that cannot be read: Inconclusive with the fixed reason, no checks",
        lambda c: _results(c, arms=ARMS_A, criteria=None, unreadable=True),
    ),
    (
        "zero_arm",
        "A third variant given 0% of the traffic: held on its 0 of 100 users",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 120, 12, 50),
                ("treatment", False, 120, 30, 50),
                ("v2", False, 0, 0, 0),
            ],
            criteria=NO_TARGET_7_DAYS,
        ),
    ),
    (
        "zero_arm_and_breach",
        "The same 0% third variant, with a breached guardrail: Keep control (roll back), "
        "a verdict the empty arm does not hold back",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 120, 12, 50),
                ("treatment", False, 120, 30, 50),
                ("v2", False, 0, 0, 0),
            ],
            criteria=NO_TARGET_7_DAYS,
            guardrails=[
                _guardrail(
                    c,
                    "breached",
                    None,
                    checked_minutes_ago=10,
                    reading={
                        "treatments": [
                            {
                                "variant_name": "treatment",
                                "breached": True,
                                "relative_difference_percent": 40.0,
                            }
                        ]
                    },
                )
            ],
        ),
    ),
    (
        "sample_ratio_not_checked",
        "A treatment given 0% of the traffic: the sample ratio cannot be checked",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 400, 40, 100),
                ("treatment", False, 0, 0, 0),
            ],
            criteria=NO_TARGET_7_DAYS,
        ),
    ),
    (
        "sequential_three_variants",
        "Sequential testing with two treatments: the first ships on its sequence, "
        "the second is not assessed",
        lambda c: _results(
            c,
            arms=[
                ("control", True, 4_000, 400, 34),
                ("one_page", False, 4_000, 520, 33),
                ("two_step", False, 4_000, 430, 33),
            ],
            criteria=NO_TARGET_7_DAYS,
            sequential=True,
            interval=lambda first: SequentialInterval(
                variant_id=first, lower=0.012, upper=0.048, point=0.03
            ),
        ),
    ),
]


def build_fixtures() -> Dict[str, Any]:
    return {
        "generated_by": "python -m backend.scripts.generate_decision_fixtures",
        "decided_at": NOW.isoformat().replace("+00:00", "Z"),
        "cases": {
            case_id: {"what": what, **build(case_id)} for case_id, what, build in CASES
        },
    }


def render(fixtures: Dict[str, Any]) -> str:
    return json.dumps(fixtures, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare with the committed file and exit 1 if it differs",
    )
    parser.add_argument("--output", type=Path, default=FIXTURES_PATH)
    args = parser.parse_args(argv)

    fixtures = build_fixtures()
    if args.check:
        current = (
            json.loads(args.output.read_text(encoding="utf-8"))
            if args.output.exists()
            else {}
        )
        drift = differences(json.loads(render(fixtures)), current)
        if drift:
            print(
                f"{args.output} is out of date: run "
                "`python -m backend.scripts.generate_decision_fixtures`",
                file=sys.stderr,
            )
            for line in drift[:20]:
                print(f"  {line}", file=sys.stderr)
            return 1
        print(f"{args.output} is current")
        return 0
    args.output.write_text(render(fixtures), encoding="utf-8")
    print(f"wrote {args.output}: {len(fixtures['cases'])} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
