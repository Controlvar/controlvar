"""A key with no scopes answers for whichever user id it is sent.

Through the real routes, against a real database, with a key created without
scopes (what a browser or a mobile app is told to use):

* ``POST /feature-flags/evaluate/{key}`` answers a flag that targets an ID-list
  segment for any ``user_id``: the member is served the flag, the other id is
  not, both with the same key;
* ``POST /tracking/assign`` assigns any ``user_id`` to an experiment;
* ``GET /tracking/assignments/{user_id}`` lists the experiments a given id is
  assigned to, for an id the key's owner never was; for an id linked to
  another (#449), the person's assignments;
* an id holding "/", sent percent-encoded as the SDKs send it, is answered
  by ``GET /tracking/assignments/{user_id}`` and
  ``GET /feature-flags/user/{user_id}`` as assign and evaluate answer it.

The docs say this in ``docs/security/api-keys.md``, ``docs/guides/segments.md``
and ``docs/sdk/javascript.md``.
"""

from __future__ import annotations

import uuid
from typing import Dict
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.api import deps
from backend.app.core.config import settings
from backend.app.core.security import create_local_access_token, get_password_hash
from backend.app.main import app
from backend.app.models.assignment import Assignment
from backend.app.models.event import Event
from backend.app.models.experiment import Experiment, ExperimentStatus, Variant
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.global_holdout import GlobalHoldout
from backend.app.models.identity_alias import IdentityAlias
from backend.app.models.segment import Segment, SegmentKind, SegmentMember
from backend.app.models.user import User, UserRole
from backend.app.services import identity_aliases

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

KEYS_URL = "/api/v1/api-keys"
SCHEMA = "test_experimentation"
MEMBER = "browser-key-member"
OTHER = "browser-key-other"
#: A member whose id holds "/" (tenant-scoped ids, base64 ids).
SLASH_MEMBER = "team/browser-key-member"


