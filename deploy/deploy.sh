#!/bin/sh
# Starts this version, or updates to it.
# Usage: deploy/deploy.sh [--monitoring]              builds the image here
#        IMAGE=ghcr.io/… deploy/deploy.sh [--monitoring]   uses an image built by GitHub
set -eu
cd "$(dirname "$0")/.."
[ -s deploy/secrets/domain ] || { echo "Run deploy/setup.sh first." >&2; exit 1; }
if command -v docker >/dev/null 2>&1; then engine=docker; else engine=podman; fi
[ "${1:-}" = "--monitoring" ] && export COMPOSE_PROFILES=monitoring
if [ -n "${IMAGE:-}" ]; then
  export IMAGE # An image that GitHub built and tested, such as ghcr.io/owner/name:sha-1234567.
  $engine compose pull api
else
  export IMAGE="sql-guardian:$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
  $engine compose build api
fi
if [ -n "$($engine compose ps -q db 2>/dev/null)" ]; then
  $engine compose exec -T backup /backup.sh once # So a bad migration can be undone.
fi
$engine compose up -d --wait --remove-orphans
echo "Running $IMAGE at $(cat deploy/secrets/public_url)"
