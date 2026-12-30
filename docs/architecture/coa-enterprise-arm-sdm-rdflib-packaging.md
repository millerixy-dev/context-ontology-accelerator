# 企业 ARM64：SDM + RDFLib 统一打包与部署方案

状态：实施方案，尚未制作发行包或在目标服务器验收。核对基线：`dev/v0.4.0`，HEAD `9d6f724`，以及本次读取到的未提交工作树。交付时必须重新冻结源码快照；HEAD 不能标识当前工作树的全部内容。

架构位置：本方案对应[架构风格演进路线图](coa-architecture-evolution-roadmap.md)的 E1 统一交付阶段；跨节点 Query、独立服务升级和高可用按后续阶段实施，不由统一打包自动获得。

## 1. 范围与决定

保留现有多进程架构。首版采用 **Linux ARM64 + systemd，单应用节点、统一离线发行包**。企业已有 K8s 可以另做容器发行配置，但不是本方案的前置条件；本方案也不引入政务云目录或国产数据库的强制要求。

选择同一应用节点是为了复用现有回环监听、读端确认和共享发布目录，而不是承诺高可用。数据库、对象存储、OIDC、生成模型、SDM 可以接入企业已有服务。应用节点故障会中断整套应用，首版通过备份和冷备恢复；跨主机拆分、多活动与自动故障切换另行设计。

首期范围为单模型：SDM 元数据扫描 → 审核与绑定 → Engine 发布/部署 TTL → MCP 发现和显式 Tier 2 `nl_to_sql` → SDM 正式 SQL API。业务行留在 SDM，不启用 Neo4j、S2、Ontop、Athena 执行器或进程内业务计算。多模型活动 TTL 不纳入首版。

目标 OS 产品/小版本、glibc、ARM CPU/指令集、Python 3.12 构建、systemd 版本及存储产品尚未冻结。因此“ARM64 包”须按 OS/ABI 发布，不能仅因架构相同就宣称适用于全部 ARM Linux。

## 2. 最新实现与证据边界

| 已有实现 | 核对结果与限制 |
|---|---|
| SDM entry、专用 worker、SQL Serve | 位于 `deploy/shared/sdm-connector/sdm_connector/`；目前没有独立 Python 发行工程，不能直接假设已经有 wheel |
| Engine TTL 后端 | `ONTOLOGY_DEPLOY_BACKEND=ttl`，builder 生成读端制品，两个读端确认后通过条件事务提交 ACTIVE |
| RDFLib 活动读取 | MCP、SQL Serve 从相同发布根和 ACTIVE 读取并校验身份/摘要；首次无 ACTIVE 可启动但不得查询 |
| `WORKBENCH_BACKEND=ttl_only` | 最新源码已有：无图存储，但 `build_stores()` 仍创建 `OpenSearchVectorStore`；不能解释为完整的无向量工作台 |
| 图预览与发布限制 | 部分预览已可从制品读取；仍需对启用页面逐项验收，不支持的图操作必须明确拒绝 |
| Engine `/readiness` | 当前仍探测图、向量、嵌入与描述模型；TTL-only 的图槽会拒绝调用，因此不能直接作为发行版就绪判据 |
| Mac 统一入口 | `deploy/macos/dev.sh` 已有构建/启停/检查，可复用配置与生命周期经验；依赖 macOS、源码、Vite 和 Docker，不是 ARM 生产安装器 |
| 企业 K8s 指南 | SDM overlay 尚未交付；其中对 Model 依赖的部分表述落后于 `ttl_only` 源码，以源码和实际功能验收为准 |
| SDM 服务身份 | 有 AK/SK 换票、缓存续期代码；真实目标平台可用性、模型范围和正式 SQL 仍需现场验证 |

源码入口：

- [后端工厂](../../packages/ontology-engine/src/coa_ontology/stores/factory.py)
- [Engine 健康检查](../../packages/ontology-engine/src/coa_ontology/main.py)
- [TTL 部署后端](../../packages/ontology-engine/src/coa_ontology/versions/backend.py)
- [TTL builder](../../deploy/shared/sdm-connector/sdm_connector/ttl_release_builder.py)
- [SQL Serve](../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py)
- [企业 SDM 指南](../../deploy/enterprise-k8s/sdm-rdflib/README.md)

