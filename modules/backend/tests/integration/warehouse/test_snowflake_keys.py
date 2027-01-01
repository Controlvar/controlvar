"""Snowflake connections: the platform generates the key pair and shows only
the public half; a regenerated key waits for a passing test."""

from __future__ import annotations

import base64
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from sqlalchemy import text

from modules.backend.app.api.v1.endpoints import warehouse_analysis as wa
from modules.backend.app.models.warehouse_connection import WarehouseConnection
from modules.backend.app.scripts.rotate_warehouse_credentials import rotate_all
from modules.backend.app.warehouse.snowflake import SnowflakeKey
from modules.backend.tests.integration.warehouse.conftest import WA

pytestmark = [pytest.mark.integration, pytest.mark.modules]

BODY = {
    "warehouse_type": "snowflake",
    "name": "Snow",
    "account": "MYORG-MYACCOUNT",
    "user": "CONTROLVAR_READER",
    "role": "ANALYSIS_READER",
    "warehouse": "ANALYSIS_WH",
}


def _private_forms(blob: bytes) -> list[str]:
    key = SnowflakeKey.from_blob(blob)
    pem = key._private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    middle = [line for line in pem.splitlines() if "-----" not in line][5]
    return [base64.b64encode(blob).decode()[:80], middle, blob.hex()[:80]]


