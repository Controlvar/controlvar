"""The metric SQL gate against its cases: what it accepts, refuses and writes.

The cases are in ``sql_gate_cases.py``; the rules no case reaches have tests of
their own in ``test_sql_gate_rules.py``.  A refusal is asserted by its exact
reason: ``internal`` is what a crash becomes, so it is never good enough.
"""

from __future__ import annotations

import hashlib
import logging
import traceback

import pytest
import sqlglot
from sqlglot import exp

from modules.backend.app.core import warehouse_sql_gate as gate
from modules.backend.app.core.warehouse_sql_allowlist import DIALECT_LISTS
from modules.backend.app.core.warehouse_sql_types import REFUSALS, SENTENCES
from modules.backend.tests.unit.warehouse import sql_gate_cases as cases
from modules.backend.tests.unit.warehouse.sql_gate_cases import (
    ACCEPTED,
    ACCEPTED_CONTROLS,
    READ,
    REFUSED,
    TABLE,
    Case,
    metric,
)

pytestmark = pytest.mark.unit

LISTS = DIALECT_LISTS["bigquery"]
ALL_ACCEPTED = ACCEPTED + ACCEPTED_CONTROLS


def by_id(group: tuple[Case, ...]) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("case", group, ids=[c.id for c in group])


def check(case: Case) -> gate.CheckedMetricSql:
    return gate.check_metric_sql(case.sql, "bigquery", case.metric_type)


def refusal(
    sql: object, metric_type: str = "mean", function=gate.check_metric_sql
) -> gate.MetricSqlRefused:
    with pytest.raises(gate.MetricSqlRefused) as refused:
        function(sql, "bigquery", metric_type)
    return refused.value


def test_the_number_of_cases():
    """A gate that refuses everything passes every refusal test, and the reverse."""
    assert len(cases.METRICS) == 36
    assert len(cases.FORMS) == 95
    assert len(cases.FURTHER) == 17
    assert len(cases.FOR_THE_LISTS) == 48
    assert len(ACCEPTED_CONTROLS) == 39
    assert len(REFUSED) == 259
    assert {c.reason for c in REFUSED} == set(REFUSALS) - {
        "warehouse_not_supported",
        "written_differently",
    }


@by_id(ALL_ACCEPTED)
def test_accepted_with_exact_text(case: Case):
    checked = check(case)
    assert checked.normalized == case.written
    assert checked.dialect == "bigquery"
    assert checked.gate_version == 1
    assert checked.sha256 == hashlib.sha256(case.written.encode()).hexdigest()


@by_id(REFUSED)
def test_refused_with_reason(case: Case):
    refused = refusal(case.sql)
    assert (refused.code, refused.field) == ("sql_refused", "sql")
    assert refused.reason == case.reason


def test_snapshot():
    """Every verdict, reason and written text, so that a change is a diff to read.

    A new sqlglot that reads or writes one of them another way stops here.
    """
    assert cases.SNAPSHOT.read_text(encoding="utf-8") == cases.snapshot()


@by_id(ALL_ACCEPTED)
def test_the_written_text_passes_its_recheck(case: Case):
    checked = check(case)
    again = gate.recheck_stored_metric_sql(
        checked.normalized, "bigquery", case.metric_type
    )
    assert again == checked


def test_a_stored_text_that_would_be_written_differently_is_refused():
    recheck = gate.recheck_stored_metric_sql
    refused = refusal(metric("a  + b"), "mean", recheck)
    assert refused.reason == "written_differently"
    assert str(refused) == (
        "This release writes this SQL differently. Check it and save it again."
    )
    refused = refusal(metric("evil(a)"), "mean", recheck)
    assert refused.reason == "function_not_allowed"


def test_the_stored_text_has_its_own_limit():
    long = metric() + " WHERE a IN (" + ", ".join(["1234567"] * 2300) + ")"
    assert len(long) > gate.MAX_SQL_CHARS
    assert refusal(long).reason == "too_long"
    assert gate.check_metric_sql(metric().ljust(20_000), "bigquery", "mean")
    assert refusal(metric().ljust(20_001)).reason == "too_long"
    assert gate.recheck_stored_metric_sql(long, "bigquery", "mean").normalized == long
    # The author's text fits and the written one, a space a value longer, does not.
    short = metric() + " WHERE a IN (" + ",".join(["1"] * 9_900) + ")"
    assert len(short) < gate.MAX_SQL_CHARS
    assert len(gate.check_metric_sql(short, "bigquery", "mean").normalized) > 29_000
    refused = refusal(" " * 60_001, "mean", gate.recheck_stored_metric_sql)
    assert refused.reason == "too_long"


