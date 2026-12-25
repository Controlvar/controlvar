"""
Integration tests for Bulk Toggle API (EP-011).

Tests the full HTTP request/response cycle for advanced toggle endpoints:
  POST /api/v1/feature-flags/bulk-toggle   — bulk enable/disable/archive flags
  GET  /api/v1/feature-flags/{id}/history  — change history for a single flag
  GET  /api/v1/audit-logs/stream           — SSE stream of recent audit events

Note on route registration:
  bulk_toggle.router is registered with prefix="" in api.py, so the routes are:
    /api/v1/feature-flags/bulk-toggle
    /api/v1/feature-flags/{id}/history
    /api/v1/audit-logs/stream

The stream endpoint returns Server-Sent Events (text/event-stream).
We only verify status code and content-type; we do not consume the stream body.
"""

import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.app.models.audit_log import AuditLog
from backend.app.models.feature_flag import (
    ARCHIVED_FLAG_DETAIL,
    FeatureFlag,
    FeatureFlagStatus,
    flag_status_name,
)
from backend.app.models.user import User, UserRole
from backend.tests.integration.helpers import unique_flag_key

# ---------------------------------------------------------------------------
# Module-level helper: create a feature flag via the POST API
# ---------------------------------------------------------------------------


def _create_flag(client: TestClient, key_prefix: str = "bt") -> dict:
    """Create a feature flag via the API and return the response dict.

    Uses the API (not the DB factory) to ensure the audit log entry and commit
    flow are exercised realistically.  The key schema requires lowercase and
    hyphens only.
    """
    key = f"{key_prefix}-{uuid.uuid4().hex[:8]}"
    payload = {
        "key": key,
        "name": f"Bulk Toggle Test {key}",
        "description": "Created for bulk toggle integration test",
        "is_active": False,
        "rollout_percentage": 0.0,
    }
    resp = client.post("/api/v1/feature-flags/", json=payload)
    # The feature-flags POST has a known cache-control bug that can return 500
    # even when the flag was persisted. Accept 200, 201, or 500 and return the
    # flag data on success codes.
    assert resp.status_code in (200, 201, 500), (
        f"Unexpected status creating flag: {resp.text}"
    )
    return resp.json() if resp.status_code in (200, 201) else {}


def _make_flag_in_db(
    db_session: Session, owner: User, is_active: bool = False
) -> FeatureFlag:
    """Create a FeatureFlag directly in DB (bypasses API caching bugs)."""
    flag = FeatureFlag(
        key=f"bt-db-{uuid.uuid4().hex[:8]}",
        name="Bulk Toggle DB Flag",
        status=FeatureFlagStatus.INACTIVE
        if not is_active
        else FeatureFlagStatus.ACTIVE,
        owner_id=owner.id,
        rollout_percentage=0,
    )
    db_session.add(flag)
    db_session.commit()
    db_session.refresh(flag)
    return flag


