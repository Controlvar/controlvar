"""The metric SQL gate's rules that no SQL text reaches, each tested directly.

Some guard against a sqlglot that reads or writes something else than the one
pinned today, so the tests build the tree, or patch the parser, themselves.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from modules.backend.app.core import warehouse_sql_allowlist as allowlist
from modules.backend.app.core import warehouse_sql_gate as gate
from modules.backend.app.core.warehouse_identifiers import (
    BIGQUERY,
    WarehouseQueryRefused,
)
from modules.backend.tests.unit.warehouse.duckdb_adapter import DUCKDB_RULES
from modules.backend.tests.unit.warehouse.sql_gate_cases import (
    ACCEPTED,
    TABLE,
    metric,
)

pytestmark = pytest.mark.unit

LISTS = allowlist.DIALECT_LISTS["bigquery"]
MODULES_APP = Path(gate.__file__).parents[1]


def refused(function, *args) -> tuple[str, str | None]:
    """``(reason, construct)`` of a refusal; ``(code, None)`` of any other."""
    with pytest.raises(WarehouseQueryRefused) as caught:
        function(*args)
    if isinstance(caught.value, gate.MetricSqlRefused):
        return caught.value.reason, caught.value.construct
    return caught.value.code, None


def check(sql: object, dialect: str = "bigquery") -> gate.CheckedMetricSql:
    return gate.check_metric_sql(sql, dialect, "mean")


def read(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read="bigquery")


def column(name: str) -> exp.Column:
    return exp.Column(this=exp.Identifier(this=name, quoted=False))


# -- which warehouses -----------------------------------------------------------------


def test_gate_dialects_are_exactly_bigquery():
    assert allowlist.GATE_DIALECTS == {"bigquery"}


@pytest.mark.parametrize(
    "dialect",
    ["snowflake", "athena", "redshift", "postgres", "databricks", "BigQuery", "", None],
)
def test_other_dialects_not_supported(dialect):
    for function in (gate.check_metric_sql, gate.recheck_stored_metric_sql):
        reason, _ = refused(function, metric(), dialect, "mean")
        assert reason == "warehouse_not_supported"


def test_the_map_is_read_only_and_a_test_can_extend_it(monkeypatch):
    with pytest.raises(TypeError):
        allowlist.DIALECT_LISTS["duckdb"] = LISTS
    with monkeypatch.context() as patch:
        extended = {**allowlist.DIALECT_LISTS, "duckdb": LISTS}
        patch.setattr(gate, "DIALECT_LISTS", extended)
        plain = metric(table="project1.d.t")
        assert check(plain, "duckdb").dialect == "duckdb"
        assert allowlist.GATE_DIALECTS == {"bigquery"}
    assert refused(check, metric(), "duckdb")[0] == "warehouse_not_supported"


def _binds_the_map(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            stored = isinstance(node.ctx, (ast.Store, ast.Del))
            if name == "DIALECT_LISTS" and stored:
                return True
        elif isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load):
            if "DIALECT_LISTS" in ast.unparse(node.value):
                return True
        elif isinstance(node, ast.Constant) and node.value == "DIALECT_LISTS":
            return True  # setattr, globals(), __dict__
    return False


def test_only_the_allowlist_module_binds_the_gate_map():
    for offender in (
        "DIALECT_LISTS = {}",
        "gate.DIALECT_LISTS = {}",
        "DIALECT_LISTS['x'] = 1",
        "setattr(gate, 'DIALECT_LISTS', {})",
    ):
        assert _binds_the_map(offender), offender
    assert not _binds_the_map("DIALECT_LISTS.get(dialect)")
    binding = [
        path.name
        for path in MODULES_APP.rglob("*.py")
        if _binds_the_map(path.read_text(encoding="utf-8"))
    ]
    assert binding == ["warehouse_sql_allowlist.py"]


# -- input and failures ---------------------------------------------------------------


@pytest.mark.parametrize("sql", [None, 1, b"SELECT 1", ["SELECT 1"]])
def test_what_is_not_text_is_empty(sql):
    assert refused(check, sql) == ("empty", None)


@pytest.mark.parametrize("name", ["sqlglot", "sqlglot_exp", "traverse_scope"])
def test_without_sqlglot_everything_is_refused(monkeypatch, name):
    monkeypatch.setattr(gate, name, None)
    for case in ACCEPTED:
        assert refused(check, case.sql) == ("internal", None)


def test_every_function_turns_an_unexpected_error_into_internal():
    for function, args in (
        (gate.resolve_tables, (None, BIGQUERY)),
        (gate.restore_interval_numbers, (None,)),
        (gate.write_metric_sql, (None, "bigquery")),
    ):
        assert refused(function, *args) == ("internal", None)


def test_exactly_one_statement_is_counted_without_filtering(monkeypatch):
    tree = read(metric())
    monkeypatch.setattr(gate.sqlglot, "parse", lambda *_, **__: [tree, None])
    assert refused(check, metric()) == ("not_one_statement", None)


def test_a_recursion_error_is_too_nested(monkeypatch):
    def recurse(*_args, **_kwargs):
        raise RecursionError

    for name in ("tokenize", "parse"):
        with monkeypatch.context() as patch:
            patch.setattr(gate.sqlglot, name, recurse)
            assert refused(check, metric()) == ("too_nested", "recursion")
    monkeypatch.setattr(exp.Expression, "sql", recurse)
    assert refused(check, metric()) == ("too_nested", "recursion")
    monkeypatch.setattr(sqlglot.tokenizer_core.TokenizerCore, "_scan", recurse)
    assert refused(check, metric()) == ("too_nested", "recursion")


def test_a_memory_error_goes_through(monkeypatch):
    """The process that checks ends with it.  It is no verdict on the SQL."""

    def exhaust(*_args, **_kwargs):
        raise MemoryError

    for owner, name in (
        (gate.sqlglot, "tokenize"),
        # Its caller, sqlglot's own, puts any error in a TokenError.
        (sqlglot.tokenizer_core.TokenizerCore, "_scan"),
        (gate.sqlglot, "parse"),
        (exp.Expression, "sql"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, exhaust)
            with pytest.raises(MemoryError):
                check(metric())


@pytest.mark.parametrize("tail", ["CONNECT BY PRIOR (b", "START WITH 1 (b"])
def test_a_broken_connect_by_does_not_change_the_next_answer(tail):
    sql = metric("prior").replace("<T>", TABLE)
    assert refused(check, f"{sql} {tail}") == ("not_parsed", None)
    assert check(sql).normalized == sql


# -- who uses the gate ----------------------------------------------------------------

GATE = "modules.backend.app.core.warehouse_sql_gate"
CHILD = "modules.backend.app.core.warehouse_sql_child"
PARENT = "modules.backend.app.core.warehouse_sql_check"
REPOSITORY = Path(gate.__file__).parents[4]


def _imports(name: str, source: str, is_package: bool) -> set[str]:
    """Every module a file may import, anywhere in it, by name or as a text.

    The name of the child counts too, but in ``warehouse_sql_check``, which starts
    it.  A name put together with ``+`` is not found.
    """
    named = {GATE} if name == PARENT else {GATE, CHILD}
    found: set[str] = set()
    package = name if is_package else name.rpartition(".")[0]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*parent, *filter(None, [base])])
            found |= {base} | {f"{base}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            words = node.value.split(".")  # importlib.import_module and its like
            found |= {module for module in named if module.rpartition(".")[2] in words}
    return found | {m[:i] for m in found for i, c in enumerate(m) if c == "."}


def _users(files: dict[str, tuple[str, bool]]) -> set[str]:
    """The modules that import the gate, directly or through another one."""
    imports = {name: _imports(name, *file) for name, file in files.items()}
    users = {GATE}
    while more := {n for n, found in imports.items() if found & users} - users:
        users |= more
    return users - {GATE}


def _python_files() -> dict[str, tuple[str, bool]]:
    files = {}
    for top in ("backend", "modules", "scripts"):
        for path in (REPOSITORY / top).rglob("*.py"):
            parts = path.relative_to(REPOSITORY).with_suffix("").parts
            if {"node_modules", "venv", ".venv", "cdk.out"} & set(parts):
                continue
            package = parts[-1] == "__init__"
            name = ".".join(parts[:-1] if package else parts)
            files[name] = (path.read_text(encoding="utf-8"), package)
    return files


def _in_production(name: str) -> bool:
    return not {"tests", "conftest"} & set(name.split("."))


def test_only_the_child_imports_the_gate():
    """Nothing imports the child either, or that module would be a user too."""
    files = _python_files()
    assert GATE in files and len(files) > 500
    users = _users(files)
    assert __name__ in users
    assert {name for name in users if _in_production(name)} == {CHILD}


@pytest.mark.parametrize(
    "source",
    [
        f"import {GATE}",
        "from modules.backend.app.core import warehouse_sql_gate as g",
        "from ..core.warehouse_sql_gate import check_metric_sql",
        f"def f():\n    from {GATE} import check_metric_sql",
        f"import importlib\nimportlib.import_module('{GATE}')",
        "import_module('.warehouse_sql_gate', 'modules.backend.app.core')",
        "from modules.backend.app.core.warehouse_sql_child import answer",
        f"import importlib\nimportlib.import_module('{CHILD}').answer",
    ],
)
def test_an_import_of_the_gate_is_found(source):
    files = {
        "modules.backend.app.services.one": (source, False),
        "backend.app.two": (
            "def f():\n    import modules.backend.app.services.one",
            False,
        ),
        "backend.app.three": ("'The gate is warehouse_sql_gate'", False),
        CHILD: (f"import {GATE}", False),
        PARENT: (f"CHILD_MODULE = '{CHILD}'", False),
    }
    found = {"modules.backend.app.services.one", "backend.app.two", CHILD}
    assert _users(files) == found


# -- nodes sqlglot does not build today -----------------------------------------------


@pytest.mark.parametrize("argument", ["hint", "settings", "format"])
def test_an_unlisted_argument_of_select_is_refused(argument):
    tree = read(metric())
    tree.set(argument, exp.Hint(expressions=[column("x")]))
    expected = "construct_not_allowed", f"Select.{argument}"
    assert refused(gate._check_node, tree, LISTS) == expected


@pytest.mark.parametrize(
    ("node", "construct"),
    [
        (exp.Length(this=column("a"), binary=column("b")), "Length.binary"),
        (exp.Trim(this=column("a"), position="BOTH"), "Trim.position"),
        (exp.Round(this=column("a"), decimals="2; DROP"), "Round.decimals"),
        (exp.func("IEEE_DIVIDE", exp.Distinct(), column("b")), "Anonymous"),
        *(
            (
                kind(this=column("a"), default_year=exp.Literal.number("1999")),
                f"{kind.__name__}.default_year",
            )
            for kind in (exp.StrToDate, exp.StrToTime)
        ),
    ],
)
def test_an_argument_outside_its_limit_is_refused(node, construct):
    expected = "function_not_allowed", construct
    assert refused(gate._check_node, node, LISTS) == expected


def test_words_are_checked_in_the_tree_too():
    for node, reason in (
        (exp.Literal.string("a'b"), "literal_not_allowed"),
        (exp.Identifier(this="a`b", quoted=True), "identifier_not_allowed"),
        (exp.Var(this="evil"), "construct_not_allowed"),
    ):
        assert refused(gate._check_names_and_values, node, LISTS)[0] == reason


# -- tables ---------------------------------------------------------------------------


def test_resolve_tables_alone():
    function = read("SELECT * FROM `acme-prod`.b.f(1)")
    assert refused(gate.resolve_tables, function, BIGQUERY)[0] == "table_not_allowed"


def test_a_table_no_scope_reaches_is_refused(monkeypatch):
    tree = read(metric() + " WHERE a IN (SELECT b FROM p.d.t2)")
    whole = gate.traverse_scope
    monkeypatch.setattr(gate, "traverse_scope", lambda root: list(whole(root))[-1:])
    expected = "table_not_allowed", "scope"
    assert refused(gate.resolve_tables, tree, BIGQUERY) == expected


def test_resolve_tables_takes_the_body_of_a_cte():
    """Not the CTE, and not a statement whose own CTE has the same name."""
    author = f"WITH events AS (SELECT * FROM {TABLE}) SELECT * FROM events"
    whole = read(
        f"WITH metric_sql AS ({author}), events AS (SELECT * FROM metric_sql)"
        " SELECT * FROM events"
    )
    cte = whole.args["with_"].expressions[0]
    assert gate.resolve_tables(cte.this, BIGQUERY) == {("acme-prod", "shop", "orders")}
    for node in (cte, whole):
        assert refused(gate.resolve_tables, node, BIGQUERY)[0] == "table_not_allowed"


def test_resolve_tables_is_dialect_neutral():
    tree = sqlglot.parse_one(
        "WITH c AS (SELECT * FROM shop.orders) SELECT * FROM c", read="duckdb"
    )
    assert gate.resolve_tables(tree, DUCKDB_RULES) == {("shop", "orders")}


# -- writing --------------------------------------------------------------------------


def test_restore_interval_numbers():
    tree = read(metric("DATE_ADD(d, INTERVAL 1 DAY)", " WHERE ts > b - INTERVAL 2 DAY"))
    assert tree.sql("bigquery").count("INTERVAL '") == 2
    assert gate.restore_interval_numbers(tree) is None
    assert "INTERVAL '" not in tree.sql("bigquery")


def test_writing_does_not_change_the_tree():
    text = metric("a", " WHERE ts > :window_start - INTERVAL 1 DAY")
    tree = read(text)
    before = tree.copy()
    assert gate.write_metric_sql(tree, "bigquery") == text
    assert tree == before


def _fail(_text: str) -> str:
    raise ValueError


def _alternate(text: str) -> str:
    new, old = ("amount", "amount2") if "amount2" in text else ("amount2", "amount")
    return text.replace(old, new)


@pytest.mark.parametrize(
    ("change", "construct"),
    [
        (_fail, "generator"),
        # Written as something the gate refuses, then as something new each time.
        (lambda text: text.replace("amount", "EVIL(amount)"), "second_pass"),
        (_alternate, "second_pass"),
    ],
)
def test_what_sqlglot_does_not_write_back_is_not_stable(monkeypatch, change, construct):
    real = exp.Expression.sql
    monkeypatch.setattr(exp.Expression, "sql", lambda *a, **k: change(real(*a, **k)))
    # The comparison of the words would refuse both texts first.
    monkeypatch.setattr(gate, "_check_nothing_changed", lambda *_: None)
    assert refused(check, metric()) == ("not_stable", construct)


@pytest.mark.parametrize(
    "text",
    ["'a''b'", "'a\\b'", "'a\nb'", "`a'b`", "'a", "a;b", "a\\b", "{a}", "@a", "#a"]
    + ["a -- b", "a /* b", "a */ b", "a // b", "$$a$$"],
)
def test_a_text_that_could_be_split_two_ways_is_not_flat(text):
    assert refused(gate._check_flat_text, text) == ("not_stable", "flat_text")


# -- nothing lost, changed or added ---------------------------------------------------


def compare(typed: str, written: str) -> None:
    gate._check_nothing_changed(
        gate._tokens(typed, "bigquery"), gate._tokens(written, "bigquery"), LISTS
    )


@pytest.mark.parametrize(
    ("typed", "written", "construct"),
    [
        ("SELECT TRUE", "SELECT FALSE", "true"),
        ("SELECT 1.50", "SELECT 1.5", "number"),
        ("SELECT 1, 2", "SELECT 2, 1", "number"),
        ("SELECT 1", "SELECT 1, 1", "comma"),
        ("SELECT a, b", "SELECT a", "comma"),
        # A format is spelled out only where it is a format.
        ("SELECT LOWER('%F')", "SELECT LOWER('%Y-%m-%d')", "string"),
        ("SELECT TRUNC(a, M)", "SELECT TRUNC(a, MINUTE)", "var"),
        ("SELECT F(a, 'DAY')", "SELECT F(a, DAY)", "string"),
        ("SELECT a AND NOT b", "SELECT NOT a AND b", "and"),
        ("SELECT `A`", "SELECT a", "identifier"),
        ("SELECT a + b", "SELECT a b", "plus"),
        ("WITH c AS (SELECT 1)", "WITH c (SELECT 1)", "alias"),
    ],
)
def test_a_changed_text_is_refused(typed, written, construct):
    assert refused(compare, typed, written) == ("not_stable", construct)


def test_what_may_change():
    compare("SELECT parse_date('%F', a)", "SELECT PARSE_DATE('%Y-%m-%d', a)")
    compare("SELECT a FROM b, c", "SELECT a FROM b CROSS JOIN c")
    compare("SELECT a b, FROM c", "SELECT a AS b FROM c")
    joined = "SELECT a FROM b JOIN c", "SELECT a FROM b CROSS JOIN c"
    assert refused(compare, *joined) == ("construct_not_allowed", "join_condition")
