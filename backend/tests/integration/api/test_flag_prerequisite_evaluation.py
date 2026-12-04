"""What the routes answer for a flag that requires another flag (#2014).

No route writes ``flag_prerequisites`` yet, so these tests write the rows
through the model, as a later release's route or a direct database write
would. Over the real routes and a real database, with real keys:

* a requirement is evaluated in the caller's environment: a key of each
  environment is answered from what that environment serves for the flag
  required, through GET and POST evaluate and ``/user``, and the ruleset of
  each lists the flag that requires it as asked of the server;
* every route gives the same answer for every user, whatever order ``/user``
  reads the flags in;
* a list no route can store (a cycle, a chain of four links, more than twenty
  flags reached) answers ``error``, logs one WARNING and writes no error-log
  row, and a flag required whose own evaluation fails leaves the flag off with
  ``prerequisite`` and writes none either, however often it is asked;
* prerequisites that cannot be read answer 500 and record nothing: no flag is
  served without them;
* the statements: a flag with prerequisites issues an exact list, and
  ``/user`` reads every list in one statement, however many flags there are;
* the stale-flag advice never calls a flag with prerequisites on for
  everyone.

The evaluation itself, with no database:
``backend/tests/unit/services/test_flag_prerequisite_evaluation.py``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from urllib.parse import quote

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from backend.app.api import deps
from backend.app.api.v1.endpoints import sdk as sdk_route
from backend.app.main import app
from backend.app.models.feature_flag import (
    FeatureFlag,
    FeatureFlagStatus,
    FlagEnvironmentSetting,
)
from backend.app.models.flag_prerequisite import FlagPrerequisite
from backend.app.models.metrics.metric import ErrorLog, RawMetric
from backend.app.models.user import UserRole
from backend.app.services import feature_flag_service as ffs
from backend.app.services import stale_flags
from backend.tests.integration.api.route_helpers import (
    api_client,
    auth,
    local_sign_in,
    make_user,
)
from backend.tests.integration.key_environments import configure, environment_key

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

FLAGS = "/api/v1/feature-flags"
RULESET = "/api/v1/sdk/ruleset"
ENVIRONMENTS = ("production", "staging")
USERS = [f"user-{n}" for n in range(20)]
#: Stored rules that raise when read (#1674): an integer too large for a float.
UNREADABLE = {
    "logical_operator": "AND",
    "groups": [
        {
            "logical_operator": "AND",
            "conditions": [
                {
                    "attribute": "location",
                    "operator": "geo_within_radius",
                    "value": {"lat": 1, "lon": 2, "radius": 10**400},
                }
            ],
        }
    ],
}


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    local_sign_in(monkeypatch)
    assert deps.get_api_key not in app.dependency_overrides


@pytest.fixture
def client(db_session):
    with api_client(db_session) as c:
        yield c


@pytest.fixture
def owner(db_session):
    return make_user(db_session, UserRole.DEVELOPER, tag="prereq")


@pytest.fixture
def keys(db_session, owner) -> Dict[str, Dict[str, str]]:
    return {
        environment: environment_key(db_session, owner, environment, "sdk:ruleset")
        for environment in ENVIRONMENTS
    }


@pytest.fixture
def make_flag(db_session, owner):
    """A flag on at 100% in production, unless told otherwise. It goes at the
    end, with its metric, error and side rows, so that no later test answers
    it (one here has stored rules that raise); its prerequisites go first:
    the database refuses to delete a flag that another flag requires."""
    made: List[Any] = []

    def make(prefix: str = "prq", **overrides) -> FeatureFlag:
        fields: Dict[str, Any] = {
            "key": f"{prefix}-{uuid.uuid4().hex[:10]}",
            "name": "Prerequisite flag",
            "status": FeatureFlagStatus.ACTIVE,
            "owner_id": owner.id,
            "rollout_percentage": 100,
        }
        fields.update(overrides)
        flag = FeatureFlag(**fields)
        db_session.add(flag)
        db_session.commit()
        made.append(flag.id)
        return flag

    yield make
    db_session.rollback()
    db_session.query(FlagPrerequisite).filter(
        FlagPrerequisite.feature_flag_id.in_(made)
        | FlagPrerequisite.prerequisite_flag_id.in_(made)
    ).delete(synchronize_session=False)
    for model in (RawMetric, ErrorLog, FlagEnvironmentSetting):
        db_session.query(model).filter(model.feature_flag_id.in_(made)).delete(
            synchronize_session=False
        )
    db_session.query(FeatureFlag).filter(FeatureFlag.id.in_(made)).delete(
        synchronize_session=False
    )
    db_session.commit()


def require(db_session, dependent, required, value=None) -> None:
    """*dependent* requires *required*: on, or serving *value*."""
    db_session.add(
        FlagPrerequisite(
            feature_flag_id=dependent.id,
            prerequisite_flag_id=required.id,
            requirement="on" if value is None else "value",
            required_value=value,
        )
    )
    db_session.commit()


def _get(client, headers, flag_key: str, user: str = "user-1", context=None):
    params = {"user_id": user}
    if context is not None:
        params["context"] = json.dumps(context)
    return client.get(
        f"{FLAGS}/evaluate/{quote(flag_key, safe='')}", params=params, headers=headers
    )


def _evaluate(client, headers, flag_key, user="user-1", context=None) -> Dict:
    answer = _get(client, headers, flag_key, user, context)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _post(client, headers, flag_key, user="user-1") -> Dict:
    answer = client.post(
        f"{FLAGS}/evaluate/{quote(flag_key, safe='')}",
        json={"user_id": user},
        headers=headers,
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _bulk(client, headers, user="user-1") -> Dict[str, bool]:
    answer = client.get(f"{FLAGS}/user/{user}", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _entry(client, headers, flag_key) -> Dict:
    answer = client.get(RULESET, headers=headers)
    assert answer.status_code == 200, answer.text
    (entry,) = [e for e in answer.json()["flags"] if e["key"] == flag_key]
    return entry


def _short(answer: Dict[str, Any]) -> list:
    return [answer["enabled"], answer["reason"]]


def _rows(db_session, model, flag) -> int:
    db_session.expire_all()
    return db_session.query(model).filter(model.feature_flag_id == flag.id).count()


# ---------------------------------------------------------------------------
# The caller's environment
# ---------------------------------------------------------------------------

#: What B is in each environment, and so what A answers there.
SAME_ENVIRONMENT = {
    # On in production; its staging side row is off.
    "off-in-staging": (
        {"is_active": False},
        [True, "rollout"],
        [False, "prerequisite"],
    ),
    # On in production; nothing configures it in staging.
    "unconfigured": (None, [True, "rollout"], [False, "prerequisite"]),
    # Off in production; on in staging.
    "on-in-staging-only": (
        {"is_active": True},
        [False, "prerequisite"],
        [True, "rollout"],
    ),
}


@pytest.mark.regression
@pytest.mark.parametrize("case", list(SAME_ENVIRONMENT))
def test_a_requirement_is_evaluated_in_the_callers_environment(
    client, db_session, keys, make_flag, case
):
    staging_side, production, staging = SAME_ENVIRONMENT[case]
    status = (
        FeatureFlagStatus.INACTIVE
        if case == "on-in-staging-only"
        else FeatureFlagStatus.ACTIVE
    )
    gate = make_flag(status=status)
    dependent = make_flag()
    configure(db_session, dependent, "staging")
    if staging_side is not None:
        configure(db_session, gate, "staging", **staging_side)
    require(db_session, dependent, gate)
    expected = {"production": production, "staging": staging}
    for environment in ENVIRONMENTS:
        headers = keys[environment]
        want = expected[environment]
        assert _short(_evaluate(client, headers, dependent.key)) == want, environment
        assert _short(_post(client, headers, dependent.key)) == want, environment
        assert _bulk(client, headers)[dependent.key] is want[0], environment
        # Active in both, so the ruleset of each asks the server about it.
        assert _entry(client, headers, dependent.key) == {
            "key": dependent.key,
            "active": True,
            "evaluation": "remote",
        }


@pytest.mark.regression
@pytest.mark.parametrize("order", ["dependent-first", "required-first"])
def test_every_route_answers_every_user_alike(
    client, db_session, keys, make_flag, order
):
    """B is on for some users. For each, GET and POST evaluate and ``/user``
    answer A alike, and as B's own answer says, whichever of the two flags
    ``/user`` reads first."""
    if order == "dependent-first":
        dependent = make_flag()
        gate = make_flag(rollout_percentage=50)
    else:
        gate = make_flag(rollout_percentage=50)
        dependent = make_flag()
    require(db_session, dependent, gate)
    headers = keys["production"]
    on_for = set()
    for user in USERS:
        gate_on = _evaluate(client, headers, gate.key, user)["enabled"]
        want = [True, "rollout"] if gate_on else [False, "prerequisite"]
        assert _short(_evaluate(client, headers, dependent.key, user)) == want
        assert _short(_post(client, headers, dependent.key, user)) == want
        bulk = _bulk(client, headers, user)
        assert (bulk[dependent.key], bulk[gate.key]) == (gate_on, gate_on), user
        if gate_on:
            on_for.add(user)
    assert 0 < len(on_for) < len(USERS)


def test_an_unmet_value_flag_serves_its_off_value(client, db_session, keys, make_flag):
    gate = make_flag(
        value_type="string",
        on_value="on-copy",
        off_value="off-copy",
        status=FeatureFlagStatus.ARCHIVED,
    )
    dependent = make_flag(value_type="number", on_value=10, off_value=2.5)
    # Its off value, the value it serves while archived: never met.
    require(db_session, dependent, gate, "off-copy")
    assert _evaluate(client, keys["production"], gate.key)["value"] == "off-copy"
    answer = _evaluate(client, keys["production"], dependent.key)
    assert (answer["enabled"], answer["reason"], answer["value"]) == (
        False,
        "prerequisite",
        2.5,
    )


# ---------------------------------------------------------------------------
# What no route can store, and a failing prerequisite
# ---------------------------------------------------------------------------


def _graph(db_session, make_flag, shape: str) -> FeatureFlag:
    if shape == "cycle":
        a, b, c = make_flag(), make_flag(), make_flag()
        require(db_session, a, b)
        require(db_session, b, c)
        require(db_session, c, b)
        return a
    if shape == "depth-4":
        chain = [make_flag() for _ in range(5)]
        for dependent, required in zip(chain, chain[1:]):
            require(db_session, dependent, required)
        return chain[0]
    root = make_flag()
    for _ in range(21):
        require(db_session, root, make_flag())
    return root


@pytest.mark.regression
@pytest.mark.parametrize("shape", ["cycle", "depth-4", "reach-21"])
def test_a_list_no_route_can_store_answers_error_and_writes_no_row(
    client, db_session, keys, make_flag, caplog, shape
):
    root = _graph(db_session, make_flag, shape)
    headers = keys["production"]
    caplog.set_level(logging.WARNING, logger=ffs.logger.name)
    caplog.clear()
    assert _short(_evaluate(client, headers, root.key)) == [False, "error"]
    warnings = [
        r
        for r in caplog.records
        if r.name == ffs.logger.name and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert f"flag:{root.key}" in warnings[0].getMessage()
    assert _bulk(client, headers)[root.key] is False
    assert _short(_post(client, headers, root.key)) == [False, "error"]
    # Three production evaluations, two metric rows each, and no error row.
    assert _rows(db_session, ErrorLog, root) == 0
    assert _rows(db_session, RawMetric, root) == 6


@pytest.mark.regression
def test_a_failing_prerequisite_leaves_the_flag_off_and_writes_no_row(
    client, db_session, keys, make_flag
):
    """B's stored rules raise when read, which only a direct database write
    leaves. A, asked 50 times, answers ``prerequisite``; no error row is
    written for either flag, and A's 50 evaluations are the only metrics."""
    gate = make_flag()
    dependent = make_flag()
    db_session.execute(
        text(
            f"UPDATE {FeatureFlag.__table__.fullname} SET targeting_rules = "
            "CAST(:rules AS jsonb) WHERE id = :id"
        ),
        {"rules": json.dumps(UNREADABLE), "id": gate.id},
    )
    db_session.commit()
    require(db_session, dependent, gate)
    headers = keys["production"]
    for n in range(50):
        answer = _evaluate(client, headers, dependent.key, f"user-{n}")
        assert _short(answer) == [False, "prerequisite"]
    assert (
        _rows(db_session, ErrorLog, gate),
        _rows(db_session, ErrorLog, dependent),
    ) == (
        0,
        0,
    )
    assert _rows(db_session, RawMetric, gate) == 0
    assert _rows(db_session, RawMetric, dependent) == 100


