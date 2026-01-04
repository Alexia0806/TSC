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
FORCE_LOAD="${FORCE_LOAD:-0}"
CONTAINER_NAME="${CONTAINER_NAME:-multi-llm-compare}"
PORT="${PORT:-8014}"
CONTAINER_PORT="${CONTAINER_PORT:-8013}"
RUN_ARGS="${RUN_ARGS:-}"
HOST_OS="$(uname -s)"

HOST_DATA_DIR="${SUMO_CLIENT_DATA_DIR:-${ROOT_DIR}/.sumo-data}"
HOST_SCENARIOS_DIR="${SUMO_SCENARIOS_DIR:-${ROOT_DIR}/sumo-scenarios-main}"
SCENARIOS_READONLY="${SCENARIOS_READONLY:-0}"

AUTO_BENCHMARK="${AUTO_BENCHMARK:-1}"
AUTO_SELECT_TARGETS="${AUTO_SELECT_TARGETS:-1}"
BENCHMARK_SEEDS="${BENCHMARK_SEEDS:-0}"
BENCHMARK_RUN_ID="${BENCHMARK_RUN_ID:-}"
BENCHMARK_GUI="${BENCHMARK_GUI:-}"
BENCHMARK_SAVE_BY_SEED="${BENCHMARK_SAVE_BY_SEED:-0}"
BENCHMARK_SCENARIOS_PATH="${BENCHMARK_SCENARIOS_PATH:-/srv/sumo-data/config/scenarios.yaml}"
BENCHMARK_MODELS_PATH="${BENCHMARK_MODELS_PATH:-/srv/sumo-data/config/models.yaml}"
BENCHMARK_RUNS_ROOT="${BENCHMARK_RUNS_ROOT:-/srv/sumo-data/runs}"
BENCHMARK_PY="${BENCHMARK_PY:-/srv/client/.venv/bin/python}"
BENCHMARK_LOG_DIR="${BENCHMARK_LOG_DIR:-${HOST_DATA_DIR}/logs}"
BENCHMARK_LOG_FILE="${BENCHMARK_LOG_FILE:-}"
BENCHMARK_LOG_TO_FILE="${BENCHMARK_LOG_TO_FILE:-0}"
DOC_LOG_DIR="${DOC_LOG_DIR:-${ROOT_DIR}/docs/log}"
CONTAINER_DOC_LOG_DIR="${CONTAINER_DOC_LOG_DIR:-/srv/docs-log}"

if [[ -z "${BENCHMARK_GUI}" ]]; then
  # Default to headless to avoid common XQuartz/GLX errors on macOS.
  # If you need SUMO GUI, run with: BENCHMARK_GUI=1 ./publish.sh
  BENCHMARK_GUI="0"
fi

