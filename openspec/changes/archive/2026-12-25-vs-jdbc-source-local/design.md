# Design

## Context

动机见 proposal.md「Why」。与本设计相关的现状：

- 自托管入口 `deploy/macos/vs-onto-engine-local/api_entry.py` 已经用"原生请求授权器 + 未修改的原生业务处理器 + 协议兼容服务"的方式服务本体路由和可选的 `CONTROL_PLANE_ROUTES` 控制面路由组；路由模板取自原生生成的 OpenAPI，入口自身不维护路径知识。
- 原生 sources 处理器 `packages/sources/src/coa_sources/api/sources_handler.py` 是 Lambda 代理处理器，数据访问通过模块级工厂（`_get_dao()`、`_get_scan_dao()`、`_get_sqs()`、`_get_s3()`）取得 boto3 资源，没有可注入的接缝；表名、队列地址和桶名来自环境变量。
- 原生 JDBC 链路的 AWS 耦合点有三处：创建与发现时通过 Secrets Manager 读取凭据并校验凭据与 Namespace 的标签绑定（`database_routes.py:239`、`connectors/jdbc.py:614`）；创建后向 SQS 入队，由 Step Functions 状态机调度发现与富化；富化依赖 Bedrock 与 ECS。schema 发现本身（`JdbcConnector.discover_metadata` 与 `dialects.py`）是进程内纯逻辑，仅依赖驱动和凭据输入。
- 引擎读取目录的原生路径是 `CATALOG_SOURCE` 默认值 `http` 下的 `GET {DATA_CATALOG_URL}/api/v1/catalogs/{datasourceId}`（`induce_catalog.py:284`），目录结构为 `datasourceId`、`sourceType`、`databases[].tables[].columns[]`；本机目前只通过 `-mock` 标识读取内置夹具。
- 本机已有 ExtendDB（DynamoDB 兼容，:18080）、S3 兼容服务与 EventBridge 端点，原生客户端通过 `AWS_ENDPOINT_URL_*` 指向它们。
- 原生发现的表记录不是写进 DynamoDB：`discovery_handler` 调用 `metadata_writer.write_to_datazone`，经 `coa_common.metadata_store.SMUSClient`（普通 boto3 `datazone` 客户端）把每张表写成 DataZone 资产（`Search`/`CreateAsset`/`CreateAssetRevision`），原生表列表、详情、评审与元数据更新路由也从同一协议读回（`database_routes._handle_list_tables` 等）；命名空间服务对同一客户端发起 `CreateProject` 等项目操作。（实施核实，见决策 6。）

## Goals / Non-Goals

**Goals:**

- 原生 Web、Smithy 契约、`packages/sources` 与 `packages/ontology-engine` 源码零改动；全部扩展位于 `deploy/macos/vs-onto-engine-local/` 与启动脚本。
- 复用原生 JDBC 连接器、方言、表评审与状态枚举，不重新实现发现逻辑。
- 新增的每项装配（路由组、凭据端点、表记录协议端点、扫描工作进程、数据目录、PostgreSQL 容器）都能独立关闭。

**Non-Goals:**

- 不实现 SQS、Step Functions 的协议兼容服务；扫描编排由本机工作进程替代。
- 不为 MySQL、Redshift、Oracle、SQL Server、Snowflake 提供验收环境；它们沿用原生方言但本次不验证。
- 不接通通过 JDBC 数据源的 Tier 2 查询与 Athena 联邦目录。

## Decisions

### 决策 1：数据源路由组通过路由组协议复用未修改的原生 sources 处理器

入口的路由组采用统一协议（`match`、`preflight_response`、`dispatch`），适配器持有一个按序询问的路由组列表。现有 `ControlPlaneRoutes` 不做改动，作为该协议的首个实现；本次新增由 `SOURCES_ROUTES=1` 开启的 `SourceRoutes`，把原生 OpenAPI 中 `/namespaces/{namespaceId}/sources…` 的模板绑定到 `coa_sources.api.sources_handler.handler`，请求先经与控制面路由组相同的原生授权器。sources 表、扫描任务表与 S3 桶名通过环境变量指向本机 ExtendDB 与 S3 兼容服务。

