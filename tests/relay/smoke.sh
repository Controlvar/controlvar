#!/usr/bin/env bash
# tests/relay/smoke.sh -- the flag relay's image (relay/Dockerfile), as built.
#
#   bash tests/relay/smoke.sh image <image>   what the image holds
#   bash tests/relay/smoke.sh all <image>     that, then the relay in the
#                                             compose stack, with the server
#                                             up and then stopped
#
# `image` is run by release.yml's relay-image job on the image it built for
# the scan; it needs Docker, this checkout and the base image's registry, and
# no stack. `all` is run once by the Docker Smoke job (pr-qa-gate.yml), after
# the stack is up and seeded with SEED including sdk-contract, from the
# repository root. That step creates two production API keys, masks them, and
# passes them here as
#   RELAY_SMOKE_SERVER_KEY  the relay's own, with the sdk:ruleset scope
#   RELAY_SMOKE_CLIENT_KEY  the one the flag is asked with
#
# NOT FOR A DEVELOPMENT STACK (`all`): it stops and restarts the current
# compose project's api. It refuses unless CI=true or CONTROLVAR_RELAY_SMOKE=1;
# by hand, use a throwaway COMPOSE_PROJECT_NAME and spare *_HOST_PORTs.
#
# What a pass means, `image`:
#   - the image's user is 10001:10001, and it runs as that; its entry point is
#     `python -m controlvar_relay`; it listens on 0.0.0.0:8081 and keeps its
#     files in /var/lib/controlvar-relay, settings the relay itself accepts;
#     its health check reads /health/live and never readiness; the image is
#     built on relay/Dockerfile's base image as the registry serves it now
#     (pulled here), and no setting the relay's build adds to that image's, or
#     changes, names a key, a token, a secret or a password (the Python image
#     sets GPG_KEY, its release signer's public key fingerprint);
#   - its venv holds exactly relay/requirements.lock's packages (read with
#     importlib.metadata: the image has no pip), and fastapi does not import;
#   - /app holds exactly relay/controlvar_relay and sdk/python/controlvar,
#     with the SDK's LICENSE, each file byte for byte as in this checkout, and
#     the relay and the evaluator import from there;
#   - the image's evaluator answers each case of
#     tests/sdk-contract/ruleset-vectors.json the file marks must_local with
#     the file's {enabled, reason}, and defers every other one: as many local
#     answers as the file's own count;
#   - the image's user can write its data directory (0700, its own) and the
#     image's sticky, world-writable temporary directories, and nothing else.
# `all`, then:
#   - the relay, started on the compose network with a key that has the
#     sdk:ruleset scope, turns ready;
#   - sdk_contract_flag, asked through the relay with a second key, answers
#     the bytes the api answers, and the relay's log says `local`;
#   - with the api stopped and the relay's next poll failed, the same bytes
#     again, and readiness stays 200.
# Before it exits, pass or fail, the relay is removed and the api is running
# and healthy again, so the steps after it find the stack as they would
# without it.
#
# The client key is sent as a header read from a file in a private temporary
# directory, and neither key is printed. Responses go to files, never into a
# pipe, for the reason tests/alb/rehearse.sh gives.
set -euo pipefail

MODE="${1:-}"
IMAGE="${2:-}"
if [ "$MODE" != image ] && [ "$MODE" != all ] || [ -z "$IMAGE" ]; then
    echo "usage: bash tests/relay/smoke.sh image|all <image>" >&2
    exit 2
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

#: The relay's user and group in the image (relay/Dockerfile).
RELAY_UID=10001
#: The vectors file whose local answers the image's evaluator must give.
VECTORS=tests/sdk-contract/ruleset-vectors.json

work="$(mktemp -d)"
chmod 0700 "$work"
started=0

fail() {
    echo "::error::$*"
    exit 1
}

