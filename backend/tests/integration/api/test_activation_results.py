"""An experiment with an activation event counts one population in every view
(#2599).

On ``activation_world``'s rows 7 of the control's 12 users activate and 5 of
the treatment's 11, and 4 and 3 of them convert. Every view below is held to
those numbers, or refuses the experiment with ``activation_event_not_applied``;
none answers a number over the assigned users. A guardrail is the one reader
of every assigned user, and says 12 and 11.

``test_random_histories_equal_the_reference`` holds the results to
``activation_world.reference``, which shares no code with them.
"""

from __future__ import annotations

import dataclasses
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Dict, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event

from backend.app.core.bandit_scheduler import BanditScheduler
from backend.app.main import app
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import ExperimentStatus, MetricType
from backend.app.models.segment import Segment, SegmentKind, SegmentMember
from backend.app.services import experiment_guardrails
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.event_matching import activated_starts, one_population
from backend.app.services.metric_definition import placeholder
from backend.app.services.metric_kinds import MetricKindRefused
from backend.app.services.srm_service import compute_srm_for_experiment
from backend.tests.integration import activation_world as aw
from backend.tests.integration import identity_alias_world as aliases
from backend.tests.integration import metric_window_world as mw
from backend.tests.integration.api.test_converting_users_consistency import (
    _bayesian_counts,
    _cumulative_counts,
    _results_counts,
    _sequential_inputs,
    _streaming_counts,
)
from backend.tests.integration.conftest import make_client_for_user

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.regression,
]

NOT_APPLIED = "activation_event_not_applied"
CHECKOUT = {
    "steps": ["purchase", "receipt"],
}
RATIO = {
    "numerator": {"event_name": "purchase", "value": "sum"},
    "denominator": {"event_name": "receipt", "value": "count"},
}


@pytest.fixture
def client(db_session, admin_user) -> Iterator[TestClient]:
    yield make_client_for_user(db_session, admin_user)
    app.dependency_overrides.clear()


@pytest.fixture
def build(db_session, admin_user) -> Iterator:
    """``build(rows=..., metrics=..., **experiment fields)``: an experiment of
    ``activation_world``'s rows with the activation event, removed after."""
    made = []

    def make(**fields) -> mw.World:
        world = mw.build(
            db_session,
            admin_user.id,
            **{
                "rows": aw.ROWS,
                "metrics": [mw.IN_A_DAY],
                "activation_event_name": aw.ACTIVATION,
                **fields,
            },
        )
        made.append(world)
        return world

    yield make
    mw.remove(db_session, [w.experiment.id for w in made])


def _get(client, path, status=200, **params) -> Dict:
    response = client.get(path, params={"use_cache": "false", **params})
    assert response.status_code == status, response.text
    return response.json()


def _counts(metric) -> Dict:
    return {
        v["variant_name"]: {"n": v["sample_size"], "converted": v["conversions"]}
        for v in metric["variants"]
    }


# ---------------------------------------------------------------------------
# Every view
# ---------------------------------------------------------------------------


def test_the_expected_counts_are_the_reference_s():
    """The numbers written by hand in ``activation_world`` are what its
    reference counts on the same rows (u16's activation, stored as a text
    with an offset, given as the instant it names)."""
    histories = []
    for row in aw.ROWS:
        sent = tuple(
            (
                item.event_name,
                item.tag or row.variant,
                mw.S + (5 * mw.HOUR if isinstance(item.at, str) else item.at),
                item.value,
            )
            for item in row.sent
            if item.event_type != "exposure"
        )
        histories.append(aw.History(row.variant, mw.S + row.assigned, sent))

    def counted(activation):
        found = aw.reference(histories, "purchase", activation, window=24)
        return {arm: {"n": n, "converted": did} for arm, (n, did, _) in found.items()}

    assert counted(aw.ACTIVATION) == aw.EXPECTED
    assert counted(None) == aw.WITHOUT
    assert {arm: c["n"] for arm, c in counted(None).items()} == aw.ASSIGNED


