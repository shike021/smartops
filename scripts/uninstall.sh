#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"

cd "$COMPOSE_DIR"
docker compose down
echo "SmartOps services stopped. Volumes are preserved; remove postgres-data manually if needed."

