## Why

010 证明停图后的工具与执行链路可用，生成 SQL 使用固定验收工厂。需要验证真实模型能否从本体语义生成正确 SQL，并量化上下文作用。

实施 [VS-ONTOLOGY-011 规划](../../../docs/vertical-slices/rdflib-ttl-readonly.md#vs-ontology-011)，反向见[台账](../../../docs/vertical-slices/registry.md#vs-ontology-011)。

## What Changes

- 接入真实模型，保留 SQLGenerator、SQL 防火墙及 SDM 正式执行链路。
- 提供本机会话桥接实验方式，将生成器实际提示词交给当前 Codex 模型，再返回 SQL。模型 API 为可选接入方式。
- 用问句变体及上下文消融对照，区分真实、合成及手动调度证据。
- 保留失败和未验证范围，记录模型来源、运行条件和实际 SQL。

## Capabilities

### New Capabilities

- `sql-model-evaluation` 模型输出与实际执行的关联证据及受控上下文对照。

### Modified Capabilities

无。沿用 readonly-ontology 读取和判权契约。

## Impact

deploy/sdm-connector、scripts、相关测试和验收文档。模型桥接局限于回环验收，生产瀚高和 ARM 无容器部署另验。
