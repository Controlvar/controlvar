"""A rollout schedule's ``guardrails`` through the API (#2218, beta).

Through the real routes on PostgreSQL:

* create stores them and every answer carries them, each with exactly its
  keys and the defaults (``conversion``, ``alert``, 1000 users, not checked
  yet); a schedule with none answers ``[]``; a page of one schedule and a page
  of three are answered in the same number of statements (a query per
  schedule: more);
* a PUT that sends them replaces them, new rows each not checked yet, and one
  that leaves them out keeps them; only a draft or paused schedule takes
  them, judged on its status under the lock (read before the lock: a schedule
  activated meanwhile has them replaced); ``null`` is refused; a GET's body
  sent back keeps them;
* each refusal answers 422 with its one sentence and never repeats a long
  value: ``pause``, a revenue metric, an eleventh guardrail, a repeated name,
  ``<`` in a name, an unknown key, a boolean ``min_users``, NaN;
* a metric-based stage needs a guardrail on its schedule and cannot be its
  first stage: refused on create, on a PUT that empties the guardrails, on a
  stage added or changed, and on activate (stored by SQL);
* completing a manual stage leaves a metric-based next stage pending, and the
  flag where it was (the old advance started it: ``in_progress``); advancing
  a stage that is not manual says how to;
* ADMIN and DEVELOPER set them; ANALYST and VIEWER answer 403.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any, Dict, List

import pytest
from sqlalchemy import event, text

from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.user import User, UserRole
from backend.tests.integration.api.rollout_rules import (
    SCHEDULES,
    client,
    create,
    developer,
    flag_percentage,
    fresh,
    local_auth,
    new_flag,
    ok,
    rollout_invariants,
    send,
    session_factory,
    stage,
    stage_rows,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.usefixtures("local_auth", "rollout_invariants"),
]

RESPONSE_KEYS = {
    "id",
    "name",
    "event_name",
    "metric_type",
    "lower_is_better",
    "max_harm_percent",
    "action",
    "min_users",
    "state",
    "reason",
    "checked_at",
    "measured_stage_id",
    "reading",
    "acted_at",
    "action_result",
}
NEEDS_GUARDRAIL = "A metric-based stage needs a guardrail on its schedule."
FIRST_STAGE = "A schedule's first stage cannot be metric-based."
NEEDS_PAUSE = "Pause the schedule to change its guardrails."


def _guardrail(name: str = "Checkout", **extra) -> Dict[str, Any]:
    body = {"name": name, "event_name": "purchase", "max_harm_percent": 2}
    body.update(extra)
    return body


def _rows(fresh, schedule_id) -> List[tuple]:
    return fresh(
        lambda session: [
            tuple(row)
            for row in session.execute(
                text(
                    "SELECT id, name, state, reason, action FROM guardrails "
                    "WHERE rollout_schedule_id = :s ORDER BY name"
                ),
                {"s": str(schedule_id)},
            )
        ]
    )


def _user(fresh, role: UserRole) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"guard2218w_{suffix}",
        email=f"guard2218w_{suffix}@rules.test",
        full_name="Rollout guardrails",
        hashed_password="unused: this user signs in by token only",
        is_active=True,
        is_superuser=False,
        role=role,
    )

    def work(session):
        session.add(user)
        return user

    return fresh(work)


def _set_status(fresh, schedule_id, status: str) -> None:
    fresh(
        lambda session: session.execute(
            text("UPDATE rollout_schedules SET status = :s WHERE id = :id"),
            {"s": status, "id": str(schedule_id)},
        )
    )


# --- stored and answered ------------------------------------------------------------


def test_create_stores_the_guardrails_and_every_answer_carries_them(
    client, developer, new_flag, fresh
):
    created = create(
        client,
        developer,
        new_flag(),
        [stage(1, 10), stage(2, 50, "metric_based")],
        guardrails=[_guardrail(), _guardrail("Errors", lower_is_better=True)],
    )
    (checkout,) = [g for g in created["guardrails"] if g["name"] == "Checkout"]
    assert set(checkout) == RESPONSE_KEYS
    assert {
        key: checkout[key]
        for key in (
            "event_name",
            "metric_type",
            "lower_is_better",
            "max_harm_percent",
            "action",
            "min_users",
            "state",
            "reason",
            "checked_at",
            "reading",
            "acted_at",
            "action_result",
        )
    } == {
        "event_name": "purchase",
        "metric_type": "conversion",
        "lower_is_better": False,
        "max_harm_percent": 2.0,
        "action": "alert",
        "min_users": 1000,
        "state": "not_measured",
        "reason": "not_checked_yet",
        "checked_at": None,
        "reading": None,
        "acted_at": None,
        "action_result": None,
    }
    assert [g["name"] for g in created["guardrails"]] == ["Checkout", "Errors"]
    got = ok(send(client, "GET", f"{SCHEDULES}/{created['id']}", developer))
    assert got["guardrails"] == created["guardrails"]
    page = ok(
        send(
            client,
            "GET",
            f"{SCHEDULES}/?feature_flag_id={created['feature_flag_id']}",
            developer,
        )
    )
    assert page["items"][0]["guardrails"] == created["guardrails"]


def test_a_schedule_without_guardrails_answers_an_empty_list(
    client, developer, new_flag
):
    created = create(client, developer, new_flag(), [stage(1, 10)])
    assert created["guardrails"] == []


def test_a_page_of_one_and_a_page_of_three_take_the_same_statements(
    client, developer, new_flag, test_db
):
    """The guardrails of a page are read in one statement however many
    schedules it holds. Only those statements are counted: the stages are
    still read per schedule while the answer is validated, in the worker,
    which test_signed_in_routes_under_overload pins."""
    one, three = new_flag(), new_flag()
    create(client, developer, one, [stage(1, 10)], guardrails=[_guardrail()])
    for _ in range(3):
        create(client, developer, three, [stage(1, 10)], guardrails=[_guardrail()])
    counted: List[str] = []
    reads_guardrails = re.compile(r"\bFROM\s+[\w.\"]*\bguardrails\b", re.IGNORECASE)

    def count(conn, cursor, statement, parameters, context, executemany):
        if reads_guardrails.search(statement):
            counted.append(statement)

    def statements(flag_id) -> int:
        counted.clear()
        event.listen(test_db, "before_cursor_execute", count)
        try:
            page = ok(
                send(
                    client, "GET", f"{SCHEDULES}/?feature_flag_id={flag_id}", developer
                )
            )
        finally:
            event.remove(test_db, "before_cursor_execute", count)
        assert all(item["guardrails"] for item in page["items"])
        return len(counted)

    assert statements(one) == statements(three) == 1


# --- the PUT ------------------------------------------------------------------------


def test_a_put_replaces_them_and_one_without_them_keeps_them(
    client, developer, new_flag, fresh
):
    created = create(
        client, developer, new_flag(), [stage(1, 10)], guardrails=[_guardrail()]
    )
    (before,) = _rows(fresh, created["id"])
    ok(send(client, "PUT", f"{SCHEDULES}/{created['id']}", developer, {"name": "x"}))
    assert _rows(fresh, created["id"]) == [before]

    answer = ok(
        send(
            client,
            "PUT",
            f"{SCHEDULES}/{created['id']}",
            developer,
            {"guardrails": [_guardrail("Revenue path", action="roll_back")]},
        )
    )
    (after,) = _rows(fresh, created["id"])
    assert after[0] != before[0]
    assert after[1:] == ("Revenue path", "not_measured", "not_checked_yet", "roll_back")
    assert [g["id"] for g in answer["guardrails"]] == [str(after[0])]

    ok(
        send(
            client, "PUT", f"{SCHEDULES}/{created['id']}", developer, {"guardrails": []}
        )
    )
    assert _rows(fresh, created["id"]) == []


def test_only_a_draft_or_paused_schedule_takes_them(client, developer, new_flag, fresh):
    created = create(
        client, developer, new_flag(), [stage(1, 10)], guardrails=[_guardrail()]
    )
    rows = _rows(fresh, created["id"])
    ok(send(client, "POST", f"{SCHEDULES}/{created['id']}/activate", developer))
    body = {"guardrails": [_guardrail("Other")]}

    response = send(client, "PUT", f"{SCHEDULES}/{created['id']}", developer, body)
    assert (response.status_code, response.json()) == (400, {"detail": NEEDS_PAUSE})
    assert _rows(fresh, created["id"]) == rows

    ok(send(client, "POST", f"{SCHEDULES}/{created['id']}/pause", developer))
    ok(send(client, "PUT", f"{SCHEDULES}/{created['id']}", developer, body))
    assert [r[1] for r in _rows(fresh, created["id"])] == ["Other"]


def test_the_status_is_read_under_the_lock(
    client, developer, new_flag, fresh, session_factory
):
    """The schedule is activated by another session while the PUT waits for
    the flag lock: the PUT answers 400 and the guardrails stay."""
    flag_id = new_flag()
    created = create(
        client, developer, flag_id, [stage(1, 10)], guardrails=[_guardrail()]
    )
    rows = _rows(fresh, created["id"])
    holder = session_factory()
    observer = session_factory()
    outcome: Dict[str, Any] = {}

    def put():
        outcome["response"] = send(
            client,
            "PUT",
            f"{SCHEDULES}/{created['id']}",
            developer,
            {"guardrails": [_guardrail("Other")]},
        )

    holder.query(FeatureFlag).filter(FeatureFlag.id == flag_id).with_for_update().one()
    pid = holder.execute(text("SELECT pg_backend_pid()")).scalar()
    worker = threading.Thread(target=put, daemon=True)
    worker.start()
    blocked = False
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        waiting = observer.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE :pid = ANY(pg_blocking_pids(pid))"
            ),
            {"pid": pid},
        ).scalar()
        observer.rollback()
        if waiting:
            blocked = True
            break
        time.sleep(0.02)
    holder.execute(
        text("UPDATE rollout_schedules SET status = 'ACTIVE' WHERE id = :id"),
        {"id": created["id"]},
    )
    holder.commit()
    holder.close()
    observer.close()
    worker.join(30)
    assert blocked, "the PUT never waited on the flag lock"
    response = outcome["response"]
    assert (response.status_code, response.json()) == (400, {"detail": NEEDS_PAUSE})
    assert _rows(fresh, created["id"]) == rows
    _set_status(fresh, created["id"], "PAUSED")


def test_a_get_body_sent_back_keeps_them(client, developer, new_flag, fresh):
    created = create(
        client,
        developer,
        new_flag(),
        [stage(1, 10)],
        guardrails=[_guardrail(min_users=500, action="roll_back")],
    )
    got = ok(send(client, "GET", f"{SCHEDULES}/{created['id']}", developer))
    answer = ok(
        send(
            client,
            "PUT",
            f"{SCHEDULES}/{created['id']}",
            developer,
            {"guardrails": got["guardrails"]},
        )
    )
    keep = ("name", "event_name", "max_harm_percent", "action", "min_users")
    assert [{k: g[k] for k in keep} for g in answer["guardrails"]] == [
        {k: g[k] for k in keep} for g in got["guardrails"]
    ]

    misspelt = dict(got["guardrails"][0], max_harm_pct=2)
    response = send(
        client,
        "PUT",
        f"{SCHEDULES}/{created['id']}",
        developer,
        {"guardrails": [misspelt]},
    )
    assert response.status_code == 422


def test_null_is_refused(client, developer, new_flag):
    created = create(client, developer, new_flag(), [stage(1, 10)])
    response = send(
        client, "PUT", f"{SCHEDULES}/{created['id']}", developer, {"guardrails": None}
    )
    assert response.status_code == 422
    assert "guardrails cannot be null" in response.text


# --- refusals -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "guardrails, sentence",
    [
        (
            [_guardrail(action="pause")],
            "A rollout schedule's guardrail can alert or roll back; pause is an "
            "experiment's.",
        ),
        (
            [_guardrail(metric_type="revenue")],
            "A rollout schedule's guardrail takes a conversion metric only for now.",
        ),
        (
            [_guardrail(f"G{i}") for i in range(11)],
            "A rollout schedule takes at most 10 guardrails.",
        ),
        (
            [_guardrail(), _guardrail()],
            "Each guardrail of a schedule needs its own name.",
        ),
        (
            [_guardrail("a <b>")],
            "name must not contain a control character or any of < > &.",
        ),
        ([_guardrail(min_users=True)], "min_users must be an integer"),
        ([_guardrail(threshold=3)], "Extra inputs are not permitted"),
        ([_guardrail(max_harm_percent=float("nan"))], ""),
    ],
    ids=["pause", "revenue", "eleven", "repeated", "markup", "bool", "extra", "nan"],
)
def test_each_refusal_answers_422_with_its_sentence(
    client, developer, new_flag, guardrails, sentence
):
    body = {
        "name": f"g2218 {uuid.uuid4().hex[:6]}",
        "feature_flag_id": str(new_flag()),
        "stages": [stage(1, 10)],
        "guardrails": guardrails,
    }
    response = send(client, "POST", f"{SCHEDULES}/", developer, body)
    assert response.status_code == 422, response.text
    assert sentence in response.text


@pytest.mark.parametrize("field", ["name", "event_name", "metric_type", "action"])
def test_a_refusal_never_repeats_a_long_value(client, developer, new_flag, field):
    long = "q" * 10_000
    body = {
        "name": f"g2218 {uuid.uuid4().hex[:6]}",
        "feature_flag_id": str(new_flag()),
        "stages": [stage(1, 10)],
        "guardrails": [_guardrail(**{field: long})],
    }
    response = send(client, "POST", f"{SCHEDULES}/", developer, body)
    assert response.status_code == 422
    assert "q" * 200 not in response.text


# --- metric-based stages ------------------------------------------------------------


def test_a_metric_based_stage_needs_a_guardrail_and_cannot_be_first(
    client, developer, new_flag
):
    flag_id = new_flag()
    for stages, sentence in (
        ([stage(1, 10), stage(2, 50, "metric_based")], NEEDS_GUARDRAIL),
        ([stage(1, 10, "metric_based"), stage(2, 50)], FIRST_STAGE),
    ):
        guardrails = [] if sentence == NEEDS_GUARDRAIL else [_guardrail()]
        response = send(
            client,
            "POST",
            f"{SCHEDULES}/",
            developer,
            {
                "name": f"g2218 {uuid.uuid4().hex[:6]}",
                "feature_flag_id": str(flag_id),
                "stages": stages,
                "guardrails": guardrails,
            },
        )
        assert (response.status_code, response.json()) == (422, {"detail": sentence})


def test_emptying_the_guardrails_of_a_metric_based_schedule_is_refused(
    client, developer, new_flag, fresh
):
    created = create(
        client,
        developer,
        new_flag(),
        [stage(1, 10), stage(2, 50, "metric_based")],
        guardrails=[_guardrail()],
    )
    response = send(
        client, "PUT", f"{SCHEDULES}/{created['id']}", developer, {"guardrails": []}
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": NEEDS_GUARDRAIL},
    )
    assert len(_rows(fresh, created["id"])) == 1


def test_a_metric_based_stage_added_or_changed_is_judged_too(
    client, developer, new_flag, fresh
):
    created = create(client, developer, new_flag(), [stage(1, 10), stage(2, 50)])
    added = send(
        client,
        "POST",
        f"{SCHEDULES}/{created['id']}/stages",
        developer,
        stage(3, 100, "metric_based"),
    )
    assert (added.status_code, added.json()) == (422, {"detail": NEEDS_GUARDRAIL})
    changed = send(
        client,
        "PUT",
        f"{SCHEDULES}/stages/{created['ids']['stage 2']}",
        developer,
        {"trigger_type": "metric_based"},
    )
    assert (changed.status_code, changed.json()) == (422, {"detail": NEEDS_GUARDRAIL})

    ok(
        send(
            client,
            "PUT",
            f"{SCHEDULES}/{created['id']}",
            developer,
            {"guardrails": [_guardrail()]},
        )
    )
    first = send(
        client,
        "PUT",
        f"{SCHEDULES}/stages/{created['ids']['stage 1']}",
        developer,
        {"trigger_type": "metric_based"},
    )
    assert (first.status_code, first.json()) == (422, {"detail": FIRST_STAGE})
    ok(
        send(
            client,
            "PUT",
            f"{SCHEDULES}/stages/{created['ids']['stage 2']}",
            developer,
            {"trigger_type": "metric_based"},
        )
    )
    assert [r[0] for r in stage_rows(fresh, created["id"])] == ["stage 1", "stage 2"]


def test_activate_refuses_a_stored_metric_based_stage_without_a_guardrail(
    client, developer, new_flag, fresh
):
    created = create(client, developer, new_flag(), [stage(1, 10), stage(2, 50)])
    fresh(
        lambda session: session.execute(
            text(
                "UPDATE rollout_stages SET trigger_type = 'METRIC_BASED' WHERE id = :id"
            ),
            {"id": created["ids"]["stage 2"]},
        )
    )
    response = send(client, "POST", f"{SCHEDULES}/{created['id']}/activate", developer)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": NEEDS_GUARDRAIL},
    )
    deleted = send(
        client, "DELETE", f"{SCHEDULES}/stages/{created['ids']['stage 2']}", developer
    )
    assert deleted.status_code == 204
    ok(send(client, "POST", f"{SCHEDULES}/{created['id']}/activate", developer))


# --- the manual advance -------------------------------------------------------------


@pytest.mark.regression
def test_completing_a_manual_stage_leaves_a_metric_based_next_stage_pending(
    client, developer, new_flag, fresh
):
    flag_id = new_flag()
    created = create(
        client,
        developer,
        flag_id,
        [stage(1, 10, name="s1"), stage(2, 50, "metric_based", name="s2")],
        guardrails=[_guardrail()],
    )
    ok(send(client, "POST", f"{SCHEDULES}/{created['id']}/activate", developer))
    advance = f"{SCHEDULES}/stages/{created['ids']['s1']}/advance"
    ok(send(client, "POST", advance, developer))
    ok(send(client, "POST", advance, developer))

    assert [(r[0], r[3]) for r in stage_rows(fresh, created["id"])] == [
        ("s1", "COMPLETED"),
        ("s2", "PENDING"),
    ]
    assert flag_percentage(fresh, flag_id) == 10
    metric = send(
        client, "POST", f"{SCHEDULES}/stages/{created['ids']['s2']}/advance", developer
    )
    assert (metric.status_code, metric.json()) == (
        400,
        {
            "detail": "Only a manual stage can be advanced. To advance a "
            "metric-based stage by hand, change its trigger to manual first."
        },
    )


# --- who may set them ---------------------------------------------------------------


@pytest.mark.parametrize(
    "role, allowed",
    [
        (UserRole.ADMIN, True),
        (UserRole.DEVELOPER, True),
        (UserRole.ANALYST, False),
        (UserRole.VIEWER, False),
    ],
)
def test_who_sets_them(client, developer, new_flag, fresh, role, allowed):
    user = _user(fresh, role)
    flag_id = new_flag()
    body = {
        "name": f"g2218 {uuid.uuid4().hex[:6]}",
        "feature_flag_id": str(flag_id),
        "stages": [stage(1, 10)],
        "guardrails": [_guardrail()],
    }
    response = send(client, "POST", f"{SCHEDULES}/", user, body)
    assert response.status_code == (201 if allowed else 403)
    owned = create(client, developer, flag_id, [stage(1, 10)])
    ok(send(client, "POST", f"{SCHEDULES}/{owned['id']}/activate", developer))
    ok(send(client, "POST", f"{SCHEDULES}/{owned['id']}/pause", developer))
    put = send(
        client,
        "PUT",
        f"{SCHEDULES}/{owned['id']}",
        user,
        {"guardrails": [_guardrail()]},
    )
    assert put.status_code == (200 if allowed else 403)
