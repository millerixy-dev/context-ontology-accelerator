# Proposal

## Why

[VS-AUTH-02 已验证](../../../../docs/architecture/authorization/implementation/slices/vs-auth-02-acceptance-report.md)本机 Keycloak 登录和服务端身份绑定，但验收页没有接通原生控制台。用户现在仍缺少从右上角进入 Profile、核对本人平台和各 Namespace 授权、撤权后立即确认结果的完整路径。

## What Changes

- 按[权限体系开发规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)交付 [VS-CONSOLE-01](../../../../docs/architecture/authorization/implementation/slices/vs-console-01.md)。在原生 Web 控制台显式启用本地配置，复用登录、回调、退出和 Profile 页面，控制面请求使用 Web 客户端的访问令牌。
- 用原生生成客户端接入本地 API 适配层。本次仅开放 `ListPrincipalGrants(me)`、`ListPlatformRoles`、`ListNamespaces` 和 `GetNamespaceRole` 四个读取操作。逐操作验证路由、授权、响应和原生 Handler 可复用范围。
- 从已绑定主体、已核验邮箱和有效组汇总本人的授权，按公开 UUID 关联可见空间和角色详情。完整分页、强一致撤权复核与身份切换隔离共同保证显示结果可信。
- 用真实浏览器、Keycloak 和 ExtendDB 验收 P01–P04，覆盖无授权、撤权首读、读取失败与恢复。保留 AWS 默认行为，Namespace 创建与 Owner 授权留给 VS-CONSOLE-02。

## Capabilities

### New Capabilities

- `local-console-profile` 覆盖本地控制台登录、本人资料和授权展示、会话隔离及刷新失败恢复。
- `local-profile-api` 定义 Profile 所需的只读控制面契约、本人授权范围、域内角色判权和撤权一致性。

### Modified Capabilities

无。沿用 [OIDC 认证](../../../specs/local-oidc-authentication/spec.md)、[可信身份](../../../specs/local-identity/spec.md)、[角色管理](../../../specs/local-role-management/spec.md)和 [Cedar 授权](../../../specs/cedar-authorization/spec.md)的现有约束，新增 Web 入口及其读取行为。

## Impact

- Web 侧影响 `packages/web-app` 的本地运行时配置、令牌提供器、Profile 和相关查询生命周期。保留原生 Smithy 模型、生成客户端及云端默认配置。
- 服务侧新增本地适配入口，复用 `packages/mcp-server` 下的本地身份与授权能力、`packages/control-plane` 的读取契约和共用策略。依赖本地 Keycloak、ExtendDB、生成的两份 OpenAPI 及隔离验收夹具。
- 无需运行 HTTP MCP、AWS 服务或图存储。此变更不提供写操作、管理他人的授权、本体管理或新的身份源。
