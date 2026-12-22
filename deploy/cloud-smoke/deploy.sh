#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd -W)
DOCKER=${DOCKER:-"/c/Program Files/Docker/Docker/resources/bin/docker.exe"}
PROXY_ARGS=()
if [[ -n "${RAILWAY_PROXY:-}" ]]; then
  PROXY_ARGS=(-e "HTTPS_PROXY=$RAILWAY_PROXY" -e "HTTP_PROXY=$RAILWAY_PROXY")
fi

MSYS_NO_PATHCONV=1 "$DOCKER" run --rm \
  -e HOME=/work/.tools/railway-docker-home \
  "${PROXY_ARGS[@]}" \
  -v "$ROOT:/work" \
  -w /work/deploy/cloud-smoke \
  python:3.12-slim-bookworm \
  /work/.tools/railway-linux-bin/railway up --detach --yes --json "$@"