## 3. 进程和网络

```mermaid
flowchart LR
    User[浏览器 / Agent] --> Edge[企业 HTTPS 网关或 Nginx]
    subgraph ARM[单个 Linux ARM64 应用节点]
        API[通用 API]
        Entry[SDM entry]
        Worker[SDM worker]
        Aux[资产 / 目录 / 凭据 / 评审适配器]
        Engine[Ontology Engine]
        MCP[MCP + RDFLib]
        SQL[SQL Serve + RDFLib]
        TTL[持久化 TTL 发布目录]
        API --> Entry
        API --> Engine
        Entry --> Worker
        Worker --> Aux
        Engine --> TTL
        TTL --> MCP
        TTL --> SQL
        MCP --> SQL
    end
    Edge --> API
    Edge --> MCP
    ARM --> Control[ExtendDB / 对象存储 / OIDC]
    Worker --> SDM[企业 SDM]
    SQL --> SDM
    SQL --> LLM[内网生成模型]
```

图表示目标装配，不表示对外 MCP、企业 OIDC 已经实现。核心进程均保持前台运行，由 systemd 分别托管，不在一个 shell 中后台启动全部进程。

| systemd 单元（拟新增） | 实际进程/职责 | 首版监听 |
|---|---|---|
| `coa-api.service` | `api_entry.py`，原生控制面/源/本体代理 | `127.0.0.1:8337`，仅由网关代理 |
| `coa-sdm-entry.service` | `python -m sdm_connector.entry` | `127.0.0.1:8345`；管理兼容接口 `8343` |
| `coa-sdm-worker.service` | `python -m sdm_connector.worker_entry` | 无公开端口 |
| `coa-engine.service` | `uvicorn coa_ontology.main:app --host 127.0.0.1 --port 8001` | `127.0.0.1:8001` |
| `coa-mcp.service` | `python -m coa_mcp` | `127.0.0.1:8000/mcp` |
| `coa-sql.service` | `python -m sdm_connector.sql_serve ... --port 18892` | `127.0.0.1:18892` |
| `coa-*.service` 配套单元 | 资产、目录、凭据、持久评审队列/worker、必要兼容转发 | 仅宿主机回环 |
| 网关/Web 服务 | 静态站点、TLS、API/MCP 代理 | 企业内网 HTTPS |

普通源 worker 仅在保留普通源功能时启动；SDM 专用表与通用扫描表仍须按启动校验要求分别存在。JDBC 示例库、模型模拟端和哈希嵌入服务不属于生产基础组件。

新增 `coa.target` 管理应用单元，不自动停止企业共享数据库、OIDC 或模型服务。统一 `coactl` 是运维入口，不替代 systemd 进程托管。

对外 MCP 要验证 Streamable HTTP、流式响应、Authorization、Origin/Host、超时和断连行为。代理到回环不意味着当前 Host/Origin 和身份校验自然兼容外部域名；只开放受控客户端并完成契约测试后上线。SQL Serve 和 `/ops/deploy-verify` 不公开。

## 4. 发行物与安装布局

### 4.1 软件发行包

拟新增 `coa-sdm-<release>-linux-aarch64-<os-abi>.tar.gz`：

```text
coa-sdm-<release>/
  release.json                 # HEAD、工作树快照摘要、OS/ABI、Python、锁文件摘要、组件版本
  wheels/                      # 第一方 wheel + 已冻结的第三方 ARM/通用 wheel
  requirements/                # runtime 锁定清单、哈希、原始锁文件与导出规则
  adapters/                    # 第一版保留必要相邻 import 布局及 OpenAPI 资源
  web/                         # 生产 dist，不含 Vite/node_modules
  config/                      # 无密钥模板；JSON / TOML / env；配置 schema
  systemd/                     # target、service、受限目录规则
  gateway/                     # HTTPS、API/MCP、SPA 路由样例
  init/                        # 表/索引、桶、角色/主体绑定初始化和迁移
  bin/                         # install、coactl、backup、restore 等待实现入口
  checks/                      # 离线安装、身份、发布切换、真实查询验收
  sbom/                        # 依赖/许可清单
  docs/
  NOTICE
  SHA256SUMS
```

