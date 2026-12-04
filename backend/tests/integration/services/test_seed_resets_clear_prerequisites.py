"""The demo seeds' resets delete the flags they made even when other flags
require them, or they require other flags (#2014).

Deleting a flag another flag requires is refused by the database
(``flag_prerequisites``, ``ON DELETE RESTRICT``), so each reset deletes the
requirements on its flags and theirs on other flags first. Here a seeded flag
requires a flag of the test's own, and another flag of the test's own
requires the seeded flag: the reset runs, the seeded flag is gone with both
requirements, and the test's own flags are left.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.scripts import seed_sdk_contract, seed_shoplab, seed_streampulse

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PREFIX = "seedprq"

#: Each seed's reset, and a key of a flag it makes.
RESETS = {
    "shoplab": (seed_shoplab, seed_shoplab.reset_shoplab, seed_shoplab.FLAG_KEYS[0]),
    "streampulse": (
        seed_streampulse,
        seed_streampulse.reset_streampulse,
        seed_streampulse.FLAG_KEYS[0],
    ),
    "sdk_contract": (
        seed_sdk_contract,
        seed_sdk_contract.reset,
        seed_sdk_contract.FLAG_KEY,
    ),
}


def _flag(db_session, key):
    flag = FeatureFlag(key=key, name=f"{PREFIX} flag", status=FeatureFlagStatus.ACTIVE)
    db_session.add(flag)
    db_session.commit()
    return flag


def _requires(db_session, dependent, required):
    db_session.add(
        FlagPrerequisite(
            feature_flag_id=dependent.id,
            prerequisite_flag_id=required.id,
            requirement="on",
        )
    )
    db_session.commit()


@pytest.fixture
def own_keys(db_session):
    keys = [f"{PREFIX}-{uuid.uuid4().hex[:10]}" for _ in range(2)]
    yield keys
    db_session.rollback()
    ids = [
        row.id
        for row in db_session.query(FeatureFlag.id).filter(FeatureFlag.key.in_(keys))
    ]
    db_session.query(FlagPrerequisite).filter(
        FlagPrerequisite.feature_flag_id.in_(ids)
        | FlagPrerequisite.prerequisite_flag_id.in_(ids)
    ).delete(synchronize_session=False)
    db_session.query(FeatureFlag).filter(FeatureFlag.id.in_(ids)).delete(
        synchronize_session=False
    )
    db_session.commit()


@pytest.mark.regression
@pytest.mark.parametrize("seed", sorted(RESETS))
def test_a_reset_deletes_a_flag_other_flags_require(
    seed, db_session, own_keys, monkeypatch, tmp_path
):
    module, reset, seeded_key = RESETS[seed]
    # The key files a reset removes are the test's own.
    for name in dir(module):
        if name.endswith("_FILE") and isinstance(getattr(module, name), Path):
            monkeypatch.setattr(module, name, tmp_path / name)
    stale = db_session.query(FeatureFlag).filter(FeatureFlag.key == seeded_key).first()
    if stale is not None:
        db_session.delete(stale)
        db_session.commit()

    seeded = _flag(db_session, seeded_key)
    dependent = _flag(db_session, own_keys[0])
    required = _flag(db_session, own_keys[1])
    _requires(db_session, dependent, seeded)
    _requires(db_session, seeded, required)

    reset(db_session)
    db_session.commit()

    assert (
        db_session.query(FeatureFlag).filter(FeatureFlag.key == seeded_key).count() == 0
    )
    left = {
        row.key
        for row in db_session.query(FeatureFlag.key).filter(
            FeatureFlag.key.in_(own_keys)
        )
    }
    assert left == set(own_keys)
    assert (
        db_session.query(FlagPrerequisite)
        .filter(
            FlagPrerequisite.feature_flag_id.in_([dependent.id, required.id])
            | FlagPrerequisite.prerequisite_flag_id.in_([dependent.id, required.id])
        )
        .count()
        == 0
    )
