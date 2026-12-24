# VS02A 首单查询设计

## Context

[提案](proposal.md)的目标是从真实登录到只读查询的完整调用。当前 [HTTP MCP](../../../packages/mcp-server/src/coa_mcp/local_http/server.py) 只注册发现工具。[Serve 启动装配](../../../packages/context-manager/src/coa_serve/main.py) 已构造 Tier 2 调度器，Cypher 的显式分派逻辑也已存在，但正式启动尚缺策略实例。现有 [M2 脚本](../../../scripts/vs02-m2-verify.py) 注入进程内传输、测试主体和本地执行器，无法覆盖服务间的身份、期限和正式账号。

## Goals / Non-Goals

**目标**　让每次查询中的用户、域、模型版本、图源、允许读取的字段和实际返回列一一对应。用真实 HTTP 请求及独立运行的 Serve 验证受限的 S2 单键查询。

**范围外**　[VS02B](../../../docs/architecture/authorization/implementation/first-order-query/vs02b-revocation.md) 负责业务授权在读取期间变化的复核与并发测试。既有图绑定和只读证明的交付前复查仍生效。多跳、聚合、自动选引擎、角色管理界面与本体发布流程另行规划。

## UML 设计视图

下列各图定义 VS02A 的目标行为。用例图与活动图用 Mermaid 流程图语法表达。图中 S2 标识均为验收数据。类图标注代码职责，序列图中的“规划器”和“编译器”对应现有函数。

### U1 用例图 · 谁能查首单

```mermaid
flowchart LR
    Analyst["分析师<br/>有 query 权"] --- Query
    Viewer["本体查看者<br/>仅有 viewOntology 权"] --- Discover
    subgraph Scope["本地 HTTP MCP 与独立 Serve"]
        Discover(["发现本体结构"])
        Query(["查询指定订单的支付状态"])
        Admission(["确认主体和域级查询权"])
        Access(["校验订单与最终返回列"])
        Read(["从已核验图源读取订单"])
        Query -.->|«include»| Admission
        Query -.->|«include»| Access
        Query -.->|«include»| Read
    end
    Admission --- Auth["OIDC 与域授权服务"]
    Read --- Graph["Neo4j"]
```

分析师可以直接提问。发现工具有独立授权，发现成功不能授予订单读取权。首单只允许查询规则中的订单和字段。执行中修改业务权限的用例属于 VS02B。

### C1 类图 · 本地入口与执行适配

**图例**　🟦 COA 原生复用　🟨 基于 COA 接口扩展　🟩 Neo4j 查询专用组件。带 `«planned»` 的组件为本次拟新增，其余是已有能力。图中虚线三角箭头表示满足协议，普通虚线箭头表示使用依赖。

```mermaid
classDiagram
    class LocalContextManagerClient {
        <<planned>>
        +invoke(payload, bearer_token)
    }
    class LocalServeBootstrap {
        <<planned>>
        +build()
    }
    class BoundNeo4jExecutor {
        <<planned>>
        +execute(plan, deadline, ticket)
    }
    class ReadOnlyGraphExecutor {
        <<interface>>
        +execute(plan, deadline, ticket)
    }
    LocalHttpFastMCP ..> LocalContextManagerClient : 注入查询客户端
    LocalContextManagerClient ..> LocalServeBootstrap : HTTP 调用其服务端点
    LocalServeBootstrap ..> Orchestrator : 装配
    LocalServeBootstrap ..> StructuredQueryTier : 注册策略
    Orchestrator --> StructuredQueryTier : 显式派发
    CypherStrategy ..|> StructuredQueryStrategy
    StructuredQueryTier --> StructuredQueryStrategy : 调用
    CypherStrategy ..> ReadOnlyGraphExecutor : 每请求绑定
    BoundNeo4jExecutor ..|> ReadOnlyGraphExecutor
    LocalCommunityExecutor ..|> ReadOnlyGraphExecutor
    BoundNeo4jExecutor --> VerifiedNeo4jExecutor : 委托正式读取
    style StructuredQueryStrategy fill:#DBEAFE,stroke:#2563EB,color:#172033
    style LocalHttpFastMCP fill:#FEF3C7,stroke:#B45309,color:#172033
    style LocalContextManagerClient fill:#FEF3C7,stroke:#B45309,color:#172033
    style LocalServeBootstrap fill:#FEF3C7,stroke:#B45309,color:#172033
    style Orchestrator fill:#FEF3C7,stroke:#B45309,color:#172033
    style StructuredQueryTier fill:#FEF3C7,stroke:#B45309,color:#172033
    style CypherStrategy fill:#FEF3C7,stroke:#B45309,color:#172033
    style ReadOnlyGraphExecutor fill:#DCFCE7,stroke:#15803D,color:#172033
    style BoundNeo4jExecutor fill:#DCFCE7,stroke:#15803D,color:#172033
    style LocalCommunityExecutor fill:#DCFCE7,stroke:#15803D,color:#172033
    style VerifiedNeo4jExecutor fill:#DCFCE7,stroke:#15803D,color:#172033
```