def _views(client, db_session, exp) -> Dict[str, Dict]:
    """Every view that applies the activation event: its users and converting
    users per variant."""
    base = f"/api/v1/results/{exp.id}"
    results = _get(client, base)
    sample_size = _get(client, f"{base}/sample-size")
    (cuped,) = _get(client, f"{base}/cuped")["metrics"]
    daily = {
        "control": {"n": 0, "converted": 0},
        "treatment": {"n": 0, "converted": 0},
    }
    for day in _get(client, f"/api/v1/experiments/{exp.id}/daily-results"):
        for v in day["metrics"][0]["variants"]:
            daily[v["variant_name"]]["n"] += v["assignments"]
            daily[v["variant_name"]]["converted"] += v["conversions"]
    export = client.get(
        "/api/v1/export/variants",
        params={
            "format": "json",
            "start_date": (exp.created_at - timedelta(seconds=1)).isoformat(),
        },
    )
    assert export.status_code == 200, export.text
    report = _get(client, f"/api/v1/export/reports/experiments/{exp.id}")

    def rows_of(rows):
        return {
            r["variant_name"]: {"n": r["assignments"], "converted": r["conversions"]}
            for r in rows
            if r["experiment_id"] == str(exp.id)
        }

    batched = AnalysisService(db_session).get_experiment_results_many([exp.id])
    n = {name: counts["n"] for name, counts in aw.EXPECTED.items()}
    return {
        "results": _results_counts(results),
        "experiment results": _results_counts(
            _get(client, f"/api/v1/experiments/{exp.id}/results")
        ),
        "embedded bayesian": _bayesian_counts(results["bayesian_results"]),
        "bayesian": _bayesian_counts(_get(client, f"{base}/bayesian")),
        "sequential": _sequential_inputs(client, exp),
        "daily": _cumulative_counts(_get(client, f"{base}/daily")),
        "experiment daily": daily,
        # The control's alone: its rate is the plan's baseline.
        "sample size": {
            "control": {
                "n": sample_size["baseline_users"],
                "converted": round(
                    sample_size["baseline_rate"] * sample_size["baseline_users"], 9
                ),
            },
            "treatment": {
                "n": sample_size["current_sample_size_per_variant"],
                "converted": 3,
            },
        },
        # Unadjusted, so each arm's mean is its converting share.
        "cuped": {
            "control": {
                "n": n["control"],
                "converted": round(cuped["adjusted_control_mean"] * n["control"], 9),
            },
            "treatment": {
                "n": n["treatment"],
                "converted": round(
                    cuped["adjusted_treatment_mean"] * n["treatment"], 9
                ),
            },
        },
        "export": rows_of(export.json()),
        "report": rows_of(report["variants"]),
        "batched": _results_counts(batched[str(exp.id)]),
        "stream": _streaming_counts(db_session, exp),
    }


def test_every_view_counts_the_activated_users(client, db_session, build):
    exp = build().experiment
    found = _views(client, db_session, exp)
    wrong = {view: counts for view, counts in found.items() if counts != aw.EXPECTED}
    assert not wrong, f"not {aw.EXPECTED}: {wrong}"

    results = _get(client, f"/api/v1/results/{exp.id}")
    assert results["summary"]["total_users"] == 12
    assert results["summary"]["total_conversions"] == 7
    assert results["activation"] == {
        "event_name": aw.ACTIVATION,
        "assigned_users": 23,
        "activated_users": 12,
        "variants": [
            {
                "variant_id": str(v.id),
                "variant_name": v.name,
                "is_control": v.is_control,
                "assigned_users": aw.ASSIGNED[v.name],
                "activated_users": aw.EXPECTED[v.name]["n"],
            }
            for v in exp.variants
        ],
    }


def test_the_same_rows_without_the_event_count_everybody(client, db_session, build):
    """The control of the test above: the views differ on these rows."""
    exp = build(activation_event_name=None).experiment
    results = _get(client, f"/api/v1/results/{exp.id}")
    assert _results_counts(results) == aw.WITHOUT
    assert results["activation"] is None
    assert results["srm"]["population"] is None
    assert _streaming_counts(db_session, exp) == aw.WITHOUT
    assert _cumulative_counts(_get(client, f"/api/v1/results/{exp.id}/daily")) == (
        aw.WITHOUT
    )


