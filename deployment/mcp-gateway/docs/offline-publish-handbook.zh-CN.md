# 离线安装与业务接口发布手册

本文依据 `main` 分支的 `mcpctl`、`assets/` 与 `release.json` 编写。当前发布基线是代码包修订 `0.1.0-r2`、镜像版本 `0.1.0`，已验证架构为 `linux/arm64`。`linux/amd64` 可以被配置和导出，但本版本的验收记录为 `NOT_RUN`，不能把 ARM64 的通过结果当作 AMD64 的通过结果。

业务系统保持原有 HTTP 接口。发布动作是把这些接口登记成网关上的一个 MCP server：调用方连接 `POST /mcp`，用 `tools/list` 和 `tools/call` 使用工具，网关再按工具定义请求原来的 HTTP 接口。

## 1. 构建离线安装包

离线交付物分成两份，按目标 CPU 架构各做一套镜像归档：

| 交付物 | 内容 | 是否按架构区分 |
| --- | --- | --- |
| 代码包 | `deployment/mcp-gateway` 目录：`mcpctl`、`assets/`、`config/`、`sources/`、`images/`、`docs/` | 同一份代码包可用于两种架构 |
| 镜像归档 | 该架构的网关、Python、Keycloak、运行时、动态聚合镜像 | 每个架构单独一份 tar，不能混装 |

镜像归档由 `images export` 生成，旁边自动写出两份配套文件：

- `<归档名>.manifest.json`：归档 SHA-256、平台、每张镜像的完整引用和 digest
- `<归档名>.restore-containerd.sh`：containerd 节点的导入与引用恢复脚本

`assets/versions.json` 里写死的网关、Python、Keycloak 摘要只核对过 `linux/arm64`。导出时 `mcpctl` 会检查每张镜像的 `Os/Architecture` 是否等于配置里的 `platform`，不一致就拒绝写出归档。

### 1.1 在有网络的构建机上准备

构建机需要能拉取基础镜像，并且 Docker Engine 支持 OCI 归档。本包按 Docker 29 的 OCI 格式验证过；只提供传统 `docker save` 格式的旧引擎会在导出时失败。

先确认 Docker context 可用：

```sh
docker context ls
docker --context "$CTX" info
docker --context "$CTX" compose version
```

目标架构写在配置的 `platform` 字段，取值为 `linux/arm64` 或 `linux/amd64`。`up` 构建运行时镜像和动态聚合镜像时执行 `docker build --platform <platform>`，拉取配置里显式指定的镜像时执行 `docker pull --platform <platform>`。Mac 的 `uname -m` 是 `arm64` 或 `x86_64`，只说明这台 Mac 自己的 CPU，不决定打出来的镜像架构。Apple Silicon 的 Docker Desktop 可以指定 `linux/arm64`，也可以指定 `linux/amd64`；Intel Mac 同样按 `platform` 指定。

指定架构之后，基础镜像仍必须是该架构的制品。`assets/versions.json` 里的网关、Python、Keycloak 是带 `sha256` 摘要的 ARM64 镜像。摘要指向唯一一层内容，`docker pull --platform linux/amd64` 不能把这三张 ARM64 摘要换成 AMD64。要打 AMD64 包，就在配置的 `images` 里改成 AMD64 引用。导出时会核对每张镜像的 `Os/Architecture` 与 `platform` 一致。

在包目录外复制一份站点配置，避免改动仓库里的样例：

```sh
cd deployment/mcp-gateway
cp config/demo-keycloak.json "$HOME/mcp-build.json"
```

编辑这份配置：

| 字段 | ARM64 | AMD64 |
| --- | --- | --- |
| `platform` | `linux/arm64` | `linux/amd64` |
| `release` | `0.1.0` | `0.1.0`，或使用新的镜像标签，避免和已有 ARM64 本地标签冲突 |
| `images` | 保持 `{}`。网关、Python、Keycloak 使用 `assets/versions.json` 中已核对的 ARM64 摘要 | 必须写入该架构的 `gateway`、`python`、`keycloak` 完整引用。留空会继续使用 ARM64 摘要，导出时因平台不符失败 |
| `project`、端口 | 构建机上不与现有项目冲突即可 | 同左 |

