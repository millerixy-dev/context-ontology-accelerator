# Design

## Context

在[前次评审设计](../../../../docs/architecture/authorization/core/coa-native-namespace-identity-design.md)基础上收窄 Namespace 一期范围，以本文的无状态兼容与持久化验收方案为准。复用 [vs-ontology-engine-local-backend](../2026-12-28-vs-ontology-engine-local-backend/design.md) 已装配的原生授权器、Ontology API 代理及 Engine。其[演示验收报告](../../../../docs/architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)记录了原生 API 层 A→B→A 与依赖兼容证据，原生 UI 浏览器交互及政务现场仍待验证。本切片的 Namespace 创建必须由真实浏览器驱动，验收需要使用运行时实际配置和新生成 UUID。

当前 [api_entry.py](../../../../deploy/macos/vs-onto-engine-local/api_entry.py) 从原生 Ontology 代理 `_PATH_MAP` 取得路由，控制面请求未被分派，未命中路径返回 403 `Missing Authentication Token`。原生 [IdentityPage](../../../../packages/web-app/src/pages/IdentityPage.tsx) 通过 `GET /roles` 填充平台角色下拉框，通过 `GET /grants` 读取成员，因而出现截图中的空列表错误。原生 [NamespacePermissions](../../../../packages/web-app/src/pages/NamespacePermissions.tsx) 使用域角色及授权列表。已有 `seed_authz.py` 定义平台和域内角色种子，Namespaces 表当前仅建 PK/SK，原生创建所需 `NameByIndex` 尚需核对。

原生基线 `9318d98a` 的 `CreateNamespace` 根据显示名推导机器名，使用当前登录邮箱作为 Owner，经原生确认对话框提交。原生后端 [NamespaceService](../../../../packages/control-plane/src/coa_control_plane/namespace/service.py) 负责名称预留、DataZone 项目、服务成员登记、可选 Athena workgroup 与控制面数据写入。当前工作树中 `localProfile` / `localNamespaceManagement` 属于既有独立自托管路径，和原生控制面行为及数据归属分别验收。

## Goals / Non-Goals

- 以原生控制面流程和既有 `ApiGatewayEventAdapter` 为主干，扩展路由装配。原生调用链及默认 AWS 运行方式以基线为准。
- 一期复用 Keycloak 管理人员账户，原生 Identity 与 Permissions 管理直接用户的角色绑定。原生 UI 的 Namespace 创建者自任 Owner，另一个人的域内授权通过 Permissions 完成。
- 最大限度复用已支持配置项和兼容组件。新增必要 DataZone/SSM 操作时仅提供一个无状态私有 Namespace 创建兼容入口。Namespace 和人员授权由原生表持久保存，项目与服务成员不建独立存储。保留原生创建步骤、请求及基本错误语义。
- 新建 Namespace 与现有原生生命周期采用同一套表、桶和图资源。既有 `coa-local-api` 的 Release、SQLite 域键和活动状态沿用独立部署。另行评审 Namespace 更新、归档、删除、群组同步、自定义角色、真实数据源扫描、OM/Athena/ECS 接入和真实 VKG 多域部署。

## Decisions

### 1. 原生 UI、现有入口与外围扩展

```mermaid
flowchart TB
    User[管理员 / 普通用户] --> UI[原生 Web UI<br/>Namespaces · Identity · Permissions · Profile]
    UI <-->|OIDC| KC[Keycloak]
    UI --> Entry[现有 ApiGatewayEventAdapter<br/>新增控制面路由绑定]
    Entry --> Auth[原生 Authorizer / Cedar]
    Auth -.->|JWKS| KC
    Auth -->|Allow 后入口分派| CP[原生 Namespace / Roles / Grants handlers]
    Auth -->|Allow 后入口分派| OE[原生 Ontology API 代理与 Engine]
    CP -->|创建| NS[原生 NamespaceService]
    NS -->|原生 SDK| Compat[按需无状态兼容入口<br/>UUID 派生项目标识 · 固定参数]
    Auth --> DB[(ExtendDB + PostgreSQL<br/>原生控制面表)]
    CP --> DB
    NS --> DB
    OE --> DB
    OE --> Services[现有 S3 / 单 TDB2 / 向量 / 事件]
    classDef native fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef config fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef extension fill:#fef3c7,stroke:#b45309,color:#451a03
    class UI,Auth,CP,NS,OE native
    class KC,DB,Services config
    class Entry,Compat extension
```

