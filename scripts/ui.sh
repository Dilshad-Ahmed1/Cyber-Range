#!/usr/bin/env bash
# Start the Streamlit cybersecurity monitor (default: http://127.0.0.1:8501).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

port="${STREAMLIT_PORT:-8501}"

select_python
log "Starting UI on http://127.0.0.1:$port"
exec "$PY" -m streamlit run ui/app.py --server.port "$port" "$@"
