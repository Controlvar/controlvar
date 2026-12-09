"""Alert hooks that cover flags by tag (#2217).

Through the real routes on PostgreSQL, with hooks created through their own
route and Slack and the webhook recorded:

* a hook's tag covers exactly the flags whose ``tags`` array holds it: case and
  spaces count, ``*`` is only the character, and a flag whose tags are a
  string, an object, a nested array, empty, JSON ``null`` or SQL NULL is never
  covered by tag; a hook with no tags covers no flag by tag;
* the cover is decided when an alert arrives: a flag tagged after the hook was
  made is covered from the next alert and shows in ``covered_flags``;
* a flag covered by key and by tag is acted on once; a hook covering flags by
  tag alone rolls them back and pauses their schedules, as by key;
* create and ``PATCH`` refuse, in words, a hook that names no flag or covers
  none, and tags outside their limits;
* the hook's entries record its tags; they reach no reason, flag entry, Slack
  message, webhook event or log line.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Dict, List

import pytest
from sqlalchemy import text

from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import FeatureFlag
from backend.app.models.safety import SafetyRollbackRecord
from backend.tests.integration.alert_hook_world import (
    HOOKS,
    SCHEMA,
    P,
    alert,
    auth,
    cleanup,
    client,
    create_hook,
    entries,
    fresh,
    hook_row,
    local_auth,
    make_flag,
    make_schedule,
    records,
    send,
    sent,
    state,
    superuser,
    switch,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NO_KEYS_OR_TAGS = (
    "An alert hook covers at least one flag: give flag_keys, tags or both."
)
COVERS_NO_FLAG = (
    "No flag has the key or tag you gave, so this hook would cover no flag."
)
NO_FLAGS_NOW = "This hook covers no flag now: no flag has its keys or tags."
NUL_REFUSED = "Value error, tags must not contain NUL or unpaired surrogate characters"


def _tag(word: str = "checkout") -> str:
    """A tag no other test's flag holds."""
    return f"{word}-{P}-{uuid.uuid4().hex[:8]}"


def _store_tags(db_session, flag: FeatureFlag, raw_json: str) -> None:
    """Write a flag's tags as raw JSON, as the flag routes never would."""
    db_session.execute(
        text(
            f"UPDATE {SCHEMA}.feature_flags SET tags = CAST(:raw AS jsonb) WHERE id = :id"
        ),
        {"raw": raw_json, "id": flag.id},
    )
    db_session.commit()


def _stored(db_session, flag: FeatureFlag) -> str:
    """How the flag's tags are stored: ``sql null`` or a JSON type."""
    row = db_session.execute(
        text(
            f"SELECT tags IS NULL, jsonb_typeof(tags) FROM {SCHEMA}.feature_flags "
            "WHERE id = :id"
        ),
        {"id": flag.id},
    ).one()
    return "sql null" if row[0] else row[1]


def _keys(flags: List[Dict]) -> set:
    return {flag["key"] for flag in flags}


def _exactly(covered: set, expected: set) -> None:
    assert covered == expected, (
        f"covered but should not be: {sorted(covered - expected)}; "
        f"missed: {sorted(expected - covered)}"
    )


def _get(client, hook, user) -> Dict:
    response = client.get(f"{HOOKS}/{hook['id']}", headers=auth(user))
    assert response.status_code == 200, response.text
    return response.json()


# --- what a tag covers ------------------------------------------------------------


