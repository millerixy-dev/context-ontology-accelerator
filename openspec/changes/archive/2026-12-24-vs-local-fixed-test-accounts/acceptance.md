# 本地固定测试账号验收记录

2026-12-23，本机回环端到端重放。双进程自 `dev/v0.4.0` 工作树启动（提交 `7fdbb89` 加本改动的未提交装配差异），环境与脚本位于 `/tmp/coa-fixed-acc-accept`（0600：`accounts.json`、`secrets.env`、grants）。Cedar 授权沿用 ExtendDB（127.0.0.1:18080）上的本地角色表与授权表；图源为已激活的 S2 代次 `s2-batch-001`（Neo4j 5.26.35 Enterprise，驱动 6.4.1，bolt 7687），MCP 状态目录与 Serve 配置复用 5.1/5.2 验收同源的 state 副本。

## 启动装配（任务 1.1）

- 双端显式 `--test-accounts`：`FixedAccounts` 启动快照校验（恰好两个账号、≥32 位 URL-safe、令牌互异、重复键拒绝），OIDC 配置互斥在 `build_http_identity` 拒绝；MCP 免 `--oidc-config/--trust-config`，Serve 免绑定表。
- 闭锁验证（监听前 fail-closed，实测）：
  - `coa-local-http-mcp --test-accounts … --oidc-config … --trust-config …` → `error: --test-accounts is mutually exclusive with --oidc-config and --trust-config`
  - `coa-local-query-serve --test-accounts … --host 0.0.0.0` → `error: ValueError: host must be a loopback address, got '0.0.0.0'`
- 单测：`test_fixed_accounts.py` 7 项（双令牌选主体、四个无效 Bearer 在两契约下拒绝、四组坏文件闭锁、OIDC 互斥）+ `test_local_query_serve_entry.py` 装配契约回归通过。

## 端到端重放（任务 2.1，15/15 通过）

最小授权：`retail-query` → `data-analyst` @ RETAIL_UUID（Cedar query）+ query-grants 仅 `O001` 的 `order_id`/`order_status`；`retail-viewer` → `ontology-viewer` @ RETAIL_UUID（仅 viewOntology），无 query-grants 规则。`coa-auth install-discovery-role` 先行安装发现角色策略。

| # | 场景 | 期望 | 实测 | 证据 |
| --- | --- | --- | --- | --- |
| 1.1 | retail-query 工具面 | query + describe_schema | PASS | `['describe_schema', 'query']` |
| 2.1 | retail-query 问“订单 O001 的支付状态是什么？”（standard/Tier2/nl_to_cypher） | 仅一行 O001/PAID | PASS | `resultRows=[{order_id:O001, order_status:PAID}]` |
| 2.2 | Serve 执行审计 | executed、1 行、未截断 | PASS | `executed/nl_to_cypher/row_count=1/32ms`，语句摘要 `64308a5b878c37c0`，授权摘要 `d29cd97bea8f2d5c` |
| 2.3 | 请求 ID 关联 | MCP 关联号 = Serve 准入 requestId = 执行审计 request_id | PASS | `17126ce86c8d44abbf6996a859d50721` 三处一致 |
| 3.1/3.2 | 改问 O003 | 业务读取前拒绝 | PASS | MCP `QUERY_ACCESS_DENIED`（`c822fd9e…`）；Serve 准入 `error/dispatch/QueryAccessDeniedError`，执行审计为空，零业务读取 |
| 4.1/4.2 | 追问金额 | 业务读取前拒绝 | PASS | MCP `QUERY_ACCESS_DENIED`（`c683b2ec…`）；同上零业务读取 |
| 5.1 | retail-viewer `describe_schema` | 发现成功 | PASS | `viewOntology/ALLOWED`（`e5fb63e3…`，probe_calls=1） |
| 5.2/5.3 | retail-viewer 查 O001 | MCP Cedar 拒绝、零转发 | PASS | `NAMESPACE_UNAVAILABLE`（`99e3ecf5…`，cedar-denied）；Serve 审计零新增 |
| 6.1–6.4 | 双端缺失/未知 Bearer | HTTP 401 | PASS | MCP/Serve 均 `401 AUTHENTICATION_REQUIRED`，detail `missing_bearer`/`invalid_test_bearer` |

同一脚本重复整组运行可重复（含 O001 二次同问的语句级重放路径，`executed` 判定不变）。

## 回归

- `uv run pytest packages/mcp-server/tests/unit -q`：**1002 passed, 2 skipped**；1 项失败为既有环境用例 `test_host_mismatch_is_421_even_with_valid_token`（本机代理所致，去代理单测复跑通过，与本改动无关）。
- `uv run --with neo4j==6.4.1 pytest packages/context-manager/tests/unit -q -k "cypher or local_query or local_serve or verified_executor"`：**351 passed, 1 skipped**。
- 原生默认 OIDC 路径回归含于上述套件（`test_local_http_main.py`、`test_local_auth_oidc_*`、`test_local_query_serve_entry.py`）。

## 未验证范围

- TRAE 真实客户端（IDE 内 MCP 配置加载与 `x-coa-correlation-id` 透传）未在本机 TRAE 会话内实测；配置按 [deploy/macos/local-test-accounts/README.md](../../../../deploy/macos/local-test-accounts/README.md) 交付，Streamable HTTP + Bearer 注入为标准能力。
- 令牌更换（替换 `accounts.json` 并重启双进程）未专项重放，行为由启动快照校验单测覆盖。
