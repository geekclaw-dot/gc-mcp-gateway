# MCP部署包：AI执行规则

## 任务与授权

先读取用户给定的目标、环境和允许动作，再读README、INTERFACE与docs/ai-runbook.zh-CN.md。本包安装文档不是生产、云资源或客户数据访问的自动授权。

在用户已批准的范围内完成安装、配置、必要检查及失败修复，不重复索要同一权限。生产部署、外部资源申请或其它系统的凭据变更须有对应明确范围。

## 唯一执行入口

使用本包mcpctl与明确配置。Docker操作带--context；Kubernetes操作带明确kubeconfig和--kube-context。不要切全局context、覆盖默认kubeconfig、清理无关容器或删除数据卷。

读取release.json确认组件与Host兼容版本。配置有占位符、目标不清、必需凭据文件缺失或镜像架构不匹配时停止写入，给出准确缺失条件。

## 凭据与数据

秘密由init生成或经本次授权的文件引用取得，只在进程内使用。不要回显、复制到提示词/报告，或读出完整私密文件。不得扫描其它目录寻找替代凭据。

state、realm、policy、渲染Secret、私密备份均留在目标环境，使用700/600权限。代码归档不能包含这些生成状态。

## 执行与验证

依次执行只读预检、初始化、渲染检查、更新前备份、应用和实际功能验证。首次错误保留完整但脱敏的回执，提出一个有证据的修正；同一路线两次失败后先停下核对，不循环更换地址、身份或模型。

验收读取完整MCP结果和模拟后端记录；HTTP200、健康端点、容器running或配置文件存在都不能单独代表功能通过。演示与真实系统、渲染与实际部署、不同CPU/集群分别记录。

使用现有确定性检查。不要为了安装验证发真实模型请求、启动外部通知或提交客户业务；需要这些动作时须有单独的范围与上限。

文档中的Kubernetes操作须明确kubeconfig、context和独立namespace。功能验证前说明操作者自行建立Gateway及Keycloak临时port-forward。外层资源为原生Kubernetes对象，Higress逻辑资源以文件装入网关实例。工具授权和MCP定义源分别是`assets/policy.template.json`与`assets/gateway/mcp-server.json`；OpenAPI样例不会自动发布。离线镜像须连同tar、manifest及containerd恢复脚本转移。不得承诺fixture业务写入持久化；更新需说明backup顺序及`up`造成的短暂网关中断。

## 交接

输出STATUS、CHANGES、EVIDENCE、RISKS、NEXT。记录版本、目标、命令类别、退出码、实际验证结果和保留数据；不输出秘密。失败时保留备份和工作状态，不擅自重置环境。
