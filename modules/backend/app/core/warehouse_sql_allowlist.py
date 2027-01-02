"""What the SQL of a metric may contain, per warehouse: data, no code.

:mod:`modules.backend.app.core.warehouse_sql_gate` reads a metric's SQL into
sqlglot's tree and compares every node with the lists here.  Each list says
what is **allowed**; anything absent is refused, a class sqlglot adds later
included.  Nodes and functions are named by sqlglot's class names, so this
module does not import sqlglot.  One class has several names, NVL and COALESCE,
so a name BigQuery does not know can pass; BigQuery then says so.

Only BigQuery has lists.  Every other warehouse is refused as
``warehouse_not_supported``.  Adding one is adding an entry to
:data:`DIALECT_LISTS`, the one map the gate looks in: there is no function
that registers a dialect and no setting that adds one.

Every entry is there because an accepted case needs it
(``test_every_list_entry_has_an_accepted_case``).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal, Mapping, TypeVar

from modules.backend.app.core.warehouse_identifiers import BIGQUERY, IdentifierRules


@dataclass(frozen=True)
class ArgumentLimit:
    """What one argument of a listed function may hold.

    * ``expression``: an expression, or a list of them (each node of which is
      checked in its turn);
    * ``true``: exactly ``True``, a flag sqlglot's parser sets by itself;
    * ``word``: one of ``values``, a plain string set by the parser;
    * ``number``: one of ``values``, as a literal;
    * ``node``: a node whose class is one of ``values``.
    """

    kind: Literal["expression", "true", "word", "number", "node"]
    values: frozenset[str] = frozenset()


ANY_EXPRESSION: Final = ArgumentLimit("expression")
_TRUE: Final = ArgumentLimit("true")
_JSON_PATH: Final = ArgumentLimit("node", frozenset({"JSONPath"}))
_YEAR_1970: Final = ArgumentLimit("number", frozenset({"1970"}))
_TRIM_SIDE: Final = ArgumentLimit("word", frozenset({"LEADING", "TRAILING"}))

Arguments = Mapping[str, ArgumentLimit]
_T = TypeVar("_T")


@dataclass(frozen=True)
class DialectLists:
    """One warehouse's identifier rules and everything its SQL may contain."""

    identifiers: IdentifierRules
    #: Node class -> the arguments it may carry.
    nodes: Mapping[str, frozenset[str]]
    #: Function class -> the arguments it may carry, and what each may hold.
    functions: Mapping[str, Arguments]
    #: Functions sqlglot has no class for, in lower case -> how many
    #: arguments each takes.
    untyped_functions: Mapping[str, int]
    #: sqlglot's names of the types a CAST may name.
    types: frozenset[str]
    #: Words that name a part of a date, in upper case.
    date_parts: frozenset[str]
    #: Unquoted column names that are functions without brackets, lower case.
    keyword_columns: frozenset[str]
    join_sides: frozenset[str]
    join_kinds: frozenset[str]
    #: Functions whose first argument is a date format, in upper case.
    format_functions: frozenset[str]
    #: Format elements sqlglot writes out, and what it writes.
    format_shorthands: Mapping[str, str]
    #: Words sqlglot writes as another word for the same thing, in upper case.
    spellings: Mapping[str, str]


def _args(names: str, **limits: ArgumentLimit) -> Arguments:
    return MappingProxyType(dict.fromkeys(names.split(), ANY_EXPRESSION) | limits)


def _by_class(groups: Mapping[str, _T]) -> Mapping[str, _T]:
    """``{"Add Sub": x}`` as ``{"Add": x, "Sub": x}``; no class twice."""
    listed: dict[str, _T] = {}
    for classes, arguments in groups.items():
        for name in classes.split():
            assert name not in listed, name
            listed[name] = arguments
    return MappingProxyType(listed)


_BIGQUERY_NODE_ARGUMENTS: Final = {
    "Select": "expressions from_ where joins with_ group having distinct order qualify",
    "Union": "this expression distinct order with_",
    "Subquery CTE Alias": "this alias",
    "With Order Tuple Distinct JSONPath": "expressions",
    "TableAlias": "this columns",
    "From Where Having Qualify Paren Not Neg Boolean Var Placeholder": "this",
    "Join": "this side kind on using",
    "Table": "this db catalog alias",
    "Column": "this table db catalog",
    "Identifier": "this quoted",
    "Group": "expressions all",
    "Ordered": "this desc nulls_first",
    # Never in the outermost SELECT: the output check refuses it there.
    "Star": "except_",
    "Literal": "this is_string",
    "Null JSONPathRoot": "",
    "Add Sub Mul Div Mod IntDiv": "this expression",
    "EQ NEQ GT GTE LT LTE NullSafeEQ NullSafeNEQ": "this expression",
    "DPipe": "this expression safe",
    "Like": "this expression negate",
    "Between": "this low high",
    "In": "this expressions query",
    "Is": "this expression",
    "Window": "this partition_by order over spec",
    "WindowSpec": "kind start start_side end end_side",
    "Bracket": "this expressions offset safe",
    "Dot": "this expression",
    "Interval": "this unit",
    # A type's own arguments stay only so that NUMERIC(10, 2) is refused
    # for what it is: sqlglot writes it back without them.
    "DataType": "this expressions",
    "DataTypeParam JSONPathKey JSONPathSubscript": "this",
}

