# vs-ontology-engine-local-backend 装配说明

日常混合开发环境统一使用 [deploy/macos/dev.sh](../dev.sh)，构建、启停、状态和日志见 [Mac 操作说明](../README.md)。本文件保留下层装配及专项验收细节。


本目录是已归档 `vs-ontology-engine-local-backend` 变更的独立自托管装配（OpenSpec tasks 3.1）：以 COA 0.4 原生发布与部署链为主干（基线 `9318d98a`，原生代码零改动），只在外围替换专属云服务。全部外围组件、实测缺口与证据清单见
[外围操作盘点](../../../docs/architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-inventory.md)。

## 默认 Compose 启动（路线 B）

从仓库根目录运行 `./scripts/vs-onto-engine-local.sh up`，默认启动对象存储、JDBC 测试库和既有辅助服务。Fuseki 与 Neptune 适配器属于 `route-a` profile，默认不启动。脚本会停止本项目此前运行的这两个服务，保留卷。需要历史原生图发布回归时使用 `./scripts/vs-onto-engine-local.sh up --rdf`。可同时使用 `--vector` 启动检索组件。

路线 B 的 MCP 与 SQL Serve 是本机 Python 进程，依照 [TTL 读取说明](../../shared/sdm-connector/README.md#单模型-ttl-读取vs-ontology-010)和[LLM 装配说明](../../shared/sdm-connector/llm.md)启动，并指向同一 TTL 清单。Compose 只提供辅助基础设施，SQL Serve 通过 `SDM_SQL_LLM_FACTORY` 接入兼容模型，真实 SDM 查询仍使用外部 SDM API。

## 组件与端口

| 组件 | 端口 | 形态 | 职责与原生契约 |
| --- | --- | --- | --- |
| Fuseki（Jena 6.2.0，单 TDB2 数据集 `coa`） | 127.0.0.1:3035 | compose（openmetadata/fuseki，digest 固定） | Neptune 替身；shiro.ini basic auth（`coa-deploy`/`coa-reader`，凭据在 `.env`，启动时渲染进 volume） |
| NeptuneProtocolAdapter | 127.0.0.1:8182 | compose（python:3.12-slim，挂载 `neptune_adapter.py`） | Engine 的 `NDB_ENDPOINT`。路径重写 `/sparql`→`/coa/query|update`、GSP→`/coa/data`；注入 basic auth；`MOVE` 重写为单请求多操作（TDB2 并发读缺口）并提升前缀声明 prologue（两项均为实测缺口，见 inventory §4） |
| SeaweedFS 4.59 | 127.0.0.1:8333（S3，path-style）、9333 | compose（chrislusf/seaweedfs） | S3 替身；桶 `coa-ontology-artifacts-local`。**必须 ≥4.59**：3.80 对 `IfNoneMatch: *` 静默覆盖（实测缺口，见 inventory §3） |
| embed server | 127.0.0.1:8183 | compose（挂载 `embed_server.py`） | Bedrock Runtime `invoke_model` 兼容（Cohere `texts[]` 与 Titan 双契约），端点经 `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` |
| EventBridge PutEvents 端点 | 127.0.0.1:8334 | compose（挂载 `eventbridge_endpoint.py`） | `X-Amz-Target: AmazonEventBridge.PutEvents` REST 契约 → 转发消费者；消费者不可达按条 `FailedEntryCount`（原生 notify 重试语义实测复验） |
| VKG reload consumer | 127.0.0.1:8335 | compose（挂载 `vkg_consumer.py`） | `KubernetesVkgReloadConsumer` 本地形态：读原生部署表 + `HeadObject` 核对 `latest/` → 触发原生 VKG 重载；幂等键 `(namespace, deploymentId)` |
| 原生 VKG | 127.0.0.1:8336 | compose（原生镜像 + `Dockerfile.vkg`） | 原生 `packages/vkg`（Ontop 5.5.0）+ 外围进程重启入口；`GET /health`、`POST /sparql/translate`，版本与健康由原生翻译服务返回 |
| OpenSearch 2.19.1 | 127.0.0.1:9200 | compose（profile `vector`） | AOSS 替身。`DISABLE_SECURITY_PLUGIN=true` 才是真禁 TLS；Engine 进程以 `os_compat/sitecustomize.py`（`OSS_INSECURE=true`）重包装 AOSS 传输（实测缺口，见 inventory §5） |
| ApiGatewayEventAdapter | 127.0.0.1:8337 | 本机进程（`api_entry.py`） | 本地 HTTP 入口：REQUEST authorizer 事件 → 原生授权器 + Lambda proxy 事件 → 原生代理（同进程装配），路由表直接取自代理 `_PATH_MAP` |
| 原生 Engine FastAPI | 127.0.0.1:8001 | 本机进程（uvicorn `coa_ontology.main:app`，`WORKBENCH_BACKEND=opensearch_neptune`） | 原生引擎原样启动；`build_stores` 于 import 时执行，缺配置快速失败（阻止就绪） |
| ExtendDB（标准版，DynamoDB 兼容） | 127.0.0.1:18080 | 前序变更容器 `vs-console01-extenddb` | 原生版本事务/锁/幂等表与授权器角色表（GSI `PrincipalIndex`/`NamespaceGrantsIndex` 实测可用）；专属表 `vs-onto-engine-local-{ontology,idempotency,rrm,roles,namespaces}` |
| Keycloak | 127.0.0.1:8081（realm `coa-local-test`） | 前序变更容器 `coa-vs-auth02-keycloak` | OIDC/JWKS。专属 fixture（`authz-seed` 创建）：用户 `onto-steward/onto-cross/onto-outsider`（同密码，`.env` 的 `COA_ONTO_LOCAL_TEST_PASSWORD`）、组 `onto-a-group`、code+PKCE 客户端 `coa-ontology-entry`（aud 映射 `coa-local-api`）。既有 realm 对象零改动 |

端口段 3031-3034、18080、8901-8902 属于前序变更（vs-onto01 / vs-console01 / 本地 MCP query），本装配不占用。

## 快速启动

```bash
# 0) 前置：Keycloak 与 ExtendDB 已由前序变更装配运行（8081 / 18080）
./scripts/vs-onto-engine-local.sh up --rdf --vector   # 历史图发布回归，含 Fuseki 与 OpenSearch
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

## JDBC 数据源自托管接入（vs-jdbc-source-local）

本装配把原生控制台的 JDBC 向导接到本机 PostgreSQL 与自托管协议兼容服务：原生 Web、Smithy 契约、`packages/sources` 与 `packages/ontology-engine` 源码零改动，扩展全部位于 `deploy/macos/vs-onto-engine-local/` 与启动脚本。设计、扩展点与开闭原则核对见 [归档设计文档](../../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/design.md)，能力规格见 [local-jdbc-source](../../../openspec/specs/local-jdbc-source/spec.md)、[local-source-catalog](../../../openspec/specs/local-source-catalog/spec.md)、[local-credential-alias](../../../openspec/specs/local-credential-alias/spec.md)、[local-bulk-review](../../../openspec/specs/local-bulk-review/spec.md) 与 [local-inducible-source-projection](../../../openspec/specs/local-inducible-source-projection/spec.md)（EP-7 能力规格）。

### 新增组件与端口

| 组件 | 端口 | 形态 | 职责与原生契约 |
| --- | --- | --- | --- |
| PostgreSQL 16（`jdbc-postgres`） | 127.0.0.1:15432 | compose（仅绑定回环） | 验收 JDBC 目标，库 `pc_insurance`，用户 `pc_app`；首次启动执行 `pc_insurance` 子集 DDL 与样例数据（5 张业务表） |
| Secrets Manager / STS 协议兼容端点 | 127.0.0.1:8339 | 本机进程（`secrets` / `secrets_endpoint.py`） | 读取本机凭据文件，应答 `GetSecretValue`、`DescribeSecret`、`ListTags` 与 STS `GetCallerIdentity`（固定账号 `000000000000`）；不访问 AWS |
| DataZone 资产协议兼容端点 | 127.0.0.1:8340 | 本机进程（`datazone` / `datazone_endpoint.py`） | 承载原生 `metadata_writer` 与表路由的资产读写（`Search`、`CreateAsset`、`CreateAssetRevision`、`GetAsset`、`DeleteAsset`），资产持久到 ExtendDB 专表 `vs-onto-engine-local-datazone-assets`；同时应答命名空间流的项目操作 |
| 本机扫描工作进程 | — | 本机进程（`scan-worker` / `scan_worker.py`） | 轮询 `vs-onto-engine-local-source-scan-jobs`，按状态机顺序调用未修改的 `discovery_handler` 与无富化分支的 `enrichment_handler`；条件写认领任务避免并发重复扫描 |
| 数据目录端点 | 127.0.0.1:8341（默认） | 本机进程（`data-catalog` / `data_catalog_endpoint.py`） | 提供引擎原生 `GET /api/v1/catalogs/{datasourceId}`，只返回已批准表经资产读取转换后的目录 |
| SQS 协议兼容端点 | 127.0.0.1:8342（默认） | 本机进程（`sqs` / `sqs_endpoint.py`） | 仅回环内存队列，应答 `SendMessage` / `ReceiveMessage` / `DeleteMessage` / `GetQueueAttributes` / `GetQueueUrl`（JSON 与 Query 双协议），以可见性超时实现至少一次投递；不访问 AWS |
| 本机批量评审工作进程 | — | 本机进程（`bulk-review-worker` / `bulk_review_worker.py`） | 轮询上述队列，以原生 SQS 事件形状调用未修改的 `coa_sources.database.bulk_review.worker.handler`，承载 `Approve source` / `Reject source` 与重扫结算 |

### 开关

启动脚本默认全部关闭；只有显式设置下列变量时才注入对应装配，关闭后入口与引擎回到原生默认行为。

| 变量 | 作用 |
| --- | --- |
| `VS_ONTO_ENGINE_SOURCES_ROUTES=1` | 入口注册 `SourceRoutes`，绑定原生 `/namespaces/{namespaceId}/sources…` 模板；未设置时这些路径返回 403 |
| `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` | 为入口注入 `CREDENTIAL_ALIAS=1`，创建 JDBC 数据源时凭据留空则按 Namespace 自动补全第一条绑定凭据，凭据短名映射为完整 ARN，详情响应折回短名；未设置时按原生契约要求完整 ARN |
| `VS_ONTO_ENGINE_DATA_CATALOG=1` | 为 `engine` 注入 `DATA_CATALOG_URL=http://127.0.0.1:${VS_ONTO_ENGINE_CATALOG_PORT:-8341}`；未设置时引擎使用原生默认 `http://localhost:8003` |
| `VS_ONTO_ENGINE_BULK_REVIEW=1` | 为入口注入 `REVIEW_QUEUE_URL` 与 `AWS_ENDPOINT_URL_SQS`（指向 `sqs` 端点），使控制台 `Approve source` / `Reject source` 与重扫结算走通原生批量评审；未设置时入口按原生行为返回 `500 REVIEW_QUEUE_URL not configured` |
| `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` | 为入口注入 `INDUCIBLE_PROJECTION=1`（依赖 `VS_ONTO_ENGINE_SOURCES_ROUTES=1`）：数据源列表响应中，把已发现全部表评审通过的 `PENDING_REVIEW` 数据库源投影为 `APPROVED`，使 Induce Ontology 弹窗可选；只读投影，详见下文 EP-7 小节；未设置时列表与原生逐字节一致 |
| `VS_ONTO_ENGINE_CP_ROUTES=1` | 入口注册 `ControlPlaneRoutes`（命名空间/角色/授权），浏览器管理命名空间时需要；可与 `SOURCES_ROUTES` 独立开关 |
| `VS_ONTO_ENGINE_JDBC_NAMESPACE` | 凭据条目的 `coa:namespace` 绑定目标，默认验收 Namespace `33333333-3333-4333-8333-333333333333` |
| `VS_ONTO_ENGINE_CATALOG_PORT` | 数据目录端点端口，默认 `8341` |
| `VS_ONTO_ENGINE_SQS_PORT` | SQS 兼容端点端口，默认 `8342` |
| `VS_ONTO_ENGINE_PG_PORT` / `VS_ONTO_ENGINE_SECRETS_PORT` / `VS_ONTO_ENGINE_DATAZONE_PORT` | 覆盖 `15432` / `8339` / `8340` |
| `VS_ONTO_ENGINE_ORIGIN` / `VS_ONTO_ENGINE_CP_ORIGIN` | 入口 `ALLOWED_ORIGIN`，默认 `http://127.0.0.1:5173` |
| `VS_ONTO_ENGINE_DATAZONE_DOMAIN` / `VS_ONTO_ENGINE_RESOURCE_PREFIX` | 原生 DataZone 域与资源前缀，默认 `coa-local-domain` / `vs-onto-engine-local-` |

### 本机凭据文件格式

`jdbc-credentials` 命令生成 `deploy/macos/vs-onto-engine-local/jdbc-credentials.json`（已加入 `.gitignore`，模式 600，密码取自 `.env` 的 `COA_JDBC_PG_PASSWORD`），不含凭据的示例见 [jdbc-credentials.example.json](jdbc-credentials.example.json)。文件为 `{"version": 1, "secrets": [...]}`，每条包含：

- `arn`：Smithy `SecretArn` 形状的 ARN 形式标识，账号固定为 `000000000000`。启用 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` 时控制台凭据字段可留空，入口按 `coa:namespace` 选择第一条绑定凭据并补成该 ARN；也可填写 `:secret:` 之后的短名（如 `vsjdbc/pc-insurance-pcapp-L0cal01`）或完整 ARN，详情读回显示短名。
- `username` / `password`：数据库用户名与密码，仅由 8339 端点在内存应答，不写日志、错误或接口响应。
- `tags`：必须含 `coa:namespace` 且等于目标 Namespace UUID，供未修改的原生 `check_secret_namespace_binding` 校验；未绑定凭据返回 400。

生成文件包含三条：正常凭据、故意错误密码（4.3 认证失败用例）、不同 ARN 的正常凭据（4.3 不可达主机用例）。自动补全按文件顺序取第一条绑定当前 Namespace 的凭据，因此正常凭据排在最前；负向用例需显式填写其完整 ARN 或短名。端点进程要求的权限位为 600，过宽时拒绝启动。

### 从零启动与接入步骤

```bash
# 0) 前置：Keycloak (:8081) 与 ExtendDB (:18080) 已由前序变更运行
./scripts/vs-onto-engine-local.sh up --vector      # 含 jdbc-postgres (:15432)
./scripts/vs-onto-engine-local.sh authz-seed       # onto-steward 等授权 fixture
./scripts/vs-onto-engine-local.sh cp-seed          # 控制台命名空间管理 client / nni-admin（可选）
./scripts/vs-onto-engine-local.sh jdbc-credentials # 生成模式 600 的本机凭据文件

# 1) 各终端前台启动协议兼容端点与工作进程（顺序：凭据 → DataZone → 数据目录/扫描/批量评审）
./scripts/vs-onto-engine-local.sh secrets
./scripts/vs-onto-engine-local.sh datazone
./scripts/vs-onto-engine-local.sh data-catalog
./scripts/vs-onto-engine-local.sh scan-worker
./scripts/vs-onto-engine-local.sh sqs                 # 批量评审队列（:8342）
./scripts/vs-onto-engine-local.sh bulk-review-worker  # Approve/Reject source 消费进程

# 2) 入口与引擎（各自终端）
VS_ONTO_ENGINE_BULK_REVIEW=1 VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1 \
VS_ONTO_ENGINE_CP_ROUTES=1 VS_ONTO_ENGINE_SOURCES_ROUTES=1 \
  ./scripts/vs-onto-engine-local.sh entry
VS_ONTO_ENGINE_DATA_CATALOG=1 \
  ./scripts/vs-onto-engine-local.sh engine

# 3) 控制台（回环 5173）
pnpm --filter coa-web-app exec vite --host 127.0.0.1
```

在浏览器中登录 `onto-steward`，进入 Ontology Local A 的 Sources → Connect source，选择 JDBC database / PostgreSQL，填写主机 `127.0.0.1`、端口 `15432`、库 `pc_insurance`，`Credential secret ARN` 留空即可（入口自动补全第一条绑定该 Namespace 的正常凭据；也可填短名 `vsjdbc/pc-insurance-pcapp-L0cal01` 或完整 ARN），取消勾选 AI metadata enrichment 后提交；扫描工作进程把数据源推进到待评审，核对 5 张表后点击 `Approve source`（一次批准整源，需启用 `VS_ONTO_ENGINE_BULK_REVIEW=1` 并运行 `sqs` + `bulk-review-worker`）或逐表 `Approve selected`；`GET http://127.0.0.1:8341/api/v1/catalogs/{sourceId}` 随即返回已批准表，本体归纳即可基于真实 schema 生成提案。

### 验收命令

```bash
./scripts/vs-onto-engine-local.sh sources-ddb-cases # 1.1 原生 DAO 与 ExtendDB 兼容冒烟
./scripts/vs-onto-engine-local.sh secrets-cases     # 2.2 凭据绑定与未绑定拒绝
./scripts/vs-onto-engine-local.sh sources-cases     # 3.1/3.3/4.3/5.1 路由组、授权、扫描、评审
uv run --no-sync python scripts/vs-onto-engine-local/case_credential_alias.py # 凭据留空/短名/透传/400 与详情折回
uv run --no-sync python scripts/vs-onto-engine-local/case_credential_alias.py --closed # 关闭开关后的原生拒绝
uv run --no-sync python scripts/vs-onto-engine-local/case_bulk_review.py # Approve/Reject source 与目录读回
uv run --no-sync python scripts/vs-onto-engine-local/case_bulk_review.py --closed # 关闭开关后的原生 500
uv run --no-sync --with "playwright==1.61.0" python \
    scripts/vs-native-jdbc-source/verify_bulk_review.py # 浏览器点击 Approve source
uv run --no-sync --with "playwright==1.61.0" python \
    scripts/vs-native-jdbc-source/verify_credential_alias.py # 浏览器留空凭据向导
uv run --no-sync --with "playwright==1.61.0" python \
    scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py # 6.1 浏览器端到端
uv run --no-sync python scripts/vs-onto-engine-local/case_e2e.py close-extension # 6.2 关闭扩展
```

6.1 证据（提案类与已批准表一一对应、无 `-mock` 夹具、表单/评审/归纳/提案截图）落盘 `~/.coa-vs-onto-engine-local/evidence/browser/`；6.2 证据落盘 `~/.coa-vs-onto-engine-local/evidence/e2e-close-extension.jsonl`。6.1 与 6.2 会按引擎的 `DATA_CATALOG_URL` 配置自行启动所需的数据目录端点，无需额外改引擎；运行 6.2 前需先停止 `entry`、`data-catalog` 与 `scan-worker` 进程以体现“扩展关闭”。

### 可诱导数据源投影（vs-local-inducible-source-projection，EP-7）

`VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` 在 `SourceRoutes.dispatch` 的响应后处理接缝上启用只读投影
（`inducible_projection.py`，与凭据别名折叠按序组合）：对 `GET /namespaces/{namespaceId}/sources` 的
2xx 列表响应，凡原生状态为 `PENDING_REVIEW` 的数据库源，若其 `tablesApproved > 0` 且等于
`tablesDiscovered`（预筛），且经原生 `read_assets_for_datasource` 复核全部已发现表均评审通过
（复用数据目录端点的 `approved_databases` 谓词，不附加列级条件），则该条目在本次响应中投影为
`APPROVED`，从而出现在 Induce Ontology 弹窗的 Data sources 下拉中。

- **只读边界**：投影只改写列表响应的 `status` 字段；ExtendDB 中数据源行、扫描任务、审计与表/列评审
  记录不写。详情接口仍返回原生 `PENDING_REVIEW`，数据目录端点与 `POST /induce` 语义不变。源列表页与
  命名空间页对符合条件的数据源同样显示 `APPROVED`，以详情页为准。
- **实时性**：资格在每次列表读取时重新判定，不缓存；评审撤销、新增待评审表或删除数据源后，下一次
  列表读取即不再投影。计数漂移导致的预筛跳过会记 `projection_prescreen_skip` warning；存储异常一律
  fail-closed 回落原生响应。
- **启用**：确认 EP-1~EP-6 已运行且存在已评审 JDBC 数据源后，在 `entry` 设置
  `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` 重启入口即可。
- **关闭**：取消该变量重启入口，列表恢复原生 `PENDING_REVIEW`；已写入的数据源与评审记录保留，
  重新开启后再次投影。

### 关闭扩展

停止 `bulk-review-worker`、`sqs`、`scan-worker`、`data-catalog`、`datazone`、`secrets` 进程，并不再设置 `VS_ONTO_ENGINE_BULK_REVIEW`、`VS_ONTO_ENGINE_SOURCES_ROUTES`、`VS_ONTO_ENGINE_CREDENTIAL_ALIAS`、`VS_ONTO_ENGINE_INDUCIBLE_PROJECTION` 与 `VS_ONTO_ENGINE_DATA_CATALOG` 重启入口与引擎；此时入口回到本体路由、`-mock` 归纳与控制台登录保持可用，ExtendDB 中已写入的数据源与评审记录保留，重新启用后可读回。仅关闭 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS` 时，控制台留空凭据由服务端原生校验拒绝，完整 ARN 仍可创建数据源且详情保留完整 ARN；仅关闭 `VS_ONTO_ENGINE_BULK_REVIEW` 时，`Approve source` / `Reject source` 返回原生 `500 REVIEW_QUEUE_URL not configured`，逐表 `Approve selected` 仍可用；仅关闭 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION` 时，数据源列表恢复原生 `PENDING_REVIEW`，其余能力不受影响。

### 未验证范围

- **AI 元数据富化（Bedrock）**：仅支持 `metadataEnrichmentEnabled=false`；开启时扫描按原生失败链落 `SCAN_FAILED`/`FAILED`，不发起富化调用。
- **JDBC 数据源查询**：不实现通过 JDBC 数据源执行 Tier 2 查询或 Athena 联邦查询；`queryable` 保持 `false`。
- **其他引擎**：MySQL、Redshift、Oracle、SQL Server、Snowflake 沿用原生 `information_schema` 方言，但未搭建验收环境，未验证。
- **队列持久性**：`sqs` 端点使用回环内存队列，进程重启时未消费消息不保留；数据源状态仍以 ExtendDB 为准，重试 `Approve source` / `Reject source` 可恢复。未实现真实 AWS SQS 的 FIFO、死信队列或跨进程高可用。
- **其他连接器与流水线组件**：不实现 Step Functions、ECS enrichment 与 Glue / Databricks / Custom connector / SPARQL / Documents 数据源；SQS 兼容端点仅服务批量评审队列，不替代扫描 SQS。

## Explorer 浏览（vs-ontology-016 / vs-ontology-017）

`VS_ONTO_ENGINE_EXPLORER=1` 让引擎在路线 B（`VS_ONTO_ENGINE_TTL_DEPLOY=1`）下，用命名空间的 ACTIVE TTL 发布回答 Explorer 的列表、搜索、本体概览与顶点读取（`GET /namespaces/{namespaceId}/graph/search`、`GET /namespaces/{namespaceId}/graph/ontology-overview`、`GET /namespaces/{namespaceId}/graph/vertex`、`/graph/class`、`/graph/object-property`、`/graph/datatype-property`）。该开关默认关闭，关闭时这些读取沿用路线 B 的原生拒绝。

- **装配**：只向引擎进程注入 `COA_EXPLORER_BACKEND=active_ttl`；入口、控制台与图服务不变。开关要求路线 B 已启用，否则脚本直接失败；引擎自身在 `COA_EXPLORER_BACKEND` 与 `ONTOLOGY_DEPLOY_BACKEND` / `WORKBENCH_BACKEND` 的组合不成立时拒绝启动。
- **只读边界**：不构造图存储，进程仍报告无图能力；写入与 `/graph/schema` 保持 TTL-only 的原生拒绝。顶点读取与 Graph 视图的 `sample=true` 自 vs-ontology-017 起由读取器回答。
- **每次请求一个快照**：按 ACTIVE 行 → 已发布版本 → 已登记本体解析并校验一次清单与文件，页与总数取自同一快照，交付前复核 ACTIVE 指针；解析失败、摘要不符、文件越界、读中切换一律拒绝并返回脱敏 503，不返回空页。仅有效快照的无匹配查询返回成功空页。
- **行为对齐**：匹配规则（本地名或任一标签的大小写不敏感子串，`*`/空/空白匹配全部）、排序、命中字段、命名图 URI、概览分桶与排序沿用原生图存储；空白节点主语不入列表（rdflib 每次解析的标识不稳定，会破坏分页稳定性）。顶点记录沿用原生字段（`uri`、`graph_uris`、`types`、`labels`、`comments`、`alt_labels`、`superseded`、`is_mapped`、`edges`），邻居标签按命名空间语言选取，邻居 `kind` 取最具体的类型，重复边按 `(predicate, direction, 邻居 URI, 邻居 kind)` 去重。
- **并列类型**：一个资源同时声明两个等特异度类型（同时是 `owl:ObjectProperty` 与 `owl:DatatypeProperty`）时，`kind` 取解析顺序中先出现的一个；原生 SPARQL 结果顺序同样不保证，因此跨请求不保证同一取值。
- **关闭**：取消该变量重启引擎即可，`/graph` 读取恢复路线 B 的原生拒绝，已发布制品与 ACTIVE 指针不受影响。

```bash
export VS_ONTO_ENGINE_TTL_DEPLOY=1
export VS_ONTO_ENGINE_EXPLORER=1
./scripts/vs-onto-engine-local.sh engine   # 终端 1
./scripts/vs-onto-engine-local.sh entry    # 终端 2
```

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

## 原生 VKG 与 SeaweedFS

先构建原生基础镜像，再启动独立外围入口。原生代码无需修改，实例默认服务验收 Namespace `33333333-3333-4333-8333-333333333333`；其他 Namespace 需单独实例，通过 `VKG_NAMESPACE` 配置。

```bash
docker build -t coa-vkg:self-hosted packages/vkg
# 首次从旧装配升级，先移除占用 8336 的旧替身（保留数据卷）：
docker rm -f coa-vs-onto-engine-local-vkg-demo-1
docker compose -f deploy/macos/vs-onto-engine-local/compose.yaml up -d --build vkg vkg-consumer eventbridge
curl --fail http://127.0.0.1:8336/health
./scripts/vs-onto-engine-local.sh native-vkg-cases --b-version 4
```

若旧替身仍占用 8336，先移除它，再启动新服务。基础镜像从原生 entrypoint 通过 `AWS_ENDPOINT_URL_S3=http://seaweedfs:8333` 读取桶的固定键，包含 ontology、R2RML 和可选 schema。无制品或无有效映射时原生功能健康检查返回 503。

外围 `vkg_runtime.py` 管理原生进程组，重载时清理实例内旧制品并重新运行原生 entrypoint；对外代理原生翻译结果。`POST /reload` 属于外围运维入口，仅发布到宿主机回环地址，接收 `namespace` 和可选 `version`。重载以真实 Ontop 查询重写健康检查和版本一致为成功条件。禁止向此实例提交其他 Namespace 的翻译和重载。

事件消费者先接收 `ontology.deployed`，等待 Engine 提交 `DEPLOYED` 后核对当前部署和制品，再重启 VKG。原生部署完成与 VKG 就绪分别观测；重载期间查询可能返回 503。消费者是演示用内存队列，重启后需要重放尚未确认的事件，生产环境应接入持久事件服务。消费者仅在成功后去重，失败事件可再次提交。

`native-vkg-cases --b-version N` 经原生 API 重部署已有的 v1、vN、v1，自动等待事件重载，并对每个版本发出映射类查询，断言 SQL 含真实源表且版本正确；证据写入 `~/.coa-vs-onto-engine-local/evidence/native-vkg.jsonl`。它不重新发布已有快照，也不查询业务行。历史 v2 存在对象属性与文字值映射冲突，不能用于原生 Ontop 成功验收；本轮经设计器删除新提案中的冲突属性并发布 v4，用 v4 作为 B。夹具准备可通过 `uv run python scripts/vs-onto-engine-local/prepare_native_vkg.py` 重现（会创建新的提案和发布版本，输出实际版本号，再传给 `--b-version`）。此夹具是显式减少一项测试映射，不能视为修复历史 v2 或验证该冲突字段。推荐 SeaweedFS + ExtendDB 作为自托管验收组件。客户现场适配另按 [独立跟踪清单](../../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend/customer-site-adaptation.md) 执行，不作为本 change 的完成前置。

现行行为契约见 [自托管本体引擎主规格](../../../openspec/specs/local-ontology-engine-backend/spec.md)。
