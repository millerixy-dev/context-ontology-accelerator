# Proposal

## Why

Model 阶段已审核发布的多模型本体及 R2RML 需要成为真实 MCP 自然语言查询的依据。用户应以业务概念查询任一获准模型或沿批准关系关联模型，并能核验实际生成 SQL 与真实 SDM 结果。

## What Changes

- 可通过原生 describe_schema 独立发现活动本体，查询无需先发现，通过 query 显式选择 standard、tierOverride=2、nl_to_sql 执行自然语言查询。
- 从同一 Model 活动部署读取 TTL、R2RML 及批准绑定，构造授权范围内的类、属性、列与关系上下文，由正式 LLM 生成 SQL。
- 按最终计划复核实际参与模型，单表或同源双表单列等值 INNER/LEFT JOIN 经 SQLFirewall 和既有审批后向正式 SDM SQL API 一次提交。
- 明确真实身份、真实 LLM、真实 SDM 及独立基准的验收，覆盖明细、关联、空值、重复、计数、撤权与版本切换。功能验收与重复问法质量评估分别报告。

## Capabilities

### New Capabilities

- `sdm-mcp-natural-query` 消费 Model 发布制品的 MCP 多模型自然语言查询与真实验收。

### Modified Capabilities

无。复用已有 MCP、只读本体和联邦查询契约。

## Impact

涉及自托管 Serve 装配、本体与映射上下文及查询证据。复用 SQLGenerator、SQLFirewall、SdmQueryExecutor、正式 SDM SQL 客户端与原生响应，不新增公开 MCP 工具。

## Dependencies

- 实施 [VS-ONTOLOGY-015](../../../docs/vertical-slices/registry.md#vs-ontology-015)，见[独立规划](../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-015)。由 [sdm-ontology-delivery](../sdm-ontology-delivery/proposal.md) 总体覆盖，沿用[交接契约](../sdm-ontology-delivery/design.md)，无需等待伞 change 归档。
- 等待 [014](../vs-ontology-014-sdm-model-induction/proposal.md) 实施归档，消费其已部署多模型制品及单表能力，沿用 012 生命周期和 013 目录。
- 配套 [SDM-10](../../../docs/vertical-slices/registry.md#vs-sdm-10) 的[任务 3.1](../vs-sdm-10-federation-isolation/tasks.md)提供真实关系与独立基准条件，可复用同批次证据，无需等待整个 SDM-10 归档。015 独立验证正式 LLM 的实际计划和结果。
