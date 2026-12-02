# 安装配置与运维手册

## 1. 安装前确认

确定目标是普通Linux主机，还是已有Kubernetes集群。记录OS、CPU、容器运行时和实际环境名称；本次镜像包为ARM64。AMD64须另备目标架构镜像并更新配置引用，再独立验证，不能直接复用ARM64网关摘要。

Linux路径需要可用的Docker Engine和Compose；Kubernetes路径需要kubectl、授权的kubeconfig、命名空间权限及可用存储类。先执行只读连通检查，确认目标后再写入。麒麟V10 SP3本机实测使用Docker29.6.1；系统自带Docker18曾触发应用线程失败，不能直接按该旧运行时交付。

云账号、集群凭据、业务密钥由目标环境运维保管。传给AI的是授权范围、文件路径和非敏感配置，凭据正文留在目标主机。

## 2. 选择配置

| 配置 | 用途 | 要补齐的内容 |
|---|---|---|
| `config/demo-keycloak.json` | 合成REST、开源Keycloak和动态MCP演示 | 项目名、地址、端口、目标架构与镜像 |
| `config/external-oidc.example.json` | 使用已有OIDC身份源 | 校验地址、client id、私密文件路径和角色映射 |
| `config/vitaclaw-session.example.json` | 使用既有VitaClaw身份会话 | 身份验证、岗位查询地址和明确Agent配置 |

样例中的占位符要先替换；检查失败时不能将演示身份当作真实身份的自动降级。发现工具使用平台凭据，调用工具使用员工身份，业务系统收到独立系统凭据。

`assets/policy.template.json`维护工具清单和角色授权，`assets/gateway/mcp-server.json`维护MCP工具定义及REST映射。`sources/fixtures/openapi.json`是接口样例，不会自动转换成已发布的MCP工具；修改工具时应更新配置源并重新渲染。试点样例只有合成数据；真实API的字段、对象权限及写入契约在客户接入阶段另行确认。

## 3. Linux／ECS安装

解压到可版本化的应用目录，将运行状态放在外部固定目录。按README执行`init`、`check`、`up`、`verify --functional`。所有Docker命令都显式选择context，脚本不会切换全局context。

首先检查：

```sh
docker --context "$MCP_DOCKER_CONTEXT" info
docker --context "$MCP_DOCKER_CONTEXT" compose version
```

`up`会复用配置引用且本机已存在的自有镜像，仅在镜像缺失时拉取或构建。代码变化要发布新版本镜像并更新配置中的镜像引用；沿用旧引用会继续使用已有镜像。首次构建动态聚合运行镜像时需取得锁定依赖；离线目标应使用已构建、核对过的镜像归档。

试点配置将Envoy工作线程固定为2，使用镜像已有的`GATEWAY_CONCURRENCY`参数。本包已验证合成场景下的并发溢出拒绝、按用户／工具限流和后端故障摘除。容量值用于试点保护；生产阈值按目标负载评估，不能当作全局严格配额。

每次`up`会重载本包的身份适配、演示后端和网关。网关重启期间请求会短暂中断。

`verify`应检查实际MCP结果，而非仅检查HTTP200。演示验收应能发现预期工具、正常查询合成资料、拒绝无身份/无权限请求，并确认被拒请求未进入模拟业务API。

阿里云ECS使用同一Linux流程。网关地址、端口、镜像仓库、磁盘目录和网络放行按已批准的UAT条件设置；管理端默认保持本机访问，按需使用受控访问通道。

### 隔离环境流控验收

先通过基础功能验证。然后在 Docker 所在主机运行以下命令。使用独立 Compose 项目、合成数据和本机监听的演示 Keycloak 与网关。验收会发送短时并发请求，并临时修改演示查询的后端响应。请在没有其他测试流量时独占运行。

```sh
python3 tests/verify_governance.py --config "$MCP_CONFIG" --state-dir "$MCP_STATE" \
  --context "$MCP_DOCKER_CONTEXT" --isolated-demo
```

脚本输出 JSON，记录 HTTP 429、并发溢出次数，以及后端摘除时实际收到的请求数。正常退出和常规中断会恢复演示工具配置。如果进程被强制杀死或恢复失败，用原配置执行 `mcpctl up` 重载，再执行 `verify --functional`。此用例检查保护行为，生产容量另行测量。

## 4. Kubernetes／ACK安装

