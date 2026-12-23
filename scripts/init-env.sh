#!/usr/bin/env bash
#
# Initialize environment for MCP Gateway deployment.
#
# Creates .env from .env.template when missing, and stamps warehouse image refs
# into config/site.json. Site auth URLs already written by the operator are kept.
#
# Usage:
#   ./scripts/init-env.sh
#   ./scripts/init-env.sh --registry 127.0.0.1:5001/gcmcpamd --version 0.1.0
#   ./scripts/init-env.sh --force
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

ENV_FILE="$ROOT_DIR/.env"
ENV_TEMPLATE="$ROOT_DIR/.env.template"
SITE_FILE="$ROOT_DIR/config/site.json"
SITE_TEMPLATE="$ROOT_DIR/config/site.example.json"

FORCE=0
SET_REGISTRY=""
SET_VERSION=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --force|-f) FORCE=1; shift ;;
    --registry|-r) SET_REGISTRY="$2"; shift 2 ;;
    --version|-v) SET_VERSION="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,14p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *)
      echo "❌ Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

if [ ! -f "$ENV_TEMPLATE" ]; then
  echo "❌ .env.template not found in $ROOT_DIR" >&2
  exit 1
fi

echo "📋 MCP Gateway environment initialization"
echo ""

if [ ! -f "$ENV_FILE" ] || [ "$FORCE" = 1 ]; then
  cp "$ENV_TEMPLATE" "$ENV_FILE"
  echo "  wrote .env from .env.template"
else
  echo "  keeping existing .env"
fi

upsert_env() {
  local key="$1" value="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    local tmp
    tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{done=0} $0 ~ "^"k"=" {print k"="v; done=1; next} {print} END{if(!done) print k"="v}' "$ENV_FILE" > "$tmp"
    mv "$tmp" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  fi
}

[ -n "$SET_REGISTRY" ] && upsert_env GCMCP_REGISTRY "$SET_REGISTRY"
[ -n "$SET_VERSION" ] && upsert_env GCMCP_VERSION "$SET_VERSION"

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [ -z "${GCMCP_REGISTRY:-}" ] || [ -z "${GCMCP_VERSION:-}" ]; then
  echo "❌ GCMCP_REGISTRY / GCMCP_VERSION missing in .env" >&2
  exit 1
fi

mkdir -p "$ROOT_DIR/config"
if [ ! -f "$SITE_FILE" ]; then
  if [ ! -f "$SITE_TEMPLATE" ]; then
    echo "❌ config/site.example.json missing" >&2
    exit 1
  fi
  cp "$SITE_TEMPLATE" "$SITE_FILE"
  echo "  wrote config/site.json from site.example.json"
else
  echo "  keeping existing config/site.json"
fi

python3 - "$SITE_FILE" "$ENV_FILE" <<'PY'
import json, sys
from pathlib import Path

site_path = Path(sys.argv[1])
env_path = Path(sys.argv[2])
env = {}
for raw in env_path.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    env[key] = value.strip().strip('"').strip("'")

site = json.loads(site_path.read_text(encoding="utf-8"))
registry = env.get("GCMCP_REGISTRY", "").rstrip("/")
version = env.get("GCMCP_VERSION", "")
platform = env.get("MCP_PLATFORM") or site.get("platform") or "linux/amd64"
site["release"] = version or site.get("release")
site["platform"] = platform
site["project"] = env.get("MCP_PROJECT") or site.get("project") or "mcp-gateway"
site["bind_address"] = env.get("MCP_BIND") or site.get("bind_address")
site["console_bind_address"] = env.get("MCP_CONSOLE_BIND") or site.get("console_bind_address")
site.setdefault("gateway", {})
if env.get("MCP_GATEWAY_PORT"):
    site["gateway"]["port"] = int(env["MCP_GATEWAY_PORT"])
if env.get("MCP_CONSOLE_PORT"):
    site["gateway"]["console_port"] = int(env["MCP_CONSOLE_PORT"])
auth = site.setdefault("auth", {})
if env.get("MCP_VALIDATE_URL"):
    current = auth.get("validate_url", "")
    if (not current) or "REPLACE_ME" in current or "example.invalid" in current:
        auth["validate_url"] = env["MCP_VALIDATE_URL"]
if env.get("MCP_PERSONA_URL"):
    current = auth.get("persona_url", "")
    if (not current) or "REPLACE_ME" in current or "example.invalid" in current:
        auth["persona_url"] = env["MCP_PERSONA_URL"]
if env.get("MCP_AGENT_ID"):
    current = auth.get("agent_id", "")
    if (not current) or current == "REPLACE_ME":
        auth["agent_id"] = env["MCP_AGENT_ID"]
site["images"] = {
    "gateway": "%s/higress-all-in-one:2.2.5" % registry,
    "python": "%s/python:3.12.14" % registry,
    "keycloak": "%s/keycloak:26.8.2" % registry,
    "runtime": "%s/mcp-gateway-runtime:%s" % (registry, version),
    "dynamic": "%s/mcp-gateway-dynamic:%s" % (registry, version),
}
site_path.write_text(json.dumps(site, indent=2, sort_keys=False) + "\n", encoding="utf-8")
print("  stamped warehouse images into config/site.json")
print("  GCMCP_REGISTRY=%s  GCMCP_VERSION=%s  platform=%s" % (registry, version, platform))
auth_url = auth.get("validate_url", "")
if "REPLACE_ME" in auth_url or "example.invalid" in auth_url:
    print("  ⚠️  fill VitaClaw URLs in .env / config/site.json before fleet up")
PY

echo ""
echo "✅ init-env complete"
echo "   next: edit .env if needed, then ./scripts/fleet.sh up"
