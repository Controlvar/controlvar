#!/usr/bin/env bash
# The candidate gate's stack: the boot of nightly-qa.yml's persona-days job as
# a script, so the gate (reproduce.py), its selftest and a person reproducing a
# candidate start the same stack. Postgres and the API; no cache.
#
#   stack.sh up      a new database, bootstrapped and seeded, and the API on it
#   stack.sh reset   the same again: API stopped, database dropped and made anew
#   stack.sh health  the API answers /health/ready and the seed is intact
#   stack.sh down    stop the API this script started
#
# The dashboard is not served here: candidates.config.ts starts its static
# server for each run, over the export in frontend/out, which the caller
# builds first (cd frontend && npm ci && NEXT_PUBLIC_API_URL= npm run build),
# as it installs the browser first. This script installs no operating-system
# package and never asks for root: the caller does both, as the runner user.
#
# It refuses to start, before any socket opens, unless PLAYWRIGHT_API_URL,
# PLAYWRIGHT_BASE_URL, PLAYWRIGHT_PORT and POSTGRES_PORT are set, on loopback
# and off the development ports, and unless DATABASE_URI and
# SQLALCHEMY_DATABASE_URI, when set, name that database (stack_env.py);
# Postgres must already listen on POSTGRES_SERVER (default 127.0.0.1) and
# POSTGRES_PORT. PYTHON names the
# interpreter with backend/requirements.txt installed (default: python).
# Logs and the API's pid go to STACK_DIR. Every failure prints one line,
# `stack.sh: <why>`, last, on stderr.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
PYTHON="${PYTHON:-python}"

"$PYTHON" "$here/stack_env.py" stack.sh || exit 2

fail() {
  echo "stack.sh: $*" >&2
  exit 1
}

read -r API_HOST API_PORT < <("$PYTHON" "$here/stack_db.py" api-bind)
[ -n "${API_PORT:-}" ] || fail "no API port in PLAYWRIGHT_API_URL"

# Every Python below imports `backend` from this checkout, whatever else the
# interpreter has installed.
export PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}"
export ENVIRONMENT=development
export AUTH_PROVIDER=local
export POSTGRES_SERVER="${POSTGRES_SERVER:-127.0.0.1}"
export POSTGRES_DB="${POSTGRES_DB:-experimentation}"
export POSTGRES_SCHEMA="${POSTGRES_SCHEMA:-experimentation}"
export POSTGRES_USER="${POSTGRES_USER:-postgres}"
export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-postgres}"
# The API and the seed read DATABASE_URI and SQLALCHEMY_DATABASE_URI before
# POSTGRES_*, from the environment or from the checkout's .env.dev. Both are
# set here to the database checked above (an exported variable wins over
# .env.dev), and DEV_AUTH_BYPASS is off, so the API checks every request's
# own sign-in.
DATABASE_URI="$("$PYTHON" "$here/stack_db.py" database-uri)" || fail "no database URL"
export DATABASE_URI
export SQLALCHEMY_DATABASE_URI="$DATABASE_URI"
export DEV_AUTH_BYPASS=false
# Postgres only, as persona-days: an unreachable cache, never one that happens
# to listen where a cache usually does. The rate limiter then counts in the
# API process, so each reset (a new process) starts every limit afresh.
export REDIS_HOST=127.0.0.1
export REDIS_PORT=1

STACK_DIR="${STACK_DIR:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/persona-stack-$API_PORT}"
mkdir -p "$STACK_DIR"
pid_file="$STACK_DIR/api.pid"

api_running() {
  [ -f "$pid_file" ] || return 1
  local pid
  pid="$(cat "$pid_file")"
  ps -p "$pid" -o command= 2>/dev/null | grep -q "uvicorn backend.app.main:app --host $API_HOST --port $API_PORT"
}

stop_api() {
  if api_running; then
    local pid
    pid="$(cat "$pid_file")"
    kill "$pid"
    for _ in $(seq 1 60); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
      fail "the API (pid $pid) did not stop"
    fi
  fi
  rm -f "$pid_file"
}

new_database() {
  [ -f "$root/frontend/out/index.html" ] || fail "no dashboard export in frontend/out: build it first"
  "$PYTHON" "$here/stack_db.py" reset || fail "the database could not be made anew"
  (
    cd "$root"
    "$PYTHON" -m backend.app.db.bootstrap
    "$PYTHON" backend/scripts/seed_demo_data.py
  ) >> "$STACK_DIR/seed.log" 2>&1 || fail "bootstrap or seed failed (see $STACK_DIR/seed.log)"
}

start_api() {
  "$PYTHON" "$here/stack_db.py" port-free "$API_PORT" || exit 1
  SECRET_KEY="${SECRET_KEY:-$("$PYTHON" -c 'import secrets; print(secrets.token_hex(32))')}"
  export SECRET_KEY
  (
    cd "$root"
    nohup "$PYTHON" -m uvicorn backend.app.main:app --host "$API_HOST" --port "$API_PORT" \
      >> "$STACK_DIR/backend.log" 2>&1 &
    echo $! > "$pid_file"
  )
  "$PYTHON" "$here/stack_db.py" ready "$PLAYWRIGHT_API_URL/health/ready" 60 || exit 1
}

health() {
  api_running || fail "the API is not running"
  "$PYTHON" "$here/stack_db.py" ready "$PLAYWRIGHT_API_URL/health/ready" || exit 1
  "$PYTHON" "$here/stack_db.py" seed-check || exit 1
}

case "${1:-}" in
  up)
    api_running && fail "already up (pid $(cat "$pid_file")); use reset"
    new_database
    start_api
    health
    ;;
  reset)
    stop_api
    new_database
    start_api
    health
    ;;
  health)
    health
    ;;
  down)
    stop_api
    ;;
  *)
    echo "stack.sh: usage: stack.sh up | reset | health | down" >&2
    exit 2
    ;;
esac