`LocalServeBootstrap` 表示本地装配职责，可由工厂函数承担。HTTP 连线表示进程间调用。已有 `LocalCommunityExecutor` 只供隔离验收使用。原生 AgentCore 客户端与本地客户端均满足 `execute_query` 所需的 `invoke` 调用约定。

### C2 类图 · 从模型到受控计划

沿用 C1 图例。模型与计划属于 Neo4j 查询能力，授权决策对象负责在同一份规则下复核编译器增加的返回列。

```mermaid
classDiagram
    class EffectiveModel {
        release
        deployment_seq
        generation
        report_digest
        lexicon
    }
    class SemanticPlan {
        order_class
        key
        order_id
        projection
    }
    class ControlledPlan {
        statement
        parameters
        columns
    }
    class QueryDecision {
        <<planned>>
        +require_readable(columns)
    }
    ModelReader ..> EffectiveModel : 核验并装配
    EffectiveModel --> OntologyMapping : mapping
    EffectiveModel --> GraphSchema : schema
    TermBinder --> EffectiveModel : 读取
    TermBinder ..> BoundClass : 绑定类
    TermBinder ..> BoundField : 绑定键与字段
    SemanticPlan --> BoundClass : order_class
    SemanticPlan --> BoundField : key 与 projection
    SemanticPlan ..> ControlledPlan : compile_order_query
    TrustedQueryAuthorizationProvider ..> QueryDecision : 按规则快照判权
    QueryDecision ..> ControlledPlan : 检查 columns
    BoundNeo4jExecutor --> EffectiveModel : 固定目标标识
    BoundNeo4jExecutor ..> ControlledPlan : 执行
    style EffectiveModel fill:#DCFCE7,stroke:#15803D,color:#172033
    style SemanticPlan fill:#DCFCE7,stroke:#15803D,color:#172033
    style ControlledPlan fill:#DCFCE7,stroke:#15803D,color:#172033
    style ModelReader fill:#DCFCE7,stroke:#15803D,color:#172033
    style OntologyMapping fill:#DCFCE7,stroke:#15803D,color:#172033
    style GraphSchema fill:#DCFCE7,stroke:#15803D,color:#172033
    style TermBinder fill:#DCFCE7,stroke:#15803D,color:#172033
    style BoundClass fill:#DCFCE7,stroke:#15803D,color:#172033
    style BoundField fill:#DCFCE7,stroke:#15803D,color:#172033
    style TrustedQueryAuthorizationProvider fill:#DCFCE7,stroke:#15803D,color:#172033
    style QueryDecision fill:#DCFCE7,stroke:#15803D,color:#172033
    style BoundNeo4jExecutor fill:#DCFCE7,stroke:#15803D,color:#172033
```

### S1 序列图 · 身份和请求跨进程传递

```mermaid
sequenceDiagram
    actor U as 分析师
    participant M as HTTP MCP
    participant A as 身份与域授权
    participant L as 本地查询客户端
    participant S as 本地 Serve 入口
    participant T as Tier 2
    U->>M: query（域 UUID、O001 支付状态、显式策略）
    M->>A: 验证访问令牌、绑定、域限制与 query 动作
    A-->>M: 受信主体和域决定
    break 域不可见或仅获发现权
        M-->>U: NAMESPACE_UNAVAILABLE
    end
    M->>L: execute_query 组装请求<br/>保留关联号和剩余预算
    L->>S: 回环 HTTP，认证头携带访问令牌
    S->>A: 独立验签、解析绑定<br/>复查域权限和主体一致性
    A-->>S: 本次可信主体和域决定
    break 认证、绑定或授权失败
        S-->>L: 受控错误，零模型读取
        L-->>M: 传递错误与关联号
        M-->>U: 按现有契约返回错误
    end
    S->>T: 可信上下文、问句、域 UUID、截止时刻
    Note over S,T: 依次执行 图 S2 的模型核验和图 S3 的规划与执行
    T-->>S: 结果或受控终止
    S-->>L: 查询响应与关联号
    L-->>M: 沿用既有结果转换
    M-->>U: OK 或对应终止结果
```

### S2 序列图 · 模型读取与在线声明核验

