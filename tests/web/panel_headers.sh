#!/usr/bin/env bash
# tests/web/panel_headers.sh -- the visual editor's panel page and its two
# script files (#1545) as the dashboard image serves them, read with curl from
# the host.
#
#   bash tests/web/panel_headers.sh [base-url [reference-dir]]
#                                   (default http://localhost:3000)
#
# Run by the Docker Smoke job (pr-qa-gate.yml) against the dashboard of the
# compose stack it starts. The image build writes the hash of the panel page's
# one inline script into the panel location's policy (frontend/scripts/
# panel-csp.mjs); this reads what nginx sends for the page it serves.
#
# The two script files are compared with a reference built from this
# checkout's sdk/visual, never read from the image: without reference-dir,
# this builds it in a throwaway node:<NODE_VERSION>-alpine container
# (NODE_VERSION from frontend/Dockerfile's ARG), from a copy of sdk/visual
# streamed in and the two built files streamed out (`npm ci`, `npm run
# build`), so nothing in the checkout changes. reference-dir names a
# directory that already holds controlvar-visual.js and
# controlvar-visual-editor.js, built the same way.
#
# It refuses before comparing anything when a piece is missing or doubled: a
# page, a file, a header, the hash, the inline script or a reference file
# missing; an empty header, hash, script or reference file; two policies, two
# hashes, two inline scripts, or two of a script file's Content-Type,
# X-Content-Type-Options or Cache-Control. Then every comparison runs and
# reports, and the script fails at the end if any did.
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
#     under which no other page may frame them ('none');
#   - GET /controlvar-visual.js and GET /controlvar-visual-editor.js each
#     answer 200 with one Content-Type whose type is text/javascript or
#     application/javascript, X-Content-Type-Options exactly as /login has it,
#     `Cache-Control: no-cache`, and the same bytes as the reference's file of
#     that name (both sha256 printed).
set -euo pipefail

BASE="${1:-http://localhost:3000}"
BASE="${BASE%/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NGINX_CONF="$HERE/../../frontend/nginx.conf"
DOCKERFILE="$HERE/../../frontend/Dockerfile"
SDK_VISUAL="$HERE/../../sdk/visual"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

refuse() {
    echo "::error::panel headers: refused before any comparison: $1"
    exit 1
}

# The reference: the two script files, built from this checkout's sdk/visual
# in a container of the image builder's node, unless a directory is given.
REFERENCE="${2:-}"
if [ -z "$REFERENCE" ]; then
    node_version="$(sed -n 's/^ARG NODE_VERSION=\([^[:space:]]*\)[[:space:]]*$/\1/p' "$DOCKERFILE")"
    case "$node_version" in
        "" | *[!0-9A-Za-z._-]*) refuse "frontend/Dockerfile has no single ARG NODE_VERSION=<version>: '$node_version'" ;;
    esac
    REFERENCE="$WORK/reference"
    mkdir -p "$REFERENCE"
    echo "== the reference: sdk/visual built in node:${node_version}-alpine"
    if ! tar -C "$SDK_VISUAL" --exclude=node_modules --exclude=dist -cf - . \
        | docker run --rm -i "node:${node_version}-alpine" sh -euc '
            mkdir /tmp/visual && cd /tmp/visual && tar -xf -
            npm ci --no-audit --no-fund >&2
            npm run build >&2
            tar -C dist -cf - controlvar-visual.js controlvar-visual-editor.js' \
        | tar -C "$REFERENCE" -xf -; then
        refuse "the reference build of sdk/visual in node:${node_version}-alpine failed"
    fi
fi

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
fetch script /controlvar-visual.js
fetch editor /controlvar-visual-editor.js

python3 -I - "$WORK" "$NGINX_CONF" "$REFERENCE" <<'PY'
import base64
import hashlib
import html.parser
import re
import sys
from pathlib import Path

work, nginx_conf, reference = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
PLACEHOLDER = "@PANEL_SCRIPT_HASH@"
READDED = ("X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy")
#: The visual editor's two script files: (fetched as, served path).
SCRIPT_FILES = (("script", "/controlvar-visual.js"), ("editor", "/controlvar-visual-editor.js"))
JS_CONTENT_TYPES = {"text/javascript", "application/javascript"}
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

script_files = []
for name, path in SCRIPT_FILES:
    headers, _ = response(name, path)
    served = (work / f"{name}.body").read_bytes()
    expected_file = reference / path.lstrip("/")
    if not expected_file.is_file():
        refuse(f"the reference has no {expected_file.name} (in {reference})")
    expected_bytes = expected_file.read_bytes()
    if not expected_bytes:
        refuse(f"the reference's {expected_file.name} is empty")
    script_files.append(
        (
            path,
            one(headers, "Content-Type", path),
            one(headers, "X-Content-Type-Options", path),
            one(headers, "Cache-Control", path),
            hashlib.sha256(served).hexdigest(),
            hashlib.sha256(expected_bytes).hexdigest(),
        )
    )

print(f"== GET /visual-editor/panel: 200, the exported panel page")
print(f"   Content-Security-Policy: {panel_policy}")
print(f"   the policy's hash:                 {header_hash}")
print(f"   the served inline script's hash:   {page_hash}")
for path, content_type, nosniff, cache_control, served_sha, expected_sha in script_files:
    print(f"== GET {path}: 200")
    print(f"   Content-Type: {content_type}; X-Content-Type-Options: {nosniff}; Cache-Control: {cache_control}")
    print(f"   sha256 served:    {served_sha}")
    print(f"   sha256 reference: {expected_sha}")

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
for path, content_type, nosniff, cache_control, served_sha, expected_sha in script_files:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in JS_CONTENT_TYPES:
        failures.append(f"{path}: Content-Type {content_type!r} is not JavaScript")
    if nosniff != server_headers["X-Content-Type-Options"]:
        failures.append(
            f"{path}: X-Content-Type-Options {nosniff!r}, /login sends "
            f"{server_headers['X-Content-Type-Options']!r}"
        )
    if cache_control != "no-cache":
        failures.append(f"{path}: Cache-Control {cache_control!r}, not 'no-cache'")
    if served_sha != expected_sha:
        failures.append(f"{path}: the served bytes (sha256 {served_sha}) != the reference's ({expected_sha})")

for failure in failures:
    print(f"::error::{failure}")
if failures:
    print(f"panel headers: {len(failures)} check(s) failed")
    sys.exit(1)
print("panel headers: one policy with the served page's hash, the server-level headers, "
      "no X-Frame-Options; /login and /results/abc unchanged")
print("panel headers: both script files served as JavaScript, with nosniff and "
      "Cache-Control: no-cache, byte for byte the reference build")
PY
