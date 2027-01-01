# 企业内部 K8s：SDM + RDFLib / TTL 装配指南

内网基础设施完整初始化见 [yypt-dev 基础设施安装手册](first-deploy/yypt-dev/INFRASTRUCTURE.md)。

yypt-dev 首次装配包含开发用途的内存 SQS 兼容服务，批量审核无需外部云队列；重启会丢消息。首次创建 yypt-dev 环境见 [首次部署方案](FIRST_DEPLOY.md)，含资源清单、前置依赖及完整 Rancher/K8s 指令。

[路线选择](../README.md) · [三路线拓扑](../../../docs/architecture/coa-enterprise-k8s-topologies.md) · [SDM + Fuseki 规划](../sdm-fuseki/README.md)

本指南用于允许开源组件的企业内部集群；[政务云环境](../../government-cloud/README.md)单独交付。本指南按当前源码说明单模型 Scan → Model → MCP 查询的部署要求。当前候选为 S00017G（发布编码 `item_impl_detail`）；域 UUID、源 ID、版本与证据必须取自目标环境。历史 S00017H 示例不能直接代替本次绑定。

**交付状态。** [基础 overlay](overlay/kustomization.yaml) 已提供，覆盖已审核单模型的 TTL 发布、激活、MCP 发现和 Tier 2 SQL。以目标环境预置的 SDM 状态、已发布修订和身份基础设施为输入。包含 Scan、通用 API 和 Web 的装配位于 [完整 SDM overlay](full/kustomization.yaml)。基础 overlay 没有 Service，Engine 内部路由和 MCP 通过受控端口转发访问。

依据：[连接器运行说明](../../shared/sdm-connector/README.md)、[SQL Serve 源码](../../shared/sdm-connector/sdm_connector/sql_serve.py)、[Engine 部署后端](../../../packages/ontology-engine/src/coa_ontology/versions/backend.py)、[MCP 扩展配置](../../../packages/mcp-server/src/coa_mcp/config.py)及 [VS 台账](../../../docs/vertical-slices/registry.md)。尚未验收的多模型 TTL、自然语言查询扩展与生产部署设计不视为现有能力。

## x86_64 全流程构建

[前后端 Scan → Model → Serve 构建方案](BUILD.md)定义 `linux/amd64` 的两镜像交付、CodeArts 分步构建、模块/进程、模型归纳缺口及全流程发布门禁。当前 full 的已发布修订上线与 014/015 待完成能力分别验收。

## 0. 基础 overlay

先按 [BUILD.md](BUILD.md) 生成 Smithy 合约并构建 Web dist，再构建一个后端和一个前端镜像。默认目标为 `linux/amd64`，`coa-serve` 仅作为内部构建基础，不另部署。

```sh
bash deploy/enterprise-k8s/sdm-rdflib/build-images.sh "$COMMIT_ID"
bash deploy/enterprise-k8s/sdm-rdflib/smoke-images.sh "$COMMIT_ID"
uv run --frozen python deploy/enterprise-k8s/sdm-rdflib/release.py --tag "$COMMIT_ID"
```

后端镜像为 `coa-sdm-backend`，Web 镜像为 `coa-sdm-web`。应用、Web 和建表 Job 默认调度到 Linux amd64 节点；开发 ARM 集群须同时覆盖镜像平台与 nodeSelector。镜像共用不合并进程，API/Scan/Model/MCP/SQL 仍独立运行。已安装环境保留原 ConfigMap、Secret、PVC 与 Deployment 名称，只更新镜像；旧镜像名称的上层 Kustomize 替换规则须改成 `coa-sdm-backend`。写端/读端身份与目录权限仍分别挂载。

在应用命名空间预置以下资源。不同环境通过上层 Kustomization 提供资源和覆盖参数。

