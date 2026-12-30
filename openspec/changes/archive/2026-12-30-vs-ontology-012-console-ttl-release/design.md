## Context

本设计覆盖部署后端、归纳提案、活动制品读取及正式自托管 Scan 装配。按[验收记录](./acceptance.md)，真实浏览器扫描和同源部署已验证，跨源回滚被拒绝。同源跨版本成功回滚因缺第二个可部署版本仍待验证。范围是 Mac 单命名空间、单 SDM 模型，从原生控制台 Scan、归纳、审核、接受到部署、查询和回滚。[规划](../../../../docs/vertical-slices/model-ttl-console-release.md)保留完整验收范围。

## Goals / Non-Goals

保留原生控制台、API、提案和版本生命周期。路线 B 只改变本体如何准备、激活和读取。瀚高事务与 ARM 部署另验。暂不引入插件注册中心、通用 RDF 数据库接口、独立发布服务或新的部署状态机。

## Decisions

### 静态单模型 Scan 的正式装配

[通用启动脚本](../../../../scripts/vs-onto-engine-local.sh)装配通用 Sources 与 Worker。[SDM 登记入口](../../../../deploy/shared/sdm-connector/sdm_connector/entry.py)只注册 SdmSourceRoutes，[专用 Worker](../../../../deploy/shared/sdm-connector/sdm_connector/worker_entry.py)才注册进程内连接器。[SDM-09 脚本](../../../../scripts/vs-sdm-09-real-acceptance.py)使用 Moto 和替代目录，不能证明正式进程间的连接。

1. **登记与路由**　采用自托管外围路由和启动配置，使同一控制台访问通用入口和独立监听的 SDM 入口，避免两者默认端口冲突。创建请求按 customConnectorConfiguration 分派，已有源按命名空间和 sourceId 查持久化的 sourceSubType。专用入口独立验证授权和受信绑定。创建、状态、重扫、表审核走一致的源归属，普通源保留原路径。保留 OIDC、Cedar 和原生授权后 BindingGuard 校验。无权、未知绑定或 SDM 入口失联不得改走通用入口。不得按请求改写进程全局环境或在原生 handler 加 SDM 分支。
2. **管理与任务**　部署者预注册命名空间、逻辑 ARN、库名、单模型、受信端点与服务端凭据引用。Lambda、Athena SDK 指向自托管管理兼容端点，禁止回退 AWS。创建与重扫生产者和 SDM Worker 使用相同的 SOURCE_SCAN_JOBS_TABLE，与 GENERIC_SOURCE_SCAN_JOBS_TABLE 隔离。启动检查表存在性与隔离，配置不一致拒绝启动。Worker 启动时一次调用 register_local_connector，原生 ScanWorker 经 discovery_handler 在进程内调用 LocalCustomConnector，再由元数据客户端访问真实 SDM。停用扩展后普通源继续工作，专用任务不得被通用 Worker 接管。
3. **目录与审核**　入口、Worker、目录端点共用 ExtendDB 的源表、命名空间和一致的 DataZone 域与项目。AWS_ENDPOINT_URL_DYNAMODB 指向 ExtendDB，AWS_ENDPOINT_URL_DATAZONE 指向[资产兼容端点](../../../../deploy/macos/vs-onto-engine-local/datazone_endpoint.py)。原生写入和表审核使用同一持久化资产。[Data Catalog](../../../../deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py)经 DATA_CATALOG_URL 向归纳器返回本次已审表。目录域与 SDM 逻辑库分别配置。
4. **发布绑定**　复用现有审核流程及[清单构建器](../../../../deploy/shared/sdm-connector/sdm_connector/ttl_release_builder.py)。以本次批准的发现快照生成或核验 SDM_BINDING_MANIFEST 中该命名空间唯一候选，匹配 sourceId、模型身份、版本、发现摘要与批准列。拒绝其他源、失效或缺失的候选，禁止直接沿用历史验收清单。目录审核本身不授予查询权限。

#### 控制台扫描分派序列

启用 [SDM_DISPATCH](../../../../deploy/shared/sdm-connector/sdm_connector/dispatch.py) 后，浏览器仍只访问一个 API 入口。图中专用入口和 Worker 是不同进程，任务表隔离决定谁能认领扫描。

