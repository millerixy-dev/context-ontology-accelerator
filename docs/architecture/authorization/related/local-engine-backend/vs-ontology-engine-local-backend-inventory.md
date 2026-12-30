# vs-ontology-engine-local-backend 外围操作盘点（任务 1.2）

按 tasks.md 1.2，沿真实原生发布与部署调用链盘点外围操作与可配置端点。全部结论以 `9318d98a` 原生源码为依据（见[基线核验](vs-ontology-engine-local-backend-baseline.md)）；"已有覆盖"指 [VS-ONTOLOGY-01 存储验证](../ontology-management/vs-ontology-01-storage-validation.md)。判定规则：先用 COA 已支持的配置项，实测确认协议缺口才在外围加适配器（design.md Decision 3）。

## 1. 入口与授权链

| 环节 | 原生实现 | 契约 | 判定 |
| --- | --- | --- | --- |
| API 网关 | `infra/lib/stacks/services/api-stack.ts#L598` `SpecRestApi` | 原生 OpenAPI（Smithy）导出的 AWS 托管 REST API | 托管入口不可用时按需外围适配 |
| 请求授权器 | `packages/control-plane/src/coa_control_plane/authorization/handler.py:963` `handler()` | API Gateway **REQUEST authorizer** Lambda 事件：`methodArn`/`headers`/`httpMethod`/`resource`/`pathParameters` → IAM policy（Allow/Deny）。Token 校验（OIDC/JWKS）+ Cedar `_map_request_to_cedar`（未知路由 fail-closed 为 denyAll）+ 角色表读取（`RESOURCE_ROLE_MAPPINGS_TABLE_NAME`、`ROLES_TABLE_NAME`，DynamoDB） | Lambda 事件转换缺口 → `ApiGatewayEventAdapter` 条件新增 |
| API 代理 | `packages/ontology-engine/src/coa_ontology/api_proxy_handler.py:405` `handler()` | API Gateway **Lambda proxy** 事件（`resource`/`httpMethod`/`pathParameters`/`headers`/`body`）→ 转发 `ONTOLOGY_ENGINE_ENDPOINT`（原生 Engine FastAPI，Service Connect :8001）→ Lambda proxy 响应。含 `/system-health` 直答、namespaceId 校验、`_CONTAINED_READS` governed 可见性、`_IDEMPOTENT_POSTS` clientToken 幂等（`coa_common.idempotency`，幂等表 `IDEMPOTENCY_TABLE`） | 同上，与授权器共用一个外围入口适配器 |
| Engine 本体 | `packages/ontology-engine/src/coa_ontology/`（FastAPI） | 原生 Smithy 路由的后端实现 | 原样本地启动，`WORKBENCH_BACKEND=opensearch_neptune` |

Engine 读取的受信主体：API 代理转发 `X-Coa-Principal` 等 header（`api_proxy_handler.py:993` 注释所述约定）；空白 principal 视为内部调用。1.3 已实测：版本/部署记录的 `createdBy`/`requestedBy` 与授权主体一致（见 `evidence/api-cases.jsonl` C12、`evidence/e2e-aba.jsonl` E04）。

**1.3/1.4 实测判定（`deploy/macos/vs-onto-engine-local/api_entry.py`，`ApiGatewayEventAdapter` 已落地）**：