```mermaid
sequenceDiagram
    participant T as CypherStrategy
    participant R as ModelReader
    participant D as control.sqlite3
    participant S as LocalArtifacts
    participant F as Fuseki
    T->>R: read（namespace UUID、截止时刻）
    R->>D: 解析域，按配置的图源取激活记录
    D-->>R: retail、s2-neo4j、发布 B、部署序号及报告
    R->>S: 每次核验发布文件与清单摘要
    S-->>R: 已核验清单和 releaseArtifacts 路径
    alt 未命中当前发布与报告的快照
        R->>S: 按清单在 ontologies/retail 下读取文件
        S-->>R: query-lexicon.json、lpg-mapping.json、lpg-schema.json
        R->>S: 读取发布引用修订的 ontology.ttl
        S-->>R: 本体声明
        R->>R: 核验映射、修订、类型及词表作用域
        R->>D: 查询当前部署的只读端点
        D-->>R: read_endpoint
        R->>R: 装配并缓存 EffectiveModel
    else 快照命中
        R->>R: 复用已解析模型和读端点
    end
    loop 每次请求逐项核验词表声明
        R->>F: 在指定命名图上执行 SPARQL ASK
        F-->>R: 类或属性声明是否匹配
    end
    break 任一核验失败即终止
        R-->>T: 模型不可用，零业务读取
    end
    R-->>T: EffectiveModel，含本次核验报告摘要
```

### S3 序列图 · 术语绑定、两次检查与一次读取

```mermaid
sequenceDiagram
    participant T as CypherStrategy
    participant P as 规划器
    participant B as TermBinder
    participant A as 授权组件
    participant C as 编译器
    participant E as 执行适配器
    participant N as Neo4j
    T->>B: 以本次 EffectiveModel 创建
    T->>P: plan_order_question（问句、绑定器）
    P->>B: terms()
    B-->>P: 当前词表
    P->>P: 提取 O001，识别订单与支付状态
    P->>B: bind_class（订单）及 bind_key
    B-->>P: SalesOrder 和 order_id
    P->>B: bind_field（支付状态，订单类）
    B->>B: 词表定位 https://example.org/sales#status<br/>确认定义域 Order
    B->>B: mapping 按完整 IRI 唯一匹配 order_status，核对命名图
    B->>B: schema 确认字段存在，string 匹配 xsd:string
    B-->>P: BoundField（SalesOrder.order_status）
    P-->>T: SemanticPlan
    T->>A: 检查节点、过滤键、O001 和请求字段
    break 初次授权被拒
        A-->>T: QUERY_ACCESS_DENIED，结束查询
    end
    A-->>T: 请求级 QueryDecision
    T->>C: compile_order_query（SemanticPlan）
    C-->>T: ControlledPlan，返回列含自动补入的 order_id
    T->>A: 用同一决策检查全部 columns
    break 最终列未全部获准
        A-->>T: QUERY_ACCESS_DENIED，零业务读取
    end
    A-->>T: 全部返回列获准
    T->>E: 用本次快照绑定执行器，传入计划、截止时刻及 ticket
    E->>E: 对照预期报告和当前绑定<br/>核对两份证明
    break 绑定不一致或证明失效
        E-->>T: TARGET_UNAVAILABLE，零业务读取
    end
    E->>N: 只读事务，orderId=O001，probeLimit=2
    N-->>E: 探测行
    E->>E: 复查绑定和证明，校验行完整性
    E-->>T: order_id=O001，order_status=PAID
```

### F1 活动图 · 首单结果与终止条件

```mermaid
flowchart TD
    Start((开始)) --> Gate{"身份和域准入通过？"}
    Gate -->|否| Deny["认证失败或域不可见"]
    Gate -->|是| Model{"发布、映射和在线声明有效？"}
    Model -->|否| Fail["服务不可用"]
    Model -->|是| Plan["绑定订单号与支付状态"]
    Plan --> Grant{"初次授权通过？"}
    Grant -->|否| Refuse["QUERY_ACCESS_DENIED"]
    Grant -->|是| Compile["编译语句并补入业务键"]
    Compile --> Columns{"最终列全部获准？"}
    Columns -->|否| Refuse
    Columns -->|是| Match{"编译与执行绑定一致且证明有效？"}
    Match -->|否| Fail
    Match -->|是| Read["限时只读，最多探测两行"]
    Read --> Check{"期限、绑定与证明复核通过？"}
    Check -->|否| Drop["丢弃结果并报告对应错误"]
    Check -->|是| Rows{"原始行检查"}
    Rows -->|零行| Empty["EMPTY"]
    Rows -->|一行且有效| OK["OK"]
    Rows -->|重复键或异常值| Bad["QUERY_INCOMPLETE"]
    Deny & Fail & Refuse & Drop & Empty & OK & Bad --> Done((结束))
```

