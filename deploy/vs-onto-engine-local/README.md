# vs-ontology-engine-local-backend 装配说明

本目录是 `vs-ontology-engine-local-backend` 变更的独立自托管装配（OpenSpec tasks 3.1）：以 COA 0.4 原生发布与部署链为主干（基线 `9318d98a`，原生代码零改动），只在外围替换专属云服务。全部外围组件、实测缺口与证据清单见
[外围操作盘点](../../docs/architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-inventory.md)。

## 组件与端口

| 组件 | 端口 | 形态 | 职责与原生契约 |
| --- | --- | --- | --- |
| Fuseki（Jena 6.2.0，单 TDB2 数据集 `coa`） | 127.0.0.1:3035 | compose（openmetadata/fuseki，digest 固定） | Neptune 替身；shiro.ini basic auth（`coa-deploy`/`coa-reader`，凭据在 `.env`，启动时渲染进 volume） |
| NeptuneProtocolAdapter | 127.0.0.1:8182 | compose（python:3.12-slim，挂载 `neptune_adapter.py`） | Engine 的 `NDB_ENDPOINT`。路径重写 `/sparql`→`/coa/query|update`、GSP→`/coa/data`；注入 basic auth；`MOVE` 重写为单请求多操作（TDB2 并发读缺口）并提升前缀声明 prologue（两项均为实测缺口，见 inventory §4） |
| SeaweedFS 4.59 | 127.0.0.1:8333（S3，path-style）、9333 | compose（chrislusf/seaweedfs） | S3 替身；桶 `coa-ontology-artifacts-local`。**必须 ≥4.59**：3.80 对 `IfNoneMatch: *` 静默覆盖（实测缺口，见 inventory §3） |
| embed server | 127.0.0.1:8183 | compose（挂载 `embed_server.py`） | Bedrock Runtime `invoke_model` 兼容（Cohere `texts[]` 与 Titan 双契约），端点经 `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` |
| EventBridge PutEvents 端点 | 127.0.0.1:8334 | compose（挂载 `eventbridge_endpoint.py`） | `X-Amz-Target: AmazonEventBridge.PutEvents` REST 契约 → 转发消费者；消费者不可达按条 `FailedEntryCount`（原生 notify 重试语义实测复验） |
| VKG reload consumer | 127.0.0.1:8335 | compose（挂载 `vkg_consumer.py`） | `KubernetesVkgReloadConsumer` 本地形态：读原生部署表 + `HeadObject` 核对 `latest/` → 触发 `vkg-demo` 重载；幂等键 `(namespace, deploymentId)` |
| vkg-demo | 127.0.0.1:8336 | compose（挂载 `vkg_demo.py`） | VKG entrypoint 交接替身：`GET /health`、`POST /reload`，`ontologyVersion` 取自 `latest/ontology.ttl` 的 `owl:versionInfo` |
| OpenSearch 2.19.1 | 127.0.0.1:9200 | compose（profile `vector`） | AOSS 替身。`DISABLE_SECURITY_PLUGIN=true` 才是真禁 TLS；Engine 进程以 `os_compat/sitecustomize.py`（`OSS_INSECURE=true`）重包装 AOSS 传输（实测缺口，见 inventory §5） |
| ApiGatewayEventAdapter | 127.0.0.1:8337 | 本机进程（`api_entry.py`） | 本地 HTTP 入口：REQUEST authorizer 事件 → 原生授权器 + Lambda proxy 事件 → 原生代理（同进程装配），路由表直接取自代理 `_PATH_MAP` |
| 原生 Engine FastAPI | 127.0.0.1:8001 | 本机进程（uvicorn `coa_ontology.main:app`，`WORKBENCH_BACKEND=opensearch_neptune`） | 原生引擎原样启动；`build_stores` 于 import 时执行，缺配置快速失败（阻止就绪） |
| ExtendDB（标准版，DynamoDB 兼容） | 127.0.0.1:18080 | 前序变更容器 `vs-console01-extenddb` | 原生版本事务/锁/幂等表与授权器角色表（GSI `PrincipalIndex`/`NamespaceGrantsIndex` 实测可用）；专属表 `vs-onto-engine-local-{ontology,idempotency,rrm,roles,namespaces}` |
| Keycloak | 127.0.0.1:8081（realm `coa-local-test`） | 前序变更容器 `coa-vs-auth02-keycloak` | OIDC/JWKS。专属 fixture（`authz-seed` 创建）：用户 `onto-steward/onto-cross/onto-outsider`（同密码，`.env` 的 `COA_ONTO_LOCAL_TEST_PASSWORD`）、组 `onto-a-group`、code+PKCE 客户端 `coa-ontology-entry`（aud 映射 `coa-local-api`）。既有 realm 对象零改动 |

