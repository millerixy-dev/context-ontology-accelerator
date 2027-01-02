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
- **WHEN** 令牌缺少获准客户端、独立 API 受众或签发端控制的访问用途声明，或提交 ID Token、过期令牌
- **THEN** 返回 401，身份绑定与业务读取均为零
