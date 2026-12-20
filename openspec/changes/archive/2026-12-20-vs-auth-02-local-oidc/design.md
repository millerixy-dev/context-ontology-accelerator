# Design

## Context

[提案](./proposal.md)承接已归档的[本地身份](../../specs/local-identity/spec.md)、[角色管理](../../specs/local-role-management/spec.md)和 [Cedar 授权](../../specs/cedar-authorization/spec.md)。VS-AUTH-01 已实现文件身份、ExtendDB 授权读取、撤权复核和策略快照。新增的外部登录需要先确定凭据属于谁、可用于哪个入口，再交给已有服务。验收范围见[本地 OIDC](./specs/local-oidc-authentication/spec.md)与[外部身份绑定](./specs/local-identity/spec.md)。

## Goals / Non-Goals

**Goals**

- 让一个已登记用户在本机完成交互登录，用真实令牌访问受保护的验收端点。比较同一主体的 HTTP 与受控 stdio 授权结果。
- 两种调用方共用令牌验证和绑定规则。把身份校验失败、主体无权和依赖故障区分开，给出可重跑的 I01–I06 证据。

**Non-Goals**

- 不发布通用 HTTP 网关、正式 MCP 路由、Profile 页面或本体管理 API。验收客户端与探针仅限本机，禁止注册到原生服务器或部署模板。
- 不改动默认 AWS 客户端、原生 JWT 验证器、stdio 模式和 Cedar 规则，不把 Keycloak 组同步成另一套角色库。此期不提供自助绑定、跨账号迁移或全局单点登出。

## Decisions

### 1. 以真实授权码登录检验本地 API 契约

用单独的 Keycloak 测试 realm、两个公共客户端和一个独立 API 受众。建议客户端名为 `coa-local-web`、`coa-local-mcp`，受众为 `coa-local-api`。两客户端分别登记精确回调路径和来源，禁用通配回调、隐式流程及密码直授。用同一 realm 的稳定主体标识验证两个客户端的登录。服务和回调仅监听回环，明文 HTTP 仅限隔离的本机开发环境。

