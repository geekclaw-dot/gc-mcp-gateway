#!/usr/bin/env bash
#
# Pack a fully offline installation bundle for MCP Gateway.
#
# Aligned with geekclaw-web pack-offline shared-layer flow:
#   warehouse audit + docker pull → docker save (shared layers) → install load/push site warehouse.
#
# 前置条件（在构建机上）：
#   1. ./scripts/build-prod.sh -v <版本> [--arch amd64]
#        → 推送到制品仓 …/gcmcpamd|gcmcparm，并生成 ~/gc-mcp-<版本>/
#   2. （推荐）cd ~/gc-mcp-<版本> && ./scripts/fleet.sh up
#   3. 构建机需 docker
#
# Usage:
#   cd ~/gc-mcp-<version> && ./scripts/pack-offline.sh --arch <amd64|arm64>
#   ./scripts/pack-offline.sh -d ~/gc-mcp-<version> --arch amd64
#   ./scripts/pack-offline.sh -v <version> --arch amd64
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/mcp-registry.bashinc
source "$SCRIPT_DIR/lib/mcp-registry.bashinc"

VERSION=""
VERSION_CLI=""
DEPLOY_DIR=""
OUTPUT_DIR=""
ARCH=""
SPLIT_SIZE="950M"
PACK_IMAGES=1
PACK_DEPLOY=1
COMPRESS_ALGO="gzip"
COMPRESS_LEVEL=3

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
log_info()    { echo -e "${BLUE}ℹ️  $*${NC}"; }
log_success() { echo -e "${GREEN}✅ $*${NC}"; }
log_warn()    { echo -e "${YELLOW}⚠️  $*${NC}"; }
log_error()   { echo -e "${RED}❌ $*${NC}" >&2; }
log_step()    { echo -e "${CYAN}${BOLD}━━━ $* ━━━${NC}"; }

show_help() { sed -n '2,22p' "$0" | sed 's/^# \?//'; exit 0; }

normalize_arch() {
  case "$1" in
    amd64|x86_64|linux/amd64) echo "amd64" ;;
    arm64|aarch64|linux/arm64|linux/arm64/v8) echo "arm64" ;;
    *) echo "$1" ;;
  esac
}

read_env_file_kv() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  awk -F= -v k="$key" '
    $1==k {
      sub(/^[^=]*=/, "")
      gsub(/\r/, "")
      gsub(/^"/, ""); gsub(/"$/, "")
      print
      exit
    }
  ' "$file"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -v|--version)     VERSION_CLI="$2"; shift 2 ;;
    -d|--deploy-dir)  DEPLOY_DIR="$2"; shift 2 ;;
    -o|--output-dir)  OUTPUT_DIR="$2"; shift 2 ;;
    --arch)           ARCH="$2"; shift 2 ;;
    --split-size)     SPLIT_SIZE="$2"; shift 2 ;;
    --no-images)      PACK_IMAGES=0; shift ;;
    --no-deploy)      PACK_DEPLOY=0; shift ;;
    --compress)       COMPRESS_ALGO="$2"; shift 2 ;;
    --compress-level) COMPRESS_LEVEL="$2"; shift 2 ;;
    --gzip-level)     COMPRESS_ALGO="gzip"; COMPRESS_LEVEL="$2"; shift 2 ;;
    -h|--help)        show_help ;;
    *) log_error "Unknown option: $1"; exit 1 ;;
  esac
done

case "$COMPRESS_ALGO" in
  gzip|zstd) ;;
  *) log_error "--compress only supports gzip|zstd"; exit 1 ;;
esac
if [[ "$COMPRESS_ALGO" == "zstd" ]] && ! command -v zstd >/dev/null 2>&1; then
  log_error "zstd not found; use --compress gzip"; exit 1
fi

if [[ -z "$DEPLOY_DIR" ]]; then
  if [[ -n "$VERSION_CLI" ]]; then
    DEPLOY_DIR="$HOME/gc-mcp-${VERSION_CLI}"
  elif [[ "$(basename "$SCRIPT_DIR")" == "scripts" && -x "$SCRIPT_DIR/../deployment/mcp-gateway/mcpctl" ]]; then
    DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
  else
    log_error "无法推断部署目录。请在 ~/gc-mcp-<version>/ 下执行：./scripts/pack-offline.sh --arch …"
    exit 1
  fi
