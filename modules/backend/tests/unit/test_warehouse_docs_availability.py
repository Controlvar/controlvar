"""The warehouse analysis page says which warehouses are available, and no others.

Enabling a connector (``ENABLED_CONNECTORS``) is a public claim, and the page
that says which warehouses are available has to change in the same pull
request.  The page's other statements are pinned in core,
``backend/tests/unit/docs/test_warehouse_docs_claims.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from modules.backend.app.schemas.warehouse_connections import (
    DatabricksConnectionCreate,
)
from modules.backend.app.warehouse import databricks
from modules.backend.app.warehouse.connectors import (
    ENABLED_CONNECTORS,
    KNOWN_CONNECTORS,
)
from modules.backend.app.warehouse.errors import (
    MESSAGES,
    WarehouseError,
    WarehouseErrorCode,
)

pytestmark = pytest.mark.unit

PAGE = Path(__file__).resolve().parents[4] / "docs" / "api" / "warehouse-analytics.md"


NAMES = {
    "bigquery": "BigQuery",
    "snowflake": "Snowflake",
    "athena": "Amazon Athena",
    "redshift": "Amazon Redshift",
    "databricks": "Databricks",
}


def _text() -> str:
    return re.sub(r"\s+", " ", PAGE.read_text(encoding="utf-8"))


def test_the_page_says_no_warehouse_is_available_exactly_while_none_is():
    says_none = "no warehouse is available yet" in _text().lower()
    assert says_none == (not ENABLED_CONNECTORS)


@pytest.mark.parametrize("warehouse_type", KNOWN_CONNECTORS)
def test_the_page_says_a_warehouse_is_available_exactly_while_it_is(warehouse_type):
    says_available = f"{NAMES[warehouse_type]} is available" in _text()
    assert says_available == (warehouse_type in ENABLED_CONNECTORS)


# -- the Troubleshooting section (#1809) --------------------------------------

_POINTER = re.compile(
    r"See (?P<section>[A-Z][A-Za-z ]{2,40}) in the warehouse analysis docs\."
)


def _headings() -> list[str]:
    return [
        line.lstrip("#").strip()
        for line in PAGE.read_text(encoding="utf-8").splitlines()
        if re.match(r"#{1,6} ", line)
    ]


def _troubleshooting_rows() -> list[list[str]]:
    """The cells of each body row of the table under ``## Troubleshooting``."""
    rows: list[list[str]] = []
    in_section = False
    for line in PAGE.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_section = line[3:].strip() == "Troubleshooting"
        elif in_section and line.startswith("|"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if cells[0] != "Code" and not set(cells[0]) <= {"-", ":"}:
                rows.append(cells)
    return rows


@pytest.mark.regression
def test_the_unrecognised_error_text_names_a_section_the_page_has():
    """#1809: the text said "See Troubleshooting." and the page had no such heading."""
    match = _POINTER.search(MESSAGES[WarehouseErrorCode.UNRECOGNISED_WAREHOUSE_ERROR])
    assert match, "the text must say: See <Section> in the warehouse analysis docs."
    assert match.group("section") in _headings()


def test_the_troubleshooting_table_has_one_row_per_error_code_with_its_status():
    rows = _troubleshooting_rows()
    codes = [row[0].strip("`") for row in rows]
    assert sorted(codes) == sorted(code.value for code in WarehouseErrorCode)
    assert set(MESSAGES) == set(WarehouseErrorCode)
    for row in rows:
        code = WarehouseErrorCode(row[0].strip("`"))
        assert row[1] == str(WarehouseError(code).status_code), code.value


# -- the Amazon Redshift setup's two JSON policies (#826) ------------------------------


def _redshift_setup_json() -> list[object]:
    """The parsed ``json`` fences of ``## Setting up Amazon Redshift``."""
    section: list[str] = []
    in_section = False
    for line in PAGE.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_section = line[3:].strip() == "Setting up Amazon Redshift"
        elif in_section:
            section.append(line)
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in section:
        stripped = line.strip()
        if current is None and stripped == "```json":
            current = []
        elif current is not None and stripped == "```":
            blocks.append(current)
            current = None
        elif current is not None:
            current.append(line)
    assert current is None, "an unclosed json fence"
    return [json.loads("\n".join(block)) for block in blocks]


_ACCOUNT = "<your-account-id>"
_WORKGROUP = f"arn:aws:redshift-serverless:<region>:{_ACCOUNT}:workgroup/<workgroup-id>"
_CLUSTER = f"arn:aws:redshift:<region>:{_ACCOUNT}:cluster:<cluster-identifier>"

#: The trust policy of the green run (its trust-customer.json), with the run's
#: identity and external ID replaced by placeholders and a neutral Sid.
EXPECTED_TRUST = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "ControlvarWithThisExternalId",
            "Effect": "Allow",
            "Principal": {"AWS": "<ARN of the identity the API runs as>"},
            "Action": "sts:AssumeRole",
            "Condition": {
                "StringEquals": {
                    "sts:ExternalId": "<the external ID shown on the connection>"
                }
            },
        }
    ],
}

