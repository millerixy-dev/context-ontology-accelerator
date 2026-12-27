# SDM Connector 自托管设计

**设计状态**　原生 COA 0.4.0（`9318d98a`）仅作接口对照。自托管代码基线为 `c2b0f3e`，SDM-01 至 06、04A 和通用 MCP 分派已归档。当前执行器使用分页与嵌入式 DataFusion。本文描述的 SQL 下推与部署配置属于 [SDM-07 至 13 实施计划](../../openspec/changes/vs-semantic-model-sql-view/design.md#implementation-plan)，尚未完成正式服务验收。

**核心决策**　一个 SDM 发布模型映射为一张只读逻辑视图。COA 负责目录审核、本体、NL2SQL、查询授权与交付。SDM 负责模型语义、内部 PG 方言、DAG、异构源和源端行列策略，并默认执行获准的外层 SQL。自托管 DataFusion 保留为补充计算引擎。COA 与 SDM 仅通过 API 交互，无需上游数据库账号、物理视图 DDL、Athena 或 Lambda。

## 1. 两种部署的兼容范围

| 边界 | 原生 AWS 基线 | 自托管目标 | 兼容等级 |
|---|---|---|---|
| Web 与 Sources API | DATABASE / CUSTOM_CONNECTOR | 复用相同 Smithy 形状、状态和错误语义 | 调用契约兼容 |
| connectorFunctionArn | 同区真实 Lambda | 同形标识，解析到受信注册项 | 语法兼容，部署含义不同 |
| 绑定与目录管理 | Lambda ListTags、Athena 管理 API | 仅实现原生处理器调用的管理操作 | 有限协议兼容 |
| Scan | Java Handler → DESCRIBE → CustomConnector | Python MetadataConnector → DiscoveredMetadata | 发现结果和评审语义兼容 |
| Model | 审核、归纳、OWL、R2RML | 已有目录适配与原生归纳，补充 SDM 绑定检查 | 领域对象与映射复用 |
| Serve | Athena 执行外层 SQL | 原生 QueryExecutor 接口，默认 SDM SQL，显式配置 DataFusion | 执行协议兼容，逐项验证 SQL 语义 |
| 插件运行时 | Java SDK、CompositeHandler、split、spill | Python 适配器、SQL 请求或发布行集与 Arrow 批次 | Java 插件二进制不能直接装载 |

AWS 基线仅说明原生接口和职责来源，不再安排 AWS 连接器开发、部署、双环境测试或验收。下图展示自托管目标。

```mermaid
flowchart TB
    subgraph Native["复用 COA"]
        UI["Web / Sources API"] --> Scan["发现与资产写入"]
        Scan --> Review["目录评审"]
        MCP["MCP query"] --> Tier["Tier 2 与 SQL 防火墙"]
        Model["归纳与部署"] --> Tier
    end
    subgraph Host["自托管装配"]
        Reg["EP1 注册表与管理兼容端点"]
        Meta["EP2 MetadataConnector"]
        Check["EP3 键与版本核验"]
        Exec["EP4 QueryExecutor"]
        Push["默认 · SDM SQL 下推"]
        Engine["补充 · 请求级 DataFusion"]
        Client["SDM API 客户端"]
    end
    UI --> Reg
    Scan --> Meta --> Client
    Review --> Check --> Model
    Tier -->|EP5 注入| Exec
    Exec -->|部署为 sdm| Push --> Client
    Exec -.->|部署为 datafusion| Engine --> Client
    Client -->|仅 HTTPS| SDM["SDM 统一 API"]
    SDM --> PG["SDM 语义解析、授权与计算"] --> Up["任意上游 DAG"]
```

## 2. 扩展点与源码边界

### 开闭原则评审

以下按[仓库扩展约定](../../AGENTS.md#L93)列出已归档基础能力与复用边界。后续扩展点及每个切片的 UML 见[实施依赖](#implementation-plan)。

| 设计与 UML | 评审结论 | 影响结论的约束与处理方式 |
|---|---|---|
| [VS-SDM-01 登记](../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/design.md)（主规格：[self-hosted-connector-registry](../../openspec/specs/self-hosted-connector-registry/spec.md)） | 有条件符合 | 标签请求只有 ARN。复用授权链，在自托管入口校验库和范围，按受信源记录校验目录归属。隔离 SDK 配置。 |
| [VS-SDM-02 扫描](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/design.md) | 有条件符合 | 注册表作用于整个进程，worker 先认领再读源。专用任务表隔离生产和消费，专用进程一次注册实现。 |
| [VS-SDM-03 本体](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/design.md) | 符合组合扩展方式 | 保留原生归纳的首列回退规则。在外围检查获准键和主体模板，未经核验的部署无法激活。 |
| [VS-SDM-04 执行](../../openspec/changes/archive/2026-12-26-vs-sdm-04-query-executor/design.md) | 符合协议扩展方式 | 实现异步 QueryExecutor。通过构造注入身份和内部 PlanPolicy，保持原生方法签名。 |
| [VS-SDM-04A 契约对齐](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/design.md) | 组合 02 至 04 | 固定发现引用、审核证据与活动制品，按请求核验绑定和分页依据。 |
| [VS-SDM-05 入口](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/design.md) | 依赖 04A 和通用分派 | 复用通用身份与客户端分派及执行绑定校验，负责激活和独立 SQL Serve 装配。 |
| [VS-SDM-06 联邦](../../openspec/changes/archive/2026-12-27-vs-sdm-06-model-federation/design.md) | 依赖 04 的内部协议 | 新增策略装饰器，单表委派原策略，多表统一审批。保持执行循环和 MCP 工具不变。 |

**复用边界**　部署入口依赖原生协议与自托管实现。原生包不导入 SDM 包，不新增按模型编码或部署环境判断的分支。禁用装配后验证原生启动、工具签名、鉴权动作、非目标源与默认客户端配置。若必须更改通用入口，先在独立变更中验证默认行为和调用方兼容性。

### 源码与装配位置

| 编号 | 复用的原生或既有入口 | 扩展方式和最小改动 |
|---|---|---|
| EP1 | [SourceRoutes](../../deploy/vs-onto-engine-local/api_entry.py#L247)、[绑定校验](../../packages/sources/src/coa_sources/database/connector_binding.py#L142)、[目录登记](../../packages/sources/src/coa_sources/database/connectors/athena_catalog.py#L144) | 新增自托管注册表与管理协议兼容端点。沿用原生请求处理器，隔离 endpoint 配置 |
| EP2 | [MetadataConnector](../../packages/sources/src/coa_sources/database/connectors/base.py#L33)、[无参工厂](../../packages/sources/src/coa_sources/database/connectors/__init__.py#L25)、[ScanWorker](../../deploy/vs-onto-engine-local/scan_worker.py#L235) | 保持协议，增加实现。在专用工作进程启动时注册无参分派类。复用发现、重扫、无富化及资产写入 |
| EP3 | [已审核目录](../../deploy/vs-onto-engine-local/data_catalog_endpoint.py#L115)、[键编辑](../../models/src/main/smithy/unified-sources.smithy#L2484)、[主体模板](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py#L1600) | 组合已有 API，增加发布前证据校验。保留原生归纳、评审结果和版本制品 |
| EP4 | [QueryExecutor 与 QueryResult](../../packages/context-manager/src/coa_serve/clients/base.py#L342) | 保留 SdmQueryExecutor 及受信上下文。在自托管工厂注入一个执行后端的构造函数 |
| EP5 | [NLtoSQLStrategy](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py#L477)、[原生工具分派](../../packages/mcp-server/src/coa_mcp/server.py#L977)、[Serve 入口](../../packages/context-manager/src/coa_serve/local_query_app.py#L340) | 依赖通用分派能力，SQL 入口独立装配。独立复核身份和计划，沿用工具 Schema、SQLFirewall 与原生响应 |
| EP6 | EP4 新增的 PlanPolicy 协议与 EP5 认证链 | 增加 FederatedPlanPolicy，按实际参与者审核，沿用部署后端，不新增工具或策略枚举 |
| EP11 | PlanPolicy、ApprovedPlan 和现有执行循环 | 新增内部 ExecutionBackend 协议，封装 DataFusionEngine |
| EP12 | EP11 的后端协议、07 契约和 08 授权 | 新增 SdmPushdownEngine、编译器与正式 SQL 客户端 |
| EP13 | 现有 SqlServeConfig 和 build_sql_serve_runtime | 增加 executionBackend 字段，启动时固定实现 |

### UML 类图

```mermaid
classDiagram
    direction TB
    class MetadataConnector {
        <<COA协议>>
        +test_connection(config)
        +discover_metadata(config)
    }
    class LocalCustomConnector {
        <<自托管已有实现>>
        +test_connection(config)
        +discover_metadata(config)
    }
    class SdmMetadataConnector {
        <<自托管已有实现>>
        +test_connection(config)
        +discover_metadata(config)
    }
    class QueryExecutor {
        <<COA协议>>
        +execute(sql, namespace, data_source_id)
        +health_check()
    }
    class SdmQueryExecutor {
        <<自托管已有实现>>
        +execute(sql, namespace, data_source_id)
        +health_check()
    }
    class ConnectorRegistry {
        <<受信配置>>
        +resolve(namespace, sourceId)
    }
    class SdmApiClient {
        <<已有适配器>>
        +api_protocol(view_id)
        +relations(view_id)
    }
    class LocalSqlEngine {
        <<请求级>>
        +register(table, batches)
        +execute(statement, limit_rows)
    }
    MetadataConnector <|.. LocalCustomConnector : EP2 实现协议
    LocalCustomConnector ..> ConnectorRegistry : EP1 查绑定
    LocalCustomConnector --> SdmMetadataConnector : EP2 委派
    QueryExecutor <|.. SdmQueryExecutor : EP4 实现协议
    SdmQueryExecutor ..> ConnectorRegistry : EP1 复核权限
    SdmMetadataConnector --> SdmApiClient : 元数据 API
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
    class PlanPolicy {
        <<已有内部协议>>
        +approve(statement, context)
    }
    SdmQueryExecutor --> PlanPolicy : EP4 注入
    PlanPolicy <|.. SingleModelPolicy : EP4 默认
    PlanPolicy <|.. FederatedPlanPolicy : EP6 新增
    FederatedPlanPolicy --> SingleModelPolicy : 单表委派
```

虚线空心三角表示结构化满足 Python Protocol，普通箭头表示委派，实心菱形表示请求级组合。图中简写参数，原生方法签名以源码为准。07 至 13 的新增名称均属设计。`deploy/sdm-connector/` 中已有独立安装的 `sdm_connector` 包，自托管入口在启用时导入。核心包仅定义协议与领域对象，依赖方向由装配指向核心。关闭后，原生启动无需导入 DataFusion、访问 SDM 或设置兼容端点。

## 3. 注册、Scan 和 Model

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
    S->>S: 原生鉴权后按受信配置核对库与范围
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

<a id="vs-sdm-01"></a>

### VS-SDM-01　连接器登记与命名空间绑定

[Smithy](../../models/src/main/smithy/unified-sources.smithy#L166)要求完整 Lambda ARN，[原生创建流程](../../packages/sources/src/coa_sources/api/database_routes.py#L1052)还校验区域、标签并登记目录。保留这个请求形状，示例如下。区域需与自托管装配配置一致。

```json
{
  "sourceType": "DATABASE",
  "clientToken": "<同一创建请求持久化的 UUID>",
  "databaseSource": {
    "name": "sdm-gz",
    "metadataEnrichmentEnabled": false,
    "customConnectorConfiguration": {
      "connectorFunctionArn": "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz",
      "databaseName": "sdm_gz",
      "tableFilter": "item_material_requirement"
    }
  }
}
```

配置示意仅由部署者管理。运行时按 namespace、sourceId 查源记录，再以受信 ARN 和 database 解析授权范围。配置和请求中仅出现凭据引用。

```yaml
connectors:
  sdm-gz:
    type: sdm
    arn: arn:aws:lambda:us-east-1:000000000000:function:sdm-gz
    endpoint: https://semantic-studio-api.bjdev2.xhszjs.cn
    database: sdm_gz
    namespaces: ["<namespace-uuid>"]
    metadataCredentialRef: sdm-metadata
    queryCredentialRef: sdm-query
    models: [S00017H]
```

- **请求校验**　[ListTags](../../packages/sources/src/coa_sources/database/connector_binding.py#L103) 仅接收函数 ARN。部署侧在 [SourceRoutes 加载处理器](../../deploy/vs-onto-engine-local/api_entry.py#L312)时包装原生 handler，确保授权通过后再核对 namespace、库名、过滤范围和富化选项。加载点属于私有方法，升级时验证签名与调用顺序。普通源继续使用原有装配。CUSTOM_CONNECTOR 创建不写 Databricks 专用归属标签，兼容端点通过源记录、派生目录和处理器核验归属。
- **管理面**　在隔离入口和 worker 进程内将 Lambda、Athena SDK 客户端指向自托管端点。实现 ListTags 和 Get/Create/DeleteDataCatalog 的实际请求、响应及错误语义。标签由受信 namespace 列表派生。登记核对原生派生目录、源归属和处理器 ARN。兼容端点只接受受信调用，校验绑定后读写，拒绝未实现操作。端点缺失时停止启动，禁止 SDK 退回云地址。
- **生命周期**　创建请求复用原生幂等机制及冲突检查。目录按源唯一，重放核对已有绑定，失败补偿只作用于本次创建，删除只释放所属目录。首期单独隔离登记验收与扫描任务，02 上线前禁止通用 worker 误领并走 AWS 路径。绑定撤销即禁止新读，重扫和激活时复核，并把失效源置为不可查询。
- **最小实现**　管理端点无需执行 Lambda Invoke 或 Athena 查询语句。完整模拟 AWS 数据面会重复实现传输、分片与结果存储。兼容层仅保留原生创建、重扫与删除实际触达的操作。

<a id="vs-sdm-02"></a>

### VS-SDM-02　SDM 元数据发现

在自托管专用 worker 初始化时将 `CONNECTOR_REGISTRY[CUSTOM_CONNECTOR]` 指向无参 `LocalCustomConnector`，依据注册项委派给 `SdmMetadataConnector`。每个进程装配一次，任务间不改全局映射。[现有 worker 先认领再读取源](../../deploy/vs-onto-engine-local/scan_worker.py#L93)。在专用部署中使 SDM 创建、重扫入口和 worker 使用同一个独立任务表。普通源的生产者和消费者均不指向该表。不能确保隔离时禁止启动消费。原生 [discovery_handler](../../packages/sources/src/coa_sources/database/pipeline/discovery_handler.py#L650) 会传入 namespace、数据源、数据库、过滤和目录名。以源记录回查 ARN，核对 `DS#` 前缀和归属。沿用包含和排除过滤，拒绝把过滤器当成授权。

| SDM API | 发现对象与规则 |
|---|---|
| `/v1/console/views/{id}/api-protocol` 和 `/detail` | 核对 view_id、published_version、code、checksum。首期按白名单枚举，模型编码映射 Table.name |
| `/outputs?exposed_only=true`、`/inputs` | 校验公开子集、ordinal、角色、类型及固定输入，生成 Column 和 BusinessMetadata。未绑定的必填参数阻止登记为普通视图 |
| `/relations` | 保留 Hub、出向、入向、证据来源，只有已核验的约束进入 PrimaryKey 和 ForeignKey。显式空数组与调用失败分别处理 |
| `/dag` | 可选血缘。上游数据源类型或 DAG 不可用不影响同一发布契约的发现 |

S00017H v3 对应“事项材料要求” `item_material_requirement`。公开 40 列，39 个属性及度量 copy_cnt，平台声明 3 BIGINT、3 DATE、2 BOOLEAN、32 VARCHAR。输出来自存储定义，page_format 的 DATE 声明与四个 JSON 表达式的实际字符串输出需运行核对。metadata API 成功即可发现结构。PG 模型表达式只参与追溯，连接器不执行模型 SQL。原生写入器持久化资产，模型 ID、版本、关系摘要与维度及指标引用保存在自托管绑定清单，避免扩展公共字段。

<a id="vs-sdm-03"></a>

### VS-SDM-03　目录审核与本体绑定

S00017H 固定一个实施编码并展开材料数组，保留历史批次。Hub 标识 id 代表源记录，不能单独证明材料行身份。当前出向与入向声明均为空。通过 SDM API 提供的键保证或经授权的完整稳定结果验证候选 `(id, materials_id)`，要求非空、唯一、重载稳定且粒度获确认。缺少可靠读取保证时先在合成数据上验收，真实模型保留待审。03 可使用 SDM 独立证明，无需依赖 04 的执行器。

按原生 `PATCH .../tables/{tableId}/keys` 提交核准的 `{"primaryKey":{"columns":["id","materials_id"]}}`，省略 foreignKeys 以免清空人工关系。校验所有键列都在已审批、可见且同版本的投影中。外键按出向登记，入向核对，目标版本、唯一性、列对与类型须明确。对非空样例尚未验证的关系结构暂停自动登记。已有目录和归纳服务只接收获准项。核对 OWL、R2RML 主体模板、两个材料实例与部署版本。归纳返回已存在的提案时仍要比对其键和映射。所有入口生成的部署都要与受控候选记录一致，单独调用原生部署接口不能取得 SDM 查询资格。

## 4. Serve、执行器和联邦查询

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

### 每个部署固定一个后端

[现有执行器](../../deploy/sdm-connector/sdm_connector/query_executor.py#L679)固定拉页后计算。11 将执行委派给 ExecutionBackend，12 根据已审核的逻辑计划生成 SDM SQL，不能直接发送 DataFusion 方言的 ApprovedPlan.statement。图中的 SqlServeRuntime 表示现有启动函数。13 仅在[启动工厂](../../deploy/sdm-connector/sdm_connector/sql_serve.py#L882)读取 JSON 配置并注入一个构造函数。每次请求仍独立鉴权和创建执行上下文。

| 顶层字段 executionBackend | 实例行为 |
|---|---|
| 省略或 `"sdm"` | 默认配置。获准计划作为一条 SQL 交给正式 SDM 服务，不预读明细 |
| `"datafusion"` | 显式启用补充计算。仅经发布行集 API 读取完整授权输入，由请求级 DataFusion 计算 |
| 其他值或缺少所选后端必需的配置 | 启动失败，不尝试另一个实现 |

现有分页部署若要保持原行为，升级前须显式配置 `"executionBackend": "datafusion"`。切换时排空请求、修改配置并重启，复核新后端的授权和验收证据。工具参数、单表或 JOIN、SQL 特性和运行时错误均不能改变后端。所选后端不支持、契约缺证或授权不足时拒绝，执行中发生 401、403、502、超时、撤权或漂移时终止并清理。

两条路径都在执行前复核目标 AST 和参与者，交付前复核授权与部署。结果保留类型、列序、空值和重数，按用户 SQL 语义计算后再施加最终上限。以 N+1 或可信等价证据判定截断，不能用首屏替代完整输入。一个请求只走一条路径，独立基准仅在隔离验收中获取。

### UML 序列图 · 目标查询路径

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

<a id="vs-sdm-04"></a>

### VS-SDM-04　单模型执行

实现 `QueryExecutor.execute(sql, *, namespace, data_source_id, params, max_rows, timeout_seconds)` 和 `health_check()`，成功返回原生 QueryResult（rows、columns、row_count、truncated、duration_ms、列类型和实际执行信息）。健康检查不抛出业务异常。接口没有用户 profile，装配层在每个请求内注入经验证且不可变的授权上下文。禁止从用户 SQL、工具参数或全局变量取得身份。

在 EP4 定义连接器内部计划策略 `PlanPolicy.approve`，校验后返回不可变的 ApprovedPlan。默认 SingleModelPolicy 仅接受单模型。执行器仅核对实际参与的绑定，每次执行都复核最终计划，纠错和探测请求共享请求预算。

以“按材料类型统计数量”为例，COA 的获授权外层 SQL 如下。

```sql
SELECT materials_type, COUNT(*) AS material_count
FROM sdm_gz.item_material_requirement
GROUP BY materials_type
ORDER BY material_count DESC, materials_type;
```

1. **绑定并授权**　依据原生 SQLFirewall 检查后的 SQL 语法树匹配确切目录、库、表及列，核实 sourceId 与 namespace、模型版本、行列权限和本体部署。拒绝任意文件、外部表函数、网络访问、未知方言及名称歧义。原生生成常用 Trino 方言，SQLGlot 负责解析和受限转换。核对目标方言实际计划、参数、表列集合和输出语义。只有最终计划与授权一致才开始请求，语义无法证明时拒绝。[原生 SQL 策略](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py#L1664)
2. **默认 SDM 部署**　将已审核的 sdm_gz.item_material_requirement 映射到发布编码 item_material_requirement。在正式 SQL 契约允许时，一次提交分组和排序，SDM 在完整授权输入上计算。校验结果列、类型、快照与截断证据。此例描述目标行为，材料模型仍待修复和复测。
3. **仅在补充路径读取授权行**　调用 `GET /api/v1/semantic/item_material_requirement/query?page=1&page_size=500&sort=<已核准全序>`。按发布协议从第 1 页开始，默认每页 100，上限 500。首期显式给出大小，验证 sort 编码和页末语义，整页结束再取下一页。查询凭据仅具备必要的 view:query。不同用户的权限范围不同则要求受控委托或隔离的绑定。若 SDM 无法在返回前执行相应行列约束，拒绝该请求。数据接收后再删列无法替代源端授权。
4. **补充路径一致性**　稳定排序只决定顺序。多页读取需要可重复快照、固定批次或经证明的只读窗口。发布版本与结果快照分别记录。验证 columns、rows、类型、模型编码与页边界。禁止以候选键或相同业务值直接去重。仅对尚未提交、可重放的页限次重试，超时、取消、撤权、漂移或预算耗尽立即终止并清理。
5. **补充路径外层运算**　按协议转成 Arrow RecordBatch，在每请求独立的 DataFusion SessionContext 中注册获准逻辑关系。空集保留列结构。先保证完整输入，再做过滤、聚合、排序和最终行数上限。按最大返回数多取一条判断 truncated。资源超限返回受控错误，禁止用首 500 行近似全量。仅允许通过等价性验证的外层运算。[DataFusion 接口](https://datafusion.apache.org/python/autoapi/datafusion/context/index.html) · [自托管 SQL 适配方向](v0.7/coa-oss-system-design.md#L353)

DataFusion 由 [LocalSqlEngine](../../deploy/sdm-connector/sdm_connector/sql_engine.py#L64) 在自托管进程内按请求创建会话，不单独部署计算服务。撤回取行资格时，该实例拒绝查询，不自动切换到 SDM。

<a id="vs-sdm-05"></a>

### VS-SDM-05　Tier 2 和 MCP

[MCP 通用分派](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)和[自托管 SQL Serve](../../deploy/sdm-connector/sdm_connector/sql_serve.py) 已接通。该 SQL 路由仅接收启用域的 `mode=standard`、`tierOverride=2`、`strategy=nl_to_sql`、`execute=true`（省略时沿用原生默认执行语义）。复用[已归档的通用分派扩展](../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/acceptance.md)与 [04A 执行绑定](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/design.md)。若缺少前置能力，目标查询关闭，禁止在原生工具中新增 SDM 分支。独立 SQL Serve 入口保留原参数和权限边界，现有 Cypher 校验不变。

MCP 先检查身份、绑定及域授权，Serve 独立复核主体、源状态、列和执行资格。按域装配 SQLGenerator、已发布本体检索、受信模型与目录读取、SQLFirewall、NLtoSQLStrategy 和请求级执行器。已选 SDM 路径遇依赖故障时返回受控失败。普通 Tier 2 为首期范围，受治理指标路径还有 [CompositeQueryExecutor 类型检查](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py#L1533)，不推断 Tier 1 或指标续算天然可用。

**就绪与撤销**　当前 ScanWorker 跳过 federation。01 至 03 保持候选不可查询。05 在部署和执行绑定通过后增加激活步骤，仅对目标 CUSTOM_CONNECTOR 调用[原生 federation 分支](../../packages/sources/src/coa_sources/database/pipeline/federation_handler.py#L379)复核 namespace 并更新 queryable。该分支只负责绑定检查和标志写入。独立的版本清单固定当前部署、授权和执行器健康状态，未完成激活时拒绝读取。每次请求重新核验，标志为真也要经过权限检查。重扫出现不兼容漂移、模型下线或撤权时先阻断访问，撤回就绪并取消在途结果交付。已获准用户与无权用户使用相同问题做正反验收。

<a id="vs-sdm-06"></a>

### VS-SDM-06　同源多模型联邦

部署侧将 FederatedPlanPolicy 注入 EP4，单模型继续委派 SingleModelPolicy。在同一授权域、同一 Source 内解析全部逻辑模型。开始任何一侧读取前校验所有表与连接列的权限、已审核关系、粒度和可共同读取的数据批次。两边的模型版本可以不同，必须各自匹配批准清单。首期接受已声明等值 INNER JOIN 与 LEFT JOIN，拒绝笛卡尔积和跨域查询。默认整体提交 SDM，仅在显式配置 DataFusion 并获准取行时每张逻辑表注册一次。保留 NULL、无匹配项及一对多重数，所有模型共用一个超时与容量预算。任意一侧失效即取消全局计划、清理临时表并返回失败。

用合成 A 事项和 B 材料验收。A 有两条事项，B 有两条同属第一事项的材料，第二事项没有材料。INNER JOIN 期望两行，LEFT JOIN 期望三行，按事项 COUNT(B.material_id) 得到 2 和 0。S00017H 当前无声明外键，禁止将此样例写成真实关系。

**容量与预算**　远端路径限制请求时长、返回容量与结果行数，禁止把自托管取行上限改写成聚合输入 LIMIT。补充路径的联合请求与单模型请求共用同一预算模型：请求级墙钟预算（Serve 的查询预算）与执行器满行上限（`max_full_rows`，默认 50 000）都在全部参与者之间共享，累计行数只计一次；任一参与者读取触顶即取消整个请求（`resource-limit` / `budget-exhausted`），已注册的临时会话仍会关闭，零部分交付。批准列之外的列不注册，注册结构按各模型发布序。

**停用与回退**　Serve 配置省略 `federationModels`（或留空）即装配单模型 EP4，多表语句在读取前被拒（每来源一张逻辑表），单表语句与启用联邦时的交付逐字节一致——以同一单表请求在两种装配下的平价回归为据。回退顺序沿用[验收与回退](#acceptance-and-fallback)：先撤回伴生模型的激活资格，再停用联邦装配，已审核候选与批准关系保留不动。

### VS-SDM-10　参与模型按计划隔离

联邦装配下，入口只核验主模型（受信域、就绪记录、验收版本、放行证据），不再为每个配置的伴随模型逐一核验。参与集合由 [ParticipantResolver](../../deploy/sdm-connector/sdm_connector/federation.py) 在计划审批时按语句引用的逻辑表解析：语句经 SQLFirewall 后，策略以规范化语法树识别表与别名，只引用主模型的单表语句原样委派单模型策略，不触碰任何伴随模型；引用了伴随表的联合计划才按需核验该伴随模型的就绪记录、验收版本、放行证据、范围证据与路径证明，然后再做 06/07/08 的逐模型校验与连接校验。每次审批都重新解析，纠错产生的新计划不沿用旧计划的核验结果。

因此，合法配置中暂时不可用的伴随模型只阻断引用它的计划：主模型的单表结果与权限和停用联邦时完全一致，伴随模型的就绪记录与业务接口都不会被访问。引用不可用伴随模型的联合计划在两侧业务读取前整体拒绝（就绪失效映射为 `DataSourceUnavailableError`，版本、放行证据或范围证据失效映射为 `AccessDeniedError`），不退化成只执行主模型。启动时的静态配置校验不变：伴随模型缺少已发现契约、与主模型共用逻辑表或运行时契约不可用时仍拒绝启动。

获准计划冻结参与集合后，按需绑定的伴随模型的范围 pin 与路径证明加入请求的探针集合，页间与交付前的复核覆盖该集合；交付前还按本次绑定的全部模型重新核验就绪记录与放行证据，任一参与方失效即整体取消、释放会话、零部分交付。未参与计划的伴随模型失效不影响交付。空行集的注册结构取冻结计划引用的列，不再取入口时的凭据范围。

## 5. 变更计划与交付条件

<a id="implementation-plan"></a>

### 自托管后续实施依赖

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
    G --> I["describe_schema"]
    G --> J["query · nl_to_sql"]
    style A fill:#dcfce7
    style C fill:#fef3c7
    style E fill:#dbeafe
    style F fill:#dbeafe
```

07 与 11 可并行。箭头表示直接前置须验收归档，两个工具节点表示 09 的交付。切片编号不代表实施顺序。07、08、11 汇合后再做 12，13 完成后由 09 验证真实单模型，10 独立验证多模型。总体 change 无需先归档。回放通过不能替代真实服务验收。

| 设计与 UML | 直接前置 | 交接证据 |
|---|---|---|
| [SDM-07 · 运行契约与认证](../../openspec/changes/archive/2026-12-27-vs-sdm-07-runtime-contract/design.md) | 已归档基线 | 区分控制台与正式协议，核对版本、能力、快照和结果边界 |
| [SDM-11 · 执行后端 SPI](../../openspec/changes/archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) | 已归档基线 | 保留 QueryExecutor，封装请求级 DataFusion 和共享执行约束 |
| [SDM-08 · 授权范围与资格](../../openspec/changes/archive/2026-12-27-vs-sdm-08-authorization-scope/design.md) | 已归档基线 | 逐模型分别证明 SQL 运算和取行权限，核验策略及在途撤权 |
| [SDM-12 · SQL 下推](../../openspec/changes/archive/2026-12-27-vs-sdm-12-sql-pushdown/design.md) | 07、08、11 | 注入下推实现，验证只读方言转换、一次提交和结果校验 |
| [SDM-13 · 部署级后端配置](../../openspec/changes/archive/2026-12-27-vs-sdm-13-execution-routing/design.md) | 12 | 验证默认 SDM、显式 DataFusion、升级配置与失败不换路 |
| [SDM-09 · 真实单模型闭环](../../openspec/changes/vs-sdm-09-real-model-acceptance/design.md) | 13 | 承接 05 任务 2.1，真实双工具、明细和远端分组计数对照 |
| [SDM-10 · 联邦隔离与关联验收](../../openspec/changes/vs-sdm-10-federation-isolation/design.md) | 09 | 承接 06 延期项，验证真实获准 JOIN 与单模型隔离 |

### 首版实施依赖（已归档）

**历史实施顺序**　SDM-01 和 MCP 通用分派扩展相互独立。 变更之间的箭头表示前置变更须先完成验收和归档。绿色节点是 SDM-05 的两项工具交付，分别校验发现权限和查询权限。

```mermaid
flowchart TD
    A["SDM-01 连接器登记"] --> B["SDM-02 模型发现"]
    B --> C["SDM-03 本体绑定"]
    B --> D["SDM-04 查询执行器"]

    E["MCP 通用分派扩展<br/>3 组 6 项任务"]

    C --> K["SDM-04A 真实契约对齐"]
    D --> K
    K --> F["SDM-05 核心 MCP"]
    E --> F

    F --> G["describe_schema"]
    F --> H["query · nl_to_sql"]

    style E fill:#fef3c7
    style F fill:#dbeafe
    style G fill:#dcfce7
    style H fill:#dcfce7
```

**SDM-05 开工条件**　按[前置依赖清单](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/proposal.md#dependencies)核对 04A 与 MCP 通用分派扩展两项归档证据。04A 贯通 02 的发现快照、03 的审核候选和 04 的单模型执行，通用分派提供第二目标及隔离证据。两项齐备后，05 可先在隔离环境联调 SQL Serve，再按[核心 MCP 交付判据](./coa-sdm-core-mcp.md#implementation-plan)完成验收。

**已归档范围**　SDM-06 已完成同源多模型合成验证。05 的真实单表、06 的真实关联分别由 09 和 10 继续验收。

### 各变更前置条件与验收结果

| 自托管变更 | 直接依赖 | 独立验收结果 |
|---|---|---|
| [VS-SDM-01 · 连接器登记与命名空间绑定](../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/proposal.md) | 无 | 使用逻辑 ARN 完成创建、重放和删除，隔离命名空间 |
| [MCP 通用分派扩展](../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/tasks.md) | 原生 MCP 首单接入已归档 | 3 组 6 项任务，验证第二个查询目标、请求级隔离与启停回归 |
| [VS-SDM-02 · SDM 元数据发现](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/proposal.md) | 01 | 读回 S00017H 的 40 个公开列和零外键 |
| [VS-SDM-03 · 目录审核与本体绑定](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/proposal.md) | 02 | 验证两份材料对应两个主体并绑定发布版本 |
| [VS-SDM-04 · 单模型查询执行](../../openspec/changes/archive/2026-12-26-vs-sdm-04-query-executor/proposal.md) | 02 | 单表查询与 API 完整行集一致，跨页错误整体失败 |
| [VS-SDM-04A · 真实契约对齐](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/proposal.md) | 03、04 | 贯通发现快照、审核候选和执行绑定，回环验证同 Hub 跨页并记录真实环境阻塞 |
| [VS-SDM-05 · 核心 MCP](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/proposal.md) | 04A、MCP 通用分派扩展 | 经原生 `/mcp` 验收 `describe_schema` 词表发现与 `query · nl_to_sql` 明细、分类计数 |
| [VS-SDM-06 · 同源多模型联邦查询](../../openspec/changes/archive/2026-12-27-vs-sdm-06-model-federation/proposal.md) | 05 | 合成 A/B 验证一对多 JOIN：读取前整体拒绝、INNER 两行/LEFT 三行/计数 2 和 0、故障矩阵零部分交付，MCP 层 `NAMESPACE_UNAVAILABLE`/`SERVICE_UNAVAILABLE` 映射；真实外键证据按 04A 延期 |

02 验收归档后，03 与 04 可并行实施。各变更独立记录进度。归档后按变更名在 `openspec/changes/archive/` 查阅验收记录，长期行为以 `openspec/specs/` 对应能力为准。

<a id="acceptance-and-fallback"></a>

### 验收与回退

| 检查面 | 通过条件 |
|---|---|
| 无 AWS 依赖 | 禁止云端出网时完成登记到查询。仅访问自托管依赖与获准 SDM API，无 Lambda Invoke、Athena 查询或 DAG 数据库访问 |
| 数据正确性 | 0、1、500、501、1000 行和重复值、空值、整页末尾、未知类型、分页异常均有预期。核对完整多重集、聚合、最终截断与实际访问列 |
| 兼容性 | 相同输入核对原生 Schema、授权动作、响应和错误结构，回归 JDBC、已有图查询及关闭扩展的原生启动 |
| 失败与安全 | 未授权、绑定不符或目标计划越权时零业务读取。中途撤权、502、重试和取消无部分交付，无凭据或原始业务行写入清单 |
| 执行位置 | 远端每计划一笔 SQL、零明细分页、零会话。补充路径零 SQL 提交，完整取行后计算。按路径记录独立基准与失败无换路证据 |
| 真实验证 | 历史 502 仅作失败证据，04A 记录真实环境阻塞。09 在开放真实查询前使用有效服务端凭据复测真实 S00017H 并完成同权限 API 对照，记录模型及目录版本、计划、授权范围、结果计数和耗时。缺少同权限真实对照结果时保持真实查询关闭，在线验收仍待完成 |

回退按消费方向逆序关闭联合查询和 SQL 路由，先撤回激活资格，再停用执行、扫描和管理端点。保留已审核资产、部署版本、权限依据及作业记录。只在旧模型契约与授权范围仍匹配时恢复旧绑定。若 SDM 按 code 只能返回最新版，先由 SDM 恢复对应版本，否则继续停止服务。
