#!/bin/sh
set -eu

command_name="${1:-}"
[ -n "$command_name" ] || { echo "缺少平台管理命令。" >&2; exit 2; }
shift

payload=""
config_source=""
install_root=""
purge_data=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --payload) payload="${2:-}"; shift 2 ;;
    --config) config_source="${2:-}"; shift 2 ;;
    --install-root) install_root="${2:-}"; shift 2 ;;
    --purge-data) purge_data=1; shift ;;
    *) echo "不支持的参数：$1" >&2; exit 2 ;;
  esac
done

manifest_value() {
  awk -v key="$1" '$1 == key ":" {print $2; exit}' "$payload/manifest.yaml"
}

manifest_value_from() {
  awk -v key="$2" '$1 == key ":" {print $2; exit}' "$1"
}

if [ -n "$payload" ]; then
  platform="$(manifest_value platform)"
  version="$(manifest_value version)"
else
  platform="${SMARTOPS_PLATFORM:-}"
  version=""
fi
[ -n "$platform" ] || { echo "无法识别 SmartOps 平台。" >&2; exit 1; }

install_root="${install_root:-/opt/smartops/$platform}"
config_dir="${SMARTOPS_CONFIG_DIR:-/etc/smartops}"
env_file="$config_dir/$platform.env"
current="$install_root/current"
releases="$install_root/releases"
backups="$install_root/backups"

require_root() {
  if [ "$(id -u)" -ne 0 ] && [ "${SMARTOPS_ALLOW_NON_ROOT:-0}" != "1" ]; then
    echo "该操作需要 root 权限，请使用 sudo。" >&2
    exit 1
  fi
}

require_runtime() {
  command -v docker >/dev/null 2>&1 || { echo "未安装 Docker Engine。" >&2; exit 1; }
  docker compose version >/dev/null 2>&1 || { echo "未安装 Docker Compose v2。" >&2; exit 1; }
  docker info >/dev/null 2>&1 || { echo "Docker 服务不可用。" >&2; exit 1; }
  arch="$(uname -m)"
  case "$arch" in x86_64|amd64) ;; *) echo "仅支持 linux/amd64，当前架构：$arch" >&2; exit 1 ;; esac
}

random_value() {
  openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'
}

replace_setting() {
  key="$1"
  value="$2"
  temp="$env_file.tmp"
  awk -F= -v key="$key" -v value="$value" '
    BEGIN {done=0}
    $1 == key {print key "=" value; done=1; next}
    {print}
    END {if (!done) print key "=" value}
  ' "$env_file" > "$temp"
  chmod 600 "$temp"
  mv "$temp" "$env_file"
}

prepare_config() {
  mkdir -p "$config_dir"
  if [ ! -f "$env_file" ]; then
    if [ -n "$config_source" ]; then
      cp "$config_source" "$env_file"
    else
      cp "$payload/bundle.env" "$env_file"
    fi
  elif [ -n "$config_source" ]; then
    echo "配置已存在，升级时不会用 --config 覆盖：$env_file" >&2
  fi
  chmod 600 "$env_file"
  for key in POSTGRES_PASSWORD SMARTOPS_CLOUD_ENCRYPTION_KEY SMARTOPS_CENTER_ENCRYPTION_KEY SMARTOPS_IM_BRIDGE_TOKEN SMARTOPS_CLOUD_ADMIN_PASSWORD SMARTOPS_CENTER_ADMIN_PASSWORD SMARTOPS_CENTER_OPERATOR_PASSWORD; do
    if grep -q "^$key=generate-on-install$" "$env_file"; then
      replace_setting "$key" "$(random_value)"
    fi
  done
  if grep -q '^SMARTOPS_MACHINE_FINGERPRINT_HASH=generate-on-install$' "$env_file"; then
    fingerprint="$(hostname 2>/dev/null):$(cat /etc/machine-id 2>/dev/null || uname -n)"
    replace_setting SMARTOPS_MACHINE_FINGERPRINT_HASH "$(printf '%s' "$fingerprint" | sha256sum | awk '{print $1}')"
  fi
  replace_setting SMARTOPS_IMAGE_TAG "$version"
  if [ "$platform" = center ]; then
    replace_setting SMARTOPS_CENTER_VERSION "$version"
  fi
}

compose() {
  docker compose --env-file "$env_file" -f "$current/compose.yaml" "$@"
}

stop_consumers() {
  [ "$platform" = center ] || return 0
  compose stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions center-im-gateway >/dev/null 2>&1 || true
}

backup_database() {
  mkdir -p "$backups"
  timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup="$backups/$platform-$timestamp.dump"
  if ! compose exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > "$backup"; then
    rm -f "$backup"
    echo "数据库备份失败，已停止升级。" >&2
    exit 1
  fi
  [ -s "$backup" ] || { rm -f "$backup"; echo "数据库备份为空，已停止升级。" >&2; exit 1; }
  echo "数据库备份完成：$backup"
}

migrate_database() {
  if [ "$platform" = cloud ]; then
    compose run --rm --no-deps cloud-backend python -m scripts.migrate_database cloud
  else
    compose run --rm --no-deps center-backend python -m scripts.migrate_database center
    compose run --rm --no-deps center-backend python -c "from scripts.migrate_secrets import migrate_legacy_secrets; print(migrate_legacy_secrets())"
  fi
}

