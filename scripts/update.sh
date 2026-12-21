#!/bin/sh
# Invoke from cron or a Git hook, without changing the source repository.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
exec "$root/.venv/bin/kettle-ops" update --project "${1:?provide a project name}"
