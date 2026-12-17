# COA 本体查询垂直切片与开发优先级

**第一阶段目标**　让分析师通过现有 MCP `query` 提问，由 COA Tier 2 根据业务本体和属性图映射生成受控 Cypher，在 Neo4j 中执行结构化查询，返回可复核的结果。

**状态**　开发与验收计划，尚未联调。原生基线为 [COA v0.4.0（9318d98a）](./coa-native-ontology-query.md#strategies)。`LPG_CYPHER`、`nl_to_cypher` 和 `CypherStrategy` 均为拟新增能力。示例使用[评审稿的 S1、S2 合成样本](./v0.4/coa-oss-review.md)，数字为验收预期。

## 1　第一阶段交付顺序

**P0 用显式策略验证 Neo4j 能独立回答结构化问题。** VS02 首次打通自然语言到真实图查询的全链路。VS04 复用原计划 VS02 的供应商问题，VS05 再验证整单聚合。**P1 完善消歧、解释和自动选择引擎。** 基础语义绑定、授权、审计和失败处理从 P0 开始。

| 顺序 | 优先级 | 分析师可验收的切片 | MCP 入口 | 验收重点 |
|---|---|---|---|---|
| [VS01](#vs01) | P0 | 发现本体与 Neo4j 数据模型 | `describe_schema` | 核对已部署本体、图结构与映射 |
| [VS02](#vs02) | P0 | 查询一笔订单的属性 | `query` · 显式 Cypher | O001 已支付，金额 100 元 |
| [VS03](#vs03) | P0 | 查询客户的订单 | 同上 | C001 有三笔订单，含取消单 |
| [VS04](#vs04) | P0 | 查询供应商关联的订单 | 同上 | 三跳关联，四条路径去重为三笔订单 |
| [VS05](#vs05) | P0 | 过滤并汇总已支付整单金额 | 同上 | Neo4j 独立算出两笔，合计 600 元 |
| [VS06](#vs06) | P1 | 理解同义词并澄清歧义 | 同上 | 同义问题等价，口径不明确时先澄清 |
| [VS07](#vs07) | P1 | 解释查询与执行证据 | `query` · 授权调试 | 从业务概念追溯到实际执行 |
| [VS08](#vs08) | P1 | 由 Tier 2 选择查询引擎 | `query` · 省略策略 | 依据授权、映射与路由配置选择后端 |

<a id="vs00"></a>

### VS00　临时补丁跟踪

[VS00-AUTH-01](../../openspec/changes/vs00-local-schema-patch/design.md) 允许本机在关闭认证后用合成 JSON 测试 `describe_schema`。VS00 独立跟踪启用条件与[移除任务](../../openspec/changes/vs00-local-schema-patch/tasks.md)，不改变八个业务切片的顺序。VS01 验收仍须从真实部署的本体读回数据。正式本地发现入口通过验收后移除补丁。

### Tier 2 接入位置

```mermaid
flowchart TB
    A["外部 Agent"] --> M["MCP query"] --> C["Context Manager"]
    C --> T["Tier 2 · StructuredQueryTier"]
    T --> SQL["NLtoSQLStrategy"] --> DB["关系数据库"]
    T --> ON["OntopStrategy"] --> VKG["Ontop → SQL"] --> DB
    T --> SP["SparqlStrategy"] --> RDF["RDF 实例图"]
    T --> CY["CypherStrategy · 拟新增"]
    CY --> N["本体语义理解与路径选择"]
    O["已发布 TBox"] -.-> N
    N --> P["Ontology-LPG Mapping"]
    L["已审核 LPG Schema"] -.-> P
    P --> G["生成参数化 Cypher，校验并授权"]
    G -->|只读| NE["Neo4j · ABox"]
    DB -.-> I["已有导入器"] -.->|按批次导入| NE
    style CY fill:#dcfce7,stroke:#16a34a
    style N fill:#dcfce7,stroke:#16a34a
    style P fill:#dcfce7,stroke:#16a34a
    style G fill:#dcfce7,stroke:#16a34a
    style NE fill:#dbeafe,stroke:#2563eb
```

实线表示查询路径，虚线表示模型依赖或离线导入。外部 Agent 负责业务任务规划，COA 负责一次查询的语义理解、策略执行与结果返回。图数据由已有导入器从关系库装载，查询不依赖文本抽取、向量检索、RDF 实例副本或 Tier 3。

### 与 v0.7 的衔接

| 事项 | 本阶段安排 |
|---|---|
| 数据模型 | 沿用 [v0.7 的标签、键与关系](./v0.7/coa-oss-system-design.md#lpg-schema)。为 VS02、VS05 **新增**订单金额和下单日期的图属性、导入规则、授权及本体映射。原 S2 图不保证具备这两个属性 |
| 编译范围 | 在[定长路径、等值过滤、去重投影](./v0.7/coa-oss-system-design.md#cypher-generation)之上，为 VS05 增加获准的日期范围、计数、求和和分组。未审核的操作继续拒绝 |
| 计算职责 | VS05 验收同一快照的临时分析。原 [CQ-38](./v0.7/coa-oss-system-design.md#s2-check) 由 Neo4j 交付订单键集、指标服务计算正式指标，留待后续独立验收。两条路径即便答案相同，执行证据也须分开 |
| 路由 | P0 固定 Tier 2 和 Cypher，保留现有默认策略。VS08 才在已启用的业务域验证自动选择。开关关闭时原生路径应照常工作 |

## 2　八个切片如何演示和验收

以下 JSON 是 MCP 工具参数，`sales` 代表已选且获准的示例业务域。VS02–VS07 使用 `mode="standard"`、`tierOverride=2`、`strategy="nl_to_cypher"`。所有 Cypher 均为服务端编译示例，客户端只提交问题。正式验收使用真实自然语言请求，固定语句回放仅用于定位故障。

<a id="vs01"></a>

### VS01　发现本体与 Neo4j 数据模型 · P0

#### 用户问题

> 系统中有哪些业务对象？订单有哪些属性？订单与客户如何关联？

#### MCP 调用路径

```text
Agent
  └── describe_schema
        └── Data Layer / Schema API
              └── 已部署的销售本体
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "includeProperties": true,
  "maxResults": 100
}
```

#### 本体与图模型核对

分析师查看获准的类和属性。验收人员另行对照[本体与 LPG 映射制品](./v0.7/coa-oss-system-design.md#lpg-mapping)和导入批次。下表展示核对结果，不要求 `describe_schema` 暴露物理结构。

| 业务类 | Neo4j 标签 | 业务键 | 对象属性 → 有向关系 | S2 节点数 |
|---|---|---|---|---:|
| `ex:Customer` | Customer | customer_id | placed → PLACED → SalesOrder | 3 |
| `ex:Order` | SalesOrder | order_id | hasLine → HAS_LINE → OrderLine | 5 |
| `ex:Line` | OrderLine | order_id + line_no | forProduct → FOR_PRODUCT → Product | 6 |
| `ex:Product` | Product | product_id | suppliedBy → SUPPLIED_BY → Supplier | 3 |
| `ex:Supplier` | Supplier | supplier_id | — | 2 |

新增映射建议为 `ex:amount → SalesOrder.amount_cents`（整数分）和 `ex:orderDate → SalesOrder.order_date`（上海时间下单日，Neo4j Date）。沿用 `ex:status → order_status`。更新已审核的 Schema 与映射版本，通过已有导入器装载后核对五笔订单的金额、日期、状态与来源快照。

**通过条件**　完成图源注册和只读连接验证。核对每个业务键、关系方向、端点和基数，四类关系数量依次为 5、6、6、3。记录本体发布号、Schema 与映射版本、批次和当前图代次。仅发布未部署的模型不可见。

**反例**　跨域身份看不到受限模型。缺失键、反向边、类型不符或未授权字段不能进入可查询集合。若旧图缺少新增属性，先补齐并验收，禁止在查询时从 SQL 静默补值。

<a id="vs02"></a>

### VS02　查询单笔订单的属性 · P0

#### 用户问题

> 订单 O001 的金额和支付状态是什么？

#### MCP 调用路径

```text
Agent
  └── query
        └── Context Manager / Tier 2
              └── CypherStrategy
                    ├── 检索本体，绑定订单标识与属性
                    ├── 按 LPG 映射编译并校验 Cypher
                    └── 只读查询 Neo4j，返回标准结果
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "订单 O001 的金额和支付状态是什么？",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

#### 基于本体的自然语言理解

| 问题片段 | 本体绑定 | 物理映射 |
|---|---|---|
| 订单 | `ex:Order` | `:SalesOrder` |
| O001 | `ex:orderId` 等于 O001 | `order_id = $orderId` |
| 金额 | `ex:amount` | `amount_cents`，以分返回 |
| 支付状态 | `ex:status` | 投影 `order_status`，不加状态限制 |

#### Cypher 示例

```cypher
MATCH (o:SalesOrder)
WHERE o.order_id = $orderId
RETURN o.order_id AS order_id, o.amount_cents AS amount_cents,
       o.order_status AS order_status
```

| order_id | amount_cents | order_status |
|---|---:|---|
| O001 | 10000 | PAID |

**通过条件**　按[策略接入约定](./v0.7/coa-oss-system-design.md#cypher-strategy)完成后端注册、图源解析、策略装配和结果转换。先核准服务契约并更新客户端，再开放 [MCP 策略参数](./v0.7/coa-oss-system-design.md#mcp-neo4j)。在仅绑定 LPG 的业务域也能从真实请求得到一行，记录实际引擎、图源、版本和执行摘要。

**反例**　查询不存在的订单应成功返回空集。撤销金额读取权限后重放同一请求，必须拒绝，不能读旧缓存或改走其他引擎。仅能在驱动层执行手写语句不算通过。

<a id="vs03"></a>

### VS03　沿单跳关系查询客户订单 · P0

#### 用户问题

> 客户 C001 有哪些订单？列出订单号和状态。

#### MCP 调用路径

```text
Agent
  └── query
        └── Tier 2 / CypherStrategy
              └── ex:Customer → ex:placed → ex:Order
                    └── Neo4j · Customer → PLACED → SalesOrder
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "客户 C001 有哪些订单？列出订单号和状态。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

#### Cypher 示例

```cypher
MATCH (c:Customer)-[:PLACED]->(o:SalesOrder)
WHERE c.customer_id = $customerId
RETURN o.order_id AS order_id, o.order_status AS order_status
ORDER BY order_id
LIMIT $probeLimit
```

| order_id | order_status |
|---|---|
| O001 | PAID |
| O002 | PAID |
| O003 | CANCELLED |

**通过条件**　绑定 `customerId = "C001"`。三笔订单均属于该客户。反向提问“订单 O001 由谁下单”，应沿同一条已声明的边反查到 C001。

**反例**　遗漏 O003、混入其他客户订单、绕过边权限或靠未声明的反向关系补答均判失败。列表查询的 `probeLimit` 由服务端设为允许行数加一，超限必须报告不完整。

<a id="vs04"></a>

### VS04　沿多跳关系查询供应商关联订单 · P0

#### 用户问题

> 供应商 X 关联哪些订单？不限支付状态，按订单号去重。

#### MCP 调用路径

```text
Agent
  └── query
        └── Tier 2 / CypherStrategy
              └── ex:Order → ex:hasLine → ex:Line
                    └── ex:forProduct → ex:Product
                          └── ex:suppliedBy → ex:Supplier
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 关联哪些订单？不限支付状态，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

#### 基于本体的自然语言理解

把 X 绑定为 `ex:supplierId`。按[已批准的业务路径](./v0.7/coa-oss-system-design.md#s2-nlu)解释“关联”，只要有一条订单明细指向 X 供应的产品，整笔订单就命中。问题要求按订单号返回，不隐含支付条件。

#### Cypher 示例

```cypher
MATCH (o:SalesOrder)-[:HAS_LINE]->(:OrderLine)
      -[:FOR_PRODUCT]->(:Product)-[:SUPPLIED_BY]->(s:Supplier)
WHERE s.supplier_id = $supplierId
RETURN DISTINCT o.order_id AS order_id
ORDER BY order_id
LIMIT $probeLimit
```

| 返回订单号 | 命中产品（验收对照） | 核对要点 |
|---|---|---|
| O001 | A、C | 两条路径只返回一次 |
| O003 | A | 保留取消单 |
| O004 | A | 与 O001 属于不同客户 |

**通过条件**　满足 CQ-37。四条路径恰好得到三笔订单，同快照独立 SQL 复算的键集完全一致。

**反例**　路径缺失时报告不可表达，禁止虚构订单直连供应商的边。将最大返回数设为两笔时必须报告超限。图代次不匹配、授权撤销或查询截断时，不得把部分结果送去聚合。

<a id="vs05"></a>

### VS05　在 Neo4j 内过滤并汇总整单金额 · P0

#### 用户问题

> 按上海时间下单日，2026 年 1 月供应商 X 关联的已支付订单有几笔？整单金额合计多少？每单只计一次。

#### MCP 调用路径

```text
Agent
  └── query
        └── Tier 2 / CypherStrategy
              └── Neo4j
                    ├── 匹配供应商路径，筛选下单日和支付状态
                    ├── 按订单键去重
                    └── 统计订单数，合计整单金额
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "按上海时间下单日，2026 年 1 月供应商 X 关联的已支付订单有几笔？整单金额合计多少？每单只计一次。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

#### 过滤与聚合口径

| 问题片段 | 受控计划 |
|---|---|
| 供应商 X 关联 | 复用 VS04 三跳路径和编号条件 |
| 2026 年 1 月 | `startDate = "2026-01-01"`，`endDate = "2026-02-01"`，含起点、不含终点 |
| 已支付 | 同一快照的 `order_status = "PAID"` |
| 整单金额 | 在隔离的单源图内按唯一订单键去重，金额以分求和 |

#### Cypher 示例

```cypher
MATCH (o:SalesOrder)-[:HAS_LINE]->(:OrderLine)
      -[:FOR_PRODUCT]->(:Product)-[:SUPPLIED_BY]->(s:Supplier)
WHERE s.supplier_id = $supplierId
  AND o.order_status = $status
  AND o.order_date >= date($startDate)
  AND o.order_date < date($endDate)
WITH DISTINCT o
RETURN count(o) AS order_count, sum(o.amount_cents) AS total_amount_cents
```

| 符合条件的订单 | order_count | total_amount_cents | 展示金额 |
|---|---:|---:|---:|
| O001、O004 | 2 | 60000 | 600 元 |

**通过条件**　VS01 保证每个订单键仅对应一个节点，因此 `WITH DISTINCT o` 实现整单去重。Neo4j 一次执行完成过滤与聚合，SQL 只用于离线复算。取消状态限制，按状态分组复测，应得 PAID 两笔 600 元、CANCELLED 一笔 300 元。另用月初与次月初的边界样本验证日期条件。

**反例**　700 元表示按明细重复计算 O001，800 元表示丢失供应商条件。另用两笔等额订单验证不能按金额值去重。若图缺金额、日期或相应授权，应明确报告不可表达或拒绝，不能调用指标服务补算。

<a id="vs06"></a>

### VS06　理解同义词并澄清歧义 · P1

#### 用户问题

> 供货商 X 的有效订单有哪些？

#### MCP 调用路径

```text
Agent
  └── query
        └── Tier 2 / CypherStrategy
              ├── 核对业务别名、供应商标识和订单口径
              ├── 多解时返回待澄清项
              └── 语义唯一后按授权路径查询 Neo4j
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供货商 X 的有效订单有哪些？",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

#### 示例与判定

| 用户表述或数据条件 | 预期行为 |
|---|---|
| 已登记“供货商”为“供应商”的别名 | 两种问法对同一供应商绑定相同的类、键和路径 |
| 未定义“有效订单” | 请求澄清状态范围，不执行猜测的查询 |
| 用户明确“有效仅指已支付”，并确认 X 是编号 | Agent 补全问题重新提交，返回 O001、O004 |
| 名称 X 在授权范围内对应两个供应商 | 请用户提供唯一编号，不能直接选择相似度最高的一项 |

**通过条件**　检查澄清前无业务查询执行，澄清后保留所有原始条件。只使用已发布的定义和获准实体，不向用户透露权限外的候选项。

<a id="vs07"></a>

### VS07　解释查询与追踪执行证据 · P1

#### 用户问题

> 供应商 X 关联哪些订单？不限支付状态，按订单号去重。请说明查询依据。

#### MCP 调用路径

```text
Agent
  └── query
        └── Tier 2 / CypherStrategy
              └── 执行 VS04 并收集轨迹
                    ├── 普通视图 · 业务条件、路径与粒度
                    └── 授权调试视图 · 映射和执行摘要
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 关联哪些订单？不限支付状态，按订单号去重。请说明查询依据。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true,
  "includeDebugInfo": true
}
```

#### 预期解释

> X 供应产品 A 和 C。订单 O001 同时包含这两种产品，按订单号只计一次。O003 虽已取消，问题没有限定支付状态，因此也保留。最终得到 O001、O003、O004。

| 复核项 | 授权验收人员需要看到的证据 |
|---|---|
| 语义 | 编号 X、三条本体关系、订单粒度、无支付过滤 |
| 映射 | 生效的本体、Schema 和映射版本，实际标签、边类型及方向 |
| 执行 | 实际策略、图源、代次、只读语句摘要、脱敏参数、耗时、行数及完整性 |

**通过条件**　同一请求的解释和执行记录可关联，结果与 VS04 一致。普通用户即使传入 `includeDebugInfo=true` 也不能扩大可见范围。调试内容按权限裁剪，不返回凭据或连接地址。

**范围**　复用 `query` 的调试入口，新增 Cypher 证据需要适配结果契约。独立的 Cypher 预览工具留待评估。仅有生成语句不能证明查询已执行。

<a id="vs08"></a>

### VS08　由 Tier 2 自动选择查询引擎 · P1

#### 用户问题

> 供应商 X 关联哪些订单？不限支付状态，按订单号去重。

#### MCP 调用路径

```text
Agent
  └── query
        └── Context Manager / Tier 2
              ├── 解析业务域、角色与后端绑定
              ├── 筛选能完整表达问题的授权策略
              └── 按已发布的路由规则选择并记录实际引擎
```

#### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 关联哪些订单？不限支付状态，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "execute": true
}
```

#### 路由验收

复用 VS04 请求，仅省略顶层 `strategy`。保留 `tierOverride=2`，单独检验 Tier 2 内部选择。

| 部署或请求条件 | 预期行为 |
|---|---|
| 仅 Neo4j 能完整表达问题，且自动路由已启用 | 选中 `nl_to_cypher`，返回与 VS04 相同的三笔订单 |
| SQL 和 Neo4j 都能完整表达 | 按业务域已批准的优先级选择，记录选择依据。分别固定两种引擎复核同一快照的键集 |
| 仅 SQL 可用，或关闭 Neo4j 后执行原生 SQL 问题 | 沿用原有授权路由。关闭模块时无需 Neo4j 驱动和凭据 |
| 显式指定已关闭的 Cypher 策略 | 明确报告未启用，不切换引擎 |
| 已选 Neo4j 后发生拒绝、超时、断连或超限 | 终止并区分原因，禁止其他策略或 Tier 3 补答 |
| 成功执行但结果为零行 | 保留空集，不触发回退 |

**通过条件**　先通过隔离和失败处理测试，再启用自动路由。仅靠答案相同不能证明策略正确，必须核对实际引擎、源标识和图代次。无可用映射时保留未满足的条件，不隐式跨源拼接。

## 3　四个模块如何贯穿八个切片

| 切片 | E10.1 LPG Schema | E10.2 Ontology-LPG Mapping | E10.3 本体驱动的 Cypher 生成 | E10.4 Cypher Strategy |
|---|---|---|---|---|
| VS01 | 键、属性、类型与约束 | 类、属性及边的版本绑定 | — | 图源登记与连接验证 |
| VS02 | 订单节点 | 主键和属性投影 | 实体绑定、参数化等值查询 | MCP 接入、授权与只读执行 |
| VS03 | 端点和基数 | 关系方向 | 单跳匹配 | 边权限与行数限制 |
| VS04 | 核对明细键 | 三跳路径 | 路径选择与订单去重 | 图代次与完整性检查 |
| VS05 | 金额、日期类型 | 单位、时间和粒度 | 区间、分组、计数与求和 | 聚合授权与结果核对 |
| VS06 | 复用 | 标签与业务定义 | 唯一性判断与澄清 | 阻止未确认的查询 |
| VS07 | 版本证据 | 映射追踪 | 解释计划与语句 | 轨迹关联与脱敏 |
| VS08 | 复用 | 后端和版本可用性 | 判断条件能否完整表达 | 引擎选择与失败隔离 |

### 所有切片共用的验收规则

- **真实执行**　每次记录问题、身份与授权范围、样本快照、发布版本、图代次、脱敏请求、实际引擎、结果、参考值和结论。自然语言调用、固定计划回放和独立 SQL 复算分别存证。
- **受控查询**　仅允许已审核的标签、属性、定长路径与操作。值使用参数绑定，逐项校验节点、边、字段和行级范围。限制跳数、超时和结果规模。拒绝任意 Cypher 输入、写入、过程调用及跨库访问。
- **授权与失败**　覆盖合法访问、无权、跨域和撤权重放。授权无法落实时停止执行。明确区分空集、待澄清、不可表达、不可用和不完整。显式策略失败不能用 SQL、Ontop、RDF、MCP 图遍历或 Tier 3 的结果替代。

## 4　里程碑与后续范围

```mermaid
flowchart LR
    M1["M1 · VS01<br/>模型与映射"] --> M2["M2 · VS02<br/>首个真实查询"]
    M2 --> M3["M3 · VS03–04<br/>关系查询"]
    M3 --> M4["M4 · VS05<br/>纯图聚合"]
    M4 --> M5["M5 · VS06–07<br/>消歧与解释"]
    M5 --> M6["M6 · VS08<br/>自动路由"]
    style M4 fill:#dcfce7,stroke:#16a34a
    style M6 fill:#dbeafe,stroke:#2563eb
```

| 里程碑 | 完成标志 |
|---|---|
| M1 | 本体、Schema、映射与导入快照一致，可定位当前授权图源 |
| M2 | 首次从 MCP 自然语言请求读回 Neo4j 中的订单属性 |
| M3 | 单跳和三跳路径、方向、去重与权限均通过 |
| **M4 · P0 完成** | 显式策略独立完成查询与聚合，600 元可复算，共用反例通过 |
| M5 | 碰到歧义能澄清，查询依据和真实执行可追溯 |
| **M6 · P1 完成** | Tier 2 自动选择已验证，关闭 Neo4j 后原生策略回归通过 |

### 原生六个场景的保留方式

下表沿用[原生 COA 查询文档](./coa-native-ontology-query.md#cases)的场景顺序。旧切片编号仅供追溯，新排期以本文 VS01–VS08 为准。

| 原生能力 | 旧切片 | 第一阶段用途与后续安排 |
|---|---|---|
| [发现业务对象](./coa-native-ontology-query.md#schema) | 旧 VS01 | 纳入新 VS01，另外验证图映射 |
| [探索本体关系](./coa-native-ontology-query.md#traverse) | 旧 VS06 | 按需核对 RDF 语义关系，不能替代 Neo4j 实例查询 |
| [预览 SPARQL](./coa-native-ontology-query.md#translate) | 旧 VS05 | 保留原生翻译诊断，Cypher 解释见新 VS07 |
| [Ontop 虚拟图](./coa-native-ontology-query.md#ontop) | 旧 VS03 | 保留回归，开源化适配与完整验收单独排期 |
| [直接 SQL](./coa-native-ontology-query.md#sql) | 旧 VS04 | 保留原生回归和路由对照，参考数据独立复算 |
| [直接 RDF 实例查询](./coa-native-ontology-query.md#rdf) | 旧 VS07 | 作为图后端接入参考，有已授权实例源时回归 |

**后续单独交付**　Neo4j 与 SQL 跨源查询、CQ-38 与 Tier 1 的混合计算、[Tier 3 的 Neo4j 检索与推理扩展](./coa-native-tier3-reasoning.md)分别排期。M4、M6 不替代 [v0.7 系统验收](./v0.7/coa-oss-system-design.md#verify)中的 G1–G4、KG1–KG3 或 C-11 混合计算。无需新建关系库导入器或增加文本知识抽取流程。

**实现入口**　[MCP 注册与参数](../../packages/mcp-server/src/coa_mcp/server.py) · [请求转发](../../packages/mcp-server/src/coa_mcp/tools/execution.py) · [Tier 2 策略接口](../../packages/context-manager/src/coa_serve/tier2/strategy.py) · [原生 RDF 图策略](../../packages/context-manager/src/coa_serve/tier2/sparql/strategy.py)。
