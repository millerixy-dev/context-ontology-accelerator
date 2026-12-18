# 原生 COA v0.4.0 的 Tier 1 指标查询层设计

**设计基线**　AWS Context Ontology Accelerator `v0.4.0`（`9318d98a`），2026-12-18。本文依据该提交的服务实现、Smithy 合约与测试说明原生行为。订单算例使用本地 S1、S2 样本和示例指标定义，未连接 AWS 部署。原生图指标针对 RDF 数据源，Neo4j 接入另见 [OSS 扩展设计](./v0.7/coa-oss-system-design.md#kg)。

**Tier 1 用已经发布、调用者有权使用的指标定义回答问题。** “1 月已支付金额”与“供应商 X 关联订单的 1 月已支付金额”可以命中同一个指标名，却需要不同的计算范围。Tier 1 的关键判断是现有定义能否表达整句话。若遗漏供应商条件，即使 SQL 成功执行，返回的 800 元也会高于样例中正确的 600 元。

[架构](#architecture) · [调用入口](#entry) · [指标目录](#catalog) · [三条执行路径](#paths) · [授权与回退](#outcomes) · [订单算例](#orders) · [验证与排查](#verification)

<a id="architecture"></a>

## 1　架构与职责

| 层级 | 决定计算口径的依据 | 典型问题 |
|---|---|---|
| **Tier 1 指标查询** | 已发布的公式、参数、成员范围、分群和聚合规则 | 按已定义的支付口径，华东 1 月支付金额是多少？ |
| [Tier 2 结构化查询](./coa-native-tier2-query.md) | 本体、数据映射和可用的指标上下文，按问题生成 SQL 或 SPARQL | 已有支付指标没有供应商维度，如何只统计供应商 X 关联的订单？ |
| [Tier 3 检索与推理](./coa-native-tier3-reasoning.md) | 指标、结构化查询和文档等多种证据 | 结合合同条款，哪些付款可能存在争议？ |

Tier 1 可以执行 SQL，也可以通过指标引擎执行 SPARQL。判断层级要看计算规则从何而来。例如，按已发布的图分群统计家庭数属于 Tier 1，临时根据本体生成图模式查订单属于 Tier 2。

### 1.1　自然语言请求的执行顺序

```mermaid
flowchart TB
    Q["MCP query / REST Query"] --> O["Orchestrator 选择指标路径"]
    O --> G{"图指标可用且能完整绑定？"}
    G -->|是| E["EvaluateMetrics"]
    E --> A["指标值、分组、成员或明确拒答"]
    G -->|否| S{"有 SQL 后端？"}
    S -->|是| F{"可唯一组合片段指标？"}
    F -->|是| C["ResolvedCall → SQL Composer"]
    F -->|否或跳过| M{"单指标模板可执行？"}
    M -->|是| D["绑定声明的维度值"]
    D --> W["SQL 防火墙与执行计划"]
    C --> W
    W --> R["SQL 执行器"]
    R --> H["SHACL 处理与结果组装"]
    A --> H
    H --> U["Tier 1 QueryResult"]
    S -->|否| N["本层没有答案"]
    M -->|否| N
    N -->|允许回退| T["Tier 2，可携带获准的指标定义"]
    N -->|固定 Tier 1| X["NoResultError"]
```

图示为正常执行和未命中路径。预览、授权拒绝、执行错误和成员示例请求有各自的处理规则。入口见 [Orchestrator](../../packages/context-manager/src/coa_serve/orchestrator.py) 的 `_run_tier1_routes` 与 `_run_tier1`。当命名空间同时包含图源和 SQL 源时，先试图指标。只有图源时跳过两条 SQL 路径。

### 1.2　组件之间传递的对象

| 对象 | 关键内容 | 使用位置 |
|---|---|---|
| `MetricDefinition` | 指标 ID、名称、别名、命名空间、来源、SQL 模板，或片段及其成员空间 | 描述可供 SQL 路径使用的定义 |
| `MetricMatch` | 命中来源、不同指标数、匹配文本、剩余词、置信度、模板和维度 | 判断单指标模板能否执行 |
| `ResolvedCall` | 成员空间、条件、分组、逻辑关系、读取方式及度量 | 片段匹配器与 SQL 组合器之间的接口 |
| `BoundCall` / `GraphDecline` | 一次完整的图指标调用，或无法完整绑定的原因及已识别分群 | 图指标绑定器与指标服务之间的边界 |
| `DeclinedMetricContext` | 可转交的定义、未处理条件、来源及匹配类型 | 供 Tier 2 继续构造查询，不包含计算结果 |

定义见 [metric_types.py](../../packages/context-manager/src/coa_serve/tier1/metric_types.py) 和 [graph/binder.py](../../packages/context-manager/src/coa_serve/tier1/graph/binder.py)。编排器把本层响应和未执行的定义分开返回，防止下游将识别出的指标名称当作已计算的事实。

<a id="entry"></a>

## 2　调用入口与路由

### 2.1　从问题选择入口

| 调用方已知的信息 | MCP 工具 | 实际调用与返回 |
|---|---|---|
| 只有业务问题 | `query` | Context Manager 路由。进入 Tier 1 后才进行本层匹配，成功时返回 `tier=1` 的查询结果 |
| 希望单独验证指标层 | `query` 加 `tierOverride=1` | 绕过自动路由，通常只尝试 Tier 1。核对模板限定条件时需注意[固定层级的例外](#residual) |
| 希望检查可用的实体、指标、分群 | `get_metric_catalog` | 返回调用者可读的 SQL 与图模型目录。若要查单个指标定义，可用 `get_metric` |
| 已能准确填写实体、指标及过滤参数 | `compile_metrics` / `evaluate_metrics` | 直接编译或计算结构化指标调用，绕过自然语言匹配。计算返回 `status`、值或组，拒答时含 `code` |

两类请求使用不同的公开合约。自然语言入口为 [Query](../../models/src/main/smithy/serve.smithy)，结构化计算入口为 [EvaluateMetrics](../../models/src/main/smithy/metric-service.smithy)。直接调用 `evaluate_metrics` 不需要选择 Tier，也不应按 `query` 的 `resultRows` 格式解析其返回值。具体参数见 [MCP 工具注册](../../packages/mcp-server/src/coa_mcp/server.py)。

### 2.2　进入 Tier 1 的条件

- **自动路由。** 默认开启路由器。路由器可直接选择指标、结构化查询或知识检索，也可把指标查询安排为复合问题的一步。SQL 数据源支持常规 Tier 1，只有 RDF 源时还要启用并装配图指标路径。自动路由不会保证每个问题都先运行 Tier 1。
- **层级与模式。** `tierOverride=1` 走固定层级路径。单独的 `strategy` 选项只为 Tier 2 选择引擎。诊断 Tier 1 时应省略它，因为级联逻辑优先处理显式策略，与层级组合可能让 Tier 2 也参与。未固定层级、显式选择可用的 `mode="deep-reasoning"` 时，整次请求由 Tier 3 推理循环接管。
- **预览。** 对自然语言 `query`，同时给出 `tierOverride=1` 和 `execute=false` 才进入 [Tier 1 专用预览](../../packages/context-manager/src/coa_serve/query_preview.py)。模板预览到 SQL 授权为止。片段只复用有效值缓存或定义中声明的值，图标签只查缓存，图指标走编译接口。缓存未准备好时，预览可能没有语句。仅传 `execute=false` 不能保证图指标路径只编译。
- **内部结构化请求。** 在已配置指标 API 的部署中，[Serve 入口](../../packages/context-manager/src/coa_serve/main.py)还识别内部 `structuredRequest`，直接将调用转给指标引擎，再包装为 Tier 1 结果。MCP `query` 的公开签名没有这个参数。

<a id="catalog"></a>

## 3　指标定义如何进入查询层

### 3.1　定义来源与读取方式

[MetricResolver](../../packages/context-manager/src/coa_serve/tier1/metric_resolver.py)从 Neptune 读取 SQL 指标。普通模板与片段共用一次查询，读取位置不同。

| 定义形态 | 来源与载入规则 | 查询阶段得到什么 |
|---|---|---|
| 完整 SQL 模板 | 读取命名空间的受治理指标专用命名图，排除同名的普通导入本体。解析 `aiContext.synonyms`、`expressionDialects` 与来源信息 | 完整 SQL 和可绑定维度。优先采用 TRINO 表达式，无该方言时取第一项，见 [表达式选择](../../libs/common/src/coa_common/sql_safety.py) |
| SQL 片段 | 读取 `governed_envelope_graph(namespace)` 中的指标文档，解码 `FragmentMeasure` | `MemberSpace` 定义成员表和成员键，`FragmentMetric` 定义连接、条件与参数 |
| 图指标 | [GraphCatalogReader](../../packages/context-manager/src/coa_serve/tier1/graph/catalog.py)使用调用者身份访问 `GET /namespaces/{namespaceId}/evaluate-metrics/catalog` | 图实体、可用指标、分群、参数和可过滤字段，供图绑定器构造一次指标调用 |

SQL 指标按命名空间和名称归并。若同一键同时存在片段和完整 SQL 投影，当前合并顺序保留完整 SQL 投影。解析器建立按 ID、名称、同义词和命名空间索引的内存快照，预编译名称与同义词匹配模式，更新时整体替换。

### 3.2　缓存与新鲜度

| 控制项 | 原生默认值 | 对查询的影响 |
|---|---:|---|
| `SERVE_TIER1_REFRESH_INTERVAL_S` | 3,600 秒 | 启动后定期全量读取，合并期间保留更新的命名空间读取结果 |
| `SERVE_TIER1_LOOKUP_TTL_S` | 300 秒 | 过期时优先按命名空间读取。未命中也可触发一次受限补读，同一命名空间的并发请求共享在途任务 |
| `_INLINE_READ_TIMEOUT_S` | 2 秒 | 本次请求最多等待该次按需读取的时间。等待超时后后台读取可继续完成 |
| `SqlValueIndex` | 完整 300 秒，部分 30 秒 | 片段值索引按命名空间、语言、数据源、调用者授权和列集合隔离。每列最多读取 5,000 个不同值 |

解析器分别记录最近的读取尝试与成功更新。读取失败会限制重试频率，过期的旧指标也不会继续供匹配。若新指标已经发布但查询没有命中，应同时查发布位置、命名空间、授权和读取状态。见 [缓存新鲜度测试](../../packages/context-manager/tests/unit/test_metric_resolver_freshness.py)及 [SqlValueIndex](../../packages/context-manager/src/coa_serve/tier1/value_index.py)。

<a id="paths"></a>

## 4　三条指标执行路径

### 4.1　图指标 · 将问题绑定到一次 EvaluateMetrics 调用

[GraphTier1](../../packages/context-manager/src/coa_serve/tier1/graph/route.py)默认关闭。启用需要 `SERVE_GRAPH_TIER1`、有效的 `COA_EVALUATE_API_URL` 和命名空间中的 `RDF_SPARQL` 后端。缺少调用者凭据、首选标签语言非英语或无法读取目录时，记录 `t1.graph_match` 的跳过原因。

1. 按调用者权限读取图指标目录，区分可以单独计算的分群与仅作为已授权指标依赖的分群。
2. [GraphLabelReader](../../packages/context-manager/src/coa_serve/tier1/graph/labels.py)从命名空间唯一、已验证并配置了数据命名图的图源读取允许使用的标签，建立名称到实例 IRI 的对应关系。
3. 绑定器识别实体、分群、比较条件、参数、成员或计数意图，检查能否表达为一次合法调用。不能完整表达时返回 `GraphDecline`，可保留已识别的分群定义。
4. 成功绑定后，通过 [structured_request.resolve](../../packages/context-manager/src/coa_serve/structured_request.py)调用 `POST /namespaces/{namespaceId}/evaluate-metrics`，记录 `t1.evaluate`。绑定成功只能说明请求已经形成，还要查看引擎回复。

例如，[原生图测试样例](../../packages/context-manager/tests/fixtures/graph_tier1/structured_samples.json)中，问题 “How many households have a YouTube app affinity above 0.8?” 被绑定为下面的请求体。命名空间在 REST 路径上。

```json
{
  "entity": "household",
  "metrics": ["member_count"],
  "segments": [
    {
      "segment": "appAffinity",
      "params": {
        "app": "https://example.test/affinity/id/app/youtube",
        "minScore": 0.8
      }
    }
  ]
}
```

这里的 `appAffinity` 已定义分群语义，`minScore` 和 `app` 是该分群的参数。[图路由测试](../../packages/context-manager/tests/unit/test_graph_tier1_route.py)的模拟引擎返回 9 户。若仅识别出业务概念，仍需临时编写图模式，则由后续层级处理。

### 4.2　SQL 片段 · 按成员粒度组合条件

片段适合表达“满足若干条件的成员有哪些、共多少、按什么分组”。以[片段测试](../../packages/context-manager/tests/unit/test_orchestrator_fragment.py)的 “how many members in the us listen to jazz” 为例，统计对象是会员，同一人听过多次爵士乐也只应计一次。

| 步骤 | 机制 | 防止的错误 |
|---|---|---|
| 选择可组合的定义 | [fragment_serve](../../packages/context-manager/src/coa_serve/tier1/fragment_serve.py)按成员表、成员键、数据源分组，过滤不可用定义 | 把不同数据源或不同成员粒度的条件拼到一起 |
| 解析条件 | [spaCy 匹配器](../../packages/context-manager/src/coa_serve/tier1/matcher/spacy/matcher.py)结合词表、参数和值索引，生成 `ResolvedCall`，包含 `us`、`jazz` 与计数意图 | 仅命中一个值就漏掉其他限定条件 |
| 构造 SQL | [SQL Composer](../../packages/context-manager/src/coa_serve/tier1/composer/sql/composer.py)用相关 `EXISTS` / `NOT EXISTS` 表达成员条件，成员计数使用 `COUNT(DISTINCT member_key)` | 多条事实记录重复计入同一成员 |
| 检查唯一性与粒度 | 仅一个分组能完整构造查询时才执行。检查排除条件、参数消费和一对多连接下的 SUM、AVG 重复计量风险 | 有两个可行来源时任取一个，或把订单金额按明细数放大 |

片段匹配默认最多容纳 8 个条件，一次分组解析的等待预算为 15 秒。提供非空 `dimensions`，或精确匹配到完整 SQL 指标时，会跳过片段路径。明确要求一定数量的成员示例时，不能用普通的单指标计数结果替代。

**语言和模型边界。** 本版片段词表只有英语，图绑定也要求英语标签。部署默认 `TIER1_MATCHER_MODE=spacy`。[部署开关](../../infra/lib/stacks/services/serve-stack.ts)可选择 `cascade`，但 [GroundedMatcher](../../packages/context-manager/src/coa_serve/tier1/matcher/llm/validation.py) 在此版本会在调用模型之前放弃匹配。不能据此推断已支持中文片段解析或开放式 LLM 补全。完整 SQL 指标仍可通过已登记的中文名称或别名命中。

<a id="residual"></a>

### 4.3　单指标模板 · 先匹配名称，再检查限定条件

[MetricResolver.match](../../packages/context-manager/src/coa_serve/tier1/metric_resolver.py)实现的是可复现的文本匹配。它不需要向量检索或模型生成 SQL。

1. **缩小候选范围。** 先按命名空间和指标授权过滤。对问题与指标名称、同义词执行 Unicode NFKC 规范化和小写转换，再按词边界定位命中区间。
2. **优先精确匹配。** 按指标 ID 合并同一指标的多处命中，移除完全被更长命中覆盖的短名称。若仍有多个不同指标，记录 `multi_metric_bypass`，不只执行其中一个。
3. **精确未命中才近似匹配。** 用 `difflib.SequenceMatcher` 将词窗口和整句与候选名、同义词比较，门槛为 0.88。近似命中的响应分数取相似度。这个分数只能说明名称相似程度。
4. **检查剩余词。** 从规范化问题中移除命中区间和[封闭停用词表](../../packages/context-manager/src/coa_serve/tier1/stopwords/__init__.py)覆盖的词。自动路径若仍有 `residual`，记录 `residual_qualifier_bypass`，把可用定义交给下一层。
5. **绑定声明的维度。** 已通过检查的模板可绑定 `:region` 或 `{region}` 等未加引号的占位符。缺少值、参数无对应占位符或绑定失败时，记录 `dimension_substitution_failed`，不执行这条模板。

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant M as MetricResolver
    participant F as SQL Firewall
    participant E as CompositeQueryExecutor
    participant T as Tier 2
    O->>M: 问题、命名空间、可读指标范围
    M-->>O: MetricMatch 与剩余条件
    alt 自动路径发现未覆盖的限定条件
        O->>T: 原问题与 DeclinedMetricContext
    else 单一命中且维度已绑定
        O->>F: 校验模板代入后的 SQL
        F-->>O: 授权通过的 SQL
        O->>E: 准备目标引擎的执行计划
        E-->>O: 目标方言与最终 SQL
        O->>F: 再次授权最终 SQL
        F-->>O: 原样通过
        O->>E: 执行已授权计划
        E-->>O: 行、列及截断信息
    end
```

**两个例外会跳过剩余词检查。** 一是 `tierOverride=1`，二是非空的 `dimensions`。这两种情况都不会自动把句中的其他限制转换成 WHERE 条件。例如，模板只支持区域，而问题还指定了供应商，即使区域参数合法，仍可能算出整个区域的支付额。使用固定层级前，应先确认模板已经覆盖全部业务条件。

公开 `dimensions` 是由 `name`、`value` 和可选的 `operator` 组成的数组，只支持等值操作。维度名去除首尾空格后必须非空，忽略大小写后不能重复。[MCP 转发层](../../packages/mcp-server/src/coa_mcp/tools/execution.py)将它转换为名称到值的映射。[占位符识别](../../packages/context-manager/src/coa_serve/tier1/_legacy_placeholders.py)排除注释、字符串和被引用的标识符，替换时按类型构造 SQL 字面量。传入 `region=华东` 只表达过滤，按区域分组还需口径本身或其他调用路径支持。

<a id="outcomes"></a>

## 5　执行、授权与回退

### 5.1　两条 SQL 路径共用执行边界

模板和组合片段最后都进入 `_execute_metric_sql`。

| 检查点 | 原生行为 |
|---|---|
| 身份与指标授权 | Serve 从可信身份解析实际授权。缺少 `allowedMetrics` 表示没有这项额外限制，显式空列表则不允许任何指标。候选过滤后，单指标在执行或转交前复核授权，片段逐一复核涉及的指标 |
| 第一次授权 | [SQLFirewall](../../packages/context-manager/src/coa_serve/tier2/sql_firewall.py)检查 SQL 安全性、Cedar 权限、表和列限制。策略明确拒绝时上抛 `AccessDeniedError` |
| 计划准备与最终授权 | [CompositeQueryExecutor](../../packages/context-manager/src/coa_serve/clients/composite_executor.py)准备 JDBC、Redshift 或 Athena 执行计划。编排器按目标方言再次检查最终 SQL。若再次授权改变了 SQL，则停止提交 |
| 预算与行数 | [配置](../../packages/context-manager/src/coa_serve/config.py)中 `TIER1_METRIC_TIMEOUT_S` 默认 35 秒，受请求剩余时间约束。剩余不足 1 秒时跳过执行。普通 SQL 指标计划的上限为 1,000 行，SQL 成员示例受请求限制并至多取 999 行，额外读一行检测截断 |
| 结果校验 | SQL 行进入 SHACL 校验，启用阻断时可扣留违规行。图指标经 EvaluateMetrics 返回的行不适用同一套 R2RML 校验，有规则时可记录 `path_not_validated`，严格阻断时还可能扣留行及引用这些行的摘要 |
| 可见性 | 调试开关与查看权限共同决定语句是否可见。SQL 需要 `viewSource`，SPARQL 需要 `viewOntology`。[可见性处理](../../packages/context-manager/src/coa_serve/schema_visibility.py)还会裁剪轨迹详情和元数据 |

[ResponseAssembler](../../packages/context-manager/src/coa_serve/response_assembler.py)对精确名称、同义词和确定性片段命中给出 1.0，近似名称命中则返回匹配分数。SQL 模板路径的 `queryUsed` 来自维度替换后的指标 SQL，可能与目标引擎最终提交的文本存在方言、限定名或行数限制差异。排查执行问题时应同时查看 `t1.execute`。

### 5.2　哪些结果会转交下一层

| 观察到的事件 | Tier 1 的决定 | 调用方应如何理解 |
|---|---|---|
| 没有命中、单模板匹配多个指标 | 当前路径没有可执行结果 | 自动路由有结构化源时可转 Tier 2。多指标口径明确时也可直接构造结构化指标调用 |
| 模板命中但还有未处理条件 | 自动路径不执行原模板，可转交获准的公式、说明、维度和未处理条件 | Tier 2 可在原口径上增加条件 |
| 图或片段只识别出部分定义 | 可以继续尝试本层其他适用路径，保留已授权的定义 | 部分识别不算成功。存在多个可行片段分组时不任取一组 |
| 真实执行成功，返回零行或数值 0 | 保留已执行的指标答案 | 零行、数值 0 和 SQL 的 NULL 具有不同语义，不能一律当成未命中 |
| 图指标引擎正常回复 `status=refused` | 组装为 Tier 1 拒答，置信度 0，保留拒答码 | `t1.evaluate` 的调用成功不代表指标计算成功，还需查看 `engineStatus` |
| 授权拒绝、命名空间越界 | 终止并传播错误 | 不能换另一条路径绕过拒绝 |
| 已提交 SQL 后引擎超时 | 抛出 `DataSourceUnavailableError` | 固定层级或级联路径传播错误。自动路由的执行错误处理可按剩余路径和预算决定是否尝试其他层级 |
| 固定 Tier 1 后没有答案 | Context Manager 抛出 `NoResultError`（404） | MCP 将该特定错误转换为 `state=EMPTY` 和空行，不能据此认定业务金额为零 |

**交给 Tier 2 的是定义。** SQL 路径提供的上下文优先于图路径。[直接 SQL 生成器](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py)使用可用且来源不冲突的模板或片段说明，排除图分群定义。[原生 SPARQL 策略](../../packages/context-manager/src/coa_serve/tier2/sparql/strategy.py)只接收图分群上下文。普通未命中和执行失败本身不会生成一份可复用的模板定义。

<a id="orders"></a>

## 6　订单算例 · 什么时候能直接按指标回答

沿用 [S1 区域支付金额](./coa-native-ontology-query.md#sql)和 [S2 供应商订单](./coa-native-ontology-query.md#ontop)。假定 `order_date` 已按上海业务日期落表，金额以分存储。以下两个 SQL 指标专为说明匹配行为而设，名称、别名和 UUID 均为示例。

| 指标名 | 已登记中文同义词 | 模板范围 |
|---|---|---|
| `paid_jan_cents` | 2026年1月已支付金额 | 汇总当月所有 PAID 订单，不含区域或供应商过滤 |
| `regional_receipts_cents` | 2026年1月区域实收金额 | 汇总当月指定区域的 PAID 订单，必须传 `region` |

### 6.1　命中完整口径

以 `paid_jan_cents` 为例，模板直接从订单表取金额，每张订单只出现一次。

```sql
SELECT SUM(o.amount_cents) AS paid_amount_cents
FROM sales_order AS o
WHERE o.order_status = 'PAID'
  AND o.order_date >= DATE '2026-01-01'
  AND o.order_date < DATE '2026-02-01'
```

下例是 MCP `query` 的 `arguments`，固定层级用于验证模板本身。中文问题与已登记的同义词完全一致。

```json
{
  "namespaceId": "00000000-0000-4000-8000-000000000001",
  "query": "2026年1月已支付金额",
  "tierOverride": 1,
  "execute": true,
  "includeDebugInfo": true
}
```

预期 `t1.metric_match` 命中同义词，`t1.execute` 成功。O001、O002、O004 分别为 10,000、20,000、50,000 分。O003 已取消。全域合计 **80,000 分**。

### 6.2　使用已声明的区域参数

```sql
SELECT SUM(o.amount_cents) AS paid_amount_cents
FROM sales_order AS o
JOIN customer AS c ON c.customer_id = o.customer_id
WHERE o.order_status = 'PAID'
  AND o.order_date >= DATE '2026-01-01'
  AND o.order_date < DATE '2026-02-01'
  AND c.region = :region
```

```json
{
  "namespaceId": "00000000-0000-4000-8000-000000000001",
  "query": "2026年1月区域实收金额",
  "dimensions": [{"name": "region", "operator": "=", "value": "华东"}],
  "tierOverride": 1,
  "execute": true
}
```

预期华东 **30,000 分**。把区域改为华南，预期 **50,000 分**。若删去 `dimensions`，模板仍含 `:region`，绑定必须失败。反过来，给 6.1 的无参数模板强行传入区域也应失败，避免将全域值误当成区域值。

### 6.3　供应商条件超出模板

```json
{
  "namespaceId": "00000000-0000-4000-8000-000000000001",
  "query": "供应商 X 关联订单的2026年1月已支付金额",
  "mode": "standard",
  "execute": true
}
```

这里刻意不固定层级。若路由器选择 Tier 1，命中 `paid_jan_cents` 后仍有“供应商 X 关联订单的”这部分内容，自动路径应跳过未过滤的模板并保留定义。若路由器直接选了 Tier 2，则不会出现这次指标转交。

先沿订单、明细、产品和供应商关系筛出 X 关联的订单键 O001、O003、O004。再按 PAID 排除 O003，最后只计算 O001、O004 两张整单。下列 SQL 是关系库口径的验证基准，不假定模型一定生成相同文本。

```sql
SELECT SUM(o.amount_cents) AS paid_amount_cents
FROM sales_order AS o
WHERE o.order_status = 'PAID'
  AND o.order_date >= DATE '2026-01-01'
  AND o.order_date < DATE '2026-02-01'
  AND EXISTS (
    SELECT 1
    FROM order_line AS l
    JOIN product AS p ON p.product_id = l.product_id
    WHERE l.order_id = o.order_id AND p.supplier_id = 'X'
  )
```

| 返回金额 | 核对结论 |
|---:|---|
| **60,000 分** | 两张符合条件的已支付订单各计一次 |
| 70,000 分 | 可能直接连接明细后求和，O001 的 A、C 两条明细导致订单金额重复计算 |
| 80,000 分 | 可能执行了无供应商条件的全域模板。先检查是否固定 Tier 1，或用了无法表达供应商条件的维度 |

<a id="verification"></a>

## 7　从执行轨迹排查结果

先看最终 `tier`，再按[原生步骤名](../../packages/context-manager/src/coa_serve/step_ids.py)定位最后一次成功或放弃的位置。权限受限时部分细节可能不可见。

| 现象 | 先检查 | 对应测试 |
|---|---|---|
| 新指标查不到或旧公式仍被命中 | 受治理命名图、同义词、命名空间、授权与最近一次成功读取 | [匹配与参数绑定](../../packages/context-manager/tests/unit/test_metric_resolver.py) · [刷新与删除](../../packages/context-manager/tests/unit/test_metric_resolver_freshness.py) |
| 图指标没有回答 | `t1.graph_match` 的 `skipped` / `declined`、标签语言、图源、命名图，以及是否出现 `t1.evaluate` | [图指标路由](../../packages/context-manager/tests/unit/test_graph_tier1_route.py) · [纯图命名空间](../../packages/context-manager/tests/unit/test_tier1_pin_on_graph_only_namespace.py) |
| 片段组合失败 | `t1.metric_match` 的 `fragment_declined`、`fragment_ambiguous`、`fragment_timeout`，以及是否被显式维度跳过 | [片段编排](../../packages/context-manager/tests/unit/test_orchestrator_fragment.py) |
| 有指标名却转入 Tier 2 | 区分多指标、条件剩余、缺参数和无授权可见候选。检查 `governedDefinitionForwarded` | [限定条件与转交](../../packages/context-manager/tests/unit/test_orchestrator.py) |
| 匹配成功但没有业务结果 | `t1.authorize`、`t1.firewall`、`t1.execute` 的引擎、行数、截断和超时信息 | [最终 SQL 授权](../../packages/context-manager/tests/unit/test_tier1_final_plan.py) · [超时契约](../../packages/context-manager/tests/unit/test_tier1_timeout_contract.py) |
| 执行行数与返回行数不一致 | 核对成员示例上限、`partial`、`shacl_validate`、`shacl_blocking` 及可见性 | [Tier 1 行校验](../../packages/context-manager/tests/unit/test_shacl_tier1_guard.py) |

验收时应同时核对**命中哪条定义、哪些条件实际生效、最终按什么粒度计量**。以供应商 X 为例，模板命中且分数为 1.0，仍不足以证明供应商过滤和订单去重已经完成。
