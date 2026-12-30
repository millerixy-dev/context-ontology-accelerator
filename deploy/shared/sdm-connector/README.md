# VS-SDM-01 自托管 SDM 连接器登记（connector registry & namespace binding）

本目录是跨环境共用的 SDM 运行代码和配置契约。安装与运维入口见 [Mac 本机](../../macos/README.md)、[企业内部 K8s](../../enterprise-k8s/README.md)、[政务云](../../government-cloud/README.md)，按各环境的身份、存储和生命周期装配。

`vs-sdm-01-connector-registry`（已归档）的部署物：独立源登记入口（`sdm_connector.entry`）+ Lambda/Athena 管理兼容端点。现行行为见主规格 [self-hosted-connector-registry](../../../openspec/specs/self-hosted-connector-registry/spec.md)，设计与验收记录见归档目录 [design.md](../../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/design.md) / [acceptance.md](../../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/acceptance.md)，总体实施规划见 [COA 自托管 SDM 连接器](../../../docs/architecture/coa-sdm-self-hosted-connector.md)。

## 组成

| 进程 | 入口 | 端口 | 职责 |
|---|---|---|---|
| SDM 源登记入口 | `python -m sdm_connector.entry`（在 `deploy/shared/sdm-connector/` 下） | `API_ENTRY_PORT`（默认 `8337`，与原装配入口错开时用 `API_ENTRY_HOST`/`API_ENTRY_PORT` 指定） | 只装配 `SdmSourceRoutes` 路由组：原生鉴权 → `BindingGuard` 受信绑定检查 → 原生 sources handler |
| 管理兼容端点 | 同一进程内 `SdmManagementEndpoint` | `SDM_MANAGEMENT_HOST:SDM_MANAGEMENT_PORT`（默认 `127.0.0.1:8343`） | 只服务 `ListTags` 与 `Get/Create/DeleteDataCatalog`，供原生 create/delete 流程的 SDK 客户端解析 |

普通源（JDBC、Glue、文档等）不经此进程，继续走未修改的原装配入口 `deploy/macos/vs-onto-engine-local/api_entry.py`。

## 信任边界

- 受信决定只来自部署侧的注册表文件（`SDM_CONNECTOR_REGISTRY`），请求本身永远不能扩大绑定：namespace、ARN、database、模型范围与表范围全部以注册表为准。
- 注册表只保存凭据**引用**（`metadataCredentialRef`/`queryCredentialRef`），不保存密钥值；源记录、公开响应和日志同样不含密钥。
- 管理端点的目录归属索引由可信源记录与派生目录名构建：登记一个目录必须存在派生自 `sourceId` 的源行，且该行记录的 ARN 在注册表内；否则拒绝。删除目录从不查注册表——绑定撤销后清理仍可用。
- 启动即拒绝回退云端：`AWS_ENDPOINT_URL_LAMBDA` 与 `AWS_ENDPOINT_URL_ATHENA` 缺失时进程拒绝启动，原生 SDK 客户端在本机永远不会解析到 AWS 默认端点。
- 绑定撤销（从注册表移除）后：新登记与配置更新被拒；已登记源的读取与重扫被后续切片复核；删除清理不受影响。

## 环境变量

必填（缺失即拒绝启动）：

| 变量 | 用途 |
|---|---|
| `SDM_CONNECTOR_REGISTRY` | 受信注册表 JSON 路径，启动时一次性完整校验 |
| `AWS_ENDPOINT_URL_LAMBDA` | 原生 ListTags 客户端指向管理端点 |
| `AWS_ENDPOINT_URL_ATHENA` | 原生 Get/Create/DeleteDataCatalog 客户端指向管理端点 |
| `ONTOLOGY_ENGINE_ENDPOINT` / `JWKS_ISSUER` | 原生 authorizer 装配所需 |
| `AWS_REGION` | 区域；注册表 ARN 区域必须与之一致 |
| `RESOURCE_PREFIX` | 目录名派生前缀（如 `coa-local`） |
| `ALLOWED_ORIGIN` | 响应 CORS 头 |
| `SOURCES_TABLE` / `SOURCE_SCAN_JOBS_TABLE` / `NAMESPACES_TABLE` / `IDEMPOTENCY_TABLE` / `BUCKET_NAME` | 原生 sources 流程的表与桶 |
| `RESOURCE_ROLE_MAPPINGS_TABLE_NAME` / `ROLES_TABLE_NAME` / `NAMESPACES_TABLE_NAME` | 原生 authorizer 表 |

