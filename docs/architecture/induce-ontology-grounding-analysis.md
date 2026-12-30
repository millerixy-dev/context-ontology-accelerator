# COA Ontology Induction 与 Grounding 技术分析

## 1. 分析范围与结论

本文基于当前工作区 `context-ontology-accelerator` 源码，重点分析 Workbench 中默认的结构化 `table_to_ontology` 策略，以及与之共享 Grounding 服务的非结构化路径。代码快照为 `dev/v0.4.0`，HEAD `e2e089b`；具体行为以该工作树为准，不代表所有 Amazon COA 版本或所有部署形态。本文是静态代码分析，未连接 AWS 或执行实际诱导任务。

**Grounding 的作用**是把源表或诱导出的概念对齐到本次所选本体中的已有概念，使生成本体能够引用共享词汇。它不是把数据库表直接替换成标准本体的类：默认结构化策略仍为每张表生成当前命名空间内的 OWL 类，并根据匹配结果添加指向外部类的 `rdfs:subClassOf` 和 SKOS 链接。最终生成物是供审核的 proposal，而不是启动任务后立即生效的本体。

对题述说明应补充四点：

1. 实际顺序是**向量候选召回及词面补充 → 候选内名称匹配 → 根据模式评分或 LLM 重排**，不是全量名称精确查找之后才启动向量检索。
2. Enhanced 对有候选的表，即使存在唯一同名候选，也交由 LLM 做领域语义核验；无候选、`NONE` 等分支不调用重排，因此“约每表一次”是有条件的估计。
3. Standard 不调用 Grounding 重排 LLM，但仍需要生成嵌入、访问向量索引；不能据此理解为零模型调用或零费用。确定性还依赖固定的嵌入、索引、输入及服务结果。
4. 实际匹配池是**成功解析且完成加载**的所选本体；单个本体加载失败会记录告警并跳过，因此未必等于用户选择全集。空池不会退回全局搜索。类匹配和列属性匹配都遵循这一空池边界。

证据：[请求与作业](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py)、[Grounding 服务](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py)、[结构化策略](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py)。

完整的客户表与 Schema.org 分步演示见[配套示例](induce-ontology-grounding-example.md)。

## 2. 系统架构

```mermaid
flowchart LR
    U[数据管理员 / Workbench] -->|选择数据源、本体、模式| API[Induction API]
    API -->|202 + job ID| U
    API --> JOB[后台作业与状态]
    JOB --> CAT[数据源 Catalog 元数据]
    JOB --> RES[所选本体解析与加载]
    RES --> REG[命名空间本体注册表]
    RES --> INDEX[命名空间向量索引与本体存储]
    CAT --> PIPE[InductionPipeline + 策略]
    PIPE --> EMB[Embedding 服务]
    PIPE --> GS[GroundingService]
    GS --> INDEX
    GS -->|Enhanced 且有候选| LLM[Bedrock LLM 重排]
    PIPE --> BUILD[OWL / R2RML / 约束配置生成]
    BUILD --> PROP[Proposal、匹配报告与制品存储]
    PROP --> REVIEW[人工审核 / 接受流程]
    U -->|轮询| JOB
```

部署代码中的具体存储适配器和服务依赖由配置决定；图中的 Bedrock、向量索引及持久化指结构化 Workbench 路径的主要实现，不代表所有后端都必须采用相同产品。任务使用 namespace 绑定的存储适配器，避免在跨命名空间场景查询错误索引。[作业实现](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py) [存储适配器](../../packages/ontology-engine/src/coa_ontology/stores/adapters.py)

### UML 类图

下图为关键代码实体的简化关系，不包含所有字段；虚线表示调用或依赖，而非对象持有关系。

