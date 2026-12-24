# native-namespace-identity Specification

## Purpose

让 COA 0.4 原生控制台在自托管环境通过原生控制面创建 Namespace，管理平台及域内人员授权，并使新建 Namespace 直接用于原生本体生命周期。既有 `coa-local-api` 的身份、域登记及 Release 管理保持独立。

## Requirements

### Requirement: 原生控制台接入自托管控制面

自托管原生装配 SHALL 通过 COA 0.4 原生 Web 和生成客户端配置接入原生 HTTP 契约，使用现有外围入口和原生授权、控制面处理流程。系统 MUST 保持原生源码、Smithy 契约、Cedar 策略及默认启动路径与基线一致。新增路由组可独立关闭。

#### Scenario: 原生浏览器登录和读取
- **WHEN** 已登记账号通过原生 Web OIDC 登录并打开 Namespaces、Identity、Profile 和已获准域的 Permissions
- **THEN** 浏览器按原生 API 契约访问控制面，展示实际角色、成员、可见域及本人授权
- **AND** 角色目录依赖失败或入口未接通时呈现真实错误，不以空目录表示成功

#### Scenario: 未开放的操作
- **WHEN** 请求一期未开放的 Namespace 更新、归档、删除等操作
- **THEN** 入口返回未开放的原生兼容拒绝或错误，无对应业务写入

#### Scenario: 关闭扩展
- **WHEN** 关闭新增控制面路由组和专属兼容端点装配
- **THEN** 已有本体入口、原生默认 AWS 入口及 `coa-local-api` 原有行为保持可用，已创建的自托管原生数据仍保留
- **AND** 原生保护范围与 COA 0.4 基线零差异

### Requirement: 每次请求依据原生可信身份和 Cedar 授权

系统 SHALL 通过原生身份校验和 Cedar 判权控制每项操作，动作和资源由原生契约确定。Keycloak 中的用户邮箱 MUST 唯一、已核验、不可由用户自行修改或转给其他账号；入口不得信任客户端指定的身份或授权上下文。依赖故障 MUST 在相应未经授权业务操作前终止。

#### Scenario: 合法平台管理员与域内成员
- **WHEN** 平台管理员、域 Owner 以及普通域成员经原生浏览器登录
- **THEN** 平台权限、域内权限和资源范围按原生 Cedar 角色语义分别判定；已获准操作可执行
- **AND** 普通成员、无授权用户或外域 Owner 不能创建 Namespace、授予平台角色或越域变更成员授权

#### Scenario: 无效身份与伪造上下文
- **WHEN** 请求凭据缺失、过期、签名或受众不符，或使用伪造的主体、组、头或授权上下文
- **THEN** 原生入口按契约拒绝，不使用调用方提供的权限或执行未获准的业务操作

#### Scenario: 身份切换与依赖故障
- **WHEN** 浏览器退出或切换账号，或身份验证及授权存储依赖发生故障
- **THEN** 当前请求按实际可信主体和原生授权结果执行，旧会话授权不得为另一人员提供业务访问
- **AND** 故障按原生拒绝或错误返回，不得静默放行

### Requirement: 通过原生 UI 创建 Namespace 和角色登记

经平台管理权限放行的用户 SHALL 通过原生 `POST /namespaces` 创建 Namespace，沿用原生 UUID、名称、语言、名称预留、角色模板、Owner 映射及必需 SDK 调用。创建者邮箱沿用原生 UI 规则作为初始 Owner。原生 Namespace 与授权 SHALL 持久化，成功后通过原生列表、详情与本人授权接口读回。

#### Scenario: 原生创建成功
- **WHEN** 平台管理员通过 Namespaces → Create namespace 填写合法名称、可选描述和语言并确认
- **THEN** 原生 API 返回 201 与实际 Namespace UUID，列表及详情显示相同名称、语言、Owner 和 ACTIVE 状态
- **AND** 名称预留得到确认，原生记录保存由 UUID 派生的兼容项目标识，四种域内角色和一条初始 Owner 直接授权按原生键布局存在

#### Scenario: 重名与基本参数错误
- **WHEN** 提交不合法参数或重复名称
- **THEN** 错误按原生契约返回，名称保持唯一，失败请求不新增有效域或权限

#### Scenario: 一期可选云端资源尚未接入
- **WHEN** 原生创建与详情在一期自托管装配中执行
- **THEN** 原生创建所需的项目标识、固定参数和成员调用获得明确的最小协议响应，无独立项目或服务成员记录；未配置 Athena workgroup 和 VKG 集群时按原生行为省略 workgroup、显示 UNKNOWN 健康状态
- **AND** 不访问 AWS 托管端点或虚报扫描、查询、VKG 就绪

### Requirement: Namespace 基本持久化与错误处理

