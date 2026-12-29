## Why

路线 B 已能从 TTL 执行 MCP 发现和 Tier 2 查询。原生控制台的部署按钮仍启动依赖 Neptune/Fuseki 的图部署，关闭 Fuseki 后无法用控制台完成归纳、审核、发布或回滚本体。本切片限定单模型，提供后续复用的发布生命周期。

## What Changes

- 沿用原生 Scan、归纳、提案、版本与部署 API。
- 新增 TTL 制品部署路径，共用审批、锁、部署 ID、状态和审计。
- 从版本制品及已审核的 SDM 绑定生成清单，原子激活，供 MCP 与 Tier 2 共用。
- 在 Mac 关闭 Fuseki 验证控制台发布、查询和回滚。

## Capabilities

### New Capabilities

- `console-ttl-release` 控制台驱动的路线 B 本体发布。

### Modified Capabilities

- `readonly-ontology` 按请求读取 ACTIVE，变更后中止旧请求，保持独立授权。

## Impact

涉及版本部署、API 装配、TTL 清单、MCP、SQL Serve 及控制台回归。原生图部署保留。

## Dependencies

- 实施 [VS-ONTOLOGY-012](../../../docs/vertical-slices/registry.md#vs-ontology-012)，见[独立规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-012)。由 [sdm-ontology-delivery](../sdm-ontology-delivery/proposal.md) 总体覆盖，沿用[交接契约](../sdm-ontology-delivery/design.md)，无需等待伞 change 归档。
- 前置 [010](../../../docs/vertical-slices/registry.md#vs-ontology-010) 与 [011](../../../docs/vertical-slices/registry.md#vs-ontology-011) 已归档。后续 [013](../vs-ontology-013-multi-model-ttl-release/proposal.md) 扩展 Scan，[014](../vs-ontology-014-sdm-model-induction/proposal.md) 复用生命周期发布多模型。