def test_the_tables_a_query_reads():
    both = ("acme-prod", "shop", "orders"), ("acme-prod", "shop", "refunds")
    assert check(cases.METRICS[2]).tables == frozenset(both)


# -- what an author sees ------------------------------------------------------------


def test_a_refusal_has_its_sentence_and_its_line():
    assert str(refusal("SELECT 1 AS unit_id,\n\n evil(a) AS event_at FROM x")) == (
        "This function is not allowed in a SQL metric, or not in this position. "
        "Compute it in a view and read the view."
    )
    assert refusal("SELECT 1 AS unit_id,\n\n evil(a) AS event_at FROM x").line == 3
    assert refusal(metric() + "\nLIMIT 10;\n;").line == 2
    assert "(project.dataset.table)" in str(refusal(metric(table="orders")))
    unnamed = "SELECT 1 FROM " + TABLE
    assert str(refusal(unnamed, "mean")) == (
        "The SELECT must return exactly unit_id, event_at and value, by name, in "
        "every SELECT of a UNION."
    )
    assert str(refusal(unnamed, "proportion")) == (
        "The SELECT must return exactly unit_id and event_at, by name, in every "
        "SELECT of a UNION."
    )


def test_a_construct_with_its_own_sentence_shows_it():
    shown = {}
    for case in REFUSED:
        refused = refusal(case.sql)
        if refused.construct in SENTENCES:
            shown[refused.construct] = str(refused)
    assert shown == SENTENCES


def test_the_columns_depend_on_the_metric_type():
    assert refusal(metric(), "proportion").reason == "output_columns"
    assert refusal(cases.METRICS[15].sql, "mean").reason == "output_columns"
    assert refusal(metric(), "median").reason == "output_columns"


MARK = "zq_mark"


def test_nothing_the_author_typed_is_repeated_or_logged(caplog):
    caplog.set_level(logging.DEBUG)
    logged = ["WITH x AS (CALL p('zq_mark')) " + metric()]
    marked = [c.sql.replace("user_id", MARK).replace("'a", f"'{MARK}") for c in REFUSED]
    assert sum(MARK in sql for sql in marked) > 150
    for sql in logged + marked:
        refused = refusal(sql)
        shown = "".join(traceback.format_exception(refused))
        for text in (str(refused), repr(refused.__dict__), shown, caplog.text):
            assert MARK not in text
        assert refused.__cause__ is None
        assert refused.__context__ is None


def test_sqlglot_would_log_the_statement(caplog):
    """The control of the test above: without the filter, the mark is logged."""
    logger = logging.getLogger("sqlglot")
    logger.removeFilter(gate._drop_record)
    try:
        refusal("WITH x AS (CALL p('zq_mark')) " + metric())
    finally:
        logger.addFilter(gate._drop_record)
    assert MARK in caplog.text


# -- how sqlglot reads what is refused ------------------------------------------------

#: Reason -> texts refused for it, each with the node that makes it so.  If sqlglot
#: reads one of them another way, the rule that refuses it may no longer be the
#: one that was reviewed.
PARSE_SHAPES = {
    "table_not_allowed": (
        (READ + "ML.PREDICT(MODEL p.d.m, TABLE p.d.t)", exp.Predict),
        (READ + "EXTERNAL_QUERY('c','q')", exp.Anonymous),
        (READ + "p.d.f(1)", exp.Anonymous),
    ),
    "construct_not_allowed": (
        (metric() + " FOR SYSTEM_TIME AS OF '2020-01-01'", exp.Version),
        (metric() + " TABLESAMPLE SYSTEM (10 PERCENT)", exp.TableSample),
        (metric() + " PIVOT(SUM(a) FOR b IN ('x'))", exp.Pivot),
        (READ + "(VALUES (1)) AS t(a)", exp.Values),
        (metric("JSON_VALUE(p,'$.items[*].a')"), exp.JSONPathWildcard),
    ),
    "function_not_allowed": (
        (READ + "UNNEST(GENERATE_ARRAY(1,10)) AS a", exp.GenerateSeries),
        (metric("SAFE.SUBSTR(a,1)"), exp.SafeFunc),
        (metric("SYSTEM$CANCEL_ALL_QUERIES(1)"), exp.Anonymous),
    ),
    "not_a_select": (("EXPORT DATA OPTIONS(uri='g') AS " + metric(), exp.Export),),
}


@pytest.mark.parametrize("reason", PARSE_SHAPES)
def test_parse_shape_then_refusal(reason: str):
    for sql, node in PARSE_SHAPES[reason]:
        (read,) = sqlglot.parse(sql, read="bigquery")
        assert read.find(node), sql
        assert refusal(sql).reason == reason


