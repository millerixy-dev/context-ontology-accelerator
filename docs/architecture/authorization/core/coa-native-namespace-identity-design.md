# COA 原生 Namespace 与 Identity 自托管方案（评审稿）

## 1. 目标与一期范围

以 COA 0.4 `9318d98a` 的原生控制台、Smithy 契约、Cedar 授权器和控制面服务为主干，扩展现有 `vs-ontology-engine-local-backend` 自托管装配。管理员通过原生 UI 创建 Namespace，管理平台与域内成员。新建 Namespace 的 UUID 直接用于原生 Ontology Engine 的提案、发布、部署和版本管理。

| 操作 | 一期设计 |
|---|---|
| 账户管理 | 复用 Keycloak 管理控制台创建、启用、停用账户和设置密码，关闭自助注册 |
| Administration → Identity | 原生 Members / Roles 页面，按用户邮箱授予或撤销 `platform-admin`、`platform-viewer`，查看角色和授权 |
| Administration → Namespaces | 原生列表、创建、详情。创建者自动成为 `namespace-owner`，语言沿用原生不可变约束 |
| Namespace → Permissions | 原生 Members / Roles 页面，按用户邮箱授予或撤销域内内置角色，查看授权 |
| Profile 与 Namespace 选择器 | 原生接口读回当前主体的授权及可见域 |
| 新建域与本体管理交接 | 使用同一 UUID 和原生资源装配，打开本体页面，验证一次真实发布和部署 API 链 |

一期使用人工预登记的少量 Keycloak 用户、用户级授权和原生内置角色。组织组同步、自定义角色、COA 内创建账户或重置密码、Namespace 更新/归档/删除、数据源扫描、OM 对接、Athena/真实 VKG 集群装配与字段级授权的完整端到端验收另行评审。授予原生平台角色须遵守其现有全域权限语义。既有 `coa-local-api` 及其状态沿用独立装配，不作为本方案的调用入口。

Identity 页面实际管理的是角色授权记录。登录账户由 IdP 管理。参考 [IdentityPage](../../../../packages/web-app/src/pages/IdentityPage.tsx)、[NamespacePermissions](../../../../packages/web-app/src/pages/NamespacePermissions.tsx) 和 [原生 Namespace 契约](../../../../models/src/main/smithy/namespace.smithy)。

## 2. 分层架构与开闭原则

```mermaid
flowchart TB
    subgraph Access[用户与原生控制台]
        ADM[管理员 / 普通用户]
        WEB[原生 Web UI：Namespaces / Identity / Permissions / Profile]
        KC[Keycloak：账户 / OIDC]
        ADM --> WEB
        WEB <-->|OIDC 登录| KC
    end
    subgraph Control[原生控制面装配]
        ENTRY[现有 ApiGatewayEventAdapter：扩展路由绑定]
        AUTH[原生 Authorizer / Cedar]
        CP[原生 Namespace / Roles / Grants handlers]
        NS[原生 NamespaceService]
        OE[原生 Ontology API 代理与 Engine]
        WEB --> ENTRY
        ENTRY --> AUTH
        AUTH -.->|JWKS| KC
        AUTH -->|允许、受信上下文| CP
        AUTH -->|允许、受信上下文| OE
        CP --> NS
    end
    COMPAT[Namespace 创建兼容入口<br/>项目登记、成员登记、读取固定参数]
    subgraph Data[自托管数据与依赖]
        DB[(ExtendDB + PostgreSQL：原生表)]
        PROJECT[(独立的项目及成员兼容记录)]
        BACK[现有本体后端：S3 / 单 TDB2 / 向量 / 事件]
    end
    NS -->|原生 SDK| COMPAT
    COMPAT --> PROJECT
    AUTH --> DB
    CP --> DB
    NS --> DB
    OE --> DB
    OE --> BACK
    classDef native fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef config fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef conditional fill:#fef3c7,stroke:#b45309,color:#451a03
    class WEB,AUTH,CP,NS,OE native
    class KC,DB,PROJECT,BACK config
    class ENTRY,COMPAT conditional
```

图例：蓝色为原生复用，绿色为现有组件与部署配置，橙色为外围扩展职责（入口扩展已有明确路由缺口，Namespace 创建兼容入口按实际协议缺口启用）。箭头表示调用或数据依赖；授权器决定允许后由入口分派处理器。