| 资源 | 所需内容 |
| --- | --- |
| ConfigMap `coa-sdm-ttl-common` | `DYNAMODB_TABLE`、`DYNAMODB_REGION`、`AWS_REGION`、`AWS_ENDPOINT_URL_DYNAMODB`、`SOURCES_TABLE` 及实际制品存储配置。三个进程使用同一张 ACTIVE 表，overlay 固定 TTL 根为 `/var/lib/coa/ttl-releases`。 |
| ConfigMap `coa-sdm-ttl-query` | 下文 `COA_AUTH_*` 的非密钥项、`SCL_MCPX_SQL_NAMESPACES`、转发目标 `AUTH_BACKEND` 和 `OIDC_BACKEND`（`服务名:端口`）。 |
| ConfigMap `coa-sdm-ttl-identity` / `coa-sdm-ttl-sql` | 分别提供 `oidc.json`、`trust.json` 和 `sql-serve.json`、`llm.toml`、`registry.json`。SQL 配置的 `registryPath` 指向 `/etc/coa/sql/registry.json`，版本、绑定、就绪、范围、放行证据均指向预置的 SDM 状态。 |
| Secret `coa-sdm-ttl-engine-storage` / `coa-sdm-ttl-reader-storage` | 独立的写端和读端 SDK 凭据。探针以各自身份调用 `DescribeTable`，读端身份需要读取活动部署和 SDM 源记录，并能描述活动控制表。 |
| Secret `coa-sdm-ttl-auth` / `coa-sdm-ttl-sql-credentials` | 前者提供授权库 SDK 凭据（需能描述授权映射表），后者提供 `sdm-api-keys.json` 和模型密钥文件，必要时包含模型 CA。模型 TOML 引用 `/run/secrets/coa/` 下的文件。 |
| PVC `coa-sdm-ttl-releases` / `coa-sdm-ttl-revisions` / `coa-sdm-ttl-state` | 分别存放共享 TTL 制品、Engine 修订、已审核的 SDM 状态。发布端需要修订和制品写权限，指定 UID/GID 须与实际存储权限匹配。 |

就绪探针检查进程监听、TTL 卷访问以及 ACTIVE 控制表可用性。MCP 和 SQL Serve 同时通过回环转发读取 OIDC JWKS 与授权映射表状态。OIDC 文件中的 JWKS 地址使用 `http://127.0.0.1:8081`。探针在首次激活前也能通过，身份验证和业务可查性由下面的验收确认。原生 Engine 的完整工作台 `/readiness` 不用于此 overlay。

部署到已选定的目标命名空间后，检查 `kubectl rollout status deployment/coa-sdm-ttl`，再以具有运维权限的身份端口转发 Engine `8001`、MCP `8000` 和身份端口 `8081`。在 Engine 调用 `POST /ontology/versions/{version}/deploy?namespace={uuid}`，轮询 `GET /ontology/deployments/{deploymentId}?namespace={uuid}` 到成功，并核对 ACTIVE 指向该次发布及两个读端的确认记录。随后用真实 OIDC 会话在 `/mcp` 执行 `describe_schema` 和 `query(mode=standard, tierOverride=2, strategy=nl_to_sql)`，对照同版模型的列定义及真实 SDM 明细和聚合，并以越权身份确认拒绝。Engine 端口转发只授予可信发布操作员。

## 1. 完整 SDM 部署和两镜像流水线

[GitHub 校验](../../../.github/workflows/enterprise-sdm.yml)与 [CodeArts x86 构建](../../../.cloudbuild/build.yml) 在 PR 上生成 Smithy 合约、构建前端、运行 fixture 回归、构建镜像及渲染清单。GitHub 手动触发额外交付两个镜像归档；CodeArts 推送两镜像后输出以 registry digest 固定的清单、images.json 和离线归档。登记到企业镜像仓库后，用上层 Kustomization 替换镜像名称和摘要。部署入口为 `kubectl -n <命名空间> apply -k <环境 overlay>`。环境 overlay 继承 `deploy/enterprise-k8s/sdm-rdflib/full` 并提供下列输入。

| 发布镜像 | 进程 |
| --- | --- |
| `coa-sdm-backend` | 六个主进程为统一 API、Scan Worker、批量评审、Engine、MCP、SQL Serve。API 包含 SDM Entry、资产和目录；初始化 Job 也复用此镜像。 |
| `coa-sdm-web` | Web 静态资源服务，同源 `/local-api/` 转发到 API 的 ClusterIP。运行时配置由 ConfigMap 挂载。 |

以下是基础 overlay 的通用、查询、身份和存储输入之外的完整部署输入：

