# Proposal

## Why

现有原生 Ontology Engine 自托管装配已经能够通过原生 API 执行本体发布和部署，但 Namespace 仍需夹具登记，入口未绑定原生控制面的角色和授权 API，导致原生 Identity 页面成员读取失败、Platform role 列表为空。依据[已评审的一期方案](../../../docs/architecture/authorization/core/coa-native-namespace-identity-design.md)，补齐原生控制面入口，使管理员通过原生 UI 创建 Namespace 和管理人员授权，并将新域直接用于原生本体流程。

## What Changes

- 保护 COA 0.4 原生基线 `9318d98a` 的 Web、Smithy、原生授权器、NamespaceService、Roles/Grants handlers、Cedar 策略和 Ontology Engine。复用 `vs-ontology-engine-local-backend` 的自托管入口及中间件，通过新增外围路由绑定接入原生控制面。
- 支持原生 Administration → Namespaces 创建、列表与详情，保留原生显示名推导机器名、登录邮箱作为 Owner、语言确认及原生 UUID、名称预留与角色登记流程。新建 UUID 直接进入同一原生本体装配。
- 支持原生 Administration → Identity 的 Members / Roles，以及 Namespace → Permissions 的 Members / Roles。使用原生角色查询、授予和撤销接口管理已在 Keycloak 登记的用户。Profile 及 Namespace 选择器按原生契约读回实际授权。
- 复用 Keycloak、标准版 ExtendDB 与 PostgreSQL，按原生表结构补齐 `NameByIndex` 等必需索引和初始化项。DataZone 与 SSM 仅承担原生创建所需的协议响应。优先核对已有配置及组件，存在实测缺口时复用现有外围入口装配一个无状态私有兼容入口，以 Namespace UUID 派生稳定兼容项目标识，配置固定服务身份参数。项目和服务成员无需独立持久化；Namespace、角色与人员授权仍写入原生表。Athena 与 ECS 采用原生缺配置行为，延后接入。
- 一期以原生 UI 创建成功、原生列表/详情、正常重启后同一 UUID 持久读回为主，补充基本重名与无权操作拒绝。保留原生错误及名称唯一性语义。Identity/Permissions 授予、撤销及跨域拒绝保持原定范围；新建域只需确认可进入原生本体页面并通过原生 API 读回，新域完整发布部署作为后续验证。云服务高可用、自动补偿、复杂故障注入、灾备与恢复演练延后。
- 一期账户开通、密码及停用由 Keycloak 管理，COA 管理平台和域内的直接用户授权。Namespace 更新、归档、删除、自定义角色、组织同步、数据源扫描、真实 VKG 与全面字段级授权验收另行评审。

## Capabilities

### New Capabilities

- `native-namespace-identity`：在原生控制面自托管装配中使用原生 Web、Namespace 创建和权限管理接口，为原生本体生命周期提供独立命名空间和人员授权。

### Modified Capabilities

无。`local-namespace-management`、`local-namespace-provisioning`、`local-profile-api`、`local-console-profile`、`local-identity`、`local-role-management` 和 `cedar-authorization` 仍约束既有独立自托管入口及其身份、授权与 SQLite 登记行为。本变更使用原生控制面路径及专属状态，既有 `coa-local-api` 保持现状。

## Impact

- 未来实现范围为现有 `deploy/macos/vs-onto-engine-local/` 外围入口、配置、必要兼容端点与验证脚本。原生默认入口和既有自托管入口不变，无公共契约变更。
- 演示复用现有 Keycloak + ExtendDB + PostgreSQL、SeaweedFS 和单实例单数据集 Fuseki/TDB2；政务客户 PoC 仍采用客户环境标准版 ExtendDB + 客户 PostgreSQL，以及客户已准入的 S3 兼容存储，现场复验作为后续工作。
- 验收以真实原生浏览器为准。原生 UI 登录、Namespace 创建、Identity/Permissions 授权与撤权，以及新建 UUID 的本体页面与只读 API 交接均有可观察证据。当前仅生成规划产物，实施待评审后执行。
