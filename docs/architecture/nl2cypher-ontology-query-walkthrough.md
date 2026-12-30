# 自然语言 + 本体 → Cypher：基于本体的完整查询过程

> 本文基于本机真实运行环境（retail 域，本体版本 B，代次 `s2-batch-001`）逐步讲解
> 一次完整的自然语言转 Cypher 查询（NL2Cypher）是如何完成的：业务场景与底层数据 → 本体设计 →
> 自然语言如何借助本体生成并执行 Cypher。Cypher 是 Neo4j 使用的图查询语言；参数化查询把订单号等值作为参数传入。
> 所有代码引用均可点击跳转到仓库源码。

***

## 1. 业务场景与底层数据

### 1.1 业务链

底层图模拟的是一条完整的**零售销售业务链**：

```
客户下订单 → 订单拆成行项目 → 行项目购买具体商品 → 商品由供应商供货
```

退货（Return）是本体中可发现的补充业务事件类；当前图源没有 Return 节点，也没有与商品相连的退货关系。

**本体能力问题（CQ）**

能力问题是用来检验本体是否能表达业务问题的具体问句；下文用 CQ1–CQ5 编号。

以下问题用于检验本体能否表达零售业务中的属性与关系；预期结果基于 §1.2 的图源实测数据。

| 编号 | 能力问题 | 涉及的类、属性或关系 | 当前数据的预期结果 |
| --- | --- | --- | --- |
| CQ1 | 订单 O001 的支付状态是什么？ | `SalesOrder`、`status` | `PAID` |
| CQ2 | 客户 C001 下过哪些订单？ | `Customer` → `placed` → `SalesOrder` | O001、O002、O003 |
| CQ3 | 订单 O001 的各行分别购买了什么商品？ | `SalesOrder` → `hasLine` → `OrderLine` → `forProduct` → `Product` | 第 1 行：A；第 2 行：C |
| CQ4 | 订单 O001 涉及哪些供应商？ | 订单 → 明细 → 商品 → `suppliedBy` → `Supplier` | X（去重） |
| CQ5 | 哪些客户购买过供应商 X 供货的商品？ | 客户 → 订单 → 明细 → 商品 → 供应商 | C001、C002（去重） |

CQ1 是 §3 中已实测的受控自然语言查询。CQ2–CQ5 是基于本体与图关系构造的能力问题，
可用于后续验证图查询能力；当前自然语言转 Cypher 的实现只支持受控词表下的单订单属性查询，
不应将这些涉及多个实体或需要连续经过多条关系的问题视为已支持的自然语言查询。

### 1.2 属性图数据源实况

属性图（LPG）用节点表示实体、用边表示实体之间的关系，并在节点或边上保存属性。

图源是本地 Neo4j 5.26.35 Enterprise（容器 `coa-vs01-retail-neo4j-1`，
Bolt `127.0.0.1:7687`，Browser `http://127.0.0.1:7474`，只读使用测试密码 lQrvh2CygZ1iglC4jlaBMCIzJko）。

只读查询实测全库 **19 个节点**：

| 标签           | 数量 | 节点属性（即业务字段）                                           | 样例                                                                 |
| ------------ | -- | ----------------------------------------------------- | ------------------------------------------------------------------ |
| `Customer`   | 3  | `customer_id`                                         | C001 / C002 / C003                                                 |
| `SalesOrder` | 5  | `order_id`、`order_status`、`amount_cents`、`order_date` | O001 = PAID / 10000 分 / 2026-01-02；O003 = CANCELLED；O005 = PENDING |
| `OrderLine`  | 6  | `order_id`、`line_no`                                  | O001 有 line\_no=1、2 两行                                             |
| `Product`    | 3  | `product_id`                                          | A / B / C                                                          |
| `Supplier`   | 2  | `supplier_id`                                         | X / Y                                                              |
| `Return`     | —  | `return_reason`                                       | 演示数据未落库，本体中可发现                                                     |

关系（有方向、有类型，共 4 种、**20 条**）：

| 关系            | 方向                     | 数量 | 业务含义    |
| ------------- | ---------------------- | -- | ------- |
| `PLACED`      | Customer → SalesOrder  | 5  | 谁下的单    |
| `HAS_LINE`    | SalesOrder → OrderLine | 6  | 订单包含哪些行 |
| `FOR_PRODUCT` | OrderLine → Product    | 6  | 这行买的什么  |
| `SUPPLIED_BY` | Product → Supplier     | 3  | 商品由谁供货  |

**属性图模型要点**：实体是节点、业务字段是节点内的键值对（属性）、关联本身是边。
"订单的支付状态"就是节点上的一个属性，无需像关系数据库那样连接多张表；"客户买过哪些供应商 X 供货的商品"
是一条 5 层路径：

```cypher
MATCH (c:Customer)-[:PLACED]->(o:SalesOrder)-[:HAS_LINE]->(l:OrderLine)
      -[:FOR_PRODUCT]->(p:Product)-[:SUPPLIED_BY]->(s:Supplier {supplier_id:'X'})
RETURN DISTINCT c.customer_id, p.product_id
```

