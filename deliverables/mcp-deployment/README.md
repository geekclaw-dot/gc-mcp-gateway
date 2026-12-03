# 交付与版本

网关 MVP 已完工。仓库中的网关源码含 VitaClaw 员工会话适配。构建时请使用当前源码、与 CPU 架构匹配的镜像和对应配置。

## 离线安装

离线制品单独分发。0.1.0-r2 代码包配套 0.1.0 ARM64 镜像归档。部署目录中的 release.json 记录离线包的发布基线。安装前核对以下文件及配套摘要。

- `mcp-gateway-0.1.0-r2.tar.gz` 和 `.sha256`
- `mcp-gateway-images-0.1.0-linux-arm64.tar` 和 `.sha256`
- 镜像清单 `.tar.manifest.json` 和恢复脚本 `.tar.restore-containerd.sh`

员工会话模式需要用当前源码构建的运行时镜像，并通过 `images.runtime` 显式引用。安装步骤见[产品技术说明](../product-tech/产品技术说明.md)，命令参数见[接口合同](../../deployment/mcp-gateway/INTERFACE.md)。

## r3 管理台更新

r3 沿用原 ARM64 镜像。安装包在启动时从镜像提取管理页面并加载随包的界面修改。管理台默认使用本机 8001 端口。路由页和 MCP 管理页的离线浏览器验证见[验证记录](../../deployment/mcp-gateway/docs/verification.md)。

r4 将管理台标识更新为「企小勤 MCP 安全网关」，继续使用相同的 ARM64 镜像。

r5 修复管理台加载和连接信息，新增[现场网页演示步骤](../../deployment/mcp-gateway/docs/console-demo.zh-CN.md)。

r6 增加[配置拓扑与审计](../../deployment/mcp-gateway/docs/topology-audit.zh-CN.md)。包内 30 项测试在麒麟主机通过；同机实测包括从节点进入原表单、按请求 ID 查询业务失败和重启后查询原记录。
