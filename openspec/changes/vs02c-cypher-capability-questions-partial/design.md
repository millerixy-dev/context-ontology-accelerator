# Design

## Context

[走读文档 §6.3](../../../docs/architecture/nl2cypher-ontology-query-walkthrough.md#phase-two-relation-queries)提出的阶段二以 CQ2 和 CQ3 为验收范围。现有策略分发已支持注入，但显式调用要求恰好一个 `nl_to_cypher` 实例。单订单策略直接调用现有规划、授权和编译组件。正式与隔离执行器均在读取后直接调用 `validate_probe_rows`，按单订单键验证结果，外围组件无法在该检查之前接收结果。

图结构和映射已描述 CQ2、CQ3 的关系及方向。现有词表服务于单订单问句，在线检查会把 `property` 作为数据属性核验。发布组件的 `release_files` 已支持将额外文件纳入发布清单。现有模型读取器会核验清单和图源绑定，但没有公开的请求级附加制品读取接口。

## Goals / Non-Goals

**Goals** 在自托管查询服务中显式启用 CQ2 和 CQ3，沿用已有 MCP 参数与查询响应，并通过原有单订单和原生默认路径回归。

**Non-Goals** CQ4、CQ5、自由图遍历、任意 Cypher、聚合及公共接口调整留在本阶段范围之外。

## Decisions

### 接入与依赖方向

| 边界 | 复用与扩展方式 |
| --- | --- |
| 原生入口与公共契约 | 复用 MCP 工具、已有请求转发、身份与业务域检查、Cedar 策略、显式 Tier 2 分发和结果转换。默认启动和原生处理器无需识别关系扩展。 |
| 自托管装配 | 在 `coa_serve/local_serve.py` 读取服务端开关。关闭时装配现有策略，开启时用实现同一策略协议的组合入口包裹现有策略，并增加关系处理器。两种情况下均注册一个 `nl_to_cypher`。 |
| 新增关系组件 | 提供关系制品读取、句型概念绑定、关系上下文、模型计划、读取范围校验、参数化编译和多行校验。装配层注入客户端和执行依赖，关系组件依赖 Serve 的现有协议与执行接口，包依赖仍由 MCP 指向 Serve。 |

端点或配置替换只能改变调用目标，无法表达关系计划和多行完整性。复用现有策略注入接口即可接入组合入口，无需新增策略枚举或改动分发器。组合入口在读取关系模型前，仅通过服务端装配的受控句型识别关系问句。句型消费整句，使用明确的关系用语和唯一标识，不与现有单订单属性句型重叠。未命中关系句型的请求交现有策略，命中多个句型返回不可表达。命中一个句型后，关系处理器负责整个请求，任何失败沿用现有错误契约。服务端可用配置描述受控句型及其语义标识。具体编号、业务域、图源和业务词条由发布制品、部署配置或夹具提供。

路由所需的受控句型在启用时独立装配。关系规则和在线关系声明的请求级使用仅发生在关系路径。上述关系依赖失效时，关系问句返回受控错误，共享发布完整时 CQ1 仍走原策略。关闭扩展时直接注入现有策略。

### 源码评审与扩展边界

| 评审项 | 当前实现与设计结论 |
| --- | --- |
| 策略装配 | `StructuredQueryTier(strategies=…)` 接受实现 `StructuredQueryStrategy` 的对象，显式 Cypher 分发要求恰好一个同名实例，且直接返回该实例的结果。现有注入点足够。自托管入口在启用时注入组合策略，关闭时直接注入原 `CypherStrategy`。 |
| 阶段 1：概念绑定 | 当前工作树中的 `plan_relation_question` 已示范按唯一句型查找起点、关系及投影，再按词条和映射绑定。阶段二拆出该确定性步骤，以快照中经核验的图映射、图结构和同一发布的关系制品作为输入。显式 Cypher 请求可沿用空向量配置。 |
| 阶段 2：上下文 | 复用 OSS `ModelReader.read` 在概念绑定前取得的 `EffectiveModel`，以及 `LocalArtifacts` 的清单和摘要核验。新增关系附件读取适配器和关系上下文组装，对象属性在线核验由关系组件负责。原生 `TBoxContextBuilder` 和 `SQLGenerator` 提供设计参考。 |
| 阶段 3：确定性计划 | 工作树中的 `plan_relation_question` 已按唯一句型识别编号，从绑定后的起点、关系和投影直接构造 `RelationPlan`。拟复用其确定性结构与校验思路，把已匹配句型及已核验上下文接入关系处理器，并补齐编译与执行链路。 |
| 阶段 4：执行 | `BoundNeo4jExecutor.execute` 只转发 `ControlledPlan`。`VerifiedNeo4jExecutor._execute` 在读前限定单订单语句形状，读后调用 `validate_probe_rows`。外围适配器无法取得原始关系查询行，因此需要内部的受控计划入口，复用绑定检查、票据、只读事务和审计。 |

源码入口见[策略协议与分发](../../../packages/context-manager/src/coa_serve/tier2/strategy.py)、[显式请求编排](../../../packages/context-manager/src/coa_serve/orchestrator.py)、[自托管装配](../../../packages/context-manager/src/coa_serve/local_serve.py)、[模型读取](../../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)、[发布制品](../../../libs/model-runtime/src/coa_model_runtime/artifacts.py)、[关系句型规划](../../../packages/context-manager/src/coa_serve/tier2/cypher/relation_planner.py)及[正式执行器](../../../packages/context-manager/src/coa_serve/tier2/cypher/verified_executor.py)。

### 发布级关系索引评审

**CQ2、CQ3 可直接从当前模型快照及同一发布的关系制品绑定概念，独立发布级索引无须纳入 VS02C。** 唯一命中的受控句型已给出起点类、业务键、固定有向路径和投影。实现按这些已声明的引用查找完整 IRI、声明图与修订，再用快照中的本体到属性图映射和图结构核对类型、键、字段和方向。其他同名概念与未映射概念不进入上下文。相比独立向量索引，这条路径用既有发布清单控制版本，并省去第二套发布、登记和失效处理流程。

`EffectiveModel` 提供图映射、图结构、绑定身份和本体读取端点。它当前自带的是 CQ1 词表。关系附件仍随相同发布交付，提供 CQ2、CQ3 的句型、关系词条、路径及投影引用。服务端装配的句型路由标识必须能在已核验附件中唯一对应。CQ2 由句型选择客户、下单关系及订单号，CQ3 选择订单、明细、商品及两段关系和返回字段。引用缺失、不唯一或映射与方向不一致时按受控错误终止。本体关系声明仍在环节 2 经在线核验，环节 3 使用已绑定的关系和字段组装计划。参见[句型规划](../../../packages/context-manager/src/coa_serve/tier2/cypher/relation_planner.py)、[关系绑定](../../../packages/context-manager/src/coa_serve/tier2/cypher/relation_binding.py)和[S2 物理映射](../../../deploy/macos/vs01/s2/lpg-mapping.json)。

### 查询计划生成评审

**CQ2、CQ3 可直接生成确定性计划，大模型客户端无需纳入 VS02C。** 受控句型完整匹配问句并提取唯一编号。发布制品定义起点、筛选键、有向路径及投影，绑定后的上下文提供已核验的 Neo4j 标签、边类型和字段。规划器按这两份输入组装 `RelationPlan`，在编译前核对计划的路径、投影和编号等值条件与原句型一致。两类路径的编号均来自问句，随参数传入。相同句型、编号和快照得到相同计划，替换编号只改变相应参数。

- **CQ2** 以客户编号为等值筛选，沿 `Customer → PLACED → SalesOrder` 输出订单号。
- **CQ3** 以订单编号为等值筛选，沿 `SalesOrder → HAS_LINE → OrderLine → FOR_PRODUCT → Product` 输出行号和商品编号，并保留完整性检查所需的明细键。

句型不唯一、编号缺失、出现额外条件或要求未支持路径时按既有契约返回不可表达。发布制品、图映射或声明不一致时返回模型不可用。这里的模型快照指经核验的已发布本体和属性图映射。计划进入编译和执行时仍要通过读取范围、绑定身份和图源检查。原生 SQL 及 RDF 路径继续使用各自的计划生成机制。

### 模型读取是绑定职责

**VS02C 需要的是经核验的请求快照，具体的 `ModelReader` 类可替换。** 本期由自托管入口复用并注入现有 OSS `ModelReader.read`。关系处理器在概念绑定前调用注入的读取函数一次，取得当前业务域、已登记图源、发布、部署序号、清单摘要、图代次和核验报告。图中的 `VerifiedModelRead` 表示这个可调用契约，默认实现是 `ModelReader.read`。概念绑定、上下文组装、编译和执行绑定都使用该次返回的快照。执行阶段通过 `ExpectedBinding` 在读前与交付前核对同一绑定。

`ModelReader` 当前还校验 CQ1 词表和相应的在线声明，这是复用该类带来的明确前提。VS02C 保留这一共同发布基线，关系附件读取、对象属性核验和上下文组装留在关系组件。附件路径限定在制品目录内，实际字节按当前绑定清单复核长度和摘要。阶段二沿用 `ModelReader.read` 的公开契约与实现。只有后续需要支持独立于 CQ1 词表的关系发布时，再从 OSS 层提取共享绑定与发布核验，由两类查询分别加载各自词表。参见[模型读取](../../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)与[执行绑定](../../../packages/context-manager/src/coa_serve/tier2/cypher/verified_executor.py)。

### UML 类图

以 COA v0.4.0 提交 `9318d98a` 为原生基线。图中「原生 COA v0.4.0」表示该对象已经在基线中定义，「OSS 既有扩展」表示基线之后、VS02C 之前引入的对象。「OSS 本期新增组件」和「OSS 本期新增适配器」表示 VS02C 拟增加的对象，「OSS 既有扩展 本期增补」表示 VS02C 拟在已有 OSS 对象上增加能力。

`StructuredQueryTier` 及其构造注入机制属于原生基线，固定 `nl_to_cypher` 的分发逻辑属于 OSS 既有扩展。标注「设计参考」的虚线表示借鉴点，原生查询组件的实际继承关系用实线表示。关系请求的实际调用见时序图。拟议类名用于表示职责。

```mermaid
classDiagram
    direction TB
    class StructuredQueryTier {
        <<原生 COA v0.4.0>>
    }
    class StructuredQueryStrategy {
        <<原生 COA v0.4.0 接口>>
        resolve(query, namespace, context)
    }
    class CypherStrategy {
        <<OSS 既有扩展>>
        resolve(query, namespace, context)
    }
    class RelationStrategy {
        <<OSS 本期新增适配器>>
        resolve(query, namespace, context)
    }
    class RelationQueryHandler {
        <<OSS 本期新增组件>>
    }
    class VerifiedModelRead {
        <<OSS 本期注入契约>>
        read(namespace, deadline)
    }
    class ExpectedBinding {
        <<OSS 既有扩展>>
        from_model(snapshot)
    }
    class ModelReader {
        <<OSS 既有扩展>>
        read(namespace, deadline)
    }
    class EffectiveModel {
        <<OSS 既有扩展>>
    }
    class LocalArtifacts {
        <<OSS 既有扩展>>
    }
    class RelationContextBuilder {
        <<OSS 本期新增组件>>
    }
    class TBoxContextBuilder {
        <<原生 COA v0.4.0>>
        _fetch_object_properties()
    }
    class NativeTBoxContextBuilder {
        <<原生 COA v0.4.0>>
    }
    class SQLGenerator {
        <<原生 COA v0.4.0>>
        _expand_with_fk()
    }
    class OntologyGraphTool {
        <<原生 COA v0.4.0>>
        expand_from()
    }
    class RelationArtifactReader {
        <<OSS 本期新增适配器>>
    }
    class RelationConceptBinder {
        <<OSS 本期新增组件>>
    }
    class RelationPlanner {
        <<OSS 本期新增组件>>
        plan(matchedPattern, identifier, context)
    }
    class RelationPlan {
        <<OSS 本期计划对象>>
    }
    class RelationCompiler {
        <<OSS 本期新增组件>>
    }
    class BoundRelationExecutor {
        <<OSS 本期新增适配器>>
    }
    class VerifiedNeo4jExecutor {
        <<OSS 既有扩展 本期增补>>
        execute_bound()
        execute_relation_bound()
    }
    class RelationResultChecker {
        <<OSS 本期新增组件>>
    }

    StructuredQueryTier --> StructuredQueryStrategy : 原生构造注入与 OSS 显式 Cypher 分发
    StructuredQueryStrategy <|.. CypherStrategy
    StructuredQueryStrategy <|.. RelationStrategy
    RelationStrategy --> CypherStrategy : 原单订单路径
    RelationStrategy --> RelationQueryHandler : 受控关系路径
    RelationQueryHandler --> VerifiedModelRead : 读取经核验快照
    VerifiedModelRead .. ModelReader : 装配默认绑定到 read 方法
    VerifiedModelRead --> EffectiveModel : 返回同一次请求的快照
    RelationQueryHandler --> ExpectedBinding : 从编译快照保存预期绑定
    ModelReader --> EffectiveModel : 返回请求快照
    RelationQueryHandler --> RelationArtifactReader : 读取同一发布的关系附件
    RelationArtifactReader --> LocalArtifacts : 核对清单与附件摘要
    RelationQueryHandler --> RelationConceptBinder : 传入句型、附件与快照
    RelationConceptBinder --> EffectiveModel : 精确查找映射与图结构
    RelationQueryHandler --> RelationContextBuilder
    RelationContextBuilder --> EffectiveModel : 核对映射和声明
    TBoxContextBuilder <|-- NativeTBoxContextBuilder
    RelationContextBuilder .. TBoxContextBuilder : 设计参考 读取关系两端
    RelationContextBuilder .. SQLGenerator : 设计参考 组装物理上下文
    RelationContextBuilder .. OntologyGraphTool : 设计参考 从已选类补充关联结构
    RelationQueryHandler --> RelationPlanner : 传入唯一句型、编号及已核验上下文
    RelationPlanner --> RelationPlan : 确定性组装并校验
    RelationQueryHandler --> RelationCompiler : 传入核准的 RelationPlan
    RelationCompiler --> RelationPlan : 编译为参数化 Cypher
    RelationQueryHandler --> BoundRelationExecutor
    BoundRelationExecutor --> ExpectedBinding : 携带原快照绑定
    BoundRelationExecutor --> VerifiedNeo4jExecutor : 新的受控入口
    VerifiedNeo4jExecutor --> ExpectedBinding : 读取前与交付前复核
    VerifiedNeo4jExecutor --> RelationResultChecker : 校验原始行
```

自托管装配复用策略协议和快照读取契约。关系执行入口是所需的最小执行器改动。入口绑定关系计划类型和服务端校验，单订单 `execute_bound` 仍走现有的语句形状与原始行校验。读取范围由关系处理器校验并随票据交给执行器复核。

### 四阶段、复用边界与验收条件

组合入口的受控句型负责路由和保留问句中的已识别条件。选中关系处理器后，才进入下表四个阶段。所有阶段使用同一个请求的模型快照、图源绑定和时限。参考流程见[原生 Tier 2 查询设计](../../../docs/architecture/coa-native-tier2-query.md#engines)。

| 阶段 | 直接复用 | 适配与新增 | 通过条件 |
| --- | --- | --- | --- |
| 1. 概念绑定 | 复用同一请求的 `EffectiveModel`、已发布本体元数据和关系绑定逻辑。 | 用唯一句型确定所需的类、关系和字段。从同一清单下的关系制品读取引用，用完整 IRI、声明图和修订精确匹配快照，核对映射、类型、业务键及边方向。 | 在无向量服务和独立关系索引的部署中，CQ2、CQ3 能绑定各自的固定路径和字段。错发布附件、缺失或不唯一的映射在组装计划和读取业务数据前终止。 |
| 2. 组装关系上下文 | 消费同一请求的 `EffectiveModel`、已绑定概念和已发布本体元数据。 | `RelationContextBuilder` 参考 `TBoxContextBuilder` 的关系两端读取，以及 `SQLGenerator` 和 `OntologyGraphTool` 的关联结构补充方式，从同一发布补齐 Neo4j 标签、业务键、字段和边方向。 | CQ2 上下文包含客户编号、订单号和 `PLACED` 方向。CQ3 上下文包含两段路径、明细复合键及商品编号。制品缺失、定义域或值域不符、方向失配时报告模型不可用，业务读取次数为零。 |
| 3. 确定性组装与校验计划 | 复用 `RelationPlan` 的结构及基于句型的校验思路。 | 规划器以唯一匹配的句型、捕获的编号和已核验的上下文组装固定路径计划。编译前核对编号等值条件、完整路径、读列和投影。 | 重复请求得到同一计划，切换编号只改变参数。歧义、条件缺失或追加、方向失配和未声明字段均在业务读取前拒绝。全程无大模型调用。 |
| 4. 生成后检查与执行 | 复用 `StrategyContext` 的时限与轨迹，以及已有图源核验、只读事务、票据和审计。 | 新增关系读取范围检查、编译结果复核与多行结果校验。通过独立的关系执行入口复用执行器内部流程，原有单订单入口继续使用原校验。 | CQ2 返回 O001、O002、O003。CQ3 返回第 1 行 A、第 2 行 C。执行前范围或图源检查失败时无业务读取，读后复核失败则丢弃所有结果。缺商品、重复业务标识或无法确认完整性时返回 `QUERY_INCOMPLETE`。成功空集返回 `EMPTY`。 |

原生 RDF 查询由 `NativeNLtoSPARQL` 创建 `NativeTBoxContextBuilder`，它继承 `TBoxContextBuilder`。参考的是基类读取对象属性及其定义域、值域的方式。SQL 路径由 `SQLGenerator._expand_with_fk` 扩展候选表，策略还可向生成器注入 `OntologyGraphTool.expand_from`，从已选类 IRI 补齐中间表及列。Cypher 使用这个分工思路，由自身的关系上下文构造器从已核验映射补齐路径涉及的标签、键和字段。参见[原生 RDF 生成器](../../../packages/context-manager/src/coa_serve/tier2/sparql/nl_to_sparql.py)、[原生 RDF 上下文](../../../packages/context-manager/src/coa_serve/tier2/sparql/native_context.py)、[TBoxContextBuilder](../../../packages/context-manager/src/coa_serve/tier2/ontop/tbox_context.py)、[SQLGenerator](../../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/sql_generator.py)和[OntologyGraphTool](../../../packages/context-manager/src/coa_serve/tier2/tools/graph_tools.py)。

CQ2 以客户编号 `C001` 为筛选参数，沿 `Customer → PLACED → SalesOrder` 返回订单号。用获准且存在的 `C002` 对照验证，预期为 O004、O005。CQ3 以订单编号 `O001` 为筛选参数，沿 `SalesOrder → HAS_LINE → OrderLine → FOR_PRODUCT → Product` 返回行号和商品编号，按订单号与行号核对明细。用 `O002` 对照验证，预期为第 1 行 B。以同一绑定的 Neo4j 只读直查和[S2 来源快照](../../../packages/ontology-engine/tests/unit/vs01_s2_source.json)为参照，比较完整行与业务键。CQ2 无序比较订单号，CQ3 比较行号到商品的完整对应关系。

分别保存以下验收证据。环节 1 记录命中的句型、绑定的概念及失败原因。环节 2 对照 CQ2、CQ3 的预期键、字段和有向路径。环节 3 直接对照固定句型的预期计划，并用重复请求、替换编号和非法条件核对确定性及拒绝行为。环节 4 在无大模型客户端、向量服务和独立索引的部署中，通过 MCP 执行 CQ2、CQ3 并对照 Neo4j 只读直查。所有执行前拒绝以业务语句计数为零验收，本体声明探测和连接核验另计。

### UML 时序图

图中展示启用时的关系请求，以及同一装配中 CQ1 的分流。关系路径的失败统一结束当前请求。

```mermaid
sequenceDiagram
    autonumber
    participant Caller as MCP 调用方
    participant Tier as StructuredQueryTier
    participant Route as RelationStrategy
    participant CQ1 as CypherStrategy
    participant Handler as RelationQueryHandler
    participant Model as VerifiedModelRead（默认 ModelReader.read）
    participant Reader as RelationArtifactReader
    participant Artifacts as LocalArtifacts
    participant Concepts as RelationConceptBinder
    participant Context as RelationContextBuilder
    participant Planner as RelationPlanner
    participant Compiler as RelationCompiler
    participant Bound as BoundRelationExecutor
    participant Exec as VerifiedNeo4jExecutor
    participant Graph as Neo4j
    participant Rows as RelationResultChecker

    Caller->>Tier: query 固定 Tier 2 和 nl_to_cypher
    Tier->>Route: resolve 问句与 StrategyContext
    alt 原单订单问句
        Route->>CQ1: resolve
        CQ1-->>Route: 原单订单结果或受控错误
    else 唯一命中关系句型
        Route->>Handler: 问句与已识别条件
        Handler->>Model: 通过注入的 read 核验发布及图源绑定
        Model-->>Handler: 同一请求的 EffectiveModel
        Handler->>Reader: 按原快照定位受控句型所需的关系附件
        Reader->>Artifacts: 读取对应清单和关系制品
        Artifacts-->>Reader: 清单与附件字节
        Reader-->>Handler: 返回范围和摘要均匹配的关系制品
        Handler->>Concepts: 用唯一句型及同一快照绑定概念
        Concepts-->>Handler: 已核对的类、属性与关系映射
        Handler->>Context: 用原快照与已绑定概念组装上下文
        Context->>Context: 在线核对关系声明
        Context-->>Handler: 键、字段和有向路径
        Handler->>Planner: 已匹配句型、捕获的编号和已核验上下文
        Planner->>Planner: 组装 RelationPlan 并核对完整条件
        Planner-->>Handler: 经校验的确定性计划
        Handler->>Handler: 核对关系读取范围
        Handler->>Compiler: 编译受控计划
        Compiler-->>Handler: 参数化语句与实际读取字段
        Handler->>Handler: 从用于编译的快照建立 ExpectedBinding
        Handler->>Bound: 提交已复核范围的计划、预期绑定和票据
        Bound->>Exec: execute_relation_bound 携带同一预期绑定
        Exec->>Exec: 检查计划形状、绑定、证明与授权
        Exec->>Graph: 执行有界只读事务
        Graph-->>Exec: 原始行
        Exec->>Exec: 交付前再次对照预期绑定并复核授权、取消与时限
        Exec->>Rows: 核对键、字段、缺值、重复和探测上限
        Rows-->>Exec: 已校验的完整行
        Exec-->>Bound: 完整行或受控错误
        Bound-->>Handler: 返回执行结果
        Handler-->>Route: 结果、空集、明确截断或受控错误
    else 句型有歧义
        Route->>Route: 生成不可表达错误
    end
    Route-->>Tier: 返回结果或受控终止
    Tier-->>Caller: 现有响应契约
```

时序图的读取参与者表示注入的可调用契约，默认直接调用 `ModelReader.read`。Neo4j 是外部数据源，类图中的原生 SQL 和 RDF 参考类不参与此请求。图中的阶段调用以成功路径排列。阶段 1 至 3、编译范围或执行前检查失败时，立即返回受控错误且不发送业务语句。事务开始后发现绑定、授权或结果完整性失效时，丢弃全部行。关闭扩展时，分发器直接调用 `CypherStrategy`。

### 发布制品与请求级模型

新增独立的关系查询制品，包含受控词条、句型标识、路径和字段对应关系，随新发布通过 `release_files` 纳入同一清单。原有 `query-lexicon.json` 继续服务 CQ1，避免额外声明检查改变其可用性。关系侧适配器从现有已核验模型的业务域、发布和清单摘要定位制品，复用公开的发布核验和清单接口，并对读取的字节核对清单记录及摘要。查询期间沿用同一绑定，拒绝未登记制品、旧版本和请求内切换。若发布清单从未登记关系附件，且共享制品完整，CQ1 继续可用，关系请求返回模型不可用。若清单已登记的附件丢失或摘要不符，`LocalArtifacts.verify_release` 将拒绝整个发布，CQ1 和关系查询都返回模型不可用。关闭扩展也保留这一完整性检查。关系专用配置和独立在线关系核验失败属于关系路径故障。

关系组件核对完整本体标识符、声明图、修订、数据字段类型和图关系两端方向。在线检查复用受保护的只读端点及请求时限，另行核验新增术语，包括对象属性类型、定义域和值域。阶段二只接受已登记的客户→订单、订单→订单行→商品两种查询。语句标识符由核验后的模型取得，业务值和行数上限通过参数传入。

### 查询范围与执行器的最小扩展点

关系访问规则由服务端配置独立提供，按可信主体、业务域、图源、起点类及键值、关系方向和所在类的字段判断。CQ2 的规则须明确允许读取该客户路径覆盖的订单集合，CQ3 须明确允许读取指定订单的明细和商品。现有单订单规则不能自动转换成上述权限。编译前判定请求范围，编译后根据同一决策复核实际读取与返回的字段，包含用于验证的附加字段。沿用执行票据的再次检查，范围失效时按现有执行边界停止或丢弃结果。

现有执行器的内部校验固定为单订单，因而仅组合策略或在外层校验无法复用整条执行链。为自托管关系查询提供独立的绑定执行入口，通过内部扩展点复用已有图源和只读证明检查、只读事务、时限、票据及审计。原执行入口、接口签名和默认校验固定保持现状。内部扩展点只接受受控的计划类型及配套校验，不接收公共请求传入的语句或校验器。新增入口只接受阶段二两种固定长度和方向的受控查询形状，并在发送语句前确认计划与通过范围检查的路径、条件和字段一致。隔离测试执行器如需支持关系用例，以相同边界扩展。原生启动、路由及只读证明规则无需修改。

### 多行结果的判定

CQ2 以订单号识别每行。CQ3 以订单号与行号识别每行，逐行核对商品标识，保留行号与商品的对应关系。图中已有的明细缺少必需商品时应报告结果不完整，不能因为查询连接未命中而静默省略该行。校验原始行的字段、类型、范围和重复标识，完成后再应用调用方的结果上限。CQ3 的受控编译必须保留已匹配的订单行，即使商品关系缺失也留下明细和缺失值供校验。禁止在完整性检查前去重或按调用方上限截行。达到服务端探测上限而无法确认完整性时返回 `QUERY_INCOMPLETE`。调用方的交付上限只截取已核验的结果，并标记截断。无匹配数据且查询正常完成时沿用 `EMPTY`。

S2 图核验检查 `FOR_PRODUCT` 的出边基数，缺商品的候选图不得正式激活。用两组独立证据验收：候选图测试验证激活拒绝，查询交付测试在隔离夹具核对缺商品时明细仍被查询返回，再向执行器注入该原始行，验证完整性校验返错且交付零行。正式激活的 S2 用于验证成功路径、无匹配和服务端探测上限。参见[图核验](../../../libs/model-runtime/src/coa_model_runtime/graph_verification.py)和[S2 图结构](../../../deploy/macos/vs01/s2/lpg-schema.json)。

## Risks / Trade-offs

- 句型重叠可能改变既有问句的处理路径。用现有单订单测试语料、两类有效关系问句和歧义用例核对路由互斥。
- 关系配置、制品或在线声明失效可能影响请求。将这些依赖限定在选中的关系路径，分别验证关系请求在业务读取前停止及 CQ1 的原有行为。
- 路由句型与发布制品定义可能不一致。按句型标识核对绑定关系、完整路径和投影，并以额外条件、错误编号及关系方向失配验证错误计划在业务读取前终止。
- 新增执行入口可能放宽原校验。核对代码依赖方向，并回归单订单重复键、图源切换、期限和只读证明检查。

## Migration Plan

1. 用无扩展配置的原生启动和自托管查询记录现有行为。准备独立验收部署，发布含关系制品的新版本，按既有流程核验并激活图源，配置明确的关系读取范围。
2. 显式开启扩展，在同一部署通过 MCP 验证 CQ1–CQ3。对比开启前后的原有入口、身份与授权结果、响应结构和单订单拒绝行为。
3. 关闭扩展并移除专用配置，再次验证原生启动和 CQ1。需要回退发布时，通过现有部署指针切换到此前已核验的版本。