发行包自身不携带生产密钥、固定测试身份、真实业务状态或可编辑源码依赖。额外的软件仓库包（Python、JRE、Nginx 等）按目标 OS 和企业仓库机制提供，记录精确版本及校验和，不混入不匹配的 RPM/DEB。

必要第一方 wheel 包括 common、model-runtime、control-plane、sources、ontology、serve、mcp 及生成的 Smithy Python 合约。按实际 import 增补，不能仅凭列表认为依赖已闭合。SDM connector 应补发行配置，或首版以有版本和摘要的受控 adapters 目录交付。现有 API/目录适配器的相邻 import 与 OpenAPI 查找须在安装路径测试，后续迁包不改变原生业务处理器。

### 4.2 安装目录

```text
/opt/coa/releases/<release>/   # 不可变 wheel、Web、适配器和环境
/opt/coa/current -> releases/<release>
/etc/coa/                     # 部署配置、OIDC 信任、CA；密钥单独受限
/var/lib/coa/output/          # Engine 修订与生成产物
/var/lib/coa/ttl-releases/    # Engine 写；MCP/SQL Serve 只读
/var/lib/coa/sdm/             # versions、bindings、readiness、scope、release-evidence
/var/lib/coa/review/          # 持久评审队列（待实现）
/var/log/coa/                # 脱敏审计（也可集成 journald/集中日志）
```

安装器在最终绝对路径创建 venv，并用 wheelhouse 离线安装；不复制 Mac 或构建机 `.venv`，不在安装后移动 venv。首版可共用一套只读运行环境，进程账号和写目录分别控制；需要依赖隔离时用两套冻结环境。升级前停止全部旧应用进程并排空作业，再统一切换版本，不能靠切换 `current` 让运行中的进程混用新模块。

发行软件与运行数据分别备份。TTL `ontology.ttl`、`r2rml-mappings.ttl`、`release.json` 与版本/ACTIVE 控制记录属于运行制品；不能只复制 TTL 文件就认为完成迁移。

## 5. ARM 构建流水线

1. 冻结目标 OS/ABI、Python 3.12、JRE 和第一方源码快照，包含当前未提交代码；从隔离副本构建，不改写开发工作树。
2. 构建端使用匹配目标平台的 Linux ARM64 环境。生成 Smithy，冻结 pnpm/uv/构建工具版本；前端输出普通静态资源，后台依赖按 aarch64 验证。
3. 构建第一方 wheel，从 `uv.lock` 导出经校验的生产依赖清单；工作区依赖改由本地 wheel 解析。所有非索引 URL 依赖须纳入内网 wheelhouse 并保留来源/摘要，尤其 Serve 当前声明的 spaCy 英语模型 wheel。
4. 检查 cedarpy、cryptography、google-re2、numpy、spaCy/thinc、asyncpg 等实际闭包内的原生依赖。缺少兼容 wheel 时在受控 ARM 构建机编译并验证 glibc/系统库，不在客户安装现场编译。暂不为瘦身破坏 `coa-mcp → coa-serve` 依赖关系。
5. Engine 使用 owlready2/HermiT 的功能需要 ARM JRE 和相关资源；Java/Gradle/Node/pnpm 是构建依赖，目标机只保留实际运行所需项。当前 Serve 包仍可能安装 AgentCore/Bedrock SDK；安装 SDK 不等于运行时必须访问 AWS。
6. 在干净的同 OS ARM 主机断网安装；禁止依赖本机缓存、源码工作区或包仓库。建议安装器采用等效于 `pip install --no-index --find-links ... --require-hashes -r ...` 的完整哈希锁定安装，锁定文件须实际可用而非仅列顶层包。
7. 逐进程做导入、启动、资源文件和端口检查，再做业务闭环。记录发行包摘要、SBOM、目标机结果，合格后进入内网制品库。

构建期访问镜像源/包源与运行期访问 AWS 是两件事。首版通过受控出站和端点配置验证运行不依赖 AWS；不把源码里没有 `amazonaws.com` 当作验收标准。

## 6. AWS 替换及功能裁剪

