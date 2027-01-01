"""The records of one flag evaluation are stored in one commit (#2755).

An evaluation with a production key stores a ``flag_evaluation`` row, a
``latency`` row and, when a targeting rule matched, a ``rule_match`` row. Over
the real routes, real keys and a real database:

* the rows are these, column by column, for each route that records an
  evaluation, each kind of key and each way a flag is decided;
* the rows of one evaluation are one transaction's, those of another flag and
  the error-log row of a failed evaluation are another's;
* one evaluation is one commit and one INSERT, and no row is read back;
* when PostgreSQL refuses a row, at the INSERT or at the COMMIT, the answer is
  the one given when it does not, none of that evaluation's rows is stored, and
  the rest of the request is answered and recorded;
* the same when PostgreSQL ends the connection at either moment.

The statements of the whole request are pinned in
``test_environment_evaluation.py``.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.app.api import deps
from backend.app.main import app
from backend.app.models.feature_flag import FeatureFlag, FeatureFlagStatus
from backend.app.models.user import UserRole
from backend.app.services.feature_flag_service import FeatureFlagService
from backend.app.services.metrics_service import MetricsService
from backend.tests.integration.api.route_helpers import (
    api_client,
    local_sign_in,
    make_user,
)
from backend.tests.integration.key_environments import configure, environment_key

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCHEMA = "test_experimentation"
FLAGS = "/api/v1/feature-flags"
US = {"country": "US"}


def _rules(rollout_percentage: int) -> Dict[str, Any]:
    """A rule for users in the US, in the native shape (it names its id)."""
    return {
        "version": "1.0",
        "rules": [
            {
                "id": "us-users",
                "rule": {
                    "operator": "and",
                    "conditions": [
                        {"attribute": "country", "operator": "eq", "value": "US"}
                    ],
                },
                "rollout_percentage": rollout_percentage,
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
    return make_user(db_session, UserRole.DEVELOPER, tag="onecommit")


@pytest.fixture
def key(db_session, owner) -> Dict[str, str]:
    return environment_key(db_session, owner, "production")


@pytest.fixture
def make_flag(db_session, owner):
    """A flag on at 100%, unless told otherwise. Turned off afterwards: the
    user route evaluates every flag that is on."""
    made: List[FeatureFlag] = []

    def make(**overrides) -> FeatureFlag:
        fields: Dict[str, Any] = {
            "key": f"one-{uuid.uuid4().hex[:10]}",
            "name": "One commit",
            "status": FeatureFlagStatus.ACTIVE,
            "owner_id": owner.id,
            "rollout_percentage": 100,
        }
        fields.update(overrides)
        flag = FeatureFlag(**fields)
        db_session.add(flag)
        db_session.commit()
        made.append(flag)
        return flag

    yield make
    db_session.rollback()
    db_session.execute(
        text(
            f"UPDATE {SCHEMA}.feature_flags SET status = 'INACTIVE' WHERE id = ANY(:i)"
        ),
        {"i": [flag.id for flag in made]},
    )
    db_session.commit()


def _ask(client, route: str, headers, flag, user: str, context=None) -> Any:
    """What *route* answers *user* for *flag*: the evaluate routes' body, or
    the flag's entry of the user route's."""
    if route == "POST evaluate":
        response = client.post(
            f"{FLAGS}/evaluate/{flag.key}",
            json={"user_id": user, "context": context},
            headers=headers,
        )
    else:
        params = {} if context is None else {"context": json.dumps(context)}
        path = f"{FLAGS}/user/{user}"
        if route == "GET evaluate":
            path = f"{FLAGS}/evaluate/{flag.key}"
            params["user_id"] = user
        response = client.get(path, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()[flag.key] if route == "GET user" else response.json()


def _rows(db_session, flag, user: str) -> List[Dict[str, Any]]:
    """Every column of the evaluation rows of *flag* for *user*, and the
    transaction that wrote each (``xmin``), by metric type."""
    db_session.rollback()
    found = db_session.execute(
        text(
            "SELECT xmin::text AS transaction, meta_data::text AS meta_data_json, *"
            f" FROM {SCHEMA}.raw_metrics"
            " WHERE feature_flag_id = :flag AND user_id = :user ORDER BY metric_type"
        ),
        {"flag": flag.id, "user": user},
    )
    return [dict(row) for row in found.mappings()]


def _errors(db_session, flag) -> List[Dict[str, Any]]:
    db_session.rollback()
    found = db_session.execute(
        text(
            f"SELECT xmin::text AS transaction, * FROM {SCHEMA}.error_logs"
            " WHERE feature_flag_id = :flag"
        ),
        {"flag": flag.id},
    )
    return [dict(row) for row in found.mappings()]


#: How a flag is decided: its fields, the context sent, whether it answers on,
#: the ``value`` of its ``flag_evaluation`` row, and the rule it names.
DECISIONS = {
    "rollout, on": ({}, None, True, 1.0, None),
    "rollout, off": ({"rollout_percentage": 0}, None, False, 0.0, None),
    "a rule matched, on": (
        {"rollout_percentage": 0, "targeting_rules": _rules(100)},
        US,
        True,
        None,
        "us-users",
    ),
    "a rule matched, off": (
        {"targeting_rules": _rules(0)},
        US,
        False,
        None,
        "us-users",
    ),
    "no rule matched": (
        {"targeting_rules": _rules(0)},
        {"country": "FR"},
        True,
        1.0,
        None,
    ),
    "inactive": ({"status": FeatureFlagStatus.INACTIVE}, None, False, None, None),
}
#: The user route answers only the flags that are on in production.
RECORDED = [
    (route, decision)
    for route in ("GET evaluate", "POST evaluate", "GET user")
    for decision in DECISIONS
    if (route, decision) != ("GET user", "inactive")
]


@pytest.mark.parametrize("scopes", [None, "sdk:ruleset"], ids=["no-scope", "scoped"])
@pytest.mark.parametrize("route, decision", RECORDED)
def test_an_evaluation_stores_these_rows(
    client, db_session, owner, make_flag, route, decision, scopes
):
    """Every column of every row. These are the rows 0.54.0 stores: this test
    passes on it unchanged."""
    fields, context, enabled, value, rule = DECISIONS[decision]
    flag = make_flag(**fields)
    headers = environment_key(db_session, owner, "production", scopes)
    user = f"u-{uuid.uuid4().hex[:8]}"

    before = datetime.utcnow()
    answer = _ask(client, route, headers, flag, user, context)
    after = datetime.utcnow()
    assert (answer if route == "GET user" else answer["enabled"]) is enabled

    rows = _rows(db_session, flag, user)
    expected = {"flag_evaluation": (value, rule), "latency": (None, None)}
    if rule is not None:
        expected["rule_match"] = (None, rule)
    assert [row["metric_type"] for row in rows] == sorted(expected)
    assert len({row["id"] for row in rows}) == len(rows)
    for row in rows:
        row = dict(row)
        for stamp in ("timestamp", "created_at", "updated_at"):
            assert before <= row.pop(stamp) <= after
        assert isinstance(row.pop("id"), uuid.UUID)
        del row["transaction"]
        stored = row.pop("value")
        expected_value, expected_rule = expected[row["metric_type"]]
        if row["metric_type"] == "latency":
            assert 0 <= stored < 60_000
        else:
            assert stored == expected_value
        assert row == {
            "metric_type": row["metric_type"],
            "feature_flag_id": flag.id,
            "targeting_rule_id": expected_rule,
            "user_id": user,
            "segment_id": None,
            "count": 1,
            "meta_data": None,
            "meta_data_json": "null",  # JSON's null, not SQL's: as before
        }


@pytest.mark.parametrize("environment", ["staging", "development"])
@pytest.mark.parametrize("route", ["GET evaluate", "POST evaluate", "GET user"])
def test_a_key_of_another_environment_still_stores_no_row(
    client, db_session, owner, make_flag, route, environment
):
    flag = make_flag(rollout_percentage=0)
    configure(db_session, flag, environment, targeting_rules=_rules(100))
    headers = environment_key(db_session, owner, environment)
    answer = _ask(client, route, headers, flag, "u-other", US)
    assert (answer if route == "GET user" else answer["enabled"]) is True
    assert _rows(db_session, flag, "u-other") == []


@pytest.mark.regression
@pytest.mark.parametrize("route", ["GET evaluate", "POST evaluate"])
def test_the_rows_of_one_evaluation_are_one_transaction(
    client, db_session, key, make_flag, route
):
    flag = make_flag(targeting_rules=_rules(100))
    _ask(client, route, key, flag, "u-1", US)
    rows = _rows(db_session, flag, "u-1")
    assert len(rows) == 3
    assert len({row["transaction"] for row in rows}) == 1


@pytest.mark.regression
def test_each_flag_of_the_user_route_is_a_transaction_of_its_own(
    client, db_session, key, make_flag
):
    flags = [make_flag(targeting_rules=_rules(100)) for _ in range(3)]
    _ask(client, "GET user", key, flags[0], "u-1", US)
    transactions = []
    for flag in flags:
        rows = _rows(db_session, flag, "u-1")
        assert len(rows) == 3
        transactions.append({row["transaction"] for row in rows})
    assert [len(each) for each in transactions] == [1, 1, 1]
    assert len(set.union(*transactions)) == 3


# ---------------------------------------------------------------------------
# What one evaluation costs
# ---------------------------------------------------------------------------


@contextmanager
def _counting(engine) -> Iterator[Dict[str, Any]]:
    """The statements and the commits *engine* issues inside the block."""
    seen: Dict[str, Any] = {"statements": [], "commits": 0}

    def statement(conn, cursor, sql, parameters, context, executemany):
        words = sql.replace(f"{SCHEMA}.", "").split()
        if words[0] != "SET":  # the test session's own search_path
            table = words[words.index("INTO" if "INTO" in words else "FROM") + 1]
            seen["statements"].append(f"{words[0]} {table}")

    def commit(conn):
        seen["commits"] += 1

    event.listen(engine, "before_cursor_execute", statement)
    event.listen(engine, "commit", commit)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", statement)
        event.remove(engine, "commit", commit)


@pytest.mark.regression
@pytest.mark.parametrize("context, rows", [(None, 2), (US, 3)], ids=["rollout", "rule"])
def test_one_evaluation_is_one_commit_and_one_insert(
    db_session, make_flag, context, rows
):
    """0.54.0: two commits and five statements without a rule match (the
    prerequisites, then an INSERT and a SELECT for each row), three commits and
    seven statements with one."""
    flag = make_flag(targeting_rules=_rules(100))
    session = sessionmaker(
        bind=db_session.get_bind(), autocommit=False, autoflush=False
    )()
    try:
        row = session.get(FeatureFlag, flag.id)
        with _counting(session.get_bind()) as seen:
            FeatureFlagService(session).evaluate_flag_detailed(row, "u-1", context)
    finally:
        session.close()
    assert seen == {
        "statements": ["SELECT flag_prerequisites", "INSERT raw_metrics"],
        "commits": 1,
    }
    assert len(_rows(db_session, flag, "u-1")) == rows


# ---------------------------------------------------------------------------
# A write PostgreSQL refuses
# ---------------------------------------------------------------------------


@pytest.fixture
def refuse(db_session):
    """``refuse(table, moment, flag, metric_type)``: PostgreSQL raises on such a
    row of *flag*, when it is inserted (``insert``) or when its transaction
    commits (``commit``, a deferred constraint trigger)."""
    made: List[tuple] = []

    def install(table: str, moment: str, flag, metric_type: Optional[str] = None):
        name = f"refuse_{uuid.uuid4().hex[:8]}"
        condition = f"NEW.feature_flag_id = '{flag.id}'"
        if metric_type is not None:
            condition += f" AND NEW.metric_type = '{metric_type}'"
        kind, when = {
            "insert": ("TRIGGER", "BEFORE INSERT ON {t} FOR EACH ROW"),
            "commit": (
                "CONSTRAINT TRIGGER",
                "AFTER INSERT ON {t} DEFERRABLE INITIALLY DEFERRED FOR EACH ROW",
            ),
        }[moment]
        db_session.rollback()
        db_session.execute(
            text(
                f"CREATE FUNCTION {SCHEMA}.{name}() RETURNS trigger LANGUAGE plpgsql"
                f" AS $$ BEGIN RAISE EXCEPTION 'refused at the {moment}'; END $$"
            )
        )
        db_session.execute(
            text(
                f"CREATE {kind} {name} {when.format(t=f'{SCHEMA}.{table}')}"
                f" WHEN ({condition}) EXECUTE FUNCTION {SCHEMA}.{name}()"
            )
        )
        db_session.commit()
        made.append((table, name))

    yield install
    db_session.rollback()
    for table, name in made:
        db_session.execute(text(f"DROP TRIGGER {name} ON {SCHEMA}.{table}"))
        db_session.execute(text(f"DROP FUNCTION {SCHEMA}.{name}()"))
    db_session.commit()


MOMENTS = pytest.mark.parametrize("moment", ["insert", "commit"])


@pytest.mark.regression
@MOMENTS
@pytest.mark.parametrize("route", ["GET evaluate", "POST evaluate"])
@pytest.mark.parametrize("refused", ["flag_evaluation", "latency", "rule_match"])
def test_a_refused_row_leaves_the_answer_and_stores_none(
    client, db_session, key, make_flag, refuse, route, moment, refused
):
    """A string flag, so that the answer needs the flag's row again after the
    write: its ``value`` is the rule's answer, never an error or the off one."""
    flag = make_flag(
        value_type="string",
        on_value="blue",
        off_value="grey",
        targeting_rules=_rules(100),
    )
    expected = _ask(client, route, key, flag, "u-stored", US)
    assert (expected["enabled"], expected["value"]) == (True, "blue")
    assert len(_rows(db_session, flag, "u-stored")) == 3

    refuse("raw_metrics", moment, flag, refused)
    assert _ask(client, route, key, flag, "u-refused", US) == expected
    assert _rows(db_session, flag, "u-refused") == []


