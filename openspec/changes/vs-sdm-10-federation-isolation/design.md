# Design

## Context

[SqlServeApp](../../../deploy/sdm-connector/sdm_connector/sql_serve.py#L639) 在生成计划前与交付前遍历全部配置模型。[FederatedPlanPolicy](../../../deploy/sdm-connector/sdm_connector/federation.py#L218) 目前将单表委派给主模型策略。未参与的 B 模型失效可能阻断 A。06 已验证合成 JOIN，真实关系证据仍待补充。

### 实施依赖

[SDM-09](../vs-sdm-09-real-model-acceptance/design.md) 通过真实验收并归档后实施。复用 13 的部署配置，承接 [06 真实关联延期项](../archive/2026-12-27-vs-sdm-06-model-federation/acceptance.md#L34)。联邦独立启停。 [总体依赖图](../vs-semantic-model-sql-view/design.md#implementation-plan) · [本切片验收规格](specs/sdm-model-federation/spec.md)

## Goals / Non-Goals

在联邦启用时保持原单表查询的可用性和权限，按计划逐模型校验并独立验收真实关系。保持已支持的单表范围和同域同源等值 INNER JOIN、LEFT JOIN 范围。排除任意跨源、同名列推断关系和客户端指定后端。

## Decisions

1. **EP10.1 延迟解析参与集合**　入口仅进行请求鉴权、受信域和源检查，提供已获准的目录候选范围。把伴随模型的可用性核验从启动和全量请求循环移到按需解析器。启动仍拒绝非法部署配置与冲突路由，合法配置中的暂时不可用模型不能阻断其他计划。经 SQLFirewall 后以规范化语法树识别表和别名，对目标转换结果再比对。未知表、范围不清或引用被扩大时拒绝。
2. **EP10.2 组合 PlanPolicy**　通过 ParticipantResolver 选取实际需要的策略与记录。沿用单表审批、[JoinValidator](../../../deploy/sdm-connector/sdm_connector/federation.py#L73) 和 ApprovedPlan.read_specs。对每个模型执行 07 和 08 的独立校验，凭据和行列范围按模型绑定，禁止用列名并集证明权限。核对已审批关系方向、基数、键列、各自版本、共同批次及 09 类型的放行依据。所有参与者都通过后才允许首次业务调用。
3. **EP10.3 执行与交付**　冻结本次参与集合供页间和交付复核，纠错或探测产生新计划须重新核准，共享请求预算。同一实例的单表与联邦共用启动时配置的后端。默认由 12 以一条 SQL 完成关联与聚合。显式配置 datafusion 且具备取行权限时使用 11 的 DataFusionEngine，每个逻辑关系注册一次。禁止分拆计划或执行失败后改道。单表路径无需联邦证据。联合查询通过独立关系验收后才对普通调用者开放，任一参与方失效取消整次计划。

### UML 类图 · 扩展点与依赖方向

图中新增名称为设计建议，方法参数有省略。依赖由自托管装配指向原生契约，原生核心不导入 SDM 包。

```mermaid
classDiagram
    direction TB
    class PlanPolicy {
        <<已有内部协议>>
        +approve()
    }
    class ParticipantResolver {
        <<新增按需解析>>
        +resolve(plan)
    }
    class ParticipantProbe {
        <<新增复核适配>>
        +verifyParticipants()
    }
    PlanPolicy <|.. SingleModelPolicy : 已有单表
    PlanPolicy <|.. FederatedPlanPolicy : 已有联邦
    FederatedPlanPolicy --> ParticipantResolver : EP10.1 按计划注入
    FederatedPlanPolicy --> SingleModelPolicy : EP10.2 逐模型委派
    FederatedPlanPolicy --> JoinValidator : 核对批准关系
    ParticipantResolver --> ActivationCoordinator : 仅解析参与方
    ParticipantProbe --> ApprovedPlan : EP10.3 复核实际绑定
    SdmQueryExecutor --> PlanPolicy : 保持原生执行签名
    SdmQueryExecutor --> ExecutionBackend : EP10.3 使用启动时绑定的实现
    SdmQueryExecutor --> ParticipantProbe : 复用授权探针
```

### UML 序列图 · 交互和失败边界

```mermaid
sequenceDiagram
    participant S as SQL Serve
    participant Q as 既有执行器
    participant P as 计划策略
    participant R as 参与模型解析器
    participant D as SDM API
    S->>Q: 已通过身份与防火墙的候选 SQL
    Q->>P: 调用 PlanPolicy.approve
    P->>R: 解析引用并核对目标语句
    alt 仅引用 A
        R->>R: 仅复核 A，跳过未参与的 B
    else 已批准的 A 与 B 连接
        R->>R: 核对双方资格、关系和共同批次
    end
    break 权限、参与集合或关系无法核准
        R-->>P: 拒绝整个计划
        P-->>Q: 不签发计划
        Q-->>S: 所有模型零业务读取
    end
    R-->>P: 固定的参与记录
    P-->>Q: ApprovedPlan 与逐模型读规范
    Q->>Q: 按已配置后端复核目标与逐表权限
    alt 默认 SDM 部署且已批准关联
        Q->>D: 提交一条双模型 SQL
        D-->>Q: 关联计算结果或错误
    else 显式 DataFusion 部署且有取行权限
        loop 仅参与模型的全部授权页
            Q->>D: 按共同快照逐页复核读取
            D-->>Q: 授权页或错误
        end
        Q->>Q: 输入完整才执行 DataFusion
    end
    break 失败、撤权、漂移或共享预算耗尽
        Q-->>S: 整体取消并清理，不重选
    end
    Q-->>S: 暂存结果
    S->>R: 仅复核本计划参与方
    R-->>S: 全部有效才交付
```

## Risks / Trade-offs

S00017C、S00017G、S00017H 均观察到零声明外键。C/G 按 id 的控制台 JOIN 只验证语法和计算，未获关系前禁止构造真实 JOIN。可选其他获准模型对，记录选取依据。真实基准用两侧同权限同批次的独立 SDM API 行集计算，不能使用待测 JOIN 作为基准。合成两条事项和两条同属第一事项的材料应得到 INNER 两行、LEFT 三行、按事项计数 2 和 0。

## Migration Plan

按已核准关系单独启用。受控验收沿用 09 隔离机制，未取得真实证据则保持普通联合查询关闭。撤回关系证据、排空在途计划并卸载联邦装配，重放 09 单表对照及非目标工具回归。