所有终止路径保留关联号，禁止其他引擎补答。图中的交付复核针对期限、图绑定和只读证明。在途业务撤权由 VS02B 单独验收。

## Decisions

### A1 独立入口与可信传输（U1、C1、S1）

- [原生查询工具](../../../packages/mcp-server/src/coa_mcp/tools/execution.py)已接受客户端依赖，但[原生客户端](../../../packages/mcp-server/src/coa_mcp/clients/context_manager.py)根据 ARN 构造 AgentCore URL。复用 `execute_query` 的参数转换和错误契约，按其所需的 `invoke` 接口注入本地 HTTP 客户端。若具体客户端类型阻碍静态检查，将该参数的类型收窄为只含现有 invoke 签名的结构协议，用原生及本地客户端做兼容测试。保留调用参数、返回信封及原生客户端构造方式。
- 在本地 HTTP 启动配置中显式开启订单工具，默认仅发现。启用后仅接受标准模式、固定 Tier 2、`nl_to_cypher` 且执行的请求。通过已有开关和目标版本核对能力，关闭或版本不符时返回 STRATEGY_UNAVAILABLE。工具参数不得指定身份、角色、目标图或请求号。
- 复用 guard 对访问令牌、主体绑定和域限制的判断。授权组件按公开 UUID 检查 Cedar query；发现使用 viewOntology。[本地调用上下文](../../../packages/mcp-server/src/coa_mcp/local_http/guard.py)只携带身份与关联号。通过限于本次请求的转发适配器从受保护请求获取认证头，仅发往受信回环 Serve 端点，禁用重定向。保持令牌与 profile、工具参数、日志及缓存隔离。
- 六种原生角色无法单独表达目标域的发现权限。本地授权模块按显式开关加载随包分发的 `ontology-viewer` Cedar 策略，复用角色表、授权表、策略摘要核验及现有求值器。管理员通过本地 CLI 安装模板并按域授权。
- 两端独立验证同一受保护 API 的签发方、令牌用途、受众、客户端和有效期，按相同绑定源将 issuer 和 sub 解析为稳定 user_id。Serve 复核域准入并重建可信 profile。两端比较受信主体绑定标识，发生重绑定或不一致时停止。请求体中的身份不授予权限。
- `coa-mcp` 已依赖 `coa-serve`。由独立本地启动模块装配共享身份与授权服务，并向 Serve 注入已验证的上下文。若需共享实现，提取最小公共依赖、保留已有导入路径，禁止 Serve 反向导入 MCP。审查包依赖图和两端独立启动结果。[入口规格](specs/local-http-mcp/spec.md)

### A2 在本地装配已有策略（C1、S2）

[原生入口](../../../packages/context-manager/src/coa_serve/main.py)在初始化阶段构造云客户端，单改端点不能满足无云服务启动的要求。通过独立本地启动模块装配 Orchestrator 和 StructuredQueryTier，向现有策略列表注入唯一 CypherStrategy。对编排器必需而显式路径不会调用的依赖采用延迟构造，测试中断言调用次数为零。复用显式分派、策略结果和终止语义。原生入口、处理器及默认路由无需识别本地运行模式。

配置提供域到图源的选择、模型目录、图注册表及受控规则文件位置。ModelReader 以请求获准的 UUID 解析当前部署。词表、物理字段、发布与图代次均来自经核验的制品或激活记录。下表只用于验收，兼容映射变更须同步发布、核验激活并更新授权。

| S2 样例来源 | 验收值 |
| --- | --- |
| 激活记录与域配置 | retail / B / s2-neo4j |
| 词表与映射 | 订单 → SalesOrder，支付状态 → order_status |
| 版本化规则 | 真实主体，query，允许按 order_id 过滤，订单集合 {O001}，可读 {order_id, order_status} |
| 预期结果 | 一行 O001、PAID，不含金额 |

### A3 让授权组件保管规则快照（C2、S3）

现有 [GrantedAuthorization](../../../packages/context-manager/src/coa_serve/tier2/cypher/authorization.py) 只保留批准范围标识、修订号和摘要。为授权组件增加请求级决策接口，复用已有规则选择与范围校验，兼容原有 authorize 调用者。首次检查取主体、域、图源匹配的最高 revision 并核对有效期。QueryDecision 封装此规则，向策略暴露 `require_readable(columns)` 与脱敏摘要，原始规则留在授权组件内。

