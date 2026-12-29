# Proposal

## Why

[05 任务 2.1](../../archive/2026-12-27-vs-sdm-05-tier2-mcp/tasks.md#L15) 延期，已有测试验证了回环交互。仍需证明真实发布、行键与同一快照下的查询结果可核对。

## What Changes

- 用受控自托管入口串起真实登记、发现、评审、归纳、部署和两个 MCP 工具。
- 以 S00017G 为当前真实验收候选，S00017H 函数故障及其专属验收独立延期。
- 增加真实模型放行条件和可重复的对照记录。未验证、失败或证据过期时保持真实查询关闭。
- 在 014 的单入口部署验收真实下推明细和聚合。用独立完整 API 基准比对，控制台样本单独记录。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-tier2-mcp` 增加真实模型从受控下推验收到按路径开放查询的可观察条件。

## Impact

复用既有扫描、审批、就绪、SQL Serve 及原生 MCP。只增验收编排、记录与部署侧放行检查，生产装配不得硬编码模型、用户或夹具。不修改原生工具签名、策略枚举和默认启动路径。

## Dependencies

既有 13 基线验证保留。最终验收依赖 [SDM-014](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 归档。向 [SDM-10](../../vs-sdm-10-federation-isolation/design.md) 提供真实单模型验收记录，联邦不阻塞单表。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。