fi
DEPLOY_DIR="${DEPLOY_DIR%/}"
[[ -d "$DEPLOY_DIR" ]] || { log_error "Deploy dir not found: $DEPLOY_DIR"; exit 1; }

ENV_FILE="$DEPLOY_DIR/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  if [[ -x "$DEPLOY_DIR/scripts/init-env.sh" ]]; then
    log_warn ".env 不存在，临时调用 init-env.sh 生成（离线包不会包含 .env）"
    ( cd "$DEPLOY_DIR" && ./scripts/init-env.sh )
  else
    log_error "Neither .env nor init-env.sh found under $DEPLOY_DIR"
    exit 1
  fi
fi

VERSION="$(read_env_file_kv "$ENV_FILE" GCMCP_VERSION)"
VERSION="${VERSION//[$'\t\r\n']/}"
[[ -n "$VERSION" ]] || { log_error "未能解析版本（GCMCP_VERSION）"; exit 1; }

GCMCP_REGISTRY="$(read_env_file_kv "$ENV_FILE" GCMCP_REGISTRY)"
GCMCP_REGISTRY="${GCMCP_REGISTRY//[$'\t\r\n']/}"
if [[ -z "$GCMCP_REGISTRY" ]]; then
  log_error "GCMCP_REGISTRY unset in ${ENV_FILE}"
  exit 1
