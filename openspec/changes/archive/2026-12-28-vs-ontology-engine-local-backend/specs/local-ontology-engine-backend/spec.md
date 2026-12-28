# local-ontology-engine-backend Specification

## Purpose

通过 COA 0.4 原生本体管理 UI 和 API 在自托管环境中发布、部署和回滚本体。外围兼容服务承接专属云服务，原生部署器在单个持久化 TDB2 数据集中切换在线命名图。

## ADDED Requirements

### Requirement: 自托管入口使用原生生命周期契约

系统 SHALL 通过独立自托管装配提供原生本体管理 UI 与 API，使用 COA 0.4 原生契约受理提案、读取版本、提交部署和轮询任务。原生发布和部署流程、源码与默认启动契约 SHALL 以 `9318d98a` 为准。自托管依赖 SHALL 在原生进程外围装配。

#### Scenario: 经控制面进入原生发布和部署

- **GIVEN** 自托管装配运行，`coa-local-api` 未部署
- **WHEN** 已获准的操作员在原生控制台接受提案并部署发布的版本
- **THEN** 经原生提案状态及版本接口读到整数版本，经部署接口获得原生 `deploymentId`，轮询返回原生状态与步骤
- **AND** 接入前后同一原生操作的响应结构、冲突类型和原生制品布局一致

#### Scenario: 关闭自托管原生接入

- **WHEN** 移除自托管原生装配及其专用配置并以默认方式启动 COA
- **THEN** 原生服务按基线启动，已有控制面鉴权、版本及部署契约保持一致
- **AND** 既有自托管 Namespace 继续通过 `coa-local-api` 使用原有接口及状态

### Requirement: Namespace 生命周期写入归属唯一

原生自托管装配 SHALL 使用独立登记的 Namespace 和数据资源。原生路径的提案版本、部署锁、部署记录、活动版本与发布制品 SHALL 由原生流程写入，控制台从原生契约读取它们。现有 `coa-local-api` 的实现、契约与状态 SHALL 保持原有归属。

#### Scenario: 拒绝向另一套生命周期写入

- **GIVEN** Namespace N 在原生自托管装配中登记，Namespace L 在既有 `coa-local-api` 装配中登记
- **WHEN** 调用者经原生入口尝试部署 L，或经既有 `/local-model` 入口尝试写入 N
- **THEN** 对应入口拒绝或不可用，两套状态均无该次变更，各自合法路径返回自己的版本和活动状态

### Requirement: 自托管接入逐请求判权

自托管入口 SHALL 使用受信 OIDC 身份和原生 Cedar 策略，逐请求从原生操作、目标 Namespace 和当前身份确定授权。原生生命周期写操作 SHALL 要求 ACTIVE 域。写请求重试 SHALL 保留该操作既有回执与冲突语义，结果未知时通过原生记录确认。

#### Scenario: 越权或授权服务不可用

- **WHEN** 只读主体、跨域主体或归档域提交写操作，或入口无法完成依赖的身份或授权读取
- **THEN** 按契约拒绝请求或报告服务不可用，业务请求未转发到 Engine，未生成新版本或部署任务，活动版本不变
- **AND** 依赖恢复后的下一次请求按当前权限和域状态重新判定

### Requirement: 外围服务保留原生操作语义

自托管装配 SHALL 提供原生流程所需的版本事务与部署锁、对象与预签名操作、RDF 切换、向量和嵌入操作，以及部署事件和 VKG 制品交接。必要依赖未配置或兼容性未验证时 SHALL 拒绝启用对应接入。请求与任务 SHALL 保留原生失败及重试语义。

#### Scenario: 必需的外围依赖缺失

- **WHEN** 缺少必需的外围端点或配置无效
- **THEN** 自托管接入未就绪或拒绝受理，调用未转向 AWS 或另一套生命周期

#### Scenario: 部署开始后依赖失效

- **WHEN** 在图切换前注入错误，或在图切换后注入制品同步、事件提交或 VKG 重载错误
- **THEN** 切换前失败保留先前在线状态。切换后按实际情况呈现原生失败或 `partial`，或显示原生任务已完成而 VKG 尚未就绪
- **AND** 验收以实际一致性为准，迟到或重复事件不得让已收敛的 VKG 回到过期版本

### Requirement: 自托管 ExtendDB 接入与验收

自托管验收 SHALL 推荐 ExtendDB，使用原生 DynamoDB 客户端与键布局，并记录实际版本、镜像、存储拓扑与实测范围。`extenddb-dev` 的实测 SHALL 不扩展为标准版和独立 PostgreSQL 已验收的结论。接入 SHALL 使用 COA 已支持的配置项。只有实测确认必要操作存在协议缺口时，才可在原生进程外围增加适配器。本 change SHALL 在自托管端点完成版本登记、事务、部署锁和 A→B→A 验收。客户现场环境适配 SHALL 单独验收，不作为本 change 的完成前置。

#### Scenario: 原生版本登记与分页

- **WHEN** 同一 Namespace 的两个原生发布请求并发预留版本号，并在随后读取版本列表
- **THEN** 同一候选版本号至多由一个请求占用，原生重试保留正确的版本血缘，强一致读取与倒序分页可完整读回已登记状态

#### Scenario: 原生写事务条件失败

- **WHEN** 首版引导事务中版本状态条件或 `ACTIVE` 条件失败，包括两项同时失败
- **THEN** 整笔事务回滚，原生 DynamoDB 客户端收到 `TransactionCanceledException` 与按动作顺序返回的 `CancellationReasons`，失败项为 `ConditionalCheckFailed`
- **AND** 两项同时失败时原生入口优先报告版本状态冲突

#### Scenario: 旧持锁者失效并被接管