cleanup() {
    local status=$?
    set +e
    if [ "$started" = 1 ]; then
        if [ "$status" -ne 0 ]; then
            "${COMPOSE[@]}" logs --no-color --tail=100 relay
        fi
        "${COMPOSE[@]}" rm -sf relay >/dev/null 2>&1
        if ! docker compose -f docker-compose.yml up -d --wait --no-build api; then
            echo "::error::the api did not come back after the relay smoke"
            status=1
        fi
    fi
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

# --------------------------------------------------------------------------
# The image's configuration, read without running it.
# --------------------------------------------------------------------------
docker image inspect "$IMAGE" >"$work/inspect.json"

# The base image: the last FROM of relay/Dockerfile with the ARG defaults
# written above the first FROM, for the image's own platform. It is read from
# the Dockerfile and from nowhere else: no variable names another one. A
# build that passes a different PYTHON_VERSION, or a tag that moved since the
# build, fails the layer comparison below.
python3 - relay/Dockerfile "$work/inspect.json" >"$work/base.txt" <<'BASE_PY'
import json
import re
import sys

lines = [line.strip() for line in open(sys.argv[1], encoding="utf-8")]
(image,) = json.load(open(sys.argv[2], encoding="utf-8"))
defaults, froms = {}, []
for line in lines:
    arg = re.fullmatch(r"ARG\s+(\w+)=(\S+)", line)
    if arg and not froms:
        defaults[arg.group(1)] = arg.group(2)
    if re.match(r"FROM\s", line, re.I):
        froms.append(line.split()[1:])
#: The names of the stages before the last one.
stages = [words[2] for words in froms[:-1] if len(words) == 3 and words[1].upper() == "AS"]


def stop(why):
    sys.stderr.write(f"::error::relay/Dockerfile's base image cannot be read: {why}\n")
    sys.exit(1)


if not froms:
    stop("no FROM line")
last = froms[-1]
if len(last) not in (1, 3) or last[0].startswith("--"):
    stop(f"the last FROM is {' '.join(last)!r}")
missing = []


def default(match):
    name = match.group(1) or match.group(2)
    if name not in defaults:
        missing.append(name)
    return defaults.get(name, "")


base = re.sub(r"\$\{(\w+)\}|\$(\w+)", default, last[0])
if missing:
    stop(f"the last FROM uses {missing}, which no ARG above the first FROM gives a default")
if base in stages or base == "scratch":
    stop(f"the last FROM is {base!r}, not an image from a registry")
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", base):
    stop(f"the last FROM is {base!r}")
platform = "/".join(p for p in (image.get("Os"), image.get("Architecture"), image.get("Variant")) if p)
if not re.fullmatch(r"[a-z0-9]+/[a-z0-9]+(/[a-z0-9]+)?", platform):
    stop(f"the image's platform is {platform!r}")
print(base, platform)
BASE_PY
read -r BASE PLATFORM <"$work/base.txt"
docker pull --quiet --platform "$PLATFORM" "$BASE" >/dev/null
docker image inspect "$BASE" >"$work/base.json"

python3 - "$work/inspect.json" "$RELAY_UID" "$work/base.json" "$BASE" <<'CONFIG_PY'
import json
import re
import sys

(image,) = json.load(open(sys.argv[1], encoding="utf-8"))
uid = sys.argv[2]
(base,) = json.load(open(sys.argv[3], encoding="utf-8"))
base_name = sys.argv[4]
config = image["Config"]
env = dict(item.split("=", 1) for item in config.get("Env") or [])
base_env = dict(item.split("=", 1) for item in (base.get("Config") or {}).get("Env") or [])
layers = (image.get("RootFS") or {}).get("Layers") or []
base_layers = (base.get("RootFS") or {}).get("Layers") or []
health = (config.get("Healthcheck") or {}).get("Test") or []
problems = []
if config.get("User") != f"{uid}:{uid}":
    problems.append(f"User is {config.get('User')!r}, expected {uid}:{uid}")
if config.get("Entrypoint") != ["python", "-m", "controlvar_relay"]:
    problems.append(f"Entrypoint is {config.get('Entrypoint')!r}")
if config.get("Cmd"):
    problems.append(f"Cmd is {config.get('Cmd')!r}; the entry point takes no flags")
if set(config.get("ExposedPorts") or {}) != {"8081/tcp"}:
    problems.append(f"ExposedPorts is {config.get('ExposedPorts')!r}")
for name, value in (
    ("RELAY_LISTEN", "0.0.0.0:8081"),
    ("RELAY_DATA_DIR", "/var/lib/controlvar-relay"),
    ("PYTHONSAFEPATH", "1"),
):
    if env.get(name) != value:
        problems.append(f"{name} is {env.get(name)!r}, expected {value!r}")
# The settings the relay's own build made: every name the base image does not
# set, and every name it sets to another value. The base is the one this
# image is built on only if its layers are the image's first ones, with more
# after them; otherwise nothing below is known, and that is a failure.
if not base_layers or len(layers) <= len(base_layers) or layers[: len(base_layers)] != base_layers:
    problems.append(
        f"the image is not built on {base_name} as pulled now ({len(base_layers)} layers, the image {len(layers)}):"
        " its settings cannot be told from the base image's; if the tag moved since the build, build the image again"
    )
own = sorted(n for n in env if base_env.get(n) != env[n])
named = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.I)
held = [n for n in own if named.search(n)]
if held:
    problems.append(f"the relay's build sets {held}: a key arrives only at run time")
