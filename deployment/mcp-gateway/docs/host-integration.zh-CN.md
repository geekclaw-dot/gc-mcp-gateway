# VitaClaw接入与版本关系

本包负责MCP网关、身份适配与合成业务演示。VitaClaw继续使用已有平台部署，包内不含整套VitaClaw，也不会自动升级Host。

## 接入顺序

1. 先用本包`verify --functional`证明网关自身正常。
2. 在既有MCP管理能力中登记REST工具入口`/mcp`；动态来源入口为`/<project>/aggregate/mcp`。地址必须从Host运行环境可达，容器内的`127.0.0.1`指向容器自身。
3. 工具发现使用平台发现凭据，实际调用携带可验证的员工身份。使用 `vitaclaw-session` 时，将 `validate_url` 指向 `/auth/validate`，将 `persona_url` 配为 `/users/me/agents` 的完整前缀，填写固定的 `agent_id`。网关用同一员工会话读取 `/{agent_id}/profile-runtime` 并核对返回的 Agent。已有 `/internal/users` 方式继续可用。

需要单员工联调时，在私有部署的策略中配置 `employee_scope`，同时填写从会话校验取得的 `user_id` 和 `tenant_id`。网关先核对两者，再查询岗位。具体工具仍由 `roles` 授权，演示业务对象仍由模拟后端 ACL 限制。

4. 为Agent设置明确工具范围，验证正常查询、业务失败、运行时拒绝及空范围。验证完整MCP结果与后端调用记录，不凭管理界面“已连接”判断。

外部SSO、真实REST接口及客户网络条件在客户接入阶段确认。演示Keycloak用于合成验证，密码模式不作为员工生产登录设计。

## 员工会话运行时版本

`/users/me/agents` 岗位模式和 `employee_scope` 需要包含这两项能力的网关运行时。使用本源码的 `images/runtime.Dockerfile` 构建目标架构镜像，配置用 `images.runtime` 引用实际产物。运维或 AI 安装时都应核对镜像版本、身份适配代码与配置模板的一致性。
