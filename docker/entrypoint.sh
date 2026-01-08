#!/usr/bin/env bash
set -euo pipefail

APP_HOME="${APP_HOME:-/srv/client}"
SUMO_DATA_DIR="${SUMO_CLIENT_BASE_DIR:-/srv/sumo-data}"
SUMO_CONFIG_DIR="${SUMO_DATA_DIR}/config"
SUMO_LOG_DIR="${SUMO_CLIENT_LOGS_DIR:-${SUMO_DATA_DIR}/logs}"

start_vnc_backend() {
  local display="${VNC_DISPLAY:-:99}"
  local resolution="${VNC_RESOLUTION:-1600x900}"
  local depth="${VNC_DEPTH:-24}"
  local vnc_port="${VNC_PORT:-5900}"
  local vnc_log_dir="${VNC_LOG_DIR:-/tmp/sumo-vnc}"

  mkdir -p "${vnc_log_dir}"

  export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"
  export LIBGL_DRI3_DISABLE="${LIBGL_DRI3_DISABLE:-1}"
  export GALLIUM_DRIVER="${GALLIUM_DRIVER:-llvmpipe}"

  if ! command -v Xvfb >/dev/null 2>&1; then
    echo "[SUMO MCP] VNC backend requested but Xvfb is not installed." >&2
    return 1
  fi
  if ! command -v x11vnc >/dev/null 2>&1; then
    echo "[SUMO MCP] VNC backend requested but x11vnc is not installed." >&2
    return 1
  fi

  export DISPLAY="${display}"

  echo "[SUMO MCP] Starting virtual X display ${display} (${resolution}x${depth})"
  Xvfb "${display}" -screen 0 "${resolution}x${depth}" -ac -nolisten tcp +extension GLX +render -noreset \
    >"${vnc_log_dir}/xvfb.log" 2>&1 &

  for _ in {1..50}; do
    if xdpyinfo -display "${display}" >/dev/null 2>&1; then
      break
    fi
    sleep 0.1
  done
  if ! xdpyinfo -display "${display}" >/dev/null 2>&1; then
    echo "[SUMO MCP] Xvfb failed to start; see ${vnc_log_dir}/xvfb.log" >&2
    return 1
  fi

  if command -v fluxbox >/dev/null 2>&1; then
    fluxbox -display "${display}" >"${vnc_log_dir}/fluxbox.log" 2>&1 &
  fi

  local auth_args=()
  if [[ -n "${VNC_PASSWORD:-}" ]]; then
    local passfile="/tmp/x11vnc.pass"
    x11vnc -storepasswd "${VNC_PASSWORD}" "${passfile}" >/dev/null 2>&1
    chmod 600 "${passfile}" || true
    auth_args+=("-rfbauth" "${passfile}")
    echo "[SUMO MCP] Starting x11vnc on port ${vnc_port} (password enabled)"
  else
    auth_args+=("-nopw")
    echo "[SUMO MCP] Starting x11vnc on port ${vnc_port} (no password)"
  fi

  x11vnc \
    -display "${display}" \
    -rfbport "${vnc_port}" \
    -forever \
    -shared \
    -noxdamage \
    -xkb \
    -repeat \
    -o "${vnc_log_dir}/x11vnc.log" \
    "${auth_args[@]}" \
    >/dev/null 2>&1 &
}

# GUI backend selection:
# - vnc: start Xvfb + x11vnc inside container and set DISPLAY accordingly (recommended on macOS to avoid XQuartz GLX issues).
# - (default): use DISPLAY from env or try host.docker.internal:0.
if [[ "${SUMO_GUI_BACKEND:-}" == "vnc" ]]; then
  start_vnc_backend
else
  # Attempt to provide a sensible default DISPLAY on macOS/Windows Docker Desktop.
  if [[ -z "${DISPLAY:-}" ]]; then
    if getent hosts host.docker.internal >/dev/null 2>&1; then
      export DISPLAY="host.docker.internal:0"
    elif [[ -n "${HOST_DISPLAY:-}" ]]; then
      export DISPLAY="${HOST_DISPLAY}"
    fi
  fi
fi

if [[ -n "${DISPLAY:-}" ]]; then
  echo "[SUMO MCP] Using DISPLAY=${DISPLAY}"
else
  echo "[SUMO MCP] DISPLAY not set. SUMO GUI may not appear. Set DISPLAY env or map X11."
fi

mkdir -p "${SUMO_CONFIG_DIR}" "${SUMO_DATA_DIR}/runs" "${SUMO_LOG_DIR}"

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

# Auto-start SUMO GUI if enabled
if [[ "${SUMO_AUTO_START_GUI:-0}" == "1" && -n "${DISPLAY:-}" ]]; then
  SUMO_CONFIG="${SUMO_CONFIG_FILE:-/srv/client/config/osm.sumocfg}"
  if [[ -f "${SUMO_CONFIG}" ]]; then
    echo "[SUMO MCP] Auto-starting SUMO GUI with config: ${SUMO_CONFIG}"
    sumo-gui -c "${SUMO_CONFIG}" >/tmp/sumo-gui.log 2>&1 &
    sleep 2
  else
    echo "[SUMO MCP] Warning: SUMO config not found: ${SUMO_CONFIG}" >&2
  fi
fi

if [[ $# -gt 0 ]]; then
  exec "$@"
fi

exec /usr/local/bin/sumo-center