| 项 | 实测结果 |
| --- | --- |
| 事件转换 | 纯翻译层：路由表直接取自代理 `_PATH_MAP`（79 条 + `/system-health`），零自维护路由；headers 小写、`pathParameters` 对代理事件保持百分号编码、对授权器事件解码——与 REST API v1 行为一致。授权器 context 并入 `requestContext.authorizer` |
| 授权链 | 原生授权器/代理**零改动**进程内装配；Keycloak `coa-local-test` realm + `coa-ontology-entry` 客户端（code+PKCE，aud 映射 `coa-local-api`）；Cedar/角色表经 ExtendDB PrincipalIndex GSI 正常解析（GSI create/query 实测可用，无适配） |
| 验证案例 | `api-cases.jsonl` 14/14：未认证 403 显式拒绝；越权（无角色）403；跨域双向拒绝（C04，steward→B 与 cross→A 都 403、各自域内 200）；ARCHIVED 域写 403/读 200（C05，原生 forbid 语义）；授权依赖故障 fail-closed（C06：ExtendDB 停机 → 403，恢复 → 200）；控制面路由不在本 API → 403 Missing Authentication Token（C07）；代理已登记但授权器未映射的 10 条路由 → denyAll 显式拒绝（C08）；引擎 404/422 原样透传（C09）；clientToken 重放同回执 + 体不一致 409（C10）；写回执丢失后中断→查询确认→重放同回执（C11，幂等表记录 `created_at` 早于重试）；主体边界：代理无名 DELETE 前置 400 守卫 + Engine 侧 `X-Coa-Principal` 422 主体门（C12）；查询别名转发（C13）；畸形 namespaceId → Cedar 按资源 id 拒绝（C04b，事件顺序授权器先于集成） |
| 载荷发现 | 部署轮询期间出现瞬时 403：ExtendDB 高负载下角色表读偶发失败 → 原生授权器 fail-closed Deny（与 AWS DynamoDB 节流下行为一致），恢复后正常 |
| 1.4 配置 | 独立 Namespace（A/B/C，v4 UUID）、专属表（`vs-onto-engine-local-{ontology,idempotency,rrm,roles,namespaces}`）、专属桶 `coa-ontology-artifacts-local`、Fuseki 单数据集、服务身份（coa-deploy/coa-reader、SeaweedFS 凭据）由 `authz-seed` + compose 装配；`coa-local-api`（`packages/local-control-plane`）工作区零修改 |

## 2. DynamoDB 兼容端点（版本事务与部署锁）

客户端：`boto3` resource，端点经 `AWS_ENDPOINT_URL_DYNAMODB`（COA 已支持配置项），表 `DYNAMODB_TABLE`（默认 `ontology-engine`）、区域 `DYNAMODB_REGION`。单表 PK/SK 布局见 `dynamo_store.py` 模块文档。

| 原生操作 | 调用点 | 请求/响应/失败语义 | 判定 |
| --- | --- | --- | --- |
| 版本号预留 | `registry.py:395` `reserve_next_version` | `put_item` + `ConditionExpression=attribute_not_exists(PK)`；`ConditionalCheckFailedException` → `PublishInProgressError`（并发预留恰一胜者，调用方重试） | 需实测（2.1）；条件写已有覆盖（D4） |
| 首版引导事务 | `registry.py:462` `commit_bootstrap_version` | `transact_write_items`：Update 版本行（expected `PUBLISHING`）+ Put `ACTIVE`（`attribute_not_exists`）。取消时读 `CancellationReasons` 按动作顺序（`registry.py:261-263`，`Code == "ConditionalCheckFailed"`），两项同时失败时 `e.failed[0]` 优先 → `VersionStateError`（版本状态冲突优先于 ACTIVE 已存在） | 需实测（2.6）：TransactWriteItems、按序 CancellationReasons |
| Fenced ACTIVE/完成/进度 | `registry.py:566,673,690` `_fenced` | 事务内 `ConditionCheck/Update/Delete DEPLOYLOCK`（`deployment_id = :id`）；条件失败 → `DeployLockLostError` | 需实测（2.6）：锁竞争、接管、旧持锁者被拒 |
| 部署锁获取 | `registry.py:779` `acquire_deploy_lock` | `put_item DEPLOYLOCK` 条件 `attribute_not_exists(PK) OR attribute_not_exists(heartbeat_ts) OR heartbeat_ts < :stale`（stale = now − `ONTOLOGY_VERSION_STALE_SECONDS`=1800）；失败后回读 holder 报 `DeployLockHeldError`；botocore 重试落定后 holder==self 视为成功 | 需实测（2.6）：超时接管语义 |
| 强一致读与分页 | `registry.py:143,150,752` | `get_item ConsistentRead=True`；`query ConsistentRead + begins_with + ScanIndexForward + LastEvaluatedKey` 循环（`serving_deployment` 有分页预算） | 分页已有覆盖（D1）；需在 ExtendDB 复测 ConsistentRead |
| 陈旧清扫 | `registry.py:293,699` | `sweep_stale_record`：`PUBLISHING` 900 s（`ONTOLOGY_PUBLISH_STALE_SECONDS`）、`DEPLOYING` 1800 s；条件 `expected_updated_at` 失败即让位；`stage=done` 后被清扫的部署记 `partial=True` | 需实测（2.6） |
| 幂等表 | `coa_common.idempotency` `IDEMPOTENCY_TABLE` | 发布 201/部署 202 clientToken 重放 | 已有覆盖（D3/S1-S6），沿用 |