| 扩展类型 | 复用位置与设计边界 |
|---|---|
| 原生复用 | 控制台、生成客户端、Smithy、原生授权器、Namespace 创建/列表/详情、Roles/Grants handlers、NamespaceService、DynamoDB DAO、Ontology Engine |
| 部署配置 | 原生 Web runtime-config、Keycloak OIDC、ExtendDB、表名及索引、SDK 端点、原生角色缓存 TTL。无新增类 |
| 扩展现有外围入口 | 在已有 `deploy/macos/vs-onto-engine-local/api_entry.py` 增加方法与路径到原生控制面 handler 的绑定。沿用 REQUEST authorizer、Lambda proxy 事件和响应转换；无须新增独立网关服务或授权器 |
| 按需协议适配 | 一期合并为一个 Namespace 创建兼容入口，优先与现有自托管入口同进程装配，通过独立私有监听地址接收原生 SDK 调用。只有实测存在协议缺口才实现相应操作；无需为 DataZone、SSM 分别新增类或部署服务 |

原生 Web 使用其原有 `authority`、`clientId`、`scope`、`region`、`apiEndpoint` 接入 Keycloak 和 HTTP 入口。当前工作树中的 `localProfile` / `localNamespaceManagement` 属于另一条已实施扩展，该方案选择原生分支行为（例如登录邮箱自动作为 Owner）。首项验证使用原生 Web 构建和实际浏览器发出的 ID token，经原生 `CLIENT_ID`、`JWKS_ISSUER`、`JWKS_URI`、`GROUP_CLAIM_NAME` 校验。禁用旧扩展开关，无需新增 UI 或认证逻辑。若实际浏览器存在协议缺口，记录请求、响应及原生处理器边界后单独评审。

## 3. 接入原生控制面 API

当前本体入口只分派原生 Ontology API，Namespace、Sources、Metrics 等 CRUD 在范围之外（见 [api_entry.py](../../../../deploy/macos/vs-onto-engine-local/api_entry.py)）。一期增加下列允许的方法和路由，依据原生 Smithy 和 CDK 装配绑定真实 handler。每次调用先执行原生 Cedar 判权。浏览器传入的身份头不得覆盖受信授权上下文。

| 原生 UI | API（路径相对于原生 API 根地址） | 原生处理器职责 |
|---|---|---|
| Namespaces | `GET /namespaces`、`POST /namespaces`、`GET /namespaces/{namespaceId}` | Namespace 组合 handler |
| Identity | `GET /roles`、`GET /grants`、`POST /grants`、`DELETE /grants/{grantId}` | 平台角色查询、授权列表/创建/撤销 |
| Permissions | `GET /namespaces/{namespaceId}/roles`、`GET /namespaces/{namespaceId}/roles/{roleId}` | 域角色查询 |
| Permissions | `GET /namespaces/{namespaceId}/grants`、`POST /namespaces/{namespaceId}/grants`、`DELETE /namespaces/{namespaceId}/grants/{grantId}` | 域授权列表/创建/撤销 |
| Profile 与前端权限显示 | `GET /principals/{principalId}/grants` | 原生本人授权查询（沿用原生 SELF 标识） |
| 本体页面 | 已有 Ontology API 路由 | 原生代理与 Engine |

明确允许的方法，删除 Namespace、更新域状态等未纳入一期的操作不进入原生业务处理器。原生 UI 可能显示未启用的操作，先核对原生部署配置能否限制其显示。对确有调用的非一期操作返回真实未支持响应，评审时确认界面可接受；不得伪造成功或为隐藏按钮修改原生页面。验证实际浏览器的全部必要请求，补齐经证据确认的只读操作后再交付。

[Namespace 分派器](../../../../packages/control-plane/src/coa_control_plane/namespace/namespace_api_handler.py) · [Cedar 动作映射](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py) · [授权契约](../../../../models/src/main/smithy/grant.smithy) · [角色契约](../../../../models/src/main/smithy/role.smithy)

## 4. Namespace 创建：保留原生流程

