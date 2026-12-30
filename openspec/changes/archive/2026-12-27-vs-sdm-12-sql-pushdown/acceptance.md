# 验收记录：受信模型 SQL 整体下推（vs-sdm-12-sql-pushdown）

- 日期：2026-12-27
- 分支：`dev/v0.4.0`（主工作树，基线 9149278 含 SDM-08 归档）
- 提交与 tag：组1、组2（`vs-sdm-12-group1-2026-12-27`、`vs-sdm-12-group2-2026-12-27`，任务 1.1–2.2，同一实现提交——EP12 客户端、编译器与下推引擎是单一可构建单元，拆分会产生无法独立通过单测的中间提交）；组3（`vs-sdm-12-group3-2026-12-27`，任务 3.1–3.2，勾选与验收记录提交）
- 证据边界：本机单测与进程内装配验收。回环夹具只回放去敏样本，配合 `SqlFixtureService` 记录型 SQL 服务（逐请求罐头响应 + 请求体登记）；下推客户端在本机真实发起 HTTP，不触达真实 SDM 服务。

## 单元回归

- 本切片套件 **42 passed**（[test_vs_sdm_12_pushdown.py](../../../../tests/unit/test_vs_sdm_12_pushdown.py)）：
  - `TestSqlClientSubmission` 6 例（任务 1.1）：整条计划一次 POST（statement、participants 回显、`maxRows=501` 上限）；bearer 走 `Authorization`、API key 走 `X-API-Key` 且永不混用；401/403/502 终止并脱敏（失败信息不含 SQL 文本与服务响应体）；302 重定向拒绝且凭据不离开批准源（仅一次请求，不跟随）；凭据引用解析失败在发出任何请求前拒绝；慢服务被提交超时切断。
  - `TestTargetCompiler` 5 例（任务 1.2）：PG 方言目标渲染且不触物理 catalog；仅顶层只读 SELECT 可下推——多语句 Block、INSERT、UPDATE、DELETE、CREATE、SET、VACUUM、GRANT 全部 `backend-plan-unreadable` 拒绝；提交前把批准关系重命名为逐模型 code（服务只见已发布编码）且回改名比对证明等价；JOIN 提交重命名每个参与方；未映射关系在任何提交前拒绝。
  - `TestPushdownDelivery` 3 例（任务 2.1）：501 行授权快照上 `COUNT(materials_name)` 一次 SQL、`business_requests()==[]`（零明细分页）、`CountingEngine.built==[]`（零 DataFusion 会话）；分组与嵌套聚合保持一次提交；经 `federation_stack` 的批准 FK JOIN 一次提交、双参与方绑定回显、零页读取零会话。
  - `TestResultEnvelope` 8 例（任务 2.2）：空集仍携带完整声明类型；`columnTypes` 缺列拒绝（`sql-result-types`）；行宽漂移拒绝（`sql-result-rows`）；参与方回显版本漂移拒绝（`version-drift`）；用户 LIMIT 原样保留且不计截断；`max_rows=500` 时 N+1 边界截断（500 行 + `truncated=true`，原生 QueryResult 平价）；`hasMore=true` 而行数不足上限的服务上限歧义拒绝（`sql-result-end`）；`resolvedSql` 等内部字段丢弃不透传。
  - `TestTermination` 8 例（任务 3.1）：401/403/502 终止——零明细分页回退、`aclose` 恰一次；失败信息不泄露 SQL、业务值与凭据；探针撤权在 SQL 提交前终止（零请求）；预算被服务耗尽按超时终止；每次尝试解析同一凭据引用、绝无替代身份；函数不支持（`MD5`）在冻结前拒绝——零页读取、零 SQL 提交、无执行资源产生。
  - `TestPushdownDisabled` 3 例（任务 3.2）：`executionBackend=sdm-pushdown` 缺 `sqlQueryPath` 配置加载即拒绝、补齐后解析成功；畸形 SQL 路径拒绝；无后端时既有分页路径照旧（2 次页读取、SQL 服务零接触）。