## 3. S3 兼容存储（版本快照与 latest/）

客户端：`dynamo_store._get_s3()` = `regional_s3_client(REGION)`（`libs/common/src/coa_common/s3.py:31`）：SigV4 `s3v4` + **virtual addressing style**；桶名必须显式 `ONTOLOGY_ARTIFACTS_BUCKET`（否则 STS 回退派生，自托管须避免）。端点可经 `AWS_ENDPOINT_URL_S3`（boto3 服务级端点环境变量）。

键布局（`storage.py`）：`ontologies/{ns}/versions/v{n}/<file>`（不可变，manifest 最后写）、`ontologies/{ns}/latest/<file>`、`proposals/{ns}/{proposal_id}/{version}/{artifact}.ttl`、`ontology-uploads/`。

| 原生操作 | 调用点 | 请求/响应/失败语义 | 判定 |
| --- | --- | --- | --- |
| 条件写快照 | `storage.py:71` `_put` | `put_object` + `IfNoneMatch="*"`；`PreconditionFailed`(412)/`ConditionalRequestConflict`(409) → `SnapshotExistsError` | 已实测：SeaweedFS **4.59** 正确返回 `PreconditionFailed` 且内容保留；3.80 忽略该头（静默覆盖，缺口已在装配中通过固定 4.59+ 镜像规避）。get/head/copy/presign/delete 冒烟通过，IP 端点下 virtual addressing 自动退化为 path-style |
| 读对象 | `storage.py:87` `_get` | `get_object`；`NoSuchKey`/`404` → `None`；区分权限不足与不存在 | 需实测 |
| 预签名 GET | `storage.py:145` | `generate_presigned_url` + `ResponseContentDisposition`；virtual-host 风格主机名（IP 端点时 botocore 行为需实测，可能退化为 path-style） | 需实测（2.2） |
| latest/ 同步 | `storage.py:160` `publish_to_latest` | `copy_object` ×3（`VKG_FILES`：vkg/ontology.ttl、mappings.r2rml、vkg/schema.sql）+ 缺失文件 `delete_object`；非原子幂等，失败必须重试且不得发成功事件 | 需实测 |
| 清空 latest/ | `storage.py:188` `clear_latest` | `delete_object` ×3 | 需实测 |
| VKG 制品探测 | VKG 侧 | `HeadObject` + 读 `latest/` | 需实测（VKG 消费者装配时） |

## 4. 图存储：Neptune DB → Fuseki/TDB2

客户端：`stores/neptune_db_graph.py`，httpx 直调 + SigV4。配置：`NDB_ENDPOINT`、`NDB_IAM_AUTH`（默认 `true`）、`NDB_REGION`、`NDB_TIMEOUT`（30 s，update/GSP 取 max(30,120)）。

