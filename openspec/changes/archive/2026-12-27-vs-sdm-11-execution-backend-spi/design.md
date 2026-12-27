# Design

## Context

[现有执行器](../../../../deploy/sdm-connector/sdm_connector/query_executor.py#L679)在审批后固定进入 _read_pages 和 _run_session。[ApprovedPlan.statement](../../../../deploy/sdm-connector/sdm_connector/query_executor.py#L172) 已绑定参数并转换为引擎方言。现有 PlanPolicy 可以替换审批规则，却无法替换读取方式。

### 实施依赖

以归档的 04、04A、05、06 为基线。与 [SDM-07](../2026-12-27-vs-sdm-07-runtime-contract/design.md) 并行，为 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 提供可直接注入的后端协议。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。 [验收场景](specs/sdm-query-execution/spec.md)

## Goals / Non-Goals

在自托管包中一次性拆开计划审批、目标编译和执行。原生 [QueryExecutor](../../../../packages/context-manager/src/coa_serve/clients/base.py#L365)、MCP、Cedar 及默认启动不变。本切片只交付已有引擎的兼容装配与可替换性。

## Decisions

1. **EP11.1 保持接口，提取计划**　在 PlanPolicy 完成绑定和审批、方言渲染之前冻结 LogicalPlan，记录规范化表达式、类型化参数、关系与列映射、参与者、版本、策略摘要、快照、输出及上限。与现有 ApprovedPlan 并存，复用 read_specs。旧策略仅提供 statement 时只能走既有单后端，不从渲染文本逆推另一方言。
2. **EP11.2 新增内部协议**　在 [SQL Serve 工厂](../../../../deploy/sdm-connector/sdm_connector/sql_serve.py) 注入单个 ExecutionBackend 的构造函数。后端的 prepare 只做目标编译，execute 异步执行，aclose 释放资源。执行器复核目标 AST 的参数、谓词、聚合、关联、排序及访问集合，校验通过才传入只读执行上下文、剩余预算和探针。结果包含有序列、类型、行与结束证据。执行器统一判断截断、复核权限并构造 QueryResult。
3. **EP11.3 封装既有实现**　11 先用现有工厂构造 DataFusionEngine，复用 SdmQueryClient、分页检查、Arrow 和 [LocalSqlEngine](../../../../deploy/sdm-connector/sdm_connector/sql_engine.py#L64)。请求间不共享会话。后端只依赖内部协议，不反向引用执行器。13 调整启动工厂的默认实现，原生执行器无需改动。

### UML 类图 · 扩展点和依赖方向

```mermaid
classDiagram
    direction TB
    class ExecutionBackend {
        <<新增内部协议>>
        +prepare(plan)
        +execute(target, context)
        +aclose()
    }
    QueryExecutor <|.. SdmQueryExecutor : 保持签名
    SdmQueryExecutor --> PlanPolicy : 复用审批
    PlanPolicy ..> LogicalPlan : EP11.1 冻结
    SdmSqlStrategy ..> SdmQueryExecutor : EP11.2 注入已配置实现
    SdmQueryExecutor --> ExecutionBackend : 委派
    ExecutionBackend <|.. DataFusionEngine : EP11.3 封装
    DataFusionEngine --> SdmQueryClient : 复用读页
    DataFusionEngine *-- LocalSqlEngine : 请求级
```

### UML 序列图 · 执行和失败边界

```mermaid
sequenceDiagram
    participant Q as SdmQueryExecutor
    participant P as PlanPolicy
    participant B as DataFusionEngine
    participant D as SDM 发布行集 API
    Q->>P: 审批 SQL 与参数
    P-->>Q: 已批准逻辑计划及读取约束
    Q->>B: prepare 无业务读取
    B-->>Q: 引擎目标计划
    break 目标越权或首次探针失败
        Q->>B: aclose 并拒绝
    end
    Q->>B: execute 传入探针与共享预算
    loop 授权快照内逐页
        B->>D: 复核后读取
        D-->>B: 页面或错误
    end
    B->>B: 输入完整才注册和计算
    B-->>Q: 暂存结果或失败
    Q->>B: finally 释放资源
    Q->>Q: 交付前复核，失败则丢弃
```

## Risks / Trade-offs

引擎相关信息若渗入公共协议，会迫使原生调用方同步迁移。将新协议限定在自托管包，以记录型后端证明审批前零读取，异常、取消及关闭均清理。旧计划缺少逻辑表达式时不能直接提交 SDM。

## Migration Plan

先用 04、05、06 夹具固定单表和联邦行为，再切换内部委派。回退时撤销新增装配，保留已核准的单后端配置。显式选择的后端缺失须拒绝，完全关闭 SDM 后回归原生启动及其他源。
