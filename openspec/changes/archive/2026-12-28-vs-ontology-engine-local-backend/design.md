# 自托管原生本体发布与部署

## Context

[VS-ONTOLOGY-01 浏览器验收](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01-acceptance-report.md)提供 ExtendDB、SeaweedFS 和 Fuseki/TDB2 的操作证据。已有 ExtendDB 验收覆盖参考登记、导入任务、幂等和相关条件写，原生版本事务及部署锁须单独验证。本 change 推荐 SeaweedFS + ExtendDB 作为自托管验收组件，客户现场标准版和 PostgreSQL 拓扑及存储替换另行适配。

原生 COA 0.4 基线为 `9318d98a`。接受提案进入 [`publish_version`](../../../../packages/ontology-engine/src/coa_ontology/versions/publish.py)，发布整数版本与不可变快照。[原生部署器](../../../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)依次执行 `stage → swap → embeddings → registry → latest → notify`，在图切换后写入 `ACTIVE`，在事件提交后记录任务完成。[原生 Smithy 契约](../../../../models/src/main/smithy/ontology-graph.smithy)通过再次部署指定历史版本实现回滚。

## Goals / Non-Goals

- 原生控制台、原生 API、发布、部署及回滚沿既有业务调用链运行。自托管扩展位于独立部署装配及外部依赖的协议边界。
- 原生版本由原生 Engine 独占写入。`coa-local-api` 及其 Release 状态使用现有独立部署与数据。存量迁移及活动状态转换超出本切片。
- 首期使用已登记的新验收 Namespace，覆盖可部署的原生提案及完整 VKG 交接。其他提案生成方式、Studio 功能及新查询策略超出本切片。

## Decisions

### 1. 原生入口与外围接入

