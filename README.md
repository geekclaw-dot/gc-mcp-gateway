# gc-mcp-gateway

MCP Gateway 将业务 REST 接口发布为 Agent 能调用的工具。平台凭据用于读取工具目录，员工会话用于实际调用。网关先核验身份和工具权限，再使用独立系统凭据访问后端。示例后端演示申请资料查询、补件登记与按操作号查回。

## 从哪里开始

- [产品技术说明](deliverables/product-tech/产品技术说明.md)涵盖架构、工具接入、身份权限、流控、安装与排障。
- [被调用方治理设计](docs/callee-governance-design.zh-CN.md)说明网关如何为已发布 MCP 服务补上权限、限流和熔断。
- [最初技术方案与当前实现对照](docs/original-design-implementation-alignment.zh-CN.md)按 v3 方案核对已经落地和尚未接到直连服务的能力。
- [部署入口](deployment/mcp-gateway/README.md)提供 Compose 与 Kubernetes 使用说明。安装器、组件源码、配置模板和测试在同一目录。
- [交付与版本](deliverables/mcp-deployment/README.md)说明离线包和员工会话运行时的适用范围。

## 构建、发布与离线打包

与 geekclaw-web 同一条制品仓链路：构建机推仓，现场 `fleet.sh` 只拉镜像，不在目标机 `docker build`。

```sh
./scripts/build-prod.sh -v 0.1.0 --arch amd64
# 默认仓 127.0.0.1:5001 → 127.0.0.1:5001/gcmcpamd|gcmcparm
# 远程仓：-r registry.vitaclaw.cn:5443
# --ssh 只同步部署目录，镜像仍由现场从仓拉取

cd ~/gc-mcp-0.1.0
./scripts/init-env.sh
# 填写 .env / config/site.json 中的 VitaClaw 地址
./scripts/fleet.sh up

./scripts/pack-offline.sh --arch amd64
```

部署目录默认 `~/gc-mcp-<version>/`。状态目录默认 `~/gc-mcp-state`，升级时保留。原有 `mcpctl` 安装路径仍可用。

## 本地检查

从仓库根目录执行以下命令。单元测试使用合成数据和本机回环端口。

```sh
python3 -m unittest discover -s deployment/mcp-gateway/tests
python3 -m unittest discover -s deployment/mcp-gateway/sources/tests
```

网关 MVP 已完工。[验收范围](deployment/mcp-gateway/docs/verification.md)记录已验证的环境和功能。
