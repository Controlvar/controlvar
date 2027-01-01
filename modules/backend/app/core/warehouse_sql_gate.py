"""The gate for SQL a user writes for a warehouse metric.

It runs in a process of its own, which can be stopped: only
:mod:`modules.backend.app.core.warehouse_sql_child` imports it.

:func:`check_metric_sql` takes the author's text and either refuses it, with
one of a fixed set of reasons, or returns it **written again** by sqlglot from
the tree it read.  Only the written text may be stored to run or sent to a
warehouse; the author's own text never is.  So whatever the warehouse's parser
makes of a construct this module has not heard of does not matter: the text it
gets holds listed constructs only.

The order of the checks, each of which runs only on what the earlier ones let
through:

1. before parsing: the dialect, the length, the characters, the tokens (one
   statement, no template, a first word that starts a query, plain text
   values, no pipe) and the nesting;
2. the tree: its depth, then every node against the dialect's lists
   (:mod:`modules.backend.app.core.warehouse_sql_allowlist`), then names and
   values, then the tables, by scope, then the output columns;
3. the written text: no character that could be read two ways
   (:func:`_check_flat_text`), nothing the author wrote lost, changed or added
   (:func:`_check_nothing_changed`), and the whole of 1 and 2 again, which has
   to give the same text, the same tables and the same tree.

A refusal never repeats the author's text: not in its message, its attributes,
an exception it is chained to, or a log.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import re
import unicodedata
from itertools import zip_longest
from typing import (
    Any,
    Callable,
    Final,
    Iterator,
    Mapping,
    NamedTuple,
    NoReturn,
    Optional,
    Sequence,
    TypeVar,
)

from modules.backend.app.core.warehouse_identifiers import (
    IdentifierRules,
    WarehouseQueryRefused,
    validate_table_parts,
)
from modules.backend.app.core.warehouse_sql_allowlist import (
    DIALECT_LISTS,
    ArgumentLimit,
    DialectLists,
)
from modules.backend.app.core.warehouse_sql_types import (
    MAX_NORMALIZED_CHARS,
    MAX_SQL_CHARS,
    MEAN_OUTPUT_SENTENCE,
    CheckedMetricSql,
    MetricSqlRefused,
    SqlMetricType,
    table_sentence,
)

try:  # A guarded import that fails closed: see _contained.
    import sqlglot
    from sqlglot import exp as sqlglot_exp
    from sqlglot.optimizer.scope import traverse_scope
except Exception:  # pragma: no cover - exercised by patching sqlglot to None
    sqlglot = None  # type: ignore[assignment]
    sqlglot_exp = None  # type: ignore[assignment]
    traverse_scope = None  # type: ignore[assignment]

#: Open ``(``, ``[``, ``{`` and ``CASE`` at once.
MAX_NESTING: Final = 16
#: Levels of sqlglot's tree.  A chain of 36 ANDs is 40 deep.
MAX_TREE_DEPTH: Final = 40

WINDOW_PLACEHOLDERS: Final = frozenset({"window_start", "window_end"})

_OUTPUT_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "proportion": ("event_at", "unit_id"),
    "mean": ("event_at", "unit_id", "value"),
}


def _drop_record(_record: logging.LogRecord) -> bool:
    return False


# sqlglot logs the whole statement it was given when it meets one it does not
# parse.  A filter, not a level: setting the level again does not undo it.
logging.getLogger("sqlglot").addFilter(_drop_record)

_T = TypeVar("_T")


def _internal() -> WarehouseQueryRefused:
    return WarehouseQueryRefused("internal", "sql", "the SQL could not be checked")


def _contained(function: Callable[..., _T]) -> Callable[..., _T]:
    """Let nothing but a refusal out of ``function``.

    A parser's own error quotes the text it was given, so a refusal is raised
    here outside every handler, chained to nothing.  A MemoryError goes
    through, for the process that called to end with.
    """

    @functools.wraps(function)
    def contained(*args: Any, **kwargs: Any) -> _T:
        refusal: WarehouseQueryRefused
        try:
            return function(*args, **kwargs)
        except WarehouseQueryRefused as exc:
            refusal = exc
        except RecursionError:
            refusal = MetricSqlRefused("too_nested", construct="recursion")
        except MemoryError:
            raise
        except Exception:
            refusal = _internal()
        refusal.__cause__ = refusal.__context__ = None
        raise refusal.with_traceback(None)

    return contained


@_contained
def check_metric_sql(
    sql: object, dialect: str, metric_type: SqlMetricType
) -> CheckedMetricSql:
    """Check the SQL an author wrote; return it written again, or refuse it."""
    return _check(sql, dialect, metric_type, MAX_SQL_CHARS)


@_contained
def recheck_stored_metric_sql(
    normalized: object, dialect: str, metric_type: SqlMetricType
) -> CheckedMetricSql:
    """Check a stored ``normalized`` text again, before each use.

    It has to pass everything and be written back as exactly itself.  If only
    the text differs (another sqlglot writes it another way) the reason is
    ``written_differently``: the author looks at it and saves it again, and
    nothing is rewritten for them.
    """
    checked = _check(normalized, dialect, metric_type, MAX_NORMALIZED_CHARS)
    if checked.normalized != normalized:
        raise MetricSqlRefused("written_differently")
    return checked


@_contained
def resolve_tables(root: Any, rules: IdentifierRules) -> frozenset[tuple[str, ...]]:
    """The tables a query's tree reads, or ``table_not_allowed``.

    ``root`` is a query: for a CTE pass its body, ``cte.this``.  The CTE node
    itself is refused, because no scope reaches its tables, and so is a whole
    statement in which the author's CTE has the name of another.

    A one-part name is a CTE only where sqlglot's scope finds that CTE, with
    the same spelling and the same quoting.  It is not enough that some CTE
    somewhere has the name.  Every other name has its warehouse's number of
    parts and passes ``rules``, the only thing here that is about a dialect.
    """
    return _resolve_tables(root, rules)


@_contained
def restore_interval_numbers(tree: Any) -> None:
    """Make each constant interval in ``tree`` a number again, in place.

    sqlglot holds ``INTERVAL 1 DAY`` as text and would write
    ``INTERVAL '1' DAY``; BigQuery documents a whole number there.  Any other
    constant (``1.5``, ``'1-2'``) is refused.
    """
    _restore_interval_numbers(tree)


@_contained
def write_metric_sql(tree: Any, dialect: str) -> str:
    """Write a tree as the gate does: placeholders by name, intervals as numbers.

    ``tree`` is not changed.  Text that embeds a checked query goes through
    here too, or its intervals would be quoted again.
    """
    return _write(tree, dialect)


def _check(sql: object, dialect: str, metric_type: str, limit: int) -> CheckedMetricSql:
    lists = DIALECT_LISTS.get(dialect) if isinstance(dialect, str) else None
    if lists is None:
        raise MetricSqlRefused("warehouse_not_supported")
    if metric_type not in _OUTPUT_COLUMNS:
        raise MetricSqlRefused("output_columns", construct="metric_type")
    if sqlglot is None or sqlglot_exp is None or traverse_scope is None:
        raise _internal()

    author = _read(sql, dialect, lists, metric_type, limit)
    _check_flat_text(author.written)
    _check_nothing_changed(author.tokens, _tokens(author.written, dialect), lists)
    try:
        again = _read(author.written, dialect, lists, metric_type, MAX_NORMALIZED_CHARS)
    except MetricSqlRefused as exc:
        if exc.reason in ("too_long", "too_nested"):
            # Without the line: it is one of a text the author has not seen.
            raise MetricSqlRefused(exc.reason, construct=exc.construct)
        raise MetricSqlRefused("not_stable", construct="second_pass")
    if again.written != author.written or again.tables != author.tables:
        raise MetricSqlRefused("not_stable", construct="second_pass")
    if again.shape != author.shape:
        raise MetricSqlRefused("not_stable", construct="tree")
    return CheckedMetricSql(
        dialect=dialect,
        normalized=author.written,
        sha256=hashlib.sha256(author.written.encode("utf-8")).hexdigest(),
        tables=author.tables,
    )


class _Token(NamedTuple):
    kind: str
    text: str
    #: The source between the token's first and last character: what was typed
    #: between the quotes, before any escape is read.
    inner: str
    line: int


class _Read(NamedTuple):
    tokens: list[_Token]
    tables: frozenset[tuple[str, ...]]
    written: str
    shape: list[Any]


def _read(
    sql: object, dialect: str, lists: DialectLists, metric_type: str, limit: int
) -> _Read:
    """Every check on one text, up to writing it."""
    text = _check_text(sql, limit)
    tokens = _tokens(text, dialect)
    _check_tokens(tokens)
    root = _parse(text, dialect)
    nodes = _nodes_within_depth(root)
    for node in nodes:
        _check_node(node, lists)
    _check_array_names(nodes, tokens)
    for node in nodes:
        _check_names_and_values(node, lists)
    tables = _resolve_tables(root, lists.identifiers)
    _check_output(root, metric_type)
    return _Read(tokens, tables, _write(root, dialect), [_shape(n) for n in nodes])


# -- before parsing ---------------------------------------------------------------

#: Control, invisible and separator characters, and half a character.
_UNSEEN: Final = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})
_QUOTES: Final = "'\"`"


def _check_text(sql: object, limit: int) -> str:
    """The text to read, without the one final semicolon."""
    if not isinstance(sql, str):
        raise MetricSqlRefused("empty")
    if len(sql) > limit:
        raise MetricSqlRefused("too_long")
    if any(unicodedata.category(c) in _UNSEEN and c not in "\t\n\r" for c in sql):
        raise MetricSqlRefused("character_not_allowed")
    text = sql.rstrip()
    return text[:-1] if text.endswith(";") else text


def _tokens(text: str, dialect: str) -> list[_Token]:
    try:
        found = sqlglot.tokenize(text, read=dialect)
    except (MemoryError, RecursionError):
        raise
    except Exception as exc:
        # sqlglot's tokenizer puts every error in one of its own.
        if isinstance(exc.__cause__, (MemoryError, RecursionError)):
            raise exc.__cause__
        raise MetricSqlRefused("not_parsed", construct="tokens")
    return [
        _Token(t.token_type.name, t.text, text[t.start + 1 : t.end], t.line)
        for t in found
    ]


def _check_tokens(tokens: Sequence[_Token]) -> None:
    if not tokens:
        raise MetricSqlRefused("empty")
    for token in tokens:
        if token.kind == "SEMICOLON":
            raise MetricSqlRefused("not_one_statement", line=token.line)
    for token in tokens:
        if token.kind in ("L_BRACE", "R_BRACE", "BLOCK_START", "BLOCK_END"):
            raise MetricSqlRefused("template_not_allowed", line=token.line)
    if tokens[0].kind not in ("SELECT", "WITH", "L_PAREN"):
        raise MetricSqlRefused("not_a_select", line=tokens[0].line)
    for token in tokens:
        if token.kind == "STRING":
            value = token.text.casefold()
            if not _is_plain(token.inner) or any(
                f":{name}" in value for name in WINDOW_PLACEHOLDERS
            ):
                raise MetricSqlRefused("literal_not_allowed", line=token.line)
    for before, token in zip([None, *tokens], tokens):
        first = token.kind == "FROM" and before and before.kind == "L_PAREN"
        if token.kind == "PIPE_GT" or first:
            raise MetricSqlRefused(
                "construct_not_allowed", construct="pipe", line=token.line
            )
    depth = 0
    for token in tokens:
        if token.kind in ("L_PAREN", "L_BRACKET", "L_BRACE", "CASE"):
            depth += 1
            if depth > MAX_NESTING:
                raise MetricSqlRefused(
                    "too_nested", construct="nesting", line=token.line
                )
        elif token.kind in ("R_PAREN", "R_BRACKET", "R_BRACE", "END"):
            depth -= 1


def _is_plain(value: str) -> bool:
    """No quote, no backslash, nothing unseen: no dialect reads an escape in it."""
    return not any(
        c in _QUOTES or c == "\\" or unicodedata.category(c) in _UNSEEN for c in value
    )


# -- the tree ---------------------------------------------------------------------


def _kind(node: Any) -> str:
    return type(node).__name__


def _is_empty(value: Any) -> bool:
    return value is None or value is False or value == [] or value == ""


def _line(node: Any) -> Optional[int]:
    """The line of the first name under ``node``; few other nodes keep one."""
    lines = (n.meta.get("line") for n in node.walk() if _kind(n) == "Identifier")
    return next(lines, None)


def _refuse(reason: str, node: Any, construct: Optional[str] = None) -> NoReturn:
    raise MetricSqlRefused(reason, construct=construct or _kind(node), line=_line(node))


def _parse(text: str, dialect: str) -> Any:
    try:
        statements = sqlglot.parse(text, read=dialect)
    except (MemoryError, RecursionError):
        raise
    except Exception:
        raise MetricSqlRefused("not_parsed")
    finally:
        # A broken CONNECT BY leaves this behind, for every later text.
        sqlglot.Parser.NO_PAREN_FUNCTION_PARSERS.pop("PRIOR", None)
    # Counted as they come, an empty statement included.
    if len(statements) != 1:
        raise MetricSqlRefused("not_one_statement")
    if _kind(statements[0]) not in ("Select", "Union"):
        raise MetricSqlRefused("not_a_select", construct=_kind(statements[0]))
    return statements[0]


def _nodes_within_depth(root: Any) -> list[Any]:
    """Every node, parents first.  Nothing recursive has run on the tree yet."""
    nodes: list[Any] = []
    stack = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_TREE_DEPTH:
            raise MetricSqlRefused("too_nested", construct="depth")
        nodes.append(node)
        children = list(node.iter_expressions())
        stack.extend((child, depth + 1) for child in reversed(children))
    return nodes


def _shape(node: Any) -> tuple[Any, ...]:
    """One node without its children, or a type's name: INTEGER is written INT64."""
    held = []
    for name, value in node.args.items():
        if isinstance(value, (list, sqlglot_exp.Expression)):
            held.append((name, len(value) if isinstance(value, list) else 1))
        elif not _is_empty(value) and _kind(node) != "DataType":
            held.append((name, value))
    return _kind(node), sorted(held)