fi
case "$GCMCP_REGISTRY" in
  local|local/*)
    log_error "GCMCP_REGISTRY=${GCMCP_REGISTRY} 是构建中间名；离线包应使用仓库前缀"
    exit 1
    ;;
esac
log_info "制品仓 GCMCP_REGISTRY=${GCMCP_REGISTRY}"
log_info "部署目录: ${DEPLOY_DIR}"
log_info "版本: ${VERSION}"

command -v docker >/dev/null 2>&1 || { log_error "docker not found in PATH"; exit 1; }

IMAGES=()
while IFS= read -r _line; do
  [[ -n "$_line" ]] && IMAGES+=("$_line")
done < <(mcp_image_refs "$GCMCP_REGISTRY" "$VERSION")
[[ ${#IMAGES[@]} -gt 0 ]] || { log_error "未能解析镜像列表"; exit 1; }

if [[ -n "$ARCH" ]]; then
  ARCH="$(normalize_arch "$ARCH")"
else
  case "$GCMCP_REGISTRY" in
    *gcmcpamd*) ARCH="amd64" ;;
    *gcmcparm*) ARCH="arm64" ;;
    *) ARCH="$(normalize_arch "$(uname -m)")" ;;
  esac
  log_warn "未指定 --arch，推断为 ${ARCH}"
fi
case "$ARCH" in
  amd64|arm64) ;;
  *) log_error "unsupported --arch: $ARCH"; exit 1 ;;
esac

OUTPUT_DIR="${OUTPUT_DIR:-$HOME/gc-mcp-${VERSION}-offline-${ARCH}}"
OUTPUT_DIR="${OUTPUT_DIR%/}"
PACKAGE_NAME="gc-mcp-${VERSION}-offline-${ARCH}"
DEPLOY_TGZ="$OUTPUT_DIR/deploy.tar.gz"
MANIFEST="$OUTPUT_DIR/MANIFEST.txt"
INSTALLER="$OUTPUT_DIR/install.sh"
CHECKSUMS="$OUTPUT_DIR/checksums.sha256"
IMAGES_LIST="$OUTPUT_DIR/images.list"
if [[ "$COMPRESS_ALGO" == "gzip" ]]; then
  IMAGES_ARCHIVE="$OUTPUT_DIR/images.tar.gz"
  IMAGES_PART_PREFIX="images.tar.gz.part-"
else
  IMAGES_ARCHIVE="$OUTPUT_DIR/images.tar.zst"
  IMAGES_PART_PREFIX="images.tar.zst.part-"
fi

if [[ -e "$OUTPUT_DIR" ]]; then
  if [[ "$PACK_IMAGES" -eq 0 ]]; then
    log_warn "$OUTPUT_DIR 已存在；--no-images 保留镜像介质，重建 deploy/MANIFEST/install"
    rm -f "$DEPLOY_TGZ" "$MANIFEST" "$INSTALLER" "$CHECKSUMS" \
      "$OUTPUT_DIR/mcp-registry.bashinc" "$OUTPUT_DIR/PACK_DONE"
  else
    log_warn "$OUTPUT_DIR 已存在，将清空重建"
    rm -rf "$OUTPUT_DIR"
  fi
fi
mkdir -p "$OUTPUT_DIR"

if [[ "$PACK_IMAGES" -eq 1 ]]; then
  log_step "Step 3.2: docker save → images.tar.${COMPRESS_ALGO} (shared layers)"
  mcp_registry_ensure_login "$GCMCP_REGISTRY" || true
  log_step "Step 3.2a: registry audit (${#IMAGES[@]} refs)"
  if ! mcp_registry_audit_refs "${IMAGES[@]}"; then
    log_error "制品仓 tag 体检失败：禁止用过期本机层凑包。"
    exit 1
  fi
  log_step "Step 3.2b: docker pull from warehouse"
  for img in "${IMAGES[@]}"; do
    log_info "↻ docker pull $img"
    docker pull "$img"
  done
  printf '%s\n' "${IMAGES[@]}" > "$IMAGES_LIST"
  if [[ "$COMPRESS_ALGO" == "gzip" ]]; then
    docker save "${IMAGES[@]}" | gzip -"${COMPRESS_LEVEL}" > "$IMAGES_ARCHIVE"
  else
    docker save "${IMAGES[@]}" | zstd -T0 -"${COMPRESS_LEVEL}" -c > "$IMAGES_ARCHIVE"
  fi
  size_bytes=$(wc -c < "$IMAGES_ARCHIVE" | tr -d ' ')
  log_info "压缩后: $(du -h "$IMAGES_ARCHIVE" | cut -f1)"
  if [[ "$SPLIT_SIZE" != "0" && "$size_bytes" -ge $((1024 * 1024 * 1024)) ]]; then
    base_name="$(basename "$IMAGES_ARCHIVE")"
    ( cd "$OUTPUT_DIR" && split -b "$SPLIT_SIZE" -a 3 "$base_name" "$IMAGES_PART_PREFIX" )
    rm -f "$IMAGES_ARCHIVE"
  fi
  log_success "镜像介质已就绪（docker-save-shared-v1）"
else
  log_warn "Step 3.2 跳过（--no-images）"
  [[ -f "$IMAGES_LIST" ]] || printf '%s\n' "${IMAGES[@]}" > "$IMAGES_LIST"
fi

if [[ "$PACK_DEPLOY" -eq 1 ]]; then
  log_step "Step 3.3: 打包部署目录 $DEPLOY_DIR"
  DEPLOY_PARENT="$(dirname "$DEPLOY_DIR")"
  DEPLOY_BASENAME="$(basename "$DEPLOY_DIR")"
  TAR_EXCLUDES=(
    --exclude="${DEPLOY_BASENAME}/.env"
    --exclude="${DEPLOY_BASENAME}/config/site.json"
    --exclude="${DEPLOY_BASENAME}/state"
    --exclude="${DEPLOY_BASENAME}/secrets"
    --exclude="${DEPLOY_BASENAME}/.DS_Store"
    --exclude="${DEPLOY_BASENAME}/**/.DS_Store"
  )
  tar -C "$DEPLOY_PARENT" "${TAR_EXCLUDES[@]}" -czf "$DEPLOY_TGZ" "$DEPLOY_BASENAME"
  log_success "部署目录大小: $(du -h "$DEPLOY_TGZ" | cut -f1)"
else
  log_warn "Step 3.3 跳过（--no-deploy）"
fi

