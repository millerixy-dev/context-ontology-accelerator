# Proposal

## Why

用户需要从原生 Start induction 操作完成 SDM 业务域内多模型的建模。013 提供已批目录，014 负责把目录转换为可上线的多模型制品，确保可查看 TTL 和 R2RML、审核候选并显式发布上线。

## What Changes

- 沿用 Start induction 弹窗，用户选 Table to Ontology 及扫描得到的 SDM Database Source，点击 Start induction。
- 将该 Source 的已审核多模型目录送入原生归纳器，生成可追溯的 ontology.ttl 和 mappings.r2rml。
- 展示归纳任务及候选产物，等待人工审核。接受提案产生已发布版本，用户显式部署后活动本体才切换。
- 扩展 012 的构建器与读端，支持多模型清单、同源替换、发现与任一获批模型单表读取。验收失败重试、拒绝、候选修改、版本切换与回滚，关联控制台任务、提案、版本和部署证据。

## Capabilities

### New Capabilities

- `sdm-console-induction` 从控制台选择 SDM 业务域 Source 到多模型产物审核上线的用户流程。

### Modified Capabilities

无。复用 012 生命周期。多模型格式及最低读端能力在本切片新增。

## Impact

涉及 OntologyPage、归纳目录适配、提案产物查看及发布装配。复用身份授权、策略枚举和原生 API，最小改动接入现有扩展点。

## Dependencies

- 实施 [VS-ONTOLOGY-014](../../../docs/vertical-slices/registry.md#vs-ontology-014)，见[独立规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-014)。由 [sdm-ontology-delivery](../sdm-ontology-delivery/proposal.md) 总体覆盖，沿用[交接契约](../sdm-ontology-delivery/design.md)，无需等待伞 change 归档。
- 已归档 [013](../archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/proposal.md)（验收记录：[acceptance.md](../archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/acceptance.md)），继承其已批目录投影与 [012](../archive/2026-12-30-vs-ontology-012-console-ttl-release/proposal.md) 的发布与回滚。后续 [015](../vs-ontology-015-sdm-mcp-natural-query/proposal.md) 负责正式 LLM 与关联执行，无需为 014 提前启用 JOIN。