选择专用kubeconfig文件和context，并为本次安装使用独立namespace；不要覆盖工程师现有默认配置。ACK使用当前有效、具备目标命名空间权限的KubeConfig；可在同VPC环境使用其内网连接地址。[阿里云说明](https://help.aliyun.com/zh/ack/ack-managed-and-ack-dedicated/user-guide/obtain-the-kubeconfig-file-of-a-cluster-and-use-kubectl-to-connect-to-the-cluster/)。外层部署对象是Kubernetes原生资源；Higress逻辑资源以文件形式放在网关实例内，不需要向集群安装Higress CRD或集群级角色。

以下命令中的变量由运维填入本次授权目标：

```sh
kubectl --kubeconfig "$MCP_KUBECONFIG" --context "$MCP_KUBE_CONTEXT" auth can-i create namespaces
kubectl --kubeconfig "$MCP_KUBECONFIG" --context "$MCP_KUBE_CONTEXT" -n "$MCP_NAMESPACE" auth can-i create deployments
export KUBECONFIG="$MCP_KUBECONFIG"
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" render --target kubernetes
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" check
```

检查渲染后的镜像、命名空间、存储、Service及凭据挂载，再应用。渲染资源可能包含Secret，按私密文件处理，不粘贴到会话或发布归档：

```sh
KUBECONFIG="$MCP_KUBECONFIG" ./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" apply --kube-context "$MCP_KUBE_CONTEXT"
```

`verify --kube-context`不会创建端口转发。先将Gateway和Keycloak Service分别转发到配置中的本机端口（示例为8080和8081），保持转发进程运行，再执行功能验证：

在两个终端分别运行端口转发，并保持进程运行；以下Service名称对应包内默认资源：

```sh
kubectl --kubeconfig "$MCP_KUBECONFIG" --context "$MCP_KUBE_CONTEXT" -n "$MCP_GATEWAY_NAMESPACE" port-forward service/gateway 8080:8080
```

```sh
kubectl --kubeconfig "$MCP_KUBECONFIG" --context "$MCP_KUBE_CONTEXT" -n "$MCP_NAMESPACE" port-forward service/keycloak 8081:8080
```

另一个终端执行：

```sh
KUBECONFIG="$MCP_KUBECONFIG" ./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" verify --kube-context "$MCP_KUBE_CONTEXT" --functional
```

实际Service名称以渲染后的`k8s.yaml`为准。应用后检查工作负载、存储和实际MCP请求。单实例试点清单用于功能验证；客户已有高可用、入口TLS、镜像准入与运维规范仍按现场要求验收。

## 5. 离线与镜像仓库

离线导出入口按Docker 29的OCI归档格式验证；旧版仅提供传统归档的Engine会明确报错。

在有网络且已完成构建验证的机器导出镜像：

```sh
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" images export --context "$MCP_DOCKER_CONTEXT" --output mcp-images.tar
```

将`mcp-images.tar`、自动生成的`mcp-images.tar.manifest.json`和`mcp-images.tar.restore-containerd.sh`连同部署包一起转移。manifest记录归档SHA-256、平台、镜像完整引用和digest。目标机先按manifest核对归档摘要。

Docker目标使用显式context导入，CLI会核对导入后的镜像引用及镜像身份：

```sh
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" images import --context "$MCP_DOCKER_CONTEXT" --input mcp-images.tar
```

containerd节点使用随包脚本校验SHA-256、导入并恢复镜像完整引用，或通过CLI执行同等导入：

```sh
sh mcp-images.tar.restore-containerd.sh mcp-images.tar
# 或：./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" images import --runtime containerd --input mcp-images.tar
```

Docker导入只影响指定daemon。ACK节点可将镜像发布到目标仓库，或按节点containerd流程导入，并在配置中填写目标可用的完整镜像引用。镜像可用还需核对网关内置Wasm插件的版本与摘要。

## 6. 更新、备份与回退

更新前、执行`render`或`up`之前备份当前已生效配置，保留旧包、镜像和数据卷。包含policy、realm或Secret的备份仍是私密材料，需要700目录、600文件及受控存放。

```sh
./mcpctl --config "$MCP_CONFIG" --state-dir "$MCP_STATE" backup
```

`backup`保存配置、网关资源和版本清单；不会导出数据卷或复制`state/secrets`。灾备时须由运维另外保管整个state及卷快照。

回退时取回旧包，恢复备份中的公开配置到`$MCP_CONFIG`，沿用原`$MCP_STATE`与卷，再执行旧包的`up`和`verify --functional`。先核对项目名，不能用新state代替原state。

在同一状态和项目边界内应用新版本，验证实际工具调用后记录版本。失败时按备份恢复上一套包、镜像和配置，保留卷；`stop`只停止服务，`start`只恢复已有服务。fixtures演示后端将写入结果保存在进程内存，重启会丢失；本包不承诺业务数据持久化。不得用删卷重建代替回退。

在隔离 Compose 演示环境，先在私密目录备份 `state/secrets/backend-credential`，再替换为不带换行的新值并保留 600 权限。运行同项目的 `mcpctl up`，使网关和模拟后端同时读取新值。验证合法 MCP 查询成功，并在模拟后端确认旧值返回 HTTP 401。演练结束后恢复原值，重新执行 `up` 和功能验证。外部业务系统的凭据变更由该系统负责人协调。

SSO 故障演练在同一隔离项目中停止演示 Keycloak，用停止前已取得的有效测试 Token 请求工具。确认网关返回 HTTP 503，且后端访问数不增加。启动 Keycloak，等身份服务就绪，用新取得的测试 Token 再次查询。

## 7. 最小排障顺序

1. 先核对项目、context、地址、端口和镜像；不要操作其它工作负载。
2. 看身份校验是否通过。缺失、过期或校验服务故障应拒绝，不自动绕过。
3. 看员工是否拥有工具权限；工具权限与业务对象权限分开判断。
4. 解析完整MCP结果：HTTP200可能包含业务错误，保留请求ID排查。
5. 后端异常时检查限流、超时、摘除和恢复记录；结果不明的写入保留原操作号，查询确认后再处理。

问题记录只保留必要请求ID、版本、状态、耗时和脱敏错误。密钥、完整用户会话及不必要业务正文不进入报告。

## 8. 移交内容

记录安装包版本和摘要、目标环境、镜像与配置、验证结果、备份位置、回退办法和责任人。未验证的CPU/集群/真实客户组合明确列出，避免把本机通过当成所有部署环境通过。