- **理由**：与 `CONTROL_PLANE_ROUTES` 完全相同的扩展方式，授权语义、错误结构与表评审状态机直接沿用原生实现；适配器不再为每个路由组增加分支，后续路由组只需新增实现类并在启动处注册。
- **备选 A**：在自托管模块中按 Smithy 接口重新实现 sources 处理器——重复实现原生状态机，且评审与重新扫描语义容易漂移，否决。
- **备选 B**：把 sources 模板直接加进 `ControlPlaneRoutes` 的绑定表，或在适配器中再写一个 `SOURCES_ROUTES` 分支——前者把两个切片耦合在同一个类里、无法独立关闭，后者要求适配器随每个新路由组修改，均违反开闭原则，否决。

### 决策 2：用 Secrets Manager 协议兼容端点提供本机凭据

新增 `deploy/macos/vs-onto-engine-local/secrets_endpoint.py`，实现 `GetSecretValue` 与 `DescribeSecret`/`ListTags`（含凭据的 Namespace 绑定标签），数据来自启动时指定、已加入版本控制忽略的本机凭据文件。入口与扫描工作进程通过 boto3 的服务级端点环境变量把 Secrets Manager 调用指向该端点。`jdbcConfiguration.credentialSecretArn` 字段承载本机凭据的 ARN 形式标识，标识须满足 Smithy `SecretArn` 形状的约束。

- **理由**：原生代码在创建、绑定校验和发现三处读取 Secrets Manager，协议兼容端点让这三处无需改动即可工作，并保留"凭据必须绑定到 Namespace"的原生安全语义（本机凭据文件中的标签声明允许使用该凭据的 Namespace）。这与 ExtendDB、EventBridge 端点、embed server 是同一模式。
- **备选**：给 `JdbcConnector` 和绑定校验增加可注入的凭据提供者——需要修改原生源码，违反保护范围，否决。
- **约束**：凭据文件只在本机读取，端点只绑定回环地址，响应与日志中不输出凭据内容。

### 决策 3：本机扫描工作进程替代 SQS 与 Step Functions

新增 `deploy/macos/vs-onto-engine-local/scan_worker.py`，轮询本机扫描任务表中未完成的任务，按原生状态机发现步骤所传的事件结构构造事件，调用未修改的 `coa_sources.database.pipeline.discovery_handler.handler`，由它完成连接、发现、表记录写入与状态推进。入口进程不设置 `SCAN_QUEUE_URL`，因此原生处理器只写入扫描任务记录而不入队。

原生状态机除了调用处理器，还负责扫描任务记录的状态写入（`sources-stack.ts` 的 `makeDbStatusUpdate`：`DISCOVERING`、`ENRICHING`、`COMPLETED`，失败链为 `FAILED`）；处理器自身不写扫描任务状态。工作进程按同一顺序补上这些状态写入，并以原生 `SourceStatus` 与错误链语义落终态：发现或"无富化"推进失败时，扫描任务记录写 `FAILED` 与客户端可读的 `errorMessage`，数据源行按处理器的失败路径落 `SCAN_FAILED`。联邦步骤（Athena 联邦目录）不在装配范围（见 Non-Goals），工作进程不执行它，`queryable` 保持原生 JDBC 数据源在联邦前的 `false`。

SQS 对每个任务只投递一次；轮询没有这种投递保证，工作进程在处理前以条件写认领任务（扫描任务行上的 `claimedBy`/`claimedAt`）：多个本机工作进程并发轮询同一张表时，恰好一个进程赢得认领，其余进程跳过该任务；超过 `SCAN_WORKER_CLAIM_STALE_SECONDS` 的认领视为工作进程中途退出，由下一个轮询进程接管，对应 SQS 的可见性超时。没有认领时，同一任务会被每个并发工作进程各执行一遍，发现处理器按执行次数重复写入同名表资产。

- **理由**：发现步骤本来就是进程内调用，Step Functions 只负责调度；工作进程复用原生处理器可保证表记录布局与状态流转一致，避免实现 SQS 的 XML 协议兼容服务。
- **备选**：实现 SQS 协议兼容端点并由工作进程消费队列——协议复杂度高，且 Step Functions 的调度逻辑仍需另行替代，收益不足，否决。
- **富化**：本机装配仅支持 `metadataEnrichmentEnabled=false`。发现完成后由工作进程按原生"无富化"分支把数据源推进到待评审；该分支位于未修改的 `enrichment_handler.handler` 起始处（`packages/sources/src/coa_sources/database/pipeline/enrichment_handler.py:147` 前后）：原生富化任务先读数据源行，`metadataEnrichmentEnabled=false` 时直接把状态写为终态（首扫为 `PENDING_REVIEW`，重扫视 `RESCAN_REVIEW_NEEDED` 为 `RESCAN_REVIEW` 或 `APPROVED`）后返回，不触达 Bedrock。工作进程以环境变量装配该处理器并调用它，"无富化"分支因此原样生效；`metadataEnrichmentEnabled=true` 的任务按本机装配约束拒绝执行，按原生失败链落 `SCAN_FAILED`/`FAILED` 与明确错误信息，而不是发起任何富化调用。

