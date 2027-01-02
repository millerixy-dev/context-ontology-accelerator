# COA 自托管复用 Semantic Studio 账号与权限的架构设计

**状态　身份平台选型已确定，接入待实施与联调**　适用于企业微信登录、COA 控制台、HTTP MCP 和 SDM 数据查询。本文把 Semantic Studio 简称为 Studio。示例中的角色名称、业务域和用户均为演示数据。

切片顺序、跨仓交付边界与验收条件见[Casdoor 与 Studio 集成 VS 总体规划](../../../vertical-slices/casdoor-studio-identity-plan.md)。

## 1. 设计决策

Studio 管理员工、业务角色、业务域和数据访问策略。Casdoor 接入企业微信，为 COA 提供 OIDC 登录。COA 负责本体生命周期、原生角色及 Cedar 判权。两套授权共用 Studio 用户 ID，通过 Source 绑定确定资源归属。管理员在 Studio 同一入口分别维护 SDM 和 COA 授权。

**自托管身份平台决策**　默认部署选用 Casdoor。Keycloak 作为可选 OIDC 身份平台，供已有 Keycloak 环境或独立 COA 部署选择。默认 COA 客户端通过授权码与 PKCE 登录 Casdoor，COA API 验证其访问令牌。Studio 仍以自己的 Casdoor 应用配置完成登录，并管理内部账号和权限。切换身份平台涉及签发方及主体标识变更，须先迁移并验证身份绑定与原生角色授权。

| 评审维度 | Casdoor 默认方案的依据 | 实施条件 |
|---|---|---|
| 与 Studio 协作 | Studio 已具备 Casdoor 回调、外部身份绑定和开户流程 | COA 通过受信接口把 Casdoor 身份关联到同一个 Studio 用户 |
| 企业微信接入 | 现有 Studio 链路已配置企业微信 Provider | 用真实扫码确认 Casdoor 用户标识稳定，且能跨 Studio 和 COA 客户端关联 |
| 浏览器与 API 安全 | COA 控制台已有授权码与 PKCE 客户端 | 验证 Casdoor 的 OIDC 发现、令牌用途、客户端、受众和 JWKS，补齐生产 HTTPS 配置 |
| 迁移与兼容 | Keycloak 验收链路可作为可选配置保留 | 按 issuer 和 sub 迁移绑定，清点旧直接授权，停用失效身份 |

这个决策适合 Studio 与 COA 共用员工体系的目标部署。当前 COA 代码和部署脚本仍以 Keycloak 本机及回环验收链路为主，尚不能把 Casdoor 地址填入现有配置便完成生产切换。默认值变更应随令牌验证、身份适配和端到端验收一起交付。

| 设计问题 | 决策 | 对管理员的影响 |
|---|---|---|
| 员工在哪里开户 | Studio 的 `sys_user.id` 是员工的统一标识 | 在 Studio 开户、停用、调岗，COA 按请求解析身份 |
| 本体按什么边界管理 | 一个 Namespace 纳入多个 Studio Business，比例为 1∶N | 按共同维护本体的范围建立 Namespace，按 Business 添加 Source |
| 业务模型在哪里出现 | 一个 Business 对应一个逻辑 database，已发布模型对应逻辑表 | 扫描沿用现有业务域发现流程 |
| 谁决定可以管理本体 | COA 直接授予原生角色，也可通过已启用的角色映射授予，Cedar 解释动作 | 管理员选择角色与作用域，无需在 Studio 重写 Cedar 动作矩阵 |
| 谁决定可以读取数据 | COA 检查查询资格，Studio 按实际用户检查每个模型并执行数据策略 | 加入同一 Namespace 的多个 Business 仍各自控制数据访问 |

## 2. 组件职责与现状

下图表示目标调用关系。适配器随 COA 现有进程装配，内部接口由 Studio 后端提供。图中模块不要求独立部署。

```mermaid
flowchart LR
    W[企业微信] --> C[Casdoor]
    C -->|OIDC| Web[COA 控制台和 MCP 客户端]
    Web -->|访问令牌| Gate[COA API 与 HTTP MCP]
    subgraph COA
        Gate --> I[新增 Studio 身份适配器]
        I --> P
        I -. 可选 .-> G[业务角色映射]
        G --> P[Cedar 授权服务]
        P --> O[本体管理与发布]
        P --> Q[Serve 与 SDM 连接器]
    end
    subgraph Studio
        D[新增内部身份接口] --> U[用户目录与身份绑定]
        D --> R[有效角色与业务域]
        A[内部权限决策接口] --> F[AuthorizationFacade]
        E[按用户执行模型查询] --> F
        E --> M[行过滤与列脱敏]
    end
    I --> D
    Q --> A
    Q --> E
```