def test_a_tag_covers_exactly_the_flags_whose_tags_hold_it(
    client, fresh, db_session, superuser, switch, sent
):
    tag = _tag()
    base = f"{P}-{uuid.uuid4().hex[:6]}"
    flags = {
        "plain": make_flag(db_session, key=f"{base}-plain", tags=[tag]),
        "among": make_flag(db_session, key=f"{base}-among", tags=["x", tag]),
        "v2": make_flag(db_session, key=f"{base}-v2", tags=[f"{tag}-v2"]),
        "case": make_flag(db_session, key=f"{base}-case", tags=[tag.capitalize()]),
        "space": make_flag(db_session, key=f"{base}-space", tags=[f" {tag}"]),
        "nested": make_flag(db_session, key=f"{base}-nested", tags=[[tag]]),
        "empty": make_flag(db_session, key=f"{base}-empty", tags=[]),
        "json-null": make_flag(db_session, key=f"{base}-json-null", tags=None),
        "sql-null": make_flag(db_session, key=f"{base}-sql-null"),
        "string": make_flag(db_session, key=f"{base}-string"),
        "object": make_flag(db_session, key=f"{base}-object"),
    }
    _store_tags(db_session, flags["string"], json.dumps(tag))
    _store_tags(db_session, flags["object"], json.dumps({tag: 1}))
    # The flags are stored as intended.
    assert {name: _stored(db_session, flag) for name, flag in flags.items()} == {
        "plain": "array",
        "among": "array",
        "v2": "array",
        "case": "array",
        "space": "array",
        "nested": "array",
        "empty": "array",
        "json-null": "null",
        "sql-null": "sql null",
        "string": "string",
        "object": "object",
    }
    expected = {flags["plain"].key, flags["among"].key}

    hook = create_hook(client, superuser, [], tags=[tag])
    assert hook["tags"] == [tag]
    _exactly(_keys(hook["covered_flags"]), expected)
    _exactly(_keys(_get(client, hook, superuser)["covered_flags"]), expected)
    listed = client.get(HOOKS, headers=auth(superuser))
    assert listed.status_code == 200, listed.text

    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    answered = response.json()["flags"]
    _exactly(_keys(answered), expected)
    # Acted on in id order, each once.
    by_id = sorted([flags["plain"], flags["among"]], key=lambda flag: str(flag.id))
    assert [f["key"] for f in answered] == [flag.key for flag in by_id]
    assert {f["outcome"] for f in answered} == {"rolled_back"}
    others = [flag.id for name, flag in flags.items() if name not in ("plain", "among")]
    assert set(state(fresh, others).flags) == {("active", 50)}
    assert state(fresh, others).records == 0


def test_a_star_is_only_the_character(client, fresh, db_session, superuser, switch):
    star = make_flag(db_session, tags=["*"])
    mine = [
        star,
        make_flag(db_session, tags=[_tag()]),
        make_flag(db_session, tags=["**"]),
        make_flag(db_session, tags=["x*"]),
        make_flag(db_session, tags=[]),
    ]
    ours = {flag.key for flag in mine}
    hook = create_hook(client, superuser, [], tags=["*"])
    _exactly(_keys(hook["covered_flags"]) & ours, {star.key})
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    _exactly(_keys(response.json()["flags"]) & ours, {star.key})
    assert state(fresh, [flag.id for flag in mine[1:]]).records == 0


def test_two_hook_tags_cover_a_flag_holding_either(client, db_session, superuser):
    a, b = _tag("a"), _tag("b")
    only_b = make_flag(db_session, tags=[b])
    only_a = make_flag(db_session, tags=[a])
    neither = make_flag(db_session, tags=[_tag("c")])
    hook = create_hook(client, superuser, [], tags=[a, b])
    _exactly(_keys(hook["covered_flags"]), {only_b.key, only_a.key})
    assert neither.key not in _keys(_get(client, hook, superuser)["covered_flags"])