@pytest.mark.parametrize("kind", [MetricType.CONVERSION, MetricType.REVENUE])
def test_an_activation_outside_the_series_counts_on_its_first_or_last_day(
    client, db_session, build, kind
):
    """Of three users per arm, one activates before the first day and two have
    a clock a day ahead: both daily views end at the counts of ``/results``,
    for a share of users and for a mean."""
    ahead = datetime.now(timezone.utc).replace(tzinfo=None) - mw.S + mw.DAY
    before = -3 * mw.DAY
    rows = []
    for number in range(1, 7):
        start = before if number < 3 else ahead
        seen = mw.Sent(start, event_type=aw.ACTIVATION, event_name=aw.ACTIVATION)
        rows.append(
            mw.Row(
                f"u{number:02d}",
                "control" if number % 2 else "treatment",
                (seen, mw.Sent(start + mw.HOUR)),
                True,
                "activates outside the series",
                assigned=before if number < 3 else timedelta(0),
            )
        )
    metric = mw.metric("Ever", hours=None, metric_type=kind, is_primary=True)
    exp = build(rows=rows, metrics=[metric]).experiment
    everyone = {arm: {"n": 3, "converted": 3} for arm in ("control", "treatment")}
    assert _results_counts(_get(client, f"/api/v1/results/{exp.id}")) == everyone

    daily = _get(client, f"/api/v1/results/{exp.id}/daily")
    assert _cumulative_counts(daily) == everyone
    for series in daily["series"]:
        assert [p["sample_size"] for p in series["values"] if p["sample_size"]] == [
            1,
            2,
        ]
        assert series["values"][0]["sample_size"] == 1
        assert series["values"][-1]["sample_size"] == 2

    days = _get(client, f"/api/v1/experiments/{exp.id}/daily-results")
    totals = {arm: {"n": 0, "converted": 0} for arm in everyone}
    for day in days:
        for v in day["metrics"][0]["variants"]:
            totals[v["variant_name"]]["n"] += v["assignments"]
            totals[v["variant_name"]]["converted"] += v["conversions"]
            assert v["conversion_rate"] <= 100.0, (day["date"], v)
    assert totals == everyone


def test_the_export_says_why_a_metric_with_no_event_is_empty(client, build):
    """A primary metric stored with no event name has nothing to count from an
    activation: ``/export/variants`` gives the reason ``/results`` gives, and
    empty result columns."""
    metric = mw.metric("Legacy", hours=None, event_name="", is_primary=True)
    exp = build(metrics=[metric]).experiment
    (answered,) = _get(client, f"/api/v1/results/{exp.id}")["metrics"]
    assert answered["unavailable_reason"] == NOT_APPLIED
    response = client.get("/api/v1/export/variants", params={"format": "json"})
    assert response.status_code == 200, response.text
    rows = [r for r in response.json() if r["experiment_id"] == str(exp.id)]
    assert len(rows) == 2
    for row in rows:
        assert row["unavailable_reason"] == NOT_APPLIED
        assert (row["assignments"], row["conversions"]) == (None, None)


def test_a_mean_reads_the_activated_users_values(client, db_session, build):
    """Revenue per activated user, 40/7 and 30/5, in every view of a mean: the
    1,000 spent before activating is in none of them."""
    metric = mw.metric(
        "Revenue in a day", metric_type=MetricType.REVENUE, is_primary=True
    )
    exp = build(metrics=[metric]).experiment
    base = f"/api/v1/results/{exp.id}"
    results = _get(client, base)
    means = {name: pytest.approx(mean) for name, mean in aw.REVENUE_MEANS.items()}
    (answered,) = results["metrics"]
    assert {v["variant_name"]: v["mean"] for v in answered["variants"]} == means
    assert {
        v["variant_key"]: v["posterior"]["mean"]
        for v in results["bayesian_results"]["variant_results"]
    } == means
    sequence = _get(client, f"{base}/sequential")["confidence_sequence"]
    assert (sequence["lower"] + sequence["upper"]) / 2 == pytest.approx(6 - 40 / 7)
    (cuped,) = _get(client, f"{base}/cuped")["metrics"]
    assert (cuped["adjusted_control_mean"], cuped["adjusted_treatment_mean"]) == (
        means["control"],
        means["treatment"],
    )
    last = {
        s["variant_name"]: (s["cumulative"][-1]["sample_size"], s["cumulative"][-1])
        for s in _get(client, f"{base}/daily")["series"]
    }
    assert {name: n for name, (n, _) in last.items()} == {"control": 7, "treatment": 5}
    assert {name: point["mean"] for name, (_, point) in last.items()} == means
    size = _get(client, f"{base}/sample-size")
    assert (size["baseline_users"], size["baseline_mean"]) == (7, means["control"])


