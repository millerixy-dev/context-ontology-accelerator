# 验收记录：SDM 核心 MCP（vs-sdm-05-tier2-mcp）

- 日期：2026-12-26
- 分支：`feat/vs-sdm-05-tier2-mcp`（worktree `coa-sdm-05`，基线含 04A 归档）
- 提交与 tag：组1（`vs-sdm-05-group1-2026-12-26`，任务 1.1–1.4）；组2 本提交（`vs-sdm-05-group2-2026-12-27`，任务 2.2–2.3）
- 证据边界：本机单测验收，夹具与 04A 归档规格一致（501 行快照、第 500/501 行重复对、活动发布 `S00017H-v3`）。任务 2.1 的真实 S00017H 对照按 [04A 验收记录](../2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)的未验证范围延期，未获真实证据前真实查询保持关闭。

## 单元回归

- 本切片四套件：**55 passed**。
  - `test_vs_sdm_05_readiness.py` 22 例（任务 1.2）：核验候选激活、federation 分支回读 `queryable`、版本清单核验；仅有元数据凭据、清单缺失、半完成激活、版本不匹配、审核引用漂移、queryable 未置位、执行器不健康拒绝；同版本 checksum/字段类型漂移、重扫、版本切换、撤销与清理失败的漂移判定；无匹配就绪记录时零业务读取；撤除先于失败关闭。
  - `test_vs_sdm_05_sql_serve.py` 23 例（任务 1.3）：独立 SQL Serve 装配全链（可信模型与目录、本体检索、SQLGenerator、NLtoSQLStrategy、SQLFirewall、04 请求级执行器）；MCP 与 Serve 两级判权、伪造身份、直发 `execute=false`、越权列、转发后撤权与交付前撤权；拒绝阶段与读数逐项核对，中途失败不交付部分结果。
  - `test_vs_sdm_05_route_matrix.py` 5 例（任务 1.1）：经原注册点（`backend_extension.install` + `query_client_factory`）接入进程内 `SqlServeApp`；`execute` true/省略都交付且原生契约只序列化 false，载荷（strategy/tierOverride/mode/maxResults/timeoutMs/profile/关联号）逐字段核对；预算、进度（先 0.0 后 1.0）与审计携带同一关联号；越域保持原生分派；`execute=false`、mode/tier 冲突在身份判权前拒绝，零转发零审计；Serve 准入拒绝（HTTP 403）映射为调用方安全的 503，生命周期完整收尾、无回退。
  - `test_vs_sdm_05_mcp_surface.py` 5 例（任务 1.4）：真实 Streamable HTTP `/mcp`（uvicorn 回环 + FastMCP session manager）；initialize 与 tools/list 对照同构建默认 15 项及 Schema 平价；仅发现、仅查询、两者都有、跨域令牌四主体核对词表版本与激活发布版本一致、两项授权独立判断、拒绝时 Serve 与发现读取零转发。
- 原生扩展回归（`test_backend_extension` + `test_local_native_dispatch` + `test_mcp_extension_endtoend`）：**64 passed**。
- 静态检查：`ruff check`、`ruff format` 通过（120 字符行宽）。

## 实际接口与路由样例