def test_snowflake_key_pair_lifecycle(wh):
    wh.enabled = frozenset({"snowflake"})
    admin = wh.as_("ADMIN")
    created = admin.post(f"{WA}/connections", json=BODY)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["parameters"] == {
        "account": "MYORG-MYACCOUNT",
        "user": "CONTROLVAR_READER",
        "role": "ANALYSIS_READER",
        "warehouse": "ANALYSIS_WH",
    }
    assert body["worst_case_seconds_per_day"] == 20 * 11 * 300
    shown = body["public_key"]
    assert shown["statement"] == (
        f"ALTER USER CONTROLVAR_READER SET RSA_PUBLIC_KEY='{shown['public_key']}';"
    )
    assert shown["public_key_fingerprint"] == body["public_key_fingerprint"]
    assert shown["public_key_fingerprint"].startswith("SHA256:")

    row = wh.db.get(WarehouseConnection, uuid.UUID(body["id"]))
    first_blob = row.get_credentials()
    assert (
        SnowflakeKey.from_blob(first_blob).fingerprint == body["public_key_fingerprint"]
    )

    regenerated = admin.post(f"{WA}/connections/{body['id']}/regenerate-key")
    assert regenerated.status_code == 200, regenerated.text
    pending = regenerated.json()
    assert pending["credentials_status"] == "pending_key"
    assert pending["public_key_fingerprint"] == body["public_key_fingerprint"]
    assert pending["public_key"]["statement"].startswith(
        "ALTER USER CONTROLVAR_READER SET RSA_PUBLIC_KEY_2='"
    )
    new_fingerprint = pending["pending_public_key_fingerprint"]
    assert new_fingerprint == pending["public_key"]["public_key_fingerprint"]
    wh.db.expire_all()
    row = wh.db.get(WarehouseConnection, uuid.UUID(body["id"]))
    second_blob = row.get_credentials(pending=True)

    tested = admin.post(f"{WA}/connections/{body['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json()["promoted_pending_key"] is True
    # The test signed in with the pending key, not the current one.
    assert wh.specs[-1].credential == second_blob
    after = admin.get(f"{WA}/connections/{body['id']}").json()
    assert after["credentials_status"] == "ok"
    assert after["public_key_fingerprint"] == new_fingerprint
    assert after["pending_public_key_fingerprint"] is None

    # The next key goes back into the first slot.
    third = admin.post(f"{WA}/connections/{body['id']}/regenerate-key").json()
    assert third["public_key"]["statement"].startswith(
        "ALTER USER CONTROLVAR_READER SET RSA_PUBLIC_KEY='"
    )

    # No response carried a private key, in any of its encodings.
    text = "\n".join(r.text for r in (created, regenerated, tested))
    text += str(after) + str(third)
    for blob in (first_blob, second_blob):
        for form in _private_forms(blob):
            assert form not in text


def test_a_failed_test_keeps_the_current_key(wh):
    from modules.backend.app.warehouse.errors import WarehouseError, WarehouseErrorCode

    wh.enabled = frozenset({"snowflake"})
    admin = wh.as_("ADMIN")
    body = admin.post(f"{WA}/connections", json=BODY).json()
    admin.post(f"{WA}/connections/{body['id']}/regenerate-key")
    wh.fail_with = WarehouseError(WarehouseErrorCode.AUTH_FAILED, warehouse="snowflake")
    tested = admin.post(f"{WA}/connections/{body['id']}/test")
    assert tested.status_code == 502
    assert tested.json()["detail"]["code"] == "auth_failed"
    after = admin.get(f"{WA}/connections/{body['id']}").json()
    assert after["credentials_status"] == "pending_key"
    assert after["public_key_fingerprint"] == body["public_key_fingerprint"]


CHANGED = {
    "code": "connection_changed",
    "message": "The connection changed while it was being tested. Test it again.",
}


def _waiting_key(wh):
    """A saved Snowflake warehouse with a new key waiting; the client, the
    URL and what ``regenerate-key`` answered."""
    wh.enabled = frozenset({"snowflake"})
    admin = wh.as_("ADMIN")
    created = admin.post(f"{WA}/connections", json=BODY).json()
    url = f"{WA}/connections/{created['id']}"
    return admin, url, admin.post(f"{url}/regenerate-key").json()


def _stored_keys(wh, url):
    """The fingerprints of the two stored keys themselves."""
    wh.db.expire_all()
    row = wh.db.get(WarehouseConnection, uuid.UUID(url.rsplit("/", 1)[1]))
    blobs = (row.get_credentials(), row.get_credentials(pending=True))
    return tuple(b and SnowflakeKey.from_blob(b).fingerprint for b in blobs)


def _audit_rows(wh, url):
    """The audit log of one saved Snowflake warehouse, oldest first."""
    return wh.db.execute(
        text(
            "SELECT action, old_value, new_value FROM test_experimentation.audit_events_v2 "
            "WHERE resource_type = 'warehouse_connection' AND resource_id = :id "
            "ORDER BY timestamp"
        ),
        {"id": url.rsplit("/", 1)[1]},
    ).all()


def _audit_actions(wh, url):
    return [row.action for row in _audit_rows(wh, url)]


@pytest.mark.regression
@pytest.mark.parametrize(
    "change",
    [{"warehouse": "OTHER_WH"}, {"query_timeout_seconds": 60}],
    ids=["warehouse", "timeout"],
)
def test_changed_settings_are_kept_and_the_test_saves_nothing(wh, change):
    """#2775: the test stored the settings it had loaded over the change."""
    admin, url, new = _waiting_key(wh)
    tested, edit = wh.while_it_reads_the_warehouse(
        lambda: admin.post(f"{url}/test"),
        lambda: admin.put(url, json={**BODY, **change}),
    )
    assert edit.status_code == 200, edit.text
    assert tested.status_code == 409, tested.text
    assert tested.json()["detail"] == CHANGED
    stored = admin.get(url).json()
    assert stored == edit.json()
    assert stored["credentials_status"] == "pending_key"
    # Testing again uses the new settings, and makes the key current.
    again = admin.post(f"{url}/test")
    assert again.json()["promoted_pending_key"] is True
    assert wh.specs[-1].parameters["warehouse"] == stored["parameters"]["warehouse"]
    assert _stored_keys(wh, url) == (new["pending_public_key_fingerprint"], None)


@pytest.mark.regression
def test_a_second_new_key_is_kept_and_the_test_saves_nothing(wh):
    """#2775: the key shown to the user last was dropped for the one before."""
    admin, url, first = _waiting_key(wh)
    tested, second = wh.while_it_reads_the_warehouse(
        lambda: admin.post(f"{url}/test"),
        lambda: admin.post(f"{url}/regenerate-key"),
    )
    assert second.status_code == 200, second.text
    assert tested.status_code == 409, tested.text
    assert tested.json()["detail"] == CHANGED
    assert _stored_keys(wh, url) == (
        first["public_key_fingerprint"],
        second.json()["public_key"]["public_key_fingerprint"],
    )


@pytest.mark.regression
def test_a_warehouse_deleted_during_its_test_answers_404(wh):
    admin, url, _ = _waiting_key(wh)
    tested, deleted = wh.while_it_reads_the_warehouse(
        lambda: admin.post(f"{url}/test"), lambda: admin.delete(url)
    )
    assert deleted.status_code == 204, deleted.text
    assert tested.status_code == 404, tested.text


@pytest.mark.regression
def test_a_second_test_of_a_key_already_made_current_saves_nothing(wh):
    """Two tests of one waiting key: the one that finishes last finds no
    waiting key, so what it tested is not what is stored."""
    admin, url, new = _waiting_key(wh)

    def whole_test():
        gate, wh.gate = wh.gate, None
        try:
            return admin.post(f"{url}/test")
        finally:
            wh.gate = gate

    last, first = wh.while_it_reads_the_warehouse(
        lambda: admin.post(f"{url}/test"), whole_test
    )
    assert first.status_code == 200, first.text
    assert first.json()["promoted_pending_key"] is True
    assert last.status_code == 409, last.text
    assert last.json()["detail"] == CHANGED
    assert _stored_keys(wh, url) == (new["pending_public_key_fingerprint"], None)
    assert _audit_actions(wh, url) == ["CREATE", "KEY_CREATE", "KEY_CREATE"]


def test_making_the_key_current_writes_its_audit_row(wh):
    admin, url, new = _waiting_key(wh)
    assert admin.post(f"{url}/test").status_code == 200
    *_, promoted = _audit_rows(wh, url)
    assert _audit_actions(wh, url) == ["CREATE", "KEY_CREATE", "KEY_CREATE"]
    current, waiting = "public_key_fingerprint", "pending_public_key_fingerprint"
    assert promoted.old_value[current] == new[current]
    assert promoted.old_value[waiting] == new[waiting]
    assert promoted.new_value[current] == new[waiting]
    assert promoted.new_value[waiting] is None


_SAVES = {
    "edit": lambda client, url: client.put(url, json={**BODY, "warehouse": "OTHER_WH"}),
    "regenerate-key": lambda client, url: client.post(f"{url}/regenerate-key"),
    "test": lambda client, url: client.post(f"{url}/test"),
}


@pytest.mark.regression
@pytest.mark.parametrize("save", _SAVES)
def test_a_delete_waiting_for_a_save_does_not_break_its_answer(wh, save):
    """The save read the row again after its commit, when a delete that had
    waited for it could already have removed it."""
    admin, url, _ = _waiting_key(wh)
    saved, deleted = wh.with_a_delete_waiting(
        "warehouse_connections",
        lambda: _SAVES[save](admin, url),
        lambda: admin.delete(url),
    )
    assert deleted.status_code == 204, deleted.text
    assert saved.status_code == 200, saved.text
    assert admin.get(url).status_code == 404
    if save == "regenerate-key":
        # The key shown is the one the answer says is waiting.
        shown = saved.json()["public_key"]["public_key_fingerprint"]
        assert saved.json()["pending_public_key_fingerprint"] == shown


def test_a_change_the_test_does_not_use_keeps_its_result(wh):
    """A new name, a new daily limit, or the operator's keys rotated."""
    admin, url, new = _waiting_key(wh)

    def change():
        rotate_all(wh.db)
        return admin.put(url, json={**BODY, "name": "Snow 2", "max_runs_per_day": 7})

    tested, edit = wh.while_it_reads_the_warehouse(
        lambda: admin.post(f"{url}/test"), change
    )
    assert edit.status_code == 200, edit.text
    assert tested.status_code == 200, tested.text
    stored = admin.get(url).json()
    assert (stored["name"], stored["max_runs_per_day"]) == ("Snow 2", 7)
    assert _stored_keys(wh, url) == (new["pending_public_key_fingerprint"], None)


@pytest.mark.regression
@pytest.mark.parametrize("change", ["edit", "regenerate-key"])
def test_a_change_never_puts_back_the_key_slots_it_read(wh, change):
    """#2775, the other way round: a whole test ran between the change's read
    and its save, which then stored the slots as they were before the test."""
    admin, url, new = _waiting_key(wh)
    step, save = {
        "edit": (
            "_parameters",
            lambda: admin.put(url, json={**BODY, "warehouse": "OTHER_WH"}),
        ),
        "regenerate-key": (
            "_generate_key_pair",
            lambda: admin.post(f"{url}/regenerate-key"),
        ),
    }[change]
    row_id = url.rsplit("/", 1)[1]
    saved, tested = wh.while_it_saves(
        step,
        "warehouse_connections",
        row_id,
        save,
        lambda: admin.post(f"{url}/test"),
    )
    assert saved.status_code == 200, saved.text
    assert tested.status_code == 409, tested.text
    assert tested.json()["detail"] == CHANGED
    # The first key is current, in slot 1; the newest waits, in slot 2.
    assert _stored_keys(wh, url) == (
        new["public_key_fingerprint"],
        admin.get(url).json()["pending_public_key_fingerprint"],
    )
    parameters = wh.db.get(WarehouseConnection, uuid.UUID(row_id)).parameters
    assert (parameters["key_slot"], parameters["pending_key_slot"]) == ("1", "2")


@pytest.mark.regression
def test_no_change_is_saved_while_a_test_compares(wh, monkeypatch):
    """No change can commit between the comparison and the test's own commit."""
    admin, url, _ = _waiting_key(wh)
    compared = wa._tested_settings
    held = []

    def compare(connection):
        held.append(wh.row_is_held("warehouse_connections", url.rsplit("/", 1)[1]))
        return compared(connection)

    monkeypatch.setattr(wa, "_tested_settings", compare)
    assert admin.post(f"{url}/test").status_code == 200
    assert held == [True, True]


def test_snowflake_is_tested_after_it_is_created(wh):
    """There is no key before the connection exists, so no test-before-save."""
    wh.enabled = frozenset({"snowflake"})
    response = wh.as_("ADMIN").post(f"{WA}/connections/test", json=BODY)
    assert response.status_code == 422