log_step "Step 3.4: 生成 MANIFEST"
{
  echo "package: $PACKAGE_NAME"
  echo "version: $VERSION"
  echo "arch:    $ARCH"
  echo "built_at: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "host:    $(uname -srm)"
  echo "deploy_basename: $(basename "$DEPLOY_DIR")"
  echo "gcmcp_registry: ${GCMCP_REGISTRY}"
  echo "image_format: docker-save-shared-v1"
  echo ""
  echo "# images (${#IMAGES[@]}) — docker save shares layers across these refs"
  for img in "${IMAGES[@]}"; do
    echo "$img"
  done
} > "$MANIFEST"

cp -f "$SCRIPT_DIR/lib/mcp-registry.bashinc" "$OUTPUT_DIR/mcp-registry.bashinc"

log_step "Step 3.5: 生成离线安装脚本 install.sh"
cat > "$INSTALLER" <<'INSTALL_EOF'
#!/usr/bin/env bash
#
# MCP Gateway 离线安装脚本
#
# 用法：
#   ./install.sh
#   ./install.sh --registry 127.0.0.1:5001
#   SKIP_LOAD=1 ./install.sh
#
set -euo pipefail
HOME="${HOME:-/root}"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()    { echo -e "${BLUE}ℹ️  $*${NC}"; }
ok()      { echo -e "${GREEN}✅ $*${NC}"; }
warn()    { echo -e "${YELLOW}⚠️  $*${NC}"; }
err()     { echo -e "${RED}❌ $*${NC}" >&2; }
step()    { echo -e "${CYAN}${BOLD}━━━ $* ━━━${NC}"; }

ARG_TARGET=""
REGISTRY_CLI="${GCMCP_TARGET_REGISTRY:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --registry)
      REGISTRY_CLI="${2:-}"
      [[ -n "$REGISTRY_CLI" ]] || { err "--registry 需要仓库地址（如 127.0.0.1:5001）"; exit 1; }
      shift 2
      ;;
    --registry=*)
      REGISTRY_CLI="${1#*=}"
      shift
      ;;
    -h|--help)
      sed -n '3,10p' "$0"
      exit 0
      ;;
    -*)
      err "未知选项: $1"; exit 1
      ;;
    *)
      ARG_TARGET="$1"; shift
      ;;
  esac
done

[[ -f MANIFEST.txt ]] || { err "MANIFEST.txt 缺失，包不完整"; exit 1; }
if [[ ! -f PACK_DONE ]]; then
  err "PACK_DONE 缺失：此离线包未完整生成。"
  exit 1
fi

PKG_VERSION="$(awk -F': *' '$1=="version"{print $2}' MANIFEST.txt)"
PKG_ARCH="$(awk -F': *' '$1=="arch"{print $2}' MANIFEST.txt)"
DEPLOY_BASENAME="$(awk -F': *' '$1=="deploy_basename"{print $2}' MANIFEST.txt)"
[[ -z "$DEPLOY_BASENAME" ]] && DEPLOY_BASENAME="gc-mcp-${PKG_VERSION}"

if [[ -z "$ARG_TARGET" ]]; then
  TARGET_DIR="${HOME}/${DEPLOY_BASENAME}"
else
  if [[ "$(basename "$ARG_TARGET")" == "$DEPLOY_BASENAME" ]]; then
    TARGET_DIR="$ARG_TARGET"
  else
    TARGET_DIR="${ARG_TARGET%/}/$DEPLOY_BASENAME"
  fi
fi

step "MCP Gateway 离线安装  v=${PKG_VERSION}  arch=${PKG_ARCH}"
info "包目录:   $HERE"
info "部署到:   $TARGET_DIR"

if [[ "${SKIP_VERIFY:-0}" != "1" ]] && [[ -f checksums.sha256 ]]; then
  step "1/4 校验文件完整性"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c checksums.sha256
  else
    shasum -a 256 -c checksums.sha256
  fi
  ok "校验通过"
else
  warn "已跳过 sha256 校验"
fi

