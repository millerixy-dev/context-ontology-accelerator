# Design

## Context

[配置加载器](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py#L883)读取单个域、源及模型的 JSON 配置。[启动工厂](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py#L1078)构造策略，[SdmSqlStrategy](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py#L410)按请求创建执行器。复用这两个生命周期即可。

### 实施依赖

[SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 验收归档后实施。向 [SDM-09](../2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 交付默认 SDM 部署，[SDM-10](../../vs-sdm-10-federation-isolation/design.md) 在 09 后独立验证真实关联。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。

## Goals / Non-Goals

每个 SQL Serve 实例固定一个执行后端。保留原生 MCP 分派。无逐查询路由、能力矩阵、热切换、自动降级或新服务。

## Decisions

1. **EP13.1 扩展配置**　在现有 JSON 顶层增加可选字段 `executionBackend`。缺省或 `"sdm"` 使用 SdmPushdownEngine。仅 `"datafusion"` 使用 DataFusionEngine。空值、非字符串及其他值均为配置错误。
2. **EP13.2 复用装配点**　build_sql_serve_runtime 只解析一次并向 SdmSqlStrategy 传入对应的构造函数。仅检查所选后端的专用配置，缺失时启动失败。请求仍独立创建执行上下文、客户端和必要的会话。复用 11 的接口，不增加选择器协议。
3. **执行边界**　同一部署的单表和已批准 JOIN 走同一实现。契约、授权、方言、版本及快照校验继续由 07、08、11、12 负责。所选实现不支持的 SQL 直接拒绝。客户端不得通过请求指定引擎。

### UML 类图 · 只扩展部署装配

```mermaid
classDiagram
    SqlServeRuntime ..> SqlServeConfig : EP13.1 读取配置
    SqlServeRuntime ..> SdmSqlStrategy : EP13.2 注入一个构造函数
    SdmSqlStrategy ..> SdmQueryExecutor : 按请求创建
    QueryExecutor <|.. SdmQueryExecutor : 保持原生协议
    SdmQueryExecutor --> ExecutionBackend : 复用 11
    ExecutionBackend <|.. SdmPushdownEngine : 12 默认
    ExecutionBackend <|.. DataFusionEngine : 11 显式启用
```

图中 SqlServeRuntime 表示现有 build_sql_serve_runtime 函数。

### UML 序列图 · 启动一次，逐次鉴权

```mermaid
sequenceDiagram
    participant F as 启动工厂
    participant C as 配置加载器
    participant S as SdmSqlStrategy
    participant Q as SdmQueryExecutor
    participant B as 已配置后端
    F->>C: 读取 executionBackend
    C-->>F: 缺省 sdm 或显式值
    break 配置非法或所选依赖未配置
        F->>F: 报错并停止启动
    end
    F->>S: 绑定一个构造函数
    loop 每个请求
        S->>Q: 注入请求上下文与指定实现
        Q->>Q: 逐次审批和目标校验
        alt 核验通过
            Q->>B: 执行已批准计划
            B-->>Q: 结果或错误
            Q-->>S: 清理并复核交付，失败即止
        else 核验失败
            Q-->>S: 拒绝，零业务读取
        end
    end
```

## Risks / Trade-offs

默认 SDM 不代表正式 SQL 服务已验收。服务契约或权限未证实时保持查询关闭，禁止借用控制台身份。DataFusion 部署仍须有完整取行权限和预算。

## Migration Plan

现有实例依赖 DataFusion。若要维持原行为，升级前在原配置中加上以下字段并核验取行资格。

```json
{ "executionBackend": "datafusion" }
```

这是配置片段。切换时排空请求、修改配置并重启，按目标后端复核放行证据。恢复 SDM 时设为 `"sdm"` 或移除此字段。完全移除 SDM 装配后原生启动不受影响。
