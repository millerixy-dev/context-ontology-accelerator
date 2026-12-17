# 原生 COA v0.4.0 的 Tier 3 推理引擎

**一次 MCP `query` 可以触发多轮检索。** 在深度推理模式下，COA 可以自行分解查询、选择内部工具、复用 Tier 1 的指标计算与 Tier 2 的结构化查询，最后综合证据回答问题。

本文基于本地 v0.4.0 源码静态分析。第六节展示假设的执行轨迹，第八、九节讨论 [OSS v0.7](./v0.7/coa-oss-system-design.md) 的扩展与分工。未在 Bedrock 和 Neptune 部署中实测。基础查询场景见[原生 COA 的本体驱动查询](./coa-native-ontology-query.md)。

## 一、Tier 3 的整体架构

| 部署策略 | 实现方式 | 核心能力 |
|---|---|---|
| `hand-rolled` | 自研检索与生成 | 并行执行向量检索和 RDF 图遍历，再由 LLM 综合 |
| `lexical-baseline` | AWS GraphRAG Toolkit | 基于知识图谱的检索与生成，代码默认策略 |
| **`deep-reasoning`** | **自研 Agentic Reasoning** | **问题分解、工具选择、多步检索、证据综合** |

### 系统架构图

```mermaid
flowchart TB
    A["外部 Agent"] --> M["MCP query"] --> O["Context Manager / Orchestrator"]
    O --> T1["Tier 1 · 指标计算"]
    O --> T2["Tier 2 · 结构化查询"]
    O --> Mode
    subgraph T3["Tier 3 · 检索与推理"]
        Mode{"执行模式"} -->|Standard| K["KnowledgeRetriever"]
        Mode -->|Deep Reasoning| AR["AgenticRetriever"]
        AR --> D["DecompositionPlanner"] --> C["ReasoningController"]
        C <--> P["BedrockStepPlanner"]
        C <--> X["AccumulatedContext"]
        B["BudgetClock"] --> C
        C --> R["ToolRegistry"]
        K --> S["Synthesizer"]
        X --> S
    end
    R -->|metric_lookup| T1
    R -->|结构化工具| T2
    R --> G["本体、属性图、向量索引与文档"]
    S --> Answer["答案与证据"]
    style C fill:#dbeafe,stroke:#2563eb
    style P fill:#fef3c7,stroke:#d97706
    style R fill:#dcfce7,stroke:#16a34a
```

标准路径由 [KnowledgeRetriever](../../packages/context-manager/src/coa_serve/tier3/knowledge_retriever.py) 收集上下文并一次综合答案。深度推理由 Python 异步控制器管理循环，Amazon Bedrock 模型参与问题分解、下一步规划、充分性判断和答案生成。

