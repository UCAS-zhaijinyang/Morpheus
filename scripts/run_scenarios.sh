#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="${MORPHEUS_ROOT_DIR:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
PYTHON="${ROOT_DIR}/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="python"

exec "$PYTHON" "$ROOT_DIR/src/execute_horizon.py" \
    --recording "${MORPHEUS_RECORDING:-full}" --weeks "${MORPHEUS_PERIOD_WEEKS:-1}" \
    --cases "${MORPHEUS_CASES:-15}" "$@"