在 Browser 里跑 `MATCH (n) RETURN n LIMIT 100` 可视化整张图。

实测路径包括 `C001 → O001 → 第 1 行 → A → X`；同一订单的第 2 行指向商品 `C`，该商品也由 `X` 供货。下图展示第一条路径，是全图的子集。


![ABox 实例层：零售属性图](assets/nl2cypher-abox.svg)

下图是 Neo4j Browser 中从订单 `O001` 沿任意方向经过一至两条关系的查询结果：

```cypher
MATCH (o:SalesOrder {order_id: 'O001'})-[r*1..2]-(x)
RETURN o, r, x
```

截图显示 8 个节点和 7 条关系，包括订单的两条明细及商品，以及经客户 `C001`
到达的另外两笔订单。供应商距离 `O001` 需要经过三条关系，因此不在此查询结果中。

![Neo4j Browser 中 O001 订单的一至两条关系范围内的子图](assets/nl2cypher-o001-neo4j-browser.png)

### 1.3 为什么这个场景适合属性图

- **便于查询关系**：溯源和影响分析可以沿关系逐步查找；在关系数据库中，类似查询通常需要连接多张表。
- **属性与实体放在一起**：单值业务字段可以直接保存为节点属性，不必再把属性单独建成实体。
- **便于可视化**：查询结果可以作为由节点和关系组成的子图展示。

### 1.4 从用户问题选择 MCP 工具

表中①至⑥是原生 COA 的工具选择示例。⑦是自托管 Neo4j 扩展的阶段二验收目标。