### 决策 4：本地数据目录按引擎原生 HTTP 契约提供已评审的表

新增 `deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py`，提供 `GET /api/v1/catalogs/{datasourceId}`，从本机 sources 表读取指定数据源中已批准的表与列，转换为引擎的目录结构（数据库、表、列、数据类型、主键、外键）。引擎进程通过 `DATA_CATALOG_URL` 指向该端点，`CATALOG_SOURCE` 保持默认 `http`。

- **理由**：这是引擎原生的目录读取路径，本机本体生成因此直接读取真实发现的 schema，无需改动引擎，也无需 `-mock` 标识。
- **备选**：把发现结果导出为夹具 JSON 并沿用 `-mock` 路径——每次评审变化都要重新导出，且 `-mock` 是测试约定，不适合作为交付路径，否决。
- **读取范围**：端点只读取已批准的表；数据源被删除或表被撤销评审后下一次读取即反映。

### 决策 5：PostgreSQL 容器作为验收目标

在 `compose.yaml` 增加仅绑定回环地址的 PostgreSQL 服务，首次启动时执行一段 DDL 与样例数据，表结构取自原生 `pc_insurance` 夹具的子集。凭据文件在启动时生成对应条目并绑定到验收 Namespace。

- **理由**：与现有容器组一致、可重复、不依赖外部数据库。
- **备选**：使用操作者现有的数据库——验收环境不可复现，否决。

### 决策 6：DataZone 资产协议兼容端点承载表记录与评审记录（实施中发现的缺口）

初稿类图把发现的表记录画为直接写入 ExtendDB，实施核实后确认与原生实现不符：未修改的 `discovery_handler` 经 `metadata_writer.write_to_datazone` → `SMUSClient`（boto3 `datazone` 客户端）写入 DataZone 资产，原生 `ListTables`/`GetTable`/评审/元数据更新路由与重扫合并基线也全部通过同一协议读写。没有该协议的兼容端点，任何一次扫描都会在资产写入处失败，`metadataEnrichmentEnabled=false` 的推进也就无从发生。因此新增 `deploy/macos/vs-onto-engine-local/datazone_endpoint.py`，以 rest-json 协议实现本装配实际触达的操作子集：

- 资产操作：`Search`、`CreateAsset`、`CreateAssetRevision`、`GetAsset`、`DeleteAsset`（REST 路径取自 botocore `datazone` 服务模型 `/v2/domains/{domainIdentifier}/...`）。
- 项目操作：`CreateProject`、`CreateProjectMembership`、`DeleteProject`，语义与 `api_entry.py` 现有 NNI 兼容监听一致（项目 ID 从 Namespace UUID 派生），使入口的 `AWS_ENDPOINT_URL_DATAZONE` 可以单地址同时服务控制面命名空间流与 sources 表操作。
- 资产持久化到 ExtendDB 专表（键 `PK=assetId`），表单（forms）原样存取；`Search` 按项目过滤并按名称匹配，分页令牌为不透明游标。
- SSM 的 `GetParameter` 仍由入口内 NNI 兼容监听应答（`AWS_ENDPOINT_URL_SSM` 不变），NNI 监听的 DataZone 项目路由保留但不再被指向。

- **理由**：与 Secrets Manager 端点、NNI 兼容监听同一模式——协议兼容服务让未修改的原生读写路径直接工作，并保留原生资产命名（`DS#{sourceId}:{db}.{table}`）、表单类型与评审状态存储形态。
- **备选 A**：给 `metadata_writer` 与表路由增加可注入的元数据存储接口——需要修改原生源码，违反保护范围，否决。
- **备选 B**：把资产操作并入入口内 NNI 兼容监听——监听器是入口进程的附属线程，扫描工作进程对它的生命周期耦合会随入口重启打断在途扫描；独立进程可独立关闭，与启动脚本其余端点一致，采用独立进程。

## UML 类图

图中区分三类元素：**原生未修改**（`packages/` 下的代码，零改动）、**已有自托管装配**（本次不改）与**新增装配**。标注 `EP-n` 的位置是扩展点，扩展方式见「开闭原则评审」中的表。

