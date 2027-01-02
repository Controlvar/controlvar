"""The release before #2599's metrics meets their rows (#2599).

For metrics set up in 0.54.0, an older release shows them as zero, never an
error, and its ``recommendation`` never says to ship or keep from them. If
Bayesian analysis is on, that release's Bayesian ``decision`` can still read
``STOP_WINNER`` from those zeros when the arms differ in size (with the
default prior, when an arm has under 3% of the users), as it can for any
experiment before its first conversion. This file holds the release before
to the first sentence, in two rehearsals with a 50/50 split; the second
sentence's safe side is ``test_bayesian_zero_counts.py``'s.

This tree writes, through its own API in a copy (``tree_profiles``), an
experiment with a conversion metric with a delay (primary), a retention
metric, a plain conversion metric, a ratio (#2599's P2b: purchases per
visit) and a funnel (P3: a visit, then a purchase), starts it, assigns users
and tracks each one's visit and purchase. Then the release before (this tree
without the metric kinds, ``metric_kinds_tree.without_the_metric_kinds``,
whose placeholder test answers False as the release before had none) reads
them on the same schema:

* the experiment, the list and ``/results`` answer 200;
* the delayed metric, the retention metric, the ratio and the funnel are
  counted, not refused or lost, and are zero in each arm (the ratio read as a
  count, its stored label: a mean of 0 per user; the funnel as a conversion:
  0 of the arm's users), because their stored ``event_name`` is
  the reserved placeholder that no tracked event can carry, while the plain
  metric counts every purchase;
* the recommendation is never ``SHIP_VARIANT`` or ``KEEP_CONTROL``.

Then the release before saves the draft clone of it as its dashboard would
(``PUT`` with the metrics as it answered them) and clones it again, and this
release reads both: each of those metrics answers ``metric_definition_lost``,
and starting either answers 422.

A placeholder stored as the real event name instead is what this guards
against: the release before would then count the delayed metric's purchases
without its delay.

The second rehearsal sets up, through this tree's API, experiments whose lead
metric has a delay, with decision criteria (a relative target, or none) and
Bayesian analysis, on a fixed horizon and with sequential testing, left active
or completed, each with a 50/50 split and the default Bayesian prior. The
release before reads each lead with variants and zero in every arm, and
never answers ``SHIP_VARIANT`` or ``KEEP_CONTROL`` (in the recommendation or
the decision) or, at that split and prior, a Bayesian ``STOP_*``. An
absolute target and a ROPE, which zero against zero meets, are refused by
this tree; were
either taken, the release before would read ``KEEP_CONTROL`` or
``STOP_EQUIVALENT`` for it, and this fails.

A ratio lead (#2599's P2b) is set up the same way with an absolute target
(on each path, active and completed) and with a ROPE (active and completed),
which this tree takes for a ratio. The release before reads it by its
stored label, as a count of the placeholder: with variants, a mean of 0 for
every user, and never ``SHIP_VARIANT``, ``KEEP_CONTROL`` or a Bayesian
``STOP_*`` from it (no spread, so no interval, sequence or posterior). A
stand-in that answered the ratio as lost, with no arm, fails here.

A funnel lead (#2599's P3) is read by its stored label, a conversion, so it is
set up as the delayed one is: with a relative target on each path, active and
completed, and with the absolute target and the ROPE this tree refuses for it.

An activation event (#2599) is not read by the release before: its
results count every assigned user, and a clone it makes has no activation
event. The last test holds both, and that a draft it saves keeps the event.

Since #2719 the stand-in, derived from this tree, no longer models v0.53.0's
Bayesian engine: this tree's continues while a variant has fewer than 10 users
who converted or did not. So the second rehearsal asserts that every
experiment it sets up is 50/50 with the default prior, where the two engines
agree on a lead read as zero, and its message names the real tag: any later
uneven-split case must be rehearsed against v0.53.0 itself.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.app.api.v1.endpoints import experiments as route
from backend.app.services import metric_definition as md
from backend.app.services.decision import KEEP_CONTROL, SHIP_VARIANT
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
            # #2599's P2b: purchases per visit, stored as a count with its
            # kind, its two sides in its definition, behind the placeholder.
            {
                "name": "Ratio",
                "event_name": f"purchase_{suffix}",
                "metric_type": "ratio",
                "definition": {
                    "numerator": {"event_name": f"purchase_{suffix}", "value": "count"},
                    "denominator": {"event_name": f"visit_{suffix}", "value": "count"},
                },
            },
            # #2599's P3: a visit, then a purchase, stored as a conversion
            # with its kind, its steps in its definition, behind the
            # placeholder.
            {
                "name": "Funnel",
                "event_name": f"visit_{suffix}",
                "metric_type": "funnel",
                "definition": {"steps": [f"visit_{suffix}", f"purchase_{suffix}"]},
            },
        ],
    }


#: The metrics the release before cannot read, stored behind the placeholder.
NEW = ("Delayed", "Retained", "Ratio", "Funnel")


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
        # A visit, then a purchase: the funnel's steps, so a funnel stored
        # with its first step's name in place of the placeholder is counted.
        for event in ("visit", "purchase"):
            tracked.append(
                [
                    "POST",
                    "/api/v1/tracking/track",
                    {"X-API-Key": api_key},
                    {
                        "experiment_key": body["key"],
                        "user_id": user_id,
                        "event_type": f"{event}_{suffix}",
                    },
                ]
            )
    answered = _answers(this, scratch_schema, tmp_path, tracked)
    assert [a[0] for a in answered] == [200] + [200] * 3 * USERS, answered[:3]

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
    # Each arm of each metric, as the release before answers it: the four
    # metrics with a new setting are counted (not refused, not lost) and are
    # zero in every arm; the plain one counts every purchase.
    conversions = {
        m["metric_name"]: {v["variant_name"]: v["conversions"] for v in m["variants"]}
        for m in results["metrics"]
    }
    print(f"[previous release] conversions {conversions}")
    for name in NEW:
        entry = _by_name(results["metrics"], "metric_name")[name]
        assert entry.get("unavailable_reason") is None, entry
        assert conversions[name] == {"control": 0, "treatment": 0}, conversions
    # The ratio reads as a count of its placeholder (its stored label): a mean
    # of 0 per user in each arm.
    ratio = _by_name(results["metrics"], "metric_name")["Ratio"]
    assert ratio["analysis"] == "mean", ratio
    means = {v["variant_name"]: v["mean"] for v in ratio["variants"]}
    assert means == {"control": 0.0, "treatment": 0.0}, means
    # The funnel as a conversion of it, with every assigned user counted.
    funnel = _by_name(results["metrics"], "metric_name")["Funnel"]
    assert funnel["analysis"] == "proportion", funnel
    assert sum(v["sample_size"] for v in funnel["variants"]) == USERS, funnel
    assert sorted(conversions["Plain"]) == ["control", "treatment"], conversions
    assert sum(conversions["Plain"].values()) == USERS, conversions
    assert results["summary"]["recommendation"] not in (SHIP_VARIANT, KEEP_CONTROL)

    # The release before clones it and saves the clone as its dashboard does:
    # the metrics as it answered them, each with its stored event name (the
    # placeholder, for the four), and the stored label as its type.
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
    assert sum(md.is_placeholder(m["event_name"]) for m in as_answered) == len(NEW)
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
        for name in NEW:
            assert metrics[name]["unavailable_reason"] == "metric_definition_lost", (
                copy["id"],
                metrics[name],
            )
            assert metrics[name]["event_name"] == ""
        assert metrics["Plain"]["unavailable_reason"] is None
        assert metrics["Plain"]["event_name"] == f"purchase_{suffix}"
        assert start_status == 422, start
        assert start["unavailable_reason"] == "metric_definition_lost"


@pytest.mark.regression
def test_the_previous_release_counts_every_assigned_user(
    test_db, scratch_schema, tmp_path
):
    """The activation event (#2599): of 12 assigned users, who all purchase, 5 send the
    activation event first. This release counts those 5; the release before
    reads the same rows and counts all 12. A draft it saves keeps the event,
    even beside a metric that counts it and on a bandit; a clone it makes has
    none."""
    _at_head(test_db, CORE, BOOTSTRAPPED, scratch_schema, tmp_path)
    older = _older(CORE, tmp_path, BEFORE_THIS)
    this = tree_profiles.core_tree(tmp_path / "this-release")
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    suffix = uuid.uuid4().hex[:8]
    body = {**_body(suffix), "activation_event_name": f"seen_{suffix}"}
    body["metrics"] = [
        {
            "name": "Plain",
            "event_name": f"purchase_{suffix}",
            "metric_type": "conversion",
            "is_primary": True,
        }
    ]
    ((status, created, _),) = _answers(
        this,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, body]],
    )
    assert status in (200, 201), created
    url = f"/api/v1/experiments/{created['id']}"

    # The release before saves the draft (a description) and clones it.
    saved, cloned = _answers(
        older,
        scratch_schema,
        tmp_path,
        [
            ["PUT", url, headers, {"description": "saved by the release before"}],
            ["POST", f"{url}/clone", headers, None],
        ],
    )
    assert (saved[0], cloned[0]) in ((200, 200), (200, 201)), (saved, cloned)

    # It saves a pair this release refuses: the metric counts the activation
    # event, on a bandit.
    seen = {**body["metrics"][0], "event_name": f"seen_{suffix}"}
    pair = {"metrics": [seen], "optimization_type": "thompson_sampling"}
    other = {**body, "name": f"Pair {suffix}", "key": f"pair-{suffix}"}
    ((status, paired, _),) = _answers(
        this,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, other]],
    )
    assert status in (200, 201), paired
    paired_url = f"/api/v1/experiments/{paired['id']}"
    for tree, expected in ((this, 422), (older, 200)):
        for part in pair.items():
            ((status, answer, _),) = _answers(
                tree,
                scratch_schema,
                tmp_path,
                [["PUT", paired_url, headers, dict([part])]],
            )
            assert status == expected, (part, answer)
    ((status, stored, _),) = _answers(
        this, scratch_schema, tmp_path, [["GET", paired_url, headers, None]]
    )
    assert (status, stored["activation_event_name"]) == (200, seen["event_name"])
    assert stored["optimization_type"] == pair["optimization_type"]
    assert [m["event_name"] for m in stored["metrics"]] == [seen["event_name"]]

    calls = [["POST", f"{url}/start", headers, None]]
    for n in range(USERS):
        who = {"experiment_key": body["key"], "user_id": f"m16-{suffix}-{n}"}
        key = {"X-API-Key": api_key}
        calls.append(["POST", "/api/v1/tracking/assign", key, who])
        for event in (*(("seen",) if n < 5 else ()), "purchase"):
            sent = {**who, "event_type": f"{event}_{suffix}"}
            calls.append(["POST", "/api/v1/tracking/track", key, sent])
    answered = _answers(this, scratch_schema, tmp_path, calls)
    assert {a[0] for a in answered} == {200}, answered[:3]

    results = ["GET", f"/api/v1/results/{created['id']}?use_cache=false", headers, None]
    counted = {}
    for name, tree in (("this", this), ("before", older)):
        ((status, answer, _),) = _answers(tree, scratch_schema, tmp_path, [results])
        assert status == 200, answer
        (metric,) = answer["metrics"]
        counted[name] = (
            sum(v["sample_size"] for v in metric["variants"]),
            sum(v["conversions"] for v in metric["variants"]),
        )
    print(f"[previous release] users and converting users {counted}")
    assert counted == {"this": (5, 5), "before": (USERS, USERS)}

    kept, copied = _answers(
        this,
        scratch_schema,
        tmp_path,
        [
            ["GET", url, headers, None],
            ["GET", f"/api/v1/experiments/{cloned[1]['id']}", headers, None],
        ],
    )
    assert kept[1]["activation_event_name"] == f"seen_{suffix}"
    assert copied[1]["activation_event_name"] is None


#: The criteria a lead with a delay may carry: a relative target, or none.
#: A minimum runtime of 0 days, so nothing waits for the runtime.
TARGETS = {
    "relative": {"kind": "relative", "value": 0.05},
    "no target": None,
}
#: Each decision path: a fixed horizon, or sequential testing.
PATHS = {
    "fixed": {"sequential_testing_enabled": False},
    "sequential": {
        "sequential_testing_enabled": True,
        "sequential_testing_config": {"method": "msprt"},
    },
}
#: Users of each experiment of the second rehearsal: enough that each arm,
#: however the assignment splits them, holds about 20, where zero against
#: zero's interval is far inside the absolute target and the ROPE below. (At
#: 6 an arm an uneven split widens it past them, and a refusal taken out
#: could pass unseen.)
CRITERIA_USERS = 40
#: What this tree refuses, as (fields, the 422's field, its sentence): an
#: absolute target above zero against zero's interval, and a ROPE that holds
#: it.
REFUSED = {
    "absolute target": (
        {
            "decision_criteria": {
                "target_effect": {"kind": "absolute", "value": 0.5},
                "min_runtime_days": 0,
            }
        },
        "decision_criteria",
        route.ABSOLUTE_TARGET_ON_NEW_SETTING,
    ),
    "rope": (
        {"bayesian_config": {"rope": [-0.5, 0.5]}},
        "bayesian_config",
        route.ROPE_ON_NEW_SETTING,
    ),
}
#: What the release before must never answer for such a lead.
DECIDED = (SHIP_VARIANT, KEEP_CONTROL)
#: #2599's P2b: a ratio lead (purchases per visit), which this tree lets
#: carry an absolute target and a ROPE (a ratio's kind is no new setting for
#: those refusals), on each path, left active or completed.
RATIO_CASES = {
    **{
        f"ratio absolute {path} {state}": (
            {
                "decision_criteria": {
                    "target_effect": {"kind": "absolute", "value": 0.5},
                    "min_runtime_days": 0,
                },
                **path_fields,
            },
            state,
        )
        for path, path_fields in PATHS.items()
        for state in ("active", "completed")
    },
    **{
        f"ratio rope {state}": ({"bayesian_config": {"rope": [-0.5, 0.5]}}, state)
        for state in ("active", "completed")
    },
}
#: #2599's P3: a funnel lead (a visit, then a purchase) with a relative
#: target on each path, left active or completed; and with each of ``REFUSED``.
FUNNEL_CASES = {
    f"funnel relative {path} {state}": (
        {
            "decision_criteria": {
                "target_effect": TARGETS["relative"],
                "min_runtime_days": 0,
            },
            **path_fields,
        },
        state,
    )
    for path, path_fields in PATHS.items()
    for state in ("active", "completed")
}
FUNNEL_REFUSED = {f"funnel {name}": case for name, case in REFUSED.items()}


def _lead_name(name: str) -> str:
    """The lead metric's name in the case *name*."""
    return {"ratio": "Ratio", "funnel": "Funnel"}.get(name.split()[0], "Delayed")


def _criteria_body(suffix: str, name: str, fields: dict) -> dict:
    """An experiment whose lead metric has a delay, with Bayesian analysis
    on and *fields* (its criteria, its path, a ROPE)."""
    key = f"cri-{suffix}-{name.replace(' ', '-')}"
    return {
        "name": f"Criteria {suffix} {name}",
        "key": key,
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
                "name": "Plain",
                "event_name": f"purchase_{suffix}",
                "metric_type": "conversion",
            },
        ],
        "bayesian_enabled": True,
        **fields,
    }


