# Tier 2 首笔订单查询授权实施计划

目标是让真实用户通过本地 HTTP MCP 显式选择 Tier 2 的 `nl_to_cypher`，经正常启动的 Serve 从 Neo4j 读取 O001 状态，并使订单、字段及撤权规则贯穿结果交付。本文与两个切片均为待实施计划。

现有 VS02 已在隔离合成图读回 O001，但使用进程内传输、固定测试主体和本地执行器。HTTP MCP 已验收的本地工具是本体发现。首单实施应延续原生语义，分别检查发现动作 `viewOntology` 和查询动作 `query`。[VS02 验收记录](../../../../openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/m2-acceptance.md) · [本地 HTTP MCP 验收记录](../vs-mcp-01-acceptance-report.md) · [授权计划](../coa-oss-authorization-plan.md)

| 顺序 | 切片与交付边界 | 签收证据 |
| --- | --- | --- |
| 1 | [VS02A 按授权查询首笔订单](vs02a-first-order.md)。用请求开始时的有效授权决定域、订单和返回列。 | 真实服务返回 PAID；同一入口的域、订单及字段拒绝可核查。 |
| 2 | [VS02B 在途撤权阻止结果交付](vs02b-revocation.md)。沿用 A 的服务与规则源，处理查询开始后订单或字段读取权发生变化。 | 读后撤权返回拒绝，复核与终止可按原请求号追溯。 |

实施时按切片分别建立 OpenSpec change。A 完成验收、归档并同步主规格后再实施 B。A 可单独演示首单；A 与 B 均验收后签收完整权限目标。单跳、多跳和聚合查询沿用[查询路线图](../../coa-oss-query-slices.md)另行排期。

## 首单查询如何从本体和 mapping 生成 Cypher

以 S2 发布 B 的“订单 O001 的支付状态是什么？”为例，以下是 VS02A 要接入正常服务的已有查询逻辑。

### 用例图 · 首单权限范围

分析师发起查询，管理员维护服务端读取规则。两个切片共用同一条查询入口；VS02B 增加从获准读取到结果交付之间的撤权场景。

```mermaid
flowchart LR
    Analyst["分析师"]
    Admin["授权管理员"]
    subgraph Boundary["Tier 2 首单查询服务"]
        Query(["VS02A 查询指定订单的支付状态"])
        Grant(["检查域、订单范围及返回字段"])
        Delivery(["VS02B 在途撤权后阻止交付"])
    end
    Analyst --- Query
    Analyst --- Delivery
    Admin --- Delivery
    Query -.->|«include»| Grant
    Delivery -.->|«extend» 交付前撤权| Query
```

### 类图 · 模型、语义计划与执行计划

以 COA v0.4.0（`9318d98a`）为原生基线，**三个核心数据类都是 Neo4j 查询切片新增的**。以 O001 为例，`EffectiveModel` 回答“这次查询依据哪套已核验的模型”，`SemanticPlan` 表达“按订单键查 O001，读取支付状态”，`ControlledPlan` 给执行器提供“运行哪条 Cypher、绑定哪些值、预期哪些列”。原生 COA 提供接入这条链路的 Tier 2 策略协议、上下文和结果类型。

