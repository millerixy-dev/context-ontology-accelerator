# Proposal

## Why

一个 SDM 逻辑库可能有多个模型。跨模型回答需要可验证的关联、相容的数据快照和各模型权限。

## What Changes

- 扩展已有执行器的计划与表绑定，支持同一受信 Source 内获准的多模型 JOIN。
- 对关联基数、数据版本、撤权和部分读取失败执行整条查询的核验。

## Capabilities

### New Capabilities

- `sdm-model-federation` 在共享访问范围内对多个 SDM 逻辑视图执行有批准关系的联合查询。

### Modified Capabilities

无。

## Impact

仅涉及同源多模型计划与查询验收。跨 Namespace、跨 Source、无声明关联和分布式写入均在范围外。

实施前依赖 VS-SDM-05 完成归档。边界与装配见[自托管设计 · VS-SDM-06](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-06)。
