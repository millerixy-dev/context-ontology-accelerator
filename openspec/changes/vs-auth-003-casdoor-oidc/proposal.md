# Proposal

## Why

COA 已在 Keycloak 上验收授权码登录、访问令牌校验与本地主体绑定。SDM 集成需要验证同一条 Web 和 HTTP MCP 链路能否接入 Casdoor，并为后续企业首装提供依据。

## What Changes

- 通过 Mac 现有部署入口选择单个受信签发方，为 Casdoor 登记 Web 和 MCP 客户端、回调、API 受众及测试主体绑定。Keycloak 继续支持显式选择及现有配置。
- 优先调整签发端配置以满足既有令牌契约。自托管验证端仅为显式登记的 HTTPS 端点补齐信任装配。
- 用两种签发方的真实登录、拒绝用例和回退记录验收。企业默认切换归 VS-AUTH-009，Studio 共享账号归 VS-AUTH-004。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `local-oidc-authentication` 增加自托管签发方选择与 HTTPS 接入场景。

## Impact

涉及 Mac 配置、OIDC 信任配置读取和登录验收。沿用现有 Smithy API、PKCE 客户端、原生角色及 Cedar 策略。Mac 验收需要可使用的 Casdoor 实例、两个已登记客户端及测试用户。

本 change 是 [VS-AUTH-003](../../../docs/vertical-slices/casdoor-studio-identity-plan.md#vs-auth-003) 的实施提案。前置 VS-AUTH-02 已归档，见 [VS 台账](../../../docs/vertical-slices/registry.md)。