**已有实现**

- Studio 的 `SsoService.loginOrLink` 通过 `sys_user_identity_binding` 关联用户，首次登录可按配置自动开户。绑定键包含身份源类型与外部主体。接入时须固定受信 Casdoor 实例和组织，多实例应补齐签发方区分。
- Studio 的 `PrincipalEnrichmentService` 加载角色及账号状态，`AuthorizationFacade` 提供单项和批量决策。现有 `/v1/console/permissions/check` 要求权限管理权限，供管理端使用。
- COA 的 [OIDC 身份解析器](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_identity.py) 按签发方和主体查 ExtendDB，再读取受信账号文件。[授权服务](../../../../packages/mcp-server/src/coa_mcp/local_auth/service.py) 支持主体、用户组和原生角色。

**需要建设的能力**

1. COA 增加受信 HTTPS OIDC 装配，固定 issuer、JWKS、签名算法、客户端和 API 受众。核对 Casdoor 实际访问令牌的用途字段与客户端标识，按签发方验证。拒绝 ID Token、错误受众和过期令牌。现有回环配置继续用于单机验收。参见[当前验签逻辑](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py)。
2. Studio 新增受限内部身份和授权接口。COA 的 Studio 模式以实时目录结果构建员工身份，替代手工维护员工文件和逐人绑定。独立自托管模式保留现有提供者。
3. SDM 查询增加可验证的用户委托。服务凭据用于证明调用服务身份，数据权限还需绑定到实际员工。Studio 自有 HS256 会话仅供 Studio 使用。

## 3. 一个 Namespace 管理多个 Business

以“客户经营”本体为例，订单、客户和售后三个业务域由同一团队维护。团队可以在同一 Namespace 发布“客户下单”和“订单产生工单”两种关系，数据来自三个独立的逻辑库。

```mermaid
classDiagram
    class Namespace {
        namespaceId
        activeOntologyVersion
    }
    class Source {
        sourceId
        databaseName
        connectorBinding
    }
    class Business {
        businessId
        displayName
    }
    class Model {
        viewId
        code
        version
    }
    class Ontology {
        version
        sourceReferences
    }
    Namespace "1" --> "0..*" Source : 登记
    Source "1" --> "1" Business : 在当前接入范围绑定
    Business "1" --> "0..*" Model : 发布
    Namespace "1" --> "0..*" Ontology : 管理版本
    Ontology ..> Model : 通过源和模型标识引用
```

| Namespace | Source | Studio Business | 扫描 databaseName | 逻辑表举例 |
|---|---|---|---|---|
| 客户经营 | src-sales | 销售 | biz-sales | orders |
| 客户经营 | src-crm | 客户 | biz-crm | customers |
| 客户经营 | src-care | 售后 | biz-care | tickets |

**登记与扫描规则**

- 初始空 Namespace 可以逐步添加 Source。每个已接入 Business 在同一 Studio 实例和接入环境内只归属一个 Namespace。复用 Source 记录解析归属，登记时按实例和 Business ID 做条件唯一性检查。并发登记只允许一个归属生效，重试返回原结果。
- 在业务域发现模式下，`databaseName = businessId`。展示名变化保留归属，业务域 ID 变化需重新验证。模型由源、域、稳定模型 ID 和发布版本定位，跨库同名模型分别解析。参见[扫描器](../../../../deploy/shared/sdm-connector/sdm_connector/local_connector.py)与[发现规格](../../../../openspec/specs/sdm-model-discovery/spec.md)。
- 扫描使用经批准的元数据凭据。扫描可见性与员工读取权限分别判定。新增 Business 或重扫发现新表时，已有用户的数据范围保持原值，新增数据需经过 Studio 授权。
- 移动或移除 Business 时，先停止旧 Source 的查询资格，列出依赖的本体版本、关系和查询计划。验证目标归属、重扫并重新发布后恢复访问。旧绑定失效时拒绝继续使用旧计划。

## 4. 一个用户目录、两套角色授权、一个管理入口

