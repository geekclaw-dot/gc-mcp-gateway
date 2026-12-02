# MCP Gateway Package Interface

该目录提供最小 demo Compose 入口和同包单实例 Kubernetes 入口。CLI 只使用
Python 3.7 标准库；服务镜像固定为已验证的 Python 3.12 与 ARM64 制品。

## 命令

以下命令可在任意当前目录执行：

```sh
python3 mcpctl --config config/demo-keycloak.json init
python3 mcpctl --config config/demo-keycloak.json render
python3 mcpctl --config config/demo-keycloak.json check
python3 mcpctl --config config/demo-keycloak.json up --context DOCKER_CONTEXT
python3 mcpctl --config config/demo-keycloak.json verify --context DOCKER_CONTEXT --functional
python3 mcpctl --config config/demo-keycloak.json verify --kube-context KUBE_CONTEXT --functional
python3 mcpctl --config config/demo-keycloak.json stop --context DOCKER_CONTEXT
python3 mcpctl --config config/demo-keycloak.json start --context DOCKER_CONTEXT
python3 mcpctl --config config/demo-keycloak.json apply --kube-context KUBE_CONTEXT
python3 mcpctl --config config/demo-keycloak.json backup
python3 mcpctl --config config/demo-keycloak.json images export --context DOCKER_CONTEXT --output mcp-images.tar
python3 mcpctl --config config/demo-keycloak.json images import --context DOCKER_CONTEXT --input mcp-images.tar
python3 mcpctl --config config/demo-keycloak.json images import --runtime containerd --input mcp-images.tar
```

`--context` 只会作为 `docker --context VALUE` 传给每条 Docker 命令，CLI
不会切换全局 Docker context。`apply` 同样要求显式 kube context。
`verify` 的 Docker context 与 kube context 互斥。K8s 模式只执行带显式
`kubectl --context` 的 Pod exec，不从 CLI 创建 port-forward；操作者须先把
Gateway 与 Keycloak 端口转发到配置中的公开地址。`KUBECONFIG` 由环境显式传入。

默认 state 位于 `$XDG_STATE_HOME/mcp-gateway/<project>`；未设置时位于
`~/.local/state/mcp-gateway/<project>`。也可在子命令前使用
`--state-dir DIR`。state 为 `0700`，生成秘密为 `0600`。

## 配置

配置入口是 JSON，模板为：

- `config/demo-keycloak.json`：真实 Keycloak OIDC introspection 与合成 REST；
- `config/external-oidc.example.json`：显式外部 OIDC 参数；
- `config/vitaclaw-session.example.json`：显式现有 VitaClaw 会话适配参数。

两个 example 模板含 `REPLACE_ME`，`check` 和部署命令会拒绝未替换模板。
外部 OIDC 的 `auth.client_secret_file` 必须存在；CLI 将其复制到 state，之后
运行时只挂载 state 中的私密文件。

客户工具清单和角色授权配置入口是 `assets/policy.template.json`。`init`
只替换该模板中的 `platform_token`，保留声明的 `tools` 和 `roles`，并用既有
auth `load_policy()` 语义校验。不要编辑生成的 state 中
`secrets/policy.json` 并期待跨重装保留；重新安装或升级时应维护声明模板。
MCP工具及REST映射配置源是 `assets/gateway/mcp-server.json`；
`sources/fixtures/openapi.json`仅为接口样例，不会自动转换成发布配置。

demo realm 的合成用户包含完整 `firstName`、`lastName`、`.invalid` 邮箱、
`emailVerified: true` 和空 `requiredActions`。`mcp-gateway` client 直接声明
`realm_access.roles` 与 audience protocol mapper；不使用默认 scope 猜测。
该合同只用于 demo realm，外部 IdP 继续使用外部配置模板。