load_images() {
  if compgen -G "images.tar.gz.part-*" >/dev/null; then
    cat $(ls images.tar.gz.part-* | sort) | gunzip -c | docker load
  elif [[ -f images.tar.gz ]]; then
    gunzip -c images.tar.gz | docker load
  elif compgen -G "images.tar.zst.part-*" >/dev/null; then
    command -v zstd >/dev/null 2>&1 || { err "zstd required"; exit 1; }
    cat $(ls images.tar.zst.part-* | sort) | zstd -d -c | docker load
  elif [[ -f images.tar.zst ]]; then
    command -v zstd >/dev/null 2>&1 || { err "zstd required"; exit 1; }
    zstd -d -c images.tar.zst | docker load
  else
    err "未找到 images.tar.gz / images.tar.zst（或分片）"
    exit 1
  fi
}

if [[ "${SKIP_LOAD:-0}" != "1" ]]; then
  step "2/4 docker load（docker-save-shared-v1）"
  command -v docker >/dev/null 2>&1 || { err "docker 未安装"; exit 1; }
  docker info >/dev/null 2>&1 || { err "docker daemon 未运行"; exit 1; }
  load_images
  ok "docker load 完成"
else
  warn "已跳过 docker load (SKIP_LOAD=1)"
fi

if [[ "${SKIP_DEPLOY:-0}" != "1" ]]; then
  step "3/4 展开部署目录"
  [[ -f deploy.tar.gz ]] || { err "缺少 deploy.tar.gz"; exit 1; }
  PARENT_DIR="$(dirname "$TARGET_DIR")"
  mkdir -p "$PARENT_DIR"
  if [[ -d "$TARGET_DIR" ]]; then
    warn "目标已存在，跳过解压: $TARGET_DIR"
  else
    TARGET_BASENAME="$(basename "$TARGET_DIR")"
    if [[ "$TARGET_BASENAME" == "$DEPLOY_BASENAME" ]]; then
      tar -xzf deploy.tar.gz -C "$PARENT_DIR"
    else
      TMP="$(mktemp -d "${PARENT_DIR}/.gc-mcp-extract.XXXXXX")"
      tar -xzf deploy.tar.gz -C "$TMP"
      mv "$TMP/$DEPLOY_BASENAME" "$TARGET_DIR"
      rmdir "$TMP" 2>/dev/null || true
    fi
    ok "部署目录已就绪: $TARGET_DIR"
  fi
else
  warn "已跳过部署目录展开 (SKIP_DEPLOY=1)"
fi

read_env_kv() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  awk -F= -v k="$key" '$1==k { sub(/^[^=]*=/, ""); gsub(/^"/,""); gsub(/"$/,""); print; exit }' "$file"
}

if [[ "${SKIP_START:-0}" == "1" ]]; then
  warn "已跳过推仓 / init-env (SKIP_START=1)"
elif [[ ! -d "$TARGET_DIR" ]]; then
  warn "部署目录不存在，跳过启动"