以小林的 `sys_user.id = U10086` 为例。Studio 管理账号及启停状态。管理员打开 Studio 的小林用户页，即可查看两组授权、各自的作用范围和授予来源。

| 用户页中的操作 | 授权由谁保存并执行 | 小林获得什么 |
|---|---|---|
| 在 SDM 权限区授予销售 Business 的“销售分析师” | Studio 写入业务角色分配，SDM 按模型和行列策略执行 | 查看已授权的广东订单 |
| 在 COA 权限区授予客户经营 Namespace 的 `data-analyst` | Studio 管理入口调用 COA 授权管理接口，由 COA 校验管理员在目标作用域的授权管理权并保存原生角色分配 | 在客户经营 Namespace 执行 `query` |

两项操作均支持独立授予和撤销。只授 SDM 角色时，小林可从 Studio 使用获准的模型；只授 COA 角色时，小林能通过 COA 的查询资格检查，读取具体模型仍需 SDM 许可。管理页面分别读取两套授权记录，并以各系统写入成功的结果更新展示。停用共享目录中的账号影响两个系统，撤销单个角色只移除该项授权来源。

### 统一管理入口如何授予和撤销 COA 角色

管理员小周登录 Studio，打开小林（`U10086`）的用户页，在「COA 权限」区选择“客户经营”Namespace 和 `data-analyst`。Studio 后端验证小周的会话和操作该管理入口的权限，然后通过服务认证并携带面向 COA 的短期管理员委托调用 COA。委托中的操作者始终是小周；请求中的授权对象才是小林。COA 验证调用服务及委托，再由原生授权器按小周的当前授权检查目标 Namespace 上的 `grantPermissions`。即使小周是 Studio 管理员，缺少这项 COA 权限也会收到 403。

```mermaid
sequenceDiagram
    actor Admin as 管理员小周
    participant Studio as Studio 用户页与后端
    participant API as COA 授权管理 API
    participant Cedar as COA 原生授权器与 Cedar
    participant DB as ExtendDB 资源角色映射表
    Admin->>Studio: 为小林授予角色，或选中已有直接授权并撤销
    Studio->>Studio: 校验小周的会话与管理入口权限
    opt Studio 校验通过
        Studio->>API: POST 或 DELETE，携带小周的受信委托
        API->>API: 验证 Studio 服务身份与委托，解析小周的 ID
        API->>Cedar: 小周能在客户经营 Namespace 执行 grantPermissions 吗？
        Cedar-->>API: 返回允许或拒绝
        alt COA 拒绝
            API-->>Studio: 403，授权记录无变更
        else COA 允许授予
            API->>DB: 校验域内角色后写入 U10086、Namespace UUID、data-analyst
            DB-->>API: 写入结果
            API-->>Studio: 返回已创建的直接授权及 grantId
        else COA 允许撤销
            API->>DB: 核对 grantId 与目标域后删除对应的直接授权
            DB-->>API: 删除结果
            API-->>Studio: 返回撤销结果
        end
        Studio-->>Admin: 显示操作结果，成功后重新读取 COA 授权列表
    end
```

- **接口与存储。** 授予调用 `POST /namespaces/{namespaceId}/grants`，目标主体为 `User / U10086`，角色为 `data-analyst`。撤销调用 `DELETE /namespaces/{namespaceId}/grants/{grantId}`，使用 COA 列表返回的授权 ID。COA 在 ExtendDB 的资源角色映射表保存成员授权，表名取自部署配置，本机示例为 `coa-poc-resource-role-mappings`。Studio 回读 COA 展示结果。参见[原生接口契约](../../../../models/src/main/smithy/grant.smithy)、[授权动作映射](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py)与[表名配置](../../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py)。
- **独立撤权。** 删除这条直接授权后，小林的 SDM 销售分析师角色仍然有效。若小林通过组或规则也获得同一 COA 角色，页面应分别显示“直接授权已撤销”和仍有效的来源。两端审计以同一请求 ID 关联小周、U10086、目标域、角色和结果。若调用超时，先回读 COA 的实际记录再确认结果。
- **实施边界。** 上述 COA 路由和 Cedar 动作已有定义。Studio 用户页、管理员身份委托及 COA 对该委托的验证属于拟新增能力。联调需确认授权写入与后续查询均使用统一用户 ID；已有按邮箱识别用户的部署需完成主体键适配。验收时还应使用仅管理其他 Namespace 的管理员发起授予和撤销，两次都应被 COA 拒绝。