```mermaid
classDiagram
    direction TB

    class ApiGatewayEventAdapter {
        已有自托管装配 不改请求处理逻辑
        -_route_groups list~RouteGroup~ «EP-1 扩展点»
        +handle(method, raw_path, query, headers, body)
    }
    class RouteGroup {
        <<Protocol EP-1>>
        +match(path) template_params_or_None
        +preflight_response(template)
        +dispatch(method, path, query, headers, body, template, params)
    }
    class ControlPlaneRoutes {
        已有自托管装配 不改
        -_BINDINGS namespaces_roles_grants
    }
    class SourceRoutes {
        新增 EP-1 的扩展方式
        -_BINDINGS namespaces_id_sources
        -_load_handler() sources_handler
    }
    class NativeSourcesHandler {
        原生未修改 coa_sources.api.sources_handler
        +handler(event, context)
    }
    class NativeAuthorizer {
        原生未修改 coa_control_plane.authorization
        +handler(event, context)
    }

    RouteGroup <|.. ControlPlaneRoutes : 结构化满足
    RouteGroup <|.. SourceRoutes : 新增实现
    ApiGatewayEventAdapter o--> RouteGroup : 按序询问
    SourceRoutes ..> NativeAuthorizer : 调用
    SourceRoutes ..> NativeSourcesHandler : 调用

    class SecretsEndpoint {
        新增协议兼容服务 «EP-2 扩展点»
        +GetSecretValue()
        +DescribeSecret()
        +ListTags()
        -credential_file 本机凭据文件
    }
    class ExtendDB {
        已有协议兼容服务 不改
        DynamoDB 协议
    }
    class PostgresContainer {
        新增 EP-5
        pc_insurance 子集
    }
    NativeSourcesHandler ..> ExtendDB : 数据源与扫描任务记录
    NativeSourcesHandler ..> SecretsEndpoint : 凭据绑定校验

    class ScanWorker {
        新增 «EP-3 扩展点»
        -_in_flight 在途任务
        +poll_and_dispatch()
        +build_discovery_event()
        +mark_scan_job(status) 原生状态机状态写入
    }
    class NativeDiscoveryHandler {
        原生未修改 discovery_handler
        +handler(event, context)
    }
    class NativeEnrichmentHandler {
        原生未修改 enrichment_handler
        +handler() 无富化分支
    }
    class JdbcConnector {
        原生未修改
        +test_connection()
        +discover_metadata()
    }
    class Dialects {
        原生未修改 information_schema 方言
    }
    class DataZoneEndpoint {
        新增协议兼容服务 «EP-6 扩展点»
        +Search()
        +CreateAsset()
        +CreateAssetRevision()
        +GetAsset()
        +DeleteAsset()
        +CreateProject() 命名空间流
        -assets ExtendDB 专表
    }
    ScanWorker ..> NativeDiscoveryHandler : 构造原生事件调用
    ScanWorker ..> NativeEnrichmentHandler : 环境变量装配后调用
    ScanWorker ..> ExtendDB : 轮询与状态写入
    NativeDiscoveryHandler ..> JdbcConnector : 调用
    NativeDiscoveryHandler ..> DataZoneEndpoint : 写入表记录(DataZone 协议)
    JdbcConnector --> Dialects : 组合
    JdbcConnector ..> SecretsEndpoint : 读取凭据
    JdbcConnector ..> PostgresContainer : JDBC 驱动连接
    NativeSourcesHandler ..> DataZoneEndpoint : 表列表/评审读写(DataZone 协议)
    DataZoneEndpoint ..> ExtendDB : 资产持久化

    class DataCatalogEndpoint {
        新增协议兼容服务 «EP-4 扩展点»
        +GET api_v1_catalogs_id()
        +to_engine_catalog()
    }
    class NativeEngine {
        原生未修改 induce_catalog
        +fetch_datasource_catalog()
    }
    NativeEngine ..> DataCatalogEndpoint : DATA_CATALOG_URL 既有配置
    DataCatalogEndpoint ..> ExtendDB : 读取已批准的表

    class StartScript {
        装配根 scripts/vs-onto-engine-local.sh
        +up() engine() entry() scan-worker() catalog() secrets() datazone()
    }
    StartScript ..> PostgresContainer : 启动
    StartScript ..> SecretsEndpoint : 启动并注入端点地址
    StartScript ..> DataZoneEndpoint : 启动并注入端点地址
    StartScript ..> ScanWorker : 启动
    StartScript ..> DataCatalogEndpoint : 启动并注入 DATA_CATALOG_URL
    StartScript ..> ApiGatewayEventAdapter : SOURCES_ROUTES=1 注册 SourceRoutes
```

