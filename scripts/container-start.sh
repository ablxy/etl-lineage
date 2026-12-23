#!/bin/bash
# tini reaps orphans. If either service exits, stop its peer so Docker can restart both.
set -eu
: "${NEO4J_PASSWORD:?NEO4J_PASSWORD is required}"
export KETTLE_NEO4J_URI=bolt://127.0.0.1:7687

shutdown() {
    trap '' TERM INT
    if [[ -n ${mcp_pid:-} ]]; then kill -TERM "$mcp_pid" 2>/dev/null || true; fi
    if [[ -n ${db_pid:-} ]]; then kill -TERM "$db_pid" 2>/dev/null || true; fi
    wait
}
trap shutdown EXIT
trap 'exit 0' TERM INT

(
    # Neo4j converts unknown NEO4J_* variables to database configuration keys.
    export NEO4J_AUTH="neo4j/$NEO4J_PASSWORD"
    unset NEO4J_PASSWORD
    exec /startup/docker-entrypoint.sh neo4j
) &
db_pid=$!

(
    # Wait for authenticated Bolt and initialize the idempotent schema before serving.
    deadline=$((SECONDS + 120))
    until kettle-ops init >/dev/null; do
        if (( SECONDS >= deadline )); then
            echo "Neo4j initialization timed out. Check database logs and credentials." >&2
            exit 1
        fi
        sleep 2
    done
    exec kettle-ops-mcp --transport streamable-http --host 0.0.0.0
) &
mcp_pid=$!

wait -n "$db_pid" "$mcp_pid" || true
echo "A service exited unexpectedly. Stopping the container." >&2
exit 1
