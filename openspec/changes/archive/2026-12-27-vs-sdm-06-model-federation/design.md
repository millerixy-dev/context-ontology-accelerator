# Design

## Context

单模型执行已能读取一个稳定结果集。联合查询还要证明每个引用和跨模型快照都在审批范围内。实施前依赖 VS-SDM-05 完成归档。[总设计与源码边界](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-06)。

## Goals / Non-Goals

只支持同一 Source 的显式等值 INNER JOIN、LEFT JOIN。跨域、独立无关联模型及跨源联合不在首期。

## Decisions

### EP6 · 装饰单模型策略，复用执行器与表注册流程

**符合，依赖 EP4 先提供 PlanPolicy。** 自托管工厂按已启用的域注入 FederatedPlanPolicy，内部持有 EP4 的 SingleModelPolicy。按关系引用和 JOIN 结构区分单表和联合计划。单表委派原策略，多表整体核验同域、同源、每侧版本、共同批次、授权列及已审批的连接关系。仅允许明确的 INNER JOIN 或 LEFT JOIN 等值条件。拒绝未知结构，不将解析失败的多表语句降级为单表。

返回与 EP4 相同的 ApprovedPlan，复用其逐表分页、请求预算、表注册和清理。逻辑表只注册一次，别名保留在计划中。关闭联邦时仅注入单表策略，原生 QueryExecutor、MCP 工具、NLtoSQLStrategy 和 EP4 的执行循环均无需修改。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class PlanPolicy {
        <<EP4内部协议>>
        +approve(statement, context) ApprovedPlan
    }
    class SingleModelPolicy {
        <<复用EP4>>
    }
    class FederatedPlanPolicy {
        <<新增策略装饰器>>
    }
    class JoinValidator {
        <<新增关联校验>>
        +verifyAll()
    }
    class SdmQueryExecutor {
        <<复用EP4>>
    }
    class ApprovedPlan {
        <<复用EP4>>
    }
    PlanPolicy <|.. SingleModelPolicy : 默认实现
    PlanPolicy <|.. FederatedPlanPolicy : EP6 增加实现
    FederatedPlanPolicy --> SingleModelPolicy : 委派单表计划
    FederatedPlanPolicy --> JoinValidator : 核验全部关系
    JoinValidator ..> BindingManifest : 读取 EP3 审核证据
    FederatedPlanPolicy ..> ApprovedPlan : 返回统一计划
    SdmQueryExecutor --> PlanPolicy : 工厂注入
    SdmQueryExecutor --> LocalSqlEngine : 原有执行循环
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    participant Q as EP4 执行器
    participant P as FederatedPlanPolicy
    participant V as JoinValidator
    participant D as SDM API
    participant F as 请求级 DataFusion
    Q->>P: 请求审批最终计划
    alt 单表
        P->>P: 委派 SingleModelPolicy
    else 联合查询
        P->>V: 核验所有表列、关系、批次和权限
        V-->>P: 全部获准或拒绝
    end
    break 任一条件不满足
        P-->>Q: 拒绝，所有模型均零读取
    end
    P-->>Q: ApprovedPlan
    loop 每个获准的唯一模型
        Q->>D: 在共享预算内完整分页
        D-->>Q: 授权行集或错误
        break 任一侧失败、撤权或超限
            Q->>F: 释放全部已注册表与会话
            Q->>Q: 终止整次请求，不交付部分结果
        end
        Q->>F: 按逻辑名称注册一次
    end
    Q->>F: 执行已核准计划
    F-->>Q: 保留行重数与空值
    Q->>Q: 复核后交付，始终释放会话
```

**开闭原则验收**　任务 1.1 和 2.3 分别用默认与装饰策略重放同一单表请求，比较权限、行集、预算和拒绝语义。检查 EP4 执行循环、原生路由和工具 Schema 无联邦专用分支。

## Risks / Trade-offs

同名键不能证明关联。任意侧拒绝、失效或中断即取消全部读取。合成 A、B 的基数断言不能作为 S00017H 的真实外键证据。

## Migration Plan

在已通过 05 的域内单独启用。关闭时拒绝多表计划并保留单表能力，清理请求资源。
