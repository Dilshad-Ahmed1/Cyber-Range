#!/usr/bin/env bash
# Run a matched cybersecurity campaign (core scenario by default).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

select_python
if ! wants_help "$@"; then
    require_fmu
fi

args=(--scenario core --stop 120 --step 0.5 --onset 30)
log "Running campaign: ${args[*]} $*"
exec "$PY" -m experiments.run_cyber_campaign "${args[@]}" "$@"
