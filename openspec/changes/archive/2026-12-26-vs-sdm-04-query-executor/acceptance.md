# Acceptance

VS-SDM-04　SDM 单模型查询执行器的验收记录。规格场景（[spec](specs/sdm-query-execution/spec.md)）逐条对应可复现证据；测试命令均在仓库根目录执行，`pytest` 前缀 `uv run`。全部 62 项 SDM-04 测试经回环 HTTP 服务（真实线缆：路径、查询串、Authorization、错误状态）与真实 DataFusion 引擎执行。

## 证据索引

| 规格场景 / 任务 | 证据 | 位置 |
| --- | --- | --- |
| 执行绑定 · 有效执行 | 原生 `QueryExecutor` 协议对齐（原生参数、`QueryResult` 全字段、`engine="sdm"`、裸逻辑表名），聚合与明细可核对 | `tests/unit/test_vs_sdm_04_executor_contract.py::test_executor_satisfies_native_protocol`、`test_vs_sdm_04_sql_engine.py::test_filters_counts_and_orders_match_reference` |
| 执行绑定 · 禁止读取 | 越权列、跨源、外部函数、CTE、子查询、多语句、非 SELECT、空语句与转换后计划漂移全部零业务请求 | `test_vs_sdm_04_executor_contract.py::test_unauthorized_column_refuses_with_zero_business_requests` 等 6 项零读断言 |
| 执行绑定 · 源端无法执行主体限制 | 两主体对照各读其获准列；宽凭据（scope ⊋ grant）拒绝；凭据越出公开契约拒绝；仅元数据凭据解析协议文档 | `::test_two_subjects_get_their_own_grants_over_the_same_sql`、`::test_wider_credential_than_grant_refuses`、`::test_metadata_credential_never_reaches_the_query_path` |
| 分页封装 · 版本/快照/全序 | 每页核对 version/batch/page 回显、列形状一致、order key 严格递增；`page-returned-rows` 短页终止（0/1/500/501/1000 行请求次数 1/1/2/2/3） | `test_vs_sdm_04_pagination.py::test_page_end_follows_returned_rows` |
| 分页封装 · 无部分成功 | 超时、重复页、乱序页、页间撤权、502、版本漂移、快照漂移、行预算耗尽、执行器行上限均整查询失败 | `test_vs_sdm_04_pagination.py`（9 项失败路径）、`::test_failed_read_leaves_no_partial_result` |
| 单表执行 · Arrow 转换 | 严格类型核对（BIGINT/VARCHAR/BOOLEAN/DATE 异值即整查询失败）、空值保留、`page_format` DATE↔ISO 字符串往返、JSON 字符串载荷原样返回 | `test_vs_sdm_04_sql_engine.py::test_strict_type_checks_fail_the_query`、`::test_nulls_and_types_round_trip`、`::test_page_format_and_json_payload_through_the_executor` |
| 单表执行 · 结果核对 | 501 行三列明细多重集精确对照、A=500/B=1、独立 NULL 分组（401+100）、排除首屏计数/按名去重/份数求和、`max_rows` 不削减聚合输入 | `::test_detail_multiset_matches_reference_exactly`、`::test_null_group_is_independent`、`::test_first_page_count_is_not_the_answer`、`::test_row_cap_does_not_reduce_aggregate_input` |
| 隔离与释放 · 请求隔离 | 并发执行各得各会话、各持各凭据头；一请求撤权不影响并发请求；会话在成功/失败/取消/资源超限后全部关闭 | `test_vs_sdm_04_isolation.py::test_concurrent_requests_are_isolated`、`::test_each_request_gets_its_own_query_credential_header`、`::test_sessions_are_request_scoped_and_released` |
| 隔离与释放 · 诊断脱敏 | 失败消息含阶段名与列名，不含行值、凭据值、端点 | `::test_diagnostics_carry_no_secrets_or_rows` |
| 隔离与释放 · 关闭回归 | 关闭后 execute 报 `ExecutorUnavailable`、health 报 closed；新装配不受影响，原生默认路径（engine 契约）不变 | `::test_closed_assembly_blocks_only_its_own_executor` |
| 隔离与释放 · 末页后撤权 | 最后一页返回后、交付前探测失败：明细与聚合均不交付（`before-delivery` 阶段，4 次探测计数锁定） | `::test_revocation_after_last_page_blocks_delivery` |

