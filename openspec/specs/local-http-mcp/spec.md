# local-http-mcp Specification

## Purpose

让多个已登记用户通过同一台本机上的 Streamable HTTP MCP 服务安全地发现本体。每次请求独立确认调用身份，使登录切换、凭据失效和依赖故障立即反映在访问结果中。

## Requirements

### Requirement: 本机显式启动受保护的发现入口

系统 SHALL 在显式启动后仅通过回环地址的 `/mcp` 提供无状态 Streamable HTTP 服务。入口 MUST 保持原生服务和现有 stdio 入口的独立性，仅向已认证且已绑定的用户开放只读发现工具。

#### Scenario: 初始化和枚举工具
- **WHEN** 已绑定用户通过标准 MCP 客户端完成 `initialize`、初始化通知和 `tools/list`
- **THEN** 工具列表仅含 `describe_schema` 及其公开参数和结果结构，初始化和列举均不查询角色、部署或图
- **AND** 直接请求未注册的工具不能执行其他业务操作或触发云端调用

#### Scenario: 缺少启动条件或请求对外监听
- **WHEN** 配置要求对外监听，或缺少必需的受信身份配置、授权端点配置、模型状态路径或只读凭据
- **THEN** 服务启动失败，不开放免认证入口
- **AND** 默认回环监听，显式指定 `0.0.0.0`、`::` 或其他非回环地址时在绑定端口前退出

#### Scenario: 访问来源先于身份检查
- **WHEN** Host 与服务监听目标不符，或 Host 合法但请求带有未获准的 Origin
- **THEN** 前者返回 HTTP 421 和 `HOST_FORBIDDEN`，审计值为 `host-forbidden`。后者返回 HTTP 403 和 `ORIGIN_FORBIDDEN`，审计值为 `origin-forbidden`
- **AND** 两者均带关联号，即使同时缺少凭据也在验签前终止，绑定、授权、部署和图读取均为零
- **AND** Host 合法且未携带 Origin 的本地客户端仍须通过认证

### Requirement: 本地客户端首次和续期只发送访问令牌

本地 MCP 客户端 SHALL 使用已登记的授权码与 PKCE 登录流程，对每个受保护的 HTTP 请求仅在 Authorization 头发送当前用户的 Bearer 访问令牌。客户端 MUST 隔离不同用户的登录和刷新结果。

#### Scenario: 登录和刷新后调用同一个服务
- **WHEN** 登录返回访问令牌和 ID Token，随后刷新成功并取得新的访问令牌
- **THEN** 首次调用使用登录所得访问令牌，续期后使用新访问令牌，两个请求都能以同一绑定主体完成发现
- **AND** ID Token、刷新令牌和授权码均不发送给 MCP 服务

#### Scenario: 续期失败或切换账号
- **WHEN** 令牌刷新失败、响应缺少访问令牌，或另一个账号开始登录
- **THEN** 该客户端停止复用之前的身份，新的有效访问令牌就绪前不发送受保护请求

### Requirement: 每次 HTTP 请求独立认证和解析绑定

服务 SHALL 对初始化、通知、列举、调用和其他抵达受保护端点的 HTTP 请求逐次验证唯一的 Bearer 凭据。服务 SHALL 仅接受本地 MCP 客户端获准使用的签发方与客户端组合，复用本地 OIDC 规则重新解析当前主体。连接、会话标识、请求编号、工具参数和元数据 MUST 不授予身份或权限。

#### Scenario: 有效请求后再提交无效凭据
- **GIVEN** 某连接已用有效用户的访问令牌成功调用过工具
- **WHEN** 后续请求缺少或重复认证头，使用过期、签名错误、签发方错误、受众错误的令牌，或改发 ID Token、仅限 Web 的令牌
- **THEN** 返回 HTTP 401、Bearer 认证质询和安全码 `AUTHENTICATION_REQUIRED`，绑定、授权、部署和图读取次数均为零
- **AND** 即使复用上次会话标识或请求编号，也不能恢复先前的认证结果

#### Scenario: 相同连接上的身份变化
- **WHEN** 先后在同一连接上使用 Alice 和 David 的有效访问令牌，随后禁用 David 再用其原令牌重试
- **THEN** 前两次分别按 Alice 和 David 的绑定处理，禁用后的首次请求返回 HTTP 403 和 `NAMESPACE_UNAVAILABLE`
- **AND** 未绑定或已移除的主体同样返回 403，均在角色与本体读取前终止

#### Scenario: 身份依赖不可用
- **WHEN** 无法取得必需的有效签名公钥、绑定存储不可读或可信身份配置损坏
- **THEN** 返回 HTTP 503 和 `SERVICE_UNAVAILABLE`，不分派工具、不沿用旧身份，不影响其他请求按各自条件重新认证

### Requirement: 传输失败与工具结果可分别追溯

系统 SHALL 对已分派的发现工具使用既有 MCP 结果契约，业务失败在工具结果中标记 `isError=true`。每次请求 MUST 有独立的服务端关联号。审计可核对失败阶段、主体别名、动作、目标域、授权决策和最终结果。

#### Scenario: 方法参数与发现工具输入的错误通道
- **GIVEN** 来源和身份检查通过
- **WHEN** `tools/call` 缺少必需的 `params.name`
- **THEN** 返回 JSON-RPC 顶层 `error` 和数值码 `-32602`，不生成工具结果
- **AND** 合法调用已命中 `describe_schema`，仅 `arguments` 对象中的工具输入无效时，返回顶层 `result`，其中 `isError=true` 且 `structuredContent.result.code` 为字符串 `INVALID_REQUEST`，顶层没有 `error`

#### Scenario: 同时发生授权拒绝与图服务故障
- **WHEN** 两个客户端使用相同 JSON-RPC 请求编号，一个请求未获授权，另一个已获准但读取失败
- **THEN** 两个请求的关联号不同，错误结果中的 `correlationId` 各自对应审计记录，可以区分拒绝和授权后的读取故障
- **AND** 错误文本与结构化错误内容一致，响应、日志和验收记录不泄露凭据、原始异常、完整声明、其他域数据或授权清单