@pytest.mark.regression
def test_a_hook_with_no_tags_covers_no_flag_by_tag(
    client, fresh, db_session, superuser, switch, sent
):
    """No tags is no tag clause: an empty ``OR``, or containment of ``[]``,
    would cover every flag (or every flag whose tags are an array)."""
    keyed = make_flag(db_session)
    beside = [
        make_flag(db_session, tags=[_tag()]),
        make_flag(db_session, tags=[]),
        make_flag(db_session, tags=None),
        make_flag(db_session),
    ]
    hook = create_hook(client, superuser, [keyed])
    assert hook["tags"] == []
    _exactly(_keys(hook["covered_flags"]), {keyed.key})
    _exactly(_keys(_get(client, hook, superuser)["covered_flags"]), {keyed.key})
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    _exactly(_keys(response.json()["flags"]), {keyed.key})
    assert set(state(fresh, [flag.id for flag in beside]).flags) == {("active", 50)}

    # Sending no tags to a hook covered by key is accepted and changes no cover.
    patched = client.patch(
        f"{HOOKS}/{hook['id']}", json={"tags": []}, headers=auth(superuser)
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["tags"] == []
    _exactly(_keys(patched.json()["covered_flags"]), {keyed.key})


# --- acting ---------------------------------------------------------------------


def test_a_flag_covered_by_key_and_by_tag_is_acted_on_once(
    client, fresh, db_session, superuser, switch, sent
):
    tag = _tag()
    both = make_flag(db_session, tags=[tag])
    hook = create_hook(client, superuser, [both], tags=[tag])
    assert [flag["key"] for flag in hook["covered_flags"]] == [both.key]
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    assert [f["key"] for f in response.json()["flags"]] == [both.key]
    assert [f["key"] for f in hook_row(fresh, hook["id"]).last_result["flags"]] == [
        both.key
    ]
    assert len(records(fresh, both.id)) == 1
    rollbacks = [
        e for e in entries(fresh, both.id) if e.action_type == "safety_rollback"
    ]
    assert len(rollbacks) == 1
    assert len(sent.slack) == 1 and len(sent.webhook) == 1


def test_a_hook_by_tag_alone_rolls_back_and_pauses(
    client, fresh, db_session, superuser, switch, sent
):
    """Flag A (50%) is lowered to the hook's 10% and its schedule paused; flag
    B (5%) has nothing to lower and its schedule is paused. A copy changes
    nothing."""
    tag = _tag()
    a = make_flag(db_session, percentage=50, tags=[tag])
    b = make_flag(db_session, percentage=5, tags=["other", tag])
    schedule_a, _ = make_schedule(db_session, a)
    schedule_b, _ = make_schedule(db_session, b)
    hook = create_hook(client, superuser, [], tags=[tag], percentage=10)
    body = alert()
    response = send(client, hook, body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["outcome"] == "acted"
    assert {
        f["key"]: (f["outcome"], f["paused_schedules"]) for f in answer["flags"]
    } == {
        a.key: ("rolled_back", [str(schedule_a.id)]),
        b.key: ("paused", [str(schedule_b.id)]),
    }
    after = state(fresh, [a.id, b.id])
    expected = {a.id: ("active", 10), b.id: ("active", 5)}
    by_id = sorted([a, b], key=lambda flag: str(flag.id))
    assert after.flags == tuple(expected[flag.id] for flag in by_id)
    assert after.schedules == ("paused", "paused")
    (record,) = records(fresh, a.id)
    assert record.trigger_type == "alert_hook"
    assert records(fresh, b.id) == []
    assert len(sent.slack) == 1
    assert hook_row(fresh, hook["id"]).recent_alert_ids == [body["alert_id"]]

    again = send(client, hook, body)
    assert again.status_code == 200
    assert again.json()["outcome"] == "duplicate"
    assert state(fresh, [a.id, b.id]) == after
    assert len(sent.slack) == 1


def test_a_flag_tagged_later_is_covered_from_the_next_alert(
    client, fresh, db_session, superuser, switch, sent
):
    tag = _tag()
    first = make_flag(db_session, tags=[tag])
    later = make_flag(db_session)
    untagged = make_flag(db_session, tags=[_tag()])
    hook = create_hook(client, superuser, [], tags=[tag])
    _exactly(_keys(hook["covered_flags"]), {first.key})
    one = send(client, hook, alert())
    assert one.status_code == 200, one.text
    _exactly(_keys(one.json()["flags"]), {first.key})

    later.tags = ["x", tag]
    db_session.commit()
    _exactly(
        _keys(_get(client, hook, superuser)["covered_flags"]), {first.key, later.key}
    )
    two = send(client, hook, alert())
    assert two.status_code == 200, two.text
    outcomes = {f["key"]: f["outcome"] for f in two.json()["flags"]}
    assert outcomes == {first.key: "unchanged", later.key: "rolled_back"}
    assert len(records(fresh, later.id)) == 1

    later.tags = ["x"]
    db_session.commit()
    _exactly(_keys(_get(client, hook, superuser)["covered_flags"]), {first.key})
    assert state(fresh, [untagged.id]).flags == (("active", 50),)


def test_inactive_and_switched_off_answers_list_the_flags_covered_by_tag(
    client, fresh, db_session, superuser, switch, sent
):
    tag = _tag()
    flag = make_flag(db_session, tags=[tag])
    schedule, _ = make_schedule(db_session, flag)
    inactive = create_hook(client, superuser, [], tags=[tag], active=False)
    response = send(client, inactive, alert())
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "inactive"
    assert response.json()["flags"] == [
        {"key": flag.key, "outcome": "skipped", "paused_schedules": []}
    ]
    assert (
        hook_row(fresh, inactive["id"]).last_result["flags"] == response.json()["flags"]
    )

    switch(False)
    active = create_hook(client, superuser, [], tags=[tag])
    response = send(client, active, alert())
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "automatic_rollbacks_off"
    assert response.json()["flags"] == [
        {"key": flag.key, "outcome": "paused", "paused_schedules": [str(schedule.id)]}
    ]
    assert state(fresh, [flag.id]).flags == (("active", 50),)


def test_no_flags_when_no_flag_holds_the_tags_now(
    client, fresh, db_session, superuser, switch, sent
):
    tag = _tag()
    flag = make_flag(db_session, tags=[tag])
    hook = create_hook(client, superuser, [], tags=[tag])
    flag.tags = [tag.upper()]
    db_session.commit()
    assert _get(client, hook, superuser)["covered_flags"] == []
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    assert response.json() == {
        "outcome": "no_flags",
        "message": NO_FLAGS_NOW,
        "flags": [],
    }
    assert hook_row(fresh, hook["id"]).last_result["outcome"] == "no_flags"
    assert state(fresh, [flag.id]).flags == (("active", 50),)


# --- refusals ---------------------------------------------------------------------


def _refusal(response) -> tuple:
    assert response.status_code == 422, response.text
    (item,) = response.json()["detail"]
    return tuple(item["loc"]), item["msg"]


@pytest.mark.parametrize(
    "change, loc, message",
    [
        ({"flag_keys": [], "tags": []}, ("body",), NO_KEYS_OR_TAGS),
        ({}, ("body",), NO_KEYS_OR_TAGS),
        (
            {"tags": ["t"] * 21},
            ("body", "tags"),
            "List should have at most 20 items after validation, not 21",
        ),
        (
            {"tags": [""]},
            ("body", "tags", 0),
            "String should have at least 1 character",
        ),
        (
            {"tags": ["t" * 101]},
            ("body", "tags", 0),
            "String should have at most 100 characters",
        ),
        ({"tags": [5]}, ("body", "tags", 0), "Input should be a valid string"),
        ({"tags": "checkout"}, ("body", "tags"), "Input should be a valid list"),
        (
            {"tags": ["a\u0000b"]},
            ("body", "tags"),
            NUL_REFUSED,
        ),
    ],
    ids=[
        "both-empty",
        "neither",
        "21-tags",
        "empty-tag",
        "101",
        "number",
        "string",
        "nul",
    ],
)
def test_create_refusals_in_words(client, fresh, superuser, change, loc, message):
    name = f"{P} refused {uuid.uuid4().hex[:8]}"
    response = client.post(
        HOOKS, json={"name": name, **change}, headers=auth(superuser)
    )
    assert _refusal(response) == (loc, message)
    listed = client.get(HOOKS, headers=auth(superuser)).json()
    assert name not in [hook["name"] for hook in listed]


def test_a_hook_that_would_cover_no_flag_is_refused(
    client, fresh, db_session, superuser
):
    """A flag holds the tag with another case: matching is exact, so the hook
    would cover nothing."""
    tag = _tag()
    make_flag(db_session, tags=[tag.capitalize()])
    name = f"{P} covers nothing {uuid.uuid4().hex[:8]}"
    response = client.post(
        HOOKS, json={"name": name, "tags": [tag]}, headers=auth(superuser)
    )
    assert _refusal(response) == (("body",), COVERS_NO_FLAG)
    session = fresh()
    try:
        made = session.query(AuditLog).filter(AuditLog.entity_name == name).count()
    finally:
        session.close()
    assert made == 0


#: In a PATCH below: the tag the hook's flag holds, in another case.
ANOTHER_CASE = "another-case"


@pytest.mark.parametrize(
    "change, loc, message",
    [
        ({"flag_keys": []}, ("body",), NO_KEYS_OR_TAGS),
        ({"flag_keys": [], "tags": []}, ("body",), NO_KEYS_OR_TAGS),
        ({"flag_keys": [], "tags": [ANOTHER_CASE]}, ("body",), COVERS_NO_FLAG),
        ({"tags": None}, ("body", "tags"), "tags cannot be null"),
        (
            {"tags": ["t"] * 21},
            ("body", "tags"),
            "List should have at most 20 items after validation, not 21",
        ),
        (
            {"tags": [""]},
            ("body", "tags", 0),
            "String should have at least 1 character",
        ),
        (
            {"tags": ["t" * 101]},
            ("body", "tags", 0),
            "String should have at most 100 characters",
        ),
        ({"tags": [5]}, ("body", "tags", 0), "Input should be a valid string"),
        (
            {"tags": ["a\u0000b"]},
            ("body", "tags"),
            NUL_REFUSED,
        ),
    ],
    ids=[
        "no-keys",
        "both-empty",
        "covers-nothing",
        "null",
        "21-tags",
        "empty-tag",
        "101",
        "number",
        "nul",
    ],
)
def test_patch_refusals_in_words(
    client, fresh, db_session, superuser, change, loc, message
):
    tag = _tag()
    keyed = make_flag(db_session, tags=[tag.capitalize()])
    hook = create_hook(client, superuser, [keyed])
    if change.get("tags") == [ANOTHER_CASE]:
        change = {**change, "tags": [tag]}
    response = client.patch(
        f"{HOOKS}/{hook['id']}", json=change, headers=auth(superuser)
    )
    assert _refusal(response) == (loc, message)
    row = hook_row(fresh, hook["id"])
    assert (row.flag_ids, row.tags) == ([str(keyed.id)], [])
    assert [e.action_type for e in entries(fresh, hook["id"])] == ["alert_hook_create"]


@pytest.mark.parametrize(
    "tags, message",
    [([], NO_KEYS_OR_TAGS), ([ANOTHER_CASE], COVERS_NO_FLAG)],
    ids=["no-tags", "covers-nothing"],
)
def test_patch_of_tags_alone_on_a_hook_by_tag_is_checked(
    client, fresh, db_session, superuser, tags, message
):
    """Sending ``tags`` alone checks the cover too: on a hook covering flags
    by tag only, no tags, or a tag no flag holds, is refused and changes
    nothing."""
    tag = _tag()
    flag = make_flag(db_session, tags=[tag])
    hook = create_hook(client, superuser, [], tags=[tag])
    sent_tags = [tag.capitalize()] if tags == [ANOTHER_CASE] else tags
    response = client.patch(
        f"{HOOKS}/{hook['id']}", json={"tags": sent_tags}, headers=auth(superuser)
    )
    assert _refusal(response) == (("body",), message)
    row = hook_row(fresh, hook["id"])
    assert (row.flag_ids, row.tags) == ([], [tag])
    assert [e.action_type for e in entries(fresh, hook["id"])] == ["alert_hook_create"]
    _exactly(_keys(_get(client, hook, superuser)["covered_flags"]), {flag.key})


def test_patch_can_move_a_hook_from_keys_to_tags(client, db_session, superuser):
    tag = _tag()
    keyed = make_flag(db_session)
    tagged = make_flag(db_session, tags=[tag])
    hook = create_hook(client, superuser, [keyed])
    response = client.patch(
        f"{HOOKS}/{hook['id']}",
        json={"flag_keys": [], "tags": [tag, tag]},
        headers=auth(superuser),
    )
    assert response.status_code == 200, response.text
    assert response.json()["tags"] == [tag]
    _exactly(_keys(response.json()["covered_flags"]), {tagged.key})


# --- the audit entries ------------------------------------------------------------


def test_the_hooks_entries_record_its_tags(client, fresh, db_session, superuser):
    one, two = _tag("one"), _tag("two")
    flag = make_flag(db_session, tags=[one])
    hook = create_hook(client, superuser, [flag], tags=[one, two, one], percentage=0)
    assert hook["tags"] == [one, two]
    (created,) = entries(fresh, hook["id"])
    assert json.loads(created.new_value) == {
        "name": hook["name"],
        "environment": "production",
        "flag_ids": [str(flag.id)],
        "tags": [one, two],
        "rollback_percentage": 0,
        "is_active": True,
    }
    response = client.patch(
        f"{HOOKS}/{hook['id']}", json={"tags": [two]}, headers=auth(superuser)
    )
    assert response.status_code == 200, response.text
    changed = [
        e for e in entries(fresh, hook["id"]) if e.action_type == "alert_hook_update"
    ]
    assert len(changed) == 1
    assert json.loads(changed[0].old_value) == {"tags": [one, two]}
    assert json.loads(changed[0].new_value) == {"tags": [two]}


def test_at_the_limits_the_create_entry_is_cut_and_a_tags_change_is_kept(
    client, fresh, db_session, superuser
):
    """100 keys, 20 tags of 100 characters and a 100-character name are more
    than an entry stores: the create entry names its fields instead. A change
    of the 20 tags alone is stored whole, before and after."""
    flags = [make_flag(db_session) for _ in range(100)]
    tags = [f"{i:02d}" + "t" * 98 for i in range(20)]
    name = (f"{P} limits " + "n" * 100)[:100]
    hook = create_hook(client, superuser, flags, tags=tags, name=name)
    assert len(hook["covered_flags"]) == 100 and hook["tags"] == tags
    (created,) = entries(fresh, hook["id"])
    assert json.loads(created.new_value) == {
        "truncated": True,
        "changed_fields": sorted(
            [
                "name",
                "environment",
                "flag_ids",
                "tags",
                "rollback_percentage",
                "is_active",
            ]
        ),
    }
    others = [f"{i:02d}" + "u" * 98 for i in range(20)]
    response = client.patch(
        f"{HOOKS}/{hook['id']}", json={"tags": others}, headers=auth(superuser)
    )
    assert response.status_code == 200, response.text
    (changed,) = [
        e for e in entries(fresh, hook["id"]) if e.action_type == "alert_hook_update"
    ]
    assert json.loads(changed.old_value) == {"tags": tags}
    assert json.loads(changed.new_value) == {"tags": others}


@pytest.mark.regression
def test_the_tags_reach_no_reason_flag_entry_message_or_log_line(
    client, fresh, db_session, superuser, switch, sent, caplog
):
    """A hook's tag is in its own entries and answers only. Flag tags take any
    text, Slack markup included; none of it reaches what an alert writes or
    sends."""
    caplog.set_level(logging.DEBUG)
    mark = f"tagmark{uuid.uuid4().hex[:12]}"
    tag = f"<!channel> {mark}"
    lowered = make_flag(db_session, percentage=50, tags=[tag])
    paused = make_flag(db_session, percentage=5, tags=[tag])
    make_schedule(db_session, lowered)
    make_schedule(db_session, paused)
    hook = create_hook(client, superuser, [], tags=[tag], percentage=10)
    response = send(client, hook, alert())
    assert response.status_code == 200, response.text
    assert {f["outcome"] for f in response.json()["flags"]} == {"rolled_back", "paused"}

    session = fresh()
    try:
        reasons = [
            r.trigger_reason
            for r in session.query(SafetyRollbackRecord).filter(
                SafetyRollbackRecord.feature_flag_id.in_([lowered.id, paused.id])
            )
        ]
    finally:
        session.close()
    flag_entries = entries(fresh, lowered.id) + entries(fresh, paused.id)
    assert {e.action_type for e in flag_entries} >= {
        "safety_rollback",
        "feature_flag_update",
    }
    written = {
        "reasons": json.dumps(reasons),
        "flag entries": json.dumps([e.to_dict() for e in flag_entries], default=str),
        "slack": json.dumps(sent.slack, default=str),
        "webhook": json.dumps(sent.webhook, default=str),
        "last_result": json.dumps(hook_row(fresh, hook["id"]).last_result),
        "logs": caplog.text,
    }
    assert reasons and sent.slack and sent.webhook
    assert [where for where, value in written.items() if mark in value] == []

    # Control: the hook's own create entry does hold the tag.
    (created,) = entries(fresh, hook["id"])
    assert json.loads(created.new_value)["tags"] == [tag]
