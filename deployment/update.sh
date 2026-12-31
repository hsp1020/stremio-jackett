#!/usr/bin/env bash
# Local installation only; production updates are managed by GitHub Actions.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
docker compose -f docker-compose.yml pull prowlarr
docker compose -f docker-compose.yml up -d --build
