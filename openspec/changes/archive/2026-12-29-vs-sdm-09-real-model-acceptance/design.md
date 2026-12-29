# Design

## Context

[04A 验收](../../archive/2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md#L69)和 [05 真实对照延期项](../../archive/2026-12-27-vs-sdm-05-tier2-mcp/acceptance.md#L52)尚缺成功运行信封、键依据和同权限真实结果。已有 501 行样本用于回归。实际查询入口已具备 [通用分派](../../../../packages/mcp-server/src/coa_mcp/backend_extension.py#L107)。

### 实施依赖

既有 13 基线验证保留。最终验收依赖 [SDM-014](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 归档。向 [SDM-10](../../vs-sdm-10-federation-isolation/design.md) 提供真实单模型验收记录，联邦不阻塞单表。 [总体依赖图](../../vs-semantic-model-sql-view/design.md#implementation-plan) · [本切片验收规格](specs/sdm-tier2-mcp/spec.md)

## Goals / Non-Goals

以真实 S00017G 为当前候选，验证自托管环境下从 Scan、Catalog、Model 到 Serve 的闭环。S00017H 的函数故障和专属验收独立延期。复用现有部署和两项工具，新增受控验收编排与证据检查。排除多表 JOIN、全量工具接入和自动批准。

## Decisions

1. **EP9.1 外围编排**　由受信运维入口运行 AcceptanceRunner，复用 Sources、专用 worker、[BindingWorkflow](../../../../deploy/sdm-connector/sdm_connector/binding_workflow.py#L231) 和 [ActivationCoordinator](../../../../deploy/sdm-connector/sdm_connector/readiness.py#L213)。模型与预期字段从验收配置输入。取得真实授权后核对当前发布与历史观察的差异，单独留存脱敏摘要。独立证明行键，禁止仅靠按待证键分页的结果自证。显式空关系保留零外键，关系不可读则阻止发布。
2. **EP9.2 隔离验收与正常放行**　在普通流量尚未放行的受控域，通过仅部署者可启用、绑定指定主体与候选版本的验收入口执行。验收路径沿用 OIDC、Cedar、07、08 与全部就绪检查。验收实例和普通实例使用隔离的路由及资格记录，客户端参数无法切换模式。验收在与目标一致的域、源、审批和权限条件下运行。常规装配在就绪复核之外组合 ReleaseEvidenceGate，校验绑定、契约摘要、部署、范围和有效期，缺任一项则关闭。
3. **EP9.3 独立基准**　以真实 OIDC 经原生 /mcp 完成 initialize、tools/list、describe_schema 和显式 query。发现和查询分别判权。用同权限、同版本、同数据快照的 SDM API 独立完整读取作参考，不能复用待测执行器的结果。按 G 已审核字段比较类型化多重集和分组计数，保留 NULL 和重复值。确保未截断，若受限则选取可完整对照的核准范围并记录范围。记录凭据引用的脱敏标识、版本、键证据引用、快照、计数、差异、关联号及耗时，原始业务行只在受控比较期间使用。

4. **EP9.4 核对执行证据**　记录正式契约版本、脱敏请求号和调用次数。每条获准计划仅一次 SQL、零模型分页、零自托管会话。基准流量另计。S00017C 控制台计数只用于烟测，G 须取得正式服务与一致性证据，H 独立延期。

5. **EP9.5 一致性分层**　模型定义版本与业务数据读取一致性分别核实。SDM 单次 SQL 确认执行模型、授权、单语句及跨源读取语义和结果截断。只有独立取证选择分页时才需核准稳定全序、结束条件和可重复读取保障。版本字段回显只是候选方式，正式契约中的等价证明须经评审并验证。现有实现的信封校验在完成相应改造和验收前仍有效。

### UML 类图 · 扩展点与依赖方向

图中新增名称为设计建议，方法参数有省略。依赖由自托管装配指向原生契约，原生核心不导入 SDM 包。

```mermaid
classDiagram
    direction TB
    class AcceptanceRunner {
        <<新增验收编排>>
        +verifyRelease()
    }
    class ResultComparator {
        <<新增验收组件>>
        +compareMultiset()
        +compareCounts()
    }
    class ReleaseEvidenceGate {
        <<新增放行检查>>
        +verify(binding)
    }
    AcceptanceRunner --> BindingWorkflow : EP9.1 复用审核与归纳
    AcceptanceRunner --> NativeMcpClient : 调用已有工具
    AcceptanceRunner --> SdmQueryClient : 独立读取基准
    AcceptanceRunner ..> SqlServeConfig : EP9.4 核对部署值与实测调用
    AcceptanceRunner --> ResultComparator : EP9.3 核对
    AcceptanceRunner ..> EvidenceStore : 写入验收摘要
    SqlServeApp --> ReleaseEvidenceGate : EP9.2 部署注入
    ReleaseEvidenceGate --> ActivationCoordinator : 保持原有就绪检查
    ReleaseEvidenceGate --> EvidenceStore : 仅读取有效证据
```

### UML 序列图 · 交互和失败边界

```mermaid
sequenceDiagram
    actor O as 验收人员
    participant R as 验收编排
    participant M as Sources 与 Model
    participant P as 原生 MCP
    participant D as SDM API
    participant G as 证据与放行检查
    O->>R: 指定获准的候选与验收范围
    R->>M: 登记、发现、审核键、归纳和部署
    M-->>R: 发现摘要、审批和活动部署
    R->>G: 绑定隔离验收入口，普通流量关闭
    R->>P: OIDC 和 describe_schema
    P-->>R: 获准活动词表
    R->>P: query 明细和分类计数
    P->>D: SDM 单入口部署，每条下推计划一次 SQL
    D-->>P: 结果或失败
    P-->>R: 经复核的结果和关联号
    R->>R: 核对 SQL 次数、零取页及失败阶段
    R->>D: 独立获取同权限同快照完整行集
    D-->>R: 基准行或错误
    R->>R: 核对多重集、聚合与拒绝路径
    alt 全部核对通过且版本未变
        R->>G: 写入受限证据，复核后允许目标绑定
        G-->>O: 可追溯的放行记录
    else 任一阶段失败、条件缺失或结果不符
        R->>G: 不签发或撤回相应资格
        G-->>O: 脱敏失败阶段与复测条件
    end
```

## Risks / Trade-offs

历史 502 仅为故障样本。缺少真实凭据、正式 SQL 成功响应、可信读取范围、独立行键或同权限基准时，保持真实验收任务未完成。材料模型的声明类型需逐列验证，特别是 page_format 及 JSON 表达式列。合成 A=500、B=1 仅适用于指定夹具。

## Migration Plan

先运行回环故障矩阵，再用获准环境执行受控验证。真实启用与验收记录分开，普通请求仍逐次复核。撤回先失效证据与路由，再释放在途资源。验证关闭验收入口后无法经普通工具选择受控身份，非目标策略与原生启动不变。
