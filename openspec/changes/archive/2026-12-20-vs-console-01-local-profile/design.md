# Design

## Context

[VS-CONSOLE-01](../../../../docs/architecture/authorization/implementation/slices/vs-console-01.md) 依赖已归档的 VS-AUTH-02。按[权限体系开发规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)的方案 C，Web 和 HTTP MCP 并行接入同一套本地身份、授权和 ExtendDB。这里沿用现有[身份绑定](../../../specs/local-identity/spec.md)、[令牌校验](../../../specs/local-oidc-authentication/spec.md)、[授权复核](../../../specs/cedar-authorization/spec.md)行为。验收分别见 [Web 规格](./specs/local-console-profile/spec.md)和 [API 规格](./specs/local-profile-api/spec.md)。

| 已有能力 | 接入缺口 |
|---|---|
| [验收 realm](../../../../scripts/vs-auth-02/keycloak/realm-coa-local-test.json) 的 Web 回调为 `8901/callback` | [OIDCProvider](../../../../packages/web-app/src/auth/OIDCProvider.ts) 默认回调为 `/authenticate/`，退出回到 `/`。原验收页没有覆盖控制台路由 |
| [ControlPlaneClientProvider](../../../../packages/web-app/src/components/ControlPlaneClientProvider/index.tsx#L56) 提供 ID Token，以 `profile.exp` 计算缓存有效期 | 本地 API 只接受访问令牌。需要同时切换令牌和过期时间 |
| [ProfilePage](../../../../packages/web-app/src/pages/ProfilePage.tsx#L53) 已展示姓名、邮箱、授权和空间 | 刷新仅重取授权，角色弹窗有独立状态。[本人授权查询](../../../../packages/web-app/src/api-hooks/use-list-principal-grants.ts)使用固定 `me` 缓存键，[空间上下文](../../../../packages/web-app/src/components/NamespaceProvider/index.tsx#L99) 还会按旧选择补查详情 |
| [授权服务](../../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L61) 针对单域，无角色时提前拒绝 | [原生默认策略](../../../../libs/common/src/coa_authorization/seed/default.cedar#L7) 允许已认证主体列举，随后由业务层过滤。无授权用户也应能查看本人资料 |

## Goals / Non-Goals

- **目标**　从真实 Web 登录进入原生 Profile，核对本人授权及可见空间。通过四个操作验证契约适配与 Handler 复用边界，覆盖撤权、空结果、故障和换号。
- **边界**　不改 Smithy、生成物、云端授权器、Cedar 种子和原生 Lambda 部署。无新增用户资料库或通用网关模拟器。控制台不开放空间创建、授权写入、他人资料、查询和本体入口。预置空间只服务于读路径，创建及恢复由 [VS-CONSOLE-02](../../../../docs/architecture/authorization/implementation/slices/vs-console-02.md) 接续。

## Decisions

### 1. 在原生 Web 入口启用本地模式

复用 [RuntimeContext](../../../../packages/web-app/src/components/RuntimeContext/index.tsx#L60)、[AuthRoutes](../../../../packages/web-app/src/components/Auth/AuthRoutes.tsx)、[UserContext](../../../../packages/web-app/src/auth/UserContext.tsx#L85) 和 [App](../../../../packages/web-app/src/App.tsx#L469)。独立验收页无法验证右上角菜单、页面缓存和真实生成客户端，因此直接测试原生控制台。

| 本地输入 | 约定 |
|---|---|
| Web | 示例 `http://127.0.0.1:8911`。本地启动配置单独提供 `/runtime-config.json`，含显式 `localProfile` 开关、`region`、`authority`、`clientId`、`scope=openid email profile` 和同源 `apiEndpoint` |
| Keycloak | 复用 VS-AUTH-02 的登记规则，示例签发方 `http://127.0.0.1:8081/realms/coa-local-test`。在隔离环境为 `coa-local-web` 增加精确 Web Origin、`/authenticate/` 回调和 `/` 退出地址，保留原测试地址与 MCP 客户端。启用授权码和 PKCE S256 |
| API | 示例 `http://127.0.0.1:8911/local-api`。仅本地 Web 启动器将该前缀转发到 `127.0.0.1:8912` 并剥离前缀。配置缺失或指向非预期来源时停止，不回落到 AWS 或预览 |
| 存储 | 仅服务端获取本地受信配置、表名及 ExtendDB 连接参数。浏览器和静态配置均不持有数据库凭据、测试用户密码或静态令牌 |

登录回调仍回到根路径，本地已登录根路由进入 `/profile`，保留右上角邮箱、Profile 和退出。显示资料取自当前 OIDC 会话，页面组声明不作为已授权的组。所有 API 调用包括翻页与弹窗均经 `@coa/control-plane-client`。本地令牌提供器用 `getAccessToken()` 和对应用户的 `expires_at`，不可确定有效期时拒绝复用。合并并发续期，防止多项列表并发刷新同一令牌。默认云端分支保持现状。

### 2. 按操作装配本地控制面

拟在 `packages/local-control-plane/` 新增独立 Python 工作区包和 `coa-local-api` 入口，依赖现有 `coa-mcp` 的本地授权模块和 `coa-control-plane` 的模型与转换函数。选择仓库已有的 Starlette、Uvicorn 运行本地适配器，避免给云端 Lambda 包添加本地运行依赖。启动无需 MCP 进程。路由、授权和 Handler 适配在同一进程完成。

1. 先执行[回环端点校验与环境安装](../../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py#L117)，再导入原生授权模块和构造 SDK 客户端。读侧 `ROLES_TABLE_NAME`、`RRM_TABLE_NAME` 与 Handler 侧 `ROLES_TABLE`、`RESOURCE_ROLE_MAPPINGS_TABLE` 取相同物理表，另显式配置绑定表与 `NAMESPACES_TABLE`。禁止自动切换 DynamoDB Local 或真实 AWS。
2. 读取 [Smithy 生成脚本](../../../../scripts/smithy-generate.sh#L115) 输出的 `smithy-generated/openapi/openapi/{ControlPlaneService,DataLayerService}.openapi.json`。以 HTTP 方法和规范化路径检测冲突，模板仅参数名不同也视为同一路径。核对原始参数名、operationId、授权规则与 Handler 一一对应。任一文件、必选操作或绑定缺失时拒绝启动。只挂载下表四项，禁止默认生成写路由或自动开放 HEAD。
3. 监听前拒绝非回环地址。校验 Host 和存在的 Origin，拒绝错误来源，不信任转发身份头。仅同源转发，关闭含查询串的访问日志。验证输出字段名、枚举、布尔值、状态码和错误模型，使用真实生成客户端做往返测试。

动作来自[原生控制面映射](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L472)。三项列表的授权资源为 `Namespace::*`，星号表示原生平台资源 ID，不能当作遍历所有域的授权。

| 操作与 GET 路径 | Cedar 与业务约束 | 原生复用和本地差异 |
|---|---|---|
| [ListPrincipalGrants](../../../../models/src/main/smithy/grant.smithy#L343) · `/principals/{principalId}/grants` | `list`，仅 `me` | [原生 Handler](../../../../packages/control-plane/src/coa_control_plane/grants/list_principal_grants_handler.py#L70) 以邮箱和有限组查索引，缺稳定 ID 和基表复核。保留授权 ID 编码、摘要和字段可见性，替换候选读取与分页 |
| [ListPlatformRoles](../../../../models/src/main/smithy/role.smithy#L92) · `/roles` | `list`，仅平台目录 | 沿用[原生过滤和摘要](../../../../packages/control-plane/src/coa_control_plane/roles/list_platform_roles_handler.py#L29)，读取 GLOBAL 可分配角色，排除 default。平台弹窗按已持有的角色 ID 匹配摘要 |
| [ListNamespaces](../../../../models/src/main/smithy/namespace.smithy#L287) · `/namespaces` | `list`，再过滤可见空间 | 复用[空间摘要和跨域角色规则](../../../../packages/control-plane/src/coa_control_plane/namespace/list_handler.py#L39)。普通用户从复核后的域授权取 UUID，平台管理员和查看者可列举已激活空间，两者均受令牌限制 |
| [GetNamespaceRole](../../../../models/src/main/smithy/role.smithy#L142) · `/namespaces/{namespaceId}/roles/{roleId}` | `viewNamespace`，目标为路径 UUID | 复用[域角色详情语义](../../../../packages/control-plane/src/coa_control_plane/roles/namespace_roles_handler.py#L88)，授权通过后按 `NS#<UUID>/ROLE#<roleId>` 读取，返回 `role`，不以模板替代缺失副本 |

**复用验证**　先以可信代理事件对 `ListPrincipalGrants` 做原生对照，覆盖邮箱、组、稳定 ID、重复授权和陈旧索引。逐操作记录整 Handler、函数、模型的实测复用范围。直接复用 Handler 时只从已验证上下文构造事件，转换状态、响应头和正文。若其内部 DAO、分页或错误语义不满足本地要求，改用注入仓储的本地处理器并执行相同契约测试，记录差异。保留上游代码。

### 3. 分开处理平台列举与域内判权

每次请求按以下顺序执行。凭据校验、判权结果和 DAO 请求上下文不在用户间共享。

1. 校验唯一 Bearer 头。先由 [LocalAccessTokenValidator](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py#L215) 按签发方配置校验签名、`aud=coa-local-api` 或含该受众的列表、`coa_token_use=access`、时效和获准客户端，再检查已验证的 `client_id` 即 `azp` 等于 `coa-local-web`。直接传入口名单会覆盖原校验器的客户端集合，因此保留两次独立检查。
2. [OidcIdentityProvider](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_identity.py#L74) 逐请求解析 `(iss, sub)` 与可信主体。拒绝非 `me` 代查。校验 UUID v4、角色名及分页参数。详情的令牌限制先于授权读取，列表先过滤受限域再投影，GLOBAL 记录保持平台语义。
3. 在本地授权服务新增独立的列举判权入口，复用[受信策略快照](../../../../packages/mcp-server/src/coa_mcp/local_auth/policy.py#L70)、原生加载与求值。列举时使用 default 和当前平台角色，始终校验默认策略，无角色也提交 Cedar。域内角色仅参与对应 UUID 的决策。对返回记录所依赖的角色也验证其必需策略，失败终止。保持单域 `require` 的既有无角色拒绝与 `describe_schema` 语义。
4. 角色详情走现有单域 `require(identity, "viewNamespace", uuid)`，只投影 GLOBAL 与目标域角色。列表中涉及表列限制的授权按域求值 `viewSource` 和资源类型 `Source`，复用[敏感字段过滤](../../../../packages/control-plane/src/coa_control_plane/grants/schema_visibility.py#L53)，仅传服务端计算的可见 UUID。无权时移除 `tableAllowlist`、`columnDenylist`，获准时保留显式空数组。策略或读取故障与正常拒绝分开处理。

### 4. 完整复核后分页，预置数据只支撑读取

- 从 [review_grants](../../../../packages/mcp-server/src/coa_mcp/local_auth/review.py#L66) 提取单域投影前的共用读取步骤。用可信主体 ID、唯一核验邮箱和当前有效组遍历 `PrincipalIndex` 全部页，按 `(PK, SK)` 去重。对每项用 `consistent_read=True`、`raise_on_missing_table=True` 复核。确认已删除才跳过，记录主体键、作用域或角色不一致时终止。保留原授权来源，禁止以角色名合并个人与组授权。单域调用继续只输出目标域和 GLOBAL。
- 结果按稳定键排序。授权页长 1–1000，空间页长 1–100，缺省沿用原生值。每页重新判权和复核。使用短期不透明随机游标，服务端有界保存主体、操作、限制、当前结果摘要和下一偏移，不保存可直接返回的授权快照。失效、越界、跨用户或集合变化时返回 400，前端提示从头重读。无可见结果才返回空集合。服务重启会使旧游标失效。
- 复用 [VS-AUTH 夹具](../../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py#L61) 的 R、L UUID、角色和授权布局。隔离夹具额外写入 `Namespaces(NS#<UUID>, METADATA)`，含名称、显示名、ACTIVE 和语言。将四个域内角色从 `NAMESPACE_TEMPLATE` 复制到各 `NS#<UUID>` 分区，策略求值继续从 GLOBAL 和模板加载。返回模型时将平台作用域映射为 `PLATFORM`，规范化 `isBuiltIn` 为真实布尔值，原生授权的 `namespaceId=GLOBAL` 不变。应有元数据缺失视为读取故障，未激活的预留记录不展示。
- P02 使用 `multi` 的现有角色做字段对照。零售域 R 的 [namespace-maintainer](../../../../libs/common/src/coa_authorization/seed/namespace_maintainer.cedar) 可执行 `viewSource`，物流域 L 的 [data-analyst](../../../../libs/common/src/coa_authorization/seed/namespace_data_analyst.cedar) 可执行 `viewNamespace`，没有 `viewSource`。在隔离夹具的两条授权上分别写入可区分的非空 `tableAllowlist` 和 `columnDenylist`。先核对两条基表记录均有值，再断言本人授权响应中 R 保留两字段，L 保留授权记录但省略两字段。报告只记录字段是否存在和比对结果。

### 5. 统一刷新、换号和错误处理

本地会话独立持有生成客户端和查询缓存。进入 Profile 或手动刷新时发起新一轮本人授权、空间和平台角色查询。沿 `nextToken` 收齐全部页，即使中间页为空也继续。三项都成功且引用可关联后再显示。空间选择器与 Profile 共用此轮结果，按 UUID 显示 `displayName` 或 `name`。本地选择只更新当前空间，Profile 仍展示全部可见授权。清除不再可见的选择，不触发 `GetNamespace` 补查或其他页面的后台请求。

刷新开始即关闭弹窗、隐藏旧列表，失败不沿用旧值。详情按会话、刷新轮次、UUID、角色 ID 校验返回结果。切换角色、退出或换号时取消请求并忽略迟到响应，重建客户端及查询缓存。浏览器后退或恢复页面时先验证当前会话。受保护响应使用 `Cache-Control: no-store`。本地读取禁用 SDK、查询库及后台隐式重试，用户主动重试重新从首页开始。

| HTTP | 响应与脱敏原因 | 页面处理 |
|---|---|---|
| 400 | `ValidationError`，`invalid-request` 或 `invalid-cursor` | 提示请求无效，游标失效允许从首页重读 |
| 401 | 入口 Bearer 挑战，`authentication-failed`，不新增 Smithy 错误 | 清会话并提示登录 |
| 403 | `AccessDeniedError`，`identity-denied`、`self-only`、`namespace-restricted`、`cedar-denied`、`host-forbidden` 或 `origin-forbidden` | 身份受限允许退出换号，域内拒绝关闭旧详情并提示刷新 |
| 404 / 405 | 获准后无该角色为 `NotFoundError`，`role-not-found`。未开放路径或方法为 `route-not-found`、`method-not-allowed` | 详情缺失显示读取错误，路由错误视为配置问题 |
| 503 | `ServiceUnavailableError`，`service-unavailable`，另记身份、授权、策略或元数据阶段 | 隐藏失败范围的数据并提供重试。必需列表失败时整组隐藏 |

表中小写原因用于服务端审计。已建模错误按生成契约返回必填的 `message`，不向响应模型追加内部字段。Web 按状态和操作处理错误，以 `x-amzn-requestid` 关联记录。记录服务端请求号、操作、状态、拒绝阶段、脱敏主体标识、读取次数和复核跳过数。日志、浏览器跟踪和报告排除令牌、授权码、Cookie、完整声明、原始游标和敏感表列信息。

### 6. 验收与取证

使用独立 Playwright 配置驱动真实控制台。预绑定测试账号，账号录入和授权变更走受信操作员路径。真实运行、可控故障注入和未验证项分开记录。

| 编号 | 业务动作 | 验收证据 |
|---|---|---|
| P01 | 登录、刷新、续期、退出并重新登录 | 右上角、Profile 和服务端脱敏主体一致。真实网络只出现四类控制面请求，无 AWS 或 MCP 依赖 |
| P02 | eve 平台查看者、alice 邮箱授权、bob 组授权、carol 直接授权、multi 双域字段可见性对照。另设个人与组同角色对照 | 以页长 1 核对授权和空间各页、基表键、去重、名称、平台摘要及域内角色副本。按 §4 核对 multi 的表列限制，另验受限令牌与错域拒绝 |
| P03 | 有权用户选中空间并打开角色，退出后同浏览器登录 frank | 姓名邮箱正确，授权和空间确实为空。延迟旧响应和后退均不泄露旧资料。禁用账号另验 403 |
| P04 | 在独立进程撤销 bob 唯一组授权，确认写入立即点击刷新。再测保留独立来源、停服及后页中断 | 记录删除确认与每种操作首次请求号、首次响应和页面状态，完成后才观测 GSI 收敛。禁止等待、轮询、重登、清缓存或自动重试制造通过。停服区分绑定先失败与仅授权中断，恢复后主动重读 |

**分页测试**　仅在 VS-CONSOLE-01 独立 Playwright 配置中为 P02 启用 `profilePageSize: 1`。测试夹具用 `route.continue` 为同源 GET `/local-api/principals/me/grants` 和 `/local-api/namespaces` 的每一页补入 `maxResults=1`，保留原始 `nextToken` 和认证头，交由真实后端响应。对已显式指定页长的请求不覆盖。默认关闭，普通控制台和服务端仍沿用原生缺省值。

**跨入口验收跟踪**　由 VS-CONSOLE-01 验收负责人在本切片验收报告的后续事项中登记[规划 §3](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md#3-跨切片约定)的联验，待 Web 和 HTTP MCP 均可用时与 VS-MCP-01 联合执行。P04 和 G04 分别保留各自的证据，联验完成前单列为未验证，P01–P04 仍可独立执行。

联验另用隔离账号，在零售、物流两域各有一条独立的 `data-steward` 授权，无平台角色。Web 和 MCP 使用各自客户端的令牌，绑定同一本地主体并读取同一套授权记录。先确认 Profile 可见两域授权，且 `describe_schema` 对两个已部署的域都成功。撤销目标域唯一授权并确认写入后，两端在原会话立即发起首次请求。本人列表仍返回 200，目标授权和空间消失，目标域角色详情返回 403，HTTP MCP 拒绝发现且图读取为零。对照域的独立授权仍有效。关联同一次撤权的写入确认、两端首次请求号及图读取计数后才能标记通过。

## Risks / Trade-offs

- 每页重新复核会增加读量。对于本地有限账号，优先保证撤销后首次读取正确。新增授权仍受索引传播影响，记录首次与最终结果，不承诺立即可见。
- 各列表独立读取，不提供跨请求事务快照。若同轮数据无法关联或游标过期，整轮提示重读，避免静默丢行。
- 复用授权包会带入现有 Python 依赖。独立启动和导入测试须证明不会启动 MCP、访问云端或改变其他入口。

## Migration Plan

1. 实施前记录基线提交、工作区差异、工具版本及禁用 Nx 缓存的 Web 构建结果，供回归对照。启动前检查 Web 和 API 的实际监听端口（默认示例为 8911、8912）。若被占用则报告端口并停止，不终止已有进程或自动换端口。显式改端口时同步核对回调、退出地址、Origin 和代理目标。
2. 在隔离环境登记回调和测试账号，配置同一 ExtendDB 端点并初始化独立表及夹具，保留已有用户、卷和绑定。
3. 检查生成契约后启动本地 API，再以本地运行时配置启动原生 Web。执行 P01–P04 和原生回归，记录逐操作复用结论。
4. 回退时停止两个本地入口并移除本地启动配置。仅按清单清理本次创建的测试资源，复核原配置、云端客户端分支和已有授权保持不变。