| 原生操作 | 调用点 | 请求/响应/失败语义 | 判定 |
| --- | --- | --- | --- |
| SPARQL 查询 | `neptune_db_graph.py:238` `_sparql_query` | `POST {NDB_ENDPOINT}/sparql`，form `query=...`，`Accept: application/sparql-results+json`；≥400 → `_raise_for_neptune_status`（JSON body `code`/`requestId`；`MemoryLimitExceededException` 触发 OOM 重试） | 配置项绕过认证：`NDB_IAM_AUTH=false` 时 `_sign` 返回空头（`:179`）——无需认证适配。**路径缺口**：Fuseki 数据集路径为 `/{ds}/sparql` 等，需外围反代/适配 |
| SPARQL Update | `:272` `_sparql_update` | `POST {NDB_ENDPOINT}/sparql`，form `update=...`。部署链使用：`DROP SILENT GRAPH`（stage 前清理、失败清理）、`INSERT DATA { GRAPH ... }`（marker）、`MOVE GRAPH a TO GRAPH b`（swap） | 同上；`MOVE` 由 TDB2 执行（Jena 支持 SPARQL 1.1 MOVE） |
| GSP 写图 | `:314` `_gsp_post_turtle` | `POST {NDB_ENDPOINT}/sparql/gsp/?graph=<quote(uri,safe='')>`，body `text/turtle`（避免 8 KB INSERT 批次上限） | **路径缺口**：Fuseki 为 `/{ds}/data?graph=` |
| 错误映射 | `:195` `_raise_for_neptune_status` | 解析 JSON body；非 JSON → `body=None` 仅影响错误摘要，不 crash；OOM 重试对 Fuseki 永不触发（无该 code），无碍 | 无需适配 |

部署链的图操作序列（`deploy.py:583-664,836-916`）：`stage` = staging graph（`{base}/{ns}/` 在线读者枚举前缀之外）DROP SILENT → `create_ontology/store_classes_batch/store_properties_batch/load_turtle`（GSP+update）→ `INSERT DATA` marker `<staging> wb:deploymentId "<id>"` → `_count_triples` 核数 + `ASK owl:versionInfo`；`swap` = `MOVE staging TO domain`（错误状态=回滚；无响应=悬置，等 `_AMBIGUOUS_MOVE_WAIT_SECONDS=150` 后按 marker 判定）→ 核对 marker → `DELETE DATA` marker → `set_active`（fenced）；失败且 `may_have_moved=False` 时 DROP staging。

判定：**路径重写在 Engine 进程外**（外围反代或 `NeptuneProtocolAdapter` 条件新增）。候选：轻量 HTTP 反代把 `/sparql` → `/{ds}/query|update`、`/sparql/gsp/?graph=` → `/{ds}/data?graph=`。TDB2 单数据集承载候选图与在线图（design.md Decision 3）。

**实测缺口（2.3，必须由适配器补齐）**：Jena Fuseki 6.2.0 / TDB2 的原生 `MOVE GRAPH a TO GRAPH b` 在并发读下丢失数据——source 被清空而 destination 未接收（`storage-cases.jsonl` F2 系列证据；且损坏后串行重试仍失败）。Neptune 保证 MOVE 在单个 update 内原子完成，TDB2 实测不保证。`NeptuneProtocolAdapter`（本装配中的 `deploy/macos/vs-onto-engine-local/neptune_adapter.py`）因此把每个 `MOVE` 重写为**单请求多操作**：`DROP SILENT GRAPH <dest>; INSERT DATA { GRAPH <dest> { <经 GSP 读回的 source turtle> } }; DROP SILENT GRAPH <src>`——Jena 对一个 update 请求内的全部操作按单个事务执行（实测 3 并发读者 × 160 次读零混合态、marker 正确落位），恢复 Neptune 的切换语义。MOVE 前读 source 是安全的：原生部署锁保证部署期唯一写者。