可选：

| 变量 | 默认 | 用途 |
|---|---|---|
| `SDM_CONNECTOR_CATALOGS_TABLE` | `vs-sdm-connector-catalogs` | 管理端点的目录归属存储 |
| `SDM_MANAGEMENT_HOST` / `SDM_MANAGEMENT_PORT` | `127.0.0.1` / `8343` | 管理端点监听地址 |
| `API_ENTRY_HOST` / `API_ENTRY_PORT` | `127.0.0.1` / `8337` | 登记入口监听地址（沿用 `api_entry`） |
| `AWS_ENDPOINT_URL_DYNAMODB` | — | 本机 DynamoDB 兼容服务时，管理端点与原生流程共用 |
| `SOURCE_SCAN_JOBS_TABLE` 隔离 | — | 扫描任务只落这张表；通用 worker 的表在 02 上线前不得指向它 |

## 注册表文件

```json
{"connectors": {"sdm-gz": {
  "type": "sdm",
  "arn": "arn:aws:lambda:us-east-1:000000000000:function:sdm-gz",
  "endpoint": "https://sdm.example.cn",
  "database": "sdm_gz",
  "namespaces": ["<namespace-uuid>"],
  "metadataCredentialRef": "sdm-metadata",
  "queryCredentialRef": "sdm-query",
  "models": ["S00017H"],
  "tables": ["item_material_requirement"]}}}
```

- `arn` 必须是完整 Lambda 函数 ARN 且区域等于 `AWS_REGION`；`namespaces` 非空且为规范 UUID；`models`/`tables` 可省略（省略 `tables` 表示不检查表范围）。任一项缺陷在启动时整体拒绝，不做部分降级。
- 修改注册表需重启进程（启动时读取一次）。收紧范围（移除 namespace、收窄 tables）即对后续请求生效的撤销。

### 域发现模式（VS-ONTOLOGY-013）

默认 `discoveryMode` 为 `static`，即上文白名单语义。设置 `"discoveryMode": "domain"` 切换为 SDM 业务域动态发现，两种模式互斥、显式选择，不得自动切换：

```json
{"connectors": {"sdm-domain": {
  "type": "sdm",
  "arn": "arn:aws:lambda:us-east-1:000000000000:function:sdm-domain",
  "endpoint": "https://sdm.example.cn",
  "namespaces": ["<namespace-uuid>"],
  "metadataCredentialRef": "sdm-metadata",
  "discoveryMode": "domain"}}}
```

- 动态模式不预注册 `database`、`models`、`tables` 或 `publishedModelCodes`，任一出现即启动拒绝；模型集合由域内枚举得到，无白名单兜底。
- 用户在控制台 Database name 字段手填 SDM 业务域稳定 ID（小写 slug，如 `item_domain`）。创建时服务端用元数据凭据调用 `GET /v1/console/domains/meta/options`（业务下拉选项，普通注册面）验证域已登记后受理，扫描时再次复核；域未登记按"不可访问"拒绝，接口失败按不可达拒绝，均不落库。作用域过滤的管理列表与逐域详情不参与验证。API 契约见 `semantic-studio/docs` 模块 04（业务管理）与 08（视图管理）。
- 扫描分页枚举 `GET /v1/console/views?domain_code=<域ID>&lifecycle_status=published`，核对分页完整性、域归属与重复身份；缺页、混域或接口失败保留上次目录并报扫描失败，不写成功空列表。发布 code 映射逻辑表名。
- Advanced configuration 的 Table filter / Table exclude filter 按逻辑表名先包含后排除，作用于枚举结果；过滤不授予读取资格，零匹配为合法空目录。
- 关闭动态模式：从注册表移除 `discoveryMode` 并恢复静态白名单后重启；既有动态来源按绑定校验失败处理，不会自动转为静态放行。

