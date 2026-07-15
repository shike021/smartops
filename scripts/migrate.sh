#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"
ENV_FILE="$COMPOSE_DIR/.env"

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE. Copy deploy/docker-compose/.env.example and configure it before migration." >&2
  exit 1
fi

restart_workers=1
case "${1:-}" in
  "") ;;
  --no-restart) restart_workers=0 ;;
  *)
    echo "Usage: scripts/migrate.sh [--no-restart]" >&2
    exit 2
    ;;
esac

cd "$COMPOSE_DIR"
docker compose --env-file "$ENV_FILE" stop center-worker center-scheduler
docker compose --env-file "$ENV_FILE" up -d postgres redis cloud-backend
docker compose --env-file "$ENV_FILE" run --rm center-backend python -c "from center.backend.app.db.session import engine, initialize_database; initialize_database(engine)"
docker compose --env-file "$ENV_FILE" run --rm cloud-backend python -c "from cloud.backend.app.db.session import engine, initialize_database; initialize_database(engine)"
docker compose --env-file "$ENV_FILE" run --rm center-backend python -c "from scripts.migrate_secrets import migrate_legacy_secrets; print(migrate_legacy_secrets())"
if [ "$restart_workers" -eq 1 ]; then
  docker compose --env-file "$ENV_FILE" up -d center-worker center-scheduler
else
  echo "SmartOps database migration completed; Worker and Scheduler remain stopped for the caller."
fi
echo "SmartOps database migration completed."
