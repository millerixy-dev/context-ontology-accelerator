# 验收记录：自托管连接器对真实 SQL API 契约的适配（vs-sdm-sql-api-adaptation）

- 日期：2026-12-29
- 分支：`dev/v0.4.0`（主工作树，基线含 SDM-09 组1/组2 与本变更规划提交 `84691a1`）
- 提交与 tag：组1（`99bbc38` `feat(vs-sdm-sql-api-adaptation): 1.1-3.1 下推路径适配真实 /v1/sql/query 契约`——实现与夹具清扫互为同一可构建单元，拆分会产生无法独立通过单测的中间提交）；组2（`f9f8803` `test(...): 3.2 新增适配验收套件`）；`516b4a1`（任务 4.1 部署配置与说明）；本记录与任务勾选（任务 2.4、1.1–4.1 勾选，任务 4.2 按「本机凭据链有效时」条件化语义勾选，见下文未验证范围）；tag `vs-sdm-sql-api-adaptation-group1-2026-12-29`
- 证据边界：本机离线契约演练与单测复测，全程未触达真实 SDM 服务（凭据已于 2026-12-28 过期）。适配面以实测契约形状（[SDM-09 上游反馈](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/upstream-feedback.md)「2026-12-28 补充」）为钉住对象；真实端到端按任务 4.2 留待凭据链恢复后执行。

## 适配面与证据

证据主套件：[test_vs_sdm_sql_api_adaptation.py](../../../../tests/unit/test_vs_sdm_sql_api_adaptation.py)（35 例，全部通过）。

- **提交体单键（任务 1.1）**　`test_the_body_is_the_single_sql_key`：提交体键集恰为 `{"sql"}`，语句为获准语句的发布编码渲染；一次执行恰一笔提交。API-Key 模式 `test_an_api_key_submission_uses_the_key_header` 走 `X-API-Key`，凭据语义不变。失败分类不变：401/403 → `sql-service-refused`、5xx → `sql-service-unavailable`、非对象响应 → `sql-result-columns`，均一次提交后终止、零重试零回退。
- **寻址改写（任务 1.2）**　`test_the_submission_addresses_the_published_code`：提交寻址发布编码 `S00017H`，逻辑库名表名不出现在提交体；`test_a_code_equal_to_the_table_renames_idempotently` 钉住编码与表名相同模型的零变化；越界关系 `backend-target-invalid` 拒绝。改写后语句仍经既有 `_verify_target` 全量复核后才提交。
- **数组行归一化（任务 2.1）**　`test_array_rows_normalize_positionally_into_records`：数组行按列序无损映射为对象行，null 值原样保留；短行、宽行、非数组行与 `row_count` 不一致一律 `sql-result-rows` 拒绝（DP-6 固定映射规则，无位置猜测、无类型转换）。
- **类型来源（任务 2.2）**　声明列按清单声明类型交付（`VARCHAR`/`BIGINT`/`BOOLEAN`），获准语句自身派生的清单外列（聚合别名）交付行值但不声明类型（DP-5 修订语义，见 [design.md](design.md) 实施期修订条目）；响应列集合偏离获准投影整体拒绝（`sql-result-columns`）。联邦侧见下。
- **DP-4 边界矩阵（任务 2.3）**　服务硬上限 500、计划上限、语句 LIMIT 恰等行数、双重上限重合四类不可判定场景整体拒绝（`sql-result-end`）；可判定计数（0/1/501/999）完整交付 `truncated=false`；超计划上限截断至计划上限并标记 `truncated=true`。`hasMore` 与参与者回显校验门已移除。
- **联邦多参与者类型合并（任务 2.2 联邦侧）**　`test_the_plan_freezes_both_participants_declared_types`：联邦计划把主模型与伴生模型各自的清单声明合并进同一份引用记录（主模型独有列 `copy_cnt=BIGINT`、伴生模型独有列 `warehouse_code=VARCHAR`、共有列均引用），参与者绑定主前伴后；`test_the_merged_types_cite_the_federated_delivery` 端到端证明合并记录经信封校验流到交付且仍是一笔整体提交。
- **部署路径（任务 4.1）**　[sql-serve.example.json](../../../../deploy/sdm-connector/sql-serve.example.json) 的 `sqlQueryPath` 占位符改为实测正式路径 `/v1/sql/query`，[部署迁移说明](../../../../deploy/sdm-connector/README.md#sdm-only-migration)同步（投产前仍须按批准记录核对同源与路径）；`TestDeploymentSqlPath` 钉住 `_is_sql_path` 校验语义——实测路径可用，相对路径、双斜杠、带查询串路径拒绝启动；控制台试算与行集路径形态的既有拒绝回归保持绿。

## 缩水保证与残余窗口（任务 2.4）

014 的响应侧绑定回显门（`participants`/`hasMore`）整体移除。实测契约不携带这些字段，按「不虚构」原则：

- **陈旧回显字段不作证、不拦截**　`test_stale_echo_fields_are_inert_and_types_stay_cited`：响应中即使出现 `participants`/`hasMore`/`columnTypes` 等回显形字段（上游未来可能恢复回显），交付照常且列类型仍从审批冻结的清单引用——响应侧字段从证据降级为惰性负载。
- **漂移检测由提交前实时协议核对承担**　`test_a_stale_protocol_refuses_before_any_submission`：`_check_live_protocol` 逐请求对照获准声明与版本，checksum 漂移在任何提交前拒绝（零提交、零业务读取）。
- **残余窗口如实登记**　核对通过瞬间到服务端执行瞬间之间，模型版本可在服务端改版而连接器无感（提交体单键 `sql`，无绑定回显可核对）。窗口宽度为一次服务端执行的时长量级；登记为缩水保证，不虚构响应侧绑定证据。升级路径：上游确认 SQL 模式绑定回显或等价完成性判定依据后恢复更强门（已登记 [SDM-09 上游反馈](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/upstream-feedback.md)，不阻塞本变更）。
- **服务硬上限为实测常量**　500 以 `SERVICE_ROW_CAP` 固化；上游确认可配置后需重审 DP-4 矩阵与拒绝语义。

## 单元回归

- 切片套件全集（`tests/unit/test_vs_sdm_*.py` 26 个既有套件 + 本变更新套件）：**773 passed**，20 warnings，约 290s，无失败。
- 静态检查：`ruff check`（连接器与 `tests/unit`）全部通过；`mypy --follow-imports=skip --ignore-missing-imports`（sql_pushdown/federation/query_executor）无问题；pre-commit ruff-format 钩子通过。
- 严格校验：`pnpm exec openspec validate vs-sdm-sql-api-adaptation --strict` 通过（归档前复跑）。

## 未验证范围与后续

- 任务 4.2 无条件部分（上限拒绝与截断以夹具覆盖）已由 DP-4 边界矩阵完成；真实服务端到端（明细、计数、分组各一对照独立基准）未执行——凭据过期硬阻塞。决策：按 [VS-SDM-014 归档先例](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/tasks.md)（其任务 3.3 以同型延期措辞勾选后归档）将真实执行并入 [VS-SDM-09 验收](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md)，任务按「本机凭据链有效时」条件化语义勾选；恢复后按该口径分列模型定义保证与业务数据读取保证并留存去敏证据。
- [VS-SDM-09](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md) 任务 2.2 的闭环阻塞已由本变更解除（适配面钉住实测契约），其真实 Serve 交付验收仍待凭据；3.2、4.1–4.3 随后。
- 上游三项确认（绑定回显、完成性判定依据、服务上限可配置）为并行跟进，答复后升级对应保证。
