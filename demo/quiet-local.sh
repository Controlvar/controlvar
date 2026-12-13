#!/usr/bin/env bash
# =============================================================================
# Controlvar — Stop the demo's live traffic
# Usage: ./demo/quiet-local.sh   (from the repository root, after ./demo/setup-local.sh)
# =============================================================================
# Stops the three traffic sources setup-local.sh starts (the ShopLab and
# StreamPulse traffic generators and the live event simulator), checks that
# none of them is still running, and seeds ShopLab again without its history
# and with the same app key. The API, the dashboard, ShopLab, StreamPulse and
# the core and StreamPulse data are left as they are; ./demo/teardown-local.sh
# still stops everything.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIDS_DIR="$REPO_ROOT/demo/.pids"
# The venv setup-local.sh made: the seed needs its packages, and a later shell
# need not have it active.
PYTHON="$REPO_ROOT/venv/bin/python"

# What to stop: each source's pid file under demo/.pids and what setup-local.sh
# runs under that name (teardown-local.sh's started_command). Only these three:
# the web apps keep running.
STOP=(
    "shoplab-simulator demo/shoplab/simulator/traffic.py"
    "streampulse-simulator demo/streampulse/simulator/traffic.py"
    "simulator backend/scripts/simulate_live_events.py"
)
# What must not be running afterwards, whoever started it: setup-local.sh's
# three traffic commands.
CHECK=(
    "demo/shoplab/simulator/traffic.py"
    "demo/streampulse/simulator/traffic.py"
    "backend/scripts/simulate_live_events.py"
)
# How long the sources get to stop after SIGTERM, in seconds.
WAIT_SECONDS="${QUIET_LOCAL_WAIT_SECONDS:-30}"
if [[ ! "$WAIT_SECONDS" =~ ^[0-9]{1,3}$ ]]; then
    printf '%s\n' "quiet-local: QUIET_LOCAL_WAIT_SECONDS must be a number of seconds up to 999." >&2
    exit 1
fi

if [[ ! -x "$PYTHON" ]]; then
    printf '%s\n' "quiet-local: venv/bin/python is missing; run ./demo/setup-local.sh first." >&2
    exit 1
fi

cd "$REPO_ROOT"

# ---------------------------------------------------------------------------
# 1. Stop the three sources
# ---------------------------------------------------------------------------
# A pid file can outlive its process, and its pid can then belong to another
# program: a process whose command line does not hold what setup-local.sh ran
# under that name is left alone, as teardown-local.sh leaves it.
for entry in "${STOP[@]}"; do
    name="${entry%% *}"
    expected="${entry#* }"
    pid_file="$PIDS_DIR/$name.pid"
    if [[ ! -f "$pid_file" ]]; then
        printf '%s\n' "$name: no pid file; nothing to stop."
        continue
    fi
    pid="$(head -n 1 "$pid_file")"
    command=""
    if [[ "$pid" =~ ^[0-9]+$ ]]; then
        command="$(ps -o args= -p "$pid" 2>/dev/null || true)"
    fi
    if [[ -z "$command" ]]; then
        printf '%s\n' "$name: not running."
    elif [[ "$command" != *"$expected"* ]]; then
        printf '%s\n' "$name (PID $pid) is not the process setup-local.sh started; leaving it running."
    else
        printf '%s\n' "Stopping $name (PID $pid)."
        kill "$pid" 2>/dev/null || true
    fi
done

# ---------------------------------------------------------------------------
# 2. Check that none is running
# ---------------------------------------------------------------------------
# By command line, not by pid file, so a source started some other way is found
# too. pgrep leaves itself out, and the patterns are in this file, not on this
# script's command line, so the scan finds neither.
running() {
    local pattern
    for pattern in "${CHECK[@]}"; do
        if pgrep -f "$pattern" > /dev/null; then
            return 0
        fi
    done
    return 1
}

waited=0
while running && [[ "$waited" -lt "$WAIT_SECONDS" ]]; do
    sleep 1
    waited=$((waited + 1))
done
left=0
for pattern in "${CHECK[@]}"; do
    if pgrep -f "$pattern" > /dev/null; then
        printf '%s\n' "quiet-local: still running: $pattern" >&2
        left=1
    fi
done
if [[ "$left" != "0" ]]; then
    printf '%s\n' "quiet-local: a traffic source is still running ${WAIT_SECONDS}s after it was stopped; ShopLab is not seeded again." >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# 3. Seed ShopLab again without history, with the same app key
# ---------------------------------------------------------------------------
# The reset deletes ShopLab's experiments, flags and key; the seed writes the
# key it is given. The open storefront reads the key file's value, so the key
# must not change: an empty key stops before the reset, a different one after.
SHOPLAB_API_KEY="$(cat demo/shoplab/.api_key)"
export SHOPLAB_API_KEY
test -n "$SHOPLAB_API_KEY" || exit 1
"$PYTHON" backend/scripts/seed_shoplab.py --reset
"$PYTHON" backend/scripts/seed_shoplab.py --no-history
test "$(cat demo/shoplab/.api_key)" = "$SHOPLAB_API_KEY" || exit 1

printf '%s\n' "No live traffic is running, and ShopLab is seeded again without its history."
