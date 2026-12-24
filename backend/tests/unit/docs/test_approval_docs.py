"""What the documents say about approvals for flag changes (#2013).

Three things a page cannot be held to by a registry entry, because they read
the page:

* ``stability.md``'s two rows for the approval change name exactly the routes
  that answer 403 (the first row) and the ten rollout routes (the second), read
  from the routes' classes (``test_flag_approval_classes.APPROVAL_CLASS``,
  whose keys are ``test_flag_change_routes_guarded.INVENTORY``'s) and the
  stable snapshot, never from the row itself;
* every sentence of the API the guide and the endpoints page quote is the
  API's, byte for byte, with the placeholders the pages use (``<id>``,
  ``<environment>``) filled in; each is listed here and each must be on the
  page, and the page quotes no other sentence;
* every sentence of the dashboard they quote is a string of the dashboard's
  source, and so is every control name the guide puts in bold.

A sentence in a registry is held by a test of the behaviour. These tests read
the pages for what must be on them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

import pytest

from backend.app.api import flag_approval_gate as gate
from backend.tests.smoke.test_flag_approval_classes import (
    APPROVAL_CLASS,
    BULK,
    FLAG_LEVEL_403,
    REFUSED_403,
    ROLLOUT_403,
    ROLLOUT_403_IF_ACTIVE,
    ROLLOUT_ALLOWED,
)
from backend.tests.smoke.test_flag_change_routes_guarded import INVENTORY

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
DOCS = REPO_ROOT / "docs"
STABLE_SNAPSHOT = DOCS / "api" / "openapi-v1.stable.json"
GUIDE = DOCS / "feature-flags" / "environments.md"
ENDPOINTS = DOCS / "api" / "endpoints.md"
STABILITY = DOCS / "api" / "stability.md"
FRONTEND = REPO_ROOT / "frontend" / "src"

# ---------------------------------------------------------------------------
# stability.md's rows
# ---------------------------------------------------------------------------

#: The issue the two rows are listed under.
ISSUE = "#2013"
METHODS = "GET|POST|PUT|DELETE|PATCH"
OPERATION = re.compile(rf"`({METHODS}) (/api/v1/[^`\s]+)`")


def is_stable(operation: Dict[str, object]) -> bool:
    """Whether an operation of the stable snapshot is stable: that document
    also carries the beta operations of the core profile, each marked
    ``x-stability: beta``, so being in it says nothing."""
    return operation.get("x-stability") != "beta"


def stable_operations() -> Set[Tuple[str, str]]:
    snapshot = json.loads(STABLE_SNAPSHOT.read_text(encoding="utf-8"))
    return {
        (method.upper(), path)
        for path, item in snapshot["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and is_stable(operation)
    }


def expected_rows(classes=None, stable=None) -> Tuple[Set[Tuple[str, str]], ...]:
    """The operations each row must name: the stable ones among the routes
    that answer 403 (or report it, for bulk toggle), and the stable ones among
    the ten rollout routes."""
    classes = APPROVAL_CLASS if classes is None else classes
    stable = stable_operations() if stable is None else stable
    flag_routes = {REFUSED_403, FLAG_LEVEL_403, BULK}
    rollout_routes = {ROLLOUT_403, ROLLOUT_403_IF_ACTIVE, ROLLOUT_ALLOWED}
    return (
        {key for key, kind in classes.items() if kind in flag_routes} & stable,
        {key for key, kind in classes.items() if kind in rollout_routes} & stable,
    )


def approval_rows(text: str) -> List[str]:
    """The cells of each row of "Changed by" ``#2013``: the first column."""
    rows = []
    for line in text.splitlines():
        cells = line.split(" | ")
        if len(cells) >= 3 and cells[1].strip() == ISSUE:
            rows.append(cells[0])
    return rows


def named(column: str) -> Set[Tuple[str, str]]:
    return {(method, path) for method, path in OPERATION.findall(column)}


def row_problems(row: str, expected: Iterable[Tuple[str, str]]) -> List[str]:
    expected = set(expected)
    found = named(row)
    return [
        f"row lacks {method} {path}" for method, path in sorted(expected - found)
    ] + [
        f"row names {method} {path}, which is not one of its routes"
        for method, path in sorted(found - expected)
    ]


def test_the_inventory_and_the_classes_name_the_same_routes():
    assert set(APPROVAL_CLASS) == set(INVENTORY)


