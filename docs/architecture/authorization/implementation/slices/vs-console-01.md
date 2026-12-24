# VS-CONSOLE-01 Web 登录与 Profile

**设计草案** · [权限体系开发规划](../../core/coa-oss-authorization-plan.md) · 前置切片 [VS-AUTH-02](vs-auth-02.md)

## 用户流程

用户打开本地控制台，经 Keycloak 登录后，右上角显示自己的邮箱。打开 Profile 可以看到姓名、邮箱、平台角色、各 Namespace 的授权和角色详情。退出后换另一个账号登录，页面只显示当前账号的信息。

## 页面与后端契约

| 页面依赖 | 本地接入 |
|---|---|
| [OIDCProvider](../../../../../packages/web-app/src/auth/OIDCProvider.ts) 和 [UserContext](../../../../../packages/web-app/src/auth/UserContext.tsx) | 使用本地运行时配置进入真实登录、回调与退出流程。页面从已登录用户读取姓名和邮箱 |
| [当前用户授权](../../../../../packages/web-app/src/api-hooks/use-list-principal-grants.ts) | 本地 API 适配层用已验证身份确定主体，优先复用原生 `ListPrincipalGrants`，从 ExtendDB 的 `PrincipalIndex` 分页汇总本人的直接与组授权，保留 GLOBAL 和域内作用域 |
| [ProfilePage](../../../../../packages/web-app/src/pages/ProfilePage.tsx) | 对接平台角色列表、当前用户可见的 Namespace 列表和域内角色详情，以公开 UUID 关联空间名称 |

本切片验证原生 `ListPrincipalGrants` 的复用范围。控制台仅调用原生 API 客户端，ExtendDB 连接配置由服务端持有。授权读取只允许本人范围。用户退出或身份切换时清除上一主体的授权、角色详情和已选空间缓存。请求失败显示可重试错误，成功返回空授权时显示空状态。

## 验收

- P01　完成登录、刷新页面及重新登录，姓名、邮箱和主体保持一致。
- P02　分别用平台角色、域内直接授权和组授权账号打开 Profile。核对跨页结果无遗漏、无重复，授权及角色详情与 ExtendDB 中的 `ResourceRoleMappings` 和 `Roles` 记录一致。
- P03　切换到无授权账号，确认个人资料可见，前一个账号的空间和授权均不可见。
- P04　撤销授权并确认写入后立即刷新 Profile，首次读取即不再显示该记录。模拟 ExtendDB 不可用或分页中断，页面显示读取错误，不展示旧数据、部分结果或无授权空状态。