if [[ "${HOST_OS}" == "Darwin" ]]; then
  if [[ "${RUN_ARGS}" != *"SUMO_GUI="* ]]; then
    RUN_ARGS+=" -e SUMO_GUI=1"
  fi

  GUI_BACKEND="${GUI_BACKEND:-${SUMO_GUI_BACKEND:-}}"
  if [[ -z "${GUI_BACKEND}" ]]; then
    if [[ "${BENCHMARK_GUI}" == "1" ]]; then
      # On macOS, XQuartz+GLX is often unstable (花屏/GLXBadContext). Prefer VNC.
      GUI_BACKEND="vnc"
    else
      GUI_BACKEND="xquartz"
    fi
  fi

  if [[ "${GUI_BACKEND}" == "xquartz" ]]; then
    if [[ "${RUN}" == "1" && "${MACOS_XQUARTZ_CHECK:-1}" == "1" && "${BENCHMARK_GUI}" == "1" ]]; then
      if open -Ra XQuartz >/dev/null 2>&1; then
        enable_iglx="$(defaults read org.xquartz.X11 enable_iglx 2>/dev/null || true)"
        allow_insecure_glx="$(defaults read org.xquartz.X11 allow_insecure_glx 2>/dev/null || true)"
        nolisten_tcp="$(defaults read org.xquartz.X11 nolisten_tcp 2>/dev/null || true)"
        if [[ "${enable_iglx}" != "1" || "${allow_insecure_glx}" != "1" || "${nolisten_tcp}" == "1" ]]; then
          echo "[publish] XQuartz not configured for Docker GUI. Run once: bash docker/setup_xquartz.sh" >&2
        fi
        if ! (pgrep -x XQuartz >/dev/null 2>&1 || pgrep -x X11.bin >/dev/null 2>&1 || pgrep -x Xquartz >/dev/null 2>&1); then
          echo "[publish] XQuartz is not running. Start it: open -a XQuartz" >&2
        fi
      else
        echo "[publish] XQuartz not found. Install it, then run: bash docker/setup_xquartz.sh" >&2
      fi
    fi
    if [[ "${RUN_ARGS}" != *"DISPLAY="* ]]; then
      RUN_ARGS+=" -e DISPLAY=host.docker.internal:0"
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
  elif [[ "${GUI_BACKEND}" == "vnc" ]]; then
    VNC_PORT="${VNC_PORT:-5901}"
    VNC_RESOLUTION="${VNC_RESOLUTION:-1600x900}"
    if [[ "${RUN_ARGS}" != *"SUMO_GUI_BACKEND="* ]]; then
      RUN_ARGS+=" -e SUMO_GUI_BACKEND=vnc"
    fi
    if [[ "${RUN_ARGS}" != *"VNC_RESOLUTION="* ]]; then
      RUN_ARGS+=" -e VNC_RESOLUTION=${VNC_RESOLUTION}"
    fi
    if [[ -n "${VNC_PASSWORD:-}" && "${RUN_ARGS}" != *"VNC_PASSWORD="* ]]; then
      RUN_ARGS+=" -e VNC_PASSWORD=${VNC_PASSWORD}"
    fi
    if [[ "${RUN_ARGS}" != *":5900"* ]]; then
      RUN_ARGS+=" -p 127.0.0.1:${VNC_PORT}:5900"
    fi
  else
    echo "[publish] unknown GUI_BACKEND=${GUI_BACKEND} (expected: xquartz|vnc)" >&2
  fi
fi

need_load_builder="1"
need_load_base="1"
if [[ "${FORCE_LOAD}" != "1" ]]; then
  if docker image inspect "${BUILDER_IMAGE}" >/dev/null 2>&1; then
    need_load_builder="0"
  fi
  if docker image inspect "${BASE_IMAGE}" >/dev/null 2>&1; then
    need_load_base="0"
  fi
fi

if [[ "${need_load_builder}" == "0" && "${need_load_base}" == "0" ]]; then
  echo "[publish] base images already loaded; skipping docker load"
else
  if [[ "${need_load_builder}" == "1" ]]; then
    if [[ ! -f "${BUILDER_TAR}" ]]; then
      echo "[publish] missing builder image tar: ${BUILDER_TAR}" >&2
      exit 1
    fi
  fi
  if [[ "${need_load_base}" == "1" ]]; then
    if [[ ! -f "${BASE_TAR}" ]]; then
      echo "[publish] missing base image tar: ${BASE_TAR}" >&2
      exit 1
    fi
  fi

  echo "[publish] loading base images"
  if [[ "${need_load_builder}" == "1" ]]; then
    docker load -i "${BUILDER_TAR}"
  fi
  if [[ "${need_load_base}" == "1" ]]; then
    docker load -i "${BASE_TAR}"
  fi
