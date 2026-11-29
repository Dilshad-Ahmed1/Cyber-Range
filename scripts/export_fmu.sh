#!/usr/bin/env bash
# Export the induction-motor FMU with OpenModelica (skips if it already exists).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

force=0
for arg in "$@"; do
    case "$arg" in
        -f|--force) force=1 ;;
        -h|--help)
            printf 'Usage: scripts/export_fmu.sh [--force]\n'
            printf '  --force  overwrite an existing FMU\n'
            exit 0
            ;;
        *) die "Unknown option: $arg (try --help)" ;;
    esac
done

if [[ -f "$FMU_PATH" && "$force" -eq 0 ]]; then
    log "FMU already exists: $FMU_PATH (pass --force to regenerate)"
    exit 0
fi

omc="${OMC:-}"
if [[ -z "$omc" && -n "${OPENMODELICAHOME:-}" && -x "${OPENMODELICAHOME}/bin/omc" ]]; then
    omc="${OPENMODELICAHOME}/bin/omc"
fi
if [[ -z "$omc" ]]; then
    omc="$(command -v omc || true)"
fi
[[ -n "$omc" ]] || die "OpenModelica 'omc' not found. Install OpenModelica 1.27.1 with MSL 4.1.0, set OPENMODELICAHOME, or set OMC=/path/to/omc."

select_python
args=(--omc "$omc")
[[ "$force" -eq 1 ]] && args+=(--overwrite)

log "Exporting FMU with $omc"
"$PY" scripts/export_induction_fmu.py "${args[@]}"
log "FMU written to $FMU_PATH"
