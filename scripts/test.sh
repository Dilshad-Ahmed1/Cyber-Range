#!/usr/bin/env bash
# Run the test suite. Extra arguments are passed to pytest.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

select_python
if (( $# )); then
    exec "$PY" -m pytest "$@"
fi
exec "$PY" -m pytest -q
