"""docs/self-hosting/flag-relay.md says what the flag relay does, word for word.

The relay's path table, its fixed sentences, its settings, its health fields
and the headers and limits it uses are read from relay/controlvar_relay/ with
``ast`` (nothing is imported: the relay is not on the backend's path) and
compared with the page, both ways:

* the page's path table is the relay's table, row for row, in its order;
* every sentence the relay prints or answers is quoted on the page exactly,
  and every sentence the page quotes in code is one of them;
* the settings table names exactly the variables the relay reads, with its
  defaults, and the refusal table gives each setting's own sentences;
* the health table names exactly the fields ``/health`` answers;
* the headers, CORS choices, limits and log words the page names are the
  relay's.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[4]
PAGE = REPO_ROOT / "docs" / "self-hosting" / "flag-relay.md"
RELAY = REPO_ROOT / "relay" / "controlvar_relay"

#: The settings' refusals, in the order the page's refusal table gives them.
REFUSALS = [
    "API_URL_REQUIRED",
    "API_URL_INVALID",
    "SERVER_KEY_REQUIRED",
    "SERVER_KEY_INVALID",
    "SERVER_HOST_INVALID",
    "LISTEN_INVALID",
    "TIMEOUT_INVALID",
    "REFRESH_INVALID",
    "MAX_STALE_INVALID",
    "DATA_DIR_INVALID",
    "CORS_STAR",
    "CORS_INVALID",
]
#: The relay's sentences a reader meets, by module and name.
SENTENCES = {
    "app": ["NOT_FORWARDED"],
    "forward": [
        "TOO_LARGE",
        "UNREACHABLE",
        "NO_ANSWER",
        "ANSWER_TOO_LARGE",
        "ANSWER_CODING",
    ],
    "settings": REFUSALS + ["POLL_HOST_REFUSED"],
    "polls": [
        "KEY_REFUSED_401",
        "KEY_REFUSED_403",
        "SERVER_TOO_OLD",
        "RULESET_FORMAT",
        "POLL_RATE_LIMITED",
        "POLL_UNREACHABLE",
        "POLL_NO_ANSWER",
        "POLL_ERROR_STATUS",
        "POLL_INVALID",
        "POLL_TOO_LARGE",
        "POLL_FAILED",
    ],
    "store": ["NOTHING_KEPT", "FILE_IGNORED", "FILE_NOT_WRITTEN"],
}
#: Every module of the relay's, each read for sentences left out of the list.
MODULES = sorted(path.stem for path in RELAY.glob("*.py"))
CODE_SPAN = re.compile(r"`([^`\n]+)`")


def _evaluate(node: ast.expr, known: Dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return known[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _evaluate(node.left, known) + _evaluate(node.right, known)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return _evaluate(node.left, known) * _evaluate(node.right, known)
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(_evaluate(part.value, known))
            if isinstance(part, ast.FormattedValue)
            else part.value
            for part in node.values
        )
    if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
        return tuple(_evaluate(element, known) for element in node.elts)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "frozenset"
        and len(node.args) == 1
    ):
        return frozenset(_evaluate(node.args[0], known))
    raise ValueError(ast.dump(node))


def constants(module: str) -> Dict[str, Any]:
    """The module's top-level names whose values are literals, or built from
    literals and earlier such names."""
    known: Dict[str, Any] = {}
    tree = ast.parse((RELAY / f"{module}.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name):
            try:
                known[target.id] = _evaluate(value, known)
            except (KeyError, ValueError):
                pass
    return known


def read_settings() -> List[str]:
    """The variables settings.py reads: each ``_value(environ, NAME)``."""
    known = constants("settings")
    names = []
    tree = ast.parse((RELAY / "settings.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_value"
        ):
            names.append(_evaluate(node.args[1], known))
    return names


def health_fields() -> Tuple[List[str], List[str]]:
    """The keys of the dict ``health.body`` returns, and of its ``reports``
    (``Reporter.totals``: ``accepted``, the codes, ``failed``)."""
    tree = ast.parse((RELAY / "health.py").read_text(encoding="utf-8"))
    body = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "body"
    )
    returned = next(n for n in ast.walk(body) if isinstance(n, ast.Return))
    assert isinstance(returned.value, ast.Dict)
    fields = [key.value for key in returned.value.keys]
    reports = ["accepted", *constants("reports")["CODES"], "failed"]
    return fields, reports


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


def section(title: str) -> str:
    return page().split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def table_rows(text: str) -> List[List[str]]:
    """The body rows of the first table in *text*, as lists of cells."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split(" | ")])
    return rows


def code_sentences() -> List[str]:
    found = []
    for module, names in SENTENCES.items():
        values = constants(module)
        found += [values[name] for name in names]
    return found


def test_the_path_table_is_the_relays_table():
    paths = constants("paths")
    actions = {
        "Forwards it": paths["FORWARD"],
        "Answers it from the ruleset, or forwards it": paths["ANSWER"],
    }
    rows: List[Tuple[str, str, str]] = []
    for cells in table_rows(section("What it answers and forwards")):
        method, path = cells[0].strip("`").split(" ", 1)
        action = actions.get(cells[1])
        if cells[1].startswith("Answers `404`"):
            action = paths["REFUSE"]
        rows.append((method, path, action))
    assert rows == list(paths["PATHS"])
    assert len(rows) > 10
    assert {action for _, _, action in rows} == {
        paths["FORWARD"],
        paths["ANSWER"],
        paths["REFUSE"],
    }