else
  step "4/4 docker retag/push 现场仓 → init-env"
  REG_INC="${TARGET_DIR}/scripts/lib/mcp-registry.bashinc"
  [[ -f "$REG_INC" ]] || REG_INC="${HERE}/mcp-registry.bashinc"
  [[ -f "$REG_INC" ]] || { err "缺少 mcp-registry.bashinc"; exit 1; }
  # shellcheck disable=SC1090
  source "$REG_INC"

  ENV_TEMPLATE="${TARGET_DIR}/.env.template"
  OLD_REGISTRY="$(read_env_kv "$ENV_TEMPLATE" GCMCP_REGISTRY)"
  if [[ -z "$OLD_REGISTRY" ]]; then
    SAMPLE="$(awk '/^# images /{p=1;next} p && NF{print $1; exit}' MANIFEST.txt || true)"
    if [[ -n "$SAMPLE" ]]; then
      OLD_REGISTRY="$(printf '%s\n' "$SAMPLE" | sed -E 's#^([^/]+/[^/]+)/.*#\1#')"
    fi
  fi

  if [[ -z "${REGISTRY_CLI:-}" ]]; then
    REGISTRY_CLI="$(mcp_registry_temp_host)"
    info "未指定 --registry，使用默认仓库地址: ${REGISTRY_CLI}"
  fi
  NEW_REGISTRY="$(mcp_offline_resolve_registry_prefix "${REGISTRY_CLI}" "${PKG_ARCH}")" || exit 1
  NEW_REGISTRY="${NEW_REGISTRY%/}"
  info "目标仓前缀: ${NEW_REGISTRY}（arch=${PKG_ARCH}）"
  if mcp_registry_is_local_prefix "$NEW_REGISTRY"; then
    err "目标仓不能是 local/: ${NEW_REGISTRY}"; exit 1
  fi
  mcp_registry_ensure_login "$NEW_REGISTRY" || exit 1
  if ! mcp_registry_probe "$NEW_REGISTRY"; then
    err "现场仓不可达: ${NEW_REGISTRY}"; exit 1
  fi

  if [[ "${SKIP_LOAD:-0}" != "1" ]]; then
    SRC_IMGS=()
    while IFS= read -r _line; do
      [[ -n "$_line" ]] && SRC_IMGS+=("$_line")
    done < <(
      if [[ -f images.list ]]; then
        grep -v '^[[:space:]]*$' images.list
      else
        awk '/^# images /{p=1;next} p && NF && $1 !~ /^#/{print $1}' MANIFEST.txt
      fi
    )
    [[ ${#SRC_IMGS[@]} -gt 0 ]] || { err "无镜像列表可推仓"; exit 1; }
    for src in "${SRC_IMGS[@]}"; do
      dest="$(mcp_registry_rewrite_ref "$src" "$OLD_REGISTRY" "$NEW_REGISTRY")"
      info "→ docker tag $src → $dest"
      docker tag "$src" "$dest"
      if ! docker push "$dest"; then
        err "docker push 失败: $dest"
        exit 1
      fi
    done
    ok "已推入现场仓 ${NEW_REGISTRY}"
  else
    warn "SKIP_LOAD=1：假设仓内已有镜像，仅写 init-env"
  fi

  (
    cd "$TARGET_DIR"
    chmod +x scripts/*.sh deployment/mcp-gateway/mcpctl 2>/dev/null || true
    ./scripts/init-env.sh --registry "$NEW_REGISTRY"
  )

  echo ""
  ok "离线安装完成  GCMCP_REGISTRY=${NEW_REGISTRY}"
  echo ""
  echo "下一步："
  echo "  cd $TARGET_DIR"
  echo "  # 填写 VitaClaw 地址后"
  echo "  ./scripts/fleet.sh up"
  echo ""
fi
INSTALL_EOF
chmod +x "$INSTALLER"

(
  cd "$OUTPUT_DIR"
  files=()
  [[ -f "deploy.tar.gz" ]] && files+=("deploy.tar.gz")
  [[ -f "images.tar.gz" ]] && files+=("images.tar.gz")
  [[ -f "images.tar.zst" ]] && files+=("images.tar.zst")
  for f in images.tar.gz.part-* images.tar.zst.part-*; do
    [[ -f "$f" ]] && files+=("$f")
  done
  [[ -f "images.list" ]] && files+=("images.list")
  [[ -f "mcp-registry.bashinc" ]] && files+=("mcp-registry.bashinc")
  [[ -f "install.sh" ]] && files+=("install.sh")
  [[ -f "MANIFEST.txt" ]] && files+=("MANIFEST.txt")
  if [[ ${#files[@]} -gt 0 ]]; then
    if command -v sha256sum >/dev/null 2>&1; then
      sha256sum "${files[@]}" > checksums.sha256
    else
      shasum -a 256 "${files[@]}" > checksums.sha256
    fi
  fi
)

{
  echo "PACK_OFFLINE_COMPLETED"
  echo "version=$VERSION"
  echo "arch=$ARCH"
  echo "image_format=docker-save-shared-v1"
  echo "completed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "host=$(hostname)"
} > "$OUTPUT_DIR/PACK_DONE"

log_step "完成"
log_success "离线包目录: $OUTPUT_DIR"
echo ""
( cd "$OUTPUT_DIR" && ls -lh )
echo ""
echo "总大小: $(du -sh "$OUTPUT_DIR" | cut -f1)"
echo ""
echo "下一步："
echo "  rsync -avP --partial $OUTPUT_DIR/ user@offline-host:~/$PACKAGE_NAME/"
echo "  # 离线机: cd ~/$PACKAGE_NAME && ./install.sh [--registry 127.0.0.1:5001]"
echo ""
