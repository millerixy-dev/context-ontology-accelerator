# Design

## Context

SDM /query 按页返回模型行，现有 QueryExecutor 接收获准 SQL。原生调用方依赖列名、行数、截断和超时语义。实施前依赖 VS-SDM-02 完成归档。[总设计与源码边界](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-04)。

## Goals / Non-Goals

单模型明细、过滤、聚合及排序使用请求级 DataFusion。独立测试使用显式授权夹具，首期不开放 MCP。

## Decisions

### EP4 · 实现 QueryExecutor，独立注入计划校验策略

**符合。** [QueryExecutor](../../../packages/context-manager/src/coa_serve/clients/base.py#L365) 的异步 execute 和 health_check 签名、关键字参数和 QueryResult 均保持不变。通过构造函数注入不可变的 TrustedQueryContext、计划策略和会话工厂，不给原生调用者增加身份参数。每次执行都检查授权，包括原生策略的纠错和探测请求。一个用户请求共用预算，单次执行独占会话。

新增内部 PlanPolicy 协议，输入为已解析 SQL、参数与受信上下文，返回不可变的 ApprovedPlan，含最终语句、获准关系集合、版本、读取条件和预算。默认 SingleModelPolicy 只允许一个模型。执行器统一遍历核准绑定，禁止未通过复核的表或外部访问。EP6 通过替换策略扩展允许的计划，执行器无需判断是否启用联邦。

**权限落实位置**　复用 01 的绑定和 02 的版本清单。按已认证主体与数据授权选择受控委托或隔离的查询凭据，确认 SDM 在返回前已经限制行列范围。缺少匹配绑定、只有元数据权限或只能取回更宽结果再删列时，在业务请求前拒绝。每页及交付前重新检查授权和版本，不把不可变请求上下文当作持续有效的授权证明。查询凭据只传给已登记的 SDM 服务。

**与 05 共用的基准**　按[核心问句](../../../docs/architecture/coa-sdm-core-mcp.md)构造同一授权快照的 501 行夹具，每页 500 行。前 500 行为类型 A，末行为类型 B，每行 `copy_cnt=2`。至少两行的名称、份数、必需性相同但行键不同，另含可空字段。明细按三列多重集比较；分组按 `materials_type` 计算 `COUNT(*)`，期望 A 为 500、B 为 1。另测空类型分组。固定批次、可重复快照或经证明的只读窗口才可支持跨页全量计算，发布版本和稳定排序不能单独证明一致性。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class QueryExecutor {
        <<原生协议>>
        +execute(sql, namespace, data_source_id, params, max_rows, timeout_seconds)
        +health_check()
    }
    class SdmQueryExecutor {
        <<新增实现>>
    }
    class PlanPolicy {
        <<新增内部协议>>
        +approve(statement, context) ApprovedPlan
    }
    class SingleModelPolicy {
        <<新增默认策略>>
    }
    class TrustedQueryContext {
        <<请求级依赖>>
    }
    class LocalSqlEngine {
        <<新增会话适配>>
        +registerBatches()
        +execute()
    }
    QueryExecutor <|.. SdmQueryExecutor : EP4 保持异步协议
    SdmQueryExecutor --> TrustedQueryContext : 构造注入
    SdmQueryExecutor --> PlanPolicy : 委派审批
    PlanPolicy <|.. SingleModelPolicy : 限定单模型
    SdmQueryExecutor --> SdmApiClient : 授权分页
    SdmQueryExecutor *-- LocalSqlEngine : 独立会话
    SdmQueryExecutor ..> QueryResult : 复用原生对象
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    participant C as 调用方
    participant Q as SdmQueryExecutor
    participant P as SingleModelPolicy
    participant D as SDM API
    participant F as DataFusion 会话
    C->>Q: execute 已过防火墙的 SQL
    Q->>P: 核对身份、源、表列、转译后计划和快照
    break 越权或读取条件不满足
        P-->>Q: 拒绝
        Q-->>C: 受控错误，零业务读取
    end
    P-->>Q: 仅含一个绑定的 ApprovedPlan
    loop 在预算内读取至页末
        Q->>D: 按核准模型、快照和稳定顺序取页
        D-->>Q: 返回类型和数据页或错误
        Q->>Q: 核对版本、类型、授权及页边界
        break 漂移、失败、撤权或取消
            Q->>Q: 停止读取并释放全部资源
            Q-->>C: 整次失败
        end
    end
    Q->>F: 注册完整 Arrow 输入并执行外层计划
    F-->>Q: 结果、类型与截断判断所需行
    Q->>Q: 交付前复核，始终关闭会话
    Q-->>C: QueryResult 或受控错误
```

**开闭原则验收**　任务 1.1 与 2.2 从原生执行签名调用，检查默认策略拒绝多表、更换策略无需改动调用者、纠错请求不能跳过授权、取消后无请求级状态残留。

## Risks / Trade-offs

上限作用于最终结果。拒绝无一致性保证的翻页，禁止文件、远程函数和任意外部关系。超时、类型漂移或撤权时同时清理 HTTP 读取与会话，诊断不记录行或密钥。

## Migration Plan

从确定性夹具切到受权 API。若真实模型仍为 502，记录阻塞。关闭时释放会话，禁用此实现，其他连接器使用原执行路径。