## SDM 查询密钥配置

SQL Serve 可通过 `SDM_API_KEYS_FILE` 指向部署侧的 JSON 密钥文件。该配置仅作用于 `queryAuthMode=api_key`。现有 Bearer 配置继续从环境变量读取。元数据和查询凭据独立，Scan 与 Serve 的控制台元数据复核均需用户令牌。

1. 在受信注册表中设置 `"metadataCredentialRef": "sdm-metadata"` 和 `"queryCredentialRef": "sdm-query"`。通过 `SDM_CREDENTIAL_SDM_METADATA` 注入用户令牌原值，无需 Bearer 前缀。
2. 将 [api-keys.example.json](api-keys.example.json) 复制到仓库外的私有文件，例如 `/run/secrets/coa/sdm-api-keys.json`，限制为服务账号可读。Kubernetes 可使用只读 Secret 卷。顶层键与 queryCredentialRef 精确匹配，允许配置多个引用。填入 SDM 创建凭据时返回的 `id`（ak，apk_ 开头）和 `api_key`（sk，sk_ 开头）。文件含明文密钥，不提交到 Git。
3. 仅给 SQL Serve 设置 `SDM_API_KEYS_FILE=/run/secrets/coa/sdm-api-keys.json`，在其 `--config` 指定的 JSON 中设置 `"queryAuthMode": "api_key"`。确认服务身份已获准访问目标模型和 SQL 服务，再重启应用配置。
4. 每笔查询重新读取文件，只把 sk 放入 `X-API-Key`。ak 用于管理核对，SDM 按 sk 识别主体，连接器无法本地核实两者配对。轮换时原子替换文件，主体或权限变更须重新核准。已指定文件但不可读、引用缺失或格式错误时拒绝查询。未设置文件时沿用 `SDM_CREDENTIAL_SDM_QUERY`。

## 启停顺序

**启动**

1. 先备好注册表文件与本机 DynamoDB 兼容服务及所需表（sources、scan-jobs、namespaces、idempotency、catalogs）。
2. 启动管理端点所在进程（即 `sdm_connector.entry`，端点在入口内先于 HTTP 服务启动）。
3. 确认日志 `sdm_entry_listening` 中 `connectors=N` 与预期一致，再放开流量。

**停止 / 回退**

1. 停止新登记流量（回退第一步：不让新请求进入）。
2. 停进程。目录与源记录保留——源记录是目录归属的唯一句柄，先删记录会孤儿化目录。
3. 需要彻底下线时按补偿步骤逐源清理，再撤表。

## 补偿步骤

