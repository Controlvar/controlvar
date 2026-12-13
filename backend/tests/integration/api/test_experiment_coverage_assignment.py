"""Traffic coverage at assignment, on PostgreSQL (#1932).

Most tests write ``coverage_percentage`` on the row; the raise is also made
through ``PUT /api/v1/experiments/{id}`` by a DEVELOPER, as a user makes it
(``test_experiment_coverage_changes.py`` holds who may change it and when).
Expected values come from an oracle written
with ``hashlib`` from the draw's description (``test_coverage_draw.py``), never
from the function under test. At 10, 37, 50 and 100 (100 carries no weight of
its own):

* a user outside coverage gets 200, the control, ``assigned: false``,
  ``reason: "coverage"``; no assignment row and no exposure are written; a
  stored assignment wins first, whatever the coverage;
* holdout: the population row is written first, so a user outside coverage is
  counted in the not-held-out arm;
* group: a user the group picks for an experiment but outside its coverage is
  not offered to a sibling (the group's shares and the coverage multiply);
* balanced: the check runs before a block place is taken, so a user outside
  spends none;
* bandit: the arm the weights choose is used only for a user inside;
* linked ids: the draw is the resolved id's (the holder's, else the known
  id's); a row under any id wins; after the link every id gets one answer; an
  id turned away before the link does not keep that draw;
* a raise from 10 to 37 while the experiment runs, at 2,000 users, weights
  50/50 and 70/30: no stored row changes, the enrolled set is the oracle's,
  every enrolled user's variant is the one the hash gives with no coverage at
  all, and each cohort splits as the weights say (|z| < 6); balanced, each
  group's places stay exact and within one block of the weights;
* the sample ratio check at 10 counts exactly the enrolled users and flags
  nothing.
"""

from __future__ import annotations

import hashlib
import math
import struct
import uuid
from typing import Dict, List, Tuple

import pytest
from sqlalchemy import text

