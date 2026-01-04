#!/usr/bin/env bash
set -euo pipefail

APP_HOME="${APP_HOME:-/srv/client}"
SUMO_DATA_DIR="${SUMO_CLIENT_BASE_DIR:-/srv/sumo-data}"
SUMO_CONFIG_DIR="${SUMO_DATA_DIR}/config"

# Attempt to provide a sensible default DISPLAY on macOS/Windows Docker Desktop.
if [[ -z "${DISPLAY:-}" ]]; then
  if getent hosts host.docker.internal >/dev/null 2>&1; then
    export DISPLAY="host.docker.internal:0"
  elif [[ -n "${HOST_DISPLAY:-}" ]]; then
    export DISPLAY="${HOST_DISPLAY}"
  fi
fi

if [[ -n "${DISPLAY:-}" ]]; then
  echo "[SUMO MCP] Using DISPLAY=${DISPLAY}"
else
  echo "[SUMO MCP] DISPLAY not set. SUMO GUI may not appear. Set DISPLAY env or map X11."
fi

mkdir -p "${SUMO_CONFIG_DIR}" "${SUMO_DATA_DIR}/runs" "${SUMO_DATA_DIR}/logs"

copy_if_missing() {
  local src="$1"
  local dst="$2"
  if [[ -f "${dst}" ]]; then
    return 0
  fi
  if [[ -f "${src}" ]]; then
    cp "${src}" "${dst}"
  fi
}

copy_if_missing "${APP_HOME}/scenarios.yaml" "${SUMO_CONFIG_DIR}/scenarios.yaml"
copy_if_missing "${APP_HOME}/models.yaml" "${SUMO_CONFIG_DIR}/models.yaml"

export DEEPSIGNAL_SCENARIOS_CONFIG="${DEEPSIGNAL_SCENARIOS_CONFIG:-${SUMO_CONFIG_DIR}/scenarios.yaml}"
export DEEPSIGNAL_MODELS_CONFIG="${DEEPSIGNAL_MODELS_CONFIG:-${SUMO_CONFIG_DIR}/models.yaml}"
export DEEPSIGNAL_RUNS_ROOT="${DEEPSIGNAL_RUNS_ROOT:-${SUMO_DATA_DIR}/runs}"

cd "${APP_HOME}"

if [[ $# -gt 0 ]]; then
  exec "$@"
fi

exec /usr/local/bin/sumo-center