系统 SHALL 使用原生 Namespace、角色和授权持久存储，正常重启后保留同一 UUID、名称、语言、状态、Owner 和人员授权。兼容项目及服务成员操作 MUST 限定于原生创建所需的无状态协议响应，兼容项目标识随原生 Namespace 记录保存。存储写入失败应返回原生错误。一期云服务高级可靠性、自动补偿和灾备另行设计。

#### Scenario: 正常重启后仍可使用新建域
- **WHEN** 通过原生 UI 创建成功并确认原生列表与详情，保留数据库持久数据后重启自托管装配
- **THEN** 原生控制台读回同一 UUID、名称、语言、状态、Owner、兼容项目标识和人员授权
- **AND** 无需重新初始化 Namespace、项目或成员，获准人员仍可访问原域

#### Scenario: 兼容与数据库失败的基本边界
- **WHEN** 固定参数缺失、原生兼容调用非法或原生持久化失败
- **THEN** 返回原生可识别错误，不把未确认的写入视为成功
- **AND** 实际发现不完整记录时停止使用受影响域，保留原生记录供运维核对，不要求一期实现自动恢复

### Requirement: 原生 Identity 管理平台成员与角色

原生 Identity 页面 SHALL 通过原生 `GET /roles` 读取实际可授予平台角色，通过原生 `GET /grants`、`POST /grants`、`DELETE /grants/{grantId}` 查看、授予、撤销平台用户权限。系统 MUST 使用原生角色目录及授权存储，授予者、主体、作用域与角色按实际原生记录读回。

#### Scenario: Platform role 下拉框可选择
- **WHEN** 平台管理员登录并在 Identity → Members 打开 Grant access
- **THEN** Platform role 从原生角色接口实际返回 `platform-admin` 和 `platform-viewer`，默认策略 `default` 不作为可授予角色
- **AND** 角色列表与 Roles 页面一致，可完成选择和提交

#### Scenario: 授予与撤销平台访问权限
- **WHEN** 管理员为已登记 Keycloak 用户授予一个平台角色，并选择该记录进行 Revoke
- **THEN** 原生列表显示授权和授予者，受授用户按原生角色语义获得相应访问；撤销后原生列表不再显示该授权，下一次请求按剩余权限判定
- **AND** 同名重复授权与非法角色按原生冲突或错误语义处理

### Requirement: 原生 Permissions 管理域内成员及角色

原生 Namespace → Permissions SHALL 通过原生域角色和 grants API 在已获准 Namespace 内查看、授予、撤销人员角色。四种域内内置角色沿用原生策略与作用域。授权记录仅对其原生资源生效，跨域或越权操作 MUST 被拒绝。

#### Scenario: 域 Owner 授予域内人员角色
- **WHEN** Namespace A 的合法 Owner 在 Permissions 为已登记用户授予 `data-steward` 或 `data-analyst` 等合法域角色
- **THEN** A 的成员列表、Roles 页面、该用户 Profile 与 Namespace 选择器显示一致的实际授权
- **AND** 授权不扩展到另一无关域 B，域角色不变成平台角色

#### Scenario: 同会话撤权与跨域拒绝
- **WHEN** Owner 撤销成员唯一有效的 A 域授权，成员在原会话重新调用原受权操作，另有 B 域 Owner 尝试变更 A 授权
- **THEN** 记录授权删除、实际读回和索引收敛，撤销生效后同会话的无权请求被拒绝且无业务执行，B 域 Owner 的越权请求被拒绝且无授权写入
- **AND** 其他独立有效的授权保持原生行为；任何陈旧权限造成的未授权业务访问构成验收失败

### Requirement: 新建 Namespace 直接进入原生本体生命周期

原生装配 SHALL 以新建 Namespace 的 UUID 直接使用原生 Ontology Engine 和相同的控制面、版本表、S3 制品及单数据集图资源。原生版本、部署任务及活动状态 MUST 由原生本体流程管理。既有 `coa-local-api`、SQLite 域键和 Release 状态保持独立。

#### Scenario: 新建域进入原生本体页面
- **WHEN** 通过原生 UI 创建全新 Namespace A 并进入其本体页面
- **THEN** 无需额外夹具登记或调用 `coa-local-api`，现有原生只读本体 API 能识别新建 UUID，未发布本体时按原生契约返回对应的空状态
- **AND** 另一新建域 B 的访问及授权按原生权限隔离；新域完整提案、发布部署和真实 Scan 另行验收

#### Scenario: 持久数据重启
- **WHEN** 保留自托管持久数据正常重启服务
- **THEN** 原生 Namespace、人员授权按原 UUID 读回，兼容项目标识保持一致，新域仍可进入原生本体页面
- **AND** 真实浏览器不可用时明确对应未验证范围，不用 HTTP 层结果替代浏览器验收；政务现场复验另行开展
