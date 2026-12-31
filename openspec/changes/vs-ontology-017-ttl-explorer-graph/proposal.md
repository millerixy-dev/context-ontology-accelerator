# Proposal

## Why

路线 B 的 v10 已服务，Explorer 查询图存储仍返回 500。沿用列表的活动快照和本体身份，支持图节点展开、类详情、对象属性和数据属性查看，完成原生浏览器回归。

## What Changes

系统 SHALL 在 Explorer 图与详情内保持相同的实体 IRI、关系方向和授权边界，保留原生只读行为。 首期仅覆盖活动归纳本体。多模型清单中的同文件引用合并读取。

## Capabilities

### New Capabilities

- `ttl-explorer-graph` Explorer 图视图与实体详情。

### Modified Capabilities

无。复用原生 Explorer 读取契约和既有 ACTIVE。

## Impact

沿用原生 Web、Smithy、Cedar、发布格式及 MCP。只读扩展由引擎装配，Fuseki 保持原状。

## Dependencies

[总体规划](../../../docs/vertical-slices/ttl-explorer.md)由 [ttl-explorer-delivery](../ttl-explorer-delivery/proposal.md) 总体覆盖。本项实施 017，须先归档 016 实施 change。

- [VS-ONTOLOGY-016](../../../docs/vertical-slices/registry.md#vs-ontology-016) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-016) · 实施 [vs-ontology-016-ttl-explorer-browse](../archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/proposal.md)
- [VS-ONTOLOGY-017](../../../docs/vertical-slices/registry.md#vs-ontology-017) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-017) · 实施 [vs-ontology-017-ttl-explorer-graph](../vs-ontology-017-ttl-explorer-graph/proposal.md)
