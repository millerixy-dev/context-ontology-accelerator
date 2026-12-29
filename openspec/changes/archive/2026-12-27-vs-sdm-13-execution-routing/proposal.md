# Proposal

## Why

SQL Serve 已按部署加载一份配置。运维只需指定该实例使用哪个后端，逐条 SQL 比较两个引擎的能力会增加权限和故障处理分支。

## What Changes

- 增加一个可选 JSON 字段 `executionBackend`，省略时使用 `sdm`，显式设为 `datafusion` 才使用补充引擎。
- 在启动时绑定一个后端工厂。所有请求使用该实现，配置变更重启生效。执行失败直接返回，不自动切换。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-query-execution` 规定部署默认值、显式选择、配置错误及单后端隔离行为。

## Impact

仅修改自托管 SQL Serve 配置与装配，复用 11 的接口与 12 的下推实现。原生 MCP、Cedar、SQLFirewall 和 QueryExecutor 保持不变。升级前需为仍依赖分页计算的实例显式配置 datafusion。

## Dependencies

[SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 验收归档后实施。向 [SDM-09](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 交付默认 SDM 部署，[SDM-10](../../vs-sdm-10-federation-isolation/design.md) 在 09 后独立验证真实关联。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。
