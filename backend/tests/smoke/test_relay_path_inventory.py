"""Every path an SDK sends is a row of the flag relay's table, and every row is
a route of the API.

The relay (relay/) forwards a fixed table of SDK paths, in
relay/controlvar_relay/paths.py, and answers everything else 404. An SDK path
missing from the table would be answered 404 for every application pointed at
the relay, so this reads:

* the table, with ``ast`` (nothing is imported);
* every ``/api/v1/`` literal in every SDK's source files, by the file rule of
  test_sdk_local_evaluation_scope.py (``is_source``: no tests, examples,
  dependencies or build output). A literal is a full path (``{name}`` segments
  match any one segment) or a prefix that stops before a ``{name}``
  (``/api/v1/feature-flags/evaluate/`` + key), and it must match exactly one
  path of the table. Only ``/api/v1/...``, the SDKs' way of saying they add
  the prefix, is not a path;
* the API's OpenAPI document (``backend.app.main.app.openapi()``, from which
  the snapshots are generated): every row must be an operation there, with
  that method.

sdk/mcp is left out: the MCP server reads the management API with a user's
key and is pointed at the server, never at a relay.

It is a smoke, not a relay test, because the relay leg of sdk-unit-tests.yml
does not run for a change in sdk/js alone.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest

from backend.tests.smoke.test_sdk_local_evaluation_scope import is_source

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[3]
SDK = REPO_ROOT / "sdk"
TABLE = REPO_ROOT / "relay" / "controlvar_relay" / "paths.py"

#: SDK directories not read, with the reason.
LEFT_OUT = {
    "mcp": "reads the management API with a user's key; pointed at the server, never a relay",
}
#: Rows no SDK here sends: the API's batch and event routes, forwarded for
#: clients that call them directly.
NOT_SENT_BY_AN_SDK = {
    "/api/v1/tracking/assign/batch",
    "/api/v1/tracking/events",
    "/api/v1/tracking/errors/batch",
}
#: How many rows the table has, and how many of its paths the SDKs send.
ROWS = 17
SDK_PATHS = 13

LITERAL = re.compile(r"/api/v1/[A-Za-z0-9_.~/-]*")
NOT_A_PATH = "/api/v1/..."

Row = Tuple[str, str, str]


def relay_table(source: str) -> List[Row]:
    """``PATHS`` from the table's source, its names resolved to the module's
    own string constants."""
    tree = ast.parse(source)
    constants: Dict[str, str] = {}
    table = None
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            constants[target.id] = node.value.value
        elif target.id == "PATHS":
            table = node.value
    assert isinstance(table, ast.Tuple), "PATHS is not a tuple literal"

    def value(node: ast.expr) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        assert isinstance(node, ast.Name) and node.id in constants, ast.dump(node)
        return constants[node.id]

    rows = []
    for item in table.elts:
        assert isinstance(item, ast.Tuple) and len(item.elts) == 3, ast.dump(item)
        rows.append(tuple(value(e) for e in item.elts))
    return rows


def sdk_literals(sdk_root: Path) -> Dict[str, List[str]]:
    """Each ``/api/v1/`` literal in the SDKs under *sdk_root*, with where it is."""
    found: Dict[str, List[str]] = {}
    for path in sorted(sdk_root.rglob("*")):
        rel = path.relative_to(sdk_root)
        if rel.parts[0] in LEFT_OUT or not is_source(path, rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            for raw in LITERAL.findall(line):
                if raw == NOT_A_PATH:
                    continue
                literal = raw.rstrip(".")
                found.setdefault(literal, []).append(f"sdk/{rel.as_posix()}:{number}")
    return found


def paths_matching(literal: str, templates: Set[str]) -> Set[str]:
    matched = set()
    for template in templates:
        parts = template.split("/")
        pattern = "/".join(
            "[^/]+" if p.startswith("{") else re.escape(p) for p in parts
        )
        prefix = template.split("{", 1)[0]
        if re.fullmatch(pattern, literal) or (
            "{" in template and literal in (prefix, prefix.rstrip("/"))
        ):
            matched.add(template)
    return matched


def unmatched(literals: Dict[str, List[str]], templates: Set[str]) -> List[str]:
    """Each literal that matches no path of the table, or more than one."""
    problems = []
    for literal, where in sorted(literals.items()):
        matched = paths_matching(literal, templates)
        if len(matched) != 1:
            problems.append(f"{literal} matches {sorted(matched)} ({', '.join(where)})")
    return problems


def table() -> List[Row]:
    return relay_table(TABLE.read_text(encoding="utf-8"))


def test_every_sdk_path_is_a_row_of_the_relays_table():
    templates = {template for _, template, _ in table()}
    literals = sdk_literals(SDK)
    assert unmatched(literals, templates) == []
    sent = set().union(*(paths_matching(literal, templates) for literal in literals))
    assert len(sent) == SDK_PATHS, sorted(sent)
    assert templates - sent == NOT_SENT_BY_AN_SDK

    # The scan read the SDKs (so an empty result is not a pass), and not the
    # one left out, which is there to be left out.
    scanned = {
        path.relative_to(SDK).parts[0]
        for path in SDK.rglob("*")
        if is_source(path, path.relative_to(SDK))
    }
    assert set(LEFT_OUT) <= scanned
    named = {where.split("/")[1] for places in literals.values() for where in places}
    assert {
        "js",
        "python",
        "go",
        "java",
        "ruby",
        "php",
        "dotnet",
        "visual",
        "react",
        "edge",
    } <= named
    assert not named & set(LEFT_OUT)


def api_operations() -> Set[Tuple[str, str]]:
    """``(METHOD, path)`` of every operation in the API's OpenAPI document."""
    from backend.app.main import app

    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }


def test_every_row_is_an_operation_of_the_api():
    operations = api_operations()
    assert ("GET", "/api/v1/sdk/ruleset") in operations, "the route scan found nothing"
    rows = table()
    assert len(rows) == ROWS
    missing = [
        (method, template)
        for method, template, _ in rows
        if (method, template) not in operations
    ]
    assert missing == []


def not_names(source: str) -> Dict[Tuple[str, str], Set[str]]:
    """``NOT_NAMES`` from the table's source: per row, the names its
    ``{name}`` segment may not take (the relay answers them 404)."""
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "NOT_NAMES"
        ):
            return {
                (method, template): set(names)
                for method, template, names in ast.literal_eval(node.value)
            }
    return {}


def api_routes() -> List[Tuple[str, re.Pattern, set]]:
    """``(path, regex, methods)`` of every API route, in the order the router
    tries them: FastAPI's own flattening (``effective_route_contexts``, as
    test_flag_change_routes_guarded.py reads it) and Starlette's own path
    compiler."""
    from fastapi.routing import APIRoute
    from starlette.routing import compile_path

    from backend.app.main import app

    found = []
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is None:
            if not isinstance(route, APIRoute):
                continue
            contexts = (route,)
        for ctx in contexts() if callable(contexts) else contexts:
            methods = getattr(ctx, "methods", None)
            if ctx.path and methods:
                found.append((ctx.path, compile_path(ctx.path)[0], set(methods)))
    return found


def resolve(routes, method: str, path: str):
    """The path of the first route that takes *method* *path*, or None."""
    for template, regex, methods in routes:
        if method in methods and regex.match(path):
            return template
    return None


#: Fills a convertor takes that no fixed segment is: a number and a uuid.
CONVERTOR_FILLS = {"0", "00000000-0000-0000-0000-000000000000"}

#: The API route of each row whose route takes the rest of the path: a user id
#: may hold "/" on the server. The relay's row keeps ``{user_id}``, one plain
#: segment, and refuses an id holding a slash (NOT_FORWARDED). Every other row
#: is its route's own template.
ROUTE_OF_ROW = {
    "/api/v1/feature-flags/user/{user_id}": "/api/v1/feature-flags/user/{user_id:path}",
    "/api/v1/tracking/assignments/{user_id}": "/api/v1/tracking/assignments/{user_id:path}",
}


def overlaps(
    rows: List[Row],
    refused: Dict[Tuple[str, str], Set[str]],
    routes,
    route_of_row: Dict[str, str] | None = None,
) -> List[str]:
    """Each fill of a row's ``{name}`` with a fixed segment of the API's
    routes, a number or a uuid, that the API answers with another route than
    the row's own, except the names the relay refuses on that row. A row's own
    route is the one whose template is the row's, or the one
    *route_of_row* names for it."""
    route_of_row = route_of_row or {}
    segments = {
        part
        for template, _, _ in routes
        for part in template.split("/")
        if part and not part.startswith("{")
    } | CONVERTOR_FILLS
    problems = []
    for method, template, _ in rows:
        route = route_of_row.get(template, template)
        own = resolve(
            routes, method, re.sub(r"\{[^}]+\}", "relay-probe-name", template)
        )
        if own != route:
            problems.append(f"{method} {template} resolves to {own}")
            continue
        if "{" not in template:
            continue
        for segment in sorted(segments - refused.get((method, template), set())):
            filled = re.sub(r"\{[^}]+\}", segment, template)
            reached = resolve(routes, method, filled)
            if reached != route:
                problems.append(f"{method} {filled} reaches {reached}")
    return problems


def test_no_row_reaches_another_route_of_the_api():
    """A row's ``{name}`` filled with a fixed segment of another route (the
    server's router tries routes in order, and the first that matches
    answers) must still reach the row's own route, or the relay must refuse
    that name on that row. Every refused name must still need refusing."""
    routes = api_routes()
    assert len(routes) > 100, "the route scan found almost nothing"
    rows = table()
    refused = not_names(TABLE.read_text(encoding="utf-8"))
    assert overlaps(rows, refused, routes, ROUTE_OF_ROW) == []
    stale = [
        (method, template, name)
        for (method, template), names in refused.items()
        for name in sorted(names)
        if resolve(routes, method, re.sub(r"\{[^}]+\}", name, template))
        == ROUTE_OF_ROW.get(template, template)
    ]
    assert stale == []