### 可选的业务角色映射

默认可以只使用直接授权。需要批量配置时，管理员再选择哪些业务角色可推导出哪些 COA 原生角色。

Studio 管理映射规则。每条规则记录 Studio 实例、角色稳定编码、授权范围、目标 COA 原生角色、启用状态和版本。下表是建议模板，需由管理员确认后启用。

| Studio 角色示例 | COA 原生角色 | COA 作用域 | 授权条件 |
|---|---|---|---|
| 平台授权管理员 | `platform-admin` | GLOBAL | 单独授予全平台管理职责 |
| 平台审阅员 | `platform-viewer` | GLOBAL | 明确批准跨 Namespace 的查看和查询能力 |
| 客户经营负责人 | `namespace-owner` | 客户经营 UUID | 负责整个 Namespace 及授权管理 |
| 客户经营维护员 | `namespace-maintainer` | 客户经营 UUID | 已批准域内维护和授权管理职责 |
| 客户经营建模师 | `data-steward` | 客户经营 UUID | 可管理域内本体、指标和数据源 |
| 销售分析师 | `data-analyst` | 客户经营 UUID | 销售 Business 上的有效角色，数据限已授权模型 |

只选用[六个内置可授予角色](../../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py)。`default` 由系统加载。原生 `data-analyst` 可以查询，但缺少 `viewOntology`。原生角色中没有仅查看单一 Namespace 本体的专用角色，该需求保留为原生角色能力缺口。参见[原生权限矩阵](coa-native-authorization.md)。

### 启用映射时如何计算作用域

1. Studio 返回用户的有效角色及每条角色的作用范围，例如“销售分析师，仅 biz-sales”。角色和 Business 必须成对返回，禁止把两个独立列表做笛卡尔积。
2. COA 通过已验证的 Source 找到对应 Namespace，再匹配启用的规则。单个 Business 管理员身份不会自动获得整个 Namespace 的管理权。平台角色只接受显式 GLOBAL 规则。
3. 建议复用 COA 的 Group 授权。为每个版本化规则生成稳定组标识，按原生授权流程写入 Group、原生角色和目标作用域。请求时仅将当前生效且匹配用户范围的组写入 `PrincipalIdentity.groups`。规则变更先准备新授权，再切换生效版本并清理旧授权。未匹配规则时不授予额外角色。
4. Cedar 统一决定 COA 动作。域列表、资源详情、控制台与 MCP 使用同一身份和映射版本。管理页分别列出直接授权及各条映射规则的来源。撤销规则仅移除该规则产生的资格。若同一角色仍有直接授权或其他有效规则，页面应显示保留权限的来源。迁移时另行清理无效的历史授权。

**共享本体的可见范围**　原生本体管理权限作用于整个 Namespace。只允许接触销售模型的员工不应因需要查看一张表而获得 `data-steward`。若不同团队必须隔离本体结构，可按本体保密边界拆分 Namespace。查询产生的模型列表、工具描述、错误和结果也要按用户权限裁剪。

## 5. 首次登录与接口契约

### 员工密码单点登录与统一业务用户 ID

员工从 Studio 或 COA 任一入口选择密码登录，都进入同一 Casdoor 实例及组织。小林首次输入密码后，Casdoor 在他的浏览器中建立登录会话，并向发起登录的应用返回授权码。小林随后在同一浏览器打开另一个应用，该应用以自己的 Client ID 发起授权请求。只要 Casdoor 会话有效且满足认证策略，Casdoor 直接向第二个应用签发新的授权码，小林无需再输入密码。

Studio 与 COA 分别完成各自的授权码交换。Studio 建立自己的应用会话，COA 使用面向其 API 的访问令牌。两个应用通过受信身份绑定共同解析到 Studio 用户目录里的 `sys_user.id`。例如，小林原有的 ID 是 `U10086`，则两边的业务记录、角色关联和审计都使用 `U10086`。不同客户端的外部主体标识需要分别验证和关联。

**现有账号迁移。** 保留员工原有的 Studio 内部 ID 和角色，在切换入口前建立受信的 Casdoor 身份绑定。现有密码怎样继续使用需在实施时验证，可评估受支持的凭据迁移或委托验证。若两者均不可用，安排员工一次性设置统一登录密码。当前 Studio 本地密码入口只建立 Studio 会话，目标部署的员工密码入口须改为上述统一流程。