#: Nodes with a more telling reason than ``construct_not_allowed``.
_REASONS: Final[Mapping[str, str]] = (
    dict.fromkeys(("Limit", "Offset", "Fetch"), "row_limit")
    | dict.fromkeys(("Parameter", "SessionParameter"), "parameter_not_allowed")
    | dict.fromkeys(
        ("RawString", "ByteString", "HexString", "BitString", "UnicodeString")
        + ("National",),
        "literal_not_allowed",
    )
)


def _check_node(node: Any, lists: DialectLists) -> None:
    """One node: its class, its arguments, its position."""
    kind = _kind(node)
    if kind in _REASONS:
        _refuse(_REASONS[kind], node)
    for name, value in node.args.items():
        # sqlglot reads `o.items AS (a)` as an alias with a column of None.
        if isinstance(value, list) and any(v is None for v in value):
            _refuse("construct_not_allowed", node, f"{kind}.{name}")
    if kind == "Table" and _kind(node.this) != "Identifier":
        raise _table_refused(lists.identifiers, node)
    if kind == "Dot" and isinstance(node.expression, sqlglot_exp.Func):
        _refuse("function_not_allowed", node, "qualified")
    if kind == "Select" and any(node.args.get(k) for k in ("limit", "offset")):
        _refuse("row_limit", node)
    if kind == "Select" and node.args.get("group") and node.args.get("order"):
        # sqlglot writes an expression here as its alias, also a column's name.
        made = {c.this for c in node.expressions if _kind(c) == "Alias"}
        if any(key in made for key in node.args["group"].expressions):
            _refuse("not_stable", node, "group_order")
    if isinstance(node, sqlglot_exp.Func):
        _check_function(node, kind, lists)
        return

    allowed = lists.nodes.get(kind)
    if allowed is None:
        _refuse("construct_not_allowed", node)
    for name, value in node.args.items():
        if name not in allowed and not _is_empty(value):
            _refuse("construct_not_allowed", node, f"{kind}.{name}")
    if kind == "Placeholder" and node.this not in WINDOW_PLACEHOLDERS:
        _refuse("parameter_not_allowed", node)
    elif kind == "Join":
        side, join = node.args.get("side"), node.args.get("kind")
        if (side and side not in lists.join_sides) or (
            join and join not in lists.join_kinds
        ):
            _refuse("construct_not_allowed", node, "Join.kind")
        conditioned = node.args.get("on") or node.args.get("using")
        if side and not conditioned and _kind(node.this) != "Unnest":
            _refuse("construct_not_allowed", node, "join_condition")
    elif kind == "Is" and _kind(node.expression) != "Null":
        _refuse("construct_not_allowed", node)
    elif kind == "Dot" and _kind(node.expression) != "Identifier":
        _refuse("construct_not_allowed", node)
    elif kind == "DataType" and not (
        isinstance(node.this, sqlglot_exp.DataType.Type)
        and node.this.name in lists.types
    ):
        _refuse("construct_not_allowed", node)