def _with_receipts(rows):
    """A receipt ten minutes after every purchase."""
    return tuple(
        dataclasses.replace(
            row,
            sent=row.sent
            + tuple(
                dataclasses.replace(
                    item,
                    at=item.at + mw.HOUR / 6,
                    event_type="receipt",
                    event_name="receipt",
                )
                for item in row.sent
                if item.event_name == "purchase"
            ),
        )
        for row in rows
    )


def test_a_funnel_a_ratio_and_retention_read_the_activated_users(
    client, db_session, build
):
    """No window. The purchases after activating are u01, u07, u09, u17, u19
    and u02, u04, u16, each with its receipt: 5 of 7 and 3 of 5 on both of a
    funnel's steps, a ratio of 10 per receipt, and retention (the first hour
    to the 24th after activating) without u07 and u17."""
    funnel = mw.metric(
        "Checkout", hours=None, event_name=placeholder("f"), is_primary=True
    )
    exp = build(
        rows=_with_receipts(aw.ROWS),
        metrics=[
            {**funnel, "kind": "funnel", "definition": CHECKOUT},
            {
                **mw.metric("Per receipt", hours=None, metric_type=MetricType.COUNT),
                "event_name": placeholder("r"),
                "kind": "ratio",
                "definition": RATIO,
            },
            {
                **mw.metric("Kept", hours=23),
                "event_name": placeholder("k"),
                "kind": "retention",
                "delay_hours": 1,
                "definition": {"event_name": "purchase"},
            },
        ],
    ).experiment
    results = _get(client, f"/api/v1/results/{exp.id}")
    by_name = {m["metric_name"]: m for m in results["metrics"]}
    of_the_activated = {
        "control": {"n": 7, "converted": 5},
        "treatment": {"n": 5, "converted": 3},
    }
    assert [_counts(step) for step in by_name["Checkout"]["funnel_steps"]] == [
        of_the_activated,
        of_the_activated,
    ]
    assert _counts(by_name["Checkout"]) == of_the_activated
    ratio = {v["variant_name"]: v for v in by_name["Per receipt"]["variants"]}
    assert {name: v["sample_size"] for name, v in ratio.items()} == {
        "control": 7,
        "treatment": 5,
    }
    assert {name: v["mean"] for name, v in ratio.items()} == {
        "control": 10.0,
        "treatment": 10.0,
    }
    assert _counts(by_name["Kept"]) == {
        "control": {"n": 7, "converted": 3},
        "treatment": {"n": 5, "converted": 3},
    }
    assert results["summary"]["total_conversions"] == 8


