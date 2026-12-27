# Design

## Context

**唯一开发目标是自托管 COA 0.4。** 以 `c2b0f3e` 为本次评审基线。01 至 06（含 04A）和 MCP 通用分派均已归档，已完成的回环验证与真实数据验收分开记录。后续工作以本变更的依赖表和[已归档主规格](../../specs/)为准。[自托管设计](../../../docs/architecture/coa-sdm-self-hosted-connector.md)和[核心 MCP 设计](../../../docs/architecture/coa-sdm-core-mcp.md)分别说明目标架构与已有入口。

**SDM 是数据源，一个已发布模型是一张只读 SQL 逻辑视图。** SDM 负责模型内部 PostgreSQL 方言、上游引擎差异及源端行列约束。COA 仅通过 SDM API 获取元数据与授权结果，复用原生目录、审核、归纳与 Tier 2。默认由 SDM 执行外层 SQL。部署可显式选用自托管 DataFusion 作为补充引擎，无需部署独立的 DataFusion 服务。

### COA 与 SDM 接入架构总览

```mermaid
flowchart TB
    subgraph COA["原生 COA 0.4"]
        Scan["Scan · 元数据发现"]
        Catalog["Data Catalog · 目录与审核"]
        Model["Model · 本体与映射"]
        Serve["Serve · 智能查询"]
        Scan --> Catalog --> Model --> Serve
    end

    subgraph Adapter["SDM Connector"]
        Meta["元数据适配"]
        Query["审核与执行 · 部署固定后端"]
        Remote["默认 · SDM SQL"]
        Local["补充 · 请求级 DataFusion"]
    end

    subgraph SDM["SDM 语义模型平台"]
        API["统一 API"]
        V1["事项材料要求"]
        V2["事项基本信息"]
        V3["其他语义模型"]
        Engine["PG 方言 SQL 执行引擎"]
        API --> V1 & V2 & V3
        V1 & V2 & V3 --> Engine
    end

    Scan --> Meta
    Serve --> Query
    Meta --> API
    Query -->|sdm| Remote
    Query -.->|datafusion| Local
    Remote -->|正式 SQL API| API
    Local -->|发布行集 API| API
    Engine --> PG["PostgreSQL"]
    Engine --> MYSQL["MySQL"]
    Engine --> ORA["Oracle"]
    Engine --> Other["其他数据源"]
```

### S00017H 历史观察与证据边界

