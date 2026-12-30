# Proposal

## Why

VS-SDM-014 把执行入口统一到 SDM 正式 SQL API，其连接器实现按当时推定的夹具契约锁定：提交体 `{statement, participants, maxRows}`，响应要求 `columns + columnTypes + rows（对象行）+ hasMore + participants 回显`。2026-12-28 对真实服务定位并实测了正式 SQL API `POST /v1/sql/query`（证据见 vs-sdm-09 的 upstream-feedback「2026-12-28 补充」）：请求体为 `{sql}` 或 `{model}` 二选一；响应仅回显 `columns/rows（数组行）/row_count/sql/semantic_sql/mode/timings/query_id`，无 `columnTypes`、无 `hasMore`、无 `participants` 回显；服务端追加硬性 `LIMIT 500` 且语句自带 LIMIT 被覆盖。按既有信封校验，连接器对真实服务整体 fail-closed 拒绝（`sql-result-columns`/`sql-result-end`/`sql-result-echo`），这使 vs-sdm-09 任务 2.2 的闭环真实 Serve 交付及其后的 3.2、4.1–4.3 全部硬阻塞，SDM-10 依赖 09 的真实单模型验收记录。用户已确认推进路径：先适配解除阻塞，同时把上游确认项作为并行跟进登记（不作为本变更的前置依赖）。

## 关联 VS

- [VS-SDM-09 真实模型验收](../2026-12-29-vs-sdm-09-real-model-acceptance/proposal.md)：**阻塞修复**。本变更适配真实 `/v1/sql/query` 契约，解除其任务 2.2 闭环 Serve 交付被推定夹具契约硬阻塞的状态；真实 Serve 交付验收仍由 09 执行，本变更不替代其验收。
- [VS-SDM-10 联邦隔离](../../vs-sdm-10-federation-isolation/proposal.md)：**前置**。10 的联邦实施依赖本变更的真实契约提交路径、数组行归一化与联邦类型合并语义。
- [VS 台账](../../../../docs/vertical-slices/registry.md)：本变更作为非 VS 支撑 change 登记，阻塞修复与前置关系见 SDM-09/10 行及非 VS change 表。

## What Changes

- 自托管 SDM 连接器（`deploy/shared/sdm-connector`）的 SQL 下推执行路径适配真实 `POST /v1/sql/query` 契约：
  - 提交体改为 `{"sql": <获准语句>}` 单键（SQL 模式），不再发送 `participants`/`maxRows`；语句经既有编译目标渲染管线产出，寻址保持获准逻辑表名，提交渲染时把逻辑表名改写为获准发布编码（当前两模型两者相同，改写为幂等兜底），改写后仍走既有 `_verify_target` 全量复核。
  - 结果信封校验适配真实响应：`columns`（有序唯一列名）+ `rows`（数组形式，按列序严格归一化为对象行）+ `row_count`（与行数一致性核对）；列集合仍必须等于获准计划投影（既有 `expected_columns` 检查保留）；`semantic_sql`/`mode` 仅记录，不作为验收门。
  - `columnTypes` 不取自响应：从审批冻结的发现清单（有序公开列及其声明类型）取，随 `ApprovedPlan` 冻结。清单已声明的结果列按声明类型交付；获准语句自身派生的清单外投影（聚合别名等）不虚构已审核类型（实施期 DP-5 修订：严格键集一致会拒绝计数与分组查询）；结果列集合必须等于获准计划投影，不一致整体拒绝。
  - 结果边界 fail-closed 语义替代 `hasMore`：`row_count` 达到服务硬上限（500）时无法区分完整与截断，整体拒绝；`row_count > 计划上限` 时仅交付计划上限行并标记 `truncated=true`（行数证据可证明存在更多行）；`row_count < 计划上限` 且语句自带的 LIMIT 大于行数（或无 LIMIT）时判定完整；语句自带 LIMIT 恰好等于行数时同样不可判定，整体拒绝。
  - 参与者绑定回显缺失的替代门：绑定与版本漂移在提交前由既有实时协议核对（`_check_live_protocol`）把关；响应无回显导致提交瞬间到服务执行瞬间存在模型改版的残余窗口，按记录如实登记为缩水保证，不虚构绑定证据。
- 明确不在本变更范围：模型行集 API（`/api/v1/semantic/{code}/query`）的成功页漂移（继续 fail-closed，仅服务于键证据读取的既有路径）；上游三项确认（SQL 模式绑定回显、截断标志或等价完成性判定依据、服务上限可配置）已登记在 vs-sdm-09 的 upstream-feedback，等待上游答复后再升级保证，不阻塞本变更。
- 原生 COA 代码（`packages/`、`libs/`）零改动；执行后端 SPI（EP11.2）、单次提交、零模型分页、零自托管会话的既有语义全部保留。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `sdm-query-execution`: 修改「受信模型 SQL 整体下推」与「完整且有界的行集」中的提交体、结果信封与结果边界场景为真实 `POST /v1/sql/query` 契约；新增「真实 SQL API 提交与结果信封」要求，覆盖提交体、数组行归一化、类型来源、绑定证明降级与 fail-closed 边界规则。

## Impact

- **代码**　`deploy/shared/sdm-connector/sdm_connector/`：`sql_pushdown.py` 的 `SdmSqlClient.submit`（提交体）与 `_verified_envelope`（信封校验与边界规则）、`SdmSqlCompiler.render_submission`（逻辑表名→发布编码改写）；`query_executor.py` 的 `ApprovedPlan` 增加 `approved_column_types`（审批时从清单冻结）。`runtime_contract.py`、`federation.py`、`execution_backend.py` 的既有语义不动。
- **测试**　`deploy/shared/sdm-connector/tests/unit/`：014 契约夹具与回环服务改发真实形状信封（去敏构造）；新增 `test_vs_sdm_sql_api_adaptation.py` 覆盖提交体、数组行归一化、类型来源、边界规则矩阵（含语句 LIMIT 恰等行数拒绝、服务上限拒绝、超计划上限截断）、绑定残余窗口的如实记录；既有 07/09/11/12/13 套件回归不改动语义断言。
- **真实验收**　本机凭据链有效时，经适配后的连接器执行路径对真实服务端到端提交获准计划并交付结果（vs-sdm-09 任务 2.2 闭环 serve 的前置），证据按 09 验收记录口径留存（分列模型定义保证与业务数据读取保证）。
- **下游依赖**　vs-sdm-09 任务 2.2 及之后、SDM-10 的联邦实施依赖本变更；`sqlQueryPath` 部署配置改为 `/v1/sql/query`。
