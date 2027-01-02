# 权限体系开发规划

**后续身份平台决策**　本文记录已实施的 Keycloak 本机验收基线。自托管目标部署已确定以 Casdoor 为默认身份平台，Keycloak 为可选项。新的登录与 Studio 账号复用边界见[架构设计](coa-studio-identity-authorization.md)。下文 Keycloak 相关切片与验收描述保留其历史实施含义。

**决策**　方案 C（混合本地化）优先使用 **ExtendDB** 承接原生 DynamoDB API，**DynamoDB Local 只用于 VS-POC-01 对照**。两端的 COA v0.4.0 兼容性已由 VS-POC-01 完成对照验证，结论见[兼容性报告](../related/local-engine-backend/vs-poc-01-compatibility-report.md)与[主规格](../../../../openspec/specs/local-authorization-compatibility/spec.md)。设计基于[原生权限体系](coa-native-authorization.md)与 VS01 本地本体发现流程，各切片独立维护接口和验收用例。

## 本地权限架构

本地 API 适配层承接原生 REST 契约，按操作调用经验证可复用的 Handler。Web 和 HTTP MCP 使用 Keycloak，受控 stdio 使用测试身份。`AuthorizationService` 只负责衔接身份、动作和目标域，优先让原生 DAO、角色解析器及策略加载器通过配置的 DynamoDB 兼容端点读取权限数据，再由原生 Cedar 判权。