_BIGQUERY_FUNCTIONS: Final = _by_class(
    {
        "And Or Nullif Pow RegexpLike Left Right SafeDivide StartsWith EndsWith Split": (
            _args("this expression")
        ),
        "Case": _args("this ifs default"),
        "If": _args("this true false"),
        "Cast": _args("this to"),
        "TryCast": _args("this to", safe=_TRUE),
        "Coalesce Greatest Least": _args("this expressions"),
        "Count": _args("this", big_int=_TRUE),
        "Sum Avg Min Max LogicalOr LogicalAnd CountIf ApproxDistinct AnyValue": (
            _args("this")
        ),
        "Abs Ceil Floor Sqrt Ln Exp Sign Lower Upper ArraySize Exists": _args("this"),
        "FirstValue LastValue TsOrDsToDatetime UnixSeconds WeekStart": _args("this"),
        "RowNumber Rank DenseRank": _args(""),
        "Lag Lead": _args("this offset default"),
        "Round": _args("this decimals"),
        "Trim": _args("this expression", position=_TRIM_SIDE),
        "Substring": _args("this start length"),
        "Length": _args("this", binary=_TRUE),
        "Concat": _args("expressions", safe=_TRUE),
        "Replace RegexpReplace": _args("this expression replacement"),
        "RegexpExtract": _args(
            "this expression group", null_if_pos_overflow=_TRUE, null_if_no_match=_TRUE
        ),
        "StrPosition": _args("this substr"),
        "Extract": _args("this expression"),
        "JSONExtractScalar": _args("this", expression=_JSON_PATH, scalar_only=_TRUE),
        "JSONExtract": _args("this", expression=_JSON_PATH),
        "Unnest": _args("expressions alias"),
        "Timestamp": _args("this zone", with_tz=_TRUE),
        "Date": _args("this zone"),
        "UnixToTime": _args("this scale"),
        "TimestampTrunc DateTrunc": _args("this unit zone"),
        "TimestampAdd TimestampSub DateAdd DateSub": _args("this expression unit"),
        "TimestampDiff": _args("this expression unit", boundary_for_date=_TRUE),
        "DateDiff": _args("this expression unit", date_part_boundary=_TRUE),
        "StrToTime": _args("this format zone", default_year=_YEAR_1970),
        "StrToDate": _args("this format", default_year=_YEAR_1970),
    }
)

#: BigQuery.  Left out on purpose: functions whose answer changes between two
#: runs, functions that read the session, generators, and functions that build
#: large values (REPEAT, LPAD, ARRAY_AGG, STRING_AGG).  ANY_VALUE is the one
#: exception: it may pick another row, and real metrics need it.
#:
#: sqlglot reads BigQuery's DATETIME as TIMESTAMP and its TIMESTAMP as
#: TIMESTAMPTZ, so there is no DATETIME among the types.
_BIGQUERY: Final = DialectLists(
    identifiers=BIGQUERY,
    nodes=_by_class(
        {k: frozenset(v.split()) for k, v in _BIGQUERY_NODE_ARGUMENTS.items()}
    ),
    functions=_BIGQUERY_FUNCTIONS,
    untyped_functions=MappingProxyType({"ieee_divide": 2}),
    types=frozenset(
        "BOOLEAN TINYINT SMALLINT INT BIGINT DECIMAL BIGDECIMAL FLOAT DOUBLE CHAR"
        " VARCHAR TEXT DATE TIMESTAMP TIMESTAMPTZ INTERVAL JSON".split()
    ),
    date_parts=frozenset(
        "DATE YEAR ISOYEAR QUARTER MONTH WEEK ISOWEEK DAY DAYOFWEEK DAYOFYEAR HOUR"
        " MINUTE SECOND MILLISECOND MICROSECOND SUNDAY MONDAY TUESDAY WEDNESDAY"
        " THURSDAY FRIDAY SATURDAY".split()
    ),
    keyword_columns=frozenset(
        "current_user session_user system_user current_role current_catalog"
        " current_schema current_database current_date current_time"
        " current_timestamp current_warehouse current_account localtime"
        " localtimestamp sysdate systimestamp nextval currval".split()
    ),
    join_sides=frozenset({"LEFT", "RIGHT", "FULL"}),
    join_kinds=frozenset({"INNER", "OUTER", "CROSS"}),
    format_functions=frozenset({"PARSE_TIMESTAMP", "PARSE_DATE"}),
    format_shorthands=MappingProxyType(
        {"%F": "%Y-%m-%d", "%T": "%H:%M:%S", "%D": "%m/%d/%y"}
    ),
    spellings=MappingProxyType(
        {
            "!=": "<>",
            "STRPOS": "INSTR",
            **dict.fromkeys("INT INTEGER BIGINT SMALLINT TINYINT".split(), "INT64"),
            **dict.fromkeys("CHAR VARCHAR TEXT".split(), "STRING"),
            **dict.fromkeys("FLOAT DOUBLE".split(), "FLOAT64"),
            "DECIMAL": "NUMERIC",
            "BIGDECIMAL": "BIGNUMERIC",
            "BOOLEAN": "BOOL",
        }
    ),
)

#: The one map the gate looks a warehouse up in.  Read-only.
DIALECT_LISTS: Final[Mapping[str, DialectLists]] = MappingProxyType(
    {"bigquery": _BIGQUERY}
)
#: The warehouses a metric's SQL can be checked for.
GATE_DIALECTS: Final[frozenset[str]] = frozenset(DIALECT_LISTS)
