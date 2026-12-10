"""The dashboard's nginx sets its own Content-Security-Policy.

This pins it (#125): the header is set at server level with `always`, so
every location that sets no `add_header` of its own inherits it; it starts
from `default-src 'self'`, forbids framing, and takes `connect-src` from
`CSP_CONNECT_SRC`, which frontend/docker-entrypoint.sh substitutes at
start-up.

The two API reference pages are the exception (#817): `location =
/api/v1/docs` and `location = /api/v1/redoc` proxy to the API and carry the
API's own policy only, because a second, stricter policy would block the
assets Swagger UI and ReDoc load. nginx inherits server-level `add_header`
lines only into a location that has none of its own, so each of those blocks
must set at least one `add_header` and no Content-Security-Policy.

The visual editor's panel (#1545) is the other one: `location =
/visual-editor/panel` serves the exported panel page with a policy of its
own, the only other Content-Security-Policy in the file, and re-adds the
server-level nosniff, Referrer-Policy and Permissions-Policy lines as they
are. Its script-src holds one placeholder, which the image build replaces
with the hash of the page's one inline script (frontend/scripts/panel-csp.mjs,
run in frontend/Dockerfile's builder stage); nothing here holds a hash value.
Both policies are pinned whole, by where they are set. Docker Smoke reads
the headers the built image serves for the panel (tests/web/panel_headers.sh).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
NGINX = REPO_ROOT / "frontend" / "nginx.conf"
DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
PR_QA_GATE = REPO_ROOT / ".github" / "workflows" / "pr-qa-gate.yml"
#: Reads the served panel's headers in the built image (Docker Smoke).
PANEL_HEADERS = "tests/web/panel_headers.sh"

_CSP = re.compile(r'^\s*add_header Content-Security-Policy "([^"]*)" always;\s*$', re.M)
#: Every directive that sets the header, whatever its form; comment lines are not directives.
_CSP_DIRECTIVE = re.compile(r"^\s*add_header\s+Content-Security-Policy\b", re.M)

#: The server-level policy, which every page but the panel carries.
SERVER_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src ${CSP_CONNECT_SRC}; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)

PANEL_PATH = "/visual-editor/panel"
#: Replaced by the image build with the panel page's one `'sha256-…'` source.
PANEL_PLACEHOLDER = "@PANEL_SCRIPT_HASH@"
#: The panel's policy as nginx.conf holds it.
PANEL_CSP = (
    "default-src 'none'; script-src 'self' @PANEL_SCRIPT_HASH@; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src ${CSP_CONNECT_SRC}; "
    "frame-ancestors https: http://localhost:* http://127.0.0.1:*; base-uri 'none'; "
    "form-action 'none'; object-src 'none'"
)
#: The server-level headers the panel location sets again, line for line.
PANEL_READDED_HEADERS = (
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Permissions-Policy",
)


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


def _policy() -> dict[str, str]:
    (value,) = _CSP.findall(_server_level())
    directives = {}
    for part in value.split(";"):
        name, _, rest = part.strip().partition(" ")
        if name:
            directives[name] = rest
    return directives


def test_nginx_sets_one_server_level_csp():
    found = _CSP.findall(_server_level())
    assert len(found) == 1, (
        f"{NGINX} sets Content-Security-Policy with `always` {len(found)} times at server level"
    )
    assert found[0] == SERVER_CSP, "server-level CSP != pinned"


def test_the_directives_the_threat_model_names():
    policy = _policy()
    assert policy["default-src"] == "'self'"
    assert policy["frame-ancestors"] == "'none'"
    assert policy["connect-src"] == "${CSP_CONNECT_SRC}"


def test_the_entrypoint_substitutes_connect_src():
    entrypoint = (REPO_ROOT / "frontend" / "docker-entrypoint.sh").read_text(
        encoding="utf-8"
    )
    assert "CSP_CONNECT_SRC" in entrypoint


DOCS_LOCATIONS = ("/api/v1/docs", "/api/v1/redoc")

# The headers each docs block sets so that it keeps them: a location with any
# add_header of its own inherits none from the server level.
DOCS_BLOCK_HEADERS = (
    "X-Frame-Options",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Permissions-Policy",
)


def _location_block(path: str) -> str:
    text = _conf()
    # The body runs to the first line that is only "}" (`${API_UPSTREAM}`
    # inside it has braces of its own).
    blocks = re.findall(
        r"^\s*location\s*=\s*" + re.escape(path) + r"\s*\{\s*$(.*?)^\s*\}\s*$",
        text,
        re.M | re.S,
    )
    assert len(blocks) == 1, f"{NGINX} has {len(blocks)} `location = {path}` blocks"
    return blocks[0]


def _add_headers(block: str) -> list[str]:
    return re.findall(r"^\s*add_header\s+(\S+)", block, re.M)


def _add_header_lines(block: str) -> dict[str, list[str]]:
    """Each header's whole `add_header` lines in `block`, stripped, by header name."""
    lines: dict[str, list[str]] = {}
    for line in block.splitlines():
        match = re.match(r"^\s*add_header\s+(\S+)", line)
        if match:
            lines.setdefault(match.group(1), []).append(line.strip())
    return lines


@pytest.mark.regression
@pytest.mark.parametrize("path", DOCS_LOCATIONS)
def test_docs_block_proxies_to_the_api(path):
    block = _location_block(path)
    assert re.search(r"^\s*proxy_pass \$\{API_UPSTREAM\};", block, re.M), block