| 来源 | 类或协议 | 在首单查询中的职责 |
| --- | --- | --- |
| COA 原生，复用 | `StructuredQueryStrategy`、`StrategyContext`、`StrategyResult` | 定义策略的调用契约、传入的请求上下文和返回的统一结果。Cypher 接入后沿用这套边界。[策略协议](../../../../packages/context-manager/src/coa_serve/tier2/strategy.py) |
| COA 原生，已扩展 | `StrategyOption`、`StructuredQueryTier` | 原有枚举增加 `nl_to_cypher`；原有调度器增加显式选择 Cypher 的派发逻辑。[Tier 2 调度](../../../../packages/context-manager/src/coa_serve/tier2/strategy.py) |
| 基于 COA 协议新增的实现 | `CypherStrategy` | 按原生策略协议提供 `resolve`，协调读取模型、规划、授权、编译和执行，再组装 `StrategyResult`。[策略实现](../../../../packages/context-manager/src/coa_serve/tier2/cypher/strategy.py) |
| LPG 扩展新增，查询侧复用 | `GraphSchema`、`OntologyMapping` | 前者描述物理标签、键和字段类型；后者记录标签、字段及关系对应的本体 IRI。两者随发布版本核验。[模型契约](../../../../libs/model-runtime/src/coa_model_runtime/lpg.py) |
| Cypher 查询新增 | `ModelReader`、`EffectiveModel` | 前者解析当前部署并核验模型，后者保存核验后的发布、图源、代次、schema、mapping 和词表，供一次查询一致地使用。[模型读取与快照](../../../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py) |
| Cypher 查询新增 | `TermBinder`、`BoundClass`、`BoundField` | 绑定器将业务词解析到完整 IRI 和物理结构。两个值对象分别保存已绑定的类（如 `Order → SalesOrder`）及字段（如 `status → order_status`，含类型和单位）。[术语绑定](../../../../packages/context-manager/src/coa_serve/tier2/cypher/terms.py) |
| Cypher 查询新增 | `SemanticPlan` | 保存已绑定的订单类、键字段、订单号及投影字段。函数 `plan_order_question` 从问句产生此计划。[规划器](../../../../packages/context-manager/src/coa_serve/tier2/cypher/planner.py) |
| Cypher 查询新增 | `ControlledPlan`、`ReadOnlyGraphExecutor` | 函数 `compile_order_query` 将语义计划转换为受控语句、参数和最终列；`ControlledPlan` 创建时检查结构，执行器协议接收该计划并返回业务行。[编译函数](../../../../packages/context-manager/src/coa_serve/tier2/cypher/compiler.py) · [计划与执行协议](../../../../packages/context-manager/src/coa_serve/tier2/cypher/executor.py) |

**图例**　🟦 COA 原生复用　🟨 基于 COA 扩展（含原生类的改动及按原生协议新增的策略）　🟩 Neo4j 查询新增能力（含查询侧复用的 LPG 模型契约）。

```mermaid
flowchart TB
    StructuredQueryStrategy["StructuredQueryStrategy"]
    StrategyContext["StrategyContext"]
    StrategyResult["StrategyResult"]
    StructuredQueryTier["StructuredQueryTier"]
    StrategyOption["StrategyOption"]
    CypherStrategy["CypherStrategy<br/>resolve()"]
    ModelReader["ModelReader"]
    EffectiveModel["EffectiveModel<br/>──────<br/>domain<br/>release<br/>graph_source<br/>lexicon"]
    GraphSchema["GraphSchema"]
    OntologyMapping["OntologyMapping"]
    TermBinder["TermBinder"]
    BoundClass["BoundClass"]
    BoundField["BoundField"]
    SemanticPlan["SemanticPlan<br/>──────<br/>order_id<br/>order_class<br/>key<br/>projection"]
    ControlledPlan["ControlledPlan<br/>──────<br/>statement<br/>parameters<br/>columns"]
    ReadOnlyGraphExecutor["ReadOnlyGraphExecutor"]

    StructuredQueryTier -->|调度| StructuredQueryStrategy
    StructuredQueryTier -.->|选择策略| StrategyOption
    CypherStrategy -.->|遵循协议| StructuredQueryStrategy
    CypherStrategy -.->|读取上下文| StrategyContext
    CypherStrategy -.->|返回结果| StrategyResult
    CypherStrategy -->|读取快照| ModelReader
    CypherStrategy -->|委托执行| ReadOnlyGraphExecutor
    ModelReader -.->|读取并核验| EffectiveModel
    EffectiveModel -->|mapping| OntologyMapping
    EffectiveModel -->|schema| GraphSchema
    TermBinder -->|按词表和映射绑定| EffectiveModel
    TermBinder -.->|解析订单类| BoundClass
    TermBinder -.->|解析键和投影字段| BoundField
    SemanticPlan -->|order_class| BoundClass
    SemanticPlan -->|key 与 projection| BoundField
    SemanticPlan -.->|经 compile_order_query 转换| ControlledPlan
    ReadOnlyGraphExecutor -.->|执行| ControlledPlan

    classDef native fill:#DBEAFE,stroke:#2563EB,color:#172033
    classDef extension fill:#FEF3C7,stroke:#B45309,color:#172033
    classDef neo fill:#DCFCE7,stroke:#15803D,color:#172033
    class StructuredQueryStrategy,StrategyContext,StrategyResult native
    class StructuredQueryTier,StrategyOption,CypherStrategy extension
    class ModelReader,EffectiveModel,GraphSchema,OntologyMapping,TermBinder,BoundClass,BoundField,SemanticPlan,ControlledPlan,ReadOnlyGraphExecutor neo
```

