# gc-mcp-gateway

MCP Gateway 将业务 REST 接口发布为 Agent 能调用的工具。平台凭据用于读取工具目录，员工会话用于实际调用。网关先核验身份和工具权限，再使用独立系统凭据访问后端。示例后端演示申请资料查询、补件登记与按操作号查回。

## 从哪里开始

- [产品技术说明](deliverables/product-tech/产品技术说明.md)涵盖架构、工具接入、身份权限、流控、安装与排障。
- [被调用方治理设计](docs/callee-governance-design.zh-CN.md)说明网关如何为已发布 MCP 服务补上权限、限流和熔断。
- [最初技术方案与当前实现对照](docs/original-design-implementation-alignment.zh-CN.md)按 v3 方案核对已经落地和尚未接到直连服务的能力。
- [部署入口](deployment/mcp-gateway/README.md)提供 Compose 与 Kubernetes 使用说明。安装器、组件源码、配置模板和测试在同一目录。
- [交付与版本](deliverables/mcp-deployment/README.md)说明离线包和员工会话运行时的适用范围。

## 本地检查

从仓库根目录执行以下命令。单元测试使用合成数据和本机回环端口。

```sh
python3 -m unittest discover -s deployment/mcp-gateway/tests
python3 -m unittest discover -s deployment/mcp-gateway/sources/tests
```

网关 MVP 已完工。[验收范围](deployment/mcp-gateway/docs/verification.md)记录已验证的环境和功能。
