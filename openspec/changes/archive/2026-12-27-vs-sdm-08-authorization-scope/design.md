# Design

## Context

[SdmSqlStrategy](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py#L458) 将同一 approved 集合赋给 authorized_columns 和 credential_scope_columns。[现有范围检查](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py#L384)无法从相同输入独立证明服务凭据范围。现有授权探针复核域权限，需补齐数据范围和活动制品证据。

### 实施依赖

[SDM-07](../2026-12-27-vs-sdm-07-runtime-contract/design.md) 验收归档后实施。以运行契约中的模型、端点和凭据引用对齐授权，向 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 交付逐模型证明与复核探针。 [总体依赖图](../../vs-semantic-model-sql-view/design.md#implementation-plan) · [本切片验收规格](specs/sdm-tier2-mcp/spec.md)

## Goals / Non-Goals

让每个主体只能读取其可被证明获准的行列。保留原生 OIDC、Cedar、SQLFirewall、查询工具和结果协议。既不新增公共身份参数，也不在连接器内实现另一套身份系统。

## Decisions

1. **EP8.1 独立提供证据**　在 SQL Serve 装配 ScopeResolver。SubjectScopeProvider 从已验证主体及受信授权记录读取按域、源和模型授予的范围。CredentialScopeProvider 根据部署侧引用和凭据版本取得源端可达范围及行策略证明。审批投影来自 ActivationCoordinator。三者须有独立来源，禁止从工具参数、相同列集合或表白名单反推授权。使用 07 核准的引用和版本。
2. **EP8.2 组合执行上下文**　同一模型上，所需列（含投影、过滤、排序、聚合和连接）须在实际可读范围内，凭据能返回的列须同时落在审批与主体获准集合内。行策略使用受信等价证明或已验证的受限委托，无法证明范围及结果口径时拒绝。禁止先宽读再删列。联邦按模型分开保存范围，不按裸列名取并集做授权。
3. **EP8.3 装饰原有探针**　激活时核验源绑定、部署与凭据资格。请求时在 [TrustedQueryContext](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py#L123) 注入独立范围及复核函数。以请求级记录固定主体、授权版本、凭据引用和版本、审批摘要、行策略引用与活动部署。首次读取、每次翻页和交付前重新验证。域授权、版本、有效期或依赖失效时终止请求，保留原生错误映射。

4. **EP8.4 按执行路径核验**　增加 ModelScopeProof。对每一参与者分别验证提交 SQL、可用运算和明细取行资格，要求 SDM 在 JOIN 与聚合前落实各模型可见行及被允许的字段语义，核明脱敏阶段和受限字段能否参与表达式。SQL 计算许可不能授权下载明细。仅有控制台试算、缺版本或无法证明服务身份等价时拒绝。远端请求前和交付前复核，取行路径另在页间复核。

### UML 类图 · 扩展点与依赖方向

图中新增名称为设计建议，方法参数有省略。依赖由自托管装配指向原生契约，原生核心不导入 SDM 包。

```mermaid
classDiagram
    direction TB
    class ScopeResolver {
        <<新增组合>>
        +resolve(subject, binding)
    }
    class SubjectScopeProvider {
        <<新增内部协议>>
    }
    class CredentialScopeProvider {
        <<新增内部协议>>
    }
    class ScopeProbe {
        <<新增装饰器>>
        +verify()
    }
    SdmSqlStrategy --> ScopeResolver : EP8.1 构造注入
    ScopeResolver --> SubjectScopeProvider : 主体授权
    ScopeResolver --> CredentialScopeProvider : 源端范围
    ScopeResolver --> ActivationCoordinator : 已有审批和就绪
    ScopeResolver ..> TrustedQueryContext : EP8.2 填充独立证据
    TrustedQueryContext --> ScopeProbe : EP8.3 组合授权探针
    ScopeResolver ..> ModelScopeProof : EP8.4 按模型和路径签发
    ScopeProbe --> ScopeResolver : 复核版本
    SdmQueryExecutor --> TrustedQueryContext : 沿用请求级依赖
```

### UML 序列图 · 交互和失败边界

```mermaid
sequenceDiagram
    participant S as SQL Serve
    participant R as ScopeResolver
    participant U as 主体授权来源
    participant C as 凭据范围来源
    participant A as 就绪管理
    participant E as 执行器
    S->>S: 复核 OIDC、域与 Cedar
    S->>R: 可信主体与本次计划所需模型
    R->>U: 读取主体获准的行列和有效期
    R->>C: 读取源端可达范围和策略证据
    R->>A: 获取审批、发布摘要与就绪状态
    break 缺证、过期或范围不符
        R-->>S: 拒绝，业务读取为零
    end
    R-->>S: 逐模型范围及复核探针
    S->>E: 注入请求上下文，执行已核准计划
    E->>R: 逐模型核对 SQL 运算或明细取行资格
    break 缺少所选路径证明
        R-->>E: 终止，不得扩大权限
    end
    loop SQL 提交前或每次取页前，以及交付前
        E->>R: 复核授权与部署是否仍匹配
        break 主体失效、撤权或证据漂移
            R-->>E: 终止
            E-->>S: 释放资源，无结果交付
        end
    end
    E-->>S: 经复核的 QueryResult
```

## Risks / Trade-offs

源端若只提供共享身份，只有经证明范围等价的主体可使用该绑定。缺少独立证明时返回不可用。纠错、探测和并发请求复用各自预算，禁止跨请求复用授权结果。

## Migration Plan

先补齐审批和凭据证据，按域启用。移除提供器或撤销证据时先使资格失效，再取消在途结果并清理就绪标识。保留已有发现和非目标路由，禁止回退到从审批列复制权限的旧逻辑。
