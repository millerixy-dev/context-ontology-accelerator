# Design

## Context

[VS-ONTOLOGY-01 草案](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01.md)以 sales 的 Owner 为例。[方案 C](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md#L128)要求保留原生 API 契约，授权数据与模型状态分开存储。评审时 VS-CONSOLE-01 已有[验收记录](../../../../docs/architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md#L6)，[VS-CONSOLE-02](../../../../docs/architecture/authorization/implementation/slices/vs-console-02.md) 尚未归档。当前工作区的管理路由不能充当前置验收证据。

| 已有能力 | 本切片要补的衔接 |
| --- | --- |
| [原生上传](../../../packages/web-app/src/services/ontology-engine.ts#L1024) 已有三步上传，[清单](../../../packages/web-app/src/pages/OntologyPage.tsx#L1412) 发现未结束的登记时每 4 秒轮询 | [handleUpload](../../../packages/web-app/src/pages/OntologyPage.tsx#L1484) 未保留返回的 jobId。复用[状态查询](../../../packages/web-app/src/services/ontology-engine.ts#L1011)跟踪具体任务，特别是清单没有新增行的冲突任务 |
| [控制面客户端](../../../packages/web-app/src/components/ControlPlaneClientProvider/index.tsx#L61) 已支持本地访问令牌 | 本体服务使用的 [ApiClientProvider](../../../packages/web-app/src/components/ApiClientProvider/index.tsx#L119) 仍有 ID Token 路径。初次请求、续期和轮询均需走本地访问令牌 |
| [原生生命周期](../../../external-docs/content/ontologies.md#L511) 区分参考上传和归纳发布。[AcceptProposal](../../../models/src/main/smithy/ontology-induction.smithy#L747) 默认部署，指定 deploy=false 时只发布，上传本体不能直接作为归纳版本目标 | 保留原生 [ListOntologyVersions](../../../models/src/main/smithy/ontology-graph.smithy#L1222) 和 [DeployOntologyVersion](../../../models/src/main/smithy/ontology-graph.smithy#L1351)。OSS 另行衔接参考登记、模型修订与多图发布，不创建虚构的 Proposal |
| [VS01 生命周期](../../specs/ontology-lifecycle/spec.md) 已有不可变制品、完整发布、隔离部署与回滚 | [LocalControl](../../../libs/model-runtime/src/coa_model_runtime/control.py#L218) 管理域、图、发布与部署。需补充受控 Web 操作、上传意图、任务恢复和修订来源。原生已有登记和任务存储，先验证复用 |

## Goals / Non-Goals

- **目标**　同一用户能以公开 UUID 完成[参考本体管理](./specs/local-ontology-catalog/spec.md)和[本地模型管理](./specs/local-ontology-release-management/spec.md)，能判断一次操作改变了哪份数据，以及 MCP 当前看到哪份模型。
- **边界**　首期只支持单图 Turtle。保留 AWS 入口、原生版本链、CLI 与 MCP 协议。不提供远程拉取、自动归纳、编辑删除、发布审批或新的 Web 回滚操作。无须启动 Neo4j、向量服务或云端工作流。

## Decisions

### 1. 先验证 ExtendDB，再决定目录存储

[VS-POC-01](../../../../docs/architecture/authorization/related/local-engine-backend/vs-poc-01-compatibility-report.md#L28) 验证过授权表相关路径。下表各项均为**待验证**。实施第 1 组先在真实 ExtendDB 验证原生读写，再测试新增约束。结果以调用和读回证据为准，不能用连接成功、模拟库或 DynamoDB Local 代替。

**隔离环境**　以 COA 0.4.0 的 `9318d98a` 为行为基线，记录实施提交与差异。固定 ExtendDB 镜像摘要、卷、区域、表名和依赖版本，使用测试凭据和两个 UUID。新进程在导入前设置 `AWS_ENDPOINT_URL_DYNAMODB`、`DYNAMODB_TABLE`、`DYNAMODB_REGION`、`IDEMPOTENCY_TABLE` 与 `ONTOLOGY_ARTIFACTS_BUCKET`，禁用实例元数据及外网。[dynamo_store](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L41) 在导入时读取表名和区域，[桶名未配置时会查询 STS](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L57)。确认实际目标全是指定回环服务，禁止通过修改原生模块全局变量来模拟通过。存储验证使用隔离表和合成对象引用，无须先启动图或向量服务。

每项先记录 0.4.0 原生调用及实际读回，再对照本地验收要求验证最小适配。原生接口的已知限制单列，只有真实端点上的可复现差异才能作为存储兼容性证据。第 1 组只验证元数据与合成引用，任务 3.5 接入真实对象存储后复测 D4。

#### D1 · Registry 登记与真实分页

按 [原生登记及读取](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L1539) 在本体表写入 `NAMESPACE#<UUID> / ONTOLOGY#<ontologyId>`。在两域使用相同 ID，核对计数、筛选、正式行和本次 ingesting 占位，重启复读。分开记录底层 put 覆盖和[普通导入的冲突判断](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py#L1203)，排他写入见 D4。

[原生分页](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L1689)把应用页长交给 [`_read_page`](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L866)，没有向 Query 传入同值的 Limit。固定数据集与筛选条件，分别验证两条路径。

- 页长 1，同一底层页命中多项。核对从最后一条**已返回**的记录续读，不跳过本页剩余命中。
- 在有序键范围前部写入足量被过滤的记录，后部放入已知命中项。实测连续 [10 次](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L859) Query 均无命中且仍有 LastEvaluatedKey，断言应用返回空页和续键，续读后可见后部命中项。记录每次请求的起止键、扫描数、命中数及应用页序，合并全部页与预置 ID 有序清单逐项比对，无重复、遗漏或串域。未触发读取上限时标为未验证，模拟结果单列。

#### D2 · IngestJob 状态与可信读取

在同表使用 `<UUID>#INGESTJOB#<jobId> / STATUS`。调用[原生 put、update、get、list](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L497)，分别从 pending 经 running 到 completed、failed，核对保留字段、错误、结果和重启读回。跨域同 ID、错本体及归纳任务混查分开验证，区分 DAO 查询范围和[处理器归属检查](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/ontologies.py#L388)。

[原生 get_ingest_job](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L545) 使用默认读，缺表和缺记录都可能返回 `None`。本地状态查询及恢复核对复用 [DynamoDBDAO.get](../../../libs/common/src/coa_common/dao/dynamodb.py#L51) 的 `consistent_read=True, raise_on_missing_table=True`，按相同主键强读。写入确认后立即读取，重启后再读。对照有表无记录、错本体（已获准时 404）、指向不存在的隔离表和停服（503），记录原始异常与对外结果。不可读时禁止推断任务失败或重新受理。

#### D3 · 幂等记录、原生重放与接管

独立 PK 单键表，分测 [IdempotencyStore](../../../libs/common/src/coa_common/idempotency.py#L145) 与 [idempotent_create](../../../libs/common/src/coa_common/idempotency.py#L352)。复用 [record_key 与 request_fingerprint](../../../libs/common/src/coa_common/idempotency.py#L334)。下列原生对照中的限制须带入 D4 验证，不能把原生 409 当作本地重放成功。

| 对照 | 验证步骤与证据 |
| --- | --- |
| 条件占用与作用域 | 核对占用、强读、完成、失败释放、并发 409、同参 202 与原 jobId、改参 409。交叉变更操作、主体、UUID。原生 [get_caller_identity](../../../libs/common/src/coa_common/response.py#L94) 优先取邮箱，本地用可信稳定主体 ID 和路径 namespaceId，验证同主体改邮箱仍命中、同邮箱换主体不串用 |
| 响应未保存 | 对照 [350 KiB 正文上限](../../../libs/common/src/coa_common/idempotency.py#L242)及超出 1 字节的 UTF-8 正文。对小响应另注入[完整保存重试耗尽](../../../libs/common/src/coa_common/idempotency.py#L493)，分别使无正文完成写入成功或也失败。记录首次 2xx、回读状态及再次执行次数。`body_omitted` 时原生[重放返回 409](../../../libs/common/src/coa_common/idempotency.py#L588)，全部失败时检查残留 IN_PROGRESS 与超时后的重复执行风险 |
| 时间边界 | 固定时钟对照占用后第 119、120 秒，及创建后 24 小时前一秒与到期点。到期时保留物理记录，验证逻辑到期与接管。原生 [120 秒](../../../libs/common/src/coa_common/idempotency.py#L89) 源自 Lambda 执行上限，本地后台任务按独立租约和代次判定 |
| 接管竞态 | 用同步点控制两个执行者。先测 B 接管后 A 迟到完成，再测 B 读到 A 超时且仍在执行，暂停 B，A 完成，B 按旧读接管。[原生条件仅比较 created_at](../../../libs/common/src/coa_common/idempotency.py#L196)，记录条件结果、状态和正文是否被清除。D4 要求后一顺序拒绝陈旧接管并保留 A 的结果 |

#### D4 · 组合写入、故障恢复与并发验收

先记录原生分步写，再以相同输入验证本地最小适配。固定有效身份、有效文件和可用依赖，故障仅在指定步骤注入，恢复后复核权限。用可控同步点记录写入顺序，逐步读回请求指纹、上传消费、jobId、占位归属、代次、摘要、登记与任务终态。禁止仅以“至多一次”判定有效请求成功。

| 场景 | 必须观察到的结果 |
| --- | --- |
| 同一上传并发提交 | 同参同 token 受理中可返回 409，受理后重试返回原 202 与同一 jobId。另测省略、换 token、幂等到期及重启，同参只有一次消费、一个任务和一份成功登记 |
| 两份有效上传竞争同域同 ID 的首次登记 | 两个独立请求均受理 202，两个不同 jobId。一个 completed，一个 failed 且原因为登记冲突。唯一正式行和快照摘要属于胜者 |
| 超时接管与迟到写入 | 复测 D3 两种顺序。接管须原子核对预期状态、版本和过期条件。任务租约接管后，分别放行旧代次的成功及失败回调，两者均不能改写新代次的占位、正式行或终态 |
| 首次解析失败后更正 | 失败任务仍可查。仅按 jobId 和代次条件释放自己的未完成占位。同一 ID 用新对象和新请求重试成功，旧失败回调不影响新登记 |
| 受理响应丢失、正文缺失或完成写入失败 | 重启后按已持久化的操作及业务结果恢复原回执，不能重复执行。无法确认时返回 503。另以任务 4.6 验证大清单的 201 和部署的 202 |
| 登记前中断、登记后终态写入前中断 | 分别重启。未完成内容不可浏览。确认登记已生效时仅补齐原任务终态，未生效时由有权的当前代次继续。有效输入最终仅有一份成功登记，原 jobId 为 completed |
| 条件失败、表不可读或停服 | 条件冲突不得覆盖胜者。依赖不可读时执行 D2 的 503 规则，恢复后先核对原操作再继续，禁止自动切库 |

采用事务时按实际表集合验证提交和整笔取消。采用分步写时在各持久化边界中断，验证操作 ID、条件写及读者可见性。任务 3.5 另在真实快照写入后、登记前中断，核对对象摘要与引用，仅回收确认无引用的对象。

**决策规则**　任务 1.7 汇总 D1–D4 的配置、复现命令、脱敏输入、原始异常、实际读回、重启结果、结论与影响范围，写入 `docs/architecture/authorization/related/ontology-management/vs-ontology-01-storage-validation.md`。未完成验证前不得建立独立 SQLite 目录库或开始依赖选型的持久化实现。

1. **直接复用**　以操作为单位保留通过验证且满足业务约束的实现。Registry 与 IngestJob 优先使用 ExtendDB 同一本体表，幂等存储使用独立表。
2. **需外围适配**　[登记写入](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L1567) 是普通 put，[任务更新](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L526) 没有代次条件。沿用原生键和契约，在本地控制面组合可信读取、条件写或事务、上传意图、租约、来源索引和结果恢复，复测失败项及 D4。不得为本地模式修改原生 DAO、Registry、任务助手、幂等框架或 AWS 执行路径。确需改变原生接口时另行评审。
3. **阻断或未验证**　未验证项保持待定。只有在真实端点可重复证明数据隔离、幂等或崩溃一致性经外围适配仍不成立，才提交限于受影响职责的 SQLite 目录库备选设计，列出证据、数据归属、迁移、回退及同组复测方案，经评审再实施。运行期故障返回 503 或任务失败，禁止自动切库、双写两套权威记录或借用 VS01 的控制表。

以上决策仅针对本体目录与任务元数据。身份、授权与 Namespace 状态继续由 ExtendDB 提供，VS01 的 SQLite / LocalControl、LocalArtifacts 和 Fuseki 分工保持不变。

### 2. 沿用本地控制面，区分两组契约

在 [coa-local-api](../../../packages/local-control-plane/src/coa_local_control_plane/cli.py#L153) 增加显式启用的本体功能，依赖已启用的 Namespace 管理和同一状态目录。沿用回环监听、同源 `/local-api` 代理、[请求校验](../../../packages/local-control-plane/src/coa_local_control_plane/app.py#L84)、审计与受限执行器。保留仅 Profile 模式和 Namespace 管理模式的操作集合。不开第二个对外服务，不做任意 Lambda 事件转发。

以下路由相对 `/namespaces/{namespaceId}`。六项均已在 ControlPlaneService OpenAPI 核对。扩展[现有显式绑定](../../../packages/local-control-plane/src/coa_local_control_plane/contract.py#L141)，对照两份生成物验证方法和参数模板，补充请求及响应平价测试。按[开闭原则](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md#L306)在本地入口装配依赖，原生处理器不引入本地模式分支。

| 原生操作 | 方法与路径 | 本地成功响应和限制 |
| --- | --- | --- |
| [GetOntologyUploadUrl](../../../models/src/main/smithy/ontology-graph.smithy#L374) | POST `/ontologies/upload-url` | 200，返回 uploadUrl、s3Key、ontologyId。Web 先发 filename、contentType、ontologyId、title。未提供可选标识时分配 URN，后续沿用响应值 |
| [IngestOntologyFromS3](../../../models/src/main/smithy/ontology-graph.smithy#L470) | POST `/ontologies/{ontologyId}/ingest-from-s3` | 202，`result` 含 jobId、ontologyId、status。发送 s3Key、format、title、ontologyType 和 clientToken。限定 turtle / ttl 与上传来源 user_uploaded |
| [GetIngestStatus](../../../models/src/main/smithy/ontology-graph.smithy#L514) | GET `/ontologies/{ontologyId}/ingest-status/{jobId}` | 200，`result` 为同一任务，带可选计数或脱敏错误 |
| [ListOntologies](../../../models/src/main/smithy/ontology-graph.smithy#L164) | GET `/ontologies` | 200，`ontologies` 和可选 nextToken。每个公开本体最多一份正式登记，任务占位显式区分，含 ontologyId、uri、title、ontologyType、parseStatus 和计数 |
| [GetOntologyOverview](../../../models/src/main/smithy/ontology-graph.smithy#L929) | GET `/graph/ontology-overview?ontology_id=…` | 200，OntologyOverview，按所选本体的稳定顺序分页展示类与关联 |
| [GetGraphClass](../../../models/src/main/smithy/ontology-graph.smithy#L766) | GET `/graph/class?uri=…` | 200，GraphVertex，仅在目标域当前登记中解析唯一声明。缺失 404，多份声明有歧义时 409，不合并 |

本地客户端采用 Smithy 字段名。适配器只兼容现有上传服务用到的 `content_type`、`s3_key`、`ontology_type` 别名，别名冲突或未知控制字段返回 400。[OntologyId](../../../models/src/main/smithy/common.smithy#L206) 可以包含斜杠。[现有请求入口](../../../packages/local-control-plane/src/coa_local_control_plane/app.py#L108) 读取 request.url.path，已解码的斜杠会破坏[按段匹配](../../../packages/local-control-plane/src/coa_local_control_plane/contract.py#L202)。本地本体路由让客户端按段编码，服务端使用 ASGI raw_path 先分段、再严格解码一次，路由匹配和参数提取共享结果。代理回归覆盖 IRI、URN、片段、百分号及非法编码。路径段始终作为标识处理，不拼接成本地文件名、图名或访问地址。

另在相同请求校验后挂载 `/namespaces/{namespaceId}/local-model`。以下八项仅由本地入口登记，使用独立的类型和操作标识。原生 [版本摘要](../../../models/src/main/smithy/ontology-graph.smithy#L1038) 绑定单一本体及整数版本号，无法直接标识 VS01 的多图清单。复用[版本页](../../../packages/web-app/src/pages/ontology/versions/VersionsTab.tsx)及[部署进度](../../../packages/web-app/src/pages/ontology/versions/DeploymentSteps.tsx)的交互，禁止编造原生版本号或 Proposal。

| 操作 | 输入 | 成功响应 |
| --- | --- | --- |
| GET `/registrations/{id}/class` | 当前登记 ID 和 uri，仅用于同域同名类消歧 | 200，按指定登记返回类、数据属性、关系与目标，不暴露整份历史 |
| GET `/revisions` | 可选 ontologyId、分页参数 | 200，items 和 nextToken。指定 ontologyId 时同时返回该本体的成功登记引用 source（registrationId、ontologyId、digest），即使尚无修订也可选择 |
| POST `/revisions` | registrationId。由登记创建首份修订，或显式“导入新修订”时另传同本体 baseRevisionId 与一次性 s3Key，两者必须同时提供 | 201，revisionId、ontologyId、registrationId、来源、可选 baseRevisionId 和内容摘要。来源区分登记快照与新文件 |
| GET `/releases` | 分页参数 | 200，items、可选 nextToken，每页含 activeReleaseId 和 updateSeq，首次部署前分别为 null 和 0 |
| POST `/releases` | 非空 revisionIds 全集 | 201，releaseId、固定清单与摘要 |
| GET `/releases/{id}` | 本域 releaseId | 200，发布来源、清单、摘要和是否已停用。每项含本体、图、修订、长度和摘要，不返回本机路径 |
| POST `/deployments` | releaseId 和用户看到的 expectedSeq | 202，deploymentId、releaseId、status |
| GET `/deployments/{id}` | 本域 deploymentId | 200，deploymentId、releaseId、status、可选失败原因或成功后的 updateSeq。状态为 pending、running、completed 或 failed |

本地列表支持 maxResults（1–100，默认 50）与 nextToken。活动版本随发布列表返回，首期省去独立的当前部署和登记历史列表接口。三项本地 POST 必须携带 clientToken，按第 4 节验证作用域和指纹。重放保留原 201 或 202 及相同结果 ID，改参或受理中冲突返回 409。页面分别展示参考本体、不可变修订、本地发布与已生效模型。用户不能指定图名、磁盘路径、服务端点或操作者。两套契约的路径冲突、缺少授权或缺少处理器均阻止启动。未知路径 404，方法错误 405。保留 [Profile API](../../specs/local-profile-api/spec.md) 的四个操作。

### 3. 每一步按公开 UUID 判权

1. 遵循 [OIDC](../../specs/local-oidc-authentication/spec.md) 和 [Profile](../../specs/local-console-profile/spec.md)，校验唯一 Web Access Token、受众、签发方及双重客户端范围，解析当前可信绑定与启用状态。验证目标 UUID、令牌域限制，再读取目标域。前端隐藏按钮仅用于交互提示。
2. 从同一 ExtendDB 端点强读 Namespaces 的 `NS#<UUID> / METADATA`。区分已激活、归档、未完成占位和读取故障。未完成或不存在的域不提供内容。仅在授权成功后用 [resolve_namespace](../../../libs/model-runtime/src/coa_model_runtime/control.py#L323) 取域键，映射缺失或冲突按依赖故障处理，不按名称猜测或补建。
3. 按[原生操作映射](../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L845)使用 Ontology 资源，资源 ID 与 namespace 属性取目标 UUID。所有 GET 要求 `viewOntology`，所有 POST 要求 `manageOntology`。写入向 Cedar 提供可信 `context.namespaceStatus`，执行 [default 的非 ACTIVE 禁写](../../../libs/common/src/coa_authorization/seed/default.cedar#L46)并在写边界检查 ACTIVE。归档域读按策略执行。
4. [require](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L104) 固定 Namespace，[require_on_resource](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L122) 可指定资源类型但尚未透传上下文。给后者扩展可选的服务端 context，复用 [单域决策](../../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L279)、授权强读复核与完整策略快照，不复制策略或按角色名放行。保留 MCP 的 Namespace 判权。
5. 后台任务只保存受保护的主体绑定引用、签发方与客户端、原令牌域限制和有效期上限，不保存 JWT。执行前和最终登记、发布登记、活动切换前重新读取当前绑定、账号、域状态与授权，身份变化、过期或依赖故障均停止。过期任务须由用户重新认证后发起新操作。不能用启动服务的操作员身份代替用户判权。

| 条件 | 对外行为 |
| --- | --- |
| 非法输入、跨主体或跨域游标 | 400，拒绝处理 |
| 无效访问令牌、禁用或未绑定主体、越域、Cedar 拒绝 | 无效认证 401，其余 403。禁止返回目标内容 |
| 已获准但资源不存在、重复参数冲突或部署竞争 | 缺失 404，冲突 409 |
| 无法可信读取状态、授权、制品或依赖服务 | 503，停止后续调用。任务 GET 逐次判权，存储不可读时也返回 503，仅在已读到持久化失败终态时返回 200 和 failed 及对应错误类别 |

审计沿用现有拒绝层并记录操作、目标 UUID、请求或任务 ID、阶段和稳定原因。区分身份、域限制、策略拒绝、服务不可用和版本冲突。错误、日志、浏览器证据及任务历史不含令牌、签名 URL、密钥、原始 Turtle 或内部文件路径。

### 4. 暂存对象只允许一次消费

```mermaid
sequenceDiagram
    actor U as Owner
    participant W as 本地控制台
    participant A as 本地 API
    participant P as 身份与 Cedar
    participant S as S3 兼容暂存
    participant C as 本体登记与任务存储
    U->>W: 选择 sales 和 Turtle
    W->>A: 申请上传地址
    A->>P: 检查 manageOntology 与状态
    A->>C: 保存上传意图
    A-->>W: 限时地址、对象键、本体标识
    W->>S: 单次条件 PUT
    W->>A: 提交导入
    A->>P: 重新检查主体和域
    A->>S: 核对绑定对象与大小
    A->>C: 条件受理任务
    A-->>W: 202 和 jobId
    A->>S: 读取指定对象
    A->>S: 离线解析与治理后持久化快照
    A->>P: 最终复核写权限
    A->>C: 核对消费记录、确认登记与任务终态
    W->>A: 按 jobId 轮询
    A->>P: 检查 viewOntology
    A-->>W: 终态和诊断
```

- **复用边界**　[原生本体签发](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/ontologies.py#L1820) 只签 Content-Type。[Proposal 签发](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py#L159) 已签 If-None-Match，但使用 Proposal 专属键。[前端条件 PUT](../../../packages/web-app/src/services/ontology-engine.ts#L374) 已处理 409 和 412。复用条件上传模式，由本地适配器补上目标限制、禁重定向、本体专用键和错误提示，不直接复用 Proposal 的资源身份。
- **签发**　使用独立的本机 S3 兼容端点、私有桶和专用凭据，服务端固定回环地址、区域、桶与允许的 Web Origin。禁用云端回退。对象键遵循原生 ontology-uploads/{UUID}/{uploadId}/{filename} 结构，随机部分由服务端生成，保存主体、UUID、本体 ID、允许格式、标题、到期时间与键。签名绑定 PUT、Content-Type 和 `If-None-Match: *`。先用真实浏览器验证预检、过期、篡改、并发写和重放。候选实现不支持时停止启用此功能，不能以覆盖后再查一次大小代替防覆盖。
- **直传**　客户端校验返回的目标端点，禁止重定向，仅向存储发送约定头，省略 Cookie 和 Authorization。地址持有者在失效前可能写入暂存区，撤权不保证已发 URL 立即作废。导入仍需原主体重新获准。签发和提交均限制输入，提交及流式读取检查配置的字节上限和实际长度，解析设置时间和资源上限。清理过期暂存时避开在途对象，至少等到签名过期才删除，防止删除后重放。
- **受理与重放**　[原生代理](../../../packages/ontology-engine/src/coa_ontology/api_proxy_handler.py#L75) 在调用导入前处理可选 clientToken。本地先重新判权，再按操作、稳定主体、UUID 和令牌占用，指纹涵盖规范化后的路径及去令牌请求体。原请求仍在受理可返回 409，完成受理即缓存 202 和 jobId，窗口为 24 小时，改参 409。重放只返回原受理结果，终态通过任务查询获得。首次受理才检查精确键、同主体、同域、同本体、有效期和元数据。禁止任意桶、前缀匹配或外部 URL。
- **上传消费与幂等分开**　上传意图绑定用途、请求指纹和预定结果 ID。省略令牌、换令牌或幂等到期后，同参可查回原任务，换用途或改参返回 409。消费与任务优先在同表条件提交。接管时原子检查状态、版本及到期条件，受理接管与任务租约分别验证，见 D3、D4。
- **结果恢复**　操作、稳定主体、UUID 和 clientToken 定位请求，指纹用于比对参数。生效前持久化预定结果 ID 和重建原回执所需的固定字段。重放先重新判权，再核对原操作、任务或业务登记。正文缺失时按已确认结果恢复原 202 或 201，发布按不可变清单和摘要重建。不得用任务当前终态替代原受理响应，不能仅因缓存缺失重新执行。结果无法确认时返回 503。
- **新请求与重试分开**　按[原生登记冲突](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py#L1197)及[异步错误处理](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/ontologies.py#L1946)，新对象普通导入已有正式 ID 仍先受理 202，任务终态 failed，注明登记冲突。用户更新模型时显式选择“导入新修订”。[原生失败处理](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/ontologies.py#L1856)仅检查 ingesting 状态。本地成功提交或失败清理均须核对占位所属 jobId 和代次。失败原因保留在任务上，未形成正式登记的 ID 允许换新对象更正重试。
- **任务执行**　按 `pending → running → completed | failed` 限并发领取，重启后仅接管已核对且租约过期的任务，代次条件阻止旧执行者提交。加载受控对象后用 [parse_single_graph](../../../libs/model-runtime/src/coa_model_runtime/graphs.py#L59) 离线解析，保留普通外部 IRI，禁止联网解析 owl:imports。执行第 5 节治理检查后固化内容、复核权限并提交。语法错误给出受控类别和可提取的行列号。原生[后台执行器](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/ontologies.py#L1886)依赖图、向量服务及 embeddings_sync，故仅替换本地执行器，不伪造向量计数。
- **交互**　[本地启动器](../../../packages/web-app/vite.local.ts#L41) 保持同源 API。在 Namespace 详情按本地开关装配组件，避免原生后台触发未绑定的归纳、基础本体或图查询。复用清单轮询显示已有在途项，对本人新提交的任务保存会话内 jobId，按其状态查询，避免同一任务开启两组定时器。刷新重新认证后继续查询，终态刷新清单。超时可继续查询，401 续期失败重新登录，403 或 503 清除受影响内容。退出、换号和切域取消请求、隔离缓存、忽略迟到响应。

### 5. 复用登记与图读取协议，隔离参考内容

- **登记与快照**　按 D1–D4 的结果绑定唯一的登记和任务存储。在 S3 兼容私有桶中区分临时上传和持久参考快照，分别隔离权限与清理规则。治理后按服务端生成的登记 ID 固化不可覆盖的对象和摘要，核对读回后才完成登记。以 UUID、公开 ontologyId 唯一定位成功行。业务读只展示已提交内容，部分失败保留原状态，恢复先核对意图、对象摘要、登记和任务。仅回收已确认无引用的对象。
- **治理**　签发、提交和相关读取均用 [is_reserved_ontology_id](../../../libs/common/src/coa_common/constants.py#L1098) 拒绝受治理指标 ID 及编码变体。独立执行保留名检查，不能把反复解码结果作为业务 ID。解析后复用[原生派生标记与治理词汇规则](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py#L2349)，移除 isMapped、physicalName、mappedDomain、mappedRange、queryBackend、dataSourceId 及受保护的指标声明。对本地无法解析的 `coa_import:*` [导入指令](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py#L2386) 明确拒绝。首份修订和后续新文件均适用。以治理后的内容计算可发布摘要，绝不将原始上传字节直接部署。
- **图读取**　优先按 [GraphStore](../../../packages/ontology-engine/src/coa_ontology/stores/base.py#L191) 的 [get_vertex](../../../packages/ontology-engine/src/coa_ontology/stores/base.py#L365) 和 [get_ontology_overview](../../../packages/ontology-engine/src/coa_ontology/stores/base.py#L440) 实现只读适配器。服务端限定到已授权登记，离线读取已校验快照，复用 [schema_subjects](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py#L674)、[原生概览投影](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/graph.py#L275)及 GraphVertex 模型。[原生路由](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/graph.py#L105) 内部获取图存储，缺少注入点时在本地处理器组合相同模型与规则，用契约对照测试验证。无需修改原生工厂、伪装成完整 GraphStore 或启动在线 Fuseki。
- **浏览**　[列表](../../../packages/web-app/src/services/ontology-engine.ts#L704) 支持原生筛选、nextToken、maxResults 优先于 limit，默认 50、范围 1–1000。空页仍有续键时继续。游标绑定主体、域、筛选与稳定排序，逐页重新判权。概览按 limit、offset 分别分页类、数据和对象属性，返回各自总数，sample 仅作预览。类详情按 domain / range 呈现属性与关系。普通查询如遇同域同 IRI 歧义，按已选本体取得登记引用再访问限定详情。

### 6. 显式修订、完整发布和隔离部署

按 UUID 和公开 ontologyId 建立唯一映射，为本地模型分配安全的单段内部 ID，复核存量注册冲突，通过 [graph_iri_for](../../../libs/model-runtime/src/coa_model_runtime/graphs.py#L38) 派生稳定图名。不自动认领既有 CLI 数据。用户通过两种方式创建修订，均由 POST `/local-model/revisions` 处理。

- **从登记创建**　验证原域、成功登记及已治理快照摘要，禁止以待完成、失败或越域登记作为来源。
- **导入新修订**　为同一公开本体重新申请上传地址并条件 PUT，提交 registrationId、baseRevisionId 和新 s3Key。复核基础修订同域同本体，按第 4 节单次消费和第 5 节治理规则处理。该操作不调用普通 IngestOntologyFromS3，不更新 Registry。新修订记录基础版本及新内容摘要。登记来源与后续本地修订可分别追溯。

**可发现性**　[原生类读取](../../../packages/ontology-engine/src/coa_ontology/catalog/routers/graph.py#L65) 接受 rdfs:Class 和 owl:Class。[VS01 声明类型](../../../libs/model-runtime/src/coa_model_runtime/terms.py#L45) 和 [Jena 发现投影](../../../libs/model-runtime/src/coa_model_runtime/jena.py#L327) 的识别范围更窄，仅调用术语校验可能通过却看不到类。修订阶段拒绝只用 rdfs:Class 声明的业务类和仅以通用 rdf:Property 声明的业务属性，列出图、IRI 与支持类型。业务类须显式声明 owl:Class，属性须声明 owl:DatatypeProperty 或 owl:ObjectProperty。注解不作为业务属性承诺。发布前按完整清单检查至少有一个可发现的类、各业务属性有可解析的 domain，允许跨图关联。保持 MCP 投影和 VS01 CLI 原有行为。

| 用户动作 | 实现边界 | 可观察结果 |
| --- | --- | --- |
| 创建修订 | 复核来源和摘要，按 [VS01 import](../../../packages/ontology-engine/src/coa_ontology/local/cli.py#L134) 校验单图，另用 [collect_terms](../../../libs/model-runtime/src/coa_model_runtime/terms.py#L189) 收集声明，检查类型与图内冲突。用 [register_ontology](../../../libs/model-runtime/src/coa_model_runtime/control.py#L331) 登记稳定图，调用 [save_revision](../../../libs/model-runtime/src/coa_model_runtime/artifacts.py#L91) 保存不可变文件，在本地扩展记录关联来源 | 只增加本地修订。允许合法的跨图引用留到整份发布校验 |
| 发布 | 明示本次完整清单及相对当前活动清单的新增、替换和移除，确认后对固定修订逐一验域、去重、验摘要。沿用 [cmd_publish 的组合顺序](../../../packages/ontology-engine/src/coa_ontology/local/cli.py#L158) 和 [validate_release_terms](../../../libs/model-runtime/src/coa_model_runtime/terms.py#L257) 校验归属、声明类型和跨图引用。写完整清单，校验图名、修订、路径、长度与摘要，再 [register_release](../../../libs/model-runtime/src/coa_model_runtime/control.py#L381) | 清单可读，发布 B 不会移动 A 的活动指针。禁止自动加入最新上传、复制遗漏项或把本地 ID 转成归纳版本号 |
| 部署 | 从已登记且未停用的发布加载。锁定服务端配置的空闲、持久且隔离的候选数据集，对比 [release_digest](../../../libs/model-runtime/src/coa_model_runtime/control.py#L477) 与 [manifest_sha256](../../../libs/model-runtime/src/coa_model_runtime/artifacts.py#L246)，核对已登记图、修订、清单逐项一致，再执行 [verify_release](../../../libs/model-runtime/src/coa_model_runtime/artifacts.py#L253)。使用 [ReleaseDeployer](../../../packages/ontology-engine/src/coa_ontology/local/deploy.py#L100) 全量加载、检查默认图为空、图集完全匹配及逐图读回同构，封存后按原序号条件切换 | 只有成功切换才告知已生效。失败保留原指针，竞争失败不得用新序号自动重试。无活动版本时沿用 MCP 的 NAMESPACE_UNAVAILABLE |

本地适配器直接组合 Python 接口，显式声明 [本地控制面包](../../../packages/local-control-plane/pyproject.toml)所需的 coa-model-runtime、coa-ontology 和对象存储依赖，检查导入顺序与锁文件。不在请求中执行 CLI 子进程。写 LocalControl 使用服务端固定操作员并单独审计真实主体。

**部署前**　[普通 deploy](../../../packages/ontology-engine/src/coa_ontology/local/deploy.py#L313) 没有调用 [隔离检查](../../../packages/ontology-engine/src/coa_ontology/local/deploy.py#L219)，[seal](../../../libs/model-runtime/src/coa_model_runtime/jena.py#L202) 仅封闭本适配器实例。由本地编排器按配置的物理实例和数据集唯一标识分配专用候选槽，禁止别名指向同一资源，写前持久条件占用，记录部署 ID、域、预期序号和状态。检查所有域活动指针，禁止其他入口并发写入这组候选。未确认、已封存和在用槽均不可分配，竞争者返回 409，无安全可用槽时返回 503。

**切换与回收**　[部署器](../../../packages/ontology-engine/src/coa_ontology/local/deploy.py#L254) 将 set_active 异常包装为 DeploymentConflictError。在受控 LocalControl 适配器的 [set_active](../../../libs/model-runtime/src/coa_model_runtime/control.py#L673) 前核对占用、发布、权限及状态，按原始异常区分权限、依赖和序号冲突。已受理任务用 failed 和原因报告。重启时逐条对照部署历史和活动指针，无法确认时隔离候选。旧槽保留给在途请求，禁止仅凭超时、重启或指针变化回收。现有 MCP 未提供跨进程在途计数，首期只允许受信操作员在暂停写入、排空读者并核对所有引用后清理和释放。

本地控制面与 HTTP MCP 共用状态根目录。MCP 仍通过 [resolve_schema](../../../packages/mcp-server/src/coa_mcp/local_discovery.py#L62) 读取一次当前部署及其固定图集，再经 [Jena](../../../libs/model-runtime/src/coa_model_runtime/jena.py#L290) 读对应槽。O06 的域状态检查约束新增的控制面调用，不假定已有 MCP 会读取 Namespaces 表。不改 MCP 的鉴权失败语义和工具输入。

## Risks / Trade-offs

- **本地 S3 兼容性尚未实测** → 先固定可复现的候选镜像摘要、配置、签名方式和端口，实测浏览器 CORS、签名头及单次写入。失败记录阻断，禁止用内存存储的通过结果替代。
- **ExtendDB、SQLite、文件和 Fuseki 无共同事务** → 写入前保留带请求摘要及预定结果 ID 的操作记录。修订按不可变文件及来源索引核对，发布按登记与清单摘要核对，部署按发布、候选端点、预期序号和部署历史核对。提交结果不确定时先查权威记录，已成功只修复进度，冲突或无法唯一确认时停止并报告，不重放切换或删除已激活内容。
- **最终判权与本地提交之间仍有时间差** → 尽量靠近写入复核，记录最后一次决策的阶段和时间。验证在复核之前已确认的撤权和故障，不宣称跨存储原子撤权。任务过期要重新受理，换取不持久化长期凭据。
- **误把当前目录当作在线模型** → 页面并列展示上传来源、选定修订、已发布清单与当前生效版本。失败保留旧版标识，禁止把目录结果注入 MCP。原生归纳入口在本地未启用时隐藏。

## Migration Plan

1. VS-CONSOLE-02 验收归档后先复核主规格、路由、Owner 绑定、状态枚举、持久目录与已有 UUID。备份控制库和制品，预检端口及空闲槽。按现行本地 API 顺序安装端点配置后再导入原生授权模块。
2. 在隔离环境执行 D1–D4 并形成存储决策，按结论配置唯一权威存储。预检私有桶和持久快照，用专用凭据、固定镜像与真实浏览器验证上传能力。检查两组 API 契约、现有 CLI 数据可读及只读 MCP 端点可达，再同时启用本地控制面及 Web 功能。
3. 下表为待执行的业务验收。使用真实 Keycloak、ExtendDB、持久 S3 兼容存储和 Fuseki。记录组件版本、基线提交、请求阶段、有效决策、登记及发布摘要、切换序号与脱敏结果。故障注入和实测证据分别标注。

| 用例 | 操作及通过标准 |
| --- | --- |
| O01 | 管理员创建 sales 并授予 Owner。Owner 通过浏览器上传 Order、Customer、orderNumber 和 placedBy，观察任务完成。重启后仍能浏览属性与关系，未产生修订、归纳版本、发布或部署 |
| O02 | 验证无效 Turtle、保留 ID、派生标记、导入指令、同 ID 新上传、过期、并发、重放和恢复。旧登记保持可读。仅 rdfs:Class 的登记可浏览，创建修订明确拒绝 |
| O03 | 两个域导入同一类 IRI，属性分别为 orderNumber 和 trackingCode。双域用户逐域检查，单域用户直访另一域被拒。交叉提交对象键、游标、登记和修订均不能串域 |
| O04 | 平台只读用户能浏览，直调所有写路径均拒绝。以隔离夹具归档域后再次验证 Owner 的写拒绝和按策略读取，无须新增归档功能 |
| O05 | 发布并部署 A，用同一绑定主体的独立 MCP 客户端令牌调用 `describe_schema`，显式传 `includeProperties=true`。通过“导入新修订”为 B 增加 orderDate，原参考登记保持不变，仅发布时仍为 A，部署后首次发现返回 B 和新属性。候选 C 校验失败、并发竞争或占用者重启时，读取仍指向最后成功激活的版本 |
| O06 | 分别切断域状态和授权读取，观察入口拒绝及后续存储、Fuseki 调用计数为零。在登记前及切换前再次注入故障或撤权，检查故障点之后没有新增图访问或活动切换。恢复后直接发首个请求并按现有权限判定 |

4. 关闭功能时停止接收新写入，冻结任务、核对未决记录，关闭本地路由及 Web 开关。保留活动槽、发布、目录和证据。若需恢复在线模型，用已有 VS01 回滚流程重新校验目标发布，不能直接改 SQLite 指针。仅清理本轮创建且确认无引用的资源。