def _check_array_names(nodes: Sequence[Any], tokens: Sequence[_Token]) -> None:
    """Refuse ``FROM t AS o, o.items``: sqlglot writes it without the name items."""
    arrays = [node for node in nodes if _kind(node) == "Unnest"]
    if len(arrays) > sum(token.kind == "UNNEST" for token in tokens):
        _refuse("construct_not_allowed", arrays[0], "array_alias")


def _check_function(node: Any, kind: str, lists: DialectLists) -> None:
    if _kind(node.parent) in ("Dot", "Table"):
        _refuse("function_not_allowed", node)
    if kind == "Anonymous":
        name = node.this if isinstance(node.this, str) else ""
        count = lists.untyped_functions.get(name.casefold())
        if len(node.expressions) != count or any(
            _kind(argument) == "Distinct" for argument in node.expressions
        ):
            _refuse("function_not_allowed", node)
        return
    arguments = lists.functions.get(kind)
    if arguments is None:
        _refuse("function_not_allowed", node)
    for name, value in node.args.items():
        if _is_empty(value):
            continue
        limit = arguments.get(name)
        if limit is None or not _within(limit, value):
            _refuse("function_not_allowed", node, f"{kind}.{name}")
    if kind == "Unnest":
        # A column of the table beside it, not an array made on the spot.
        if _kind(node.parent) not in ("From", "Join"):
            _refuse("function_not_allowed", node)
        for source in node.expressions:
            while _kind(source) == "Dot":
                source = source.this
            if _kind(source) != "Column":
                _refuse("function_not_allowed", node)