```mermaid
sequenceDiagram
    actor User as 平台管理员
    participant UI as 原生 CreateNamespace
    participant API as 现有入口与原生授权器
    participant NS as 原生 handler / NamespaceService
    participant DB as ExtendDB
    participant C as Namespace 创建兼容入口
    User->>UI: 填写名称、描述、语言并确认
    UI->>API: POST /namespaces（owner 为登录邮箱）
    API->>API: 验证身份，Cedar 检查 manageNamespace
    API->>NS: 允许后调用原生创建 handler
    NS->>DB: NameByIndex 查询；条件写名称预留
    NS->>C: CreateProject（name 为新 UUID）
    C-->>NS: 返回持久化项目 ID
    NS->>C: GetParameter（读取固定服务身份引用）
    C-->>NS: 返回配置值
    NS->>C: CreateProjectMembership
    C-->>NS: 持久化成员关系成功
    Note over NS: 一期未设置 ATHENA_RESULTS_BUCKET_SSM，按原生逻辑跳过 Athena
    NS->>DB: 写 ACTIVE 元数据、确认名称、复制角色、Owner 授权
    NS-->>UI: 原生 201 + NamespaceDetail
    UI->>API: 刷新 Namespace 列表与本人权限
```

创建由 [原生 create_handler](../../../../packages/control-plane/src/coa_control_plane/namespace/create_handler.py) 调用 [NamespaceService.create](../../../../packages/control-plane/src/coa_control_plane/namespace/service.py)。保留原生 UUID、名称规则、语言、预留键、DataZone 调用顺序、角色及授权主键、HTTP 回执。基线 UI 由显示名称推导英文机器名，因此一期使用符合原生规则的名称（例如 `sales-review`）。中文显示名与机器名独立编辑的需求暂按原生行为验收。

### 4.1 最小兼容入口

原生创建流程需要为 Namespace 登记一个 DataZone 项目、读取一个 SSM 参数，并把项目访问服务身份登记为该项目的成员。数据源扫描才需要完整资产目录，故一期仅提供创建流程所需操作。SSM 在此处只是读取固定配置值的接口。项目登记和成员关系使用现有 ExtendDB，SSM 参数由部署配置提供。

| 操作 | 一期最小行为 |
|---|---|
| `CreateProject` | 按新 Namespace UUID 持久化项目记录并返回项目 ID |
| `GetParameter` | 从部署配置返回唯一获准的项目访问服务身份引用 |
| `CreateProjectMembership` | 核对项目存在，持久化受控服务身份的成员关系 |
| `DeleteProject` | 用于原生失败回滚，删除或标记对应项目记录及成员关系 |

上述四个操作可以由一个私有 HTTP 兼容入口提供，原生 SDK 通过 DataZone 和 SSM 的端点配置访问同一地址，分别保留各自请求和响应契约。现有入口进程内可装配私有监听器（需验证并发调用及访问隔离），无需为两个云服务各部署一个进程。项目及成员关系共用一张兼容记录表，SSM 不另建数据库或参数管理模块。若已有组件满足其中某项操作则优先直接复用。

### 4.2 部署配置和兼容边界

| 原生依赖 | 一期方案与验证 |
|---|---|
| `AWS_ENDPOINT_URL_DYNAMODB` | 沿用标准版 ExtendDB + PostgreSQL。对照原生 CDK 核查 `Namespaces` 表 `NameByIndex`（HASH `name`、ALL 投影）与 `ttl`、`Roles` 和 RRM 两个 GSI、`IDEMPOTENCY_TABLE`。当前本体 seed 的 Namespaces 表只建立 PK/SK，需在隔离表先验证索引及预留、再按实际迁移能力调整部署配置 |
| `SMUSClient` / DataZone | 先验证当前 SDK 能否通过 `AWS_ENDPOINT_URL_DATAZONE` 直接接入现成兼容服务。需要新增时只实现 `CreateProject`、`CreateProjectMembership`、`DeleteProject` 三项实测调用，按原生 SDK 的状态码和异常契约返回 |
| `PROJECT_ACCESS_ROLE_ARN_SSM` | 原生会员登记要求此参数。若无现成 SSM 兼容服务，在外部通过 `AWS_ENDPOINT_URL_SSM` 接入只读 `GetParameter`，仅提供配置中白名单键的项目服务身份引用，未知键返回原生可识别的 `ParameterNotFound` |
| `ATHENA_RESULTS_BUCKET_SSM` | 一期不配置，利用原生 `_create_athena_workgroup` 的缺配置分支返回 None，`athenaWorkgroupName` 不写入，不新增 Athena 适配器 |
| `VKG_CLUSTER_ARN` | 一期不配置，利用原生详情 handler 的 `UNKNOWN` 健康状态。真实 VKG 后续单独验收，不新增 ECS 适配器 |