[部署配置](../../packages/context-manager/src/coa_serve/config.py#L116) 决定默认策略。请求可指定执行模式，自动路由也可选择深度推理或在结果不足时升级。若深度推理组件未能构建，[Orchestrator](../../packages/context-manager/src/coa_serve/orchestrator.py#L5527) 会使用标准 Tier 3 路径。

## 二、推理引擎的核心组件

| 组件 | 职责 | 源码 |
|---|---|---|
| AgenticRetriever | 管理一次完整的深度推理会话 | [retriever.py](../../packages/context-manager/src/coa_serve/tier3/agentic/retriever.py#L303) |
| DecompositionPlanner | 判断是否需要拆分独立子问题 | [decompose.py](../../packages/context-manager/src/coa_serve/tier3/agentic/decompose.py) |
| **ReasoningController** | **控制推理循环、选择工具、判断停止条件** | [controller.py](../../packages/context-manager/src/coa_serve/tier3/agentic/controller.py#L413) |
| BedrockStepPlanner | 通过 LLM 规划下一步，判断证据是否充分 | [planner.py](../../packages/context-manager/src/coa_serve/tier3/agentic/planner.py#L435) |
| ToolRegistry | 注册和管理内部工具 | [registry.py](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/registry.py) |
| AccumulatedContext | 保存检索证据和中间状态 | [context.py](../../packages/context-manager/src/coa_serve/tier3/agentic/context.py) |
| BudgetClock | 控制时间与执行预算 | [budget.py](../../packages/context-manager/src/coa_serve/tier3/agentic/budget.py) |
| Synthesizer | 综合证据，生成最终答案 | [synthesizer.py](../../packages/context-manager/src/coa_serve/tier3/synthesizer.py#L815) |

```text
ReasoningController          推理过程控制
  ├── BedrockStepPlanner     提出候选动作
  ├── ToolRegistry           提供可执行工具
  └── AccumulatedContext     保存证据与候选答案
```

从设计模式看，这个过程结合了 Plan-and-Execute 的问题分解和 ReAct 的逐步行动与观察。模型提出建议，控制器决定哪些动作可以执行。

## 三、推理循环如何实现？

核心逻辑见 [ReasoningController._run_loop()](../../packages/context-manager/src/coa_serve/tier3/agentic/controller.py#L554)。

```mermaid
flowchart TD
    A["自然语言问题"] --> B["分解问题并准备本体上下文"]
    B --> D["按配置预检索证据"]
    D --> E{"证据充分？"}
    E -->|是| S["综合答案，说明证据缺口"]
    E -->|否| F["模型提出候选动作"]
    F --> G["控制器选择工具"]
    G --> H["校验参数，应用本体关系约束"]
    H --> I["执行工具，累积证据"]
    I --> J{"满足停止条件？"}
    J -->|否| F
    J -->|是| S
    O["Ontology"] -.-> H
    T["Tool Registry"] -.-> G
    M["Budget Clock"] -.-> J
    style F fill:#fef3c7,stroke:#d97706
    style G fill:#dbeafe,stroke:#2563eb
    style I fill:#dcfce7,stroke:#16a34a
```

### 1. 问题分解（Decomposition）

> 查询供应商 X 涉及的订单金额，并查找采购合同中关于延期交付的赔偿条款。

```text
原始问题
  ├── 子问题一
  │     └── 供应商 X 涉及的订单金额是多少？
  └── 子问题二
        └── 供应商 X 的延期交付赔偿条款是什么？
```

[DecompositionPlanner](../../packages/context-manager/src/coa_serve/tier3/agentic/decompose.py) 判断子问题能否独立求解。独立问题可以[并行执行](../../packages/context-manager/src/coa_serve/tier3/agentic/retriever.py#L1290)，各自积累证据后汇合。分解失败时保留原问题继续执行。

### 2. 预检索（Prefetch）

```text
AgenticRetriever
  ├── 预加载本体
  ├── 语义检索与实体定位
  └── Prefetch
        ├── Metric Lookup
        ├── NL to SQL
        └── Read Documents
```

按数据源、配置和权限，[预检索](../../packages/context-manager/src/coa_serve/tier3/agentic/retriever.py#L797)可以先获取指标、SQL 结果或相关文档。若证据已充分，可跳过后续循环直接综合答案。

### 3. 规划下一步（Step Planning）

[propose_steps()](../../packages/context-manager/src/coa_serve/tier3/agentic/planner.py#L485) 根据当前子问题、可用工具及参数、已加载的本体、历史检索结果和候选答案提出下一步动作。例如，已找到合同名称却缺少条款原文时，可以继续读取合同。

### 4. 执行工具（Tool Execution）

控制器检查工具可用性、输入参数、本体关系、重复尝试和剩余预算。多个候选动作同时可用时，[选择函数](../../packages/context-manager/src/coa_serve/tier3/agentic/controller.py#L1238)按以下优先级稳定排序，同级保留模型建议的顺序。

```text
Retrieval Strategy    已有检索策略
        ↓
Prepared Template     预定义模板
        ↓
Ad-hoc Action         临时动作
```

### 5. 判断证据是否充分（Sufficiency Assessment）

[推荐配置](../../packages/context-manager/src/coa_serve/tier3/agentic/defaults.py)启用 `singleCallSteps`，允许模型在同一次规划调用中判断是否停止。以下伪代码展示单个子问题的控制逻辑，省略并发、预检索和异常处理。

```python
while budget_available():
    candidates = propose_steps(question, evidence, tools)
    if sufficient(candidates, evidence):
        break
    action = select_and_validate(candidates)
    result = invoke(action)
    evidence.accumulate(result)
    if no_progress(evidence):
        break

answer = synthesize(question, evidence)
```

## 四、Tier 3 有哪些内部工具？

外部 Agent 通过 MCP 调用 COA。深度推理循环在 Serve 进程内使用独立的 [ToolRegistry](../../packages/context-manager/src/coa_serve/tier3/agentic/factory.py#L120)，无需逐步回调 MCP。

```text
外部 Agent
  └── MCP Tool Registry
        ├── describe_schema
        ├── graph_traversal
        ├── translate_sparql
        └── query
              └── Tier 3 AgenticRetriever
                    └── Internal Tool Registry
                          ├── ontology_lookup
                          ├── graph_traversal
                          ├── vector_search
                          ├── nl_to_sql
                          ├── nl_to_sparql
                          ├── metric_lookup
                          ├── find_documents
                          ├── search_documents
                          ├── read_document
                          ├── chunk_window
                          └── strategy:*
```

| 内部工具 | 功能 | 底层实现 |
|---|---|---|
| `ontology_lookup` | 获取业务本体 | RDF 本体或文件 |
| `graph_traversal` | 查询邻居、关系类型和关联证据 | Neptune LPG + openCypher |
| `vector_search` | 语义相似度检索 | OpenSearch |
| `strategy:*` | 七种 GraphRAG 检索策略 | AWS GraphRAG Toolkit |
| `find_documents` | 按实体名称寻找文档 | 图谱与文档索引 |
| `search_documents` | 搜索相关文档集合 | OpenSearch |
| `read_document` | 读取文档内容 | 已注册文档源 |
| `chunk_window` | 扩展文本片段上下文 | Neptune，默认关闭 |
| `metric_lookup` | 查询已定义指标 | 复用 Tier 1 |
| `nl_to_sql` | 直接生成 SQL | 复用 Tier 2 |
| `nl_to_sparql` | 用 SPARQL 查询虚拟知识图谱 | 复用 Tier 2 Ontop |

工具根据部署端点、数据源、请求选项和调用者权限开放。可用工具会在[每次请求中筛选](../../packages/context-manager/src/coa_serve/tier3/agentic/retriever.py#L413)。

### 两个同名的 graph_traversal

| 对比项 | MCP 工具 | Tier 3 内部工具 |
|---|---|---|
| 实现类 | [GraphTraverser](../../packages/context-manager/src/coa_serve/tier3/graph_traverser.py) | [GraphTraversalTool](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/graph_tool.py#L4) |
| 图模型 | RDF | LPG 属性图 |
| 查询语言 | SPARQL | openCypher |
| 数据内容 | Neptune 本体语义图 | Neptune 中由 GraphRAG Toolkit 构建的知识图谱 |
| 调用者 | 外部 Agent | 内部推理控制器 |

内部图遍历提供四种模式。

| 模式 | 功能 |
|---|---|
| `keyword` | 根据关键词定位实体 |
| `uris` | 从已知实体扩展一跳关系 |
| `edge_types` | 发现实体已有的关系类型 |
| `edge_typed` | 沿指定关系类型遍历并返回相关证据 |

另一个同名差异是 [内部工具注册](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/structured_tool.py#L472)将 `nl_to_sparql` 绑定到 `StrategyOption.ONTOP`，最终执行 SQL。Tier 2 对外的同名策略则直接查询 RDF 实例图。

## 五、Tier 3 如何实现本体驱动推理？

### 5.1 本体加载

```text
AgenticRetriever
  └── Ontology Lookup
        ├── OntologyGraphSource
        │     └── Neptune RDF
        └── File Source
              └── 本地本体文件
```

[本体数据源](../../packages/context-manager/src/coa_serve/tier3/agentic/ontology/source.py)默认使用图存储（`DEEP_REASONING_ONTOLOGY_SOURCE=graph`），推荐配置在推理前预加载本体。

### 5.2 基于本体选择关系

假设本体包含以下业务关系。

```text
Order
  └── hasLine → OrderLine
        └── forProduct → Product
              └── suppliedBy → Supplier
```

若模型提出 `relatedTo`、`suppliedBy`、`mentionedIn`、`forProduct`，控制器会根据已解析的本体处理候选关系。

| 关系模式 | 行为 |
|---|---|
| `soft_prior`（默认） | 将 suppliedBy、forProduct 排到前面，保留其他关系 |
| `strict` | 有匹配时只保留匹配关系。全部不匹配时保留原始请求，避免把遍历条件清空 |

[关系过滤函数](../../packages/context-manager/src/coa_serve/tier3/agentic/controller.py#L1279)用于引导检索，不能充当权限白名单。原生属性图工具规范化关系名称后，与通用边的 `__RELATION__.value` 匹配。

预设计的 Neo4j 业务图还需要显式映射。以下为示例。

| Ontology | Neo4j LPG |
|---|---|
| SalesOrder | `:Order` |
| hasLine | `:HAS_LINE` |
| forProduct | `:OF_PRODUCT` |
| suppliedBy | `:SUPPLIED_BY` |
| orderAmount | `amount_cents` |

映射还需说明关系方向、标识键、属性类型和金额单位。查询时需按业务粒度去重并校验权限。

### 5.3 推理能力边界

| 能力 | 原生 Tier 3 |
|---|---|
| 本体引导的工具规划与图遍历 | 支持 |
| 多跳探索与多源证据综合 | 支持 |
| LLM 多步推理与结构化结果检查 | 支持 |
| SHACL 约束检查 | 可配置，见[验证入口](../../packages/context-manager/src/coa_serve/orchestrator.py#L5539) |
| 完整 OWL DL 演绎、通用业务规则演绎 | 推理循环未实现 |

这里的“推理”主要指根据本体和已有证据决定下一步查什么、何时停止，以及如何综合回答。

## 六、典型场景：供应商延期交付影响分析

### 用户问题

> 供应商 X 延期交付会影响哪些订单？涉及多少已支付订单金额？采购合同中规定了哪些赔偿责任？

### MCP 调用路径

```text
外部 Agent
  └── query
        └── Context Manager
              └── Tier 3
                    └── AgenticRetriever
                          ├── DecompositionPlanner
                          ├── ReasoningController
                          │     ├── ontology_lookup
                          │     ├── nl_to_sparql
                          │     ├── nl_to_sql
                          │     ├── find_documents
                          │     └── read_document
                          └── Synthesizer
```

### MCP 请求

```json
{
  "namespaceId": "sales",
  "query": "供应商 X 延期交付会影响哪些订单？涉及多少已支付订单金额？采购合同中规定了哪些赔偿责任？",
  "mode": "deep-reasoning",
  "includeSupporting": true,
  "includeDebugInfo": true
}
```

[MCP query 参数](../../packages/mcp-server/src/coa_mcp/server.py#L833)中有三个不同的选择。

| 参数 | 含义 |
|---|---|
| `mode: deep-reasoning` | 请求使用 Tier 3 多步推理 |
| `strategy: deep-reasoning` | 选择 Tier 2 内部的深度推理查询策略 |
| `tierOverride: 3` | 固定 Tier 3，执行模式另行决定 |

### 内部推理过程

沿用[评审稿的 S2 合成样本](./v0.4/coa-oss-review.md)，另假设已导入采购合同，当前身份可访问数据库和文档。下面是一种可能的调用顺序。

| 步骤 | 内部工具 | 目的 | 示例结果 |
|---|---|---|---|
| 1 | `ontology_lookup` | 理解订单、产品和供应商的关系 | 找到经明细到产品的路径 |
| 2 | `nl_to_sparql` | 通过 Ontop 查询关联订单 | O001、O003、O004 |
| 3 | `nl_to_sql` | 仅保留已支付订单，按订单号去重汇总 | O001、O004，共 600 元 |
| 4 | `find_documents` | 定位采购合同 | 找到相关合同 |
| 5 | `read_document` | 读取延期交付条款 | 获取条款原文 |
| 综合 | Synthesizer | 合并结构化数据与合同证据 | 区分已知事实和待核实事项 |

### 如何解读结果

**600 元是关联订单的已支付整单金额。** O001 的两行明细只计一次，O003 已取消。要确认实际影响，还需核对库存、预计到货日和订单交期。样本未提供真实合同条款，无法确定具体赔偿责任或损失金额。

## 七、推理引擎如何避免无限循环？

| 配置 | 代码默认值 | 含义 |
|---|---:|---|
| `DEEP_REASONING_TIME_BUDGET_S` | 30 秒 | 总体推理时间预算 |
| `DEEP_REASONING_MAX_STEPS` | 5 | 最大推理步数 |
| `DEEP_REASONING_PER_TOOL_TIMEOUT_S` | 30 秒 | 单个工具超时 |
| `DEEP_REASONING_MAX_FANOUT` | 5 | 最大分支扩展数量 |
| `DEEP_REASONING_SYNTHESIS_RESERVE_S` | 8 秒 | 为答案生成预留时间 |
| `DEEP_REASONING_MAX_NO_PROGRESS_STEPS` | 2 | 连续无进展限制 |
| `DEEP_REASONING_STABILITY_STEPS` | 2 | 答案稳定性判断步数 |

[控制器](../../packages/context-manager/src/coa_serve/tier3/agentic/controller.py#L554)区分五类停止原因，部分信号受[部署配置](../../packages/context-manager/src/coa_serve/config.py#L118)影响。

- `sufficiency_satisfied` 表示证据充分。
- `answer_stable` 表示候选答案达到稳定条件。
- `no_new_information` 表示继续检索没有新增有效信息。
- `max_steps_reached` 表示达到最大步数。
- `time_budget_expired` 表示时间预算耗尽。

因预算耗尽而停止时，仍需向用户说明证据缺口。

## 八、对 Neo4j 扩展架构的影响

**扩展建议**　保留原生推理控制器，为其增加两个内部工具。v0.7 首期仍以 Tier 2 的 Cypher 查询为主，下面的 Tier 3 接入属于后续方案。

```mermaid
flowchart TB
    A["外部 Agent · 业务任务规划"] --> Q["MCP query"]
    Q --> AR
    Q --> CS
    subgraph T3["Tier 3 · 原生推理框架"]
        AR["AgenticRetriever"] --> RC["ReasoningController"]
        RC <--> PL["StepPlanner"]
        RC --> REG["ToolRegistry"]
        REG --> O["Ontology Lookup"]
        REG --> G["Neo4j Graph Traversal · 拟新增"]
        REG --> C["NL to Cypher Tool · 拟新增"]
        REG --> S["NL to SQL Tool"]
        REG --> M["Metric Lookup"]
    end
    subgraph T2["Tier 2 · 结构化查询"]
        CS["CypherStrategy · 拟新增"]
        SQL["SQL Strategy"]
    end
    C --> CS
    S --> SQL
    M --> T1["Tier 1"]
    O --> J["Jena · TBox"]
    G --> MAP["Ontology-LPG Mapping"]
    CS --> MAP
    MAP --> N["Neo4j · ABox"]
    SQL --> DB["关系数据库"]
    style G fill:#dcfce7,stroke:#16a34a
    style C fill:#dcfce7,stroke:#16a34a
    style CS fill:#dcfce7,stroke:#16a34a
    style N fill:#dbeafe,stroke:#2563eb
```

### 建议增加的两个 Tier 3 内部工具

| 拟议工具 | 职责 | 实现参考 |
|---|---|---|
| `nl_to_cypher` | 将明确的业务子问题交给 Tier 2 CypherStrategy，返回去重键集或聚合结果 | [Structured Tool](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/structured_tool.py) |
| `neo4j_graph_traversal` | 从已知实体出发，按允许的方向和关系探索邻居、路径及证据 | [Graph Traversal Tool](../../packages/context-manager/src/coa_serve/tier3/agentic/tools/graph_tool.py) |

两者共享预设计的 LPG Schema、业务本体映射与授权范围。Neo4j 的实例由已有关系库导入器写入，无需增加文本知识抽取流程。原生工具依赖 GraphRAG Toolkit 的图结构，适配时需要替换查询模板和结果转换逻辑。

## 九、外部 Agent 与 COA 内部 Agent 如何分工？

| 能力 | 外部 Agent | COA Tier 3 |
|---|---|---|
| 理解整体业务目标 | 主责 | 接收查询目标 |
| 跨系统任务编排与业务决策 | 主责 | 提供决策证据 |
| 查询问题分解 | 可自行拆分 | 可在业务域内拆分 |
| 本体语义理解 | 通过 MCP 获取 | 引导规划与检索 |
| 数据源选择 | 可以指定策略 | 按可用工具和权限选择 |
| 结构化数据查询 | 委托 COA | 复用 Tier 1、2 |
| 证据综合 | 综合业务结果 | 综合本次查询证据 |

### 方式一　外部 Agent 自主规划

```text
外部 Agent
  ├── describe_schema
  ├── graph_traversal
  ├── query（Tier 2 / Cypher，扩展后可用）
  ├── query（Tier 2 / SQL）
  └── 综合业务结果
```

适合步骤和口径已经确定、需要逐步审核结果的任务。

### 方式二　外部 Agent 委托复杂查询

```text
外部 Agent
  └── query（mode = deep-reasoning）
        └── COA Tier 3
              ├── 分解查询
              ├── 加载本体
              ├── 选择内部工具
              ├── 多轮检索证据
              └── 综合查询结果
```

适合需要根据中间证据决定下一步查什么的问题。**外部 Agent 负责整体业务任务规划，COA Tier 3 负责业务域内的查询规划与推理。**
