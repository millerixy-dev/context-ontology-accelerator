# COA 开源化扩展系统架构设计

**内部评审草案　·　设计稿 v0.5　·　2026-12-16**

依据《Amazon COA 开源化扩展方案》评审稿 v0.4 第 2–7、12–19 节及[同源 Markdown](../v0.4/coa-oss-review.md)。代码基线为 COA v0.4.0，`dev/v0.4.0`，提交 `9318d98a744f125ad339e912a6de4ccf9a632987`。

> **建议以独立入口启动开源版 COA。** 保留 Scan → Model → Serve、Smithy 契约、指标模型和审核流程。新入口负责装配 OpenMetadata、Jena、Spice.ai 及本地状态存储。先证明同一问题能得到同一业务答案，且运行全程没有 AWS 调用，再决定开放哪些能力。

**评审导航**　[系统总览](#overview)　·　[扩展方式](#extension)　·　[组件替换](#replace)　·　[建模与发布](#model)　·　[查询执行](#serve)　·　[部署与恢复](#runtime)　·　[验收与增量开发](#verify)

**版本变更**　沿用 Review v0.4 和 D-09 的可选图谱定位。[第 9 节](#mcp)增加 Agent 的工具选择、调用示例、云依赖替换和双路对照。[查看 MCP 架构图](./diagrams/coa-oss-mcp.svg)。新增内容均为待评审设计。

**证据边界**　本文把 v0.4 的 D-01 至 D-11 展开为拟议设计。文中的“现有”指基线代码可定位的能力，“拟新增”指需实现和验收的行为。实际外部文件、现网资产绑定、Fuseki 隔离、Ontop 到 Spice 的执行及无 AWS 运行仍待验证。文档不代表已批准实施或已联调通过。

<a id="overview"></a>

## 1　系统总览

![从资产与指标输入，经 COA 审核发布，到三条基础路径与可选 Neo4j 路径的系统架构图](./diagrams/coa-oss-architecture.svg)

[放大图 1](./diagrams/coa-oss-architecture.svg)　蓝色保留主干职责，橙色为新增代码，绿色为复用或接入的开源服务。箭头表示调用或依赖，数据访问权独立判断。

### 1.1　系统边界与责任

| 责任方 | 权威内容 | COA 如何使用 | 边界 |
|---|---|---|---|
| 指标平台 | 公式、口径、外部稳定 ID、批准版本、停用事件 | 经 Apache Ossie YAML 单向导入，生成可执行的原生版本 | COA 不反写定义。缺失条件不能靠名称补全 |
| OpenMetadata 2.1.x（OM） | 技术元数据、数据资产、血缘、数据质量 | 按授权选择快照，关联字段、键与质量证据 | 保留现有部署与后台数据库。目录可见不授予业务数据读取权 |
| COA | Namespace、提案与审批、本体、映射、原生指标、能力问题、查询授权 | 绑定资产和指标，管理发布版本与执行计划 | 同一请求固定一套版本。权限用当前有效策略 |
| Jena Fuseki | COA 的 RDF 业务本体、属性、关系和语义链接 | 写入候选图，按批准版本查询 | 专用 Dataset。业务明细留在源端，禁止写 OM 管理的图 |
| Spice.ai OSS | 对获准业务源执行联邦 SQL | 读取业务 SQLite 与 Parquet，返回查询结果 | 不负责指标审批。禁止挂载 COA 状态、OM 后台库及任意文件目录 |
| Neo4j 知识图谱（必需模块） | 授权业务关系、指标依赖及文档事实的可重建副本 | 按发布和快照找关系，结果由 Serve 复核 | 关闭时无进程、驱动或凭据依赖。Jena、OM 和指标目录仍各自维护原有内容 |

### 1.2　一次业务请求如何贯穿系统

以“2026 年 1 月华东已支付金额是多少”为例。**Scan** 从 OM 确认 `sales_order.customer_id` 指向 `customer.customer_id`。**Model** 将“已支付”绑定到 `order_status = 'PAID'`，把“华东”绑定到客户区域，按订单粒度汇总 `amount_cents`。定义、条件、区域维度和映射一起审核。**Serve** 选择已发布指标，校验调用方对两表及所需字段的权限，执行后返回 **300 元**，附上口径版本、S1 快照、查询路径和证据引用。

只导入无条件 SUM 时，系统只能证明能计算全状态金额。若支付条件无法完整表达，应报告不支持。若区域过滤丢失而返回 800 元，结果判错，即使 SQL 执行成功。

<a id="extension"></a>

## 2　如何保留主干并扩展

![原入口和开源入口共享主干，开源入口通过基础与可选接入点替换外围实现](./diagrams/coa-oss-extensions.svg)

[放大图 2](./diagrams/coa-oss-extensions.svg)　D-01 要求保留上游默认部署。新增装配入口选择具体依赖，领域逻辑继续使用原生对象。图中的开源实现均待开发。

### 2.1　装配顺序

1. **独立启动。** POC 从本地命令或测试进程进入，先加载许可端点、命名空间与测试身份，再加载业务模块。保留原 AWS 入口和默认工厂。开源进程禁止初始化 AWS 客户端、发现云凭据或调用实例元数据服务。
2. **构建显式依赖。** 依次提供状态与制品存储、只读 OM 连接器、指标目录、图存储、受控 SPARQL 客户端和 SQL 执行器。仅在显式启用时构造 Neo4j 客户端。任何必需依赖缺失即停止相应能力，禁止使用默认云端实现补位。
3. **复用原生对象。** 在适配边界转换元数据、RDF、SQL 和结果。保留上游领域校验、修订、编译与审核语义。POC 可直接调用领域函数，另测 Smithy 请求与结果映射。可独立追加只读 MCP 验证。完整 Web、MCP 和生产身份链路留到 MVP。
4. **按入口做回归。** 固定输入运行上游原生测试和开源版验收。每次升级检查默认行为、构造参数、模块导入副作用和两条路径的结果差异。仅在外部装配受阻时，单独提交最小接口改动申请及回退步骤。

### 2.2　代码落点与适配契约

下表链接指向当前仓库。拟新增项按职责命名，具体包名、配置键和部署端口待 OpenSpec 定稿。

| 接入点与基线源码 | 拟新增实现 | 契约与必须保留的行为 |
|---|---|---|
| E1　[MetadataConnector](../../../packages/sources/src/coa_sources/database/connectors/base.py) 与 [CatalogTable](../../../packages/ontology-engine/src/coa_ontology/inducer/services/data_catalog.py) | OM 只读连接器及目录转换 | `test_connection` 检查访问，`discover_metadata` 返回发现结果。再转成建模目录，保留源、表、字段、约束与审核状态 |
| E2　[GraphStore](../../../packages/ontology-engine/src/coa_ontology/stores/base.py) 与 [工厂](../../../packages/ontology-engine/src/coa_ontology/stores/factory.py) | Jena 图存储适配 | 覆盖 `load_turtle`、`get_graph_turtle`、`get_namespace_schema` 及类与属性写入。按命名空间限定读写，用图等价性与版本读回验收 |
| E3　[Catalog](../../../libs/common/src/coa_common/governed_model/catalog.py) 与 [EnvelopeStore](../../../libs/common/src/coa_common/governed_model/store.py) | 隔离候选目录，后续接入持久化存储 | 由 `Catalog(store=…)` 注入。对象正文、修订摘要、键枚举、快照和失败恢复需一致。原生文档是计算依据，图链接仅引用其 ID 和版本 |
| E4　[SPARQL 客户端](../../../packages/context-manager/src/coa_serve/clients/sparql_clients.py) | Fuseki 端点与客户端工厂 | `SparqlClientCache(factory=…)` 提供 `query / ask / construct / close`。按源与命名空间选定受控端点，禁止用户传入任意地址 |
| E5　[QueryExecutor](../../../packages/context-manager/src/coa_serve/clients/base.py) 与 [组合执行器](../../../packages/context-manager/src/coa_serve/clients/composite_executor.py) | Spice SQL 适配与执行 | 保留 `execute`、`health_check`、参数、行数限制、超时与 `QueryResult`。指标路径还依赖计划准备、计划执行和方言解析，详见第 5 节 |
| E6　[VKG 启动](../../../packages/vkg/entrypoint.sh) 与 [翻译服务](../../../packages/vkg/translate-server.py) | 本地版本制品加载器 | 以只读制品替换 S3 下载，校验同一版本的 `ontology.ttl`、`mappings.r2rml` 和按需提供的 `schema.sql`，复用映射检查与 H2 建表 |
| E7　[本体状态](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py) 与 [Serve 启动](../../../packages/context-manager/src/coa_serve/main.py) | 开源状态仓储与独立启动 | 封装草案、审核、任务、授权和有效版本访问。先审查模块加载行为，避免初始化默认 AWS 依赖 |
| E8　[词汇图协议](../../../packages/ontology-engine/src/coa_ontology/inducer/unstructured/stores/protocol.py) | Neo4j 词汇图读取适配 | 保留类、关系、实体、事实、主题、模式和健康检查。另建同步写入逻辑 |
| E9　[Studio 查询](../../../packages/ontology-engine/src/coa_ontology/studio/queries.py) 与 [Serve 检索](../../../packages/context-manager/src/coa_serve/lexical/baseline_retriever.py) | 受控 Cypher 客户端与检索后端 | 保留现有 lexical 语义与查询限制。GraphRAG 运行依赖逐项验证 |
| E10　拟新增的业务图构建与查询 | 版本投影、发布索引和授权键集 | 接 C-04、C-05 的已批准制品和只读业务源。独立于 E8 词汇图，详见第 8 节 |
| E11–E13　Agent 接入 | 授权解析、指标客户端与 Context Manager 客户端 | 复用只读 MCP 契约，替换 DynamoDB、Lambda 与 AgentCore 调用。见第 9 节 |

### 2.3　四个需要提前验证的耦合点

| 现有约束 | 首选扩展方法 | 仍然受阻时的最小变更候选 |
|---|---|---|
| 部分模块导入时即解析 S3 桶等资源，原 Serve 入口构造 Athena 客户端 | 仅加载所需领域模块。启动前拦截云凭据发现与 SDK 构造，记录调用栈 | 将资源解析延迟到原 AWS 工厂，默认配置保持原行为 |
| [建模策略](../../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py) 涉及提取、嵌入和匹配，图与向量存储由同一工厂创建 | 首期用固定候选提案，实测审核、映射与约束。显式提供图存储，未覆盖的智能建模路径关闭 | 分离图与向量依赖。上游异常后的新建概念结果不能算作匹配成功 |
| [指标读取](../../../packages/metric-service/src/coa_metrics/metric_reader.py) 与 [导出](../../../packages/metric-service/src/coa_metrics/export_report.py) 存在 [Neptune 存储](../../../packages/metric-service/src/coa_metrics/governed_store.py) 构造路径 | 在独立入口把同一版本的 Catalog 交给导入、编译和读回验证。逐个检查绕过该目录的读取点 | 抽取可注入的目录提供者，保留 Neptune 默认实现 |
| [编排器](../../../packages/context-manager/src/coa_serve/orchestrator.py) 与 [Tier 2 策略](../../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py) 检查具体执行器类型 | 先用既有组合执行器承接 Spice，验证授权计划与最终 SQL 一致 | 以最小的计划执行接口替代具体类型判断，原组合执行器继续实现该接口 |

以上情形均需留下测试和差异记录。目标是零主干修改，现阶段尚不能承诺完整 Web、MCP、智能建模与所有指标路径都能零修改运行。

<a id="replace"></a>

## 3　具体替换哪些组件

![AWS 依赖与开源版替换矩阵，按首期接入、简化和后续分别标记](./diagrams/coa-oss-replacements.svg)

[放大图 3](./diagrams/coa-oss-replacements.svg)　“接入”要求真实组件证据，“简化”只验证列出的行为，“后续”暂不计入首期能力。对应 D-03、D-05、D-06、D-07。

| 上游职责 | 开源版路线 | 首期必须证明 | 保留或延后 |
|---|---|---|---|
| 源端扫描、Glue 目录及 DataZone 资产发现 | E1 读取现有 OM，不再依赖 Glue 获取 POC 元数据 | 一组已批准表、字段、键及版本可绑定到 Spice 表 | OM 继续负责采集、血缘和质量。完整影响分析与质量联动后续实现 |
| Amazon Neptune 本体图 | E2 使用 Apache Jena Fuseki 的 COA 专用 Dataset | OWL 读写、图隔离、关系读回及 SHACL 反例 | OM 复用条件见第 6 节。无需额外引入 Oxigraph |
| Neptune 查询端点和认证 | E4 用标准 SPARQL 客户端与受控端点登记 | 执行获准查询，拒绝越权与远端转发 | 替换 Neptune 专属签名、提示和超时方式 |
| Neptune DB / Analytics 词汇图 | E8、E9 接入 Neo4j | 仅在选择词汇图时验证协议、实体、事实及来源可见性 | 图数据库切换不代表向量、模型、提取和授权链路已完成迁移 |
| 新增业务关系能力 | E10 投影到独立 Neo4j 测试实例 | 选做扩展。S2 关系、重建和混合金额分别验收 | 保留基础路径，不把业务图伪装为词汇图 |
| Neptune 指标持久化 | E3 首期使用隔离的原生内存目录与版本化制品 | 导入后可读、可编译，失败候选不影响有效版本 | 建议后续在 SQLite / PostgreSQL 持久化原生文档与修订，需另审一致性 |
| Athena、联邦连接器及云端结果暂存 | E5 使用 Spice.ai OSS 的 SQL 接口读取业务源 | 真实跨源 JOIN、结果类型、错误、超时及二次授权 | 路由限定 Spice。原 JDBC 或 Redshift 等可选分支在 POC 关闭 |
| S3 模型制品与启动下载 | E6 使用只读本地版本目录及摘要清单 | 缺件、混版、校验失败时拒绝启动或发布 | 后续如需共享制品，再评估开源对象存储 |
| DynamoDB 等流程状态 | E7 使用单写 SQLite，后续 PostgreSQL | 草案、审核记录、查询授权及有效版本可追溯 | 多写者、并发冲突、在线迁移和恢复另验 |
| API Gateway、Cognito、云访问策略 | 本地入口，测试身份绑定 Namespace 与源、表、字段授权 | 允许合法访问，拒绝跨域、被撤权和未经批准的源 | MVP 对接组织身份系统，保留 Smithy 接口语义 |
| MCP 的 AWS 调用链 | E11–E13 独立装配授权、指标和查询后端 | 追加只读验证，检查实际目标、错误封装与零 AWS 调用 | 完整生产身份与写入工具另行评审 |
| Lambda、Step Functions、SQS、EventBridge 等执行与编排职责 | 本地进程顺序执行可重放步骤 | 一步失败即阻止后续发布并留痕 | 异步投递、重试、死信和调度在引入多实例前设计 |
| Bedrock、云端向量检索与 AgentCore 相关入口 | 固定提案与结构化调用，人工复核 | 证明本体、指标和查询本身可用 | 后续独立评测开源模型与检索。首期不评价生成质量 |
| 云端密钥管理、日志与监控 | 受控运行配置及本地脱敏审计记录 | 不写入密钥，不输出敏感数据，可复核零 AWS 调用 | 生产密钥托管、指标、告警与集中日志另行选型 |

**替换的最小单位是职责。** 例如，只把图端点改为 Fuseki，指标读取仍可能访问 Neptune。只挂载本地制品，导入时解析 S3 桶仍可能触发 AWS 调用。每次替换都要验证启动、读取、写入、失败回退和关闭五个环节。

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

**建模制品分工**　OWL 定义概念与关系，R2RML 说明如何从关系表取得它们，SHACL 检查 RDF 约束。复用[映射生成逻辑](../../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py)和[约束配置](../../../packages/ontology-engine/src/coa_ontology/validation/shapes/config.py)。首期以受审提案和独立 RDF 反例验证。例如删除 O001 金额后，报告必须指向缺失金额的约束路径。业务源全量入图不在首期范围。

### 4.2　从 Ossie 到 COA 原生模型

依据 [Smithy 导入契约](../../../models/src/main/smithy/metric-service.smithy)、[Ossie 导入器](../../../packages/metric-service/src/coa_metrics/ossie.py)、[第三方文件转换](../../../packages/metric-service/src/coa_metrics/ossie_foreign.py)及[锁定的 Schema](../../../packages/metric-service/src/coa_metrics/schemas/ossie-0.2.pinned.json)。

- 接口语义沿用 `POST /namespaces/{namespaceId}/import-metrics`。`documentFormat=ossie`，`content` 携带 YAML，明确绑定 `dataSourceId`。先用 `dryRun=true`、`acceptLosses=false` 预检。`coa-native` 是另一种文件格式，`raw` 是一种指标类型。
- 冻结导出器、Schema 摘要与样本版本。基线采用 Ossie 0.2.x 和锁定的 0.2 Schema，S1 用 `0.2.0.dev0`。其他版本或未知必需扩展需要明确转换与复核。
- 预检后在隔离目录中执行正式导入，读回原生对象并比较语义。检查自动补列、主键、关系基数、时间、单位、过滤和维度。`losses` 为空仍须检查 `foreign_defaults`。禁止自动接受损失或用 `replace` 覆盖同名 Ossie 对象。
- 转换报告区分等价、需扩展、待复核、不支持。只有语义完整且通过独立复算的候选可以进入发布审核。依赖缺失或部分失败时整批隔离。

| 外部表达 | 目标原生表示 | 当前证据与首期处理 |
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
    participant M as 原生模型与候选目录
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

**首期边界**　先完成单进程隔离、预检、候选读回、人工审核及失败不污染测试。上游目录的一次原子导入不能覆盖 SQLite、文件和图服务。跨存储恢复与并发发布作为 C-07 独立验收。

<a id="serve"></a>

## 5　Serve 查询路由与执行器

[Agent 调用设计](#mcp)区分指标服务与 Serve 两个执行入口。以下是逻辑路由，实际后端须分别核验。

### 5.1　入口先确定请求语义

| 入口与层级 | 允许路径 | 限制 |
|---|---|---|
| EvaluateMetrics 结构化调用 | 目录允许的 `aggregate` 及成员操作，按批准的维度、分群和时间范围编译 | 拒绝时直接返回原因，禁止降级到自由 SQL |
| Serve Tier 1 | 已批准指标精确匹配。`fragment` 走参数化路径，`raw` 走受控原文路径 | 检查参数、基数与任何新增筛选是否被满足。图指标选择对应 SPARQL 路由 |
| Serve Tier 2 | 普通问题有额外维度或条件时，保留已有公式并选用本体引导 SQL 或 Ontop | 标识临时分析。首期允许手工审核的跨源计划，单独报告其覆盖范围 |
| Tier 3 | 复杂问题的多步推理与证据综合 | 首期关闭，不能用于掩盖前两层的拒绝或失败 |
| Serve 可选路径 D | 受审业务关系模板，或关系筛选加指标聚合 | 关闭或没有匹配投影时只拒绝此路由。禁用任意 Cypher 和跨源隐式降级 |

### 5.2　三条基础执行路径与可选路径 D

```mermaid
flowchart TB
    U["请求、身份、命名空间"] --> G{"授权与版本有效？"}
    G -->|否| X["拒绝并记录原因"]
    G -->|是| R["选择获准计划"]
    R -->|A| A["原生指标编译或受审 SQL"]
    R -->|B| B["虚拟图 SPARQL 策略检查"]
    R -->|C| C["业务图 SPARQL 策略检查"]
    R -.->|D 已启用| K["核验图版本与权限"]
    K --> N["Neo4j 受控遍历"]
    N -->|关系证据| E
    N -->|去重键集与二次授权| A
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
    class N service
```

所有策略检查失败一律拒绝。执行不可用单独报告错误，禁止当作空结果。**B 查询映射到业务数据的虚拟图，C 查询已经保存在 Jena 中的语义关系。** 两者都使用 SPARQL，但端点、授权对象和证据不同。

### 5.3　从 Athena 到 Spice 的适配

| 环节 | 基线行为 | 开源入口的处理 |
|---|---|---|
| 虚拟图翻译 | Ontop 读取 OWL 与 R2RML，结合 H2 的空表结构生成 H2 方言 SQL | 保留 Ontop、[映射校验](../../../packages/vkg/check-mapping.py)和[建表脚本](../../../packages/vkg/load-schema.sh)。H2 只提供关系结构，业务行留在源端 |
| SQL 转换 | [VKG 客户端](../../../packages/context-manager/src/coa_serve/clients/vkg.py)及翻译服务使用 SQLGlot，近似按 PostgreSQL 解析 H2 SQL，再转成 Trino 方言 | 首期保留这段转换，追踪输入输出与转换状态。遇到原文回传、解析失败或转换结果无法证明时阻断，不能仅凭输出非空放行 |
| 目标适配 | Athena 为原联邦执行服务。Trino 是这一段使用的 SQL 方言 | 对照 Spice 所采用的 DataFusion SQL 验证函数、引号、别名、日期、时区、整数分、DECIMAL、NULL、除法和 LIMIT。无需部署 Trino 服务 |
| 策略核验 | [SQL 防火墙](../../../packages/context-manager/src/coa_serve/tier2/sql_firewall.py)按已有方言处理 SQL | 先检查原计划，再校验最终可执行语句。对不支持的目标语法拒绝，禁止依赖原方言解析成功来推断目标安全 |
| 数据执行 | 上游组合执行器可分派到不同引擎 | POC 只向获准的 Spice SQL 端点发送最终获批语句。使用含 ADBC 支持的发行版及 SQLite 驱动读取业务库，文件源读取 Parquet。SQLite 加速器不能替代源连接器 |

**E5 的实现顺序**

1. 先验证纯 SQL 路径。适配器接收上游参数、Namespace、`data_source_id`、`max_rows` 和 `timeout_seconds`。按字段类型传递参数，无法安全绑定时拒绝。验证截断标记、超时、取消、错误分类和结果类型。
2. 再验证指标路径。基线 `CompositeQueryExecutor` 的联邦参数名为 `athena_executor`，类型允许传入 `QueryExecutor`。可先在开源入口传入 Spice 实现并关闭其他执行器，实测 `prepare_metric_query`、`execute_metric_plan` 和 `resolve_target_dialect`。参数可注入只说明构造可行，不能证明路由、表名改写和权限判定正确。
3. 对比准备计划与实际发送的语句。最终授权绑定身份、命名空间、版本、物理表列、参数和 SQL 摘要。若已有计划按 Athena 语句封装，适配后须重新核验并固定目标语句。无法保证审核与执行内容一致时停止该路由，按 2.3 节评审最小接口调整。
4. 最后接入真实 Ontop 输出。记录 SPARQL、映射版本、H2 SQL、中间 SQL、目标 SQL 与独立参考值。使用受控样本保存证据。仅手写可运行 SQL 不能通过这项验收。

### 5.4　图服务的读取边界

保留 [SPARQL 防火墙](../../../packages/context-manager/src/coa_serve/tier2/sparql/firewall.py)和读取约束。查询客户端通过受控登记选择 Fuseki 数据集，查询端只读，发布端使用独立写权限。禁止跨源 `SERVICE`、任意命名图和更新语句。图版本由服务端路由确定，用户不能传图名切换版本。按 Fuseki 支持的方式限制超时，禁用 Neptune 专用提示。

图查询、虚拟图查询和指标查询使用同一身份上下文。撤权需同时覆盖结果缓存、客户端缓存和既有会话。无法定位许可端点、无法复核当前授权或无法解释问题时，分别记录配置错误、拒绝或 `not_expressible`。可表达且成功返回零行的明细问题记为 `expressible`。

<a id="runtime"></a>

## 6　部署、状态与恢复

### 6.1　首期物理部署

```mermaid
flowchart TB
    OM["OpenMetadata 2.1.x"] -->|获准资产快照| R
    P["外部指标平台"] -->|脱敏 YAML| R
    subgraph Local["COA 隔离测试环境"]
        R["开源入口与领域服务"]
        DB[("控制状态 SQLite")]
        A["本地版本制品"]
        V["Ontop / H2 / SQLGlot"]
        R -->|状态和审计| DB
        R -->|发布与读取| A
        A -->|只读挂载| V
        R -->|翻译请求| V
        R --> T["图存储与查询适配"]
    end
    R -->|只读 SQL| S["Spice.ai OSS"]
    T -->|受控读写| J[("Fuseki 专用 Dataset")]
    R -.->|独立启用| K["构建器与关系查询适配"]
    K -->|仅在启用时| N[("Neo4j 投影")]

    subgraph Source["S1 业务快照"]
        Q[("业务 SQLite")]
        F["目标 Parquet"]
    end
    S -->|ADBC| Q
    S -->|文件源| F
    classDef service fill:#E2F6F1,stroke:#6CBBAA,color:#076557
    classDef core fill:#EAF2FF,stroke:#8AB0DF,color:#1D518A
    classDef edge fill:#FFF2DA,stroke:#DAB16D,color:#90500B
    class S,J,OM service
    class R,V core
    class A,DB edge
```

- **控制状态与业务数据分离。** 两个 SQLite 文件使用独立位置和访问权限。COA 进程单写控制库。Spice 仅读业务文件。OM 采集与 Spice 查询须指向同一业务快照。PG 迁移首先指控制库，业务源接 PG 另测。
- **图服务分离。** 先核实 OM 的 RDF 功能和服务状态。仅在具备独立 Dataset、凭据、权限、资源及备份恢复隔离时复用同一 Fuseki 实例。否则单独部署。OM 原地重建可能清空其 Dataset，仅划分 Named Graph 无法隔离整库重建。
- **图版本隔离。** 首期建议为测试命名空间的候选和有效版本使用分离的数据集或等效隔离副本。控制库保存版本到只读端点的映射。仅在测试环境演练重建和失败切换。生产数据集数量与回收策略需按容量评估。
- **无云运行。** 单元测试禁网。集成测试只放行受控自建端点，覆盖模块导入、启动、预检、查询和错误路径，记录 SDK 初始化、凭据发现、网络目的地及失败重试。禁止通过屏蔽错误把云端访问计为成功。

### 6.2　发布记录与可见性

建议以命名空间为单位维护下列逻辑记录。具体表结构在 C-07 评审。POC 仅落地单写所需的最小记录和可复核制品。

| 记录 | 关键内容 | 一致性规则 |
|---|---|---|
| 接收记录 | 来源平台、外部 ID、版本、Namespace、原件摘要、Schema 摘要 | 同版同内容可重放。同版异内容隔离。未明确全量语义时，缺项不等于删除 |
| 绑定与发布清单 | OM 快照、源表列、原生对象修订、图端点、OWL / R2RML / SHACL、检查报告及制品摘要 | 同一发布下引用不可变。执行前核对清单，避免混用两个版本 |
| 有效版本指针 | Namespace、现行版本、前一版本、更新序号 | 先写候选并验证可读性，再用旧版本与序号做条件更新。冲突不得覆盖 |
| 审计与授权 | 主体类别、策略版本、请求摘要、路由、拒绝原因、结果摘要 | 不存凭据与无关明细。历史版本回放仍受现行权限限制 |

```mermaid
stateDiagram-v2
    state "接收" as Received
    state "候选隔离" as Staged
    state "审核通过" as Approved
    state "生效" as Active
    state "留档" as Archived
    state "拒绝或待复核" as Blocked
    state "停用" as Disabled
    [*] --> Received
    Received --> Staged: 预检通过
    Received --> Blocked: 版本冲突或语义缺失
    Staged --> Approved: 制品读回和参考值一致
    Staged --> Blocked: 验证或审核失败
    Approved --> Active: 条件切换成功
    Approved --> Blocked: 并发冲突或制品失效
    Active --> Archived: 新版生效
    Archived --> Active: 复核后切回
    Active --> Disabled: 外部显式停用
    Disabled --> [*]
```

**失败与恢复**　候选写图成功但指针切换失败，旧版本仍为唯一可见版本。记录孤立候选，核查引用后清理。切换后发现问题，先暂停受影响调用，验证上一版本仍获授权且未停用，再条件切回并失效缓存。外部已停用或权限已撤销的对象不得借回滚恢复访问。若旧版不可用则保持拒绝。

**SQLite 到 PostgreSQL**　引入多写者前，冻结控制库写入并导出一致快照，迁移对象、修订、授权与有效指针。比对记录数、摘要和引用闭合，重跑同版冲突、撤权、故障恢复和 S1。切换前失败可继续使用原库。PG 开始写入后，回切前必须处理新增变更，禁止无检查地恢复旧快照。

<a id="verify"></a>

## 7　验证路线与增量开发

### 7.1　用用户故事判断是否可行

沿用 v0.3 第 8–11 节 S1、US-01 至 US-07 和 CQ-01 至 CQ-34。以下为判定样例，**均为预期值**。实验按上海时间 `[2026-01-01, 2026-02-01)` 的下单日期过滤，取快照当前状态和客户区域。使用整数分计算，最终展示时再舍入。独立参考 SQL 在另一执行环境读取同一快照，禁止复用 COA 或 Spice 的生成 SQL。

| 用户问题或故障 | 应走的实际路径 | 必须观察到的结果 | 验收关联 |
|---|---|---|---|
| 管理员能否确认客户和订单的关系 | OM → 目录 → 映射 → Fuseki | 两张业务表，客户一对多订单，主外键及属性读回正确 | CQ-01–03、25 |
| 指标负责人能否区分所有订单与已支付订单 | Ossie → Catalog → 原生聚合 → Spice | 无条件为 120000 分，已支付为 80000 分。条件丢失必须拒绝。独立验证支持的 PAID 路径 | CQ-19、29–32 |
| 分析师问各区实绩及支付人数 | [Agent 固定指标与真实 Ontop 对照](#mcp) | 华东 300 元，华南 500 元。共 3 单、2 人，平均每单 266.67 元 | CQ-05–08、20–21、23–24 |
| 分析师问区域与整体完成率 | 受审 Tier 2 SQL → Spice → SQLite + Parquet | 先按区域月份聚合，再关联唯一目标。华东 50%、华南 125%、整体 80%。87.5% 判错。重复目标须阻断 | CQ-13–16、27 |
| 治理人员区分异常、缺证和空集 | SHACL、可回答性判断与实际查询 | O001 缺金额违规，退款缺事实不可表达，已支付且超过 1000 元的明细为零行 | CQ-09–11 |
| 平台管理员撤销字段权限 | SQL、图查询、缓存与历史回放 | 合法身份可查，另一命名空间和被撤权身份均被拒绝，无明细泄露 | CQ-12、34 |
| 运维人员重放或中断发布 | 同版重放、改内容重放、写图后中断 | 无重复对象，冲突隔离，旧版继续可查。完整恢复留到 G5 | CQ-33 |

每次运行记录输入版本、快照、身份类别、绑定、原生对象、目标 SQL 或 SPARQL 摘要、实际执行服务、参考值、差异与结论。证据按通过、失败、未执行三类汇总。**手写 SQL、原生指标计算、真实 Ontop 翻译、第三方 YAML 自动转换分别给结论。**

### 7.2　首期验收门槛

| 门槛 | 必须交付的证据 | 不足以通过的情形 |
|---|---|---|
| G1 输入与追溯 | 一份真实平台脱敏文件、一组获准 OM 资产、稳定标识与字段映射 | 只有手造 YAML 或只有资产名称 |
| G2 语义与结果 | 至少一个原生聚合真实执行。验证支付、分组、去重、空集、SHACL、缺证与不支持输入 | 仅通过解析、序列化或手写 SQL |
| G3 图与联邦 | 独立 Jena 数据集、真实 Ontop 生成 SQL 在 Spice 执行、SQLite 与 Parquet 真正跨源 JOIN，独立复算一致 | 只查 Jena 或只跑单源，提前把业务数据合成一张表 |
| G4 隔离与复现 | 拒绝越权与撤权、无 AWS 调用、失败不污染、固定输入可重跑、主干无改动或差异逐项批准 | 只验证成功路径，未检查导入期、回退或缓存 |
| G5 生产前追加 | 幂等、恢复、质量联动、容量与 PG 迁移、权限回归、上游升级。宣称支持派生时补 CQ-22、26、28 | 用 POC 正常执行替代生产验收 |
| KG1–KG3 可选验收 | 关闭与隔离、重建与切换、关系查询与混合复算。详见第 8 节 | 基础验收通过不能外推为知识图谱通过 |

**决策规则**　G1–G4 全通过，只允许已验证的指标和路由进入 MVP。仅有合成数据或环境证据不足时，记录有条件通过的范围、主责与补测日期。出现越权、静默丢失条件、错误答案、非预期 AWS 调用或核心流程无法保留时暂停扩展，定位后重跑。

### 7.3　定稿后拆分 OpenSpec

| 候选变更 | 依赖与接入点 | 可独立交付的结果 | 关联决策与门槛 |
|---|---|---|---|
| C-01 基线与样本 | 无 | S1、参考 SQL、主干回归、禁止 AWS 调用的测试环境 | D-01、08 · G2、G4 |
| C-02 资产适配 | C-01，E1 | 资产到逻辑表、字段和 Spice 数据集的绑定与漂移拒绝 | D-03 · G1 |
| C-03 指标导入 | C-01 后用样本，接 C-02，E3 | 预检、原生聚合、读回、条件反例和差异报告 | D-02、04 · G1、G2 |
| C-04 图服务 | C-01、02，E2、E4 | 隔离数据集、本体与映射、约束、受控图查询 | D-05 · G2–G4 |
| C-05 联邦执行 | C-01 先测 SQL，接 C-02 和 C-04 映射，E5、E6 | Spice 执行、真实翻译、方言和授权回归 | D-06 · G3、G4 |
| C-06 端到端验收 | C-02–05，E7 最小状态与装配 | Scan → Model → Serve 重跑、差异及首期结论 | D-01、08 · G1–G4 |
| C-07 持久化与恢复 | 首期通过后，E3、E7 | 修订、条件切换、幂等、恢复及 PG 迁移演练 | D-02、07 · G5 |
| C-08 派生与治理 | 按能力另审 | 派生公式、依赖影响和质量提示分项启用 | D-03、04 · G5 |
| C-09 可选图接入 | 依赖 C-01、04。独立装配、受控 Cypher、词汇图协议、关闭测试 | D-09 · KG1 |
| C-10 业务图构建 | 依赖 C-02–05、09。S2 实体对齐、指标投影、整批重建与切换 | D-10 · CQ-35–37、39、42–44 · KG2 |
| C-11 混合查询 | 依赖 C-06、10。关系筛选、键集授权、独立复算与拒绝测试 | D-11 · CQ-38、44 · KG3 |
| C-12–14　Agent 接入 | 基础能力具备后按第 9 节实施 | 只读工具、固定指标、真实 Ontop 分别验收 | CQ-06、08、12、19–21、23–24、29、34 |

每项变更附一组正反场景、基线差异、验收证据和回退方式。扩展故障先关闭受影响入口并保留已验证版本。不得自动回到 AWS。待评审批准后冻结文档与提交号，再创建实施规格。

### 7.4　评审需要裁决的事项

| 沿用 v0.3 议题 | 本文建议 | 决策前所需证据 |
|---|---|---|
| Q-01、02 指标与业务 | 外部平台单向发布，条件与比率按表达能力分级 | 脱敏 YAML、稳定 ID、停用规则及业务口径签署。明确下单日期、退款、区域和分母规则 |
| Q-03、04 治理与图平台 | 先证明 OM 资产可用，再决定同实例独立 Dataset 或单独部署 | v0.3 记录 OM 检索遇到 Elasticsearch 名称解析错误，RDF 启用状态待核。补充 2.1.x 补丁号、授权资产和重建隔离证据 |
| Q-05 查询平台 | 保留翻译链并增加 Spice 最终校验 | 发行版和 ADBC 驱动、目标语法、真实 SQL 与独立结果对照 |
| Q-06 安全与架构 | 优先零主干改动，单独审核 E2、E3、E5、E7 的受阻点 | 授权矩阵、导入调用栈、最小接口差异和双路径回归 |
| Q-07 交付范围 | 首期接受受审跨源计划，暂缓自动派生和多写者 | 业务认可的能力边界、负责人、补测日期与下次评审节点 |
| Q-08、09 图谱与安全 | 基础版关闭图谱，扩展版优先验证 S2 | 授权范围、业务快照、整单口径、重建证据和隔离测试 |

**复核依据**　业务样本、原始 YAML、完整 CQ、外部技术资料和既有试验见[评审稿 v0.4](../v0.4/coa-oss-review.md)第 5–19 节。该稿记录的 59 项 Ossie 单元测试通过，覆盖基线导入器行为。本文未新增端到端实验结论。

<a id="kg"></a>

## 8　Neo4j 可选知识图谱模块

**D-09 确定职责边界。** 业务图只能从已获准的来源重建。拒绝任何只存在于 Neo4j 中的正式口径、授权记录或人工修订。人工纠错进入上游审核，发布后再次投影。下述 D-10、D-11 为建议实现。

![知识图谱构建与查询](./diagrams/coa-oss-knowledge-graph.svg)

[放大图 4](./diagrams/coa-oss-knowledge-graph.svg)　实线表示数据、制品或查询的传递。重建任务不参与基础版本提交。Neo4j 不可用时，A、B、C 继续遵守原先的发布与授权规则。

### 8.1　装配边界与运行模式

| 模式 | 启动时 | 查询与故障处理 |
|---|---|---|
| 基础版，建议默认关闭 | 跳过 Neo4j 包导入、服务探测、凭据获取和后台任务 | 保留 Scan → Model → Serve。D 明确告知未启用，禁止隐式替代 |
| 已启用，构建中 | 加载独立依赖，检查端点与授权，读取已发布清单 | 只允许访问完整匹配的已生效投影。没有匹配时 D 暂不可用 |
| 已启用，可服务 | 构建端有隔离写权限，查询端经受控模板只读访问 | 先核对身份、发布、快照和可见范围，再遍历并复核结果 |
| 服务异常或停用 | 停止派发，失效相关缓存，关闭驱动，保留审计与重建所需引用 | 取消未完成的图操作。不得将故障等价于零、空集或全量订单 |

建议按命名空间和图用途配置启用状态。业务实例、词汇图、指标依赖分别登记用途，拒绝未登记目标。首期使用隔离测试实例与合成数据。Neo4j Community Edition 可用于单实例验证，生产多租户需单独评审隔离和权限能力。名称前缀或节点标签不能独自承担租户授权。

### 8.2　E8 与 E9 如何替换现有 Neptune 路径

| 基线位置 | 接入方式与约束 |
|---|---|
| [非结构化归纳路由](../../../packages/ontology-engine/src/coa_ontology/inducer/routers/induce_unstructured.py) | 通过开源装配提供 E8。分别测试 `get_class_nodes`、`get_class_relations`、`get_entities_by_class`、`get_facts_for_entities`、`get_topics`、`get_graph_schema`、`health_check`。该协议只覆盖读取，写入与撤销单独实现 |
| [Studio 契约](../../../models/src/main/smithy/graph-studio.smithy) 与 [查询安全检查](../../../packages/ontology-engine/src/coa_ontology/studio/query_safety.py) | 保持 `sparql + draft` 及 `cypher + lexical`。原实现构造 Neptune 客户端。拟抽取可注入客户端，沿用只读策略、命名空间约束、可变长度路径累计上限 4 跳、1000 行与 20 秒限制，另测 Neo4j 方言及返回类型 |
| [Serve 依赖](../../../packages/context-manager/pyproject.toml) 与 [GraphRAG 工厂](https://awslabs.github.io/graphrag-toolkit/lexical-graph/graph-store-neo4j/) | 本地 `graphrag-lexical-graph==3.21.0` 含 Neo4j 工厂，原有 `GraphStoreFactory.for_graph_store` 可作为接入候选。上次检查未找到 Python 驱动。须另测连接、关系和标签兼容、向量后端、模型调用、凭据发现与关闭 |
| [来源可见性](../../../libs/common/src/coa_common/run_visibility.py) | 原有运行批次、来源可见性和文档撤回约束必须在替换后保留。用相同文档跨版本撤回、用户撤权和陈旧索引做反例 |

先用外部装配实现 E10。E8/E9 兼容测试可独立进行。若必须改变上游路由或 Studio 客户端，按第 2.3 节单独评审。业务图若要成为 Studio 新查询目标，还需评审 Smithy 变更。

### 8.3　E10 数据模型与可重建性

```mermaid
flowchart LR
    C["Customer 客户"] -->|PLACED| O["SalesOrder 订单"]
    O -->|HAS_LINE| L["OrderLine 订单明细"]
    L -->|FOR_PRODUCT| P["Product 产品"]
    P -->|SUPPLIED_BY| S["Supplier 供应商"]
    M["Metric 指标修订"] -->|USES_FIELD| F["OM 字段引用"]
    F -->|MAPS_TO| I["本体属性 IRI"]
    M -.->|可选证据| D["已批准的文档片段"]
```

以上为建议的投影类型和关系。订单行保持独立，保留同单多次命中同一供应商的证据。IRI 与 OM 引用按稳定标识解析，跨库关联由服务显式完成。

| 对象 | 稳定标识与来源 | 防错约束 |
|---|---|---|
| 实体 | Namespace、源 ID、实体类型及业务主键的规范编码 | 同名不合并。明细键为订单号与行号。缺键或一键多义时隔离 |
| 关系 | 类型、两端稳定键、来源事实键 | 检查两端存在、方向与基数。同一事实重放不新增边。不同明细各自保留 |
| 语义引用 | 本体 IRI、指标稳定 ID 与修订、OM UUID 和字段路径 | 改名保留历史引用。映射漂移未经审核不得切换 |
| 证据 | 来源记录、文档修订与片段 ID、抽取或审核版本 | 禁止无证据的同名实体合并。撤回来源后立即阻断相关遍历 |

**写入顺序**　先固定输入，再验证键和关系，最后分批写节点与边。每批限制事务规模。为投影范围内的规范键设置唯一性约束，使用参数化 `MERGE` 和单写者，重试后验证边集。勿以数据库内部节点 ID 充当业务键。参考 [Cypher MERGE](https://neo4j.com/docs/cypher-manual/current/clauses/merge/) 和 [驱动事务](https://neo4j.com/docs/python-manual/current/transactions/)。

### 8.4　独立发布、重建与删除

控制库保存图用途、Namespace、基础发布号、物理快照、源清单摘要、映射修订、构建器版本、图代次、计数和校验摘要。图代次用于隔离构建产物，不进入业务稳定键。只对规范排序后的逻辑节点和边计算重建摘要，排除生成时间、内部 ID 和图代次。

```mermaid
sequenceDiagram
    participant V as COA 发布控制
    participant B as 图谱构建器
    participant N as Neo4j 候选投影
    participant Q as Serve
    V-->>B: 已发布版本与授权快照
    B->>N: 写入独立代次的节点与关系
    B->>N: 读回校验键集、边集和证据
    alt 校验通过
        B->>V: 以旧指针及预期基础发布号申请切换
        V->>V: 事务复核匹配并条件更新
        V-->>Q: 仅通知成功切换，失效旧缓存
    else 失败或版本冲突
        B->>V: 记录失败，隔离未激活候选
    end
    Q->>V: 读取完整匹配的生效代次
    V-->>Q: 有效引用或明确不可用
```

1. **固定输入**　从 COA 获取已发布本体、指标修订、OM 绑定和业务源快照。首期 S2 采用只读副本。缺少一致快照时不启动混合计算。
2. **构建候选**　全量批处理到隔离代次。按用途与版本限制每条遍历的全部节点和边。查询方无法访问候选。不得清空共享图服务。
3. **校验与切换**　核对稳定键、关系集、孤立引用、权限、参考路径和金额。条件更新失败时保留既有指针，禁止覆盖较新版本。
4. **撤销与回收**　切换后等待读取结束再清理无引用代次。撤权或来源删除立即阻断相关结果，再清理缓存与投影。回退必须匹配现行基础发布、快照和权限。否则仅停用 D。
5. **重建试验**　隔离测试中移除可丢弃的投影，保留批准输入。复建后比对规范摘要与 CQ 结果。若来源已不可追溯，记录无法重建并拒绝该版本。

### 8.5　混合查询及反例

**问题**　2026 年 1 月涉及供应商 X 的已支付订单金额是多少？只统计整单一次。所需权限包括沿途客户或订单、明细、产品、供应商关系及聚合字段。由 Serve 设置主体、命名空间、模板和最大返回范围。

```mermaid
sequenceDiagram
    participant U as 分析师
    participant C as COA Serve
    participant G as Neo4j
    participant S as Spice.ai
    U->>C: 申请供应商 X 关联的已支付订单金额
    C->>C: 检查身份、模板、源、字段和图快照
    C->>G: 固定命名空间与图代次，按模板遍历
    G-->>C: 返回获准且去重的订单键、完整性与证据
    C->>C: 复核权限、快照及键集完整性
    alt 越权、截断或快照错配
        C-->>U: 拒绝并记录原因
    else 完整且无匹配
        C-->>U: 按已批准空集规则返回，不发全表查询
    else 完整且有匹配
        C->>S: 绑定订单键集、日期和 PAID 过滤
        S-->>C: 整单聚合金额与执行证据
        C-->>U: 600 元及指标修订、图版本和来源
    end
```

**执行约束**　服务端使用受控参数模板。键集从订单沿明细、产品和供应商做存在性筛选，去重后以输入关系进行半连接。只允许经验证的绑定方式，不把输入串拼成 SQL。POC 中超限或截断即拒绝。结果缓存键包含主体授权范围、当前策略版本、Namespace、图代次、发布号、物理快照、模板与参数摘要。命中前仍重验权限。

**S2 独立对照**　以下仅为独立参考 SQL，在合成快照的独立关系库复算。字段约定沿用 S1，另加 `order_line(order_id, line_no, product_id)`、`product(product_id, supplier_id)` 和 `supplier(supplier_id)`。不复用图返回的键集或 COA 生成器。

```sql
SELECT SUM(o.amount_cents) AS paid_order_cents
FROM sales_order AS o
WHERE o.order_status = 'PAID'
  AND o.order_date >= '2026-01-01' AND o.order_date < '2026-02-01'
  AND EXISTS (
    SELECT 1
    FROM order_line AS l
    JOIN product AS p ON p.product_id = l.product_id
    JOIN supplier AS s ON s.supplier_id = p.supplier_id
    WHERE l.order_id = o.order_id AND s.supplier_id = 'X'
  );
```

| 变体 | 期待的证据 | 对应门槛 |
|---|---|---|
| 未安装驱动且关闭、停服、撤权 | 基础路径独立工作，禁用时不产生图请求，跨域或撤权请求被拒绝 | C-09 · KG1 · CQ-44 |
| 首次构建、同版重建、映射换版 | 3 位客户、5 笔订单、6 行明细、3 个产品、2 家供应商。业务节点合计 19 个，4 类业务关系共 20 条。重复构建语义摘要相同 | C-10 · KG2 · CQ-35–37、39、42–43 |
| 基础 S2、重复路径、变更对照 | X 的去重订单键为 O001、O003、O004。汇总为 60000 分，重复计入 O001 得 70000 分应判错。将 O004 的产品单独改为 B 后应为 10000 分 | C-11 · KG3 · CQ-38 |
| 影响分析与文档溯源 | 金额列删除的完整影响集与制度原文片段需要额外证据。与业务图分开报告 | C-08、C-09 后续 · CQ-40–41 |

所有图谱测试均为待执行场景。样本定义、评审裁决及门槛见[评审稿第 17–19 节](../v0.4/coa-oss-review.md)。禁止仅凭参考 SQL 成功宣布 Neo4j 或 Spice 已联通。

<a id="mcp"></a>

## 9　Agent 与 COA MCP 交互架构

**用户问题**　2026 年 1 月各区销售实绩和支付人数是多少？共几单，平均每单多少？

S1 将实绩定义为已支付订单金额。已知授权业务域时，Agent 先用 `get_metric_catalog` 发现可用的指标、维度和分群，再按实体与粒度调用 `evaluate_metrics`。验收时另用 `query` 固定 Ontop，分别与独立 SQL 对照。常规请求只走选定路径，不要求双算。本题不依赖 Neo4j、文档检索或图遍历。

![Agent 经 MCP 调用原生指标与 Ontop 的两条路径](./diagrams/coa-oss-mcp.svg)

[放大图 5](./diagrams/coa-oss-mcp.svg)　蓝色为上游工具边界，橙色为开源装配新增的依赖适配，绿色为首期拟验证的 SQL 执行路径。A 对接原生指标服务，B 对接 Serve。两者均需经过策略检查，不能假定上游已共用同一个执行器。

### 9.1　工具选择与权限

| 业务动作 | COA 原有 MCP 工具 | 何时调用与限制 |
|---|---|---|
| 确认业务域 | `list_namespaces` | 仅带邮箱声明的已认证直接用户可发现命名空间。显式代理身份沿用用户选定的授权上下文。缺少业务域时请求选择，禁止猜测 |
| 发现可执行对象 | `get_metric_catalog` | 只使用当前调用人可见的实体、聚合指标、维度、分群与修订。`list_metrics` 用于更广的指标发现，含 raw / fragment，不能代替执行目录 |
| 澄清含义 | `get_metric`、`get_segment`、`describe_schema` | 按需核对 PAID、订单日期、区域、单位和主键。权限隐藏的字段不得通过其他工具推测。多种实绩定义并存时先澄清 |
| 预览 | `compile_metrics` | POC 保留编译与拒绝证据。输入沿用评估请求但去掉 `timeoutMs`。预览不执行 SQL，不能替代执行凭据 |
| 执行结构化计划 | `evaluate_metrics` | 每次限定一个实体。按目录允许的组合执行聚合或成员操作。收到 `status=refused` 时保留原因并结束该调用 |
| 自然语言问答 | `query` | 普通问答可交 Serve 路由。受审 raw / fragment 可走匹配的 Serve 路径。固定 `tierOverride=2` 且 `strategy=ontop` 用于真实翻译对照 |
| 调试 | `translate_sparql` | 只生成 SPARQL，不会完成 Ontop 到 SQL 的执行。仅在获准时查看生成内容 |

**决策边界**　只有事先定义的独立验收任务才运行双路。普通问答不能在指标被拒绝后自动改走自由 SQL。分析 Agent 不暴露写入和删除工具。外部服务返回的结构、错误和诊断按调用人权限裁剪。工具实际可用性以连接时列出的能力为准。

### 9.2　S1 的五类计算与调用顺序

按上海时间下单日区间 `[2026-01-01, 2026-02-01)`，取快照当前状态与区域。先确认可用的已发布对象。下表描述逻辑计划，不规定每个环境的请求次数。

| 计算 | 计划与口径 | 华东 | 华南 | 全域 |
|---|---|---:|---:|---:|
| 已支付金额 | 订单粒度 PAID，金额求和，按客户区域分组 | 300 元 | 500 元 | 800 元 |
| 支付订单数 | 在同一范围按订单主键计一次 | 2 | 1 | 3 |
| 支付客户数 | 当月至少有一笔 PAID 订单的客户，按客户键去重 | 1 | 1 | 2 |
| 全域支付人数 | 去掉区域分组，独立计算客户集合基数 | — | — | 2 |
| 平均订单金额 | 订单金额总分数 ÷ 支付订单数，最终显示舍入 | 150 元 | 500 元 | 266.67 元 |

同一订单的重复明细不得扩大金额。分区人数不能代替全域去重。全域均单金额用 80000 分除以 3。按人数除得 400 元属于客单价。若缺少有效订单，按批准的空集和分母规则处理。

```mermaid
sequenceDiagram
    participant U as 分析师
    participant A as Agent
    participant M as COA MCP
    participant E as 指标服务
    participant V as Serve 与 Ontop
    participant T as 验收程序
    U->>A: 询问区域实绩与支付人数
    A->>M: get_metric_catalog
    M->>E: 读取获准的执行目录
    E-->>A: 经 MCP 返回对象和可用限定条件
    alt 口径或时间未确定
        A-->>U: 请求澄清或说明能力缺失
    else 已明确且支持
        loop 按实体和分组粒度拆分
            opt 验收预览
                A->>M: compile_metrics
                M->>E: 校验与编译
            end
            A->>M: evaluate_metrics
            M->>E: 复核权限与修订后执行
            E-->>A: 经 MCP 返回结果或明确拒绝
        end
        A-->>U: 展示分组、总计与未回答项
    end
    opt 独立对照任务且已获授权
        T->>M: query 固定 Tier 2 和 ontop
        M->>V: 按已发布映射翻译并执行
        V-->>T: 经 MCP 返回结果与许可范围内的证据
        T->>T: 与 A 路记录及独立 SQL 分别对照
    end
```

### 9.3　请求合同与前置条件

下列 JSON 是 **MCP 工具参数模板**。尖括号项必须从当前身份的授权上下文与目录解析。S1 的无条件 Ossie SUM 只能求得 1200 元。部署尚需提供已批准的支付口径、合法区域维度及可查询的订单时间。不得直接把无条件 SUM 重命名为实绩。

**A1　调用 `get_metric_catalog`**

```json
{
  "namespaceId": "<已选业务域>"
}
```

**A2　调用 `compile_metrics` 或 `evaluate_metrics` 查询区域金额**

```json
{
  "namespaceId": "<已选业务域>",
  "entity": "<目录中的指标实体>",
  "metrics": ["<已绑定PAID的金额聚合>"],
  "groupBy": [{"field": "<目录允许的区域维度全名>"}],
  "timeRange": {"start": "2026-01-01", "end": "2026-02-01"}
}
```

只有该指标已声明按下单日期查询且允许区域分组时才可使用此模板。若目录暴露修订，编译和执行都传入相同的 `expectedMetricRevisions`，按实际指标名映射到整数修订号。每次执行重新检查授权。该参数仅固定指标修订，数据快照需由服务端另行保证。

**A3　调用 `evaluate_metrics` 计算支付人数**

```json
{
  "namespaceId": "<已选业务域>",
  "entity": "<客户实体>",
  "read": "count",
  "segments": [{"segment": "<限定2026年1月已支付订单存在性的客户分群>"}],
  "groupBy": [{"field": "<客户区域维度全名>"}]
}
```

这个模板假设已有审核通过的固定期间分群。参数化分群必须按实际声明绑定期间，不能用“历史上支付过”替代“当月支付过”。全域人数另发一次，去掉 `groupBy`。若目录不允许此成员分组或无法表达跨表存在性，记录不支持，停止该子项。不得下载全部客户明细交给 Agent 去重。

**B　对每个验收问题分别调用 `query`**

```json
{
  "namespaceId": "<同一业务域>",
  "query": "按上海时间下单日期统计2026年1月状态为PAID的订单金额，按当前客户区域分组，以分为单位，每笔订单只计一次。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "ontop",
  "execute": true
}
```

下一次只问“相同日期和状态范围内，各区域按客户 ID 去重有几位支付客户”，实际请求须重复写全时间、状态和粒度，避免依赖跨轮记忆。订单总数、全域人数和均单金额分别验证。仅设置 Tier 2 仍可能使用其他引擎，`ontop_first` 允许回退。应通过服务端审计确认映射版本、实际引擎、最终执行和数据快照。`includeDebugInfo` 只在获准调试时申请。

### 9.4　开源运行入口与 E11–E13

| 接入点与现有源码 | 开源部署拟新增的实现 | 首期必须证明 |
|---|---|---|
| E11　[授权解析](../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py) | 以受信身份和本地只读授权快照替代 DynamoDB 查询，沿用工具级动作、命名空间及表列限制。MVP 对接组织身份源 | 直接用户和代理身份分别测试。身份不可验证、权限读取失败与已撤权分别返回明确状态，禁止使用管理员默认值 |
| E12　[Lambda 客户端](../../../packages/mcp-server/src/coa_mcp/clients/lambda_client.py) | 从独立入口向发现与指标工具提供本地服务适配。传递身份、授权上下文、期限及请求标识。复用原生目录、校验与编译 | 指标服务自身的执行出口也须接入 E5 或等价授权执行边界。仅替换 Serve 不能证明指标路径脱离 Athena |
| E13　[Context Manager 客户端](../../../packages/mcp-server/src/coa_mcp/clients/context_manager.py) | 用本地服务调用替代 AgentCore Runtime。保留会话、请求关联、策略选项、取消、结果及错误封装 | 证明 `query` 确实触发 Ontop 和 Spice。若自然语言翻译仍依赖 Bedrock，需接入获准的本地模型，固定 SPARQL 回放只算下游验证 |

[上游 MCP 注册入口](../../../packages/mcp-server/src/coa_mcp/server.py)直接构造部分客户端。先复用工具处理函数与契约测试，独立装配开源入口。确需抽取工厂时，列出最小差异并保留原部署默认值。禁止用测试替身的成功响应代替真实后端联调。

### 9.5　异常与验收

| 观察到的情况 | Agent 或测试端处理 |
|---|---|
| 目录缺项、歧义或 `status=refused` | 标明未回答的子项，保留拒绝原因。版本冲突后重新读取目录并重建整组计划，禁止混合不同版本 |
| `state=EMPTY`、零行或数值 0 | 区分指定层无结果、成功的空集和明确的数值零。缺映射或无实际 SQL 执行证据时，Ontop 对照未通过 |
| 授权撤销、超时、截断、结果缺组或快照漂移 | 终止相关调用，不合成完整总计。若发生越权则停止本轮，记录审计证据 |
| A、B 或独立 SQL 结果不一致 | 比较授权范围、实体键、过滤、单位、版本、最终 SQL 和舍入规则。两条路径使用同一执行引擎时仍需独立参考 |

**建议增量**　基础 G1–G4 及可选 KG 门槛保持不变。以下为新的 OpenSpec 候选。仅在声明 Agent 可用时追加验收。

| 变更 | 验收问题 | 正例与反例 |
|---|---|---|
| C-12　只读 MCP 装配，依赖 C-01、02、03 | E11、E12 · CQ-12、29、34 | 已授权用户可读目录，显式代理不得越权发现业务域。撤权后旧会话拒绝。启动和异常路径零 AWS 调用 |
| C-13　固定指标，依赖 C-05、12 | A · CQ-06、08、19–21、23–24 | 验证区域与总计。另给 C003 添加一笔 2025 年 12 月支付订单，1 月支付人数仍为 2。删去 PAID 或时间条件必须检出 |
| C-14　真实 Ontop 对照，依赖 C-04、05、13 | B · CQ-06、08、20–21、23–24 | 固定相同身份、版本、快照。每个问题提交 A、B、独立 SQL 三列结果。断开 Ontop 或替换为错误映射，不允许由其他路径补答 |

**验收记录**　每个子项记录 CQ、请求关联号、脱敏身份类别、业务域、口径与修订、快照、实际路由、执行状态、分组键、原始精确值、参考值和差异。服务端保留受限执行证据，Agent 仅展示调用人有权查看的内容。命中参考值但缺少真实路由证据时记为未验证。

**基线依据**　[Agent 接入说明](../../../external-docs/content/agent-access.md) · [指标执行与拒绝](../../../external-docs/content/metrics.md) · [Tier 2 路由](../../../external-docs/content/serve.md) · [时间区间与请求契约](../../../models/src/main/smithy/metric-service.smithy) · [翻译与执行处理](../../../packages/mcp-server/src/coa_mcp/tools/execution.py)。本节为设计与验收计划，尚无 MCP 端到端通过结论。
