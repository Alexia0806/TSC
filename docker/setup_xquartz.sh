#!/usr/bin/env bash
set -euo pipefail

HOST_OS="$(uname -s)"
if [[ "${HOST_OS}" != "Darwin" ]]; then
  echo "[setup_xquartz] This script is for macOS (XQuartz) only; skipping." >&2
  exit 0
fi

if ! command -v open >/dev/null 2>&1; then
  echo "[setup_xquartz] macOS 'open' command not found." >&2
  exit 1
fi

if ! open -Ra XQuartz >/dev/null 2>&1; then
  echo "[setup_xquartz] XQuartz not found. Install it from https://www.xquartz.org then rerun this script." >&2
  exit 1
fi

echo "[setup_xquartz] Configuring XQuartz for Docker GUI (indirect GLX + allow network clients)..."
for domain in org.xquartz.X11 org.macosforge.xquartz.X11; do
  defaults write "${domain}" enable_iglx -bool true
  defaults write "${domain}" allow_insecure_glx -bool true
  defaults write "${domain}" nolisten_tcp -bool false
done

if [[ "${SETUP_XQUARTZ_RESTART:-1}" == "1" ]]; then
  echo "[setup_xquartz] Restarting XQuartz..."
  killall XQuartz >/dev/null 2>&1 || true
fi
if [[ "${SETUP_XQUARTZ_LAUNCH:-1}" == "1" ]]; then
  echo "[setup_xquartz] Launching XQuartz..."
  open -a XQuartz >/dev/null 2>&1 || true
  sleep 2
fi

xhost_bin="$(command -v xhost || true)"
if [[ -z "${xhost_bin}" && -x /opt/X11/bin/xhost ]]; then
  xhost_bin="/opt/X11/bin/xhost"
fi
if [[ -n "${xhost_bin}" ]]; then
  echo "[setup_xquartz] Allowing local clients to access XQuartz (required by Docker)..."
  DISPLAY="${DISPLAY:-:0}" "${xhost_bin}" +127.0.0.1 >/dev/null 2>&1 || \
    echo "[setup_xquartz] Warning: xhost failed. Open XQuartz and run: xhost +127.0.0.1" >&2
else
  echo "[setup_xquartz] xhost not found. Ensure XQuartz is installed and restart your terminal." >&2
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[setup_xquartz] docker CLI not found. Install Docker Desktop before running ./docker/publish.sh" >&2
fi

echo "[setup_xquartz] Done."
echo "Next: run ./docker/publish.sh"
echo "Note: if you restart XQuartz later, rerun: xhost +127.0.0.1"