| 用户想知道什么 | Agent 调用 | 可以据此判断什么 |
|---|---|---|
| [① 订单有哪些属性？](coa-native-ontology-query.md#schema) | `describe_schema` | 已发布的类、属性和数据源信息 |
| [② 订单如何关联到供应商？](coa-native-ontology-query.md#traverse) | `graph_traversal` | 从指定 IRI 出发，语义图中实际可见的实体和关系 |
| [③ 系统准备怎样查供应商 X？](coa-native-ontology-query.md#translate) | `translate_sparql` | 模型生成的 SPARQL 是否表达了正确的路径与约束 |
| [④ 订单存放在关系库，如何按本体查询？](coa-native-ontology-query.md#ontop) | `query` + `ontop` | 经本体和 R2RML 映射重写后，关系库返回哪些订单 |
| [⑤ 各区域已支付多少？](coa-native-ontology-query.md#sql) | `query` + `nl_to_sql` | 按本体检索到的表、字段和关联生成 SQL 并计算 |
| [⑥ 订单已存为 RDF 实例，怎样直接查图？](coa-native-ontology-query.md#rdf) | `query` + `nl_to_sparql` | 已绑定 RDF 数据源上的实例查询结果 |
| [⑦ Neo4j 中的客户订单和订单明细商品怎么查？](#phase-two-relation-queries) | 阶段二拟通过 Tier 2 的 `query` + `nl_to_cypher`（`tierOverride=2`）查询 Neo4j | 预期结果：CQ2 查询客户 C001 下过的订单，返回 O001、O002、O003。CQ3 查询订单 O001 各行的商品，第 1 行为 A，第 2 行为 C。 |

***

## 2. 本体设计

### 2.1 本体 B：6 个类

本体是图的**语义视图**：类 ↔ 节点标签、属性 ↔ 节点属性键、对象属性 ↔ 关系边。
当前使用的发布版本 B 可通过 MCP 的 `describe_schema` 工具查看。MCP 是让应用或智能助手调用工具的标准接口：

本体 B 定义了零售流程中的六类业务对象。客户发起订单，订单由明细行组成，每行指向商品，商品由供应商供货；退货则描述退货事件及其原因。下表说明每类对象在业务中的含义，以及当前示例数据是否包含对应实例。

| 本体类 | 业务对象及其含义 | 主要业务信息 | 业务关系 | 当前实例数据 |
| --- | --- | --- | --- | --- |
| `Customer`（客户） | 购买商品并发起订单的人或组织。 | 客户编号 `customerId` | `placed`：客户下订单 | 有 3 个客户 |
| `SalesOrder`（销售订单） | 客户一次购买所形成的订单，记录订单状态、金额和日期。 | 订单编号、状态、金额（整数分）、下单日期 | `hasLine`：订单包含订单明细 | 有 5 个订单 |
| `OrderLine`（订单明细） | 订单中的一条商品记录，用于区分同一订单里的各行商品。 | 行号 `lineNo`、所属订单编号 `lineOrderId` | `forProduct`：明细对应商品 | 有 6 条明细 |
| `Product`（商品） | 被客户购买并由供应商供货的商品。 | 商品编号 `productId` | `suppliedBy`：商品由供应商供货 | 有 3 个商品 |
| `Supplier`（供应商） | 向零售业务提供商品的组织。 | 供应商编号 `supplierId` | 当前本体未列出其外向业务关系 | 有 2 个供应商 |
| `Return`（退货事件） | 表示一项退货业务事件，本体记录退货原因。 | 退货原因 `returnReason` | 当前本体未定义与订单、明细或商品的关系 | 当前没有实例节点，也没有退货关联 |

本体标识符（IRI）用于唯一标识本体中的类或属性。本体层（TBox）定义类、属性和关系；
数据层（ABox）保存具体节点及其关系。系统依据本体层把词语对应到类和属性并制定查询计划，
再到数据层执行查询。下图展示本体层，§1.2 的实例图展示数据层：

![TBox 本体层：类与对象属性](assets/nl2cypher-tbox.svg)

设计约束（发布校验强制）：

1. 声明必须用 `owl:Class` / `owl:ObjectProperty` / `owl:DatatypeProperty`
   —— 纯 `rdfs:Class` 声明是"可浏览但不可发现"，修订会被拒；
2. 每个业务属性必须能通过 `rdfs:domain` 确定所属的类，发布清单必须含至少一个可发现类；
3. 词表（受控自然语言词条）与本体类/属性绑定——见 §3.3 的 TermBinder。

### 2.2 本体与图的绑定（bind）

这里的“绑定”是把一个已发布的本体版本、它的 LPG Schema 与映射文件，和一代已经核验过的 Neo4j 图数据固定关联起来。不是每个问句临时挑一张图，也不是只凭“retail”这个名字推断目标。准备绑定时，运维侧先登记唯一的图目标（业务域、图源、Neo4j 数据库和数据代次），再用同一批次的来源快照、导入映射、Schema、语义映射及只读证明执行核验。核验通过后生成不可变报告，报告记录版本与文件摘要、图数据代次、批次及核验结果；激活操作会再次确认报告仍有效，并且它对应当前部署的本体版本，然后将报告设为该图源当前生效的绑定。操作步骤见 [S2 图源核验与激活说明](../../deploy/macos/vs01/s2/README.md#核验与激活)和[本体部署操作说明](authorization/related/ontology-management/vs-ontology-01-local-ops.md)。

本例中，发布版本 `B` 携带 `lpg-schema.json`、`lpg-mapping.json` 和查询词表；图源登记将 `retail`、`s2-neo4j`、数据库 `neo4j` 与代次 `s2-batch-001` 对应起来。代次标识指明本次核验针对 Neo4j 中哪一批实例数据。绑定报告同时固定了版本 `B` 的部署序号和制品摘要，以及该图代次的核验报告摘要。若重新部署本体或替换图数据，旧报告就不再匹配当前部署或图源代次，必须重新核验并激活。

收到查询后，[ModelReader](../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)按下面顺序解析绑定：

1. 用请求中的 Namespace UUID 从控制库查出业务域键 `retail`；请求方不能自行指定 Neo4j 地址或图代次。
2. 从服务端配置中取出 `retail` 唯一允许查询的图源 `s2-neo4j`，再读取该域和图源当前激活的核验报告。没有配置、没有激活报告，或报告对应的本体发布版本和部署序号已过期，查询即停止。
3. 按报告所指的发布版本读取 Schema、映射和查询词表，核对发布清单及文件摘要，并重新验证映射仍与当前发布和导入记录相符。
4. 按报告里的图代次从受控图源登记中解析 Neo4j 目标，并确认本体服务端点上的相关声明仍与已发布模型一致。
5. 把核验通过的域、版本、图代次、Schema、映射、词表和 Neo4j 目标组成这次请求的有效模型快照。后续解析词语、生成 Cypher 和执行查询都使用同一份快照；即使查询期间切换了部署，也不会在同一请求中混用新旧映射。

因此，本例的 `bind` 步骤记录 `domain=retail / release=B / generation=s2-batch-001`。它表示本次查询使用的是当前激活且核验通过的 B 版模型，并且只能读取登记为 `s2-batch-001` 的图数据。运行时解析细节见 [ModelReader](../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)，图目标登记示例见 [graph-registry.example.json](../../deploy/macos/vs01/s2/graph-registry.example.json)。

### 2.3 受控词表

自然语言解析使用发布制品 [`query-lexicon.json`](../../deploy/macos/vs01/s2/query-lexicon.json)，不是在解析器代码里维护中文词语。原生 Scan 与 Model 提供可复用的业务同义词、术语和本体标签来源；本查询路径将审核后的词汇元数据整理为版本内可精确查找的制品。S2 目前的 JSON 是显式准备的发布制品，自动从 Scan / Model 元数据生成它的通用流程尚未实现。

词表按业务域、发布版本和语言限定；当前 `terms` 中每个词语对应一个本体概念：类词条写 `kind=class`，属性词条写 `kind=property`，并填写完整本体 IRI 和声明所在图。属性还需填写 `domain` 与 `range`。例如“支付状态”指向订单状态属性的 IRI；它不直接填写 Neo4j 的 `order_status` 字段。建议业务负责人审核实际说法及来源，本体维护者审核词语与概念的对应关系，查询维护者用真实问句确认词语能唯一绑定到预期 IRI；发布检查再核对本体、LPG 映射和 Schema，并运行正例、未收录词及歧义问句。详细的原生元数据来源和建议发布流程见[本体元数据管理中的查询词表设计](v0.7/coa-oss-system-design.md#query-lexicon)。

当前格式只支持 `class` 和 `property`，每个词语只能有一个词条。别名需要作为独立说法经过同样的审核和问句测试；同一业务键属性暂不应登记多个指向同一 IRI 的词条，因为现有绑定逻辑会将其判为不唯一。关系映射虽然已在 LPG 映射中登记，当前词表和自然语言规划器还不支持关系词条；不能只往 JSON 里添加关系名称就认为关系查询已经可用。词表之外的内容会整句拒绝，而不是猜测（详见 §3.3）。

***

## 3. 自然语言转 Cypher 的完整过程

### 3.0 总体架构

```
智能助手（提出自然语言问题）
  │  MCP tools/call: query{query, namespaceId, mode=standard,
  │                        tierOverride=2, strategy=nl_to_cypher, execute=true}
  ▼
MCP 服务(8000) ── 身份与域准入校验
  │  仅接收明确指定 nl_to_cypher 和 Tier 2 的请求，转发至本机查询服务
  ▼
本机查询服务 Serve(8906) ── 复核请求上下文
  │
  ▼
CypherStrategy.resolve()  ── 七个处理步骤（下文逐步说明）
  capability → bind → plan → authorize → compile → execute → validate
```

调用入口（[local\_native.py](../../packages/mcp-server/src/coa_mcp/local_native.py)）只接
`strategy=nl_to_cypher` 且 `tierOverride=2` 的**明确指定策略**的请求；
该策略不会自动切换到其他策略，也不会与其他策略并行执行
（[strategy.py](../../packages/context-manager/src/coa_serve/tier2/cypher/strategy.py) 头注）。

### 3.1 第一步 `capability`：目标可用性

确认当前配置的数据源支持属性图 Cypher 查询（`supported_backends`）；否则立即停止并返回
明确的错误代码 `TARGET_UNAVAILABLE`，**不产生任何执行步骤记录**。

### 3.2 第二步 `bind`：读取在役模型

`ModelReader.read(namespace)` 读取当前部署的模型快照，执行过程记录（`trace`）包括：

```json
{ "step": "t2.cypher.bind", "detail": {
    "domain": "retail", "release": "B", "generation": "s2-batch-001" } }
```

下图是一次请求的 UML 时序图。图源核验报告已由部署流程激活；查询时 `ModelReader` 只读取和复核该绑定，不会自行选择或激活另一个图源。

```mermaid
sequenceDiagram
    autonumber
    participant S as Serve / CypherStrategy
    participant M as ModelReader
    participant C as 控制库
    participant A as 发布制品库
    participant R as 受控图源登记
    participant O as 本体读取端点

    S->>M: read(namespace UUID)
    M->>C: 解析 UUID 对应的业务域
    C-->>M: retail
    M->>M: 按域查服务端允许的唯一图源
    Note right of M: retail → s2-neo4j
    M->>C: 读取当前激活的图绑定与部署指针
    C-->>M: 核验报告、release B、部署序号、generation
    M->>A: 校验 B 版清单与文件摘要
    A-->>M: Schema、mapping、词表制品有效
    alt 当前报告未命中已核验缓存
        M->>A: 读取 Schema、mapping、词表
        A-->>M: 返回版本制品
        M->>C: 复核映射与当前部署记录
        C-->>M: 映射及部署序号匹配
        M->>R: 用域、图源、generation 精确查找目标
        R-->>M: Neo4j 目标配置
    else 当前报告命中缓存
        Note right of M: 复用本进程内已核验的模型快照
    end
    M->>O: 检查已发布本体声明仍可读取
    O-->>M: 声明与词表一致
    alt 所有检查通过
        M-->>S: 返回本次请求的有效模型快照
        S->>S: 记录 bind 步骤并继续 plan
    else 任一检查失败或超时
        M-->>S: MODEL_UNAVAILABLE
        Note over S: 终止本次查询，不进入 plan / execute
    end
```

缓存只复用已核验的模型内容。每个请求仍检查当前绑定、发布制品摘要、本体端点声明和时限；报告失效、模型与绑定不一致或端点核验失败时，返回 `MODEL_UNAVAILABLE` 并终止查询。后续每一步都使用这次返回的同一份模型快照，请求中途发布新版本不会让本次执行混用新旧映射。

### 3.3 第三步 `plan`：用受控词表解析自然语言

实现：[planner.py](../../packages/context-manager/src/coa_serve/tier2/cypher/planner.py)。
这是**按固定规则解析，不使用大语言模型**——受控词表内的问题解析为 `SemanticPlan`，
词表外的内容整句拒绝：

1. **去标点** → 用正则表达式提取订单编号 `[Oo]\d{3,}`（订单号；不会猜测或擅自改变编号）；
2. **词表最长优先匹配**：`TermBinder.terms()` 返回的 class/property 词条
   在句中命中即记录（如"订单"→class，"支付状态"→property）；
3. **剥离结构词**："我想知道/请问/查一下/的/是/什么……"，最长优先；
4. **残留非空 → 整句拒绝**（`PlanNotExpressibleError`）——绝不回答"识别出的一半"；
5. **约束校验**：恰好 1 个类词、≥1 个属性词、恰好 1 个订单号；
   订单号缺失或多个时 → `PlanNeedsClarificationError`（反问而非猜测）；
6. `bind_class / bind_key / bind_field` 把词绑定到本体 IRI 与物理字段，
   产出 `SemanticPlan(order_class, key, order_id, projection)`。

以演示问题 **"订单 O001 的支付状态是什么？"** 为例：

```
去标点          → "订单 O001 的支付状态是什么"
提取业务键      → order_id = O001，句子变为 "订单  的支付状态是什么"
词表命中        → class:"订单"  property:"支付状态"
剥离结构词      → "的""是""什么" 剩余为空 ✓
SemanticPlan    → SalesOrder, key=order_id, projection=[order_status]
```

### 3.4 第四步 `authorize`：查询访问校验

[authorization.py](../../packages/context-manager/src/coa_serve/tier2/cypher/authorization.py)
依据服务端身份和查询计划校验订单及所需字段。通过后，查询继续编译；未通过时，
返回 `QUERY_ACCESS_DENIED`，不执行图数据读取。

### 3.5 第五步 `compile`：模板编译

[compiler.py](../../packages/context-manager/src/coa_serve/tier2/cypher/executor.py)
按照需要返回的字段填充预先确定的查询模板，并**强制加入业务键列**：

```cypher
MATCH (o:SalesOrder) WHERE o.order_id = $orderId
RETURN o.order_id AS order_id, o.order_status AS order_status
LIMIT $probeLimit
```

编译器会复核最终返回的字段，包括自动补充的订单编号字段。

### 3.6 第六步 `execute`：只读执行

`ReadOnlyGraphExecutor` 在 Neo4j 上执行参数化语句，并通过执行票据关联请求与执行记录。

### 3.7 第七步 `validate`：结果完整性

[result\_check.py](../../packages/context-manager/src/coa_serve/tier2/cypher/result_check.py)
做列类型校验与行数截断（`maxResults`），产出最终 `resultRows`。

### 3.8 真实执行过程记录（演示实测）

```json
{ "tier": 2, "confidence": { "score": 1.0 },
  "resultRows": [{ "order_id": "O001", "order_status": "PAID" }],
  "trace": [
    { "step": "t2.strategy_selected", "detail": { "strategy": "nl_to_cypher" } },
    { "step": "t2.cypher.bind",       "detail": { "domain": "retail", "release": "B", "generation": "s2-batch-001" } },
    { "step": "t2.cypher.plan" },
    { "step": "t2.cypher.authorize",  "detail": { "revision": 1, "rule": "a2b51d9a215ebef9" } },
    { "step": "t2.cypher.compile",    "detail": { "statement": "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id, o.order_status AS order_status LIMIT $probeLimit" } },
    { "step": "t2.cypher.execute",    "detail": { "rows": 1 }, "toolUsed": "neo4j" },
    { "step": "t2.cypher.validate" } ] }
```

### 3.9 失败时停止并返回明确原因

每个阶段失败时都会返回明确的错误代码（`MODEL_UNAVAILABLE` / `NOT_EXPRESSIBLE` /
`QUERY_ACCESS_DENIED` / `QUERY_INCOMPLETE` / `TIMEOUT` / `TARGET_UNAVAILABLE`），
且执行过程记录只包含**实际执行到的阶段**；若前面的阶段终止，后续阶段不会出现。

***

## 4. 复现指引

### 4.1 MCP 调用

```json
{ "tool": "query",
  "arguments": { "query": "订单 O001 的支付状态是什么？",
                 "namespaceId": "11111111-1111-4111-8111-111111111111",
                 "mode": "standard", "tierOverride": 2,
                 "strategy": "nl_to_cypher", "execute": true } }
```

或对话直接说"查订单 O001 的支付状态"。

### 4.2 本体发现

`describe_schema { namespaceId }` 返回在役发布的全部类与属性（§2.1 即其结果）。

### 4.3 图源直查（Browser）

`http://127.0.0.1:7474`，Bolt `127.0.0.1:7687`，连接凭据见容器的 `NEO4J_AUTH` 环境变量。
推荐查询：`MATCH (n) RETURN n LIMIT 100`（全景）与 §1.2 的 5 层路径查询。

***

## 5. 能力验证问题实测记录

> 2026-12-24 通过 coa-native-local MCP 实测 §1.1 的 CQ1–CQ5。
> CQ1 走 MCP 自然语言查询链路；CQ2–CQ5 先实测自然语言查询入口的拒绝行为，
> 再在 Neo4j 图源上执行 §1.2 的 Cypher 核对预期结果。全部结论与文档预期一致。

### 5.1 验证结果汇总

| 编号 | 能力问题 | 验证路径 | 实测结果 | 与 §1.1 预期 |
| --- | --- | --- | --- | --- |
| CQ1 | 订单 O001 的支付状态 | MCP `query`（`nl_to_cypher` + Tier 2） | `order_id=O001`、`order_status=PAID` | ✓ 一致 |
| CQ2 | 客户 C001 的订单 | 自然语言入口无法表达 + 直接查询图数据 | O001、O002、O003 | ✓ 一致 |
| CQ3 | O001 各行商品 | 自然语言入口无法表达 + 直接查询图数据 | 第 1 行：A；第 2 行：C | ✓ 一致 |
| CQ4 | O001 涉及的供应商 | 自然语言入口无法表达 + 直接查询图数据 | X（去重后唯一） | ✓ 一致 |
| CQ5 | 购买供应商 X 商品的客户 | 自然语言入口无法表达 + 直接查询图数据 | C001、C002 | ✓ 一致 |

### 5.2 CQ1：MCP 自然语言查询（受控词表链路）

调用 `coa-native-local` MCP 的 `query` 工具，参数与 §4.1 相同
（`mode=standard`、`tierOverride=2`、`strategy=nl_to_cypher`、`execute=true`）。
返回结果中的状态为 `state=OK`、`confidence.score=1`，结果行
`[{ "order_id": "O001", "order_status": "PAID" }]`。

实测执行过程记录与 §3.8 逐字段吻合，关键证据：

```json
{ "step": "t2.cypher.bind",    "detail": { "domain": "retail", "release": "B", "generation": "s2-batch-001" } },
{ "step": "t2.cypher.authorize", "detail": { "revision": 1, "rule": "a2b51d9a215ebef9" } },
{ "step": "t2.cypher.compile", "detail": { "statement": "MATCH (o:SalesOrder) WHERE o.order_id = $orderId RETURN o.order_id AS order_id, o.order_status AS order_status LIMIT $probeLimit" } },
{ "step": "t2.cypher.execute", "detail": { "rows": 1 }, "toolUsed": "neo4j" },
{ "step": "t2.cypher.validate", "detail": { "rows": 1, "truncated": false } }
```

执行主体 `vs02a-native-01`，数据源 `s2-neo4j`，`guardrailBlocked=false`、`partial=false`。

### 5.3 CQ2–CQ5：自然语言入口的处理结果与图数据核对

**自然语言入口返回明确错误**　对 CQ2 "客户 C001 下过哪些订单？" 用与 CQ1 相同的
明确指定相同的查询参数调用 `query`，返回 MCP 错误：

```json
{ "code": "QUERY_NOT_EXPRESSIBLE",
  "message": "The request cannot be expressed by the requested strategy." }
```

这符合 §3.9 中失败时返回明确原因的处理方式，也印证了 §1.1 所述的当前能力范围：
该查询入口只支持受控词表下的单订单属性查询，无法完整识别的问题会被拒绝。

**图源直查核对**　按 §4.3 进入容器
`coa-vs01-retail-neo4j-1`，用 `cypher-shell` 执行 §1.2 的 Cypher 语句：

| 编号 | Cypher（核心片段） | 实测输出 |
| --- | --- | --- |
| CQ2 | `MATCH (c:Customer {customer_id:'C001'})-[:PLACED]->(o:SalesOrder) RETURN o.order_id ORDER BY order_id` | O001 / O002 / O003 |
| CQ3 | `MATCH (:SalesOrder {order_id:'O001'})-[:HAS_LINE]->(l)-[:FOR_PRODUCT]->(p) RETURN l.line_no, p.product_id ORDER BY line_no` | `1, "A"`；`2, "C"` |
| CQ4 | `MATCH (:SalesOrder {order_id:'O001'})-[:HAS_LINE]->()-[:FOR_PRODUCT]->(p)-[:SUPPLIED_BY]->(s) RETURN DISTINCT s.supplier_id` | X |
| CQ5 | `MATCH (c:Customer)-[:PLACED]->(:SalesOrder)-[:HAS_LINE]->()-[:FOR_PRODUCT]->(p)-[:SUPPLIED_BY]->(:Supplier {supplier_id:'X'}) RETURN DISTINCT c.customer_id` | C001 / C002 |

### 5.4 本体发现与 RDF 数据工具可用性

RDF 是一种用主体、关系和客体描述数据的标准；下表记录相关工具在本次部署中的可用情况。

| MCP 工具 | 实测结果 | 说明 |
| --- | --- | --- |
| `describe_schema` | 正常 | 版本 B，6 类全部返回，与 §2.1 表格一致 |
| `graph_traversal` | `INTERNAL_ERROR` | 零售部署仅配置了属性图 Cypher 数据源，基于 RDF 的关系遍历不可用 |
| `translate_sparql` | `INTERNAL_ERROR` | 同上，SPARQL 翻译链路未在此部署装配 |
| `list_segments` | 错误 `'JWT_ISSUER_URL'` | 本地环境缺少该环境变量，RDF 侧分段工具不可用 |

结论：CQ2–CQ5 若要经 MCP 原生回答，需扩展 NL2Cypher 支持经过多条关系的查询计划，
或修复零售部署中的 RDF 数据工具——正对应 §1.1 "可用于后续验证图查询能力"。

***

## 6. 逐步支持全部能力问题的方案

本节是后续建设方案，不代表当前能力已经交付。目标是在现有 NL2Cypher 链路上，
逐步从单订单属性查询扩展到多实体关系查询，使 CQ1–CQ5 均能通过 MCP 自然语言入口回答。
§5 中 CQ2–CQ5 的图源直查结果仅作为预期结果的参照，不等同于自然语言入口已支持。

### 6.1 分阶段建设与验收

| 阶段 | 建设重点 | 验收问题与预期结果 |
| --- | --- | --- |
| 一：巩固单实体查询 | 保持对受控问句、订单标识和订单属性的识别，以及现有查询链路的行为。 | CQ1：O001 的支付状态为 `PAID`；作为后续阶段验证已有功能未受影响的基准。 |
| 二：支持实体间关系查询 | 扩展词表与问题理解，识别客户、订单、订单行、商品及其关系；基于本体及其与数据库的对应关系制定查询步骤。 | CQ2：C001 的订单为 O001、O002、O003；CQ3：O001 第 1 行为 A、第 2 行为 C。 |
| 三：支持经过多条关系的查询与去重 | 在关系查询基础上识别供应商及更长的业务路径，表达返回结果和去重要求，并生成相应的参数化 Cypher。 | CQ4：O001 的供应商去重后为 X；CQ5：购买过 X 供货商品的客户去重后为 C001、C002。 |

阶段二、三应沿用现有的模型读取、查询校验、只读执行和结果校验流程。每完成一阶段，
均重新验证此前已支持的问题，避免扩展影响现有能力。

### 6.2 统一验证方式

1. 分别通过 MCP `query` 提交 §1.1 中的自然语言问题，检查入口能否完整理解问题并完成查询。
2. 核对查询计划所涉及的实体、关系、筛选条件和返回内容，确认生成的查询符合问题的业务含义。
3. 将每个问题的实际结果与 §1.1 预期值及 §5 的图源直查结果比较，检查明细对应关系和去重结果；
   不依赖返回顺序，除非问题明确要求排序。
4. 验证无匹配数据、缺少必要信息和超出支持范围的问句，确认系统能明确返回空结果、
   请求澄清或说明无法表达，而不是给出不完整答案。
5. 记录每个阶段的问题、结果和验证方式。五个问题都经自然语言入口得到正确结果，
   且已有功能复查与特殊情况检查通过后，才视为全部能力问题通过。

<a id="phase-two-relation-queries"></a>

### 6.3 阶段二落地设计：在不改变现有行为的前提下扩展

**目标与范围**：本阶段仅增加 CQ2 和 CQ3 的自然语言查询；CQ4、CQ5 留待阶段三。
遵循开闭原则：优先复用现有接口，通过新增组件和本机装配扩展能力；保留现有单订单
查询和原生默认启动路径。以下均为拟议设计，不表示代码或配置已经具备相应能力。

**现有边界与需要补齐的能力**：

- [CypherStrategy](../../packages/context-manager/src/coa_serve/tier2/cypher/strategy.py)
  当前直接调用单订单规划器和编译器；[策略分发器](../../packages/context-manager/src/coa_serve/tier2/strategy.py)
  要求恰好注册一个 `nl_to_cypher` 策略。因此不能简单地再注册一个同名策略。
- 当前[受控词表](../../deploy/macos/vs01/s2/query-lexicon.json)仅包含订单类和部分订单属性；
  [图映射](../../deploy/macos/vs01/s2/lpg-mapping.json)及[图结构](../../deploy/macos/vs01/s2/lpg-schema.json)
  已包含阶段二所需的实体、关系和方向，但仍需核对发布制品与在线声明。
- 现有[访问规则](../../packages/context-manager/src/coa_serve/tier2/cypher/authorization.py)
  和[结果校验](../../packages/context-manager/src/coa_serve/tier2/cypher/result_check.py)
  面向单个订单键；CQ2 和 CQ3 会返回多行，不能直接沿用其单订单假设。

#### 基于开闭原则的四阶段设计

阶段二通过 Tier 2 的 `query` + `nl_to_cypher` 处理 CQ2 和 CQ3。参考 `nl_to_sql` 补全物理查询上下文的做法，以及 `nl_to_sparql` 依据本体类、属性和关系生成查询的做法。两条原生策略的流程见[原生 Tier 2 查询设计](coa-native-tier2-query.md#engines)。

| 环节 | 可直接复用的原生能力 | 需要适配或新增的 Cypher 能力 |
| --- | --- | --- |
| 1. 概念检索 | 复用请求已有的问题向量，以及 `VectorClient` 和 `LLMClient.embed` 接口。已发布本体的标签、描述和同义词继续作为词汇来源。 | **适配检索范围。** 按业务域、当前发布和 Neo4j 图源筛选候选，再用本体到属性图的映射确认哪些类、属性和关系可查询。 |
| 2. 自然语言理解的输入 | 复用已发布的本体元数据作为输入。 | **新增上下文构造器。** 参照 `nl_to_sparql` 的 `TBoxContextBuilder`，读取相关类、属性和关系两端。参照 `nl_to_sql` 补全表列和外键的方式，补齐属性图中的节点标签、业务键、字段和边方向。 |
| 3. 模型输出 | 复用 `LLMClient.converse` 的调用接口。 | **新增关系查询计划和编译器。** 模型输出起点、筛选条件、关系路径和返回字段。对照模型快照校验计划后，再用已核验的图标识编译参数化 Cypher。 |
| 4. 生成后检查与执行 | 复用 `StrategyContext` 中的请求时限和执行轨迹。 | **新增 Cypher 校验和多行结果检查。** 执行前检查语句、关系方向及读取范围，通过后只读查询 Neo4j。执行后核对结果字段、类型、完整性和行数上限。 |

客户端由扩展入口注入。SQL 与 RDF 的检索筛选、上下文构造和语句校验继续由各自策略负责。Cypher 组件沿用同一个请求的发布版本和图源绑定。参见[原生客户端接口](../../packages/context-manager/src/coa_serve/clients/base.py)和[策略上下文](../../packages/context-manager/src/coa_serve/tier2/strategy.py)。

- **CQ2「客户 C001 下过哪些订单？」** 检索客户、订单和下单关系，核对 `placed` 映射为从客户到订单的 `PLACED` 边。模型计划以客户编号 `C001` 为筛选参数，沿这条边返回订单号。执行后核对结果为 O001、O002、O003。
- **CQ3「订单 O001 的各行分别购买了什么商品？」** 检索订单、订单行和商品，核对 `hasLine`、`forProduct` 分别映射为 `HAS_LINE`、`FOR_PRODUCT`。模型计划以订单编号 `O001` 为筛选参数，沿两段有向关系返回行号和商品编号。按订单号与行号核对明细，预期第 1 行为 A，第 2 行为 C。

**拟议组件与职责**：

1. **单一策略的组合入口**：在[本机查询服务装配](../../packages/context-manager/src/coa_serve/local_serve.py)
   中增加可关闭的组合策略，仍只向分发器注册一个 `nl_to_cypher` 策略。关闭扩展时保持
   当前装配；开启时由组合策略按明确、不重叠的问句范围选择原有单订单处理器或新的关系查询处理器。
   若无法唯一识别则返回现有的无法表达错误；一旦选择处理器，失败不得再尝试其他处理器补答。
   现有 `CypherStrategy` 原样处理其原有问句；不修改原生默认启动、公开请求参数或默认路由。
2. **模型绑定与关系上下文**　由现有 `ModelReader` 确定发布版本与图源。关系组件读取同一版本的
   本体、词汇和图映射，核对对象属性的定义域、值域及物理边方向。对象属性的在线声明核验由新增
   组件负责。业务词汇和图标识随版本制品提供，客户号和订单号来自问句。
3. **关系查询计划与生成**　模型输出按固定结构解析为计划。先核对计划中的标识、路径和字段，
   再由独立编译器生成参数化 Cypher。概念无法唯一确定、模型计划缺少必要条件或与映射不符时，
   按现有查询契约请求澄清或终止。
4. **复用执行边界并补齐多行处理**：优先复用现有只读执行器、图源绑定、时限和结果格式；
   先验证新增语句满足现有受控计划的结构约束，若不满足，再设计独立的受控计划适配方式，
   不放宽原有单订单执行约束。新增多行结果校验，核对字段、类型、完整性和结果上限；
   订单行以订单号与行号共同识别，不能把同一订单的多行当作重复订单。达到查询上限时必须
   明确报告结果不完整或截断，不能当成完整结果。
5. **查询范围校验**：新增面向关系路径、筛选条件和全部返回字段的查询范围校验，使用服务端
   身份与同一次请求的规则；编译后复核最终返回字段。现有单订单规则不能自动视为允许读取
   客户的全部订单或订单关联商品。缺少适用规则时停止，所需规则随部署配置提供。

**实施顺序与验证**：

1. 建立不启用扩展的基线：验证 CQ1 结果及原有失败行为、本机和原生默认路由均不变。
2. 按四个环节分别验证概念检索范围、关系上下文、模型计划及 Cypher 执行结果。用 CQ2、CQ3
   核对路径与返回字段，覆盖关系方向、复合键、缺失或不一致映射、模型计划漏掉必要条件、
   歧义问句和结果上限。
3. 在显式启用扩展的部署中，通过 MCP 自然语言入口验证 CQ2 返回 O001、O002、O003，
   CQ3 返回第 1 行 A、第 2 行 C，并与 §5 的图源直查结果核对；同时复测 CQ1。
4. 覆盖查询范围不足、数据源不可用、超时和无结果等情况；关闭扩展后再次验证原有行为。
   每一步记录部署版本与验证结果；只有入口查询和上述检查均通过，才认定阶段二完成。

**待确认事项**　确认扩展入口的模型与向量检索客户端装配、候选概念如何限定到同一发布和图源、
关系声明如何接入发布核验、多实体读取规则如何表达，以及正式执行器能否接受新增查询形状。
这些事项在实施前通过规格和兼容性检查确认。

***

*本文实测记录截至 2026-12-24；第 6 节为后续方案，执行过程记录来自真实调用。*
