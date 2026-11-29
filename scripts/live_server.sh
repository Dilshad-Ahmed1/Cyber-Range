#!/usr/bin/env bash
# Start the live simulation API (default: http://127.0.0.1:8000).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

host="${CYBER_RANGE_HOST:-127.0.0.1}"
port="${CYBER_RANGE_PORT:-8000}"

select_python
log "Starting simulation API on http://$host:$port"
exec "$PY" -m server.live_server --host "$host" --port "$port" "$@"
