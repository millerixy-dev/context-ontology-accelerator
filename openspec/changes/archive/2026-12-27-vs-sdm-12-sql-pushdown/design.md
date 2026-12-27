# Design

## Context

控制台 POST /v1/console/views/execute-sql 已实测模型编码聚合和同域两模型 JOIN。响应出现 physical passthrough。发布协议声明的模型行集端点与此接口用途不同。SQL 服务地址、认证、版本绑定和行列策略以 07、08 的验证为准。

### 实施依赖

[SDM-07](../archive/2026-12-27-vs-sdm-07-runtime-contract/design.md)、[SDM-08](../archive/2026-12-27-vs-sdm-08-authorization-scope/design.md)、[SDM-11](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 验收归档后实施。交给 [SDM-13](../vs-sdm-13-execution-routing/design.md) 接入部署配置。见[总体实施依赖](../vs-semantic-model-sql-view/design.md#implementation-plan)。 [验收场景](specs/sdm-query-execution/spec.md)

## Goals / Non-Goals

让 SDM 完成模型展开、计算与数据治理。支持获准的单条只读 SELECT，包括过滤、分组、排序、嵌套聚合与同源等值 INNER/LEFT JOIN。只提交外层 SQL，不接触 DAG、内部 SQL 或物理表，不引入新的 MCP 工具。

## Decisions

1. **EP12.1 增加协议实现**　在 build_sql_serve_runtime 的受控配置中注入 SdmPushdownEngine。复用 11 的构造注入、授权探针、截止时间和结果封装。SdmSqlClient 独立适配正式服务的请求与响应，地址和凭据引用取自 07。不得从工具输入、重定向或控制台示例推导端点。
2. **EP12.2 增加目标编译器**　从获准 LogicalPlan 将目录名映射为逐模型批准的 code，限定只读 AST，绑定类型化参数，按实证的 PG 方言子集引用标识符。禁止拼接用户片段、外部函数、多语句或物理表。反向解析并复核关系、别名、列、参数、NULL、数值精度、聚合、连接方向及限制位置。不能证明等价则在提交前终止。
3. **EP12.3 校验结果**　要求服务在各模型过滤、脱敏和版本约束生效后计算，绑定同一数据快照。只在最终输出施加 N+1 探测或使用可信结束标志，保留用户指定的 LIMIT。若接口硬上限导致无法区分截断与完整，拒绝。检查参与者与契约证据、列序、类型、行宽和计数。空集也需类型。丢弃 resolved_sql 等内部细节，返回原生结果契约。
4. **失败处理**　复用请求剩余时限和结果容量，支持取消时转发取消，始终停止交付并释放请求资源。401、403、502、解析错误、类型漂移或撤权均终止，不补拉明细。

### UML 类图 · 扩展点和依赖方向

```mermaid
classDiagram
    direction TB
    ExecutionBackend <|.. SdmPushdownEngine : EP12.1 新增实现
    SdmSqlStrategy ..> SdmPushdownEngine : 受控装配传入构造函数
    SdmPushdownEngine --> SdmSqlCompiler : EP12.2 目标渲染
    SdmSqlCompiler --> LogicalPlan : 复用已审表示
    SdmPushdownEngine --> SdmSqlClient : 仅 SQL 服务
    SdmSqlClient --> RuntimeContractResolver : 07 绑定端点
    SdmSqlClient --> QueryCredentialProvider : 07 独立认证
    SdmPushdownEngine --> ResultDecoder : EP12.3 信封校验
    SdmQueryExecutor --> ScopeProbe : 08 保持探针
```

### UML 序列图 · 执行和失败边界

```mermaid
sequenceDiagram
    participant Q as 执行器
    participant B as SdmPushdownEngine
    participant C as SdmSqlCompiler
    participant A as SdmSqlClient
    participant D as 获准 SDM SQL API
    Q->>B: prepare 已审批计划
    B->>C: 渲染批准模型编码与绑定参数
    C-->>B: 目标语句和绑定参数
    B-->>Q: 返回候选目标供统一复核
    break 契约不实或语义不等价
        Q->>B: 关闭，零业务请求
    end
    Q->>B: 首次探针通过后 execute
    B->>A: 固定版本和快照，限制最终输出
    A->>D: 一次提交整条查询
    D->>D: 逐模型授权后展开与计算
    D-->>A: 结果信封或错误
    A-->>B: 返回受控响应
    B->>B: 核验类型、计数与完整性
    B-->>Q: 结果或终止错误
    Q->>Q: 清理并复核，失败不交付
```

## Risks / Trade-offs

控制台成功不能证明正式服务支持相同 SQL 或授权。S00017H 的 jsonb_array_elements 失败由 SDM 排查。控制台数据仅供构建脱敏测试，SQL 服务未获证明时保持禁用，不能宣称真实验收通过。

## Migration Plan

先以记录型 API 验证转换和输出，再在隔离环境验证正式契约。关闭下推时取消在途请求、移除专用客户端与凭据引用，原生及独立配置的既有取行路径不变。13 负责启动时配置后端，09 和 10 负责真实放行。
