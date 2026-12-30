# 验收记录：执行后端 SPI（vs-sdm-11-execution-backend-spi）

- 日期：2026-12-27
- 分支：`dev/v0.4.0`（主工作树，基线 d264413 含 SDM-07 归档）
- 提交与 tag：组1（da67c95，`vs-sdm-11-group1-2026-12-27`，任务 1.1–1.2）；组2（c15e9ec，`vs-sdm-11-group2-2026-12-27`，任务 2.1–2.2）；组3 本提交（`vs-sdm-11-group3-2026-12-27`，任务 3.1–3.2）
- 证据边界：本机单测与进程内装配验收。回环夹具只回放去敏样本，配合固定的身份、Cedar 与 SQL writer 桩；DataFusion 后端在本机真实执行 Arrow 会话，不触达真实服务。

## 单元回归

- 本切片四套件 **43 passed**：
  - `test_vs_sdm_11_plan_contract.py` 5 例（任务 1.1）：单表与联邦计划冻结（trino 规范文本先于 postgres 引擎渲染、`CAST(x AS DOUBLE)` 方言见证）、类型化参数绑定后冻结、列映射、参与集合与 `policy_digest` 审批链摘要（primaryKey 漂移改变摘要）；无逻辑计划的旧策略保持既有单后端路径（501 行真实读取，后端零调用）。
  - `test_vs_sdm_11_backend_protocol.py` 15 例（任务 1.2）：`ExecutionBackend` 协议运行时识别；记录型后端 prepare 阶段收到一次冻结计划与只读上下文（plan/specs/budget 同一对象/deadline/probe/reader/`max_full_rows`/`schema_scope`），构造与 prepare 阶段零业务读取、上下文不携带查询凭据；10 种篡改目标（unparseable/garbage/wrong-dialect/cte → `backend-target-invalid`；extra-column/changed-predicate/dropped-predicate/changed-param/extra-relation/changed-order → `backend-target-divergence`）在任何业务请求前拒绝、execute 零调用、仅释放一次；prepare 异常传播且 `aclose` 恰一次。
  - `test_vs_sdm_11_datafusion_backend.py` 20 例（任务 2.1–2.2）：DataFusionEngine 经既有工厂注入后重放 04/05/06 平价用例——空集（声明列形状）、跨页 500+1、NULL 载荷、聚合、SELECT 列序、截断（`truncated=true`，100 行）、类型化参数、06 联邦 JOIN 与 05 单表 serve 回放，结果与旧路径逐字段一致；工厂注册表解析 `datafusion`、未知名拒绝；配置解析 `executionBackend`（缺省空串=旧路径、注册名、空白拒绝）；预算耗尽在工厂调用前拦截、资源上限停止读取并释放一次、探针撤权（prepare 后 execute 前零读取、交付前撤权无交付）、execute 异常与任务取消均恰一次释放、逐请求全新后端实例。
  - `test_vs_sdm_11_compatibility.py` 3 例（任务 3.1）：经真实 `build_sql_serve_runtime` 的三种配置——无 `executionBackend` 保持旧策略（`backend_factory` 为空）且回放 2 行、显式 `datafusion` 装配注册实现且回放一致、显式 `missing-engine` 启动即 `SqlServeConfigError`（指名 `executionBackend` 与未知名）且零上游请求。