def _within(limit: ArgumentLimit, value: Any) -> bool:
    if limit.kind == "true":
        return value is True
    if limit.kind == "word":
        return isinstance(value, str) and value in limit.values
    if limit.kind == "node":
        return _kind(value) in limit.values
    if limit.kind == "number":
        return _kind(value) == "Literal" and value.this in limit.values
    values = value if isinstance(value, list) else [value]
    return all(isinstance(v, sqlglot_exp.Expression) for v in values)


_JSON_KEY: Final = re.compile(r"[A-Za-z0-9_]{1,255}")
_NUMBER: Final = re.compile(r"[0-9]*\.?[0-9]*([eE][+-]?[0-9]{1,3})?")


def _check_names_and_values(node: Any, lists: DialectLists) -> None:
    """One node's own words: date parts, text values, names, numbers."""
    kind = _kind(node)
    part = node.this if kind in ("Extract", "WeekStart") else node.args.get("unit")
    if part is not None and _kind(part) != "WeekStart":
        if _kind(part) not in ("Var", "Literal") or not _is_date_part(part, lists):
            _refuse("construct_not_allowed", node, "date_part")
    for value in node.args.values():
        if isinstance(value, str) and not _is_plain(value):
            if kind == "Identifier":
                _refuse("identifier_not_allowed", node)
            _refuse("literal_not_allowed", node)

    if kind == "Identifier":
        # A table's parts have patterns of their own: _resolve_tables.
        if _kind(node.parent) != "Table":
            if not _fully_matches(lists.identifiers.column, node.this):
                _refuse("identifier_not_allowed", node)
    elif kind == "JSONPathKey":
        if not _fully_matches(_JSON_KEY, node.this):
            _refuse("literal_not_allowed", node)
    elif kind == "Literal":
        if not node.is_string and not _fully_matches(_NUMBER, node.this):
            _refuse("literal_not_allowed", node, "number")
    elif kind == "Var":
        if not _is_date_part(node, lists):
            _refuse("construct_not_allowed", node)
    elif kind == "Column" and _kind(node.this) == "Identifier":
        # CURRENT_ROLE and its like are functions written as a column.
        if (
            not node.this.args.get("quoted")
            and node.name.casefold() in lists.keyword_columns
        ):
            _refuse("function_not_allowed", node, "keyword")


