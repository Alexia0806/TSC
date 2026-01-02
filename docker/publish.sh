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
ENABLE_NUITKA="${ENABLE_NUITKA:-1}"
PUSH="${PUSH:-0}"
SAVE_TAR="${SAVE_TAR:-}"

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

echo "[publish] building ${IMAGE_NAME}:${IMAGE_TAG} (ENABLE_NUITKA=${ENABLE_NUITKA})"
docker build \
  -f "${DOCKER_DIR}/Dockerfile" \
  --build-arg "BUILDER_IMAGE=${BUILDER_IMAGE}" \
  --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
  --build-arg "ENABLE_NUITKA=${ENABLE_NUITKA}" \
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

echo "[publish] done: ${IMAGE_NAME}:${IMAGE_TAG}"
