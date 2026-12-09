"""Acting on an alert, under contention (#2217).

On PostgreSQL, through the real receiver:

* a flag with nothing to lower still has its active rollout schedule paused;
  what to do is decided under the flag's lock, so a stage that raises the flag
  in between is seen;
* a flag whose row another session holds is reported ``failed`` once the
  flag's lock wait ends (503, the alert id not remembered); the retry finishes
  that flag and leaves the others as they are;
* two copies of one alert at once, two different alerts at once, and two hooks
  over the same flags write one rollback per flag and remember every id;
* beside a bulk toggle that takes the same flags in the other order, neither
  request deadlocks: each flag is changed in a transaction of its own; flags
  covered by key and by tag are taken in one id order;
* the hook's row is read again under its lock before the alert id is
  remembered, so an id remembered meanwhile is kept.

Each interleave holds a row in a session of its own and waits until the
requests are seen waiting in ``pg_stat_activity`` before it lets go; thread
join timeouts are the failure detector, never a duration.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.main import app
from backend.app.models.alert_hook import AlertHook
from backend.app.models.feature_flag import FeatureFlagStatus
from backend.app.models.user import UserRole
from backend.app.schemas.alert_hook import AlertHookAlert
from backend.app.services import alert_hook_service
from backend.app.services.rollout_service import RolloutService
from backend.tests.integration.alert_hook_world import (
    SCHEMA,
    V1,
    alert,
    auth,
    cleanup,
    client,
    create_hook,
    fresh,
    hook_row,
    local_auth,
    make_flag,
    make_schedule,
    make_user,
    records,
    send,
    sent,
    state,
    superuser,
    switch,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

JOIN_TIMEOUT_S = 90
WAIT_FOR_WAITERS_S = 20


def _waiters(fresh) -> int:
    session = fresh()
    try:
        return session.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
        ).scalar()
    finally:
        session.close()


def _until_waiting(fresh, count: int) -> None:
    deadline = time.monotonic() + WAIT_FOR_WAITERS_S
    while _waiters(fresh) < count:
        assert time.monotonic() < deadline, f"fewer than {count} requests waited"
        time.sleep(0.05)


class Holder:
    """A session of its own holding one flag's row until told to let go."""

    def __init__(self, fresh, flag_id, *, longest: float = 60) -> None:
        self.locked = threading.Event()
        self.release = threading.Event()
        self.longest = longest
        self.thread = threading.Thread(
            target=self._hold, args=(fresh, flag_id), daemon=True
        )
        self.thread.start()
        assert self.locked.wait(10), "the row was not taken"

    def _hold(self, fresh, flag_id) -> None:
        session = fresh()
        try:
            session.execute(
                text(
                    f"SELECT id FROM {SCHEMA}.feature_flags WHERE id = :id FOR UPDATE"
                ),
                {"id": flag_id},
            )
            self.locked.set()
            self.release.wait(self.longest)
        finally:
            session.rollback()
            session.close()

    def let_go(self) -> None:
        self.release.set()
        self.thread.join(JOIN_TIMEOUT_S)