[模型页面](https://semantic-studio-api.bjdev2.xhszjs.cn/#/ossie/S00017H)对应“事项材料要求”，编码 `item_material_requirement`，域 `dom_6b2ee2c2d262`，版本 3，已发布、无未发布改动。快照 checksum 为 `54f21060c1426d288931f9fd5087edbc7a45bf30297e794ecdf6094eda431e90`。下表中的控制台接口路径相对该平台 `/v1/console/views/S00017H`。

| GET 路径 | 历史观察 | 设计用途 |
|---|---|---|
| `/detail` | `item.asset` 含 SQL、版本、字段和 metadata。外层 `item.fields_source=stored`，`item.metrics` 有 M00006K，asset.metrics 为空 | 以已发布资产和外层指标分别建立定义与指标引用 |
| `/outputs?exposed_only=false` | 40 列全部 is_exposed，ordinal 0 至 39 | 生产采集用 exposed_only=true 并与定义中的公开子集核对 |
| `/inputs` | inputs 为空，控制台内置排序、过滤和 limit，默认 200，最大 500 | 发布 API 分页规则以 api-protocol 为准 |
| `/dag` | 数据源“广州政务服务” ingest_guangzhou，ID ds_2a525e0170ac。SQL 依赖 ods_item_raw | 仅供审计。DAG 节点包含 raw 等额外列，禁止并入公开列 |
| [`/relations`](https://semantic-studio-api.bjdev2.xhszjs.cn/v1/console/views/S00017H/relations) | model.is_hub=true，hub_identity_fields=["id"]，foreign_keys=[]，referenced_by=[]，graph 有 1 个节点、0 条边 | 记录 Hub 身份候选，当前出向和入向均为零。接口未给出独立的数据库主键约束 |
| 运行状态 | schema_sync.failed，按编码请求 `/api/v1/semantic/item_material_requirement/query?page=1&page_size=1` 复测返回 502 / GW_SPICED_QUERY_FAILED | 仅保留当时的失败现象。当前认证和运行类型须独立复测 |
| [`/api-protocol`](https://semantic-studio-api.bjdev2.xhszjs.cn/v1/console/views/S00017H/api-protocol) | published=true，published_version=3，40 个输出，query 示例 page_size=200 | 以 endpoint 和 outputs 为已发布服务契约。协议默认 page_size=100，上限 500，page 从 1 开始 |

上述信息用于设计样例，不能据此判断当前线上版本或错误根因。[现有夹具](../../../deploy/sdm-connector/fixtures/s00017h_v3/outputs.json)的材料 ID 类型、部分字段名及 ordinal 与历史观察不同。07 分别保留兼容样本和去敏契约样本，09 对真实发布逐列核验。发现元数据不需要读取业务行。

### 开发环境实测与生产边界

2026-12-27 的控制台样本仅用于验证技术能力。模型 S00017C v2 为 ingest_guangzhou_ods_item_raw，S00017G v4 为 item_impl_detail，S00017H v3 为 item_material_requirement。

| 接口和操作 | 观察结果 | 设计含义 |
|---|---|---|
| POST /v1/console/views/S00017C/execute | limit=200 返回 200 行、14 列，约 3.09 MiB。附加 sql 未改变原模型投影 | 执行保存定义 |
| POST /v1/console/views/execute-sql | C 的 COUNT(*) 在 limit=1 时为 350279，分组再求和相同 | 可按编码提交外层聚合，避免传输全部明细 |
| 同一试算接口，C 与 G 按 id 关联 | INNER 后分组命中 1 行，LEFT 总数 350279，匹配数 1 | 证明这两个模型可在 SDM 计算，未证明跨上游执行。三者关系声明均为空，禁止推断外键 |
| H 单独执行、计数及 G/H 关联 | 502，GW_SPICED_QUERY_FAILED，缺少 jsonb_array_elements | 由 SDM 排查函数兼容性。不得改写内部 SQL 或通过 DataFusion 补救 |
| GET /api/v1/semantic/{code}/query | 发布协议声明 X-API-Key、view:query 和分页，旧版 POST /v1/views/{code}/query 也用于模型取行 | 此协议没有给出任意 SQL 契约。正式 SQL 端点和授权能力待核实 |

试算响应出现 physical passthrough。不得据此推定正式服务具备逐模型授权、发布版本锁定、共同快照或完整 PG 方言。07 核对服务声明，08 核对身份和行列策略。生产 SQL 地址只取自批准配置，禁用自动探测和控制台凭据替代。

## Goals / Non-Goals

- 贯通 Scan → Catalog → Model → Serve。以已审核版本、独立授权证据和稳定数据快照回答“事项需要哪些材料、各需几份”，再按类型统计记录数。
- 保持 Smithy、CUSTOM_CONNECTOR、Cedar 动作、工具 Schema 和 QueryExecutor 签名。依赖指向原生协议，原生包不引入 SDM、DataFusion 或模型特例。
- 首期支持固定列、无未绑定必填参数的已发布模型。排除物理视图 DDL、DAG 直连、模型 SQL 重写、跨源联邦及自动生成 Tier 1 指标。

## Decisions

<a id="change-relationships"></a>

### 总体 change 与各 VS 的关系

`vs-semantic-model-sql-view` 作为总体 change（Epic），负责从 Scan 到 Serve 的端到端目标。`vs-sdm-xx` 是独立实施和归档的垂直切片（VS）。本项目通过[任务索引](tasks.md)和[实施依赖](#implementation-plan)维护这层关系。下图按职责分组，箭头表示总体范围，组内排列不表示开工顺序。

```mermaid
flowchart TB
    Epic["vs-semantic-model-sql-view<br/>总体设计与端到端交付核对"]
    subgraph Basic["基础能力 · 已归档"]
        direction TB
        A["SDM-01 连接器登记"]
        B["SDM-02 元数据发现"]
        C["SDM-03 本体绑定"]
        D["SDM-04 查询执行器"]
        E["SDM-04A 契约对齐"]
        F["SDM-05 核心 MCP"]
        G["SDM-06 同源多模型联邦"]
        A ~~~ B ~~~ C ~~~ D ~~~ E ~~~ F ~~~ G
    end
    subgraph Contract["运行契约与授权"]
        direction TB
        H["SDM-07 运行契约与认证"]
        I["SDM-08 授权范围与资格"]
        H ~~~ I
    end
    subgraph Execution["执行架构"]
        direction TB
        J["SDM-11 执行后端 SPI"]
        K["SDM-12 SQL 下推"]
        L["SDM-13 部署级后端配置"]
        J ~~~ K ~~~ L
    end
    subgraph Acceptance["真实业务验收"]
        direction TB
        M["SDM-09 单模型闭环"]
        N["SDM-10 联邦隔离与真实 JOIN"]
        M ~~~ N
    end
    Epic --> Basic
    Epic --> Contract
    Epic --> Execution
    Epic --> Acceptance
    style Epic fill:#dbeafe
    style Basic fill:#dcfce7
    style Contract fill:#fef3c7
    style Execution fill:#fef3c7
    style Acceptance fill:#fce7f3
```

#### 工件与职责边界

| 工件 | 总体 change | 各 VS |
|---|---|---|
| Proposal | 界定整体业务目标、范围和兼容性要求 | 界定本切片的交付能力、直接前置和影响范围 |
| Design | 维护总体架构、原生复用边界和实施顺序 | 说明具体扩展点、装配方式、交互时序及停用方案 |
| Spec | 定义跨阶段的模型身份、发布资格、结果一致性和独立停用 | 维护对应能力的增量要求及可验证场景，归档时同步到相应主规格 |
| Tasks | 汇总各 VS 的交付证据，核对端到端目标 | 跟踪实现、测试、回归与验收，记录未验证范围和后续去向 |

开发和测试任务只在所属 VS 勾选。比如 SDM-12 验证 SQL 下推实现，SDM-09 通过真实 MCP 请求核对单模型结果，总体 change 引用两者的证据核对闭环，避免重复实施或重复归档同一要求。

<a id="implementation-plan"></a>

### 实施依赖与归档顺序

各 VS 在直接前置验收、归档并同步主规格后开工。**总体 change 最后归档，不阻塞各 VS 的实施或独立归档。** 实线表示前置关系，虚线标出 SDM-09 验收的两个工具。

```mermaid
flowchart TD
    A["已归档 SDM-01 至 06<br/>含 04A 与 MCP 通用分派"]
    A --> B["SDM-07 运行契约与认证"]
    A --> C["SDM-11 执行后端 SPI"]
    B --> D["SDM-08 逐模型授权"]
    B --> E["SDM-12 SQL 下推"]
    C --> E
    D --> E
    E --> F["SDM-13 部署级后端配置"]
    F --> G["SDM-09 真实单模型闭环"]
    G --> H["SDM-10 联邦隔离与真实 JOIN"]
    G -.-> I["describe_schema"]
    G -.-> J["query · nl_to_sql"]
    H --> K["总体交付核对"]
    K --> L["归档 vs-semantic-model-sql-view<br/>同步跨阶段主规格"]
    style A fill:#dcfce7
    style C fill:#fef3c7
    style E fill:#dbeafe
    style F fill:#dbeafe
    style L fill:#dbeafe
```

07 与 11 可并行，07 归档后启动 08。07、08、11 汇合后依次实施 12、13。09 验收真实单模型后，10 独立验证真实关联。若缺少已批准的模型关系，10 保留未验证项，不影响 09 已验收的单表能力。回放结果不能替代真实服务验收。

各 VS 归档后，按[总体任务清单](tasks.md)核对主规格、真实验收记录、权限回归和停用证据。总体目标达成后，将[跨阶段业务契约](specs/semantic-model-sql-view/spec.md)归档到 `openspec/specs/semantic-model-sql-view/`，并复核主规格及归档链接。

| 设计与 UML | 直接前置 | 交接证据 |
|---|---|---|
| [SDM-07 · 运行契约与认证](../archive/2026-12-27-vs-sdm-07-runtime-contract/design.md) | 已归档基线 | 区分控制台与正式协议，核对版本、能力、快照和结果边界 |
| [SDM-11 · 执行后端 SPI](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) | 已归档基线 | 保留 QueryExecutor，封装请求级 DataFusion 和共享执行约束 |
| [SDM-08 · 授权范围与资格](../archive/2026-12-27-vs-sdm-08-authorization-scope/design.md) | 07 | 逐模型分别证明 SQL 运算和取行权限，核验策略及在途撤权 |
| [SDM-12 · SQL 下推](../archive/2026-12-27-vs-sdm-12-sql-pushdown/design.md) | 07、08、11 | 注入下推实现，验证只读方言转换、一次提交和结果校验 |
| [SDM-13 · 部署级后端配置](../archive/2026-12-27-vs-sdm-13-execution-routing/design.md) | 12 | 验证默认 SDM、显式 DataFusion、升级配置与失败不换路 |
| [SDM-09 · 真实单模型闭环](../vs-sdm-09-real-model-acceptance/design.md) | 13 | 承接 05 任务 2.1，真实双工具、明细和远端分组计数对照 |
| [SDM-10 · 联邦隔离与关联验收](../vs-sdm-10-federation-isolation/design.md) | 09 | 承接 06 延期项，验证真实获准 JOIN 与单模型隔离 |

### 自托管查询执行架构

```mermaid
flowchart TB
    subgraph COA["自托管 COA 0.4"]
        MCP["MCP"]
        NL["NL2SQL"]
        FW["SQL Firewall"]
        QE["QueryExecutor · 原生接口"]
        MCP --> NL --> FW --> QE

        Config["SDM-13 部署配置"]
        Backend["SDM-11 ExecutionBackend"]
        Remote["SDM-12 SdmPushdownEngine"]
        DF["DataFusionEngine"]

        Config -.->|启动时注入| Backend
        QE --> Backend
        Backend -->|默认| Remote
        Backend -.->|显式配置| DF
    end

    subgraph SDM["SDM 平台"]
        API["统一 API"]
        Semantic["语义层"]
        Compute["计算层"]
        API --> Semantic --> Compute
    end

    Remote -->|提交 SQL| API
    DF -->|读取授权行集| API

    style Remote fill:#dcfce7
    style DF fill:#fef3c7
    style Semantic fill:#dbeafe
    style Compute fill:#dbeafe
```

每个 SQL Serve 实例在启动时固定一个执行后端。默认由 SDM 执行 SQL，显式配置 `executionBackend` 为 `datafusion` 时才由 DataFusion 处理授权行集。查询失败不会触发后端切换。

### 每个部署固定一个后端

[现有执行器](../../../deploy/sdm-connector/sdm_connector/query_executor.py#L679)固定拉页后计算。11 将执行委派给 ExecutionBackend，12 根据已审核的逻辑计划生成 SDM SQL，不能直接发送 DataFusion 方言的 ApprovedPlan.statement。图中的 SqlServeRuntime 表示现有启动函数。13 仅在[启动工厂](../../../deploy/sdm-connector/sdm_connector/sql_serve.py#L888)读取 JSON 配置并注入一个构造函数。每次请求仍独立鉴权和创建执行上下文。

| 顶层字段 executionBackend | 实例行为 |
|---|---|
| 省略或 `"sdm"` | 默认配置。获准计划作为一条 SQL 交给正式 SDM 服务，不预读明细 |
| `"datafusion"` | 显式启用补充计算。仅经发布行集 API 读取完整授权输入，由请求级 DataFusion 计算 |
| 其他值或缺少所选后端必需的配置 | 启动失败，不尝试另一个实现 |

现有分页部署若要保持原行为，升级前须显式配置 `"executionBackend": "datafusion"`。切换时排空请求、修改配置并重启，复核新后端的授权和验收证据。工具参数、单表或 JOIN、SQL 特性和运行时错误均不能改变后端。所选后端不支持、契约缺证或授权不足时拒绝，执行中发生 401、403、502、超时、撤权或漂移时终止并清理。

两条路径都在执行前复核目标 AST 和参与者，交付前复核授权与部署。结果保留类型、列序、空值和重数，按用户 SQL 语义计算后再施加最终上限。以 N+1 或可信等价证据判定截断，不能用首屏替代完整输入。一个请求只走一条路径，独立基准仅在隔离验收中获取。

### 自托管扩展边界

| 入口 | 保留与复用 | 扩展方式 |
|---|---|---|
| EP1 登记 | 原生 Sources、COA 绑定检查、派生目录 | [注册表](../../../deploy/sdm-connector/sdm_connector/registry.py)解析受信逻辑 ARN，隔离管理兼容端点。元数据与查询凭据独立引用 |
| EP2 Scan | MetadataConnector、发现处理器、资产写入器 | [无参分派实现](../../../deploy/sdm-connector/sdm_connector/local_connector.py#L199)在专用 worker 启动时注册，独立任务表，普通源不受影响 |
| EP3 Model | 键编辑、目录审核、归纳、OWL 与 R2RML | [BindingWorkflow](../../../deploy/sdm-connector/sdm_connector/binding_workflow.py#L231)组合原生服务，04A 用发现摘要约束候选与部署 |
| EP4 Serve | [QueryExecutor](../../../packages/context-manager/src/coa_serve/clients/base.py#L365)、QueryResult | 请求级 SdmQueryExecutor 执行外层计划，07 注入协议读取器和客户端工厂，08 注入范围证据及复核探针 |
| EP5 入口 | [BackendSelector](../../../packages/mcp-server/src/coa_mcp/backend_dispatch.py#L111)、NLtoSQLStrategy、SQLFirewall | 在已有注册点装配独立 SQL Serve。09 在部署层核验真实放行证据，保留原有错误映射与两工具独立鉴权 |
| EP6 联邦 | [PlanPolicy](../../../deploy/sdm-connector/sdm_connector/query_executor.py#L221)、ModelReadSpec、JoinValidator | 10 将伴随模型的就绪检查从全配置遍历改为按计划解析。单表与 JOIN 共用部署后端，逐表取行仅用于显式 DataFusion 部署，无新策略枚举 |

### UML 类图 · 现有实现与拟新增依赖

```mermaid
classDiagram
    direction TB
    class MetadataConnector {
        <<原生协议>>
    }
    class QueryExecutor {
        <<原生协议>>
    }
    class PlanPolicy {
        <<自托管内部协议>>
    }
    MetadataConnector <|.. LocalCustomConnector : EP2 保持接口
    LocalCustomConnector --> ConnectorRegistry : EP1 受信绑定
    LocalCustomConnector --> SdmMetadataConnector : 委派发现
    SdmMetadataConnector --> VersionManifest : 记录发现
    BindingWorkflow --> VersionManifest : EP3 核验快照
    SqlServeApp --> ActivationCoordinator : EP5 复核就绪
    SqlServeApp --> ReleaseEvidenceGate : 09 新增放行检查
    SdmSqlStrategy --> ScopeResolver : 08 新增范围解析
    SdmSqlStrategy --> SdmQueryExecutor : 请求级装配
    QueryExecutor <|.. SdmQueryExecutor : EP4 保持接口
    SdmQueryExecutor --> PlanPolicy : 注入
    PlanPolicy <|.. SingleModelPolicy
    PlanPolicy <|.. FederatedPlanPolicy
    SingleModelPolicy --> RuntimeContractResolver : 07 新增契约校验
    FederatedPlanPolicy --> ParticipantResolver : 10 按需解析
    FederatedPlanPolicy --> SingleModelPolicy : EP6 逐模型复核
    class ExecutionBackend {
        <<11 新增内部协议>>
        +prepare(plan)
        +execute(target, context)
        +aclose()
    }
    SqlServeRuntime ..> SqlServeConfig : 13 启动读取
    SqlServeRuntime ..> SdmSqlStrategy : 注入一个后端构造函数
    SdmQueryExecutor --> ExecutionBackend : 11 保持公共签名
    ExecutionBackend <|.. SdmPushdownEngine : 12 新增默认实现
    ExecutionBackend <|.. DataFusionEngine : 11 封装已有链路
    SdmPushdownEngine --> SdmSqlClient : 仅获准 SQL 服务
    DataFusionEngine --> SdmQueryClient : 发布行集 API
    DataFusionEngine *-- LocalSqlEngine : 请求级会话
```

以下序列展示目标行为。07 至 13 标注的是待实施扩展，详见各自设计。类图中的虚线空心三角表示满足协议，实心菱形表示请求级组合。

#### UML 序列图 · 自托管登记与目录发布

```mermaid
sequenceDiagram
    actor U as 管理员
    participant S as Sources API
    participant R as 自托管注册表
    participant W as ScanWorker
    participant C as 元数据连接器
    participant D as SDM API
    participant M as 目录与 Model
    U->>S: CreateSource 提交逻辑 ARN 和库名
    S->>R: EP1 标签验证和目录登记
    alt 未绑定、跨域或登记失败
        R-->>S: 拒绝或冲突
        S-->>U: 原生错误，仅回滚本次资源
    else 绑定通过
        S-->>U: sourceId，初始不可查询
        W->>W: 认领任务，调用原生 discovery_handler
        W->>R: 重查 Namespace 和目录
        W->>C: EP2 test_connection 和 discover_metadata
        C->>D: 获取发布协议、字段和关系
        D-->>C: 模型快照与身份声明
        C-->>W: DiscoveredMetadata
        W->>M: 原生 metadata_writer 写入待审资产
        alt 行键和关系证据充分
            U->>M: EP3 审核键和目录，发起归纳
            M->>M: 核对 OWL、R2RML 和发布版本
            M-->>U: 候选发布及部署记录
        else 仅有 Hub 候选
            M-->>U: 保留待审，禁止首列回退上线
        end
    end
```

#### UML 序列图 · 自托管查询执行

```mermaid
sequenceDiagram
    actor U as 查询用户
    participant P as 原生 MCP
    participant S as 自托管 Serve
    participant Q as SdmQueryExecutor
    participant B as SdmPushdownEngine
    participant F as DataFusionEngine
    participant D as SDM API
    U->>P: query 显式 Tier 2 SQL
    P->>S: 鉴权后按域转发
    S->>S: 复核身份与部署，生成 SQL 并经 SQLFirewall
    S->>Q: 原生 execute
    Q->>Q: 识别参与者，核对关系、契约、作用域和快照
    Q->>Q: 按固定后端编译并复核目标
    break 资格缺失、运算不支持或目标复核失败
        Q-->>S: 受控拒绝，零业务读取
    end
    alt 默认 SDM 部署
        Q->>B: 按核准模型编码执行
        B->>D: 正式 SQL API 一次提交
        D->>D: 逐模型授权并展开，计算聚合或 JOIN
        D-->>B: 最终结果与结束证据，或错误
        B-->>Q: 类型化结果或失败
    else 显式 DataFusion 部署
        Q->>F: 交付已批准取行计划与预算
        loop 参与模型的完整授权页
            F->>D: 按固定快照和排序取行，页间复核
            D-->>F: 行集或错误
        end
        F->>F: 完整输入才注册 Arrow 并执行
        F-->>Q: 类型化结果或失败
    end
    Q->>Q: 释放资源，核实结果、授权和部署
    alt 执行失败或交付前失效
        Q-->>S: 丢弃结果，不重新选路
        S-->>P: 原生错误映射
        P-->>U: 受控失败
    else 校验通过
        Q-->>S: 原生 QueryResult
        S-->>P: 获准结果
        P-->>U: 明细或聚合
    end
```

### 数据和身份约束

历史声明为 3 BIGINT、3 DATE、2 BOOLEAN、32 VARCHAR，须用真实成功响应逐列核对。重点核对 materials_id、page_format、必要性字段以及 empty_file、lawlist、sample_file、standard_material 的运行类型。不得为通过去敏夹具测试而改变已发布模型的类型。

- **发现**　对照发布协议、详情、公开输出、输入和关系。检查预期模型集合、字段序号、角色、类型、发布状态和关系摘要。失败或缺表阻止候选发布。DAG 仅作可选血缘。变更先进入候选，保留人工编辑与既有审核引用。
- **行键**　S00017H 展开材料数组，保留历史批次。Hub id 无法单独识别材料。候选 (id, materials_id) 需源端保证或独立的稳定完整读取和治理确认，证实非空、唯一及重载稳定。不能用待证键分页自证。经原生键编辑回读有序列并核验主体模板。显式空关系不清空人工关系。出向引用须核对目标唯一键、方向与完整列对。
- **执行**　控制台按 viewId 请求协议，发布 code 绑定逻辑表，查询路径固定在获准快照。模型发布版本与数据快照分别核验。材料份数 copy_cnt 作为度量列保留，按类型计数使用 COUNT(*)。下推时由 SDM 在完整授权范围计算。补充路径须先获得全部授权输入。拒绝混版、未核准路径、资源超限、类型漂移或不完整分页。
- **交付**　原生 MCP 先按动作鉴权，独立 Serve 复核主体、绑定和计划。显式 standard、tierOverride=2、nl_to_sql，执行选项 true 或按契约省略。保留可信错误映射，区分真实零行与执行失败。普通放行和受控验收均不得使用宽权限替代身份。

### 原生 AWS 方案对照

| 关注点 | 原生 COA 0.4 参考机制 | 自托管实现 |
|---|---|---|
| 连接器登记 | Lambda ARN 与 Athena 目录 | 同形逻辑 ARN、注册表及管理兼容端点 |
| 结构发现 | Java 联邦元数据处理器和 DESCRIBE | Python MetadataConnector 直接适配 SDM API |
| 外层 SQL | Athena 联邦读取 | 默认 SDM SQL API，可显式配置 Arrow 和请求级 DataFusion |

该表仅解释职责与接口来源。没有 AWS 开发、部署、对照运行或验收依赖。

## Risks / Trade-offs

- 07 与 08 都触及 SQL Serve 装配。07 拥有协议与凭据工厂，08 拥有授权证据与请求探针。通过受信绑定引用交接，禁止传递明文密钥。12 组合两者的契约，09 验证真实授权结果。
- 真实协议、稳定快照或独立授权依据缺失时，记录失败阶段和复测条件。不得用合成成功、queryable 或已归档状态代替真实放行证据。
- 真实关系未确认时 10 保持关闭。未参与模型的运行故障不得影响单表，参与模型异常则整次失败。

## Migration Plan

1. 复用已归档能力与测试。对缺少可信标识、范围或快照的旧记录执行隔离重扫和复审，验证撤销与不兼容版本回退。
2. 07、11 并行，07 后实施 08。三者归档后依次验证 12、13。09 在受控域验证 S00017H 与两工具，保留去敏证据。10 另行验收有批准关系的模型对。
3. 回退时先撤销受影响范围的放行和在途交付，再卸载相应装配。保留审核和部署记录，只有仍匹配的旧绑定可恢复。移除扩展后回归默认启动、其他源、已有图查询及授权。