| 原依赖 | 企业替换/停用方式 | 必须补验或补实现 |
|---|---|---|
| Cognito | 企业 OIDC；Keycloak 可作为企业自建选项 | 当前 MCP/SQL 信任校验仅 HTTP 回环 issuer/JWKS，须支持受信 HTTPS issuer/CA/JWKS 并保留精确 issuer、audience/client、主体绑定验证；不能改写 JWT issuer |
| API Gateway/Lambda | 通用 API + systemd + HTTPS 网关 | 路由、原生授权/错误、请求体限制、生产 Web 路径；不沿用开发专用 `api_bridge.py` |
| AgentCore | MCP/SQL Serve Python 进程 | 对外 MCP 与企业身份，内部调用预算/审计；外部客户端不能直接访问 SQL Serve |
| DynamoDB | ExtendDB 兼容接口 | 表/索引、条件写、事务取消、强一致读、单活动锁和重启恢复；底层是否支持企业数据库须单独验证，不能直接改成 PostgreSQL 连接串 |
| S3 | 经验证的企业 S3；SeaweedFS 可选 | 条件 PUT、预签名、复制、桶策略、TLS 和一致性备份 |
| Step Functions/扫描队列 | SDM worker + 专用任务表 | 任务隔离、租约/认领、SIGTERM 排空、重试和版本清单一致性 |
| DataZone | 当前资产/目录兼容端点 + ExtendDB | 初始化、审核权限和重启持久性，不承诺完整 DataZone API |
| SQS 评审 | 持久队列/事务表 + worker | 现有内存队列不可直接交付；至少实现持久入队、认领、确认、失败重试和幂等恢复 |
| Secrets Manager/STS/SSM | 受限 Secret/企业密钥服务 + 已用操作兼容端点 | 移除固定账号假设、域绑定、轮换、故障拒绝；不按全套 AWS 服务重写 |
| Lambda/Athena 管理 | SDM management endpoint | 连接器登记所需标签/catalog 操作；不是 SQL 计算引擎 |
| Athena SQL | SDM `/v1/sql/query` | 服务换票、正式路径、同版本范围、真实对账、预算和交付前复核 |
| Neptune/Fuseki 查询服务 | RDFLib + Engine TTL 发布 | `WORKBENCH_BACKEND=ttl_only` 与 `ONTOLOGY_DEPLOY_BACKEND=ttl` 分别设置；审核/预览/发布所需无图路径验收 |
| Bedrock SQL 生成 | 已有 OpenAI-compatible 工厂 + 企业 HTTPS 模型 | 真实模型质量、超时、CA、密钥、参数兼容；不能使用验收模拟端 |
| Model 嵌入/描述模型 | 企业模型适配器，按启用功能保留 | SQL 模型工厂不自动替换 Engine Bedrock embed/converse 调用；真实能力单独接通 |
| OpenSearch Serverless | 需要时用企业 OpenSearch；最小 TTL 流程显式关闭不用的功能 | 最新 ttl_only 仍构造向量槽；需补能力开关、懒加载/禁用实现、UI 和 readiness，或交付并验收真实搜索服务。两种策略不能含混 |
| EventBridge/VKG | SDM 活动读取不依赖旧图重载流程 | 清理本发行配置的历史事件/消费者依赖；其他保留功能如使用事件则独立装配 |
| ECR/CloudFront/CDK | 企业制品库/Web/安装器 | 本发行流程不运行 AWS `make deploy-dev` |

推荐首版最小 TTL 配置：关闭未使用图/向量/检索功能并显式告知不可用。若要求保留完整建模与检索工作台，就必须增加真实 OpenSearch、嵌入与描述模型适配，不能用“RDFLib 已替换”省略这些工作。SDM 元数据到审核发布的生成能力也需独立验证，不能只验证查询侧模型。

## 7. 配置契约和部署顺序

核心配置（仅示意，不能代替完整模板）：

```dotenv
# Engine
WORKBENCH_BACKEND=ttl_only
ONTOLOGY_DEPLOY_BACKEND=ttl
COA_TTL_MANIFEST_BUILDER=sdm_connector.ttl_release_builder:build_engine_release
COA_TTL_READER_VERIFY_URLS=http://127.0.0.1:18892,http://127.0.0.1:8000
INDUCE_OUTPUT_DIR=/var/lib/coa/output
SDM_BINDING_MANIFEST=/var/lib/coa/sdm/bindings.json

# Engine、MCP、SQL Serve 一致
COA_TTL_RELEASE_ROOT=/var/lib/coa/ttl-releases
DYNAMODB_TABLE=coa-ontology
AWS_ENDPOINT_URL_DYNAMODB=<企业 ExtendDB 地址>

# SQL Serve
SDM_SQL_LLM_FACTORY=coa_serve.clients.openai_compatible:create_client
COA_LLM_CONFIG_FILE=/etc/coa/llm.toml
SDM_API_KEYS_FILE=/etc/coa/secrets/sdm-api-keys.json
```