def test_every_sentence_the_relay_gives_is_on_the_page_and_no_other():
    spans = set(CODE_SPAN.findall(page()))
    sentences = code_sentences()
    assert len(sentences) == 33
    assert [s for s in sentences if s not in spans] == []
    quoted = {span for span in spans if " " in span and span.endswith(".")}
    assert sorted(quoted - set(sentences)) == []


def test_no_sentence_of_the_relays_is_left_out_of_the_list_above():
    assert {"app", "forward", "settings", "polls", "store", "answers"} <= set(MODULES)
    for module in MODULES:
        listed = set(SENTENCES.get(module, []))
        unlisted = [
            name
            for name, value in constants(module).items()
            if isinstance(value, str)
            and " " in value
            and value.endswith(".")
            and name not in listed
        ]
        assert unlisted == [], (module, unlisted)


def test_the_settings_table_names_what_the_relay_reads_with_its_defaults():
    rows = {cells[0].strip("`"): cells for cells in table_rows(section("Settings"))}
    read = read_settings()
    assert sorted(rows) == sorted(read)
    assert len(read) == 9
    defaults = constants("settings")
    assert rows["RELAY_LISTEN"][1] == f"`{defaults['DEFAULT_LISTEN']}`"
    assert (
        rows["RELAY_TIMEOUT_SECONDS"][1] == f"`{defaults['DEFAULT_TIMEOUT_SECONDS']:g}`"
    )
    assert (
        rows["RELAY_REFRESH_INTERVAL_SECONDS"][1]
        == f"`{defaults['DEFAULT_REFRESH_INTERVAL_SECONDS']}`"
    )
    assert rows["CONTROLVAR_API_URL"][1] == "none: required"
    assert rows["CONTROLVAR_SERVER_KEY"][1] == "none: required"
    assert rows["RELAY_MAX_STALE_SECONDS"][1] == "none: no limit"
    assert rows["RELAY_DATA_DIR"][1] == "none: nothing kept"


def test_the_refusal_table_gives_each_setting_its_own_sentences():
    tables = section("Settings").split("\n\n")
    refusals = next(t for t in tables if t.startswith("| Setting | Line |"))
    rows = [
        (cells[0].strip("`"), cells[1].strip("`")) for cells in table_rows(refusals)
    ]
    settings_sentences = [constants("settings")[n] for n in REFUSALS]
    assert [line for _, line in rows] == settings_sentences
    assert all(line.split(" ", 1)[0] == name for name, line in rows)


def test_the_health_table_names_the_fields_health_answers():
    fields, reports = health_fields()
    tables = section("Health").split("\n\n")
    named = next(t for t in tables if t.startswith("| Field |"))
    assert [cells[0].strip("`") for cells in table_rows(named)] == fields
    reports_row = next(cells for cells in table_rows(named) if cells[0] == "`reports`")
    assert CODE_SPAN.findall(reports_row[1]) == reports
    paths = [cells[0].strip("`") for cells in table_rows(section("Health"))]
    assert paths == [f"GET {p.decode()}" for p in constants("health")["PATHS"]]
    statuses = set(CODE_SPAN.findall(section("Health")))
    health = constants("health")
    assert {health["OK"], health["STALE"], health["NO_RULESET"]} <= statuses


def test_the_headers_cors_limits_and_log_words_the_page_names_are_the_relays():
    forward = constants("forward")
    app = constants("app")
    text = " ".join(section("What it answers and forwards").split())
    sentence = next(s for s in text.split(". ") if "of the request's headers only" in s)
    named = {span.lower() for span in CODE_SPAN.findall(sentence)}
    assert named == set(forward["FORWARDED_REQUEST_HEADERS"])

    limit = forward["MAX_BODY_BYTES"]
    assert f"{limit // 2**20} MiB ({limit:,} bytes)" in text
    answer_limit = forward["MAX_ANSWER_BYTES"]
    assert f"{answer_limit // 2**20} MiB ({answer_limit:,} bytes)" in text

    concurrency = constants("__main__")["LIMIT_CONCURRENCY"]
    assert f"at most {concurrency} connections at once" in " ".join(
        section("Run it").split()
    )

    browsers = set(CODE_SPAN.findall(section("Browsers")))
    assert set(app["CORS_METHODS"]) <= browsers
    assert {"Content-Type", "X-API-Key"} <= browsers & set(app["CORS_REQUEST_HEADERS"])

    logs = set(CODE_SPAN.findall(section("Logs")))
    assert {app["NOT_LISTED"], app["LOCAL"], app["FORWARDED"]} <= logs
    assert f"`{constants('settings')['DEFAULT_LISTEN']}`" in section("Run it")


def test_the_page_names_the_relays_image_as_compose_does():
    """One name: the page spells the image as deploy/compose/compose.yml's
    relay line does, and names no other image."""
    compose = (REPO_ROOT / "deploy" / "compose" / "compose.yml").read_text(
        encoding="utf-8"
    )
    (image,) = re.findall(
        r"^\s*image: (ghcr\.io/\S+-relay):\S+ # x-release-please-version$",
        compose,
        re.M,
    )
    page = PAGE.read_text(encoding="utf-8")
    assert f"`{image}`" in page
    assert set(re.findall(r"ghcr\.io/[\w./-]*\w", page)) == {image}


def test_the_ruleset_format_the_page_names_is_the_relays():
    """The query the relay's ruleset poll sends, and the line a change of
    format logs, as the relay writes them."""
    polls = constants("polls")
    spans = set(CODE_SPAN.findall(section("Flag checks it answers itself")))
    assert f"GET {polls['RULESET_PATH']}?{polls['RULESET_QUERY']}" in spans
    assert polls["SCHEMA_CHANGED"] % (2, 1) in spans
