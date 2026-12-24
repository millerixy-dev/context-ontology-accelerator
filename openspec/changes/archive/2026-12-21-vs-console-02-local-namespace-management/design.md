# Design

## Context

[VS-CONSOLE-02 切片](../../../../docs/architecture/authorization/implementation/slices/vs-console-02.md) 落实[方案 C 的创建和恢复流程](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md#权限与模型数据的归属)。[VS-POC-01 报告](../../../../docs/architecture/authorization/related/local-engine-backend/vs-poc-01-compatibility-report.md#L41) 的 P07 验证条件更新。[P08 的成功和取消用例](../../../scripts/vs-poc-01/poc_driver/writes.py#L96) 均只写同一张 ResourceRoleMappings 表。**ExtendDB 跨 Roles、ResourceRoleMappings、Namespaces 三表提交和回滚仍待验证**，任务 4.2 先验证此项，再验证完整激活事务。

**前置依赖**　VS-CONSOLE-01 已在当前工作区[归档](../archive/2026-12-20-vs-console-01-local-profile/tasks.md)。现行行为以[控制台主规格](../../specs/local-console-profile/spec.md)和[只读 API 主规格](../../specs/local-profile-api/spec.md)为准。[验收报告](../../../../docs/architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md)记录了 P01–P04 结果、预存构建失败和未验证项。实施时核对实际基线、源码锚点和四项只读操作，保留各自的验收范围。

| 原生实现及复用点 | 本地缺口 |
|---|---|
| [CreateNamespace](../../../packages/web-app/src/pages/CreateNamespace.tsx#L63) 推导机器名、确认语言，[创建 Hook](../../../packages/web-app/src/api-hooks/use-create-namespace.ts#L39) 发送生成命令 | 当前 Owner 固定为登录邮箱，表单没有为人工重试保存令牌。成功后 Hook 只主动失效空间查询 |
| [创建 Handler](../../../packages/control-plane/src/coa_control_plane/namespace/create_handler.py#L35) 使用生成模型、错误格式和幂等包装 | 服务构造依赖 DataZone。原生 [NamespaceService](../../../packages/control-plane/src/coa_control_plane/namespace/service.py#L251) 依次写入 ACTIVE 元数据、确认预留、复制角色、写邮箱授权，不能直接满足 N03 |
| [详情 Handler](../../../packages/control-plane/src/coa_control_plane/namespace/get_handler.py#L28) 读取元数据，组装语言和详情 | 同时解析云端派生字段和 VKG 健康信息。本地只输出有真实来源的字段 |
| [LocalControl](../../../libs/model-runtime/src/coa_model_runtime/control.py#L288) 已支持 UUID 与域键双向唯一、同对重入及冲突保护 | SQLite 与 ExtendDB 各自提交。映射存在不代表控制面已经允许访问 |

## Goals / Non-Goals

- **目标**　管理员创建 `sales`，另一位受信用户成为 Owner，重新登录后在 Profile、选择器和详情中看到同一空间。失败后沿原登记恢复，其他用户不可越权。验收依据见[管理规格](./specs/local-namespace-management/spec.md)和[创建一致性规格](./specs/local-namespace-provisioning/spec.md)。
- **范围**　仅扩展本地入口，保留原生 AWS 配置、Smithy、生成客户端、Lambda、Cedar 策略及现有 SQLite 模型。暂不开放空间修改、删除、Owner 变更、授权编辑、建图或本体业务。下游 [VS-ONTOLOGY-01](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01.md) 将使用已激活 UUID 与域键映射。

## Decisions

### 1. 在 Profile 入口按操作启用管理能力

沿用前置切片的本地 Web 客户端和 Local API Adapter。仅 Profile 模式仍只提供四项 GET，`POST /namespaces` 返回 405。管理模式默认关闭。启用后在[路由表](../../../packages/local-control-plane/src/coa_local_control_plane/contract.py#L117)增加两个绑定，调整[只匹配 GET 的入口](../../../packages/local-control-plane/src/coa_local_control_plane/app.py#L262)和[分派器](../../../packages/local-control-plane/src/coa_local_control_plane/cli.py#L201)，按方法与路径共同匹配，按路径生成 Allow 头。创建请求须能传入 JSON 正文并返回原生状态、字段错误及重放响应头。

启动时按两份生成 OpenAPI 校验操作、路径、授权和处理器。先执行[本地环境安装](../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py#L117)，再导入原生 DAO。对齐 `ROLES_TABLE_NAME` 与 `ROLES_TABLE`、`RRM_TABLE_NAME` 与 `RESOURCE_ROLE_MAPPINGS_TABLE`，显式指定 `NAMESPACES_TABLE`、绑定表、受信身份配置和持久化状态路径。读写端点、对应表、角色分区或登记路径不一致时拒绝启动管理模式。仅使用受控的回环 ExtendDB，DynamoDB Local 仍限 POC 对照。

| 控制面操作 | [原生动作](../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L472) | 本地规则 |
|---|---|---|
| [CreateNamespace](../../../models/src/main/smithy/namespace.smithy#L215) · POST /namespaces | `manageNamespace`，Namespace 资源 ID 为 `*` | 仅投影平台角色，校验 default 和所需平台策略后执行 Cedar。不注入已有域角色或虚构的域状态。新域不在既有限域令牌的范围内，有限域限制时先拒绝 |
| [ListNamespaces](../../../models/src/main/smithy/namespace.smithy#L289) · GET /namespaces | `list`，平台作用域 | 复用前置切片的可见性过滤、完整分页和令牌限制。只取可见的已激活元数据，排除创建意图与名称占位 |
| [GetNamespace](../../../models/src/main/smithy/namespace.smithy#L261) · GET /namespaces/{namespaceId} | `viewNamespace`，目标为公开 UUID | 先校验 UUID 和令牌范围，再按当前有效授权判权，获准后读取 `NS#<UUID>/METADATA`。不调用数据源、VKG 或云端服务 |

逐请求验证唯一 Web 访问令牌、签发方和入口客户端限制、绑定和当前可信主体。即使重放成功结果也重新判权。复用[本地授权复核](../../../packages/mcp-server/src/coa_mcp/local_auth/review.py#L66)和[策略快照](../../../packages/mcp-server/src/coa_mcp/local_auth/policy.py#L70)，通过已有的 [authorize_listing](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L141) 显式传入 `action="manageNamespace"`，不把 `list` 的允许当作创建许可。[平台管理员](../../../libs/common/src/coa_authorization/seed/global_admin.cedar) 获准创建，[域 Owner](../../../libs/common/src/coa_authorization/seed/namespace_owner.cedar) 只对自己的 UUID 生效。请求体或代理头不能指定授权动作、操作者或授予者。

### 2. 原生表单、Owner 身份和授权主键

- 在 [App 路由](../../../packages/web-app/src/App.tsx#L677) 保留列表、创建和详情页面。沿用名称建议和语言二次确认，本地允许单独填写符合 Smithy 的机器名及 Owner 邮箱。确认页列出名称、Owner 和语言。创建按钮依据当前平台授权显示，最终决定由服务端作出。隐藏或不挂载 [NamespaceList](../../../packages/web-app/src/pages/NamespaceList.tsx) 的删除与状态操作，以及 [GetNamespace](../../../packages/web-app/src/pages/GetNamespace.tsx#L95) 的编辑、数据源、本体和指标子页。
- 复用 `CreateNamespaceRequestContent`、[错误格式](../../../packages/control-plane/src/coa_control_plane/namespace/validation_errors.py)和[语言规范化](../../../libs/common/src/coa_common/language_tags.py#L58)。`name` 采用 [NamespaceName](../../../models/src/main/smithy/namespace.smithy#L21) 的 3–64 位约束。表单保留现有英语、日语选项，API 继续支持契约内标签，缺省 `en`。先校验请求再预留，不让生成模型吞掉未知的主体、角色或状态字段。
- Owner 输入按 [normalize_email](../../../packages/mcp-server/src/coa_mcp/local_auth/identity.py#L132) 规范化，依据当前受信配置匹配已启用且邮箱已核验的唯一主体。零个或多个候选均返回 400，使用 JSON Pointer `path=/owner`，不列出候选。现有 `load_config` 会把身份键冲突视为配置损坏，此种上游错误保持 503。多候选分支用注入的合法解析接口测试，不绕过配置校验。验收账号事先通过受信流程绑定，提交表单不创建绑定。
- 详情保留规范化的 `owner` 邮箱，初始授权使用稳定的本地主体 ID，避免换邮箱转移权限。与[原生按邮箱写入](../../../packages/control-plane/src/coa_control_plane/namespace/service.py#L316)的差异限定在本地适配器。沿用[原生键布局](../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py#L103)，`PK=Namespace::<UUID>#User::<编码后的主体 ID>`、`SK=ROLE#namespace-owner`，补全 `principalKey`、`resourceRoleKey`、`namespaceKey` 和 `principalRoleKey`。将实际操作者 ID 写入 `grantedBy`，服务端时间写入 `grantedAt`。使用[授权校验](../../../packages/mcp-server/src/coa_mcp/local_auth/grants.py#L25)和 `ResourceRoleMapping` 检查最终记录，避免带入测试夹具的固定时间与授予者。

### 3. 请求重放与名称预留分开处理

[原生幂等包装](../../../libs/common/src/coa_common/idempotency.py#L4) 在业务完成后另存响应，进程可能在两次写入之间退出。这里复用其令牌规则、`record_key` 和 `request_fingerprint`，将响应与激活放在同一事务。名称唯一性不能依赖 `NameByIndex` 是否已传播。

| Namespaces 表中的记录 | 用途及条件 |
|---|---|
| `CREATE#<请求键> / INTENT` | 请求键按 CreateNamespace、操作者稳定 ID、PLATFORM 和令牌生成。意图保存去令牌请求指纹、UUID、域键、Owner ID、状态与时间。完成后同一行保存 201 响应及重放期限 |
| `NS_NAME#<name> / RESERVATION` | 全局唯一名称，按[原生名称占位键](../../../packages/control-plane/src/coa_control_plane/namespace/service.py#L209)登记请求键和 UUID，PENDING 转 CONFIRMED。已激活名称不会随重放记录过期释放 |
| `NS#<UUID> / METADATA` | 预留时条件写入内部占位，保证 UUID 唯一。激活事务在同一项上替换为完整 ACTIVE 元数据。预留项不写供列表检索的名称属性，所有读路径显式排除非 ACTIVE 占位 |

前置夹具可能仅有 METADATA。启用管理前先检查存量 ACTIVE 名称与预留键。维护窗口内对缺失项按原 UUID 条件补齐 CONFIRMED 键，核对映射，重复名称或冲突时停下报告。不能借此为历史空间创建新 UUID、授权或部署指针。

1. 客户端在用户确认时生成一个 `clientToken`，在途防重复提交。原样重试保持参数和令牌，编辑后重新确认生成新令牌。仅在当前主体会话保留重试数据，退出换号即清除。服务端校验 1–64 位无空格可打印 ASCII。指纹使用去令牌的请求内容与路径参数，避免因 JSON 键顺序不同误判，同令牌改内容返回 409。
2. 强一致查意图。窗口内已完成且指纹相同，返回保存的 201 和 `X-Idempotent-Replay: true`，不重新查询 Owner、登记或补授权。自首次成功提交起保留 24 小时重放窗口，逻辑判断期限，不依赖 TTL 准时清除。期满后按新申请处理，复用过期键时以旧版本和到期时间作条件替换，旧名称仍受保护。
3. 新请求先解析 Owner、检查模板、生成 UUID v4，以合法 `name` 为内部域键。在一次事务中条件预留上表三项。并发失败后强读意图和预留键，仅原调用者同一指纹可沿原 UUID 恢复。不同请求同名 409。并发处理同一意图依靠相同映射和带条件的唯一激活提交收敛。若本次未取得激活权，强读已完成结果后重放，仍在处理时返回 409。
4. 原生契约允许省略令牌。此时按操作者、名称和内容指纹生成独立的内部意图键，仅用于未完成请求恢复。已完成后再次无令牌创建同名空间返回 409。同名竞争失败者的三项预留整体取消，不能留下孤立意图。中断遗留的 PENDING 意图不按时间自动释放。受信操作员先暂停相关写入，核对意图、名称、UUID、SQLite 映射、角色与授权。仅在确认从未登记、未激活且无关联写入时，才可按原版本和归属条件整笔清理预留。已有映射、状态不明或冲突时保留记录，优先按原请求恢复。

### 4. 先登记 SQLite，再原子激活

```mermaid
sequenceDiagram
    participant Web as 控制台
    participant API as 本地控制面
    participant DB as ExtendDB
    participant LC as LocalControl
    Web->>API: 确认创建或原样重试
    API->>API: 校验主体、平台权限和请求
    API->>DB: 强读请求意图
    alt 已完成且允许重放
        DB-->>API: 已保存的创建结果
    else 新申请或恢复
        API->>DB: 条件预留或核对原意图及 UUID
        API->>LC: 登记并读回 UUID 与域键
        API->>API: 复核操作者、Owner 和模板
        API->>DB: 事务提交空间、名称、角色、授权和结果
        DB-->>API: 已确认提交
    end
    API-->>Web: 201 和原生 Namespace 详情
```

**登记边界**　由服务端固定、受信的内部操作员调用 `LocalControl.register_namespace`，不能把用户输入加入 `admin_operators`。使用同一状态目录的 `control.sqlite3`，按调用打开和关闭连接。以 `resolve_namespace` 核对登记结果。同对重复成功，任一方向冲突返回 409，保留原记录与活动版本指针。内部域键不用于 API 路径或授权。SQLite 的登记本身不创建本体或活动部署。

**激活边界**　恢复时重新检查创建者权限及 Owner 邮箱归属。失效则停止，邮箱指向另一主体返回 409，不重定向授权。强读 `NAMESPACE_TEMPLATE` 下四个指定模板，逐项核对名称、作用域、内置标志和受信策略内容。通过同一端点的 [DynamoDBDAO.transact_write](../../../libs/common/src/coa_common/dao/dynamodb.py#L401) 执行一组 `TransactWriteItems`，沿用 [P08 调用路径](../../../scripts/vs-poc-01/poc_driver/writes.py#L102)。任务 4.2 先在隔离的三张表各写一项，分别验证成功提交和条件失败时整笔取消，并强一致读回三表核对前后值。验证通过后再执行下表所列完整事务，失败时记录阻断，不拆分写入或切换数据库。下列条件分别附在对应项，禁止对同一键同时安排条件检查和写操作。

| 项目 | 提交时检查及写入 |
|---|---|
| 四个模板 | 对各源模板做条件检查，内容须与本次已校验快照一致。缺失或在读取后变化则整笔取消 |
| 四个副本 | 在 Roles 的 `NS#<UUID>/ROLE#<roleId>` 下条件新增 namespace-owner、namespace-maintainer、data-steward 和 data-analyst。禁止覆盖或复制平台角色和 default |
| 一条 Owner 授权 | 在 ResourceRoleMappings 按完整主键条件新增，使用 §2 构造的真实记录 |
| 空间、名称和意图 | 校验原请求键、指纹、UUID 和待激活状态，分别写入 ACTIVE 详情、CONFIRMED 名称、COMPLETED 意图及同一份 201 结果 |

角色详情读域内副本。授权求值仍走[原生策略加载器](../../../libs/common/src/coa_authorization/policy_loader.py) 的 GLOBAL 与 NAMESPACE_TEMPLATE 分区。激活前已有权限判断不以域内副本为策略来源。模板校验应精确读取预期分区，避免同名的其他分区记录掩盖缺失。

### 5. 失败处理、显示和证据

| 状态 | 判断依据和处理 |
|---|---|
| 400 | `ValidationError` 使用安全的 `message` 和指向请求体字段的 JSON Pointer（如 `/name`、`/language`、`/owner`）。名称、Owner、语言、令牌或 UUID 非法不写入 |
| 401 / 403 | 认证失败走 Web 入口 401。无绑定、主体停用、限域或 Cedar 拒绝走 403。拒绝者不能通过请求结果探测邮箱或空间是否存在 |
| 404 / 405 | 已获准后找不到有效详情或只有预留时返回 404。未启用写入的已知路径返回 405 |
| 409 | `ConflictError` 区分同名竞争、令牌内容不符、映射或 Owner 归属冲突、同请求进行中。只有进行中提示原样重试，冲突不得覆盖 |
| 503 | 身份、存储、模板、事务依赖失败或结果未确定。先强读意图，已提交则返回保存结果，未能确认则保留原意图并允许原请求重试 |
| 500 | 未预期错误使用原生安全错误模型，禁止声称已回滚或自动改用其他后端 |

事务取消后按强读的意图、名称及模板核实冲突类型。外部故障或 Owner 写入失败不能一概报名称冲突。SQLite 注册后失败保留正确映射，前端看不到占位项。读取详情保留 `namespace` 包装、必需时间和语言，省略无来源的云端字段。创建成功后主动刷新列表、选择器、本人授权和详情缓存。若刷新失败只重读，旧用户的迟到响应不得恢复数据。新增授权索引允许传播延迟，分别记录基表提交、首次读取和收敛结果，禁止临时赋权绕过 Cedar。

使用请求号关联主体别名、拒绝阶段、事务结果、首次与重放状态。仅在需要时记录公开 UUID，不在日志或报告中保存完整邮箱、令牌、Cookie、请求体、游标或堆栈。成功详情的 Owner 邮箱仅返回给获准调用者。

### 6. 验收矩阵

用隔离 Keycloak、ExtendDB 和持久化 LocalControl。原生客户端与浏览器驱动正常流程，可控故障与真实存储结果分别标注。测试身份包含平台管理员、已核验且预绑定的普通 Owner、无关用户及已有域 Owner。

| 编号 | 验证动作 | 必需证据 |
|---|---|---|
| N01 | 管理员创建 sales 并指定另一用户，Owner 重登，重启服务后复查。另建独立空间由管理员自任 Owner 并原样重试 | 代建返回 201，重启后 UUID、语言、Profile、选择器、详情与角色一致，创建者未获额外域角色。自任时核对唯一直接 Owner 授权、授予者等于被授予者，原平台授权不变 |
| N02 | 非管理员创建、越域访问、限域管理员和撤权后重放 | 401/403 停止位置、拒绝前后写入计数及旧会话隔离。另验错误邮箱和参数 400 |
| N03 | 在 Owner 项条件上注入确定失败 | 真实事务取消，激活项无部分提交，预留可恢复，重试后只有一份授权 |
| N04 | 同请求、同令牌改参、不同请求同名、无令牌及窗口边界 | 原结果重放与 409 分离，重放不恢复已撤销 Owner，拒绝跨主体取回结果 |
| N05 | SQLite 提交后、激活前终止进程，再按原请求恢复 | 重启前后 UUID、域键相同，无半成品可见。另验双向冲突及 Owner 变更 |
| N06 | 两个独立调用者并发同名，另在事务成功后丢弃响应 | 唯一胜者、强读结果、同一 201 和时间戳、无重复角色或授权 |
| N07 | 核对四副本、策略来源与 Owner 权限，删除或替换模板再创建 | 缺失及校验后变更均阻止激活，修复后按原请求成功，其他域仍拒绝 |

## Risks / Trade-offs

- SQLite 与 ExtendDB 没有跨库原子提交。选择先登记、后激活，保留未完成意图供同请求恢复。若操作者永久失权、原请求丢失或映射冲突，需要受信操作员核对，不自动释放名称或删除本地映射。
- 受信身份配置在数据库事务之外。激活前重读，并固定 Owner 稳定 ID，避免恢复时静默换人。后续身份停用和撤权仍按每次请求的可信状态处理。
- 前置[读取夹具](../../../scripts/vs-console-01/prepare_env.py#L216)将域角色副本与元数据写入 Namespaces，元数据也缺少详情所需的 `owner`。原生[角色详情读取](../../../packages/control-plane/src/coa_control_plane/roles/namespace_roles_handler.py#L59)使用 Roles。VS-CONSOLE-02 使用隔离数据，按角色实际读路径和完整详情契约验证，不把旧夹具的副本数当作 N07 证据。

## Migration Plan

1. 核对前置归档、主规格、两份生成契约、P07/P08 证据及工具版本。记录构建基线，隔离测试表、状态目录和回调地址。
2. 只读预检存量空间、名称占位和本地映射，备份后仅补齐已确认一致的缺失占位。启用管理配置，执行 N01–N07 及前置只读回归。
3. 回退时关闭管理配置并重启只读入口，验证 POST 仍为 405，旧 Profile 可读。保留已提交空间、授权、未完成意图和 SQLite 映射。仅清理本轮创建的隔离资源。
