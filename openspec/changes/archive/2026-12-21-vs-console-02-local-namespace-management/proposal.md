# Proposal

## Why

[VS-CONSOLE-01](../../../../docs/architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md) 已完成登录和本人授权读取的验收，验收空间来自预置数据。按[权限体系开发规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)，管理员需要在本机创建真实 Namespace，指定自己或另一位用户为 Owner，让其登录后进入该空间，并为后续本体管理提供稳定的公开 UUID。

## What Changes

- 实现 [VS-CONSOLE-02](../../../../docs/architecture/authorization/implementation/slices/vs-console-02.md) 的创建、可见列表和详情流程。复用原生 Administration → Namespaces 页面和生成客户端，允许指定 Owner 邮箱，确认不可变语言，保留同一次提交的重试标识。
- 在本地 API 适配层显式启用 Namespace 管理。新增 `CreateNamespace` 和 `GetNamespace`，沿用 `ListNamespaces`、本人授权查询和域内角色详情。由服务端按操作调用 Cedar，仅允许平台管理员创建，Owner 从可信身份中唯一解析。
- 在 ExtendDB 中预留名称和 UUID，幂等登记 SQLite 域键，核对映射后通过事务一起提交空间、四个内置域角色副本、初始 Owner 授权与创建结果。覆盖并发、断点恢复和成功响应丢失。
- 按 N01–N07 验证管理员、指定 Owner 和无关用户的实际体验、隔离与数据一致性。保留仅启用 Profile 的只读模式和原生 AWS 部署。

## Capabilities

### New Capabilities

- `local-namespace-management` 定义本地控制台的创建、Owner 指定、授权边界、列表与详情可见性。
- `local-namespace-provisioning` 定义空间创建的唯一性、请求重放、双库登记、原子激活与故障恢复。

### Modified Capabilities

无。复用[本地身份](../../specs/local-identity/spec.md)、[OIDC](../../specs/local-oidc-authentication/spec.md)、[角色管理](../../specs/local-role-management/spec.md)、[Cedar](../../specs/cedar-authorization/spec.md)和[公开 UUID 映射](../../specs/ontology-lifecycle/spec.md)。沿用已归档的 [Profile 页面](../../specs/local-console-profile/spec.md)与[只读 API](../../specs/local-profile-api/spec.md)要求，仅在启用管理扩展时增加操作。

## Impact

- Web 影响 `packages/web-app` 的本地导航、创建表单、空间详情、选择器与 Profile 刷新。服务侧扩展[本地控制面包](../../../packages/local-control-plane/pyproject.toml)，接入 `coa-model-runtime` 的 LocalControl。
- 实施前复核 VS-CONSOLE-01 归档基线和代码锚点。复用本机 Keycloak、同一 ExtendDB 端点及持久化 SQLite，不要求运行 MCP、图存储或 AWS 服务。
- 本次不提供空间编辑、归档、删除、Owner 转移、通用授权管理及本体上传。保持 Smithy、生成物、原生 Lambda 和 Cedar 种子不变。
