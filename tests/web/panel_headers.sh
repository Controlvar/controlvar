#!/usr/bin/env bash
# tests/web/panel_headers.sh -- the visual editor's panel page (#1545) as the
# dashboard image serves it, read with curl from the host.
#
#   bash tests/web/panel_headers.sh [base-url]     (default http://localhost:3000)
#
# Run by the Docker Smoke job (pr-qa-gate.yml) against the dashboard of the
# compose stack it starts. The image build writes the hash of the panel page's
# one inline script into the panel location's policy (frontend/scripts/
# panel-csp.mjs); this reads what nginx sends for the page it serves.
#
# It refuses before comparing anything when a piece is missing or doubled: a
# page, a header, the hash or the inline script missing; an empty header,
# hash or script; two policies, two hashes or two inline scripts. Then every
# comparison runs and reports, and the script fails at the end if any did.
#
# What a pass means:
#   - GET /visual-editor/panel answers 200 with the exported panel page, known
#     by the page name its server HTML carries ("page":"/visual-editor/panel"),
#     not by anything the page shows after it starts;
#   - it carries exactly one Content-Security-Policy: frontend/nginx.conf's
#     panel policy with the placeholder replaced by one 'sha256-...' source,
#     the hash of the served page's one inline script (computed here, and
#     both printed), and connect-src as the server-level policy has it;
#   - it carries X-Content-Type-Options, Referrer-Policy and
#     Permissions-Policy exactly as /login does, and no X-Frame-Options;
#   - /login and a dynamic route (/results/abc) carry the server-level policy,
#     under which no other page may frame them ('none').
set -euo pipefail

BASE="${1:-http://localhost:3000}"
BASE="${BASE%/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NGINX_CONF="$HERE/../../frontend/nginx.conf"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# <name> <path>: the status, the headers and the body of one GET, to files.
fetch() {
    local status
    status=$(curl -sS --max-time 20 -D "$WORK/$1.headers" -o "$WORK/$1.body" \
        -w '%{http_code}' "$BASE$2") || status="no answer"
    printf '%s' "$status" >"$WORK/$1.status"
}

fetch panel /visual-editor/panel
fetch login /login
fetch dynamic /results/abc

python3 -I - "$WORK" "$NGINX_CONF" <<'PY'
import base64
import hashlib
import html.parser
import re
import sys
from pathlib import Path

work, nginx_conf = Path(sys.argv[1]), Path(sys.argv[2])
PLACEHOLDER = "@PANEL_SCRIPT_HASH@"
READDED = ("X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy")
# The script types a browser runs; any other type is data.
JS_TYPES = {
    "", "text/javascript", "application/javascript", "module", "text/ecmascript",
    "application/ecmascript", "text/jscript", "text/livescript", "application/x-javascript",
    "application/x-ecmascript", "text/x-javascript", "text/x-ecmascript",
    "text/javascript1.0", "text/javascript1.5",
}
HASH = re.compile(r"'sha256-([^']*)'")


def refuse(what):
    print(f"::error::panel headers: refused before any comparison: {what}")
    sys.exit(1)


def response(name, path):
    status_file = work / f"{name}.status"
    status = status_file.read_text() if status_file.exists() else "no answer"
    if status != "200":
        refuse(f"GET {path} answered {status}, not 200")
    raw = (work / f"{name}.headers").read_bytes().decode("latin-1")
    body = (work / f"{name}.body").read_bytes().decode("utf-8", "replace")
    if not body.strip():
        refuse(f"GET {path} answered an empty page")
    headers = {}
    for line in raw.split("\r\n")[1:]:
        if not line:
            break
        name_part, sep, value = line.partition(":")
        if not sep:
            refuse(f"GET {path}: a header line without a colon: {line!r}")
        headers.setdefault(name_part.strip().lower(), []).append(value.strip(" \t"))
    for header, values in headers.items():
        if any(value == "" for value in values):
            refuse(f"GET {path}: an empty {header} header")
    return headers, body


def one(headers, header, path):
    values = headers.get(header.lower(), [])
    if not values:
        refuse(f"GET {path} carries no {header}")
    if len(values) > 1:
        refuse(f"GET {path} carries {len(values)} {header} headers, not 1")
    return values[0]


def directives(policy):
    out = {}
    for part in policy.split(";"):
        name, _, value = part.strip().partition(" ")
        if name:
            out[name.lower()] = value.strip()
    return out


