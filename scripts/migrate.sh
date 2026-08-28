#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"
ENV_FILE="${SMARTOPS_MIGRATION_ENV_FILE:-$COMPOSE_DIR/.env}"
MODE="all"
restart_workers=1

usage() {
  echo "Usage: scripts/migrate.sh [center|cloud|all] [--no-restart]" >&2
}

for argument in "$@"; do
  case "$argument" in
    center|cloud|all) MODE="$argument" ;;
    --no-restart) restart_workers=0 ;;
    *) usage; exit 2 ;;
  esac
done

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE. Configure the deployment environment before migration." >&2
  exit 1
fi

case "$MODE" in
  center) COMPOSE_FILE="$COMPOSE_DIR/docker-compose.center.yaml" ;;
  cloud) COMPOSE_FILE="$COMPOSE_DIR/docker-compose.cloud.yaml" ;;
  all) COMPOSE_FILE="$COMPOSE_DIR/docker-compose.yaml" ;;
esac

compose() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

backup_postgres() {
  backup_dir="${SMARTOPS_MIGRATION_BACKUP_DIR:-$ROOT_DIR/backups}"
  timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup_file="$backup_dir/smartops-$MODE-$timestamp.dump"
  mkdir -p "$backup_dir"
  if ! compose exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > "$backup_file"; then
    echo "PostgreSQL backup failed; refusing to run migrations." >&2
    exit 1
  fi
  echo "PostgreSQL backup created: $backup_file"
}

cd "$COMPOSE_DIR"
if [ "$MODE" = "center" ] || [ "$MODE" = "all" ]; then
  compose stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions center-im-gateway
fi
if [ "$MODE" = "center" ] || [ "$MODE" = "all" ]; then
  compose up -d postgres redis
else
  compose up -d postgres
fi

backup_postgres

if [ "$MODE" = "center" ] || [ "$MODE" = "all" ]; then
  compose run --rm --no-deps center-backend python -m scripts.migrate_database center
  compose run --rm --no-deps center-backend python -c "from scripts.migrate_secrets import migrate_legacy_secrets; print(migrate_legacy_secrets())"
fi
if [ "$MODE" = "cloud" ] || [ "$MODE" = "all" ]; then
  compose run --rm --no-deps cloud-backend python -m scripts.migrate_database cloud
fi

if [ "$restart_workers" -eq 1 ] && { [ "$MODE" = "center" ] || [ "$MODE" = "all" ]; }; then
  compose up -d center-codex-runtime center-worker center-scheduler center-agent-runtime center-agent-actions center-im-gateway
fi
echo "SmartOps $MODE database migration completed."
