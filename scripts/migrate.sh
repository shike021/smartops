#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"
ENV_FILE="$COMPOSE_DIR/.env"

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE. Run scripts/install.sh first or copy deploy/docker-compose/.env.example." >&2
  exit 1
fi

cd "$COMPOSE_DIR"
docker compose --env-file "$ENV_FILE" stop center-worker center-scheduler
docker compose --env-file "$ENV_FILE" run --rm center-backend python -c "from center.backend.app.db.session import engine, initialize_database; initialize_database(engine)"
docker compose --env-file "$ENV_FILE" run --rm cloud-backend python -c "from cloud.backend.app.db.session import engine, initialize_database; initialize_database(engine)"
docker compose --env-file "$ENV_FILE" run --rm center-backend python -c "from scripts.migrate_secrets import migrate_legacy_secrets; print(migrate_legacy_secrets())"
docker compose --env-file "$ENV_FILE" up -d center-worker center-scheduler
echo "SmartOps database migration completed."