## UML 序列图

### 数据源创建与扫描

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户(原生控制台)
    participant A as ApiGatewayEventAdapter
    participant SR as SourceRoutes
    participant AZ as NativeAuthorizer
    participant SH as NativeSourcesHandler
    participant DB as ExtendDB
    participant W as ScanWorker
    participant DH as NativeDiscoveryHandler
    participant SE as SecretsEndpoint
    participant DZ as DataZoneEndpoint
    participant PG as PostgreSQL

    U->>A: POST /namespaces/{id}/sources (jdbcConfiguration)
    A->>SR: match → dispatch
    SR->>AZ: 原生 REQUEST 授权
    AZ-->>SR: Allow
    SR->>SH: Lambda 代理事件
    SH->>SE: DescribeSecret / ListTags(凭据绑定到 Namespace)
    SE-->>SH: 标签
    SH->>DB: 写入数据源记录与扫描任务(IN_PROGRESS)
    Note over SH: 未设置 SCAN_QUEUE_URL，不入队
    SH-->>U: 202 CreateSource 输出(原生为受理语义: 异步扫描已登记)

    loop 轮询
        W->>DB: 读取未完成的扫描任务
        DB-->>W: 任务记录
        W->>DB: 扫描任务状态 DISCOVERING(状态机步骤)
        W->>DH: handler(原生发现事件)
        DH->>SE: GetSecretValue
        SE-->>DH: username / password
        DH->>PG: information_schema 查询
        PG-->>DH: schema、表、列、主键、外键
        DH->>DZ: Search / CreateAsset(表记录，DataZone 协议)
        DZ->>DB: 资产持久化
        DH->>DB: 数据源行计数与 lastScanAt 更新
        DH-->>W: 响应(reviewNeeded)
        W->>DB: 扫描任务状态 ENRICHING(状态机步骤)
        W->>DH: enrichment handler(无富化分支)
        DH->>DB: 数据源状态 PENDING_REVIEW
        W->>DB: 扫描任务状态 COMPLETED(状态机步骤)
    end
```

### 表评审与本体生成

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户(原生控制台)
    participant A as ApiGatewayEventAdapter
    participant SR as SourceRoutes
    participant SH as NativeSourcesHandler
    participant DB as ExtendDB
    participant DZ as DataZoneEndpoint
    participant E as NativeEngine
    participant C as DataCatalogEndpoint

    U->>A: ReviewTables / UpdateTableMetadata
    A->>SR: match → dispatch
    SR->>SH: 原生评审操作(先经原生授权)
    SH->>DZ: GetAsset / CreateAssetRevision(评审状态在表单内)
    DZ->>DB: 资产持久化
    SH->>DB: 更新数据源行已批准表数
    SH-->>U: 评审结果

    U->>E: POST /induce (datasourceId = JDBC 数据源)
    E->>E: fetch_datasource_catalog(CATALOG_SOURCE=http)
    E->>C: GET /api/v1/catalogs/{datasourceId}
    C->>DB: 读取该数据源已批准的表
    DB-->>C: 表与列
    C-->>E: 引擎目录结构(databases/tables/columns)
    E-->>U: 基于真实 schema 的提案
```

## 开闭原则评审

依据仓库约定的扩展顺序（端点或配置替换 → 协议兼容服务 → 既有依赖注入或注册接口 → 外围适配器）逐项核对：