**验收。** 用已有账号的小林分别按 Studio → COA 和 COA → Studio 两个顺序验证。每轮从无会话的浏览器开始，只输入一次密码，两个应用各自建立会话，均识别为原有的 `U10086`，首次切换不产生重复用户。SDM 查询继续按该用户的实际数据权限执行。

```mermaid
sequenceDiagram
    actor Lin as 小林
    participant App as COA 控制台
    participant IdP as Casdoor 与企业微信
    participant API as COA API
    participant Studio as Studio 用户目录
    participant Policy as COA Cedar
    Lin->>App: 打开客户经营
    App->>IdP: OIDC 授权码与 PKCE 登录
    IdP-->>App: 扫码确认后返回授权码
    App->>IdP: 携带验证值兑换授权码
    IdP-->>App: 返回访问令牌
    App->>API: 请求可用 Namespace
    API->>API: 验证签名、用途、受众和时效
    API->>Studio: 解析受信身份和有效角色范围
    alt 尚未绑定
        Studio-->>API: 需要完成 Studio 开户或绑定
        API-->>App: 引导进入 Studio 首登流程
        App->>Studio: 按已有策略开户或绑定
        Studio-->>App: 完成后重新发起 COA 请求
    else 已停用
        Studio-->>API: 账号停用
        API-->>App: 拒绝访问
    else 已绑定且启用
        Studio-->>API: 用户 ID、角色范围和权限版本
        API->>Policy: 按用户直接授权和可选的有效组计算可用 Namespace
        Policy-->>API: 返回授权决策
        API-->>App: 返回允许访问的范围
    end
```

Casdoor 给两个应用的用户标识必须先做一致性验证。如果客户端间的 `sub` 不同，由 Studio 在已认证会话中完成受控关联。姓名和邮箱只用于展示。首次开户行为由 Studio 的自动开通开关及绑定流程决定，未完成关联前拒绝 COA 业务访问。

以下接口均为拟议契约。仅允许经过服务认证的调用者访问，用户身份来自已验证的委托上下文。请求中携带追踪 ID，调用端提供的普通用户 ID 或角色列表不能作为授权依据。

| Studio 内部接口 | 主要输入 | 结果及使用方式 |
|---|---|---|
| `POST /internal/v1/identity/resolve` | 受信 issuer、subject、组织及身份凭证 | 稳定用户 ID、账号状态、有效角色与范围、权限版本 |
| `POST /internal/v1/authz/check` | 用户委托、Business、资源类型与 ID、动作、可信环境 | 单项决策及原因，复用 Studio 决策服务 |
| `POST /internal/v1/authz/batch-check` | 同一委托下逐项列出模型、版本、字段和操作 | 按请求项返回结果和策略版本，缺项或版本不符时拒绝执行 |

建议由 Studio 在解析身份后签发短期、限目标服务的委托凭证，绑定员工、调用方、有效期和授权版本。服务间通过双向 TLS 认证。执行端按实际资源重新检查用户状态及策略，避免客户端伪造 `business_id` 或网络环境。身份令牌无效返回 401，无绑定、已停用或无权限返回 403，目录或决策依赖不可用返回 503。

### 同一位员工在 COA 和 SDM 中的用户 ID

以销售分析师小林为例，他在 Studio 用户目录中的 `sys_user.id` 为 `U10086`。在同一套 Studio 部署内，以这个稳定 ID 为准。COA 接受 Studio 解析出的 ID 作为 `PrincipalIdentity.user_id`，SDM 查询执行端从经验证的用户委托中取得同一 ID。企业微信员工标识和 Casdoor 的 `sub` 分别属于各自的身份系统，三者的字面值无需相等。

| 边界 | 收到的身份 | 小林的身份如何确定 |
|---|---|---|
| 企业微信 → Casdoor | 企业微信确认的员工身份 | Casdoor 关联自己的用户，向 COA 客户端签发含 `iss` 和 `sub` 的令牌 |
| COA → Studio 用户目录 | 已验证的 Casdoor 身份及受信客户端上下文 | Studio 在对应的身份源和组织下查外部身份绑定，读取启用的 `sys_user.id = U10086` |
| COA → SDM 查询服务 | COA 的服务身份及 Studio 签发、面向 SDM 的用户委托 | SDM 验证调用方、委托受众和有效期，取出 `U10086`，按该用户的当前数据权限执行 |