def _is_date_part(node: Any, lists: DialectLists) -> bool:
    return isinstance(node.this, str) and node.this.upper() in lists.date_parts


def _fully_matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


# -- the tables -------------------------------------------------------------------


def _table_refused(
    rules: IdentifierRules, node: Any = None, construct: str = "Table"
) -> MetricSqlRefused:
    return MetricSqlRefused(
        "table_not_allowed",
        construct=construct,
        line=None if node is None else _line(node),
        sentence=table_sentence(rules),
    )


def _resolve_tables(root: Any, rules: IdentifierRules) -> frozenset[tuple[str, ...]]:
    ctes = [cte.alias.casefold() for cte in root.find_all(sqlglot_exp.CTE)]
    if len(ctes) != len(set(ctes)):
        # Defined twice: which one is meant depends on WITH being recursive.
        raise _table_refused(rules, construct="CTE")
    # Names a first part must not have: `FROM orders AS o, o.items` reads a column.
    # A table without an alias has its last part as one.  A CTE has a TableAlias.
    aliases = {
        alias.name.casefold()
        for alias in root.find_all(sqlglot_exp.TableAlias)
        if alias.this
    }
    # For BigQuery sqlglot holds the name of `UNNEST(...) AS i` as a column's.
    for array in root.find_all(sqlglot_exp.Unnest):
        aliases |= {name.casefold() for name in array.alias_column_names}
    aliases |= {
        table.name.casefold()
        for table in root.find_all(sqlglot_exp.Table)
        if not table.alias and table.args.get("db")
    }
    tables: set[tuple[str, ...]] = set()
    visited: set[int] = set()
    for scope in traverse_scope(root):
        for table in scope.tables:
            visited.add(id(table))
            if _kind(table.this) != "Identifier":
                raise _table_refused(rules, table)
            parts = tuple(part.name for part in table.parts)
            if len(parts) == 1:
                if not _names_a_cte(table.this, scope):
                    raise _table_refused(rules, table)
                continue
            if parts[0].casefold() in aliases:
                raise _table_refused(rules, table, "alias")
            try:
                tables.add(validate_table_parts(rules, parts))
            except WarehouseQueryRefused:
                raise _table_refused(rules, table)
    if any(id(table) not in visited for table in root.find_all(sqlglot_exp.Table)):
        raise _table_refused(rules, construct="scope")
    if not tables:
        raise _table_refused(rules, construct="no_table")
    return frozenset(tables)