def test_a_planted_overlap_is_found():
    """The check above on a planted route list: a route registered before the
    row's own that shares its shape is reported, unless the name is refused."""
    from starlette.routing import compile_path

    planted = [
        ("/api/v1/feature-flags/{flag_id}/toggle", {"POST"}),
        ("/api/v1/feature-flags/evaluate/{flag_key}", {"GET", "POST"}),
    ]
    routes = [(path, compile_path(path)[0], methods) for path, methods in planted]
    rows = [("POST", "/api/v1/feature-flags/evaluate/{flag_key}", "forward")]
    assert overlaps(rows, {}, routes) == [
        "POST /api/v1/feature-flags/evaluate/toggle reaches /api/v1/feature-flags/{flag_id}/toggle"
    ]
    refused = {("POST", "/api/v1/feature-flags/evaluate/{flag_key}"): {"toggle"}}
    assert overlaps(rows, refused, routes) == []


def test_a_planted_overlap_through_a_convertor_is_found():
    """A route whose segment is a number or a uuid takes no fixed segment,
    so the fills above include one of each."""
    from starlette.routing import compile_path

    planted = [
        ("/api/v1/feature-flags/evaluate/{n:int}", {"POST"}),
        ("/api/v1/feature-flags/user/{flag_id:uuid}", {"GET"}),
        ("/api/v1/feature-flags/evaluate/{flag_key}", {"GET", "POST"}),
        ("/api/v1/feature-flags/user/{user_id}", {"GET"}),
    ]
    routes = [(path, compile_path(path)[0], methods) for path, methods in planted]
    rows = [
        ("POST", "/api/v1/feature-flags/evaluate/{flag_key}", "answer"),
        ("GET", "/api/v1/feature-flags/user/{user_id}", "answer"),
    ]
    assert overlaps(rows, {}, routes) == [
        "POST /api/v1/feature-flags/evaluate/0 reaches /api/v1/feature-flags/evaluate/{n:int}",
        "GET /api/v1/feature-flags/user/00000000-0000-0000-0000-000000000000 reaches"
        " /api/v1/feature-flags/user/{flag_id:uuid}",
    ]


def test_a_planted_overlap_before_a_route_that_takes_the_rest_of_the_path_is_found():
    """A row whose route takes the rest of the path is matched to that route
    only through ``ROUTE_OF_ROW``, by its template text, and a route
    registered before it that shares its shape is still reported."""
    from starlette.routing import compile_path

    planted = [
        ("/api/v1/feature-flags/user/history", {"GET"}),
        ("/api/v1/feature-flags/user/{user_id:path}", {"GET"}),
    ]
    routes = [(path, compile_path(path)[0], methods) for path, methods in planted]
    rows = [("GET", "/api/v1/feature-flags/user/{user_id}", "answer")]
    assert overlaps(rows, {}, routes, ROUTE_OF_ROW) == [
        "GET /api/v1/feature-flags/user/history reaches /api/v1/feature-flags/user/history"
    ]
    # Without the mapping the row's own route is not taken for it.
    assert overlaps(rows, {}, routes) == [
        "GET /api/v1/feature-flags/user/{user_id} resolves to"
        " /api/v1/feature-flags/user/{user_id:path}"
    ]


def test_a_planted_sdk_path_not_in_the_table_is_found(tmp_path):
    source = tmp_path / "js" / "src" / "client.ts"
    source.parent.mkdir(parents=True)
    source.write_text(
        'const a = "/api/v1/tracking/track";\nconst b = "/api/v1/tracking/new";\n',
        encoding="utf-8",
    )
    ignored = tmp_path / "js" / "src" / "__tests__" / "client.test.ts"
    ignored.parent.mkdir(parents=True)
    ignored.write_text('const c = "/api/v1/not/read";\n', encoding="utf-8")

    templates = {template for _, template, _ in table()}
    assert unmatched(sdk_literals(tmp_path), templates) == [
        "/api/v1/tracking/new matches [] (sdk/js/src/client.ts:2)"
    ]


@pytest.mark.parametrize(
    "literal, expected",
    [
        (
            "/api/v1/feature-flags/evaluate/",
            {"/api/v1/feature-flags/evaluate/{flag_key}"},
        ),
        (
            "/api/v1/feature-flags/evaluate",
            {"/api/v1/feature-flags/evaluate/{flag_key}"},
        ),
        (
            "/api/v1/feature-flags/evaluate/my-flag",
            {"/api/v1/feature-flags/evaluate/{flag_key}"},
        ),
        ("/api/v1/tracking/assignments/", {"/api/v1/tracking/assignments/{user_id}"}),
        ("/api/v1/tracking/assign", {"/api/v1/tracking/assign"}),
        ("/api/v1/tracking/", set()),
        ("/api/v1/", set()),
        ("/api/v1/feature-flags/", set()),
    ],
)
def test_how_a_literal_matches(literal, expected):
    templates = {template for _, template, _ in table()}
    assert paths_matching(literal, templates) == expected
