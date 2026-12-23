# MCP Gateway 部署目录

本目录由 `./scripts/build-prod.sh` 打包生成，默认落在 `~/gc-mcp-<version>/`。

```bash
cd ~/gc-mcp-<version>
./scripts/init-env.sh
# 编辑 .env 与 config/site.json 中的 VitaClaw 地址
./scripts/fleet.sh up
```

`fleet.sh` 只从 `GCMCP_REGISTRY` 拉镜像，不会在目标机上 `docker build`。状态目录默认 `~/gc-mcp-state`，升级时保留。

离线包：

```bash
cd ~/gc-mcp-<version>
./scripts/pack-offline.sh --arch amd64
```
