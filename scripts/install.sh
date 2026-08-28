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

if [ "${SMARTOPS_CENTER_ENCRYPTION_KEY:-}" = "" ] || [ "$SMARTOPS_CENTER_ENCRYPTION_KEY" = "generate-on-install" ]; then
  if ! command -v openssl >/dev/null 2>&1; then
    echo "OpenSSL is required to generate the SmartOps local encryption key." >&2
    exit 1
  fi
  SMARTOPS_CENTER_ENCRYPTION_KEY="$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n')"
  export SMARTOPS_CENTER_ENCRYPTION_KEY
  printf '\nSMARTOPS_CENTER_ENCRYPTION_KEY=%s\n' "$SMARTOPS_CENTER_ENCRYPTION_KEY" >> "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Generated the persistent SmartOps local encryption key."
fi

if [ "${SMARTOPS_IM_BRIDGE_TOKEN:-}" = "" ] || [ "$SMARTOPS_IM_BRIDGE_TOKEN" = "generate-on-install" ]; then
  SMARTOPS_IM_BRIDGE_TOKEN="$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n')"
  export SMARTOPS_IM_BRIDGE_TOKEN
  printf '\nSMARTOPS_IM_BRIDGE_TOKEN=%s\n' "$SMARTOPS_IM_BRIDGE_TOKEN" >> "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Generated the SmartOps internal message gateway credential."
fi

if [ "${SMARTOPS_CLOUD_ENCRYPTION_KEY:-}" = "" ] || [ "$SMARTOPS_CLOUD_ENCRYPTION_KEY" = "generate-on-install" ]; then
  if ! command -v openssl >/dev/null 2>&1; then
    echo "OpenSSL is required to generate the SmartOps cloud encryption key." >&2
    exit 1
  fi
  SMARTOPS_CLOUD_ENCRYPTION_KEY="$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n')"
  export SMARTOPS_CLOUD_ENCRYPTION_KEY
  printf '\nSMARTOPS_CLOUD_ENCRYPTION_KEY=%s\n' "$SMARTOPS_CLOUD_ENCRYPTION_KEY" >> "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Generated the persistent SmartOps cloud encryption key."
fi

generate_password() {
  openssl rand -base64 24 | tr '+/' '-_' | tr -d '=\n'
}

if [ "${SMARTOPS_CENTER_ADMIN_PASSWORD:-}" = "" ] || [ "$SMARTOPS_CENTER_ADMIN_PASSWORD" = "generate-on-install" ]; then
  SMARTOPS_CENTER_ADMIN_PASSWORD="$(generate_password)"
  printf '\nSMARTOPS_CENTER_ADMIN_PASSWORD=%s\n' "$SMARTOPS_CENTER_ADMIN_PASSWORD" >> "$ENV_FILE"
  echo "Generated the SmartOps center administrator password in $ENV_FILE."
fi

if [ "${SMARTOPS_CENTER_OPERATOR_PASSWORD:-}" = "" ] || [ "$SMARTOPS_CENTER_OPERATOR_PASSWORD" = "generate-on-install" ]; then
  if [ "${SMARTOPS_CENTER_AUDITOR_PASSWORD:-}" != "" ] && [ "$SMARTOPS_CENTER_AUDITOR_PASSWORD" != "generate-on-install" ]; then
    SMARTOPS_CENTER_OPERATOR_USERNAME="${SMARTOPS_CENTER_AUDITOR_USERNAME:-audit}"
    SMARTOPS_CENTER_OPERATOR_PASSWORD="$SMARTOPS_CENTER_AUDITOR_PASSWORD"
    printf '\nSMARTOPS_CENTER_OPERATOR_USERNAME=%s\nSMARTOPS_CENTER_OPERATOR_PASSWORD=%s\n' "$SMARTOPS_CENTER_OPERATOR_USERNAME" "$SMARTOPS_CENTER_OPERATOR_PASSWORD" >> "$ENV_FILE"
    echo "Migrated the legacy SmartOps account to an operations user in $ENV_FILE."
  else
    SMARTOPS_CENTER_OPERATOR_USERNAME="${SMARTOPS_CENTER_OPERATOR_USERNAME:-operator}"
    SMARTOPS_CENTER_OPERATOR_PASSWORD="$(generate_password)"
    printf '\nSMARTOPS_CENTER_OPERATOR_USERNAME=%s\nSMARTOPS_CENTER_OPERATOR_PASSWORD=%s\n' "$SMARTOPS_CENTER_OPERATOR_USERNAME" "$SMARTOPS_CENTER_OPERATOR_PASSWORD" >> "$ENV_FILE"
    echo "Generated the SmartOps operations user password in $ENV_FILE."
  fi
fi

if [ "${SMARTOPS_CLOUD_ADMIN_PASSWORD:-}" = "" ] || [ "$SMARTOPS_CLOUD_ADMIN_PASSWORD" = "generate-on-install" ]; then
  SMARTOPS_CLOUD_ADMIN_PASSWORD="$(generate_password)"
  printf '\nSMARTOPS_CLOUD_ADMIN_PASSWORD=%s\n' "$SMARTOPS_CLOUD_ADMIN_PASSWORD" >> "$ENV_FILE"
  echo "Generated the SmartOps cloud administrator password in $ENV_FILE."
fi

chmod 600 "$ENV_FILE"
export SMARTOPS_CENTER_ADMIN_PASSWORD SMARTOPS_CENTER_OPERATOR_USERNAME SMARTOPS_CENTER_OPERATOR_PASSWORD SMARTOPS_CLOUD_ADMIN_PASSWORD

if [ "${SMARTOPS_LICENSE_KEY:-}" = "" ]; then
  echo "Enter license key in $ENV_FILE as SMARTOPS_LICENSE_KEY before production use."
fi

echo "Starting SmartOps online Docker Compose install with license key activation path."
cd "$COMPOSE_DIR"

fail_closed() {
  status=$?
  trap - EXIT
  if [ "$status" -ne 0 ]; then
    docker compose --env-file "$ENV_FILE" stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions >/dev/null 2>&1 || true
    echo "SmartOps 安装或升级失败；Runtime、Worker、Action Worker 和 Scheduler 保持停止。" >&2
  fi
  exit "$status"
}

trap fail_closed EXIT

docker compose --env-file "$ENV_FILE" stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions
if [ "${SMARTOPS_INSTALL_MODE:-images}" = "source" ]; then
  docker compose --env-file "$ENV_FILE" build center-backend cloud-backend
fi
docker compose --env-file "$ENV_FILE" up -d postgres redis
"$ROOT_DIR/scripts/migrate.sh" --no-restart

if [ "${SMARTOPS_INSTALL_MODE:-images}" = "source" ]; then
  docker compose --env-file "$ENV_FILE" up -d --build
else
  docker compose --env-file "$ENV_FILE" up -d --no-build
fi
echo "SmartOps services are starting."
echo "Center frontend: http://localhost:${CENTER_FRONTEND_PORT:-3000}"
echo "Cloud frontend:  http://localhost:${CLOUD_FRONTEND_PORT:-3001}"

CENTER_API_URL="http://localhost:${CENTER_BACKEND_PORT:-8000}"
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "$CENTER_API_URL/health" >/dev/null 2>&1; then
    break
  fi
  if [ "$attempt" = "10" ]; then
    echo "Center backend did not become healthy after install or upgrade." >&2
    exit 1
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
