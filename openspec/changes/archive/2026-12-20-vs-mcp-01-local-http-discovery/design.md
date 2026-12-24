# Design

## Context

[提案](./proposal.md)对应[权限规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)中的独立 HTTP MCP 入口。前置切片已分别验收[双域只读发现](../../../../docs/architecture/authorization/implementation/slices/vs-auth-01-acceptance-report.md)和[真实登录至 HTTP 探针](../../../../docs/architecture/authorization/implementation/slices/vs-auth-02-acceptance-report.md)。本次需要用同一个运行中的服务证明从登录到实际图查询的完整路径。

| 现有能力 | 复用点 | 需要补齐的部分 |
|---|---|---|
| [原生 MCP](../../../packages/mcp-server/src/coa_mcp/server.py#L97) | 无状态 Streamable HTTP、[工具签名](../../../packages/mcp-server/src/coa_mcp/server.py#L677)、[结果契约](../../../packages/mcp-server/src/coa_mcp/contracts.py#L213) | 默认实例注册多种工具，发现调用 Lambda。本地创建独立实例，只注册发现工具 |
| [本地身份](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_identity.py) | 已验证令牌、外部账号绑定、可信组和已核验邮箱 | [验收探针](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_probe.py#L90)限定测试 UUID、用锁保护共享服务，成功仅触发空探针。本次按请求装配授权服务并真正读图 |
| [受控 stdio](../../../packages/mcp-server/src/coa_mcp/authorized_stdio.py#L77) | 固定动作、Cedar 判权、[本地发现](../../../packages/mcp-server/src/coa_mcp/local_discovery.py) | stdio 在启动时绑定主体和域，HTTP 在每个请求中确定主体，在每次工具调用中绑定目标 |
| [原生代理](../../../packages/mcp-proxy/src/auth.ts#L134) | 标准 MCP 传输方式 | [首次登录](../../../packages/mcp-proxy/src/auth.ts#L287)与刷新都优先选择 ID Token。本地提供独立的访问令牌客户端示例 |

## Goals / Non-Goals

**Goals**

- 从同一地址支持不同用户交错、并发调用。允许用户切换到有权查看的其他 Namespace，逐次证明请求目标、Cedar 资源、当前部署与实际查询图集一致。
- 对照[传输规格](./specs/local-http-mcp/spec.md)、[发现规格](./specs/ontology-discovery/spec.md)和[身份错误映射](./specs/local-oidc-authentication/spec.md)，让客户端能区分重新登录、访问被拒、成功空结果与服务故障。

**Non-Goals**

- 只交付本机预登记客户端和单个发现工具。授权变更由现有 `coa-auth` 执行。当前切片不提供动态客户端注册、远程托管、通用代理改造、Namespace 枚举及图数据写入。
- 保留 VS00 测试补丁、VS01 离线入口、受控 stdio、OIDC 探针与默认 AWS 服务各自的启动方式。所有本地行为通过新增入口装配。

## Decisions

### 1. 显式启动单独的 MCP 服务

拟在 [MCP 包的命令入口](../../../packages/mcp-server/pyproject.toml#L27) 增加 `coa-local-http-mcp`，由 `coa_mcp.local_http` 创建独立的 `FastMCP(stateless_http=True)`，通过 `streamable_http_app()` 和 Uvicorn 提供 `/mcp`。原生模块导入时即初始化配置和注册工具，复用其启动模式与公开模型即可，避免导入全局服务器再删除路由。SDK 负责协议协商、通知、消息解析及传输生命周期。

| 运行输入 | 约束 |
|---|---|
| 监听与路由 | `--host` 默认 `127.0.0.1`，仅接受回环 IP。`0.0.0.0`、`::` 及其他非回环地址均在绑定端口前报错退出。显式指定可用端口，按实际监听地址和端口检查 Host，存在 Origin 时按批准来源精确匹配。关闭通配 CORS，拒绝通过转发头改写信任边界 |
| 信任配置 | `--oidc-config` 指向签发方、固定 JWKS、受众与客户端配置，`--trust-config` 指向本地主体配置。校验可读性、回环限制及可用的 MCP 客户端配置 |
| 权限存储 | 沿用 [endpoint.install](../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py#L117) 及现有绑定表配置，先安装环境再延迟导入 DAO、创建 SDK 客户端。绑定、角色和授权表名分别校验且共用一个 ExtendDB 端点 |
| 本体读取 | `--state` 指向现有模型状态目录，凭据来自 `COA_VS01_READER_USER`、`COA_VS01_READER_PASSWORD`。启动只校验本地配置、路径和凭据，具体部署在工具获准后读取 |

缺少必需配置时在监听前退出。无 `--subject`、固定 `--namespace-id` 或关闭认证开关。零售和物流 UUID 只属于验收数据。按仓库锁定的 MCP SDK 和工作区安装方式启动，做干净环境导入测试。共享发现模块当前经过 `coa_ontology.local` 别名加载 [model-runtime](../../../packages/ontology-engine/src/coa_ontology/local/control.py)，需明确本地运行依赖，防止开发机可编辑安装掩盖缺包。

### 2. 用独立的本地客户端完成首次调用和续期

在 `scripts/vs-mcp-01/` 配套可运行的客户端示例与验收驱动。复用 [Keycloak 客户端登记](../../../scripts/vs-auth-02/keycloak/realm-coa-local-test.json#L59)，使用 `coa-local-mcp`、`coa-local-api` 和精确回调 `http://127.0.0.1:8902/callback`。沿用[本地 OIDC 登录要求](../../specs/local-oidc-authentication/spec.md)，授权码配合 PKCE S256，校验 state、nonce 和回调。浏览器登录依次占用回调端口，完成后释放，各账号使用独立登录上下文。并发测试从凭据就绪后开始。

使用 Python MCP SDK 的 `streamable_http_client` 和 `ClientSession`，由各用户独立的 HTTP 客户端逐请求附加当前访问令牌。只向配置的本地 MCP 目标发送，禁止跨来源转发。令牌限会话内存，刷新成功后替换访问令牌并接受轮换后的刷新令牌。续期失败、登录取消或切换账号时清理该会话，重新登录。验收用例显式控制刷新时机，禁止自动重试掩盖首次失败。既有[登录脚本](../../../scripts/vs-auth-02/acceptance/login.py#L181)仅供参考，其单一测试用户及令牌输出方式不直接用于多用户取证。

### 3. 在 HTTP 边界解析本次身份

```mermaid
sequenceDiagram
    participant C as MCP 客户端
    participant H as HTTP 请求认证
    participant I as OIDC 与本地主体
    participant T as describe_schema
    participant A as ExtendDB 与 Cedar
    participant D as LocalControl 与 Fuseki
    C->>H: POST /mcp + Bearer
    H->>I: 验证令牌并读取当前绑定与主体
    alt 凭据无效、主体拒绝或身份依赖故障
        H-->>C: HTTP 401 / 403 / 503
    else 身份已确认，调用发现工具
        H->>T: 本次 RequestIdentity 与关联号
        T->>T: 校验参数和令牌域限制
        opt 目标在允许范围内
            T->>A: require(principal, viewOntology, UUID)
            opt 明确获准
                T->>D: resolve_schema(同一 UUID)
                D-->>T: 当前发布的本体或读取错误
            end
        end
        T-->>C: MCP 工具结果
    end
```

以纯 ASGI 包装器保护整个 `/mcp`，透传 lifespan。先生成请求关联号，再依次校验 Host、Origin 和凭据。包装器在 SDK 处理之前统一返回来源拒绝的安全码并记录审计，保留 SDK 自身的传输保护。检查原始 HTTP 头中的 Authorization 数量，重复、缺失、合并多值或格式错误均拒绝。认证同样覆盖初始化、通知、列举和传输端点的其他请求。禁止从 URL、Cookie、`Mcp-Session-Id`、`_meta` 或反向代理自报头获取主体。参考 [MCP 传输](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)和 [MCP 访问令牌使用规则](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)。

1. 复用 [LocalAccessTokenValidator.validate](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py#L215) 的签名、受众、用途、时钟和签发方校验。其 [allowed_clients 参数](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py#L305) 会替代原配置的客户端集合。因此先按各签发方自身配置验证，再要求验签后的 `client_id` 属于 MCP 路由许可集合，默认仅 `coa-local-mcp`。两次检查均在查询绑定前完成。拒绝仅限 Web 的令牌及错误签发方与客户端组合。
2. 将 `VerifiedAccessToken` 传给 [OidcIdentityProvider.resolve](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_identity.py)。通过工厂逐请求创建绑定 DAO，重读本地主体、有效组与已核验邮箱。仅把不可变 `RequestIdentity` 和服务端生成的关联号放入本次 ASGI 请求的独立 state，通过 FastMCP 的 `ctx.request_context.request` 获取。禁止向模型参数、全局变量、连接缓存或会话存储写入身份。缺少可信上下文时拒绝执行。
3. 共享只读配置和按签发方隔离的公钥缓存。同步验签取钥、DAO 与发现读取使用有界工作线程和超时。每次调用独立创建 [授权服务](../../../packages/mcp-server/src/coa_mcp/local_auth/runtime.py)，避免复用探针的全局锁和非线程安全 DAO。测试在并发调用中刻意交错两个请求，并核对异常或取消后后续请求仍隔离。

### 4. 一次调用只使用一个目标 UUID

沿用 [MCP 参数](../../../packages/mcp-server/src/coa_mcp/authorized_stdio.py#L110)及 `DescribeSchemaToolResult`。FastMCP 可在参数模型转换时忽略额外字段，现有 [Cypher 参数检查](../../../packages/mcp-server/src/coa_mcp/server.py#L2129) 已说明这一点。本设计将 SDK 识别出合法 `tools/call` 且命中已注册的 `describe_schema` 视为工具分派边界。此时局部适配器在 `call_tool` 中校验原始 `arguments` 对象，再做模型转换并调用发现函数。校验失败直接构造工具错误结果，避免抛出异常后只剩 SDK 的文本错误。

| 参数 | 规则 |
|---|---|
| `namespaceId` | 必填，使用 [validate_public_uuid](../../../libs/model-runtime/src/coa_model_runtime/control.py#L195) 校验小写 UUID v4，拒绝域键和自动改写 |
| `maxResults` | 正整数，默认 100，沿用 stdio 上限 500，拒绝布尔值冒充整数 |
| `includeProperties` | 布尔值，默认 true |
| `classFilter` | 省略或 null 表示无过滤，字符串沿用完整 IRI 或以 `#`、`/` 结尾的前缀语义 |

入口校验通过后，目标 UUID 在本次调用内固定。受控 stdio 另有启动域相等检查，HTTP 以当前令牌的 `allows_namespace` 约束请求目标。命中限制即在角色查询前拒绝。通过限制后使用服务端固定的 [viewOntology 映射](../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L58)，将现有主体和目标 UUID 交给 [AuthorizationService.require](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L61)。复用其[候选基表复核](../../../packages/mcp-server/src/coa_mcp/local_auth/review.py)、角色投影和策略快照。直接走原生 Lambda 授权链会绕开本地的撤权复核。

仅 `Decision.allowed` 为真且结果为 `ALLOWED` 时调用一次 [resolve_schema](../../../packages/mcp-server/src/coa_mcp/local_discovery.py)，对应规划中的 `SchemaDiscoveryService` 职责。用同一 UUID 解析域键、当前部署、发布图清单与回环只读端点。复用 [Jena 读取器](../../../libs/model-runtime/src/coa_model_runtime/jena.py#L290) 的跨域检查和完整命名图核验。读取完成后使用 `to_tool_result` 转换成功结果。若 `DiscoveryResult.error` 有值，按既有错误码附加本次关联号。所有预期读取异常均转为安全错误，避免 SDK 把内部异常文本回传。

### 5. 区分传输错误和工具错误

来源和身份检查在 HTTP 层完成，拒绝响应只含安全码、固定消息和关联号，401 附带 `WWW-Authenticate: Bearer`。缺少 Origin 的本地非浏览器客户端继续执行认证。来源拒绝使用本地 HTTP 错误码及专用 `reject_layer`，不记录原始头值，也不扩展 COA 工具错误枚举。

通过认证后先检查 [JSON-RPC 请求结构](https://www.jsonrpc.org/specification#error_object)和 MCP 方法参数，再按第 4 节检查工具输入。[工具执行错误](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling)由 [semantic_error_result](../../../packages/mcp-server/src/coa_mcp/contracts.py#L222) 返回。JSON-RPC 顶层含 `result`，其中 `isError=true`，`content[0].text` 解析后的 JSON 与 `structuredContent.result` 一致。现有 HTTP 验收探针继续使用原状态码。

| 停止位置 | 客户端结果 | 验收重点 |
|---|---|---|
| Host 与监听目标不符 | HTTP 421，`HOST_FORBIDDEN` | `reject_layer=host-forbidden`，认证及下游调用为零 |
| Host 合法、Origin 未获准 | HTTP 403，`ORIGIN_FORBIDDEN` | `reject_layer=origin-forbidden`，即使缺少令牌也先拒绝来源，认证及下游调用为零 |
| 缺失或无效凭据 | HTTP 401，`AUTHENTICATION_REQUIRED` | 绑定与后续读取均为零 |
| 未绑定、主体移除或禁用 | HTTP 403，`NAMESPACE_UNAVAILABLE` | 角色和本体读取为零 |
| 必需公钥、绑定或可信配置不可用 | HTTP 503，`SERVICE_UNAVAILABLE` | 不分派工具 |
| JSON-RPC 请求结构无效或 MCP 方法参数不合规 | 保留 SDK 的顶层 `error` 和数值码。例如 `tools/call` 缺少 `params.name` 时为 `-32602` | 不生成工具结果。JSON-RPC 的 `-32600` 表示无效请求对象，与下行 COA 字符串码各自独立 |
| 已识别 `describe_schema`，其参数对象缺少 `namespaceId`、字段值非法或出现额外参数 | 工具结果 `isError=true`，`structuredContent.result.code` 为字符串 `INVALID_REQUEST` | `reject_layer=invalid-request`，不返回顶层 `error`，不判权、不读部署或图 |
| 令牌限制或 Cedar 拒绝 | MCP `NAMESPACE_UNAVAILABLE` | 前者不查角色，两者均不读取部署或图 |
| 授权读取或策略失败 | MCP `SERVICE_UNAVAILABLE` | 身份已解析，部署和图读取为零 |
| 获准后未登记或未部署 | MCP `NAMESPACE_UNAVAILABLE` | 可读取控制库，图查询为零 |
| 控制库异常、图集不完整或 Fuseki 故障 | MCP `SERVICE_UNAVAILABLE` | 保留失败阶段，禁止部分结果和旧版本 |
| 成功或无匹配 | MCP `OK` 或 `EMPTY` | 返回 `classes` 与 `ontologyVersion` |

每个请求生成独立关联号，响应头传回，工具错误同时携带 `correlationId`。内部按相同编号记录可用的主体别名、经验证的目标、动作、`reject_layer`、授权决定和最终结果。复用 [VS-AUTH-02 审计语义](../../specs/local-oidc-authentication/spec.md)和 [Decision.reject_layer](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L45)。禁止记录令牌、原始声明、授权表内容、连接位置、原始参数和异常堆栈。

验收专用观察器按请求分别计量绑定、授权读取尝试、LocalControl 打开及实际 Fuseki 请求，按预置别名或清单摘要核对目标范围。候选条数和授权探针次数不能证明实际读图次数。成功的授权决定与最终发现失败分别保留。避免在共享进程靠全局计数前后差推算并发请求归属。

### 6. G01–G06 验收安排

复用 [VS-AUTH-01 夹具](../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py#L71)和[双域联调方案](../../../scripts/vs-auth-01/run_group5.py#L154)。在独立的 Keycloak 测试 realm 登记并显式绑定 Alice、David、Bob，按实际 `iss + sub` 区分账号。Alice 的 Owner 授权依赖可信配置中的已核验邮箱，David 以直接 steward 身份访问物流，Bob 仅依赖零售组。先用各域获准主体确认两域都有活动部署且图集可读。

| 用例 | 执行方法与可判定证据 |
|---|---|
| G01 | 同一 HTTP 进程，两个独立会话并发覆盖 Alice、David × 零售、物流四格，另用同一连接轮换 Bearer。核对同 IRI 的 Order 在零售有 `orderId/amount`，物流有 `shipmentId/route`，交叉请求均拒绝且读图为零 |
| G02 | 成功后原连接依次提交缺失、重复、过期、错误签发方、错误受众、错误签名、ID Token 和 Web 凭据。用原始 HTTP 观察 401、质询及零绑定，合法后续请求可恢复 |
| G03 | 同令牌换域，另设有权访问两域的主体，先证明双域成功，再签发仅限零售的令牌，验证物流在角色查询前被拒。单独覆盖管理员、冲突域声明和越权参数 |
| G04 | Bob 成功后通过另一个操作进程精确撤销组授权。以写入确认为起点，用已就绪客户端和同一令牌立即重试，首读必须拒绝。首次结果落盘后才观测 GSI，分别记录撤销和重授的首次结果及可观测收敛时间。另测独立授权保留 |
| G05 | 真实受控 stdio 按相同主体和 UUID 启动，在相同部署、参数及等效身份范围下比较两入口。对照允许、拒绝、空结果、属性开关、过滤和限量，按完整 IRI 比较关系及版本。B 仅发布及切换到 B 后各测一次 |
| G06 | 先成功，再在独立验收环境保持绑定表可读，定向使授权表不可读，验证原令牌能解析主体、授权读取失败、工具返回 `SERVICE_UNAVAILABLE`。服务整体停机只覆盖身份失败。补充后页、基表和策略故障注入，恢复后再请求 |

## Risks / Trade-offs

- **FastMCP 的入参转换或上下文传播随版本变化** → 使用仓库锁定的 SDK，通过真实 HTTP 客户端核对调用上下文、工具输入输出和拒绝结果，同时保留原始 HTTP 断言。
- **单一测试账号掩盖多用户串域** → 使用独立登录、已核验邮箱与不同属性的同名类，审计按请求号关联。仅增加带不同登录名的模拟请求无法满足 G01。
- **索引延迟和故障点混淆结论** → 首次请求前禁止等待、轮询、清缓存、重连或自动补发。若索引首次观测已收敛，仅记录观测上界。缺少目标阶段证据的用例标为未验证。

## Migration Plan

沿用已有角色表、授权表、绑定表和本地模型状态，使用独立端口显式启停。先核对资源归属并准备隔离夹具，再联通只读工具，最后执行撤权和故障用例。按[切片验收表](../../../../docs/architecture/authorization/implementation/slices/vs-mcp-01.md)记录版本、复现命令、真实联调和注入范围。回退时停止新增客户端和服务，仅清理本次创建的测试资源，保留原有实例和数据。