`images` 覆盖示例：

```json
"images": {
  "gateway": "example.invalid/higress/all-in-one@sha256:<amd64摘要>",
  "python": "python@sha256:<amd64摘要>",
  "keycloak": "quay.io/keycloak/keycloak@sha256:<amd64摘要>"
}
```

运行时镜像和动态聚合镜像不写在 `versions.json` 里。名称由发布号生成：`mcp-gateway-runtime:<release>`、`mcp-gateway-dynamic:<release>`。`up` 在本地还没有这两张镜像时，用 `docker build --platform <platform>` 构建；本地已经有同名镜像时直接复用，不会因为换了 `--platform` 而重编。为另一种架构打包时，先删除构建机上同名的另一架构镜像，或改用新的 `release` 标签。

### 1.2 构建镜像并导出

状态目录放在包目录之外。下列变量在同一终端中继续使用。

```sh
PKG=$PWD
CFG="$HOME/mcp-build.json"
STATE="$HOME/mcp-build-state"
CTX=default
./mcpctl --config "$CFG" --state-dir "$STATE" init
./mcpctl --config "$CFG" --state-dir "$STATE" check
./mcpctl --config "$CFG" --state-dir "$STATE" up --context "$CTX"
```

`up` 会拉取或构建缺失镜像并启动一套本机实例，用来确认这套镜像能被当前配置引用。确认后再导出。导出本身不构建镜像，只打包当前 daemon 里已经存在、且架构与 `platform` 一致的镜像。

```sh
./mcpctl --config "$CFG" --state-dir "$STATE" images export \
  --context "$CTX" \
  --output "$HOME/mcp-gateway-images-0.1.0-linux-arm64.tar"
```

AMD64 把输出文件名中的 `arm64` 换成 `amd64`。成功时命令打印三行：`IMAGE EXPORT PASS`、`IMAGE CONTRACT`、`CONTAINERD RESTORE`。

启用演示 Keycloak 时，归档包含五张镜像：网关、Python、Keycloak、运行时、动态聚合。配置里 `keycloak.enabled` 为 `false` 时不包含 Keycloak。目标环境的开关必须和构建时一致，否则导入时清单引用和配置引用对不上。

代码包单独归档，不把镜像 tar、状态目录和 `state/secrets` 打进去：

```sh
tar -C "$PKG/.." -czf "$HOME/mcp-gateway-0.1.0-r2.tar.gz" \
  --exclude 'mcp-gateway/**/state*' \
  mcp-gateway
sha256sum "$HOME/mcp-gateway-0.1.0-r2.tar.gz" \
  "$HOME/mcp-gateway-images-0.1.0-linux-arm64.tar" \
  > "$HOME/SHA256SUMS"
```

构建完成后，把这份已填好 `platform` 的配置一起放进交付目录，例如命名为 `mcp-demo.json`。现场安装直接用这份配置，不再改架构。ARM64 和 AMD64 各出一套：代码包可共用，镜像 tar、清单、恢复脚本和这份配置按架构分开。

转移时带上代码包、镜像 tar、`.manifest.json`、`.restore-containerd.sh`、已填好架构的站点配置和 `SHA256SUMS`。

## 2. Docker 离线安装

本章只讲单机 Docker Compose 安装。目标机不访问镜像仓库。安装前先核对摘要，再导入本套交付里的镜像归档。架构已在构建时写进站点配置和镜像清单，现场不要再改 `platform`。

安装前先确认 Docker 环境，版本要求见第 3 章。

```sh
CTX=default
docker --context "$CTX" version
docker --context "$CTX" compose version
```

本包使用的是 Compose 插件命令 `docker compose`，不是旧的独立命令 `docker-compose`。

### 2.1 核对并解压代码包

使用与目标机架构配套的那套交付物。例如 ARM64：

```sh
DROP=$PWD
CODE=mcp-gateway-0.1.0-r2.tar.gz
IMAGE=mcp-gateway-images-0.1.0-linux-arm64.tar
sha256sum -c SHA256SUMS
tar -xzf "$CODE"
cd mcp-gateway
```

### 2.2 准备站点配置