### 序列图 · VS02A 查询调用与返回

```mermaid
sequenceDiagram
    participant M as HTTP MCP
    participant T as Serve / CypherStrategy
    participant R as ModelReader
    participant D as 控制库 control.sqlite3
    participant S as 本地发布文件 LocalArtifacts
    participant F as Fuseki
    participant P as 规划器
    participant B as TermBinder
    participant A as 查询授权
    participant C as Cypher 编译器
    participant E as 只读执行器
    participant N as Neo4j

    M->>M: 验证身份及目标域的 query 权限
    M->>T: 订单 O001 的支付状态是什么？（显式 Tier 2）
    T->>R: 按 namespace UUID 读取有效模型
    R->>D: 解析 namespace UUID 为 retail，按服务端配置的 s2-neo4j 查询激活记录
    D-->>R: 核验报告（发布 B、部署序号、清单摘要）
    R->>S: 每次请求核验 retail 发布 B 的文件与清单
    S-->>R: 清单摘要及 releaseArtifacts 条目
    R->>R: 比对报告摘要，按域、源、发布、部署序号及摘要查快照缓存
    alt 快照未命中
        R->>S: 按清单条目的 path 从状态目录 ontologies/retail 下读取文件
        S-->>R: lpg-schema.json、lpg-mapping.json、query-lexicon.json
        R->>S: 读取发布引用的本体修订 ontology.ttl
        R->>R: 校验 schema、mapping 及词表作用域
        R->>D: 读取当前部署的 Fuseki 只读端点
        D-->>R: read_endpoint
        R->>R: 将模型及端点存入快照缓存
    else 快照命中
        R->>R: 复用已解析的模型及端点
    end
    Note over R,F: 两条路径均在此核验在线声明，通过后才向规划器提供模型
    loop 快照词表中的每个声明，遇错即停
        R->>F: 向 read_endpoint 发送 SPARQL ASK，限定词条的命名图
        F-->>R: 该类或属性的声明是否匹配
    end
    break 声明核验失败
        R-->>T: 模型不可用
        T-->>M: 终止，无业务行
    end
    R-->>T: 有效模型快照
    T->>B: 用有效模型快照创建 TermBinder
    T->>P: plan_order_question（问句、TermBinder、澄清选项）
    P->>B: terms()
    B-->>P: 当前发布的业务词表
    P->>P: 提取 O001，识别类词“订单”和属性词“支付状态”
    P->>B: bind_class（订单）
    B-->>P: BoundClass：Order 对应节点标签 SalesOrder
    P->>B: bind_key（订单类）
    B-->>P: 业务键 order_id
    P->>B: bind_field（支付状态，订单类）
    B->>B: 词表：取得 https://example.org/sales#status<br/>核对词条种类为属性，定义域为 Order
    B->>B: mapping：在 SalesOrder 的字段中按完整 IRI 查找<br/>唯一匹配 order_status，核对命名图一致
    B->>B: schema：确认 SalesOrder.order_status 存在<br/>字段类型 string 与词条值域 xsd:string 一致
    B-->>P: BoundField：SalesOrder.order_status，类型 string
    P-->>T: SemanticPlan：按 SalesOrder.order_id 查 O001，读取 order_status
    T->>A: 检查主体、图源、订单范围、过滤键及请求字段
    A-->>T: 授权决定
    alt 获准
        T->>C: compile_order_query（SemanticPlan）
        C->>C: 生成单节点等值查询，将业务键 order_id 加入返回列
        C-->>T: ControlledPlan：Cypher 语句、绑定参数、最终返回列
        Note over T,A: VS02A 待补：执行前校验全部返回列
        T->>E: 执行受控计划（orderId=O001，probeLimit=2）
        E->>N: 只读事务执行 Cypher
        N-->>E: 一行订单数据
        E-->>T: 经执行器校验的行
        T-->>M: order_id=O001，order_status=PAID
    else 拒绝
        T-->>M: QUERY_ACCESS_DENIED，无业务行
    end
```

### 活动图 · 首单授权与结果交付

