# Proposal

## Why

路线 B 的 v10 已服务，Explorer 查询图存储仍返回 500。让管理员通过原生 Classes 列表、搜索、筛选与概览浏览已部署的归纳本体，提供图视图共用的只读快照。

## What Changes

系统 SHALL 在显式启用后从同一请求的已校验 TTL 生成搜索页、去重总数和对应本体概览，保持原生响应形状。 首期仅覆盖活动归纳本体。多模型清单中的同文件引用合并读取。

## Capabilities

### New Capabilities

- `ttl-explorer-browse` Explorer 活动本体列表与搜索。

### Modified Capabilities

无。复用原生 Explorer 读取契约和既有 ACTIVE。

## Impact

沿用原生 Web、Smithy、Cedar、发布格式及 MCP。只读扩展由引擎装配，Fuseki 保持原状。

## Dependencies

[总体规划](../../../docs/vertical-slices/ttl-explorer.md)由 [ttl-explorer-delivery](../ttl-explorer-delivery/proposal.md) 总体覆盖。本项实施 016，基于已归档 012，017 为后续。

- [VS-ONTOLOGY-016](../../../docs/vertical-slices/registry.md#vs-ontology-016) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-016) · 实施 [vs-ontology-016-ttl-explorer-browse](../vs-ontology-016-ttl-explorer-browse/proposal.md)
- [VS-ONTOLOGY-017](../../../docs/vertical-slices/registry.md#vs-ontology-017) · [规划](../../../docs/vertical-slices/ttl-explorer.md#vs-ontology-017) · 实施 [vs-ontology-017-ttl-explorer-graph](../vs-ontology-017-ttl-explorer-graph/proposal.md)