直接使用构建时随包交付、已写好 `platform` 的站点配置。首次安装默认就能跑：演示 Keycloak，网关本机 `8080`，控制台 `8001`，Keycloak `8081`。

```sh
PKG=$PWD
CFG="$DROP/mcp-demo.json"
STATE="$DROP/state-demo"
umask 077
# 若交付目录里还没有这份配置，可用包内演示模板复制一份；
# ARM64 演示模板已经是 linux/arm64，AMD64 包应随包提供已改好的配置
test -f "$CFG" || cp config/demo-keycloak.json "$CFG"
gw() { python3 "$PKG/mcpctl" --config "$CFG" --state-dir "$STATE" "$@"; }
gw init
gw render
gw check
```

三条命令应依次出现 `INIT PASS`、`RENDER PASS`、`CHECK PASS`。

现场一般不用改配置。只有本机 `8080` / `8001` / `8081` 已被占用时，才改对应端口。接外部身份源或 VitaClaw 以后再换配置模板。

### 2.3 导入镜像并启动

```sh
CTX=default
docker --context "$CTX" info
gw images import --context "$CTX" --input "$DROP/$IMAGE"
gw check --context "$CTX"
gw up --context "$CTX"
```

`images import` 按清单核对导入后的镜像身份，不只看 `docker load` 的返回码。导入的镜像已经存在时，`up` 不会再去仓库拉取。

使用演示 Keycloak、并且以 root 初始化时，Keycloak 进程以 UID 1000 运行，读不到 root 拥有的 `realm.json`。导入后执行：

```sh
KC_IMAGE=$(python3 - <<'PY'
import json
with open("release.json") as f:
    images = json.load(f)["images"]
print(next(i["reference"] for i in images if i["role"] == "keycloak"))
PY
)
KC_UID=$(docker --context "$CTX" run --rm --network none \
  --entrypoint /usr/bin/id "$KC_IMAGE" -u)
if [ "$(id -u)" = 0 ] && [ "$KC_UID" = 1000 ]; then
  chown "$KC_UID" "$STATE/secrets/realm.json"
fi
```

外部身份源不生成演示 realm，跳过这段。

演示身份的功能验收：

```sh
gw verify --context "$CTX" --functional
```

通过时输出 `VERIFY PASS`。外部身份源先跑不带 `--functional` 的 `verify`，再用真实员工令牌分别验证允许调用、无工具许可和令牌过期。

## 3. Docker 安装环境要求

### 3.1 Docker 与 Compose 版本

| 组件 | 要求 | 已验证版本 | 说明 |
| --- | --- | --- | --- |
| Docker Engine | 使用 Docker 29 系列 | `29.6.1` | 麒麟 V10 SP3 ARM64 实测通过。系统自带 Docker 18 会启动失败，不能用 |
| Compose | 使用 Compose 插件，命令为 `docker compose` | `v5.3.0` | 与 Docker 29.6.1 配套验证通过。本包不使用旧的独立命令 `docker-compose` |
| 离线镜像导入/导出 | Docker 支持 OCI 归档 | Docker 29 | 只支持传统 `docker save` 格式的旧引擎，导出和导入都会失败 |

安装前在目标机执行：

```sh
docker --context default version
docker --context default compose version
```

Engine 版本应能看到 `29.x`，Compose 版本应能看到 `v5.x`。版本明显更旧时，先升级再装本包。

### 3.2 其他基础条件

| 项目 | 要求 | 本版本实际情况 |
| --- | --- | --- |
| 主机 Python | 3.7 或以上，只用来跑 `mcpctl` | 麒麟 SP1 使用 Python 3.7.9 |
| 容器内 Python | 由镜像提供，不使用主机 Python 跑网关 | Python 3.12.14 |
| 架构 | 配置里的 `platform`、镜像包、目标机三者一致 | 已验证 `linux/arm64`。`linux/amd64` 尚未验收 |
| 操作系统 | 普通 Linux，能跑 Docker | 麒麟 V10 SP3 ARM64 完成 CLI 与离线导入 |
| 机器规格 | 试点验证机 | 4 vCPU、6 GiB 内存、50 GiB 磁盘。镜像包约 837 MiB，还要留展开和备份空间 |

### 3.3 端口与网络

