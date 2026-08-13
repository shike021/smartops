#!/bin/sh
set -eu

platform="${1:-}"
output_arg="${2:-dist}"
case "$platform" in cloud|center) ;; *) echo "用法：build_bundle.sh cloud|center [输出目录]" >&2; exit 2 ;; esac

root_dir="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
case "$output_arg" in /*) output_dir="$output_arg" ;; *) output_dir="$root_dir/$output_arg" ;; esac
version="${SMARTOPS_BUNDLE_VERSION:-$(git -C "$root_dir" describe --tags --always --dirty 2>/dev/null || date -u +%Y%m%d%H%M%S)}"
case "$version" in *[!A-Za-z0-9._-]*) echo "SMARTOPS_BUNDLE_VERSION 只能包含字母、数字、点、下划线和连字符。" >&2; exit 1 ;; esac

signing_key="${SMARTOPS_RELEASE_SIGNING_KEY:-}"
if [ -z "$signing_key" ] && [ "${SMARTOPS_ALLOW_UNSIGNED_BUNDLE:-0}" != "1" ]; then
  echo "缺少 SMARTOPS_RELEASE_SIGNING_KEY；仅测试时可显式设置 SMARTOPS_ALLOW_UNSIGNED_BUNDLE=1。" >&2
  exit 1
fi
if [ -n "$signing_key" ] && [ ! -f "$signing_key" ]; then
  echo "发布签名私钥不存在：$signing_key" >&2
  exit 1
fi

mkdir -p "$output_dir"
work_dir="$(mktemp -d "${TMPDIR:-/tmp}/smartops-$platform-bundle.XXXXXX")"
trap 'rm -rf "$work_dir"' EXIT HUP INT TERM
package_root="$work_dir/smartops-$platform-$version"
mkdir -p "$package_root/images" "$package_root/runtime" "$package_root/docs"

cp "$root_dir/deploy/docker-compose/docker-compose.$platform.yaml" "$package_root/compose.yaml"
sed "s/VERSION_PLACEHOLDER/$version/g" "$root_dir/deploy/release/$platform.env.example" > "$package_root/bundle.env"
cp "$root_dir/deploy/release/runtime/platformctl.sh" "$package_root/runtime/platformctl.sh"
cp "$root_dir/docs/upgrade_guide.md" "$package_root/docs/upgrade_guide.md"
cp "$root_dir/docs/split_deployment_guide.md" "$package_root/docs/split_deployment_guide.md"
chmod 755 "$package_root/runtime/platformctl.sh"

case "$platform" in
  cloud)
    image_refs="postgres:16-alpine smartops-cloud-backend:$version smartops-cloud-frontend:$version"
    ;;
  center)
    image_refs="postgres:16-alpine redis:7-alpine smartops-guard:$version smartops-center-backend:$version smartops-center-worker:$version smartops-center-scheduler:$version smartops-center-im-gateway:$version smartops-center-frontend:$version"
    ;;
esac

images_archive="${SMARTOPS_BUNDLE_IMAGES_ARCHIVE:-}"
if [ -n "$images_archive" ]; then
  [ -f "$images_archive" ] || { echo "镜像归档不存在：$images_archive" >&2; exit 1; }
  cp "$images_archive" "$package_root/images/images.tar"
  image_source=provided
  if [ "${SMARTOPS_SKIP_IMAGE_ARCH_CHECK:-0}" = "1" ]; then
    if [ "${SMARTOPS_ALLOW_UNSIGNED_BUNDLE:-0}" != "1" ]; then
      echo "SMARTOPS_SKIP_IMAGE_ARCH_CHECK 仅允许与无签名测试包同时使用。" >&2
      exit 1
    fi
  else
    command -v docker >/dev/null 2>&1 || { echo "验证预构建镜像归档需要 Docker。" >&2; exit 1; }
    docker info >/dev/null 2>&1 || { echo "Docker 服务不可用。" >&2; exit 1; }
    docker load -i "$package_root/images/images.tar" >/dev/null
    for image in $image_refs; do
      architecture="$(docker image inspect "$image" --format '{{.Architecture}}')"
      [ "$architecture" = amd64 ] || { echo "镜像不是 amd64：$image ($architecture)" >&2; exit 1; }
    done
  fi
else
  command -v docker >/dev/null 2>&1 || { echo "构建离线包需要 Docker。" >&2; exit 1; }
  docker info >/dev/null 2>&1 || { echo "Docker 服务不可用。" >&2; exit 1; }
  docker pull --platform linux/amd64 postgres:16-alpine >/dev/null
  if [ "$platform" = center ]; then docker pull --platform linux/amd64 redis:7-alpine >/dev/null; fi
  if [ "$platform" = cloud ]; then
    docker build --platform linux/amd64 -f "$root_dir/cloud/backend/Dockerfile" -t "smartops-cloud-backend:$version" "$root_dir"
    docker build --platform linux/amd64 -f "$root_dir/cloud/frontend/Dockerfile" -t "smartops-cloud-frontend:$version" "$root_dir"
  else
    docker build --platform linux/amd64 -f "$root_dir/guard/Dockerfile" -t "smartops-guard:$version" "$root_dir"
    docker build --platform linux/amd64 -f "$root_dir/center/backend/Dockerfile" -t "smartops-center-backend:$version" "$root_dir"
    for image in worker scheduler im-gateway; do docker tag "smartops-center-backend:$version" "smartops-center-$image:$version"; done
    docker build --platform linux/amd64 -f "$root_dir/center/frontend/Dockerfile" -t "smartops-center-frontend:$version" "$root_dir"
  fi
  for image in $image_refs; do
    architecture="$(docker image inspect "$image" --format '{{.Architecture}}')"
    [ "$architecture" = amd64 ] || { echo "镜像不是 amd64：$image ($architecture)" >&2; exit 1; }
  done
  # shellcheck disable=SC2086
  docker save -o "$package_root/images/images.tar" $image_refs
  image_source=built
fi

signed=false
[ -z "$signing_key" ] || signed=true
commit="${SMARTOPS_BUNDLE_GIT_COMMIT:-$(git -C "$root_dir" rev-parse HEAD 2>/dev/null || true)}"
[ -n "$commit" ] || { echo "无法确定 Git commit；归档构建必须设置 SMARTOPS_BUNDLE_GIT_COMMIT。" >&2; exit 1; }
cat > "$package_root/manifest.yaml" <<EOF
format_version: 1
product: smartops
platform: $platform
version: $version
architecture: amd64
git_commit: $commit
image_source: $image_source
signed: $signed
images:
$(for image in $image_refs; do printf '  - %s\n' "$image"; done)
EOF

cat > "$package_root/sbom.spdx.json" <<EOF
{
  "spdxVersion": "SPDX-2.3",
  "dataLicense": "CC0-1.0",
  "SPDXID": "SPDXRef-DOCUMENT",
  "name": "smartops-$platform-$version",
  "documentNamespace": "https://smartops.local/sbom/$platform/$version/$commit",
  "creationInfo": {"creators": ["Tool: SmartOps release builder"]},
  "packages": [
$(first=1; for image in $image_refs; do if [ "$first" -eq 0 ]; then printf ',\n'; fi; first=0; printf '    {"name":"%s","SPDXID":"SPDXRef-%s","downloadLocation":"NOASSERTION","filesAnalyzed":false}' "$image" "$(printf '%s' "$image" | tr ':/.@' '-----')"; done)
  ]
}
EOF

if [ -n "$signing_key" ]; then
  command -v openssl >/dev/null 2>&1 || { echo "签名需要 openssl。" >&2; exit 1; }
  openssl pkey -in "$signing_key" -pubout -out "$package_root/release-public-key.pem" >/dev/null 2>&1
fi

(
  cd "$package_root"
  find . -type f ! -name SHA256SUMS ! -name SHA256SUMS.sig -print | LC_ALL=C sort | while IFS= read -r file; do
    sha256sum "$file"
  done > SHA256SUMS
)
if [ -n "$signing_key" ]; then
  openssl dgst -sha256 -sign "$signing_key" -out "$package_root/SHA256SUMS.sig" "$package_root/SHA256SUMS"
fi

payload="$work_dir/payload.tar.gz"
(cd "$work_dir" && COPYFILE_DISABLE=1 tar -czf "$payload" "$(basename "$package_root")")
bundle="$output_dir/smartops-$platform-linux-amd64-$version.run"
cat "$root_dir/deploy/release/runtime/bundle-header.sh" "$payload" > "$bundle"
chmod 755 "$bundle"
"$bundle" verify >/dev/null
printf '%s\n' "$bundle"
