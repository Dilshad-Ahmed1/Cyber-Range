#!/usr/bin/env bash
# Shared helpers for the Cyber-Range shell wrappers. Source this file.
# Do not execute it directly.

CYBER_RANGE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$CYBER_RANGE_ROOT" || exit 1

FMU_PATH="$CYBER_RANGE_ROOT/models/InductionMotorDigitalTwin18kW.fmu"

log() {
    printf '[cyber-range] %s\n' "$*"
}

die() {
    printf '[cyber-range] ERROR: %s\n' "$*" >&2
    exit 1
}

# Resolve the interpreter to use for project commands.
# PYTHON_BIN can override the interpreter; otherwise prefer .venv/bin/python.
select_python() {
    if [[ -n "${PYTHON_BIN:-}" ]]; then
        if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
            PY="$(command -v "$PYTHON_BIN")"
        elif [[ -x "$PYTHON_BIN" ]]; then
            PY="$PYTHON_BIN"
        else
            die "PYTHON_BIN is not executable: $PYTHON_BIN"
        fi
    elif [[ -x "$CYBER_RANGE_ROOT/.venv/bin/python" ]]; then
        PY="$CYBER_RANGE_ROOT/.venv/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        PY="$(command -v python3)"
        log "WARNING: .venv not found; using $PY. Run scripts/setup.sh to install dependencies."
    else
        die "No Python interpreter found. Run scripts/setup.sh or set PYTHON_BIN."
    fi
    require_python_312 "$PY"
    export PY
}

require_python_312() {
    local py="$1"
    local version
    if ! "$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
        version="$("$py" --version 2>&1 || true)"
        die "Python 3.12 or newer is required (found: $version)."
    fi
}

require_fmu() {
    [[ -f "$FMU_PATH" ]] || die "FMU not found: $FMU_PATH. Run scripts/export_fmu.sh first."
}

wants_help() {
    local arg
    for arg in "$@"; do
        [[ "$arg" == "-h" || "$arg" == "--help" ]] && return 0
    done
    return 1
}