def _names_a_cte(name: Any, scope: Any) -> bool:
    # Not `sources`, which gives the CTE `c` for both of `FROM pg_user AS c, c`.
    source = scope.cte_sources.get(name.name)
    cte = source.expression.parent if source is not None else None
    if _kind(cte) != "CTE":
        return False
    defined = cte.args["alias"].this
    return defined.name == name.name and bool(defined.args.get("quoted")) == bool(
        name.args.get("quoted")
    )


# -- the output -------------------------------------------------------------------


def _branches(query: Any) -> Iterator[Any]:
    """The SELECTs whose rows the query returns, first to last."""
    stack = [query]
    while stack:
        node = stack.pop()
        if _kind(node) == "Union":
            stack += [node.expression, node.this]
        elif _kind(node) == "Subquery":
            stack.append(node.this)
        else:
            yield node


def _check_output(root: Any, metric_type: str) -> None:
    sentence = MEAN_OUTPUT_SENTENCE if metric_type == "mean" else None
    first: Optional[list[str]] = None
    for select in _branches(root):
        names: list[str] = []
        for column in select.expressions:
            name = column.args.get("alias") if _kind(column) == "Alias" else None
            if _kind(column) == "Column":
                name = column.this
            if _kind(name) != "Identifier":
                # No name of its own, or a star.
                raise MetricSqlRefused(
                    "output_columns", construct="unnamed", sentence=sentence
                )
            names.append(name.name.casefold())
        # A UNION pairs its columns by position: the order of the first branch.
        if tuple(sorted(names)) != _OUTPUT_COLUMNS[metric_type] or (
            first is not None and names != first
        ):
            raise MetricSqlRefused(
                "output_columns", construct="names", sentence=sentence
            )
        first = first or names