def test_the_two_rows_name_exactly_the_routes_they_are_about():
    flag_row, rollout_row = expected_rows()
    assert len(flag_row) == 9, sorted(flag_row)
    assert len(rollout_row) == 10, sorted(rollout_row)
    rows = approval_rows(STABILITY.read_text(encoding="utf-8"))
    assert len(rows) == 2, f"{len(rows)} rows under {ISSUE}, not two"
    problems = row_problems(rows[0], flag_row) + row_problems(rows[1], rollout_row)
    assert not problems, "\n".join(problems)


def test_a_beta_route_of_the_stable_document_is_never_in_a_row():
    """The environment ``PUT`` is in the stable snapshot, marked beta: a class
    that lands it in a row's set changes nothing while the filter reads the
    operation's own stability."""
    beta = ("PUT", "/api/v1/environments/{environment}")
    assert beta in set(APPROVAL_CLASS)
    scratch = {**APPROVAL_CLASS, beta: FLAG_LEVEL_403}
    flag_row, _ = expected_rows(scratch)
    assert beta not in flag_row
    assert beta not in stable_operations()


# ---------------------------------------------------------------------------
# What the pages quote
# ---------------------------------------------------------------------------


def region(path: Path, start: str, end: str) -> str:
    """The text from the line *start* up to the line *end*, white space
    collapsed so a wrapped quote reads as one line."""
    text = path.read_text(encoding="utf-8")
    first = text.index(f"\n{start}\n") + 1
    last = text.index(f"\n{end}\n", first) + 1
    return re.sub(r"\s+", " ", text[first:last])


SECTIONS = {
    "the guide's Approvals (beta) and Upgrading to 0.51.0": (
        GUIDE,
        "## Approvals (beta)",
        "## Upgrading to 0.49.0",
    ),
    "the endpoints page's Flag environments and Approval requests": (
        ENDPOINTS,
        "### Flag environments (beta)",
        "### Flag prerequisites (beta)",
    ),
}

#: The code spans of a page that are quotes: a sentence, ending in a full stop.
SPAN = re.compile(r"`([^`]+)`")


def quotes(text: str) -> Set[str]:
    return {
        span.strip()
        for span in SPAN.findall(text)
        if span.strip().endswith(".") and len(span.split()) >= 3
    }


def server_sentences() -> Dict[str, str]:
    """Every sentence of the API the pages may quote, as they write it."""
    sentences = [
        gate.production_refusal_text("<id>"),
        gate.flag_level_refusal_text(["<environments>"]),
        gate.create_refusal_text(),
        gate.ROLLOUT_REFUSED,
        gate.pending_refusal_text("<environment>", "<id>"),
        gate.approver_refusal_text("<environment>", "ADMIN"),
        gate.OWN_REQUEST_REFUSED,
        gate.CANCEL_REFUSED,
        gate.stale_refusal_text("<environment>"),
        gate.decided_refusal_text("<status>"),
    ]
    return dict.fromkeys(sentences, "the API")


#: A part of a sentence a page quotes on its own: where the sentence is the
#: API's, and what it must be a part of.
SERVER_FRAGMENTS = (
    (
        "the DEVELOPER or ADMIN role",
        gate.approver_refusal_text("<environment>", "DEVELOPER"),
    ),
)

#: Every sentence of the dashboard a page may quote, and the control names the
#: guide puts in bold: where each is, and the strings of that file it is made
#: of, with the places a value goes written as the page writes them.
DASHBOARD_FILE = "utils/flagApprovals.ts"
DASHBOARD_SENTENCES = (
    "You are editing Production. Changes need approval before they reach live users.",
    "Sent for approval. Production is unchanged until an approver approves it.",
    "A change to this flag is waiting for approval in Production.",
    "Approving applies this change to Production now.",
)
CONTROL_NAMES: Tuple[Tuple[str, str], ...] = (
    ("Approval required", DASHBOARD_FILE),
    ("Production (approval required)", DASHBOARD_FILE),
    ("Request turning on", DASHBOARD_FILE),
    ("Request turning off", DASHBOARD_FILE),
    ("Request change in Production", DASHBOARD_FILE),
    ("Request promotion to Production", DASHBOARD_FILE),
    ("Approval requests (n pending)", DASHBOARD_FILE),
    ("Cancel request", "components/feature-flags/PendingApprovalBanner.tsx"),
    ("Roll back to 0%", DASHBOARD_FILE),
    ("Roll back", "components/admin/safety/SafetyStatusCard.tsx"),
    ("Require approval for flag changes", "pages/admin/environments.tsx"),
    ("Who can approve", "pages/admin/environments.tsx"),
    ("Admins and superusers", "pages/admin/environments.tsx"),
    ("Developers, admins and superusers", "pages/admin/environments.tsx"),
)
QUEUE_COLUMNS = (
    "Flag",
    "Environment",
    "Change",
    "Requested by",
    "Requested (UTC)",
    "Status",
    "Actions",
)
QUEUE_FILE = "components/feature-flags/ApprovalRequestsTable.tsx"
ANOTHER_USER = "Another user"


