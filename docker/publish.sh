#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCKER_DIR="${ROOT_DIR}/docker"

BUILDER_TAR="${BUILDER_TAR:-${DOCKER_DIR}/scubussinessai_sumo-local-client-builder_1.0.1.tar}"
BASE_TAR="${BASE_TAR:-${DOCKER_DIR}/scubussinessai_sumo-local-client-base_1.0.1.tar}"

BUILDER_IMAGE="${BUILDER_IMAGE:-scubussinessai/sumo-local-client-builder:1.0.1}"
BASE_IMAGE="${BASE_IMAGE:-scubussinessai/sumo-local-client-base:1.0.1}"

IMAGE_NAME="${IMAGE_NAME:-sumo-test}"
IMAGE_TAG="${IMAGE_TAG:-local}"
PUSH="${PUSH:-0}"
SAVE_TAR="${SAVE_TAR:-}"
RUN="${RUN:-1}"
DETACH="${DETACH:-1}"
AUTO_REMOVE="${AUTO_REMOVE:-0}"
STOP_EXISTING="${STOP_EXISTING:-1}"
CONTAINER_NAME="${CONTAINER_NAME:-${IMAGE_NAME//\//-}-${IMAGE_TAG}}"
PORT="${PORT:-8013}"
CONTAINER_PORT="${CONTAINER_PORT:-8013}"
RUN_ARGS="${RUN_ARGS:-}"
HOST_OS="$(uname -s)"

HOST_DATA_DIR="${SUMO_CLIENT_DATA_DIR:-${ROOT_DIR}/.sumo-data}"
HOST_SCENARIOS_DIR="${SUMO_SCENARIOS_DIR:-${ROOT_DIR}/sumo-scenarios-main}"
SCENARIOS_READONLY="${SCENARIOS_READONLY:-0}"

if [[ "${HOST_OS}" == "Darwin" ]]; then
  if [[ "${RUN}" == "1" && "${MACOS_XQUARTZ_CHECK:-1}" == "1" ]]; then
    if open -Ra XQuartz >/dev/null 2>&1; then
      enable_iglx="$(defaults read org.xquartz.X11 enable_iglx 2>/dev/null || true)"
      allow_insecure_glx="$(defaults read org.xquartz.X11 allow_insecure_glx 2>/dev/null || true)"
      nolisten_tcp="$(defaults read org.xquartz.X11 nolisten_tcp 2>/dev/null || true)"
      if [[ "${enable_iglx}" != "1" || "${allow_insecure_glx}" != "1" || "${nolisten_tcp}" == "1" ]]; then
        echo "[publish] XQuartz not configured for Docker GUI. Run once: bash docker/setup_xquartz.sh" >&2
      fi
      if ! pgrep -x XQuartz >/dev/null 2>&1; then
        echo "[publish] XQuartz is not running. Start it: open -a XQuartz" >&2
      fi
    else
      echo "[publish] XQuartz not found. Install it, then run: bash docker/setup_xquartz.sh" >&2
    fi
  fi
  if [[ "${RUN_ARGS}" != *"DISPLAY="* ]]; then
    RUN_ARGS+=" -e DISPLAY=host.docker.internal:0"
  fi
  if [[ "${RUN_ARGS}" != *"SUMO_GUI="* ]]; then
    RUN_ARGS+=" -e SUMO_GUI=1"
  fi
  if [[ "${RUN_ARGS}" != *"QT_X11_NO_MITSHM"* ]]; then
    RUN_ARGS+=" -e QT_X11_NO_MITSHM=1"
  fi
  if [[ "${RUN_ARGS}" != *"LIBGL_ALWAYS_INDIRECT"* ]]; then
    RUN_ARGS+=" -e LIBGL_ALWAYS_INDIRECT=1"
  fi
  if [[ "${RUN_ARGS}" != *"LIBGL_ALWAYS_SOFTWARE"* ]]; then
    RUN_ARGS+=" -e LIBGL_ALWAYS_SOFTWARE=1"
  fi
  if [[ "${RUN_ARGS}" != *"LIBGL_DRI3_DISABLE"* ]]; then
    RUN_ARGS+=" -e LIBGL_DRI3_DISABLE=1"
  fi
  if [[ "${RUN_ARGS}" != *"GALLIUM_DRIVER"* ]]; then
    RUN_ARGS+=" -e GALLIUM_DRIVER=llvmpipe"
  fi
  if [[ "${RUN_ARGS}" != *"MESA_GL_VERSION_OVERRIDE"* ]]; then
    RUN_ARGS+=" -e MESA_GL_VERSION_OVERRIDE=1.4"
  fi
  if [[ "${RUN_ARGS}" != *"MESA_GLSL_VERSION_OVERRIDE"* ]]; then
    RUN_ARGS+=" -e MESA_GLSL_VERSION_OVERRIDE=110"
  fi
