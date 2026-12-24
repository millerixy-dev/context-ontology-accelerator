# Proposal

## Why

[VS-AUTH-01](../../../../docs/architecture/authorization/implementation/slices/vs-auth-01-acceptance-report.md) 已验证受控 stdio 主体的授权，但用户尚不能通过本地账号把一次 HTTP 请求关联到同一主体。[权限规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)中的 VS-AUTH-02 要先打通真实 Keycloak 登录、令牌校验和本地主体解析，让后续控制台与 HTTP MCP 共用认证结果。

## What Changes

- 提供仅面向本机的 Keycloak 配置、授权码与 PKCE 登录验证页及受保护的只读验收端点。以真实用户登录，证明既有授权只在获准域生效。
- 本地 API 仅接受签名、签发方、API 受众、客户端、用途及有效期均匹配的访问令牌。区分登录用 ID Token 和调用 API 的 Access Token，验证签名密钥轮换和依赖故障。
- 在 VS-AUTH-01 的 ExtendDB 端点新增独立身份绑定表。受信操作员将精确的 `(issuer, sub)` 绑定到已登记主体，条件写入防止并发覆盖。登录不创建主体、角色或授权。
- 每次请求从可信配置重新解析启用状态、有效组和本地已核验邮箱，保留令牌中的域限制，再交给既有 Cedar 授权服务。验证主体禁用、移组、撤权和绑定读取失败。

## Capabilities

### New Capabilities

- `local-oidc-authentication` 定义本地交互登录、受保护请求的令牌验证、认证故障及域限制边界。

### Modified Capabilities

- `local-identity` 新增外部身份唯一绑定、并发冲突和请求级主体解析要求，保留原受控 stdio 和邮箱授权规则。

## Impact

- 在本地授权模块旁扩展请求身份适配器和受信管理命令，复用现有 SDK 端点、主体契约、授权表与策略。新增本地 Keycloak 运行依赖和隔离的联调夹具，原生 COA 模块与默认部署保持不变。
- 本切片用独立验证客户端证明两个调用方的令牌契约。原生 Web 请求当前使用 ID Token，MCP Proxy 也优先返回 ID Token。后续 VS-CONSOLE-01、VS-MCP-01 分别适配本地调用方，不放宽本地 API 的令牌用途检查。
- 不交付正式 HTTP MCP 服务、控制台 Profile、Namespace 管理或本体读写，不修改现有 Smithy 与 MCP 契约。
