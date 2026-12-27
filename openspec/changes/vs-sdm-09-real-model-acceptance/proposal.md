# Proposal

## Why

[05 任务 2.1](../archive/2026-12-27-vs-sdm-05-tier2-mcp/tasks.md#L15) 延期，已有测试验证了回环交互。仍需证明真实发布、行键与同一快照下的查询结果可核对。

## What Changes

- 用受控自托管入口串起真实登记、发现、评审、归纳、部署和两个 MCP 工具。
- 增加真实模型放行条件和可重复的对照记录。未验证、失败或证据过期时保持真实查询关闭。
- 在 13 的默认 SDM 部署验收真实下推明细和聚合。用独立完整 API 基准比对，单独记录补充计算资格与控制台样本。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-tier2-mcp` 增加真实模型从受控下推验收到按路径开放查询的可观察条件。

## Impact

复用既有扫描、审批、就绪、SQL Serve 及原生 MCP。只增验收编排、记录与部署侧放行检查，生产装配不得硬编码模型、用户或夹具。不修改原生工具签名、策略枚举和默认启动路径。

## Dependencies

[SDM-13](../archive/2026-12-27-vs-sdm-13-execution-routing/design.md) 验收归档后实施，复核 07、08、11、12 的交付。向 [SDM-10](../vs-sdm-10-federation-isolation/design.md) 提供真实单模型验收记录，联邦不阻塞单表。见[总体实施依赖](../vs-semantic-model-sql-view/design.md#implementation-plan)。
