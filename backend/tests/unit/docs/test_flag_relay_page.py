"""docs/self-hosting/flag-relay.md says what the flag relay does, word for word.

The relay's path table, its fixed sentences, its settings and the headers it
passes on are read from relay/controlvar_relay/ with ``ast`` (nothing is
imported: the relay is not on the backend's path) and compared with the page,
both ways:

* the page's path table is the relay's table, row for row, in its order;
* every sentence the relay prints or answers is quoted on the page exactly,
  and every sentence the page quotes in code is one of them;
* the settings table names exactly the variables the relay reads, with its
  defaults, and the refusal table gives each setting's own sentences;
* the headers, CORS choices and body limit the page names are the relay's.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[4]
PAGE = REPO_ROOT / "docs" / "self-hosting" / "flag-relay.md"
RELAY = REPO_ROOT / "relay" / "controlvar_relay"

#: The relay's sentences a reader meets, by module and name.
SENTENCES = {
    "app": ["NOT_FORWARDED"],
    "forward": ["TOO_LARGE", "UNREACHABLE", "NO_ANSWER"],
    "settings": [
        "API_URL_REQUIRED",
        "API_URL_INVALID",
        "SERVER_HOST_INVALID",
        "LISTEN_INVALID",
        "TIMEOUT_INVALID",
        "CORS_STAR",
        "CORS_INVALID",
    ],
}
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
    if isinstance(node, (ast.Tuple, ast.Set)):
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
    rows: List[Tuple[str, str, str]] = []
    for cells in table_rows(section("What it forwards")):
        method, path = cells[0].strip("`").split(" ", 1)
        action = paths["FORWARD"] if cells[1] == "Forwards it" else None
        if cells[1].startswith("Answers `404`"):
            action = paths["REFUSE"]
        rows.append((method, path, action))
    assert rows == list(paths["PATHS"])
    assert len(rows) > 10


def test_every_sentence_the_relay_gives_is_on_the_page_and_no_other():
    spans = set(CODE_SPAN.findall(page()))
    sentences = code_sentences()
    assert len(sentences) == 11
    assert [s for s in sentences if s not in spans] == []
    quoted = {span for span in spans if " " in span and span.endswith(".")}
    assert sorted(quoted - set(sentences)) == []


def test_no_sentence_of_the_relays_is_left_out_of_the_list_above():
    for module in ("app", "forward", "settings"):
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
    assert len(read) == 5
    defaults = constants("settings")
    assert rows["RELAY_LISTEN"][1] == f"`{defaults['DEFAULT_LISTEN']}`"
    assert (
        rows["RELAY_TIMEOUT_SECONDS"][1] == f"`{defaults['DEFAULT_TIMEOUT_SECONDS']:g}`"
    )
    assert rows["CONTROLVAR_API_URL"][1] == "none: required"


def test_the_refusal_table_gives_each_setting_its_own_sentences():
    tables = section("Settings").split("\n\n")
    refusals = next(t for t in tables if t.startswith("| Setting | Line |"))
    rows = [
        (cells[0].strip("`"), cells[1].strip("`")) for cells in table_rows(refusals)
    ]
    settings_sentences = [constants("settings")[n] for n in SENTENCES["settings"]]
    assert [line for _, line in rows] == settings_sentences
    assert all(line.split(" ", 1)[0] == name for name, line in rows)


def test_the_headers_cors_and_limit_the_page_names_are_the_relays():
    forward = constants("forward")
    app = constants("app")
    text = " ".join(section("What it forwards").split())
    sentence = next(s for s in text.split(". ") if "of the request's headers only" in s)
    named = {span.lower() for span in CODE_SPAN.findall(sentence)}
    assert named == set(forward["FORWARDED_REQUEST_HEADERS"])

    limit = forward["MAX_BODY_BYTES"]
    assert f"{limit // 2**20} MiB ({limit:,} bytes)" in text

    browsers = set(CODE_SPAN.findall(section("Browsers")))
    assert set(app["CORS_METHODS"]) <= browsers
    assert {"Content-Type", "X-API-Key"} <= browsers & set(app["CORS_REQUEST_HEADERS"])

    assert f"`{app['NOT_LISTED']}`" in section("Logs")
    assert f"`{constants('settings')['DEFAULT_LISTEN']}`" in section("Run it")