图例：蓝色为原生复用，绿色为已有组件及部署配置，橙色为现有外围扩展与按需兼容职责。入口已证实有控制面路由缺口，兼容类须先验证可配置端点及现有服务。箭头表示调用与依赖，原生授权器决定是否允许，实际业务分派由入口执行。

| 扩展类型 | 组件 / 类 | 装配位置与条件 |
| --- | --- | --- |
| 原生复用 | `NamespaceService`、原生 Web 页面、生成客户端、授权器和控制面 handlers、`SMUSClient`、DynamoDB DAO、Ontology Engine | 原有模块、配置及业务逻辑 |
| 部署配置 | Keycloak、ExtendDB、服务端点、表与索引、原生 Web 配置、角色缓存 TTL | 现有装配，无新增类 |
| 扩展已有组件 | `ApiGatewayEventAdapter` | `deploy/macos/vs-onto-engine-local/` 增加方法与路径绑定，继续转换 REQUEST authorizer 和 Lambda proxy 事件，不新增网关服务 |
| 按需协议适配 | Namespace 创建兼容入口（候选职责；如确需类可命名 `NamespaceProvisioningProtocolAdapter`） | 先实测已有服务；只在缺口确认后新增对应操作。无状态私有监听入口可与现有外围入口同进程装配。无需新增存储或固定数量的类 |

一期直接用原生控制面 handler，避免引入独立生命周期写入者。使用脚本或部署配置启用原生控制面路由组，默认关闭该组时仍保留已验收的本体 API 入口。沿用原生生成 OpenAPI、Smithy 和 CDK 操作绑定，方法和路径均须唯一。原生授权器先校验凭据、动作和资源，入口只使用其受信授权上下文调用 handler，响应按原生代理格式转换。禁止请求方提供的主体、组、角色或身份头覆盖它。路由未绑定或者拒绝时不得执行对应业务 handler。

| UI 功能 | HTTP 路径和方法 | 原生绑定 |
| --- | --- | --- |
| Namespaces | `GET, POST /namespaces`；`GET /namespaces/{namespaceId}` | Namespace 组合 handler 的列表、创建、详情 |
| Identity | `GET /roles`；`GET, POST /grants`；`DELETE /grants/{grantId}` | 平台角色和授权 handlers |
| Permissions | `GET /namespaces/{namespaceId}/roles`；`GET /namespaces/{namespaceId}/roles/{roleId}`；`GET, POST /namespaces/{namespaceId}/grants`；`DELETE /namespaces/{namespaceId}/grants/{grantId}` | 域角色和授权 handlers |
| Profile / 选择器 / UI 权限 | `GET /principals/{principalId}/grants`（原生 SELF 参数）、上述列表与详情 | 原生本人授权查询等 handlers |
| 本体页面 | 既有 Ontology API 路由 | 原生 API 代理与 Engine |

[Namespace 分派器](../../../../packages/control-plane/src/coa_control_plane/namespace/namespace_api_handler.py) · [原生动作映射](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py) · [角色契约](../../../../models/src/main/smithy/role.smithy) · [授权契约](../../../../models/src/main/smithy/grant.smithy)。

通过原生 Web 的 `authority`、`clientId`、`scope`、`region` 和 `apiEndpoint` 连接 Keycloak 和现有 HTTP 入口。使用原生默认分支行为，禁用旧 `localProfile` / `localNamespaceManagement` 等路径开关。原生生成控制面客户端使用 ID token，通过 `JWKS_ISSUER`、`JWKS_URI`、`CLIENT_ID` 和所需 group claim 配置接入原生授权器。必须使用浏览器实测 token 类型、签名、受众、邮箱主键、会话切换和原生回调。不得将前序扩展的 access-token／稳定主体绑定逻辑直接套入该原生入口。

对范围外操作（Namespace 更新、归档、删除等）保留入口未开放语义。原生 UI 可能显示对应按钮，验证点击后不能产生域或授权副作用。如果原生页面为完成一期功能实际发出其他必要只读请求，只在记录请求、原生操作、授权动作和依赖后补齐其绑定，无须伪造成功响应或修改 UI 源码。

### 2. Namespace 创建与最小外围兼容入口