默认只监听本机回环地址：网关 `8080`、控制台 `8001`、演示 Keycloak `8081`。改地址或端口后，反向代理的上游要一起改。

| 发起方 | 目标 | 要求 |
| --- | --- | --- |
| 运维人员 | 网关主机的 8080、8001、8081 | 默认只在本机回环 |
| 调用方 Host | 网关入口 `/mcp` | 证书受 Host 信任；入口只转发 `/mcp`，并允许流式响应 |
| 网关 | 身份源的令牌查验地址，或 VitaClaw 的 `/auth/validate` 与岗位接口 | 从网关所在网络可解析、证书链完整 |
| 网关 | 业务 REST 地址 | 业务系统接受网关系统凭据，并能识别可信员工标识 |

状态目录和备份按私密文件保管。发布归档里不放状态目录和秘密。

## 4. 将业务服务的 HTTP 接口发布成 MCP server

这一节给现场同事在 **网关控制台** 里操作，不需要敲命令。

打开控制台：浏览器访问 `http://127.0.0.1:8001`（如果安装时改过控制台端口，用实际地址）。

发布结果：业务系统原来的 HTTP 接口还在，控制台把它们登记成 MCP 服务上的工具。发布后，Streamable HTTP 接入地址一般是：

```text
http://127.0.0.1:8080/mcp-servers/<MCP服务名称>
```

### 4.1 先登记业务系统地址

1. 左侧菜单进入「服务来源」。
2. 点「创建服务来源」。
3. 按业务系统地址选类型：
   - 只有 IP：选「固定地址」，「服务地址」填 `IP:端口`，一行一个。
   - 有域名：选「DNS域名」，填域名和端口。
4. 「名称」填好记的名字，例如 `biz-materials`。
5. 保存。

### 4.2 创建 MCP 服务

1. 左侧菜单进入 MCP 管理列表。
2. 点「创建MCP服务」。
3. 按下面填写：
   - 服务名称：例如 `materials`
   - 描述：写清楚这个服务干什么
   - 服务类型：选 `OpenAPI`
   - 后端服务：选刚才登记的业务系统
4. 点「确定」。

保存后进入详情页，可以看到接入点。Streamable HTTP 路径一般是 `/mcp-servers/materials`。

### 4.3 把 HTTP 接口做成工具

1. 打开这个 MCP 服务的详情页。
2. 进「工具」页签，点「编辑工具」。
3. 选「Swagger模式」。
4. 把业务系统的 OpenAPI / Swagger 文档粘贴进去。
5. 点「解析Swagger并合并」。
6. 看预览：工具名、参数、请求方法、路径对不对。
7. 不对就切到「YAML模式」改一下，再保存。

没有 OpenAPI 文档时，直接用「YAML模式」手工加工具，写清：
- 工具名称
- 参数
- 对应的 HTTP 方法、URL、参数放在哪里（query / path 等）

### 4.4 在控制台里确认

1. 详情页「接入点信息」里，复制 Streamable HTTP 地址。
2. 看「工具」列表里是否已有刚发布的工具。
3. 把接入地址交给平台侧联调；联调通过后，员工就能在数字员工里调用这些工具。

如果控制台开了 MCP「请求认证」，还要在详情页给允许访问的消费者授权，否则调用会被拦住。这一项是网关侧的调用方校验，和下一节「外部 IdP 员工认证」不是同一件事。

## 5. 在控制台配置外部 IdP 认证

员工调用 MCP 工具时，请求里会带身份源（IdP）签发的令牌。这一节在控制台里把网关接到行内外部 IdP，让网关能认出这张令牌。

开始前，先向 IdP / 统一认证管理员要齐这些信息：

| 向管理员要什么 | 干什么用 |
| --- | --- |
| Issuer（签发地址） | 核对令牌是不是这家 IdP 发的 |
| JWKS 地址，或 JWKS 公钥内容 | 验令牌签名 |
| 令牌怎么传 | 一般是请求头 `Authorization: Bearer <token>` |
| 员工标识字段 | 通常是令牌里的 `sub`，也可能是工号字段 |
| 网关访问 IdP 的地址和端口 | 用来登记服务来源，让网关能拉到公钥 |

### 5.1 登记 IdP 地址