# -- writing ----------------------------------------------------------------------

#: Every listed node that can hold an interval's number, and where.
INTERVAL_ARGUMENTS: Final[Mapping[str, str]] = {
    "Interval": "this",
    "TimestampAdd": "expression",
    "TimestampSub": "expression",
    "DateAdd": "expression",
    "DateSub": "expression",
}
_WHOLE_NUMBER: Final = re.compile(r"-?[0-9]{1,9}")


def _restore_interval_numbers(tree: Any) -> None:
    for node in list(tree.walk()):
        argument = INTERVAL_ARGUMENTS.get(_kind(node))
        value = node.args.get(argument) if argument else None
        if _kind(value) != "Literal":
            continue
        if not _fully_matches(_WHOLE_NUMBER, value.this):
            _refuse("construct_not_allowed", node, "interval")
        node.set(argument, sqlglot_exp.Literal(this=value.this, is_string=False))


def _write(tree: Any, dialect: str) -> str:
    tree = tree.copy()
    for placeholder in list(tree.find_all(sqlglot_exp.Placeholder)):
        # sqlglot's own BigQuery spelling is @name.
        placeholder.replace(sqlglot_exp.Var(this=f":{placeholder.this}"))
    _restore_interval_numbers(tree)
    try:
        return tree.sql(
            dialect=dialect,
            comments=False,
            unsupported_level=sqlglot.ErrorLevel.RAISE,
        )
    except (MemoryError, RecursionError):
        raise
    except Exception:
        raise MetricSqlRefused("not_stable", construct="generator")


# -- the written text -------------------------------------------------------------


def _check_flat_text(text: str) -> None:
    """Refuse a written text that two tokenizers could split differently.

    It uses no tokenizer itself.  What is left has no escape in a quoted part,
    and no comment, second statement or parameter outside one.
    """

    def refuse() -> None:
        raise MetricSqlRefused("not_stable", construct="flat_text")

    quote = ""
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                quote = ""
                if text[i + 1 : i + 2] and text[i + 1] in _QUOTES:
                    refuse()
            elif c in _QUOTES or c == "\\" or unicodedata.category(c) == "Cc":
                refuse()
        elif c in _QUOTES:
            quote = c
        elif c in ";\\{}@#" or text[i : i + 2] in ("--", "/*", "*/", "//", "$$"):
            refuse()
    if quote:
        refuse()


def _check_nothing_changed(
    author: Sequence[_Token], written: Sequence[_Token], lists: DialectLists
) -> None:
    """Refuse unless the written text has the author's words, in the same order.

    sqlglot drops what it has no place for (``NUMERIC(10, 2)``) and adds what it
    misses: a bracket, an ``AND``.  Each is a guess at what the author meant.  The
    only differences allowed are those of :func:`_words`.
    """
    # Per open bracket: a comma in its FROM.  BigQuery takes no FULL JOIN after one.
    commas = [False]
    for typed, now in zip_longest(_words(author, lists), _words(written, lists)):
        if typed is None or now is None or typed.word != now.word:
            reason, construct = "not_stable", (typed or now).kind.lower()
            if typed and now and (typed.word, now.word) == ("JOIN", ","):
                reason, construct = "construct_not_allowed", "join_condition"
            line = typed and typed.line
            raise MetricSqlRefused(reason, construct=construct, line=line)
        if typed.word == "(":
            commas.append(False)
        elif typed.word == ")":
            commas.pop()
        elif typed.word == "SELECT":
            commas[-1] = False
        elif typed.kind == "COMMA" and now.kind == "CROSS":
            commas[-1] = True
        elif typed.word in ("RIGHT JOIN", "FULL JOIN") and commas[-1]:
            raise MetricSqlRefused("not_stable", construct="comma", line=typed.line)


