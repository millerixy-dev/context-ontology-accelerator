# Proposal

## Why

控制台已能按模型编码执行聚合与 JOIN。对同类查询逐页传输全部输入会浪费带宽，还可能超出自托管内存预算。正式 SQL 服务的授权与发布契约须单独确认。

## What Changes

- 新增 SdmPushdownEngine 和 SdmSqlClient。通过获准的 SDM SQL API 执行整条只读计划，覆盖单表与获准同源 JOIN。
- 将完整分页要求限定在取行路径。下推要求完整授权输入语义、结果类型和可验证的截断标记。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-query-execution` 修订完整且有界的行集，增加直接提交模型 SQL 的成功与失败行为。

## Impact

只增加自托管后端、方言转换和受信装配。复用审批、授权探针与原生结果。禁止直连上游、改写模型内部 SQL 或自动采用控制台权限。此步只在受控装配注入，普通流量另行验收。移除扩展不改变原生启动、Cedar 动作或非目标源。

## Dependencies

[SDM-07](../archive/2026-12-27-vs-sdm-07-runtime-contract/design.md)、[SDM-08](../archive/2026-12-27-vs-sdm-08-authorization-scope/design.md)、[SDM-11](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 验收归档后实施。交给 [SDM-13](../vs-sdm-13-execution-routing/design.md) 接入部署配置。见[总体实施依赖](../vs-semantic-model-sql-view/design.md#implementation-plan)。
