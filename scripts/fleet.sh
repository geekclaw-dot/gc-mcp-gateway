#!/usr/bin/env bash
#
# Deploy-time fleet for MCP Gateway (same idea as geekclaw-web):
# read warehouse from .env, pull images, never build.
#
# Usage (from deploy dir, e.g. ~/gc-mcp-0.1.0):
#   ./scripts/fleet.sh up
#   ./scripts/fleet.sh pull
#   ./scripts/fleet.sh down|restart|logs|ps
#   FLEET_PULL=never ./scripts/fleet.sh up
#
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
# shellcheck source=lib/mcp-registry.bashinc
source "$ROOT_DIR/scripts/lib/mcp-registry.bashinc"

ENV_FILE="$ROOT_DIR/.env"
MCPCTL="$ROOT_DIR/deployment/mcp-gateway/mcpctl"
SITE_FILE="$ROOT_DIR/config/site.json"

if [ $# -lt 1 ]; then
  echo "Usage: ./scripts/fleet.sh <up|down|restart|logs|ps|pull>"
  exit 1
fi

ACTION="$1"
shift || true

if [ ! -f "$ENV_FILE" ]; then
  if [ -x "$ROOT_DIR/scripts/init-env.sh" ]; then
    echo "📄 .env missing — running init-env.sh"
    "$ROOT_DIR/scripts/init-env.sh"
  else
    echo "❌ .env missing" >&2
    exit 1
  fi
fi

# Stamp warehouse refs every time so upgrades pick up GCMCP_REGISTRY/VERSION.
"$ROOT_DIR/scripts/init-env.sh" >/dev/null

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

case "${GCMCP_REGISTRY:-}" in
  local|local/*)
    echo "❌ GCMCP_REGISTRY=${GCMCP_REGISTRY} is a build intermediate; refuse to start." >&2
    echo "   Set warehouse prefix in .env, e.g. GCMCP_REGISTRY=127.0.0.1:5001/gcmcpamd" >&2
    exit 1
    ;;
  "")
    echo "❌ GCMCP_REGISTRY is unset in .env" >&2
    exit 1
    ;;
esac

if [ -z "${GCMCP_VERSION:-}" ]; then
  echo "❌ GCMCP_VERSION is unset in .env" >&2
  exit 1
fi

CONTEXT="${MCP_DOCKER_CONTEXT:-default}"
STATE_DIR="${MCP_STATE:-$HOME/gc-mcp-state}"
PLATFORM="${MCP_PLATFORM:-linux/amd64}"
case "$GCMCP_REGISTRY" in
  *gcmcpamd*) PLATFORM="linux/amd64" ;;
  *gcmcparm*) PLATFORM="linux/arm64" ;;
esac

echo "📦 GCMCP_REGISTRY=${GCMCP_REGISTRY}  GCMCP_VERSION=${GCMCP_VERSION}  platform=${PLATFORM}"
echo "🧭 state=${STATE_DIR}  context=${CONTEXT}"

mcp() {
  python3 "$MCPCTL" --config "$SITE_FILE" --state-dir "$STATE_DIR" "$@"
}

pull_images() {
  mcp_registry_ensure_login "$GCMCP_REGISTRY" || true
  local ref
  while IFS= read -r ref; do
    [[ -n "$ref" ]] || continue
    echo "📥 docker pull --platform ${PLATFORM} ${ref}"
    docker pull --platform "$PLATFORM" "$ref"
  done < <(mcp_image_refs "$GCMCP_REGISTRY" "$GCMCP_VERSION")
}

compose_project() {
  python3 - "$SITE_FILE" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["project"])
PY
}

case "$ACTION" in
  pull)
    pull_images
    ;;
  up)
    for arg in "$@"; do
      if [ "$arg" = "--build" ]; then
        echo "❌ fleet up refuses --build. Push via build-prod -r <warehouse>, then fleet up." >&2
        exit 1
      fi
    done
    pull_policy="${FLEET_PULL:-always}"
    case "$pull_policy" in
      0|no|false|off|skip|never) ;;
      *) pull_images ;;
    esac
    export MCP_NO_BUILD=1
    mcp up --context "$CONTEXT"
    ;;
  down|stop)
    mcp stop --context "$CONTEXT"
    ;;
  restart)
    mcp stop --context "$CONTEXT" || true
    exec "$0" up "$@"
    ;;
  logs)
    project="$(compose_project)"
    docker --context "$CONTEXT" compose --project-name "$project" \
      --file "$STATE_DIR/compose.yaml" logs -f "$@"
    ;;
  ps)
    project="$(compose_project)"
    docker --context "$CONTEXT" compose --project-name "$project" \
      --file "$STATE_DIR/compose.yaml" ps "$@"
    ;;
  *)
    echo "Unknown action: $ACTION" >&2
    echo "Usage: ./scripts/fleet.sh <up|down|restart|logs|ps|pull>" >&2
    exit 1
    ;;
esac
