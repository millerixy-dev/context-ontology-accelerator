# Proposal

## Why

早期联邦装配对全部配置模型执行就绪检查，未参与查询的模型故障会影响单表。现有隔离回归须覆盖单入口部署。06 已完成合成验证，仍缺真实批准关系的查询证据。

## What Changes

- 按最终计划隔离参与模型，逐表验证授权、版本和共同快照，在首次业务读取前整体核准。
- 用真实批准关系核对 INNER JOIN、LEFT JOIN、分组计数和失败清理，停用联邦后保留单表能力。
- 获准同源 JOIN 仅通过一条 SDM SQL 执行，失败不拆分、不补算。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-model-federation` 增加未参与模型故障隔离，以及同源 JOIN 独立于单表的启停条件。

## Impact

调整 SDM 内部策略、请求依赖解析及就绪复核。沿用 PlanPolicy、ModelReadSpec、SQLFirewall 和 014 的单入口装配。限同域同源且有已审核等值关系的查询。不修改原生工具签名、策略枚举和默认启动路径。

## Dependencies

[SDM-09](../archive/2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 通过真实验收并归档后进行最终联邦验收。沿用 [SDM-014](../vs-sdm-014-sdm-only-execution/design.md) 的唯一 SQL 入口，承接 [06 真实关联延期项](../archive/2026-12-27-vs-sdm-06-model-federation/acceptance.md#L34)。联邦独立启停。见[总体实施依赖](../vs-semantic-model-sql-view/design.md#implementation-plan)。