# ---------------------------------------------------------------------------
# Prerequisites that cannot be read
# ---------------------------------------------------------------------------


def _unreadable(*args, **kwargs):
    raise OperationalError("SELECT", {}, Exception("planted: no flag_prerequisites"))


@pytest.mark.regression
def test_prerequisites_that_cannot_be_read_answer_500_and_record_nothing(
    client, db_session, keys, make_flag, monkeypatch
):
    flag = make_flag()
    headers = keys["production"]
    monkeypatch.setattr(ffs, "prerequisite_graph", _unreadable)
    monkeypatch.setattr(ffs, "prerequisites_of", _unreadable)
    monkeypatch.setattr(sdk_route, "flags_with_prerequisites", _unreadable)
    answers = [
        _get(client, headers, flag.key).status_code,
        client.post(
            f"{FLAGS}/evaluate/{flag.key}", json={"user_id": "u"}, headers=headers
        ).status_code,
        client.get(f"{FLAGS}/user/u", headers=headers).status_code,
        client.get(RULESET, headers=headers).status_code,
    ]
    assert answers == [500, 500, 500, 500]
    assert (_rows(db_session, RawMetric, flag), _rows(db_session, ErrorLog, flag)) == (
        0,
        0,
    )


# ---------------------------------------------------------------------------
# The statements
# ---------------------------------------------------------------------------