#: The permissions policy of the green run (its policy-customer.json), with the
#: run's resources replaced by placeholders and neutral Sids.
EXPECTED_PERMISSIONS = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "RunInTheWarehouse",
            "Effect": "Allow",
            "Action": [
                "redshift-data:BatchExecuteStatement",
                "redshift-data:DescribeTable",
            ],
            "Resource": [_WORKGROUP, _CLUSTER],
        },
        {
            "Sid": "OwnStatementsOnly",
            "Effect": "Allow",
            "Action": [
                "redshift-data:DescribeStatement",
                "redshift-data:GetStatementResult",
                "redshift-data:CancelStatement",
            ],
            "Resource": "*",
            "Condition": {
                "StringEquals": {
                    "redshift-data:statement-owner-iam-userid": "${aws:userid}"
                }
            },
        },
        {
            "Sid": "ServerlessSignIn",
            "Effect": "Allow",
            "Action": "redshift-serverless:GetCredentials",
            "Resource": _WORKGROUP,
        },
        {
            "Sid": "ClusterSignIn",
            "Effect": "Allow",
            "Action": "redshift:GetClusterCredentials",
            "Resource": [
                f"arn:aws:redshift:<region>:{_ACCOUNT}:dbuser:<cluster-identifier>/<database-user>",
                f"arn:aws:redshift:<region>:{_ACCOUNT}:dbname:<cluster-identifier>/<database>",
            ],
        },
    ],
}


def test_the_redshift_setup_json_is_exactly_the_proven_policies():
    """Every key, action, resource and condition on the page is the run's."""
    trust, permissions = _redshift_setup_json()
    assert trust == EXPECTED_TRUST
    assert permissions == EXPECTED_PERMISSIONS