## 任务 1.1　执行协议与零读拒绝

- `SdmQueryExecutor.execute` 保持原生签名与关键字参数（`namespace`、`data_source_id`、`params`、`max_rows`、`timeout_seconds`），返回原生 `QueryResult`（rows/columns/row_count/truncated/duration_ms/engine/sql/column_types），`engine="sdm"`、`sql` 为批准后的裸逻辑表名语句（`sdm_gz.` 前缀已改写）。调用方未新增任何身份参数。
- 零业务请求断言覆盖：identity-mismatch、column-not-authorized、relation-scope（跨库表）、unsupported-construct（CTE/子查询）、multi-statement、not-a-select、unparseable、external-function、plan-transform-broke、credential-cannot-enforce-scope、credential-scope-out-of-contract、no-authorized-columns、no-snapshot-basis、order-key-out-of-scope 与原生参数越界（timeout/max_rows 的类型与边界）。
- 两个主体同一段 SQL：窄授权被拒、宽授权成功，页读取工厂断言各请求只携带本主体凭据。
- 协议文档读取仅解析元数据凭据引用（resolutions == [METADATA_REF, METADATA_REF]，approve + health 各一次），全部业务请求的 Authorization 均为查询凭据，服务端未收到任何元数据凭据。
- `health_check` 永不抛出：正常返回 model/version；读取器异常返回 ok=false；关闭返回 closed；未配置返回 health-unconfigured。

## 任务 1.2　分页封装与无部分成功

- 页请求携带批准的 `sort=id:asc` 与 `batch=batch-2026-12-26`，页末判断按 `page-returned-rows`：首个短页终止（501 行恰 2 次请求，500 行 2 次——第二页空读终止，1000 行 3 次）。
- 行重数：重复值对（行 10/11 同名）跨页保留 2 行；按值去重集合为 500 而行数为 501。
- 整查询失败（无部分成功）：执行超时（慢页越过 deadline）、页重复（页 2 回放页 1 → duplicate-page）、页乱序（页 2 逆序 → duplicate-page）、页间撤权（revoked）、HTTP 502（stage=query）、版本漂移（v2 ≠ v3）、快照漂移（batch 回显不符）、累计行预算超限（budget-exhausted）、执行器全行集上限（resource-limit）。失败后同执行器在正常模式下仍可完整执行。
- 预算共享：同一请求的第二次执行累计行数（1001 > 600 → budget-exhausted）；墙钟预算耗尽在任何业务读取前拒绝（零业务请求）。

## 任务 2.1　Arrow 转换与隔离会话

- 类型转换严格：`copy_cnt="2"`（字符串）、`material_necessity=1`（int 冒充布尔）、`page_format="not-a-date"` 均整查询失败（query-types）；未声明类型（FLOAT）拒绝注册（undeclared-type）；行集缺声明列拒绝（rowset-drift）。空值全保留。
- `page_format` 契约怪癖按执行期核对闭合：声明 DATE、按 JSON 字符串产出 → 执行期解析为 date → 结果边界渲回 ISO 字符串；`column_types` 报告 date。
- 引擎映射：int64→bigint、string→varchar、bool→boolean、date32[day]→date。
- 参考值核对（501 行）：明细三列多重集与源数据逐行一致；聚合 A=500/B=1；NULL `warehouse_code` 独立成组（WH01=401、NULL=100）；`COUNT(*)=501` 与 `SUM(copy_cnt)=1002` 分立——未按份数求和、未按名称去重、B 组计数来自第二页（排除首屏计数）。
- `max_rows` 只截语句输出：聚合以 max_rows+1 读取判定 truncated，输入为完整 501 行（material_count=500/1 保持全量）。
- 空行集：0 行注册产出类型化空关系，明细返回 0 行、列结构保留；GROUP BY 空输入返回零组（SQL 标准语义，非零计数行）。

