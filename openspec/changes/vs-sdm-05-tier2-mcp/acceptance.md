# 验收记录：SDM 核心 MCP（vs-sdm-05-tier2-mcp）

- 日期：2026-12-26
- 分支：`feat/vs-sdm-05-tier2-mcp`（worktree `coa-sdm-05`，基线含 04A 归档）
- 提交与 tag：组1 本提交（`vs-sdm-05-group1-2026-12-26`，任务 1.1–1.4）
- 证据边界：本机单测验收，夹具与 04A 归档规格一致（501 行快照、第 500/501 行重复对、活动发布 `S00017H-v3`）。任务 2.1 的真实 S00017H 对照按 [04A 验收记录](../vs-sdm-04a-real-contract-alignment/acceptance.md)的未验证范围延期，未获真实证据前真实查询保持关闭。

## 单元回归

- 本切片四套件：**55 passed**。
  - `test_vs_sdm_05_readiness.py` 22 例（任务 1.2）：核验候选激活、federation 分支回读 `queryable`、版本清单核验；仅有元数据凭据、清单缺失、半完成激活、版本不匹配、审核引用漂移、queryable 未置位、执行器不健康拒绝；同版本 checksum/字段类型漂移、重扫、版本切换、撤销与清理失败的漂移判定；无匹配就绪记录时零业务读取；撤除先于失败关闭。
  - `test_vs_sdm_05_sql_serve.py` 23 例（任务 1.3）：独立 SQL Serve 装配全链（可信模型与目录、本体检索、SQLGenerator、NLtoSQLStrategy、SQLFirewall、04 请求级执行器）；MCP 与 Serve 两级判权、伪造身份、直发 `execute=false`、越权列、转发后撤权与交付前撤权；拒绝阶段与读数逐项核对，中途失败不交付部分结果。
  - `test_vs_sdm_05_route_matrix.py` 5 例（任务 1.1）：经原注册点（`backend_extension.install` + `query_client_factory`）接入进程内 `SqlServeApp`；`execute` true/省略都交付且原生契约只序列化 false，载荷（strategy/tierOverride/mode/maxResults/timeoutMs/profile/关联号）逐字段核对；预算、进度（先 0.0 后 1.0）与审计携带同一关联号；越域保持原生分派；`execute=false`、mode/tier 冲突在身份判权前拒绝，零转发零审计；Serve 准入拒绝（HTTP 403）映射为调用方安全的 503，生命周期完整收尾、无回退。
  - `test_vs_sdm_05_mcp_surface.py` 5 例（任务 1.4）：真实 Streamable HTTP `/mcp`（uvicorn 回环 + FastMCP session manager）；initialize 与 tools/list 对照同构建默认 15 项及 Schema 平价；仅发现、仅查询、两者都有、跨域令牌四主体核对词表版本与激活发布版本一致、两项授权独立判断、拒绝时 Serve 与发现读取零转发。
- 原生扩展回归（`test_backend_extension` + `test_local_native_dispatch` + `test_mcp_extension_endtoend`）：**64 passed**。
- 静态检查：`ruff check`、`ruff format` 通过（120 字符行宽）。

## 实际接口与路由样例

- SQL 路由注册：[sql_serve.py](../../../deploy/sdm-connector/sdm_connector/sql_serve.py) 提供 `install_sql_route`，复用通用分派扩展的原注册点 `backend_extension.install(config, query_client_factory=...)`，路由约束 `QueryConstraints(mode="standard", tier_override=2, require_execution=True)`，启用域经 `SCL_MCPX_SQL_NAMESPACES` 配置。未选择该路径的域和策略保持原生契约。
- 就绪管理：[readiness.py](../../../deploy/sdm-connector/sdm_connector/readiness.py) 的 `ActivationCoordinator` 激活时核验候选引用（`approval-reference-drift`）、版本匹配与 `queryable` 回读，`verify()` 以存储记录判定漂移（`state-drift`、`version-drift`、`queryable-revoked`），读取与交付前复核。
- 客户端示例：[coa-sdm-core-mcp.md §1](../../../docs/architecture/coa-sdm-core-mcp.md#1agent-怎么用) 提供可运行的 Python 示例（OIDC 令牌经既有凭据链获取、两工具允许清单、initialize/tools/list/tools/call），与 1.4 端到端测试互为证据。
- harness 契约：[vs_sdm_05_harness.py](../../../tests/unit/vs_sdm_05_harness.py) 的 `ServeBackedClient` 镜像生产传输契约——受控错误走 HTTP 200 体，任何非 200（含 Serve 准入阶段拒绝）映射为调用方安全的 503；拒绝原因不出网。

## 调用顺序（交付链）

1. MCP 参数与能力检查后按受信来源、启用域和显式策略选路；约束不符在身份判权前拒绝。
2. 路由判权链：参数校验 → 绑定存储解析主体 → 令牌域限制 → Cedar `require(principal, action, namespace)`；拒绝零转发。
3. SQL Serve 独立校验令牌、主体绑定、域与 Cedar，重建可信 profile，忽略请求体中的授权声明。
4. 就绪核验：激活记录与版本清单比对，交付前复核；漂移或撤权在业务读取前终止，撤除先于失败关闭。
5. NLtoSQL 生成 SQL、SQLFirewall 审核、04 执行器分页读取获准行集，同一预算与快照内交付。

## 未验证范围与后续

- 任务 2.1 真实 S00017H 对照：按 04A 验收记录延期，待有效服务端凭据后执行。
- 任务 2.2（撤回与关闭复测）、2.3（跨页夹具经 MCP + 故障矩阵）：组2 实施。