```mermaid
sequenceDiagram
    actor U as 平台管理员
    participant UI as 原生 CreateNamespace
    participant A as 现有入口 / 原生授权器
    participant NS as 原生 NamespaceService
    participant DB as ExtendDB
    participant C as 私有 Namespace 创建兼容入口
    U->>UI: 输入名称、描述、语言并确认
    UI->>A: POST /namespaces（Owner 为登录邮箱）
    A->>A: Cedar manageNamespace 判权
    A->>NS: 原生创建 handler
    NS->>DB: NameByIndex 检查及条件预留名称
    NS->>C: CreateProject（name 为新 UUID）
    C-->>NS: UUID 派生的兼容项目 ID
    NS->>C: GetParameter（项目访问身份）
    C-->>NS: 固定配置值
    NS->>C: CreateProjectMembership
    C-->>NS: 最小协议确认（无成员状态）
    Note over NS,C: 无状态响应，Athena 按原生缺配置分支跳过
    NS->>DB: 写 ACTIVE 元数据、确认预留、复制角色并写 Owner 授权
    NS-->>UI: 201 与 NamespaceDetail
    UI->>A: 列表、详情与本人授权读回
    Note over UI,DB: 正常重启后读回同一 UUID 与授权
```

复用原生 [create_handler](../../../../packages/control-plane/src/coa_control_plane/namespace/create_handler.py) 和 NamespaceService。原生名称预留及可选 `clientToken` 的语义维持现状。原生 UI 基线不显式传入 `clientToken`，实际生成客户端可能填充，验收记录实际请求，不将另一条 UI 扩展的重试策略强加到这里。一期核对原生重名拒绝、原生 201 响应和新 UUID 的 `namespace-owner` 授权，正常运行与重启后的读回作为基本验收。

DataZone 项目和 SSM 参数均为创建流程的必需调用，依据 [SMUSClient](../../../../libs/common/src/coa_common/metadata_store/smus.py) 与 NamespaceService 的真实 SDK 请求验证 `AWS_ENDPOINT_URL_DATAZONE` / `AWS_ENDPOINT_URL_SSM` 是否可配置接入已有服务。仅在实际缺口时追加以下操作，两个协议入口可用同一私有 HTTP 地址和同一进程，分别匹配各 SDK 的请求和响应。该私有监听地址限于现有自托管装配内部，验证原生创建调用可正常完成以及访问隔离。

| 操作 | 一期必要语义 |
| --- | --- |
| `CreateProject` | 对合法的绑定域、UUID 格式名称返回由 Namespace UUID 确定性派生的兼容项目 ID。优先直接使用 UUID，若 SDK 有格式限制则实测兼容的确定性编码。无需写入项目记录 |
| `GetParameter` | 仅返回 `PROJECT_ACCESS_ROLE_ARN_SSM` 指定的获准固定服务身份引用，未知键返回原生可识别的 `ParameterNotFound` |
| `CreateProjectMembership` | 校验绑定域、兼容项目 ID 格式与固定服务身份引用，返回原生 SDK 可解析的最小确认，不写入项目成员或授予任何 COA 权限 |
| `DeleteProject` | 支持原生创建失败时的调用；校验绑定域及兼容标识，返回幂等的无状态确认，无项目及成员记录需要清理 |

**一期简化：无项目表、无成员表。** 兼容入口只处理原生创建实际经过的四种 SDK 操作。返回的兼容项目标识由 Namespace UUID 派生，原生 NamespaceService 将其保存到原有 `Namespaces` 记录的 `dataZoneProjectId`，这是唯一需要保存的项目引用。SSM 值来自部署配置，服务身份仅作为协议参数，不等于人员成员或业务授权。项目和服务成员响应是明确的创建流程兼容确认，不表示真实 DataZone 项目、资产目录或云端权限存在。只接受允许的操作、域与合法参数，其他操作返回不支持或协议错误。后续若接入 Scan/OM 或真实 DataZone 管理能力，再独立设计项目与成员的持久化及迁移。

`ATHENA_RESULTS_BUCKET_SSM` 不配置，原生 `_create_athena_workgroup` 返回 None，`athenaWorkgroupName` 不写入。`VKG_CLUSTER_ARN` 不配置，原生 Namespace 详情返回 `UNKNOWN` 健康状态，沿用 [vkg_health](../../../../packages/control-plane/src/coa_control_plane/namespace/vkg_health.py) 的缺配置行为。无需 Athena、ECS 兼容入口。不得用伪造的健康值表示实际翻译服务可用。

