# Proposal

## Why

012 负责接通正式自托管控制台的静态单模型 Scan。用户还需一次接入 SDM 业务域，自动发现并筛选多个模型，形成可信目录。保留 change 历史名称，范围收敛到 Scan。

## What Changes

- 在 Database / CUSTOM_CONNECTOR 手填业务域，按正式 API 验证、分页枚举并复用原生包含与排除过滤。
- 逐模型审核身份、版本、列、粒度和键，独立审核关系，输出可复核的已批投影。重扫区分新增、撤销和失败。

## Capabilities

### New Capabilities

- `sdm-domain-catalog` 业务域发现、目录审核和有效投影。

### Modified Capabilities

无。既有静态登记继续兼容。

## Impact

沿用 012 的浏览器入口、管理兼容端点、隔离任务表、专用 Worker、ExtendDB 和 DataZone 兼容服务。仅扩展 Source 配置说明、受信注册与元数据适配、目录审核及读取。沿用原生 Source、键编辑和审核 API，无归纳、制品部署、MCP 或 JOIN 验收。

## Dependencies

- 实施 [VS-ONTOLOGY-013](../../../docs/vertical-slices/registry.md#vs-ontology-013)，见[独立规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-013)。由 [sdm-ontology-delivery](../sdm-ontology-delivery/proposal.md) 总体覆盖，沿用[交接契约](../sdm-ontology-delivery/design.md)，无需等待伞 change 归档。
- [012](../vs-ontology-012-console-ttl-release/proposal.md) 实施变更归档后开始，引用其真实静态扫描证据，独立验收无逐模型白名单的动态发现。[014](../vs-ontology-014-sdm-model-induction/proposal.md) 消费已批目录。无真实关系时交付独立模型，真实联邦由 [015](../vs-ontology-015-sdm-mcp-natural-query/proposal.md) 验收。