兼容入口仅管理一期需要的项目登记和服务成员关系。建议在同一 ExtendDB / PostgreSQL 装配中使用一张独立兼容记录表，保存项目 ID、UUID、域标识、项目名称、成员与删除状态。项目成员标识是自托管范围内受控服务身份引用，不发放 AWS 凭据。原生 `dataZoneProjectId` 存储兼容端点实际创建的项目 ID。创建、重复请求、成员登记、回滚删除均须基于真实持久化记录与明确返回值。后续接 OM 时再扩展该职责的资产目录能力。

一期先使用现有端点及 SDK 实测 API 契约。实测必要操作不满足时，按上述单一私有兼容入口补齐，复用已有数据库实例。全程保留原生 `SMUSClient` 构造及 `NamespaceService`，不修改其工厂、不注入新的生命周期服务。必要的 DataZone/SSM 端点不可用时原生创建应失败并按已有语义处置。记录实际 SDK 请求、重复与错误语义并审查端点配置。

原生 `_finalize` 实际依次写 ACTIVE 元数据、确认预留、写角色副本及 Owner 授权，跨表并非一个原子事务。因此一期需要实测中断和恢复，而不能将 ExtendDB 支持事务等同于原生创建整体原子化。创建失败或回执丢失须先经原生列表、详情和授权查询核对结果。发现部分登记时立即停止使用受影响域，受信运维人员对照 UUID、名称预留、项目、四类角色和 Owner 授权恢复或清理隔离环境，记录操作。不得自动生成新 UUID 或补写未核实的授权。若实测表明存在不可接受的部分可见性或无法安全恢复，阻止一期交付并另行评审外围补偿边界。

[原生 NameByIndex 装配](../../../../infra/lib/stacks/services/namespace-stack.ts) · [SMUSClient](../../../../libs/common/src/coa_common/metadata_store/smus.py) · [VKG 健康读取](../../../../packages/control-plane/src/coa_control_plane/namespace/vkg_health.py)

## 5. Identity 与域内人员管理

| 状态 | 权威来源 |
|---|---|
| 人员账户、密码、启停、OIDC 身份 | Keycloak，复用现有 OIDC 组件 |
| 平台角色与默认策略 | 原生 `Roles` 表 `GLOBAL` 和原生 Cedar 种子 |
| 域内角色 | 原生 `NAMESPACE_TEMPLATE` 及 NamespaceService 写入的域角色副本 |
| 平台与 Namespace 人员授权 | 原生 `ResourceRoleMappings`，原生 grant / revoke handler 独占写入 |
| Namespace 元数据、原生本体版本及制品 | 同一原生装配内的 Namespaces 表、Ontology Engine 版本表、S3 兼容桶 |

一期按已登记、唯一、已核验且不可由用户自行修改的登录邮箱作为原生授权主体。Keycloak 管理员控制账户启停和邮箱，不允许复用曾经授予权限的邮箱，避免原生按邮箱授权对应到另一账户。配置客户端和 token claims，实测原生 UI 发送的 ID token 与后端认出的邮箱一致。原生授权创建操作以邮箱字符串绑定权限，没有要求调用 Keycloak 用户查询接口，故一期通过运维人员先开户、再由 COA 平台管理员授予角色即可。若需要 UI 中实时检索账户、强制核验授权目标存在或跨 IdP 主体迁移，作为独立能力评审。

初始化仅预置原生七项策略/角色记录和一位平台管理员的授权。其余 Namespace 和人员授权均由原生 UI 建立。平台管理员管理平台授权并创建域，域 Owner 管理本域授权；普通域成员按原生 Cedar 策略访问。演示选取管理员、域 A 用户、域 B 用户和无授权用户作为正反对照，普通业务成员避免授予具有全域可见性的 `platform-viewer`。

