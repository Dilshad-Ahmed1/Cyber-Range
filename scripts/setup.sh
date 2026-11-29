#!/usr/bin/env bash
# Create/refresh the local virtual environment and install pinned dependencies.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

base_python="${PYTHON_BIN:-}"
if [[ -z "$base_python" ]]; then
    base_python="$(command -v python3 || true)"
fi
[[ -n "$base_python" ]] || die "python3 not found; set PYTHON_BIN to a Python 3.12+ interpreter."
require_python_312 "$base_python"

venv_python="$CYBER_RANGE_ROOT/.venv/bin/python"
if [[ ! -x "$venv_python" ]]; then
    log "Creating .venv with $base_python"
    if ! "$base_python" -m venv "$CYBER_RANGE_ROOT/.venv"; then
        die "Could not create the virtual environment. On Debian/Ubuntu install python3-venv first."
    fi
else
    log "Reusing existing .venv"
fi

log "Upgrading pip"
"$venv_python" -m pip install --upgrade pip
log "Installing requirements.txt"
"$venv_python" -m pip install -r "$CYBER_RANGE_ROOT/requirements.txt"

log "Setup complete. Next: scripts/export_fmu.sh (requires OpenModelica), then scripts/start.sh"
