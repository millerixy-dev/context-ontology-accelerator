## ADDED Requirements

### Requirement: 自托管登录按部署配置选择受信身份平台

Mac 自托管部署 SHALL 支持选择 Casdoor 或 Keycloak。Web 与 HTTP MCP SHALL 各自使用已登记客户端，通过现有 PKCE 登录、令牌校验及主体绑定流程访问获准资源。

#### Scenario: 使用 Casdoor 登录
- **GIVEN** 部署选用 Casdoor，测试用户已按该 issuer 和 sub 绑定
- **WHEN** 用户分别通过 Web 和 MCP 客户端完成登录
- **THEN** Web 能打开已授权 Namespace，MCP 能在授权域执行受保护的发现操作，访问未授权域被拒绝

#### Scenario: 使用现有 Keycloak 配置
- **WHEN** 部署沿用现有 Keycloak 配置，或显式切回该配置并重新登录
- **THEN** 已绑定用户可在相同授权范围访问两个入口，Casdoor 令牌无法用于此配置

#### Scenario: 接受显式信任的 HTTPS 签发方
- **WHEN** 部署配置固定 HTTPS issuer、JWKS 和有效证书信任链
- **THEN** 仅该签发方的有效访问令牌可进入身份绑定查询，原有回环 HTTP 验收配置仍可使用

#### Scenario: 配置或依赖不满足受信条件
- **WHEN** 端点使用非回环 HTTP，或 JWKS 证书无效且无有效缓存可用
- **THEN** 拒绝启动该配置或按已有公钥依赖故障语义拒绝请求，不调用备用签发方，业务读取为零

#### Scenario: Casdoor 令牌契约不满足
- **WHEN** 令牌缺少获准客户端、独立 API 受众或该签发方登记的访问用途声明，或提交 ID Token、过期令牌
- **THEN** 返回 401，身份绑定与业务读取均为零

#### Scenario: Casdoor 客户端声明独立 API 受众
- **WHEN** Casdoor 客户端在授权与登录请求携带绝对 URI 的 `resource`
- **THEN** 访问令牌受众为该 API 受众，ID Token 受众仍为客户端 ID
- **AND** 未携带 `resource` 时访问令牌受众退化为客户端 ID，按 401 拒绝

## MODIFIED Requirements

### Requirement: 每次受保护请求独立验证访问令牌

本地 API SHALL 只接受一个有效的 Bearer 访问令牌。签名、允许的算法、精确签发方、非空主体、目标 API 受众、获准客户端、令牌用途和有效期必须全部匹配。令牌用途 SHALL 由受信配置为该签发方登记的声明名与期望值判定，声明值必须由签发方按令牌类型写入。认证失败时 MUST 在读取身份绑定、授权和业务数据前返回 401。

#### Scenario: 两个客户端使用各自的访问令牌
- **WHEN** Web 与 MCP 测试客户端分别提交由本地受信签发方为指定 API 签发的访问令牌
- **THEN** 两个请求均可进入身份解析，各自仅使用本次请求的已验证声明
- **AND** 单值 `aud` 必须等于目标 API，多值 `aud` 必须包含该 API，两种情况均要求 `azp` 标识获准客户端

#### Scenario: API 受众与客户端分别校验
- **WHEN** 令牌仅以客户端为受众、缺少 `aud` 但提供 `client_id`，或面向目标 API 却缺少 `azp`、`azp` 未获准
- **THEN** 单值和多值受众均适用同一规则，返回 401，身份绑定、授权和业务读取均为零

#### Scenario: 本地用途声明由签发方控制
- **WHEN** 令牌缺少受信配置为该签发方登记的用途声明，或其值不等于登记值，或同时包含与访问用途冲突的 `token_use`
- **THEN** 即使头部 `typ` 指示访问令牌也返回 401
- **AND** 具备正确用途和其他必需声明的访问令牌可使用通用 JWT 头类型
- **AND** ID Token 携带等于登记值的用途声明时，该令牌仍按 401 拒绝

#### Scenario: 有效期按零秒容差复核
- **GIVEN** 其余校验均通过，当前 UTC 时间为 T
- **WHEN** 必填 `exp` 等于或早于 T，或可选 `nbf` 晚于 T
- **THEN** 即使只相差一秒也返回 401
- **AND** 当 `exp` 晚于 T，且 `nbf` 缺省或不晚于 T 时，时间校验通过

#### Scenario: 错误令牌或用途混用
- **WHEN** 缺失或重复认证头、签名无效、算法不在允许列表、签发方错误、主体缺失、令牌过期、缺少过期时间或尚未生效
- **THEN** 返回 401，不继承上一请求的身份
- **AND** ID Token、刷新令牌、客户端不匹配、受众错误或只有客户端标识而无 API 受众的令牌同样被拒绝

