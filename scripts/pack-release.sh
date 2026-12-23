#!/usr/bin/env bash
#
# Pack MCP Gateway deployment directory (default ~/gc-mcp-<version>).
# Analogous to geekclaw-web pack-images.sh: deploy files only; images stay in warehouse.
#
# Usage:
#   ./scripts/pack-release.sh -v 0.1.0 -r 127.0.0.1:5001/gcmcpamd
#   ./scripts/pack-release.sh -v 0.1.0 -r 127.0.0.1:5001 --arch amd64 --sync-ssh jenkins
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=lib/mcp-registry.bashinc
source "$SCRIPT_DIR/lib/mcp-registry.bashinc"

VERSION="${VERSION:-local}"
REGISTRY="${GCMCP_REGISTRY:-}"
ARCH="${ARCH:-}"
OUTPUT_DIR=""
SYNC_SSH=""
REMOTE_DEPLOY_DIR=""
SKIP_SYNC=0
REGISTRY_EXPLICIT=0
[ -n "$REGISTRY" ] && REGISTRY_EXPLICIT=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version|-v) VERSION="$2"; shift 2 ;;
    --registry|-r) REGISTRY="$2"; REGISTRY_EXPLICIT=1; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --output-dir|-o) OUTPUT_DIR="$2"; shift 2 ;;
    --sync-ssh) SYNC_SSH="$2"; shift 2 ;;
    --remote-deploy-dir) REMOTE_DEPLOY_DIR="$2"; shift 2 ;;
    --no-sync) SKIP_SYNC=1; shift ;;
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

[ -z "$OUTPUT_DIR" ] && OUTPUT_DIR="$HOME/gc-mcp-${VERSION}"
mkdir -p "$OUTPUT_DIR/scripts/lib" "$OUTPUT_DIR/config" "$OUTPUT_DIR/deployment"

rsync -a --delete \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '.DS_Store' \
  "$ROOT_DIR/deployment/mcp-gateway/" "$OUTPUT_DIR/deployment/mcp-gateway/"

cp "$ROOT_DIR/deployment/config/site.example.json" "$OUTPUT_DIR/config/site.example.json"
cp "$ROOT_DIR/deployment/README.md" "$OUTPUT_DIR/README.md"
cp "$ROOT_DIR/.env.template" "$OUTPUT_DIR/.env.template"
if grep -q '^GCMCP_REGISTRY=' "$OUTPUT_DIR/.env.template"; then
  sed -e "s|^GCMCP_REGISTRY=.*|GCMCP_REGISTRY=${REGISTRY}|" \
      -e "s|^GCMCP_VERSION=.*|GCMCP_VERSION=${VERSION}|" \
      -e "s|^MCP_PLATFORM=.*|MCP_PLATFORM=${PLATFORM}|" \
      "$OUTPUT_DIR/.env.template" > "$OUTPUT_DIR/.env.template.tmp"
  mv "$OUTPUT_DIR/.env.template.tmp" "$OUTPUT_DIR/.env.template"
fi

cp "$ROOT_DIR/scripts/init-env.sh" "$OUTPUT_DIR/scripts/init-env.sh"
cp "$ROOT_DIR/scripts/fleet.sh" "$OUTPUT_DIR/scripts/fleet.sh"
cp "$ROOT_DIR/scripts/pack-offline.sh" "$OUTPUT_DIR/scripts/pack-offline.sh"
cp "$ROOT_DIR/scripts/lib/mcp-registry.bashinc" "$OUTPUT_DIR/scripts/lib/mcp-registry.bashinc"
chmod +x "$OUTPUT_DIR/scripts/"*.sh "$OUTPUT_DIR/deployment/mcp-gateway/mcpctl"

echo "✅ Package created: ${OUTPUT_DIR}"
echo "   GCMCP_REGISTRY=${REGISTRY}  GCMCP_VERSION=${VERSION}  platform=${PLATFORM}"

if [ -n "$SYNC_SSH" ] && [ "$SKIP_SYNC" != 1 ]; then
  if ! command -v rsync >/dev/null 2>&1; then
    echo "❌ rsync not found; install rsync or omit --sync-ssh" >&2
    exit 1
  fi
  rd="${REMOTE_DEPLOY_DIR:-~/$(basename "$OUTPUT_DIR")}"
  echo "📤 rsync → ${SYNC_SSH}:${rd}/ (deploy files only; images stay in warehouse)"
  _ssh_e=(
    ssh
    -o BatchMode=yes
    -o ServerAliveInterval=15
    -o ServerAliveCountMax=12
    -o TCPKeepAlive=yes
    -o Compression=no
  )
  _rsync_ok=0
  _try=1
  _tries="${GCMCP_RSYNC_RETRIES:-5}"
  while [ "$_try" -le "$_tries" ]; do
    if rsync -avz --partial --timeout=120 \
      --exclude='.env' \
      --exclude='.env.local' \
      --exclude='config/site.json' \
      --exclude='state/' \
      --exclude='secrets/' \
      -e "${_ssh_e[*]}" "${OUTPUT_DIR}/" "${SYNC_SSH}:${rd}/"; then
      _rsync_ok=1
      break
    fi
    echo "⚠️  rsync attempt ${_try}/${_tries} failed — retry in 3s…" >&2
    _try=$((_try + 1))
    sleep 3
  done
  if [ "$_rsync_ok" != 1 ]; then
    echo "❌ rsync to ${SYNC_SSH} failed after ${_tries} attempts." >&2
    echo "   Images already in warehouse; retry sync only:" >&2
    echo "   ./scripts/pack-release.sh -v ${VERSION} -r ${REGISTRY} --arch ${ARCH} --sync-ssh ${SYNC_SSH}" >&2
    exit 1
  fi
  echo "✅ Remote package: ${SYNC_SSH}:${rd}"
  echo "   On host: cd ${rd} && ./scripts/init-env.sh && ./scripts/fleet.sh up"
fi