1. 打开控制台，进入「服务来源」。
2. 点「创建服务来源」。
3. 类型按 IdP 实际地址选「固定地址」或「DNS域名」。
4. 名称例如 `bank-idp`，填 IdP 的地址和端口。
5. 保存。

这一步是让网关能访问 IdP 的公钥地址。IdP 管理员给的如果是完整 JWKS 内容、不需要网关再去拉，这一步可以跳过。

### 5.2 配置 JWT 认证插件

外部 IdP 发给员工的通常是 JWT 访问令牌，在控制台用 JWT 认证插件校验。

1. 打开「插件配置」。
2. 找到 `jwt-auth`（或名称含「JWT 认证」）的插件，点编辑 / 启用。
3. 按管理员给的信息填写，常见项：
   - `issuer`：IdP 的 Issuer，必须和令牌里的 `iss` 一致
   - `jwks`：直接粘贴 JWKS 公钥内容；或配置远程 JWKS，指向上一节登记的 IdP 服务和路径
   - 令牌来源：保持从 `Authorization` 头读取，前缀 `Bearer `
   - 消费者名称：给这次认证起个名字，例如 `bank-employees`
4. 如需把员工 ID 继续往后传，可配置 claims 到请求头，例如把 `sub` 写到员工标识头。
5. 保存。

作用范围选到对应 MCP 路由 / 域名。只对需要员工身份的 MCP 服务生效，不要误开到无关路由。

### 5.3 打开 MCP 服务的访问控制（如需要）

如果现场还要求「只有登记过的调用方能进这个 MCP 服务」：

1. 打开该 MCP 服务详情页。
2. 进入「请求认证」。
3. 开启请求认证。
4. 在「消费者管理」里建好消费者，再回到详情页授权给这个 MCP 服务。

注意：这里的消费者认证，控制台当前主要是 Key Auth（API Key）。它管的是「谁可以调用这个 MCP 入口」，不是替代 IdP 验员工令牌。员工身份仍以第 5.2 节的 IdP / JWT 校验为准。

### 5.4 怎么确认配好了

1. 用一张 **有效的** 员工 IdP 令牌调用 MCP 工具，应能成功。
2. 去掉令牌，或改成乱填的令牌，应被拒绝。
3. 用一张 **过期的** 令牌，应被拒绝。
4. 在 IdP 侧确认：成功那次请求里，员工标识和预期一致。

字段名称、菜单文案以现场控制台版本为准。IdP 如果不是 JWT、而是只支持令牌查验（introspection）接口，把管理员给的查验地址和客户端信息交给平台运维，由运维按现场身份适配方式接入；控制台 JWT 插件覆盖的是 JWT 验签场景。

## 6. 基于 IdP 认证结果，配置谁可以调用 MCP 工具

第 5 节只解决「令牌是不是真的」。这一节解决「这个人能调哪些工具」。

先和业务、IdP 管理员对齐一张权限表，再在控制台落地。例如：

| IdP 角色 / 岗位 | 允许调用的工具 |
| --- | --- |
| 审查岗 `reviewer` | `get_materials`、`get_supplement_status` |
| 审批岗 `approver` | 上面这些，再加上 `register_supplement` |

控制台里建议用「一个岗位对应一个 MCP 服务」的方式配，最好懂，也最好验。

### 6.1 按岗位拆 MCP 服务

1. 打开 MCP 管理。
2. 给每个岗位各建一个 MCP 服务，例如：
   - `materials-reviewer`
   - `materials-approver`
3. 每个服务都选同一个业务后端。
4. 在各自的「工具」里，只保留该岗位允许的工具：
   - 审查岗服务：只留查询类工具
   - 审批岗服务：查询 + 写入类工具
5. 保存。

这样，员工即使拿到入口地址，也只能看到自己这个服务里挂出来的工具。

### 6.2 把 IdP 角色对到网关认证身份

IdP 令牌验过之后，网关要知道「这是审查岗还是审批岗」。在「插件配置」的 `jwt-auth` 里按角色拆消费者：

1. 打开 `jwt-auth` 插件。
2. 为每个岗位建一个消费者，例如：
   - `idp-reviewer`
   - `idp-approver`