```mermaid
classDiagram
    class WorkbenchInductionRequest {
        +datasource_ids: list
        +ontology_uri_prefix: str
        +grounding_ontology_ids: list
        +grounding_mode: str
        +confidence_threshold: float
        +strategy: str
    }
    class InductionStrategy {
        <<abstract>>
        +induce(...)
        +build_r2rml(...)
    }
    class TableToOntologyStrategy {
        +induce(...)
        -_build_proposal_ontology(...)
    }
    class InductionPipeline {
        +extract_concepts(...)
        +embed_concepts(...)
        +match_concepts(...)
    }
    class GroundingService {
        +ground_table(...): GroundingResult
        +ground_class(...): GroundingResult
        +to_concept_match(...): ConceptMatch
        -_recall(...)
        -_llm_rerank(...)
    }
    class GroundingResult {
        +candidates: list
        +chosen: GroundingCandidate
        +match_type: str
        +relationship: str
        +confidence: float
        +reason: str
    }
    class GroundingCandidate {
        +entity_uri: str
        +ontology_id: str
        +label: str
        +lexical_sim: float
        +rerank_score: float
    }
    class ConceptMatch {
        +source_table: str
        +source_table_identity: str
        +source_column: str
        +matched_class_uri: str
        +match_type: str
        +candidates: list
    }
    class CatalogTable {
        +name: str
        +columns: list
        +tableConstraints: list
    }
    InductionStrategy <|-- TableToOntologyStrategy
    WorkbenchInductionRequest ..> TableToOntologyStrategy : 配置策略
    TableToOntologyStrategy ..> CatalogTable : 消费
    TableToOntologyStrategy ..> InductionPipeline : 调用
    InductionPipeline ..> GroundingService : 表级匹配
    GroundingService ..> GroundingResult : 返回
    GroundingResult o-- GroundingCandidate : 候选和选择
    GroundingService ..> ConceptMatch : 转换
    TableToOntologyStrategy ..> ConceptMatch : 构建图
```

代码关系见 [策略接口](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py)、[管线](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py)、[匹配模型](../../packages/ontology-engine/src/coa_ontology/inducer/schemas.py)。

## 3. 端到端工作流

```mermaid
flowchart TD
    A[提交数据源、目标 IRI、模式、本体选择] --> B[校验 namespace、请求与并发状态]
    B --> C[创建 Job 和 proposal 占位并异步执行]
    C --> D[获取 Catalog，转换表、列、约束]
    D --> E{已有 accepted proposal 结构指纹相同?}
    E -->|是| DUP[返回已有 proposal 引用]
    E -->|否| F[解析所选本体；必要时加载并等待索引]
    F --> G[按表分批：抽取概念、生成 embedding]
    G --> H[表级 Grounding]
    H --> I[列级属性候选匹配]
    I --> J[汇总所有批次，构造 OWL 图]
    J --> K[生成 R2RML 与约束配置]
    K --> L[保存 proposal、匹配报告、制品及作业状态]
    L --> M[管理员审核并执行后续接受流程]
```

