# Design

## 真实契约（2026-12-28 实测，证据见 vs-sdm-09 upstream-feedback「2026-12-28 补充」）

| 维度 | SDM-014 夹具契约（连接器现行） | 真实 `POST /v1/sql/query` |
| --- | --- | --- |
| 请求体 | `{statement, participants, maxRows}` | `{sql}` 或 `{model}` 二选一；`maxRows`/`limit` 参数无效 |
| 寻址 | 语句内逻辑表名 | SQL 模式 `FROM` 须用模型代码（语义解析编译到物理 SQL）；视图号 502 |
| 响应列 | `columns` + `columnTypes` | 仅 `columns`（列名数组） |
| 行形状 | 对象行（键=列名） | 数组行 |
| 结束标志 | `hasMore` 布尔 + maxRows N+1 证据 | 无；服务端追加硬性 `LIMIT 500`，覆盖语句自带 LIMIT |
| 绑定回显 | `participants`（code/publishedVersion/snapshot） | SQL 模式无回显；模型模式回显 `model_version`+`definition_checksum` |
| 其余 | — | `row_count`、`sql`、`semantic_sql`、`mode`、`timings`（`sql.row_filter`/`sql.mask` 服务端授权）、`query_id/question_id` |

## 决策点与决策

- **DP-1　推进路径（用户已确认）**　先适配解除阻塞＋并行上游确认。上游三项确认（SQL 模式绑定回显、截断标志或等价完成性判定依据、服务上限可配置）登记在 vs-sdm-09 `upstream-feedback.md`，作为并行跟进材料，不作为本变更前置；上游答复后再升级保证。
- **DP-2　执行寻址与提交体**　选择 SQL 模式 `{sql}` 单键提交。否决模型模式：它执行整个已发布定义并返回全部列，超出「仅获准投影」语义；获准计划是审核过的投影语句，必须按语句执行。逻辑表名与发布编码不同时在提交渲染处幂等改写为编码（G/H 两者相同，改写为兜底），改写后的提交语句仍走既有 `_verify_target` 全量复核，审查语义不变。
- **DP-3　绑定证明降级**　SQL 模式响应无绑定回显，参与者绑定证据降级为提交前既有实时协议核对（`_check_live_protocol`，对照获准声明与版本）。提交瞬间到服务执行瞬间的模型改版残余窗口如实登记为缩水保证；不虚构响应侧绑定证据。014 的 `participants` 回显门整体移除，由提交前门承担漂移检测。
- **DP-4　结果边界 fail-closed 规则**　以 `row_count` 与计划上限、服务硬上限（500）、语句自带 LIMIT 三者关系判定：
  1. `row_count == 500`（服务硬上限）→ 拒绝（`sql-result-end`）：无法区分恰好完整与被上限截断；
  2. `plan.max_rows < row_count < 500` → 交付前 `plan.max_rows` 行，`truncated=true`（行数证据证明更多行存在）；
  3. `row_count < plan.max_rows` 且（语句无 LIMIT 或 LIMIT > row_count）→ 完整交付，`truncated=false`；
  4. 语句自带 LIMIT 恰好等于 `row_count` → 拒绝（`sql-result-end`）：LIMIT 自身可能截断，不可判定。
  否决「row_count==max_rows 视为完整」：与 014 的可证明截断语义冲突；调用方可提高计划上限或显式加 LIMIT 后重试。
- **DP-5　列类型来源**　响应无 `columnTypes`，类型取自审批冻结的发现清单（版本清单的有序公开列及声明类型），随 `ApprovedPlan.approved_column_types` 冻结。清单已声明的结果列按声明类型交付；获准语句自身派生的清单外列（聚合别名等，如 `row_cnt`）从清单取不到已审核类型，按「不虚构」原则交付行值但不声明类型；禁止从响应值推断类型或用自托管默认类型冒充已审核类型。结果列集合必须与获准计划投影一致，不一致整体拒绝（`sql-result-columns`）。
  - **DP-5 修订（实施期）**　初稿曾定「响应列名与清单类型键集不一致即拒绝（`sql-result-types`）」。实施时发现该规则会拒绝一切聚合与分组查询（别名 `row_cnt`/`material_count` 不是清单列），与同规格「跨页计数」「关联计划」场景冲突。故改为上述「声明列引用类型、派生列不声明类型、列集合对齐获准投影」规则；拒绝语义并入列集合校验，不再保留独立的 `sql-result-types` 拒绝码。
- **DP-6　数组行归一化**　在信封校验内按列序把数组行无损映射为对象行；长度≠列数即拒绝（`sql-result-rows`），仅此一条固定映射规则，不做位置猜测或类型转换。
- **DP-7　其余响应字段**　`semantic_sql`/`mode`/`timings`/`query_id` 仅留审计记录，不作为验收门（`mode != "semantic"` 不拒绝：服务端语义未承诺该字段稳定）；`row_count` 必须为整数且等于归一化后行数，否则拒绝（`sql-result-rows`）。

## 改动面

- `sql_pushdown.py`　`SdmSqlClient.submit`：请求体改 `{"sql": statement}`；`SdmSqlCompiler.render_submission`：逻辑表名→发布编码幂等改写；`_verified_envelope`：按 DP-4/5/6/7 重写，移除 `hasMore`/`participants` 校验，新增 `row_count` 一致性、数组行归一化、边界规则与语句 LIMIT 检查（LIMIT 从冻结计划解析）。
- `query_executor.py`　`ApprovedPlan` 增加 `approved_column_types: Mapping[str, str]`；`SingleModelPolicy.approve`（联邦对应路径）从清单冻结类型；联邦计划逐参与者类型取各自清单并合并校验。
- 配置　部署侧 `sqlQueryPath` 改 `/v1/sql/query`；`_is_sql_path` 校验语义不变（拒绝控制台试算与行集路径）。
- 零改动　`runtime_contract.py`、`execution_backend.py` 的既有语义；模型行集 API 读取路径（键证据专用，继续其漂移处理）；原生 COA（`packages/`、`libs/`）。

## 测试与验收策略

- 夹具改造：014 契约回环服务改发真实形状信封（去敏构造：假校验值、固定计数、无业务行值）。
- 新增覆盖矩阵：提交体单键、寻址改写、数组行归一化（含长度不符拒绝）、类型来源与键集不一致拒绝、DP-4 边界矩阵（含 LIMIT 恰等行数拒绝）、绑定残余窗口的记录断言、联邦计划多参与者类型合并。
- 真实验收：本机凭据链有效时经适配路径端到端执行获准计划（明细、计数、分组各一），对照 09 验收口径分列两类保证；上限拒绝与截断场景以夹具与真实探针共同覆盖。
- 回归：07/09/11/12/13 既有套件语义断言不改动（夹具形状更新除外）。