3. 每个消费者都填同一家 IdP 的 `issuer` / `jwks`。
4. 用令牌里的角色字段区分岗位。常见做法：
   - 让 IdP 按岗位签发不同受众或不同客户端令牌，消费者按对应规则匹配；或
   - 把角色 claim 映射到请求头，供后续规则识别
5. 保存。

具体靠哪个 claim 区分岗位（例如 `realm_access.roles`、`groups`、自定义岗位字段），以 IdP 管理员给的字段名为准。

### 6.3 给每个 MCP 服务放开对应岗位

1. 打开审查岗 MCP 服务对应的路由 / 插件规则。
2. 在 JWT 认证的鉴权配置里，`allow` 只放 `idp-reviewer`。
3. 打开审批岗 MCP 服务对应规则，`allow` 只放 `idp-approver`。
4. 保存。

效果：
- 审查岗令牌只能进审查岗 MCP 服务，调查询工具
- 审批岗令牌只能进审批岗 MCP 服务，才能调写入工具
- 没有岗位、或岗位不在 `allow` 里的令牌，进不去对应服务

如果现场只有一个 MCP 服务、不按岗位拆分，就在这个服务的规则里把所有允许的岗位消费者都写进 `allow`；工具范围仍尽量按第 6.1 节拆开，避免所有人看见写工具。

### 6.4 可选：限制服务内可见工具名单

在「插件配置」的 MCP Server 插件里，还可以配 `allowTools`：只列出允许调用的工具名。未列出的工具即使定义了也不能调。

适合「一个服务里再收紧一截」的场景。按岗位授权仍优先用第 6.1～6.3 节的拆分方式。

### 6.5 怎么确认授权对了

1. 用审查岗员工令牌：
   - 能调查询工具
   - 不能调写入工具，也不能进审批岗 MCP 服务
2. 用审批岗员工令牌：
   - 能调查询和写入工具
3. 用无岗位或错误岗位令牌：
   - 应被拒绝
4. 业务系统侧再确认：写操作只出现在审批岗调用时

业务对象权限（这份申请单是不是这个员工的）仍由业务系统自己判断。网关这一步只管「这个岗位能不能调这个工具」。

## 7. 在控制台配置限流和熔断

这一节同样只在控制台操作。

限流：限制某个调用方、某个工具每秒能打多少次。  
熔断 / 保护：上游连续出错时，暂时少打或不打，避免把业务系统打挂。

### 7.1 限流

1. 打开控制台，进入「插件配置」。
2. 找到限流相关插件（名称里通常带 `key-rate-limit` 或「限流」）。
3. 点编辑。
4. 按「员工标识 + 工具名」配置每秒次数。键的格式一般是：

```text
<员工user_id>:<工具名>
```

例如某个员工调用 `get_materials`，每秒最多 2 次，就配：

```text
key: <员工user_id>:get_materials
query_per_second: 2
```

5. 保存。

说明：
- `user_id` 用系统里的员工 ID，不要填登录名。
- 一个员工、一个工具各写一条。
- 没写到的组合，不受这条限流规则约束。

### 7.2 熔断和故障摘除

1. 仍在「插件配置」或路由 / 上游相关配置里，找到后端保护、熔断或 outlier 一类配置。
2. 确认作用对象是刚才登记的那个业务服务（不是别的演示服务）。
3. 常见可调项：
   - 同时进行中的请求数上限
   - 等待中的请求数上限
   - 连续多少次 5xx 后摘除
   - 摘除多久后再试
4. 保存后，用正常调用确认业务还能通；再让业务侧配合做一次故障场景确认。

试点环境曾用过的参考值（可按现场再调）：

| 项 | 参考值 |
| --- | --- |
| 并行请求上限 | 2 |
| 等待请求上限 | 1 |
| 连续 5xx | 2 次 |
| 摘除时间 | 5 秒 |

### 7.3 配完怎么看

1. 正常调一次工具，确认还能返回业务结果。
2. 短时间连续猛调同一工具，超限时应被限制（常见是返回 429）。
3. 业务系统故意连续报错时，网关应短暂少打或不打该上游；恢复后再试应能通。

具体菜单名称以现场控制台版本为准。找不到对应项时，把截图和 MCP 服务名称交给平台运维协助定位。