def source_text(relative: str) -> str:
    """A source file with each place a value goes filled in as the pages write
    it, and a sentence written over several strings joined."""
    text = (FRONTEND / relative).read_text(encoding="utf-8")
    text = re.sub(r"""(['"`])\s*\+\s*\1""", "", text)
    text = re.sub(
        r"\$\{label\((?:environment|target)\)\}|\$\{into\}", "Production", text
    )
    text = text.replace("${APPROVAL_REQUESTS_TITLE}", "Approval requests")
    return text.replace("${pending}", "n")


def test_every_server_sentence_the_pages_quote_is_the_apis_and_no_other():
    expected = set(server_sentences()) | set(DASHBOARD_SENTENCES)
    problems = []
    for name, (path, start, end) in SECTIONS.items():
        text = region(path, start, end)
        found = quotes(text)
        must_quote = (
            set(server_sentences())
            if path == GUIDE
            else {
                gate.approver_refusal_text("<environment>", "ADMIN"),
                gate.OWN_REQUEST_REFUSED,
                gate.CANCEL_REFUSED,
                gate.decided_refusal_text("<status>"),
                gate.stale_refusal_text("<environment>"),
            }
        )
        problems += [
            f"{name} lacks `{sentence}`"
            for sentence in sorted(must_quote)
            if sentence not in found
        ]
        problems += [
            f"{name} quotes `{sentence}`, which is not a sentence of the API or of the dashboard"
            for sentence in sorted(found - expected)
        ]
        for fragment, whole in SERVER_FRAGMENTS:
            if path == GUIDE and f"`{fragment}`" not in text:
                problems.append(f"{name} lacks `{fragment}`")
            assert fragment in whole
    assert not problems, "\n".join(problems)


def test_every_dashboard_sentence_the_guide_quotes_is_a_string_of_the_dashboard():
    text = region(*SECTIONS["the guide's Approvals (beta) and Upgrading to 0.51.0"])
    found = quotes(text)
    source = source_text(DASHBOARD_FILE)
    problems = []
    for sentence in DASHBOARD_SENTENCES:
        if sentence not in found:
            problems.append(f"the guide lacks `{sentence}`")
        if sentence not in source:
            problems.append(f"{DASHBOARD_FILE} has no string `{sentence}`")
    assert not problems, "\n".join(problems)


def test_every_control_name_the_guide_puts_in_bold_is_the_dashboards():
    text = region(*SECTIONS["the guide's Approvals (beta) and Upgrading to 0.51.0"])
    problems = []
    for name, relative in CONTROL_NAMES:
        shown = f"**{name}**" in text or f"`{name}`" in text
        if not shown:
            problems.append(f"the guide does not name the control {name!r}")
        if name not in source_text(relative):
            problems.append(f"{relative} has no string {name!r}")
    columns = ", ".join(QUEUE_COLUMNS[:-1]) + " and " + QUEUE_COLUMNS[-1]
    if columns not in text:
        problems.append(f"the guide does not list the queue's columns: {columns}")
    table = (FRONTEND / QUEUE_FILE).read_text(encoding="utf-8")
    problems += [
        f"{QUEUE_FILE} has no column {column!r}"
        for column in QUEUE_COLUMNS
        if f">{column}</th>" not in table
    ]
    if f"`{ANOTHER_USER}`" not in text:
        problems.append(f"the guide does not say {ANOTHER_USER!r}")
    if ANOTHER_USER not in source_text(DASHBOARD_FILE):
        problems.append(f"{DASHBOARD_FILE} has no string {ANOTHER_USER!r}")
    assert not problems, "\n".join(problems)
