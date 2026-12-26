# Proposal

## Why

COA 需要稳定获得 SDM 的公开模型结构，即使上游引擎各异或运行时查询暂时不可用。

## What Changes

- 在隔离的自托管 worker 中为 MetadataConnector 增加按绑定分派的实现。
- 将 SDM 版本、字段和关系转换为原生发现对象，接入目录和重扫流程。
- 让本体审核和执行器共用可追溯的模型、列及粒度声明，保留未核实项供后续检查。

## Capabilities

### New Capabilities

- `sdm-model-discovery` 按发布版本发现 SDM 逻辑表，区分零关系、缺失信息和查询故障。

### Modified Capabilities

无。

## Impact

复用扫描任务、原生资产写入和自托管 DataZone。首期 metadataEnrichmentEnabled=false，业务行读取另行验收。

实施前依赖 VS-SDM-01 完成归档。边界与装配见[自托管设计 · VS-SDM-02](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-02)。