**实测缺口补充（4.1，真实本体数据暴露）**：GSP 读回的前缀声明不能留在 `INSERT DATA` 块内。本 Fuseki 6.2.0 镜像的 GSP GET（`Accept: text/turtle`）对真实本体数据按行输出前缀声明（实测两种拼法：Turtle `@prefix x: <...> .` 与 SPARQL 风格 `PREFIX x: <...>`），SPARQL 语法只允许其作为请求最前面的 prologue——嵌入块内即解析失败（`Encountered " "prefix" "PREFIX "`）。2.3 的单三元组用例图无可前缀化的命名空间，未暴露此问题。适配器已把两种前缀行提升为请求开头 prologue（`_turtle_to_sparql_fragment`），4.1 真实部署链 swap 实测通过。

## 5. 向量：OpenSearch 与嵌入

| 环节 | 原生实现 | 语义 | 判定 |
| --- | --- | --- | --- |
| OpenSearch 客户端 | `libs/common/src/coa_common/opensearch/client.py` `AossVectorClient`（`OpenSearchVectorStore` 的 `_aoss()`） | opensearch-py + `AWSV4SignerAuth`（service **aoss**）；ensure_index（Faiss/HNSW method block，过滤能力回读校验）、bulk 写、knn_search（服务端 filter）、count、delete_by_term（删后复验循环）、`delete_embeddings_for_ontology` | **实测缺口**：`_build_signed_client` 写死 `port=443`/`use_ssl=True`（AOSS 线格式），自托管 `http://host:9200` 无法经现有配置表达；且 2.19.1 的 `DISABLE_SECURITY` 仍装 TLS demo 配置（需 `DISABLE_SECURITY_PLUGIN=true` 才是纯 HTTP）。`OpenSearchProtocolAdapter` 以**启动包装**形态落地：`deploy/macos/vs-onto-engine-local/os_compat/sitecustomize.py`（PYTHONPATH 注入，`OSS_INSECURE=true` 时重包装 `_build_signed_client` 支持 http 端点，https 路径原样）。实测 6/6（索引创建、bulk、filtered kNN、scoped delete、namespace 隔离、索引删除） |
| 嵌入生成 | `packages/ontology-engine/src/coa_ontology/bedrock_embeddings.py` `BedrockEmbeddingClient` → `coa_common.BedrockEmbedder.embed_documents` | boto3 `bedrock-runtime` `invoke_model`；默认模型 `DEFAULT_EMBED_MODEL_ID = us.cohere.embed-v4:0`（**Cohere 契约**：请求 `{"texts":[...], "input_type", "output_dimension", "embedding_types":["float"]}`，响应 `{"embeddings":{"float":[[...]]}}`；Titan 单文本契约在 `_request_body` 的非 Cohere 分支） | **实测**：端点环境变量是 `AWS_ENDPOINT_URL_BEDROCK_RUNTIME`（服务 ID "Bedrock Runtime"，`AWS_ENDPOINT_URL_BEDROCK` 不生效）。本地 invoke_model 兼容服务（`embed_server.py`，双契约 Titan+Cohere）实测通过；`BedrockRuntimeAdapter` 无需实现。嵌入维度 1024、确定性向量、搜索命中与删除验证见 `vector-cases.jsonl` |
| 部署嵌入序列 | `deploy.py:667` `_replace_embeddings` | 先 Bedrock 计算并暂存（`_CapturingVectorStore`），再删旧向量 → `wait_for_embeddings_deleted`（仍可搜索则失败）→ `store_embeddings_batch`，确认数不足即失败 | 随 4.x 端到端复验 |

## 6. 事件：EventBridge PutEvents → VKG 重载