wait_for_health() {
  if [ "$platform" = cloud ]; then
    service=cloud-backend
    port="$(awk -F= '$1=="CLOUD_BACKEND_PORT" {print $2; exit}' "$env_file")"
    port="${port:-8001}"
  else
    service=center-backend
    port="$(awk -F= '$1=="CENTER_BACKEND_PORT" {print $2; exit}' "$env_file")"
    port="${port:-8000}"
  fi
  attempt=1
  while [ "$attempt" -le 30 ]; do
    if curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
      echo "SmartOps $platform 健康检查通过。"
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 2
  done
  compose ps >&2 || true
  compose logs --tail=80 "$service" >&2 || true
  echo "服务未能在规定时间内通过健康检查。" >&2
  return 1
}

activate_license() {
  [ "$platform" = center ] || return 0
  license_key="$(awk -F= '$1=="SMARTOPS_LICENSE_KEY" {sub(/^[^=]*=/, ""); print; exit}' "$env_file")"
  fingerprint="$(awk -F= '$1=="SMARTOPS_MACHINE_FINGERPRINT_HASH" {sub(/^[^=]*=/, ""); print; exit}' "$env_file")"
  center_version="$(awk -F= '$1=="SMARTOPS_CENTER_VERSION" {sub(/^[^=]*=/, ""); print; exit}' "$env_file")"
  backend_port="$(awk -F= '$1=="CENTER_BACKEND_PORT" {sub(/^[^=]*=/, ""); print; exit}' "$env_file")"
  case "$license_key" in ""|replace-with-license-key) return 0 ;; esac
  curl -fsS -H 'Content-Type: application/json' \
    -d "{\"license_key\":\"$license_key\",\"machine_fingerprint_hash\":\"$fingerprint\",\"center_version\":\"$center_version\",\"asset_count\":0}" \
    "http://127.0.0.1:${backend_port:-8000}/api/license/activate-key" >/dev/null
  echo "许可证激活完成。"
}

install_release() {
  [ -n "$payload" ] || { echo "安装或升级需要安装包载荷。" >&2; exit 1; }
  release_dir="$releases/$version"
  if [ ! -d "$release_dir" ]; then
    mkdir -p "$release_dir"
    cp -R "$payload/." "$release_dir/"
  fi
  previous=""
  [ ! -L "$current" ] || previous="$(readlink "$current")"
  printf '%s\n' "$previous" > "$install_root/previous-release"
  ln -sfn "$release_dir" "$current"
  prepare_config
  docker load -i "$current/images/images.tar" >/dev/null
  if [ "$platform" = center ]; then
    compose up -d --wait postgres redis
  else
    compose up -d --wait postgres
  fi
  backup_database
  migrate_database
  compose up -d --no-build
  wait_for_health
  activate_license
}

fail_closed() {
  status=$?
  trap - EXIT
  if [ "$status" -ne 0 ] && [ -f "$env_file" ] && [ -L "$current" ]; then
    stop_consumers
    echo "安装或升级失败；任务消费者保持停止，请根据上方错误修复后重试。" >&2
  fi
  exit "$status"
}

case "$command_name" in
  install|upgrade)
    require_root
    require_runtime
    command -v openssl >/dev/null 2>&1 || { echo "未安装 openssl。" >&2; exit 1; }
    mkdir -p "$releases" "$backups"
    trap fail_closed EXIT HUP INT TERM
    install_release
    trap - EXIT HUP INT TERM
    echo "SmartOps $platform $version $command_name 完成。"
    ;;
  health)
    require_runtime
    [ -L "$current" ] && [ -f "$env_file" ] || { echo "SmartOps $platform 尚未安装。" >&2; exit 1; }
    wait_for_health
    compose ps
    ;;
  rollback)
    require_root
    require_runtime
    previous="$(cat "$install_root/previous-release" 2>/dev/null || true)"
    [ -n "$previous" ] && [ -d "$previous" ] || { echo "没有可回滚的上一版本。" >&2; exit 1; }
    stop_consumers
    rollback_version="$(manifest_value_from "$previous/manifest.yaml" version)"
    [ -n "$rollback_version" ] || { echo "上一版本清单损坏，拒绝回滚。" >&2; exit 1; }
    docker load -i "$previous/images/images.tar" >/dev/null
    replace_setting SMARTOPS_IMAGE_TAG "$rollback_version"
    if [ "$platform" = center ]; then replace_setting SMARTOPS_CENTER_VERSION "$rollback_version"; fi
    ln -sfn "$previous" "$current"
    compose up -d --no-build
    wait_for_health
    echo "应用版本已回滚；数据库未执行降级。"
    ;;
  uninstall)
    require_root
    require_runtime
    if [ -L "$current" ] && [ -f "$env_file" ]; then
      if [ "$purge_data" -eq 1 ]; then compose down --volumes; else compose down; fi
    fi
    if [ "$purge_data" -eq 1 ]; then
      rm -rf "$install_root"
      rm -f "$env_file"
      echo "程序、配置和数据卷已删除。"
    else
      echo "服务已停止；配置、发布版本、备份和数据卷均已保留。"
    fi
    ;;
  *) echo "未知平台管理命令：$command_name" >&2; exit 2 ;;
esac
