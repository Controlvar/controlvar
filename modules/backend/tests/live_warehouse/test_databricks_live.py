"""The Databricks connector against a real SQL warehouse (founder-run; never in CI).

Run with ``WAREHOUSE_LIVE_TARGET=databricks`` and the variables the runbook
lists (``harness.DBX_REQUIRED``)::

    pytest -p no:cacheprovider --tb=short -m warehouse_live modules/backend/tests/live_warehouse/

The session does not start while any ``DATABRICKS_*`` variable is set, while
anyone but its owner can read the client secret file, or until
``WAREHOUSE_LIVE_DBX_WAREHOUSE_TIMEOUT_SECONDS`` declares the warehouse's own
``STATEMENT_TIMEOUT`` (read by hand, with the warehouse's size and auto-stop,
before the first statement).  The client is built as a saved warehouse is,
from its credential blob (``harness.databricks_client``), and every request
it sends is recorded (``harness.record_databricks``); the sign-in answer
without its body.  Every statement is one submit that asks the server to
wait at most ``databricks.WAIT_SECONDS`` and to cancel the statement there;
nothing but the sign-in and the submit is sent, and the evidence's
``exchange_problems`` lists any other request that was answered.

``harness.DBX_CHECK_CLASSES`` names what each check holds the warehouse to.
Each ``assert`` in a check is one of: (i) a product property (the numbers,
the refusal code), (ii) what the connector computed, against an independent
reading of the same answer, or (iii) a contract Databricks documents (a
statement still running when the server's wait ends is answered
``CANCELED``).  Any other engine fact is recorded, never asserted: a
"recorded" check has no ``assert`` at all.
"""

from __future__ import annotations

import calendar
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import urlencode

import pytest

from modules.backend.app.core.warehouse_identifiers import (
    DATABRICKS,
    render_column,
    render_table,
)
from modules.backend.app.services import warehouse_runner
from modules.backend.app.services.warehouse_clients import WarehouseClient
from modules.backend.app.services.warehouse_query_builder import (
    DATABRICKS_SQL,
    AnalysisWindow,
    AssignmentMapping,
    BuiltQuery,
    MetricMapping,
    build_assignment_preview_query,
    build_metric_preview_query,
    build_metric_query,
)
from modules.backend.app.services.warehouse_sufficient_stats import (
    parse_float,
    parse_metric_rows,
)
from modules.backend.app.warehouse import databricks
from modules.backend.app.warehouse.databricks import DatabricksAdapter, statement_state
from modules.backend.app.warehouse.deadlines import Deadline
from modules.backend.app.warehouse.errors import WarehouseError, WarehouseErrorCode
from modules.backend.tests.live_warehouse import harness

pytestmark = pytest.mark.warehouse_live

C = WarehouseErrorCode

#: A read without a grant, a missing table and a wrong warehouse id are each
#: refused with one of these; which one is recorded, never asserted.
REFUSED_CODES: FrozenSet[WarehouseErrorCode] = frozenset(
    {C.PERMISSION_DENIED, C.OBJECT_NOT_FOUND, C.UNRECOGNISED_WAREHOUSE_ERROR}
)
#: A write may also be refused as not a single SELECT.
CREATE_REFUSED_CODES: FrozenSet[WarehouseErrorCode] = REFUSED_CODES | {C.NOT_A_SELECT}
#: The one token request with another scope, which must be refused.
ALL_APIS_SCOPE = "all-apis"
#: Reads a table (``range``), so the engine adds the two values rather than
#: folding a constant; what it returns is recorded.
WIRE_PROBE_SQL = (
    "SELECT CAST(SUM(CASE WHEN id = 0 THEN 0.1D ELSE 0.2D END) AS STRING) AS v "
    "FROM range(0, 2)"
)
#: A TIMESTAMP_NTZ on the day US Eastern time moves to daylight time; read as
#: UTC it is this epoch second, and in any zone with another offset it is not.
NTZ_TIMESTAMP = "2026-03-08 02:30:00"
NTZ_EPOCH = calendar.timegm(datetime(2026, 3, 8, 2, 30).timetuple())
#: A window in which the fixture has no rows.
EMPTY_WINDOW = AnalysisWindow(
    datetime(2026, 8, 1, tzinfo=timezone.utc), datetime(2026, 8, 2, tzinfo=timezone.utc)
)
SCOPE_STOP = (
    "a submit under the token's scope was not answered 200: stop the run here "
    "and report it. No other scope is tried."
)
#: The scope check's quick statement did not finish inside the server's wait:
#: a warehouse that is not ready, which is not the scope's doing.
NOT_READY = (
    f"warehouse not ready within {databricks.WAIT_SECONDS} s: SELECT 1 was not "
    "answered SUCCEEDED with [['1']] (this is not a scope stop)"
)