MCP 保留 `SCL_MCPX_SQL_ENDPOINT=http://127.0.0.1:18892/invoke` 与明确的获准 namespace；各服务配置受信 OIDC、独立授权库身份和普通 SDK 身份。SDM entry 的 Lambda/Athena 管理 SDK 指向 `127.0.0.1:8343`。未配置的 AWS SDK 端点应拒绝外发，避免静默走云端；每项实际需要的兼容端点必须显式配置。

SQL Serve 配置沿用现有 JSON 契约：`executionBackend` 省略或 `sdm`，`queryAuthMode=service_token`，正式 `sqlQueryPath`，`federationModels=[]`。注册表配置实际模型/发布编码和 `metadataCredentialRef`/`queryCredentialRef`。配置样例默认值不代表已配置服务身份，版本、绑定、范围/放行证据路径须与写端保持一致。

停用 `SCL_MCPX_STATE_DIR`、`SCL_MCPX_TTL_MANIFEST`、`SDM_SQL_TTL_MANIFEST`，不与活动发布根混用。SDM 与模型密钥分开，owner-only 文件使用实际服务 UID、0600；不把一个账号的 0600 文件直接共享给多个不同 UID。以 systemd 凭据机制或分服务副本实现最小权限，并明确轮换后的重启语义。

部署步骤：

1. `preflight`：确认 OS/ABI、端口、磁盘、时间同步、DNS/CA、SDM/OIDC/模型及存储连通性；输出部署计划，不修改状态。
2. `install`：校验包、创建账号/目录和离线环境；安装 unit/静态站点。安装失败不切换旧版本，不启动业务流量。
3. `init`：幂等创建缺失表/索引、桶和初始化角色；绑定企业主体。不得重置密码、重授被撤销权限或覆盖既有 ACTIVE。状态迁移独立执行并记录版本。
4. 启动兼容端点、API/Engine、SDM entry/worker、评审进程、MCP/SQL Serve；以技术监听和依赖检查判启动成功，不要求第一次 ACTIVE 已存在。
5. 用真实 OIDC 主体登记源、完成元数据扫描和审核；核对专用表、版本清单、模型编码、行键/列映射、范围与绑定。
6. 通过 Engine 发布并部署；读端 `/ops/deploy-verify` 核验同一部署与摘要，全部成功后条件提交 ACTIVE。单个读端失败保留旧活动版本。
7. 完成真实 SDM/模型验收及独立对账，建立匹配放行证据；再开放 Web 和 MCP。首次无 ACTIVE 或证据缺失返回明确未就绪，不回退静态清单或其他执行引擎。

拟提供统一命令 `coactl doctor|init|start|stop|status|logs|upgrade|backup|restore`。这是待实现接口，当前不能执行；安装脚本名称也不是仓库已有命令。`init`、迁移、备份恢复与日常启停分开，任何重启都不隐式重建状态。

## 8. 升级、备份与恢复

- 停新写入并排空扫描/评审/查询，先在版本目录离线安装新环境，校验后停止旧应用、切换并启动；配置 schema 和状态迁移必须检查兼容性。
- systemd 按依赖顺序管理启动/停止，但 `After=` 不能证明依赖可用；安装器/检查器须验证实际监听和必要服务。任务 worker 的停止超时按排空上限设置，不能强杀后宣称升级成功。
- 一致性备份包括：ExtendDB 的授权、源、资产、版本/ACTIVE/任务记录及底层实际存储；对象存储；修订与 TTL 发布根；SDM 版本、绑定、范围和放行证据；部署配置及密钥引用。以同一恢复点标识关联，并做离机恢复演练。
- 软件回滚不等于 SDM 发布、ACTIVE、表或文件回滚。已做不兼容迁移时必须走对应恢复方案；不可手改 ACTIVE 指向未核验目录。
- 恢复后先核对文件摘要、部署 ID、外部 SDM 版本和权限，再重新放行。RPO/RTO 由目标环境测量后填写，不承诺零停机或自动 HA。