- 以 [扫描环境模板](full/scan-config.example.env) 创建 `coa-sdm-scan-config`，使用与通用配置相同的 DynamoDB 端点、S3 兼容端点和表名。提供持久 SQS 兼容队列和批准的评审队列 URL。资产与目录进程使用同 Pod 回环地址。
- 创建 `coa-sdm-scan-registry`，键为 `registry.json`。SQL 的 `/etc/coa/sql/registry.json` 使用同一份受信注册表。创建 `coa-sdm-scan-storage`（扫描和评审的 SDK 凭据）及 `coa-sdm-scan-credentials`（`sdm-api-keys.json`）。Web 镜像和 ConfigMap 只包含公开 OIDC 配置。
- 在同一 DynamoDB 兼容实例上预置通用 COA 表、角色授权、命名空间和 OIDC 主体绑定，并创建专用 SDM 扫描任务表（字符串 PK/SK、`ByNamespace` 索引）及 SDM 连接器目录表（字符串分区键 `catalogName`）。普通扫描任务表与 SDM 表必须异名。可在应用前单独运行 [SDM 建表 Job](scan-tables/kustomization.yaml)，通过 `coa-sdm-table-admin` Secret 提供单独的建表授权。它只创建或核验两个 SDM 专用表。预置对象存储桶。可参考 [通用表初始化](../neo4j-fuseki/standalone/bootstrap.py) 和 [SDM 表结构](../../../scripts/vs_ontology_012_real_scan.py)。
- 准备基础 overlay 的三个 PVC。完整 overlay 仅给 SDM Worker 写扫描状态卷，给 SQL 和 Engine 的对应挂载保持只读。审核后的绑定、SDM 就绪记录、范围和放行证据由授权运维流程写入该卷。SQL 配置指向 Worker 写入的 `/var/lib/coa/sdm/versions.json`，并指定目标源 UUID 和模型编码。首次创建源后更新 SQL 配置中的实际 UUID，再滚动重建应用 Pod。
- 以 [Web 运行配置示例](full/runtime-config.example.json) 创建 `coa-sdm-web-runtime`，键为 `runtime-config.json`。当前 OIDC 扩展要求 issuer/JWKS 使用 HTTP 回环地址。现场联调将 Web 和 Keycloak 转发到浏览器所在主机的配置端口，并使 API、MCP 和浏览器看到完全一致的 issuer。正式 HTTPS 入口与非回环 issuer 的接入另行验收。
- 首次扫描尚未产生契约时，SQL 容器等待本模型的扫描记录。API ClusterIP 有意允许未就绪端点以提供认证后的扫描引导，Web 可独立就绪。API 端口负责鉴权，Engine、SQL 和 MCP 保持回环。完整应用的 Pod 就绪应在实际配置的模型契约可加载后判定。

### 已验证与待验收

当前后端统一为一个镜像，构建检查包括 pip check 和入口导入。隔离冒烟覆盖 API/SDM Entry `/ping`、Engine `/health`、SQL CLI、Web 运行配置及页面回退。统一入口冒烟使用模拟存储自检，检查命名空间路由隔离及退出后端口释放。生产 x86 镜像构建与目标集群验收以流水线记录为准。已有分段 fixture 回归覆盖 SDM 注册、任务隔离和扫描、TTL 制品发布及 ACTIVE 提交、MCP 发现和 Tier 2 执行。完整 overlay 与建表 Job 已通过离线渲染。目标集群的真实业务链路仍需以下验收。

### 目标集群验收

1. 使用真实 steward 登录 Web，登记配置中受信的 SDM 源。完成首次扫描，记录新任务 ID，确认专用表中任务完成及发现清单中的模型和列，对照独立 SDM 元数据。确认无业务行读取。
2. 审核表并写入当前扫描对应的 SDM 绑定与授权证据。选择与该绑定对应的已发布 TTL 修订，通过通用 API 的 `POST /namespaces/{namespaceId}/ontology/versions/{version}/deploy` 请求激活，等两个读端确认并取得部署 ID。完整工作台的自由归纳不属于这条向量关闭的部署路线；发布输入是已审核的 SDM 绑定和已发布修订。
3. 以获准身份把 MCP 转发到本机 8000，并准备独立 SDM 对账 JSON，字段为 `ontologyVersion` 和 `queries`，每个查询含 `question` 与预期有序 `rows`。使用 [只读验收脚本](full/verify.py) 检查本次扫描、当前服务版本、MCP 发现和 Tier 2 行结果。令牌通过 `COA_ACCEPTANCE_TOKEN` 提供，脚本只报告结果状态。

```sh
uv run python deploy/enterprise-k8s/sdm-rdflib/full/verify.py \
  --api-url http://127.0.0.1:8080/local-api --mcp-url http://127.0.0.1:8000/mcp \
  --namespace "$COA_NAMESPACE" --source "$COA_SOURCE" --scan-job "$COA_SCAN_JOB" \
  --deployment "$COA_DEPLOYMENT" --baseline /secure/path/sdm-baseline.json
```

### 详细装配参考

### Pod 边界与资源

首版建议一个单副本应用 Deployment，使用 `Recreate`。统一 API、扫描与评审 worker、Engine、MCP、SQL Serve 各占一个容器。发布、修订和扫描状态使用三个独立 PVC。它是联调装配建议，不是高可用方案；升级会同时中断写入、发现与查询。

