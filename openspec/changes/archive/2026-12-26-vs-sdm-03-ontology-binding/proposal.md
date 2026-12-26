# Proposal

## Why

S00017H 展开材料数组，同一 Hub 标识可能指向多行。未验证的标识会让本体主体发生合并。

## What Changes

- 记录行键证据和有向外键，使用现有目录键编辑与审批操作。
- 将获准目录关联至本体修订、R2RML 和候选部署，验证材料身份及回退。
- 在已批准的活动部署上验证现有本体发现能读回材料类和属性，区分可发现与可查询。

## Capabilities

### New Capabilities

- `sdm-ontology-binding` 从获准 SDM 目录创建可追溯、可验证的本体和映射。

### Modified Capabilities

无。

## Impact

复用数据目录、归纳和发布接口。新增 SDM 证据及候选校验，不修改其他来源的评审规则。

实施前依赖 VS-SDM-02 完成归档。边界与装配见[自托管设计 · VS-SDM-03](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-03)。