下图是拟议的端到端流程。Studio 已有 Casdoor 绑定和用户目录。COA 的身份解析接口接入、委托签发以及 SDM 的委托验证仍待联调。

```mermaid
sequenceDiagram
    actor Lin as 小林
    participant Web as COA 控制台
    participant IdP as Casdoor
    participant WeCom as 企业微信
    participant COA as COA API 与查询服务
    participant Dir as Studio 用户目录与授权服务
    participant SDM as SDM 查询执行端
    Lin->>Web: 打开客户经营 Namespace
    Web->>IdP: 发起 OIDC 登录（授权码与 PKCE）
    IdP->>WeCom: 发起企业微信认证
    Lin->>WeCom: 扫码并确认
    WeCom-->>IdP: 返回授权结果，供 Casdoor 获取员工身份
    IdP-->>Web: 经浏览器回调返回一次性授权码
    Web->>IdP: 提交授权码和 PKCE 验证值
    IdP-->>Web: 返回 COA 访问令牌
    Lin->>Web: 查询销售域的广东订单
    Web->>COA: 携带访问令牌提交查询
    COA->>COA: 验证令牌，取得受信 iss 和 sub
    COA->>Dir: 解析外部身份并检查账号状态
    alt 找到已绑定且启用的小林
        Dir-->>COA: U10086、有效角色及作用范围
        COA->>COA: 以 U10086 判定 Namespace 的 query 权限
        opt Cedar 允许查询
            COA->>Dir: 以经验证的小林身份申请 SDM 查询委托
            Dir-->>COA: 签发主体为 U10086、受众为 SDM 的短期委托
            COA->>SDM: 提交查询，附服务凭据和用户委托
            SDM->>Dir: 验证委托后按 U10086 核验账号与订单模型权限
            Dir-->>SDM: 示例授权范围为广东省
            SDM->>SDM: 应用行过滤后执行，记录 U10086 与追踪 ID
            SDM-->>COA: 返回授权范围内的订单结果
            COA-->>Web: 返回结果，审计记录同一用户和追踪 ID
        end
    else 身份未绑定或账号停用
        Dir-->>COA: 返回未绑定或停用状态
        COA-->>Web: 未绑定时引导 Studio 开户或关联，停用时拒绝
    end
```

**如何验收 ID 打通。** 用同一位小林分别从 Studio 和 COA 查询订单，核对两条路径均按 `U10086` 的权限返回相同范围的数据。在 COA 发起的同一次查询中，按追踪 ID 对照 COA 与 SDM 的审计记录，两端员工 ID 都应为 `U10086`。再换一位权限不同的员工，确认 SDM 随委托主体改变数据范围。委托缺失或失效时拒绝读取，Studio 停用小林后下一次受保护请求应被拒绝。

## 6. 跨 Business 查询与撤权

小林在客户经营 Namespace 有直接授予的 COA `data-analyst`，在销售 Business 有 SDM 销售分析师角色，可读取广东省订单。他请求“按销售额列出前十名客户和手机号”。即使订单、客户、售后三个库共用一份本体，COA 仍须检查本次计划引用的每个模型。

### 小林查询订单与客户时的两次判权

下图展示目标架构，假设小林已登录，两项角色均由管理员直接授予，未启用角色映射。

```mermaid
sequenceDiagram
    actor Lin as 小林
    participant COA as COA 查询服务
    participant Dir as Studio 用户目录
    participant Cedar as COA 原生授权服务
    participant SDM as SDM 执行与授权服务
    Lin->>COA: 查询销售额前十名客户及手机号
    COA->>Dir: 用已验证的登录身份解析当前账号
    Dir-->>COA: 账号启用，统一用户 ID 为 U10086
    COA->>Cedar: U10086 能在客户经营 Namespace 执行 query 吗？
    alt COA 拒绝
        COA-->>Lin: 缺少查询权限，请求结束
    else COA 允许
        COA->>Dir: 为 U10086 申请面向 SDM 的查询委托
        Dir-->>COA: 返回短期委托
        COA->>SDM: 携带委托查询订单和客户模型
        SDM->>SDM: 验证委托，按 U10086 检查两个模型及字段用途
        alt 客户模型等任一项未获准
            SDM-->>COA: 拒绝本次跨模型查询
            COA-->>Lin: 无权访问请求的数据
        else 参与模型均获准
            SDM->>SDM: 先过滤广东订单，再关联、汇总排名，按策略脱敏手机号
            SDM-->>COA: 返回获准结果
            COA-->>Lin: 展示广东范围内的前十名客户
        end
    end
```