## 9. 具体补齐工作与验收门槛

优先级 P0 为生产交付前必须完成；P1 为交付运维能力；P2 为后续能力。以下均为待完成清单，不因本文存在而视为实现。

| 编号 | 优先级 / 依赖 | 目标代码或拟新增交付 | 完成条件 |
|---|---|---|---|
| A01 | P0 / 首先 | `deploy/enterprise-arm/` 环境定义、OS/ABI 与功能矩阵 | 明确 OS、Python/JRE、存储、身份/模型、单模型范围和实际版本；企业 ARM 路线与政务云材料分开 |
| A02 | P0 / A01 | `scripts/release/` ARM 构建与依赖闭包 | 同 OS ARM 干净主机断网安装，无临时 pip、源码 editable、构建机缓存或外部模型 wheel 下载 |
| A03 | P0 / A02 | SDM Python 发行配置、API/适配器与 OpenAPI 资源打包 | 安装目录下全部实际入口可导入启动；Cedar seed/schema、prompt、推理资源与合约文件齐全 |
| A04 | P0 / A01 | `stores/factory.py`、Engine readiness/生成客户端、Web 能力开关 | 最小 TTL 全流程无 Neptune/Fuseki/向量请求；或完整配置并验证所需向量/模型服务；不再错误探测关闭能力 |
| A05 | P0 / A01 | `local_auth/oidc_config.py` 及使用它的身份装配 | 企业 HTTPS OIDC/JWKS/CA；错误 issuer/audience、撤权、缺绑定、跨域均拒绝；原生路径兼容 |
| A06 | P0 / A03、A05 | 网关配置、MCP Host/Origin 装配、Web runtime 与 endpoint 构建 | Web 无 Vite 依赖；明确自托管 MCP/查询端点或隐藏不支持页面，不再由 ARN 拼 AWS 地址；真实 Agent 流式调用通过 |
| A07 | P0 / A01 | 表/索引初始化、ExtendDB/S3 接入和迁移脚本 | 专用/通用任务表隔离、OIDC 绑定、资产/本体表完整；条件事务/锁/强一致读/条件 PUT 经目标存储实测 |
| A08 | P0 / A07 | `sqs_endpoint.py`、`bulk_review_worker.py` 周边持久队列装配 | 重启不丢任务；认领、确认、幂等重试和故障恢复可验；不改变原生处理器契约 |
| A09 | P0 / A01、A05、A07 | SDM 注册/换票/SQL 与真实模型配置 | 真实服务密钥换票、元数据、正式 SQL、续期/轮换成功；401/403 不自动重放业务 SQL；模型生成能力真实验证 |
| A10 | P0 / A03、A04、A07 | TTL 目录权限、读端启动、Engine ACTIVE 装配 | 无 ACTIVE 可启动；A→B→A 一致；任一确认失败不切换；无图域限制被验证；重启读回一致 |
| A11 | P0 / A02、A03 | 安装器、`coa.target`/service、`coactl` | 独立进程、幂等安装、失败保留旧版、排空与正确停止、权限和端口校验；不管理企业共享服务生命周期 |
| A12 | P1 / A07–A11 | 升级/备份/恢复、审计、日常检查和容量基线 | 在第二台同栈 ARM 主机恢复成功；软件/配置/状态版本匹配，日志不泄密；实测内存/并发/时延和磁盘增长 |
| A13 | P0 / A04–A11 | ARM 端到端验收与交付清单 | 真实发现、扫描审核、发布、明细/计数/分组独立对账；越权/漂移/故障/重启/禁云访问证据齐全；A12 生产运维就绪后发布 |
| A14 | P2 / 首版后 | K8s/OCI 发行、多节点/HA、多模型 TTL | 独立规格、实现与验收，不混入首版安装承诺 |

建议按三组实施：第一组 A01–A03、A07、A11 做可离线安装骨架；第二组 A04–A06、A08–A10 做企业运行闭环；第三组 A12–A13 做恢复、容量与正式验收。各组按实际依赖推进，不先把未接通的入口暴露给用户。

本方案未运行目标 ARM 构建、部署或业务验收。文档核对不替代目标平台结果；现有单测、Mac 联调、企业 ARM 实测分别记录。