### 3. 原生状态归属与基本持久化

| 内容 | 权威写入方 / 存储 |
| --- | --- |
| 账号、密码、账户启停 | Keycloak 管理端；已登记唯一、已核验的邮箱 |
| 平台与域内角色、人员权限 | 原生角色种子、NamespaceService、原生 Grants handlers；Roles、ResourceRoleMappings |
| Namespace UUID、名称、状态、语言、Owner、项目引用、预留 | 原生 NamespaceService 与 Namespaces 表 |
| 兼容项目标识与服务身份引用 | 兼容项目标识由 Namespace UUID 派生并随原生 Namespace 记录持久化；固定服务身份来自部署配置。无独立项目、成员或回滚记录表 |
| 本体提案、版本、部署任务、锁、ACTIVE、快照与 latest/ | 原生 Engine 及本体装配中的原生表、S3 键布局和单 TDB2 数据集 |
| 既有自托管 Release 与域键 | 原有 `coa-local-api`、SQLite 与其专属制品，不与原生状态混写 |

沿用 `AWS_ENDPOINT_URL_DYNAMODB`、`NAMESPACES_TABLE`、`ROLES_TABLE`、`RESOURCE_ROLE_MAPPINGS_TABLE`、`IDEMPOTENCY_TABLE` 及前序装配表名。按 [原生 CDK](../../../../infra/lib/stacks/services/namespace-stack.ts) 核对 Namespaces 的 `NameByIndex`（name HASH、ALL 投影）及 `ttl`，RRM 的 `PrincipalIndex`、`NamespaceGrantsIndex`，原生 PK/SK、条件写及相关分页。现有 seed 需核对实际表与索引，先在隔离验收表验证。按实际 ExtendDB 支持能力配置必需索引，复核已存在名称与预留键，保留现有持久卷和有效记录。政务现场选型仍采用标准版 ExtendDB + 客户 PostgreSQL，现场部署与验收另行开展。

原生 `_finalize` 依次写 ACTIVE 元数据、确认名称预留、复制角色副本、写初始 Owner 授权。保留其分步写入与错误行为。一期只要求 UI 创建成功、名称唯一、原生列表与详情和人员授权读回、正常重启后同一 UUID 与原有内容仍可用。使用既有持久卷和 PostgreSQL，不引入额外激活事务、补偿状态机、项目审计表或故障恢复服务。数据库写入失败须按原生行为报告，不返回虚假成功；如果实际出现不完整记录，暂停使用受影响域，由运维人员核对原生记录后处置。高可用、故障注入矩阵、自动接管、灾备和复杂事务恢复不作为一期 Namespace 验收门槛。

### 4. Identity / Permissions 人员授权与撤权

一期通过 Keycloak 管理端预先开通或停用用户，禁止自助注册和用户自行修改邮箱。原生授权主键以邮箱为基础，必须规范化且唯一，邮箱不复用给不同账号。原生授权页面仍由管理员输入邮箱及角色，并通过原生授权查询、写入、删除和条件写完成授权；一期不引入人员目录同步或新账户查询 UI。运维先创建已确认归属的邮箱账户，再由 COA 授权。原生允许邮箱形式的授权输入且不查询 Keycloak 用户存在性，目标邮箱核实由此期操作流程保证，后续如须实时查人另行评审。

预置原生七项策略/角色和一名初始平台管理员，其他人员授权经原生 UI 建立。`GET /roles` 从 `Roles` 表 GLOBAL 分区返回原生可授予的 `platform-admin`、`platform-viewer`（排除 default）。Identity 的 Grant access、Revoke 分别调用 `POST /grants`、`DELETE /grants/{grantId}`。Permissions 同样基于域角色、域内 grants 路径完成，域角色为原生 `namespace-owner`、`namespace-maintainer`、`data-steward`、`data-analyst`。平台角色可能获得全域可见性，普通域成员使用域内角色。所有动作由原生 Cedar 判权，复用原生拒绝、角色验证、授予者及时间字段，不能通过伪造上下文放行。列表与分页读取同一状态源。