- **GIVEN** 同一 Namespace 两个原生部署竞争时仅一个取得有效锁，持锁任务的进度和心跳在同一事务提交
- **WHEN** 旧任务停顿超过原生锁超时，新任务接管后旧任务恢复
- **THEN** 旧任务无法更新 `ACTIVE`、标记 `DEPLOYED` 或释放新任务的锁。新任务成功结束时，部署成功记录与释放锁在同一事务生效

#### Scenario: 自托管组件重启读回

- **WHEN** 自托管 ExtendDB 保留持久化数据重启
- **THEN** 恢复后通过原生强一致查询确认已提交版本、部署记录、`ACTIVE` 和锁归属，未出现重复版本、部分事务或旧持锁者越权更新

### Requirement: 自托管 SeaweedFS 接入与验收

自托管验收 SHALL 推荐 SeaweedFS，使用原生 S3 客户端和键布局验证对象操作、原生 VKG 制品读取及 A→B→A。接入 SHALL 使用 COA 已支持的配置项，只有实测确认必要协议缺口时才可增加外围适配。客户现场的产品替换、网络、TLS、服务身份与审计 SHALL 单独验收，未验证范围 SHALL 明确记录。

#### Scenario: 自托管对象操作和原生 VKG 读取

- **GIVEN** SeaweedFS 和独立验收桶已配置
- **WHEN** 原生 Engine 发布和部署本体，原生 VKG 加载制品
- **THEN** 快照、manifest、预签名 GET、`latest/` 复制和清理按原生契约工作，VKG 可读取制品并返回对应版本的真实翻译结果
- **AND** 记录服务端版本、端点、桶及实测身份权限限制

#### Scenario: 另行开展客户浏览器直传适配

- **WHEN** 客户现场浏览器通过预签名 PUT 和 `If-None-Match: *` 上传同一个对象键两次
- **THEN** CORS 协商允许预期来源，首次上传成功，重复上传被拒，已写入的内容保持一致

#### Scenario: 客户现场尚未适配

- **WHEN** 已完成 SeaweedFS 演示验收，但客户端点未接入或必要操作尚未实测通过
- **THEN** 自托管组件验收可独立完成，客户现场状态在独立清单中保持待验证，未验证的现场能力不得声明为已交付

### Requirement: 单个 TDB2 数据集承载原生命名图切换

自托管原生链路 SHALL 使用一个 Fuseki 实例及一个持久化 TDB2 数据集。原生部署器 SHALL 在该数据集中创建每次部署的候选命名图，完成原生校验后发起同数据集的 SPARQL `MOVE` 更新在线命名图。在线读端 SHALL 仅从原生在线图范围读取。回滚 SHALL 从已发布快照重新执行原生部署。

#### Scenario: 候选与在线图在同一数据集中切换

- **GIVEN** A 已在线，B 在同一 TDB2 数据集内完成候选图装载
- **WHEN** 在线读者在原生 `MOVE` 前后访问同一在线命名图
- **THEN** 切换前读到完整的 A，切换完成后读到完整的 B，候选内容在切换前不可由在线读面发现，并发读取不会看到部分复制的图
- **AND** 全过程只使用同一实例和数据集，无第二槽位或槽位指针切换

### Requirement: 原生发布部署与回滚可读回

同一 Namespace SHALL 能经原生控制台发布 A、部署 A、仅发布 B、部署 B，再经原生部署操作重新部署 A。每次在线验收 SHALL 核对原生 `activeVersion`、在线 RDF、`latest/` 和 VKG 实际加载版本。仅发布时 SHALL 保留当前在线版本。

#### Scenario: A 在线时只发布 B

- **GIVEN** A 和 B 为同一本体的可区分原生版本，A 已通过原生部署并在线
- **WHEN** 以 `deploy: false` 接受提案，仅发布 B
- **THEN** B 可按版本查到且快照完整，活动版本、RDF、`latest/` 和 VKG 仍对应 A，未发出 B 的部署事件

#### Scenario: 部署 B 后通过重部署回滚至 A

- **GIVEN** A 和 B 已发布，A 在线
- **WHEN** 提交 B 部署并验证其读面后，以相同原生部署操作重新部署历史版本 A
- **THEN** 两次部署分别返回新的任务 ID、完成原生步骤并以 `DEPLOYED` 且 `partial=false` 结束
- **AND** 每次部署收敛后，活动版本、RDF、`latest/`、VKG 的版本及区别内容依次对应 B 和 A，A 与 B 的原生快照和摘要保持可读

#### Scenario: 重建服务后从持久数据读回

- **WHEN** A 回滚验收成功后保留持久化数据重建服务
- **THEN** 无需重新导入、发布或部署即可读回 A 的活动版本与最近部署记录，在线图及 VKG 验证请求仍对应 A，A 与 B 均可按原始版本和摘要读回

### Requirement: 自托管装配使用原生 VKG 翻译

自托管装配 SHALL 运行原生 VKG，从 SeaweedFS 加载已部署的本体和映射。外围重载 SHALL 等待原生部署记录完成并核对原生功能健康及版本，验收 SHALL 使用真实 SPARQL→SQL 响应。

#### Scenario: 部署事件自动重载原生 VKG

- **WHEN** 原生部署器发送事件并提交成功部署记录
- **THEN** 消费者在记录完成后重启对应 Namespace 的原生 VKG，翻译响应的版本与部署版本一致，并包含映射源表 SQL
- **AND** 验收无需手动重载，重载失败可重试，迟到事件不切回旧版本

#### Scenario: 其他 Namespace 不共享实例映射

- **WHEN** 向固定 Namespace 的 VKG 实例提交其他 Namespace 的翻译或重载请求
- **THEN** 外围入口拒绝请求，未使用该实例映射翻译也未重启原生进程