@pytest.mark.regression
@pytest.mark.parametrize("path", DOCS_LOCATIONS)
def test_docs_block_sets_no_csp_and_so_inherits_none(path):
    headers = _add_headers(_location_block(path))
    assert "Content-Security-Policy" not in headers, (
        f"`location = {path}` sets a Content-Security-Policy; the page then carries "
        "two policies and the stricter one blanks it"
    )
    assert headers, (
        f"`location = {path}` has no add_header, so it inherits the server-level "
        "dashboard Content-Security-Policy and the page is blank"
    )


@pytest.mark.regression
@pytest.mark.parametrize("path", DOCS_LOCATIONS)
def test_docs_block_keeps_the_other_dashboard_headers(path):
    headers = _add_headers(_location_block(path))
    for name in DOCS_BLOCK_HEADERS:
        assert name in headers, f"`location = {path}` no longer sets {name}"


# ---- The visual editor's panel (#1545) -------------------------------------


def test_nginx_sets_exactly_two_csp_directives():
    count = len(_CSP_DIRECTIVE.findall(_conf()))
    assert count == 2, f"CSP directives {count} != 2"


def test_the_two_policies_are_set_at_server_level_and_in_the_panel_location():
    # Every other location sets none: it keeps the server-level policy, or,
    # when it sets other headers of its own (for example the API reference
    # pages), it carries no policy.
    in_server_level = len(_CSP_DIRECTIVE.findall(_server_level()))
    in_panel = len(_CSP_DIRECTIVE.findall(_location_block(PANEL_PATH)))
    assert (in_server_level, in_panel) == (1, 1), (
        f"CSP directives: {in_server_level} at server level, {in_panel} in "
        f"`location = {PANEL_PATH}`; want 1 and 1"
    )


def test_the_panel_location_sends_its_own_policy():
    found = _CSP.findall(_location_block(PANEL_PATH))
    assert found == [PANEL_CSP], f"panel CSP != template: {found}"


def test_the_panel_script_src_is_self_and_one_placeholder():
    (value,) = _CSP.findall(_location_block(PANEL_PATH))
    directives = dict(part.strip().partition(" ")[::2] for part in value.split(";"))
    script_src = directives["script-src"]
    assert script_src == f"'self' {PANEL_PLACEHOLDER}", script_src
    assert "'unsafe-inline'" not in script_src
    assert "sha256-" not in _conf(), "nginx.conf holds a hash value"
    count = _conf().count(PANEL_PLACEHOLDER)
    assert count == 1, f"nginx.conf holds {PANEL_PLACEHOLDER} {count} times"


def test_the_panel_location_serves_the_exported_page():
    block = _location_block(PANEL_PATH)
    assert re.findall(r"^\s*try_files\s+(.*);\s*$", block, re.M) == [
        "/visual-editor/panel.html =404"
    ], block


@pytest.mark.regression
def test_the_panel_location_keeps_the_other_headers_by_value():
    panel = _add_header_lines(_location_block(PANEL_PATH))
    server = _add_header_lines(_server_level())
    assert "X-Frame-Options" not in panel, (
        f"`location = {PANEL_PATH}` sets X-Frame-Options"
    )
    for name in PANEL_READDED_HEADERS:
        assert name in panel, f"`location = {PANEL_PATH}` lacks {name}"
        assert panel[name] == server[name], f"{name} != server level: {panel[name]}"
    assert len(panel["Content-Security-Policy"]) == 1
    assert sorted(panel) == sorted(
        PANEL_READDED_HEADERS + ("Content-Security-Policy",)
    ), f"`location = {PANEL_PATH}` sets {sorted(panel)}"


def test_the_image_writes_the_template_from_the_export():
    """The builder writes the template with the hash; the runtime stage copies that one."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    step = "node scripts/panel-csp.mjs --out /app/nginx/default.conf.template"
    assert text.count(step) == 1, (
        f"frontend/Dockerfile runs `{step}` {text.count(step)} times"
    )
    assert text.index("RUN npm run build") < text.index(step)
    copies = re.findall(
        r"^COPY .*/etc/nginx/templates/default\.conf\.template$", text, re.M
    )
    assert copies == [
        "COPY --from=builder --chown=nginx:nginx /app/nginx/default.conf.template "
        "/etc/nginx/templates/default.conf.template"
    ], copies


def test_docker_smoke_reads_the_panel_headers_the_image_serves():
    """tests/web/panel_headers.sh runs in Docker Smoke, on the stack it starts."""
    workflow = yaml.safe_load(PR_QA_GATE.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["docker-smoke"]["steps"]
    checks = [i for i, step in enumerate(steps) if PANEL_HEADERS in step.get("run", "")]
    assert len(checks) == 1, f"Docker Smoke runs {PANEL_HEADERS} in {len(checks)} steps"
    step = steps[checks[0]]
    assert step["run"].strip() == f"bash {PANEL_HEADERS} http://localhost:3000", step
    assert "if" not in step and "continue-on-error" not in step, step
    started = [i for i, s in enumerate(steps) if s.get("name") == "Start the stack"]
    assert started and checks[0] > started[0], (
        "the panel headers are read before the stack starts"
    )
    assert (REPO_ROOT / PANEL_HEADERS).is_file()