原生控制台通过既有 Web 运行配置访问原生 Smithy HTTP 路径。原生网关由 CDK 创建为 AWS 托管的 `SpecRestApi`，并调用原生授权器和 Ontology API 代理。允许使用 AWS 托管入口的部署继续复用该网关。纯自托管验收使用现有 HTTP 入口，优先验证能否通过 COA 已支持的配置项复用原生 OpenAPI 路由、授权器和代理处理器。实测确认入口存在 API Gateway 事件或上下文转换缺口时，才增加外围适配器，可与现有入口或处理器运行装配同进程部署。独立网关服务由实际部署拓扑决定。 [原生 API CDK 装配](../../../../infra/lib/stacks/services/api-stack.ts#L598) · [原生代理处理器](../../../../packages/ontology-engine/src/coa_ontology/api_proxy_handler.py#L405)

在两类部署中均保留原生 Cedar 策略、Action 映射、受信 Namespace 与主体传递、请求校验和审计。验证 Keycloak/OIDC 配置与控制台实际发送的令牌是否满足原生授权入口，记录配置缺口。Engine 仅接受经过原生授权链的可信代理流量。

首期原生操作包括提案接受及进度读取、版本列表和详情、指定版本部署与任务轮询，以及控制台打开这些页面所需的读取。按原生契约验证授权处置、回执、冲突与幂等行为，部署提交结果不明时通过原生记录确认。`coa-local-api`、`/local-model` 与其客户端保持现有实现和部署方式。验收原生路径时独立启动所需组件，确认 `coa-local-api` 未运行也能完成全流程。

原生文件及默认启动路径以基线为准。扩展与 Engine 经现有 HTTP 契约交接，Engine 经配置端点访问兼容服务。原生进程使用现有 `opensearch_neptune` 配置，遵循部署入口的后端限制。兼容组件承接的是服务协议，Engine 的原生工厂、发布和部署调用点保持零差异。

#### UML 部署图

```mermaid
flowchart LR
    UI["«原生复用»<br/>COA 0.4 控制台"]

    subgraph HOST["«node» 自托管部署"]
        ID["«部署配置»<br/>Keycloak / OIDC"]
        HTTP["«部署配置 / 按需协议适配»<br/>现有 HTTP 入口"]
        AUTH["«原生复用»<br/>原生授权器与 API 代理"]
        OE["«原生复用»<br/>COA 0.4 Ontology Engine"]
        DB[("«部署配置» DynamoDB 兼容端点<br/>推荐 ExtendDB（实际拓扑见验收报告）")]
        S3[("«部署配置» S3 兼容存储<br/>推荐 SeaweedFS，现场替换另行适配")]

        subgraph RDF["«部署配置 / 按需协议适配» Fuseki · 单实例"]
            TDB[("单个持久化 TDB2 数据集<br/>候选命名图与在线命名图")]
        end

        VEC["«部署配置 / 按需协议适配»<br/>OpenSearch 与嵌入服务"]
        EVT["«按需协议适配»<br/>PutEvents 兼容端点"]
        RELOAD["«新增组件»<br/>K8s VKG 重载消费者"]
        VKG["«原生复用»<br/>VKG"]
    end

    UI -->|OIDC 登录| ID
    UI -->|原生 Smithy HTTP 契约| HTTP
    HTTP -->|原生事件与授权上下文| AUTH
    AUTH -->|OIDC 颁发者与 JWKS| ID
    AUTH -->|角色、域与授权数据| DB
    AUTH -->|受信 Namespace 与主体| OE
    OE -->|原生版本事务与部署锁| DB
    OE -->|S3 API| S3
    OE -->|SPARQL / GSP| TDB
    OE -->|索引与嵌入调用| VEC
    OE -->|PutEvents| EVT
    EVT -->|ontology.deployed| RELOAD
    RELOAD -->|按 Namespace 重载| VKG
    VKG -->|读取 latest/| S3
```

### 2. 每个 Namespace 的生命周期状态归属

| 状态 | 权威写入方与存储 | 读取和边界 |
| --- | --- | --- |
| Namespace、主体、角色和授权 | 原生控制面及其兼容后端，按原生表结构和主体约定初始化 | 独立配置身份和授权数据，授权入口和原生控制台的 Namespace 读取使用同一数据来源 |
| 原生提案、整数版本、版本状态、部署任务、锁和 `ACTIVE` | 原生 Engine 写入 DynamoDB 兼容存储，保留原生表结构、事务和条件写 | 原生控制台从原生 API 读取版本和部署 ID |
| 原生不可变快照和可变 `latest/` | 原生发布器写版本快照和 manifest，原生部署器同步 `latest/`，均使用原生 S3 键布局 | 读端核对 manifest、摘要及 VKG 制品。仅发布新版本时 `latest/` 仍对应活动版本 |
| 原生候选图、在线 RDF、向量索引及 VKG 实例 | Engine 经兼容服务在同一个持久化 TDB2 数据集中装载候选命名图和更新在线命名图，同时按原生流程更新向量。事件消费者按 Namespace 重载 VKG | 候选图位于原生在线读者枚举范围外。在线读面与 `latest/`、VKG 的最终一致性需单独核对 |
| 已有自托管修订、多图 Release、活动指针和槽位 | 已验收的自托管服务写入 `control.sqlite3`、自托管制品目录及槽注册表 | `/local-model`、自托管部署 CLI 和对应发现读取原有 Namespace 的状态 |

首期在独立装配中登记新的验收 Namespace。原生装配使用自身的 Namespace 登记、授权表、制品桶和单个 TDB2 数据集，已有 `coa-local-api` 的部署及数据归属沿用现状。配置和服务身份限制每条路径只能使用各自的资源，防止写入另一套生命周期的状态。停止原生自托管装配时保留其持久数据供再次启用时读回。

### 3. 专属云服务的替换边界

先使用 COA 已支持的配置项接入候选服务，再用原生调用验证协议兼容性。实测确认存在协议缺口时，才在 Engine 进程外增加适配器。发布前须记录每项操作的端点、组件版本、配置、预期语义和实测结果。依赖缺失或无法满足必要语义时阻止就绪或受理，故障期间保持原生任务的失败和重试语义。

| 依赖边界 | 外围方案及必须验证的契约 |
| --- | --- |
| Cognito、API Gateway 与原生授权入口 | 托管入口适用时复用原生 API Gateway。纯自托管使用 Keycloak/OIDC，在现有 HTTP 入口复用原生路由、授权和代理，按需补齐事件与上下文契约。逐项核对路径、动作、域参数、响应和受信主体。每个请求重新判权，写操作要求目标域处于 ACTIVE。身份或授权读取失败时，入口在转发业务请求前拒绝或返回不可用 |
| DynamoDB、STS 和服务凭据 | 推荐自托管 ExtendDB，实际镜像与拓扑以验收记录为准。通过原生 AWS SDK 核对版本登记、事务结果与部署锁。显式配置端点、桶、区域和外围服务凭据，验证流程无云端 STS、IMDS 或 AWS 端点访问 |
| S3 | 推荐自托管 SeaweedFS，客户存储适配另行进行。原生 Engine 与 VKG 使用同一桶及原生键布局。两种环境均实测原生版本快照、预签名下载、`latest/` 同步与 VKG 读回，证据分别记录 |
| Neptune DB | 采用一个 Fuseki 实例和一个持久化 TDB2 数据集。通过部署配置和必要的外围协议适配，覆盖 `NeptuneDBGraphStore` 与部署器直调的 SPARQL/GSP 操作。原生部署器按部署 ID 写候选命名图，校验后在同一数据集内执行一次 SPARQL `MOVE`，再按原顺序写 `ACTIVE`。实测在线图读者对切换前后各自读到完整图，验证切换标记、错误响应的事务回滚、超时后读回及失败时的原生重试。历史版本保存在原生快照，回滚时由原生部署器重新装载候选图 |
| OpenSearch Serverless 与 Bedrock | 验证自托管 OpenSearch 的索引、批量写入、删除和可搜索性，以及开源嵌入模型经兼容端点返回的请求、响应与维度。盘点本切片实际经过的其他 Bedrock 调用，并逐项记录兼容结果和启用前置条件 |
| EventBridge、重载 Lambda 和 VKG | 以外围兼容端点接收原生 `PutEvents`，保留 `ontology.deployed` 的 Namespace、版本、部署 ID、桶和前缀及失败响应。消费者按 Namespace 处理重复或迟到事件，通过当前原生部署记录与 `latest/` 复核目标，再重载或滚动更新 VKG。以 VKG 健康或翻译响应中的 `ontologyVersion` 确认加载结果 |

#### 推荐组件与自托管验收边界

本 change 推荐 SeaweedFS 和 ExtendDB，使用原生客户端、既有端点配置及原生键布局进行自托管验收。SeaweedFS 的对象操作与原生 VKG 读取见任务 2.2、5.1–5.3；ExtendDB 的版本登记、并发、事务取消原因、锁竞争和接管见任务 2.1、2.6，重启读回见 4.2。记录实际产品、版本、镜像与存储拓扑，不将开发镜像的结果外推为标准版 + 独立 PostgreSQL 已验收。

本轮 SeaweedFS 4.59 使用演示鉴权配置，真实 VKG 的角色是制品读取者，但这不证明其凭据已被存储端限制为只读。服务身份权限、越权拒绝、审计、TLS 和浏览器代理等没有实测证据的能力均保持未验证。

客户现场的 DNS、TLS、代理、准入组件替换、账号权限、审计、浏览器下载/直传、标准版 ExtendDB 接入客户 PostgreSQL、回执丢失及故障恢复转入 [现场适配独立跟踪](customer-site-adaptation.md)，不作为本 change 完成前置。现场复用本轮原生客户端和验收流程，结论单独记录。必要协议缺口须以实测请求及响应证明，外围适配必须保持原生事务原子性和错误语义；不得以逐条写入替代事务。

#### 扩展类型与新增类

| 类型 | 本切片的职责和位置 |
| --- | --- |
| 原生复用 | 原生控制台、Smithy 路由、授权与代理处理器、发布与部署函数、图和向量客户端、VKG，按原有入口运行 |
| 部署配置 | 仅使用 COA 已支持的配置项，将现有 HTTP 入口、OIDC 和服务端点接入自托管装配，并绑定对应的表、桶、服务身份和单个 TDB2 数据集。无新增类 |
| 按需协议适配 | 实测确认 COA 已支持的配置项与现成兼容服务仍无法满足具体原生操作时，才在 Engine 进程外增加适配器，补齐请求、响应或失败语义 |
| 新增组件 | K8s VKG 重载接入消费原生部署事件，按 Namespace 验证目标版本并触发重载。原生 AWS 路径由其 ECS 重载 Lambda 处理。[原生事件接线](../../../../infra/lib/stacks/services/vkg-stack.ts#L580) |

**条件新增**表示先用 COA 已支持的配置和现有兼容组件验证原生调用。只有实测发现必需操作的请求、响应或失败语义仍存在缺口时，才新增对应的外围适配类。配置验证通过时，该类无需实现。

**计划新增职责**表示自托管链路需要这项能力。K8s 侧需要消费原生部署事件、核对目标版本并重载 VKG。已有组件能完成这些行为时直接复用，缺少实现时才新增候选类 `KubernetesVkgReloadConsumer`。COA 0.4 原生源码以 `9318d98a` 为准，所有新增类均位于自托管外围。

| 类 | 类型 | 职责与新增条件 |
| --- | --- | --- |
| `ApiGatewayEventAdapter` | 条件新增 · HTTP 协议适配 | 当现有入口无法提供原生事件契约时，转换 HTTP 请求、授权上下文和代理响应，调用原生授权与代理处理器 |
| `NeptuneProtocolAdapter` | 条件新增 · RDF 协议适配 | 实测确认路径、请求体或响应存在必要缺口时，补齐下表中的 SPARQL 查询、SPARQL Update 或 GSP 操作。由 TDB2 执行 `MOVE`，原生部署器控制切换时机 |
| `OpenSearchProtocolAdapter` | 条件新增 · 向量协议适配 | 当配置无法复用原生向量客户端时，补齐其实际使用的索引、批量写入和可搜索性契约 |
| `BedrockRuntimeAdapter` | 条件新增 · 模型协议适配 | 当开源模型服务未提供对应接口时，适配发布部署实际使用的模型调用，保留原生请求、响应与维度约定 |
| `EventBridgePutEventsAdapter` | 条件新增 · 事件协议适配 | 当现成事件端点未实现原生 `PutEvents` 契约时，接收、投递事件并映射受理或失败结果 |
| `KubernetesVkgReloadConsumer` | 计划新增职责 · 事件消费者 | 消费 `ontology.deployed`，核对原生部署记录及 `latest/`，按 Namespace 重载 VKG，处理重复和迟到事件。已有组件满足这些行为时直接装配 |

#### SPARQL 与 GSP 路径示例

SPARQL 查询用于读取 RDF，SPARQL Update 用于更新数据集内的图。GSP（Graph Store Protocol）通过 HTTP 读取或写入一张 RDF 图。下表以数据集名 `coa` 为例，`<编码后的图 IRI>` 表示实际命名图的 URL 编码值。Fuseki 目标路径取决于现场的数据集和端点配置。

| 操作 | COA 0.4 HTTP 请求 | Fuseki 路径示例与验收 |
| --- | --- | --- |
| SPARQL 查询 | `POST /sparql`，表单字段 `query` | `POST /coa/query`，核对 `SELECT` 或 `ASK` 的 SPARQL JSON 响应 |
| SPARQL Update | `POST /sparql`，表单字段 `update`，原生部署器通过此请求发送 `MOVE` | `POST /coa/update` 是需为部署身份单独配置并实测的示例路径。验证同一 TDB2 数据集内的 `MOVE` 及失败后读回 |
| GSP 写图 | `POST /sparql/gsp/?graph=<编码后的图 IRI>`，请求体为 `text/turtle` | `POST /coa/data?graph=<编码后的图 IRI>`，验证原生 POST 写入语义、图名、内容类型和状态码 |
| GSP 读图 | `GET /sparql/gsp/?graph=<编码后的图 IRI>`，请求 Turtle | `GET /coa/get?graph=<编码后的图 IRI>`，验证读回内容，并区分图不存在、权限拒绝与后端故障 |

仓库既有 Fuseki 配置可作为 `/coa/query`、`/coa/data` 和 `/coa/get` 的路径参考。上述映射属于本切片的待验证方案。先用部署配置核对能否接通，证实有缺口后才做外围转换。适配器须保留请求方法、图 IRI、失败语义和单数据集 `MOVE` 的原子性。 [原生 SPARQL 调用](../../../../packages/ontology-engine/src/coa_ontology/stores/neptune_db_graph.py#L238) · [原生 GSP 调用](../../../../packages/ontology-engine/src/coa_ontology/stores/neptune_db_graph.py#L314) · [Fuseki 端点配置](../../../../deploy/macos/vs-onto01/fuseki/coa-deploy.ttl#L27)

#### UML 类图 · 外围适配与新增类

图例：蓝色 `native` 表示 COA 原生复用；橙色 `optionalAdapter` 表示只有实测确认协议缺口后才新增；绿色 `plannedConsumer` 表示计划交付该职责，优先复用现有组件；灰色 `eventContract` 表示既有 `ontology.deployed` 消息结构。虚线表示跨协议依赖。颜色直接对应下方类框填充色。

```mermaid
classDiagram
    class NeptuneDBGraphStore {
        <<native>>
    }
    class OpenSearchVectorStore {
        <<native>>
    }
    class BedrockEmbeddingClient {
        <<native>>
    }
    class ApiGatewayEventAdapter {
        <<optionalAdapter>>
    }
    class NeptuneProtocolAdapter {
        <<optionalAdapter>>
    }
    class OpenSearchProtocolAdapter {
        <<optionalAdapter>>
    }
    class BedrockRuntimeAdapter {
        <<optionalAdapter>>
    }
    class EventBridgePutEventsAdapter {
        <<optionalAdapter>>
    }
    class KubernetesVkgReloadConsumer {
        <<plannedConsumer>>
    }
    class OntologyDeployedEvent {
        <<eventContract>>
    }

    note for ApiGatewayEventAdapter "仅在入口事件契约缺口实测后新增"
    note for NeptuneProtocolAdapter "SPARQL/GSP 请求方法与 Fuseki 路径见上方路径示例表"
    note for KubernetesVkgReloadConsumer "计划职责；优先复用现有组件"
    NeptuneDBGraphStore ..> NeptuneProtocolAdapter : 仅在缺口实测后
    OpenSearchVectorStore ..> OpenSearchProtocolAdapter : 仅在缺口实测后
    BedrockEmbeddingClient ..> BedrockRuntimeAdapter : 仅在缺口实测后
    EventBridgePutEventsAdapter ..> OntologyDeployedEvent : 发送既有结构
    KubernetesVkgReloadConsumer ..> OntologyDeployedEvent : 消费既有结构

    style NeptuneDBGraphStore fill:#DBEAFE,stroke:#2563EB,color:#172554
    style OpenSearchVectorStore fill:#DBEAFE,stroke:#2563EB,color:#172554
    style BedrockEmbeddingClient fill:#DBEAFE,stroke:#2563EB,color:#172554
    style ApiGatewayEventAdapter fill:#FEF3C7,stroke:#B45309,color:#451A03
    style NeptuneProtocolAdapter fill:#FEF3C7,stroke:#B45309,color:#451A03
    style OpenSearchProtocolAdapter fill:#FEF3C7,stroke:#B45309,color:#451A03
    style BedrockRuntimeAdapter fill:#FEF3C7,stroke:#B45309,color:#451A03
    style EventBridgePutEventsAdapter fill:#FEF3C7,stroke:#B45309,color:#451A03
    style KubernetesVkgReloadConsumer fill:#DCFCE7,stroke:#15803D,color:#052E16
    style OntologyDeployedEvent fill:#F3F4F6,stroke:#6B7280,color:#111827
```

`ApiGatewayEventAdapter` 对接的是原生授权与代理的 `handler` 函数。`EventBridgePutEventsAdapter` 的调用端是原生 `emit_ontology_deployed` 函数，消费者经事件传输接收消息。 [原生授权处理器](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L963) · [原生代理处理器](../../../../packages/ontology-engine/src/coa_ontology/api_proxy_handler.py#L405) · [原生事件发布函数](../../../../packages/ontology-engine/src/coa_ontology/versions/deploy.py#L769)

### 4. 验收与恢复

本 change 在 SeaweedFS + ExtendDB 自托管组合上执行 A→B→A 验收；客户现场组合另按独立跟踪清单执行。每轮使用同一 Namespace、同一本体的两个可部署整数版本，A 与 B 各有可区分的 RDF 声明和 VKG 映射结果。经原生控制台执行，记录数据库和对象存储的端点及版本、表和桶、API 请求、提案与版本号、部署 ID、原生部署阶段、锁归属、制品摘要、事件及读端结果。记录整个流程使用的唯一 TDB2 数据集、在线命名图和各次部署的候选命名图。

在原生提案确认对话框取消勾选立即部署，确认发出 `deploy: false`，再从原生 Versions 页面选择要部署的版本。此交互已有[原生控制台测试](../../../../packages/web-app/src/pages/ontology/induce/ProposalDetail.deploy.test.tsx)。

#### UML 时序图 · A→B→A

```mermaid
sequenceDiagram
    actor User as 操作员
    participant API as 原生控制台 / 授权 API
    participant OE as 原生 Ontology Engine
    participant DB as DynamoDB 兼容端点
    participant S3 as S3 兼容存储
    participant RDF as 单个 Fuseki / TDB2 数据集
    participant Event as 事件端点 / 重载消费者
    participant VKG as VKG

    User->>API: 接受提案 A，取消立即部署
    API->>OE: AcceptProposal，deploy: false
    OE->>S3: 写入 A 的不可变快照与 manifest
    OE->>DB: 将 A 标记为 PUBLISHED

    loop 按顺序部署 A、部署 B、重新部署 A
        opt 进入部署 B 之前
            User->>API: 接受提案 B，取消立即部署
            API->>OE: AcceptProposal，deploy: false
            OE->>S3: 写入 B 的不可变快照与 manifest
            OE->>DB: 将 B 标记为 PUBLISHED
            Note over DB,VKG: 仅发布 B 时，ACTIVE、在线图、latest/ 和 VKG 均保持 A
        end
        User->>API: 在 Versions 选择本次部署的版本
        API->>OE: DeployOntologyVersion
        OE->>DB: 获取部署锁并登记任务
        OE-->>API: 202，返回 deploymentId
        OE->>S3: 读取并校验目标版本快照
        OE->>RDF: stage · 装载并校验候选命名图
        OE->>RDF: swap · MOVE 候选图到在线图
        OE->>DB: 更新 ACTIVE
        Note over OE: embeddings · 生成并替换向量索引
        OE->>DB: registry · 更新本体登记与 Namespace 元数据
        OE->>S3: latest · 同步目标版本制品
        OE->>Event: notify · PutEvents，提交 ontology.deployed
        Event-->>OE: 事件已受理
        par 原生任务完成
            OE->>DB: 记录 DEPLOYED 并释放部署锁
            API->>OE: GetOntologyDeployment，轮询任务
            OE-->>API: DEPLOYED，partial=false
        and VKG 重载
            Event->>DB: 核对原生活动版本和部署记录
            Event->>S3: 核对 latest/ 对应版本
            Event->>VKG: 重载目标 Namespace
            VKG->>S3: 读取 latest/ 制品
        end
        Note over API,VKG: 验收同时核对任务、在线图、latest/ 与 VKG 实际版本
    end
```

| 操作 | 验收结果 |
| --- | --- |
| 接受提案并部署 A | 用 `AcceptProposal` 的 `deploy: false` 先发布，再显式提交 `DeployOntologyVersion`。原生任务达到 `DEPLOYED` 且 `partial=false`。API 的 `activeVersion`、在线 RDF、`latest/` 和 VKG 读端均对应 A |
| 接受第二个提案，仅发布 B | 显式传入 `deploy: false`，覆盖原生默认立即部署的行为。B 可从原生版本 API 及快照读回。活动版本、在线 RDF、`latest/`、VKG 读端仍为 A，未产生 B 的部署事件 |
| 提交 B 的原生部署 | 获得新的 `deploymentId`。轮询完成并确认 VKG 重载收敛后，各读面统一为 B，B 的区别内容可读 |
| 将已发布的 A 再次提交至原生部署入口 | 返回新部署任务并经过原生校验、锁和全套步骤。收敛后各读面恢复 A，B 的区别内容不再出现在读端。A、B 历史快照和摘要保持可读 |
| 重建服务 | 保留持久化后端和原生制品，无需重发提案或导入。读回 A 及其最新部署记录，仍可分别读取 A、B 快照 |

区分原生任务完成与 VKG 就绪。原生 `ACTIVE` 在 swap 阶段就可能变更。swap 前失败应保留先前在线状态。swap 后失败应呈现原生 `partial` 或失败阶段并按原生恢复流程处置，禁止把部分成功或读端版本不一致计为验收成功。验证重载失败、迟到事件及重试收敛。

## Risks / Trade-offs

- 已通过单机自托管验收的组件只证明对应操作。原生部署事务、单数据集的 `MOVE`、向量可搜索和 VKG 读回各自需要真实后端证据。
- 单数据集的候选和在线图共享存储与写资源。用并发读验证候选隔离和 `MOVE` 的可见性，并以原生锁与条件写验证并发部署。若外围服务无法提供原生操作语义，记录阻断。
- K8s 通过独立装配提供原生入口、私有 Engine、外围服务和持久化。关闭该装配后，检查默认原生启动、契约和身份授权回归，另复验现有 `coa-local-api` 的 `/local-model` 路径。

## 原生 VKG 自托管补验（2026-12-28）

使用原生 `packages/vkg/Dockerfile` 构建基础镜像，原生入口经 `AWS_ENDPOINT_URL_S3` 从 SeaweedFS 读取固定 Namespace 的 `latest/` 制品。独立 `Dockerfile.vkg` 增加外围进程管理入口 `vkg_runtime.py`，重启原生 entrypoint 与 Ontop 进程组，并代理原生 `/health` 与 `/sparql/translate`。重载成功同时要求原生功能健康与事件版本一致。每实例只服务一个配置的 Namespace，其他域的重载和翻译返回 409。关闭该装配后原生镜像入口保持不变。

原生部署器先完成 `latest`、发送事件，随后提交 `DEPLOYED`。消费者的 HTTP 入口先接收事件，再由后台等待原生记录提交，之后串行核对最新部署并重载。失败不写入成功去重表，允许事件重试。此单机演示消费者使用内存队列与去重表，进程中断后需重放事件；持久事件总线和集群高可用不在本轮范围。原生源文件与默认 AWS 装配不变。

本轮由用户指定 SeaweedFS 作为自托管对象存储，验证真实 VKG，不以该结果替代客户现场证书、代理、身份及审计验收。

## 范围调整（2026-12-28）

用户明确将 SeaweedFS 和 ExtendDB 作为推荐自托管验收组件，客户现场环境适配另行进行。此前文档中的政务现场拓扑属于部署建议与后续适配范围，不构成本 change 的当前完成条件；以本节及独立跟踪清单为准。