| 进程 / 依赖 | 地址或资源 | 部署要求 |
| --- | --- | --- |
| 通用 API | `0.0.0.0:8337`，ClusterIP 对外 | 原生 OIDC + Cedar；Custom Connector 分派到专用入口；普通源继续原路由 |
| SDM entry | `127.0.0.1:8345` | 登记受信源并重做授权；同进程管理兼容端点监听 `127.0.0.1:8343` |
| SDM worker | 无 Service | 仅消费专用任务表，写版本清单，扫描期零业务行读取；SIGTERM 排空在途任务 |
| Engine | `127.0.0.1:8001` | 通用 API 转发；写修订、不可变发布制品，确认读端后提交 ACTIVE |
| 原生 MCP | `127.0.0.1:8000/mcp` | 使用 `SCL_MCPX_*`；操作员通过 Pod 端口转发联调 |
| SQL Serve | `127.0.0.1:18892/invoke` | 独立验签、判权、SQLFirewall、就绪与放行检查；仅回环监听 |
| ExtendDB | 集群内 Service；授权另经 `127.0.0.1:18080` 转发 | 原生表、SDM 专用任务/目录表、OIDC 绑定表、Engine 版本及 ACTIVE；同源同表名 |
| Keycloak | 集群内 Service；Pod 内转发至 `127.0.0.1:8081` | 令牌 `iss` 必须与受信文件完全一致，转发不会改写 issuer |
| 对象存储、资产目录及模型依赖 | 按实际后端配置 | 保留 Engine 版本快照桶及审核目录；Model 的向量、嵌入、描述模型和工作台依赖逐项核对 |
| SDM / 生成模型网关 | 受信 HTTPS 地址 | 前者承接元数据、换票和正式 SQL；后者只供 SQL 生成，凭据分离 |

MCP 扩展及 SQL Serve 会拒绝非回环监听，因此 `COA_TTL_READER_VERIFY_URLS` 应指向同 Pod 的回环读端确认地址。不能将 Engine、MCP、SQL Serve 直接拆成三个 Service 并替换 URL。跨 Pod 部署需要另行设计受信转发与制品共享，完成契约和拒绝路径验收后再使用。当前不提供面向外部 Agent 的生产 Ingress 装配。

**基础部署无需 OpenSearch。** MCP `describe_schema` 与显式 Tier 2 `nl_to_sql` 使用当前域已审核、已绑定的单个 SDM 模型及同版 TTL 投影。基础 overlay 省去 OpenSearch 和 `SDM_SQL_VECTOR_FACTORY`。

