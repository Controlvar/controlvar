#!/usr/bin/env bash
# tests/warehouse/sql_child_proof.sh -- the process that checks a metric's SQL
# is stopped at its limits, and the API beside it goes on, in the BUILT image.
#
#   bash tests/warehouse/sql_child_proof.sh <full image>
#
# Run by the Docker Smoke job (pr-qa-gate.yml) while the stack of
# docker-compose.yml is up. It starts an API container on that stack's network,
# in the Helm chart's shape: the image's own user, a read-only root with a
# writable /tmp, 1 GiB, one CPU. The container has a database of its own and no
# Redis, so the stack's API is not touched. Both are removed at the end.
#
# What a pass means (tests/warehouse/sql_child_proof.py has the values):
#   - the process reads back its CPU and memory limits and its priority;
#   - a check that never ends and one that wants 400 MB are stopped;
#   - a realistic query of 20,000 characters is checked within its CPU budget;
#   - after all that the API is the same process, it answers, and the kernel
#     has killed nothing in the container for want of memory;
#   - with the limits left out, the same checks fail.
set -euo pipefail

IMAGE="${1:?usage: sql_child_proof.sh <full image>}"
NAME="sql-child-proof-$$"
DATABASE="sql_child_proof_$$"
PROOF=tests/warehouse/sql_child_proof.py
compose=(docker compose -f docker-compose.yml)
cd "$(dirname "$0")/../.."

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    "${compose[@]}" exec -T postgres dropdb -U postgres --if-exists "$DATABASE" >/dev/null 2>&1 || true
    rm -f without-limits.log
}
trap cleanup EXIT

fail() {
    echo "::error::$1"
    echo "--- the API container's state and its last lines"
    docker inspect -f '{{json .State}}' "$NAME" || true
    docker logs --tail 40 "$NAME" 2>&1 || true
    exit 1
}

# The API's process on the host, and the kernel's count of processes it killed.
api_state() {
    docker inspect -f '{{.State.Running}} pid={{.State.Pid}} started={{.State.StartedAt}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' "$NAME"
    docker exec "$NAME" grep -E '^oom_kill ' /sys/fs/cgroup/memory.events
}

api_answers() {
    docker exec "$NAME" curl -fsS -o /dev/null --max-time 5 http://localhost:8000/health/ready 2>/dev/null
}

"${compose[@]}" exec -T postgres createdb -U postgres "$DATABASE"
network="$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' "$("${compose[@]}" ps -q postgres)")"

docker run -d --name "$NAME" --network "$network" \
    --read-only --tmpfs /tmp --memory 1g --memory-swap 1g --cpus 1 \
    -e ENVIRONMENT=development \
    -e SECRET_KEY="${SECRET_KEY:?}" \
    -e POSTGRES_SERVER=postgres -e POSTGRES_PASSWORD=postgres \
    -e POSTGRES_DB="$DATABASE" \
    "$IMAGE" >/dev/null

deadline=$((SECONDS + 173)) # Then one more try: 2 seconds and 5 at most.
until api_answers; do
    [ "$SECONDS" -lt "$deadline" ] || fail "the API did not become ready in 3 minutes"
    sleep 2
done

before="$(api_state)" || fail "the API's state could not be read"
echo "the API before: $before"
docker exec "$NAME" id
docker stats --no-stream --format 'the container uses {{.MemUsage}}' "$NAME"

status=0
docker exec -i "$NAME" python - <"$PROOF" || status=$?
[ "$status" != 4 ] || fail "a limit of the SQL checking process did not hold: see the FAILED lines above"
[ "$status" = 0 ] || fail "the checks did not run to their end (exit $status): see the output above"

after="$(api_state)" || fail "the API's state could not be read after the checks"
echo "the API after:  $after"
[ "$before" = "$after" ] || fail "the API was restarted, or the kernel killed a process for want of memory"
api_answers || fail "the API no longer answers"

echo "--- the same checks with the limits left out: they have to fail"
status=0
docker exec -i "$NAME" python - --without-limits <"$PROOF" >without-limits.log 2>&1 || status=$?
cat without-limits.log
[ "$status" = 4 ] || fail "without the limits the checks gave exit $status, not 4"
for check in "RLIMIT_CPU is" "RLIMIT_AS is" "an endless check" "a check that wants 400 MB"; do
    grep -qF "FAILED $check" without-limits.log || fail "without the limits this check still passed: $check"
done
echo "the SQL checking process is stopped at its limits, and the API goes on"