fi

if [[ ! -f "${BUILDER_TAR}" ]]; then
  echo "[publish] missing builder image tar: ${BUILDER_TAR}" >&2
  exit 1
fi
if [[ ! -f "${BASE_TAR}" ]]; then
  echo "[publish] missing base image tar: ${BASE_TAR}" >&2
  exit 1
fi

echo "[publish] loading base images"
docker load -i "${BUILDER_TAR}"
docker load -i "${BASE_TAR}"

echo "[publish] building ${IMAGE_NAME}:${IMAGE_TAG}"
docker build \
  -f "${DOCKER_DIR}/Dockerfile" \
  --build-arg "BUILDER_IMAGE=${BUILDER_IMAGE}" \
  --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
  -t "${IMAGE_NAME}:${IMAGE_TAG}" \
  "${ROOT_DIR}"

if [[ "${PUSH}" == "1" ]]; then
  echo "[publish] pushing ${IMAGE_NAME}:${IMAGE_TAG}"
  docker push "${IMAGE_NAME}:${IMAGE_TAG}"
fi

if [[ -n "${SAVE_TAR}" ]]; then
  echo "[publish] saving to ${SAVE_TAR}"
  docker save -o "${SAVE_TAR}" "${IMAGE_NAME}:${IMAGE_TAG}"
fi

if [[ "${RUN}" == "1" ]]; then
  mkdir -p "${HOST_DATA_DIR}/config" "${HOST_DATA_DIR}/runs" "${HOST_DATA_DIR}/logs"
  if [[ "${RUN_ARGS}" != *":/srv/sumo-data"* ]]; then
    RUN_ARGS+=" -v ${HOST_DATA_DIR}:/srv/sumo-data"
  fi
  if [[ -d "${HOST_SCENARIOS_DIR}" && "${RUN_ARGS}" != *":/srv/client/sumo-scenarios-main"* ]]; then
    scenario_mount="${HOST_SCENARIOS_DIR}:/srv/client/sumo-scenarios-main"
    if [[ "${SCENARIOS_READONLY}" == "1" ]]; then
      scenario_mount="${scenario_mount}:ro"
    fi
    RUN_ARGS+=" -v ${scenario_mount}"
  fi

  existing="$(docker ps -a --filter "name=^/${CONTAINER_NAME}$" --format '{{.Names}}')"
  if [[ -n "${existing}" && "${STOP_EXISTING}" == "1" ]]; then
    echo "[publish] removing existing container ${CONTAINER_NAME}"
    docker rm -f "${CONTAINER_NAME}"
  fi

  run_flags=()
  if [[ "${DETACH}" == "1" ]]; then
    run_flags+=("-d")
  fi
  if [[ "${AUTO_REMOVE}" == "1" ]]; then
    run_flags+=("--rm")
  fi

  echo "[publish] running ${IMAGE_NAME}:${IMAGE_TAG} as ${CONTAINER_NAME} on ${PORT}:${CONTAINER_PORT}"
  # shellcheck disable=SC2086
  docker run \
    "${run_flags[@]}" \
    --name "${CONTAINER_NAME}" \
    -p "${PORT}:${CONTAINER_PORT}" \
    ${RUN_ARGS} \
    "${IMAGE_NAME}:${IMAGE_TAG}"
fi

echo "[publish] done: ${IMAGE_NAME}:${IMAGE_TAG}"