| 情形 | 现象 | 处置 |
|---|---|---|
| 创建成功但回包丢失 | 调用方未知 `sourceId` | 用同一 `clientToken` 重放；幂等层返回同一结果。或按派生目录名反查（`<净化前缀>ds_<sourceId 哈希前 16 位>`，见 [glue_connection_provisioner.py#L200](../../../packages/sources/src/coa_sources/database/connectors/glue_connection_provisioner.py#L200)） |
| 目录登记冲突（500 `Failed to register the Athena data catalog`） | 派生名已被他人占用 | 原生只补偿本次资源：源行已回滚、外部目录原样保留。排查归属后重试（同 `clientToken` 允许重试） |
| 扫描任务误入隔离表之外的表 | 通用 worker 可能误领 | 01 验收期间以 `SOURCE_SCAN_JOBS_TABLE` 隔离为准；误写行手工删除 |
| 注册表撤销后需下线源 | DELETE 仍可用（清理不查注册表） | 正常 `DELETE /namespaces/{ns}/sources/{id}`：先删目录，再删行；目录删除失败时整次删除 500、可重试 |
| 目录删除失败但源行已删 | 行是归属唯一句柄 | 原生顺序保证行后删；若出现该状态，以 catalog 归属存储（`SDM_CONNECTOR_CATALOGS_TABLE`）核对后手工 `DeleteDataCatalog` |

## 证据留存（禁止 AWS 出网环境）

验收在无 AWS 出网的本机进行，管理调用与绑定证据按以下口径留存：

- 进程日志：`sdm_entry_listening`（登记数）、`athena_data_catalog_registered`（目录、参数键）、`database_source_created`（源与 namespace）。脱敏字段以结构化日志为准，不含 ARN 账号与凭据。
- 注册表文件快照与启动校验结果：登记了哪些 ARN/namespace/database，缺陷拒绝样例。
- 管理端点侧证据：归属索引拒绝样例（无源行、未受信 ARN）、并发创建仅一胜者、重复登记幂等、撤销后删除不受注册表影响。
- 以上证据均可在 `tests/unit/test_vs_sdm_01_connector_registry.py`、`test_vs_sdm_01_management_endpoint.py`、`test_vs_sdm_01_registration_flow.py` 中复现：三个文件分别覆盖受信登记与路由装配、管理端点线缆协议、原生创建/更新/删除流程（moto 模拟 AWS 后端，全程无出网）。


## 04A 契约适配

注册表的 models 项使用 SDM 控制台资源 ID，例如 S00017H。扫描清单同时记录 viewId、发布 code 与逻辑表名，验收夹具可使用不同的 ID 和编码。公开列保留协议给定的 0 基或 1 基序号。

元数据客户端使用 metadataCredentialRef 对应的 Bearer。受信查询装配根据已证实的协议，为 SdmQueryClient 从查询凭据引用解析一种认证方式，传入 bearer 或 api_key。客户端拒绝重定向、越界路径与认证失败。线上使用的查询认证方式和分页契约以授权环境的对照记录为准。

<a id="sdm-only-migration"></a>
## SQL Serve 单入口部署与迁移

[SDM-014](../../../openspec/changes/archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 的目标是仅由 SDM 计算。当前 13 版本仍接受双路径。下列模板可用于预先切换到 SQL，彻底移除旧实现与依赖需完成 014。以上登记用的兼容端点和环境变量不能作为 SQL 服务地址。

使用 [sql-serve.example.json](sql-serve.example.json) 另存部署配置，替换所有 `REPLACE_` 值和示例文件位置。`sqlQueryPath` 示例值为自托管 SDM SQL 服务实测的正式提交路径 `/v1/sql/query`（2026-12-28 契约实测），仍须按批准记录核对同源与路径后再投产。填写已批准注册源同源的正式 SQL 服务路径（以单个 `/` 开头），禁止使用完整 URL、控制台试算或模型行集端点。现有加载器只校验路径格式。示例中的 `item_impl_detail` 与 `bearer` 仅作格式演示，须按批准清单设置。凭据由注册表引用和独立提供方解析，不写入 JSON。初始关闭联邦，不设置受控验收身份。

| 现有 executionBackend | 操作与 014 行为 |
|---|---|
| 省略或 `"sdm"` | 仅沿用正式 SQL，推荐省略字段。缺少有效 sqlQueryPath 时拒绝启动 |
| `"datafusion"` | 014 拒绝启动。先补齐 SQL 资格与正式路径，经复核后移除字段。不得批量改值后直接上线 |
| 空、null、未知或非字符串 | 修正后再启动，不推测意图 |

1. 逐域和源盘点实际启动参数、挂载配置、部署制品、活动版本、审批、凭据范围与放行证据。备份配置和引用，保留审核历史。旧取行资格不授予 SQL 权限。
2. 核准 SQL 运算、参与模型、主体和凭据约束、发布定义与可重复对账范围。缺正式服务时保持查询关闭，Scan 和 Model 可独立继续。确认旧运行环境仍安装所需依赖，禁止在旧镜像直接卸载 DataFusion。
3. 先在隔离实例按现有入口 `python -m sdm_connector.sql_serve --config /etc/coa/sdm/sql-serve.json` 启动，沿用现场其余参数。验证未批准请求零业务读取，获准查询恰好一次 SQL，模型取页与进程内计算均为零，失败无重放。对比明细、空值、分组与截断。独立对账与 Serve 分开记账。
4. 撤回旧实例资格，停止新流量，排空或取消在途请求。切换到已验证镜像和配置，复核当前绑定并重新签发匹配的放行证据。09 通过后开放相应单模型，10 通过后再按批准关系启用 `federationModels`。观察拒绝率、延迟和截断异常，日志不记录 SQL、凭据和业务值。
5. 发现漂移、错误或对账不符时立即停流并撤销资格，丢弃在途结果。仅恢复已验证的单入口镜像和仍匹配的配置，复核后重放行。没有合格版本时保持不可查。禁止恢复取行计算、直连上游或切换云端。

## 单模型 TTL 读取（VS-ONTOLOGY-010）

安装仓库 Python 工作区依赖，包含 coa-model-runtime 和 RDFLib。先完成 SDM 发现、审核、绑定和激活，取同一份发布的绑定清单与 COA 生成的修订目录。目录必须含 ontology.ttl 和 r2rml-mappings.ttl，且位于输出清单所在目录下。一个清单对应一个命名空间和一个查询模型。发现返回该 TTL 中的所有类，查询只使用映射到当前模型且主体、凭据和审批共同允许的列。

从仓库根目录生成新文件。已有输出不会被覆盖。以下变量由部署方给定，REVISION 指向修订目录，BINDINGS 指向绑定清单，ROOT 是受控发布目录。

```sh
export PYTHONPATH="$PWD/deploy/shared/sdm-connector"
.venv/bin/python -m sdm_connector.ttl_manifest \
  --namespace "$NS" --source "$SRC" --code item_impl_detail --domain sdm_acceptance \
  --bindings "$BINDINGS" --revision "$REVISION" --output "$ROOT/release-v4.json"
export SCL_MCPX_TTL_MANIFEST="$ROOT/release-v4.json"
export SDM_SQL_TTL_MANIFEST="$SCL_MCPX_TTL_MANIFEST"
unset SCL_MCPX_STATE_DIR COA_VS01_READER_USER COA_VS01_READER_PASSWORD SDM_SQL_VECTOR_FACTORY
```

ROOT 必须为绝对路径。发布方负责核实命名空间与域对应关系、保护映射和摘要、授予两个服务账号只读权。清单生成命令以当前用户私有权限创建文件。切换版本时先排空请求，两个进程使用同一份新清单和对应的就绪记录再恢复流量。失效时不会回退图服务。回滚时同时撤销两个 TTL 变量，恢复图槽、读凭据和向量工厂后重启。

MCP 继续配置 SCL_MCPX_OIDC_CONFIG、SCL_MCPX_TRUST_CONFIG、SCL_MCPX_SQL_ENDPOINT、SCL_MCPX_SQL_NAMESPACES 和本地授权端点。SQL Serve 继续使用原有配置文件和 SDM_SQL_LLM_FACTORY，federationModels 必须为空。保留主体、凭据范围、发布证据和 SQL 正式接口校验。禁止通过请求覆盖文件路径或映射。

### 活动部署读取（VS-ONTOLOGY-012）

Route B 由引擎控制台发布部署，两个读端按请求解析同一份活动制品，不再依赖静态清单文件。引擎侧设置 `ONTOLOGY_DEPLOY_BACKEND=ttl`、`COA_TTL_RELEASE_ROOT`（受控发布根目录）、`COA_TTL_MANIFEST_BUILDER=sdm_connector.ttl_release_builder:build_engine_release`、`SDM_BINDING_MANIFEST`（命名空间的已审核绑定清单）和 `COA_TTL_READER_VERIFY_URLS`（两个读端的回环校验端点，如 `http://127.0.0.1:18892,http://127.0.0.1:8000`）。部署提交以 ExtendDB 条件事务一次写入 ACTIVE 行、成功状态并释放锁，失败不改变活动版本。

读端把静态清单变量替换为 `COA_TTL_RELEASE_ROOT`（与引擎同值）：SQL Serve 不再设置 `SDM_SQL_TTL_MANIFEST`，MCP 不再设置 `SCL_MCPX_TTL_MANIFEST`，两者同时设置拒绝启动。注册表指向引擎使用的同一张表：`DYNAMODB_TABLE`（默认 `ontology-engine`）与 `AWS_ENDPOINT_URL_DYNAMODB`（ExtendDB）。`COA_TTL_RELEASE_ROOT` 需要绝对路径。

每次绑定和发现先读 ACTIVE 行，再按部署 ID 与摘要复核制品。重新部署（含同版本重发）、撤权或注册表失联时在途请求在交付前被拒，不回退缓存、清单文件或图服务；新请求绑定新 ACTIVE，切换无需全局排空。部署的 readers 步骤向读端 `POST /ops/deploy-verify`（仅回环，仅收部署标识）获取候选制品摘要，任一读端不确认则部署失败。

### Mac 验收

固定使用本地测试命名空间、sdm_gz 和 S00017G v4。隔离的回环验收进程将 scripts 加入 PYTHONPATH，指定 SDM_SQL_LLM_FACTORY=vs_ontology_010_acceptance:AcceptanceWriter，仅用于阻断外发及验证提示词。设置 acceptanceSubject 和 acceptanceCandidateVersion，使用真实测试主体及 v4。生产环境必须恢复正式模型工厂及放行证据。按既有 OIDC 和本地 Cedar 配置运行以下命令，两个服务分别在独立终端启动。

```sh
.venv/bin/python -m sdm_connector.sql_serve --config "$SERVE_CONFIG" --port 18892 \
  --oidc-config "$SCL_MCPX_OIDC_CONFIG" --trust-config "$SCL_MCPX_TRUST_CONFIG" --allowed-client coa-local-mcp
# MCP 的 SQL 目标为 http://127.0.0.1:18892/invoke
.venv/bin/python -m coa_mcp
# 由本机身份流程注入短期 COA_ACCEPTANCE_TOKEN，避免把令牌写入命令历史
.venv/bin/python scripts/vs_ontology_010_acceptance.py
```

核对 127.0.0.1:8000/mcp 和独立视图读取。基准使用本机 ~/.config/coa/regression/sdm/credentials.env，完整结果要求 1–199 条、至多 20 组。只记录行数和通过状态。验收前停用本地 Fuseki，完成后恢复原状态。验收工厂仅支持脚本内三个固定问题。

### 正式 Scan 控制台接入（VS-ONTOLOGY-012 第 4 组）

正式 Scan 使用同一控制台的同一 API 基址：通用入口按源归属把 Custom Connector 操作转发到专用 SDM 入口，普通源（Glue/JDBC）保持原生路径。转发仅是路由，不是授权：专用入口先重放同一套原生 OIDC + Cedar 授权，再过 BindingGuard 信任注册表校验。通用入口在创建请求体携带 `databaseSource.customConnectorConfiguration` 时转发创建；对任一 `/sources/{sourceId}/...` 操作按存储行的 `sourceSubType=CUSTOM_CONNECTOR` 转发（此类源的扫描任务行在专用表，读取也必须走专用入口）；列表与 upload-urls 恒走原生。专用入口失联时转发方返回 502，不回退原生处理——原生路径会把 SDM 扫描任务写进通用表。

启动顺序（每项前台运行，Ctrl-C 停止）：

```bash
./scripts/vs-onto-engine-local.sh up                 # ExtendDB、S3、事件等基础夹具
./scripts/vs-onto-engine-local.sh datazone           # 8340 资产兼容端点
./scripts/vs-onto-engine-local.sh data-catalog       # 8341 已批准目录读取
./scripts/vs-onto-engine-local.sh secrets            # 8339 Secrets Manager 兼容端点
./scripts/vs-onto-engine-local.sh engine             # 8001（路线 B 需 VS_ONTO_ENGINE_TTL_DEPLOY=1）
./scripts/vs-onto-engine-local.sh sdm-entry          # 8345 专用 SDM 入口 + 8343 Lambda/Athena 管理兼容端点
./scripts/vs-onto-engine-local.sh sdm-worker         # 专用扫描 Worker，只消费专用任务表
VS_ONTO_ENGINE_SOURCES_ROUTES=1 VS_ONTO_ENGINE_SDM_DISPATCH=1 \
  VS_ONTO_ENGINE_CP_ROUTES=1 VS_ONTO_ENGINE_PREFIX_BINDING=1 \
  VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1 VS_ONTO_ENGINE_DATA_CATALOG=1 \
  ./scripts/vs-onto-engine-local.sh entry            # 8337 控制台入口（含 SDM 分派）
```

专用装配读 `SDM_CONNECTOR_REGISTRY`（默认 /tmp/onto012/sdm-registry.json，可用 `VS_ONTO_ENGINE_SDM_REGISTRY` 覆盖）、专用任务表 `vs-onto-012-sdm-scan-jobs` 与目录表 `vs-onto-012-sdm-connector-catalogs`（task 4.2 的隔离表，Worker 启动时核验与通用表分离），SDM 凭据取 `VS_ONTO_ENGINE_SDM_CREDENTIALS`（默认 ~/.config/coa/regression/sdm/credentials.env）。`sdm-worker` 需要 `SDM_CREDENTIAL_SDM_METADATA` 指向真实 SDM 元数据凭据，扫描期零业务行读取。

关闭顺序：先停 `sdm-worker`（SIGTERM 排空在途任务），再停 `sdm-entry` 与 `entry`；去掉 `VS_ONTO_ENGINE_SDM_DISPATCH` 重启入口即恢复原生 sources 路由。专用表中已写入的任务、资产与审核记录保留，重新启用后可读回。普通源行为在分派启用与关闭两种状态下完全一致。

<a id="sdm-single-model"></a>
## S00017G 单模型 Scan → Model → Serve 复测

从仓库根目录分别运行以下两条命令。第一条只使用本机 HTTP 夹具，不需要凭据，也不会写真实验收记录。第二条使用本机 `~/.config/coa/regression/sdm/credentials.env` 的 SDM_ENDPOINT、SDM_METADATA_BEARER 和 SDM_QUERY_BEARER，对真实平台发起只读请求。

```bash
.venv/bin/python -m pytest -q scripts/vs-sdm-09-real-acceptance.py::TestSingleModelReplay
.venv/bin/python -m pytest -q scripts/vs-sdm-09-real-acceptance.py::TestRealServeDelivery --tb=short --show-capture=no
```

两者均只登记 G，使用隔离的本地目录和发布存储、测试身份与固定 SQL 生成器。原生 MCP query 经进程内 HTTP 调用 SQL Serve。核对全列明细多重集、COUNT(*)、按公开维度分组，各一次 SQL。另用 Serve 直接验证 LIMIT 边界拒绝和撤权，累计四次提交。独立 execute 基准另计。真实用例通过时写入 `/tmp/sdm-accept/evidence/serve-delivery.json`，失败时旧文件不能代表本次执行。真实 OIDC、生产 LLM 和线上发布不在本复测范围。

<a id="sdm-metrics"></a>
## 第 51 号接口 · 指标发现和查询

在受信注册表的单个连接器对象中设置 `"discoverMetrics": true`，重启专用扫描进程并重扫。默认为 false。元数据凭据须能读取指标目录。检查版本清单的 `metricRefs`，按变化后的摘要复审。关闭时移除该字段再重扫。目录分页失败时先核实服务权限和目录变化，避免以残缺清单替换审核依据。

指标查询是连接器内部的只读 API。受信调用方传入获准的 SDM 地址、查询凭据提供方和每次请求的授权函数。授权函数须结合当前主体、域、模型、凭据范围、指标编码、维度、条件及查看 SQL 权限核准路径和完整请求体。提交前与交付前均调用，拒绝时不交付。

```python
from sdm_connector.metric_client import SdmMetricClient

client = SdmMetricClient(binding.endpoint, credential_provider=query_provider, authorize=authorize_metric)
result = client.request("definition", "m_amount", options={"dimensions": ["region"], "limit": 20})
plan = client.request("derived", "m_close_rate", options={"limit": 20}, sql_only=True)
```

每次传一个已发布编码，口径用 `caliber`。支持结构化 filters、time、splits、conditions、filter_tree 和 analysis_drill。基础指标可附 aggregation 和 calibers。时间粒度支持 day、month、quarter、year。常规结果只返回 columns、rows、row_count。查看 SQL 仅返回编译结果，不自动执行。此客户端不向 MCP 自动开放指标，也不接受原始 where 片段。

## 单套服务凭据与自动续期

平台第 50 号文档和 ViewModelMetadataController 已提供支持服务身份的发布态元数据接口。配置以下注册项，保留源内其他字段。

```json
{
  "metadataCredentialRef": "sdm-service",
  "queryCredentialRef": "sdm-service",
  "models": ["S00017G"],
  "publishedModelCodes": {"S00017G": "item_impl_detail"},
  "discoverMetrics": false
}
```

SDM_API_KEYS_FILE 文件顶层使用同一 sdm-service 引用，配置 apk_ 开头的 ak 与 sk_ 开头的 sk。Scan 和 SQL Serve 都设置此文件路径，SQL Serve 配置 queryAuthMode 为 service_token。API Key 需要模型 view、query 权限，COA 自身调用者权限及源端数据范围仍按原证据核验。

连接器向同源 POST /v1/auth/token 提交 {"accessKey": "<sk>"}。平台返回 code=200、data.token、data.token_type=Bearer 和 data.expires_in=7200。进程内缓存使用单调时钟，长有效期提前 60 秒续期，短有效期提前十分之一。每次使用读取密钥，轮换触发重新换票。缓存按提供方独立保存，多个进程分别换票。平台没有 refresh_token，续期是再次用原密钥请求令牌。401/403 不自动重放业务 SQL。令牌和密钥不落磁盘缓存。

Scan 与 Serve 元数据复核使用 GET /v1/views/item_impl_detail、/inputs、/outputs、/relations、/api-protocol 和可选 /dag。ID 与编码映射来自受信注册表，发布详情的扁平 ViewResponse 转为既有内部协议。控制台接口仍禁止服务身份，指标目录发现暂时关闭，不作为本链路前置。Model 在 COA 执行审核、归纳和发布，不需要 SDM 用户登录令牌。

省略 publishedModelCodes 时保留原控制台入口。回退到旧配置需显式恢复用户凭据，不会因服务接口失败自动改道。元数据入口、认证模式或身份改变后重扫并复核绑定及放行证据。

验证依据为平台源码与自动化契约测试。2026-12-29 本次线上复测仍返回 nginx 503，且没有已配置的真实服务密钥，未登记真实换票或整链验收通过。