def _in_thread(call: Callable[[], Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = call()
        except BaseException as exc:  # reported, never swallowed
            out["error"] = exc

    out["thread"] = threading.Thread(target=run, daemon=True)
    out["thread"].start()
    return out


def _joined(out: Dict[str, Any]):
    out["thread"].join(JOIN_TIMEOUT_S)
    assert not out["thread"].is_alive(), "a request never answered"
    if "error" in out:
        raise out["error"]
    return out["result"]


def _post(hook, body):
    """Send an alert from a client of its own (one per thread)."""
    return lambda: send(TestClient(app, raise_server_exceptions=False), hook, body)


# --- nothing to lower -------------------------------------------------------------


def test_nothing_to_lower_still_pauses_the_active_schedule(
    client, fresh, db_session, superuser, switch, sent
):
    at_target = make_flag(db_session, percentage=5)
    off = make_flag(db_session, percentage=80, status=FeatureFlagStatus.INACTIVE)
    make_schedule(db_session, at_target)
    make_schedule(db_session, off)
    hook = create_hook(client, superuser, [at_target, off], percentage=10)
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    assert {f["outcome"] for f in response.json()["flags"]} == {"paused"}
    assert state(fresh, [at_target.id, off.id]).schedules == ("paused", "paused")
    assert records(fresh, at_target.id) == [] and records(fresh, off.id) == []
    assert sent.slack == []


def test_a_stage_raised_meanwhile_is_rolled_back(
    client, fresh, db_session, superuser, switch, sent, monkeypatch
):
    """The decision is taken under the flag's lock: a stage advance trying to
    run while the alert decides waits, and cannot raise the flag past it."""
    flag = make_flag(db_session, percentage=5)
    schedule, stage = make_schedule(db_session, flag, next_target=80)
    hook = create_hook(client, superuser, [flag], percentage=10)
    real = alert_hook_service.rollback_change
    tried: List[str] = []

    def advance_then_decide(row, target):
        if not tried:
            other = fresh()
            try:
                other.execute(text("SET lock_timeout = '300ms'"))
                RolloutService.manually_advance_stage(other, stage.id)
                tried.append("advanced")
            except Exception as exc:
                tried.append(type(exc).__name__)
            finally:
                other.close()
        return real(row, target)

    monkeypatch.setattr(alert_hook_service, "rollback_change", advance_then_decide)
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    assert tried, "the stage advance was never tried"
    flags, schedules = state(fresh, [flag.id]).flags, state(fresh, [flag.id]).schedules
    assert flags[0][1] <= 10, f"{flags} above the hook's 10% ({tried})"
    assert schedules == ("paused",)
    # It waited on the alert's lock on the flag, and gave up.
    assert tried == ["OperationalError"]


# --- a held flag ----------------------------------------------------------------


def test_a_held_flag_fails_alone_and_the_retry_finishes_it(
    client, fresh, db_session, superuser, switch, sent
):
    a = make_flag(db_session)
    b = make_flag(db_session)
    hook = create_hook(client, superuser, [a, b])
    body = alert()
    holder = Holder(fresh, b.id)
    try:
        started = time.monotonic()
        response = send(client, hook, body)
        waited = time.monotonic() - started
    finally:
        holder.let_go()
    assert response.status_code == 503, response.text
    answer = response.json()
    assert answer["outcome"] == "partial"
    assert {f["key"]: f["outcome"] for f in answer["flags"]} == {
        a.key: "rolled_back",
        b.key: "failed",
    }
    assert hook_row(fresh, hook["id"]).recent_alert_ids == []
    assert len(records(fresh, a.id)) == 1 and records(fresh, b.id) == []
    assert len(sent.slack) == 1
    print(f"the answer came after {waited:.2f} s")

    retry = send(client, hook, body)
    assert retry.status_code == 200, retry.text
    assert {f["key"]: f["outcome"] for f in retry.json()["flags"]} == {
        a.key: "unchanged",
        b.key: "rolled_back",
    }
    assert len(records(fresh, a.id)) == 1 and len(records(fresh, b.id)) == 1
    assert hook_row(fresh, hook["id"]).recent_alert_ids == [body["alert_id"]]
    assert len(sent.slack) == 2


# --- at the same time -------------------------------------------------------------


def test_two_copies_at_once_roll_each_flag_back_once(
    client, fresh, db_session, superuser, switch, sent
):
    a = make_flag(db_session)
    b = make_flag(db_session)
    hook = create_hook(client, superuser, [a, b])
    body = alert()
    holder = Holder(fresh, a.id)
    first = _in_thread(_post(hook, body))
    second = _in_thread(_post(hook, body))
    try:
        _until_waiting(fresh, 2)
    finally:
        holder.let_go()
    answers = [_joined(first), _joined(second)]
    assert [r.status_code for r in answers] == [200, 200]
    assert len(records(fresh, a.id)) == 1 and len(records(fresh, b.id)) == 1
    assert len(sent.slack) == 2
    assert hook_row(fresh, hook["id"]).recent_alert_ids == [body["alert_id"]]


def test_two_alerts_at_once_are_both_remembered(
    client, fresh, db_session, superuser, switch, sent
):
    a = make_flag(db_session)
    hook = create_hook(client, superuser, [a])
    one, two = alert(), alert()
    holder = Holder(fresh, a.id)
    first = _in_thread(_post(hook, one))
    second = _in_thread(_post(hook, two))
    try:
        _until_waiting(fresh, 2)
    finally:
        holder.let_go()
    assert [_joined(first).status_code, _joined(second).status_code] == [200, 200]
    assert sorted(hook_row(fresh, hook["id"]).recent_alert_ids) == sorted(
        [one["alert_id"], two["alert_id"]]
    )
    assert len(records(fresh, a.id)) == 1


def test_two_hooks_over_the_same_flags_in_either_order(
    client, fresh, db_session, superuser, switch, sent
):
    a = make_flag(db_session)
    b = make_flag(db_session)
    first_hook = create_hook(client, superuser, [a, b])
    second_hook = create_hook(client, superuser, [b, a])
    holder = Holder(fresh, a.id)
    first = _in_thread(_post(first_hook, alert()))
    second = _in_thread(_post(second_hook, alert()))
    try:
        _until_waiting(fresh, 2)
    finally:
        holder.let_go()
    assert [_joined(first).status_code, _joined(second).status_code] == [200, 200]
    assert len(records(fresh, a.id)) == 1 and len(records(fresh, b.id)) == 1


def test_beside_a_bulk_toggle_in_the_other_order_neither_deadlocks(
    client, fresh, db_session, superuser, switch, sent
):
    """The bulk toggle holds each flag it changes until its one commit, taking
    them in the order sent. It takes the later flag (by id) and waits for the
    earlier one; the alert, taking flags in id order, must not then hold the
    earlier flag while it waits for the later one."""
    flags = sorted(
        [make_flag(db_session), make_flag(db_session)], key=lambda f: str(f.id)
    )
    earlier, later = flags
    hook = create_hook(client, superuser, [earlier, later])
    developer = make_user(db_session, UserRole.DEVELOPER)
    holder = Holder(fresh, later.id)
    toggle = _in_thread(
        lambda: TestClient(app, raise_server_exceptions=False).post(
            f"{V1}/feature-flags/bulk-toggle",
            json={"flag_ids": [str(later.id), str(earlier.id)], "action": "disable"},
            headers=auth(developer),
        )
    )
    try:
        _until_waiting(fresh, 1)
        received = _in_thread(_post(hook, alert()))
        _until_waiting(fresh, 2)
    finally:
        holder.let_go()
    toggled, answered = _joined(toggle), _joined(received)
    assert (toggled.status_code, answered.status_code) == (200, 200), (
        toggled.text,
        answered.text,
    )
    assert "deadlock" not in toggled.text + answered.text


@pytest.mark.regression
def test_flags_covered_by_key_and_by_tag_are_taken_in_id_order(
    client, fresh, db_session, superuser, switch, sent, monkeypatch
):
    """The later flag (by id) is covered by key, the earlier by tag: the alert
    still takes them earlier first, beside a bulk toggle taking them in the
    other order. Each flag is changed in its own transaction, so the order
    is read from the calls, not from a deadlock."""
    tag = f"mixed-{uuid.uuid4().hex[:8]}"
    flags = sorted(
        [make_flag(db_session), make_flag(db_session)], key=lambda f: str(f.id)
    )
    earlier, later = flags
    earlier.tags = [tag]
    db_session.commit()
    hook = create_hook(client, superuser, [later], tags=[tag])
    taken: List[str] = []
    real = alert_hook_service.act_on_flag

    def spy(db, flag_id, *args, **kwargs):
        taken.append(str(flag_id))
        return real(db, flag_id, *args, **kwargs)

    monkeypatch.setattr(alert_hook_service, "act_on_flag", spy)
    developer = make_user(db_session, UserRole.DEVELOPER)
    holder = Holder(fresh, later.id)
    toggle = _in_thread(
        lambda: TestClient(app, raise_server_exceptions=False).post(
            f"{V1}/feature-flags/bulk-toggle",
            json={"flag_ids": [str(later.id), str(earlier.id)], "action": "disable"},
            headers=auth(developer),
        )
    )
    try:
        _until_waiting(fresh, 1)
        received = _in_thread(_post(hook, alert()))
        _until_waiting(fresh, 2)
    finally:
        holder.let_go()
    toggled, answered = _joined(toggle), _joined(received)
    assert (toggled.status_code, answered.status_code) == (200, 200), (
        toggled.text,
        answered.text,
    )
    assert taken == [str(earlier.id), str(later.id)]
    assert [f["key"] for f in answered.json()["flags"]] == [earlier.key, later.key]


# --- the hook row -----------------------------------------------------------------


def test_an_id_remembered_meanwhile_is_kept(client, fresh, db_session, superuser):
    """The session holds the hook as it was loaded (a session that does not
    expire on commit, and a reference that keeps it in the identity map);
    another request remembers ``a``; this one then remembers ``b``."""
    hook = create_hook(client, superuser, [make_flag(db_session)])
    hook_id = uuid.UUID(hook["id"])
    mine = fresh()
    other = fresh()
    try:
        held = mine.get(AlertHook, hook_id)
        assert held.recent_alert_ids == []
        mine.commit()
        row = other.get(AlertHook, hook_id)
        row.recent_alert_ids = ["a"]
        other.commit()
        alert_hook_service._write_last(
            mine,
            hook_id,
            AlertHookAlert(status="triggered", alert_id="b"),
            "acted",
            [],
            remember=True,
        )
        assert held in mine
    finally:
        mine.close()
        other.close()
    assert hook_row(fresh, hook["id"]).recent_alert_ids == ["b", "a"]


def test_twenty_ids_are_remembered(client, fresh, db_session, superuser):
    hook = create_hook(client, superuser, [make_flag(db_session)])
    hook_id = uuid.UUID(hook["id"])
    session = fresh()
    try:
        session.get(AlertHook, hook_id).recent_alert_ids = [
            f"id-{i}" for i in range(20)
        ]
        session.commit()
        alert_hook_service._write_last(
            session,
            hook_id,
            AlertHookAlert(status="triggered", alert_id="newest"),
            "acted",
            [],
            remember=True,
        )
    finally:
        session.close()
    remembered = hook_row(fresh, hook["id"]).recent_alert_ids
    assert remembered == ["newest"] + [f"id-{i}" for i in range(19)]