@pytest.fixture(autouse=True)
def _local_fail_closed(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_PROVIDER", "local")
    monkeypatch.setattr(settings, "DEV_AUTH_BYPASS", False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")


@pytest.fixture
def client(db_session):
    factory = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )

    def override_get_db():
        session = factory()
        session.execute(text(f"SET search_path TO {SCHEMA}"))
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[deps.get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_db, None)


@pytest.fixture
def unscoped_key(client, db_session) -> Dict[str, str]:
    """A key created with no scopes, by a developer."""
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"plainkey_{suffix}",
        email=f"plainkey_{suffix}@plainkey.test",
        full_name="Plain Key Owner",
        hashed_password=get_password_hash("Demo1234!"),
        is_active=True,
        is_superuser=False,
        role=UserRole.DEVELOPER,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    response = client.post(
        KEYS_URL,
        json={"name": f"plain-{suffix}"},
        headers={"Authorization": f"Bearer {create_local_access_token(user)}"},
    )
    assert response.status_code in (200, 201), response.text
    assert not response.json().get("scopes")
    yield {"X-API-Key": response.json()["key"]}
    db_session.rollback()
    db_session.query(User).filter(User.id == user.id).delete(False)
    db_session.commit()


@pytest.fixture
def world(db_session, admin_user):
    """An ID-list segment holding MEMBER, a flag that targets it, and a running
    experiment with two arms; no global holdout active. All removed after."""
    parked = (
        db_session.query(GlobalHoldout).filter(GlobalHoldout.is_active.is_(True)).all()
    )
    for row in parked:
        row.is_active = False
    db_session.commit()

    suffix = uuid.uuid4().hex[:8]
    segment = Segment(
        name=f"Browser key {suffix}",
        kind=SegmentKind.ID_LIST.value,
        rules=None,
        owner_id=admin_user.id,
    )
    db_session.add(segment)
    db_session.commit()
    db_session.add(SegmentMember(segment_id=segment.id, member_id=MEMBER))
    db_session.add(SegmentMember(segment_id=segment.id, member_id=SLASH_MEMBER))
    flag = FeatureFlag(
        key=f"browser-key-flag-{suffix}",
        name="Browser key flag",
        status=FeatureFlagStatus.ACTIVE,
        owner_id=admin_user.id,
        rollout_percentage=0,
        targeting_rules={
            "groups": [
                {
                    "conditions": [
                        {
                            "attribute": "segment",
                            "operator": "in_segment",
                            "value": str(segment.id),
                        }
                    ]
                }
            ]
        },
    )
    experiment = Experiment(
        name=f"Browser key experiment {suffix}",
        key=f"browser-key-exp-{suffix}",
        status=ExperimentStatus.ACTIVE,
        owner_id=admin_user.id,
        description="d",
        hypothesis="h",
    )
    db_session.add_all([flag, experiment])
    db_session.commit()
    for i, name in enumerate(("control", "treatment")):
        db_session.add(
            Variant(
                experiment_id=experiment.id,
                name=name,
                is_control=i == 0,
                traffic_allocation=50,
                configuration={},
            )
        )
    db_session.commit()
    db_session.refresh(flag)
    db_session.refresh(experiment)
    ids = (segment.id, flag.id, experiment.id)
    yield type("World", (), {"flag": flag, "experiment": experiment})
    db_session.rollback()
    db_session.query(Event).filter(Event.experiment_id == ids[2]).delete(False)
    db_session.query(Assignment).filter(Assignment.experiment_id == ids[2]).delete(
        False
    )
    db_session.query(Variant).filter(Variant.experiment_id == ids[2]).delete(False)
    db_session.query(Experiment).filter(Experiment.id == ids[2]).delete(False)
    db_session.query(FeatureFlag).filter(FeatureFlag.id == ids[1]).delete(False)
    db_session.query(Segment).filter(Segment.id == ids[0]).delete(False)
    db_session.commit()
    for row in parked:
        db_session.merge(row).is_active = True
    db_session.commit()


def test_a_flag_answers_for_any_user_id_and_an_id_list_decides_by_that_id(
    client, unscoped_key, world
):
    url = f"/api/v1/feature-flags/evaluate/{world.flag.key}"
    served = {}
    for user_id in (MEMBER, OTHER):
        response = client.post(url, json={"user_id": user_id}, headers=unscoped_key)
        assert response.status_code == 200, response.text
        served[user_id] = (response.json()["enabled"], response.json()["reason"])
    assert served[MEMBER] == (True, "targeting_rule")
    assert served[OTHER] == (False, "rollout")


def test_assign_and_the_assignments_list_answer_for_any_user_id(
    client, unscoped_key, world
):
    for user_id in (MEMBER, OTHER):
        response = client.post(
            "/api/v1/tracking/assign",
            json={"experiment_key": world.experiment.key, "user_id": user_id},
            headers=unscoped_key,
        )
        assert response.status_code == 200, response.text
        assert response.json()["assigned"] is True

    for user_id in (MEMBER, OTHER):
        listed = client.get(
            f"/api/v1/tracking/assignments/{user_id}", headers=unscoped_key
        )
        assert listed.status_code == 200, listed.text
        assert [row["experiment_id"] for row in listed.json()] == [
            str(world.experiment.id)
        ]

    nobody = client.get(
        "/api/v1/tracking/assignments/never-assigned", headers=unscoped_key
    )
    assert nobody.status_code == 200
    assert nobody.json() == []


@pytest.mark.regression
def test_an_id_holding_a_slash_is_answered_by_the_per_user_routes_as_by_assign_and_evaluate(
    client, unscoped_key, world
):
    """The per-user routes answered such an id 404 (the server decodes %2F
    before routing), while assign and evaluate took it."""
    sent = quote(SLASH_MEMBER, safe="")
    assigned = client.post(
        "/api/v1/tracking/assign",
        json={"experiment_key": world.experiment.key, "user_id": SLASH_MEMBER},
        headers=unscoped_key,
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assigned"] is True

    listed = client.get(f"/api/v1/tracking/assignments/{sent}", headers=unscoped_key)
    assert listed.status_code == 200, listed.text
    assert [
        (row["experiment_id"], row["user_id"], row["variant_name"])
        for row in listed.json()
    ] == [(str(world.experiment.id), SLASH_MEMBER, assigned.json()["variant_name"])]

    flags = client.get(f"/api/v1/feature-flags/user/{sent}", headers=unscoped_key)
    assert flags.status_code == 200, flags.text
    assert flags.json()[world.flag.key] is True, "the id-list member is served"
    for key, enabled in flags.json().items():
        evaluated = client.get(
            f"/api/v1/feature-flags/evaluate/{key}",
            params={"user_id": SLASH_MEMBER},
            headers=unscoped_key,
        )
        assert evaluated.status_code == 200, evaluated.text
        assert evaluated.json()["enabled"] is enabled, key


def test_the_assignments_list_answers_a_linked_id_with_its_persons(
    client, unscoped_key, world, db_session
):
    """#449 (D5): for an id linked to another, the list holds the
    person's assignments, read with the same plain key, under the id sent."""
    suffix = uuid.uuid4().hex[:8]
    anonymous, known = f"plain-anon-{suffix}", f"plain-known-{suffix}"
    response = client.post(
        "/api/v1/tracking/assign",
        json={"experiment_key": world.experiment.key, "user_id": anonymous},
        headers=unscoped_key,
    )
    assert response.status_code == 200, response.text
    assert identity_aliases.link(db_session, anonymous, known) is True
    try:
        listed = client.get(
            f"/api/v1/tracking/assignments/{known}", headers=unscoped_key
        )
        assert listed.status_code == 200, listed.text
        assert [(r["experiment_id"], r["user_id"]) for r in listed.json()] == [
            (str(world.experiment.id), known)
        ]
    finally:
        db_session.rollback()
        db_session.query(IdentityAlias).filter(
            IdentityAlias.anonymous_id == anonymous
        ).delete(False)
        db_session.commit()