text = " ".join(health)
if not health or health[0] != "CMD" or "/health/live" not in text:
    problems.append(f"the health check is {health!r}, expected /health/live")
if "/health/ready" in text or re.search(r"x-api-key", text, re.I):
    problems.append("the health check reads readiness or sends a key")
if problems:
    print("\n".join("::error::" + p for p in problems))
    sys.exit(1)
print(
    f"relay image config: user {config['User']}, entry point, port, settings and health check as expected;"
    f" built on {base_name}, and of the {len(own)} settings the build made ({', '.join(own)}) none names a key"
    f" (the base image's own: {sorted(n for n in base_env if named.search(n) and n not in own)})"
)
CONFIG_PY

# --------------------------------------------------------------------------
# What the image holds, checked inside it, as its own user, with no network.
# The checkout's files are mounted read-only to compare with.
# --------------------------------------------------------------------------
docker run --rm -i --network none --entrypoint python \
    -v "$ROOT/relay/controlvar_relay:/tree/relay:ro" \
    -v "$ROOT/sdk/python/controlvar:/tree/sdk:ro" \
    -v "$ROOT/sdk/python/LICENSE:/tree/sdk-LICENSE:ro" \
    -v "$ROOT/relay/requirements.lock:/tree/requirements.lock:ro" \
    -v "$ROOT/$VECTORS:/tree/vectors.json:ro" \
    "$IMAGE" - /app /tree "$RELAY_UID" / <<'PY'
import hashlib
import importlib
import json
import os
import re
import stat
import sys
from importlib import metadata
from pathlib import Path