class _Word(NamedTuple):
    word: str
    kind: str
    line: int


#: sqlglot moves a NOT (``a IS NOT NULL`` to ``NOT a IS NULL``), but not past these.
_NOT_STAYS: Final = frozenset(
    "R_PAREN COMMA AND OR WHEN THEN ELSE END SELECT FROM WHERE ON HAVING QUALIFY".split()
)
_BEFORE_SIGN: Final = frozenset(
    "SELECT COMMA L_PAREN PLUS DASH STAR SLASH EQ NEQ LT LTE GT GTE THEN ELSE".split()
)


def _words(tokens: Sequence[_Token], lists: DialectLists) -> list[_Word]:
    """The words of a text, with each spelling sqlglot changes written one way.

    Upper and lower case is left to the comparison of the trees.
    """
    words: list[_Word] = []
    skip, nots = 0, [0]  # nots: per open bracket or CASE
    kinds = ["", "", *(token.kind for token in tokens), "", "", ""]
    texts = ["", "", *(token.text.upper() for token in tokens), "", "", ""]
    for i, token in enumerate(tokens, 2):
        kind, before, after = kinds[i], kinds[i - 1], kinds[i + 1]
        if skip:
            skip -= 1
            continue
        if kind in _NOT_STAYS:
            words += [_Word("NOT", "NOT", token.line)] * nots[-1]
            nots[-1] = 0
        if kind in ("L_PAREN", "CASE"):
            nots.append(0)
        elif kind in ("R_PAREN", "END") and len(nots) > 1:
            nots.pop()
        text = " ".join(texts[i].split())
        said = [lists.spellings.get(text, text)]
        if kind == "NOT":
            nots[-1] += 1
            continue
        elif kind == "ALIAS" and after != "L_PAREN":
            continue  # `amount value` is written `amount AS value`.
        elif kind == "COMMA" and after == "FROM":
            continue  # BigQuery allows a comma after the last column.
        elif kind == "PLUS" and before in _BEFORE_SIGN:
            continue  # A sign, not a sum.
        elif kind in ("RIGHT", "FULL") and after in ("JOIN", "OUTER"):
            said = [f"{kind} JOIN"]
        elif kind == "CROSS" and after == "JOIN":
            said, skip = [","], 1  # `FROM a, UNNEST(b)` is written as a join.
        elif texts[i : i + 4] == ["WEEK", "(", "SUNDAY", ")"]:
            skip = 3  # A plain WEEK begins on Sunday.
        elif kind == "IDENTIFIER":
            parts = re.split(r"(\.)", token.text)
            said = [part if part == "." else f"`{part}`" for part in parts]
        elif kind == "STRING":
            said = [f"'{token.text}'"]
            if before == "INTERVAL" and _fully_matches(_WHOLE_NUMBER, token.text):
                said = ["-"] * token.text.startswith("-") + [token.text.lstrip("-")]
            elif before == "L_PAREN" and texts[i - 2] in lists.format_functions:
                said = [f"'{_expand_format(token.text, lists)}'"]
        elif kind in lists.types and kind != "INTERVAL" and after == "STRING":
            # DATE '2026-01-01' is written CAST('2026-01-01' AS DATE).
            said, skip = ["CAST", "(", f"'{tokens[i - 1].text}'", *said, ")"], 1
        words += [_Word(word, kind, token.line) for word in said]
    return words + [_Word("NOT", "NOT", tokens[-1].line)] * sum(nots)


def _expand_format(text: str, lists: DialectLists) -> str:
    """Spell out ``%F`` and its like, pair by pair, so ``%%F`` stays as it is."""
    spelled = lists.format_shorthands
    return re.sub(r"%.", lambda pair: spelled.get(pair[0], pair[0]), text)
