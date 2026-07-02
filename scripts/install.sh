#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_DIR="$ROOT_DIR/deploy/docker-compose"
ENV_FILE="$COMPOSE_DIR/.env"

if [ ! -f "$ENV_FILE" ]; then
  cp "$COMPOSE_DIR/.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE"
fi

set -a
. "$ENV_FILE"
set +a

if [ "${SMARTOPS_LICENSE_KEY:-}" = "" ]; then
  echo "Enter license key in $ENV_FILE as SMARTOPS_LICENSE_KEY before production use."
fi

echo "Starting SmartOps online Docker Compose install with license key activation path."
cd "$COMPOSE_DIR"
docker compose --env-file "$ENV_FILE" up -d --build
echo "SmartOps services are starting."
echo "Center frontend: http://localhost:${CENTER_FRONTEND_PORT:-3000}"
echo "Cloud frontend:  http://localhost:${CLOUD_FRONTEND_PORT:-3001}"
echo "Run scripts/migrate.sh after startup to apply database migrations."

CENTER_API_URL="http://localhost:${CENTER_BACKEND_PORT:-8000}"
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "$CENTER_API_URL/health" >/dev/null 2>&1; then
    break
  fi
  if [ "$attempt" = "10" ]; then
    echo "Center backend is not ready yet; run license activation manually later." >&2
    exit 0
  fi
  sleep 2
done

if [ "${SMARTOPS_LICENSE_KEY:-}" != "" ] && [ "$SMARTOPS_LICENSE_KEY" != "replace-with-license-key" ]; then
  curl -fsS \
    -H "Content-Type: application/json" \
    -d "{\"license_key\":\"$SMARTOPS_LICENSE_KEY\",\"machine_fingerprint_hash\":\"${SMARTOPS_MACHINE_FINGERPRINT_HASH:-local-compose}\",\"center_version\":\"${SMARTOPS_CENTER_VERSION:-0.1.0}\",\"asset_count\":0}" \
    "$CENTER_API_URL/api/license/activate-key" >/dev/null
  echo "SmartOps license key activated through $SMARTOPS_CLOUD_URL."
else
  echo "Skipped online activation because SMARTOPS_LICENSE_KEY is not configured."
fi