- **已验收。** 本机使用 Keycloak OIDC、原生 MCP、RDFLib TTL 与真实 SDM，核对单模型明细、计数和分组。SQL 生成使用测试替身或回环模拟端，验收亦覆盖授权拒绝及 TTL 生成、纠错零嵌入。[TTL 运行时验收](../../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/acceptance.md) · [模型接口验收](../../../openspec/changes/archive/2026-12-29-vs-ontology-011-live-llm/acceptance.md)
- **本次基础 overlay 验证。** Kustomize 可渲染，后端镜像构建通过。禁用容器网络时，Engine 的回环 `/health` 返回 200，原生 MCP 在回环监听，SQL Serve CLI 可导入。自动化回归覆盖 TTL 发布与 ACTIVE 提交、活动版发现、Tier 2 SQL 执行和拒绝路径，依赖使用测试夹具。
- **待验证。** 在目标集群不部署 OpenSearch，使用基础 overlay 验证启动、TTL 发布激活、发现、真实生成模型与 SDM 查询、越权拒绝及恢复。
- **可选向量召回。** 优先评估现有 PostgreSQL 实例上的 pgvector。先验证按命名空间和活动发布版本约束的精确检索，实测延迟需要时再评估 HNSW。适配并验证所启用的读写路径、版本切换、删除可见性、跨域隔离、中文召回和 P95 延迟。pgvector 尚未接入或通过 COA 验收。[pgvector 上游文档](https://github.com/pgvector/pgvector)

基础 overlay 使用 `WORKBENCH_BACKEND=ttl_release_only`，该模式拒绝向量操作。完整工作台仍可选择 `WORKBENCH_BACKEND=ttl_only`，需与 `ONTOLOGY_DEPLOY_BACKEND=ttl` 分别设置；前者仍构造向量槽，readiness 仍探测图、嵌入和描述模型。最小工作台须补能力开关与探针；保留完整功能时接通实际模型/存储，不能只删除 `rdf-adapter` 就推断归纳可用。

### 完整工作台扩展项

使用同一源码快照构建并记录提交、未提交补丁和镜像摘要。`coa-ontology-engine`、`coa-serve` 基础镜像及当前 [扩展 Dockerfile](../neo4j-fuseki/apps/Dockerfile) 不等于完整的 SDM 运行镜像。

| 交付项 | 对现有模板需要的改动 |
| --- | --- |
| 应用镜像 | 包含 `deploy/shared/sdm-connector/sdm_connector`，保留相邻 `deploy/macos/vs-onto-engine-local` 布局及其适配器；复用现有后端 Dockerfile 和专用 `.dockerignore` |
| Python 依赖 | 后端镜像安装 TTL builder 依赖及 `coa-mcp`、`coa-serve`、`coa-model-runtime`、RDFLib 及其锁定依赖。按现有包依赖构建，不在 Pod 启动时联网安装；SDM 不要求 `lpg-cypher` extra |
| 应用容器 | 沿用统一 API、专用 worker、SQL Serve 与原生 MCP；保留通用 API 和所选 Model 后端依赖。SQL Serve 不使用 `python -m coa_serve.main` 或旧 `coa-local-query-serve` 代替 |
| 身份及回环转发 | 复用授权库、Keycloak 转发方式，配置独立身份文件和 `COA_AUTH_*`；不挂载图密码与 S2 证明 |
| 初始化 | 在现有基础表之外初始化专用 SDM 任务/目录表、OIDC 绑定表，核对键、索引及原生 handler 所需结构；不能只运行 standalone 的 9 表初始化就放行 |
| 持久化 | 持久修订目录、TTL 发布根、SDM 版本/绑定/就绪及范围证据；Engine 对发布根可写，两个读端只读挂载同一路径 |
| 网络与探针 | 通用 API 对外，其他端点回环；放行应用到存储、Keycloak、已批准 SDM 与模型网关的连接。旧 NetworkPolicy 只覆盖旧组件，需重新核对 |

构建时在**统一后端镜像**检查实际入口导入，例如写端检查 `sdm_connector.entry`、`sdm_connector.worker_entry`、`sdm_connector.ttl_release_builder`；查询侧检查 `sdm_connector.sql_serve`、`coa_mcp`、`coa_model_runtime`、`rdflib` 和正式模型工厂。此检查不能替代容器启动测试。

不要把凭据、验收脚本中的固定身份或模型模拟端打入镜像。`scripts/vs_ontology_010_acceptance.py` 的固定问句工厂只适用于隔离验收。

## 3. 配置、Secret 与卷契约

下面路径是建议的容器挂载约定，overlay 须显式创建相应卷和文件。所有配置中的绝对路径必须在使用它的容器内存在。Kustomize 的 ConfigMap 更新不会自动重启应用，注册表启动时读取一次，应通过生成器哈希或受控重启更新。

| 挂载 | 内容及读写方 |
| --- | --- |
| `/etc/coa/sdm/registry.json` | 部署侧受信注册表，只含凭据引用；SDM entry、worker、SQL Serve 只读 |
| `/var/lib/coa/sdm/versions.json` | `SDM_VERSION_MANIFEST` 与 `versionManifestPath` 指向同一文件；worker 写，Serve 读 |
| `/var/lib/coa/sdm/bindings.json` | `SDM_BINDING_MANIFEST` 与 `bindingManifestPath` 同一审核绑定；Engine、Serve 读，受控审核流程更新 |
| `/var/lib/coa/sdm/` 下的证据文件 | 就绪、主体范围、凭据范围、真实对账放行证据；按 [配置样例](../../shared/sdm-connector/sql-serve.example.json)挂载并引用，只有受控管理流程可更新 |
| `/var/lib/coa/output` | Engine 的 `INDUCE_OUTPUT_DIR`；修订与生成文件持久化 |
| `/var/lib/coa/ttl-releases` | 三个进程的同一 `COA_TTL_RELEASE_ROOT`；Engine 写、MCP/Serve 只读。禁止用 `emptyDir` 保存正式活动制品 |
| `/etc/coa/identity/oidc.json`、`trust.json` | MCP 与 SQL Serve 使用同一套受信 OIDC 和主体绑定配置 |
| `/run/secrets/coa/sdm-api-keys.json` | SDM 服务 AK/SK Secret，只挂载给需要元数据或 SQL 凭据的进程 |
| `/etc/coa/llm.toml`、模型密钥与 CA | SQL Serve 独立模型配置；不与 SDM 密钥共用 |

设置 `runAsUser`、`fsGroup` 与卷权限，使非 root 应用账号可写其目录，查询容器不能改写制品。要求 owner-only 权限的文件由 initContainer 以应用 UID 从投影 Secret 复制到内存卷并设为 0600；不要为解决权限错误放宽所有 Secret。通过复制或 `subPath` 挂载的密钥不会随 Secret 自动轮换，更新后须重新创建 Pod。

### 通用 API、SDM entry 与 worker

完整清单使用 [unified_api](unified_api.py) 统一管理六个 HTTP 监听器。API 进程启动时检查资产表并执行资产和目录自检。若依赖未就绪，入口退出后由 Kubernetes 重启。内部监听器仅绑定回环地址。升级时将后端镜像和完整清单一起切换，保存旧版配置及摘要用于回退。

- 通用 API 设置 `CONTROL_PLANE_ROUTES=1`、`SOURCES_ROUTES=1`、`INDUCIBLE_PROJECTION=1`、`SDM_DISPATCH=1` 和 `SDM_DISPATCH_ENTRY=http://127.0.0.1:8345`。这些是容器直接读取的变量；`VS_ONTO_ENGINE_*` 是本机 shell 包装器变量，不能原样代替它们。
- 统一 API 监听 `0.0.0.0:8337`，内置 SDM entry 固定在 `127.0.0.1:8345`。配置`SDM_MANAGEMENT_HOST=127.0.0.1`、`SDM_MANAGEMENT_PORT=8343`、`SDM_CONNECTOR_REGISTRY`。配置 `AWS_ENDPOINT_URL_LAMBDA`、`AWS_ENDPOINT_URL_ATHENA` 为 `http://127.0.0.1:8343`，缺少时拒绝启动。
- API 的 `SDM_SCAN_JOBS_TABLE` 与 SDM worker 的 `SOURCE_SCAN_JOBS_TABLE` 使用同一专用表（例如 `coa-sdm-scan-jobs`），通用 API 的 `SOURCE_SCAN_JOBS_TABLE` 使用 `coa-source-scan-jobs`。SDM worker 同时设置 `GENERIC_SOURCE_SCAN_JOBS_TABLE=coa-source-scan-jobs`，启动时验证隔离；两张表不能同名。
- 设置 `SDM_CONNECTOR_CATALOGS_TABLE`、`SDM_VERSION_MANIFEST`，共用真实 `SOURCES_TABLE`、命名空间、资产、幂等表和桶。按 [worker 必填变量](../../shared/sdm-connector/sdm_connector/worker_entry.py)与[入口配置](../../shared/sdm-connector/README.md#环境变量)补齐区域、表名、管理及 DataZone/S3/ExtendDB 兼容地址。
- 普通源与 SDM 源共享控制台基址。专用入口失联返回 502，不回退通用扫描表。给 worker 设置足够的 `terminationGracePeriodSeconds` 排空任务。

### Engine 的 TTL 部署

```text
WORKBENCH_BACKEND=ttl_release_only
ONTOLOGY_DEPLOY_BACKEND=ttl
COA_TTL_RELEASE_ROOT=/var/lib/coa/ttl-releases
COA_TTL_MANIFEST_BUILDER=sdm_connector.ttl_release_builder:build_engine_release
SDM_BINDING_MANIFEST=/var/lib/coa/sdm/bindings.json
COA_TTL_READER_VERIFY_URLS=http://127.0.0.1:18892,http://127.0.0.1:8000
INDUCE_OUTPUT_DIR=/var/lib/coa/output
DYNAMODB_TABLE=coa-ontology
AWS_ENDPOINT_URL_DYNAMODB=http://extenddb:8000
```

MCP 与 SQL Serve 也设置相同 `COA_TTL_RELEASE_ROOT`、`DYNAMODB_TABLE`、区域、ExtendDB 地址和具备所需读权限的 SDK 身份。Engine 的 builder 当前要求每个域恰好一个已审核候选。活动记录由 Engine 的条件事务更新，不手工编辑 ACTIVE。

停用 `SCL_MCPX_STATE_DIR`、`SCL_MCPX_TTL_MANIFEST` 和 `SDM_SQL_TTL_MANIFEST`，不要与活动根并存。Route B 不需要 `COA_VS01_READER_*`、图注册表、S2 状态或 `SDM_SQL_VECTOR_FACTORY`。静态 TTL 是另一种显式装配，不是活动部署失败时的回退源。

### 原生 MCP 与 SQL Serve

MCP 设置：

```text
SCL_AUTH_ENABLED=true
SCL_MCP_HOST=127.0.0.1
SCL_MCP_PORT=8000
SCL_MCPX_OIDC_CONFIG=/etc/coa/identity/oidc.json
SCL_MCPX_TRUST_CONFIG=/etc/coa/identity/trust.json
SCL_MCPX_SQL_ENDPOINT=http://127.0.0.1:18892/invoke
SCL_MCPX_SQL_NAMESPACES=<获准的域 UUID>
```

两个查询进程都设置 `COA_AUTH_ENDPOINT=http://127.0.0.1:18080`、`COA_AUTH_ENDPOINT_PORT=18080`、`COA_AUTH_REGION`、`COA_AUTH_ROLES_TABLE`、`COA_AUTH_RRM_TABLE`、`COA_AUTH_OIDC_BINDING_TABLE`，通过独立 Secret 注入 `COA_AUTH_ACCESS_KEY_ID` 与 `COA_AUTH_SECRET_ACCESS_KEY`。这些设置与读取 ACTIVE 的普通 AWS SDK 配置分别核对。受信 OIDC 文件当前只接受 HTTP 回环 issuer/JWKS；测试客户端须通过本机 Keycloak 端口转发使用完全相同的 issuer，不能直接填集群 DNS 或公网 issuer。

复制 [sql-serve.example.json](../../shared/sdm-connector/sql-serve.example.json) 为部署配置，替换 `REPLACE_*` 与文件路径；不得写入密钥。`sqlQueryPath` 使用受信 SDM 同源的正式路径（当前样例 `/v1/sql/query`），拒绝完整 URL、控制台试算和模型行集入口。当前加载器允许省略 `executionBackend` 或显式 `sdm`，拒绝 `datafusion`、空值和未知值。`federationModels` 保持 `[]`，保留主体、凭据范围及 `releaseEvidencePath` 检查，生产配置不设置 `acceptanceSubject` / `acceptanceCandidateVersion`。

SQL Serve 设置 `SDM_SQL_LLM_FACTORY=coa_serve.clients.openai_compatible:create_client` 与 `COA_LLM_CONFIG_FILE=/etc/coa/llm.toml`。按[模型配置说明](../../shared/sdm-connector/llm.md)选择内网 HTTPS 模型、CA、预算和密钥；TTL 模式不需要向量工厂，但 Model 的生成与嵌入配置需独立准备。

镜像保持部署目录布局、安装依赖并配置 Python 导入路径后，各容器使用以下实际入口；API 在 `/app` 运行，其余模块通过镜像的 `PYTHONPATH` 或安装包解析：

```sh
# 每条命令分别作为一个容器的 command/args，不在单个 shell 后台启动。
python -m unified_api
python -m bulk_review_worker
python -m sdm_connector.worker_entry
uvicorn coa_ontology.main:app --host 127.0.0.1 --port 8001
python -m sdm_connector.sql_serve --host 127.0.0.1 --port 18892 \
  --config /etc/coa/sdm/sql-serve.json \
  --oidc-config /etc/coa/identity/oidc.json \
  --trust-config /etc/coa/identity/trust.json --allowed-client coa-local-mcp
python -m coa_mcp
```

## 4. SDM 凭据与服务身份

优先按已获准的平台服务身份配置单套凭据。注册表中的连接器保留 ARN、endpoint、database、namespaces 和表范围，并设置：

```json
{
  "metadataCredentialRef": "sdm-service",
  "queryCredentialRef": "sdm-service",
  "models": ["S00017G"],
  "publishedModelCodes": {"S00017G": "item_impl_detail"},
  "discoverMetrics": false
}
```

Scan worker 与 SQL Serve 均设置 `SDM_API_KEYS_FILE=/run/secrets/coa/sdm-api-keys.json`，Secret 文件顶层键为 `sdm-service`，内部结构按 [AK/SK 示例](../../shared/sdm-connector/api-keys.example.json)填写。SQL Serve 的 JSON 配置设 `queryAuthMode=service_token`。

连接器通过同源 `POST /v1/auth/token` 用 sk 换 Bearer，进程内缓存并提前续期，密钥轮换触发重新换票，401/403 不自动重放业务 SQL。发布态元数据使用 `publishedModelCodes` 指定的 `/v1/views/{code}` 及相关接口；不再要求 SDM 控制台用户登录令牌。API Key 仍须具备获准模型的 view/query 权限，不能替代 COA 调用者、域、行列范围及放行证据。指标发现保持关闭，内部指标客户端不等于开放 MCP 指标工具。

兼容旧配置时，`queryAuthMode=api_key` 只将 sk 作为 `X-API-Key`，`bearer` 从凭据引用对应的环境变量取值；未配置发布编码映射的控制台元数据接口仍需用户令牌。认证模式不能仅改一个字段就推断元数据与 SQL 都可访问。变更身份、范围或元数据入口后重扫、复审并重新核准证据。

截至最新凭据功能提交，其验证依据是平台源码与契约测试；连接器记录的 2026-12-29 真实复测为 nginx 503，且未配置真实服务密钥。部署方须重新完成目标环境换票、元数据及正式 SQL 验收，不能将自动续期实现视为真实服务已可用。

## 5. 部署顺序与验收

1. **冻结输入。** 准备实际 SDM 地址、域 UUID、源、模型 ID/发布编码、生成模型、镜像摘要和私有配置。盘点现有命名空间、卷、表与授权；禁止升级时重新生成全部密码或覆盖已有状态。
2. **准备依赖。** 初始化存储、桶、基础表、SDM 专用表与 OIDC 绑定。准备 Keycloak 客户端与原生角色、主体绑定、最小权限授权。检查回环转发和 Model 的实际依赖；不要为 SDM 启用旧 Cypher。
3. **补齐并渲染 overlay。** 在环境目录维护上述应用、ConfigMap、Secret 引用、PVC、网络和探针。执行 `kubectl kustomize <环境 overlay> > <受控输出文件>`，核对镜像摘要、卷权限、表名隔离、端口和必填文件，排除 `IMAGE_TAG`、`FILL_*`、`REPLACE_*`。用 `kubectl apply --dry-run=server -f <受控输出文件>` 验证后再按该环境发布流程应用。
4. **完成 Scan。** 启动统一 API 与 worker。用真实 COA OIDC 用户创建 Custom Connector 源、扫描并审核；核对任务只落专用表，扫描只读元数据，只有获批资产可归纳。完成版本清单、行键/列映射、绑定、主体/凭据范围和就绪准备。
5. **启动读端并部署。** 先让 MCP/SQL Serve 的回环监听与候选确认可用，再通过控制台发布和部署本体。首次尚无 ACTIVE 时保持业务查询关闭；不要用“已有 ACTIVE”作为读端容器启动的前置条件。Engine 的 readers 步骤会访问两个 `POST /ops/deploy-verify`，确认摘要后用条件事务提交 ACTIVE；任一失败保持旧活动状态。
6. **放行验收。** 完成当前候选的隔离对账并建立匹配的放行证据，再开放正常查询。通过 `kubectl -n <命名空间> port-forward deployment/<应用 Deployment> 8000:8000` 访问 `/mcp`，另开 Keycloak 的 `8081:8081` 转发；客户端限制为 `describe_schema` 与显式 SQL `query`。

探针分三个层次：通用 API `/ping`、Engine `/health` 用于进程检查；回环 SQL/MCP 可用 `exec` 在容器内检查 TCP 监听，不能用访问 Pod IP 的 `httpGet`/`tcpSocket` 检查仅绑定回环的端口，也不能沿用 AgentCore 的 `/ping`。依赖与业务就绪另验，Engine `/readiness` 即使返回 200 也可能 `degraded`，且会调用模型，不宜高频探测。`/ops/deploy-verify` 是候选确认接口，不能伪造部署 ID 当健康探针。启动探针不要依赖第一次发布成功，避免阻塞读端启动和 Engine 确认。

验收至少保存以下脱敏证据：

| 场景 | 通过条件 |
| --- | --- |
| 发现与发布切换 | `describe_schema` 返回当前 ACTIVE 的类/属性；仅发布候选不切换；部署 A → B → A 后两个读端对部署 ID 与摘要一致 |
| SQL 明细、计数、分组 | 同主体范围、同版本与可重复快照下对照独立基准；保留重复、空值与分组口径。每次获准查询仅一次正式 SQL 提交，无模型取页和进程内计算 |
| 权限及故障 | 无权限、跨域、未审核/未就绪、超范围列在业务读取前拒绝；缺证据、摘要错误、ACTIVE 漂移、撤权或服务故障拒绝交付，不返回部分结果、不重放 SQL |
| 独立判权 | 仅 `viewOntology` 可发现但不可查；仅具备查询权限不自动获得本体查看权限 |
| 持久性 | 重建 Pod 后读回同一修订、发布、ACTIVE、绑定与授权；卷缺失或活动记录不可读时停止查询，不使用静态 TTL、图查询或云端回退 |

清单渲染只验证生成过程，server dry-run 只验证目标 API 接受资源。两者均不能证明存储语义、真实 OIDC、模型生成质量、平台凭据续期或业务结果正确；集群实测记录与源码契约测试分别保存。

## 6. 升级与恢复

- 升级先停新写入、排空评审及 SDM 扫描任务，保存旧镜像摘要、渲染文件与私有配置。对 ExtendDB、对象存储、修订目录、TTL 发布根、SDM 清单和范围/放行证据做一致性备份；其他实际启用的 Model 存储单独备份。
- 镜像与注册表/配置变更后重建应用 Pod，检查生成模型、SDM 身份与绑定，再验发现、查询和拒绝路径。配置的重新加载语义不同，不能假设更新 Secret 或 ConfigMap 会即时更新所有进程。
- 出现对账错误、漂移或授权异常时停止相关流量并撤销就绪/放行资格，丢弃在途结果。恢复同一备份时点的制品与控制记录，或通过 Engine 重新部署已验证版本，再复核摘要和权限；禁止手工把 ACTIVE 指向没有匹配制品的目录。
- 回退镜像不会回退 SDM 发布、本体部署或数据库状态。仅恢复仍符合正式 SQL 单入口契约的镜像和配置；没有合格版本时保持查询关闭，不恢复 DataFusion、直连上游库或切换到 Neo4j。