授权更新复用原生条件写、角色验证和分页接口。第一期配置 `ROLES_CACHE_TTL_SECONDS=0`，核对实际角色读回和 Cedar 生效，避免新增授权缓存失效服务。重登或刷新 UI 验证成员列表和选择器；已经签发的 Keycloak token 的失效窗口另以实际 token 寿命验证。撤销 COA 授权后，以后端下一次请求拒绝和无业务调用为验收证据（同时观测兼容索引收敛）。账户停用与 COA 撤权是两个管理动作，停用账户时先撤其授权、再停用 Keycloak 账户，验证旧会话在既定范围内不再获得业务权限。

## 6. 与现有本体装配衔接

复用 [vs-ontology-engine-local-backend](../../../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend/design.md) 的原生 API 及数据表、S3、Fuseki 和事件装配。Namespace 创建后必须由原生 `GET /namespaces/{namespaceId}`、角色与授权 API、原生 Engine 读到同一 UUID。新建域无需另行执行 `seed_authz.py` 或向 `coa-local-api` 登记 UUID。验收前检查 Engine 是否仍存在预置 Namespace/fixture 限制，逐项核对授权、图名和 S3 键是否随实际 UUID 生成。

已有 VKG 仅验证了制品交接替身，且真实多 Namespace VKG 重载部署尚未验证。第一期在新建域验证本体发布/部署 API、在线图与 `latest/`、事件交接，若使用替身则明确记录。Scan、真实 VKG 和多域并行查询另立验收，保持现有单 Fuseki 实例、单 TDB2 数据集的原生后端方案。演示使用 SeaweedFS，政务现场优先客户已准入的 S3 兼容存储。

## 7. 实施顺序与验收（评审通过后立 OpenSpec）

| 阶段 | 工作与验收 |
|---|---|
| 1. 原生入口与只读 | 以原生 UI 配置登录 Keycloak；列表、Identity、Profile 和详情成功。核查实际请求及受信上下文。非授权、错误 token 和跨域请求被拒 |
| 2. 创建与兼容服务 | 用原生 UI 增加两个全新 Namespace，读取 UUID、状态、语言、名称预留、项目及成员记录、四类域角色和 Owner；模拟重名竞争、DataZone 创建失败、成员失败、部分写入中断、回执丢失、重启后读回。标记 `clientToken` 是否由实际 UI/SDK 发出，按原生真实幂等行为验收 |
| 3. 人员管理 | 通过 Identity 授权与撤权；通过 Permissions 向域 A 与 B 成员授权不同角色。两类人员登录后验证自身可见范围、越权和撤权。拒绝非平台管理员创建域、授予平台角色，拒绝跨域修改授权；保留原生查询与分页语义 |
| 4. 原生本体衔接 | 在 UI 新建 UUID 进入本体页，经原生 API 发布并部署至少一个版本，核对原生状态与制品。在另一域验证隔离，记录 VKG 替身范围 |
| 5. 基线与恢复 | 关闭新增路由与兼容端点配置，复验原生受保护文件零差异、默认云部署路径和既有自托管入口的回归。保留自托管已创建数据。审计新增入口、DataZone/SSM、Engine 在受测请求和故障路径中的网络目的地，核对未访问 AWS 托管端点、STS 或 IMDS |

一期交付以原生浏览器实际完成创建、人员授权和撤权，以及新 UUID 串联本体流程为准。演示和政务现场证据分别记录，标准版 ExtendDB + 客户 PostgreSQL 的现场索引、条件写、恢复、服务账号权限和端点证书须单独验收。

## 8. 本次评审的主要决定

1. 是否以原生 Identity 和 Permissions 管理 COA 授权、Keycloak 控制台管理账户作为一期人员管理范围？
2. 是否接受合并后的 Namespace 创建兼容入口，推迟 Scan、OM、Athena、ECS 和真实 VKG 的接入？
3. 原生创建的分步写入属于既有行为。一期采用故障验收、停止使用不完整域及运维恢复，只有证据表明不能满足交付条件时再评审外围补偿，是否接受该边界？
4. 是否接受一期只开放创建、读取、授权和撤权，暂不开放 Namespace 更新、归档和删除？

本文为评审方案，尚未实施新增路由、兼容服务和浏览器验证。已有能力依据 [本体后端验收报告](../related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md) 与原生源码核对。既有 `VS-CONSOLE-02` 的独立自托管生命周期登记方案见 [归档设计](../../../../openspec/changes/archive/2026-12-21-vs-console-02-local-namespace-management/design.md)，保持其既有行为与数据归属。
