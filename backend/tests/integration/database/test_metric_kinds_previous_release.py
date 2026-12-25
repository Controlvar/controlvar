"""The release before #2599's metrics meets their rows (#2599).

This tree writes, through its own API in a copy (``tree_profiles``), an
experiment with a conversion metric with a delay (primary), a retention
metric and a plain conversion metric, starts it, assigns users and tracks
their purchases and visits. Then the release before (this tree without the
metric kinds, ``metric_kinds_tree.without_the_metric_kinds``) reads them on
the same schema:

* the experiment, the list and ``/results`` answer 200;
* the delayed and the retention metric are zero in every arm, because their
  stored ``event_name`` is the reserved placeholder that no tracked event can
  carry, while the plain metric counts the same purchases as this release;
* the recommendation is never to ship or to keep the control.

Then the release before saves the draft clone of it as its dashboard would
(``PUT`` with the metrics as it answered them) and clones it again, and this
release reads both: each of those metrics answers ``metric_definition_lost``,
and starting either answers 422.

A placeholder stored as the real event name instead is what this guards
against: the release before would then count the delayed metric's purchases
without its delay.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.app.services import metric_definition as md
from backend.tests.integration.database import tree_profiles
from backend.tests.integration.database.test_flag_environments_migration import (
    _insert_key,
    _token,
    _user,
)
from backend.tests.integration.database.test_flag_split_migration import _answers
from backend.tests.integration.database.test_metric_kinds_migration import (
    BEFORE_THIS,
    BOOTSTRAPPED,
    CORE,
    _at_head,
    _older,
    scratch_schema,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

USERS = 12


def _body(suffix: str) -> dict:
    return {
        "name": f"Kinds {suffix}",
        "key": f"kinds-{suffix}",
        "experiment_type": "a_b",
        "variants": [
            {"name": "control", "is_control": True, "traffic_allocation": 50},
            {"name": "treatment", "is_control": False, "traffic_allocation": 50},
        ],
        "metrics": [
            {
                "name": "Delayed",
                "event_name": f"purchase_{suffix}",
                "metric_type": "conversion",
                "is_primary": True,
                "delay_hours": 1,
            },
            {
                "name": "Retained",
                "event_name": f"visit_{suffix}",
                "metric_type": "retention",
                "delay_hours": 1,
                "conversion_window_hours": 1,
            },
            {
                "name": "Plain",
                "event_name": f"purchase_{suffix}",
                "metric_type": "conversion",
            },
        ],
    }


def _by_name(metrics, field="name") -> dict:
    return {m[field]: m for m in metrics}


@pytest.mark.regression
def test_the_previous_release_shows_these_metrics_as_zero_and_loses_what_it_saves(
    test_db,
    scratch_schema,
    tmp_path,
):
    _at_head(test_db, CORE, BOOTSTRAPPED, scratch_schema, tmp_path)
    rehearse(test_db, scratch_schema, tmp_path, _older(CORE, tmp_path, BEFORE_THIS))


def rehearse(test_db, scratch_schema, tmp_path, older) -> None:
    """The rehearsal on a schema at this release's head, *older* standing for
    the release before (a tree ``_answers`` can run)."""
    this = tree_profiles.core_tree(tmp_path / "this-release")
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    suffix = uuid.uuid4().hex[:8]
    body = _body(suffix)

    ((status, created, _),) = _answers(
        this,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, body]],
    )
    assert status in (200, 201), created
    experiment = f"/api/v1/experiments/{created['id']}"
    tracked = [["POST", f"{experiment}/start", headers, None]]
    for n in range(USERS):
        user_id = f"m16-{suffix}-{n}"
        tracked.append(
            [
                "POST",
                "/api/v1/tracking/assign",
                {"X-API-Key": api_key},
                {"experiment_key": body["key"], "user_id": user_id},
            ]
        )
        tracked.append(
            [
                "POST",
                "/api/v1/tracking/track",
                {"X-API-Key": api_key},
                {
                    "experiment_key": body["key"],
                    "user_id": user_id,
                    "event_type": f"purchase_{suffix}",
                },
            ]
        )
    answered = _answers(this, scratch_schema, tmp_path, tracked)
    assert [a[0] for a in answered] == [200] + [200, 200] * USERS, answered[:3]

    read = _answers(
        older,
        scratch_schema,
        tmp_path,
        [
            ["GET", experiment, headers, None],
            ["GET", "/api/v1/experiments/", headers, None],
            ["GET", f"/api/v1/results/{created['id']}?use_cache=false", headers, None],
        ],
    )
    assert [a[0] for a in read] == [200, 200, 200], read
    results = read[2][1]
    conversions = {
        m["metric_name"]: sum(v["conversions"] for v in m["variants"])
        for m in results["metrics"]
    }
    print(f"[previous release] conversions {conversions}")
    assert conversions["Delayed"] == 0 and conversions["Retained"] == 0, conversions
    assert conversions["Plain"] > 0, conversions
    assert results["summary"]["recommendation"] not in ("SHIP", "KEEP_CONTROL")

    # The release before clones it and saves the clone as its dashboard does:
    # the metrics as it answered them, each with its stored event name (the
    # placeholder, for the two), and the stored label as its type.
    ((cloned_status, clone, _),) = _answers(
        older,
        scratch_schema,
        tmp_path,
        [["POST", f"{experiment}/clone", headers, None]],
    )
    assert cloned_status in (200, 201), clone
    with test_db.connect() as conn:
        stored = conn.execute(
            text(
                f"SELECT name, event_name, lower(CAST(metric_type AS text)), is_primary "
                f'FROM "{scratch_schema}".metrics WHERE experiment_id = :id'
            ),
            {"id": clone["id"]},
        ).all()
    as_answered = [
        {"name": n, "event_name": e, "metric_type": t, "is_primary": p}
        for n, e, t, p in stored
    ]
    assert sum(md.is_placeholder(m["event_name"]) for m in as_answered) == 2
    ((saved, saved_body, _),) = _answers(
        older,
        scratch_schema,
        tmp_path,
        [
            [
                "PUT",
                f"/api/v1/experiments/{clone['id']}",
                headers,
                {"metrics": as_answered},
            ]
        ],
    )
    assert saved == 200, saved_body
    ((again_status, again, _),) = _answers(
        older,
        scratch_schema,
        tmp_path,
        [["POST", f"{experiment}/clone", headers, None]],
    )
    assert again_status in (200, 201), again

    # Rolled forward: this release reads what the release before wrote.
    for copy in (clone, again):
        url = f"/api/v1/experiments/{copy['id']}"
        ((read_status, answer, _), (start_status, start, _)) = _answers(
            this,
            scratch_schema,
            tmp_path,
            [["GET", url, headers, None], ["POST", f"{url}/start", headers, None]],
        )
        assert read_status == 200, answer
        metrics = _by_name(answer["metrics"])
        for name in ("Delayed", "Retained"):
            assert metrics[name]["unavailable_reason"] == "metric_definition_lost", (
                copy["id"],
                metrics[name],
            )
            assert metrics[name]["event_name"] == ""
        assert metrics["Plain"]["unavailable_reason"] is None
        assert metrics["Plain"]["event_name"] == f"purchase_{suffix}"
        assert start_status == 422, start
        assert start["unavailable_reason"] == "metric_definition_lost"
