#!/usr/bin/env bash
#
# Push MCP Gateway images into the artifact warehouse specified by -r.
# No docker save|ssh|load — deploy hosts pull via fleet.sh from GCMCP_REGISTRY.
#
# Usage:
#   ./scripts/push-images.sh -v 0.1.0 --arch amd64
#   ./scripts/push-images.sh -v 0.1.0 -r 127.0.0.1:5001/gcmcpamd
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/mcp-registry.bashinc
source "$SCRIPT_DIR/lib/mcp-registry.bashinc"

VERSION="${VERSION:-local}"
REGISTRY="${GCMCP_REGISTRY:-}"
ARCH="${ARCH:-}"
REGISTRY_EXPLICIT=0
[ -n "$REGISTRY" ] && REGISTRY_EXPLICIT=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version|-v) VERSION="$2"; shift 2 ;;
    --registry|-r) REGISTRY="$2"; REGISTRY_EXPLICIT=1; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --ssh|-s)
      echo "❌ push-images.sh no longer supports --ssh docker save|load." >&2
      echo "   Push with -r <warehouse>, rsync deploy via pack-release --sync-ssh," >&2
      echo "   then on the host: ./scripts/fleet.sh up (pulls from GCMCP_REGISTRY)." >&2
      exit 1
      ;;
    -h|--help)
      head -14 "$0" | grep -E '^#' | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [ -z "$ARCH" ]; then
  ARCH="arm64"
fi
if [ "$REGISTRY_EXPLICIT" -eq 0 ]; then
  REGISTRY="$(mcp_registry_default_prefix "$ARCH")"
else
  REGISTRY="$(mcp_registry_resolve_prefix "$REGISTRY" "$ARCH")"
fi
if mcp_registry_is_local_prefix "$REGISTRY"; then
  echo "❌ Refusing local/* registry for push-images (${REGISTRY})." >&2
  exit 1
fi

mcp_registry_ensure_login "$REGISTRY" || exit 1

echo "📤 push-images  version=${VERSION}  registry=${REGISTRY}"
while IFS= read -r ref; do
  [[ -n "$ref" ]] || continue
  if ! docker image inspect "$ref" >/dev/null 2>&1; then
    echo "❌ local image missing: $ref" >&2
    echo "   Run ./scripts/build-images.sh -v ${VERSION} -r ${REGISTRY} --arch ${ARCH}" >&2
    exit 1
  fi
  echo "→ docker push $ref"
  mcp_registry_docker_push "$ref"
  if ! mcp_registry_digest_verify "$ref" >/dev/null; then
    echo "❌ warehouse tag missing after push: $ref" >&2
    exit 1
  fi
done < <(mcp_image_refs "$REGISTRY" "$VERSION")

echo "✅ push-images complete"
