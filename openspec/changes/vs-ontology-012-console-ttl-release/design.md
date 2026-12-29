## Context

部署后端和归纳提案已分组实施，保留 1.1–2.3 成果。剩余工作为读端装配与真实验收。范围是 Mac 单命名空间、单 SDM 模型，从原生控制台 Scan、归纳、审核、接受到部署、查询和回滚。[规划](../../../docs/vertical-slices/model-ttl-console-release.md)保留完整验收范围。

## Goals / Non-Goals

保留原生控制台、API、提案和版本生命周期。路线 B 只改变本体如何准备、激活和读取。瀚高事务与 ARM 部署另验。暂不引入插件注册中心、通用 RDF 数据库接口、独立发布服务或新的部署状态机。

## Decisions

### 开闭原则评审

| 优先级 | 代码证据与风险 | 调整 |
| --- | --- | --- |
| P0 | [start_deployment](../../../packages/ontology-engine/src/coa_ontology/versions/deploy.py#L468) 在启动 worker 前限定后端并检查图绑定。仅替换 worker 仍会访问图服务 | 在装配时选择一次部署策略，预检与后台执行使用同一实例。预检保留类绑定冲突拒绝 |
| P0 | [原生 ACTIVE](../../../packages/ontology-engine/src/coa_ontology/versions/registry.py) 与 [TTL 文件](../../../libs/model-runtime/src/coa_model_runtime/ttl.py) 分开切换时，崩溃可使控制台显示 v2 而查询仍使用 v1 | ACTIVE 是唯一活动版本来源，清单按部署 ID 不可变存放，两个读端解析同一条记录 |
| P1 | [原生快照](../../../packages/ontology-engine/src/coa_ontology/versions/publish.py#L647) 使用 mappings.r2rml，[现有构建器](../../../deploy/sdm-connector/sdm_connector/ttl_manifest.py#L28) 使用 r2rml-mappings.ttl。[SQL 绑定](../../../deploy/sdm-connector/sdm_connector/ttl_context.py#L50) 还要求 release 与审核指纹一致 | 在构建器边界适配文件名，复用映射校验。区分本体版本、部署 ID 和 SDM 审核版本，禁止用 v2 覆盖 SDM release |
| P1 | [publish_version](../../../packages/ontology-engine/src/coa_ontology/versions/publish.py#L158) 对历史未版本化图有引导读取。[提案](../../../packages/ontology-engine/src/coa_ontology/proposals.py#L1617)还会清理草稿图 | 先核对完整调用链。保留已存在的候选 TTL 和快照生成，按实际图调用点适配。已有未迁移图的域拒绝启用 TTL，禁止当作空域 |

### 一个部署扩展点

原生入口负责授权、版本状态、删除边界、同一本体约束、指标影响确认、锁、任务创建、心跳、终态和审计。首次接入需改动这些逻辑的调用位置。后续同类后端只实现下面两个操作并在启动装配处选择。默认沿用图策略，显式配置未知值时启动失败。策略选择权只在服务端。

- validate 在持锁预检时核对存储特有约束。图策略沿用原检查。TTL 策略仅接受可证明无图绑定冲突的专用域，缺少受信证据时拒绝。执行前再次核验可变绑定。
- execute 使用既有任务上下文执行存储特有步骤，返回准备结果。图策略保留已有 MOVE、索引、latest 和通知顺序及部分失败语义。TTL 策略调用现有版本文件读取函数和清单构建器，生成不可变制品引用。引擎通过装配注入构建函数，不直接导入 SDM 部署包。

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
  TtlBackend ..> prepare : 复用映射与清单校验
  NativeDeployment --> Registry : 锁和条件提交
  MCP ..> read_release
  SQLServe ..> read_release
  read_release ..> Registry : 解析 ACTIVE
```

图中 Registry、SnapshotStorage、prepare 和 read_release 表示现有模块或函数。新增协议只覆盖部署差异。归纳使用审核通过的 Scan 目录，草稿预览限定当前提案和修订。接受提案写 PUBLISHED 快照，部署前保持旧版在线。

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
  User->>Web: 扫描、归纳、审核并接受
  Web->>API: 发布版本
  API->>Store: 登记 PUBLISHED
  Web->>API: 部署所选版本
  API->>Store: 取锁并读取原活动版本
  API->>TTL: validate
  API->>Store: 创建部署任务
  API-->>Web: 202 与部署 ID
  API->>TTL: execute
  TTL->>Readers: 校验候选制品与绑定
  alt 两端确认且条件提交成功
    API->>Store: 原子更新 ACTIVE、部署成功和锁
    Readers->>Store: 每次请求解析活动部署
  else 校验失败或锁已丢失
    API->>Store: 记录本次失败并保留原活动部署
  end
  Web->>API: 按部署 ID 查询结果
```

## Risks / Trade-offs

双读端确认要求部署时两个进程都可用。优先复用现有进程装配和内部调用路径，验证端只能按受信部署 ID 读取候选，禁止接收任意文件路径。验收须注入进程退出、读端失联、绑定撤销、旧 worker 迟到和 v1 → v2 → v1 回滚，检查控制台、发现和查询的一致性。分别记录单项测试与完整控制台链路证据，不从单项通过推断整体验收。
