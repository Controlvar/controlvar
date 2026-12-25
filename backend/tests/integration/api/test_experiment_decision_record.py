"""Recording a decision on an experiment (#2598, beta), through the API
against a real database, read back with SQL.

``POST /api/v1/experiments/{experiment_id}/decision`` takes ``{"choice":
"ship" | "keep_control", "variant_id", "note"}`` and:

* stores the record in ``experiments.decision_record`` (the latest only) and
  writes one ``experiment_decision`` audit entry with it, in one transaction:
  the note as the entry's ``reason``, and the choice, the variant, the
  verdict, the variant it ships, the criteria, each reason's code and
  status, the engine version and ``computed_at`` as its ``new_value``;
* takes the verdict from the results route's own answer at that moment,
  through the same cache: a cached answer is the verdict recorded;
* changes nothing else: the experiment's status, its variants' traffic and
  the assignments are as they were;
* refuses a draft or an archived experiment (400), a ship target that is not
  one of the experiment's treatments (422 at ``variant_id``), and a body that
  is not valid (422); fails closed when the results cannot be computed (the
  results' own 500) or the entry cannot be written (500): nothing is stored
  and no entry is written;
* is admitted as complete and archive are (READ and UPDATE on experiments;
  ``test_experiment_access_by_role.py`` holds the four roles), here also a
  custom role with and without ``experiment (update)`` in the full profile.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

import pytest
from sqlalchemy import text

from backend.app.api import deps, experiment_cache
from backend.app.core.stats_engine import ENGINE_VERSION
from backend.app.models.experiment import ExperimentStatus
from backend.app.models.user import User, UserRole
from backend.app.schemas.decision_record import (
    DECISION_STATUS_REFUSED,
    SHIP_TARGET_IS_CONTROL,
    SHIP_TARGET_UNKNOWN,
)
from backend.app.services.analysis_service import AnalysisService
from backend.app.services.audit_service import AuditService
from backend.app.services.decision_record import audit_value
from backend.tests.integration.api.route_helpers import (
    SCHEMA,
    api_client,
    api_key,
    assign,
    auth,
    create_experiment,
    fake_results_cache,
    local_sign_in,
    make_user,
    start,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

EXPERIMENTS = "/api/v1/experiments"
CRITERIA = {"target_effect": None, "min_runtime_days": 7}
#: What the results answer when they cannot be computed.
RESULTS_FAILED = "Could not compute the experiment's results"


@pytest.fixture(autouse=True)
def _sign_in(monkeypatch):
    local_sign_in(monkeypatch)
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "CACHE_ENABLED", False)


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def developer(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="rd2598dev")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _running(client, owner, **fields) -> Dict[str, Any]:
    """An experiment created and started through the API, with its control's
    and its treatment's ids."""
    experiment = create_experiment(client, owner, **fields)
    start(client, experiment, owner)
    by_name = {v["name"]: v["id"] for v in experiment["variants"]}
    experiment["control_id"] = by_name["control"]
    experiment["treatment_id"] = by_name["treatment"]
    return experiment


def _decide(client, experiment_id, user, body=None, raw: Optional[str] = None):
    url = f"{EXPERIMENTS}/{experiment_id}/decision"
    if raw is not None:
        headers = {**auth(user), "Content-Type": "application/json"}
        return client.post(url, content=raw.encode("utf-8"), headers=headers)
    return client.post(url, json=body, headers=auth(user))


def _record(test_db, experiment_id: str) -> Optional[Dict[str, Any]]:
    with test_db.connect() as conn:
        return conn.execute(
            text(f"SELECT decision_record FROM {SCHEMA}.experiments WHERE id = :id"),
            {"id": experiment_id},
        ).scalar_one()