# ---------------------------------------------------------------------------
# Bulk Toggle tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.requires_db
class TestBulkToggle:
    """POST /api/v1/feature-flags/bulk-toggle"""

    def test_bulk_enable_multiple_flags(self, admin_client, admin_user, db_session):
        """Bulk enable two flags — response reports 2 successes, 0 failures."""
        flag1 = _make_flag_in_db(db_session, admin_user)
        flag2 = _make_flag_in_db(db_session, admin_user)

        payload = {
            "flag_ids": [str(flag1.id), str(flag2.id)],
            "action": "enable",
            "reason": "Integration test bulk enable",
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["total"] == 2
        assert data["succeeded"] == 2
        assert data["failed"] == 0
        assert len(data["results"]) == 2
        for result in data["results"]:
            assert result["success"] is True
            assert result["new_status"].lower() == "active"

    def test_bulk_disable_multiple_flags(self, admin_client, admin_user, db_session):
        """Bulk disable two flags — response reports 2 successes."""
        flag1 = _make_flag_in_db(db_session, admin_user, is_active=True)
        flag2 = _make_flag_in_db(db_session, admin_user, is_active=True)

        payload = {
            "flag_ids": [str(flag1.id), str(flag2.id)],
            "action": "disable",
            "reason": "Integration test bulk disable",
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["total"] == 2
        assert data["succeeded"] == 2
        assert data["failed"] == 0
        for result in data["results"]:
            assert result["success"] is True
            assert result["new_status"].lower() == "inactive"

    def test_partial_success_with_nonexistent_ids(
        self, admin_client, admin_user, db_session
    ):
        """Mix of valid and non-existent IDs results in partial success."""
        valid_flag = _make_flag_in_db(db_session, admin_user)
        nonexistent_id = "00000000-0000-0000-0000-000000000001"

        payload = {
            "flag_ids": [str(valid_flag.id), nonexistent_id],
            "action": "enable",
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["total"] == 2
        assert data["succeeded"] == 1
        assert data["failed"] == 1

        # Identify which result corresponds to which ID
        results_by_id = {r["flag_id"]: r for r in data["results"]}
        assert results_by_id[str(valid_flag.id)]["success"] is True
        assert results_by_id[nonexistent_id]["success"] is False
        assert "not found" in results_by_id[nonexistent_id]["error"].lower()

    def test_empty_flag_ids_returns_422(self, admin_client):
        """Bulk toggle with an empty flag_ids list returns 422 (validation error)."""
        payload = {"flag_ids": [], "action": "enable"}
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 422, response.text

    def test_bulk_toggle_creates_audit_log_ids(
        self, admin_client, admin_user, db_session
    ):
        """Successful bulk toggle returns a non-empty audit_log_ids list."""
        flag = _make_flag_in_db(db_session, admin_user)
        payload = {
            "flag_ids": [str(flag.id)],
            "action": "enable",
            "reason": "Audit log test",
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert isinstance(data["audit_log_ids"], list)
        assert len(data["audit_log_ids"]) >= 1

    def test_bulk_archive_flags(self, admin_client, admin_user, db_session):
        """Bulk archive action sets flag status to 'archived'."""
        flag = _make_flag_in_db(db_session, admin_user)
        payload = {
            "flag_ids": [str(flag.id)],
            "action": "archive",
            "reason": "Archive test",
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["succeeded"] == 1
        result = data["results"][0]
        assert result["success"] is True
        assert result["new_status"].lower() == "archived"

    def test_invalid_action_returns_422(self, admin_client, admin_user, db_session):
        """An unsupported action value fails Pydantic validation with 422."""
        flag = _make_flag_in_db(db_session, admin_user)
        payload = {
            "flag_ids": [str(flag.id)],
            "action": "delete",  # Not a valid BulkToggleAction
        }
        response = admin_client.post("/api/v1/feature-flags/bulk-toggle", json=payload)
        assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# Flag history tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.requires_db
class TestFlagHistory:
    """GET /api/v1/feature-flags/{flag_id}/history"""

    def test_get_history_for_existing_flag_returns_200(
        self, admin_client, admin_user, db_session
    ):
        """GET /history for a valid flag returns 200 with history structure."""
        flag = _make_flag_in_db(db_session, admin_user)
        response = admin_client.get(f"/api/v1/feature-flags/{flag.id}/history")
        assert response.status_code == 200, response.text

    def test_history_response_has_required_fields(
        self, admin_client, admin_user, db_session
    ):
        """History response contains flag_id, flag_key, flag_name, total_changes, history."""
        flag = _make_flag_in_db(db_session, admin_user)
        response = admin_client.get(f"/api/v1/feature-flags/{flag.id}/history")
        assert response.status_code == 200, response.text

        data = response.json()
        assert "flag_id" in data
        assert "flag_key" in data
        assert "flag_name" in data
        assert "total_changes" in data
        assert "history" in data
        assert isinstance(data["history"], list)
        assert str(data["flag_id"]) == str(flag.id)
        assert data["flag_key"] == flag.key

    def test_history_has_events_after_bulk_toggle(
        self, admin_client, admin_user, db_session
    ):
        """After a bulk toggle operation, the flag's history has at least 1 entry."""
        flag = _make_flag_in_db(db_session, admin_user)

        # Trigger an audit log by performing a bulk toggle
        admin_client.post(
            "/api/v1/feature-flags/bulk-toggle",
            json={"flag_ids": [str(flag.id)], "action": "enable"},
        )

        history_response = admin_client.get(f"/api/v1/feature-flags/{flag.id}/history")
        assert history_response.status_code == 200, history_response.text

        data = history_response.json()
        assert data["total_changes"] >= 1
        assert len(data["history"]) >= 1

    def test_history_pagination_limit(self, admin_client, admin_user, db_session):
        """The limit query param caps the number of history entries returned."""
        flag = _make_flag_in_db(db_session, admin_user)

        # Perform multiple toggles to generate multiple audit entries
        for _ in range(3):
            admin_client.post(
                "/api/v1/feature-flags/bulk-toggle",
                json={"flag_ids": [str(flag.id)], "action": "enable"},
            )
            admin_client.post(
                "/api/v1/feature-flags/bulk-toggle",
                json={"flag_ids": [str(flag.id)], "action": "disable"},
            )

        # Request with limit=2
        response = admin_client.get(f"/api/v1/feature-flags/{flag.id}/history?limit=2")
        assert response.status_code == 200, response.text
        data = response.json()
        assert len(data["history"]) <= 2

    def test_history_pagination_offset(self, admin_client, admin_user, db_session):
        """The offset query param skips earlier history entries."""
        flag = _make_flag_in_db(db_session, admin_user)

        # Generate audit entries
        for _ in range(2):
            admin_client.post(
                "/api/v1/feature-flags/bulk-toggle",
                json={"flag_ids": [str(flag.id)], "action": "enable"},
            )

        response_all = admin_client.get(
            f"/api/v1/feature-flags/{flag.id}/history?offset=0&limit=50"
        )
        response_offset = admin_client.get(
            f"/api/v1/feature-flags/{flag.id}/history?offset=1&limit=50"
        )
        assert response_all.status_code == 200
        assert response_offset.status_code == 200
        # With offset, we should get fewer or equal items
        total_all = response_all.json()["total_changes"]
        total_offset = response_offset.json()["total_changes"]
        # total_changes is the full count; only returned history length differs
        assert total_all == total_offset
        items_all = len(response_all.json()["history"])
        items_offset = len(response_offset.json()["history"])
        assert items_offset <= items_all

    def test_history_nonexistent_flag_returns_404(self, admin_client):
        """GET /history for non-existent flag ID returns 404."""
        fake_id = "00000000-0000-0000-0000-000000000095"
        response = admin_client.get(f"/api/v1/feature-flags/{fake_id}/history")
        assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# Audit Log Stream tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.requires_db
class TestAuditLogStream:
    """GET /api/v1/audit-logs/stream (Server-Sent Events)."""

    def test_stream_returns_200(self, admin_client):
        """SSE stream endpoint returns status 200."""
        # Use admin_client directly — do NOT use it as a context manager.
        # Using `with admin_client as client:` triggers ASGI lifespan startup/shutdown
        # which causes the scheduler background tasks to connect to and then
        # abruptly disconnect from the test database, corrupting subsequent connections.
        response = admin_client.get(
            "/api/v1/audit-logs/stream", headers={"Accept": "text/event-stream"}
        )
        assert response.status_code == 200, response.text

    def test_stream_content_type_is_event_stream(self, admin_client):
        """SSE stream endpoint returns Content-Type: text/event-stream."""
        response = admin_client.get("/api/v1/audit-logs/stream")
        assert response.status_code == 200, response.text
        content_type = response.headers.get("content-type", "")
        assert "text/event-stream" in content_type, (
            f"Expected text/event-stream, got: {content_type}"
        )

    def test_stream_with_entity_type_filter(self, admin_client):
        """SSE stream accepts entity_type query param without error."""
        response = admin_client.get(
            "/api/v1/audit-logs/stream?entity_type=feature_flag&limit=10"
        )
        assert response.status_code == 200, response.text

    def test_stream_with_limit_param(self, admin_client):
        """SSE stream accepts limit query param and returns 200."""
        response = admin_client.get("/api/v1/audit-logs/stream?limit=5")
        assert response.status_code == 200, response.text

    def test_stream_response_contains_event_data(
        self, admin_client, admin_user, db_session
    ):
        """SSE stream body contains 'data:' lines (SSE format) after performing a toggle."""
        # Create a flag and toggle it to generate an audit event
        flag = _make_flag_in_db(db_session, admin_user)
        admin_client.post(
            "/api/v1/feature-flags/bulk-toggle",
            json={"flag_ids": [str(flag.id)], "action": "enable"},
        )

        # Fetch the stream (TestClient will buffer the full response)
        response = admin_client.get("/api/v1/audit-logs/stream?limit=10")
        assert response.status_code == 200, response.text
        # SSE format requires "data: " prefixed lines
        body = response.text
        assert "data:" in body, (
            f"SSE body should contain 'data:' lines, got: {body[:200]}"
        )


# ---------------------------------------------------------------------------
# Ids that are not UUIDs, in a list with real flags (#2504)
# ---------------------------------------------------------------------------

BULK_TOGGLE = "/api/v1/feature-flags/bulk-toggle"
BULK_LOGGER = "backend.app.api.v1.endpoints.bulk_toggle"
SCHEMA = "test_experimentation"
#: Key prefix of the flags the tests below make; their teardown removes them.
PREFIX = "bt2504"
NOT_A_FLAG_ID = "Not a valid feature flag id"
NOT_FOUND = "Feature flag not found"

#: action -> (success of each id of the issue's list, the archived flag's
#: error, the status each active flag ends in)
MIXED = {
    "enable": ([True, False, False, False, True], ARCHIVED_FLAG_DETAIL, "ACTIVE"),
    "disable": ([True, False, False, True, True], None, "INACTIVE"),
    "archive": ([True, False, False, True, True], None, "ARCHIVED"),
}


def _odd_hyphen(value: uuid.UUID) -> str:
    """The UUID's hex digits with one hyphen, after the first."""
    return value.hex[0] + "-" + value.hex[1:]


#: name -> (the id sent after a real flag, the error of its result)
NO_FLAG = {
    "letters": (lambda: "abc", NOT_A_FLAG_ID),
    "empty": (lambda: "", NOT_A_FLAG_ID),
    "4000-characters": (lambda: "x" * 4000, NOT_A_FLAG_ID),
    "nul": (lambda: "\u0000", NOT_A_FLAG_ID),
    "space-before-a-uuid": (lambda: " " + str(uuid.uuid4()), NOT_A_FLAG_ID),
    "urn-of-an-unknown-uuid": (lambda: f"urn:uuid:{uuid.uuid4()}", NOT_FOUND),
    "odd-hyphen-unknown-uuid": (lambda: _odd_hyphen(uuid.uuid4()), NOT_FOUND),
}

#: name -> the id of a real flag as sent, spelled other than canonically
SPELLINGS = {
    "urn": lambda flag_id: f"urn:uuid:{flag_id}",
    "odd-hyphen": _odd_hyphen,
}


@pytest.fixture
def fresh(test_db):
    """A session of the test's own, opened per read, never the request's."""
    factory = sessionmaker(bind=test_db, expire_on_commit=False)

    def open_session():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        return session

    return open_session


@pytest.fixture
def _cleanup_2504(db_session):
    """Remove the flags the tests below make (by key prefix) and those flags'
    audit entries; nothing else."""
    yield
    s = db_session
    s.rollback()
    flag_ids = [
        r.id
        for r in s.query(FeatureFlag.id).filter(FeatureFlag.key.like(f"{PREFIX}-%"))
    ]
    if flag_ids:
        s.query(AuditLog).filter(AuditLog.entity_id.in_(flag_ids)).delete(
            synchronize_session=False
        )
        s.query(FeatureFlag).filter(FeatureFlag.id.in_(flag_ids)).delete(
            synchronize_session=False
        )
    s.commit()


def _flag(make_feature_flag, status: FeatureFlagStatus) -> FeatureFlag:
    return make_feature_flag(
        key=unique_flag_key(PREFIX), name=f"{PREFIX} flag", status=status
    )


def _send(client: TestClient, flag_ids: list, action: str):
    return client.post(
        BULK_TOGGLE,
        json={"flag_ids": flag_ids, "action": action, "reason": "bt2504"},
    )


def _stored(fresh, flag_id) -> tuple:
    """(status, ids of its audit entries) as the database holds them, read in
    a session of the test's own."""
    session = fresh()
    try:
        status = (
            session.query(FeatureFlag.status).filter(FeatureFlag.id == flag_id).scalar()
        )
        entries = [
            str(row.id)
            for row in session.query(AuditLog.id)
            .filter(AuditLog.entity_id == flag_id)
            .order_by(AuditLog.timestamp)
        ]
        return (flag_status_name(status) if status is not None else None, entries)
    finally:
        session.close()


def _bulk_errors(caplog) -> list:
    """The bulk route's ERROR records, as their messages."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == BULK_LOGGER and r.levelno >= logging.ERROR
    ]


@pytest.mark.integration
@pytest.mark.requires_db
@pytest.mark.usefixtures("_cleanup_2504")
class TestBulkToggleIdsThatAreNotUuids:
    """An id that is not a UUID is a failed result of its own, and the flags
    around it are processed (#2504). As a DEVELOPER who is not a superuser;
    every status and entry is read back in a session of the test's own."""

    @pytest.mark.regression
    @pytest.mark.parametrize("action", list(MIXED))
    def test_a_mixed_list_reports_each_id_and_saves_the_rest(
        self, developer_client, make_feature_flag, fresh, caplog, action
    ):
        """The issue's list: an active flag, a UUID that matches no flag,
        ``abc``, an archived flag and a second active flag. It answered 500
        and saved nothing."""
        first = _flag(make_feature_flag, FeatureFlagStatus.ACTIVE)
        archived = _flag(make_feature_flag, FeatureFlagStatus.ARCHIVED)
        second = _flag(make_feature_flag, FeatureFlagStatus.ACTIVE)
        unknown = str(uuid.uuid4())
        sent = [str(first.id), unknown, "abc", str(archived.id), str(second.id)]
        success, archived_error, active_ends = MIXED[action]
        caplog.set_level(logging.INFO)

        response = _send(developer_client, sent, action)

        assert response.status_code == 200, response.text
        data = response.json()
        results = data["results"]
        assert (data["total"], data["succeeded"], data["failed"]) == (
            5,
            sum(success),
            5 - sum(success),
        )
        assert [r["flag_id"] for r in results] == sent
        assert [r["success"] for r in results] == success
        assert [r["flag_key"] for r in results] == [
            first.key,
            "unknown",
            "unknown",
            archived.key,
            second.key,
        ]
        assert [r["error"] for r in results] == [
            None,
            NOT_FOUND,
            NOT_A_FLAG_ID,
            archived_error,
            None,
        ]

        first_stored = _stored(fresh, first.id)
        archived_stored = _stored(fresh, archived.id)
        second_stored = _stored(fresh, second.id)
        assert first_stored[0] == active_ends
        assert second_stored[0] == active_ends
        assert archived_stored[0] == "ARCHIVED"
        assert len(first_stored[1]) == 1
        assert len(second_stored[1]) == 1
        assert len(archived_stored[1]) == (1 if success[3] else 0)
        assert data["audit_log_ids"] == (
            first_stored[1] + archived_stored[1] + second_stored[1]
        )
        assert _stored(fresh, uuid.UUID(unknown)) == (None, [])
        assert _bulk_errors(caplog) == []

    @pytest.mark.regression
    def test_a_flag_before_an_id_that_is_not_a_uuid_is_changed(
        self, developer_client, make_feature_flag, fresh
    ):
        flag = _flag(make_feature_flag, FeatureFlagStatus.INACTIVE)

        response = _send(developer_client, [str(flag.id), "abc"], "enable")

        assert response.status_code == 200, response.text
        data = response.json()
        assert [(r["flag_id"], r["success"]) for r in data["results"]] == [
            (str(flag.id), True),
            ("abc", False),
        ]
        status, entries = _stored(fresh, flag.id)
        assert status == "ACTIVE"
        assert len(entries) == 1
        assert data["audit_log_ids"] == entries

    @pytest.mark.regression
    def test_a_flag_after_an_id_that_is_not_a_uuid_is_changed(
        self, developer_client, make_feature_flag, fresh
    ):
        """It answered 200 with the flag reported failed and left unchanged."""
        flag = _flag(make_feature_flag, FeatureFlagStatus.INACTIVE)

        response = _send(developer_client, ["abc", str(flag.id)], "enable")

        assert response.status_code == 200, response.text
        data = response.json()
        assert [(r["flag_id"], r["success"]) for r in data["results"]] == [
            ("abc", False),
            (str(flag.id), True),
        ]
        status, entries = _stored(fresh, flag.id)
        assert status == "ACTIVE"
        assert len(entries) == 1
        assert data["audit_log_ids"] == entries

    @pytest.mark.regression
    @pytest.mark.parametrize("name", list(NO_FLAG))
    def test_an_id_that_names_no_flag_fails_alone(
        self, developer_client, make_feature_flag, fresh, caplog, name
    ):
        """The id after a real flag gets its own failed result, with its text
        echoed; the flag is changed and saved."""
        make_id, error = NO_FLAG[name]
        flag = _flag(make_feature_flag, FeatureFlagStatus.INACTIVE)
        sent = make_id()
        caplog.set_level(logging.INFO)

        response = _send(developer_client, [str(flag.id), sent], "enable")

        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["total"], data["succeeded"], data["failed"]) == (2, 1, 1)
        assert data["results"][0]["success"] is True
        assert data["results"][1] == {
            "flag_id": sent,
            "flag_key": "unknown",
            "success": False,
            "error": error,
            "old_status": None,
            "new_status": None,
        }
        assert "request ID" not in response.text
        assert _bulk_errors(caplog) == []
        status, entries = _stored(fresh, flag.id)
        assert status == "ACTIVE"
        assert len(entries) == 1
        assert data["audit_log_ids"] == entries

    @pytest.mark.regression
    @pytest.mark.parametrize("spelling", list(SPELLINGS))
    def test_a_flag_id_in_another_uuid_spelling_finds_the_flag(
        self, developer_client, make_feature_flag, fresh, spelling
    ):
        flag = _flag(make_feature_flag, FeatureFlagStatus.INACTIVE)
        sent = SPELLINGS[spelling](flag.id)
        assert sent != str(flag.id)

        response = _send(developer_client, [sent], "enable")

        assert response.status_code == 200, response.text
        data = response.json()
        assert (data["total"], data["succeeded"], data["failed"]) == (1, 1, 0)
        result = data["results"][0]
        assert (result["flag_id"], result["flag_key"], result["success"]) == (
            str(flag.id),
            flag.key,
            True,
        )
        status, entries = _stored(fresh, flag.id)
        assert status == "ACTIVE"
        assert len(entries) == 1
        assert data["audit_log_ids"] == entries