端口段 3031-3034、18080、8901-8902 属于前序变更（vs-onto01 / vs-console01 / 本地 MCP query），本装配不占用。

## 快速启动

```bash
# 0) 前置：Keycloak 与 ExtendDB 已由前序变更装配运行（8081 / 18080）
./scripts/vs-onto-engine-local.sh up --vector   # SeaweedFS + Fuseki + 外围容器 + OpenSearch
./scripts/vs-onto-engine-local.sh authz-seed    # 原生形授权表（ExtendDB）+ Keycloak fixture + GSI 读回校验
./scripts/vs-onto-engine-local.sh engine        # 终端 1：原生 Engine（:8001，前台）
./scripts/vs-onto-engine-local.sh entry         # 终端 2：ApiGatewayEventAdapter（:8337，前台）
curl -s http://127.0.0.1:8337/ping              # 入口健康（本地专用探测）
curl -s http://127.0.0.1:8001/readiness         # graph/vector/embeddings 应为 ok；
                                                # description_llm 为已知降级项（见下）
```

`./scripts/vs-onto-engine-local.sh env` 打印 Engine 侧环境；`authz-env` 打印入口侧环境（授权器 + 代理 + 幂等 + 角色表）。

## 验收命令

```bash
./scripts/vs-onto-engine-local.sh api-cases        # tasks 1.3/1.4：入口案例（14 项）
./scripts/vs-onto-engine-local.sh dynamo-cases     # tasks 2.1+2.6：ExtendDB 版本事务/锁（25 项）
./scripts/vs-onto-engine-local.sh storage-cases    # tasks 2.2+2.3：SeaweedFS/Fuseki（21 项）
./scripts/vs-onto-engine-local.sh events-cases     # task 2.5：PutEvents → VKG（10 项）
./scripts/vs-onto-engine-local.sh vector-cases     # task 2.4：AOSS 传输 + 嵌入（6 项）
./scripts/vs-onto-engine-local.sh e2e-aba          # task 4.1：真实提案→发布(deploy:false)→部署 A→B→A
./scripts/vs-onto-engine-local.sh e2e-failures     # task 4.2：切换前/后失败、VKG 重载失败与恢复
./scripts/vs-onto-engine-local.sh e2e-rebuild      # task 4.2：保留卷重建后读回 + 重部署
./scripts/vs-onto-engine-local.sh aws-audit        # task 3.1：无 AWS 端点访问证据（env + 运行时连接）
./scripts/vs-onto-engine-local.sh down             # 停栈；卷保留（TDB2/对象/索引持久）
```

证据落盘 `~/.coa-vs-onto-engine-local/evidence/*.jsonl`。

## A→B→A 流程说明（e2e-aba）

1. `POST /induce`（`ds-pc-insurance-mock` 是引擎原生内置的 mock 目录读取路径，不依赖外部目录服务与 LLM；`groundingMode=NONE` 跳过重排）生成提案 A（13 表）。
2. B 在 A 受理**之前**诱导：原生重复防护将候选指纹（表名+列+FK）与已受理提案比对，A 受理后再诱导同表集会短路为 `duplicate_of`。本地装配将引擎 mock fixture 暂存为 12 表子集（`packages/tests/fixtures/data-catalog/sample_data/pc_insurance.json`，符号链接改实文件并带来源注记；原生 fixture 未改动），使 B 指纹可区分。
3. B 经**真实设计器路径**差异化：`POST .../studio`（幂等打开草稿）→ `POST .../studio/changes`（`add_class DataGovernancePolicy`，无 LLM）→ 受理需带草稿 `expectedRevision`。
4. 两次受理均 `deploy:false`（发布与部署分离）；部署走原生 stage→swap→embeddings→registry→latest→notify 全链，读取面断言覆盖版本记录/部署记录/在线图/`latest/`/VKG `ontologyVersion`。
5. 一个 Namespace 只发布一个本体前缀（原生 `StudioConflict` 守卫），A/B 同用 `http://coa.local/pc#`。

