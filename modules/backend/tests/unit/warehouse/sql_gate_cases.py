"""The SQL the metric SQL gate is tested with: what it accepts, what it refuses.

``<T>`` stands for a table, ``<M>`` for a whole metric, and a *value* is an
expression put in the metric's value column (:func:`metric`).

An accepted case is its text, or ``(text, written)`` when the gate writes it
another way.  Counts are pinned in ``test_sql_gate.py``; the verdict, reason
and written text of every case are pinned in ``sql_gate_snapshot.txt``, which
is written again only by::

    python -m modules.backend.tests.unit.warehouse.sql_gate_cases --write
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, NamedTuple, Optional, Union

from modules.backend.app.core import warehouse_sql_gate as gate

TABLE = "`acme-prod.shop.orders`"
USERS = "`acme-prod.shop.users`"
SNAPSHOT = Path(__file__).parent / "sql_gate_snapshot.txt"


def metric(value: str = "amount", tail: str = "", table: str = TABLE) -> str:
    return f"SELECT user_id AS unit_id, ts AS event_at, {value} AS value FROM {table}{tail}"


def expand(text: str) -> str:
    return text.replace("<M>", metric()).replace("<T>", TABLE).replace("<U>", USERS)


Accepted = Union[str, tuple[str, str]]


def _list(text: str) -> tuple[str, ...]:
    """Cases several to a line, `` ; `` between them."""
    return tuple(" ".join(case.split()) for case in text.split(" ;"))


ACCEPTED_METRICS: tuple[Accepted, ...] = (
    "SELECT user_id AS unit_id, created_at AS event_at, amount AS value FROM <T> WHERE status = 'paid'",
    "SELECT user_id AS unit_id, created_at AS event_at, amount AS value FROM acme-prod.shop.orders WHERE created_at >= :window_start AND created_at < :window_end",
    (
        "WITH paid AS (SELECT * FROM <T> WHERE status IN ('paid','shipped')), r AS (SELECT order_id, SUM(amount) AS refunded FROM `acme-prod.shop.refunds` GROUP BY order_id) SELECT CAST(p.user_id AS STRING) AS unit_id, p.created_at AS event_at, p.amount - COALESCE(r.refunded, 0) AS value FROM paid AS p LEFT JOIN r ON r.order_id = p.order_id",
        "WITH paid AS (SELECT * FROM <T> WHERE status IN ('paid', 'shipped')), r AS (SELECT order_id, SUM(amount) AS refunded FROM `acme-prod.shop.refunds` GROUP BY order_id) SELECT CAST(p.user_id AS STRING) AS unit_id, p.created_at AS event_at, p.amount - COALESCE(r.refunded, 0) AS value FROM paid AS p LEFT JOIN r ON r.order_id = p.order_id",
    ),
    "SELECT user_pseudo_id AS unit_id, TIMESTAMP_MICROS(event_timestamp) AS event_at, (SELECT COALESCE(p.value.int_value, p.value.double_value) FROM UNNEST(event_params) AS p WHERE p.key = 'value') AS value FROM `acme-prod.analytics.events` WHERE event_name = 'purchase'",
    "SELECT o.user_id AS unit_id, o.created_at AS event_at, i.price * i.quantity AS value FROM <T> AS o CROSS JOIN UNNEST(o.items) AS i",
    (
        "SELECT o.user_id AS unit_id, o.created_at AS event_at, i.price AS value FROM <T> AS o, UNNEST(o.items) AS i",
        "SELECT o.user_id AS unit_id, o.created_at AS event_at, i.price AS value FROM <T> AS o CROSS JOIN UNNEST(o.items) AS i",
    ),
    "WITH c AS (SELECT * FROM <T>) SELECT user_id AS unit_id, ts AS event_at, amount AS value FROM c UNION ALL SELECT user_id AS unit_id, ts AS event_at, -amount AS value FROM c UNION ALL <M>",
    "SELECT unit_id, event_at, value FROM (SELECT user_id AS unit_id, ts AS event_at, amount AS value, ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY ts DESC) AS rn FROM <T>) WHERE rn = 1",
    "<M> QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY ts DESC) = 1",
    "SELECT user_id AS unit_id, TIMESTAMP(day) AS event_at, CASE WHEN plan = 'pro' THEN 2 WHEN plan LIKE 'team%' THEN 3 ELSE 1 END AS value FROM `acme-prod.shop.daily`",
    "SELECT user_id AS unit_id, TIMESTAMP_TRUNC(ts, DAY) AS event_at, COUNT(DISTINCT session_id) AS value FROM `acme-prod.shop.sessions` GROUP BY user_id, event_at",
    "SELECT JSON_VALUE(payload, '$.user.id') AS unit_id, ts AS event_at, SAFE_CAST(JSON_VALUE(payload, '$.amount') AS FLOAT64) AS value FROM `acme-prod.shop.raw`",
    metric(
        "IF(currency = 'USD', amount, amount * fx)",
        " WHERE REGEXP_CONTAINS(sku, '^SKU-[0-9]+$')",
    ),
    metric(
        "SAFE_DIVIDE(amount, NULLIF(qty, 0))",
        " WHERE NOT is_test AND qty BETWEEN 1 AND 10",
    ),
    "SELECT user_id AS unit_id, ts AS event_at, amount AS value FROM `acme-prod.web.orders` UNION ALL SELECT user_id AS unit_id, ts AS event_at, amount AS value FROM `acme-prod.app.orders`",
    # The one proportion: it has no value column.
    (
        "SELECT user_id AS unit_id, ts AS event_at FROM <T> WHERE EXISTS (SELECT 1 FROM <U> AS u WHERE u.id = user_id AND u.country = 'US')",
        "SELECT user_id AS unit_id, ts AS event_at FROM <T> WHERE EXISTS(SELECT 1 FROM <U> AS u WHERE u.id = user_id AND u.country = 'US')",
    ),
    "SELECT user_id AS unit_id, TIMESTAMP_ADD(ts, INTERVAL 1 DAY) AS event_at, TIMESTAMP_DIFF(ended, ts, SECOND) AS value FROM `acme-prod.shop.sessions`",
    metric(
        "SUM(amount) OVER (PARTITION BY user_id ORDER BY ts ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"
    ),
    metric(
        "ROUND(GREATEST(LEAST(amount, 500), 0), 2)",
        " WHERE LOWER(TRIM(country)) = 'us' AND EXTRACT(HOUR FROM ts) < 12",
    ),
    "SELECT user_id AS unit_id, day AS event_at, SUM(amount) AS value FROM <T> GROUP BY user_id, day HAVING SUM(amount) > 0 AND COUNT(*) <= 100",
    "SELECT DISTINCT user_id AS unit_id, ts AS event_at, amount AS value FROM <T> ORDER BY 1",
    "SELECT o.user_id AS unit_id, o.ts AS event_at, o.amount AS value FROM <T> AS o INNER JOIN <U> AS u USING (user_id) WHERE u.active = TRUE OR u.country LIKE 'U%' OR u.plan IS NULL",
    "<M> UNION DISTINCT SELECT user_id AS unit_id, ts AS event_at, amount AS value FROM <U>",
    (
        "<M> WHERE EXISTS (SELECT 1 FROM <U> AS u WHERE u.id = user_id)",
        "<M> WHERE EXISTS(SELECT 1 FROM <U> AS u WHERE u.id = user_id)",
    ),
    metric(
        "CASE WHEN country IS NOT DISTINCT FROM 'US' THEN 1 END",
        " WHERE country || plan <> 'USpro'",
    ),
    metric("CAST(amount AS NUMERIC) / 100"),
    metric(
        "SUM(amount) OVER (PARTITION BY user_id ORDER BY ts ROWS BETWEEN 6 PRECEDING AND 1 FOLLOWING)"
    ),
    metric("o.`amount`", " AS o"),
    metric(
        "COUNT(*) OVER (PARTITION BY user_id)",
        " WHERE (country, plan) IN (('US', 'pro'), ('CA', 'pro'))",
    ),
    "SELECT user_id AS unit_id, TIMESTAMP(day) AS event_at, SUM(amount) AS value FROM <T> GROUP BY ALL",
    metric("JSON_VALUE(payload, '$.items[0].price')"),
    "SELECT unit_id, event_at, value FROM (SELECT * EXCEPT (rn) FROM (SELECT user_id AS unit_id, ts AS event_at, amount AS value, ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY ts) AS rn FROM <T>) AS a WHERE rn = 1) AS b",
    metric("LOGICAL_AND(ok)"),
    metric("DATE_TRUNC(d, WEEK(MONDAY))"),
    metric("DIV(a, b)"),
    metric("props.a.b.c.d"),
)

#: Each one the value of a metric.
ACCEPTED_FORMS: tuple[Accepted, ...] = (
    *_list(
        """
        COUNT(*) ; COUNT(DISTINCT a) ; SUM(a) ; AVG(a) ; MIN(a) ; MAX(a) ;
        COALESCE(a, b) ; NULLIF(a, b) ; GREATEST(a, b) ; LEAST(a, b) ; ABS(a) ;
        ROUND(a, 2) ; CEIL(a) ; CEILING(a) ; FLOOR(a) ; SQRT(a) ; POWER(a, 2) ;
        POW(a, 2) ; LN(a) ; EXP(a) ; MOD(a, 2) ; SIGN(a) ; LOWER(a) ; UPPER(a) ; TRIM(a)
        ; LTRIM(a) ; RTRIM(a) ; SUBSTR(a, 1, 2) ; SUBSTRING(a, 1, 2) ; LENGTH(a) ;
        CONCAT(a, b) ; a || b ; REPLACE(a, 'x', 'y') ; LEFT(a, 2) ; RIGHT(a, 2) ;
        CAST(a AS DATE) ; EXTRACT(DAY FROM a) ; ROW_NUMBER() OVER (ORDER BY a) ;
        RANK() OVER (ORDER BY a) ; DENSE_RANK() OVER (ORDER BY a) ;
        LAG(a, 1) OVER (ORDER BY b) ; LEAD(a) OVER (ORDER BY b) ;
        FIRST_VALUE(a) OVER (ORDER BY b) ; LAST_VALUE(a) OVER (ORDER BY b) ; a IS NULL ;
        a <> b ; a IS DISTINCT FROM b ; a IN (SELECT c FROM <T>) ;
        CASE a WHEN 1 THEN 2 END ; -a ; SAFE_DIVIDE(a, b) ; SAFE_CAST(a AS INT64) ;
        IFNULL(a, 0) ; COUNTIF(a > 1) ; TIMESTAMP(a) ; TIMESTAMP(a, 'UTC') ; DATE(a) ;
        DATE(a, 'UTC') ; DATETIME(a) ; TIMESTAMP_MICROS(a) ; TIMESTAMP_MILLIS(a) ;
        TIMESTAMP_SECONDS(a) ; UNIX_SECONDS(a) ; TIMESTAMP_TRUNC(a, DAY) ;
        DATE_TRUNC(a, MONTH) ; DATE_TRUNC(a, WEEK(MONDAY)) ;
        TIMESTAMP_ADD(a, INTERVAL 1 DAY) ; TIMESTAMP_SUB(a, INTERVAL 1 DAY) ;
        TIMESTAMP_DIFF(a, b, DAY) ; DATE_ADD(a, INTERVAL 1 DAY) ;
        DATE_SUB(a, INTERVAL 1 DAY) ; DATE_DIFF(a, b, DAY) ; PARSE_DATE('%Y%m%d', a) ;
        JSON_VALUE(a, '$.b') ; JSON_EXTRACT_SCALAR(a, '$.b') ; JSON_QUERY(a, '$.b') ;
        REGEXP_CONTAINS(a, 'x') ; REGEXP_EXTRACT(a, 'x') ; REGEXP_REPLACE(a, 'x', 'y') ;
        STARTS_WITH(a, 'x') ; ENDS_WITH(a, 'x') ; SPLIT(a, ',')[OFFSET(0)] ;
        ARRAY_LENGTH(a) ; APPROX_COUNT_DISTINCT(a) ; ANY_VALUE(a) ; LOGICAL_OR(a) ;
        a[OFFSET(0)].b ; IEEE_DIVIDE(a, b) ; DIV(a, b)
        """
    ),
    ("a IS NOT NULL", "NOT a IS NULL"),
    ("a NOT IN (1,2)", "NOT a IN (1, 2)"),
    ("(a+b)*c", "(a + b) * c"),
    ("IF(a>1,1,0)", "IF(a > 1, 1, 0)"),
    ("PARSE_TIMESTAMP('%Y-%m-%d', a)", "PARSE_TIMESTAMP('%F', a)"),
    ("STRPOS(a, 'x')", "INSTR(a, 'x')"),
)

ACCEPTED_FURTHER: tuple[Accepted, ...] = (
    *_list(
        """
        a NOT LIKE 'x%' ; TRIM(a, 'x') ; LAG(a, 1, 0) OVER (ORDER BY b) ;
        LEAD(a, 1, 0) OVER (ORDER BY b) ; REGEXP_EXTRACT(a, '(x)y') ;
        TIMESTAMP_TRUNC(a, DAY, 'UTC') ; DATE_TRUNC(a, DAY, 'UTC') ;
        PARSE_DATE('%%F', a) ; TIMESTAMP_ADD(a, INTERVAL -1 DAY) ;
        COUNT(DISTINCT IF(a > 1, b, NULL)) ; JSON_VALUE(p, '$.a[0][1]') ;
        a[SAFE_OFFSET(0)]
        """
    ),
    (
        "PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%S', a, 'UTC')",
        "PARSE_TIMESTAMP('%F %T', a, 'UTC')",
    ),
    ("PARSE_DATE('%m/%d/%y', a)", "PARSE_DATE('%D', a)"),
    ("TIMESTAMP_ADD(a, INTERVAL '-1' DAY)", "TIMESTAMP_ADD(a, INTERVAL -1 DAY)"),
    ("ts - INTERVAL '3' HOUR", "ts - INTERVAL 3 HOUR"),
)
ACCEPTED_UNION = "<M> UNION ALL <M> ORDER BY 1"

#: So that every entry of the lists has an accepted case.
DATE_PARTS = tuple(
    "DATE YEAR ISOYEAR QUARTER MONTH WEEK ISOWEEK DAY DAYOFWEEK DAYOFYEAR HOUR MINUTE"
    " SECOND MILLISECOND MICROSECOND".split()
)
WEEKDAYS = tuple("SUNDAY MONDAY TUESDAY WEDNESDAY THURSDAY FRIDAY SATURDAY".split())
#: The name the gate writes: the names BigQuery sees.
TYPES = {
    written: names.split()
    for written, names in {
        "INT64": "INT64 INTEGER INT BIGINT SMALLINT TINYINT",
        "NUMERIC": "NUMERIC DECIMAL",
        "BIGNUMERIC": "BIGNUMERIC BIGDECIMAL",
        "FLOAT64": "FLOAT64 FLOAT DOUBLE",
        "STRING": "STRING CHAR VARCHAR TEXT",
        "BOOL": "BOOL BOOLEAN",
    }.items()
} | {name: [name] for name in "DATE DATETIME TIMESTAMP JSON INTERVAL".split()}
ACCEPTED_FOR_THE_LISTS: tuple[Accepted, ...] = (
    *(f"EXTRACT({part} FROM a)" for part in DATE_PARTS),
    # A plain WEEK begins on Sunday.
    ("DATE_TRUNC(a, WEEK(SUNDAY))", "DATE_TRUNC(a, WEEK)"),
    *(f"DATE_TRUNC(a, WEEK({day}))" for day in WEEKDAYS[1:]),
    *(
        (f"CAST(a AS {name})", f"CAST(a AS {written})")
        for written, names in TYPES.items()
        for name in names
    ),
)
ACCEPTED_JOINS = (
    "<M> RIGHT JOIN <U> AS u ON u.id = user_id",
    "<M> FULL OUTER JOIN <U> AS u ON u.id = user_id",
)

#: Reason -> values refused for it.
REFUSED_VALUES: dict[str, tuple[str, ...]] = {
    "template_not_allowed": ("{{ ref('x') }}", "${x}"),
    "parameter_not_allowed": ("?", ":other", "@x", "@@x"),
    "not_parsed": (
        "CAST(a AS evil)",
        ":1",
        "%(x)s",
        "'it''s'",
        "$$a'b$$",
        "X'1F'",
    ),
    "character_not_allowed": ("'a\u200bb'", "'a\u2028b'", "'a\ud800b'"),
    "row_limit": ("SUM(a LIMIT 3)",),
    "too_nested": (
        "(" * 17 + "a" + ")" * 17,
        "NOT " * 108 + "a",
        "- " * 328 + "a",
        "(" * 5000 + "a",
        " + ".join(["a"] * 200),
        "CASE WHEN a THEN " * 17 + "1" + " END" * 17,
    ),
    "literal_not_allowed": (
        "'say \"hi\"'",
        "'a`b'",
        "'a\\b'",
        "'a\\' ; DELETE FROM t --'",
        "'a\tb'",
        "N'ab'",
        "E'a\\'b'",
        "r'ab'",
        "b'ab'",
        "U&'\\0041'",
        "REGEXP_EXTRACT(a, r'(\\d+)')",
        "JSON_VALUE(a, '$.\"x y\"')",
        "JSON_VALUE(p, '$[\"a\"]')",
        "'a\\x41'",
        "':window_start'",
        "'x :WINDOW_END'",
        "JSON_VALUE(p, '$.a-b')",
        "JSON_VALUE(p, '$." + "k" * 256 + "')",
        "JSON_VALUE(p, '$.caf\u00e9')",
        "1e1000",
    ),
    "identifier_not_allowed": ("$1", "$$ab$$"),
    "output_columns": ("1 AS extra, amount", "2 AS event_at, amount"),
    "function_not_allowed": (
        *_list(
            """
            evil(amount) ; evil(a, b) ; evil.lower(amount) ; CURRENT_TIMESTAMP ;
            current_user ; current_role ; CURRENT_DATE ; REPEAT(a,9) ; RANDOM() ;
            PG_SLEEP(1) ; ARRAY_AGG(a) ; MD5(a) ; SYSTEM$CANCEL_ALL_QUERIES(1) ;
            a COLLATE 'x' ; `p.d.f`(a) ; SAFE.SUBSTR(a,1) ; SAFE.PARSE_DATE('%F', a) ;
            NET.HOST(a) ; KEYS.NEW_KEYSET('x') ; ARRAY(SELECT 1) ; UNNEST(b) ;
            ANY_VALUE(a).b ; COUNT(a, b) ; MIN(a, b) ; MAX(a, 3) ;
            ROUND(a, 2, 'ROUND_HALF_EVEN') ; REGEXP_CONTAINS(a, 'x', 'i') ;
            REGEXP_EXTRACT(a, 'x', 2) ; STRPOS(a, 'x', 2) ; JSON_VALUE(p, b) ;
            JSON_VALUE(p, '$[a]') ; ARRAY_LENGTH(a, 1) ; CAST(a AS STRING FORMAT 'YYYY')
            ; SAFE_CAST(a AS DATE FORMAT 'YYYY') ; LEFT(a, 2, 3) ;
            RANK(a) OVER (ORDER BY a) ; IEEE_DIVIDE(a) ; IEEE_DIVIDE(DISTINCT a, b) ;
            APPROX_COUNT_DISTINCT(a, 2)
            """
        ),
    ),
    "construct_not_allowed": (
        *_list(
            """
            DATE_TRUNC(ts, 'DAY), SESSION_USER(), (1') ; DATE_TRUNC(ts, 'DAY) + ABS((1')
            ; JSON_VALUE(p,'$.items[*].a') ; a LIKE 'x' ESCAPE '!' ; a IN UNNEST(b) ;
            ANY_VALUE(a HAVING MAX b) ; COUNT(DISTINCT a IGNORE NULLS) ; a IS TRUE ;
            a IS NOT TRUE ; CAST(a AS BYTES) ; CAST(a AS GEOGRAPHY) ; CAST(a AS TIME) ;
            a[OFFSET(0)].* ; TIMESTAMP_ADD(a, INTERVAL 1 FORTNIGHT) ;
            DATE_TRUNC(a, FORTNIGHT) ; ts + INTERVAL 1.5 DAY ;
            TIMESTAMP_ADD(ts, INTERVAL 1.5 DAY) ; TIMESTAMP_SUB(ts, INTERVAL 1.5 DAY) ;
            DATE_ADD(d, INTERVAL 1.5 DAY) ; DATE_SUB(d, INTERVAL 1.5 DAY) ;
            COALESCE(x -> x, a)
            """
        ),
    ),
    "not_stable": (
        *_list(
            """
            CAST(a AS NUMERIC(10, 2)) ; 10 + CAST(a AS NUMERIC(10, 2)) + 2 ;
            CAST(a AS STRING(20)) ; LENGTH(a, b) ; LENGTH(a, TRUE) ; SPLIT(a, ',', b) ;
            JSON_VALUE(p, '$.b', '$.c') ; JSON_VALUE(p, 'a.b') ; JSON_VALUE(p, '$ .a') ;
            JSON_VALUE(p) ; DATE_TRUNC(a, 'DAY') ; PARSE_DATE('%x', a) ;
            PARSE_DATE('%%Y-%m-%d', a) ; CAST(a AS DATE FORMAT 'YYYY') ;
            ts - INTERVAL '1 day' ; TIMESTAMP_ADD(a, INTERVAL 07 DAY) ; a % 2 ; .5 * a ;
            'a' 'b' ; TIMESTAMP_TRUNC(ts, M) ; TIMESTAMP_ADD(ts, INTERVAL 1 M) ;
            TIMESTAMP_ADD(ts, INTERVAL '1') ; IF(a > 1, , b) ; DATE_DIFF(a, , DAY) ;
            IF a THEN 1 ELSE 2 END ; if + 1 ; FLOOR(b / 10 * 10 ; a NOT NULL ;
            SUM(a) OVER (PARTITION BY ORDER BY ts) ; CASE WHEN q = 1 b END ; a == 1 ;
            TIMESTAMP_ADD(a, INTERVAL 1 WEEK(MONDAY)) ; SPLIT(a) ;
            WEEK(SUNDAY) ; a NOT IN (1) = b
            """
        ),
    ),
}

_CTE = "WITH c AS (SELECT * FROM <T>) "
READ = "SELECT user_id AS unit_id, ts AS event_at, amount AS value FROM "

#: One-part and dotted names that only look like a CTE or a table.
SCOPE_CASES = (
    "SELECT user_id AS unit_id, ts AS event_at, (SELECT COUNT(*) FROM pg_user) AS value FROM (WITH pg_user AS (SELECT * FROM <T>) SELECT * FROM pg_user) AS q",
    "WITH x AS (SELECT * FROM pg_user), pg_user AS (SELECT * FROM <T>) " + READ + "x",
    "WITH pg_user AS (SELECT * FROM pg_user) " + READ + "pg_user CROSS JOIN <T>",
    "WITH `PG_USER` AS (SELECT * FROM <T>) " + READ + "PG_USER",
    _CTE
    + "SELECT c.user_id AS unit_id, c.ts AS event_at, c.amount AS value FROM pg_user AS c, c",
    "(" + _CTE + READ + "c) UNION ALL " + READ + "c",
    _CTE + READ + "c UNION ALL " + READ + "other",
    _CTE + READ + "other UNION ALL " + READ + "c",
    "WITH x AS (SELECT * FROM <T>) "
    + READ
    + "(WITH x AS (SELECT * FROM <T> UNION ALL SELECT * FROM x) SELECT * FROM x)",
    "WITH x AS (SELECT * FROM <T>) "
    + READ
    + "(WITH X AS (SELECT * FROM <T>) SELECT * FROM X) AS q CROSS JOIN x",
    "SELECT o.user_id AS unit_id, o.ts AS event_at, (SELECT MAX(price) FROM o.items.sub) AS value FROM <T> AS o",
    metric("(SELECT MAX(price) FROM orders.items.sub)"),
    metric("(SELECT MAX(price) FROM o.items.sub)", " AS O"),
    metric("1", " AS o, UNNEST(o.details) AS detail, detail.subs.leafs"),
    metric("1", " AS o, UNNEST(o.details) AS Detail, detail.subs.leafs AS l"),
)

_GROUPED = (
    "SELECT user_id AS unit_id, DATE_TRUNC(DATE(ts), WEEK) AS event_at,"
    " SUM(amount) AS value FROM <T> GROUP BY "
)

#: Reason -> whole statements refused for it.
REFUSED_QUERIES: dict[str, tuple[str, ...]] = {
    "empty": ("", " ", "-- c", ";"),
    "too_long": ("<M>" + " " * 20_000,),
    "not_one_statement": (
        "<M>;;",
        ";<M>",
        "<M>; -- c",
        "<M>;\n;\n",
        "<M>; DELETE FROM t",
        "DECLARE x INT64; <M>",
        "BEGIN SELECT 1; END",
    ),
    "template_not_allowed": (READ + "{{ ref('x') }}",),
    "not_a_select": _list(
        """
        DELETE FROM shop.orders ; INSERT INTO shop.t SELECT 1 AS a ; DROP TABLE shop.t ;
        GRANT SELECT ON shop.t TO x ; SET x = 1 ; CALL p() ; TRUNCATE TABLE shop.t ;
        COPY shop.t FROM 's3://x' ; EXPLAIN <M> ; SHOW TABLES ;
        MERGE INTO shop.t USING shop.u ON a=b WHEN MATCHED THEN DELETE ;
        EXPORT DATA OPTIONS(uri='gs://x') AS <M> ;
        FROM <T> |> SELECT user_id AS unit_id, ts AS event_at, amount AS value ; (<M>)
        """
    ),
    "not_parsed": (
        "<M> SETTINGS max_threads = 1",
        "<M> FORMAT JSON",
        READ + "acme-prod.shop.orders@-3600",
    ),
    "too_nested": (
        "<M> WHERE " + " AND ".join(["a = 1"] * 200),
        "<M> WHERE " + " AND ".join(["a = 1"] * 37),
    ),
    "row_limit": (
        "<M> LIMIT 10",
        "<M> LIMIT 10 OFFSET 5",
        "<M> FETCH FIRST 5 ROWS ONLY",
    ),
    "construct_not_allowed": (
        "<M> FOR UPDATE",
        "SELECT user_id AS unit_id, ts AS event_at, amount AS value INTO x FROM <T>",
        "WITH x AS (DELETE FROM shop.orders RETURNING user_id) <M>",
        "WITH RECURSIVE x AS (SELECT 1 AS a) <M>",
        "<M> TABLESAMPLE BERNOULLI (10)",
        READ + "(VALUES (1)) AS t(a)",
        "<M> NATURAL JOIN <T>",
        "<M> LEFT SEMI JOIN <T> AS u ON u.a = b",
        "<M> LEFT ANTI JOIN <T> AS u ON u.a = b",
        "<M> STRAIGHT_JOIN <T> AS u ON u.a = b",
        "SELECT o.a AS unit_id, o.b AS event_at, c AS value FROM <T> AS o, o.d AS (c)",
        "<M> FOR SYSTEM_TIME AS OF TIMESTAMP '2020-01-01'",
        "<M> FOR SYSTEM_TIME AS OF CURRENT_TIMESTAMP()",
        "SELECT AS STRUCT user_id AS unit_id, ts AS event_at, amount AS value FROM <T>",
        # A pipe filters, joins or orders what stands before it, by its new names.
        metric("amount / 100", " |> WHERE value > 5"),
        metric("SUM(amount)", " GROUP BY user_id, ts |> WHERE value > 5"),
        "<M> |> DISTINCT",
        READ + "(FROM <T>)",
        "<M> |> JOIN <U> AS u USING (user_id)",
        "<M> |> ORDER BY ts",
        "WITH c AS (SELECT * FROM <T> |> WHERE amount > 5) " + READ + "c",
        # A JOIN without its condition.
        "<M> AS o JOIN <U> AS u",
        "<M> AS o JOIN <U> AS u WHERE u.on = 1",
        "<M> AS o JOIN <U> AS u, <T> AS t ON t.a = o.a",
        "<M> AS o LEFT JOIN <U> AS u",
        "<M> AS o JOIN <U> AS u JOIN <U> AS w ON w.a = u.a ON u.a = o.a",
        "<M> AS o JOIN UNNEST(o.items) AS i",
        "<M> AS o LEFT JOIN o.items AS i",
        metric("(SELECT MAX(u.a) FROM <U> AS u JOIN <T> AS t)"),
        # An array whose name would be lost.
        metric("COUNT(items)", " AS o LEFT JOIN o.items"),
        metric("items.price", " AS o, o.items"),
        metric("i.price", " AS o, o.items AS i"),
        metric("items.price", " AS o CROSS JOIN o.items"),
        "<M> START WITH a = 1 CONNECT BY a = b",
        "<M> CONNECT BY PRIOR a = b",
    ),
    "not_stable": (
        _GROUPED + "user_id, DATE_TRUNC(DATE(ts), WEEK) ORDER BY event_at",
        _GROUPED + "user_id ORDER BY event_at",
        "<M> WHERE a BETWEEN 1 10 AND active",
        "<M> AS t JOIN <U> AS u USING (t.user_id)",
        "<M> AS a, <U> AS b FULL JOIN <T> AS c ON a.x = c.x",
        "<M> AS a, (SELECT 1 AS x) AS b RIGHT OUTER JOIN <T> AS c ON a.x = c.x",
        "<M> AS cross JOIN <U> AS u",
        "WITH c(a) AS (SELECT user_id FROM <T>) SELECT a AS unit_id, a AS event_at, a AS value FROM c",
    ),
    "function_not_allowed": (
        READ + "UNNEST(GENERATE_ARRAY(1,10)) AS a",
        "<M> AS o, UNNEST(o.items) AS i WITH OFFSET AS n",
        metric("i", " AS o, UNNEST(o.items) AS i WITH OFFSET AS n"),
        metric("i", " AS o, UNNEST(SPLIT(o.tags, ',')) AS i"),
    ),
    "identifier_not_allowed": (
        *(
            f"SELECT `{name}` AS unit_id, ts AS event_at, amount AS value FROM <T>"
            for name in ("a b", "a\\`b", "a\\b", "caf\u00e9", "1a", "a;b")
        ),
        "WITH `a b` AS (SELECT * FROM <T>) " + READ + "`a b`",
    ),
    "table_not_allowed": (
        *(
            READ + table
            for table in _list(
                """
                orders ; otherx.a.b.c.d ; pg_catalog.pg_user ; pg_user ; p.d.f(1) ;
                ML.PREDICT(MODEL p.d.m, TABLE p.d.t) ; EXTERNAL_QUERY('c','SELECT 1') ;
                `acme-prod.a.events_*`
                """
            )
        ),
        "SELECT 1 AS unit_id, 2 AS event_at, 3 AS value",
        *SCOPE_CASES,
    ),
    "output_columns": (
        "SELECT * FROM <T>",
        "SELECT user_id AS unit_id, ts AS event_at, amount AS val FROM <T>",
        "SELECT user_id AS unit_id, ts, amount AS value FROM <T>",
        "<M> UNION ALL SELECT ts AS event_at, user_id AS unit_id, amount AS value FROM <T>",
        "<M> UNION ALL SELECT user_id, ts, 1 FROM <T>",
    ),
}

#: Near misses of the refusals, which are accepted.
CONTROLS: tuple[Accepted, ...] = (
    ("<M>;", "<M>"),
    ("SELECT /*+ X(t) */" + metric().removeprefix("SELECT"), "<M>"),
    metric("'a;b -- c'"),
    metric("'caf\u00e9'"),
    metric("''"),
    (
        "SELECT `a.b` AS unit_id, ts AS event_at, amount AS value FROM <T>",
        "SELECT `a`.`b` AS unit_id, ts AS event_at, amount AS value FROM <T>",
    ),
    "SELECT User_ID AS unit_id, ts AS event_at, amount AS value FROM <T>",
    "SELECT user_id AS UNIT_ID, ts AS event_at, amount AS value FROM <T>",
    "SELECT user_id AS `Unit_Id`, ts AS event_at, amount AS value FROM <T>",
    metric("(" * 15 + "a" + ")" * 15),
    metric("(" * 16 + "a" + ")" * 16),
    "<M> WHERE " + " AND ".join(["a = 1"] * 25),
    metric("'" + "a" * 19_900 + "'"),
    ("<M> # ; DELETE FROM t", "<M>"),
    (metric("a -- b\n"), metric("a")),
    "<M> WHERE " + " AND ".join(["a = 1"] * 36),
    metric("JSON_VALUE(p, '$." + "k" * 255 + "')"),
    metric("`current_date`"),
    metric("index + format + model + session"),
    # What may be written another way.
    (
        "select user_id unit_id, ts event_at, lower(amount) value, from <T> t where t.a != 1",
        "SELECT user_id AS unit_id, ts AS event_at, lower(amount) AS value FROM <T> AS t WHERE t.a <> 1",
    ),
    (metric("+a * +b"), metric("a * b")),
    (metric("COALESCE(a, +1) - +b"), metric("COALESCE(a, 1) - b")),
    (metric("DATE '2026-01-31'"), metric("CAST('2026-01-31' AS DATE)")),
    (
        "<M> WHERE ts >= TIMESTAMP '2026-01-31 00:00:00' AND a < NUMERIC '1.5'",
        "<M> WHERE ts >= CAST('2026-01-31 00:00:00' AS TIMESTAMP) AND a < CAST('1.5' AS NUMERIC)",
    ),
    (metric("ABS(a) IS NOT NULL"), metric("NOT ABS(a) IS NULL")),
    (
        metric("CASE WHEN a THEN b END IS NOT NULL AND c NOT BETWEEN 1 AND 2"),
        metric("NOT CASE WHEN a THEN b END IS NULL AND NOT c BETWEEN 1 AND 2"),
    ),
    (
        "<M> AS o, <U> AS u LEFT JOIN <U> AS w ON w.a = RIGHT(u.a, 2)",
        "<M> AS o CROSS JOIN <U> AS u LEFT JOIN <U> AS w ON w.a = RIGHT(u.a, 2)",
    ),
    "<M> AS o CROSS JOIN <U> AS u FULL JOIN <U> AS w ON w.a = u.a",
    (
        "<M> AS o, <U> AS u UNION ALL <M> AS o FULL JOIN <U> AS u ON o.a = u.a",
        "<M> AS o CROSS JOIN <U> AS u UNION ALL <M> AS o FULL JOIN <U> AS u ON o.a = u.a",
    ),
    metric("a[OFFSET(0)] + a[OFFSET(1)] + a[OFFSET(2)] + a[OFFSET(3)]"),
    metric("`index` + `format` + `model` + `session`"),
    metric("DATE(TIMESTAMP(DATE(DATETIME(a))))"),
    metric("i.price", " AS o LEFT JOIN UNNEST(o.items) AS i"),
    metric("price", " AS o CROSS JOIN UNNEST(o.items)"),
    metric("items.price", " AS o CROSS JOIN UNNEST(o.items) AS items"),
    "<M> AS o INNER JOIN <U> AS u ON u.a = o.a LEFT JOIN <U> AS w USING (a)",
    _GROUPED + "1, 2 ORDER BY 2",
    _GROUPED + "unit_id, event_at ORDER BY event_at",
    _GROUPED + "user_id, DATE_TRUNC(DATE(ts), WEEK)",
)


class Case(NamedTuple):
    id: str
    sql: str
    #: None: refused for ``reason``.
    written: Optional[str]
    reason: Optional[str] = None

    @property
    def metric_type(self) -> gate.SqlMetricType:
        refused = self.written is None
        return "mean" if refused or "value" in self.sql else "proportion"


def _case_id(group: str, number: int, text: str) -> str:
    shown = text.encode("unicode_escape").decode("ascii")
    return f"{group}{number:03d} {shown if len(shown) <= 60 else shown[:57] + '...'}"


def _accepted(group: str, cases: tuple[Accepted, ...], values: bool) -> Iterator[Case]:
    for number, case in enumerate(cases, 1):
        text, written = case if isinstance(case, tuple) else (case, case)
        shown = text
        if values:
            text, written = metric(text), metric(written)
        yield Case(_case_id(group, number, shown), expand(text), expand(written))


def _refused() -> Iterator[Case]:
    number = 0
    for values, groups in ((True, REFUSED_VALUES), (False, REFUSED_QUERIES)):
        for reason, texts in groups.items():
            for text in texts:
                number += 1
                sql = expand(metric(text) if values else text)
                yield Case(_case_id("refused", number, text), sql, None, reason)


METRICS = tuple(_accepted("metric", ACCEPTED_METRICS, values=False))
FORMS = tuple(_accepted("form", ACCEPTED_FORMS, values=True))
FURTHER = (
    *_accepted("further", ACCEPTED_FURTHER, values=True),
    *_accepted("union", (ACCEPTED_UNION,), values=False),
)
FOR_THE_LISTS = (
    *_accepted("list", ACCEPTED_FOR_THE_LISTS, values=True),
    *_accepted("join", ACCEPTED_JOINS, values=False),
)
ACCEPTED_CONTROLS = tuple(_accepted("control", CONTROLS, values=False))
ACCEPTED = METRICS + FORMS + FURTHER + FOR_THE_LISTS
REFUSED = tuple(_refused())


def outcome(case: Case) -> str:
    """One line for the snapshot."""
    try:
        checked = gate.check_metric_sql(case.sql, "bigquery", case.metric_type)
    except gate.MetricSqlRefused as refused:
        answer = f"refused {refused.reason}"
        # How a deep text is caught depends on the stack it is checked on.
        if refused.reason != "too_nested":
            answer += f" {refused.construct} line {refused.line}"
    else:
        answer = f"accepted {checked.normalized}"
        if len(answer) > 2000:
            answer = f"accepted sha256 {checked.sha256}"
    return f"bigquery | {case.id} | {answer}"


def snapshot() -> str:
    cases = (*ACCEPTED, *ACCEPTED_CONTROLS, *REFUSED)
    return "".join(f"{outcome(case)}\n" for case in cases)


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        sys.exit("usage: python -m ...sql_gate_cases --write")
    SNAPSHOT.write_text(snapshot(), encoding="utf-8")