def test_an_open_window_is_counted_from_the_activation(client, db_session, build):
    """Everybody was assigned three days ago. u01, u02 and u03 activated an
    hour ago, so their 24-hour window is still open and a retention metric
    does not count them yet; u04 activated two days before that, so theirs has
    closed."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lately = now - timedelta(hours=1) - mw.S
    rows = [
        dataclasses.replace(
            row,
            sent=(aw._seen(at), mw.Sent(at + mw.HOUR / 2)),
            assigned=lately - 3 * mw.DAY,
        )
        for row in aw.ROWS[:4]
        for at in [lately - (2 * mw.DAY if row.label == "u04" else 0 * mw.DAY)]
    ]
    retention = {
        **mw.metric("Kept", hours=1),
        "event_name": placeholder("k"),
        "kind": "retention",
        "delay_hours": 24,
        "definition": {"event_name": "purchase"},
    }
    exp = build(
        rows=rows,
        metrics=[mw.IN_A_DAY, retention],
        start_date=now - timedelta(days=4),
    ).experiment
    results = _get(client, f"/api/v1/results/{exp.id}")
    by_name = {m["metric_name"]: m for m in results["metrics"]}
    lead = {v["variant_name"]: v for v in by_name["Purchase in a day"]["variants"]}
    assert {n: (v["sample_size"], v["open_window_users"]) for n, v in lead.items()} == {
        "control": (2, 2),
        "treatment": (2, 1),
    }
    kept = {v["variant_name"]: v["sample_size"] for v in by_name["Kept"]["variants"]}
    assert kept == {"control": 0, "treatment": 1}


def test_a_lookback_keeps_its_place_and_counts_from_the_activation(
    client, db_session, build
):
    """The experiment ended 100 hours after the assignments; the metric counts
    its last 24. u01 converts in them after activating; u03 converts in them,
    but activates later; u05 converts after activating and before them; u07
    never activates."""
    hour = mw.HOUR
    sent = {
        "u01": (aw._seen(hour), mw.Sent(80 * hour)),
        "u03": (mw.Sent(80 * hour), aw._seen(90 * hour)),
        "u05": (aw._seen(hour), mw.Sent(50 * hour)),
        "u07": (mw.Sent(80 * hour),),
        "u02": (aw._seen(hour), mw.Sent(99 * hour)),
    }
    exp = build(
        rows=[
            dataclasses.replace(row, sent=sent[row.label])
            for row in aw.ROWS
            if row.label in sent
        ],
        metrics=[{**mw.metric("Late", hours=None), "lookback_hours": 24}],
        status=ExperimentStatus.COMPLETED,
        end_date=mw.S + 100 * hour,
    ).experiment
    (metric,) = _get(client, f"/api/v1/results/{exp.id}")["metrics"]
    assert _counts(metric) == {
        "control": {"n": 3, "converted": 1},
        "treatment": {"n": 1, "converted": 1},
    }


def test_cuped_s_history_ends_at_the_assignment(client, db_session, build):
    """Everybody activates an hour after the assignment and buys after it.
    One user in two bought before the assignment, which is history; the
    others bought between it and activating, which is neither history nor a
    conversion."""
    hour = mw.HOUR
    exp = build(
        rows=[
            dataclasses.replace(
                row,
                sent=(
                    mw.Sent(-2 * hour if n % 4 < 2 else hour / 2),
                    aw._seen(hour),
                    *((mw.Sent(2 * hour),) if n % 3 else ()),
                ),
                assigned=timedelta(0),
            )
            for n, row in enumerate(aw.ROWS[:20])
        ],
        metrics=[mw.IN_A_DAY],
        variance_reduction_config={"method": "cuped"},
    ).experiment
    (row,) = _get(client, f"/api/v1/results/{exp.id}/cuped")["metrics"]
    assert row["unavailable_reason"] is None, row
    assert row["covariate_coverage_pct"] == 50.0


# ---------------------------------------------------------------------------
# The views that do not apply it
# ---------------------------------------------------------------------------


def test_the_views_that_do_not_apply_it_refuse(client, db_session, admin_user, build):
    """Each answers 422 with the reason and no number; an interaction row
    carries the reason."""
    world = build(balanced=True)
    exp = world.experiment
    segment = Segment(
        name=f"Activation {exp.key}",
        kind=SegmentKind.ID_LIST.value,
        owner_id=admin_user.id,
    )
    db_session.add(segment)
    db_session.flush()
    for user_id in world.user.values():
        db_session.add(SegmentMember(segment_id=segment.id, member_id=user_id))
    db_session.commit()
    base = f"/api/v1/results/{exp.id}"
    try:
        for path, params in (
            (base, {"breakdown": "country"}),
            (f"{base}/segments/{segment.id}", {}),
            (f"{base}/balanced-groups", {}),
            (f"/api/v1/experiments/{exp.id}/segmented-results/country", {}),
        ):
            body = _get(client, path, status=422, **params)
            assert body["unavailable_reason"] == NOT_APPLIED, (path, body)
            assert "activation event" in body["detail"], (path, body)
    finally:
        db_session.query(SegmentMember).filter(
            SegmentMember.segment_id == segment.id
        ).delete()
        db_session.query(Segment).filter(Segment.id == segment.id).delete()
        db_session.commit()

    other = build(users=world.user["u01"].split("-")[1], activation_event_name=None)
    body = _get(client, f"/api/v1/interactions/{exp.id}/{other.experiment.id}")
    reasons = {
        row["experiment_id"]: row["unavailable_reason"]
        for row in body["interaction_results"]
    }
    assert reasons[str(exp.id)] == NOT_APPLIED
    assert reasons[str(other.experiment.id)] != NOT_APPLIED


def test_a_guardrail_reads_every_assigned_user(db_session, build):
    """12 and 11 users, and every one's purchases, whatever they activated:
    8 and 6 of them converted, where the results count 4 of 7 and 3 of 5. A
    mean's guardrail reads the 1,000s spent before activating too."""
    revenue = mw.metric("Revenue in a day", metric_type=MetricType.REVENUE)
    exp = build(metrics=[mw.IN_A_DAY, revenue]).experiment
    limits = SimpleNamespace(max_harm_percent=10.0, min_users=100)
    now = (mw.S + 2 * mw.DAY).replace(tzinfo=timezone.utc)
    seen = {}
    for metric in exp.metric_definitions:
        check, newest = experiment_guardrails.measure(
            db_session, exp, metric, limits, now
        )
        seen[metric.name] = (check.control_users, check.control_mean)
        assert newest is not None
        assert [t.users for t in check.treatments] == [11]
    assert seen == {
        "Purchase in a day": (12, pytest.approx(8 / 12)),
        "Revenue in a day": (12, pytest.approx((1000 + 7 * 10) / 12)),
    }


