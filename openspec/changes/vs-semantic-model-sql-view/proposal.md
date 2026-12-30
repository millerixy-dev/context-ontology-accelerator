# Proposal

## Why

自托管 COA 0.4 已具备从 SDM 发现模型、归纳本体和执行查询的基础能力。真实模型的协议、授权和结果仍须贯通验证，才能向使用者提供可信的只读 SQL 逻辑视图。

## What Changes

- 对齐 Semantic Studio 第 51 号接口文档。按部署选择发现已发布指标引用，补充受信调用方使用的指标查询与 SQL 查看客户端。指标管理写操作与自动生成 Tier 1 指标不在范围内。

- 将一个已发布且固定输出的 SDM 模型映射为一张逻辑表。COA 只调用 SDM API。SDM 解释内部 PostgreSQL 方言 SQL，负责上游 DAG 和数据访问控制。
- 保留原生 CUSTOM_CONNECTOR、目录审核、归纳、部署、MCP 和 Tier 2 契约。通过自托管入口装配新增实现，关闭扩展后原生默认行为保持不变。
- 自托管 SQL Serve 仅经正式 SDM SQL API 执行完整计划，保留逐请求授权与原生接口。**BREAKING** 移除自托管 DataFusion 及取行回退，旧 datafusion 配置需迁移。
- [SDM-07](../archive/2026-12-27-vs-sdm-07-runtime-contract/design.md) 与 [SDM-11](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 并行，07 后实施 [SDM-08](../archive/2026-12-27-vs-sdm-08-authorization-scope/design.md)。三者汇合后进入 [SDM-12](../archive/2026-12-27-vs-sdm-12-sql-pushdown/design.md) 和 [SDM-13](../archive/2026-12-27-vs-sdm-13-execution-routing/design.md)，再由 [SDM-014](../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 移除双路径并验证迁移。[SDM-09](../archive/2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 验收真实单模型，[SDM-10](../vs-sdm-10-federation-isolation/design.md) 验收真实关联。
- 原生 AWS 方案仅用于解释接口来源和职责差异。取消其开发、部署、双环境对照测试及验收任务。

## Capabilities

### New Capabilities

- `semantic-model-sql-view` 描述自托管模型视图的跨阶段身份、发布资格、结果一致性与独立停用。

### Modified Capabilities

无。本变更维护总体边界。增量要求由 07 至 13 与 014 分别提交到已有的查询执行、MCP 和联邦能力，避免重复归档同一条需求。

## Impact

以 13 归档后的双路径实现为迁移基线。复用 [SDM 自托管包](../../../deploy/shared/sdm-connector)、已归档的 01 至 06（含 04A）和 MCP 通用分派。保留原始验收记录，未取得真实证据的项目随 09、10 继续跟踪。总变更不要求下游等待它归档，详见[设计](design.md)和[任务索引](tasks.md)。