```mermaid
sequenceDiagram
  actor UI as 控制台用户
  participant Router as SdmDispatch
  participant Entry as SDM 专用入口
  participant Jobs as 专用任务表
  participant Worker as SDM Worker
  participant SDM as SDM 元数据 API
  participant Assets as DataZone 兼容端点
  UI->>Router: 创建来源或重扫
  alt 普通来源
    Router->>Router: 委派原生处理器
  else Custom Connector
    Router->>Entry: 转发原请求
    Entry->>Entry: 重新鉴权，创建时核验绑定
    Entry->>Jobs: 授权通过后登记任务
    Entry-->>UI: 经原入口返回受理结果
    Worker->>Jobs: 独立认领
    Worker->>Worker: 进程内连接器复核来源绑定
    Worker->>SDM: 按静态范围读取元数据
    SDM-->>Worker: 表列和版本
    Worker->>Assets: 持久化待审资产
    Worker->>Jobs: 记录扫描结果
    UI->>Router: 查看并审核本次扫描的表
    Router->>Entry: 按持久化来源类型转发
    Entry->>Assets: 更新同一资产的审核记录
  end
```

图示成功路径。专用入口失联时分派返回 502，禁止转投通用任务表。目录列表仍由通用入口提供。

### 浏览器验收与证据

Mac 关闭 Fuseki。真实用户通过 Scan → Sources → Connect source → Database → Custom Connector，填写新 Source 名称、预注册 ARN 和 Database name，在 Configure enrichment 关闭 AI metadata enrichment 后提交。保持开启时服务端应拒绝。无需输入 SDM 凭据。等待专用 Worker 自动完成首扫，在控制台检查表和字段、触发重扫并审核，确认归纳端读取同源已批目录。以 S00017G 为可选样例，表名和列按当次真实发布元数据核对，历史 59 列不作固定断言。

保存脱敏浏览器操作与网络记录，以 namespaceId、sourceId 和扫描任务 ID 串联专用表认领、SDM 元数据调用、持久化资产、审批与目录回读。Scan 阶段零业务行请求。再串联同源提案、版本、部署 ID、摘要和真实 SQL 对账。允许浏览器自动化。直接调用 API、手造任务、预置资产、Moto、FakeDataZone 和 monkeypatch 仅可作辅助测试，不能替代真实验收。缺配置、服务或有效凭据时记录最后成功步骤、阻塞与复测条件，未验证项不勾选。Mac 验收不覆盖 ARM 与瀚高生产部署。

### 开闭原则评审