@dataclass
class DatabricksSession:
    config: Any
    recorder: Any
    check: Callable[[], Optional[str]]
    client: WarehouseClient
    exposures: Tuple[str, str, str]
    events: Tuple[str, str, str]
    columns: Dict[str, Dict[str, str]]

    @property
    def adapter(self) -> DatabricksAdapter:
        return self.client.adapter

    def deadline(self, seconds: float = 0) -> Deadline:
        return Deadline(seconds or self.config.query_timeout_seconds + 30)

    def table(self, name: str) -> Tuple[str, str, str]:
        return (self.config.catalog, self.config.schema, name)


@pytest.fixture(scope="session")
def dbx(live_config, recorder, current_check) -> DatabricksSession:
    """The client the checks share.  Building it sends nothing."""
    client = harness.databricks_client(live_config)
    harness.record_databricks(client.adapter, recorder, current_check)
    return DatabricksSession(
        config=live_config,
        recorder=recorder,
        check=current_check,
        client=client,
        exposures=(live_config.catalog, live_config.schema, harness.EXPOSURES_TABLE),
        events=(live_config.catalog, live_config.schema, harness.EVENTS_TABLE),
        columns={},
    )


def _recorded_client(dbx: DatabricksSession, **changes: Any) -> WarehouseClient:
    """Another client from the same blob with one value changed, recorded the same way."""
    client = harness.databricks_client(dbx.config, **changes)
    harness.record_databricks(client.adapter, dbx.recorder, dbx.check)
    return client


@pytest.fixture(scope="session")
def fixture_arrays():
    return harness.live_fixture()


@pytest.fixture(scope="session")
def reference(fixture_arrays):
    return harness.exact_reference(*fixture_arrays)


@pytest.fixture(scope="session")
def columns(dbx, recorder) -> Dict[str, Dict[str, str]]:
    if not dbx.columns:
        for name, table, wanted in (
            ("exposures", dbx.exposures, harness.EXPOSURE_COLUMNS),
            ("events", dbx.events, harness.EVENT_COLUMNS),
        ):
            reported = dbx.adapter.table_columns(table, dbx.deadline())
            recorder.record("dbx_table_columns", **{name: [list(c) for c in reported]})
            dbx.columns[name] = harness.resolve_fixture_columns(
                dbx.client, reported, wanted
            )
    return dbx.columns


def _built(sql: str, tables=frozenset()) -> BuiltQuery:
    return BuiltQuery(kind="preview", dialect="databricks", sql=sql, tables=tables)


def _long_sql() -> str:
    """The statement both cancel checks leave for the server to cancel.

    A COUNT over a cross join alone came back SUCCEEDED inside both waits on
    a real warehouse, so there was nothing to cancel.  This one adds a
    predicate over both sides for the engine to evaluate on each of the
    10**12 pairs.  It reads no table, so the time-limit check declares none.
    Kept byte for byte: a 5 s wait cancelled this text on a real warehouse,
    and any other text is untried.
    """
    return (
        "SELECT COUNT(*) AS n FROM range(0, 1000000) AS a "
        "CROSS JOIN range(0, 1000000) AS b WHERE pmod(a.id + b.id, 7) = 3"
    )


def _refusal(exc: WarehouseError) -> Dict[str, Any]:
    return {
        "refused": exc.code.value,
        "vendor_code": exc.vendor_code,
        "http_status": exc.http_status,
    }


