#!/usr/bin/env bash
#
# Build and retag MCP Gateway images into the -r warehouse prefix.
#
# Usage:
#   ./scripts/build-images.sh -v 0.1.0 --arch amd64
#   ./scripts/build-images.sh -v 0.1.0 -r 127.0.0.1:5001 --arch arm64
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PACKAGE_DIR="$ROOT_DIR/deployment/mcp-gateway"
# shellcheck source=lib/mcp-registry.bashinc
source "$SCRIPT_DIR/lib/mcp-registry.bashinc"

VERSION="${VERSION:-local}"
REGISTRY="${GCMCP_REGISTRY:-}"
ARCH="${ARCH:-}"
NO_CACHE=""
REGISTRY_EXPLICIT=0
[ -n "$REGISTRY" ] && REGISTRY_EXPLICIT=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version|-v) VERSION="$2"; shift 2 ;;
    --registry|-r) REGISTRY="$2"; REGISTRY_EXPLICIT=1; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --no-cache) NO_CACHE="--no-cache"; shift ;;
    -h|--help)
      head -12 "$0" | grep -E '^#' | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [ -z "$ARCH" ]; then
  ARCH="arm64"
fi
case "$ARCH" in
  amd64|x86_64) ARCH="amd64"; PLATFORM="linux/amd64" ;;
  arm64|aarch64) ARCH="arm64"; PLATFORM="linux/arm64" ;;
  *) echo "unsupported --arch: $ARCH" >&2; exit 1 ;;
esac

if [ "$REGISTRY_EXPLICIT" -eq 0 ]; then
  REGISTRY="$(mcp_registry_default_prefix "$ARCH")"
else
  REGISTRY="$(mcp_registry_resolve_prefix "$REGISTRY" "$ARCH")"
fi
if mcp_registry_is_local_prefix "$REGISTRY"; then
  echo "❌ Refusing local/* registry for build-images (${REGISTRY})." >&2
  exit 1
fi

read_arch_image() {
  python3 - "$PACKAGE_DIR/assets/versions.arch.json" "$PLATFORM" "$1" <<'PY'
import json, sys
path, platform, alias = sys.argv[1:4]
data = json.load(open(path, encoding="utf-8"))
print(data[platform][alias])
PY
}

pull_first() {
  local src
  for src in "$@"; do
    [[ -n "$src" ]] || continue
    echo "↻ docker pull --platform ${PLATFORM} ${src}" >&2
    if docker pull --platform "$PLATFORM" "$src" >&2; then
      printf '%s\n' "$src"
      return 0
    fi
  done
  return 1
}

# Materialize a single-platform image. Tagging a multi-arch index and pushing it
# can leave the warehouse with a digest blob and no pullable tag.
materialize_warehouse() {
  local src="$1" name="$2" tag="$3"
  local dest="${REGISTRY}/${name}:${tag}"
  echo "  materialize ${dest} from ${src}"
  printf 'FROM %s\n' "$src" | docker build --platform "$PLATFORM" -t "$dest" -
}

echo "🏗️  build-images  version=${VERSION}  arch=${ARCH}  registry=${REGISTRY}"

GATEWAY_SRC="$(pull_first \
  "${MCP_GATEWAY_IMAGE:-}" \
  "$(read_arch_image gateway)" \
  "higress-registry.cn-hangzhou.cr.aliyuncs.com/higress/all-in-one:2.2.5")" \
  || { echo "❌ cannot pull Higress gateway image for ${PLATFORM}" >&2; exit 1; }
materialize_warehouse "$GATEWAY_SRC" "higress-all-in-one" "2.2.5"

PYTHON_SRC="$(pull_first \
  "${MCP_PYTHON_IMAGE:-}" \
  "$(read_arch_image python)" \
  "docker.m.daocloud.io/library/python@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f" \
  "python:3.12.14")" \
  || { echo "❌ cannot pull Python image for ${PLATFORM}" >&2; exit 1; }
materialize_warehouse "$PYTHON_SRC" "python" "3.12.14"

KEYCLOAK_SRC="$(pull_first \
  "${MCP_KEYCLOAK_IMAGE:-}" \
  "$(read_arch_image keycloak)" \
  "quay.io/keycloak/keycloak:26.8.2")" \
  || { echo "❌ cannot pull Keycloak image for ${PLATFORM}" >&2; exit 1; }
materialize_warehouse "$KEYCLOAK_SRC" "keycloak" "26.8.2"

# Build from the already-pulled local Python ref. Warehouse tags are not pushed yet,
# and BuildKit would try to resolve 127.0.0.1:5001/... against the registry.
PYTHON_IMAGE="$PYTHON_SRC"
BUILD_ARGS=( --platform "$PLATFORM" )
[ -n "$NO_CACHE" ] && BUILD_ARGS+=( --no-cache )

echo "🔨 runtime ${REGISTRY}/mcp-gateway-runtime:${VERSION}"
docker build "${BUILD_ARGS[@]}" \
  --build-arg "PYTHON_IMAGE=${PYTHON_IMAGE}" \
  -f "$PACKAGE_DIR/images/runtime.Dockerfile" \
  -t "${REGISTRY}/mcp-gateway-runtime:${VERSION}" \
  "$PACKAGE_DIR"

echo "🔨 dynamic ${REGISTRY}/mcp-gateway-dynamic:${VERSION}"
docker build "${BUILD_ARGS[@]}" \
  --build-arg "PYTHON_IMAGE=${PYTHON_IMAGE}" \
  -f "$PACKAGE_DIR/sources/dynamic/Dockerfile" \
  -t "${REGISTRY}/mcp-gateway-dynamic:${VERSION}" \
  "$PACKAGE_DIR/sources/dynamic"

echo "✅ build-images complete"
mcp_image_refs "$REGISTRY" "$VERSION"