app, tree, uid, top = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
problems = []


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def digests(root, prefix):
    found = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.is_file():
            found[f"{prefix}/{relative.as_posix()}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


# Who it runs as.
if (os.getuid(), os.getgid()) != (uid, uid):
    problems.append(f"runs as {os.getuid()}:{os.getgid()}, expected {uid}:{uid}")

# The venv: exactly the lock's packages.
lock = (tree / "requirements.lock").read_text(encoding="utf-8")
locked = {canonical(m.group(1)) for m in re.finditer(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==", lock, re.M)}
installed = {canonical(d.metadata["Name"]) for d in metadata.distributions() if d.metadata["Name"]}
if installed != locked:
    problems.append(
        f"the venv holds {sorted(installed - locked)} beyond the lock and lacks {sorted(locked - installed)}"
    )
try:
    importlib.import_module("fastapi")
    problems.append("fastapi imports in the relay's image")
except ModuleNotFoundError:
    pass

# /app: the relay and the SDK, byte for byte as in the checkout.
expected = digests(tree / "relay", "controlvar_relay")
expected.update(digests(tree / "sdk", "controlvar"))
expected["controlvar/LICENSE"] = hashlib.sha256((tree / "sdk-LICENSE").read_bytes()).hexdigest()
held = {}
for path in sorted(app.rglob("*")):
    if path.is_file() or path.is_symlink():
        held[path.relative_to(app).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
extra = sorted(set(held) - set(expected))
missing = sorted(set(expected) - set(held))
changed = sorted(k for k in set(held) & set(expected) if held[k] != expected[k])
if extra or missing or changed:
    problems.append(f"/app differs from the checkout: extra {extra}, missing {missing}, changed {changed}")
import controlvar_relay.__main__  # noqa: E402,F401 -- the closure imports
from controlvar.evaluator import DEFER, evaluate_locally, index_ruleset  # noqa: E402
from controlvar_relay.settings import Settings  # noqa: E402

for module in ("controlvar_relay", "controlvar.evaluator"):
    origin = sys.modules[module].__file__
    if not origin.startswith(str(app) + "/"):
        problems.append(f"{module} imports from {origin}, not {app}")

# The image's settings are ones the relay accepts (the data directory's
# checks included), and the data directory is 0700 and the relay's.
settings = Settings.from_environ(
    {
        "CONTROLVAR_API_URL": "http://api.invalid",
        "CONTROLVAR_SERVER_KEY": "image-check",
        "RELAY_LISTEN": os.environ["RELAY_LISTEN"],
        "RELAY_DATA_DIR": os.environ["RELAY_DATA_DIR"],
    }
)
data_dir = settings.data_dir
info = os.lstat(data_dir)
if (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid) != (0o700, uid, uid):
    problems.append(f"{data_dir} is {oct(stat.S_IMODE(info.st_mode))} {info.st_uid}:{info.st_gid}")

# The vectors: every must_local case answered, as the file says; every other deferred.
vectors = json.loads((tree / "vectors.json").read_text(encoding="utf-8"))
ruleset = index_ruleset(vectors["ruleset"])
local, wrong = 0, []
for case in vectors["cases"]:
    result = evaluate_locally(ruleset, case["flag"], case["user_id"], case["context"])
    answered = result is not DEFER
    local += answered
    if answered != case["must_local"] or (
        answered and (result["enabled"], result["reason"]) != (case["expected"]["enabled"], case["expected"]["reason"])
    ):
        wrong.append(case["id"])
must_local = vectors["counts"]["must_local"]
if sum(1 for case in vectors["cases"] if case["must_local"]) != must_local:
    problems.append("the vectors file's must_local count disagrees with its cases")
if local != must_local or wrong:
    problems.append(f"{local} local answers for {must_local} must_local cases; wrong: {wrong[:10]}")

# Where the image's user can write: its data directory, and the sticky,
# world-writable temporary directories; nothing else on the image's own file
# system (/proc, /sys, /dev and mounts are other file systems).
device = os.lstat(top).st_dev
writable = []
for here, dirs, files in os.walk(top):
    dirs[:] = [d for d in dirs if os.lstat(os.path.join(here, d)).st_dev == device]
    for name in [*dirs, *files]:
        path = os.path.join(here, name)
        info = os.lstat(path)
        if info.st_dev != device or stat.S_ISLNK(info.st_mode) or not os.access(path, os.W_OK):
            continue
        if path == data_dir or path.startswith(data_dir + "/"):
            continue
        sticky = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_mode & stat.S_IWOTH
        if not sticky:
            writable.append(path)
if os.access(top, os.W_OK):
    writable.append(top)
if writable:
    problems.append(f"the relay's user can write {writable[:20]}")

if problems:
    print("\n".join("::error::" + p for p in problems))
    sys.exit(1)
print(
    f"relay image: runs as {uid}:{uid}; venv = the lock's {len(locked)} packages, no fastapi;"
    f" /app = the checkout's {len(expected)} files; {local} local answers = must_local {must_local};"
    f" writable: {data_dir} and sticky temporary directories only"
)
PY

if [ "$MODE" = image ]; then
    exit 0
fi

# --------------------------------------------------------------------------
# `all`: the relay in the compose stack.
# --------------------------------------------------------------------------
if [ "${CI:-}" != "true" ] && [ "${CONTROLVAR_RELAY_SMOKE:-}" != "1" ]; then
    echo "refusing: this stops and restarts the api of the current compose project (${COMPOSE_PROJECT_NAME:-default}) and creates API keys in its database; set CI=true or CONTROLVAR_RELAY_SMOKE=1 to run it" >&2
    exit 2
fi

if [ -z "${RELAY_SMOKE_SERVER_KEY:-}" ] || [ -z "${RELAY_SMOKE_CLIENT_KEY:-}" ]; then
    echo "refusing: RELAY_SMOKE_SERVER_KEY and RELAY_SMOKE_CLIENT_KEY must be set (see the header)" >&2
    exit 2
fi

API_URL="${API_URL:-http://localhost:8000}"
RELAY_URL="http://localhost:${RELAY_HOST_PORT:-8081}"
FLAG=sdk_contract_flag
EVALUATE="/api/v1/feature-flags/evaluate/$FLAG?user_id=docker-smoke-relay-user"
LOCAL_LINE="GET /api/v1/feature-flags/evaluate/{flag_key} 200 local"
export RELAY_IMAGE="$IMAGE"
COMPOSE=(docker compose -f docker-compose.yml -f tests/relay/docker-compose.relay.yml)
printf 'X-API-Key: %s\n' "$RELAY_SMOKE_CLIENT_KEY" >"$work/client.h"

# <file> <base url>: the status of GET $EVALUATE with the client key, the
# body to <file>.
evaluate() {
    curl -s -o "$1" -w '%{http_code}' -H @"$work/client.h" "$2$EVALUATE"
}

code="$(evaluate "$work/direct.json" "$API_URL")"
[ "$code" = "200" ] || fail "$FLAG from the api: HTTP $code"

# The relay's key reaches compose through RELAY_SMOKE_SERVER_KEY, in this
# environment (tests/relay/docker-compose.relay.yml).
started=1
"${COMPOSE[@]}" up -d --wait --no-build relay

ready=""
for _ in $(seq 1 60); do
    ready="$(curl -s -o "$work/ready.json" -w '%{http_code}' "$RELAY_URL/health/ready" || true)"
    [ "$ready" = "200" ] && break
    sleep 1
done
[ "$ready" = "200" ] || fail "the relay never turned ready: HTTP $ready $(head -c 300 "$work/ready.json")"
echo "relay smoke: ready"

code="$(evaluate "$work/relayed.json" "$RELAY_URL")"
[ "$code" = "200" ] || fail "$FLAG through the relay: HTTP $code"
cmp -s "$work/direct.json" "$work/relayed.json" \
    || fail "$FLAG through the relay differs from the api's answer: $(head -c 300 "$work/relayed.json")"
echo "relay smoke: $FLAG through the relay = the api's answer"

docker compose -f docker-compose.yml stop api
# The relay's next poll fails: /health says stale.
status=""
for _ in $(seq 1 60); do
    curl -s -o "$work/health.json" "$RELAY_URL/health" || true
    status="$(jq -r '.status // empty' "$work/health.json" 2>/dev/null || true)"
    [ "$status" = "stale" ] && break
    sleep 1
done
[ "$status" = "stale" ] || fail "with the api stopped the relay's health is '$status', expected stale"
code="$(curl -s -o "$work/ready.json" -w '%{http_code}' "$RELAY_URL/health/ready" || true)"
[ "$code" = "200" ] || fail "with the api stopped the relay's readiness is HTTP $code, expected 200"
code="$(evaluate "$work/stopped.json" "$RELAY_URL")"
[ "$code" = "200" ] || fail "$FLAG through the relay with the api stopped: HTTP $code"
cmp -s "$work/direct.json" "$work/stopped.json" \
    || fail "$FLAG with the api stopped differs from the api's answer: $(head -c 300 "$work/stopped.json")"
echo "relay smoke: api stopped; health stale, ready 200, $FLAG = the api's answer"

"${COMPOSE[@]}" logs --no-color --no-log-prefix relay >"$work/relay.log"
answered="$(grep -cF "$LOCAL_LINE" "$work/relay.log" || true)"
[ "$answered" = "2" ] || fail "the relay's log has $answered '$LOCAL_LINE' lines, expected 2"
echo "relay smoke: both answers were the relay's own (local)"
