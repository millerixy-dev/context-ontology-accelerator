# Proposal

## Why

路线 B 的 v10 已服务，Explorer 查询图存储仍返回 500。统一原生 Explorer 浏览与图详情的版本边界、关闭策略和验收证据。总体 change 只跟踪契约及交接，实施与测试归两个 VS。

## What Changes

Explorer 的列表、概览与详情 SHALL 只展示各请求获授权的活动本体，沿用原生图接口和授权动作。 首期仅覆盖活动归纳本体。多模型清单中的同文件引用合并读取。

## Capabilities

### New Capabilities

- `ttl-explorer-consistency` Explorer 活动版本一致性。

### Modified Capabilities

无。复用原生 Explorer 读取契约和既有 ACTIVE。

## Impact

沿用原生 Web、Smithy、Cedar、发布格式及 MCP。只读扩展由引擎装配，Fuseki 保持原状。

## Dependencies

[总体规划](../../../docs/vertical-slices/ttl-explorer.md)由 [ttl-explorer-delivery](../ttl-explorer-delivery/proposal.md) 总体覆盖。伞 change 不承担实施。

- [VS-ONTOLOGY-016](../../../docs/vertical-slices/registry.md#vs-ontology-016) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-016) · 实施 [vs-ontology-016-ttl-explorer-browse](../archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/proposal.md)
- [VS-ONTOLOGY-017](../../../docs/vertical-slices/registry.md#vs-ontology-017) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-017) · 实施 [vs-ontology-017-ttl-explorer-graph](../archive/2026-12-31-vs-ontology-017-ttl-explorer-graph/proposal.md)
