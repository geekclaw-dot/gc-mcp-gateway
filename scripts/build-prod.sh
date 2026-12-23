#!/usr/bin/env bash
#
# Production pipeline (aligned with geekclaw-web):
#   1. build-images  — pull/retag third-party images, build runtime/dynamic
#   2. push-images   — docker push to -r warehouse (no save|ssh|load)
#   3. pack-release  — deploy dir; --ssh only rsyncs package (fleet pulls on host)
#
# Registry (-r): warehouse address or full prefix.
#   Default (no -r): local warehouse 127.0.0.1:5001 → …/gcmcpamd|gcmcparm by --arch
#   -r 127.0.0.1:5001              → 127.0.0.1:5001/gcmcpamd|gcmcparm
#   -r 127.0.0.1:5001/gcmcpamd     → as-is
#
# Usage:
#   ./scripts/build-prod.sh -v 0.1.0 --arch amd64
#   ./scripts/build-prod.sh -v 0.1.0 --arch amd64 --ssh jenkins
#   ./scripts/build-prod.sh -v 0.1.0 -r harbor.example/gcmcpamd --arch amd64
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/mcp-registry.bashinc
source "$SCRIPT_DIR/lib/mcp-registry.bashinc"

VERSION="${VERSION:-local}"
REGISTRY="${GCMCP_REGISTRY:-}"
ARCH="${ARCH:-}"
NO_CACHE=""
SSH_TARGET=""
OUTPUT_DIR=""
REMOTE_DEPLOY_DIR=""
NO_DEPLOY_DIR=0
NO_DEPLOY_SYNC=0
REGISTRY_EXPLICIT=0
[ -n "$REGISTRY" ] && REGISTRY_EXPLICIT=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version|-v) VERSION="$2"; shift 2 ;;
    --registry|-r) REGISTRY="$2"; REGISTRY_EXPLICIT=1; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --no-cache) NO_CACHE="--no-cache"; shift ;;
    --ssh|--docker-upload) SSH_TARGET="$2"; shift 2 ;;
    --output-dir|-o) OUTPUT_DIR="$2"; shift 2 ;;
    --remote-deploy-dir) REMOTE_DEPLOY_DIR="$2"; shift 2 ;;
    --no-deploy-dir) NO_DEPLOY_DIR=1; shift ;;
    --no-deploy-sync) NO_DEPLOY_SYNC=1; shift ;;
    -h|--help)
      head -20 "$0" | grep -E '^#' | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [ -n "$SSH_TARGET" ] && [ -z "$ARCH" ]; then
  ARCH="amd64"
  echo "ℹ️  Default --arch amd64 when --ssh is set."
fi

if [ -z "$ARCH" ]; then
  ARCH="arm64"
  echo "ℹ️  Default --arch arm64 when --ssh is not set."
fi

if [ "$REGISTRY_EXPLICIT" -eq 0 ]; then
  REGISTRY="$(mcp_registry_default_prefix "$ARCH")"
  echo "ℹ️  Default -r $(mcp_registry_temp_host) → ${REGISTRY}"
else
  REGISTRY="$(mcp_registry_resolve_prefix "$REGISTRY" "$ARCH")"
fi

if mcp_registry_is_local_prefix "$REGISTRY"; then
  echo "❌ Refusing local/* registry for build-prod (${REGISTRY})." >&2
  echo "   Use warehouse: -r 127.0.0.1:5001  or  -r 127.0.0.1:5001/gcmcpamd" >&2
  exit 1
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "🏗️  build-prod: build → push (-r warehouse) → pack"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Version:  $VERSION"
echo "  Arch:     $ARCH"
echo "  Registry: $REGISTRY"
echo "  SSH sync: ${SSH_TARGET:-—} (deploy package only; images via warehouse pull)"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

if ! mcp_registry_ensure_login "$REGISTRY"; then
  echo "❌ docker login failed for ${REGISTRY}" >&2
  exit 1
fi
if ! mcp_registry_probe "$REGISTRY"; then
  echo "❌ Warehouse not reachable for ${REGISTRY}" >&2
  echo "   Loopback: start registry:2 on 127.0.0.1:5001." >&2
  echo "   Remote (e.g. registry.vitaclaw.cn:5443): check network + ~/.geekclaw/registry-push.password" >&2
  exit 1
fi

BI_ARGS=( -v "$VERSION" -r "$REGISTRY" --arch "$ARCH" )
[ -n "$NO_CACHE" ] && BI_ARGS+=( --no-cache )

echo "━━━ Step 1/3: scripts/build-images.sh ━━━"
"$SCRIPT_DIR/build-images.sh" "${BI_ARGS[@]}"

echo "━━━ Step 2/3: scripts/push-images.sh (-r ${REGISTRY}) ━━━"
"$SCRIPT_DIR/push-images.sh" -v "$VERSION" -r "$REGISTRY" --arch "$ARCH"

if [ "$NO_DEPLOY_DIR" != 1 ]; then
  PK_ARGS=( -v "$VERSION" -r "$REGISTRY" --arch "$ARCH" )
  [ -n "$OUTPUT_DIR" ] && PK_ARGS+=( -o "$OUTPUT_DIR" )
  if [ -n "$SSH_TARGET" ] && [ "$NO_DEPLOY_SYNC" != 1 ]; then
    PK_ARGS+=( --sync-ssh "$SSH_TARGET" )
    [ -n "$REMOTE_DEPLOY_DIR" ] && PK_ARGS+=( --remote-deploy-dir "$REMOTE_DEPLOY_DIR" )
  fi
  echo "━━━ Step 3/3: scripts/pack-release.sh ━━━"
  "$SCRIPT_DIR/pack-release.sh" "${PK_ARGS[@]}"
else
  echo "ℹ️  Step 3/3 skipped (--no-deploy-dir)."
fi

echo ""
echo "✅ build-prod complete."
echo "   Images: ${REGISTRY}/mcp-gateway-runtime:${VERSION}"
if [ -n "$SSH_TARGET" ] && [ "$NO_DEPLOY_SYNC" != 1 ]; then
  echo "   On ${SSH_TARGET}: cd ~/gc-mcp-${VERSION} && ./scripts/fleet.sh up"
fi
echo ""
