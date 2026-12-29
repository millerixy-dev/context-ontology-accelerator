# Tasks

**实施依赖**　[SDM-014](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 已归档，单入口执行语义为基线。真实契约证据见 [SDM-09 上游反馈](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/upstream-feedback.md)2026-12-28 补充。解除 [SDM-09](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md) 任务 2.2 的闭环阻塞。

## 1. 提交体与寻址适配

- [x] 1.1 `SdmSqlClient.submit` 请求体改为 `{"sql": <获准语句>}` 单键，移除 `participants`/`maxRows` 字段；错误分类与凭据解析语义不变。
- [x] 1.2 `SdmSqlCompiler.render_submission` 增加逻辑表名→获准发布编码的幂等改写，改写后语句经既有 `_verify_target` 全量复核；编码与表名相同的模型零变化。

## 2. 结果信封与边界适配

- [x] 2.1 `_verified_envelope` 适配真实响应：`columns` 校验保留，新增 `row_count` 整数性与行数一致性核对，数组行按列序无损归一化为对象行（长度不符拒绝）。
- [x] 2.2 列类型改取审批冻结的发现清单：`ApprovedPlan` 增加 `approved_column_types`，单模型与联邦计划在审批时冻结类型；响应列名与清单键集不一致拒绝。
- [x] 2.3 按 DP-4 实现 fail-closed 边界规则：服务硬上限拒绝、超计划上限截断并标记 `truncated=true`、可判定完整交付、语句 LIMIT 恰等行数拒绝；移除 `hasMore` 与 `participants` 校验门。
- [x] 2.4 绑定证明降级：移除响应回显门后确认提交前实时协议核对覆盖漂移检测，缩水保证与残余窗口写入验收记录。

## 3. 夹具与测试

- [x] 3.1 014 契约回环服务与夹具改发真实形状信封（去敏构造），既有 07/09/11/12/13 套件回归不改动语义断言。
- [x] 3.2 新增 `test_vs_sdm_sql_api_adaptation.py`：提交体、寻址改写、数组行归一化、类型来源、DP-4 边界矩阵、联邦多参与者类型合并、缩水保证记录断言。

## 4. 部署配置与真实验收

- [x] 4.1 部署侧 `sqlQueryPath` 改为 `/v1/sql/query`，装配样例与说明同步，`_is_sql_path` 校验语义回归。
- [x] 4.2 本机凭据链有效时经适配路径对真实服务端到端执行获准计划（明细、计数、分组各一），按 SDM-09 验收口径分列模型定义保证与业务数据读取保证并留存去敏证据；上限拒绝与截断场景以夹具覆盖。凭据链当前无效，真实执行随凭据恢复并入 VS-SDM-09 真实验收，未验证范围登记于验收记录。