def test_statements_are_counted_as_sqlglot_reads_them():
    for sql, second in (
        (metric() + ";;", None),
        (metric() + ";\n;\n", None),
        (metric() + "; -- c", exp.Semicolon),
    ):
        first, last = sqlglot.parse(sql, read="bigquery")
        assert isinstance(first, exp.Select)
        assert last is None if second is None else isinstance(last, second)
        assert refusal(sql).reason == "not_one_statement"


# -- the lists ------------------------------------------------------------------------

#: Here only so that NUMERIC(10, 2) is refused for what it loses.
NEVER_ACCEPTED = {("DataType", "expressions"), ("DataTypeParam", "this")}


def test_every_list_entry_has_an_accepted_case():
    classes, arguments, types, words, untyped, joins = (set() for _ in range(6))
    formats = ""
    for case in ACCEPTED:
        formats += case.written
        for node in sqlglot.parse_one(case.sql, read="bigquery").walk():
            name = type(node).__name__
            classes.add(name)
            arguments |= {(name, k) for k, v in node.args.items() if v or v == 0}
            if name == "DataType":
                types.add(node.this.name)
            elif name == "Var":
                words.add(node.name.upper())
            elif name == "Anonymous":
                untyped.add(node.this.casefold())
            elif name == "Join":
                joins |= {node.args.get("side"), node.args.get("kind")}
    assert set(LISTS.nodes) | set(LISTS.functions) == classes - {"Anonymous"} | {
        "DataTypeParam"
    }
    listed = {
        (name, argument)
        for group in (LISTS.nodes, LISTS.functions)
        for name, allowed in group.items()
        for argument in allowed
    }
    assert listed - arguments == NEVER_ACCEPTED
    assert len(LISTS.functions) == 75
    assert LISTS.types == types
    assert LISTS.date_parts == words
    assert set(LISTS.untyped_functions) == untyped
    assert LISTS.join_sides | LISTS.join_kinds == joins - {None, ""}
    assert all(name + "(" in formats for name in LISTS.format_functions)
    assert all(short in formats for short in LISTS.format_shorthands)
    typed = {
        token.text.upper()
        for case in ALL_ACCEPTED
        for token in gate._tokens(case.sql, "bigquery")
    }
    assert set(LISTS.spellings) <= typed


KEYWORD_COLUMNS = (
    "current_user session_user system_user current_role current_catalog current_schema"
    " current_database current_date current_time current_timestamp current_warehouse"
    " current_account localtime localtimestamp sysdate systimestamp nextval currval"
).split()


def test_every_keyword_column_is_refused():
    assert set(KEYWORD_COLUMNS) == LISTS.keyword_columns
    for name in KEYWORD_COLUMNS:
        for written in (name, name.upper()):
            assert refusal(metric(written)).reason == "function_not_allowed"


INTERVAL_FORMS = (
    "ts + {}",
    "ts - {}",
    "TIMESTAMP_ADD(a, {})",
    "TIMESTAMP_SUB(a, {})",
    "DATE_ADD(a, {})",
    "DATE_SUB(a, {})",
    "TIMESTAMP_TRUNC(TIMESTAMP_ADD(a, {}), DAY)",
)


@pytest.mark.parametrize("form", INTERVAL_FORMS)
def test_intervals_are_written_as_numbers(form: str):
    for typed, written in (
        ("1", "1"),
        ("'3'", "3"),
        ("-1", "-1"),
        ("(7 * q)", "(7 * q)"),
        ("q", "q"),
    ):
        checked = gate.check_metric_sql(
            metric(form.format(f"INTERVAL {typed} DAY")), "bigquery", "mean"
        )
        assert checked.normalized == metric(form.format(f"INTERVAL {written} DAY"))
    for value in ("1.5", "'1-2'", "'x'", "1234567890"):
        refused = refusal(metric(form.format(f"INTERVAL {value} DAY")))
        assert refused.reason == "construct_not_allowed"
        assert refused.construct == "interval"


def test_every_listed_node_with_an_interval_is_handled():
    """A new one without a case above would write its number in quotes."""
    timed = {
        name
        for name in (*LISTS.nodes, *LISTS.functions)
        if issubclass(getattr(exp, name), exp.TimeUnit)
    }
    no_interval = {"DateDiff", "TimestampDiff", "TimestampTrunc"}
    assert timed == set(gate.INTERVAL_ARGUMENTS) | no_interval


@by_id(ACCEPTED)
def test_a_checked_query_embedded_in_another_is_written_the_same(case: Case):
    written = check(case).normalized
    whole = sqlglot.parse_one(
        f"WITH src AS ({written}) SELECT * FROM src", read="bigquery"
    )
    body = whole.args["with_"].expressions[0].this
    assert gate.write_metric_sql(body, "bigquery") == written
    assert gate.resolve_tables(body, LISTS.identifiers) == check(case).tables
