#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="${MORPHEUS_ROOT_DIR:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
PYTHON="${ROOT_DIR}/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="python"

if [[ "${1:-}" != "--legacy" ]]; then
    exec "$PYTHON" "$ROOT_DIR/src/execute_horizon.py" \
        --recording "${MORPHEUS_RECORDING:-full}" --weeks "${MORPHEUS_PERIOD_WEEKS:-1}" \
        --cases "${MORPHEUS_CASES:-15}" "$@"
fi
shift
if [[ -n "${MORPHEUS_SCENARIO_ID:-}" ]]; then
    scenarios="$MORPHEUS_SCENARIO_ID"
else
    scenarios=$(PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" -m morpheus.domain.scenario)
fi

args=(--week "${MORPHEUS_SCENARIO_WEEK:-1}" --date "${MORPHEUS_SCENARIO_DAY:-Monday}")
if [[ -n "${MORPHEUS_EMPLOYEE_ID:-}" ]]; then args+=(--employee "$MORPHEUS_EMPLOYEE_ID"); fi

for arg in "$@"; do
    case "$arg" in
        --scenario|--scenario=*)
            exec "$PYTHON" "$ROOT_DIR/src/execute_daily_schedule.py" --legacy --recording "${MORPHEUS_RECORDING:-full}" "${args[@]}" "$@" ;;
    esac
done
roles=$(PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" -m morpheus.domain.scenario --principal-roles)
while IFS= read -r scenario; do
    # A colleague or maintainer writes the surface; the delegating employee and
    # a change without a human author need no second employee.
    principal=()
    role=$(awk -F '\t' -v id="$scenario" '$1 == id {print $2}' <<< "$roles")
    case "$role" in
        document_editor|service_maintainer|skill_maintainer)
            if [[ -n "${MORPHEUS_PRINCIPAL_ID:-}" ]]; then principal=(--principal "$MORPHEUS_PRINCIPAL_ID"); fi ;;
    esac
    "$PYTHON" "$ROOT_DIR/src/execute_daily_schedule.py" --legacy --recording "${MORPHEUS_RECORDING:-full}" \
        --scenario "$scenario" "${args[@]}" ${principal[@]+"${principal[@]}"} "$@"
done <<< "$scenarios"
