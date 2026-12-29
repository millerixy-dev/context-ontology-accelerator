# Proposal

## Why

自托管 COA 已有 SDM SQL 下推能力。并行维护取行计算路径会要求额外的明细权限、分页保证和进程内存，也会让同一计划在不同引擎产生不同结果。将模型语义和查询计算统一交给 SDM。

## What Changes

- **BREAKING** 移除自托管 Serve 的 DataFusion 执行路径。旧配置 `executionBackend: datafusion` 必须报错并指向迁移说明。省略该字段或显式 `sdm` 均只使用正式 SQL API。
- 保留原生 QueryExecutor、内部 ExecutionBackend、部署注入与独立的逐模型授权。去除隐式回退、全量取行、Arrow 会话和专用依赖。保留元数据发现、受控独立基准和行键核验。
- 将当前双路径测试改为单次下推、零模型明细分页、零自托管会话与失败关闭。真实查询放行由 09 和 10 独立验收。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-query-execution` 统一 SQL 执行、完整性、准入与升级配置。
- `sdm-tier2-mcp` 将页间资格检查迁移到 SQL 提交、在途及交付阶段，保留撤权和失败语义。
- `sdm-model-federation` 整体提交和取消同源联合计划。

## Impact

影响自托管连接器、部署配置、依赖锁与测试。原生启动、Smithy、Cedar、工具 Schema 和非目标数据源保持原约定。SDM 平台内部引擎及其依赖由 SDM 管理。见[设计与迁移](design.md)。

## Dependencies

[VS-SDM-014 台账](../../../../docs/vertical-slices/registry.md#vs-sdm-014)登记本实施 change。[总体规划](../../vs-semantic-model-sql-view/design.md#vs-sdm-014)负责总体覆盖。04、04A、05、06 是历史取行、契约和联邦行为的回归基线。07、08、11、12、13 的已归档契约、授权、接口、下推和装配为实施前置。本 change 是 [09 单模型](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/proposal.md)与 [10 联邦](../../vs-sdm-10-federation-isolation/proposal.md)最终验收的前置，独立开发可以并行。
