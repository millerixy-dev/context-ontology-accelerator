# Proposal

## Why

当前执行器批准计划后直接拉页并启动 DataFusion。新增计算方式会重复授权、预算和交付逻辑，既有 statement 也已按单一引擎渲染。

## What Changes

- 在自托管包内引入 ExecutionBackend 协议，把既有分页、Arrow 与请求级会话封装成 DataFusionEngine。
- 保存已审核的逻辑计划和输出约束，兼容既有策略与单后端装配。新增实现负责目标编译、执行和资源释放。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-query-execution` 增加后端替换时共享的准入、交付和生命周期约束。

## Impact

仅调整自托管执行器内部委派、计划适配、SQL Serve 工厂及测试。保留原生 QueryExecutor、QueryResult 和现有调用者。此步不启用远端 SQL 或双后端路由。移除扩展不改变原生启动、Cedar 动作或非目标源。

## Dependencies

以归档的 04、04A、05、06 为基线。与 [SDM-07](../2026-12-27-vs-sdm-07-runtime-contract/design.md) 并行，为 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 提供可直接注入的后端协议。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。