- 既有回归：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q -k "vs_sdm or vs_native_mcp or vs_jdbc or vs_console"` **566 passed, 9 skipped**（较 11 基线的 443 例含 SDM-08 四套件与本切片 42 例净增；9 例跳过同 07 口径——公开镜像约定）。04/04A/05/06/07/08/11 及 MCP 路由、JDBC、控制台套件无 SDM-12 专用分支；执行器与策略行为由既有套件全覆盖。
- 全量 `tests/unit`：1553 passed，10 failed——7 例 CI/元数据失败（`test_python_packages_run_in_ci`、`test_repo_checks_on_the_mirror`、`test_unit_marker_coverage`）与 3 例 onto01 凭据依赖失败（`test_vs_onto_engine_local_scan_worker`，需 `source "$HOME/.config/coa/regression/onto01/credentials.env"`）。**已用 HEAD（9149278）基线 worktree 复跑证实 7 例元数据失败为既有失败，与本切片无关**；切片未改 nx 目标、CI 清单或 packages/*。
- 原生回归（停用扩展口径）：`uv run pytest packages/context-manager/tests/unit/{test_cypher_executor,test_cypher_bound_executor,test_cypher_authorization,test_authz_invariants,test_athena_executor,test_composite_executor}.py -q` **254 passed, 4 failed**。4 例失败均在 `test_cypher_bound_executor.py`，与 [SDM-11 验收记录](../2026-12-27-vs-sdm-11-execution-backend-spi/acceptance.md)登记的既有原生失败同文件同性质；本切片未改 `coa_serve` 与原生包。
- 静态检查：`ruff check`、`ruff format` 通过（含切片六文件）；`mypy --follow-imports=skip --ignore-missing-imports` 对 `sql_pushdown.py`、`sql_serve.py`、`api_client.py` 无问题。
- 严格校验：`pnpm exec openspec validate vs-sdm-12-sql-pushdown --strict` 通过。

## 实际接口与装配

- 传输（EP12.1）：[api_client.py](../../../../deploy/shared/sdm-connector/sdm_connector/api_client.py) 新增 `post_sdm_json`——与 `read_sdm_json` 同一套 URL 守卫（scheme/host/userinfo/query/fragment/路径校验、`_RejectRedirect` 拒绝跟随重定向），POST 体为 JSON，凭据由调用方头部携带，401/403/5xx 与传输失败折叠为 `SdmApiError(stage, status, detail)`。
- 客户端（EP12.1）：[sql_pushdown.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_pushdown.py) `SdmSqlClient`——地址只来自装配期部署配置（`SqlServeConfig.sqlQueryPath`，`_is_sql_path` 校验路径形态），绝不取自工具输入、重定向或控制台样本；凭据经 EP7.3 `QueryCredentialProvider` 每次提交解析（bearer=`Authorization`、api_key=`X-API-Key`），请求体 `{statement, participants, maxRows}`。
- 编译器（EP12.2）：`SdmSqlCompiler.prepare` 把冻结计划渲染为 PG 方言目标（复解析 + 自渲染一致），仅放行顶层只读 SELECT 并拒绝 17 类非读语句构造；`render_submission` 在执行器复核之后才执行——把批准逻辑关系重命名为逐模型已发布 code（`node.this` 重写），回改名复解析比对规范化 SQL 证明等价（`backend-target-divergence` 拒绝任何漂移）。物理表名与 catalog 永不出现在提交文本；参数已由冻结计划绑定为字面量，无用户文本拼接。
- 信封验证（EP12.3）：`_verified_envelope` 锁定记录型契约——有序列名（唯一非空）、`columnTypes` 覆盖全部列（空集同样校验）、行键与列精确相等、`hasMore` 布尔、`hasMore` 与 N+1 行数证据一致（`maxRows = plan.max_rows + 1`；不一致即 `sql-result-end` 拒绝，不猜截断）、参与方回显逐一核对 code/version/snapshot（漂移即 `version-drift`）；`resolvedSql` 等内部字段只丢弃不透传。
- 下推引擎：`SdmPushdownEngine` 按 EP11.2 `ExecutionBackend` 实现——`prepare` 只编译、`execute` 一次提交（剩余预算作为传输超时，取消即断连；`remaining<=0` 先拒绝）、`aclose` 空释放；执行器既有 `_verify_target`（方言解析、CTE/子查询排除、函数白名单、关系集合精确相等、规范化一致性）与 `before-first-read`/`before-delivery` 探针对下推路径同样生效。
- 装配接线：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) `SqlServeConfig.sqlQueryPath`（配置加载期校验：pushdown 后端必须配对 `sqlQueryPath`、路径形态守卫）；`build_sql_serve_runtime` 在 `executionBackend=sdm-pushdown` 时构造共享 `SdmSqlClient`（凭据提供者与分页读同一 EP7.3 选择）并经 `backend_factory` 每次执行构造引擎。默认装配不变，部署默认值仍由 13 调整。

## 与 13 / 09 / 10 的交接

- **部署配置（给 13）**　`executionBackend: "sdm-pushdown"` + `sqlQueryPath: <批准源上的 SQL 服务路径>` 即启用整体下推；缺路径启动即 `SqlServeConfigError`。13 接入部署配置时只动装配默认值与失败不换路语义，原生执行器与 EP12 模块无需改动。
- **方言子集（给 13）**　已证明可下推的子集 = 执行器 `_verify_target` 已核准的计划（顶层只读 SELECT、白名单函数、无 CTE/子查询）经 PG 渲染且复解析自洽；提交文本按批准 code 寻址。`SET`/`VACUUM`/`GRANT` 等非读根语句与多语句一律拒绝。
- **正式服务条件（给 09/10）**　本切片锁定的是记录型信封契约（`columns`/`columnTypes`/`rows`/`hasMore`/`participants`），由单元夹具固定；真实 SDM SQL 服务的外发契约、身份模式与端到端行为未验证，按 09 的真实核验条件在真实环境执行后才可升级为正式验收。错误信封映射（`sql-service-refused`/`sql-service-unavailable`/`version-drift`/`sql-result-*`/`query-credential-unavailable`）已进入 serve 层 `_mapped_failure` 链。

## 未验证范围与后续

- 真实 SQL 服务路径不在本切片：客户端与信封契约都在本机回放，正式服务的请求/响应形态由 09 真实核验、10 做端到端路由验收。
- 重定向拒绝、错误脱敏与身份边界只在回环上验证；真实部署的反向代理行为不在覆盖范围。
- 原生 `test_cypher_bound_executor.py` 4 例既有失败：与本切片无关（见单元回归），跟踪位置为原生执行器维护方。
- 夹具边界：`SqlFixtureService` 只证明提交形态、信封验证与终止链；`COUNT(*)` 无可读列被策略既有 `no-columns` 审计拒绝（本切片测试改用 `COUNT(materials_name)`），该行为属 04 既有契约，未在本切片变更。