- SQL 路由注册：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 提供 `install_sql_route`，复用通用分派扩展的原注册点 `backend_extension.install(config, query_client_factory=...)`，路由约束 `QueryConstraints(mode="standard", tier_override=2, require_execution=True)`，启用域经 `SCL_MCPX_SQL_NAMESPACES` 配置。未选择该路径的域和策略保持原生契约。
- 就绪管理：[readiness.py](../../../../deploy/shared/sdm-connector/sdm_connector/readiness.py) 的 `ActivationCoordinator` 激活时核验候选引用（`approval-reference-drift`）、版本匹配与 `queryable` 回读，`verify()` 以存储记录判定漂移（`state-drift`、`version-drift`、`queryable-revoked`），读取与交付前复核。
- 客户端示例：[coa-sdm-core-mcp.md §1](../../../../docs/architecture/coa-sdm-core-mcp.md#1agent-怎么用) 提供可运行的 Python 示例（OIDC 令牌经既有凭据链获取、两工具允许清单、initialize/tools/list/tools/call），与 1.4 端到端测试互为证据。
- harness 契约：[vs_sdm_05_harness.py](../../../../tests/unit/vs_sdm_05_harness.py) 的 `ServeBackedClient` 镜像生产传输契约——受控错误走 HTTP 200 体，任何非 200（含 Serve 准入阶段拒绝）映射为调用方安全的 503；拒绝原因不出网。

## 调用顺序（交付链）

1. MCP 参数与能力检查后按受信来源、启用域和显式策略选路；约束不符在身份判权前拒绝。
2. 路由判权链：参数校验 → 绑定存储解析主体 → 令牌域限制 → Cedar `require(principal, action, namespace)`；拒绝零转发。
3. SQL Serve 独立校验令牌、主体绑定、域与 Cedar，重建可信 profile，忽略请求体中的授权声明。
4. 就绪核验：激活记录与版本清单比对，交付前复核；漂移或撤权在业务读取前终止，撤除先于失败关闭。
5. NLtoSQL 生成 SQL、SQLFirewall 审核、04 执行器分页读取获准行集，同一预算与快照内交付。

## 组2（2026-12-27，任务 2.2–2.3）

- 本切片两套件新增 **9 例**，全量六套件 **64 passed**：
  - `test_vs_sdm_05_pages.py` 6 例（任务 2.3）：复用 04A 同快照 501 行夹具（前 500 行 type A、第 501 行 type B、第 10/11 行明细重复对），经原生 `query` 工具与真实 `SqlServeApp` 交付——明细答出 501 行且重复对保持重数，聚合答出 A=500、B=1；两次交付的审计关联号与载荷关联号一致，每一页都按核准全序 `id:asc,materials_id:asc` 与声明快照批次读取且只携带查询凭据；501 行跨 2 页读取（页 1/2）同快照同凭据。
  - 故障矩阵：第二页 502 → `SERVICE_UNAVAILABLE` 且无 `resultRows`（无部分交付、无伪空集、无云端替代调用，重试留在同一快照）；调用方 `timeoutMs=300` 截断慢速读取 → 同样受控终止且读取已发生；缺快照（第二页漂移到异快照基准）→ 中途终止，声明快照的页正常读取；在途撤权 → `NAMESPACE_UNAVAILABLE`，页已读取但零交付，阶段记录 `("error", "dispatch")`。
  - `test_vs_sdm_05_shutdown.py` 3 例（任务 2.2）：无权主体重复提问每次经 Serve 准入再次拒绝（`("denied", "identity")` ×2）、零业务读取、审计全部失败；`withdraw()` 先移记录后尽力清理（fail-closed），撤回后提问在就绪阶段终止、读取数停在基线；移除 SQL 路由配置并重启原生装配后，查询与发现路由为空、`MCPConfig()` 默认装配不安装任何路由，未路由的 `nl_to_sql` 走原生判权（`AUTHENTICATION_REQUIRED`）、原生 Cypher 能力门先于判权（该装配下 `STRATEGY_UNAVAILABLE`），SQL 路由从不认领 Cypher 策略（路由在装时 `resolve_query(strategy="nl_to_cypher")` 返回 route 与 refusal 均空），Serve 零接触、载荷不含查询凭据值（无 SDM 凭据串用）。
- Cypher 装配回归：前置归档的分派扩展测试保留显式图查询契约（`test_mcp_extension_endtoend` 等），本组复跑通过；`test_vs_sdm_05_shutdown.py` 模块文档说明该分工。
- 伪空集边界修复（OCP 内收口）：原生 `StructuredQueryTier` 循环把策略异常记为未命中 → 编排层 404 `NoResultError` → MCP 工具把非 Cypher 策略的 404 译成"成功空集"，SDM 执行失败会被伪装成空结果。修复限定在 SDM 模块：`sql_serve.py` 的 `_MAPPED_FAILURE` ContextVar 由适配器在抛出前记录受控错误，每次 dispatch 复位，Serve 边界优先还原其自身状态与类型，不触碰原生代码。故障矩阵四例（含伪空集断言）即为回归证据。
- 原生扩展回归：`test_backend_dispatch` + `test_backend_extension` + `test_local_native_dispatch` + `test_mcp_extension_endtoend` + `test_dispatch_isolation` + `test_dispatch_lifecycle` **97 passed**，确认 ContextVar 变更不影响扩展与原生分派行为。
- 静态检查：`ruff check`、`ruff format --check` 通过；`mypy --follow-imports=skip --ignore-missing-imports` 对组2 五个文件通过。
- 复测命令（组2）：
  ```
  uv run --no-sync pytest tests/unit/test_vs_sdm_05_readiness.py tests/unit/test_vs_sdm_05_sql_serve.py tests/unit/test_vs_sdm_05_route_matrix.py tests/unit/test_vs_sdm_05_mcp_surface.py tests/unit/test_vs_sdm_05_pages.py tests/unit/test_vs_sdm_05_shutdown.py -q -p no:cacheprovider
  uv run --no-sync pytest packages/mcp-server/tests/unit/test_backend_dispatch.py packages/mcp-server/tests/unit/test_backend_extension.py packages/mcp-server/tests/unit/test_local_native_dispatch.py packages/mcp-server/tests/unit/test_mcp_extension_endtoend.py packages/mcp-server/tests/unit/test_dispatch_isolation.py packages/mcp-server/tests/unit/test_dispatch_lifecycle.py -q -p no:cacheprovider
  ```
- 回退与恢复：移除 `SCL_MCPX_*` SQL 路由环境变量并重启 MCP 进程即回到原生装配（`install(MCPConfig()) is False` 证明默认配置不安装任何路由）；就绪撤回用 `ActivationCoordinator.withdraw`，先移记录再尽力清理、失败关闭；关闭后原生清单、发现与未路由策略按原生契约应答（上述 shutdown 断言即恢复证据）。

## 未验证范围与后续

- 任务 2.1 真实 S00017H 对照：按 04A 验收记录延期，待有效服务端凭据后执行；未获真实对照证据前真实查询保持关闭。