- 既有回归：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/ -q -k "vs_sdm or vs_native_mcp or vs_jdbc or vs_console"` **443 passed, 9 skipped**（较 07 基线的 400 例净增 43 例即本切片四套件；9 例跳过同 07 口径——本机 checkout 无 `.npmignore`，`test_published_docs.py` 按公开镜像约定跳过，与切片无关）。04/04A/05/06/07 及 MCP 路由、JDBC、控制台套件无 SDM-11 专用分支；策略与执行器行为变更由既有套件全覆盖（04 执行器契约/分页/隔离/SQL 引擎、04A、05 serve、06 联邦、07 契约/凭据/能力台账/集成）。
- 原生回归（停用扩展口径）：`uv run pytest packages/context-manager/tests/unit/{test_cypher_executor,test_cypher_bound_executor,test_cypher_authorization,test_authz_invariants,test_athena_executor,test_composite_executor}.py -q` **254 passed, 4 failed**。4 例失败均在 `test_cypher_bound_executor.py`，与 [SDM-07 验收记录](../2026-12-27-vs-sdm-07-runtime-contract/acceptance.md)登记的既有原生失败同文件同性质，与本切片无关（本切片未改 `coa_serve`；`grep -rln "sdm_connector" packages/` 为空证明原生包不依赖 SDM 装配）。
- 静态检查：`ruff check`、`ruff format`、pre-commit `mypy`（`--follow-imports=skip --ignore-missing-imports`）通过。

## 实际接口与装配

- 逻辑计划（EP11.1）：[execution_backend.py](../../../../deploy/shared/sdm-connector/sdm_connector/execution_backend.py) `freeze_logical_plan` 在绑定与审计完成后、引擎方言渲染前冻结 `LogicalPlan`（trino 规范化文本含绑定字面量、排序参数对、关系→列映射、`policy_digest`）；`SingleModelPolicy.approve` 与联邦 `_approve_join` 都在 `_finalize` 前冻结；与 `ApprovedPlan.logical` 并存，复用 `read_specs`；无逻辑计划的旧策略走既有单后端路径，不从渲染文本逆推。
- 后端协议（EP11.2）：`ExecutionBackend`（`prepare`/`execute`/`aclose`）+ `CompiledTarget` + 只读 `BackendExecutionContext`（plan/specs/reader/budget/deadline/`max_full_rows`/`schema_scope`/probe，不含凭据值与 `TrustedQueryContext`）；执行器 `_verify_target` 按声明方言解析、拒绝 CTE/子查询、核准函数白名单、关系集合精确相等、规范化文本与冻结计划逐字一致（`backend-target-invalid` / `backend-target-divergence`），校验通过才进入 `execute`；`before-delivery` 探针由两条路径共享，`finally` 统一 `aclose`。
- DataFusion 封装（EP11.3）：`DataFusionEngine.prepare` 仅编译（trino→postgres 渲染并复解析，不可读即 `backend-plan-unreadable`），`execute` 复用共享 `read_all_pages`/`register_and_run`（每请求独占会话、页末按 `page-returned-rows`、共享预算与探针），`aclose` 释放句柄；`EXECUTION_BACKEND_FACTORIES` + `resolve_execution_backend_factory`（未知名 `ValueError`）。
- 装配接线：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) `SqlServeConfig.executionBackend`（缺省空串=旧路径）→ 装配期解析为 `SdmSqlStrategy.backend_factory` → 每次执行构造实例；显式指定但未注册的实现启动即拒绝（`SqlServeConfigError`）。默认装配仍是旧单后端路径，13 才调整部署默认值。

## 与 12 / 13 的交接

- **后端协议（给 12）**　`SdmPushdownEngine` 按 `ExecutionBackend` 实现：`prepare` 只编译、`execute` 收只读上下文（含共享预算与探针）、`aclose` 释放；执行器的目标复核（方言解析、CTE/子查询排除、函数白名单、关系集合、规范化一致性）对下推目标同样生效。测试后端与篡改样本由 [vs_sdm_11_harness.py](../../../../tests/unit/vs_sdm_11_harness.py) 移交：`RecordingBackend`（prepare/execute/aclose 记录 + 定向异常）、`honest_target`、`tampered_target`（10 种篡改模式）、`make_recording_executor`。
- **计划契约（给 12）**　下推目标以 `LogicalPlan.normalized_statement`（trino、参数已绑定）为唯一编译输入；`policy_digest` 覆盖审批链事实，12 的下推计划沿用同一冻结方式；执行器复核的拒绝原因码（`backend-target-invalid`/`backend-target-divergence`/`backend-plan-unreadable`）进入 12 的错误信封映射。
- **部署配置（给 13）**　`SqlServeConfig.executionBackend` 是部署级后端选择的单一入口：缺省旧路径、`datafusion` 注册实现、未知名启动即拒绝。13 调整默认值与失败不换路时只动装配层，原生执行器无需改动。

## 未验证范围与后续

- 真实下推路径不在本切片：`DataFusionEngine` 与记录型后端都在本机回放，正式 SDM 服务的 SQL 提交由 12 接入、09 真实核验。
- `policy_digest` 漂移仅验证了仍可通过审批的向量（primaryKey 变更）；版本/发现摘要/发布漂移在审批层先拒绝（04/07 既有覆盖）。
- 原生 `test_cypher_bound_executor.py` 4 例既有失败：与本切片无关（见单元回归），跟踪位置为原生执行器维护方。
- 夹具边界：回环服务与桩身份只证明装配、平价与拒绝链；真实模型验收按 09 的条件在真实环境执行。