**独立撤权验收。** 关闭角色映射，仅直接授予上表中的两个角色及示例所需模型权限。撤销 COA 角色后，从 COA 发起的请求应在调用 SDM 前结束，小林仍可在 Studio 查询原先获准的数据。重新授予 COA 角色，再撤销 SDM 侧的客户模型访问资格：COA 查询资格检查通过，SDM 拒绝跨模型查询，COA 角色记录仍有效。

### 数据执行与在途撤权

```mermaid
flowchart TD
    A([收到查询]) --> B{身份有效且 Cedar 允许 query?}
    B -->|否| X([拒绝并记录原因])
    B -->|是| C[解析本体版本及全部参与模型]
    C --> D{逐项核验来源、字段、运算及委托权限}
    D -->|任一缺失| X
    D -->|均获准| E{执行端能保证每个模型的行列策略?}
    E -->|否| X
    E -->|是| F[按各模型过滤行并限制字段用途]
    F --> G[关联、聚合、排名并按策略脱敏]
    G --> H{交付前权限和版本仍有效?}
    H -->|否| I[丢弃未交付结果] --> X
    H -->|是| J([交付结果并审计])
```

| 小林的权限变化 | 预期结果 |
|---|---|
| 仅有销售订单权限 | 可查询获准订单。涉及客户模型的原请求整体拒绝 |
| 新增客户模型授权，手机号必须脱敏 | 在广东省范围内计算前十名，手机号按 Studio 策略脱敏。售后数据仍不可读 |
| 执行期间撤销客户模型授权 | 分页前及交付前重新检查，停止后续读取，丢弃尚未交付的结果 |
| Studio 停用账号，Casdoor 令牌仍有效 | 下一次受保护请求被拒，旧会话不得恢复访问 |

SDM 执行器必须证明当前用户、模型版本、行过滤、受限列运算及掩码阶段符合策略。SQL 聚合资格和明细下载资格分别判断。若正式接口无法证明跨库 JOIN 前已执行各自策略，则关闭该跨库计划。参见[SDM 执行规格](../../../../openspec/specs/sdm-tier2-mcp/spec.md)和[连接器架构](../../coa-sdm-self-hosted-connector.md)。

**一致性与审计**　首期每次受保护请求重新解析账号与角色。撤权提交后发起的请求使用新版本，目录故障时禁止回退到旧组或账号文件。日志按追踪 ID 关联 Studio 用户 ID、规则版本、原生角色、Namespace、Source、模型版本、动作和拒绝环节，排除原始令牌、手机号及业务结果。

## 7. 迁移与验收

| 阶段 | 实施工作 | 上线条件 |
|---|---|---|
| 一　员工身份统一 | 注册 Casdoor 客户端，验证 HTTPS 和令牌契约，建立 Studio 身份适配器，核对旧 COA ID 与 Studio ID | 已有员工沿用原有获准范围，新员工首次关联幂等，错签发方、停用和未绑定均被拒绝 |
| 二　角色与本体统一 | 按 Source 建立 1∶N 归属，通过统一入口独立管理两套角色，按需启用映射并对照现有授权 | 一个 Namespace 扫描三个 Business，同名表可区分，单域管理员无跨域管理权，分析师可查询且无法读取本体结构 |
| 三　数据权限贯通 | 实现用户委托、逐模型检查、审计和撤权复核 | 两名权限不同的员工通过控制台、MCP 和 Studio 得到一致的数据范围。跨库越权、版本不符和执行中撤权均通过验证 |

**切换与回退**　先导出旧身份绑定、直接授权和组授权，逐人核对并保留迁移记录。按 Namespace 比对新旧决策，任何新增访问都需查明来源。切换时每个员工只使用一个生效的身份来源。遇到异常先暂停受影响的查询，回放最新停用和撤权记录后才可切回旧配置。无法确认授权一致时保持关闭。

**联调前需要确认的事实**　Casdoor 是否对两个应用提供稳定可关联的主体，Studio 是否可返回精确到业务域的角色关系，SDM 执行入口能否验证受托用户并在跨模型运算前落实策略。上述三项分别决定各阶段的开放范围。