_SHAPE = re.compile(
    r"^\s*(?:(SELECT)\b.*?\bFROM|(INSERT) INTO|(UPDATE)|(DELETE) FROM)\s+"
    r"(?:\w+\.)?\"?(\w+)\"?",
    re.DOTALL,
)


def _statements_of_get(client, db_session, headers, path) -> List[str]:
    """The shapes of the statements of one GET of *path*, after one
    unmeasured request (the key's last use is written by the first of each
    minute)."""
    client.get(path, headers=headers)
    engine, found = db_session.get_bind(), []

    def record(conn, cursor, statement, parameters, context, executemany):
        if not statement.startswith("SET search_path"):  # the test session's own
            found.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        assert client.get(path, headers=headers).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record)
    shapes = []
    for statement in found:
        match = _SHAPE.match(statement)
        assert match, statement
        verb = next(group for group in match.groups()[:4] if group)
        shapes.append(f"{verb} {match.group(5)}")
    return shapes


#: A production evaluation of a flag that requires one flag, which requires
#: none: the flag's list, then the list of the flag it requires, then that
#: flag, before the metrics (PRODUCTION_STATEMENTS in
#: test_environment_evaluation.py for a flag that requires none).
DEPENDENT_STATEMENTS = [
    "SELECT api_keys",
    "SELECT users",
    "SELECT feature_flags",
    "SELECT flag_prerequisites",
    "SELECT flag_prerequisites",
    "SELECT feature_flags",
    "INSERT raw_metrics",
    "SELECT raw_metrics",
    "INSERT raw_metrics",
    "SELECT raw_metrics",
    "SELECT feature_flags",
]