- 接口返回 `202`，后台处理；任务可轮询，代码有心跳与过期任务处理。表类策略需要至少一个数据源；非结构化及 bridge 有独立分发和前置条件。[入口](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L1211)
- 对结构化输入计算包含表名、列名/类型、外键等信息的结构指纹；若命中已接受 proposal，返回已有 proposal 标识，不再创建新本体。这个去重发生在 Grounding 之前，因此即使更改 Grounding 选择，也要注意该捷径可能使本次不重新匹配。[指纹与作业](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L126)
- 默认每批 500 张表进行 `extract → embed → match`，释放向量后再处理下一批；全部表及结果最终统一构建图。表级匹配与列级匹配分别使用线程池，默认 24 和 16 worker，可通过环境变量调整。[策略](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L164) [线程池](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py#L470)
- 生成 OWL Turtle、R2RML Turtle 和数据库约束配置；proposal 和报告持久化，较大的匹配数据等通过对象存储卸载。此处是 proposal 生成，接受、发布及部署是后续生命周期步骤。[保存逻辑](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L1035)

## 4. Grounding 算法及模式

### 4.1 候选池和召回

前端首次打开诱导对话框并成功加载列表时，会预选列表中 `ontologyType === "induced"` 且摄取状态为 `ready` 的本体；用户可取消选择。实现按类型与就绪状态筛选，并非在此处逐项检查 proposal 的 `accepted` 状态；列表获取失败时可能没有默认项。[前端选择逻辑](../../packages/web-app/src/pages/OntologyPage.tsx#L449)

用户选择的是本次边界，不是允许在整个 namespace 中自由搜索的提示。解析器将 curated key 映射为 URI，若注册表中已有非空 embedding 索引则复用；未加载的 curated 本体同步加载并等待完成。未识别的 key、无法自动加载的 URI、加载失败或未完成的条目会被跳过并记录日志。有效池为空时，类召回返回空；属性搜索也不会退回全局。[解析](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L580) [类召回](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L875) [属性范围](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py#L269)

对每个表级概念，代码按本体逐个检索类 embedding，默认每个本体 `top_k=30`，合并、去重、按分数排序。若向量检索完全没有命中则直接返回空；否则可再补充基于类 local name 的 token 重叠候选。该词面召回依赖存储实现提供列表能力，有实体数和本体数上限。随后在**已召回集合**内按规范化名称检查同名，不是对整个本体进行无条件完整的精确名称检索。LLM 的候选窗口默认 20；最终 `ConceptMatch` 保存至多 10 个候选用于比较。[召回与边界](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L875) [结果转换](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L1323)

```mermaid
flowchart TD
    A[表概念及 embedding] --> B{模式为 NONE?}
    B -->|是| N[novel：无表级 Grounding]
    B -->|否| C{有效本体池为空?}
    C -->|是| N
    C -->|否| D[逐本体向量召回、去重排序]
    D --> E{有向量命中?}
    E -->|否| N
    E -->|是| F[可选词面召回补充]
    F --> G[候选内同名检查]
    G --> H{模式}
    H -->|STANDARD| I{存在同名候选?}
    I -->|唯一| X[exact]
    I -->|多个| J[唯一最高向量分：high confidence；并列：novel]
    I -->|无| K[按最高向量分和分布分档]
    H -->|ENHANCED| L[LLM 使用表描述、列及候选重排]
    L --> M{LLM 选择}
    M -->|NONE 或无效候选| N
    M -->|同名选择无法唯一解析| Q[ambiguous，保留候选供审核]
    M -->|唯一候选| R[按 LLM 置信度与分布分档]
    K --> O[输出 GroundingResult / ConceptMatch]
    X --> O
    J --> O
    Q --> O
    R --> O
    N --> O
```

### 4.2 评分与分支

| 情况 | exact | high_confidence | ambiguous | novel |
|---|---|---|---|---|
| Standard，非同名分支 | 分数 ≥ 0.95 | ≥ 请求阈值，默认 0.80 | ≥ 0.50 | < 0.50 或无候选 |
| Enhanced，LLM 重排 | 置信度 ≥ 0.85 | ≥ 0.65 | ≥ 0.40 | < 0.40、无候选或 LLM 弃权等 |

分档依次判断，表中默认阈值的区间语义以代码执行顺序为准。向量召回分布过平坦（spread < 0.05）时，原本的 `exact` 或 `high_confidence` 会降至 `ambiguous`。Standard 的唯一同名分支直接输出 exact、置信度 1.0；多个同名候选有唯一最高向量分时直接输出 high confidence，最高分并列则 novel；这些快捷分支与上表的通用分档不同。Enhanced 的阈值阶梯固定，传入的 `confidence_threshold` 不改变其阶梯；它主要影响 Standard 的相应分档及列级匹配。[分档](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L441) [匹配分支](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L594)

`exact` 是系统的分类标签，不应单凭名称视为已经完成逻辑等价证明。Enhanced 返回关系类型和理由，LLM 重排解析失败与真正的 `NONE` 弃权有不同错误语义。结构化图生成时主要按 `match_type` 选择 SKOS 谓词；非结构化图则进一步使用 LLM 返回的 relationship 决定谓词和子类方向，不能混为一谈。[结构化图](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L494) [非结构化公理](../../packages/ontology-engine/src/coa_ontology/inducer/unstructured/services/class_grounding.py#L324)

### 4.3 列属性与 `NONE` 的边界

管线先完成表级匹配，再对列的 property embedding 并行检索：优先查表匹配到的本体；无结果或最高分低于 0.50 时查所选本体集合。可选 `structural_fusion` 将结构信号纳入评分。列级流程不调用表级 LLM 重排。[管线](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py#L470)

特别注意：`grounding_mode=NONE` 在 `ground_table` 中短路表级 Grounding，但管线仍执行列级匹配。如果同时提供非空本体池，列级仍可能命中属性；因此 `NONE` 不能被描述为整个任务所有匹配一律关闭。空池才使上述表级和列级候选搜索都无结果。

## 5. 图产物与示例

假设源表 `customer` 与已加载的 `schema:Person` 高置信匹配，示意结果如下；实际 IRI、关系与分数由输入和服务返回决定，并非保证会选择该概念：

```turtle
@prefix ind: <https://example.org/retail#> .
@prefix schema: <https://schema.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .

ind:Customer a owl:Class ;
    rdfs:label "customer" ;
    rdfs:subClassOf schema:Person ;
    skos:closeMatch schema:Person .
```

结构化策略的 `exact` / `high_confidence` 会分别写 `skos:exactMatch` / `skos:closeMatch`，并写 `rdfs:subClassOf`；有明确候选的 `ambiguous` 只写 `skos:relatedMatch`，不写子类关系；自指匹配不产生这些公理。源表的列生成属性，已解析且允许使用的外键可生成对象属性和目标类范围；无法解析或不满足条件时可退化为数据属性。主键可生成 `owl:hasKey`。R2RML 将关系数据库中的表、列映射到所生成的 RDF 类和属性，类与属性命名需要与 OWL 及约束配置保持一致。[图构造](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L355) [R2RML](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py#L1380)

```mermaid
flowchart LR
    T[表 customer] --> C[ind:Customer]
    T --> MAP[R2RML TriplesMap]
    COL[列 id / name] --> P[本命名空间属性]
    FK[已确认可解析外键] --> OP[owl:ObjectProperty]
    C -->|subClassOf + SKOS| EXT[所选本体中的目标类]
    MAP -->|映射到| C
    MAP -->|映射到| P
```

图中的外部目标、子类关系与外键边均为条件性示意，novel 或 ambiguous 结果不会产生同样的确认关系。

## 6. 非结构化路径与扩展点

`unstructured_lexical_graph` 从词汇图诱导类，再通过 `ground_classes` 调用同一个 `GroundingService.ground_class`；该方法以空列列表复用表级召回与重排逻辑，并使用类对类的提示词。非结构化路径支持根据关系类型区分 `exactMatch`、`closeMatch`、`broadMatch`、`narrowMatch`、`relatedMatch`，不是简单照搬结构化写图逻辑。`rigor_ontology` 和 `bridge_to_tables` 也有独立策略，不能将本文的默认表策略细节推广为它们的完整算法。[类 Grounding](../../packages/ontology-engine/src/coa_ontology/inducer/unstructured/services/class_grounding.py) [入口分发](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L1211)

## 7. 工程评估和建议

| 关注点 | 代码事实及建议 |
|---|---|
| 覆盖范围 | 保存并核对用户选择、解析成功清单及日志；某项加载失败被跳过时，不能把结果当作已完整对齐所有所选标准。对关键领域宜设置运行前后检查。 |
| 语义正确性 | 名称相同不保证领域含义相同；Standard 的唯一同名快捷路径尤其依赖词汇质量。对高影响模型优先人工审查候选与 RDF 公理，评估 Enhanced 成本。 |
| 召回上限 | 名称检查发生在召回后，词面补充也有前置条件和边界；未召回的正确概念无法被后续 LLM 修复。需使用领域标注集评估召回率与误匹配率。 |
| 成本与性能 | Enhanced 对有候选的表通常需要一次 LLM 重排，Embedding 在 Standard 也存在；实际成本受模型、表数、候选、缓存和并发影响。利用 job 的成本和耗时指标实测，不把调用次数视作精确报价。 |
| 错误语义 | 检索、重排及特定 Grounding 错误会向上抛出；但批处理中的其他异常可能使该批退化为全 novel 并记录异常。应监控作业日志，避免仅凭“完成”判断质量。 |
| 约束语义 | SKOS 匹配和 `rdfs:subClassOf` 是不同含义的断言；自动生成的子类关系和外键关系需领域人员确认。 |
| 重复运行 | 结构指纹命中已接受 proposal 会提前返回；对比不同模式或本体池时，先核实是否真正触发新一轮诱导。 |

上述属于设计评估，不是已完成的实测结论。[错误处理](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L247) [作业度量](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L811)

## 8. 建议验证的测试与证据

仓库中已有覆盖关键行为的测试，可作为进一步验证入口：

- [Grounding 服务测试](../../packages/ontology-engine/tests/unit/test_grounding_service.py)、[匹配流程测试](../../packages/ontology-engine/tests/unit/test_grounding_pipeline.py)：模式、候选和匹配流程。
- [同名候选测试](../../packages/ontology-engine/tests/unit/test_grounding_same_name_candidates.py)、[召回边界测试](../../packages/ontology-engine/tests/unit/test_grounding_recall_ceiling.py)：歧义与受限召回。
- [本体选择解析测试](../../packages/ontology-engine/tests/unit/test_resolve_grounding_ids.py)、[查找故障传播测试](../../packages/ontology-engine/tests/unit/test_grounding_lookup_failure_propagation.py)：池解析与故障处理。
- [诱导端到端单元测试](../../packages/ontology-engine/tests/unit/test_induction_e2e.py)、[非结构化类 Grounding 测试](../../packages/ontology-engine/tests/unit/test_class_grounding.py)：产物与共享服务的回归入口。

本文未运行上述测试或云端诱导；它们是证据导航，不等同于本次运行通过。
