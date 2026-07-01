#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"
ENV_FILE="$COMPOSE_DIR/.env"

if [ ! -f "$ENV_FILE" ]; then
  cp "$COMPOSE_DIR/.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE"
fi

if [ "${SMARTOPS_LICENSE_KEY:-}" = "" ]; then
  echo "Enter license key in $ENV_FILE as SMARTOPS_LICENSE_KEY before production use."
fi

echo "Starting SmartOps online Docker Compose install with license key activation path."
cd "$COMPOSE_DIR"
docker compose --env-file "$ENV_FILE" up -d --build
echo "SmartOps services are starting. Center: http://localhost:${CENTER_FRONTEND_PORT:-3000}"