from backend.app.models.assignment import Assignment
from backend.app.models.experiment import Experiment, ExperimentType, Variant
from backend.app.models.holdout_population import HoldoutPopulation
from backend.app.models.mutual_exclusion_group import (
    MutualExclusionGroup,
    MutualExclusionGroupStatus,
)
from backend.app.services.assignment_service import AssignmentService
from backend.app.services.global_holdout_service import holdout_bucket
from backend.app.services.mutual_exclusion_service import MutualExclusionService
from backend.app.services.srm_service import compute_srm_for_experiment
from backend.tests.integration.balance_checks import balance_rows
from backend.tests.integration.identity_alias_world import (
    World,
    assign,
    measurable_holdout,
    no_active_holdout,
    variant_of,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

PERCENTAGES = [10, 37, 50, 100]


# ---------------------------------------------------------------------------
# The oracle (the same description as test_coverage_draw.py's)
# ---------------------------------------------------------------------------
def oracle_bucket(user_id: str, namespace: str) -> int:
    digest = hashlib.md5(
        f"{user_id}:{namespace}".encode("utf-8"), usedforsecurity=False
    ).digest()
    return struct.unpack_from("<I", digest)[0] * 100 // 4294967296


def oracle_in(user_id: str, key: str, percentage: int) -> bool:
    return percentage >= 100 or oracle_bucket(user_id, f"{key}:coverage") < percentage


def oracle_variant(user_id: str, key: str, weights) -> int:
    position = oracle_bucket(user_id, key)
    cumulative = 0
    for index, weight in enumerate(weights):
        cumulative += weight
        if position < cumulative:
            return index
    return len(weights) - 1


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------
@pytest.fixture
def world(db_session, make_experiment):
    with no_active_holdout(db_session):
        w = World(db_session, make_experiment)
        yield w
        w.close()


def _cover(db_session, experiment: Experiment, percentage: int) -> None:
    """Write the coverage on the row, as an update would."""
    experiment.coverage_percentage = percentage
    db_session.commit()
    db_session.refresh(experiment)


def _exposed(world: World, experiment, ids) -> List[str]:
    return sorted(
        e.user_id for e in world.events(experiment, ids) if e.event_type == "exposure"
    )


def _ids(world: World, prefix: str, count: int) -> List[str]:
    return [world.id(prefix) for _ in range(count)]


def _outside(world: World, experiment, percentage: int, prefix: str) -> str:
    """A fresh id the oracle puts outside *experiment*'s coverage."""
    while True:
        user_id = world.id(prefix)
        if not oracle_in(user_id, experiment.key, percentage):
            return user_id


def _inside(world: World, experiment, percentage: int, prefix: str) -> str:
    while True:
        user_id = world.id(prefix)
        if oracle_in(user_id, experiment.key, percentage):
            return user_id


# ---------------------------------------------------------------------------
# The answer, the row and the exposure
# ---------------------------------------------------------------------------
@pytest.mark.regression
@pytest.mark.parametrize("percentage", PERCENTAGES)
def test_outside_coverage_is_the_control_with_reason_coverage_and_nothing_recorded(
    admin_client, db_session, world, percentage
):
    experiment = world.experiment(f"Coverage {percentage}")
    _cover(db_session, experiment, percentage)
    users = _ids(world, "cov", 300)
    inside = [u for u in users if oracle_in(u, experiment.key, percentage)]
    outside = [u for u in users if u not in inside]
    print(f"{percentage}%: {len(inside)} of {len(users)} inside (the oracle's)")
    if percentage == 100:
        assert outside == []
    else:
        assert inside and outside

    answers = {u: assign(admin_client, experiment, u) for u in users}

    for user_id in outside:
        answer = answers[user_id]
        assert (answer["assigned"], answer["reason"]) == (False, "coverage"), answer
        assert (answer["variant_name"], answer["is_control"]) == ("control", True)
        assert answer["user_id"] == user_id
    for user_id in inside:
        answer = answers[user_id]
        assert (answer["assigned"], answer["reason"]) == (True, "assigned"), answer
        expected = ["control", "treatment"][
            oracle_variant(user_id, experiment.key, (50, 50))
        ]
        assert answer["variant_name"] == expected
    assert sorted(r.user_id for r in world.rows(experiment, users)) == sorted(inside)
    assert _exposed(world, experiment, users) == sorted(inside)


@pytest.mark.regression
def test_a_stored_assignment_wins_first_whatever_the_coverage(
    admin_client, db_session, world
):
    """Enrolled at 100, then the row says 1: the stored variant is answered,
    with its exposure, and no second row; a user turned away at 10 is turned
    away again, and enrolled once the coverage takes them in."""
    experiment = world.experiment("Coverage sticky")
    enrolled = _outside(world, experiment, 1, "sticky")
    first = assign(admin_client, experiment, enrolled)
    assert first["assigned"] is True
    _cover(db_session, experiment, 1)
    again = assign(admin_client, experiment, enrolled)
    assert (again["assigned"], again["reason"]) == (True, "assigned")
    assert again["variant_id"] == first["variant_id"]
    assert len(world.rows(experiment, [enrolled])) == 1
    assert _exposed(world, experiment, [enrolled]) == [enrolled, enrolled]

    _cover(db_session, experiment, 10)
    turned_away = next(
        u
        for u in (world.id("later") for _ in range(1000))
        if not oracle_in(u, experiment.key, 10) and oracle_in(u, experiment.key, 50)
    )
    for _ in range(2):
        answer = assign(admin_client, experiment, turned_away)
        assert (answer["assigned"], answer["reason"]) == (False, "coverage")
    assert world.rows(experiment, [turned_away]) == []
    _cover(db_session, experiment, 50)
    answer = assign(admin_client, experiment, turned_away)
    assert (answer["assigned"], answer["reason"]) == (True, "assigned")
    assert len(world.rows(experiment, [turned_away])) == 1


# ---------------------------------------------------------------------------
# How it combines
# ---------------------------------------------------------------------------
@pytest.mark.regression
def test_a_user_outside_coverage_is_recorded_in_the_holdouts_free_arm(
    admin_client, db_session, world
):
    """The holdout's population row is written before the eligibility checks,
    so a user coverage turns away is counted where a targeting miss is: in the
    arm the holdout did not hold out. A held user is answered ``holdout``,
    whatever the coverage."""
    experiment = world.experiment("Coverage holdout")
    _cover(db_session, experiment, 10)
    with measurable_holdout(db_session, percentage=20) as holdout:
        salt = holdout.hash_salt
        free = next(
            u
            for u in (world.id("free") for _ in range(2000))
            if holdout_bucket(u, salt) >= 20 and not oracle_in(u, experiment.key, 10)
        )
        held = next(
            u
            for u in (world.id("held") for _ in range(2000))
            if holdout_bucket(u, salt) < 20 and not oracle_in(u, experiment.key, 10)
        )
        assert assign(admin_client, experiment, free)["reason"] == "coverage"
        assert assign(admin_client, experiment, held)["reason"] == "holdout"
        db_session.expire_all()
        population = {
            row.user_id: row.in_holdout
            for row in db_session.query(HoldoutPopulation).filter(
                HoldoutPopulation.holdout_id == holdout.id,
                HoldoutPopulation.user_id.in_([free, held]),
            )
        }
    assert population == {free: False, held: True}
    assert world.rows(experiment, [free, held]) == []


@pytest.fixture
def exclusion_group(db_session):
    group = MutualExclusionGroup(
        name=f"coverage-meg-{uuid.uuid4().hex[:8]}",
        description="coverage and exclusion",
        traffic_allocation=1.0,
        status=MutualExclusionGroupStatus.ACTIVE,
    )
    db_session.add(group)
    db_session.commit()
    db_session.refresh(group)
    made: List[Experiment] = []
    yield group, made
    db_session.rollback()
    for experiment in made:
        experiment.mutual_exclusion_group_id = None
    db_session.commit()
    db_session.query(MutualExclusionGroup).filter(
        MutualExclusionGroup.id == group.id
    ).delete()
    db_session.commit()


@pytest.mark.regression
def test_a_group_does_not_offer_a_user_outside_coverage_to_a_sibling(
    admin_client, db_session, world, exclusion_group
):
    """Two experiments share a group equally; the first enrols 10% of its
    users. Of the users the group picks for the first, those outside its
    coverage get ``coverage`` there and ``mutual_exclusion`` in the second:
    the group reads its own hash only. So the first enrols the shares
    multiplied, exactly the oracle's users."""
    group, made = exclusion_group
    first = world.experiment("Coverage MEG one", mutual_exclusion_group_id=group.id)
    second = world.experiment("Coverage MEG two", mutual_exclusion_group_id=group.id)
    made.extend([first, second])
    _cover(db_session, first, 10)
    service = MutualExclusionService(db_session)
    users = _ids(world, "meg", 200)
    picked = {u: service.select_experiment_for_user(u, group.id) for u in users}
    for_first = [u for u in users if picked[u] == first.id]
    enrolled = [u for u in for_first if oracle_in(u, first.key, 10)]
    turned_away = [u for u in for_first if u not in enrolled]
    print(
        f"{len(for_first)} of {len(users)} picked for the first; "
        f"{len(enrolled)} enrolled"
    )
    assert enrolled and turned_away

    in_first = {u: assign(admin_client, first, u) for u in users}
    in_second = {u: assign(admin_client, second, u) for u in turned_away}

    assert sorted(u for u, a in in_first.items() if a["assigned"]) == sorted(enrolled)
    for user_id in turned_away:
        assert in_first[user_id]["reason"] == "coverage"
        assert in_second[user_id]["reason"] == "mutual_exclusion"
    for user_id in set(users) - set(for_first):
        assert in_first[user_id]["reason"] == "mutual_exclusion"
    assert world.rows(second, turned_away) == []


@pytest.mark.regression
def test_a_balanced_experiment_spends_no_place_on_a_user_outside_coverage(
    admin_client, db_session, world
):
    """The check runs before the group's counter step: each group's places
    are exactly its enrolled users, every row is the block place its seq
    gives, and no user is assigned outside the blocks. A measurable holdout
    is active, so a user turned away is answered in a transaction that
    commits (their population row): a place taken for them would stay."""
    experiment = world.experiment(
        "Coverage balanced",
        balance_within={"attribute": "tier", "values": ["gold", "silver"]},
    )
    _cover(db_session, experiment, 37)
    users = _ids(world, "bal", 240)
    tiers = {u: ("gold", "silver")[n % 2] for n, u in enumerate(users)}
    with measurable_holdout(db_session, percentage=5) as holdout:
        held = {u for u in users if holdout_bucket(u, holdout.hash_salt) < 5}
        answers = {
            u: assign(admin_client, experiment, u, context={"tier": tiers[u]})
            for u in users
        }
    enrolled = [u for u in users if u not in held and oracle_in(u, experiment.key, 37)]
    turned_away = [u for u in users if u not in held and u not in enrolled]
    assert enrolled and turned_away
    assert sorted(u for u, a in answers.items() if a["assigned"]) == sorted(enrolled)
    assert {answers[u]["reason"] for u in turned_away} == {"coverage"}
    assert {answers[u]["reason"] for u in held} <= {"holdout"}
    found = balance_rows(db_session, experiment.id)
    assert found.problems == [], found.problems[:10]
    assert found.outside_blocks() == 0
    assert {g: rows.next_seq for g, rows in found.groups.items()} == {
        tier: sum(1 for u in enrolled if tiers[u] == tier)
        for tier in ("gold", "silver")
    }


@pytest.mark.regression
def test_a_bandit_uses_its_arm_only_for_a_user_inside_coverage(
    admin_client, db_session, world
):
    """The weights send every new user to treatment; the arm is chosen before
    the assignment, but a user outside coverage is answered with the control
    and no row."""
    experiment = world.experiment(
        "Coverage bandit",
        experiment_type=ExperimentType.BANDIT,
        optimization_type="thompson_sampling",
    )
    _cover(db_session, experiment, 10)
    from backend.app.models.bandit_state import BanditState

    db_session.add(
        BanditState(
            experiment_id=experiment.id,
            algorithm="thompson_sampling",
            variant_weights={
                str(variant_of(experiment, "control").id): 0.0,
                str(variant_of(experiment, "treatment").id): 1.0,
            },
            total_pulls=0,
        )
    )
    db_session.commit()
    inside = _inside(world, experiment, 10, "arm")
    outside = _outside(world, experiment, 10, "noarm")
    in_answer = assign(admin_client, experiment, inside)
    out_answer = assign(admin_client, experiment, outside)
    assert (in_answer["assigned"], in_answer["variant_name"]) == (True, "treatment")
    assert (out_answer["assigned"], out_answer["reason"]) == (False, "coverage")
    assert out_answer["variant_name"] == "control"
    assert [r.user_id for r in world.rows(experiment, [inside, outside])] == [inside]


# ---------------------------------------------------------------------------
# Linked ids
# ---------------------------------------------------------------------------
def _pair(world: World, experiment, percentage: int, anonymous_in: bool):
    """An anonymous id and a known id on either side of the coverage."""
    anonymous = (_inside if anonymous_in else _outside)(
        world, experiment, percentage, "anon"
    )
    known = (_outside if anonymous_in else _inside)(
        world, experiment, percentage, "known"
    )
    return anonymous, known


@pytest.mark.regression
def test_a_row_under_any_linked_id_wins(admin_client, db_session, world):
    """The anonymous id was enrolled; the known id's own draw is outside, and
    the coverage is now 1. The known id is answered with that row."""
    experiment = world.experiment("Coverage row wins")
    anonymous, known = _pair(world, experiment, 50, anonymous_in=True)
    _cover(db_session, experiment, 50)
    stored = assign(admin_client, experiment, anonymous)
    assert stored["assigned"] is True
    _cover(db_session, experiment, 1)
    world.link(anonymous, known)

    answer = assign(admin_client, experiment, known)

    assert (answer["assigned"], answer["variant_id"]) == (True, stored["variant_id"])
    assert answer["user_id"] == known
    assert [r.user_id for r in world.rows(experiment, [anonymous, known])] == [
        anonymous
    ]


@pytest.mark.regression
@pytest.mark.parametrize("anonymous_in", [True, False], ids=["anon-in", "anon-out"])
def test_after_the_link_every_id_gets_the_known_ids_answer(
    admin_client, db_session, world, anonymous_in
):
    """Linked with no row, the person is drawn under the known id: both ids
    get the same answer, whichever side the anonymous id's own draw is on."""
    experiment = world.experiment("Coverage one answer")
    _cover(db_session, experiment, 50)
    anonymous, known = _pair(world, experiment, 50, anonymous_in)
    world.link(anonymous, known)
    expected = not anonymous_in  # the known id's side

    answers = [assign(admin_client, experiment, u) for u in (anonymous, known)]

    assert [a["assigned"] for a in answers] == [expected, expected]
    assert len({a["variant_id"] for a in answers}) == 1
    if expected:
        assert [r.user_id for r in world.rows(experiment, [anonymous, known])] == [
            known
        ]
    else:
        assert {a["reason"] for a in answers} == {"coverage"}
        assert world.rows(experiment, [anonymous, known]) == []


@pytest.mark.regression
def test_an_id_turned_away_before_the_link_does_not_keep_that_draw(
    admin_client, db_session, world
):
    experiment = world.experiment("Coverage before the link")
    _cover(db_session, experiment, 50)
    anonymous, known = _pair(world, experiment, 50, anonymous_in=False)
    before = assign(admin_client, experiment, anonymous)
    assert (before["assigned"], before["reason"]) == (False, "coverage")
    world.link(anonymous, known)

    after = assign(admin_client, experiment, anonymous)

    assert (after["assigned"], after["reason"]) == (True, "assigned")
    assert after["user_id"] == anonymous


# ---------------------------------------------------------------------------
# A raise while the experiment runs
# ---------------------------------------------------------------------------
def _z(count: int, total: int, share: float) -> float:
    return (count - total * share) / math.sqrt(total * share * (1 - share))


def _fixed_experiment(db_session, world, key: str, weights, **fields) -> Experiment:
    """An ACTIVE experiment with a fixed key (any earlier one with it is
    removed first, with its rows) and variants at *weights*."""
    stale = db_session.query(Experiment).filter(Experiment.key == key).all()
    for experiment in stale:
        db_session.query(Assignment).filter(
            Assignment.experiment_id == experiment.id
        ).delete(synchronize_session=False)
        db_session.delete(experiment)
    db_session.commit()
    experiment = world.experiment("Coverage raise", key=key, **fields)
    for variant, weight in zip(experiment.variants, weights):
        variant.traffic_allocation = weight
    db_session.commit()
    db_session.refresh(experiment)
    return experiment


def _stored_rows(db_session, experiment) -> Dict[str, Tuple]:
    rows = db_session.execute(
        text(
            "SELECT user_id, id, variant_id, created_at, balance_group, balance_seq "
            "FROM assignments WHERE experiment_id = :e"
        ),
        {"e": str(experiment.id)},
    ).all()
    return {row[0]: tuple(row[1:]) for row in rows}


def _assign_all(db_session, experiment, users, tiers=None) -> Dict[str, dict]:
    service = AssignmentService(db_session)
    answers = {}
    for user_id in users:
        context = {"tier": tiers[user_id]} if tiers else None
        answers[user_id] = service.assign_user(
            user_id, experiment.id, track_exposure=False, context=context
        )
    return answers


RAISE_USERS = 2_000


@pytest.mark.regression
@pytest.mark.parametrize("weights", [(50, 50), (70, 30)], ids=["50-50", "70-30"])
def test_a_raise_from_10_to_37_adds_users_and_moves_nobody(db_session, world, weights):
    key = f"coverage-raise-{weights[0]}-{weights[1]}"
    experiment = _fixed_experiment(db_session, world, key, weights)
    users = [world.id(f"raise{weights[0]}") for _ in range(RAISE_USERS)]
    names = [v.name for v in experiment.variants]
    ids = {str(v.id): v.name for v in experiment.variants}

    _cover(db_session, experiment, 10)
    _assign_all(db_session, experiment, users)
    at_10 = _stored_rows(db_session, experiment)
    _cover(db_session, experiment, 37)
    answers = _assign_all(db_session, experiment, users)
    at_37 = _stored_rows(db_session, experiment)

    # (a) no stored row changed
    assert {u: at_37[u] for u in at_10} == at_10
    # (b) the enrolled set is the oracle's
    first = {u for u in users if oracle_in(u, key, 10)}
    enrolled = {u for u in users if oracle_in(u, key, 37)}
    assert set(at_10) == first
    assert set(at_37) == enrolled
    assert {u for u, a in answers.items() if a["assigned"]} == enrolled
    assert {a["reason"] for u, a in answers.items() if u not in enrolled} == {
        "coverage"
    }
    # (c) every enrolled user's variant is the hash's at full coverage
    for user_id in enrolled:
        assert (
            ids[str(at_37[user_id][1])] == names[oracle_variant(user_id, key, weights)]
        ), user_id
    # (d) each cohort splits as the weights say
    for label, cohort in (("first", first), ("added", enrolled - first)):
        control = sum(1 for u in cohort if ids[str(at_37[u][1])] == names[0])
        z = _z(control, len(cohort), weights[0] / 100)
        print(f"{weights} {label}: {len(cohort)} users, z {z:+.2f}")
        assert abs(z) < 6, (label, z)


def _variant_rows(db_session, experiment) -> List[Tuple]:
    db_session.commit()
    return sorted(
        tuple(row)
        for row in db_session.execute(
            text("SELECT * FROM variants WHERE experiment_id = :e"),
            {"e": str(experiment.id)},
        )
    )


@pytest.mark.regression
@pytest.mark.parametrize("weights", [(50, 50), (70, 30)], ids=["50-50", "70-30"])
def test_a_developers_put_raising_10_to_37_adds_users_and_moves_nobody(
    db_session, world, developer_client, weights
):
    """The same raise, made the way a user makes it: a DEVELOPER's
    ``PUT /api/v1/experiments/{id}`` sending 37 on its own while the
    experiment is ACTIVE. It answers 37, writes no variant row, and (a) to
    (d) hold as above."""
    key = f"coverage-put-{weights[0]}-{weights[1]}"
    experiment = _fixed_experiment(db_session, world, key, weights)
    users = [world.id(f"put{weights[0]}") for _ in range(RAISE_USERS)]
    names = [v.name for v in experiment.variants]
    ids = {str(v.id): v.name for v in experiment.variants}
    variants = _variant_rows(db_session, experiment)

    _cover(db_session, experiment, 10)
    _assign_all(db_session, experiment, users)
    at_10 = _stored_rows(db_session, experiment)
    response = developer_client.put(
        f"/api/v1/experiments/{experiment.id}", json={"coverage_percentage": 37}
    )
    assert response.status_code == 200, response.text
    assert response.json()["coverage_percentage"] == 37
    db_session.refresh(experiment)
    answers = _assign_all(db_session, experiment, users)
    at_37 = _stored_rows(db_session, experiment)

    assert _variant_rows(db_session, experiment) == variants
    # (a) no stored row changed
    assert {u: at_37[u] for u in at_10} == at_10
    # (b) the enrolled set is the oracle's
    first = {u for u in users if oracle_in(u, key, 10)}
    enrolled = {u for u in users if oracle_in(u, key, 37)}
    assert set(at_10) == first
    assert set(at_37) == enrolled
    assert {u for u, a in answers.items() if a["assigned"]} == enrolled
    # (c) every enrolled user's variant is the hash's at full coverage
    for user_id in enrolled:
        assert (
            ids[str(at_37[user_id][1])] == names[oracle_variant(user_id, key, weights)]
        ), user_id
    # (d) each cohort splits as the weights say
    for label, cohort in (("first", first), ("added", enrolled - first)):
        control = sum(1 for u in cohort if ids[str(at_37[u][1])] == names[0])
        z = _z(control, len(cohort), weights[0] / 100)
        print(f"PUT {weights} {label}: {len(cohort)} users, z {z:+.2f}")
        assert abs(z) < 6, (label, z)


@pytest.mark.regression
@pytest.mark.parametrize("weights", [(50, 50), (70, 30)], ids=["50-50", "70-30"])
def test_a_raise_keeps_each_balanced_groups_places_exact(db_session, world, weights):
    """Balanced within ``tier``: after the raise every group's places are
    still ``0 .. n - 1``, each the block place its seq gives, the rows stored
    at 10 unchanged, and each variant within one block of its weight."""
    key = f"coverage-raise-bal-{weights[0]}-{weights[1]}"
    experiment = _fixed_experiment(
        db_session,
        world,
        key,
        weights,
        balance_within={"attribute": "tier", "values": ["gold", "silver"]},
    )
    users = [world.id(f"rbal{weights[0]}") for _ in range(RAISE_USERS)]
    tiers = {u: ("gold", "silver")[n % 2] for n, u in enumerate(users)}

    _cover(db_session, experiment, 10)
    _assign_all(db_session, experiment, users, tiers)
    at_10 = _stored_rows(db_session, experiment)
    _cover(db_session, experiment, 37)
    _assign_all(db_session, experiment, users, tiers)
    at_37 = _stored_rows(db_session, experiment)

    assert {u: at_37[u] for u in at_10} == at_10
    assert set(at_37) == {u for u in users if oracle_in(u, key, 37)}
    found = balance_rows(db_session, experiment.id)
    assert found.problems == [], found.problems[:10]
    assert found.outside_blocks() == 0
    names = [v.name for v in experiment.variants]
    size = 100 // math.gcd(*weights)
    for group in ("gold", "silver"):
        rows = found.groups[group]
        placed = sum(rows.in_blocks.values())
        assert rows.next_seq == placed
        for name, weight in zip(names, weights):
            off = abs(rows.in_blocks[name] - placed * weight / 100)
            print(f"{weights} {group}: {name} {rows.in_blocks[name]} of {placed}")
            assert off <= size * weight / 100, (group, name, off)


@pytest.mark.regression
@pytest.mark.parametrize("weights", [(50, 50), (70, 30)], ids=["50-50", "70-30"])
def test_the_sample_ratio_check_at_10_counts_the_enrolled_users_and_flags_nothing(
    db_session, world, weights
):
    """No reader changes: the sample ratio check counts assignment rows, so at
    10 it sees exactly the users coverage enrolled, each in the variant the
    hash gives, and their split matches the weights. A user outside coverage
    stored as the control would be counted, and flag it."""
    key = f"coverage-srm-{weights[0]}-{weights[1]}"
    experiment = _fixed_experiment(db_session, world, key, weights)
    # Fixed ids: the counts, and so the check's p-value, are the same every run.
    users = [f"srm{weights[0]}-{n}" for n in range(RAISE_USERS)]
    world.ids.extend(users)
    _cover(db_session, experiment, 10)
    _assign_all(db_session, experiment, users)

    srm = compute_srm_for_experiment(db_session, experiment.id)

    enrolled = [u for u in users if oracle_in(u, key, 10)]
    expected = {str(v.id): 0 for v in experiment.variants}
    for user_id in enrolled:
        index = oracle_variant(user_id, key, weights)
        expected[str(experiment.variants[index].id)] += 1
    print(f"{weights}: {srm.observed} of {len(enrolled)}, p {srm.p_value:.3f}")
    assert srm.observed == expected
    assert sum(srm.observed.values()) == len(enrolled)
    assert srm.warning is False


@pytest.mark.regression
def test_the_raise_writes_the_variant_rows_nothing(db_session, world):
    """The variants' rows, weights included, are what they were: coverage is
    read, never written back into the split."""
    experiment = _fixed_experiment(db_session, world, "coverage-raise-rows", (70, 30))
    before = [
        (v.id, v.name, v.traffic_allocation, v.is_control) for v in experiment.variants
    ]
    _cover(db_session, experiment, 10)
    _assign_all(db_session, experiment, [world.id("rows") for _ in range(50)])
    _cover(db_session, experiment, 37)
    db_session.expire_all()
    after = [
        (v.id, v.name, v.traffic_allocation, v.is_control)
        for v in db_session.query(Variant)
        .filter(Variant.experiment_id == experiment.id)
        .order_by(Variant.created_at, Variant.id)
    ]
    assert after == before