```mermaid
sequenceDiagram
    actor Admin as 平台管理员 / 域 Owner
    actor Member as 成员
    participant UI as 原生 Identity / Permissions
    participant AP as 原生授权入口与 Grants handlers
    participant DB as Roles / ResourceRoleMappings
    Admin->>UI: 查看角色，输入已登记邮箱并授权
    UI->>AP: GET roles / grants
    UI->>AP: POST grants（平台或域路径）
    AP->>AP: 按原生动作与资源判权
    AP->>DB: 原生条件写授权
    AP-->>UI: 原生回执，列表读回
    Member->>AP: 登录后读取本人授权及获准域
    AP-->>Member: 获准读面及权限
    Admin->>UI: 选择授权记录并 Revoke
    UI->>AP: DELETE grants/{grantId}
    AP->>DB: 原生删除并读回
    Member->>AP: 再次请求原受权操作
    AP-->>Member: 按剩余原生权限重新判定
```

一期优先通过既有 `ROLES_CACHE_TTL_SECONDS=0` 配置减少角色缓存窗口，不新增缓存失效服务。复验 GSI 实际传播与原生基表/索引读回，记录撤权后同一会话再次请求的决策、实际业务执行计数和索引收敛时间。只有确认被撤销授权是唯一许可来源且读面收敛后，才把拒绝计为通过。若存在残留授权窗口或 UI 会话串用，须记录实测并修复到验收判定满足，不能通过重登掩盖后端泄露。原生 token 失效窗口按实际 Keycloak 配置验证，停用账户时先撤销 COA 授权再停用账户，避免复用身份。身份源及授权依赖故障按原生拒绝/错误语义处理，不把失败当作空角色目录。

### 5. 新建域直连原生本体流程

沿用前序本体装配中的 Namespace 表与受信授权上下文，以原生新建 UUID 进入本体页面，无需再执行 `seed_authz.py` 为该 UUID 登记或进入 `coa-local-api`。一期只验证新建域的原生控制台本体页面及现有只读本体 API 可识别该 UUID，在另一新建域核对越权访问被拒。新域完整提案、发布部署、图与制品收敛另行验证，前序原生 A→B→A 验收范围保持不变。原生 `induce_catalog` 的真实 DataZone 资产读取依赖有效项目，当前兼容标识只供原生创建契约使用，真实 Scan/目录读取等不在已开放能力范围。
## Risks / Trade-offs

- 原生创建依赖 DataZone 与 SSM，兼容端点配置、协议响应及错误映射均待真实 SDK 验证。保留原生客户端，优先复用现成服务，实测缺口才实现必要操作。
- 原生创建分步写入，一期按原生结果和正常重启后的完整读回验收。实际遇到不完整域须记录并暂停使用，高级可靠性与恢复设计留到后续。
- 原生邮箱授权、token 时效及索引传播 → 用 Keycloak 唯一核验邮箱、受控开户、原生角色缓存配置及同会话撤权用例复核。存在越权或陈旧会话串用则停止交付。
- 原生页面有范围外操作、浏览器此前未完整验证 → 实测所需路由和实际 UI 行为，未开放操作不得产生写入。浏览器无法运行时记录阻断，不能将 HTTP 代验计为 UI 通过。
- 兼容项目 ID 和成员确认仅满足创建流程，Scan 与真实项目管理不可用。原生 UI 后续发出此类请求时沿用范围外操作拒绝。私有兼容入口验证基础可达与隔离，同进程不适合时调整外围部署位置。

## Migration Plan

1. 固定 COA 0.4 原生保护范围和已有装配运行证据，盘点表及索引。隔离验收 Namespace、用户及资源，先验证索引和 SDK 配置。预置原生角色和一个平台管理员。
2. 增加外围路由组与原生 Web 部署配置，按实际调用验证 Keycloak 及只读控制面请求，再接入最小项目/参数兼容操作。通过原生 UI 创建及正常重启读回后，完成一期人员授权和新建域本体交接验收。
3. 客户现场部署时另行复验标准版 ExtendDB + 客户 PostgreSQL、客户 S3 兼容存储和实际身份网络。现场验收属于后续工作，不阻塞一期演示交付。
4. 回退关闭新增路由组及专属端点装配，保留已创建 Namespace、授权和本体持久数据。复验默认 AWS 启动及已有原生本体、`coa-local-api` 路径。复验受保护原生文件、Smithy、Cedar 和 UI 基线零差异，不以其他存储或 AWS 回退替代自托管失败。
