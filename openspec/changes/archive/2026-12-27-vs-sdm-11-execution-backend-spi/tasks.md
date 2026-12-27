# Tasks

**实施依赖**　以归档的 04、04A、05、06 为基线。与 [SDM-07](../2026-12-27-vs-sdm-07-runtime-contract/design.md) 并行，为 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 提供可直接注入的后端协议。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。

## 1. 冻结计划与接口

- [x] 1.1 对照 query_executor.py 和 federation.py 固定单表与联邦基准。为两条策略补充不可变逻辑计划，测试类型化参数、别名、列映射、参与集合及旧计划兼容。
- [x] 1.2 定义 ExecutionBackend，注入记录型实现。断言构造和 prepare 阶段零读，目标扩大范围或改变谓词、参数与连接语义时不调用 execute。

## 2. 复用 DataFusion

- [x] 2.1 封装现有分页、Arrow 和会话逻辑，通过现有工厂注入 DataFusionEngine。重放 04、05、06 的空集、跨页、NULL、聚合、联邦、列序与截断用例。
- [x] 2.2 统一预算、探针和 finally 清理。注入异常、取消、关闭及交付前撤权，验证无部分交付、无下次请求复用和重复释放。

## 3. 兼容回归

- [x] 3.1 验证旧装配、显式后端缺失、关闭 SDM 三种配置。运行原生 QueryExecutor、MCP、其他源和默认启动回归。
- [x] 3.2 记录接口、基准差异、停用步骤与严格校验结果，向 12 移交测试后端和计划契约。

## Workflow follow-up

- 归档前记录命令、通过和未验证范围，复核 sdm-query-execution 的增量与其他切片无覆盖，更新总体索引。