def test_a_bandit_with_a_stored_event_is_refused(db_session, build):
    """No request can store the pair; a row that has it keeps its weights
    rather than divide activated successes by assigned pulls."""
    exp = build(optimization_type="thompson_sampling").experiment
    with pytest.raises(MetricKindRefused):
        BanditScheduler._primary_metric_events(exp)


# ---------------------------------------------------------------------------
# The sample-ratio check
# ---------------------------------------------------------------------------


def _crowd(db, build, assigned, activated):
    """An experiment with ``(control, treatment)`` users assigned and
    activated, and one purchase per ten activated users."""
    world = build(rows=())
    for name, users, active in zip(("control", "treatment"), assigned, activated):
        variant = world.variant(name)
        db.add_all(
            Assignment(
                experiment_id=world.experiment.id,
                variant_id=variant.id,
                user_id=f"crowd-{world.experiment.key}-{name}-{i}",
                created_at=mw.S,
                updated_at=mw.S,
            )
            for i in range(users)
        )
        for i in range(active):
            for event_name in (aw.ACTIVATION, "purchase")[: 2 if i % 10 == 0 else 1]:
                db.add(
                    Event(
                        event_type=event_name,
                        event_name=event_name,
                        user_id=f"crowd-{world.experiment.key}-{name}-{i}",
                        experiment_id=world.experiment.id,
                        variant_id=variant.id,
                        created_at=mw.S + mw.HOUR,
                        updated_at=mw.S + mw.HOUR,
                    )
                )
    db.commit()
    return world


@pytest.mark.parametrize(
    "assigned, activated, warning, population, observed",
    [
        # The variant moved who activates: the assigned split is even.
        ((1000, 1000), (500, 650), True, "activated", (500, 650)),
        ((1000, 1000), (500, 500), False, "activated", (500, 500)),
        # The randomisation is broken: that is what shows, whichever the
        # activated split is.
        ((1000, 1300), (500, 500), True, "assigned", (1000, 1300)),
        ((1000, 1300), (500, 650), True, "assigned", (1000, 1300)),
        # Nobody has activated yet.
        ((100, 100), (0, 0), False, "assigned", (100, 100)),
    ],
)
def test_either_failing_check_is_inconclusive_everywhere(
    client,
    db_session,
    build,
    assigned,
    activated,
    warning,
    population,
    observed,
):
    world = _crowd(db_session, build, assigned, activated)
    exp = world.experiment
    results = _get(client, f"/api/v1/results/{exp.id}")
    srm = results["srm"]
    shown = [srm["observed"][str(v.id)] for v in (world.control, world.treatment)]
    assert shown == list(observed), f"observed {shown} != {list(observed)}"
    assert (srm["warning"], srm["population"]) == (warning, population)
    summary = results["summary"]
    assert (summary["recommendation"] == "INCONCLUSIVE") is warning
    if warning:
        text = "activated users" if population == "activated" else "assignment split"
        assert text in summary["recommendation_reason"]

    batched = AnalysisService(db_session).get_experiment_results_many([exp.id])
    answered = batched[str(exp.id)]
    assert answered["srm"] == srm
    assert answered["summary"]["recommendation"] == summary["recommendation"]
    direct = compute_srm_for_experiment(
        db_session, exp.id, activation=exp.activation_event_name
    )
    assert direct.to_dict() == srm


