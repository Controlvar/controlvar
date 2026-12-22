"""Archiving a running experiment records its end date: what reads it.

An experiment started three days before ``NOW``, with an end scheduled on its
fourteenth day, is archived at ``NOW`` while active or paused. Its
``end_date`` becomes ``NOW``, and every read that follows the end date reads
an experiment that ran three days: the results' ``end_date`` and
``duration_days``, for the experiment and for a saved segment of its users,
the daily series, which ends on ``NOW``'s day, the conversion-window counts,
taken at ``NOW``, and the experiment report's ``end_date`` and
``duration_days``. Unarchive brings it back COMPLETED. The archive's audit
entry keeps the scheduled end it replaced.

It used to keep the scheduled end: 14 days, a series running to the
fourteenth day, no window count (``null``), and unarchive refused until the
scheduled end had passed.

The users and their purchases are written as the conversion-window world
writes them (``metric_window_world``): with the 24-hour window, one user of
each variant had less than the full window at ``NOW``.
"""

from __future__ import annotations

import importlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, Optional, Tuple

import pytest
from freezegun import freeze_time

from backend.app.models.audit_log import AuditLog
from backend.app.models.segment import Segment, SegmentKind, SegmentMember
from backend.tests.integration import metric_window_world as mw

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

NOW = datetime(2026, 11, 20, 12, 0, 0)
H = timedelta(hours=1)
START = NOW - 3 * 24 * H
SCHEDULED_END = START + 14 * 24 * H
ENDED = "2026-11-20T12:00:00"
#: (label, variant, hours before NOW it was assigned); each purchases an hour
#: after. With 24 hours, u03 and u04 had less than the full window at NOW.
ASSIGNED = (
    ("u01", "control", 30),
    ("u03", "control", 2),
    ("u02", "treatment", 25),
    ("u04", "treatment", 10),
)
OPEN_AT_NOW = {"control": 1, "treatment": 1}


def _rows() -> tuple:
    rows = []
    for label, variant, before in ASSIGNED:
        assigned = NOW - mw.S - before * H
        rows.append(
            mw.Row(
                label,
                variant,
                (mw.Sent(assigned + H),),
                True,
                f"assigned {before} h before NOW",
                assigned=assigned,
            )
        )
    return tuple(rows)


@pytest.fixture
def world(db_session, admin_user) -> Iterator[Tuple[mw.World, uuid.UUID]]:
    """The experiment and its users, and a saved segment holding all of them."""
    made = mw.build(
        db_session,
        admin_user.id,
        rows=_rows(),
        start_date=START,
        end_date=SCHEDULED_END,
        sequential_testing_enabled=False,
        bayesian_enabled=False,
    )
    segment = Segment(
        name=f"Archived on day 3 {uuid.uuid4().hex[:8]}",
        kind=SegmentKind.ID_LIST.value,
        owner_id=admin_user.id,
    )
    db_session.add(segment)
    db_session.flush()
    for user_id in made.user.values():
        db_session.add(SegmentMember(segment_id=segment.id, member_id=user_id))
    db_session.commit()
    yield made, segment.id
    db_session.rollback()
    db_session.query(SegmentMember).filter(
        SegmentMember.segment_id == segment.id
    ).delete(synchronize_session=False)
    db_session.query(Segment).filter(Segment.id == segment.id).delete(
        synchronize_session=False
    )
    db_session.commit()
    mw.remove(db_session, [made.experiment.id])


@pytest.fixture(autouse=True)
def _imported():
    # Importing statsmodels (and pandas) under a frozen clock does not finish.
    importlib.import_module("statsmodels.stats.power")


def _at(moment: datetime):
    return freeze_time(moment.replace(tzinfo=timezone.utc), real_asyncio=True)


def _open(results) -> Dict[str, Optional[int]]:
    (metric,) = results["metrics"]
    return {v["variant_name"]: v["open_window_users"] for v in metric["variants"]}


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.regression
@pytest.mark.parametrize("verbs", [(), ("pause",)], ids=["active", "paused"])
def test_an_experiment_archived_on_day_3_of_14_reads_as_ended_on_day_3(
    db_session, admin_client, world, verbs
):
    made, segment_id = world
    experiment_id = made.experiment.id
    path = f"/api/v1/experiments/{experiment_id}"
    with _at(NOW - H):
        for verb in verbs:
            _ok(admin_client.post(f"{path}/{verb}"))

    with _at(NOW):
        archived = _ok(admin_client.post(f"{path}/archive"))
    with _at(NOW + H):
        results = _ok(
            admin_client.get(
                f"/api/v1/results/{experiment_id}", params={"use_cache": "false"}
            )
        )
        segment = _ok(
            admin_client.get(f"/api/v1/results/{experiment_id}/segments/{segment_id}")
        )
        daily = _ok(admin_client.get(f"/api/v1/results/{experiment_id}/daily"))
    # Not under a frozen clock: the export routes' date parameters cannot be
    # built with freezegun's datetime class. Its row reads only stored dates.
    report = _ok(
        admin_client.get(
            f"/api/v1/export/reports/experiments/{experiment_id}",
            params={"format": "json"},
        )
    )

    assert archived["status"] == "archived"
    assert archived["end_date"].startswith(ENDED)
    for body in (results, segment):
        assert body["end_date"].startswith(ENDED)
        assert body["summary"]["duration_days"] == 3
        assert _open(body) == OPEN_AT_NOW
    for series in daily["series"]:
        assert [point["date"] for point in series["values"]] == [
            "2026-11-17",
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
        ]
    (row,) = report["experiments"]
    assert row["end_date"].startswith(ENDED)
    assert row["duration_days"] == 3.0

    db_session.rollback()
    (entry,) = (
        db_session.query(AuditLog)
        .filter(AuditLog.entity_id == experiment_id, AuditLog.reason == "archive")
        .all()
    )
    assert json.loads(entry.old_value)["end_date"] == "2026-12-01T12:00:00"
    assert json.loads(entry.new_value)["end_date"] == ENDED

    with _at(NOW + 2 * H):
        unarchived = _ok(admin_client.post(f"{path}/unarchive"))
    assert unarchived["status"] == "completed"
    assert unarchived["end_date"].startswith(ENDED)