fi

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
  mkdir -p "${DOC_LOG_DIR}"
  if [[ "${RUN_ARGS}" != *":${CONTAINER_DOC_LOG_DIR}"* ]]; then
    RUN_ARGS+=" -v ${DOC_LOG_DIR}:${CONTAINER_DOC_LOG_DIR}"
  fi
  if [[ "${RUN_ARGS}" != *"DEEPSIGNAL_METRICS_LOG_DIR="* ]]; then
    RUN_ARGS+=" -e DEEPSIGNAL_METRICS_LOG_DIR=${CONTAINER_DOC_LOG_DIR}"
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

  if [[ "${HOST_OS}" == "Darwin" && "${GUI_BACKEND:-}" == "vnc" ]]; then
    echo "[publish] VNC GUI: open vnc://127.0.0.1:${VNC_PORT:-5901} (macOS: Finder -> Go -> Connect to Server)"
  fi

  if [[ "${AUTO_BENCHMARK}" == "1" ]]; then
    if [[ "${DETACH}" != "1" ]]; then
      echo "[publish] AUTO_BENCHMARK requires DETACH=1; skipping benchmark" >&2
    else
      if [[ -z "${BENCHMARK_RUN_ID}" ]]; then
        BENCHMARK_RUN_ID="benchmark_$(date -u +%Y%m%dT%H%M%SZ)"
      fi
      echo "[publish] auto benchmark: run_id=${BENCHMARK_RUN_ID} seeds=${BENCHMARK_SEEDS} gui=${BENCHMARK_GUI}"
      if [[ "${BENCHMARK_LOG_TO_FILE}" == "1" ]]; then
        if [[ -z "${BENCHMARK_LOG_FILE}" ]]; then
          BENCHMARK_LOG_FILE="${BENCHMARK_LOG_DIR}/${BENCHMARK_RUN_ID}.log"
        fi
        mkdir -p "${BENCHMARK_LOG_DIR}"
        echo "[publish] auto benchmark log: ${BENCHMARK_LOG_FILE}"
      else
        echo "[publish] auto benchmark log: (disabled; set BENCHMARK_LOG_TO_FILE=1 to enable)"
      fi

      # Wait for container to be ready and config files to exist.
      for _ in {1..60}; do
        if docker exec -i "${CONTAINER_NAME}" test -f "${BENCHMARK_SCENARIOS_PATH}" >/dev/null 2>&1; then
          break
        fi
        sleep 1
      done

      if [[ "${AUTO_SELECT_TARGETS}" == "1" ]]; then
        needs_select="$(
          docker exec -i "${CONTAINER_NAME}" "${BENCHMARK_PY}" - "${BENCHMARK_SCENARIOS_PATH}" <<'PY'
import sys
from pathlib import Path

import yaml

p = Path(sys.argv[1])
data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
for s in data.get("scenarios") or []:
    tls = s.get("tls_targets") or []
    if len(tls) == 0:
        print("1")
        break
else:
    print("0")
PY
        )"
        if [[ "${needs_select}" == "1" ]]; then
          echo "[publish] tls_targets missing; running select_targets"
          if [[ "${BENCHMARK_LOG_TO_FILE}" == "1" ]]; then
            docker exec -i "${CONTAINER_NAME}" "${BENCHMARK_PY}" -m deepsignal.cli select_targets --scenarios "${BENCHMARK_SCENARIOS_PATH}" 2>&1 | tee -a "${BENCHMARK_LOG_FILE}"
          else
            docker exec -i "${CONTAINER_NAME}" "${BENCHMARK_PY}" -m deepsignal.cli select_targets --scenarios "${BENCHMARK_SCENARIOS_PATH}" 2>&1
          fi
        fi
      fi

      bench_args=(
        --scenarios "${BENCHMARK_SCENARIOS_PATH}"
        --models "${BENCHMARK_MODELS_PATH}"
        --runs-root "${BENCHMARK_RUNS_ROOT}"
        --seeds "${BENCHMARK_SEEDS}"
        --run-id "${BENCHMARK_RUN_ID}"
      )
      if [[ "${BENCHMARK_GUI}" == "1" ]]; then
        bench_args+=(--gui)
      fi
      if [[ "${BENCHMARK_SAVE_BY_SEED}" == "1" ]]; then
        bench_args+=(--save-by-seed)
      fi

      if [[ "${BENCHMARK_LOG_TO_FILE}" == "1" ]]; then
        docker exec -i "${CONTAINER_NAME}" "${BENCHMARK_PY}" -m deepsignal.cli run_benchmark "${bench_args[@]}" 2>&1 | tee -a "${BENCHMARK_LOG_FILE}"
      else
        docker exec -i "${CONTAINER_NAME}" "${BENCHMARK_PY}" -m deepsignal.cli run_benchmark "${bench_args[@]}" 2>&1
      fi
      echo "[publish] benchmark metrics (host): ${HOST_DATA_DIR}/runs/${BENCHMARK_RUN_ID}/metrics"
    fi
  fi
fi

echo "[publish] done: ${IMAGE_NAME}:${IMAGE_TAG}"