## 已知降级项与本地 fixture

### ExtendDB 与 sources 数据面兼容说明（vs-jdbc-source-local）

`sources-ddb-cases`（tasks 1.1）用原生 `DynamoDBDAO` + `scan_run` 围栏对专属表
`vs-onto-engine-local-sources`（PK/SK + GSI ByNamespace/BySourceType/ByName）与
`vs-onto-engine-local-source-scan-jobs`（PK/SK + GSI ByNamespace）做了全量读写冒烟
（25 项，证据 `~/.coa-vs-onto-engine-local/evidence/sources-ddb-cases.jsonl`）：

- **已验证支持**：条件 Put/Update（`attribute_not_exists(PK)`、`SCAN_RUN_FENCE` 的
  `#run <= :run` 拒旧写入）、三个 GSI 上的键条件查询、KEYS_ONLY 投影、
  `batch_get`/`batch_delete`、`transact_write_items`（Put+Delete）、
  `atomic_increment` 计数、带 FilterExpression 的 scan。未发现不支持的操作。
- **行为差异（非缺失）**：GSI 索引异步生效（真实 DynamoDB 同为最终一致）——写入后
  立即按 GSI 查询可能少读，冒烟用例以有界轮询等待索引可见；入口路径沿原生代码的
  分页/重试语义，不受影响。

### Secrets Manager 与 STS 兼容端点（vs-jdbc-source-local）

`secrets` 命令在本机启动 `secrets_endpoint.py`（仅回环 8339），从生成的
`jdbc-credentials.json` 应答原生凭据链路的三类调用（`secrets-cases` 证据
`~/.coa-vs-onto-engine-local/evidence/secrets-binding-cases.jsonl`）：

- **已知降级（STS 固定账号）**：原生绑定校验在凭据 ARN 携带账号时经 STS
  `GetCallerIdentity` 解析部署账号（`libs/common/src/coa_common/secret_binding.py`）。
  本装配的端点同时应答 STS query 协议并固定返回账号 `000000000000`，与装配内其他
  ARN（如 `NNI_PROJECT_ACCESS_ROLE_ARN`）一致；端点进程关闭后绑定校验按
  `unverifiable/retryable` 失败（原生映射 503），不会把凭据读成跨账号跳过。
- **拒绝语义**：未绑定凭据（标签未列入该 Namespace 或凭据不存在）是 definite 拒绝
  （`ResourceNotFound` 以 HTTP 400 应答），原生创建路径映射为 400 而非 503；
  用例 `endpoint-unreachable` 与 `not-listed`/`unknown-arn` 分别钉住 503 与 400 两侧。
- 凭据文件模式 600，端点不记录请求体，日志经脱敏过滤器处理；入口与扫描进程经
  `SECRETS_ENV`（`AWS_ENDPOINT_URL_SECRETS_MANAGER`/`AWS_ENDPOINT_URL_STS`）指向该端点。

- **description_llm**：readiness 探针调 Bedrock `converse`（`us.anthropic.claude-sonnet-4-6`）。本装配未实现 converse 兼容端点，探针为 error。该调用只属于 Studio 归纳（LLM 描述生成/重排），**不在发布与部署链上**；发布/部署所需的 invoke_model（嵌入）已由 embed server 覆盖。
- 引擎进程读取 `packages/tests/.../pc_insurance.json`（12 表子集，见上）；`packages/ontology-engine/tests/fixtures` 原生 fixture 保持原样。
- 3.2 的控制台验收复用本入口；`ALLOWED_ORIGIN` 需按控制台来源设置（默认空）。