## 任务 2.2　隔离、释放与交付前阻断

- 每次执行独占一个 DataFusion 会话，成功、引擎内失败（除零）、取消（asyncio task cancel，阻塞引擎释放后确认 `_ctx=None`）、资源超限后全部关闭；读取失败发生在会话创建之前时会话数为 0。
- 并发隔离：健康请求与撤权请求并发（gather），前者完整 501 行、后者 revoked；两主体并发各持各的 Authorization 头。
- 诊断脱敏：duplicate-page、query-types、column-not-authorized 三类消息均不含凭据值、端点与行值（含「材料」前缀行值），仅阶段名与列名。
- 关闭回归：`close()` 后 execute 抛 `ExecutorUnavailable`、health 返回 closed；新装配照常执行且 `engine="sdm"` 契约不变——关闭只影响被关闭的装配实例，原生执行器默认路径未受扩展影响。
- 末页后撤权：探测在交付前（第 4 次，前 3 次为首次读取与两页间）才撤权，明细与聚合均在 `before-delivery` 阶段阻断，无行交付。

## 任务 2.3　真实接口对照（阻塞标记）

**阻塞**：本验收环境未接入真实 SDM 平台（与 [SDM-02 归档记录](../../archive/2026-12-26-vs-sdm-02-model-discovery/acceptance.md)一致），历史真实接口 502。按[自托管连接器架构](../../../docs/architecture/coa-sdm-self-hosted-connector.md#验收与回退)约定，502 不作为通用分派或 SDM-05 的开工前置；SDM-05 交付前使用有效服务端凭据复测真实 S00017H，补记模型及目录版本、计划、授权范围、结果计数和耗时，缺少同权限真实对照结果时保持待验收。

已按夹具完成的部分：

- 正确性与资源上限：501 行三列多重集、A=500/B=1、NULL 分组、截断标志、行预算（RequestBudget 默认 200_000 行 / 执行器默认 50_000 行全行集上限，均以夹具整查询失败验证）、墙钟 deadline（min(超时, 预算余量)）。
- 实测与夹具差异（真实接入后预期核对项）：真实分页接口的响应信封字段名与页末语义实现（夹具按发布契约锁定）；真实 `page_format` 值形态（夹具为 ISO 字符串）；真实 hub 键的单调性与类型（夹具 BIGINT id 严格递增）；真实服务的排序参数命名（夹具 `sort=id:asc`）。
- 回退说明复核：架构文档的回退顺序（逆序关闭联合查询与 SQL 路由 → 撤激活资格 → 停用执行/扫描/管理端点，保留已审核资产与权限依据）与本实现一致——执行器为独立注入实现，停用装配即回退到原生默认执行路径，无原生行为残留。
- 严格校验：`pnpm exec openspec validate vs-sdm-04-query-executor --strict` 通过（见下方检查记录）。

## 实施决策记录

1. **依赖引入**　`datafusion==56.0.0` 与 `pyarrow==23.0.1` 精确固定进根 `pyproject.toml` 的 dev group 并同步 `uv.lock`（CI 不装 extras 也要能跑 `tests/unit`），注释说明用途。sklearn 式的宽松范围会破坏 Arrow 转换语义的可复现性。
2. **SQL 方言**　sqlglot 30.26.0 无 datafusion 方言；调用方 SQL 以 trino 读取，批准后以 postgres 方言渲染（DataFusion SQL 是 PG 子集），转换后再以 postgres 重解析审计。
3. **表名改写**　DataFusion 拒绝带点号表名注册（"failed to resolve schema: sdm_gz"）；批准时把 catalog-qualified 表改写为裸逻辑表名，改写后重新审计表与列集合（plan-transform-broke 防线），不做别名映射之类的宽松处理。
4. **聚合内 star 豁免**　`COUNT(*)` 中的 `*` 只贡献计数、不泄露列值，豁免整表列授权检查；裸 `SELECT *` 仍要求授权恰好覆盖全部公开列（三集合相等才放行）。
5. **凭据范围方向**　按规格「不用更宽凭据取数后再过滤」，范围检查为 `credential_scope ⊆ authorized`（宽凭据即拒绝）；实现首版写成了反向（grant ⊆ scope），测试先行暴露后修正，`TrustedQueryContext` 文档同步改写。
6. **schema 来源**　执行器不持有 manifest；Arrow schema 由 `PlanPolicy.declared_columns()` 提供（协议方法），有行时取行集实际携带列与声明类型的交集，空行集时取凭据范围列保持列结构。
7. **零行注册**　`pa.table` 零行时 `to_batches()` 返回空列表，DataFusion 拒绝无 batch 注册；`LocalSqlEngine.register` 显式构造零行 batch。
8. **GROUP BY 空输入**　空行集聚合返回零组而非一条零计数行，验收按 SQL 标准语义记录，不做人工兜底行。
9. **截断语义**　引擎以 `max_rows + 1` 读取决定 `truncated`，上限只作用于语句输出，聚合输入始终全量——与原生 `QueryResult.truncated`（行数 > max_rows）语义一致。
10. **夹具服务器**　沿用 SDM-02 的容器模式（`_QueryHTTPServer` 承载状态与方法 + `QueryFixtureServer` 持 serve 线程并 `__getattr__` 转发），查询路径分支先于 routes 查找；故障模式按页生效（duplicate/reorder/type_anomaly/missing_columns/extra_columns/version_drift/snapshot_drift/http_502/slow），测试一律经 `server.httpd` 修改状态，避免容器实例上的影子属性。
11. **timeout 布尔陷阱**　`bool` 是 `int` 子类，`timeout_seconds=True` 会绕过首次实现的边界检查；与 `max_rows` 一致补上显式 `isinstance(..., bool)` 拒绝。
12. **既有测试污染修复**（非本变更引入，干净 HEAD 可复现）：`test_graph_source_entry_points` 在收集期先 import `sources_handler`，其模块级环境变量捕获为空，导致 `-k vs_sdm_01` 子集运行 8 例失败；在 `test_vs_sdm_01_registration_flow` 导入后对 `sources_handler` 原位 `importlib.reload`（捕获环境过期时），不触碰原生实现。

## 检查记录

- `uv run pytest tests/unit -q -k "vs_sdm" --ignore=tests/unit/test_published_docs.py --timeout=120`：176 passed, 8 skipped（含 SDM-01/02 回归与本变更 62 项）。
- `uv run ruff check`（3 个新模块 + harness + 4 个测试文件）：0 错误。
- `uv run mypy`：新模块类型检查通过；剩余 import-untyped（registry.py 的 coa_sources 引用、pyarrow 无 stubs）与 SDM-01/02 归档基线一致，deploy 目录不在 `make lint` 强制范围。
- `uv run pytest tests/unit/test_vs_sdm_01_registration_flow.py tests/unit/test_vs_sdm_01_connector_registry.py tests/unit/test_vs_sdm_01_management_endpoint.py -q`：57 passed（含决策 12 的修复验证）。
- 未运行：真实 SDM 平台对照（阻塞，见任务 2.3）、`make lint` 全仓目标（涉及大量无关项目）。

## 凭据泄露检查

对 `deploy/sdm-connector/` 三个新模块、共享 harness 与 4 个测试文件执行密钥模式扫描（AKIA/ASIA 访问键、AWS secret、私钥块、password 字面量）零匹配；唯一凭据样值 `query-credential-123456` 与 `meta-credential-abcdef` 为显式合成测试值，查询凭据只出现在回环服务的 Authorization 头断言中，未写入日志、清单或错误消息（诊断脱敏测试锁定）。

## 未验证范围

- 真实 SDM 平台同权限对照（任务 2.3 阻塞标记，复测入口见架构文档「验收与回退」）。
- `SELECT *` 全公开列执行路径：需要授权恰好等于凭据范围等于公开列的上下文，夹具下可构造但未单独成用例（star 检查逻辑由 `test_wider_credential_than_grant_refuses` 与审计代码路径覆盖其拒绝侧）。
- 连接 SDM-05 的入口装配（Tier2/MCP 侧注入 TrustedQueryContext 的装配代码）属下一切片，本变更只交付执行器与注入契约。