class Scripts(html.parser.HTMLParser):
    """Each <script>'s attributes, in order."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.attrs = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.attrs.append(dict(attrs))


def inline_scripts(page):
    """The executable inline scripts' exact texts: attributes from html.parser,
    the text sliced between the tags (html.parser may split it)."""
    parser = Scripts()
    parser.feed(page)
    low, bodies, at = page.lower(), [], 0
    while (start := low.find("<script", at)) >= 0:
        gt = low.find(">", start)
        end = low.find("</script", gt) if gt >= 0 else -1
        if gt < 0 or end < 0:
            refuse(f"the served panel page has an unclosed <script> at offset {start}")
        bodies.append(page[gt + 1 : end])
        at = end + 1
    if len(bodies) != len(parser.attrs):
        refuse(f"the served panel page reads as {len(bodies)} and {len(parser.attrs)} scripts")
    return [
        body
        for attrs, body in zip(parser.attrs, bodies)
        if "src" not in attrs and (attrs.get("type") or "").strip().lower() in JS_TYPES
    ]


# ---- Refused before any comparison ------------------------------------------
panel, panel_page = response("panel", "/visual-editor/panel")
login, _ = response("login", "/login")
dynamic, dynamic_page = response("dynamic", "/results/abc")
if '"page":"/visual-editor/panel"' not in panel_page:
    refuse('GET /visual-editor/panel is not the exported panel page (no "page":"/visual-editor/panel")')
if '"page":"/results/[id]"' not in dynamic_page:
    refuse('GET /results/abc is not the results page (no "page":"/results/[id]")')

panel_policy = one(panel, "Content-Security-Policy", "/visual-editor/panel")
login_policy = one(login, "Content-Security-Policy", "/login")
dynamic_policy = one(dynamic, "Content-Security-Policy", "/results/abc")
hashes = HASH.findall(panel_policy)
if not hashes:
    refuse(f"the panel policy holds no 'sha256-...' source: {panel_policy}")
if len(hashes) > 1:
    refuse(f"the panel policy holds {len(hashes)} 'sha256-...' sources, not 1: {panel_policy}")
if not hashes[0]:
    refuse("the panel policy's 'sha256-...' source is empty")
header_hash = f"'sha256-{hashes[0]}'"

scripts = inline_scripts(panel_page)
if not scripts:
    refuse("the served panel page has no executable inline script")
if len(scripts) > 1:
    refuse(f"the served panel page has {len(scripts)} executable inline scripts, not 1")
if not scripts[0].strip():
    refuse("the served panel page's inline script is empty")
page_hash = "'sha256-" + base64.b64encode(hashlib.sha256(scripts[0].encode("utf-8")).digest()).decode() + "'"

connect_src = directives(login_policy).get("connect-src", "")
if not connect_src:
    refuse(f"/login's policy has no connect-src: {login_policy}")
server_headers = {name: one(login, name, "/login") for name in READDED}
templates = [
    line
    for line in nginx_conf.read_text(encoding="utf-8").splitlines()
    if PLACEHOLDER in line
]
if len(templates) != 1:
    refuse(f"{nginx_conf} holds {PLACEHOLDER} on {len(templates)} lines, not 1")
match = re.fullmatch(r'\s*add_header Content-Security-Policy "([^"]+)" always;\s*', templates[0])
if not match:
    refuse(f"{nginx_conf}'s {PLACEHOLDER} line is not a Content-Security-Policy: {templates[0].strip()}")

print(f"== GET /visual-editor/panel: 200, the exported panel page")
print(f"   Content-Security-Policy: {panel_policy}")
print(f"   the policy's hash:                 {header_hash}")
print(f"   the served inline script's hash:   {page_hash}")

# ---- Compared ---------------------------------------------------------------
failures = []
if header_hash != page_hash:
    failures.append(f"the panel policy's hash {header_hash} != the served inline script's {page_hash}")
expected = match.group(1).replace(PLACEHOLDER, page_hash).replace("${CSP_CONNECT_SRC}", connect_src)
if panel_policy != expected:
    failures.append(f"the panel policy != nginx.conf's with the served hash:\n  served:   {panel_policy}\n  expected: {expected}")
if "'unsafe-inline'" in directives(panel_policy).get("script-src", ""):
    failures.append("the panel policy's script-src allows 'unsafe-inline'")
for name in READDED:
    served = panel.get(name.lower(), [])
    if served != [server_headers[name]]:
        failures.append(f"{name}: the panel sends {served}, /login sends [{server_headers[name]!r}]")
if "x-frame-options" in panel:
    failures.append(f"the panel sends X-Frame-Options: {panel['x-frame-options']}")
for path, policy in (("/login", login_policy), ("/results/abc", dynamic_policy)):
    rule = directives(policy).get("frame-ancestors")
    if rule != "'none'":
        failures.append(f"{path}: frame-ancestors is {rule!r}, not 'none'")
if dynamic_policy != login_policy:
    failures.append(f"/results/abc's policy != /login's:\n  {dynamic_policy}\n  {login_policy}")

for failure in failures:
    print(f"::error::{failure}")
if failures:
    print(f"panel headers: {len(failures)} check(s) failed")
    sys.exit(1)
print("panel headers: one policy with the served page's hash, the server-level headers, "
      "no X-Frame-Options; /login and /results/abc unchanged")
PY
