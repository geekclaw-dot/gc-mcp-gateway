# 现场演示：把资料查询发布成 MCP 工具

本例使用包内的合成资料，在同一台麒麟上完成。网页管理的演示服务使用消费者密钥。员工 SSO 和工具权限由部署包的 `verify --functional` 在 `/mcp` 入口单独验证。

## 1. 准备一份只读资料

在已运行的演示用 Compose 主机上，从部署包根目录执行。将下面两个变量设为实际 Docker context 和部署配置中的 `project`。演示服务使用现有镜像，不发布主机端口。

```bash
CTX=default
PROJECT=mcp-demo
docker --context "$CTX" run -d --pull never --name "$PROJECT-catalog-demo" \
  --network "${PROJECT}_default" --network-alias catalog.mcp.test \
  --mount "type=bind,src=$PWD/sources/console-demo/data,dst=/demo,readonly" \
  --entrypoint python mcp-gateway-runtime:0.1.0 \
  -m http.server 8080 --directory /demo
```

## 2. 在网页发布

1. 在「服务来源」点击「创建服务来源」。选「DNS域名」，名称填 `ui-catalog`，域名填 `catalog.mcp.test`，端口填 `8080`。保存。
2. 在「消费者管理」创建 `demo-reader`，选择 Key Auth。填入本次演示的临时密钥，令牌来源选 `Authorization: Bearer ${value}`。
3. 在「MCP管理」创建 `demo-read`。服务类型选 OpenAPI，后端选 `ui-catalog.dns`。确认请求认证已开启，选择消费者 `demo-reader`，保存。
4. 打开该服务的「详情 → 工具 → 编辑工具」。将 [openapi.json](../sources/console-demo/openapi.json) 的内容粘贴到 Swagger 编辑区，点击「解析Swagger并合并」。右侧出现 `read_case` 后点「确定」。返回工具表应有一行「查询演示资料」。
5. 在「基本信息」复制 **Streamable HTTP 接入点**。若从其他机器调用，使用客户端能访问的网关地址；本机回环地址仅供本机或已建立对应转发的电脑使用。

## 3. 让客户看到查询结果

在能访问网关的 Bash 终端执行。按提示粘贴上一步的地址，再输入临时密钥。密钥输入时不回显。

```bash
read -rp 'Streamable HTTP 接入点：' MCP_URL
read -rsp '临时消费者密钥：' DEMO_KEY
echo
query='{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_case","arguments":{}}}'
printf 'Authorization: Bearer %s\n' "$DEMO_KEY" | curl -sS -H @- \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  --data "$query" "$MCP_URL"
unset DEMO_KEY
```

成功响应包含 `isError: false` 和 `demo-001` 的「申请表、授权书」。去掉认证头再次调用应返回 401 或 403。若只看到了工具名称，演示还差一次实际查询。

## 4. 撤回演示

在「MCP管理」删除本次创建的 `demo-read`，刷新列表并重试旧地址，预期返回 404。随后删除本次演示创建的消费者和服务来源，在同一终端执行 `docker --context "$CTX" rm -f "$PROJECT-catalog-demo"`。