| 扩展点 | 位置 | 已有扩展点是否足够 | 扩展方式 | 保持不变的部分 |
| --- | --- | --- | --- | --- |
| EP-1 路由组 | `api_entry.py` 的请求分发 | 不足：适配器目前只持有一个控制面路由组并写死分支 | 定义路由组协议，适配器改为按序询问的列表；新增 `SourceRoutes` 实现并在启动处按 `SOURCES_ROUTES` 注册 | `ControlPlaneRoutes`、本体路由表、原生授权器与代理处理器 |
| EP-2 凭据来源 | 原生 sources 处理器与 `JdbcConnector` 的 Secrets Manager 调用 | 足够：原生客户端遵循 boto3 服务级端点环境变量 | 新增 Secrets Manager 协议兼容端点模块，装配根注入端点地址 | 原生凭据读取与 Namespace 绑定校验逻辑 |
| EP-3 扫描编排 | 原生发现处理器 `discovery_handler.handler` | 足够：发现步骤可被进程内直接调用 | 新增扫描工作进程，构造原生状态机发现步骤的事件并调用 | 原生发现、表记录布局与状态推进 |
| EP-4 数据目录 | 引擎 `fetch_datasource_catalog` 的 HTTP 目录读取 | 足够：`DATA_CATALOG_URL` 与 `CATALOG_SOURCE` 是既有配置 | 新增数据目录端点模块，装配根为引擎注入 `DATA_CATALOG_URL` | 引擎目录读取、提案生成与 `-mock` 路径 |
| EP-5 验收数据库 | 启动脚本与 `compose.yaml` | 足够：容器组由装配根统一启动 | 新增 PostgreSQL 服务与初始化 SQL | 其他容器与端口 |
| EP-6 表记录存储 | `metadata_writer.write_to_datazone` 与表路由的 `SMUSClient` 调用 | 足够：原生客户端遵循 boto3 服务级端点环境变量 | 新增 DataZone rest-json 协议兼容端点模块（资产操作 + 命名空间流的项目操作），装配根注入 `AWS_ENDPOINT_URL_DATAZONE` | 原生资产命名、表单类型与评审状态存储形态 |

评审结论：

- **依赖方向**：新增代码全部位于 `deploy/macos/vs-onto-engine-local/` 与启动脚本，只依赖原生包；原生包不反向依赖自托管模块，也没有循环依赖。
- **原生入口无本地分支**：原生处理器通过环境变量取得表名、端点地址与开关，自托管差异全部由装配根注入，原生代码中不出现任何本地模式或部署判断。
- **无重复实现**：数据源契约、授权、表评审状态机、JDBC 发现与目录读取都直接调用原生实现；新增模块只做协议转换与编排。
- **独立关闭**：EP-1 至 EP-6 各有开关或独立进程，关闭后入口与引擎回到原生默认行为；两个路由组可同时启用，也可单独关闭。
- **需要修正的一处**：初稿把数据源路由组写成在适配器中再加一个分支，已按 EP-1 改为路由组协议，避免适配器随路由组数量变化。
- **装配根的修改是预期内的**：启动脚本与 `compose.yaml` 是装配位置，新增启动项与容器不违反开闭原则。

## Risks / Trade-offs

- [ExtendDB 对 sources 表与扫描任务表的查询、GSI 或条件写入支持不完整] → 实施首个任务即用原生 DAO 对两张表做读写冒烟；缺失能力在 ExtendDB 侧或本机装配侧补齐，并记录到验收记录。
- [boto3 服务级端点环境变量不被当前版本识别，或凭据绑定校验还会调用 STS 解析账号] → 启动时对 Secrets Manager 端点做一次 `GetSecretValue` 自检；绑定校验若依赖 STS，则为 STS 提供返回固定账号的兼容响应，二者都在实施首组任务中验证。
- [扫描工作进程与入口进程并发或重复分发同一任务] → 工作进程在内存中记录在途任务，扫描任务终态由工作进程按状态机语义写入（`COMPLETED`/`FAILED`），发现的行级写入带原生 `scan_run_fence` 条件；发现步骤的幂等性以验收用例"连续两次扫描结果一致"确认。
- [ExtendDB 对 DataZone 资产专表的 Scan/条件写入支持不完整] → 端点启动时建表并做一次资产读写自检；缺失能力按 ExtendDB 侧或装配侧补齐并记入验收记录。
- [原生 `-mock` 路径与真实目录并存造成混淆] → 验收用例必须使用 JDBC 数据源标识；`DATA_CATALOG_URL` 关闭时引擎回到原生默认地址，mock 路径保持可用。
- [凭据文件被误提交] → 凭据文件路径加入 `.gitignore`，仓库只保留不含凭据的示例文件；启动脚本在文件权限过宽时拒绝启动。

## Migration Plan

1. 新增组件全部通过新的启动项与开关装配，默认关闭；现有 `entry`、`engine` 命令行为不变。
2. 启用顺序：PostgreSQL 容器 → Secrets Manager 端点 → DataZone 资产端点（自建 ExtendDB 资产专表）→ ExtendDB 其余表与凭据条目 → 数据目录端点 → 扫描工作进程 → 带 `SOURCES_ROUTES=1` 的入口 → 带 `DATA_CATALOG_URL` 的引擎。
3. 回退：关闭 `SOURCES_ROUTES` 与 `DATA_CATALOG_URL` 并停止新增进程（含 DataZone 资产端点与扫描工作进程），入口与引擎回到原生默认配置；ExtendDB 中已写入的数据源记录与资产保留，不影响其他表。
