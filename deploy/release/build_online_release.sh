#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
OUTPUT_ARG="${1:-$ROOT_DIR/dist}"
case "$OUTPUT_ARG" in
  /*) OUTPUT_DIR="$OUTPUT_ARG" ;;
  *) OUTPUT_DIR="$ROOT_DIR/$OUTPUT_ARG" ;;
esac
MANIFEST="$ROOT_DIR/deploy/release/manifest.yaml"
PACKAGE_ROOT="smartops-commercial-v1"
VERSION="$(date +%Y%m%d%H%M%S)"
PACKAGE_NAME="smartops-commercial-v1-online-$VERSION.tar.gz"

if [ ! -f "$MANIFEST" ]; then
  echo "Missing release manifest: $MANIFEST" >&2
  exit 1
fi

mkdir -p "$OUTPUT_DIR"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/smartops-release.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT
STAGING="$WORK_DIR/$PACKAGE_ROOT"
mkdir -p "$STAGING"

manifest_value() {
  awk -v key="$1" '$1 == key ":" {print $2; exit}' "$MANIFEST"
}

agent_runtime_service="$(manifest_value agent_runtime_service)"
agent_runtime_queue="$(manifest_value agent_runtime_queue)"
if [ "$agent_runtime_service" = "" ] || [ "$agent_runtime_queue" = "" ]; then
  echo "Release manifest must declare agent_runtime_service and agent_runtime_queue." >&2
  exit 1
fi

for compose_file in docker-compose.yaml docker-compose.center.yaml; do
  compose_path="$ROOT_DIR/deploy/docker-compose/$compose_file"
  if ! grep -q "^  $agent_runtime_service:" "$compose_path"; then
    echo "Compose file is missing $agent_runtime_service: $compose_file" >&2
    exit 1
  fi
  if ! grep -q "\"$agent_runtime_queue\"" "$compose_path"; then
    echo "Compose file is missing queue $agent_runtime_queue: $compose_file" >&2
    exit 1
  fi
done

awk '
  /^include:/ {in_include = 1; next}
  in_include && /^[^ ]/ {exit}
  in_include && /^  - / {print substr($0, 5)}
' "$MANIFEST" | while IFS= read -r relative_path; do
  if [ ! -f "$ROOT_DIR/$relative_path" ]; then
    echo "Manifest file is missing: $relative_path" >&2
    exit 1
  fi
  mkdir -p "$STAGING/$(dirname "$relative_path")"
  cp "$ROOT_DIR/$relative_path" "$STAGING/$relative_path"
done

cp "$MANIFEST" "$STAGING/deploy/release/manifest.yaml"

(cd "$WORK_DIR" && COPYFILE_DISABLE=1 tar -czf "$OUTPUT_DIR/$PACKAGE_NAME" "$PACKAGE_ROOT")
echo "$OUTPUT_DIR/$PACKAGE_NAME"
