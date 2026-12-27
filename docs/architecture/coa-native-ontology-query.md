# 原生 COA v0.4.0 的本体驱动查询

**技术说明 · 2026-12-17**　代码基线为 AWS Context Ontology Accelerator v0.4.0，提交 `9318d98a`。本文面向需要选择 MCP 工具、理解查询计划或排查结果差异的开发者与分析师。

同一句“供应商 X 关联哪些订单”，可以用来**查看本体关系、预览 SPARQL，或查询实际订单**。前两种操作分别回答“模型如何表达”和“系统如何理解”。只有第三种操作读取业务实例，才能给出订单号。

**快速定位**　[工具选择](#tools) · [原生架构](#architecture) · [自动路由](#query-routing) · [六个场景](#cases) · [策略对照](#strategies) · [NLU 源码](#nlu) · [Neo4j 扩展边界](#extension)

<a id="tools"></a>

## 1　从用户问题选择 MCP 工具

外部 Agent 负责理解整体任务、澄清歧义和选择工具。它可以直接组织指标调用，也可以把一个完整子问题交给 `query`，由 COA 的 Context Manager 规划这次查询。分析师在两种情况下都可以用自然语言提问。

| 用户想知道什么 | Agent 调用 | 可以据此判断什么 |
|---|---|---|
| [① 订单有哪些属性？](#schema) | `describe_schema` | 已发布的类、属性和数据源信息 |
| [② 订单如何关联到供应商？](#traverse) | `graph_traversal` | 从指定 IRI 出发，语义图中实际可见的实体和关系 |
| [③ 系统准备怎样查供应商 X？](#translate) | `translate_sparql` | 模型生成的 SPARQL 是否表达了正确的路径与约束 |
| [④ 订单存放在关系库，如何按本体查询？](#ontop) | `query` + `ontop` | 经本体和 R2RML 映射重写后，关系库返回哪些订单 |
| [⑤ 各区域已支付多少？](#sql) | `query` + `nl_to_sql` | 按本体检索到的表、字段和关联生成 SQL 并计算 |
| [⑥ 订单已存为 RDF 实例，怎样直接查图？](#rdf) | `query` + `nl_to_sparql` | 已绑定 RDF 数据源上的实例查询结果 |

另外三种常用工具各有明确用途。先用 `get_metric_catalog` 发现可执行对象。若已发布口径能完整表达问题，Agent 可把实体、指标、分组和期间交给 `evaluate_metrics`。需要制度原文时用 `rag_retrieval` 取回文档片段及出处。单据金额仍需通过获准的数据查询或指标计算得出。

参见 [MCP 工具注册](../../packages/mcp-server/src/coa_mcp/server.py)和 [Agent 接入指南](../../external-docs/content/agent-access.md)。

<a id="architecture"></a>

## 2　原生架构与查询边界

**TBox** 定义类、属性和类之间的关系，例如订单可以包含多行明细。**ABox** 表示具体实例及其事实，例如 O001 有两行明细。对 SQL 数据源，Ontop 按映射提供虚拟 RDF 视图，业务记录保留在关系库。对已登记的 RDF 图源，实例三元组由该源保存。

```mermaid
flowchart TB
    U["分析师自然语言问题"] --> A["外部 Agent"]

    subgraph MCP["COA MCP Server"]
        D["describe_schema"]
        Q["query"]
        T["translate_sparql"]
        G["graph_traversal"]
    end

    A --> D
    A --> Q
    A --> T
    A --> G

    Q --> R["Context Manager / Router"]

    R --> T1["Tier 1 指标匹配"]
    R --> T2["Tier 2 本体驱动查询"]
    R --> T3["Tier 3 知识检索与推理"]

    subgraph NLU["本体驱动的自然语言理解"]
        E["问题向量化"]
        V["检索相关本体类"]
        C["组装本体语义上下文"]
        L["LLM 理解问题并生成查询"]
        E --> V --> C --> L
    end

    T2 --> E

    OS[("OpenSearch<br/>本体向量索引")] --> V
    NT[("Neptune RDF<br/>OWL TBox")] --> C

    L --> S1["NL to SQL"]
    L --> S2["NL to SPARQL"]
    L --> S3["NL to SPARQL"]

    S1 --> F["SQL Firewall"]
    S2 --> O["Ontop VKG"]
    O --> F
    S3 --> SF["SPARQL Firewall"]

    F --> DB[("Athena / 关系数据源")]
    SF --> RDF[("Neptune RDF 实例图")]

    D --> NT
    G --> NT
    T --> C

    style T2 fill:#d5f5e3,stroke:#239b56
    style NLU fill:#eef5ff,stroke:#5187bf
    style NT fill:#fff2cc,stroke:#bf9000
    style OS fill:#fff2cc,stroke:#bf9000
```



```mermaid
flowchart TB
    U["分析师提出业务问题"] --> A["外部 Agent 选择 MCP 工具"]
    A --> D["describe_schema"]
    A --> G["graph_traversal"]
    A --> P["translate_sparql"]
    A --> Q["query"]
    D --> DS["读取已发布模型"]
    G --> GS["按 IRI 遍历语义图"]
    P --> PS["组装本体上下文并预览 SPARQL"]
    Q --> CM["Context Manager 按配置路由"]
    CM --> T1["Tier 1 · 匹配已治理指标"]
    CM --> T2["Tier 2 · 本体驱动的结构化查询"]
    CM --> T3["Tier 3 · 检索与推理"]
    V[("OpenSearch 本体索引")] -.-> T2
    T[("Neptune 中的 OWL 本体")] -.-> T2
    T2 --> SQL["nl_to_sql · 生成 SQL"]
    T2 --> VKG["ontop · 生成 SPARQL"]
    T2 --> RDF["nl_to_sparql · 生成 SPARQL"]
    VKG --> O["Ontop 按 R2RML 重写为 SQL"]
    O --> F["SQL 防火墙与授权"]
    SQL --> F
    F --> DB[("Athena 等执行引擎访问关系数据")]
    RDF --> SF["SPARQL 防火墙与授权"]
    SF --> GR[("已绑定的 Neptune RDF 实例图")]
    style T2 fill:#dcf5ec,stroke:#238474
    style T fill:#fff2ce,stroke:#ba9028
    style V fill:#fff2ce,stroke:#ba9028
```

图中实线表示可选的调用路径，虚线标出典型语义上下文来源。三个 Tier 是否参与取决于数据源、配置、问题和指定参数。各 Tier 2 策略按需取得自己的上下文。即使后台完成了本体检索、SPARQL 翻译和 SQL 执行，客户端也可能只发出一次 `query`。

**参数的作用范围**

| 参数 | 控制内容 | 对照实验如何设置 |
|---|---|---|
| `namespaceId` | 已选的授权业务域 | 使用实际部署中可访问的 ID |
| `mode` | 整个问题的处理模式 | `standard` |
| `tierOverride` | 固定解析层级 | `2`，避免已发布指标直接命中或转到其他层 |
| `strategy` | 选择 Tier 2 内的引擎或候补顺序 | 指定单一引擎，记录实际执行轨迹 |
| `execute` | 是否请求执行 | 示例以 `true` 请求查询。仅预览 SPARQL 用专门工具 |

示例均为 MCP 工具的 `arguments`，省略协议外壳和认证。Agent 把 `strategy` 放在工具参数顶层，[MCP 转发层](../../packages/mcp-server/src/coa_mcp/tools/execution.py)负责写入 Context Manager 的 `options.strategy`。调试字段和语义结构受调用者权限限制。

<a id="query-routing"></a>

### 2.1　普通 Agent 如何使用自动路由

**v0.4 基线的约定：Agent 提交业务问题，COA 负责决定查询路径；`tierOverride` 和 `strategy` 是可选控制项。** 例如，普通问数可以只提交业务域和问题，不需要由 Agent 判断底层使用关系库、RDF 图源或哪个 Tier 2 引擎：

```json
{
  "namespaceId": "<获准的业务域>",
  "query": "各区域已支付金额是多少？"
}
```

不固定层级且使用标准执行模式时，MCP 将问题及受信身份上下文交给 Context Manager，按已配置的数据源、授权范围和请求内容路由：

1. **收集路由上下文。** 匹配已治理指标，并按需生成问题向量、检索文档和本体概念。若唯一指标高置信度命中且没有相关文档，可直接进入 Tier 1；否则由路由器进一步判断意图，必要时返回澄清。
2. **选择查询层级。** Tier 1 面向已定义指标；Tier 2 面向本体驱动的结构化查询；Tier 3 面向检索与证据综合。可用层级取决于部署配置和请求，不保证每次都会依次运行三层。
3. **在 Tier 2 内选择策略。** 未指定 `strategy` 时使用部署默认值，基线为 `nl_to_sql_first`；系统按命名空间的数据源类型筛选适用策略，并按顺序尝试。混合数据源的典型顺序和各策略前提见[第 4 节](#strategies)。
4. **返回结果或受控错误。** 业务读取仍受身份、命名空间和数据权限约束；调用方可按权限查看实际执行轨迹。策略选择不是授权凭据，显式指定策略也不授予额外数据访问权。

源码入口为 [MCP query 工具](../../packages/mcp-server/src/coa_mcp/server.py)、[Router](../../packages/context-manager/src/coa_serve/router/route.py) 和 [Tier 2 策略选择](../../packages/context-manager/src/coa_serve/tier2/strategy.py)。以上描述 v0.4 基线中可用的通用路由；实际自托管部署是否装配某一层级、策略和数据源，仍须单独核验。

**高级控制仍会暴露策略名称。** 完整 MCP `query` 保留 `mode`、`tierOverride` 和 `strategy`，供调用方显式控制及核对路径；省略这些参数才由服务端按配置决定。本文第 3 节固定策略是为了分别观察执行过程，并不是要求普通 Agent 为每个问题选择数据库或引擎。生成 SQL、SPARQL 等调试字段受对应查看权限控制。

**当前自托管 Neo4j 扩展的边界。** v0.4 基线不包含 `nl_to_cypher`。后续 VS02A 已在指定环境验证 MCP → Serve → Neo4j 的首单及指定拒绝用例，但当前显式入口要求 `tierOverride=2`、`strategy=nl_to_cypher`，不参与上述自动选择。相关能力识别、自动路由和其他场景不能由首单结果推断已完成；该显式路径遇到授权拒绝或终止错误时不应静默切换引擎。证据见 [VS02A 验收](../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)和[显式查询入口](../../packages/mcp-server/src/coa_mcp/local_http/query.py)。

<a id="cases"></a>

## 3　六个典型场景

场景使用[评审稿中的 S1、S2 合成样本](./v0.4/coa-oss-review.md)。S1 有三位客户和五笔订单，S2 追加订单明细、产品和供应商。产品 A、C 由 X 供应，B 由 Y 供应。O001 同时含 A、C，O003 和 O004 各含 A。O003 已取消。由此可以检验查询是否保留取消单、是否按订单键去重。

为便于对照，统一用 `ex:Order`、`ex:Line` 表示逻辑类，`sales_order`、`order_line` 表示物理表。示例 IRI、命名空间和数据绑定需要替换成部署中的实际值。SQL 与 RDF 场景分别假设已经配置了对应的数据源。

<a id="schema"></a>

### 3.1　典型场景一：发现本体中的业务对象

#### 用户问题

> 系统中有哪些业务对象？订单具有哪些属性？能按客户所在区域分析订单吗？

#### MCP 调用路径

```text
Agent
  └── describe_schema
      └── Data Layer / Schema API
          └── 已发布本体
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "includeProperties": true,
  "maxResults": 100
}
```

假设已发布的销售本体包含以下业务对象。

| Class | DatatypeProperty | ObjectProperty → 目标类 |
|---|---|---|
| Customer 客户 | customerId、region | placed → Order |
| Order 订单 | orderId、amount、status、orderDate | hasLine → Line |
| Line 订单明细 | lineNo | forProduct → Product |
| Product 产品 | productId | suppliedBy → Supplier |
| Supplier 供应商 | supplierId | — |

`describe_schema` 无需调用语言模型或执行业务 SQL。可用 `classFilter` 传完整类 IRI 或 IRI 命名空间前缀缩小范围。

模型中区域属于客户。要按区域汇总，需核对订单到客户的连接、区域字段映射与权限。若使用已发布指标，还需从指标目录确认它支持该维度。可见类名本身不足以证明可计算。

实现入口见 [describe_schema](../../packages/mcp-server/src/coa_mcp/server.py) 和 [discovery.py](../../packages/mcp-server/src/coa_mcp/tools/discovery.py)。

<a id="traverse"></a>

### 3.2　典型场景二：探索订单与供应商的语义关系

#### 用户问题

> 为什么查供应商时需要经过订单明细？

#### MCP 调用路径

```text
Agent
  └── graph_traversal
      └── Context Manager / graphTraverse
          └── GraphTraverser
              └── SPARQL 遍历语义图
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "startUri": "https://example.org/sales#Order",
  "maxDepth": 3,
  "direction": "both",
  "maxResults": 100
}
```

若起点未知，可先用 `describe_schema` 找到类 IRI。下图展示从订单到供应商的业务关系。

```mermaid
flowchart LR
    O["Order 订单"] -->|hasLine| L["Line 明细"]
    L -->|forProduct| P["Product 产品"]
    P -->|suppliedBy| S["Supplier 供应商"]
```

[GraphTraverser](../../packages/context-manager/src/coa_serve/tier3/graph_traverser.py) 沿 RDF 边遍历。若本体用 `rdfs:domain` 和 `rdfs:range` 表示关系，从订单类到明细类可能要经过属性节点，即 `Order ← domain — hasLine — range → Line`。三段业务关系可能对应六条 RDF 边。单次 `maxDepth` 上限为 5，可从已授权的中间 IRI 接续查询。返回结果受深度、数量和权限限制。

该工具能提供“模型里如何连接”的证据。要确认 X 实际关联了哪些订单，需执行 3.4 或 3.6 的实例查询。

<a id="translate"></a>

### 3.3　典型场景三：检查 COA 如何把自然语言翻译成 SPARQL

#### 用户问题

> 供应商 X 关联了哪些订单？不限支付状态，按订单号去重。

#### MCP 调用路径

```text
Agent
  └── translate_sparql
      └── Context Manager / translate
          └── 读取 TBox，组装本体上下文
              └── 生成 SPARQL，校验术语和语法
                  └── 返回预览
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 关联了哪些订单？不限支付状态，按订单号去重。"
}
```

`translate_sparql` 单独调用翻译器。一次预览无法证明完整路由器或向量召回已经运行。

#### 如何检查生成语句是否理解了问题

| 问题片段 | 应有的语义约束 | 常见错误 |
|---|---|---|
| 供应商 X | 样本中 X 是 `ex:Supplier` 的 `ex:supplierId` | 将编号误作名称，或漏掉 X |
| 关联 | 沿订单、明细、产品、供应商逐段匹配 | 凭空生成订单直接指向供应商的属性 |
| 哪些订单 | 投影 `ex:orderId`，按订单标识去重 | O001 随明细出现两次 |
| 不限支付状态 | 保留所有命中订单 | 隐式添加 PAID，漏掉 O003 |

下列 Turtle 片段展示决定关系方向的本体声明。表中规则是人工复核要点，原生系统没有约定返回这一张中间计划表。

```turtle
@prefix ex: <https://example.org/sales#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

ex:hasLine a owl:ObjectProperty ;
    rdfs:domain ex:Order ; rdfs:range ex:Line .
ex:forProduct a owl:ObjectProperty ;
    rdfs:domain ex:Line ; rdfs:range ex:Product .
ex:suppliedBy a owl:ObjectProperty ;
    rdfs:domain ex:Product ; rdfs:range ex:Supplier .
```

一种符合预期的 SPARQL 如下。完整路径需要相关类、属性与关系进入可用上下文。

```sparql
PREFIX ex: <https://example.org/sales#>

SELECT DISTINCT ?orderId
WHERE {
    ?order a ex:Order ;
           ex:orderId ?orderId ;
           ex:hasLine ?line .
    ?line ex:forProduct ?product .
    ?product ex:suppliedBy ?supplier .
    ?supplier ex:supplierId "X" .
}
```

**预览的证据边界。** 可按权限查看 `sparqlQuery`、`confidence` 和 `trace`。v0.4.0 的 [`_handle_translate`](../../packages/context-manager/src/coa_serve/main.py) 没有执行 VKG，明确把 `ontologyVersion` 设为 `null`。如需证明所用版本，应核对部署记录和实际执行轨迹。后续 `query` 会处理自己的自然语言请求，不保证执行刚才预览的同一份文本。

<a id="ontop"></a>

### 3.4　典型场景四：通过 Ontop 在关系库中查订单

#### 用户问题

> 供应商 X 关联了哪些订单？不限支付状态，按订单号去重。

#### MCP 调用路径

```text
Agent
  └── query（Tier 2 · ontop）
      └── Context Manager / OntopStrategy
          └── 结合本体生成并校验 SPARQL
              └── Ontop 按 R2RML 映射重写为 SQL
                  └── SQL 方言适配与授权
                      └── Athena 执行查询
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 关联了哪些订单？不限支付状态，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "ontop",
  "execute": true
}
```

前提是已部署的 OWL 本体及 R2RML 映射已加载进虚拟知识图谱（VKG）。客户端只需发一次 `query`。

#### COA 内部执行过程

```mermaid
sequenceDiagram
    participant A as Agent
    participant M as MCP
    participant C as Context Manager
    participant K as 本体索引与 TBox
    participant L as 语言模型
    participant O as Ontop
    participant D as Athena
    A->>M: query，固定 Tier 2 与 ontop
    M->>C: 问题、身份、业务域和选项
    C->>K: 检索已映射类并读取属性与关系
    K-->>C: 类、谓词与可用关系
    C->>L: 问题与本体上下文
    L-->>C: SPARQL
    C->>C: 校验语法和本体术语
    C->>O: 提交 SPARQL
    O-->>C: 根据本体和 R2RML 重写的 SQL
    C->>C: 目标方言适配与 SQL 授权
    C->>D: 执行获准的 SQL
    D-->>C: 去重订单号
    C-->>M: 结果与执行证据
    M-->>A: 按权限裁剪的响应
```

本体在此参与两次。翻译时，类和属性帮助模型表达“关联”。重写时，Ontop 利用本体和映射把图模式转换成关系操作。以下 SQL 展示等价逻辑，实际生成文本可包含额外别名、类型转换或子查询。

```sql
SELECT DISTINCT o.order_id
FROM sales_order AS o
JOIN order_line AS l ON o.order_id = l.order_id
JOIN product AS p ON p.product_id = l.product_id
JOIN supplier AS s ON p.supplier_id = s.supplier_id
WHERE s.supplier_id = 'X'
ORDER BY o.order_id
```

#### S2 预期结果

| 订单号 | 命中的产品 | 保留原因 |
|---|---|---|
| O001 | A、C | 两行明细按订单号去重 |
| O003 | A | 问题未排除取消单 |
| O004 | A | 产品由 X 供应 |

查询只返回订单号，后两列用于核对。若只有 O001、O004，应检查是否误加支付筛选。实现见 [OntopStrategy](../../packages/context-manager/src/coa_serve/tier2/ontop/strategy.py)。

<a id="sql"></a>

### 3.5　典型场景五：通过本体引导的 SQL 计算区域金额

#### 用户问题

> 按上海时间下单日期，统计 2026 年 1 月各客户区域的已支付整单金额。每单只计一次，金额以分返回。

#### MCP 调用路径

```text
Agent
  └── query（Tier 2 · nl_to_sql）
      └── Context Manager / NLtoSQLStrategy
          └── 从本体定位订单、客户和关联键
              └── 生成 SQL，校验并检查权限
                  └── Athena 按区域汇总
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "按上海时间下单日期，统计 2026 年 1 月各客户区域的已支付整单金额。每单只计一次，金额以分返回。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_sql",
  "execute": true
}
```

#### 本体如何指导 SQL 生成

```mermaid
flowchart TB
    A["query · nl_to_sql"] --> B["从本体索引召回相关类"]
    B --> C["定位订单、客户、区域和金额字段"]
    T["本体中的外键关系"] -.->|按配置扩展| C
    C --> D["组装物理表、字段及业务描述"]
    M["自动路由中未覆盖全部条件的指标定义"] -.->|若有| D
    D --> E["模型生成 SQL"]
    E --> F["SQL 校验与访问控制"]
    F --> G["Athena 执行并返回分组结果"]
```

这条路径直接生成 SQL。本体上下文有助于判断区域来自客户表、金额来自订单表，以及两表按哪个键连接。自动路由时，若已命中指标但仍有未满足的条件，部分路径还会将该指标定义交给 SQL 生成器。上面的固定 Tier 2 请求不要求先命中指标。

```sql
SELECT c.region, SUM(o.amount_cents) AS paid_amount_cents
FROM sales_order AS o
JOIN customer AS c ON o.customer_id = c.customer_id
WHERE o.order_status = 'PAID'
  AND o.order_date >= DATE '2026-01-01'
  AND o.order_date < DATE '2026-02-01'
GROUP BY c.region
```

#### S1 预期结果

| S1 区域 | 已支付订单 | 金额（分） | 展示金额 |
|---|---|---:|---:|
| 华东 | O001、O002 | 30000 | 300 元 |
| 华南 | O004 | 50000 | 500 元 |
| 合计 | 3 笔 | 80000 | 800 元 |

若只有全域总额，需检查分组是否缺失。若总额为 1200 元，需检查 PAID 是否生效。这里用于演示 [NLtoSQLStrategy](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py)，已有明确口径的日常请求也可由 Agent 直接调用指标工具。

<a id="rdf"></a>

### 3.6　典型场景六：直接查询已持久化的 RDF 实例

#### 用户问题

> 直接查询 RDF 实例图，供应商 X 关联了哪些订单？不限支付状态，按订单号去重。

#### MCP 调用路径

```text
Agent
  └── query（Tier 2 · nl_to_sparql）
      └── Context Manager / SparqlStrategy
          └── 检索绑定图源的类，结合本体生成 SPARQL
              └── SPARQL 防火墙
                  └── 在目标 RDF 实例图执行查询
```

#### MCP 请求

```json
{
  "namespaceId": "sales-rdf",
  "query": "供应商 X 关联了哪些订单？不限支付状态，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_sparql",
  "execute": true
}
```

先验证 `RDF_SPARQL` 数据源，并通过上传的本体为相关类指定数据源。这里用独立示例业务域 `sales-rdf` 表示该配置，避免把 SQL 映射与 RDF 绑定混为同一份数据。仅有本体定义无法回答实例问题。

#### S2 预期结果

| 数据源 | 去重后的订单号 |
|---|---|
| RDF 实例图（场景六） | O001、O003、O004 |
| 关系库（场景四） | O001、O003、O004 |

[SparqlStrategy](../../packages/context-manager/src/coa_serve/tier2/sparql/strategy.py) 通过 [SPARQL 防火墙](../../packages/context-manager/src/coa_serve/tier2/sparql/firewall.py) 校验后直接执行 SPARQL，绕开 Ontop 的 SQL 重写步骤。若图源和 3.4 的关系库具有同一批事实、标识与授权范围，预期订单集合相同。若结果不一致，先核对实际数据源、图范围、类与谓词 IRI、实例是否齐备及子类声明，不能假定图存储自动完成全部 OWL 推理。

<a id="strategies"></a>

## 4　三条原生 Tier 2 策略如何选择

| 比较项 | `nl_to_sql` | `ontop` | `nl_to_sparql` |
|---|---|---|---|
| 模型输出 | SQL | SPARQL | SPARQL |
| 本体的主要作用 | 定位物理表、字段和连接 | 提供语义上下文并参与查询重写 | 限定图源可查询的类与谓词 |
| 执行前提 | 可访问的关系源和可用的表字段上下文 | VKG 已加载本体与 R2RML | 已验证的 RDF 图源及本体类绑定 |
| 最终查询语言 | SQL | SQL | SPARQL |
| 执行前检查 | SQL 防火墙 | SPARQL 术语校验、SQL 防火墙 | 本体校验、SPARQL 防火墙 |
| 实例在哪里 | 关系源 | 关系源，提供虚拟 RDF 视图 | RDF 实例图 |

原生 Tier 2 默认策略为 `nl_to_sql_first`。混合业务域按 **直接 SQL → 原生 SPARQL → Ontop** 的次序尝试适用引擎，得到可接受的答案后停止。只有 SQL 源时跳过原生 SPARQL。不同引擎回答同一问题时，默认策略不会自动把图结果和 SQL 结果做跨源连接。

要验证某一条路径，同时固定 `tierOverride=2` 和单一 `strategy`，核对实际引擎与数据源。仅固定层级仍有多个候选引擎。仅设置策略也不能保证自动路由一定进入 Tier 2。规则详见[本地 Serve 指南](../../external-docs/content/serve.md)与 [AWS v0.4.0 原文](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/external-docs/content/serve.md)。

<a id="nlu"></a>

## 5　本体驱动的自然语言理解由哪些组件完成

v0.4.0 将理解问题的工作分散在路由、检索、上下文组装和各策略的生成器中。要定位错误，可以按以下顺序排查。固定策略、翻译预览、直接工具调用的轨迹各有不同。

| 观察到的问题 | 要核对的内容 | 源码入口 |
|---|---|---|
| 问题被当作固定指标，或未进入预期层级 | 意图、已匹配指标、额外条件、澄清与分层 | [Router](../../packages/context-manager/src/coa_serve/router/route.py) · [Orchestrator](../../packages/context-manager/src/coa_serve/orchestrator.py) |
| 未召回供应商或产品 | 业务域、本体索引、概念候选以及后端过滤 | [Concepts](../../packages/context-manager/src/coa_serve/router/concepts.py) · [OpenSearch 客户端](../../packages/context-manager/src/coa_serve/clients/opensearch.py) |
| 订单和供应商都存在，但缺少明细关系 | 已发布类、对象属性、定义域、值域和可用映射 | [TBox 上下文](../../packages/context-manager/src/coa_serve/tier2/ontop/tbox_context.py) · [关系查询](../../packages/context-manager/src/coa_serve/query_utils.py) |
| 译文使用不存在的属性，或条件被遗漏 | 比较原问题与生成的谓词、常量和粒度。语法与术语合法仍需验证业务含义 | [SPARQL 翻译](../../packages/context-manager/src/coa_serve/tier2/ontop/nl_to_sparql.py) · [校验](../../packages/context-manager/src/coa_serve/tier2/ontop/sparql_validator.py) |
| 得到了正确数字却无法说明使用了哪个引擎 | 核查策略顺序、候补逻辑、实际数据源及执行证据 | [StructuredQueryTier](../../packages/context-manager/src/coa_serve/tier2/strategy.py) · [查询路由说明](../../packages/context-manager/docs/query-routing.md) |

<a id="extension"></a>

## 6　面向 v0.7 的扩展建议

以下保留 v0.7 评审时的设计建议。v0.4 基线的 MCP 策略枚举中没有 `nl_to_cypher`，也没有为所有后端规定统一的语义查询计划。后续 VS02A 的指定 Cypher 用例已验收，当前入口仍须显式指定策略；详见[自动路由边界](#query-routing)。

对预先设计、由关系库导入器装载的 Neo4j ABox，可借鉴原生 RDF 策略的图源绑定与权限检查，再增加本体到属性图的映射。先在 Cypher 路径验证显式语义计划，再评估是否让其他后端共享。原有引擎可以继续按各自的生成方式运行。

```mermaid
flowchart TB
    A["外部 Agent 提交子问题"] --> Q["MCP query · 拟新增 nl_to_cypher"]
    Q --> N["识别业务概念、实例与关系路径"]
    T["已授权的 TBox 和本体索引"] --> N
    N --> P["语义计划 · 筛选、粒度、投影"]
    M["已批准的指标口径"] --> P
    P --> C["编译参数化 Cypher 并校验权限"]
    L["Ontology-LPG Mapping"] --> C
    C --> G[("Neo4j ABox")]
    G --> R["返回获准关系或完整的去重键集"]
    P -.-> F["后续评估 SQL 与 SPARQL 共享计划"]
    style P fill:#fff2ce,stroke:#ba9028
    style G fill:#dcf5ec,stroke:#238474
```

在 S2 中，“供应商 X 关联哪些订单”预期有三笔。追加“2026 年 1 月已支付整单金额”后，才排除已取消的 O003。O001 和 O004 合计 600 元。第二问需要获准的混合计划，不能把默认多引擎候补当成混合计算。

进一步阅读 [v0.7 的本体 NLU](./v0.7/coa-oss-system-design.md#s2-nlu)、[Neo4j MCP 契约](./v0.7/coa-oss-system-design.md#mcp-neo4j)及[七个候选切片与开发顺序](./coa-oss-query-slices.md)。本文中的 MCP 请求、译文和结果用于说明机制，尚未在 AWS 或 Neo4j 环境联调。
