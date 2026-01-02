#!/usr/bin/env bash
set -euo pipefail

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

cd "${APP_HOME:-/srv/client}"

if [[ $# -gt 0 ]]; then
  exec "$@"
fi

exec /usr/local/bin/sumo-center