def test_nobody_activated_says_so(client, db_session, build):
    exp = _crowd(db_session, build, (100, 100), (0, 0)).experiment
    summary = _get(client, f"/api/v1/results/{exp.id}")["summary"]
    assert summary["total_users"] == 0
    assert summary["recommendation_reason"] == (
        "No assigned user has sent the activation event yet."
    )


@pytest.mark.parametrize("criteria", [False, True])
def test_nobody_assigned_is_not_nobody_activated(client, db_session, build, criteria):
    """With no user assigned, the reason is that, not that none of them has
    sent the activation event."""
    exp = _crowd(db_session, build, (0, 0), (0, 0)).experiment
    if criteria:
        exp.decision_criteria = {
            "target_effect": {"kind": "relative", "value": 0.05},
            "min_runtime_days": 0,
        }
        db_session.commit()
    summary = _get(client, f"/api/v1/results/{exp.id}")["summary"]
    said = [summary["recommendation_reason"]]
    if criteria:
        said = [r["sentence"] for r in summary["decision"]["reasons"]]
        assert "Runtime: no user has been assigned yet, so the runtime has not " in (
            " ".join(said)
        )
    else:
        assert said == ["No users have been assigned yet."]
    assert "activat" not in " ".join(said), said


def test_the_decision_is_made_on_the_activated_users(client, db_session, build):
    """1,000 assigned to each variant and 500 activated: with criteria, the
    decision reads the activated users' interval and says whom it counts."""
    exp = _crowd(db_session, build, (1000, 1000), (500, 500)).experiment
    exp.decision_criteria = {
        "target_effect": {"kind": "relative", "value": 0.05},
        "min_runtime_days": 0,
    }
    exp.sequential_testing_enabled = False
    db_session.commit()
    results = _get(client, f"/api/v1/results/{exp.id}")
    (treatment,) = [v for v in results["metrics"][0]["variants"] if not v["is_control"]]
    assert (treatment["sample_size"], treatment["conversions"]) == (500, 50)
    reasons = {r["code"]: r for r in results["summary"]["decision"]["reasons"]}
    low, high = treatment["relative_improvement_pct_ci"]
    assert reasons["effect"]["interval"] == pytest.approx(
        [low / 100.0, high / 100.0], rel=1e-12
    )
    sentences = " ".join(r["sentence"] for r in reasons.values())
    assert "Enough activated users: every variant has at least" in sentences
    assert "the splits of the assigned and of the activated users match" in sentences


# ---------------------------------------------------------------------------
# One population, and the reference
# ---------------------------------------------------------------------------


def test_the_population_is_read_once_per_answer(client, db_session, build):
    """/results with two metrics, Bayesian and sequential: one read of the
    activation events for the whole answer, so no part of it can count a user
    another part does not. Outside a computation each call reads again."""
    exp = build(metrics=[mw.IN_A_DAY, mw.metric("Ever", hours=None)]).experiment
    engine = db_session.get_bind()
    reads = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if isinstance(parameters, dict) and aw.ACTIVATION in parameters.values():
            reads.append(statement)

    sa_event.listen(engine, "before_cursor_execute", record)
    try:
        _get(client, f"/api/v1/results/{exp.id}")
        # The senders, then their events.
        assert len(reads) == 2, reads
        reads.clear()
        activated_starts(db_session, exp.id, aw.ACTIVATION)
        activated_starts(db_session, exp.id, aw.ACTIVATION)
        assert len(reads) == 4
        reads.clear()
        with one_population():
            activated_starts(db_session, exp.id, aw.ACTIVATION)
            activated_starts(db_session, exp.id, aw.ACTIVATION)
        assert len(reads) == 2
    finally:
        sa_event.remove(engine, "before_cursor_execute", record)


