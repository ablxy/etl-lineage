#!/bin/sh
# Start the combined container from any working directory, then sync the requested projects.
set -eu
cd "$(dirname "$0")/.."
if [ ! -e .env ] && [ -z "${NEO4J_PASSWORD:-}" ]; then
    password=$(openssl rand -hex 24)
    (umask 077; set -C; printf 'NEO4J_PASSWORD=%s\n' "$password" > .env)
    unset password
fi

docker compose up -d --build --wait --wait-timeout 150
for project in "$@"; do
    docker compose exec -T mcp kettle-ops update --project "$project"
done
docker compose ps