def _ratio_criteria_body(suffix: str, name: str, fields: dict) -> dict:
    """As ``_criteria_body``, with a ratio lead in place of the delayed one
    (#2599's P2b): purchases per visit."""
    body = _criteria_body(suffix, name, fields)
    body["metrics"][0] = {
        "name": "Ratio",
        "event_name": f"purchase_{suffix}",
        "metric_type": "ratio",
        "is_primary": True,
        "definition": {
            "numerator": {"event_name": f"purchase_{suffix}", "value": "count"},
            "denominator": {"event_name": f"visit_{suffix}", "value": "count"},
        },
    }
    return body


#: The release the stand-in plays, for the message below.
PREVIOUS_RELEASE_TAG = "v0.53.0"


def _only_what_this_stand_in_models(body: dict) -> None:
    """The release before is this tree without the metric kinds, so its
    Bayesian engine is this tree's. Since #2719 that engine continues while a
    variant has fewer than 10 users who converted or did not, and v0.53.0's
    does not: a lead read as zero gives the same Bayesian decision in both
    only at a 50/50 split with the default prior, where neither stops. So
    every experiment of this rehearsal is 50/50 with the default prior; an
    uneven split or another prior is rehearsed against the real tag."""
    shares = sorted(v["traffic_allocation"] for v in body["variants"])
    config = body.get("bayesian_config") or {}
    assert shares == [50, 50] and not {"alpha", "beta"} & set(config), (
        f"{body['name']}: this stand-in for {PREVIOUS_RELEASE_TAG} runs this "
        "tree's Bayesian engine, which since #2719 no longer decides as "
        f"{PREVIOUS_RELEASE_TAG}'s does at an uneven split or under another "
        f"prior; rehearse such a case against the real {PREVIOUS_RELEASE_TAG} "
        f"tag (shares {shares}, bayesian_config {config})"
    )