def _record_only(read: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """An engine fact for the evidence: whatever happens, it fails no check."""
    try:
        return read()
    except WarehouseError as exc:
        return _refusal(exc)
    except Exception as exc:  # recorded by its type, never its text
        return {"error": type(exc).__name__}


def _rows(result: Any) -> Dict[str, Any]:
    return {
        "rows": [dict(row) for row in result.rows],
        "statement_id": result.statement_handle,
    }


def _executed(adapter: DatabricksAdapter, sql: str) -> Dict[str, Any]:
    """A statement of our choosing, waited for by the server: its columns and rows."""
    statement_id, names, rows, _ = adapter._execute(sql, Deadline(60))
    return {"columns": names, "rows": rows, "statement_id": statement_id}


def _path(exchange: Dict[str, Any]) -> str:
    return str((exchange.get("request") or {}).get("path") or "")


def _is_submit(exchange: Dict[str, Any]) -> bool:
    request = exchange.get("request") or {}
    return request.get("method") == "POST" and _path(exchange) == (
        databricks.STATEMENTS_PATH
    )


def _is_cancel(exchange: Dict[str, Any]) -> bool:
    path = _path(exchange)
    return (
        (exchange.get("request") or {}).get("method") == "POST"
        and path.startswith(databricks.STATEMENTS_PATH + "/")
        and path.endswith("/cancel")
    )


def _states(recorder: Any, since: int) -> List[Dict[str, Any]]:
    """Each statement state read since exchange ``since``, labelled by what read it."""
    seen: List[Dict[str, Any]] = []
    for exchange in recorder.exchanges[since:]:
        if not _path(exchange).startswith(databricks.STATEMENTS_PATH):
            continue
        if _is_cancel(exchange):
            source = "cancel"
        elif _is_submit(exchange):
            source = "submit"
        else:
            source = "poll"
        body = exchange.get("body")
        state = statement_state(body) if isinstance(body, dict) else ""
        seen.append(
            {"source": source, "status": exchange.get("status"), "state": state or None}
        )
    return seen


def _submitted_ids(recorder: Any, since: int) -> List[str]:
    """The statement id of each submit since exchange ``since``, each passed by
    the connector's own rule before it is used."""
    return [
        DatabricksAdapter._statement_id(exchange["body"])
        for exchange in recorder.exchanges[since:]
        if _is_submit(exchange) and isinstance(exchange.get("body"), dict)
    ]


def _data_array(answer: Any) -> Any:
    """``result.data_array`` of a raw answer, or None."""
    result = answer.get("result") if isinstance(answer, dict) else None
    return result.get("data_array") if isinstance(result, dict) else None


def _failed_answers(recorder: Any) -> Dict[str, Any]:
    """Each FAILED answer recorded so far: its API code (``status.error.error_code``),
    its SQL state (``status.sql_state``, where a FAILED answer carries it), and
    whether ``status.error`` carries a SQL state as well."""
    answers: List[Dict[str, Any]] = []
    for exchange in recorder.exchanges:
        body = exchange.get("body")
        if not isinstance(body, dict) or statement_state(body) != "FAILED":
            continue
        status = body.get("status")
        status = status if isinstance(status, dict) else {}
        error = status.get("error")
        error = error if isinstance(error, dict) else {}
        answers.append(
            {
                "check": exchange.get("check"),
                "error_code": error.get("error_code"),
                "has_sql_state": "sql_state" in status,
                "sql_state": status.get("sql_state"),
                "error_has_sql_state": "sql_state" in error,
            }
        )
    return {
        "failed": len(answers),
        "with_sql_state": sum(1 for a in answers if a["has_sql_state"]),
        "answers": answers,
    }


def _iso(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _iso(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_iso(v) for v in value]
    return value.isoformat() if isinstance(value, datetime) else value


def _preview(
    client: WarehouseClient, built: BuiltQuery, kind: str, is_mean: bool, deadline
) -> Dict[str, Any]:
    """One source preview, as ``POST .../preview`` runs it (the runner's own step)."""
    return warehouse_runner.execute_preview(
        client,
        built,
        kind,
        is_mean,
        harness.NullSession,
        warehouse_runner.utc_now,
        deadline,
        uuid.UUID(int=0),
    )


def _previews(
    dbx: DatabricksSession,
    columns: Dict[str, Dict[str, str]],
    window: AnalysisWindow,
) -> Dict[str, Dict[str, Any]]:
    """Both source previews over ``window``, built by the endpoint's builders.
    A preview the connector refuses is kept as its refusal."""
    a, e = columns["exposures"], columns["events"]
    queries = {
        "assignment": (
            build_assignment_preview_query(
                DATABRICKS_SQL,
                AssignmentMapping(
                    dbx.exposures,
                    a["user_id"],
                    a["experiment_key"],
                    a["variant"],
                    a["exposed_at"],
                ),
                window,
                harness.EXPERIMENT_KEY,
            ),
            False,
        ),
        "metric": (
            build_metric_preview_query(
                DATABRICKS_SQL,
                MetricMapping(
                    dbx.events, e["user_id"], e["event_at"], "mean", e["amount"]
                ),
                window,
            ),
            True,
        ),
    }
    summaries: Dict[str, Dict[str, Any]] = {}
    for kind, (built, is_mean) in queries.items():
        try:
            summaries[kind] = _preview(dbx.client, built, kind, is_mean, dbx.deadline())
        except WarehouseError as exc:
            summaries[kind] = _refusal(exc)
    return summaries


def _refused(call: Callable[[], Any]) -> Optional[WarehouseError]:
    try:
        call()
    except WarehouseError as exc:
        return exc
    return None


# -- the checks, in order -------------------------------------------------------------


def test_dbx_sign_in_oauth(dbx, recorder):
    """The service principal's secret is exchanged for a token, and no statement
    is sent (so a stopped warehouse stays stopped for the cold start).  The
    answer is kept without its body, and the token is searched for."""
    since = len(recorder.exchanges)
    with dbx.adapter._client(Deadline(30)) as client:
        token = dbx.adapter.access_token(client)
    issued = isinstance(token, str) and bool(token)
    registered = token in recorder.secrets
    exchanges = recorder.exchanges[since:]
    asked = [x for x in exchanges if _path(x) == databricks.TOKEN_PATH]
    statuses = [x.get("status") for x in asked]
    body_kept = any("body" in x for x in asked)
    keys_seen = all("access_token" in (x.get("body_keys") or []) for x in asked)
    statements = sum(
        1 for x in exchanges if _path(x).startswith(databricks.STATEMENTS_PATH)
    )
    recorder.record(
        "dbx_sign_in_oauth",
        statuses=statuses,
        body_keys=[x.get("body_keys") for x in asked],
        body_kept=body_kept,
        statements_sent=statements,
    )
    assert issued and registered  # (i) a token, and the search looks for it
    assert statuses == [200]
    assert not body_kept and keys_seen  # (i) the answer is kept without its body
    assert statements == 0


def test_dbx_cold_start(dbx, recorder):
    """Recorded, never asserted: how the warehouse the runbook stopped answers
    the warehouse test, how long it takes, and the states read.  If the test
    did not pass, one statement is run with at most
    ``harness.DBX_COLD_START_FALLBACK_SECONDS``, and its states are recorded."""
    since = len(recorder.exchanges)
    started = time.monotonic()
    tested = _record_only(
        lambda: {
            "session_offset": dbx.adapter.check_connection(Deadline(60)).session_offset
        }
    )
    seconds = round(time.monotonic() - started, 1)
    states = _states(recorder, since)
    fallback: Dict[str, Any] = {}
    if "session_offset" not in tested:
        again = len(recorder.exchanges)
        started = time.monotonic()
        fallback = _record_only(
            lambda: _rows(
                dbx.adapter.run_query(
                    _built("SELECT 1 AS v"),
                    Deadline(harness.DBX_COLD_START_FALLBACK_SECONDS),
                )
            )
        )
        fallback = {
            **fallback,
            "seconds": round(time.monotonic() - started, 1),
            "states": _states(recorder, again),
        }
    recorder.record(
        "dbx_cold_start",
        warehouse_test=tested,
        seconds=seconds,
        states=states,
        fallback=fallback,
    )


def test_dbx_scope_wait_and_server_cancel(dbx, recorder):
    """Under the token the connector asks for, two submits, exactly as the
    connector builds them: ``SELECT 1`` with the full wait is answered
    SUCCEEDED with its row in the submit's own answer, and a statement still
    running at a 5 s wait is cancelled by the server (CANCELED).  No statement
    request but the two submits is sent (a sign-in only if no token is held).
    Raw submits, because a column named ``1`` is not one the connector
    reads."""
    adapter = dbx.adapter
    since = len(recorder.exchanges)
    seen: Dict[str, Any] = {}
    refused = None
    try:
        with adapter._client(Deadline(60)) as client:
            token = adapter.access_token(client)
            quick = adapter._submit(
                client,
                token,
                adapter.submit_body("SELECT 1", databricks.WAIT_SECONDS),
            )
            seen["quick_state"] = statement_state(quick) or None
            seen["quick_rows"] = _data_array(quick)
            slow = adapter._submit(
                client,
                token,
                adapter.submit_body(_long_sql(), databricks.MIN_STATEMENT_SECONDS),
            )
            seen["slow_state"] = statement_state(slow) or None
    except WarehouseError as exc:
        refused = exc
    states = _states(recorder, since)
    recorder.record(
        "dbx_scope_wait_and_server_cancel",
        **seen,
        states=states,
        refused=_refusal(refused) if refused is not None else None,
    )
    # (i) the scope the product asks for: each submit answered 200
    assert refused is None or refused.http_status is None, SCOPE_STOP
    assert refused is None, _refusal(refused)  # (i) an answer the connector reads
    quick_answer = (seen.get("quick_state"), seen.get("quick_rows"))
    assert quick_answer == ("SUCCEEDED", [["1"]]), NOT_READY  # (i)
    assert seen.get("slow_state") == "CANCELED", seen.get("slow_state")  # (iii)
    assert [s["source"] for s in states] == ["submit", "submit"], states  # (i)


def test_dbx_timezone(dbx, recorder):
    """The warehouse test's session offset is +00:00, which it gives only for a
    zone named as UTC.  ``current_timezone()`` itself is recorded."""
    check = dbx.adapter.check_connection(Deadline(60))
    zone = _record_only(
        lambda: _rows(
            dbx.adapter.run_query(
                _built("SELECT current_timezone() AS zone"), dbx.deadline()
            )
        )
    )
    recorder.record(
        "dbx_timezone", session_offset=check.session_offset, current_timezone=zone
    )
    assert check.session_offset == databricks.UTC_OFFSET  # (i)


def test_dbx_wire_probe(dbx, recorder):
    """The warehouse test passes.  Recorded, never asserted: the text a table
    read gives for binary64's 0.1 + 0.2 (dbx_load_fidelity measures digits)."""
    check = dbx.adapter.check_connection(Deadline(60))
    probe = _record_only(
        lambda: _rows(dbx.adapter.run_query(_built(WIRE_PROBE_SQL), dbx.deadline()))
    )
    rows = probe.get("rows") or []
    text = rows[0].get("v") if rows and isinstance(rows[0], dict) else None
    recorder.record(
        "dbx_wire_probe",
        sql=WIRE_PROBE_SQL,
        probe=probe,
        reads_exactly=text == harness.WIRE_PROBE_TEXT,
    )
    assert check.session_offset == databricks.UTC_OFFSET  # (i) the test passes


def test_dbx_table_columns(columns, recorder):
    """DESCRIBE's type names are ones the product accepts (the pairs are recorded)."""
    recorder.record("dbx_table_columns", resolved=columns)
    assert set(columns["exposures"]) == set(harness.EXPOSURE_COLUMNS)
    assert set(columns["events"]) == set(harness.EVENT_COLUMNS)


def test_dbx_ntz_column(dbx, recorder):
    """A TIMESTAMP_NTZ value, cast as the generated SQL casts a time column, is
    read as UTC."""
    d = DATABRICKS_SQL
    epoch = d.epoch_seconds(d.time_column("t"))  # type: ignore[misc]
    sql = f"SELECT {epoch} AS v FROM VALUES (TIMESTAMP_NTZ '{NTZ_TIMESTAMP}') AS x(t)"
    result = dbx.adapter.run_query(_built(sql), dbx.deadline())
    value = result.rows[0].get("v") if len(result.rows) == 1 else None
    recorder.record(
        "dbx_ntz_column",
        sql=sql,
        epoch=value,
        expected=NTZ_EPOCH,
        statement_id=result.statement_handle,
    )
    assert value == str(NTZ_EPOCH)  # (i)


def test_dbx_ansi_cast(dbx, columns, recorder):
    """A mean metric over a text column (``kind``), previewed as the endpoint
    does: refused as unrecognised (a failed statement), or every value counted
    as null.  Which one happened is recorded."""
    e = columns["events"]
    built = build_metric_preview_query(
        DATABRICKS_SQL,
        MetricMapping(dbx.events, e["user_id"], e["event_at"], "mean", e["kind"]),
        AnalysisWindow(harness.WINDOW_START, harness.WINDOW_END),
    )
    summary: Dict[str, Any] = {}
    refused = None
    try:
        summary = _preview(dbx.client, built, "metric", True, dbx.deadline())
    except WarehouseError as exc:
        refused = exc
    if refused is not None:
        outcome = "refused"
        problems = harness.refusal_problems(
            refused, {C.UNRECOGNISED_WAREHOUSE_ERROR}, statement_only=True
        )
    else:
        outcome = "counted as null"
        total, nulls = summary.get("total_rows"), summary.get("null_value_rows")
        counted = type(total) is int and total > 0 and nulls == total
        problems = [] if counted else [f"{nulls} of {total} values counted as null"]
    recorder.record(
        "dbx_ansi_cast",
        sql_sha256=built.sha256,
        outcome=outcome,
        refused=_refusal(refused) if refused is not None else None,
        summary=_iso(summary),
        problems=problems,
    )
    assert not problems, problems  # (i) never a number read from text


def test_dbx_load_fidelity(dbx, columns, fixture_arrays, recorder):
    """The loaded amounts are exactly the fixture's binary64 values (a few spot
    rows), read through the connector: a table read's digits."""
    control, treatment = fixture_arrays
    wanted = {
        "control-0": float(control[0]),
        "control-1": float(control[1]),
        "treatment-0": float(treatment[0]),
        f"treatment-{len(treatment) - 1}": float(treatment[-1]),
    }
    e = columns["events"]
    unit = render_column(DATABRICKS, e["user_id"], "user_id")
    amount = render_column(DATABRICKS, e["amount"], "amount")
    ids = ", ".join(f"'{u}'" for u in wanted)  # fixed ids of [a-z0-9-]
    sql = (
        f"SELECT CAST({unit} AS {DATABRICKS_SQL.string_type}) AS unit_id, "
        f"{DATABRICKS_SQL.serialise(amount)} AS amount "
        f"FROM {render_table(DATABRICKS, dbx.events)} WHERE {unit} IN ({ids})"
    )
    result = dbx.adapter.run_query(_built(sql, frozenset({dbx.events})), dbx.deadline())
    seen = {row["unit_id"]: row["amount"] for row in result.rows}
    recorder.record(
        "dbx_load_fidelity", rows=seen, statement_id=result.statement_handle
    )
    assert set(seen) == set(wanted)  # (i) the rows asked for
    for unit_id, expected in wanted.items():
        # (i) exact binary64 equality, which 15 significant digits fail
        assert parse_float(seen[unit_id], "amount")[0] == expected, unit_id


def test_dbx_preview(dbx, columns, fixture_arrays, recorder):
    """Both source previews: over the fixture's window their counts, labels and
    earliest and latest times are what the fixture holds (worked out in
    Python), and over a window with no rows they report 0 rows."""
    window = AnalysisWindow(harness.WINDOW_START, harness.WINDOW_END)
    summaries = _previews(dbx, columns, window)
    expected = harness.expected_previews(*fixture_arrays)
    problems = harness.preview_verdict(summaries, expected)
    empty = _previews(dbx, columns, EMPTY_WINDOW)
    empty_problems = [
        f"{kind}: {_iso(summary)}"
        for kind, summary in sorted(empty.items())
        if "refused" in summary or summary.get("total_rows") != 0
    ]
    recorder.record(
        "dbx_preview",
        previews=_iso(summaries),
        expected=_iso(expected),
        differences=problems,
        empty_window=_iso(empty),
    )
    assert not problems, problems  # (i) the numbers a preview shows
    assert not empty_problems, empty_problems  # (i) no rows is not an error


def test_dbx_mean_parity(dbx, columns, reference, recorder):
    """F-MEAN-1 through CAST(x AS STRING), within rel 1e-12."""
    a, e = columns["exposures"], columns["events"]
    built = build_metric_query(
        DATABRICKS_SQL,
        AssignmentMapping(
            dbx.exposures,
            a["user_id"],
            a["experiment_key"],
            a["variant"],
            a["exposed_at"],
        ),
        MetricMapping(dbx.events, e["user_id"], e["event_at"], "mean", e["amount"]),
        harness.EXPERIMENT_KEY,
        AnalysisWindow(harness.WINDOW_START, harness.WINDOW_END),
    )
    result = dbx.adapter.run_query(built, dbx.deadline())
    stats = parse_metric_rows(list(result.rows), expect_session_offset=True)
    errors = harness.mean_parity_errors(stats, reference)
    worst = max(errors.values())
    recorder.record(
        "dbx_mean_parity",
        tolerance=harness.F_MEAN_1_TOLERANCE,
        worst_relative_error=worst,
        relative_errors=errors,
        k_text=stats.k_text,
        variants=[
            {
                "variant": v.variant,
                "n": v.n,
                "sum_d": v.sum_d_text,
                "sum_d2": v.sum_d2_text,
            }
            for v in stats.variants
        ],
        sql_sha256=built.sha256,
        statement_id=result.statement_handle,
    )
    assert worst <= harness.F_MEAN_1_TOLERANCE, errors  # (i)


def test_dbx_runner_parity(dbx, columns, fixture_arrays, recorder):
    """The runner over the warehouse gives what it gives over the DuckDB oracle
    (the proportion metric)."""
    plan = harness.run_plan(dbx.client, dbx.exposures, dbx.events, columns)
    real = harness.execute_plan(
        plan, Deadline(3 * dbx.config.query_timeout_seconds + 60)
    )
    oracle_client, o_exposures, o_events, o_columns = harness.duckdb_oracle(
        *fixture_arrays
    )
    oracle = harness.execute_plan(
        harness.run_plan(oracle_client, o_exposures, o_events, o_columns), Deadline(600)
    )
    problems = harness.compare_results(real["results"], oracle["results"])
    recorder.record(
        "dbx_runner_parity",
        results=real["results"],
        job_metadata=real["job_metadata"],
        differences=problems,
    )
    assert not problems, problems  # (i)


def test_dbx_missing_grant(dbx, recorder):
    """A table the service principal has no grant on: the read is refused with
    one of the fixed codes (which one is recorded), in the statement's own
    answer rather than by an HTTP status."""
    table = render_table(DATABRICKS, dbx.table(harness.DBX_UNGRANTED_TABLE))
    refused = _refused(
        lambda: dbx.adapter.run_query(
            _built(f"SELECT COUNT(*) AS n FROM {table}"), dbx.deadline()
        )
    )
    problems = harness.refusal_problems(refused, REFUSED_CODES, statement_only=True)
    recorder.record(
        "dbx_missing_grant",
        **(_refusal(refused) if refused is not None else {"read": True}),
        problems=problems,
    )
    assert not problems, problems  # (i)


def test_dbx_missing_table(dbx, recorder):
    """DESCRIBE of a table that does not exist is refused with one of the fixed
    codes (which one is recorded), in the statement's own answer rather than
    by an HTTP status."""
    refused = _refused(
        lambda: dbx.adapter.table_columns(
            dbx.table(harness.PROBE_TABLE), dbx.deadline()
        )
    )
    problems = harness.refusal_problems(refused, REFUSED_CODES, statement_only=True)
    recorder.record(
        "dbx_missing_table",
        **(_refusal(refused) if refused is not None else {"found": True}),
        problems=problems,
    )
    assert not problems, problems  # (i)


def test_dbx_wrong_warehouse_id(dbx, recorder):
    """A warehouse id that is not this warehouse's: the warehouse test is
    refused with one of the fixed codes, by the submit's HTTP status (a 4xx
    other than 429) or in the statement's own answer; which one is recorded."""
    client = _recorded_client(dbx, warehouse_id=secrets.token_hex(8))
    refused = _refused(lambda: client.adapter.check_connection(Deadline(60)))
    problems = harness.refusal_problems(refused, REFUSED_CODES)
    recorder.record(
        "dbx_wrong_warehouse_id",
        **(_refusal(refused) if refused is not None else {"ran": True}),
        problems=problems,
    )
    assert not problems, problems  # (i)


def test_dbx_bad_secret(dbx, recorder):
    """A wrong client secret: the sign-in is refused as auth_failed."""
    wrong = "wrong-" + secrets.token_hex(16)
    recorder.register_secret(wrong)
    client = _recorded_client(dbx, client_secret=wrong)
    refused = _refused(lambda: client.adapter.check_connection(Deadline(60)))
    code = refused.code.value if refused is not None else None
    recorder.record(
        "dbx_bad_secret",
        **(_refusal(refused) if refused is not None else {"signed_in": True}),
    )
    assert code == C.AUTH_FAILED.value  # (i)


def test_dbx_create_refused(dbx, recorder):
    """The token cannot create a table beside the fixture's, and the table is
    not there afterwards: both refusals come in the statement's own answer.
    A token for every API (``all-apis``) is not issued for this secret either."""
    probe = dbx.table(harness.PROBE_TABLE)
    sql = f"CREATE TABLE {render_table(DATABRICKS, probe)} (x INT)"
    created = _refused(lambda: dbx.adapter._execute(sql, dbx.deadline()))
    create_problems = harness.refusal_problems(
        created, CREATE_REFUSED_CODES, statement_only=True
    )
    described = _refused(lambda: dbx.adapter.table_columns(probe, dbx.deadline()))
    describe_problems = harness.refusal_problems(
        described, REFUSED_CODES, statement_only=True
    )
    with dbx.adapter._client(Deadline(30)) as client:
        answer = client.request(
            "POST",
            dbx.adapter._url(databricks.TOKEN_PATH),
            headers={
                "Authorization": dbx.adapter._basic(),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            content=urlencode(
                {"grant_type": databricks.GRANT_TYPE, "scope": ALL_APIS_SCOPE}
            ).encode("ascii"),
        )
    all_apis_status = answer.status_code
    recorder.record(
        "dbx_create_refused",
        sql=sql,
        create=_refusal(created) if created is not None else {"created": True},
        describe=_refusal(described) if described is not None else {"found": True},
        create_problems=create_problems,
        describe_problems=describe_problems,
        all_apis_status=all_apis_status,
    )
    if created is not None and harness.is_refusal_status(created.http_status):
        create_message = (
            f"{create_problems}: CREATE was refused at the submit, not in the "
            "statement's own answer; the status and error code are recorded"
        )
    else:
        create_message = (
            f"{create_problems}: if the probe table was created, drop it and "
            "revoke what allowed it"
        )
    assert not create_problems, create_message
    assert not describe_problems, describe_problems
    assert harness.is_refusal_status(all_apis_status), (
        "a token for all-apis was issued for this secret: delete the secret and "
        "make one scoped to sql:restricted-query only"
    )


def test_dbx_time_limit_server_cancel(dbx, recorder):
    """At a 10 s statement limit the server is asked to wait 10 s and cancel
    there; the submit's own answer is CANCELED, which is time_limit, and no
    other statement request is sent (the new client signs in first).  How long
    it took is recorded, never asserted."""
    short = _recorded_client(
        dbx, query_timeout_seconds=harness.DBX_TAMPER_TIMEOUT_SECONDS
    )
    since = len(recorder.exchanges)
    started = time.monotonic()
    stopped = _refused(
        lambda: short.adapter.run_query(_built(_long_sql(), frozenset()), Deadline(90))
    )
    waited = round(time.monotonic() - started, 1)
    states = _states(recorder, since)
    waits = [
        [x["request"].get("wait_timeout"), x["request"].get("on_wait_timeout")]
        for x in recorder.exchanges[since:]
        if _is_submit(x)
    ]
    ids = _submitted_ids(recorder, since)
    code = stopped.code.value if stopped is not None else None
    recorder.record(
        "dbx_time_limit_server_cancel",
        timeout_seconds=harness.DBX_TAMPER_TIMEOUT_SECONDS,
        stopped=_refusal(stopped) if stopped is not None else None,
        seconds_waited=waited,
        waits=waits,
        states=states,
        statement_id=ids[0] if ids else None,
    )
    assert code == C.TIME_LIMIT.value  # (i)
    assert waits == [["10s", "CANCEL"]], waits  # (i) the limit is the server's wait
    # (iii) cancelled by the server at its wait, in the submit's own answer
    assert states == [{"source": "submit", "status": 200, "state": "CANCELED"}], states


def test_dbx_engine_facts(dbx, recorder):
    """Recorded, never asserted: what ``SET STATEMENT_TIMEOUT`` shows beside the
    timeout declared by hand, and whether this run's FAILED answers carry a
    SQLSTATE."""
    timeout = _record_only(lambda: _executed(dbx.adapter, "SET STATEMENT_TIMEOUT"))
    failed = _record_only(lambda: _failed_answers(recorder))
    recorder.record(
        "dbx_engine_facts",
        statement_timeout=timeout,
        declared_warehouse_timeout_seconds=dbx.config.warehouse_timeout_seconds,
        failed_answers=failed,
    )
