#!/usr/bin/env bash
# Validate the active FMU against the MSL nominal benchmark.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

select_python
if ! wants_help "$@"; then
    require_fmu
fi
exec "$PY" scripts/validate_induction_motor_nominal.py "$@"