验收页与浏览器测试放在 `packages/web-app/tests/vs-auth-02/`，复用 [OIDCProvider](../../../packages/web-app/src/auth/OIDCProvider.ts) 使用的 `oidc-client-ts` 和本包 Playwright 依赖。独立的 `playwright.config.ts` 只收集 `*.pw.ts`，与[常规浏览器套件](../../../packages/web-app/playwright.config.ts#L24)和 [Vitest](../../../packages/web-app/vitest.config.ts#L62) 分开运行。客户端生成并校验 state、nonce，使用 PKCE S256，验证登录结果的签发方及客户端受众。令牌保留在测试会话内，回调后清除 URL 中的临时参数。取消、重放和校验失败均清理未完成的会话。

| 调用方 | 仓库现状 | 本地接入约定 |
|---|---|---|
| Web | [控制面客户端](../../../packages/web-app/src/components/ControlPlaneClientProvider/index.tsx#L56)调用 `getIdToken()`。[OIDCProvider](../../../packages/web-app/src/auth/OIDCProvider.ts#L138) 也提供 `getAccessToken()` | 验收页发送访问令牌。VS-CONSOLE-01 通过本地客户端装配选择访问令牌，ID Token 仅供登录会话使用 |
| HTTP MCP | [代理登录及刷新](../../../packages/mcp-proxy/src/auth.ts#L134)优先选择 ID Token，[原生解析器](../../../packages/mcp-server/src/coa_mcp/auth/claims.py)依赖原生身份字段 | 以 MCP 测试客户端独立登录。VS-MCP-01 在本地调用方的首次及续期请求中均选择访问令牌 |
| stdio | 操作员绑定主体和域 | 沿用现有入口，不接收 HTTP 凭据或共享登录会话 |

本切片在测试 realm 新增自定义声明 `coa_token_use`。两个公共客户端通过受信的固定值映射器仅向访问令牌写入字符串 `access`，并通过受众映射器加入目标 API。禁止从用户属性取值。验收时只记录声明名称和判断结果。参见 [Keycloak 受众配置](https://www.keycloak.org/docs/latest/server_admin/#_audience)、[JWT 用途隔离](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.12)、[OAuth 安全实践](https://www.rfc-editor.org/rfc/rfc9700.html#section-2.1.1)和 [OIDC 授权码流程](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth)。

### 2. 扩展原生验签能力，收紧本地访问令牌约束

在 `coa_mcp.local_auth` 旁增加协议无关的 OIDC 适配器。受信配置给出签发方、固定 JWKS 地址、允许的客户端和非空 API 受众。启动时按 [Keycloak 发现文档](https://www.keycloak.org/securing-apps/oidc-layers)核对元数据。地址限定到批准的回环来源和 realm 路径，禁止代理、重定向或请求声明引导的外部访问。多签发方只在预登记配置中精确匹配，未经验证的声明至多用于选择已知配置。

1. 入口只取单个 Bearer 头，拒绝缺失、重复、格式错误的凭据。入口路由指定允许的客户端，不能由调用者传入客户端白名单。
2. 使用 [OIDCTokenAuthorizer](../../../libs/common/src/coa_common/auth/oidc_authorizer.py#L14) 继承的 [TokenAuthorizer.verify_claims](../../../libs/common/src/coa_common/auth/token_authorizer.py#L152)，指定受信签发方、API 受众和 `require_id_token=False`，复用 RS256 验签。签名通过后精确核对 `iss`、非空字符串 `sub` 和下表各项。任一失败返回 401，绑定、授权及业务读取均为零。

| 校验项 | 本地 API 的接受条件 |
|---|---|
| 用途 | 必须有 `coa_token_use=access`。[原生验证器](../../../libs/common/src/coa_common/auth/token_authorizer.py#L301)仅在 `require_id_token=True` 时依据 `token_use` 和 JOSE 头 `typ` 拒绝访问令牌。本地 API 不要求特定的头部 `typ` 值。头部或载荷中的 `typ` 以及 `token_use` 均不能替代本地用途声明。若同时有 `token_use`，其值也必须是 `access`。 |
| 时间 | [原生解码](../../../libs/common/src/coa_common/auth/token_authorizer.py#L298)保留 30 秒容差。本地适配器在验签后读取一次 UTC 时间，按 **0 秒容差** 复核。必填 `exp` 满足 `now < exp`，可选 `nbf` 存在时满足 `nbf <= now`。二者均按 NumericDate 校验。 |
| API 受众 | `aud` 必须是目标 API 字符串或包含它的非空字符串数组。拒绝仅指向 Web 或 MCP 客户端的受众。即使[原生回退](../../../libs/common/src/coa_common/auth/token_authorizer.py#L307)命中 `client_id`，缺少 `aud` 仍返回 401。 |
| 客户端 | 无论受众个数，`azp` 必须是当前入口准许的客户端 ID。验收入口允许两个登记客户端，实测时逐一核对 `azp` 等于发起登录的客户端 ID。 |

[OIDC Core](https://openid.net/specs/openid-connect-core-1_0.html#IDToken) 将 ID Token 的 `azp` 定义为可选。上表约束的是本地 API 的访问令牌。以 Keycloak 26.4.7 为例，签发时将[客户端 ID 写入 issuedFor](https://github.com/keycloak/keycloak/blob/26.4.7/services/src/main/java/org/keycloak/protocol/oidc/TokenManager.java#L891)，随后[映射为 azp](https://github.com/keycloak/keycloak/blob/26.4.7/core/src/main/java/org/keycloak/representations/JsonWebToken.java#L58)。任务 5.2 用选定的镜像和 realm 验证两个客户端的实际令牌。若缺少 `azp`，修正签发配置后重测。

#### 公钥缓存与故障处理

本地适配器覆盖[公钥选择钩子](../../../libs/common/src/coa_common/auth/token_authorizer.py#L271)，按 issuer 隔离密钥集，建议有效期 300 秒。按下表处理 `kid`，合并同一签发方的并发刷新并限频。每次请求最多触发一次刷新。成功时整组替换，失败时保留原到期时间。

| 当前签发方的缓存状态 | 行为 |
|---|---|
| 有效且命中 | 直接验签，即使 JWKS 暂时不可用也继续使用该键。无效签名返回 401。 |
| 缓存为空、已到期或未命中 | 从配置的 JWKS 地址刷新。成功后使用新集合，仍缺少目标键返回 401。 |
| 需要刷新但 JWKS 不可用 | 当前请求返回 503。其他请求仍可使用有效期内的匹配键。禁止使用过期键或跨签发方取键。 |

#### 域限制

识别原生支持的 `namespaces`、`custom:namespaces`、`scl_namespaces`。本地约定值为公开 UUID v4 字符串数组，缺失或空数组不额外限制。存在多个别名时规范化后的集合必须一致，类型错误、非法成员或冲突返回 401。非空列表只收窄可访问域，即使是平台管理员也要执行。

### 3. 用独立映射保留本地授权归属

通过既有 [ExtendDB 配置](../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py)接入同一受控端点，新增独立绑定表，表名不得与角色表或授权表冲突。用原样的 `iss` 作字符串 PK、`sub` 作字符串 SK，记录稳定的 `principal_id`、创建时间和受信操作员标识。两键精确比较，不拼接或按邮箱归一化。绑定唯一性按外部二元组约束，没有隐式的邮箱合并或反向唯一假设。

- 在 [coa-auth](../../../packages/mcp-server/src/coa_mcp/local_auth/cli.py) 下扩展显式的 `oidc init` 与 `oidc bind` 操作。前者幂等初始化绑定表，不重写原有角色、授权及用户。后者只允许受信操作员使用，经 Keycloak 管理端核对外部二元组，并核对本地主体存在且启用。首位管理员也须显式绑定到已有管理员主体。普通登录无写权限。
- 通过 [DynamoDBDAO](../../../libs/common/src/coa_common/dao/dynamodb.py) 的条件写入防止并发覆盖。条件冲突后强一致读回，同目标为幂等成功，异目标报告冲突并保留已有行。无法确认结果时只报告不可用，允许按同一输入重试。写入与主体文件不共享事务，每次使用时重查主体。
- 请求按主键执行 `get(consistent_read=True, raise_on_missing_table=True)`。缺行返回 403，缺表、不可读、绑定结构损坏返回 503。禁止按邮箱、用户名或原始 sub 猜测授权键。

### 4. 请求身份衔接 VS-AUTH-01

[现有 IdentityProvider](../../../packages/mcp-server/src/coa_mcp/local_auth/identity.py#L45) 的 `resolve()` 不接受请求。新增 HTTP 专用 `OidcIdentityProvider.resolve(context)`，不改变 stdio 接口。外部二元组映射到本地 ID 后用请求内 `FileIdentityProvider(path, bound_user_id).resolve()` 读取当前状态、有效组和已核验邮箱。检查返回的 `user_id` 与绑定一致。令牌中的姓名、邮箱仅供后续展示，组、角色及其他自报权限不进入判权。

返回不可变的请求上下文，携带现有 `PrincipalIdentity` 和已验证的域限制，不保存原始令牌。上下文提供统一的目标域检查，先核对已验证限制，再把主体和服务端固定的动作与 UUID 交给 [AuthorizationService.require](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L61)。必须检查返回的 `Decision.allowed` 和错误码。仅允许共享不可变配置与公钥缓存，不跨请求保存身份、绑定结果、组和判权结果。同步 SDK 与授权调用在异步入口中使用有界工作线程并隔离非线程安全的 DAO 实例。

### 5. 以只读探针验收登录和域权限

独立测试进程仅在回环地址提供同源验证页与 `GET /_verify/namespaces/{namespaceId}`。白名单域为 VS-AUTH-01 的零售与物流 UUID。服务端固定动作 `viewOntology`，允许时探针只接收目标 UUID 一次，不读取图或模型。返回最少的测试主体别名、请求号、目标域及决策，不发布角色清单。这条路径不加入 Smithy、正式 Web 或 MCP 路由。

入口在授权前自行记录审计阶段和 `reject_layer`。调用授权服务后直接沿用 [Decision.reject_layer](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L45)。这些字段仅供内部审计。

| 情形 | HTTP 结果 | `reject_layer` | 停止位置 |
|---|---|---|---|
| 合法用户且获准 | 200 | 空字符串 | 一次目标域探针 |
| UUID 格式错误 | 400 | `invalid-request` | 不进入判权 |
| 认证头或令牌无效 | 401 | `authentication-failed` | 不查询绑定表、授权或业务 |
| 未绑定、本地主体移除或禁用 | 403 | `identity-denied` | 不读取角色或执行探针 |
| 非空域限制不符 | 403 | `namespace-restricted` | 在角色查询前终止 |
| 本地授权拒绝 | 403 | `cedar-denied` | 保留授权决策，探针为零 |
| 必需公钥、绑定、可信配置或授权依赖不可用 | 503 | `service-unavailable` | 在故障点终止，探针为零 |

验收分别记录绑定、角色和探针读取计数，不把合法的拒绝当作依赖失败。记录请求号、阶段、测试主体别名、结果与计数，禁用含回调查询串的访问日志、浏览器持久化跟踪和敏感截图。错误不得回显认证头或原始异常。

## Risks / Trade-offs

- **旧令牌在 IdP 登出后仍可能有效** → 本期采用离线验签，不承诺 Keycloak 登出即时吊销。依靠短期访问令牌和本地主体实时禁用，验证同一有效令牌在本地禁用、移组及撤权后的行为。
- **客户端间主体标识不同** → 验证两个测试客户端的真实 `iss` 与 `sub`。若启用成对主体标识，须由操作员分别核实绑定，禁止根据相同邮箱合并。
- **原生验证器升级** → 回归公钥选择、受众、超期和令牌用途。出现不兼容时阻断本地认证路径，不修改默认验证行为或回退到未验证声明。

## Migration Plan

先在隔离状态下准备 Keycloak 和 ExtendDB，显式初始化绑定表并绑定测试用户，完成 I01–I06、轮换、并发和撤权取证。复用既有部署时只做增量绑定。回退时停用本地验证入口，按运行清单仅清理本次创建的容器、卷、realm 和测试表。原有绑定、授权数据、可信配置、默认服务和受控 stdio 均保留。
