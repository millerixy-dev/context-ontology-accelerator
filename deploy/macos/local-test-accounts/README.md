# 本地固定测试账号（TRAE 联调）

`openspec/changes/vs-local-fixed-test-accounts` 的部署物：本地 HTTP MCP 与独立 Serve 双端显式 `--test-accounts` 模式，替代 Keycloak 登录与令牌续期，仅供隔离联调。设计与验收见该变更目录；OIDC 正式路径的部署见 [deploy/macos/vs02a/README.md](../vs02a/README.md)。

## 组成

| 进程 | 入口 | 端口 | 固定账号模式差异 |
|---|---|---|---|
| 本地 Serve 查询 | `coa-local-query-serve` | `127.0.0.1:8902` `/invoke` | `--test-accounts` 替代 `--oidc-config/--trust-config`；令牌即身份，Cedar 判权不变 |
| 本地 HTTP MCP | `coa-local-http-mcp --query-endpoint http://127.0.0.1:8902/invoke` | `127.0.0.1:8901` `/mcp` | 同上；免状态目录外的任何 OIDC 配置 |

两个进程共用同一账号文件，每个账号一个独立随机令牌；`retail-query`/`retail-viewer` 只是稳定的 Cedar 主体 ID，**角色与数据范围仍由授权存储决定**（Cedar 授权表 + Serve query-grants），文件不携带任何授权。

## 账号文件

JSON 恰好两个键，令牌 ≥32 位 URL-safe 且互异（重复键、缺账号、同时指定 OIDC 配置、非回环绑定都在监听前拒绝启动）：

```json
{"retail-query": "<random-43-char-url-safe>", "retail-viewer": "<random-43-char-url-safe>"}
```

生成示例：`python3 -c "import json,secrets;print(json.dumps({'retail-query':secrets.token_urlsafe(32),'retail-viewer':secrets.token_urlsafe(32)},indent=2))"`。换令牌 = 替换文件并重启两个进程。

## 最小权限装配

Cedar（ExtendDB 本地表，两个进程共用）：

```bash
export COA_LOCAL_DISCOVERY_ROLE_ENABLED=1   # 进程级开关，发现角色策略所需
coa-auth install-discovery-role
coa-auth grant --principal-type User --principal-id retail-query \
  --role data-analyst --resource-type Namespace --resource-id "$RETAIL_UUID"
coa-auth grant --principal-type User --principal-id retail-viewer \
  --role ontology-viewer --resource-type Namespace --resource-id "$RETAIL_UUID"
```

Serve 数据范围（`query-grants.json`，热更新）：`subject: "retail-query"`，最小样例仅 `O001` 的 `order_id`/`order_status`（见 [deploy/macos/vs02a/query-grants.example.json](../vs02a/query-grants.example.json)）。`retail-viewer` 不建规则——其查单在 MCP Cedar 即被拒，本就不需要数据规则。

## 启动

```bash
set -a; . secrets.env; set +a   # ExtendDB 端点与 AK、只读账号、COA_LPG_CYPHER_ENABLED=1 等
# 1. Serve（需 lpg-cypher 可选依赖）
uv run --with neo4j==6.4.1 coa-local-query-serve \
  --config /etc/coa/local-query/local-query-config.json \
  --test-accounts /etc/coa/local-test-accounts/accounts.json \
  --audit-jsonl /var/log/coa/local-query-audit.jsonl
# 2. MCP
uv run coa-local-http-mcp --port 8901 \
  --state "$COA_VS01_STATE" \
  --query-endpoint http://127.0.0.1:8902/invoke \
  --test-accounts /etc/coa/local-test-accounts/accounts.json \
  --audit-jsonl /var/log/coa/local-http-audit.jsonl
```

回退：去掉 `--test-accounts` 并恢复 `--oidc-config/--trust-config` 重启即回 OIDC 路径；MCP 再去掉 `--query-endpoint` 恢复仅发现模式。

## TRAE MCP 配置

TRAE 同一 JSON 内放两个服务器条目，靠名称选择账号（Streamable HTTP + 固定 Bearer 头）：

```json
{
  "mcpServers": {
    "coa-local-query": {
      "url": "http://127.0.0.1:8901/mcp",
      "headers": {"Authorization": "Bearer <retail-query 令牌>"}
    },
    "coa-local-viewer": {
      "url": "http://127.0.0.1:8901/mcp",
      "headers": {"Authorization": "Bearer <retail-viewer 令牌>"}
    }
  }
}
```

说明：两个条目指向同一入口，`tools/list` 相同（`describe_schema`、`query`），差别只在调用时的判权结果——`coa-local-query` 能查获准订单，`coa-local-viewer` 仅能发现本体。Host/Origin 已由服务端按回环监听地址放行，无需额外头；令牌只随当前调用转发到已配置的回环 Serve。
