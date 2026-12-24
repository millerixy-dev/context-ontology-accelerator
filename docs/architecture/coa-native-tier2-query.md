# 原生 COA v0.4.0 的 Tier 2 结构化查询层设计

**设计基线**　AWS Context Ontology Accelerator `v0.4.0`（`9318d98a`），2026-12-18。本文按该提交的 Smithy、服务实现和单元测试还原设计。示例沿用 S2 订单样本，未连接 AWS 服务实测。Neo4j 与 `nl_to_cypher` 属于 [OSS 扩展设计](./v0.7/coa-oss-system-design.md#kg)，不计入原生能力。

**Tier 2 解决的是如何把业务问题变成一条可授权、可执行、可核对的结构化查询。** 以“供应商 X 关联了哪些订单”为例，本体说明订单如何经明细、产品关联到供应商。只有找到这些概念对应的表或 RDF 实例图，执行查询并按订单号去重，才能给出订单清单。

[架构与边界](#architecture) · [请求与路由](#routing) · [策略选择](#selection) · [引擎实现](#engines) · [结果与回退](#results) · [订单示例](#example) · [排查与验证](#verification)

<a id="architecture"></a>

## 1　架构与职责

| 层级 | 处理的问题 | 与 Tier 2 的关系 |
|---|---|---|
| Tier 1 指标计算 | “本月已支付金额是多少？” | 已发布指标能够覆盖问题时直接计算。命中指标但存在未处理的限定条件时，可把原公式交给 Tier 2 |
| **Tier 2 结构化查询** | “供应商 X 关联了哪些订单？按订单号去重。” | 生成 SQL 或 SPARQL，执行过滤、关联、去重或聚合，交付结果行和执行证据 |
| Tier 3 检索与推理 | “哪些订单可能触发合同中的延期赔偿条款？” | 可以把查订单作为子任务，再检索合同、综合证据。见 [Tier 3 推理引擎](./coa-native-tier3-reasoning.md) |

### 1.1　运行时组件

```mermaid
flowchart TB
    M["MCP query / REST Query"] --> O["Context Manager · Orchestrator"]
    O -->|"结构化问题"| T["StructuredQueryTier"]
    O --> I["Tier 1 · 指标"]
    I -->|"未命中或仍有限定条件"| T
    O --> K["Tier 3 · 检索与推理"]
    K -.->|"内部结构化工具"| T

    subgraph T2["Tier 2 · 每次选出一个结果"]
        T --> S["nl_to_sql · 直接生成 SQL"]
        T --> V["ontop · 生成 SPARQL"]
        T --> G["nl_to_sparql · 生成原生 SPARQL"]
        T --> A["deep-reasoning · SQL Agent"]
        V --> W["VKG / Ontop · 重写为 SQL"]
        S --> F["SQL Firewall"]
        W --> F
        A --> F
        G --> P["SPARQL Firewall"]
    end

    F --> E["CompositeQueryExecutor"] --> D[("关系数据源")]
    P --> R[("已验证的 RDF 数据端点")]
    D --> X["StrategyResult · 候选结果"]
    R --> X
    X --> B["策略选择与编排器验收"]
    B -->|"采纳"| H["SHACL 检查与响应组装"]
    B -->|"未命中且允许升级"| K
    H --> U["QueryResult · 按权限裁剪"]
```

图中按主路径展示数据流。Tier 3 内部工具直接从策略执行器取回证据，外层仍由 Tier 3 负责回答。一次 Tier 2 调用可以执行多条候选查询，最终只选一个策略结果。跨 SQL 源的联邦查询由 SQL 执行链处理，`best` 不会把 SQL 和 RDF 两边的行拼接起来。

### 1.2　组件之间传递什么

[启动装配](../../packages/context-manager/src/coa_serve/main.py)创建共享的客户端、授权组件和四个策略实例。[策略协议](../../packages/context-manager/src/coa_serve/tier2/strategy.py)将每次请求的状态与这些长生命周期对象分开。

| 边界 | 传递内容 | 设计目的 |
|---|---|---|
| Orchestrator → StructuredQueryTier | 问题、命名空间、`StrategyContext`，另传 `option`、`structured_backends`、`tier3_follows` | 分开表达调用意图、数据源能力及是否还有后续层级 |
| StructuredQueryTier → 单个策略 | `resolve(query, namespace, context)`，上下文含向量、授权资料、选项、轨迹、模型、截止时间和可选的 `declined_metric` | 同一次请求复用检索输入及预算。策略用 `name` 和 `supported_backends` 声明能力 |
| 单个策略 → StructuredQueryTier | `StrategyResult`、`StrategyDeclined` 或 `None` | 区分候选答案、生成器明确表示无法回答、没有可用结果。权限等终止异常另行传播 |
| StructuredQueryTier → Orchestrator | 一个 `StrategyResult` 或 `None` | 按统一规则处理行数、置信度、拒答和规则校验，避免把生成语句直接当作业务答案 |

`StrategyResult` 以 `rows`、`columns`、`row_count`、`truncated`、`confidence` 和 `strategy_name` 表示结果，另保存 SQL、SPARQL、数据源、本体版本或检索表等证据。各引擎只填充自己能证明的字段。

<a id="routing"></a>

## 2　请求如何进入 Tier 2

[MCP 工具](../../packages/mcp-server/src/coa_mcp/server.py)接收顶层参数，[转发层](../../packages/mcp-server/src/coa_mcp/tools/execution.py)把 `namespaceId` 转为 `namespace`，将查询选项放入 `options`，并携带服务端解析身份所需的信息。REST 入口为 `POST /namespaces/{namespaceId}/query`。公开字段见 [Smithy Query 与 QueryStrategy](../../models/src/main/smithy/serve.smithy)。

| 控制项 | 生效范围 | 使用方法 |
|---|---|---|
| `mode` | 整次请求的执行模式 | `standard` 仍可自动路由。显式 `deep-reasoning` 在组件可用且未固定层级时进入 Tier 3 推理循环 |
| `tierOverride` | 请求入口的层级选择 | 设为 `2` 绕过自动路由，跳过 Tier 1，禁止未命中后升级到 Tier 3。显式层级优先于深度推理模式 |
| `strategy` | 进入 Tier 2 后的执行策略 | 单独指定不会强制进入 Tier 2。要隔离测试一个引擎，同时传 `tierOverride: 2` 和该引擎名 |
| `maxResults` | 返回行数上限 | MCP 默认 1,000，合约范围 1–10,000。达到上限时应检查截断证据 |
| `includeDebugInfo` | 语句可见性 | 原生 MCP 工具默认请求调试信息。Context Manager 仍分别检查 SQL 与 SPARQL 的可见权限 |

[Orchestrator](../../packages/context-manager/src/coa_serve/orchestrator.py)有两条进入路径。

1. **自动路由。** `ROUTER_ENABLED` 默认开启。路由器依据数据源构成和问题选择执行计划，可直接选择结构化查询，也可在指标未命中后进入 Tier 2。若指标只覆盖部分问题，`DeclinedMetricContext` 可携带 SQL 模板、维度、说明和剩余条件。直接 SQL 生成器在公式可用且来源兼容时沿用该定义。
2. **指定层级或使用级联。** 固定层级、关闭路由器等场景进入 `_run_cascade`。未固定层级时，可根据源清单跳过无结构化源的 Tier 2。在结构化源与文档并存的命名空间，[按问题剪枝](../../packages/context-manager/src/coa_serve/tier2/skip/aoss_provenance.py)只有在扩大检索范围能证明来源标记有效、且最相关的类全部无映射时才跳过。无命中或查询异常时不据此跳过。指定层级或策略会停用这项按问题剪枝。

**同名参数的含义取决于入口。** `strategy="deep-reasoning"` 选择 Tier 2 的 SQL Agent，`mode="deep-reasoning"` 选择 Tier 3 的推理模式。另一个容易混淆的名字是 `nl_to_sparql`。在公开 `strategy` 中它直查 RDF，而 [Tier 3 同名内部工具](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/structured_tool.py)绑定的是 `StrategyOption.ONTOP`，最终执行 SQL。

<a id="selection"></a>

## 3　如何选择执行策略

### 3.1　四个引擎与三种组合方式

`QueryStrategy` 共有七个值。单独指定 `nl_to_sql`、`ontop`、`nl_to_sparql` 或 `deep-reasoning` 时，执行器按名称选取一个已注册引擎，仍须满足其运行前提和授权要求。其余三个值按后端能力筛选候选，排除 SQL Agent。

| 命名空间的结构化后端 | `nl_to_sql_first` 默认顺序 | `ontop_first` 顺序 | `best` 并行候选 |
|---|---|---|---|
| 只有 SQL | 直接 SQL → Ontop | Ontop → 直接 SQL | 直接 SQL、Ontop |
| 只有 RDF_SPARQL | 原生 SPARQL | 原生 SPARQL | 原生 SPARQL |
| SQL 与 RDF_SPARQL 并存 | 直接 SQL → 原生 SPARQL → Ontop | Ontop → 原生 SPARQL → 直接 SQL | 三者全部 |

顺序来自 [main.py 的注册列表](../../packages/context-manager/src/coa_serve/main.py)和 [`_strategies_for`](../../packages/context-manager/src/coa_serve/tier2/strategy.py) 的稳定排序。先将指定引擎移到最前，其余保留注册顺序。未传后端集合时按 SQL 处理，显式传空集合时组合策略没有候选。

- **顺序执行**通常在首个可接受结果处停止。混合链中若遇到低置信度的非空结果，会先留存，再尝试后续策略。详见[结果判定](#results)。
- **并行执行**为每个候选单独记录轨迹，共享请求截止时间，单策略另有 90 秒上限。淘汰无效候选后，普通答案优先于明确拒答，再按直接 SQL、原生 SPARQL、Ontop 的固定顺序选取，同优先级才比较置信度。只合并胜者的执行轨迹，并追加 `t2.strategy_selected`。

例如，`best` 收到直接 SQL 的非空结果 0.65 和 Ontop 的非空结果 0.92，若两者都通过检查且都没有拒答，选直接 SQL。若前者是 0.20 的**零行**结果，则先被淘汰，选 Ontop。

### 3.2　自动路由何时追加 SQL Agent

[默认配置](../../packages/context-manager/src/coa_serve/config.py)为 `ROUTED_SQL_MODE=writer_first`。当路由器直接选中结构化计划、没有 RDF 后端、没有指定策略且当前不是任务步骤时，编排器先运行默认策略链，再按下列条件决定是否调用 SQL Agent。

- 没有答案、没有结果行、唯一一行全为 0 或 NULL，或组装后的分数低于 `ROUTED_SQL_AGENT_BELOW`（默认 0.6），可追加一次 Agent 尝试。明确的最终拒答到此结束。
- Agent 有行，或原答案没有行时，才用其有效响应替换原答案。Agent 未给出响应时保留原答案，权限拒绝继续上抛。
- 配置为 `agent` 时，在上述适用场景直接调用 Agent。由 Tier 1 转入的查询保留常规策略选择，以便传递指标定义。固定 `tierOverride: 2` 也不会触发这套自动补查逻辑。

因此，**0.6 用于判断是否追加 SQL Agent，0.3 用于筛选低置信度结果**。二者作用于不同阶段。参见 [路由回归测试](../../packages/context-manager/tests/unit/test_orchestrator_routing.py)。

<a id="engines"></a>

## 4　从本体到可执行查询

TBox 描述类、属性及关系。ABox 表示具体实例。索引帮助定位相关概念，映射或图源绑定决定这些概念能从哪里读取。三条常规路径使用本体的方式不同。

| 策略 | 模型看到的主要上下文 | 模型产物 | 最终执行位置 |
|---|---|---|---|
| `nl_to_sql` | 向量检索命中的已映射本体类及相关表、列、外键、业务词汇和可用指标公式 | SQL | SQL 执行器 |
| `ontop` | SQL 后端可映射的类、属性与关系 | SPARQL | VKG 依 OWL 和 R2RML 重写，SQL 执行器执行 |
| `nl_to_sparql` | 绑定 RDF 源的类、谓词、层级和可用名称 | SPARQL | 注册的数据图端点 |

### 4.1　直接生成 SQL

[NLtoSQLStrategy](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py)负责策略编排、执行、校验与纠错；[SQLGenerator](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/sql_generator.py)负责检索相关模型上下文并生成 SQL。它的自然语言理解不是“查一张固定词典，再按模板拼 SQL”，而是通过语义检索缩小相关模型范围，再让语言模型在明确的表结构上下文中解释问题。

```mermaid
sequenceDiagram
    participant Q as 用户问题
    participant G as SQLGenerator
    participant V as OpenSearch 本体类索引
    participant O as 外键与本体关系图
    participant L as 语言模型
    participant S as NLtoSQLStrategy
    participant F as SQL 防火墙与授权
    participant D as SQL 数据源

    Q->>G: 自然语言问题
    G->>G: 生成或复用问题向量
    G->>V: 检索本 Namespace 内相关、可映射到 SQL 的类
    V-->>G: 相关类及其表列、描述、同义词和来源
    opt 需要补全关联路径
        G->>G: 按外键补充关联表
        G->>O: 从命中类沿本体关系扩展一跳
        O-->>G: 关联类、关系及其映射列
    end
    G->>L: 原问题、相关 Schema 上下文、指标定义和 SQL 方言
    L-->>G: SQL 草案与置信度
    G-->>S: SQL 草案
    S->>F: 解析语句、核对表列与访问范围
    F-->>S: 允许的 SQL 或拒绝原因
    alt 检查通过
        S->>D: 执行通过检查的 SQL
        D-->>S: 查询结果
        opt 执行失败或可疑空结果且预算允许
            S->>L: 错误信息和上一轮 SQL，要求修正
            L-->>S: 新 SQL
            S->>F: 对新 SQL 重新检查
        end
    else 检查失败
        Note over S,D: 不向数据源执行被拒绝的 SQL
    end
```

**本体是否参与？参与，但不是完整 TBox 翻译链。** SQL 路径先按问题向量从 OpenSearch 检索本 Namespace 中有 SQL / R2RML 来源映射的本体类。索引文本包含类名、定义、替代名称或业务同义词，以及可映射的表列上下文。随后用外键关系和可选的一跳本体关系扩展上下文，让生成器有机会看到问题中没有直接点名的中间表。`SQLGenerator` 不会像 `ontop` 那样把问题翻译成 SPARQL，再让 OWL 与 R2RML 将图模式重写为 SQL。

**是否有词汇表？没有单独的精确匹配词表。** 业务词汇来自目录审核过的描述、同义词、术语以及已发布本体上的 `rdfs:label`、`rdfs:comment`、`skos:altLabel` 等内容；这些信息被带入索引和相关 Schema 上下文。向量检索用于找相关概念，语言模型再结合表名、列名、数据类型和关系解释问句。另有未映射术语提示，要求模型对无法由 SQL 表达的概念拒绝回答。它不是完整的固定词条到字段映射，也不保证每个说法都唯一命中；低质量或歧义的元数据仍需审核和问句验收。

NLU 因此主要发生在模型生成这一步：模型把“业务对象、要返回的信息、过滤条件、关联路径和聚合要求”从问句中解释出来，直接写成 SQL。这个路径没有先输出一个保证正确的标准语义计划；生成置信度也不等于语义已被证明。生成后仍由策略做 SQL 解析、防火墙和授权范围检查；只有通过检查的语句才交给数据源。语法与访问范围检查不能单独证明业务含义完整，复杂问题要对照原问题、SQL 和预期结果复核。

基本顺序可概括为：

1. **定位相关模型**：生成或复用问题向量，检索当前 Namespace 中已映射到 SQL 的类。只检索到不可执行概念，或没有找到可用表时，不继续猜表生成。
2. **扩展查询上下文**：读取命中类对应的物理表、列、类型、主键、描述、同义词和来源；再按外键及可用的一跳本体关系补充关联表列。检索命中受数量和上下文预算限制，不代表把 Namespace 内所有模型交给生成器。
3. **理解并生成**：把原问题、相关 Schema、可用的指标定义和目标 SQL 方言交给模型。模型同时完成问题解释和 SQL 编写，不依靠一个独立的确定性词条映射步骤。
4. **检查与执行**：策略解析生成 SQL，核对实际表和列、来源路由、访问规则与结果限制；通过后才执行。失败或可疑空结果时，在预算允许的范围内带反馈重试，每条新 SQL 都重新检查。

可选的 `SERVE_NL2SQL_VOTE_K` 默认为 1，最大 5。启用后，同一上下文生成多个 SQL 候选，按结果行的多重集合投票。这是直接 SQL 引擎内部的选择，和跨引擎的 `best` 分开执行。

### 4.2　Ontop 虚拟知识图谱

[OntopStrategy](../../packages/context-manager/src/coa_serve/tier2/ontop/strategy.py)使用本体两次。第一次约束自然语言翻译，第二次把图模式映射到关系数据。

```mermaid
sequenceDiagram
    participant S as OntopStrategy
    participant B as 本体索引与 Neptune
    participant L as NLtoSPARQL
    participant V as VKG / Ontop
    participant E as SQL 防火墙与执行器
    S->>B: 检索相关概念
    S->>L: 问题、检索命中、权限上下文
    L->>B: 读取 SQL 后端的类、属性和关系
    L->>L: 生成 SPARQL 并校验语法与本体术语
    L-->>S: 通过校验的 SPARQL
    S->>V: 提交图模式
    V-->>S: 翻译结果、来源表引用与本体版本
    alt 版本冲突或没有表映射
        S->>S: 记录原因，跳过 SQL 执行
    else 映射有效
        S->>E: 校验 SQL、授权、限定来源后执行
        E-->>S: 行、列和截断信息
    end
```

- [TBoxContextBuilder](../../packages/context-manager/src/coa_serve/tier2/ontop/tbox_context.py)对小命名空间优先取完整的可用上下文，较大范围按命中实体取相关子集。[翻译器](../../packages/context-manager/src/coa_serve/tier2/ontop/nl_to_sparql.py)可根据校验错误再生成两次，单次翻译流程默认共用 60 秒预算。
- [VKGTranslator](../../packages/context-manager/src/coa_serve/tier2/ontop/vkg_translator.py)检查翻译结果的版本和表引用。部分编译错误可触发一次简化重写。已确认的版本不一致会记录 `vkg_version_skew`，此时重复生成 SPARQL 无法修复映射版本。
- 若没有读表，空计划与占位计划分开处理。占位计划可能带 `uselessVariable`，但针对已映射类的有效 `ASK` 也可能使用相同别名。应检查表引用与执行轨迹，不能仅凭列名判定。

### 4.3　原生 RDF 查询

[SparqlStrategy](../../packages/context-manager/src/coa_serve/tier2/sparql/strategy.py)直接访问实例图。仅在 Neptune 中有本体定义，还不足以查到业务实例。

1. 校验命名空间查询权限，检索 `RDF_SPARQL` 类。[NativeNLtoSPARQL](../../packages/context-manager/src/coa_serve/tier2/sparql/nl_to_sparql.py)使用图源专用的上下文与校验器，排除授权禁止的属性。没有绑定类时记录 `sparql_strategy_misconfigured`。
2. 按内部 `options.dataSourceId`、检索命中的图类来源、命名空间内唯一图源的顺序确定目标。前者是内部选项，MCP `query` 没有公开该参数。多源且无法确定目标时停止，不任意选源。
3. 从注册表核实源类型、状态、`queryable` 和配置。按数据源授权约束、命名图范围及结果上限检查 SPARQL。必要时核对图中实际存储的术语与标签，改写后再次检查。
4. 在源端点执行通过检查的 SPARQL。返回绑定行、数据源 ID 和实际 SPARQL，SQL 字段为空。此路径不调用 VKG 重写。

### 4.4　有执行预算的 SQL Agent

[AgenticStrategy](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/agentic_strategy.py)为每次请求建立 `TableCatalog`，由 `SqlAgent` 迭代查找表结构、编写 SQL、执行并依据结果修正。可选的本体图工具帮助找关联。只有 `SqlExecutionService` 能向引擎提交语句，返回的是实际执行过的 SQL 和行。

该实现面向**单数据源**，未走常规路径的跨源表名限定流程。需要跨源关联时，应先确认 `nl_to_sql` 或 `ontop` 的映射、源配置与联邦执行能力。

<a id="results"></a>

## 5　授权、结果判定与回退

### 5.1　执行权限和结果可见性

| 检查点 | 处理方式 |
|---|---|
| 命名空间 | MCP 解析调用者及授权。Context Manager 根据身份和组解析有效权限，图源策略复用命名空间授权入口 |
| SQL 执行前 | [SQLFirewall](../../packages/context-manager/src/coa_serve/tier2/sql_firewall.py)解析语句，检查只读安全、Cedar 权限、表允许列表和列拒绝列表。直接 SQL 与 Ontop 生成的 SQL 均经过检查 |
| SQL 分发 | [表名限定](../../packages/context-manager/src/coa_serve/tier2/table_qualifier.py)解析来源，防止同名表误选。[CompositeQueryExecutor](../../packages/context-manager/src/coa_serve/clients/composite_executor.py)依配置分发，例如符合条件的单源 JDBC 直连、跨源 Athena 联邦执行 |
| RDF 执行前 | [SPARQLFirewall](../../packages/context-manager/src/coa_serve/tier2/sparql/firewall.py)检查只读查询、命名图、禁止谓词、结果上限及适用的超时约束，拒绝跨端点 `SERVICE` |
| 结果返回前 | 生成语句需开启调试信息。SQL 的 `queryUsed` 还需 `viewSource`，SPARQL 的 `sparqlGenerated` 还需 `viewOntology`。[可见性处理](../../packages/context-manager/src/coa_serve/schema_visibility.py)还会裁剪表名、轨迹详情等内容 |

防火墙判定语句结构不安全时，该语句不会执行，策略可能返回未命中。策略执行器收到 `AccessDeniedError` 或 `AmbiguousReferenceError` 时终止当前策略选择并上抛，串行和并行都不能用另一个成功候选覆盖该异常。图源限制无法落实时，原生 SPARQL 策略也可能记录 `sparql_grant_restricted` 并停止该路径。

### 5.2　先选候选，再决定是否交付

下表中的分数均指响应组装前的策略分数。第一步由 [StructuredQueryTier](../../packages/context-manager/src/coa_serve/tier2/strategy.py) 选择候选，第二步由 [`_run_tier2`](../../packages/context-manager/src/coa_serve/orchestrator.py) 决定是否返回。

| 执行观察 | 候选处理 | 外层结果 |
|---|---|---|
| 生成器返回 `CANNOT_ANSWER` | 直接 SQL 或 Ontop 可返回 `StrategyDeclined`，记为 `cannot_answer`，继续候补 | 所有策略都未命中时按调用路径回退 |
| 零行且分数 < 0.3 | 淘汰，原因为 `empty_low_confidence` | 固定 Tier 2 也无法保留该候选 |
| 零行且分数 ≥ 0.3 | 可以采纳 | 可以返回空表。自动路由的 SQL Agent 补查规则仍可能生效 |
| 有行但分数 < 0.3 | 顺序链含原生 SPARQL 时暂存其中最高分并继续。纯 SQL 顺序链可以直接结束 | 一般在外层放弃，固定 Tier 2 可保留。此时不会重新打开已结束的策略链 |
| Ontop 无表映射 | 空计划无结果。聚合占位通常以 `degenerate_no_mapping` 淘汰 | 无后续层级、无更好答案的顺序链可能返回占位行。不得当作业务计数 |
| `NOT_ANSWERABLE_RANGE` | 相关期间不在数据覆盖范围内 | 最终拒答，返回文字原因、零置信度，不返回伪造的数据行 |
| `NOT_ANSWERABLE_FIELD` | 表中缺少所需字段 | 自动路径有文档时可交 Tier 3，无文档时按最终拒答处理。固定 Tier 2 时不升级 |

两类 `NOT_ANSWERABLE` 都要求特定的常量 SELECT、单行和唯一的 `answer` 单元格，避免把真实业务文本识别成拒答。最终拒答与“查询成功但没有匹配订单”具有不同的业务含义。

**所有候选都未被采纳时**，自动路由的独立结构化问题可升级至 Tier 3 深度推理，组件不可用时可走标准 Tier 3。复合问题的子任务保留空结果以控制总预算。固定 `tierOverride: 2` 时，Context Manager 抛出 `NoResultError`（404），[MCP 适配层](../../packages/mcp-server/src/coa_mcp/server.py)专门将该错误转换成成功的空响应。

### 5.3　结果组装与客户端读取

普通候选先按 `maxResults` 限制行数，再按条件运行 SHACL 规则校验。默认不阻断，启用阻断时可扣留违规行。内部请求只能提高阻断要求，不能关闭部署已启用的阻断。可分别查看 `shacl_validate` 和 `shacl_blocking`。

[ResponseAssembler](../../packages/context-manager/src/coa_serve/response_assembler.py)为直接 SQL 和 SQL Agent 保留策略分数。Ontop 与原生 SPARQL 共用另一条组装路径，真实零行结果的分数乘以 0.5，因规则扣留全部行则单独说明。由此，原始 0.4 的 SPARQL 空结果可通过 0.3 门槛，最终展示 0.2。

读取 MCP 的 `structuredContent.result` 可取得工具返回包。其 `state` 属于 MCP，内部的 `result` 才是查询结果。优先看 `tier`、`resultRows`、`confidence`、`trace` 以及可能存在的 `synthesizedAnswer`。Context Manager 还会在 `metadata.strategy` 记录引擎名，该字段属于实现附加信息。Ontop 能提供实际 VKG 版本时填 `ontologyVersion`，原生 SPARQL 可在 `dataSources` 标出执行源。

[返回包规范化](../../packages/mcp-server/src/coa_mcp/contracts.py)在 `resultRows=[]` 且无支持内容时标记 `EMPTY`。因此，**仅凭 EMPTY 无法判断业务上确实没有订单**。固定层级未命中也会得到这个状态，且转换后的空包可能没有层级和轨迹。应同时核查是否有成功的执行步骤、返回行数和规则扣留记录。

<a id="example"></a>

## 6　同一个订单问题如何验证三条路径

沿用[本体驱动查询的 S2 样例](./coa-native-ontology-query.md#ontop)。假设关系库和 RDF 图中有同一批事实、相同的订单标识和可见范围。以下是 MCP `query` 的 `arguments`，命名空间 UUID 仅作示例，调用时替换为对应数据源所在的实际命名空间。

```json
{
  "namespaceId": "00000000-0000-4000-8000-000000000001",
  "query": "供应商 X 关联了哪些订单？不限支付状态，只返回订单号，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_sql",
  "execute": true,
  "maxResults": 100,
  "includeDebugInfo": true
}
```

对照时保持问题和行数上限一致。先在关系库命名空间分别指定 `nl_to_sql` 和 `ontop`，再切到绑定相同事实的 RDF 命名空间，指定 `nl_to_sparql`。

| 检查项 | 直接 SQL | Ontop | 原生 SPARQL |
|---|---|---|---|
| 关联路径 | 订单表经明细表、产品表连接供应商表 | 先构造订单到供应商的图模式，再由 R2RML 展开连接 | 在数据图中沿已存储谓词匹配实例 |
| 去重位置 | `SELECT DISTINCT o.order_id` | SPARQL 投影要求订单号去重，检查重写后的结果 | `SELECT DISTINCT` 只投影订单号，避免把产品一并投影 |
| 执行证据 | `t2.sql.execute` | `t2.vkg.compile` 和 `t2.vkg.execute` | `t2.sparql.firewall` 和 `t2.sparql.execute` |
| 语句可见时 | 核对 `queryUsed` | 先看 `sparqlGenerated` 的业务约束，再看 `queryUsed` 的物理关联 | 核对 `sparqlGenerated` 和 `dataSources` |

下列 SQL 表达样例的核对逻辑，实际生成的别名、表限定名和连接次序可以不同。

```sql
SELECT DISTINCT o.order_id
FROM sales_order AS o
JOIN order_line AS l ON l.order_id = o.order_id
JOIN product AS p ON p.product_id = l.product_id
JOIN supplier AS s ON s.supplier_id = p.supplier_id
WHERE s.supplier_id = 'X'
ORDER BY o.order_id
```

**预期恰好三行，订单号集合为 O001、O003、O004。** O001 的 A、C 两个产品都来自 X，应只出现一次。O003 是取消单，题目没有支付状态限制，应保留。O004 的产品 A 也来自 X。验证时同时比较行数和集合，防止去重错误被集合比较掩盖。

<a id="verification"></a>

## 7　排查与验证

从结果倒查时，先确认本次回答的层级，再找执行步骤，最后检查生成或编译过程。下表中的步骤名来自 [StepId](../../packages/context-manager/src/coa_serve/step_ids.py)，详情受调用者权限约束。

| 现象 | 先查什么 | 可核对的原生测试 |
|---|---|---|
| 指定了策略却没有 Tier 2 结果 | 是否也设置了层级，`routing.select` 是否选中其他计划，是否有结构化源 | [路由与 SQL Agent 触发条件](../../packages/context-manager/tests/unit/test_orchestrator_routing.py) |
| 直接 SQL 缺订单或重复 | 检索表是否包含中间表，`t2.sql.generate` 与 `t2.sql.execute` 的尝试次数、过滤值、去重粒度 | [SQL 生成与纠错](../../packages/context-manager/tests/unit/test_nl_to_sql_strategy.py) |
| SPARQL 已生成却没有 SQL 执行 | 分辨 `t2.vkg.validate`、`t2.vkg.compile` 失败与 `t2.vkg.execute` 跳过，检查版本和映射 | [Ontop 重试与版本检查](../../packages/context-manager/tests/unit/test_ontop_strategy.py) |
| RDF 端点没有收到查询 | 按顺序检查类绑定、来源 ID、源验证状态、命名图和禁止谓词 | [RDF 源选择与防火墙](../../packages/context-manager/tests/unit/test_sparql_strategy.py) |
| 并行结果没有选择最高分 | 查看 `t2.strategy_selected`，核对是否拒答、空结果或按固定优先级胜出 | [串行候补与并行选择](../../packages/context-manager/tests/unit/test_strategy.py) |
| 返回空结果或文字拒答 | 区分生成器放弃、执行零行、SHACL 扣留、最终拒答及固定层级未命中 | [无法回答的处理](../../packages/context-manager/tests/unit/test_tier2_cannot_answer.py) · [编排器验收](../../packages/context-manager/tests/unit/test_orchestrator.py) |

跨策略结果不一致时，先确认三个查询是否读取同一批业务事实、相同版本和相同授权范围。再逐项核对订单粒度、供应商标识、关联方向和过滤条件。只有在这些前提一致时，比较三个引擎的输出才有意义。