def _entries(test_db, experiment_id: str) -> List[Dict[str, Any]]:
    """The experiment's ``experiment_decision`` entries, oldest first."""
    with test_db.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT action_type, entity_type, entity_name, user_id, "
                    "reason, old_value, new_value FROM "
                    f"{SCHEMA}.audit_logs WHERE entity_id = :id AND "
                    "action_type = 'experiment_decision' ORDER BY timestamp"
                ),
                {"id": experiment_id},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _results(client, experiment_id, user) -> Dict[str, Any]:
    response = client.get(f"{EXPERIMENTS}/{experiment_id}/results", headers=auth(user))
    assert response.status_code == 200, response.text
    return response.json()


def _brief(reasons: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each reason as the audit entry keeps it."""
    return [
        {
            key: reason[key]
            for key in ("code", "status", "metric_id", "variant_id")
            if reason.get(key) is not None
        }
        for reason in reasons
    ]


def _state(test_db, experiment_id: str) -> Dict[str, Any]:
    """What recording must not change: the experiment's row but its record
    and updated_at, its variants, and its assignments."""
    with test_db.connect() as conn:
        row = (
            conn.execute(
                text(f"SELECT * FROM {SCHEMA}.experiments WHERE id = :id"),
                {"id": experiment_id},
            )
            .mappings()
            .one()
        )
        variants = conn.execute(
            text(
                "SELECT id, name, is_control, traffic_allocation, updated_at "
                f"FROM {SCHEMA}.variants WHERE experiment_id = :id ORDER BY id"
            ),
            {"id": experiment_id},
        ).all()
        assignments = conn.execute(
            text(
                "SELECT user_id, variant_id FROM "
                f"{SCHEMA}.assignments WHERE experiment_id = :id ORDER BY user_id"
            ),
            {"id": experiment_id},
        ).all()
    kept = {k: v for k, v in row.items() if k not in ("decision_record", "updated_at")}
    return {"row": kept, "variants": variants, "assignments": assignments}


def _set_status(test_db, experiment_id: str, status: ExperimentStatus) -> None:
    with test_db.begin() as conn:
        conn.execute(
            text(f"UPDATE {SCHEMA}.experiments SET status = :s WHERE id = :id"),
            {"s": status.name, "id": experiment_id},
        )


# ---------------------------------------------------------------------------
# What is recorded
# ---------------------------------------------------------------------------
def test_a_ship_is_stored_and_audited_with_the_verdict_the_results_answer(
    client, test_db, developer, monkeypatch
):
    """The record and its entry carry what ``GET .../results`` answered at
    that moment: the same cached answer, so the same verdict, reasons,
    criteria and ``computed_at``."""
    fake_results_cache(monkeypatch)
    experiment = _running(client, developer, decision_criteria=CRITERIA)
    shown = _results(client, experiment["id"], developer)
    decision = shown["summary"]["decision"]
    assert decision is not None and decision["reasons"], shown["summary"]

    response = _decide(
        client,
        experiment["id"],
        developer,
        {
            "choice": "ship",
            "variant_id": experiment["treatment_id"],
            "note": "Ship it: the lift is clear.",
        },
    )

    assert response.status_code == 200, response.text
    record = response.json()
    assert record["choice"] == "ship"
    assert record["variant_id"] == experiment["treatment_id"]
    assert record["note"] == "Ship it: the lift is clear."
    assert record["verdict"] == shown["summary"]["recommendation"]
    assert record["verdict_variant_id"] == decision["variant_id"]
    assert record["criteria"] == decision["criteria"] == CRITERIA
    assert record["reasons"] == decision["reasons"]
    assert record["computed_at"] == shown["computed_at"]
    assert record["engine_version"] == ENGINE_VERSION
    assert record["recorded_by"] == str(developer.id)
    assert _record(test_db, experiment["id"]) == record

    (entry,) = _entries(test_db, experiment["id"])
    assert entry["action_type"] == "experiment_decision"
    assert entry["entity_type"] == "experiment"
    assert entry["entity_name"] == experiment["name"]
    assert entry["user_id"] == developer.id
    assert entry["reason"] == "Ship it: the lift is clear."
    assert entry["old_value"] is None
    held = json.loads(entry["new_value"])
    assert held == {
        "choice": "ship",
        "variant_id": experiment["treatment_id"],
        "verdict": shown["summary"]["recommendation"],
        "verdict_variant_id": decision["variant_id"],
        "criteria": CRITERIA,
        "reasons": _brief(decision["reasons"]),
        "engine_version": ENGINE_VERSION,
        "computed_at": held["computed_at"],
    }
    assert held["verdict"] == "CONTINUE_TESTING", held
    assert held["computed_at"].replace("+00:00", "Z")[:19] == shown["computed_at"][:19]


def test_the_cached_answer_is_the_verdict_recorded(
    client, test_db, developer, monkeypatch
):
    """The verdict is read through the results' cache, as the page reads it:
    a cached answer that says INCONCLUSIVE is what is recorded, never a
    second computation."""
    fake = fake_results_cache(monkeypatch)
    experiment = _running(client, developer)
    _results(client, experiment["id"], developer)
    (key,) = [k for k in fake.store if k.startswith(f"results:{experiment['id']}:")]
    cached = json.loads(fake.store[key])
    assert cached["summary"]["recommendation"] != "INCONCLUSIVE"
    cached["summary"]["recommendation"] = "INCONCLUSIVE"
    fake.store[key] = json.dumps(cached).encode()

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 200, response.text
    assert response.json()["verdict"] == "INCONCLUSIVE"
    assert response.json()["computed_at"] == cached["computed_at"]
    assert json.loads(_entries(test_db, experiment["id"])[0]["new_value"])[
        "verdict"
    ] == ("INCONCLUSIVE")


def test_without_criteria_the_record_has_no_criteria_and_no_reasons(
    client, test_db, developer
):
    experiment = _running(client, developer)

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 200, response.text
    record = response.json()
    assert (record["choice"], record["variant_id"], record["note"]) == (
        "keep_control",
        None,
        None,
    )
    assert record["criteria"] is None and record["reasons"] == []
    assert (
        record["verdict"]
        == _results(client, experiment["id"], developer)["summary"]["recommendation"]
    )
    (entry,) = _entries(test_db, experiment["id"])
    assert entry["reason"] is None
    held = json.loads(entry["new_value"])
    assert (held["criteria"], held["reasons"]) == (None, [])
    assert held["verdict"] == record["verdict"]


def test_a_second_decision_replaces_the_first_and_each_is_audited(
    client, test_db, developer
):
    experiment = _running(client, developer)
    first = _decide(
        client,
        experiment["id"],
        developer,
        {"choice": "ship", "variant_id": experiment["treatment_id"]},
    )
    second = _decide(
        client, experiment["id"], developer, {"choice": "keep_control", "note": "no"}
    )

    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert _record(test_db, experiment["id"]) == second.json()
    entries = _entries(test_db, experiment["id"])
    assert [json.loads(e["new_value"])["choice"] for e in entries] == [
        "ship",
        "keep_control",
    ]
    assert [e["reason"] for e in entries] == [None, "no"]


@pytest.mark.parametrize(
    "status", [ExperimentStatus.PAUSED, ExperimentStatus.COMPLETED]
)
def test_a_paused_or_completed_experiment_takes_a_decision(
    client, test_db, developer, status
):
    experiment = _running(client, developer)
    _set_status(test_db, experiment["id"], status)

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 200, response.text
    assert _record(test_db, experiment["id"])["choice"] == "keep_control"


def test_recording_changes_no_status_no_traffic_and_no_assignment(
    client, test_db, developer
):
    """Only the record (and the row's updated_at) changes: not the status,
    the dates, the variants' traffic or who is assigned; a user assigned
    before keeps their variant, and a new user is assigned as before."""
    sdk = api_key(client, developer)
    experiment = _running(client, developer)
    before_user = assign(client, sdk, experiment["key"], "rd2598-before")
    before = _state(test_db, experiment["id"])

    response = _decide(
        client,
        experiment["id"],
        developer,
        {"choice": "ship", "variant_id": experiment["treatment_id"]},
    )

    assert response.status_code == 200, response.text
    assert _state(test_db, experiment["id"]) == before
    assert before["row"]["status"] == "ACTIVE"
    assert len(before["assignments"]) == 1
    again = assign(client, sdk, experiment["key"], "rd2598-before")
    assert again["variant_id"] == before_user["variant_id"]
    assert assign(client, sdk, experiment["key"], "rd2598-after")["assigned"] is True


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "status",
    [ExperimentStatus.DRAFT, ExperimentStatus.ARCHIVED],
    ids=["draft", "archived"],
)
def test_a_draft_or_archived_experiment_is_refused(client, test_db, developer, status):
    experiment = create_experiment(client, developer)
    _set_status(test_db, experiment["id"], status)

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == DECISION_STATUS_REFUSED.format(
        status=status.value
    )
    assert _record(test_db, experiment["id"]) is None
    assert _entries(test_db, experiment["id"]) == []


def test_a_ship_target_that_is_not_a_treatment_is_refused(client, test_db, developer):
    """The control, a variant of another experiment and an id that is no
    variant each answer 422 at variant_id, and nothing is stored."""
    experiment = _running(client, developer)
    other = create_experiment(client, developer)
    cases = {
        experiment["control_id"]: SHIP_TARGET_IS_CONTROL,
        other["variants"][1]["id"]: SHIP_TARGET_UNKNOWN,
        str(uuid.uuid4()): SHIP_TARGET_UNKNOWN,
    }
    for variant_id, message in cases.items():
        response = _decide(
            client,
            experiment["id"],
            developer,
            {"choice": "ship", "variant_id": variant_id},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == [
            {"loc": ["body", "variant_id"], "msg": message, "type": "value_error"}
        ]
    assert _record(test_db, experiment["id"]) is None
    assert _entries(test_db, experiment["id"]) == []


def test_an_unknown_experiment_is_404(client, developer):
    response = _decide(client, uuid.uuid4(), developer, {"choice": "keep_control"})
    assert response.status_code == 404, response.text


#: Bodies the schema refuses, as raw JSON, and where each is refused.
REFUSED_BODIES = {
    "no-choice": ('{"note": "why"}', ["body", "choice"]),
    "unknown-choice": ('{"choice": "rollback"}', ["body", "choice"]),
    "unknown-key": ('{"choice": "keep_control", "reason": "x"}', ["body", "reason"]),
    "ship-without-variant": ('{"choice": "ship"}', ["body", "variant_id"]),
    "keep-control-with-variant": (
        '{"choice": "keep_control", "variant_id": "%s"}' % uuid.uuid4(),
        ["body", "variant_id"],
    ),
    "note-too-long": (
        json.dumps({"choice": "keep_control", "note": "x" * 1001}),
        ["body", "note"],
    ),
    "note-with-nul": (
        '{"choice": "keep_control", "note": "a\\u0000b"}',
        ["body", "note"],
    ),
    "note-with-lone-surrogate": (
        '{"choice": "keep_control", "note": "a\\ud800b"}',
        ["body", "note"],
    ),
    "not-an-object": ("[]", ["body"]),
}


@pytest.mark.parametrize("name", list(REFUSED_BODIES))
def test_a_body_the_schema_refuses_answers_422_and_stores_nothing(
    client, test_db, developer, name
):
    experiment = _running(client, developer)
    raw, loc = REFUSED_BODIES[name]

    response = _decide(client, experiment["id"], developer, raw=raw)

    assert response.status_code == 422, response.text
    assert [error["loc"] for error in response.json()["detail"]] == [loc]
    assert _record(test_db, experiment["id"]) is None
    assert _entries(test_db, experiment["id"]) == []


@pytest.mark.parametrize(
    "unstorable", ["a\\u0000b", "a\\ud800b"], ids=["nul", "surrogate"]
)
def test_unstorable_note_is_refused_with_the_fixed_message(
    client, developer, unstorable
):
    """NUL and an unpaired surrogate are refused by the schema, before the
    database sees them, with a message that never repeats the note."""
    experiment = _running(client, developer)
    raw = '{"choice": "keep_control", "note": "%s"}' % unstorable

    response = _decide(client, experiment["id"], developer, raw=raw)

    assert response.status_code == 422, response.text
    (error,) = response.json()["detail"]
    assert error["msg"] == (
        "Value error, note must not contain NUL or unpaired surrogate characters"
    )


def test_a_note_of_1000_characters_is_kept_whole(client, test_db, developer):
    experiment = _running(client, developer)
    note = "é" * 999 + "x"

    response = _decide(
        client, experiment["id"], developer, {"choice": "keep_control", "note": note}
    )

    assert response.status_code == 200, response.text
    assert _record(test_db, experiment["id"])["note"] == note
    assert _entries(test_db, experiment["id"])[0]["reason"] == note


# ---------------------------------------------------------------------------
# Failing closed
# ---------------------------------------------------------------------------
def test_results_that_cannot_be_computed_record_nothing(
    client, test_db, developer, monkeypatch
):
    """The results' own fixed 500, and no record and no entry: a decision is
    never stored without the verdict of its moment."""
    experiment = _running(client, developer)

    def boom(*args, **kwargs):
        raise RuntimeError("rd2598-marker results failed")

    monkeypatch.setattr(AnalysisService, "get_experiment_results", boom)

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 500, response.text
    assert response.json()["detail"].startswith(RESULTS_FAILED)
    assert "rd2598-marker" not in response.text
    assert _record(test_db, experiment["id"]) is None
    assert _entries(test_db, experiment["id"]) == []


def test_an_entry_that_cannot_be_written_keeps_no_record(
    client, test_db, developer, monkeypatch
):
    """The record and its entry are written together: an entry refused
    leaves no record, and the answer is a fixed 500."""
    experiment = _running(client, developer)

    def boom(*args, **kwargs):
        raise RuntimeError("rd2598-marker audit refused")

    monkeypatch.setattr(AuditService, "record", staticmethod(boom))

    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})

    assert response.status_code == 500, response.text
    assert response.json()["detail"].startswith("Could not record the decision")
    assert "rd2598-marker" not in response.text
    assert _record(test_db, experiment["id"]) is None


# ---------------------------------------------------------------------------
# The experiment cache
# ---------------------------------------------------------------------------
class _AsyncRedis:
    """The calls the experiment cache's invalidation makes, on a dict."""

    def __init__(self, store: Dict[str, str]) -> None:
        self.store = store

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self.store.pop(key, None)

    async def scan_iter(self, match: str):
        prefix = match.rstrip("*")
        for key in list(self.store):
            if key.startswith(prefix):
                yield key


def test_a_decision_drops_the_experiments_cached_detail(client, developer):
    """The write moves the row's updated_at, so the cached detail goes."""
    from backend.app.main import app

    experiment = _running(client, developer)
    detail = experiment_cache.experiment_detail_cache_key(experiment["id"])
    store = {detail: "{}", "experiments:list": "[]", "other": "1"}

    async def cache_on():
        return deps.CacheControl(enabled=True, redis=_AsyncRedis(store))

    app.dependency_overrides[deps.get_cache_control] = cache_on
    try:
        response = _decide(
            client, experiment["id"], developer, {"choice": "keep_control"}
        )
    finally:
        app.dependency_overrides.pop(deps.get_cache_control, None)

    assert response.status_code == 200, response.text
    assert store == {"other": "1"}


# ---------------------------------------------------------------------------
# A custom role (full profile)
# ---------------------------------------------------------------------------
def _role_less_user_with(db_session, actions: List[str]) -> User:
    """A user with no base role and a custom role holding experiment
    *actions*, written as the modules' own RBAC tests write one."""
    user = make_user(db_session, UserRole.VIEWER, tag="rd2598custom")
    db_session.execute(
        text(f"UPDATE {SCHEMA}.users SET role = NULL WHERE id = :id"), {"id": user.id}
    )
    role_id = uuid.uuid4()
    db_session.execute(
        text(
            f"INSERT INTO {SCHEMA}.custom_roles (id, name, description, "
            "is_system_role, permissions, created_at, updated_at) VALUES (:id, "
            ":name, NULL, false, CAST(:perms AS jsonb), now(), now())"
        ),
        {
            "id": role_id,
            "name": f"rd2598-{uuid.uuid4().hex[:10]}",
            "perms": json.dumps([{"resource": "experiment", "actions": actions}]),
        },
    )
    db_session.execute(
        text(
            f"INSERT INTO {SCHEMA}.user_custom_roles (id, user_id, role_id, "
            "assigned_at, activated_at, created_at, updated_at) VALUES (:id, "
            ":user, :role, now(), now(), now(), now())"
        ),
        {"id": uuid.uuid4(), "user": user.id, "role": role_id},
    )
    db_session.commit()
    db_session.refresh(user)
    assert user.role is None
    return user


@pytest.mark.modules
@pytest.mark.parametrize(
    ("actions", "expected"),
    [(["read", "update"], 200), (["read"], 403)],
    ids=["with-update", "without-update"],
)
def test_a_custom_role_records_a_decision_only_with_update(
    client, test_db, db_session, developer, actions, expected
):
    experiment = _running(client, developer)
    caller = _role_less_user_with(db_session, actions)

    response = _decide(client, experiment["id"], caller, {"choice": "keep_control"})

    assert response.status_code == expected, response.text
    stored = _record(test_db, experiment["id"])
    if expected == 200:
        assert stored["recorded_by"] == str(caller.id)
        assert _entries(test_db, experiment["id"])[0]["user_id"] == caller.id
    else:
        assert response.json()["detail"] == (
            "You don't have permission to update experiments"
        )
        assert stored is None and _entries(test_db, experiment["id"]) == []


def test_the_audit_log_lists_the_entry_by_its_action_type(client, developer):
    """``GET /api/v1/audit-logs/`` takes ``action_type=experiment_decision``,
    which it refused with 400 before the action existed, and lists the entry
    with its note as the reason."""
    experiment = _running(client, developer)
    recorded = _decide(
        client, experiment["id"], developer, {"choice": "keep_control", "note": "why"}
    )
    assert recorded.status_code == 200, recorded.text

    response = client.get(
        "/api/v1/audit-logs/",
        params={"action_type": "experiment_decision", "entity_id": experiment["id"]},
        headers=auth(developer),
    )

    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert (item["action_type"], item["entity_type"]) == (
        "experiment_decision",
        "experiment",
    )
    assert item["reason"] == "why"
    assert json.loads(item["new_value"])["verdict"] == recorded.json()["verdict"]


def test_the_audit_value_of_the_answer_is_the_entry(client, test_db, developer):
    """The entry's new_value is ``audit_value`` of the record answered."""
    from backend.app.schemas.decision_record import DecisionRecord

    experiment = _running(client, developer, decision_criteria=CRITERIA)
    response = _decide(client, experiment["id"], developer, {"choice": "keep_control"})
    assert response.status_code == 200, response.text
    expected = audit_value(DecisionRecord.model_validate(response.json()))
    (entry,) = _entries(test_db, experiment["id"])
    assert json.loads(entry["new_value"]) == expected
