"""The dashboard image serves the visual editor's page script and its picker.

A site's pages load the browser script for visual experiments from the
dashboard's address, `/controlvar-visual.js`, and the script loads the
editor's picker from beside itself, `/controlvar-visual-editor.js`
(`EDITOR_SCRIPT_NAME` in sdk/visual/src/config.ts). frontend/Dockerfile
builds both from sdk/visual in a stage of its own, stops unless both exist,
and copies exactly those two files into the root nginx serves.
frontend/nginx.conf gives each an exact location that serves the file and
sets two headers: `Cache-Control: no-cache`, so a browser checks for a new
copy before it reuses a stored one, and the server-level nosniff line as it
is, because a location with any `add_header` of its own inherits none of the
server-level ones.

These are regex reads of the two files, as test_dashboard_csp.py's are.
Docker Smoke reads what the built image serves (tests/web/panel_headers.sh).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
NGINX = REPO_ROOT / "frontend" / "nginx.conf"
DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
PUBLIC = REPO_ROOT / "frontend" / "public"
VISUAL = REPO_ROOT / "sdk" / "visual"

#: The classic script, then the picker: each served at the root under this name.
SCRIPTS = ("controlvar-visual.js", "controlvar-visual-editor.js")
NO_CACHE = 'add_header Cache-Control "no-cache" always;'
STAGE = "visual-script"
#: The stage that builds the two files, instruction by instruction.
STAGE_INSTRUCTIONS = [
    "WORKDIR /app/sdk/visual",
    "COPY sdk/visual/package.json sdk/visual/package-lock.json ./",
    "RUN npm ci --no-audit --no-fund",
    "COPY sdk/visual/ ./",
    "RUN npm run build && test -f dist/controlvar-visual.js "
    "&& test -f dist/controlvar-visual-editor.js",
]
#: The runtime stage's only copies from that stage.
RUNTIME_COPIES = [
    f"COPY --from={STAGE} --chown=nginx:nginx /app/sdk/visual/dist/{name} "
    f"/usr/share/nginx/html/{name}"
    for name in SCRIPTS
]
_CSP_DIRECTIVE = re.compile(r"^\s*add_header\s+Content-Security-Policy\b", re.M)


def _conf() -> str:
    return NGINX.read_text(encoding="utf-8")


def _server_level() -> str:
    """The server block up to its first `location`: the server-level directives."""
    text = _conf()
    start = re.search(r"^server\s*\{\s*$", text, re.M)
    assert start, f"{NGINX} has no `server {{` block"
    first_location = re.search(r"^\s*location\b", text[start.end() :], re.M)
    assert first_location, f"{NGINX} has no location"
    return text[start.end() : start.end() + first_location.start()]


def _server_level_line(header: str) -> str:
    lines = [
        line.strip()
        for line in _server_level().splitlines()
        if re.match(r"^\s*add_header\s+" + re.escape(header) + r"\s", line)
    ]
    assert len(lines) == 1, f"{header} is set {len(lines)} times at server level"
    return lines[0]


def _block(path: str) -> list[str]:
    """The directives of `location = <path>`, stripped, comment lines left out."""
    blocks = re.findall(
        r"^\s*location\s*=\s*" + re.escape(path) + r"\s*\{\s*$(.*?)^\s*\}\s*$",
        _conf(),
        re.M | re.S,
    )
    assert len(blocks) == 1, f"{NGINX} has {len(blocks)} `location = {path}` blocks"
    return [
        line.strip()
        for line in blocks[0].splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _add_headers(lines: list[str]) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for line in lines:
        match = re.match(r"^add_header\s+(\S+)", line)
        if match:
            headers.setdefault(match.group(1), []).append(line)
    return headers


def _stages() -> list[tuple[str, str, list[str]]]:
    """`(name, base, instructions)` per stage; continuations joined, comments left out."""
    stages: list[tuple[str, str, list[str]]] = []
    pending = ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        instruction = " ".join((pending + line).split())
        pending = ""
        match = re.fullmatch(r"FROM\s+(\S+)\s+AS\s+(\S+)", instruction, re.I)
        if match:
            stages.append((match.group(2), match.group(1), []))
        elif stages:
            stages[-1][2].append(instruction)
    return stages


def _stage(name: str) -> tuple[str, list[str]]:
    found = [(base, body) for stage, base, body in _stages() if stage == name]
    assert len(found) == 1, f"frontend/Dockerfile has {len(found)} `{name}` stages"
    return found[0]


# ---- frontend/nginx.conf ----------------------------------------------------


@pytest.mark.regression
@pytest.mark.parametrize("name", SCRIPTS)
def test_each_script_location_sets_no_cache_and_the_server_level_nosniff(name):
    headers = _add_headers(_block(f"/{name}"))
    assert "X-Content-Type-Options" in headers, (
        f"`location = /{name}` lacks X-Content-Type-Options"
    )
    assert headers["X-Content-Type-Options"] == [
        _server_level_line("X-Content-Type-Options")
    ], f"X-Content-Type-Options != server level: {headers['X-Content-Type-Options']}"
    assert headers.get("Cache-Control") == [NO_CACHE], (
        f"`location = /{name}` Cache-Control: {headers.get('Cache-Control')}"
    )
    assert "Content-Security-Policy" not in headers, (
        f"`location = /{name}` sets a Content-Security-Policy"
    )
    assert sorted(headers) == ["Cache-Control", "X-Content-Type-Options"], (
        f"`location = /{name}` sets {sorted(headers)}"
    )


@pytest.mark.parametrize("name", SCRIPTS)
def test_each_script_location_serves_its_own_file_and_nothing_else(name):
    assert _block(f"/{name}") == [
        f"try_files /{name} =404;",
        _server_level_line("X-Content-Type-Options"),
        NO_CACHE,
    ]


def test_the_file_still_sets_exactly_two_policies():
    count = len(_CSP_DIRECTIVE.findall(_conf()))
    assert count == 2, f"CSP directives {count} != 2"


# ---- frontend/Dockerfile ----------------------------------------------------


@pytest.mark.regression
def test_a_stage_of_its_own_builds_both_files_and_stops_unless_both_exist():
    base, body = _stage(STAGE)
    assert base == "node:${NODE_VERSION}-alpine", base
    builds = [i for i, line in enumerate(body) if line.startswith("RUN npm run build")]
    assert len(builds) == 1, (
        f"the `{STAGE}` stage runs `npm run build` {len(builds)} times"
    )
    build = body[builds[0]]
    for name in SCRIPTS:
        check = f"test -f dist/{name}"
        assert check in build, f"the `{STAGE}` stage lacks `{check}` after the build"
        assert build.index("npm run build") < build.index(check), build
    assert body == STAGE_INSTRUCTIONS, body


@pytest.mark.regression
def test_the_runtime_stage_copies_exactly_the_two_files_and_is_last():
    stages = _stages()
    assert stages[-1][0] == "runtime", [stage for stage, _, _ in stages]
    _, body = _stage("runtime")
    copies = [line for line in body if line.startswith(f"COPY --from={STAGE} ")]
    assert copies == RUNTIME_COPIES, copies
    elsewhere = [
        line
        for stage, _, lines in stages
        if stage != "runtime"
        for line in lines
        if f"--from={STAGE}" in line
    ]
    assert elsewhere == [], elsewhere
    export = body.index(
        "COPY --from=builder --chown=nginx:nginx /app/frontend/out /usr/share/nginx/html"
    )
    assert all(body.index(copy) > export for copy in RUNTIME_COPIES), (
        "the two files are copied before the export, which could then replace them"
    )


# ---- What the two names must agree with -------------------------------------


def test_the_served_names_are_the_ones_the_build_writes_and_the_script_loads():
    build = (VISUAL / "scripts" / "build.mjs").read_text(encoding="utf-8")
    for name in SCRIPTS:
        assert f'join(dist, "{name}")' in build, f"sdk/visual's build writes no {name}"
    config = (VISUAL / "src" / "config.ts").read_text(encoding="utf-8")
    assert f'export const EDITOR_SCRIPT_NAME = "{SCRIPTS[1]}";' in config


def test_nothing_under_frontend_public_has_either_name():
    """The export would hold a file of its own at the same path."""
    found = sorted(
        str(path.relative_to(REPO_ROOT))
        for path in PUBLIC.rglob("*")
        if path.name in SCRIPTS
    )
    assert found == [], found