demo Keycloak 使用显式 `keycloak_public_url`，默认
`http://127.0.0.1:8081`。Compose 发布端口、`--hostname`、
`--hostname-backchannel-dynamic=true`、demo token URL 和 `auth.issuer` 均从
该值派生；内部 introspection 保持
`http://keycloak:8080/realms/<realm>/protocol/openid-connect/token/introspect`。
启用 demo Keycloak 时，`auth.issuer` 必须严格等于
`<keycloak_public_url>/realms/<realm>`。

Compose 仅默认发布网关 `8080` 与 Console `8001` 到 loopback。Keycloak
demo listener 默认发布到 loopback 的 `8081`。fixtures 的 `__test__` 控制接口
和两个动态源均不发布宿主端口。修改 `bind_address` 或
`console_bind_address` 才能显式改用其它地址。

生成文件：

```text
STATE/compose.yaml       Docker Compose 可直接解析的 JSON
STATE/k8s.yaml           Kubernetes JSON List
STATE/gateway/           渲染后的 Higress 资源
STATE/manifest.json      镜像与验证层级
```

Wasm 资源保留 all-in-one 内置插件 URL
`http://localhost:8002/plugins/...`，不包含插件下载器。`up` 和带
`--context` 的 `verify` 会在网关容器内读取这些 URL，并按
`assets/versions.json` 的 SHA-256 校验插件。镜像加载成功本身不算插件检查通过。

`up`对自有镜像引用先检查本地是否已有；已有则复用，缺少时按配置拉取或构建。
代码变化需要新版本镜像引用。每次`up`会重载自有身份适配和演示服务、同步网关文件
并重启网关，因此网关会短暂中断。fixture写入结果保存在进程内存，服务重启后不保证
保留；本包不提供业务数据持久化保证。

网关配置复用 all-in-one 的原生文件 bootstrap 路径：CLI 通过 Compose
`exec`/`cp` 写入 `/data/configmaps`、`/data/mcpbridges`、
`/data/wasmplugins`、`/data/envoyfilters`、`/data/ingresses`，并写入
`/etc/istio/config/mesh`，等待原生 watcher 生效。K8s 使用同镜像
`initContainer` 和只读 ConfigMap 完成同一同步。包内没有猜测性的管理 API。
`k8s.yaml` 顶层不应用 Higress logical CRD；这些资源只作为
`gateway-config` ConfigMap 的文件型 data，由 initContainer 复制到 Pod 的
`/data`。因此包不安装 Higress CRD 或 cluster role。

Compose `up` 在同步文件后最多等待 120 秒，只以真实未认证 `401` 作为网关
路由就绪条件；不会把连接成功、404 或其它状态视为认证通过。
同步后会仅重启本 Compose 项目的 `gateway` 容器，使 mesh、Lua 文件和插件服务
重新加载；该单实例会短暂中断。此重启同时解决 Envoy 仍持有 auth 等后端旧容器
IP 的 DNS 缓存问题；不重启时即使 auth 容器自身健康且 `/authorize` 返回 401，
gateway 仍可能因旧 cluster host 返回 503。随后执行同一 120 秒就绪与插件摘要
检查，不增加认证重试。

`verify --kube-context` 对插件使用
`kubectl --context ... -n <gateway_namespace> exec deployment/<project>-higress-gateway`，
对 fixture 计数使用 app namespace 中的 `<project>-fixtures` Deployment；
MCP、OIDC、目录、拒绝隔离和合成结果断言与 Compose 相同。
Kubernetes外层仅创建原生Namespace、Deployment、Service、ConfigMap、Secret和PVC；
Higress逻辑资源以文件型ConfigMap数据同步到网关实例，不需安装集群CRD或cluster role。
操作者须通过环境中的`KUBECONFIG`及显式`--kube-context`操作，并配置独立namespace。
CLI不创建port-forward；功能验证前须临时转发`gateway` Service的8080端口，以及启用时
`keycloak` Service的8080端口到配置的本机地址，再运行`verify --kube-context ... --functional`。

