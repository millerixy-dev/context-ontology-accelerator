# 验收记录：同源多模型联邦（vs-sdm-06-model-federation）

- 日期：2026-12-27
- 分支：`feat/vs-sdm-06-model-federation`（主工作树，基线 9a07120 含 05 归档）
- 提交与 tag：组1（`vs-sdm-06-group1-2026-12-27`，任务 1.1–1.2）；组2 本提交（`vs-sdm-06-group2-2026-12-27`，任务 2.1–2.3）
- 证据边界：本机单测验收。合成 A（S00017H v3，事项需求）与 B（S00018M v1，物料批次）来自同一部署快照：A 两条事项（M-0001/M-0002），B 两条材料同属 M-0001，M-0002 无材料。任务 2.2 的真实 S00017H 外键证据按 [04A 验收记录](../2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)的未验证范围延期——S00017H 真实发现为零外键声明，"空声明不自动关联"已在合成与 MCP 层验证，真实批准关系产生前真实查询保持关闭。

## 单元回归

- 本切片两套件：**24 passed**。
  - `test_vs_sdm_06_federation.py` 14 例（任务 1.1–1.2）：联合计划读取前整体拒绝——跨库（`relation-scope`）、未知关系（`unapproved-relation`）、笛卡尔积与未限定 ON 列（`unsupported-join-structure`）、无批准关系证明的连接（空声明不自动关联，`unapproved-relation`）、单侧越权（伴生 `warehouse_code`，`column-not-authorized`）、裸星号（`star-not-authorized`）、伴生协议破损（`protocol-incomplete`）与伴生未激活（就绪阶段 502）全部零业务读取；批次不兼容在读取时全局取消（`snapshot-basis-changed` 502，主侧页已读取、零交付）。交付侧：INNER JOIN 两行且重数保留、LEFT JOIN 三行含空侧 NULL、分组计数 2 和 0；联邦开启时的单表语句与停用栈交付同一行集（开闭原则平价）。
  - `test_vs_sdm_06_failures.py` 10 例（任务 2.1–2.3）：第二侧 502（`SERVICE_UNAVAILABLE`）与中途撤权（403，页已读取零交付）都无会话开启；慢速伴生读取超截止全局取消（502）；容量超限共享预算——两表累计 4 行超 2 行上限即 `resource-limit` 取消；引擎失败时注册过的会话仍关闭（`finally` 清理）且零部分交付；逐表恰一次注册且按各模型发布序注册凭据范围列；MCP 层两个获准模型的联合交付（`nl_to_sql` 单载荷）、无批准关系拒绝映射 `NAMESPACE_UNAVAILABLE`（单次载荷、零读取）、第二侧 502 映射 `SERVICE_UNAVAILABLE`；停用联邦后多表拒绝且单表重放交付，策略枚举仍只有 `nl_to_sql`、`validate_sql_payload` 行为不变。
- 既有回归：04/05 七套件 **89 passed**，04A 与 01–03 十五套件 **188 passed**——EP4 执行循环、原生路由与工具 Schema 无联邦专用分支。
- 静态检查：`ruff check`、`ruff format`、pre-commit `mypy` 通过。

## 实际接口与装配

- 计划策略：[federation.py](../../../../deploy/shared/sdm-connector/sdm_connector/federation.py) 的 `FederatedPlanPolicy` 装饰 EP4 `SingleModelPolicy`——单表语句逐字节委派原策略；多表语句按一个计划核准：共享授权域与快照基准、逐参与者激活与协议核验（`verify_activation`）、连接结构与批准关系（`JoinValidator`，等值 INNER/LEFT，双向任一候选外键即可证明）、逐模型批准列，随后冻结与 EP4 相同的 `ApprovedPlan`。新拒绝原因码：`unapproved-relation`、`unsupported-join-structure`、`ambiguous-column`、`approval-unreadable`。
- 外键证据：审批时从记录的绑定候选读取（`_declared_foreign_keys`），按逻辑表名建键；发现指纹不含外键，协调器重导出指纹保证候选与激活一致。
- 执行器泛化：[query_executor.py](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py) 的 `ApprovedPlan` 增加 `participants`（`ModelReadSpec` 每参与者：发布版本、校验和、查询路径、核准全序、快照基准、引用列与声明列），`read_specs()` 兼容单模型计划；`_read_pages` 共享一个页读取器与预算逐侧读取，`_run_session` 每逻辑表注册一次、按声明列注册结构，探测阶段（读取前/页间/交付前）语义不变。
- 装配与配置：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 按 Serve 配置 `federationModels`（伴生模型 code 列表）装配 `FederatedAssembly`；缺省或留空即单模型 EP4。多模型请求分派核验全部 code，表允许清单合并参与模型，交付前复核全部模型。
- harness 契约：[vs_sdm_06_harness.py](../../../../tests/unit/vs_sdm_06_harness.py) 的 `StubRowReader` 模拟查询凭据的列投影与页回显（版本/批次/页码），故障注入（502、批次漂移、慢读、撤权钩子）确定性触发；`RecordingSessionFactory` 包裹真实 `LocalSqlEngine` 记录每次注册与关闭。

## 调用顺序（联邦交付链）

1. 分派核验全部参与模型的就绪记录（任一未激活在就绪阶段 502，零读取）。
2. 判权与载荷门后，联邦策略解析语句：单表委派 EP4；多表按共享域 → 逐参与者激活与协议 → 表与关系证据 → 逐模型列授权的顺序核准，任何拒绝零业务读取。
3. 执行器按各参与者核准全序分页读取（共享一个读取器与预算），每页核对版本、批次回显、页码、列结构与全序。
4. 每逻辑表注册一次（凭据范围列、发布序），DataFusion 引擎执行同一计划，共享墙钟与行上限。
5. 交付前复核全部模型就绪，探测通过后交付；任意一侧失效即全局取消并清理临时会话。

## 未验证范围与后续

- 任务 2.2 真实 S00017H 外键证据：真实发现当前为零外键声明。待真实扫描/人工审核产生批准关系（或在真实环境登记含外键的模型对）后，按 05 记录的真实复测口径补充联合查询真实证据；未获真实证据前真实查询保持关闭。跟踪位置：本记录与 [04A 验收记录](../2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)的未验证范围。
- 多于两个参与者、RIGHT/FULL 连接、子查询与 CTE：按设计为首版边界之外，实现以 `unsupported-join-structure`/`unsupported-construct` 拒绝，未做正向验收。
