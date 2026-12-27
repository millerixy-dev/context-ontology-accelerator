# Proposal

## Why

SQL Serve 当前用同一组审核列填充调用者和查询凭据的可见范围。这样无法独立验证两个主体使用同一服务身份是否安全。

## What Changes

- 分别解析主体授权、源端查询凭据范围与审核投影，核对行策略、列、排序键和模型归属。
- 在激活、读取前、页间和交付前核验必要证据与版本，撤销后阻止新读和在途交付。
- 核对 SQL 服务逐模型授权、过滤与脱敏的生效顺序，区分计算授权和明细取行授权。远端返回后仍须复核。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-tier2-mcp` 增加请求级逐模型、逐路径的独立授权证明和执行资格复核。

## Impact

仅在 SDM 的就绪管理、请求上下文和授权探针注入实现。沿用 OIDC、Cedar、原生 QueryExecutor 及错误信封。存量绑定缺少证据时须补证才能启用。不修改原生工具签名、策略枚举和默认启动路径。

## Dependencies

[SDM-07](../2026-12-27-vs-sdm-07-runtime-contract/design.md) 验收归档后实施。以运行契约中的模型、端点和凭据引用对齐授权，向 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 交付逐模型证明与复核探针。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。