`apply` 完成资源提交后，只在实际 `namespace` 和 `gateway_namespace` 内按
`app.kubernetes.io/instance=<project>` 选择本包 Deployments，执行
`kubectl rollout restart`，再逐个 `kubectl rollout status --timeout=180s`。
这会重建 Pod 并重新执行 initContainer 文件复制；PVC 保持不动。命令不会
操作 `higress-system` 或其它项目。更新和回退均通过同一 `apply` 路径。

原生 standalone 桥固定为 `higress-system/default`，文件为
`mcpbridges/default.yaml`，并保留 `higress-console` 静态 registry。demo
Compose 网络显式提供 `fixtures.mcp.test`、`auth.mcp.test` 和
`mcp-aggregate.mcp.test` 别名；route、ext-auth 与工具 URL 使用匹配的
`mvp-fixtures`、`mvp-auth`、`mvp-aggregate` registry。K8s 使用相同 registry
名称和真实 Service FQDN。

backend 流控与摘除使用 registry 逻辑 cluster
`outbound|8080||mvp-fixtures.dns`，不使用物理 DNS domain 替换。
mesh runtime priority 后缀保留为
`circuit_breakers.outbound|8080||mvp-fixtures.dns.default.*`；阈值继续使用
已验证的 `2/1/2/0` 和原 outlier 参数。

桥文件中的 `higress-system` 是 standalone 逻辑 namespace。K8s 实际 Pod、
Service、Secret、ConfigMap 和 PVC 使用配置的 `namespace` 与
`gateway_namespace`；样例两者均为 `mcp-gateway`，相同时 Namespace 会去重。
Gateway Pod 和 Service 使用本包项目标签，不设置泛化的
`app=higress-gateway`。原生 EnvoyFilter 内部的 `workloadSelector` 保持原合同。

## 升级与回退

升级前执行 `backup`。它只快照 state 中已有的 config、Compose/K8s 渲染和网关
配置，不会先按新参数 render。`init`、`up`、`apply` 在已有 state 上继续变更前
也会先创建这种快照。备份目录为 `0700`，文件为 `0600`。

`k8s.yaml` 的 Secret `stringData` 可能包含 policy、realm 等敏感值，因此整个
备份按私密材料处理，不进入发布包或报告。独立 state 中的秘密和持久卷不被
`backup` 复制或删除；升级包后重新执行 `init`、`render`、`check`。

回退时把备份中的 `config.json` 恢复为部署配置，使用上一版包重新执行
`render` 和相应部署命令。Compose 的 `stop` 与 K8s PVC 都不会删除数据。
包内没有自动删除卷或 PVC 的命令。

## 离线镜像

`images export` 在归档旁生成：

- `mcp-images.tar.manifest.json`：平台、归档 SHA-256 和每个 role 的完整引用及 digest；
- `mcp-images.tar.restore-containerd.sh`：节点侧导入与 `ctr tag` 恢复脚本。

转移时携带tar及这两个生成文件。manifest记录归档SHA-256和各镜像完整引用、digest；
Docker导入需显式`--context`，导入后逐项核对镜像身份。containerd可用随包脚本或
`images import --runtime containerd`导入，都会校验摘要和完整引用。

节点只导入本包固定的 `linux/arm64`，不得补拉其它平台：

```sh
ctr -n k8s.io images import --platform linux/arm64 --digests mcp-images.tar
sh mcp-images.tar.restore-containerd.sh mcp-images.tar
```

脚本在导入后 inspect 每个期望引用；缺少引用时按 manifest digest 找回匿名
import ref 并 tag 回完整引用，任何一步失败均非零退出。也可在节点执行
`mcpctl ... images import --runtime containerd --input mcp-images.tar`。
Docker import 同样在 `load` 后逐个 inspect 完整引用，不以 Docker/ctr 返回码
单独判定成功。

## 验证层级

当前可声明的是离线 JSON/renderer、Compose 解析和源组件测试。实际 Keycloak
启动、网关控制面导入、插件 SHA-256、MCP 调用、K8s/ACK、麒麟目标机和 AMD64
均须在相应环境执行后才能标记通过。`manifest.json` 默认将这些运行时层级写为
`NOT_RUN`。
