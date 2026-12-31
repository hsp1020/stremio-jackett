#!/usr/bin/env bash
# Local installation. Production uses the verified-image GitHub Actions workflow.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
docker compose -f docker-compose.yml up -d --build
printf '%s\n' "Prowlarr: http://127.0.0.1:9696" "Addon: http://127.0.0.1:3000/configure"
