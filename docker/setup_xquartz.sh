#!/usr/bin/env bash
set -euo pipefail

echo "[setup_xquartz] Enabling indirect GLX and insecure GLX for XQuartz..."
defaults write org.xquartz.X11 enable_iglx -bool true
defaults write org.xquartz.X11 allow_insecure_glx -bool true
defaults write org.macosforge.xquartz.X11 enable_iglx -bool true
defaults write org.macosforge.xquartz.X11 allow_insecure_glx -bool true

echo "[setup_xquartz] Restarting XQuartz..."
killall XQuartz >/dev/null 2>&1 || true
open -a XQuartz

echo "[setup_xquartz] Waiting for XQuartz to finish launching..."
sleep 2

echo "[setup_xquartz] Allowing Docker containers to access the X server..."
xhost +127.0.0.1

restart_docker_desktop() {
  if [[ "${SETUP_XQUARTZ_SKIP_DOCKER_RESTART:-0}" == "1" ]]; then
    echo "[setup_xquartz] Skipping Docker restart as requested."
    return
  fi

  echo "[setup_xquartz] Restarting Docker Desktop (this may take a while)..."
  if command -v osascript >/dev/null 2>&1; then
    osascript -e 'tell application "Docker" to quit' >/dev/null 2>&1 || true
  fi
  if command -v killall >/dev/null 2>&1; then
    killall Docker >/dev/null 2>&1 || true
  fi

  sleep 2

  if command -v open >/dev/null 2>&1; then
    open -a Docker >/dev/null 2>&1 || true
  fi

  echo "[setup_xquartz] Waiting for Docker daemon to become available..."
  local attempts=0
  until docker system info >/dev/null 2>&1; do
    attempts=$((attempts + 1))
    if (( attempts > 60 )); then
      echo "[setup_xquartz] Docker took too long to respond. Please ensure Docker Desktop is running and rerun the script."
      exit 1
    fi
    sleep 2
  done
  echo "[setup_xquartz] Docker daemon is ready."
}

if ! command -v docker >/dev/null 2>&1; then
  echo "[setup_xquartz] docker CLI 未找到，请先安装 Docker Desktop。" >&2
  exit 1
fi

restart_docker_desktop

IMAGE_TAG="${1:-scubussinessai/sumo-local-client:1.0.1}"
PUBLISH_PORT="${SUMO_CLIENT_PUBLISH_PORT:-8111}"
HOST_PORT="${SUMO_CLIENT_HOST_PORT:-8111}"
CONTAINER_NAME="${SUMO_CLIENT_CONTAINER_NAME:-sumo-local-client}"

if [[ -n "${SUMO_CLIENT_DATA_DIR:-}" ]]; then
  HOST_DATA_DIR="${SUMO_CLIENT_DATA_DIR}"
else
  while [[ -z "${HOST_DATA_DIR:-}" ]]; do
    read -r -p "[setup_xquartz] 请输入用于挂载 /srv/sumo-data 的本地目录（例如 ${HOME}/sumo-data）: " HOST_DATA_DIR
    if [[ -z "${HOST_DATA_DIR}" ]]; then
      echo "[setup_xquartz] 挂载目录不能为空。挂载后可直接在宿主机查看配置与日志，请重新输入。"
    fi
  done
fi

echo "[setup_xquartz] Done configuring display. Continuing with Docker setup..."

echo "[setup_xquartz] Pulling image ${IMAGE_TAG}..."
docker pull "${IMAGE_TAG}"

echo "[setup_xquartz] Ensuring data directory ${HOST_DATA_DIR} exists..."
mkdir -p "${HOST_DATA_DIR}"

echo "[setup_xquartz] Stopping existing container (if any)..."
docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true

echo "[setup_xquartz] Starting container ${CONTAINER_NAME}..."
docker run -d --rm \
  --name "${CONTAINER_NAME}" \
  -p "${HOST_PORT}:${PUBLISH_PORT}" \
  -e DISPLAY=host.docker.internal:0 \
  -v "${HOST_DATA_DIR}":/srv/sumo-data \
  "${IMAGE_TAG}"

echo "[setup_xquartz] All set!"
echo "  - Container name : ${CONTAINER_NAME}"
echo "  - API endpoint   : http://127.0.0.1:${HOST_PORT}"
echo "  - Data directory : ${HOST_DATA_DIR}"
echo "If you restart XQuartz later, remember to run 'xhost +127.0.0.1' again."
