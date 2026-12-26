# Proposal

## Why

SDM 提供分页结果，COA 的调用方需要对整张逻辑表执行过滤、排序和聚合。

## What Changes

- 在 QueryExecutor 接口后增加 SDM 分页读取、类型转换及请求级 DataFusion 执行。
- 核对最终计划授权、完整性、资源预算和 QueryResult 语义。
- 用与 05 共用的两组材料问题验证明细重数与按类型计数，要求 SDM 返回前落实主体行列范围。

## Capabilities

### New Capabilities

- `sdm-query-execution` 在受权、稳定的数据集上执行单模型外层 SQL，明确报告读取及授权失败。

### Modified Capabilities

无。

## Impact

为独立执行器编写契约测试，使用受信测试绑定。生产 MCP 集成、联合查询分别在 05、06 验收。

实施前依赖 VS-SDM-02 完成归档。边界与装配见[自托管设计 · VS-SDM-04](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-04)。