@pytest.mark.regression
@MOMENTS
def test_the_other_flags_of_the_request_are_answered_and_recorded(
    client, db_session, key, make_flag, refuse, moment
):
    flags = [make_flag() for _ in range(3)]
    for flag in flags[:2]:
        refuse("raw_metrics", moment, flag, "latency")
    response = client.get(f"{FLAGS}/user/u-many", headers=key)
    assert response.status_code == 200, response.text
    assert [response.json()[flag.key] for flag in flags] == [True] * 3
    assert [len(_rows(db_session, flag, "u-many")) for flag in flags] == [0, 0, 2]


@contextmanager
def _terminated(engine, moment: str) -> Iterator[List[int]]:
    """PostgreSQL ends the connection that writes the evaluation's rows, as its
    INSERT (``insert``) or its COMMIT (``commit``) is about to go out. Yields
    the ended connections' process ids."""
    other = create_engine(engine.url, poolclass=NullPool)
    ended: List[int] = []
    writing: List[int] = []

    def end(connection) -> None:
        pid = connection.connection.dbapi_connection.info.backend_pid
        with other.connect() as connected:
            assert connected.scalar(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
        ended.append(pid)

    def statement(connection, cursor, sql, parameters, context, executemany):
        if sql.startswith(f"INSERT INTO {SCHEMA}.raw_metrics") and not writing:
            writing.append(1)
            if moment == "insert":
                end(connection)

    def commit(connection):
        if moment == "commit" and writing and not ended:
            end(connection)

    event.listen(engine, "before_cursor_execute", statement)
    event.listen(engine, "commit", commit)
    try:
        yield ended
    finally:
        event.remove(engine, "before_cursor_execute", statement)
        event.remove(engine, "commit", commit)
        other.dispose()


@pytest.mark.regression
@MOMENTS
@pytest.mark.parametrize("route", ["GET evaluate", "POST evaluate", "GET user"])
def test_a_lost_connection_leaves_the_answer_and_stores_none(
    client, db_session, key, make_flag, route, moment, caplog
):
    flag = make_flag(targeting_rules=_rules(100))
    expected = _ask(client, route, key, flag, "u-stored", US)
    with _terminated(db_session.get_bind(), moment) as ended:
        assert _ask(client, route, key, flag, "u-lost", US) == expected
    assert len(ended) == 1
    assert _rows(db_session, flag, "u-lost") == []
    (said,) = [m for m in caplog.messages if "Failed to record metrics" in m]
    assert said == f"Failed to record metrics for flag {flag.key}: OperationalError"
    # The next request has a connection again, and is recorded.
    assert _ask(client, route, key, flag, "u-next", US) == expected
    assert len(_rows(db_session, flag, "u-next")) == 3


def test_a_flag_deleted_during_its_evaluation_still_answers_500(
    client, db_session, key, make_flag, monkeypatch
):
    """As before #2755: its records name a flag that is gone, and neither they
    nor its value can be read or stored."""
    flag = make_flag(targeting_rules=_rules(100))
    flag_id, flag_key = flag.id, flag.key
    real = MetricsService.record_flag_evaluation

    def after_a_delete(**kwargs):
        with create_engine(db_session.get_bind().url, poolclass=NullPool).begin() as c:
            c.execute(
                text(f"DELETE FROM {SCHEMA}.feature_flags WHERE id = :i"),
                {"i": flag_id},
            )
        return real(**kwargs)

    monkeypatch.setattr(
        MetricsService, "record_flag_evaluation", staticmethod(after_a_delete)
    )
    unhandled = TestClient(app, raise_server_exceptions=False)
    response = unhandled.get(
        f"{FLAGS}/evaluate/{flag_key}",
        params={"user_id": "u-1", "context": json.dumps(US)},
        headers=key,
    )
    db_session.rollback()
    assert response.status_code == 500


# ---------------------------------------------------------------------------
# The error-log row
# ---------------------------------------------------------------------------

#: Stored rules the engine cannot read, as only a direct database write leaves
#: them: the evaluation raises, and is answered off with ``reason: "error"``.
UNREADABLE = [{"type": "user_id", "user_ids": ["u-err"], "percentage": "many"}]


def test_a_failed_evaluation_stores_its_error_row_in_its_own_transaction(
    client, db_session, key, make_flag
):
    flag = make_flag(targeting_rules=UNREADABLE)
    answer = _ask(client, "GET evaluate", key, flag, "u-err")
    assert (answer["enabled"], answer["reason"]) == (False, "error")

    rows, errors = _rows(db_session, flag, "u-err"), _errors(db_session, flag)
    assert [(row["metric_type"], row["targeting_rule_id"]) for row in rows] == [
        ("flag_evaluation", None),
        ("latency", None),
    ]
    assert rows[0]["value"] is None
    assert [(e["error_type"], e["user_id"]) for e in errors] == [
        ("flag_evaluation_error", "u-err")
    ]
    assert errors[0]["transaction"] not in {row["transaction"] for row in rows}


@pytest.mark.regression
@MOMENTS
def test_a_refused_error_row_keeps_the_evaluations_rows_and_the_answer(
    client, db_session, key, make_flag, refuse, moment
):
    flag = make_flag(targeting_rules=UNREADABLE)
    refuse("error_logs", moment, flag)
    answer = _ask(client, "GET evaluate", key, flag, "u-err")
    assert (answer["enabled"], answer["reason"]) == (False, "error")
    assert len(_rows(db_session, flag, "u-err")) == 2
    assert _errors(db_session, flag) == []
