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

awk '/^  - / {print substr($0, 5)}' "$MANIFEST" | while IFS= read -r relative_path; do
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