图中画出两个切片均完成后的验收路径。域准入、初次授权及最终列检查属于 VS02A；读取后按最新规则复核属于 VS02B。

```mermaid
flowchart TD
    Start((开始)) --> Domain{"域级 query 获准？"}
    Domain -->|否| DenyDomain["拒绝域访问"]
    Domain -->|是| Verify["解析发布和图源，核验映射与在线本体声明"]
    Verify --> Valid{"模型有效？"}
    Valid -->|否| Unavailable["报告模型不可用"]
    Valid -->|是| Plan["绑定订单号和支付状态，形成语义计划"]
    Plan --> Grant{"订单及请求字段获准？"}
    Grant -->|否| Deny["拒绝查询，零业务行"]
    Grant -->|是| Compile["编译 Cypher，将业务键加入返回列"]
    Compile --> Columns{"最终返回列全部获准？"}
    Columns -->|否| Deny
    Columns -->|是| Read["只读查询 Neo4j，最多探测两行"]
    Read --> Current{"交付前最新授权仍有效？"}
    Current -->|否| Discard["丢弃已读结果，返回权限拒绝"]
    Current -->|是| Rows{"探测结果"}
    Rows -->|零行| Empty["返回 EMPTY"]
    Rows -->|一行且有效| OK["返回订单键及支付状态"]
    Rows -->|重复键或数据异常| Invalid["报告结果不完整"]
    Discard --> Done((结束))
    DenyDomain --> Done
    Unavailable --> Done
    Deny --> Done
    Empty --> Done
    OK --> Done
    Invalid --> Done
```

### 实现对照与 Cypher 示例

1. **确定发布和图源。** `ModelReader` 在控制库中把 namespace UUID 解析为 `retail`，按服务端配置选择 `s2-neo4j`，取得激活记录，核验发布清单。随后读取同一发布的中文词表、LPG mapping 和 LPG schema。[模型读取器](../../../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)
2. **核验本体声明。** 装配模型快照时，`validate_mapping()` 读取发布所引用修订的 `ontology.ttl`，核对 mapping 指向的命名图、类、属性及其定义域和值域。每次请求还会向当前部署的 Fuseki 只读端点发出 SPARQL `ASK`，确认词表声明仍在指定命名图中。例如，在 `https://coa.local/retail/sales` 中，支付状态应为订单类的字符串属性。这一步返回布尔值。[发布修订核验](../../../../libs/model-runtime/src/coa_model_runtime/lpg.py) · [在线声明核验](../../../../packages/context-manager/src/coa_serve/tier2/cypher/online_check.py)
3. **绑定业务词与物理字段。** 规划器从问句提取 `O001`。词表把“订单”和“支付状态”分别解析为 `https://example.org/sales#Order`、`https://example.org/sales#status`。绑定器用完整 IRI 在 mapping 中找到唯一的节点标签 `SalesOrder` 和字段 `order_status`，再按 schema 确定业务键 `order_id` 并核对键的映射。得到的计划是按一个订单号等值过滤，读取支付状态。[词表](../../../../deploy/vs01/s2/query-lexicon.json) · [mapping](../../../../deploy/vs01/s2/lpg-mapping.json) · [schema](../../../../deploy/vs01/s2/lpg-schema.json) · [术语绑定器](../../../../packages/context-manager/src/coa_serve/tier2/cypher/terms.py)
4. **授权、编译并查询业务值。** 当前策略先校验主体对节点、过滤键、订单号及请求字段的权限。编译器再从绑定结果生成参数化 Cypher，并自动将业务键加入返回列。VS02A 的 A3 要把这个自动附加列也纳入读取前的权限检查。Neo4j 执行以下查询后，S2 中 O001 的支付状态为 `PAID`。[策略调用顺序](../../../../packages/context-manager/src/coa_serve/tier2/cypher/strategy.py) · [编译器](../../../../packages/context-manager/src/coa_serve/tier2/cypher/compiler.py)

```cypher
MATCH (o:SalesOrder)
WHERE o.order_id = $orderId
RETURN o.order_id AS order_id, o.order_status AS order_status
LIMIT $probeLimit
```

驱动参数为 `{"orderId": "O001", "probeLimit": 2}`。上限取 2 用于探测重复业务键；获准查询命中两行时应报告结果不完整。
