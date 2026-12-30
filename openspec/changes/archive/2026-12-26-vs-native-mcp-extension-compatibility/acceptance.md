# 验收记录：原生 MCP 通用分派扩展（vs-native-mcp-extension-compatibility）

- 日期：2026-12-26
- 分支：`feat/vs-native-mcp-extension-compatibility`（worktree `vs-mcp-dispatch`）
- 提交与 tag：组1 `f171059`（`vs-mcpx-group1-2026-12-26`）、组2 `c061e7a`（`vs-mcpx-group2-2026-12-26`）、组3 本提交（`vs-mcpx-group3-2026-12-26`）
- 证据边界：本机单测验收；按任务 3.2 约定无需真实 SDM 模型或 AWS 混合环境。MCP 侧全部为记录型客户端与桩证据；真实 Keycloak/Neo4j/Serve 链路沿用[已归档原生接入](../2026-12-24-vs-native-mcp-local-query/acceptance.md)的主规格结论，真实 SQL 入口由 [SDM-05](../2026-12-27-vs-sdm-05-tier2-mcp/tasks.md) 验收

## 单元回归

- `packages/mcp-server` 全量：**1100 passed / 2 skipped**。
- 新增/更新测试（75 例相关收集）：
  - `test_mcp_extension_endtoend.py` 15 例：真实 Streamable HTTP `/mcp`（uvicorn 回环 + FastMCP session manager）上的扩展面与身份隔离——15 工具平价、域 A 命中转发、域 B 原生对照、`execute` 三态与 mode/tier 冲突、发现权/查询权分离、未绑定主体、伪造令牌（独立 RSA 密钥）、禁用主体、绑定故障、原生工具对照调用。
  - `test_dispatch_isolation.py` 6 例：交错并发按路由归属（端点/主体/关联号）、注册顺序不变性、单目标故障遏制、证据脱敏、`_binding_dao` 显式资源注入回归、扩展 install 不触进程环境与默认 SDK 会话。
  - `test_dispatch_lifecycle.py` 5 例：重复路由/非法端点/非回环 SQL 监听前拒绝、选中目标故障零回退（原生身份步零进入）、两步撤除恢复原生基线且依赖访问计数停止增长。
  - `test_backend_extension.py` 19 例（组1）：`SCL_MCPX_*` 全有全无、回环与禁用认证拒绝、install 装配矩阵、约束拒绝与命中转发、SQL 故障受控返回。
  - `test_local_native_dispatch.py` 30 例（组1 迁移回归）：旧装配语义不变、Schema 平价、能力门序。
- `libs/common` DAO 显式资源注入回归：**46 passed**（默认构造不变，显式 endpoint/credentials 逐参透传，半配凭据拒绝）。
- 静态检查：`ruff check`、`ruff format --check` 通过；`mypy` 仅余 `coa_mcp` import-untyped 既有噪音（pre-commit 过滤项）。

## 实际接口与路由样例

- 唯一扩展点：[backend_dispatch.py](../../../packages/mcp-server/src/coa_mcp/backend_dispatch.py) 的 `BackendSelector.register_discovery_route / register_query_route`。路由条目提供可信来源（authorize）、工具（discovery/query）、域（`namespaces`，`None` 为共享）、显式策略（`match_strategy`）、参数约束（`QueryConstraints(mode, tier_override, require_execution)`）与客户端工厂；解析器返回默认路径、唯一匹配的请求依赖或受控拒绝。路由只选择依赖，不执行查询、不构造工具结果。
- 装配入口：`local_native.install`（旧 `SCL_LOCAL_*`，语义不变，迁移到同一选择器）、`backend_extension.install`（新 `SCL_MCPX_*`，显式注入授权端点资源与 SQL 客户端工厂）。启动与回退说明见 [deploy/macos/native-mcp-local/README.md](../../../../deploy/macos/native-mcp-local/README.md)。
- 路由样例（扩展装配）：

```python
QueryRoute(
    match_strategy="nl_to_sql",
    namespaces=frozenset({RETAIL_UUID}),
    constraints=QueryConstraints(mode="standard", tier_override=2, require_execution=True),
    authorize=request_authorizer(..., action="query"),
    client_factory=lambda: LocalServeClient(endpoint=sql_endpoint, timeout_s=...),
)
```

## 调用顺序（选择序）

