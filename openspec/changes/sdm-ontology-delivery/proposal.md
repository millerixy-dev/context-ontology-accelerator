# Proposal

## Why

原先 013 同时覆盖扫描、归纳和真实联邦执行，导致缺少真实关联数据时连独立模型建模也无法交付。需要统一跨阶段身份和失效规则，并明确每项证据由谁提供。

## What Changes

- 作为[总体规划](../../../docs/vertical-slices/model-ttl-console-release.md#sdm-ontology-delivery)的伞 change，维护方向、契约、范围调整及验收索引。无独立 VS、代码实现、部署或单独的运行验收。
- 将正式自托管入口、任务隔离与持久化目录的首次浏览器验收归入 012。013 复用该装配，独立证明无需逐模型白名单的动态发现。
- 下列关系均为总体覆盖。各实施 change 自行承担开发、测试、提交与归档，伞 change 保持活动不阻塞子项。

| 台账 | 规划 | 实施 change | 唯一主责 |
|---|---|---|---|
| [VS-ONTOLOGY-012](../../../docs/vertical-slices/registry.md#vs-ontology-012) | [规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-012) | [vs-ontology-012-console-ttl-release](../archive/2026-12-30-vs-ontology-012-console-ttl-release/proposal.md) | 正式控制台静态单模型 Scan 与同源 TTL 生命周期 |
| [VS-ONTOLOGY-013](../../../docs/vertical-slices/registry.md#vs-ontology-013) | [规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-013) | [vs-ontology-013-multi-model-ttl-release](../archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/proposal.md) | 同一路径的动态业务域发现与多模型已批目录 |
| [VS-ONTOLOGY-014](../../../docs/vertical-slices/registry.md#vs-ontology-014) | [规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-014) | [vs-ontology-014-sdm-model-induction](../vs-ontology-014-sdm-model-induction/proposal.md) | Model 多模型制品与上线 |
| [VS-ONTOLOGY-015](../../../docs/vertical-slices/registry.md#vs-ontology-015) | [规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-015) | [vs-ontology-015-sdm-mcp-natural-query](../vs-ontology-015-sdm-mcp-natural-query/proposal.md) | Serve 自然语言与真实关联 |

## Capabilities

### New Capabilities

- `sdm-ontology-handoff` 限定目录、部署和查询间必须一致的身份、资格及失效行为。可观察结果由上述切片分别证明。

### Modified Capabilities

无。具体能力变更随各实施 change 同步主规格。

## Impact

本 change 只维护总体约束和证据引用。沿用原生 Source、提案、ACTIVE、MCP 与 Cedar，无新增服务或公共接口。SDM 执行基础沿用 [SQL 总体规划](../vs-semantic-model-sql-view/proposal.md)。