| 优先级 | 代码证据与风险 | 调整 |
| --- | --- | --- |
| P0 | [start_deployment](../../../../packages/ontology-engine/src/coa_ontology/versions/deploy.py#L468) 在启动 worker 前限定后端并检查图绑定。仅替换 worker 仍会访问图服务 | 在装配时选择一次部署策略，预检与后台执行使用同一实例。预检保留类绑定冲突拒绝 |
| P0 | [原生 ACTIVE](../../../../packages/ontology-engine/src/coa_ontology/versions/registry.py) 与 [TTL 文件](../../../../libs/model-runtime/src/coa_model_runtime/ttl.py) 分开切换时，崩溃可使控制台显示 v2 而查询仍使用 v1 | ACTIVE 是唯一活动版本来源，清单按部署 ID 不可变存放，两个读端解析同一条记录 |
| P1 | [原生快照](../../../../packages/ontology-engine/src/coa_ontology/versions/publish.py#L647) 使用 mappings.r2rml，[现有构建器](../../../../deploy/shared/sdm-connector/sdm_connector/ttl_manifest.py#L28) 使用 r2rml-mappings.ttl。[SQL 绑定](../../../../deploy/shared/sdm-connector/sdm_connector/ttl_context.py#L50) 还要求 release 与审核指纹一致 | 在构建器边界适配文件名，复用映射校验。区分本体版本、部署 ID 和 SDM 审核版本，禁止用 v2 覆盖 SDM release |
| P1 | [publish_version](../../../../packages/ontology-engine/src/coa_ontology/versions/publish.py#L158) 对历史未版本化图有引导读取。[提案](../../../../packages/ontology-engine/src/coa_ontology/proposals.py#L1617)还会清理草稿图 | 先核对完整调用链。保留已存在的候选 TTL 和快照生成，按实际图调用点适配。已有未迁移图的域拒绝启用 TTL，禁止当作空域 |

### 一个部署扩展点

原生入口负责授权、版本状态、删除边界、同一本体约束、指标影响确认、锁、任务创建、心跳、终态和审计。首次接入需改动这些逻辑的调用位置。后续同类后端只实现下面两个操作并在启动装配处选择。默认沿用图策略，显式配置未知值时启动失败。策略选择权只在服务端。

- validate 在持锁预检时核对存储特有约束。图策略沿用原检查。TTL 策略仅接受可证明无图绑定冲突的专用域，缺少受信证据时拒绝。执行前再次核验可变绑定。
- execute 使用既有任务上下文执行存储特有步骤。图策略保留已有 MOVE、索引、latest 和通知顺序及部分失败语义。TTL 策略调用现有版本文件读取函数和清单构建器，生成不可变制品引用。引擎通过装配注入构建函数，不直接导入 SDM 部署包。

```mermaid
classDiagram
  class DeploymentBackend {
    <<Protocol>>
    +validate(context)
    +execute(context)
  }
  NativeDeployment --> DeploymentBackend : 启动时注入
  DeploymentBackend <|.. GraphBackend
  DeploymentBackend <|.. TtlBackend
  TtlBackend ..> SnapshotStorage : 复用版本文件读取
  TtlBackend ..> ManifestBuilder : 注入制品构建函数
  TtlBackend --> Registry : commit_ttl_deployment
  NativeDeployment --> Registry : 取锁与创建任务
```

图中 NativeDeployment 表示原生部署流程，Registry 和 SnapshotStorage 表示既有模块，ManifestBuilder 表示注入的构建函数。[TtlBackend.execute](../../../../packages/ontology-engine/src/coa_ontology/versions/backend.py) 在双端确认后调用 Registry 完成条件提交。归纳使用审核通过的 Scan 目录，草稿预览限定当前提案和修订。接受提案写 PUBLISHED 快照，部署前保持旧版在线。

### 一次条件提交

1. 以 namespace 和 deploymentId 隔离不可变目录。校验受信版本清单、TTL 与映射摘要、来源、批准列、SDM release 和就绪指纹。使用相同解析代码在两个读端验证指定候选及绑定，候选不参与业务路由。任一读端未确认同一摘要则部署失败。
2. 扩展现有 registry 的 TTL 成功事务，在同一次事务核对锁归属、前一活动部署和任务状态，写 ACTIVE 的版本、部署 ID、制品引用和摘要，更新 DEPLOYED 并释放锁。现有 set_active 和 finish_deployment 分别调用无法满足该保证。Mac 所用 ExtendDB 必须实测事务能力。提交应答丢失时按部署 ID 回读确认，禁止盲目覆盖。
3. 两个读端在请求开始读取同一来源的 ACTIVE，读取并核验对应清单。SQL 提交和结果交付前、MCP 返回前复核部署 ID、摘要及授权。发生变化则拒绝旧请求。版本化读取与复核取代全局排空。跨请求如需对照同一代，在切换后重新发现并比对部署证据。现有独立请求不承诺会话快照。
4. 回滚走相同部署操作，旧快照配新部署 ID，重新验证当前授权及兼容性。失败保留原 ACTIVE。读端发现制品损坏或状态不可读时拒绝，禁止回退旧缓存或图服务。

```mermaid
sequenceDiagram
  actor User as 管理员
  participant Web as 原生控制台
  participant API as 原生版本服务
  participant TTL as TTL 策略
  participant Readers as MCP 与 SQL Serve
  participant Store as Registry
  User->>Web: 审核并接受已归纳的候选
  Web->>API: 接受提案并生成版本
  API->>Store: 登记 PUBLISHED
  User->>Web: 显式选择部署
  Web->>API: 部署所选版本
  API->>Store: 取锁并读取原活动版本
  API->>TTL: validate
  API->>Store: 创建部署任务
  API-->>Web: 202 与部署 ID
  API->>TTL: execute
  TTL->>Readers: 校验候选制品与绑定
  alt 两端均确认同一摘要
    TTL->>Store: 校验锁、前序部署和任务状态后条件提交
    alt 提交成功
      Store-->>TTL: ACTIVE 已切换、部署成功、锁已释放
    else 条件不满足
      Store-->>TTL: 拒绝覆盖当前 ACTIVE
    end
  else 校验未通过
    TTL-->>API: 终止部署，不切换 ACTIVE
  end
  Web->>API: 按部署 ID 查询结果
  Readers->>Store: 新请求通过 read_active 解析 ACTIVE
```

## Risks / Trade-offs

双读端确认要求部署时两个进程都可用。优先复用现有进程装配和内部调用路径，验证端只能按受信部署 ID 读取候选，禁止接收任意文件路径。验收须注入进程退出、读端失联、绑定撤销、旧 worker 迟到和 v1 → v2 → v1 回滚，检查控制台、发现和查询的一致性。分别记录单项测试与完整控制台链路证据，不从单项通过推断整体验收。
