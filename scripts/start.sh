#!/usr/bin/env bash
# Start the simulation API and Streamlit UI together; Ctrl-C stops both.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

host="${CYBER_RANGE_HOST:-127.0.0.1}"
port="${CYBER_RANGE_PORT:-8000}"
ui_port="${STREAMLIT_PORT:-8501}"
log_dir="$CYBER_RANGE_ROOT/results/logs"
server_pid=""
ui_pid=""

cleanup() {
    trap - EXIT INT TERM
    local pid
    for pid in "$ui_pid" "$server_pid"; do
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    done
}
trap cleanup EXIT INT TERM

# An exited background job stays a zombie until wait, so check process state too.
service_running() {
    local pid="$1"
    [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null &&
        [[ "$(ps -o stat= -p "$pid" 2>/dev/null || true)" != *Z* ]]
}

select_python
mkdir -p "$log_dir"

if [[ ! -f "$FMU_PATH" ]]; then
    log "WARNING: FMU missing ($FMU_PATH). Run scripts/export_fmu.sh before starting trials."
fi

if "$PY" - "$host" "$port" <<'PYCODE'
import socket
import sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    with socket.create_connection((host, port), timeout=0.3):
        pass
except OSError:
    raise SystemExit(1)  # nothing listening: port is free
raise SystemExit(0)  # connection succeeded: port is busy
PYCODE
then
    die "Port $host:$port is already in use. Stop that service or set CYBER_RANGE_PORT (and update the server URL in the UI)."
fi

log "Starting simulation API on http://$host:$port"
"$PY" -m server.live_server --host "$host" --port "$port" >"$log_dir/live_server.log" 2>&1 &
server_pid=$!

ready=0
for _ in $(seq 1 60); do
    if ! service_running "$server_pid"; then
        die "API exited during startup. See $log_dir/live_server.log"
    fi
    if "$PY" - "$host" "$port" <<'PYCODE'
import json
import sys
import urllib.request
url = f"http://{sys.argv[1]}:{sys.argv[2]}/health"
try:
    with urllib.request.urlopen(url, timeout=1) as response:
        payload = json.load(response)
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if isinstance(payload, dict) else 1)
PYCODE
    then
        ready=1
        break
    fi
    sleep 0.25
done
[[ "$ready" -eq 1 ]] || die "API did not become healthy within 15 seconds. See $log_dir/live_server.log"

log "Starting UI on http://127.0.0.1:$ui_port"
"$PY" -m streamlit run ui/app.py --server.port "$ui_port" >"$log_dir/streamlit.log" 2>&1 &
ui_pid=$!

log "Live monitor ready."
log "Open http://127.0.0.1:$ui_port and set Simulation server URL to http://$host:$port"
if [[ -n "${CYBER_RANGE_API_TOKEN:-}" ]]; then
    log "Enter the API bearer token in the UI (same value as CYBER_RANGE_API_TOKEN)."
fi
log "Logs: $log_dir/live_server.log, $log_dir/streamlit.log"
log "Press Ctrl-C to stop both services."

while service_running "$server_pid" && service_running "$ui_pid"; do
    sleep 1
done

log "A service stopped; shutting down both."