先校验 SemanticPlan 中的节点、过滤键、订单号与请求字段，编译后用同一决策校验 ControlledPlan.columns。这样同时覆盖自动补入的键和后续新增投影列。缺少有效授权时整单拒绝。规则源损坏或不可用时按服务故障终止，禁止沿用旧授权。VS02B 可通过现有 ExecutionTicket.authorize 回调重新取得最新决策。[执行授权规格](specs/neo4j-query-execution/spec.md)

### A4 固定执行目标并控制时限（C1、S3、F1）

- [只读协议](../../../packages/context-manager/src/coa_serve/tier2/cypher/executor.py)接收计划、截止时刻与 ticket，[正式执行器](../../../packages/context-manager/src/coa_serve/tier2/cypher/verified_executor.py)额外需要域和图源。为策略注入请求级工厂，将本次 EffectiveModel 的目标标识绑定到 BoundNeo4jExecutor。保留既有固定执行器注入方式、只读协议和隔离执行器签名，正式部署拒绝临时测试证明。
- 在正式执行器内部增加接收预期绑定的受控入口，原有调用与新入口共用读取逻辑。将预期报告摘要及版本标识与执行器实际解析并用于本次事务的记录逐项比较，再核对激活和查询证明。仅在外围另查一次会留下两次解析之间的切换窗口。正式服务路径必须提供预期绑定，交付前继续复查记录和证明。请求之间不得共享可变的当前目标。
- 跨进程只传递扣除已耗时的剩余预算。Serve 将其转换成本进程单调时钟的绝对截止时刻；读模型与执行器按绝对时刻检查，各 I/O 边界重新计算剩余秒数。避免将 remaining_s() 当作截止时刻，或把不同进程的单调时钟作比较。入口同时限制等待时长。
- 锁定版驱动 6.4.1 拒绝 session 参数 default_transaction_timeout。连接和获取连接均受剩余预算限制，通过驱动支持的事务超时机制约束读事务，例如给 execute_read 的工作函数配置 unit_of_work(timeout=...)。禁止自动重试延长本次预算。实测成功、耗尽、取消及资源释放，避免仅使用接受任意参数的替身。
- 成功记录实际策略、版本、图源、行数及耗时。拒绝记录阶段与原因。以独立业务语句计数判定零读取，分开统计 Fuseki ASK 和数据库身份探测。日志与取证材料剔除凭据、完整声明、原始参数、授权清单和连接信息。
- ExecutionTicket 传递请求号、授权摘要和取消信号。失败时按[策略规格](specs/tier2-cypher-strategy/spec.md)保留终止类型，不向用户返回内部语句或凭据。

### 视图与验收的对应关系

| 设计视图 | 对应规格 | 实施与验收任务 |
| --- | --- | --- |
| U1、S1 用例与身份传递 | [本地 HTTP MCP](specs/local-http-mcp/spec.md) | 1.1–1.4、5.1–5.3 |
| C1 装配与接口兼容 | [Tier 2 策略](specs/tier2-cypher-strategy/spec.md) | 4.1–4.2、5.3–5.4 |
| C2、S2 模型及绑定 | [查询目标](specs/neo4j-query-execution/spec.md) | 2.1–2.3、4.2、4.5 |
| S3、F1 授权、执行和终止 | [Neo4j 执行](specs/neo4j-query-execution/spec.md) | 3.1–3.2、4.2–4.4、5.1–5.2 |

任务 5.5 统一核对七张图与各项验收记录，尤其检查拒绝分支是否在业务读取前终止。

## Risks / Trade-offs

- **本地令牌受众与 Serve 配置不匹配** → 联调先验证两端登录主体一致及错误受众被拒；缺少获准受众时保留关闭状态。
- **独立只读账号或激活证明尚未就绪** → 先完成受控测试，记录缺失的环境条件；正式验收必须使用真实绑定及独立账号。
- **固定订单键的授权被误当成字段授权** → 分别验证订单越界、金额越权和隐式键越权，观察拒绝发生在读取前。

## Migration Plan

1. 准备可复核的 S2 快照、正式激活报告、两端 OIDC 配置及最小规则，先启动独立本地 Serve 检查版本和能力开关。
2. 显式启用本地 HTTP 查询，按[验收矩阵](../../../docs/architecture/authorization/implementation/first-order-query/vs02a-first-order.md)执行正反例，留存脱敏请求号与真实执行证据。
3. 回退时先停止本地查询转发，恢复仅发现模式，再关闭本地 Serve Cypher 能力并移除扩展配置。复测发现、原生路由和关闭扩展时的依赖隔离。
