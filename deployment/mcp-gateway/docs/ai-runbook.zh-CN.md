# AI安装执行步骤

## 输入

用户须已明确目标环境和操作范围。准备公开配置路径、私密state目录、Docker context或kubeconfig/context，以及适用的镜像仓库/存储条件。已有授权继续有效，缺失的是目标信息时才询问具体字段。

## 步骤与退出条件

| 步骤 | 动作 | 必须观察到的结果 |
|---|---|---|
| 1 | 读取release.json、README、配置与目标只读信息 | 架构、版本、目标一致；知道哪些是实测、哪些待现场验证 |
| 2 | 已有state时先backup；全新安装跳过 | 在init/render之前保存旧状态，记录本次回退点 |
| 3 | init | state在包外，私密权限正确，已有秘密不被重新生成 |
| 4 | render/check | 无占位符，镜像/地址/端口/存储及配置引用有效，输出不含秘密 |
| 5 | up或apply | 只影响授权项目/namespace，失败退出码不被吞掉 |
| 6 | verify | 完整MCP调用和预期业务结果通过，拒绝未穿透后端 |
| 7 | 记录交付 | 包/镜像/配置版本及验证证据关联，说明未验证项和回退入口 |

命令参数以INTERFACE.md为准，使用本轮明确的变量；不要将示例context或namespace当成用户授权的真实目标。

## 分支

Linux/ECS：复用Docker Compose入口，显式选择daemon。`up`复用配置引用且已存在的自有镜像；代码变化要发布新版本镜像并更新引用。离线转移须携带镜像tar、manifest和containerd恢复脚本，并按manifest核对SHA-256。Docker导入使用显式context，containerd导入核对镜像完整引用和digest。

Kubernetes/ACK：指定`KUBECONFIG`、`--kube-context`和独立namespace，渲染后核对资源再应用。外层是原生Kubernetes资源；Higress逻辑资源以文件进入网关实例，不需要集群CRD。执行`verify --kube-context --functional`前，在两个终端分别转发Gateway和启用的Keycloak Service到配置地址，并保持运行。Secret清单不得回显。客户存储、入口、授权和网络要求由其已有环境满足。

配置源为`assets/policy.template.json`（工具授权）和`assets/gateway/mcp-server.json`（工具定义及REST映射）；OpenAPI样例不会自动转换为发布配置。更新已有环境时在render/up之前backup。`stop`保留卷；fixture写入结果只在进程内存中，不承诺业务数据持久化。`up`重载本包适配和演示服务并重启网关，期间会短暂中断。

外部身份：使用指定模式和文件引用，拒绝缺少配置。不要退回演示身份来掩盖真实身份源故障。客户真实接口联调另有工作范围。

流控验收先执行基础功能验证。使用带本机端口的独立 Compose 演示项目。指定配置、state、context 和 `--isolated-demo`，运行 `python3 tests/verify_governance.py`。验收期间独占演示项目。保存 JSON 摘要。如果恢复失败，按[运维手册](operator-guide.zh-CN.md#隔离环境流控验收)重新加载原始配置并复验。

## 故障交接格式

- STATUS：PASS／FAIL／BLOCKED，并注明验证层级。
- CHANGES：实际变更的目标、版本和配置类别。
- EVIDENCE：命令、退出码、请求ID、脱敏结果和证据路径。
- RISKS：会影响使用的已知限制。
- NEXT：一个明确的下一步；需要外部输入时写字段和责任方。

测试未完成时保留真实状态，不用模板中的PASS替代运行结果。