def test_one_block_keeps_each_experiment_s_own_population(db_session, build):
    """Two experiments with the same activation event, read in one block as an
    export reads them: each answers its own users."""
    first = build()
    second = build(rows=aw.ROWS[:2])
    with one_population():
        found = [
            set(activated_starts(db_session, world.experiment.id, aw.ACTIVATION))
            for world in (first, second)
        ]
    assert [len(users) for users in found] == [12, 2]
    assert not found[0] & found[1]


@pytest.mark.parametrize("seed", range(6))
def test_random_histories_equal_the_reference(db_session, build, seed):
    """40 random users each (240 in all): users, converting users and values
    per arm of five metrics, with and without the activation event."""
    histories = aw.random_histories(random.Random(seed), 40, ("purchase", "signup"))
    settings = [
        ("Ever", "purchase", None, 0),
        ("Day", "purchase", 24, 0),
        ("Hour", "purchase", 1, 0),
        ("Signup", "signup", 24, 0),
        ("Late", "purchase", 24, 2),
    ]
    metrics = []
    for name, event, window, delay in settings:
        for metric_type in (MetricType.CONVERSION, MetricType.REVENUE):
            fields = mw.metric(
                f"{name} {metric_type.value}",
                hours=window,
                metric_type=metric_type,
                event_name=event,
            )
            if delay:
                fields.update(
                    event_name=placeholder(f"{name}{metric_type.value}"),
                    delay_hours=delay,
                    definition={"event_name": event},
                )
            metrics.append(fields)
    for activation in (aw.ACTIVATION, None):
        exp = build(
            rows=aw.as_rows(histories),
            metrics=metrics,
            activation_event_name=activation,
        ).experiment
        results = AnalysisService(db_session).get_experiment_results(exp.id)
        by_name = {m["metric_name"]: m for m in results["metrics"]}
        for name, event, window, delay in settings:
            want = aw.reference(histories, event, activation, window, delay)
            if activation is None and window is None and not delay:
                # With nothing set an event counts whenever it was sent.
                want = {
                    arm: (n, *_ever(histories, event, arm))
                    for arm, (n, _, _) in want.items()
                }
            shares = by_name[f"{name} conversion"]["variants"]
            values = by_name[f"{name} revenue"]["variants"]
            for share, value in zip(shares, values):
                users, did, total = want[share["variant_name"]]
                got = (share["sample_size"], share["conversions"])
                assert got == (users, did), (seed, activation, name)
                assert value["sample_size"] == users
                assert value["mean"] * users == pytest.approx(total), (seed, name)


def _ever(histories, event, arm):
    sent = [
        [v for name, tag, _, v in h.sent if name == event and tag == arm]
        for h in histories
        if h.arm == arm
    ]
    return sum(1 for values in sent if values), sum(map(sum, sent))


def test_an_event_sent_under_a_linked_id_activates_the_user(
    client, db_session, make_experiment, monkeypatch
):
    """A visitor is assigned under an anonymous id, signs in and activates
    under the known id: they are one activated user."""
    world = aliases.World(db_session, make_experiment)
    try:
        with aliases.no_active_holdout(db_session):
            exp = world.experiment("Activation", activation_event_name=aw.ACTIVATION)
            anonymous, known = world.split_pair(exp)
            stays = world.id("stays")
            aliases.assign(client, exp, anonymous)
            aliases.assign(client, exp, stays)
            world.link(anonymous, known)
            aliases.track(client, exp, known, aw.ACTIVATION)
            aliases.track(client, exp, known, "purchase")
            aliases.track(client, exp, stays, "purchase")
        db_session.expire_all()
        starts = activated_starts(db_session, exp.id, aw.ACTIVATION)
        assert set(starts) == {anonymous}
        results = _get(client, f"/api/v1/results/{exp.id}")
        assert results["activation"]["assigned_users"] == 2
        assert results["activation"]["activated_users"] == 1
        assert results["summary"]["total_conversions"] == 1
    finally:
        world.close()
