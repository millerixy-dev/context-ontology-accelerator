# Tasks

## 1. 原生基线与装配前置

- [x] 1.1 固定 `9318d98a` 原生保护范围，核查原生 Namespace、Roles/Grants、身份与 Cedar、MetadataStore/SDK、Web、Smithy、CDK 和本体发布部署路径。记录既有分支差异及本切片零新增源码差异基线，运行受影响原生控制面和 Web 定向回归并保存结果；保留前序 `coa-local-api` 数据及行为。
- [x] 1.2 核对现有装配的 Keycloak realm、原生 Web 配置和 ExtendDB 专属表，建立/核验 Namespaces `NameByIndex`、TTL、Roles、RRM 两个 GSI 与幂等表的原生布局。隔离环境实测名称预留、GSI 分页、条件写和持久化，记录索引能力和必需配置步骤。初始化仅包含原生角色种子与一名初始平台管理员，其余域及授权由原生 UI 建立。

## 2. 原生控制面入口与身份

- [x] 2.1 在现有 `ApiGatewayEventAdapter` 增加可关闭的控制面方法及路径绑定，复用原生 Namespace、Roles、Grants 与本人授权处理器、原生授权器及受信上下文。按生成 OpenAPI/Smithy 和原生 CDK 对照设计中的路由清单。逐项验证方法、路径、状态、分页、响应格式、身份头伪造及未开放操作不执行写入，保留已有 Ontology API 功能。
- [x] 2.2 通过原生 Web `authority`、`clientId`、`scope`、`apiEndpoint` 等配置接入现有 Keycloak 和自托管入口，使用原生 ID token 与原生授权器配置，验证签名、受众、邮箱映射、退出及换号、错误会话和授权依赖故障。用真实浏览器打开 Namespaces、Identity、Profile，核对 `GET /roles` 返回平台两个可授予角色及 `GET /grants` 正常。记录实际浏览器网络请求和必要只读路由缺口，形成可复现装配说明。

## 3. 原生 Namespace 创建与最小兼容职责

- [x] 3.1 按原生 SMUSClient/SDK 实测 DataZone `CreateProject`、`CreateProjectMembership`、`DeleteProject` 和 SSM `GetParameter`。优先配置已有兼容服务，记录端点、真实请求、响应语义、错误及现成能力。实测有必要缺口时只补齐对应操作，合并到一个私有 Namespace 创建兼容入口，优先与现有外围入口同进程装配。兼容入口无状态，以合法 Namespace UUID 派生稳定兼容项目标识，SSM 返回固定配置值，成员及删除调用返回最小协议确认。复用实际 SDK 实测合法请求、未知参数及私有监听隔离；无独立项目或成员表。
- [x] 3.2 在原生 NamespaceService 缺省配置下验证 `ATHENA_RESULTS_BUCKET_SSM`、`VKG_CLUSTER_ARN` 未设置的实际行为，详情省略 Athena workgroup 并返回 VKG UNKNOWN，记录 SDK 和网络审计无 Athena/ECS 托管端点访问。保留原生创建与详情逻辑。
- [x] 3.3 通过原生 UI 创建两个全新 Namespace，核对原生 201、新 UUID、名称、语言、Owner、ACTIVE、已确认预留、持久化兼容项目标识、四种域角色及 Owner 授权。确认列表、详情、Profile、选择器按实际身份读取。重名、非法参数、非平台管理员创建请求返回原生拒绝或冲突且无额外权限。保存浏览器和原生存储证据，不用夹具预置这两个 UUID。

## 4. 原生 Identity 与 Permissions 授权

- [x] 4.1 使用 Keycloak 管理端登记少量唯一、已核验邮箱的账号并配置不可自行修改或复用邮箱。通过原生 Identity → Members 的 Grant access 实测 Platform role 下拉框、`platform-admin` / `platform-viewer` 选择和授权，以 Roles 页面、`GET /grants`、受授账号登录访问证实实际权限。通过 Revoke 实测原生授权删除、重新访问及非法角色、重复授权、非平台管理员授予平台角色时的拒绝。
- [x] 4.2 在两个新建 Namespace 用原生 Permissions 页面分别授予、查看和撤销不同域内角色。通过两个域成员与无授权用户真实登录，核对域内成员、原生 Profile、选择器及详情，验证跨域读取、越权授予和撤销被拒、无对应未授权业务执行或授权写入。确认原生平台角色的全域语义与普通域用户的角色范围独立。
- [x] 4.3 配置现有 `ROLES_CACHE_TTL_SECONDS=0`，实测授权新增、撤销与 GSI 收敛，复核同一会话下撤销唯一授权的后续请求、保留其他授权来源和换号隔离。用原生审计与实际业务调用计数判定拒绝；不以重新登录掩盖后端陈旧权限。验证账户停用时先撤销 COA 授权的操作流程和旧 token 行为。记录观察到的传播窗口、拒绝证据与阻断项。

## 5. 本体交接与独立验收

- [ ] 5.1 在原生 UI 新建的 UUID 上进入原生本体页面，经现有只读本体 API 核对新域识别与未发布状态，并用第二域验证访问权限隔离。确认无需额外 seed、`coa-local-api` 登记或第二套生命周期状态；新域完整发布部署、真实 Scan 和 VKG 翻译另行验证，前序本体生命周期验收范围保持不变。
- [ ] 5.2 保留原生表与 PostgreSQL 持久数据，正常重启现有控制面及无状态兼容入口，从原生 UI 确认两个新域的 UUID、名称、语言、状态、Owner、项目引用与人员授权保持一致，仍可打开原生本体页面。检查实际原生错误响应不会被当作成功；实际遇到不完整域时记录并停止使用。记录受测流程网络目的地和服务身份，确认无 AWS 托管端点、STS 或 IMDS 访问；浏览器阻断时对应任务保持未通过。
- [ ] 5.3 关闭新增控制面路由组和专属兼容端点装配，验证前序原生本体入口、原生默认 AWS 入口和既有 `coa-local-api` 回归。逐路径核对受保护原生代码、Smithy、Cedar、Web 和默认配置零新增差异，保留自托管持久数据；汇总一期演示证据及未验证范围，运行 `pnpm exec openspec validate vs-native-namespace-identity --strict`。

## Workflow follow-up

- 客户现场采用标准版 ExtendDB + 客户 PostgreSQL 和客户已准入 S3 兼容存储，另行复跑一期基础验收。新域完整发布部署、真实 Scan、云服务高可用、复杂失败恢复和完整项目/成员管理另行验证或另立变更，不作为本期任务。