def _funnel_criteria_body(suffix: str, name: str, fields: dict) -> dict:
    """As ``_criteria_body``, with a funnel lead in place of the delayed one
    (#2599's P3): a visit, then a purchase."""
    body = _criteria_body(suffix, name, fields)
    body["metrics"][0] = {
        "name": "Funnel",
        "event_name": f"visit_{suffix}",
        "metric_type": "funnel",
        "is_primary": True,
        "definition": {"steps": [f"visit_{suffix}", f"purchase_{suffix}"]},
    }
    return body


#: The body of a case, by its lead's name.
BODIES = {
    "Delayed": _criteria_body,
    "Ratio": _ratio_criteria_body,
    "Funnel": _funnel_criteria_body,
}


@pytest.mark.regression
def test_the_previous_release_decides_nothing_from_a_lead_it_reads_as_zero(
    test_db,
    scratch_schema,
    tmp_path,
):
    _at_head(test_db, CORE, BOOTSTRAPPED, scratch_schema, tmp_path)
    older = _older(CORE, tmp_path, BEFORE_THIS)
    this = tree_profiles.core_tree(tmp_path / "this-release")
    user = _user(test_db, scratch_schema)
    headers = {"Authorization": f"Bearer {_token(user)}"}
    _, api_key = _insert_key(test_db, scratch_schema, user.id, "production")
    suffix = uuid.uuid4().hex[:8]

    cases = {}
    for target, criteria in TARGETS.items():
        for path, path_fields in PATHS.items():
            for state in ("active", "completed"):
                fields = {
                    "decision_criteria": {
                        "target_effect": criteria,
                        "min_runtime_days": 0,
                    },
                    **path_fields,
                }
                cases[f"{target} {path} {state}"] = (fields, state)
    refusals = {**REFUSED, **FUNNEL_REFUSED}
    for name, (fields, _, _) in refusals.items():
        cases[name] = (fields, "active")
    cases.update(RATIO_CASES)
    cases.update(FUNNEL_CASES)
    names = list(cases)
    bodies = {n: BODIES[_lead_name(n)](suffix, n, cases[n][0]) for n in names}
    for name in names:
        _only_what_this_stand_in_models(bodies[name])
    created = _answers(
        this,
        scratch_schema,
        tmp_path,
        [["POST", "/api/v1/experiments/", headers, bodies[n]] for n in names],
    )
    built = {}
    for name, (status, body, _) in zip(names, created):
        if name in refusals and status == 422:
            _, field, message = refusals[name]
            assert body["detail"] == [
                {"loc": ["body", field], "msg": message, "type": "value_error"}
            ], body
            continue
        # A refusal taken out lets the experiment be built: it then runs
        # with the rest, and the release before decides from it.
        assert status in (200, 201), (name, body)
        built[name] = body
    assert set(built) >= {n for n in names if n not in refusals}, sorted(built)

    started, tracked, completed = [], [], []
    for name, body in built.items():
        url = f"/api/v1/experiments/{body['id']}"
        key = _criteria_body(suffix, name, {})["key"]
        started.append(["POST", f"{url}/start", headers, None])
        for n in range(CRITERIA_USERS):
            user_id = f"cri-{suffix}-{name}-{n}"
            tracked.append(
                [
                    "POST",
                    "/api/v1/tracking/assign",
                    {"X-API-Key": api_key},
                    {"experiment_key": key, "user_id": user_id},
                ]
            )
            if _lead_name(name) == "Funnel":
                # The funnel's first step, before its last: this tree reads
                # every user as doing both.
                tracked.append(
                    [
                        "POST",
                        "/api/v1/tracking/track",
                        {"X-API-Key": api_key},
                        {
                            "experiment_key": key,
                            "user_id": user_id,
                            "event_type": f"visit_{suffix}",
                        },
                    ]
                )
            tracked.append(
                [
                    "POST",
                    "/api/v1/tracking/track",
                    {"X-API-Key": api_key},
                    {
                        "experiment_key": key,
                        "user_id": user_id,
                        "event_type": f"purchase_{suffix}",
                    },
                ]
            )
            if name in RATIO_CASES:
                # The ratio's denominator: this tree reads 1 purchase per visit.
                tracked.append(
                    [
                        "POST",
                        "/api/v1/tracking/track",
                        {"X-API-Key": api_key},
                        {
                            "experiment_key": key,
                            "user_id": user_id,
                            "event_type": f"visit_{suffix}",
                        },
                    ]
                )
        if cases[name][1] == "completed":
            completed.append(["POST", f"{url}/complete", headers, None])
    answered = _answers(this, scratch_schema, tmp_path, started + tracked + completed)
    assert all(a[0] == 200 for a in answered), [a for a in answered if a[0] != 200][:3]

    reads = []
    for body in built.values():
        results = f"/api/v1/results/{body['id']}"
        reads.append(["GET", f"{results}?use_cache=false", headers, None])
        reads.append(["GET", f"{results}/bayesian", headers, None])
    read = _answers(older, scratch_schema, tmp_path, reads)
    assert all(a[0] == 200 for a in read), [a for a in read if a[0] != 200][:3]
    seen = {}
    for index, name in enumerate(built):
        results, bayesian = read[2 * index][1], read[2 * index + 1][1]
        lead = _by_name(results["metrics"], "metric_name")[_lead_name(name)]
        arms = {v["variant_name"]: v["conversions"] for v in lead["variants"]}
        summary = results["summary"]
        decision = (summary.get("decision") or {}).get("verdict")
        seen[name] = (summary["recommendation"], decision, bayesian.get("decision"))
        assert lead.get("unavailable_reason") is None, (name, lead)
        assert arms == {"control": 0, "treatment": 0}, (name, arms)
        if name in RATIO_CASES:
            # Read as a count of its placeholder: a mean of 0 per user.
            means = {v["variant_name"]: v["mean"] for v in lead["variants"]}
            assert lead["analysis"] == "mean", (name, lead)
            assert means == {"control": 0.0, "treatment": 0.0}, (name, means)
    print(f"[previous release] decisions {seen}")
    for name, (recommendation, decision, bayesian) in seen.items():
        assert recommendation not in DECIDED and decision not in DECIDED, (name, seen)
        assert not str(bayesian or "").startswith("STOP_"), (name, seen)
