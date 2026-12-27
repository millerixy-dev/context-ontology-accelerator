# Proposal

## Why

扫描已经区分控制台资源 ID 和发布编码。Serve 仍用编码复查协议，查询客户端在启动时固定使用 Bearer，无法证明真实执行与审核快照一致。

## What Changes

- 按审核快照逐模型解析 viewId、code、逻辑表及业务路径，主模型和联邦参与模型共用同一解析器。
- 依服务端受信配置选择查询凭据，核对运行信封、复合全序、分页结束条件和快照。拒绝协议漂移与认证降级。
- 区分保存模型执行、控制台 SQL 试算、发布行集和获准的 SQL 服务。增加按发布版本冻结的方言、参数、快照、截断和结果契约。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `sdm-query-execution` 增加以审核快照约束实时协议、认证、SQL 服务能力声明及逐页读取的行为。

## Impact

改动限于 SDM 客户端、凭据提供器、执行计划校验、装配及契约测试。保留显式 Bearer 配置，以配置选择 X-API-Key。07 用去敏回放与回环验证，09 承担在线成功判定。不修改原生工具签名、策略枚举和默认启动路径。

## Dependencies

以已归档 04A、05、06 为基线，与 [SDM-11](../2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 并行。向 [SDM-08](../2026-12-27-vs-sdm-08-authorization-scope/design.md) 交付服务与凭据引用，向 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 提供 SQL 能力和结果契约。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。