**选型与边界**　[ExtendDB](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.html) 采用 Apache 2.0 许可证，兼容 DynamoDB API，可在保留原生 DAO 的同时使用开源本地存储。[开发镜像](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ExtendDB.html)限本机开发与 CI。受[独立许可](https://aws.amazon.com/dynamodb/dynamodblocallicense/)约束的 DynamoDB Local 仅供对照，不随默认环境部署。生产部署另行评估。

**先验证再决定实现范围**　[VS-POC-01](../implementation/slices/vs-poc-01.md) 已先在 ExtendDB 上运行，再用同一套夹具在 DynamoDB Local 上独立复测。每轮只配置一个端点，所有读写及初始化均指向该端点。禁止双写、失败后切换后端或回退到 AWS。两端分别记录协议兼容性和原生授权行为，对照结果只用于定位差异。

ExtendDB 已通过相应用例，VS-AUTH-01 复用原生授权链，省去自建 SQLite 授权表、独立角色解析器和运行时文件策略加载器。后续切片共用经验证的 ExtendDB 端点。报告标为“需外围适配”的路径按第 5 节处理，未通过的读写能力按路径暂停，完成适配并复测后再接入。

**开闭原则**　保留原生 COA 框架、默认启动路径、公开契约和 Cedar 策略。依次尝试端点配置、协议兼容服务、已有依赖注入接口和外围适配器。只有已证实无法复用的操作才单独实现。原生实现无需感知本地运行模式。

**两图共用图例**　相对 [COA v0.4.0](https://github.com/aws/context-ontology-accelerator/tree/v0.4.0)，🟢 **新增** 本地组件，🟠 **扩展适配** 配置或接入方式，🔵 **直接复用** 原有实现或契约。🟣 **待验证复用** 表示需由后续切片按接口继续验证的原生模块，灰色仅标识 AWS 部署资源。实线箭头表示调用，虚线箭头表示生成或配置关系。

```mermaid
flowchart TB
    subgraph Clients["访问入口"]
        CONFIG["runtime-config.json"]
        WEB["COA Web Console"]
        CLIENT["TypeScript API Client"]
        CONFIG -.-> WEB
        WEB --> CLIENT
        HTTP["HTTP MCP Client"]
        STDIO["stdio MCP Client"]
        CLI["本地管理 CLI"]
    end

    subgraph Entry["服务入口"]
        API["Local API Adapter"]
        HMCP["HTTP MCP Server"]
        SMCP["stdio MCP Server"]
    end

    CLIENT --> API
    HTTP --> HMCP
    STDIO --> SMCP

    subgraph Identity["统一身份层"]
        OIDC["OIDC Identity Provider<br/>Keycloak"]
        LOCAL["Local Identity Provider"]
        PRINCIPAL["PrincipalIdentity"]
    end

    API --> OIDC
    HMCP --> OIDC
    SMCP --> LOCAL
    CLI --> LOCAL

    OIDC --> PRINCIPAL
    LOCAL --> PRINCIPAL

    subgraph Auth["统一权限后端"]
        AUTH["AuthorizationService"]
        ROLE["原生 Role Resolver"]
        POLICY["原生 Policy Loader"]
        CEDAR["原生 Cedar Evaluator"]
        SEED["原生 Cedar Policies"]
        AUTH --> ROLE
        AUTH --> POLICY
        AUTH --> CEDAR
    end

    PRINCIPAL --> AUTH
    AUTH -->|ALLOW| BUSINESS

    subgraph BUSINESS["业务服务"]
        GR["原生 Grants Service"]
        NS["Namespace Service"]
        ONT["Ontology Service"]
        SCHEMA["Schema Discovery"]
        QUERY["Query Service"]
    end

    subgraph Control["本地控制面存储"]
        ROLE --> DAO["原生 DynamoDBDAO"]
        POLICY --> DAO
        GR --> DDB
        NS --> DDB
        DAO --> DDB["DynamoDB API<br/>每轮只选一个端点"]
        DDB --> EXT[("ExtendDB<br/>首选")]
        DDB --> REF[("DynamoDB Local<br/>仅 POC 对照")]
        SEED -.->|初始化 Roles| DDB
    end
    NS -.->|登记域键| DB[("SQLite<br/>LocalControl")]
    SCHEMA --> DB
    ONT --> DB
    SCHEMA --> JENA[("Fuseki")]
    ONT --> JENA
    ONT --> OBJ[("S3 兼容存储")]
    QUERY --> NEO[("Neo4j")]

    classDef added fill:#0C4637,stroke:#43D59A,color:#DEFFF1,stroke-width:2px
    classDef extended fill:#523408,stroke:#FFB649,color:#FFF0CC,stroke-width:2px,stroke-dasharray:6 3
    classDef unchanged fill:#082F55,stroke:#569CD8,color:#D7ECFF,stroke-width:1px
    classDef candidate fill:#432D62,stroke:#C69BFF,color:#F7EDFF,stroke-width:2px,stroke-dasharray:3 3
    class CLI,API,SMCP,LOCAL,PRINCIPAL,AUTH,EXT,REF,DB,JENA,OBJ,NEO added
    class CONFIG,HMCP,OIDC,NS,ONT,SCHEMA,QUERY,DDB extended
    class ROLE,POLICY,DAO,GR candidate
    class WEB,CLIENT,HTTP,STDIO,CEDAR,SEED unchanged
```

| 标记 | 组件与改动范围 |
|---|---|
| 🟢 新增 · 粗实线 | [新增模块](#新增模块清单与必要性)补齐本地运行所需的入口、身份契约、授权编排和存储。以 v0.4.0 为比较基线，已有 VS01 能力优先复用。 |
| 🟠 扩展适配 · 虚线 | [扩展模块](#各模块的扩展方式)沿用原生业务语义，通过配置、独立入口或适配器接入本地能力。 |
| 🟣 待验证复用 · 短虚线 | DAO、Role Resolver 和 Policy Loader 已由 VS-POC-01 实测通过。Grants Service 表示原生授权读写处理器，按后续接口逐一验证。 |
| 🔵 直接复用 · 细实线 | COA Web Console 和生成的 TypeScript API Client 复用原生代码。HTTP 和 stdio 客户端沿用标准 MCP 协议，按环境指定连接目标。原版 stdio 客户端通过 [MCP Proxy](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-proxy/README.md) 转发至 HTTP 服务，图中改连本地 stdio 服务。Cedar 求值器与内置策略原样复用。 |

两图中橙色的 DynamoDB API 节点表示 SDK 端点配置，不增加网关或代理进程。两条出线代表互斥的运行配置。图中的 ALLOW 只对本次调用的动作和资源生效。总图展开了判权时的 DAO 读取路径，业务服务到存储的连线仅标明数据归属。Web 入口的具体复用边界见[本地 API 适配层](#本地-api-适配层)，各组件的交付顺序见第 2 节。

### 权限与模型数据的归属

| 权威来源 | 负责的数据 | 一致性边界 |
|---|---|---|
| Keycloak 或受控测试配置 | 身份、有效组及可信主体属性 | 请求不能自选角色。组成员变更与角色授权撤销分别验证，旧令牌中的组可能需要重新解析 |
| DynamoDB 兼容服务（首选 ExtendDB） | 控制面 Namespace 的公开 UUID、元数据、状态、Owner 授权，`Roles` 与 `ResourceRoleMappings` | 控制面分配 UUID，保存授权和内置策略。原生授权表结构见 [v0.4.0 CDK](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/infra/lib/stacks/foundation/authnz-stack.ts#L59) |
| SQLite / LocalControl | 公开 UUID 与内部域键的映射、本体修订、发布清单和活动部署指针 | 只管理模型运行时状态，与 ExtendDB 内部的 SQLite 文件、卷和事务隔离。沿用 VS01 已登记的 UUID，接入控制面时先核对映射冲突 |
| S3 兼容存储、Fuseki、Neo4j | 分别存放上传对象、已部署 RDF 图、业务实例 | 对象键、图名和连接参数由服务端按获准 UUID 解析。仅在具体切片需要时启动 |

**创建和恢复。** VS-CONSOLE-02 拟按 `clientToken` 和请求内容登记创建意图，在选定的控制面存储中预留唯一名称和 UUID。先幂等登记 SQLite 域键，核对成功后以 DynamoDB 事务同时写入域内角色副本和 Owner 授权、激活空间并记录幂等结果。仅完成激活的空间可对用户开放。中断后按原 UUID 重试，遇到已有映射冲突则暂停并报告，禁止覆盖。VS-POC-01 先验证条件更新和事务原子性，VS-CONSOLE-02 再验证完整的创建流程与跨库恢复。

### 本地 API 适配层

**AWS 与本地共用原生 Smithy 模型和同一套 REST 契约。** 控制台通过运行时配置 `apiEndpoint` 选择部署目标。AWS 部署继续使用 API Gateway，本地部署由新增的 `Local API Adapter` 承接已支持的操作。FastAPI 是候选 HTTP 框架，接口定义以原生生成物为准。

v0.4.0 的[生成脚本](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/scripts/smithy-generate.sh#L60)分别生成 TypeScript 客户端、控制面和数据层的 OpenAPI 规范。[原生 CDK](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/infra/lib/stacks/services/api-stack.ts#L357)按路径和方法合并两份规范，随后注入 Lambda 集成、调用权限和授权器配置。本地适配器读取注入前的契约，按操作绑定本地实现。

下图沿用总图的节点名称和配色，以创建 Namespace 为例展开 Web 路径。两种环境共用蓝色的控制台和客户端，橙色的 `runtime-config.json` 选择目标端点。绿色的 `Local API Adapter` 负责路由，授权适配器负责发起判权，只有 `AuthorizationService` 返回 ALLOW 才进入 Handler 适配器。

```mermaid
flowchart TB
    subgraph Shared["Web 入口与共享契约"]
        CONFIG["runtime-config.json"]
        WEB["COA Web Console"]
        CLIENT["TypeScript API Client"]
        MODEL["Smithy 模型"]
        SPEC["控制面与数据层 OpenAPI"]
        CONFIG -.-> WEB
        WEB --> CLIENT
        MODEL -.-> CLIENT
        MODEL -.-> SPEC
    end

    subgraph Cloud["AWS 部署"]
        GW["AWS API Gateway"]
        LA["Lambda Authorizer"]
        LH["Lambda Handler"]
        CLOUDSVC["原生服务与 AWS 依赖"]
        GW --> LA
        LA -->|允许后由网关调用| LH
        LH --> CLOUDSVC
    end

    subgraph Local["本地部署"]
        API["Local API Adapter"]
        CHECK["授权适配器"]
        OIDC["OIDC Identity Provider<br/>Keycloak"]
        PRINCIPAL["PrincipalIdentity"]
        AUTH["AuthorizationService"]
        DISPATCH["Handler 适配器"]
        NS["Namespace Service"]
        STORE["本地创建协调器"]
        DB[("SQLite<br/>LocalControl")]
        DDB["DynamoDB API<br/>每轮只选一个端点"]
        DDB --> EXT[("ExtendDB<br/>首选")]
        DDB --> REF[("DynamoDB Local<br/>仅 POC 对照")]
        DAO["原生 DynamoDBDAO"]
        ROLE["原生 Role Resolver"]
        POLICY["原生 Policy Loader"]
        API -->|路由匹配| CHECK
        CHECK --> OIDC
        OIDC --> PRINCIPAL
        PRINCIPAL --> AUTH
        AUTH -->|ALLOW| DISPATCH
        DISPATCH --> NS
        NS --> STORE
        STORE --> DB
        STORE -->|预留与激活| DDB
        AUTH --> ROLE
        AUTH --> POLICY
        ROLE --> DAO
        POLICY --> DAO
        DAO --> DDB
    end

    CLIENT -->|AWS 端点| GW
    CLIENT -->|本地端点| API
    SPEC -.->|CDK 绑定| GW
    SPEC -.->|按操作绑定| API
    subgraph Cedar["原生授权能力"]
        CEDAR["原生 Cedar Evaluator"]
        SEED["原生 Cedar Policies"]
    end
    SEED -.->|初始化 Roles| DDB
    AUTH --> CEDAR
    LA --> CEDAR

    classDef added fill:#0C4637,stroke:#43D59A,color:#DEFFF1,stroke-width:2px
    classDef extended fill:#523408,stroke:#FFB649,color:#FFF0CC,stroke-width:2px,stroke-dasharray:6 3
    classDef unchanged fill:#082F55,stroke:#569CD8,color:#D7ECFF,stroke-width:1px
    classDef cloud fill:#303844,stroke:#9BAABB,color:#F1F5F9,stroke-width:1px
    classDef candidate fill:#432D62,stroke:#C69BFF,color:#F7EDFF,stroke-width:2px,stroke-dasharray:3 3
    class API,CHECK,PRINCIPAL,AUTH,DISPATCH,STORE,DB,EXT,REF added
    class ROLE,POLICY,DAO candidate
    class CONFIG,OIDC,NS,DDB extended
    class WEB,CLIENT,MODEL,SPEC,CEDAR,SEED unchanged
    class GW,LA,LH,CLOUDSVC cloud
```

两端分别执行原生 Cedar。图中策略文件用于初始化，运行时由 Policy Loader 从 Roles 表加载。本地创建协调器处理 控制面存储与 SQLite / LocalControl 的登记顺序和重试。路由、授权和 Handler 适配器是 Local API Adapter 的三个进程内职责。HTTP MCP 使用独立的 Streamable HTTP 入口，与 Web API 共用身份和授权服务。

| 本地新增职责 | 复用的原生部分 | 适配器负责什么 |
|---|---|---|
| 路由适配器 | Smithy 生成的路径、HTTP 方法、参数与请求响应模型 | 读取两份 OpenAPI 规范，按方法和路径匹配显式登记的操作。检查路由冲突和缺失的授权绑定。仅开放完成绑定的操作 |
| 授权适配器 | 原生动作、资源作用域、Cedar 求值器与策略 | 验证当前请求的 OIDC 身份，从操作和路径确定动作与资源，调用统一授权服务。仅从服务端判权结果构建授权上下文 |
| Handler 适配器 | 可独立调用的 Handler、校验函数、错误与响应格式 | 对可复用的 Lambda Handler 构造代理事件及可信上下文，将返回值还原为 HTTP 状态码、响应头和正文。对直接可调用的业务函数使用其类型化入参 |
| 本地业务与存储适配器 | 已核实可独立运行的业务规则、生成模型和接口语义 | 为支持注入的服务提供本地依赖。遇到内部直接构造 AWS 客户端的操作，单独实现本地处理器，并用同一契约测试验证行为 |

**以创建 Namespace 为例**　控制台继续发送原生 [CreateNamespaceCommand](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/web-app/src/api-hooks/use-create-namespace.ts#L39)。[创建 Handler](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/src/coa_control_plane/namespace/create_handler.py#L33) 在内部构造 DynamoDB DAO 和 DataZone 客户端，因此仅转换 HTTP 事件仍会触发 AWS 调用。VS-CONSOLE-02 拟复用请求模型与校验规则，按[创建和恢复流程](#权限与模型数据的归属)协调两库，用本地元数据适配器隔离 DataZone、Athena 和 SSM 依赖，并对齐 `201` 响应、参数错误、名称冲突及 `clientToken` 重试语义。

**复用验证**　VS-CONSOLE-01 先用 `ListPrincipalGrants` 验证读取路径，VS-CONSOLE-02 用 `CreateNamespace` 验证写入路径。逐操作记录可直接调用的代码、需注入的依赖和本地实现。OpenAPI 自动装配范围及 Handler 的实际可复用性以原型和契约测试结果为准。

### 新增模块清单与必要性

原生 v0.4.0 已有身份验证、角色解析、Cedar 求值和本体发现能力。它把请求接入交给 API Gateway 或 AgentCore，把授权记录和图数据交给 DynamoDB、Neptune 等服务。全本地部署要在这些边界提供等价能力。下表按使用场景说明缺少哪一环会阻断验收，以及哪些实现可以替换。

| 图中新增模块 | v0.4.0 已有能力与本地缺口 | 为什么需要这项能力 | 适用范围与选型 |
|---|---|---|---|
| 本地管理 CLI | 原生授权 API 依赖已部署的控制面。 | 需要在浏览器上线前准备和撤销测试授权。 | POC 用受控夹具。VS-AUTH-01 按需封装原生授权写入，避免重复建设用户管理。 |
| Local API Adapter | 原生[控制面](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/README.md#L8)由 AWS API Gateway 分发给 Lambda。本地已有同一套契约，仍需运行入口和处理器绑定。 | 让控制台使用原生客户端读取本人授权、创建 Namespace，并在业务执行前完成身份验证和判权。 | VS-CONSOLE-01 起按操作接入。FastAPI 为候选实现，stdio 验收可独立运行。 |
| stdio MCP Server | 原生 [MCP Proxy](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-proxy/README.md)把 stdio 转发到远端 HTTP 服务。现有 [VS01 离线入口](../../../../packages/mcp-server/src/coa_mcp/vs01_stdio.py)能直读本体，但跳过用户授权。 | 要在无云端连接时验证真实 MCP 调用，必须在读图前执行域绑定检查和 Cedar 判权，拒绝请求时图查询数应为零。 | VS-AUTH-01 新增受控入口，复用 VS01 发现逻辑和工具契约。 |
| Local Identity Provider | 原生 MCP 从请求头验证 JWT。关闭认证时，[原生身份解析](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/server.py#L155)会拒绝要求身份的工具，无法用该模式验证不同主体的权限。 | 首期尚未接入登录服务，需要由受信操作员绑定测试主体。每次调用按主体检查启用状态，才能区分不同用户的授权结果。 | VS-AUTH-01 的受控 stdio 与管理诊断使用。HTTP 入口独立验证 OIDC 令牌。 |
| PrincipalIdentity | 原生 [CallerIdentity](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/claims.py#L24)包含 MCP 调用者、令牌声明和代理信息。受控本地身份只有已登记的主体 ID。 | 共享判权逻辑需要稳定的主体标识，让不同入口能查到同一组授权，并避免把令牌细节传入业务层。 | VS-AUTH-01 定义最小身份契约，VS-AUTH-02 将已验证的外部身份映射到该契约。可复用兼容类型，无须另建用户目录。 |
| AuthorizationService | 原生[控制面授权器](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/src/coa_control_plane/authorization/handler.py#L238)与 [MCP Grant Resolver](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L346)各自组织判权。[Cedar 求值器](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_authorization/policy_evaluator.py#L74)需要调用方提供角色、策略和资源。 | 各本地入口需要统一执行主体检查、域内角色筛选、策略加载和拒绝处理。缺少这一层时，每个入口都要自行保证这组检查完整且一致。 | VS-AUTH-01 提供进程内共享服务，调用经验证的原生解析器、策略加载器和求值器，无须单独部署授权服务器。 |
| ExtendDB（首选） | 原生控制面和授权模块按 DynamoDB 的键、索引及事务语义读写。 | 提供本地兼容端点，尽量复用 DAO、表结构与角色逻辑。 | VS-POC-01 先验证两张授权表、两个索引、条件更新与事务写入。 |
| DynamoDB Local（仅对照） | 原生实现依赖 DynamoDB API，单测难以区分后端差异和原生逻辑问题。 | 用相同输入对照定位兼容性缺口。 | 仅 VS-POC-01 使用独立实例和数据卷，后续运行不依赖它。 |
| SQLite | [VS01 LocalControl](../../../../libs/model-runtime/src/coa_model_runtime/control.py) 已保存域键与部署指针。 | 获准后按 UUID 定位生效版本及命名图。 | VS-AUTH-01 复用模型控制库，授权仅在选定的控制面存储中维护。 |
| S3 兼容存储 | 原生上传流程使用预签名 PUT 和对象键。 | 让原生页面沿用上传与异步导入契约。 | VS-ONTOLOGY-01 验证本地端点、签名、浏览器访问与对象归属。 |
| Fuseki | 原生 [SPARQL 数据源配置](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/sparql_config.py#L29)面向 Neptune 和 SigV4。本地部署还要依据 VS01 的域键、活动版本和命名图清单读取本体。 | 真实发现验收要证明获准用户只读到目标域的生效图，确保其他域和未部署版本的内容不会混入。 | VS-AUTH-01 集成验收复用 [VS01 的 Jena 适配器](../../../../libs/model-runtime/src/coa_model_runtime/jena.py#L290)和 Fuseki。单独验证 Cedar 决策无需启动图服务。 |
| Neo4j | 原生 [Neptune 客户端](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/context-manager/src/coa_serve/clients/neptune.py)已有图访问能力。本地订单查询还需要 Neo4j 连接、已核验的图代次和受限 Cypher 执行。 | 只有要证明订单结果来自指定 Neo4j 实例时，才需要读取实际业务数据。本体发现只读取类、属性和关系定义。 | [VS02 订单查询](../../../../openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/proposal.md)复用 VS01 图源。权限判定、Profile 和本体发现均可在 Neo4j 离线时验收。 |

**分步验收**　VS-POC-01 的 F01 在删除前预先就绪的第二进程下，两轮首读均拒绝；F02 在 A 轮仍观察到索引传播导致的首读旧授权与恢复延迟。短暂的索引延迟列为适配需求。VS-AUTH-01 的 [C07](coa-oss-local-authorization.md#c-namespace-隔离) 验证撤权确认后的下一次请求必须拒绝，且不查询 Fuseki。

### 各模块的扩展方式

| 图中模块 | 复用的原生能力 | 本地扩展内容 | 负责切片 |
|---|---|---|---|
| runtime-config.json | 原生控制台的运行时配置格式、OIDC 登录和 API 客户端 | 提供本地签发方、客户端 ID 和 `apiEndpoint`，指向 Keycloak 和 Local API Adapter。后端按原生页面的请求和响应格式提供数据 | VS-CONSOLE-01、VS-CONSOLE-02 |
| HTTP MCP Server | Streamable HTTP、工具参数、动作映射和错误契约 | 新增本地 FastMCP 启动入口，注册 `describe_schema`，逐请求解析身份并调用共享授权服务和本地发现服务 | VS-MCP-01 |
| OIDC Identity Provider | [原生 OIDC 与 Keycloak 支持](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/external-docs/content/authentication-setup.md#L166) | 配置本地签发方、客户端、回调地址和受众。新增身份适配器，将验证后的 `issuer + sub` 映射到本地主体 | VS-AUTH-02 |
| 授权接入 | 原生 DAO、角色解析、策略加载和求值接口 | 通过 SDK 端点与签名配置接入 ExtendDB，对照轮仅切换连接配置。由外围适配器核对作用域、策略完整性和失败处理 | VS-POC-01、VS-AUTH-01 |
| Namespace Service | 空间创建、列表、详情及 Owner 授权契约 | 本地协调器按创建意图登记域键并在控制面激活空间和 Owner 授权 | VS-CONSOLE-02 |
| Ontology Service | 上传、导入任务、清单和详情接口 | 接入 S3 兼容对象存储和导入适配器，按域校验上传对象，接入 VS01 修订、发布和部署流程 | VS-ONTOLOGY-01 |
| Schema Discovery | 本体发现参数、过滤规则和结果结构 | 封装共享发现服务，按获准 UUID 从 `LocalControl` 解析当前部署，限定 Fuseki 命名图范围，供 stdio 与 HTTP 共用 | VS-AUTH-01、VS-MCP-01 |
| Query Service | 查询动作、域级授权和数据访问约束 | 在查询切片中接入本地授权上下文及受限 Neo4j 执行器，另行校验节点、字段和订单范围 | VS02 |

**扩展示例**　原生 HTTP MCP 的 `describe_schema` 通过 Lambda 获取结果。本地入口按相同工具契约注册处理器，先执行 `require(identity, "viewOntology", namespace_id)`，再调用 `SchemaDiscoveryService`。两条路径共用动作语义和结果结构，分别由各自的启动入口选择依赖。

### 各入口如何确定用户和 Namespace

| 入口 | 可信身份来源 | 目标域与请求边界 |
|---|---|---|
| 受控 stdio MCP | 操作员启动时注入测试主体，每次工具调用检查其有效性 | 一个进程绑定一个域。先比较 UUID，再按该用户在该域的角色求值 |
| 本地管理 CLI | 受信操作员上下文 | 授权管理区分操作者与被授权主体，诊断时选定的用户仅用于模拟判权 |
| HTTP MCP | 从当前 HTTP 请求提取并验证 Bearer Token | 一个实例可服务多个主体和域。每次工具调用从 `namespaceId` 解析资源，按工具映射确定动作 |
| Web 控制台经 Local API Adapter | 本地 Keycloak 签发令牌，授权适配器逐请求验证 | 从路由解析目标域，由操作确定动作。平台操作使用平台作用域 |

共享服务可复用策略和仓储实例。当前用户、选中的域、角色与判权结果仅在本次调用中传递。并发请求之间禁止通过进程全局变量、连接或 MCP 会话 ID 继承身份。对于同一个用户、同一动作和同一 UUID，入口校验通过后的 Cedar 决策应一致。

### 与原生 COA v0.4.0 HTTP MCP 的衔接

原生 [Streamable HTTP 入口](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/server.py#L87)启用 `stateless_http=True`。[调用者解析](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/server.py#L122)从请求头提取身份，[Grant Resolver](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L346)解析授权并执行 Cedar。[describe_schema](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/server.py#L707) 要求已认证身份，授权通过后调用发现 Lambda。关闭原生认证会使该工具拒绝请求。

| 适配点 | 本地 HTTP MCP 设计 |
|---|---|
| 请求身份 | 复用原生 [CallerIdentity 字段语义](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/claims.py#L52)。验证签名、签发方、受众和有效期，以 `issuer + sub` 映射到本地主体 ID。已验证令牌若携带非空域限制，先执行该限制，再核对本地授权 |
| 角色与策略 | 本地入口优先调用原生 Grant Resolver，角色与策略读取使用同一已验证的控制面端点。令牌中的组名须经受控映射，工具参数不提供角色 |
| 工具动作 | 沿用[原生映射](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L46)。`describe_schema` 对应 `viewOntology`，`query` 和 `translate_sparql` 对应 `query`，`graph_traversal` 对应 `traverseGraph`。首个本地 HTTP 业务用例为 `describe_schema` |
| 发现执行 | HTTP 和 stdio 共用 `SchemaDiscoveryService`。使用获准的 UUID 读取 `LocalControl` 中的当前部署及其命名图，再由 Jena 适配器查询 Fuseki，沿用原生 MCP 结果结构 |

## 1. 垂直切片

| 切片 | 交付能力 | 身份来源 | 业务验收 |
|---|---|---|---|
| [VS-POC-01](../implementation/slices/vs-poc-01.md) | 原生授权链兼容性验证 | 受控测试身份 | 已完成 ExtendDB 首测与 DynamoDB Local 对照，逐项比较索引、条件更新、事务、双域 Cedar 决策及撤权结果；[兼容性报告](../related/local-engine-backend/vs-poc-01-compatibility-report.md) |
| [VS-AUTH-01](coa-oss-local-authorization.md) | 统一权限后端 | 本地受控身份 | stdio 本体发现与域隔离 |
| [VS-AUTH-02](../implementation/slices/vs-auth-02.md) | OIDC 身份认证 | 本地 Keycloak | 登录、Token 验证、用户身份解析 |
| [VS-MCP-01](../implementation/slices/vs-mcp-01.md) | HTTP MCP 本地化 | OIDC | 多用户、多 Namespace 本体发现 |
| [VS-CONSOLE-01](../implementation/slices/vs-console-01.md) | Web 登录与 Profile | OIDC | 查看个人身份及授权 |
| [VS-CONSOLE-02](../implementation/slices/vs-console-02.md) | Namespace 管理 | OIDC | 创建空间、Owner 授权 |
| [VS-ONTOLOGY-01](../related/ontology-management/vs-ontology-01.md) | 本体管理 | OIDC | 上传、查看、发布本体 |

## 2. 依赖与交付顺序

1. **原生复用范围已完成验证。** VS-POC-01 已按[验收与决策规则](../implementation/slices/vs-poc-01.md#6-交付证据与决策)分别记录后端差异、可复用模块和阻断项，[兼容性报告](../related/local-engine-backend/vs-poc-01-compatibility-report.md)给出逐模块结论。跨域越权、撤权后超时未收敛或收敛后仍放行时，暂停相关路径并复验。仅对照端通过不能放行首选端。
2. **接通本地授权。** VS-AUTH-01 以受控 stdio 验证身份、角色映射、Cedar 和命名图隔离。VS-AUTH-02 接入本地 Keycloak，将已验证的 OIDC 身份映射到同一套主体和授权记录。
3. **并行接入 MCP 和控制台。** VS-MCP-01 与 VS-CONSOLE-01 均依赖 VS-AUTH-02。前者验证同一 HTTP 服务上的多用户访问，后者验证用户登录后能看到自己的 Profile 和授权。
4. **从创建空间走到本体管理。** VS-CONSOLE-02 依赖 VS-CONSOLE-01，建立 Namespace 和 Owner 授权。VS-ONTOLOGY-01 在该空间内接入上传、查看和发布，复用 VS-AUTH-01 的授权与已部署本体读取能力。

## 3. 跨切片约定

- **开闭原则验收**　评审核对本地依赖由独立入口装配，原生处理器中没有新增本地模式分支。移除本地配置后，运行原生入口的认证、授权和工具契约回归测试。启用本地入口后，用同一组请求核对动作映射、授权结果和响应结构。缺少身份或授权依赖时拒绝调用。
- **REST 契约验收**　用原生生成客户端调用本地读写端点，核对 HTTP 方法、路径、参数别名、响应头、状态码、错误结构与幂等重试。覆盖无令牌、越域、未绑定操作，确认拒绝发生在业务调用之前。隔离 AWS 凭据和网络后重复测试，确认成功路径只访问本地依赖。
- **资源与可见性**　公开 UUID 贯穿授权、Namespace 登记和读取。对同一主体、同一域和同一动作，各入口通过前置校验后应得到一致的 Cedar 决策。
- **跨入口验收**　以零售和物流两个域验证用户权限。在控制台中查看授权，通过 HTTP MCP 发现已部署本体，撤销唯一有效授权后重试。两端均须按最新授权处理，拒绝时不读取图数据。
- **查询边界**　VS02 查询可复用主体和域级授权。Neo4j 节点、字段与订单范围另按[查询侧细粒度授权](../../../../openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/design.md)执行。