def test_the_redshift_setup_json_parses_and_keeps_what_the_run_proved():
    """The trust policy needs the external ID; the permissions policy lets a
    role touch only its own statements and signs in to exactly what it names.

    Both mirror the policies the green live run (wl-redshift-20261118T011715Z-6b77b53f)
    used, with its resource names replaced by placeholders.
    """
    trust, permissions = _redshift_setup_json()

    (assume,) = trust["Statement"]
    assert assume["Effect"] == "Allow" and assume["Action"] == "sts:AssumeRole"
    assert list(assume["Condition"]["StringEquals"]) == ["sts:ExternalId"]

    by_sid = {s["Sid"]: s for s in permissions["Statement"]}
    assert list(by_sid) == [
        "RunInTheWarehouse",
        "OwnStatementsOnly",
        "ServerlessSignIn",
        "ClusterSignIn",
    ]
    own = by_sid["OwnStatementsOnly"]
    assert own["Action"] == [
        "redshift-data:DescribeStatement",
        "redshift-data:GetStatementResult",
        "redshift-data:CancelStatement",
    ]
    assert own["Condition"] == {
        "StringEquals": {"redshift-data:statement-owner-iam-userid": "${aws:userid}"}
    }
    assert by_sid["RunInTheWarehouse"]["Action"] == [
        "redshift-data:BatchExecuteStatement",
        "redshift-data:DescribeTable",
    ]
    # Everything but the statement-owner statement names its resources.
    for sid, statement in by_sid.items():
        if sid == "OwnStatementsOnly":
            continue
        resources = statement["Resource"]
        for resource in [resources] if isinstance(resources, str) else resources:
            assert "*" not in resource, (sid, resource)
    actions = {
        a
        for s in permissions["Statement"]
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    assert not any("ListStatements" in a for a in actions), actions


# -- the pages that answer "which warehouses?" in one sentence (#r4) -------------------

_ROOT = Path(__file__).resolve().parents[4]

#: The page and the start of the line on it that says which warehouses are
#: available. Each line must name every enabled connector, and no other one
#: except as "not yet".
AVAILABILITY_LINES = [
    ("docs/getting-started/faq.md", "Yes, if it is "),
    ("docs/getting-started/modules.md", "| Warehouse analytics |"),
    ("README.md", "| `warehouse` |"),
    ("README.md", "  Snowflake, "),
    ("ROADMAP.md", "- Warehouse analysis (beta, full profile) works today on "),
    ("demo/DEMO_GUIDE.md", "> Yes, as a beta in the full profile"),
]


@pytest.mark.regression
@pytest.mark.parametrize(("page", "start"), AVAILABILITY_LINES)
def test_each_page_names_every_enabled_warehouse_and_no_other(page, start):
    """A page said "Snowflake and BigQuery" after Redshift was enabled."""
    lines = [
        line
        for line in (_ROOT / page).read_text(encoding="utf-8").splitlines()
        if line.startswith(start)
    ]
    assert len(lines) == 1, f"{page}: expected one line starting {start!r}"
    line = lines[0].replace("Amazon Athena is not yet", "")
    sentences = [
        sentence
        for sentence in re.split(r"(?<=\.)\s+", line)
        if any(NAMES[kind] in sentence for kind in KNOWN_CONNECTORS)
    ]
    assert sentences, f"{page}: no sentence names a warehouse"
    for sentence in sentences:
        for warehouse_type in KNOWN_CONNECTORS:
            named = NAMES[warehouse_type] in sentence
            assert named == (warehouse_type in ENABLED_CONNECTORS), (
                f"{page}: {NAMES[warehouse_type]} is "
                f"{'enabled' if warehouse_type in ENABLED_CONNECTORS else 'not enabled'}"
                f" (in: {sentence[:60]!r})"
            )


# -- the Databricks setup (#1605) -------------------------------------------------

DATABRICKS_SETUP = "Setting up Databricks"


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _section(title: str) -> str:
    """The lines of ``## <title>``, up to the next ``## `` heading."""
    lines: list[str] = []
    in_section = False
    for line in PAGE.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_section = line[3:].strip() == title
        elif in_section:
            lines.append(line)
    assert lines, f"the page has no section {title!r}"
    return "\n".join(lines)


def _fences(text: str, language: str) -> list[list[str]]:
    """The lines of each fence of *language* in *text*, at any indentation."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if current is None and stripped == "```" + language:
            current = []
        elif current is not None and stripped == "```":
            blocks.append(current)
            current = None
        elif current is not None:
            current.append(stripped)
    assert current is None, "an unclosed fence"
    return blocks


def _steps(section: str) -> list[tuple[int, str]]:
    """Each numbered step of *section*: its number and its text, flattened.

    A step runs to the next numbered line; the list ends at the first line
    that is neither indented, blank nor numbered."""
    steps: list[list] = []
    for line in section.splitlines():
        numbered = re.match(r"([0-9]{1,2})\. ", line)
        if numbered:
            steps.append([int(numbered.group(1)), line])
        elif steps and (not line.strip() or line.startswith(" ")):
            steps[-1][1] += "\n" + line
        elif steps:
            break
    return [(number, _flat(text)) for number, text in steps]


#: The grants the live check made to its service principal (USE CATALOG, USE
#: SCHEMA, and SELECT on each source table), with its catalog, schema and table
#: names replaced by the page's placeholders.
EXPECTED_DATABRICKS_GRANTS = [
    "GRANT USE CATALOG ON CATALOG `<catalog>` TO `<application-id>`;",
    "GRANT USE SCHEMA ON SCHEMA `<catalog>`.`<schema>` TO `<application-id>`;",
    "GRANT SELECT ON TABLE `<catalog>`.`<schema>`.`<assignment-table>`"
    " TO `<application-id>`;",
    "GRANT SELECT ON TABLE `<catalog>`.`<schema>`.`<metric-table>`"
    " TO `<application-id>`;",
]


def test_the_databricks_grants_are_exactly_the_proven_ones():
    """Nothing wider: no ALL PRIVILEGES, no SELECT on a schema or a catalog."""
    (grants,) = _fences(_section(DATABRICKS_SETUP), "sql")
    assert [line for line in grants if line] == EXPECTED_DATABRICKS_GRANTS


#: A Databricks scope as the page could print one: ``sql`` or ``all-apis``,
#: alone or with access modifiers.  A path segment (``/sql/``) is not one.
_DATABRICKS_SCOPE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])(?:sql|all-apis)(?::[a-z-]+)*(?![A-Za-z0-9_:/-])"
)


def test_the_one_scope_the_page_prints_is_the_one_the_connector_asks_for():
    """The page tells the admin which one scope to give the secret, and it is
    the one the connector asks for; it prints no other scope anywhere."""
    found = [
        match.group(0)
        for line in PAGE.read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith(("```", "~~~"))
        for match in _DATABRICKS_SCOPE.finditer(line)
    ]
    assert found, "the page prints no Databricks scope"
    assert set(found) == {databricks.SCOPE}


def test_the_databricks_setup_states_the_20_second_limit_and_the_warehouse():
    """Each statement must finish within the connector's wait, so the warehouse
    must be serverless or already running; a longer limit is refused, never
    shortened, and the ``time_limit`` row never says to raise it there."""
    wait = databricks.WAIT_SECONDS
    limit = DatabricksConnectionCreate.model_json_schema()["properties"][
        "query_timeout_seconds"
    ]
    assert limit["maximum"] == limit["default"] == wait
    bounds = (
        f"{limit['minimum']} to {limit['maximum']} seconds, default"
        f" {limit['default']}, and a larger value is refused with 422."
    )
    section = _flat(_section(DATABRICKS_SETUP))
    for sentence in (
        f"Each statement must finish within {wait} seconds.",
        "So the connection needs a serverless SQL warehouse, or one that is already"
        " running: time spent starting a stopped warehouse counts against the"
        f" {wait} seconds.",
        f"Its `query_timeout_seconds` is {bounds}",
    ):
        assert sentence in section, sentence
    assert f"On Databricks the time limit is {bounds}" in _text()
    (time_limit,) = [row for row in _troubleshooting_rows() if row[0] == "`time_limit`"]
    clause = f"except on Databricks, where it cannot go past {wait} seconds"
    assert clause in time_limit[3]


#: The statement-timeout step's words: what the server's wait does and does not
#: stop, in a numbered step before the connection test.
STATEMENT_TIMEOUT_STEP = (
    f"Each statement is sent with its limit, at most {databricks.WAIT_SECONDS}"
    " seconds, and Controlvar asks Databricks to cancel it at that limit, which"
    " holds even if Controlvar stops.",
    "A statement Databricks still reports running after that wait is not known to"
    " stop, so set the warehouse's statement timeout with the call below.",
)


def test_the_statement_timeout_step_comes_before_the_connection_test():
    """The step's words are in one numbered step, before "Test the connection",
    and the section prints no vendor default for the warehouse's timeout."""
    section = _section(DATABRICKS_SETUP)
    steps = _steps(section)
    assert [number for number, _ in steps] == list(range(1, len(steps) + 1))
    test_steps = [
        number
        for number, text in steps
        if text.startswith(f"{number}. **Test the connection**")
    ]
    timeout_steps = [
        number
        for number, text in steps
        if all(sentence in text for sentence in STATEMENT_TIMEOUT_STEP)
    ]
    assert len(test_steps) == 1, "one step tests the connection"
    assert len(timeout_steps) == 1, "one step holds the statement-timeout words"
    assert timeout_steps[0] < test_steps[0]
    assert not re.search(
        r"two days|2 days|48 hours|172800|172,800", section, re.IGNORECASE
    )
