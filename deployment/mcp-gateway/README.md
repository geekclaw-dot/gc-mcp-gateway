# MCP网关部署包

这份包用于安装、配置和验证一个MCP网关试点。内含Higress、身份适配、合成REST案例和两个动态MCP来源。使用已有SSO或VitaClaw时，按对应配置模板接入。

先在已授权的测试主机安装验证，再按本单位流程进入阿里云UAT或客户环境。真实业务接口接入不包含在本次交付中。

客户管理员使用「企小勤 MCP 安全网关」管理台。默认入口为部署主机的 `http://127.0.0.1:8001`。首次打开时设置管理员，登录后可查看路由和 MCP 工具。页面标识和登录资源随包提供，顶部保留语言切换和账户菜单。

[现场演示步骤](docs/console-demo.zh-CN.md)从网页发布一个只读 REST 工具，提供可粘贴的 OpenAPI 文档和查询命令。

从「配置拓扑」点击节点即可使用原有表单。工具调用和管理台配置变更可在「审计记录」按服务和请求 ID 查询。[操作及保留说明](docs/topology-audit.zh-CN.md)

被调用方的权限、限流和熔断方案见[被调用方治理设计](../../docs/callee-governance-design.zh-CN.md)。

## 从哪里开始

| 使用者 | 入口 |
|---|---|
| 安装和维护的工程师 | [安装配置与运维手册](docs/operator-guide.zh-CN.md) |
| 执行安装的AI | [执行规则](AGENTS.md)与[AI操作步骤](docs/ai-runbook.zh-CN.md) |
| 修改配置的人 | `config/`中的样例、[命令合同](INTERFACE.md) |
| 接入既有VitaClaw | [Host接入与版本](docs/host-integration.zh-CN.md) |
| 核对版本和验证范围 | `release.json`及`docs/verification.md` |

制品仓发布（与 geekclaw-web 对齐）见仓库根目录 `./scripts/build-prod.sh`。现场部署目录用 `./scripts/fleet.sh up` 从 `GCMCP_REGISTRY` 拉镜像。下面仍是原有 `mcpctl` 安装路径。

## Linux主机快速开始

前提：已确认CPU架构和系统，具有可用Docker Engine、Docker Compose及访问目标daemon的权限。安装入口兼容Python 3.7；应用在包内指定的Python镜像运行。`up`复用配置引用且已存在的自有镜像；代码变化需发布新版本镜像并更新引用。`up`会重载适配和演示服务并重启网关，期间会短暂中断。

以下命令在目标Linux主机执行。先确认`default`指向该主机，操作时仍显式传入context：

```sh
docker --context default info
cp config/demo-keycloak.json ../mcp-uat.json
```

编辑`../mcp-uat.json`，设置项目名和空闲端口。运行状态放在包目录外，便于替换安装包并保留数据：

```sh
MCP_CONFIG="$PWD/../mcp-uat.json"
MCP_STATE="$PWD/../mcp-uat-state"
MCP_DOCKER_CONTEXT=default
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" init
# 原生麒麟以 root 安装并使用本例固定版本的 Keycloak 时，容器以 UID 1000 读取私密导入文件
if [ "$(uname -s)" = Linux ] && [ "$(id -u)" = 0 ]; then chown 1000 "$MCP_STATE/secrets/realm.json"; fi
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" check
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" up --context "$MCP_DOCKER_CONTEXT"
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" verify --context "$MCP_DOCKER_CONTEXT" --functional
```

`init`生成本次安装的独立测试凭据；值留在私密状态目录，不显示在命令输出中。默认只绑定本机地址，管理Console不公开到公网。验证通过后，使用配置中的实际地址查看服务。

隔离 Compose 环境可追加[流控验收](docs/operator-guide.zh-CN.md#隔离环境流控验收)，检查限流、并发保护及后端故障恢复。

## 阿里云或客户Kubernetes

使用已有集群、明确的`KUBECONFIG`、`--kube-context`和独立命名空间。外层部署对象为原生Kubernetes资源；Higress逻辑资源以文件形式放入网关实例，不需集群CRD。将本包镜像转入目标可访问的仓库后，按[运维手册](docs/operator-guide.zh-CN.md)渲染并应用；功能验证前需临时转发Gateway和Keycloak端口。本包不会申请ECS、ACK、EIP、SLB或云账号权限。

Compose运行成功与Kubernetes运行成功分别记录。具体实测环境及未覆盖组合以验证记录为准。

## 版本与数据

本地 VitaClaw UAT 使用 PR #104 的等价回移候选，来源见 `release.json`。VitaClaw Host 版本由其部署方管理。网关员工会话模式按[接入说明](docs/host-integration.zh-CN.md)选择与配置匹配的运行时镜像。

保留状态目录和数据卷。更新前先备份；`stop`保留卷。fixtures演示后端的写入结果只存于进程内存，重启后不保证保留。离线转移需携带镜像tar、manifest和containerd恢复脚本；生成状态和私密备份不能放入发布归档。升级、回退、凭据轮换及排障步骤见运维手册。