1. 原生参数校验与能力门（未声明字段、能力关闭 → 原生错误，扩展客户端零调用）。
2. 显式策略命中路由：域外或约束不符为未命中（不解释为授权失败），回默认路径。
3. 路由约束不符（`execute=false`、mode/tier 冲突）→ `INVALID_REQUEST`，身份未读取。
4. 路由身份栈逐请求执行：OIDC 验证 → `(issuer, sub)` 绑定 → 域限制 → Cedar 判权。
5. 命中且授权后，客户端工厂单次转发本请求 Bearer 与关联号；结果按原生转换返回。
6. 未命中回默认原生依赖；已选目标故障映射原生受控错误（≥500 → `SERVICE_UNAVAILABLE`，403 判权 → `NAMESPACE_UNAVAILABLE`，认证失败 → `AUTHENTICATION_REQUIRED`），不试其他身份或后端。

## 脱敏测试矩阵

记录型客户端证据仅保留 `target / payload 键集 / 参数白名单 / 主体 profile / requestId / token 长度`；问句文本、Bearer 令牌与业务行断言不出现在 `repr` 中。

| # | 场景 | 结果 | 零越权证据 |
|---|---|---|---|
| 1 | 工具契约（三配置同构建） | 15 工具与 Schema 一致 | — |
| 2 | 域 A `nl_to_sql` 命中 | 单次转发，options/profile/关联号匹配 | `execute`/预算沿用默认 |
| 3 | 域 B 同策略 | `AUTHENTICATION_REQUIRED`（原生路径） | SQL/Cypher 客户端零调用 |
| 4 | `execute=false`、mode/tier 冲突 | `INVALID_REQUEST` | 零转发，身份未读取 |
| 5 | 仅 viewOntology | 发现 OK，查询 `NAMESPACE_UNAVAILABLE` | SQL 零调用 |
| 6 | 仅 query | 查询转发，发现 `NAMESPACE_UNAVAILABLE` | — |
| 7 | 未绑定主体 | 两工具 `NAMESPACE_UNAVAILABLE` | 绑定读取各一次即拒 |
| 8 | 伪造令牌（独立密钥） | `AUTHENTICATION_REQUIRED` | 绑定存储零读取 |
| 9 | 禁用主体 | `NAMESPACE_UNAVAILABLE` | 零转发 |
| 10 | 绑定存储故障 | `SERVICE_UNAVAILABLE` | 零转发 |
| 11 | 原生工具对照（list_metrics） | `AUTHENTICATION_REQUIRED`（真实扩展身份栈） | 路由依赖零触碰 |
| 12 | 交错并发 | 每目标仅收对应主体/端点/关联号 | 环境与默认 Session 前后一致 |
| 13 | 单目标连接故障 | 该请求 `SERVICE_UNAVAILABLE`，其余路由照常 | 故障不扩散 |
| 14 | 重复路由/非法端点/非回环 SQL | 监听前 `ValueError`/`LocalServeEndpointError`，`enabled()=False` | 无监听 |
| 15 | 选中目标宕机 | `SERVICE_UNAVAILABLE` | 原生身份步零进入（不回退） |
| 16 | 两步撤除 | 第一次恢复发现+显式 Cypher+原生拒绝；第二次恢复同构建原生基线 | 依赖访问计数移除后停止增长 |

## 未验证范围与例外依据

- 真实 SQL Serve 入口未验收：本 change 交付注册接口、隔离与回归证据，真实模型结果由 SDM-05 验收（任务前置约定）。
- `packages/context-manager/tests/unit/test_cypher_audit.py` 5 例失败为主仓基线复现（`context-ontology-accelerator` 主仓同配置同败），本 change 未改动 context-manager 文件，不计入。
- 浏览器端到端未运行：本 change 无 UI 面；真实 OIDC 双进程链路已在原生接入切片验收并为主规格基线。
- OpenSpec 严格校验：`pnpm exec openspec validate vs-native-mcp-extension-compatibility --strict` 通过；归档后复核主规格 `native-mcp-backend-compatibility`。

## 结论

- R1：通用分派扩展点与迁移完成，15 工具契约、能力门、结果与错误语义全部保持；第二个查询目标经启动装配接入，原生路径零分支改动。
- R2/R3：按受信来源、工具、域与显式策略逐请求判权；伪造、禁用、越域、绑定与依赖故障均受控终止、零替代调用；客户端、端点、凭据与请求状态按路由隔离，进程环境与默认 SDK 会话不变。
- R4：非法装配监听前拒绝，选中目标故障不回退，两步撤除可复核且关闭后自托管依赖访问为零。
