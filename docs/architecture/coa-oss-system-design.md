# COA 开源化扩展系统架构设计

**内部评审草案　·　修订 2026-12-23**

依据《Amazon COA 开源化扩展方案》评审稿 v0.3 第 2–7、12–15 节及[同源 Markdown](./coa-oss-review.md)。代码基线为 COA v0.4.0，`dev/v0.4.0`，提交 `9318d98a744f125ad339e912a6de4ccf9a632987`。

> **以 COA 0.4 发布和部署为本体生命周期主干，在自托管外围接入兼容服务。** Engine 管理版本、部署和活动状态。OpenMetadata、Ossie、Ontop 与 Spice 的完整指标链仍是目标设计；已验证的 Neo4j 查询是另一条有明确范围的路径。

**评审导航**　[系统总览](#overview)　·　[扩展方式](#extension)　·　[组件替换](#replace)　·　[建模与发布](#model)　·　[查询执行](#serve)　·　[部署与恢复](#runtime)　·　[验收与增量开发](#verify)

**证据和版本**　行为基线为 `9318d98a`。以下“已验证”指 2026-12-23 工作树中指定环境、用例和报告所记结果，相关装配与报告当时尚未跟踪；“待验证”不代表已交付。证据见[本体后端验收](authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)、[保护范围基线](authorization/related/local-engine-backend/vs-ontology-engine-local-backend-baseline.md)和 [Neo4j 查询验收](../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)。客户现场组合、控制台浏览器交互和真实 VKG 翻译链仍待验证。

<a id="overview"></a>

## 1　系统总览

```mermaid
flowchart LR
    UI["控制台 · 浏览器交互待验"] --> API["授权器与 API 代理"]
    API --> OE["Ontology Engine · 发布与部署"]
    OE --> DB[("ExtendDB / PostgreSQL · 演示验证")]
    OE --> S3[("S3 兼容存储 · 演示 SeaweedFS")]
    OE --> RDF[("Fuseki · 单 TDB2 数据集")]
    OE --> EVENT["事件适配 / 重载消费者"]
    EVENT --> DEMO["VKG 制品交接替身 · 已验证"]
    OM["OpenMetadata 与 Ossie · 目标设计"] -.-> OE
    CLIENT["外部 Agent / MCP 客户端"] --> MCP["自托管 MCP 查询 · 身份与 Namespace 授权"]
    MCP --> SERVE["Serve 自托管查询扩展 · 授权、本体映射与 Cypher 编译"]
    SERVE --> NEO[("Neo4j 只读查询 · S2 指定用例")]
    FUTURE["Ontop → Spice 联邦查询 · 待验证"] -.-> SERVE
```

实线展示已有装配或特定验收路径，虚线表示目标接入；每条线的验证范围以对应报告为准。

![COA 自托管分层架构：入口、业务、外围兼容及数据存储](./diagrams/coa-oss-layered-architecture-development-status.svg)

[查看分层架构 SVG](./diagrams/coa-oss-layered-architecture-development-status.svg)

### 1.1　系统边界与责任

| 责任方 | 权威内容 | COA 如何使用 | 边界 |
|---|---|---|---|
| 指标平台 | 公式、口径、外部稳定 ID、批准版本、停用事件 | 经 Apache Ossie YAML 单向导入，生成可执行的版本 | COA 不反写定义。缺失条件不能靠名称补全 |
| OpenMetadata 2.1.x（OM） | 技术元数据、数据资产、血缘、数据质量 | 按授权选择快照，关联字段、键与质量证据 | 保留现有部署与后台数据库。目录可见不授予业务数据读取权 |
| COA | Namespace、提案与审批、本体、映射、指标、能力问题、查询授权 | 绑定资产和指标，管理发布版本与执行计划 | 同一请求固定一套版本。权限用当前有效策略 |
| Jena Fuseki（替换云托管数据库）  | COA 的 RDF 业务本体、属性、关系和语义链接 | 写入候选图，按批准版本查询 | 专用 Dataset。业务明细留在源端，禁止写 OM 管理的图 |
| Spice.ai OSS（SDM已经集成）  | 对获准业务源执行联邦 SQL | 读取业务 SQLite 与 Parquet，返回查询结果 | 不负责指标审批。禁止挂载 COA 状态、OM 后台库及任意文件目录 |

### 1.2　一次业务请求如何贯穿系统

以下为目标场景，尚非端到端验收结论。以“2026 年 1 月华东已支付金额是多少”为例。**Scan** 从 OM 确认 `sales_order.customer_id` 指向 `customer.customer_id`。**Model** 将“已支付”绑定到 `order_status = 'PAID'`，把“华东”绑定到客户区域，按订单粒度汇总 `amount_cents`。定义、条件、区域维度和映射一起审核。**Serve** 选择已发布指标，校验调用方对两表及所需字段的权限，执行后返回 **300 元**，附上口径版本、S1 快照、查询路径和证据引用。

只导入无条件 SUM 时，系统只能证明能计算全状态金额。若支付条件无法完整表达，应报告不支持。若区域过滤丢失而返回 800 元，结果判错，即使 SQL 执行成功。

<a id="extension"></a>

## 2　如何保留主干并扩展

```mermaid
flowchart LR
    UI["控制台 / Smithy 契约"] --> AUTH["授权器与代理"] --> CORE["Engine 与发布部署"]
    CORE --> SDK["SDK · 配置兼容端点"]
    SDK --> DB["ExtendDB + PostgreSQL"]
    SDK --> S3["S3 兼容存储"]
    CORE --> ADAPT["自托管协议适配 · 补齐实测缺口"] --> F["Fuseki、事件和其他服务"]
    OTHER["已有 coa-local-api · 独立状态"]
```

保护源码和默认入口。先使用已有配置，再验证兼容服务；确有协议缺口才增加外围适配。已有 `coa-local-api` 生命周期与 Engine 生命周期使用独立资源。

### 2.1　装配顺序

1. **独立启动。** 自托管装配加载许可端点、命名空间和服务身份，保留入口和工厂。AWS SDK 可以访问显式配置的兼容端点；验证受测流程不访问 AWS 托管端点、云端 STS 或实例元数据。
2. **构建显式依赖。** 依次提供状态与制品存储、只读 OM 连接器、指标目录、图存储、受控 SPARQL 客户端和 SQL 执行器。任何必需依赖缺失即停止相应能力，禁止使用默认云端实现补位。
3. **复用对象。** 在适配边界转换元数据、RDF、SQL 和结果。保留上游领域校验、修订、编译与审核语义。API 链已有演示验证；控制台浏览器交互及生产身份链路仍需独立验收。
4. **按入口做回归。** 固定输入运行上游测试和开源版验收。每次升级检查默认行为、构造参数、模块导入副作用和两条路径的结果差异。仅在外部装配受阻时，单独提交最小接口改动申请及回退步骤。

### 2.2　代码落点与适配契约

下表区分拟议指标查询路线与已实现的本体发布装配。接入点是职责边界，具体接口仍须按实际调用验证。

| 接入点与基线源码 | 拟新增实现 | 契约与必须保留的行为 |
|---|---|---|
| E1　[MetadataConnector](../../packages/sources/src/coa_sources/database/connectors/base.py) 与 [CatalogTable](../../packages/ontology-engine/src/coa_ontology/inducer/services/data_catalog.py) | OM 只读连接器及目录转换 | `test_connection` 检查访问，`discover_metadata` 返回发现结果。再转成建模目录，保留源、表、字段、约束与审核状态 |
| E2　[GraphStore](../../packages/ontology-engine/src/coa_ontology/stores/base.py) 与 [工厂](../../packages/ontology-engine/src/coa_ontology/stores/factory.py) | 图客户端 + 外围 Neptune 协议适配 | 覆盖 `load_turtle`、`get_graph_turtle`、`get_namespace_schema` 及类与属性写入。按命名空间限定读写，用图等价性与版本读回验收 |
| E3　[Catalog](../../libs/common/src/coa_common/governed_model/catalog.py) 与 [EnvelopeStore](../../libs/common/src/coa_common/governed_model/store.py) | 隔离候选目录，后续接入持久化存储 | 由 `Catalog(store=…)` 注入。对象正文、修订摘要、键枚举、快照和失败恢复需一致。文档是计算依据，图链接仅引用其 ID 和版本 |
| E4　[SPARQL 客户端](../../packages/context-manager/src/coa_serve/clients/sparql_clients.py) | Fuseki 端点与客户端工厂 | `SparqlClientCache(factory=…)` 提供 `query / ask / construct / close`。按源与命名空间选定受控端点，禁止用户传入任意地址 |
| E5　[QueryExecutor](../../packages/context-manager/src/coa_serve/clients/base.py) 与 [组合执行器](../../packages/context-manager/src/coa_serve/clients/composite_executor.py) | Spice SQL 适配与执行 | 保留 `execute`、`health_check`、参数、行数限制、超时与 `QueryResult`。指标路径还依赖计划准备、计划执行和方言解析，详见第 5 节 |
| E6　[VKG 启动](../../packages/vkg/entrypoint.sh) 与 [翻译服务](../../packages/vkg/translate-server.py) | S3 兼容制品存储及重载消费者 | 演示使用 VKG 交接替身验证制品和版本；真实 VKG 启动、映射与翻译尚待验证 |
| E7　[本体状态](../../packages/ontology-engine/src/coa_ontology/dynamo_store.py) 与 [Serve 启动](../../packages/context-manager/src/coa_serve/main.py) | DynamoDB 客户端及兼容端点；Serve 独立装配 | Engine 独占版本、任务、锁和 ACTIVE；ExtendDB 与表结构经 SDK 接入。指标目录状态另行设计 |

### 2.3　四个需要提前验证的耦合点

| 现有约束 | 首选扩展方法 | 仍然受阻时的最小变更候选 |
|---|---|---|
| 部分模块导入时即解析 S3 桶等资源，原 Serve 入口构造 Athena 客户端 | 仅加载所需领域模块。显式设置兼容端点和凭据，检查实例元数据与云端访问，记录调用栈 | 将资源解析延迟到原 AWS 工厂，默认配置保持原行为 |
| [建模策略](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py) 涉及提取、嵌入和匹配，图与向量存储由同一工厂创建 | 首期用固定候选提案，实测审核、映射与约束。显式提供图存储，未覆盖的智能建模路径关闭 | 分离图与向量依赖。上游异常后的新建概念结果不能算作匹配成功 |
| [指标读取](../../packages/metric-service/src/coa_metrics/metric_reader.py) 与 [导出](../../packages/metric-service/src/coa_metrics/export_report.py) 存在 [Neptune 存储](../../packages/metric-service/src/coa_metrics/governed_store.py) 构造路径 | 在独立入口把同一版本的 Catalog 交给导入、编译和读回验证。逐个检查绕过该目录的读取点 | 抽取可注入的目录提供者，保留 Neptune 默认实现 |
| [编排器](../../packages/context-manager/src/coa_serve/orchestrator.py) 与 [Tier 2 策略](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py) 检查具体执行器类型 | 先用既有组合执行器承接 Spice，验证授权计划与最终 SQL 一致 | 以最小的计划执行接口替代具体类型判断，原组合执行器继续实现该接口 |

以上情形均需留下测试和差异记录。目标是零主干修改，现阶段尚不能承诺完整 Web、MCP、智能建模与所有指标路径都能零修改运行。

<a id="replace"></a>

## 3　具体替换哪些组件

| 上游职责 | 当前实现或目标 | 状态与剩余验收 |
|---|---|---|
| 资产发现与指标导入 | OpenMetadata、Ossie 及受审目录 | 目标方案；真实资产绑定与完整链待验 |
| Neptune 本体图 | 图客户端经外围 Neptune 适配器访问单个 Fuseki/TDB2 数据集 | 演示验证路径、GSP、命名图与切换；SHACL 和现场配置另验 |
| DynamoDB 状态 | SDK 通过端点配置访问标准版 ExtendDB 和 PostgreSQL | 演示验证登记、事务与锁；政务现场采用客户 PostgreSQL 并复验 |
| S3 快照与 latest/ | SDK 使用 S3 兼容端点，演示为 SeaweedFS | 演示通过；现场优先客户已准入存储并复验 |
| API Gateway / Cognito | HTTP 适配器装配授权器、代理和 Keycloak | HTTP 链演示验证；控制台浏览器交互待验 |
| EventBridge / VKG | PutEvents 兼容端点与重载消费者；演示 VKG 交接替身 | 事件和替身交接已验证；真实 VKG 翻译与重载待验 |
| OpenSearch / Bedrock | 演示 OpenSearch 与嵌入兼容服务 | 演示操作和维度已验证；模型质量及政务现场安全待验 |
| Athena / 联邦查询 | Ontop → Spice 目标方案 | 真实跨源执行、授权与独立复算待验；Neo4j 路径见第 5 节 |
| 日志、凭据与监控 | 显式配置、最小权限和脱敏审计 | 演示采样有界；现场凭据、证书、审计和监控待验 |

[OpenSearch 演示适配](../../deploy/macos/vs-onto-engine-local/os_compat/sitecustomize.py)通过 `sitecustomize` 在启动时重包装客户端，源码未改但运行时行为改变，升级时须重新评审和回归。演示 OpenSearch 关闭安全插件，仅用于演示，政务现场须另行验证认证、加密和访问控制。

**替换的最小单位是职责。** 例如，只把图端点改为 Fuseki，指标读取仍可能访问 Neptune。只挂载本机文件制品，导入时解析 S3 桶仍可能触发 AWS 调用。每次替换都要验证启动、读取、写入、失败回退和关闭五个环节。

<a id="model"></a>

## 4　Scan 与 Model 的扩展设计

### 4.1　资产、指标与本体如何绑定

| 层次 | S1 示例 | 一致性检查 |
|---|---|---|
| 资产身份 | OM 资产 UUID、FQN、快照版本、字段路径 | 在批准的 Namespace 中唯一定位。改名保留身份，删除重建须再核准 |
| 物理映射 | `dataSourceId`、Spice 数据集、`sales_order.amount_cents` | 业务源、表、列与类型匹配。技术目录名、逻辑名和 SQL 表名分别记录 |
| 业务概念 | Customer、SalesOrder、本体 IRI 与 R2RML | 一位客户可有多笔订单，每笔订单只对应一位客户。缺主键不得虚构实体 |
| 指标语义 | 外部指标 ID 与版本、COA 指标 ID 与修订、分群与维度 | 订单粒度、金额单位、PAID、时间归属及客户区域都可追溯 |
| 发布上下文 | 命名空间、有效版本、制品摘要与授权策略版本 | 校验引用完整，避免同名对象跨命名空间串用 |

**建模制品分工**　OWL 定义概念与关系，R2RML 说明如何从关系表取得它们，SHACL 检查 RDF 约束。复用[映射生成逻辑](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py)和[约束配置](../../packages/ontology-engine/src/coa_ontology/validation/shapes/config.py)。首期以受审提案和独立 RDF 反例验证。例如删除 O001 金额后，报告必须指向缺失金额的约束路径。业务源全量入图不在首期范围。

### 4.2　从 Ossie 到 COA 模型

依据 [Smithy 导入契约](../../models/src/main/smithy/metric-service.smithy)、[Ossie 导入器](../../packages/metric-service/src/coa_metrics/ossie.py)、[第三方文件转换](../../packages/metric-service/src/coa_metrics/ossie_foreign.py)及[锁定的 Schema](../../packages/metric-service/src/coa_metrics/schemas/ossie-0.2.pinned.json)。

- 接口语义沿用 `POST /namespaces/{namespaceId}/import-metrics`。`documentFormat=ossie`，`content` 携带 YAML，明确绑定 `dataSourceId`。先用 `dryRun=true`、`acceptLosses=false` 预检。`coa-native` 是另一种文件格式，`raw` 是一种指标类型。
- 冻结导出器、Schema 摘要与样本版本。基线采用 Ossie 0.2.x 和锁定的 0.2 Schema，S1 用 `0.2.0.dev0`。其他版本或未知必需扩展需要明确转换与复核。
- 预检后在隔离目录中执行正式导入，读回对象并比较语义。检查自动补列、主键、关系基数、时间、单位、过滤和维度。`losses` 为空仍须检查 `foreign_defaults`。禁止自动接受损失或用 `replace` 覆盖同名 Ossie 对象。
- 转换报告区分等价、需扩展、待复核、不支持。只有语义完整且通过独立复算的候选可以进入发布审核。依赖缺失或部分失败时整批隔离。

| 外部表达 | 目标表示 | 当前证据与首期处理 |
|---|---|---|
| `SUM(orders.amount_cents)` | `aggregate`，单列求和 | v0.3 记录可导入。实际执行应为 120000 分，不能标成已支付 |
| 仅 PAID 的金额 | 经批准的 Segment + 聚合，或具备键与条件的 `fragment` | 直接导入条件 CASE 已被拒绝。白名单扩展须证明等价并算出 80000 分，否则继续拒绝 |
| 支付额 ÷ 去重客户数 | 明确引用两个基础指标、去重粒度和零分母规则 | 直接导入比率已被拒绝。首期仅承诺可解释地拒绝，声明支持前追加派生验收 |
| 经审核的完整 SQL 或 SPARQL | `raw`，由 Serve 在授权范围内执行 | 保留原查询和批准范围。不得用它静默替代被拒绝的结构化指标 |

### 4.3　候选版本的生成与审核

```mermaid
sequenceDiagram
    autonumber
    participant P as 指标平台
    participant O as OpenMetadata
    participant C as COA 独立入口
    participant M as 模型与候选目录
    participant V as 发布控制
    O-->>C: 获准资产快照与键关系
    P-->>C: 已批准 YAML、外部 ID 与版本
    C->>C: 校验来源、摘要、命名空间和字段绑定
    C->>M: 预检 Ossie 并检查默认值与语义损失
    alt 校验失败或条件不完整
        M-->>C: 返回差异与拒绝原因
        C->>V: 记录失败，保留当前版本
    else 语义完整
        C->>M: 隔离导入、关联本体和映射、读回验证
        M-->>C: 候选目录、图、修订与制品清单
        C->>V: 提交约束报告、独立复算结果和审核意见
        alt 审核通过且制品齐备
            V->>V: 校验旧版本并条件切换
            V-->>C: 返回生效版本或并发冲突
        else 审核未通过
            V-->>C: 隔离候选，旧版本继续生效
        end
    end
```

**首期边界**　上图是指标候选导入的目标流程，不表示本体部署按此实现。指标目录与图服务的跨存储恢复仍须单独验收；本体发布和部署按第 6 节执行。

<a id="serve"></a>

## 5　Serve 查询路由与执行器

**已验证路径**　显式 `standard / Tier 2 / nl_to_cypher` 经 MCP 和 Serve 授权后查询 Neo4j，S2 用例返回订单 O001 的 `PAID`，并验证指定越权拒绝。覆盖范围及环境见 [VS02A 验收](../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)。任意自然语言、其他数据源和在途撤权不由此推断通过。以下 Ontop、Spice 与指标路径为目标设计，需独立实现和验收。

### 5.1　入口先确定请求语义

| 入口与层级 | 允许路径 | 限制 |
|---|---|---|
| EvaluateMetrics 结构化调用 | 目录允许的 `aggregate` 及成员操作，按批准的维度、分群和时间范围编译 | 拒绝时直接返回原因，禁止降级到自由 SQL |
| Serve Tier 1 | 已批准指标精确匹配。`fragment` 走参数化路径，`raw` 走受控原文路径 | 检查参数、基数与任何新增筛选是否被满足。图指标选择对应 SPARQL 路由 |
| Serve Tier 2 | 普通问题有额外维度或条件时，保留已有公式并选用本体引导 SQL 或 Ontop | 标识临时分析。首期允许手工审核的跨源计划，单独报告其覆盖范围 |
| Tier 3 | 复杂问题的多步推理与证据综合 | 首期关闭，不能用于掩盖前两层的拒绝或失败 |

### 5.2　三条执行路径

```mermaid
flowchart TB
    U["请求、身份、命名空间"] --> G{"授权与版本有效？"}
    G -->|否| X["拒绝并记录原因"]
    G -->|是| R["选择获准计划"]
    R -->|A| A["指标编译或受审 SQL"]
    R -->|B| B["虚拟图 SPARQL 策略检查"]
    R -->|C| C["业务图 SPARQL 策略检查"]
    B --> O["Ontop 翻译 · SQLGlot 转换"]
    O --> D["适配 Spice 方言"]
    A --> D
    D --> F{"目标语句授权通过？"}
    F -->|否| Y["阻止执行并记录差异"]
    F -->|是| S["Spice.ai 只读执行"]
    C --> J["Fuseki 查询已发布图"]
    S --> E["答案、版本、路径和质量"]
    J --> E
    classDef stop fill:#FDEDEB,stroke:#C57872,color:#873633
    classDef service fill:#E2F6F1,stroke:#6CBBAA,color:#076557
    classDef check fill:#FFF2DA,stroke:#DAB16D,color:#90500B
    class G,F check
    class X,Y stop
    class S,J service
```

所有策略检查失败一律拒绝。执行不可用单独报告错误，禁止当作空结果。**B 查询映射到业务数据的虚拟图，C 查询已经保存在 Jena 中的语义关系。** 两者都使用 SPARQL，但端点、授权对象和证据不同。

### 5.3　从 Athena 到 Spice 的适配

| 环节 | 基线行为 | 开源入口的处理 |
|---|---|---|
| 虚拟图翻译 | Ontop 读取 OWL 与 R2RML，结合 H2 的空表结构生成 H2 方言 SQL | 保留 Ontop、[映射校验](../../packages/vkg/check-mapping.py)和[建表脚本](../../packages/vkg/load-schema.sh)。H2 只提供关系结构，业务行留在源端 |
| SQL 转换 | [VKG 客户端](../../packages/context-manager/src/coa_serve/clients/vkg.py)及翻译服务使用 SQLGlot，近似按 PostgreSQL 解析 H2 SQL，再转成 Trino 方言 | 首期保留这段转换，追踪输入输出与转换状态。遇到原文回传、解析失败或转换结果无法证明时阻断，不能仅凭输出非空放行 |
| 目标适配 | Athena 为原联邦执行服务。Trino 是这一段使用的 SQL 方言 | 对照 Spice 所采用的 DataFusion SQL 验证函数、引号、别名、日期、时区、整数分、DECIMAL、NULL、除法和 LIMIT。无需部署 Trino 服务 |
| 策略核验 | [SQL 防火墙](../../packages/context-manager/src/coa_serve/tier2/sql_firewall.py)按已有方言处理 SQL | 先检查原计划，再校验最终可执行语句。对不支持的目标语法拒绝，禁止依赖原方言解析成功来推断目标安全 |
| 数据执行 | 上游组合执行器可分派到不同引擎 | POC 只向获准的 Spice SQL 端点发送最终获批语句。使用含 ADBC 支持的发行版及 SQLite 驱动读取业务库，文件源读取 Parquet。SQLite 加速器不能替代源连接器 |

**E5 的实现顺序**

1. 先验证纯 SQL 路径。适配器接收上游参数、Namespace、`data_source_id`、`max_rows` 和 `timeout_seconds`。按字段类型传递参数，无法安全绑定时拒绝。验证截断标记、超时、取消、错误分类和结果类型。
2. 再验证指标路径。基线 `CompositeQueryExecutor` 的联邦参数名为 `athena_executor`，类型允许传入 `QueryExecutor`。可先在开源入口传入 Spice 实现并关闭其他执行器，实测 `prepare_metric_query`、`execute_metric_plan` 和 `resolve_target_dialect`。参数可注入只说明构造可行，不能证明路由、表名改写和权限判定正确。
3. 对比准备计划与实际发送的语句。最终授权绑定身份、命名空间、版本、物理表列、参数和 SQL 摘要。若已有计划按 Athena 语句封装，适配后须重新核验并固定目标语句。无法保证审核与执行内容一致时停止该路由，按 2.3 节评审最小接口调整。
4. 最后接入真实 Ontop 输出。记录 SPARQL、映射版本、H2 SQL、中间 SQL、目标 SQL 与独立参考值。使用受控样本保存证据。仅手写可运行 SQL 不能通过这项验收。

### 5.4　图服务的读取边界

保留 [SPARQL 防火墙](../../packages/context-manager/src/coa_serve/tier2/sparql/firewall.py)和读取约束。查询客户端通过受控登记选择 Fuseki 数据集，查询端只读，发布端使用独立写权限。禁止跨源 `SERVICE`、任意命名图和更新语句。在线图由服务端确定，用户不能传图名切换版本；历史版本通过部署器重新装载快照。按 Fuseki 支持的方式限制超时，禁用 Neptune 专用提示。

图查询、虚拟图查询和指标查询使用同一身份上下文。撤权需同时覆盖结果缓存、客户端缓存和既有会话。无法定位许可端点、无法复核当前授权或无法解释问题时，分别记录配置错误、拒绝或 `not_expressible`。可表达且成功返回零行的明细问题记为 `expressible`。

<a id="runtime"></a>

## 6　部署、状态与恢复

### 6.1　自托管装配与状态归属

```mermaid
flowchart LR
    UI["控制台 · 浏览器待验"] --> ENTRY["自托管 HTTP 适配 / 授权与代理"] --> OE["Ontology Engine"]
    OE --> DB[("ExtendDB + PostgreSQL")]
    OE --> S3[("S3 兼容存储")]
    OE --> N["自托管 Neptune 协议适配"] --> RDF[("Fuseki · 单实例单 TDB2 数据集")]
    OE --> VEC["自托管 OpenSearch 与嵌入兼容服务"]
    OE --> EVT["自托管 PutEvents 兼容端点"] --> CON["重载消费者"] --> VKG["演示 VKG 交接替身"]
    OLD["coa-local-api · 既有独立路径"] --> OLDDB[("既有状态与制品")]
```

| 内容 | 权威写入方和位置 | 边界 |
|---|---|---|
| 提案、版本、部署任务、锁、`ACTIVE` |  Engine；DynamoDB 兼容端点和表结构 | 演示使用标准版 ExtendDB；政务 PoC 使用客户环境 PostgreSQL 并复验 |
| 快照与 `latest/` | 发布器和部署器；S3 兼容桶与键布局 | 演示 SeaweedFS；政务 PoC 优先客户已准入存储 |
| 候选图与在线图 | 部署器通过外围协议适配器写入同一持久化 TDB2 数据集 | 一个 Fuseki 实例；候选命名图与在线命名图区分，历史版本由快照保存 |
| 既有修订、Release 和活动状态 | `coa-local-api` 既有存储及部署 | 与 Engine 的自托管装配使用独立 Namespace、表、桶、图和身份，互不作为权威状态 |
| 指标目录和业务源 | 指标候选目录及获准业务源 | 持久化与跨存储一致性是独立设计，不替代本体状态 |

Neptune 适配器处理 SPARQL/GSP 路径和请求语义；演示针对实际缺口重写 `MOVE` 并处理 GSP 前缀。报告记录的并发读结果仅适用于该配置和用例，不能推断其他版本或拓扑的原子性。现场须验证候选隔离、完整图可见、失败和重试。图读取端与部署端分别授权；业务明细留在源端。 [装配及操作范围](../../deploy/macos/vs-onto-engine-local/README.md)

 SDK 通过显式端点和凭据访问兼容服务。现有无 AWS 端点证据为入口和 Engine 并发流量的 20 秒采样；客户现场须针对实际身份、网络、失败和恢复流程复验，检查 AWS 托管端点、STS 和实例元数据访问。

### 6.2　发布、部署与恢复

发布器写不可变版本快照；部署器按 `stage → swap → embeddings → registry → latest → notify` 执行，并由事务和锁控制并发。`ACTIVE` 可在 `swap` 后更新，事件受理后任务才进入完成。重载消费者核对部署记录及 `latest/`，处理重复和迟到事件。

| 场景 | 必须检查 |
|---|---|
| 切换前失败 | 原在线图、活动记录和 `latest/` 仍对应先前版本；记录失败和重试 |
| 切换后失败 | 在线图或 `ACTIVE` 可能已变化；按实际阶段检查 `DEPLOY_FAILED`、`partial` 和读面，按流程恢复 |
| 回滚 | 重新提交历史版本的部署，重新执行完整流程；不只修改指针 |
| 成功与收敛 | 分别核对任务 `DEPLOYED`、`partial=false`、活动版本、在线图、`latest/`、事件和实际 VKG 版本 |
| 并发与接管 | 核验版本预留、事务原子性及顺序取消原因、锁竞争、续期、超时接管和旧持锁者被拒 |

演示 A→B→A 经授权器和 API 代理驱动，覆盖发布不立即部署、重部署历史版本、故障注入与保留数据重建。演示使用 VKG 交接替身；控制台的浏览器操作、真实 VKG 翻译及客户现场数据库与对象存储组合均待验。现场须分别记录端点、版本、部署 ID、锁、图、快照摘要及读端版本，不能以演示结果代替。详见[验收报告](authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)。

<a id="verify"></a>

## 7　验证路线与增量开发

### 7.1　用用户故事判断是否可行

沿用 v0.3 第 8–11 节 S1、US-01 至 US-07 和 CQ-01 至 CQ-34。以下为判定样例，**均为预期值**。实验按上海时间 `[2026-01-01, 2026-02-01)` 的下单日期过滤，取快照当前状态和客户区域。使用整数分计算，最终展示时再舍入。独立参考 SQL 在另一执行环境读取同一快照，禁止复用 COA 或 Spice 的生成 SQL。

| 用户问题或故障 | 应走的实际路径 | 必须观察到的结果 | 验收关联 |
|---|---|---|---|
| 管理员能否确认客户和订单的关系 | OM → 目录 → 映射 → Fuseki | 两张业务表，客户一对多订单，主外键及属性读回正确 | CQ-01–03、25 |
| 指标负责人能否区分所有订单与已支付订单 | Ossie → Catalog → 聚合 → Spice | 无条件为 120000 分，已支付为 80000 分。条件丢失必须拒绝。独立验证支持的 PAID 路径 | CQ-19、29–32 |
| 分析师问各区实绩及支付人数 | 固定指标计划与真实 Ontop 路径分别对照 | 华东 300 元，华南 500 元。共 3 单、2 人，平均每单 266.67 元 | CQ-05–08、20–21、23–24 |
| 分析师问区域与整体完成率 | 受审 Tier 2 SQL → Spice → SQLite + Parquet | 先按区域月份聚合，再关联唯一目标。华东 50%、华南 125%、整体 80%。87.5% 判错。重复目标须阻断 | CQ-13–16、27 |
| 治理人员区分异常、缺证和空集 | SHACL、可回答性判断与实际查询 | O001 缺金额违规，退款缺事实不可表达，已支付且超过 1000 元的明细为零行 | CQ-09–11 |
| 平台管理员撤销字段权限 | SQL、图查询、缓存与历史回放 | 合法身份可查，另一命名空间和被撤权身份均被拒绝，无明细泄露 | CQ-12、34 |
| 运维人员重放或中断发布 | 同版重放、改内容重放、写图后中断 | 无重复对象，冲突隔离，旧版继续可查。完整恢复留到 G5 | CQ-33 |

每次运行记录输入版本、快照、身份类别、绑定、对象、目标 SQL 或 SPARQL 摘要、实际执行服务、参考值、差异与结论。证据按通过、失败、未执行三类汇总。**手写 SQL、指标计算、真实 Ontop 翻译、第三方 YAML 自动转换分别给结论。**

### 7.2　首期验收门槛

| 门槛 | 必须交付的证据 | 不足以通过的情形 |
|---|---|---|
| G1 输入与追溯 | 一份真实平台脱敏文件、一组获准 OM 资产、稳定标识与字段映射 | 只有手造 YAML 或只有资产名称 |
| G2 语义与结果 | 至少一个聚合真实执行。验证支付、分组、去重、空集、SHACL、缺证与不支持输入 | 仅通过解析、序列化或手写 SQL |
| G3 图与联邦 | 独立 Jena 数据集、真实 Ontop 生成 SQL 在 Spice 执行、SQLite 与 Parquet 真正跨源 JOIN，独立复算一致 | 只查 Jena 或只跑单源，提前把业务数据合成一张表 |
| G4 隔离与复现 | 拒绝越权与撤权、受测流程无 AWS 托管端点访问、失败不污染、固定输入可重跑、主干无改动或差异逐项批准 | 只验证成功路径，未检查导入期、回退或缓存 |
| G5 生产前追加 | 幂等、恢复、质量联动、容量与 PG 迁移、权限回归、上游升级。宣称支持派生时补 CQ-22、26、28 | 用 POC 正常执行替代生产验收 |

**决策规则**　G1–G4 全通过，只允许已验证的指标和路由进入 MVP。仅有合成数据或环境证据不足时，记录有条件通过的范围、主责与补测日期。出现越权、静默丢失条件、错误答案、非预期 AWS 托管端点访问或核心流程无法保留时暂停扩展，定位后重跑。

### 7.3　指标与联邦查询的候选 OpenSpec

| 候选变更 | 依赖与接入点 | 可独立交付的结果 | 关联决策与门槛 |
|---|---|---|---|
| C-01 基线与样本 | 无 | S1、参考 SQL、主干回归、禁止访问 AWS 托管端点的测试环境 | D-01、08 · G2、G4 |
| C-02 资产适配 | C-01，E1 | 资产到逻辑表、字段和 Spice 数据集的绑定与漂移拒绝 | D-03 · G1 |
| C-03 指标导入 | C-01 后用样本，接 C-02，E3 | 预检、聚合、读回、条件反例和差异报告 | D-02、04 · G1、G2 |
| C-04 图服务 | C-01、02，E2、E4 | 隔离数据集、本体与映射、约束、受控图查询 | D-05 · G2–G4 |
| C-05 联邦执行 | C-01 先测 SQL，接 C-02 和 C-04 映射，E5、E6 | Spice 执行、真实翻译、方言和授权回归 | D-06 · G3、G4 |
| C-06 端到端验收 | C-02–05，E7 最小状态与装配 | Scan → Model → Serve 重跑、差异及首期结论 | D-01、08 · G1–G4 |
| C-07 持久化与恢复 | 首期通过后，E3、E7 | 修订、条件切换、幂等、恢复及 PG 迁移演练 | D-02、07 · G5 |
| C-08 派生与治理 | 按能力另审 | 派生公式、依赖影响和质量提示分项启用 | D-03、04 · G5 |

上表是指标与联邦查询的候选拆分，不覆盖已开展的本体 Engine 和 Neo4j 查询变更。每项变更附正反场景、基线差异、验收证据和回退方式。扩展故障先关闭受影响入口，不自动回到 AWS。

### 7.4　评审需要裁决的事项

| 沿用 v0.3 议题 | 本文建议 | 决策前所需证据 |
|---|---|---|
| Q-01、02 指标与业务 | 外部平台单向发布，条件与比率按表达能力分级 | 脱敏 YAML、稳定 ID、停用规则及业务口径签署。明确下单日期、退款、区域和分母规则 |
| Q-03、04 治理与图平台 | 本体部署使用一个 TDB2 数据集；OM 是否同实例另行验证隔离 | v0.3 记录 OM 检索遇到 Elasticsearch 名称解析错误，RDF 启用状态待核。补充 2.1.x 补丁号、授权资产和重建隔离证据 |
| Q-05 查询平台 | 保留翻译链并增加 Spice 最终校验 | 发行版和 ADBC 驱动、目标语法、真实 SQL 与独立结果对照 |
| Q-06 安全与架构 | 优先零主干改动，单独审核 E2、E3、E5、E7 的受阻点 | 授权矩阵、导入调用栈、最小接口差异和双路径回归 |
| Q-07 交付范围 | 首期接受受审跨源计划，暂缓自动派生和多写者 | 业务认可的能力边界、负责人、补测日期与下次评审节点 |

**复核依据**　业务样本、原始 YAML、完整 CQ、外部技术资料和既有试验见[评审稿 v0.3](./coa-oss-review.md)第 5–16 节。该稿记录的 59 项 Ossie 单元测试通过，覆盖基线导入器行为。本次修订引用已有验收报告，不新增实验结论。