@pytest.mark.regression
def test_a_flag_with_a_prerequisite_issues_exactly_its_statements(
    client, db_session, keys, make_flag
):
    gate = make_flag()
    dependent = make_flag()
    require(db_session, dependent, gate)
    path = f"{FLAGS}/evaluate/{dependent.key}?user_id=user-1"
    found = _statements_of_get(client, db_session, keys["production"], path)
    assert found == DEPENDENT_STATEMENTS
    # In staging, one more: the side row of the flag it requires.
    configure(db_session, dependent, "staging")
    configure(db_session, gate, "staging")
    staging = _statements_of_get(client, db_session, keys["staging"], path)
    assert staging == [
        "SELECT api_keys",
        "SELECT users",
        "SELECT feature_flags",
        "SELECT flag_environment_settings",
        "SELECT flag_prerequisites",
        "SELECT flag_prerequisites",
        "SELECT feature_flags",
        "SELECT flag_environment_settings",
    ]


@pytest.mark.regression
@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_the_bulk_flags_read_every_list_in_one_statement(
    client, db_session, keys, make_flag, environment
):
    """Exactly one statement reads ``flag_prerequisites``, with one flag that
    requires another as with three. In staging, which records no metric, the
    statements are the same; in production each flag answered adds its
    metric rows."""
    path = f"{FLAGS}/user/user-1"

    def add_pair():
        gate, dependent = make_flag(), make_flag()
        for flag in (gate, dependent):
            configure(db_session, flag, "staging")
        require(db_session, dependent, gate)

    add_pair()
    one = _statements_of_get(client, db_session, keys[environment], path)
    add_pair()
    add_pair()
    three = _statements_of_get(client, db_session, keys[environment], path)
    assert one.count("SELECT flag_prerequisites") == 1
    assert three.count("SELECT flag_prerequisites") == 1
    if environment == "staging":
        assert (
            one
            == three
            == [
                "SELECT api_keys",
                "SELECT users",
                "SELECT feature_flags",
                "SELECT flag_prerequisites",
            ]
        )


# ---------------------------------------------------------------------------
# The stale-flag advice
# ---------------------------------------------------------------------------


def test_a_flag_with_prerequisites_is_never_on_for_everyone(
    client, db_session, owner, make_flag, monkeypatch
):
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=400)
    prefix = f"stale-{uuid.uuid4().hex[:6]}"
    gate = make_flag(prefix, created_at=old, updated_at=old)
    dependent = make_flag(prefix, created_at=old, updated_at=old)
    require(db_session, dependent, gate)
    # The rows were written now; the advice reads "unchanged since the cutoff"
    # from updated_at.
    for flag in (gate, dependent):
        db_session.execute(
            text(
                f"UPDATE {FeatureFlag.__table__.fullname} SET updated_at = :at, "
                "created_at = :at WHERE id = :id"
            ),
            {"at": old, "id": flag.id},
        )
    db_session.commit()
    answer = client.get(f"{FLAGS}/", params={"search": prefix}, headers=auth(owner))
    assert answer.status_code == 200, answer.text
    reasons = {item["key"]: item["stale_reasons"] for item in answer.json()["items"]}
    assert "on_for_everyone" in reasons[gate.key]
    assert "on_for_everyone" not in reasons[dependent.key]
    assert stale_flags.ON_FOR_EVERYONE == "on_for_everyone"
