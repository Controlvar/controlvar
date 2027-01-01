"""What checking the SQL of a metric can answer: results, refusals and failures.

The API process reads these.  It never imports the check itself
(:mod:`modules.backend.app.core.warehouse_sql_gate`), which runs in a process
of its own (:mod:`modules.backend.app.core.warehouse_sql_child`), started by
:mod:`modules.backend.app.core.warehouse_sql_check`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal, Mapping, Optional

from modules.backend.app.core.warehouse_identifiers import (
    IDENTIFIER_RULES,
    IdentifierRules,
    WarehouseQueryRefused,
)

#: Goes up when a rule of the gate or of its lists changes an answer.
GATE_VERSION: Final = 1

#: The author's text.
MAX_SQL_CHARS: Final = 20_000
#: The text written from it, which is longer: an IN list gains a space a value.
MAX_NORMALIZED_CHARS: Final = 60_000

SqlMetricType = Literal["proportion", "mean"]

#: The exit status of a checking process that reached its memory limit.
EXIT_OUT_OF_MEMORY: Final = 3

#: Reason -> the sentence the author reads.
REFUSALS: Final[Mapping[str, str]] = {
    "warehouse_not_supported": "SQL metrics are not available for this warehouse.",
    "empty": "Write a SELECT statement.",
    "too_long": (
        "The SQL is too long. The limit is 20,000 characters, or 60,000 once "
        "Controlvar has written it out in full."
    ),
    "character_not_allowed": (
        "The SQL contains a control or invisible character. Paste it as plain text."
    ),
    "not_one_statement": (
        "Write exactly one statement. One semicolon is allowed at the very end, "
        "with nothing after it."
    ),
    "template_not_allowed": (
        "Braces are not allowed, so dbt templates such as {{ ref() }} do not work "
        "here. Write the table's full name."
    ),
    "not_a_select": "The SQL must be one SELECT, optionally starting with WITH.",
    "too_nested": (
        "The SQL is nested too deeply or chains too many conditions. Use IN for "
        "long lists, or move part of it into a view."
    ),
    "not_parsed": ("The SQL could not be read. Check that it runs in your warehouse."),
    "table_not_allowed": (
        "Write each table's full name (<parts>), or use a name defined earlier in "
        "WITH, in the same upper and lower case. Table functions and stages are not "
        "allowed."
    ),
    "row_limit": (
        "LIMIT, TOP, OFFSET and FETCH are not allowed, because the metric would use "
        "only part of the data. To keep one row per key, use ROW_NUMBER."
    ),
    "parameter_not_allowed": (
        "The only placeholders allowed are :window_start and :window_end."
    ),
    "function_not_allowed": (
        "This function is not allowed in a SQL metric, or not in this position. "
        "Compute it in a view and read the view."
    ),
    "construct_not_allowed": (
        "This SQL feature is not allowed in a SQL metric. Use it in a view and read "
        "the view."
    ),
    "literal_not_allowed": (
        "Text values must be written as 'text' and cannot contain quotes, "
        "backslashes or control characters. JSON keys may contain only letters, "
        "digits and underscores. Otherwise, use a view."
    ),
    "identifier_not_allowed": (
        "A column name or alias uses characters that are not allowed for this "
        "warehouse. Rename it in a view."
    ),
    "output_columns": (
        "The SELECT must return exactly unit_id and event_at, by name, in every "
        "SELECT of a UNION."
    ),
    "not_stable": (
        "Controlvar could not write this SQL back safely. Simplify it, or put it in "
        "a view."
    ),
    "written_differently": (
        "This release writes this SQL differently. Check it and save it again."
    ),
}
#: Construct -> a sentence of its own, where there is something else to type.
SENTENCES: Final[Mapping[str, str]] = {
    "pipe": "Write SELECT, WHERE and GROUP BY instead of pipe syntax (|>, or FROM first).",
    "join_condition": (
        "Write ON or USING straight after the table of each JOIN, or write CROSS JOIN. "
        "For an array column write CROSS JOIN UNNEST(column) AS name, or LEFT JOIN."
    ),
    "array_alias": "Write an array column in FROM as UNNEST(column) AS name.",
    "group_order": "Remove ORDER BY from the SELECT that has GROUP BY.",
}
#: The columns of a mean, which has one more.
MEAN_OUTPUT_SENTENCE: Final = REFUSALS["output_columns"].replace(
    "unit_id and event_at", "unit_id, event_at and value"
)


def table_sentence(rules: IdentifierRules) -> str:
    parts = ".".join(rules.table_part_names)
    return REFUSALS["table_not_allowed"].replace("<parts>", parts)


#: Every sentence a refusal can have.
ALL_SENTENCES: Final = frozenset(
    {*REFUSALS.values(), *SENTENCES.values(), MEAN_OUTPUT_SENTENCE}
    | {table_sentence(rules) for rules in IDENTIFIER_RULES.values()}
)


class MetricSqlRefused(WarehouseQueryRefused):
    """The SQL of a metric was refused.

    ``reason`` is a key of :data:`REFUSALS` and the message its sentence.
    ``line`` counts from 1 in the author's text and is None when sqlglot kept
    no position.  ``construct`` is sqlglot's class name or a fixed word.
    """

    def __init__(
        self,
        reason: str,
        *,
        construct: Optional[str] = None,
        line: Optional[int] = None,
        sentence: Optional[str] = None,
    ) -> None:
        sentence = sentence or SENTENCES.get(construct or "") or REFUSALS[reason]
        super().__init__("sql_refused", "sql", sentence)
        self.reason = reason
        self.construct = construct
        self.line = line


@dataclass(frozen=True)
class CheckedMetricSql:
    """A metric's SQL that passed, as it may be stored and sent."""

    dialect: str
    #: The SQL, written again.  Not the author's text.
    normalized: str
    #: Of ``normalized``, in UTF-8: 64 lower-case hex digits.
    sha256: str
    #: The tables it reads, each as its checked parts; no CTE name.
    tables: frozenset[tuple[str, ...]]
    gate_version: int = GATE_VERSION


#: Code -> the HTTP status and the sentence of a check that gave no verdict.
CHECK_FAILURES: Final[Mapping[str, tuple[int, str]]] = {
    "sql_check_stopped": (
        422,
        "This SQL takes too long to check. Simplify it, or put part of it in a view.",
    ),
    "sql_check_busy": (503, "Controlvar is busy checking other SQL. Try again."),
    "sql_check_allowance": (
        429,
        "You have used your SQL checking time. Try again in a few minutes.",
    ),
    "internal": (500, "The SQL could not be checked."),
}


class SqlCheckFailed(Exception):
    """The check gave no verdict on the SQL: it says nothing about its content.

    ``code`` is a key of :data:`CHECK_FAILURES`; a route answers with ``status``
    and the message.  A run that meets one makes no run row, sends nothing and
    does not say that the stored SQL needs a review.
    """

    def __init__(self, code: str) -> None:
        self.status, sentence = CHECK_FAILURES[code]
        super().__init__(sentence)
        self.code = code