原生实现：`deploy.py:769` `emit_ontology_deployed` — boto3 `client("events")` `put_events` 单 entry：`Source={EVENT_SOURCE_PREFIX}.ontology`、`DetailType=ontology.deployed`、`Detail` JSON `{namespace, version("v{n}"|null), deploymentId, s3Bucket, s3Prefix(=ontologies/{ns}/latest/)}`；`FailedEntryCount>0` → `RuntimeError`（notify 步骤按 `_run_step` 重试 3 次退避）。

| 判定 | 说明 |
| --- | --- |
| 端点接入 | **实测确认**：`AWS_ENDPOINT_URL_EVENTBRIDGE` 使原生 `emit_ontology_deployed` 的 boto3 `put_events` 打到本地端点；现成组件均未实现该 REST 契约，`EventBridgePutEventsAdapter` 已落地为 compose 服务 `eventbridge_endpoint.py`（:8334，`X-Amz-Target: AmazonEventBridge.PutEvents` → 转发消费者；消费者不可达时按条返回 `FailedEntryCount`，原生 notify 步骤的重试语义实测复验）。证据 `events-cases.jsonl`（E1-E6 全过：受理、重载后 `ontologyVersion` 确认、重复/迟到丢弃不回退、入队失败与恢复、重载失败记录、`latest/` 制品缺失拒绝） |
| 消费者 | `KubernetesVkgReloadConsumer` 已实现为 `deploy/macos/vs-onto-engine-local/vkg_consumer.py`（本地形态）：按 boto3 直读原生表布局（`PK=NAMESPACE#{ns}`, `SK=DEPLOY#{id}` 倒序第一条，`ConsistentRead`）核对 `DEPLOYED` 且为最新部署，并 `HeadObject` 核对 `latest/` 制品（ontology.ttl/mappings.r2rml——VKG entrypoint 启动读取的正是这三个制品），再触发重载并以 `vkg_demo.py` 的 `ontologyVersion`（取自 `latest/ontology.ttl` 的 `owl:versionInfo`，对应原生 VKG 翻译响应语义）确认；幂等键 `(namespace, deploymentId)`。K8s 形态仅重载动作不同（deployment 滚动重启） |

## 7. 汇总：条件新增判定

| 适配器 | 触发缺口 | 本地演示预期 |
| --- | --- | --- |
| `ApiGatewayEventAdapter` | HTTP ↔ API Gateway Lambda proxy / REQUEST authorizer 事件 | 需要（入口复用原生授权与代理的前提） |
| `NeptuneProtocolAdapter`（或等价外围反代） | `/sparql`、`/sparql/gsp/?graph=` 与 Fuseki `/{ds}/query|update|data` 路径差异 | 需要（SigV4 经 `NDB_IAM_AUTH=false` 配置绕开，不构成缺口） |
| `OpenSearchProtocolAdapter` | AWSV4SignerAuth(service=aoss) 与自托管安全层 | 预期不需要（无安全插件实测放行），正式现场再评 |
| `BedrockRuntimeAdapter` | invoke_model 契约 | 预期不需要（本地 invoke_model 兼容服务 + `AWS_ENDPOINT_URL_BEDROCK`），实测确认 |
| `EventBridgePutEventsAdapter` | PutEvents REST 契约 | 需要（无现成兼容端点，实测确认后实现） |
| `KubernetesVkgReloadConsumer` | 计划新增职责（非协议缺口） | 需要（本地以进程/docker 形态装配） |

## 8. 与 1.3/1.4 的衔接

- 1.3：以 `ApiGatewayEventAdapter` 复用原生授权器与代理处理器，验证路径映射、`X-Coa-Principal` 传递、越权/跨域/归档域拒绝、授权依赖故障（角色表读失败 → Deny）与写请求结果不明的幂等重放（D3/S5 已有语义）。
- 1.4：原生装配使用独立 Namespace（新登记）、独立表名/桶名/TDB2 数据集；`coa-local-api` 与其 `control.sqlite3`/槽位不动。交叉访问用两条入口分别尝试对方 Namespace 的写操作，预期双方按各自授权/契约拒绝。
