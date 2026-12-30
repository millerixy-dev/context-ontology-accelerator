# COA 政务云目录栈与 ARM 操作系统直接部署设计

**部署环境边界更新**　政务云与允许开源的企业内部 K8s 分开交付。当前入口为 [政务云操作系统部署](../../deploy/government-cloud/README.md)，资源按 [目录映射](../../deploy/government-cloud/service-catalog.md)选择。应用直接运行在目录内裸金属和操作系统上，无资源虚拟化层；优先接入目录内数据库、对象存储和负载均衡。下文的角色图、开源组件调研与旧容量预算不代表这些产品已进入目录或已获准采购；没有目录/批准服务映射的组件保留为适配缺口。

日期：2026-12-28。状态：架构设计，待目标环境验证。本次只读路径核对至 `bc881bc`，原始代码核对基线：`dev/v0.4.0` / `2f690ef` 及当前工作树；工作树中的自托管部署材料也纳入核对。本文件描述目标方案，不表示以下改造已经实现或容量已经压测。

**搜索部署边界**　SDM + TTL 基础部署无需 OpenSearch，MCP 发现和显式 Tier 2 SQL 使用同版 TTL 投影。本机单模型链路已用真实 SDM 验收，模型调用使用测试替身或回环模拟端。目标 ARM/OS、ExtendDB 与瀚高、真实模型和现场恢复仍待验证。确需向量召回时，优先核实目录第 9 页第 73–75 项瀚高 HA 的交付版本、原厂向量能力与托管启用权限。下文 OpenSearch 和 `search01` 的拓扑、容量与操作仅供独立搜索获准后的历史设计参考，基础部署无需为其申报资源。[政务云装配与验收边界](../../deploy/government-cloud/README.md)

**2026-12-29 验证进展**　[009–011 规划](../vertical-slices/rdflib-ttl-readonly.md)中的 009 已完成读取对照。[010 验收](../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/acceptance.md)在 Mac 停用全部 Fuseki 后，用同一 TTL 清单完成 MCP 发现、Tier 2 上下文构建和真实 SDM 查询。SQL 由测试替身提供，真实 LLM 留待 011。瀚高切换与回滚、ARM 无容器运行及客户准入仍待验证。若采用 Fuseki 备选，后续按[统一原生发布](../vertical-slices/model-serve-native-release.md)推进。

## 1. 决策与交付边界

政务环境采用目录内鲲鹏或飞腾 ARM64 裸金属、目录内本国化服务器操作系统，原生安装包和 systemd；应用部署无资源虚拟化层，不使用虚拟机配额或自建 Hypervisor。部署、初始化、升级、验收均不依赖 Docker、Podman、Kubernetes、Compose、Helm 或容器镜像。构建端也使用原生 Linux ARM64 构建机。

- 关系数据库优先采用目录内本国化商业 HA 服务，瀚高 HGDB 为现有设计候选，其 PostgreSQL 兼容接口与 ExtendDB 组合须实测；目标环境不部署 PostgreSQL 社区服务器。
- **首选 RDFLib + TTL + 瀚高 HGDB 版本控制**。本体按版本发布，Agent 通过 MCP 获取语义上下文，Tier 2 使用相同版本的本体与映射生成查询。运行时只读，业务数据由 SDM 正式 SQL API 查询。独立 RDF 服务按需启用，备选一为 Fuseki/TDB2，备选二为国产 RDF。
- 保留 COA 控制台、Smithy 契约、Cedar 授权、扫描评审、本体发布部署、MCP 工具契约。新增基础设施通过独立装配与适配层接入。
- 首期覆盖本体制品接收、校验、激活、发现和 Tier 2 单模型 SDM 查询。资源预算保留现有 Scan、Model 和检索能力。若启用内网建模，须完成第 7 节 M11 的制品发布改造，原有在线图写入流程依赖 RDF 服务。
- 有效版本、制品摘要与绑定记录由 HGDB 管理。已有 S2 控制状态按第 5 节迁移，Cypher 业务图按独立需求启用。
- 身份优先复用客户统一 OIDC 平台。缺失时补齐获准服务映射与受信装配，不默认自建 Keycloak。
- 客户需确认 Python／RDFLib、OpenSearch、对象存储等组件的引入与维护要求。第 3.6 节列出信创确认事项。

## 2. 规模假设与资源口径

以下是小规模生产起步的预算配置，不是性能承诺。假设 50 个注册用户、10 个活跃会话、最多 5 个并发查询请求、同时 1 个扫描作业和 1 个本体归纳／部署作业；最多 10 个命名空间、每域保留 10 个发布版本。归档本体与映射总规模不超过 1,000 万 RDF 四元组；制品实际占用不超过 100 GB，HGDB 实际数据不超过 100 GB，向量索引实际占用不超过 100 GB。业务明细继续留在业务源，不全量复制到本体库。

归纳／查询使用客户内网现有模型服务，其 CPU、GPU／NPU 和模型存储不计入基础资源。嵌入模型与向量维度要冻结，当前哈希嵌入替身不作为生产模型。

容量按 GB 计，系统盘、数据盘、日志盘分别申请；表中是每台机器可用的逻辑卷容量。云存储底层副本、数据库许可、操作系统许可、模型算力、现有统一身份、外部业务源、云网关及集中审计配额另计。初始配置中保留计算和磁盘余量，不把联调清单的 PVC 大小当成生产需求。

## 3. 部署拓扑与基线对照

前两张图按 Scan、Model、Serve 三个阶段展示软件调用和数据流。第三张图把目标服务分配到 ARM 主机。本文用“上游原生”指 COA v0.4.0 的 AWS 默认实现，用“ARM 原生部署”指在 Linux 主机上直接安装进程。第 3.1 节及后续资源表仅表达逻辑角色与容量输入，实际申报使用政务云目录内裸金属整机及托管服务，另行核算。

### 原生基线 · COA v0.4.0 on AWS

以 `9318d98a` 为上游参照。图中选取数据库扫描、本体发布、MCP 发现及结构化查询主路径。实线表示主要调用或数据交接，虚线表示按策略选择的依赖。

```mermaid
flowchart TB
    subgraph Entry["访问与授权"]
        Web["Web 控制台<br/>CloudFront + S3"] --> API["API Gateway<br/>Lambda 授权器与代理"]
        IdP["Cognito / OIDC"] -->|JWT| API
        Agent["外部 Agent"] --> MCP["MCP Server<br/>AgentCore Runtime"]
        IdP -->|JWT| MCP
    end
    subgraph Scan["Scan · 数据发现与评审"]
        Job["Sources Lambda<br/>Step Functions 编排"] -->|扫描| Source["业务数据源"]
        Job --> Assets["DataZone 资产与评审<br/>SQS 批量评审"]
    end
    subgraph Model["Model · 本体发布与部署"]
        Engine["Ontology Engine<br/>ECS Fargate"] --> RDF["Neptune Database<br/>RDF 命名图"]
        Engine --> Store["S3 版本制品与 latest"]
        Engine --> Index["OpenSearch Serverless<br/>向量索引"]
        Engine -->|部署事件| Event["EventBridge → 重载 Lambda"]
    end
    subgraph Serve["Serve · 发现与执行"]
        Disc["本体代理 / 指标 Lambda"]
        CM["Context Manager<br/>AgentCore Runtime"] -.->|翻译| VKG["按域部署的 VKG / Ontop<br/>ECS"]
        CM -.->|执行| SQL["Athena 联邦查询或直连执行器"]
    end
    API --> Job
    API --> Engine
    Assets -->|获批目录| Engine
    MCP -->|发现| Disc
    MCP -->|查询并转发令牌| CM
    Event -->|触发重载| VKG
    VKG -->|读取制品| Store
    SQL --> Source
    API --> DDB["DynamoDB<br/>角色、授权、任务与版本"]
    Job --> DDB
    Engine --> DDB
    MCP --> DDB
    Engine --> AI["Bedrock 模型服务"]
    CM -.-> AI
    CM -.-> Index
    CM -.-> RDF
```

原生 MCP 把发现和执行分开。查看本体可以调用后端 Lambda，执行查询则交给 Context Manager。VKG 负责把语义查询翻译成 SQL，实际读取业务行由执行器完成。发布器将本体版本写入 S3 和 DynamoDB，部署时还要更新在线图、索引并通知消费者。仅有版本快照不能证明读端已经加载新版本。

核对入口包括 [Web 栈](../../infra/lib/stacks/foundation/web-stack.ts)、[数据源栈](../../infra/lib/stacks/services/sources-stack.ts)、[本体栈](../../infra/lib/stacks/services/ontology-stack.ts)、[MCP 栈](../../infra/lib/stacks/services/mcp-stack.ts)、[Serve 栈](../../infra/lib/stacks/services/serve-stack.ts) 和 [VKG 栈](../../infra/lib/stacks/services/vkg-stack.ts)。

### 对比基线 · 当前自托管实现

本图核对到 `70127f1` 及当前工作树。它合并展示独立的建模和查询装配。实线表示各装配中的已有连接，虚线表示需单独准备的状态、按需组件或仍待真实服务验收的路径。现有联调环境使用主机进程和容器，图中端口用于定位现有接口。

```mermaid
flowchart TB
    subgraph Entry["访问与授权"]
        Web["Web 控制台"] --> API["HTTP 入口 8337<br/>原生授权器与代理"]
        IdP["Keycloak · OIDC"] -->|JWT| API
        Agent["外部 Agent"] --> MCP["原生 MCP + 自托管分派<br/>回环 8000"]
        IdP -->|JWT| MCP
    end
    subgraph Scan["Scan · 发现与评审"]
        Worker["扫描 worker<br/>条件认领任务"] -->|只读扫描| Source["PostgreSQL 样例业务源"]
        Worker --> Catalog["资产与目录兼容端点<br/>8340 / 8341"]
        Queue["内存评审队列 8342<br/>批量评审 worker"] --> Catalog
    end
    subgraph Model["Model · 原生引擎与外围适配"]
        Engine["Ontology Engine 8001"] --> Adapter["Neptune 协议适配器 8182"]
        Adapter --> RDF["写端 Fuseki / TDB2<br/>独立 model 数据集"]
        Engine --> Store["SeaweedFS 8333<br/>版本制品与 latest"]
        Engine -.-> Index["OpenSearch 9200<br/>哈希嵌入端点 8183 用于联调"]
        Engine --> Event["事件端点 8334 → 消费者 8335"]
        Event -->|重载| VKG["原生 VKG / Ontop 8336"]
        VKG -->|读取制品| Store
    end
    subgraph Serve["Serve · 当前 S2 查询装配"]
        State["S2 控制库 control.sqlite3<br/>发布文件与图绑定证明"]
        Slots["查询侧 Fuseki / TDB2<br/>A、B 独立槽 3031 / 3032"]
        Query["Cypher Serve 8906"] -->|核验版本| State
        Query -->|命名图 ASK| Slots
        Query -->|只读 Bolt 7687| Graph["Neo4j 业务图"]
    end
    API --> Queue
    API --> Engine
    Catalog -->|获批目录| Engine
    API -->|登记任务与读取授权| DDB["ExtendDB · DynamoDB 兼容接口<br/>角色、授权、任务、资产与版本"]
    Worker -->|轮询与认领| DDB
    Catalog --> DDB
    Engine --> DDB
    MCP --> DDB
    MCP -->|发现| State
    MCP -->|读取本体| Slots
    MCP -->|显式 Cypher 查询| Query
    Prep["独立 S2 发布与图核验工具"] -.->|登记与激活| State
    Prep -.->|装载候选槽并封存| Slots
    SQL["独立 MCP / SQL Serve 装配"] -.->|正式接口待验收| SDM["SDM SQL API"]
    Agent -.-> SQL
```

**当前有两套活动版本记录。** Model 写端完成部署后，消费者可重载原生 VKG。S2 查询端仍要单独准备本体、词表、映射及业务图证明。写端的 `model` 与查询端的 A/B 槽合计三套 Fuseki 实例。扫描获批只允许目录参与建模，业务查询还须通过独立授权与激活。SQL 与 Cypher 的 MCP 装配目前会注册重叠的发现路由，应分别启动。

依据见 [Scan 与 Model 装配](../../deploy/macos/vs-onto-engine-local/README.md)、[S2 查询装配](../../deploy/enterprise-k8s/neo4j-fuseki/apps/README.md) 和 [SDM 连接器](../../deploy/shared/sdm-connector/README.md)。[统一原生发布规划](../vertical-slices/model-serve-native-release.md) 中的 VS-ONTOLOGY-002 已交付原生发布读取器。单实例 RDF 和共用发现路由仍属后续迁移范围。

### 从两套基线到 ARM 目标的组件变化

| 职责 | 上游原生 AWS | 当前自托管 | 本文 ARM 目标 |
| --- | --- | --- | --- |
| 入口与身份 | API Gateway、Cognito、AgentCore | HTTP 入口、Keycloak、回环 MCP | edge01 代理，优先接统一 OIDC，Keycloak 按需部署 |
| 控制与授权 | DynamoDB 存储，Cedar 判权 | ExtendDB 提供兼容接口，联调版以 SQLite 持久化 | db01／db02 承载 HGDB 主备，第 5 节保留单活动 ExtendDB，组合待验证 |
| 扫描与评审 | Lambda、Step Functions、DataZone、SQS | Python worker、资产目录端点、内存队列 | app01 运行独立服务，评审队列持久化到 HGDB |
| 本体 RDF | Neptune 命名图 | 写端 Fuseki 与 S2 双槽分离 | object01 保存 TTL，HGDB 控制版本，query01 的 MCP 与 SQL Serve 分别加载 RDFLib Dataset |
| 发布与发现 | 原生版本表、S3、发现 Lambda | ExtendDB 与 SeaweedFS 支持原生发布，S2 另读控制库与文件 | HGDB 保存控制记录，object01 保存制品，query01 核验后读取 |
| 模型与检索 | Bedrock、OpenSearch Serverless | 哈希嵌入联调、OpenSearch | 客户内网模型服务、search01 向量索引 |
| 重载与业务查询 | EventBridge、VKG、Context Manager 与 SQL 执行器 | 已有 Ontop 重载、S2 样例图查询及独立 SDM 装配 | app01 激活制品，query01 固定版本并向 SDM 提交授权查询 |

### 3.1 基础拓扑 · 政务云 ARM 无容器目标

以下按八个逻辑角色说明应用与存储职责，数据库和对象存储优先使用目录内服务，不等于申请八台小规格虚拟机或八台物理机。应用角色分配到目录裸金属的台数与故障域另行冻结；HGDB HA 的主备由所选服务负责。SDM 服务、业务源及内网模型服务按客户已有能力接入。

```mermaid
flowchart TB
    U[政务用户 / 内网 Agent] -->|HTTPS 443| E[edge01\nWeb 静态站点 / 反向代理]
    IDP[客户统一 OIDC 平台] -.->|签发令牌 / JWKS| U
    E -->|内网 TLS| A[app01\nAPI / Scan / Model / 发布控制]
    E -->|内网 TLS / MCP| Q[query01<br/>MCP 与 Tier 2 SQL Serve]
    A -->|DynamoDB 兼容 API| D[db01\n单活动 ExtendDB + HGDB 主库]
    Q -->|授权 API / HGDB 只读连接| D
    D -->|厂商主备复制| S[db02\nHGDB 备库 / ExtendDB 停用备用]
    A -->|登记候选与切换有效版本| D
    Q -->|各进程内部调用| R[只读 RDFLib Dataset<br/>按域和版本缓存]
    A -->|HTTPS 向量写入| V[search01\nOpenSearch]
    Q -.->|所启用策略需要时只读| V
    A -->|写入 TTL、映射和 manifest| O[object01<br/>不可变制品]
    Q -->|读取并校验版本制品| O
    M[客户内网生成 / 嵌入服务] <-->|受控模型 API| A
    M <-->|启用的自然语言策略| Q
    A -.->|经批准的扫描连接| BIZ[现有业务源]
    Q -->|授权计划| BACK[SDM 正式 SQL API]
    D --> BK[ops01\n备份 / 监测 / 运维]
    S --> BK
    BACK --> BIZ
    V --> BK
    O --> BK
    A --> BK
    Q --> BK
```

箭头表示逻辑访问，不表示统一使用一套账号。`query01` 不具备模型部署、RDF 写入或授权修改权限。HGDB 只读查询也连接当前主库的受控服务地址，避免主备复制延迟影响撤权和有效版本核验。每次请求只绑定一个有效版本，不能在同一请求内混用旧指针和新制品。

### 3.2 历史逻辑角色容量预算（非采购配置）

| 逻辑角色 | 数量 | CPU 预算（核） | 内存预算 GB | 系统盘预算 GB | 数据盘预算 GB | 日志盘预算 GB | 组件与用途 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| edge01 | 1 | 4 | 8 | 80 | 0 | 100 | Web 静态站点、HTTPS 反向代理、MCP 流式连接转发 |
| app01 | 1 | 8 | 32 | 100 | 200 SSD | 100 | API、扫描、评审、Model、制品校验、发布控制、初始化与迁移 |
| query01 | 1 | 8 | 32 | 100 | 200 SSD | 100 | MCP、Tier 2 SQL Serve、各进程内的 RDFLib 只读快照、制品缓存 |
| db01 / db02 | 2 | 8 | 32 | 100 | 600 SSD | 100 | HGDB 主备；ExtendDB 每 catalog 仅一个活动服务实例 |
| search01 | 1 | 8 | 32 | 100 | 500 SSD | 100 | OpenSearch 向量索引，初始单节点 |
| object01 | 1 | 4 | 16 | 100 | 1,000 | 100 | 目录对象存储角色；S3 兼容与权限待目标服务验证 |
| ops01 | 1 | 4 | 8 | 100 | 4,000 | 200 | 数据备份、配置备份、指标与告警；向客户集中审计平台转发日志 |
| **基础合计** | **8** | **52** | **192** | **780** | **7,100** | **900** | **逻辑磁盘共 8,780 GB，约 8.78 TB** |

app01 与 query01 是独立进程/权限角色；跨物理机分离须先完成受信装配。db01/db02 表示 HA 数据库职责，object01 表示目录对象存储服务，不能再次各申购一台同名应用主机。ops01 使用获准的备份目标，query01 的缓存可丢弃重建。表内合计只作历史容量参考，不是当前物理资源和计费合计。

本次不使用目录第 1 页的 4–11 项虚拟机服务。裸金属参考第 2–3 页 16–19 项鲲鹏/飞腾整机；OS 参考第 14 页 102/103 项，数据库优先第 9 页 73–75 项本国化商业 HA，存储参考第 6–7 页 48–52 项。托管数据库已含资源、许可与自部署备选不得重复计费。第 12 页 91 项及第 13 页 96 项开源数据库支持标注 X86，不能直接覆盖 ARM 自建组件。按[目录映射](../../deploy/government-cloud/service-catalog.md)确认实际服务与缺口，不按本表的 4/8 核逻辑预算切出虚拟主机。

### 3.3 内存、连接与容量初始限制

- app01：Model 初始进程组内存预算 12 GB，API 与各适配器 6 GB，扫描／评审 4 GB，剩余供系统及突发任务；先限制归纳与部署并发，按实测调整。
- query01 在 32 GB 内给 MCP 与 SQL Serve 的非本体负载合计 12 GB、RDFLib 数据集及派生索引合计 8 GB、系统与文件缓存 8 GB、峰值余量 4 GB。先各开一个工作进程。峰值按各进程的活跃域快照、切换时新旧两版、解析临时对象和并发查询工作集叠加测量。200 GB 数据盘缓存按摘要去重，优先清理无引用旧版。
- db01／db02：`shared_buffers` 可从 8 GB 起评估；限制应用总连接不超过 100，按实测调整工作内存，禁止对所有连接设置过大的 `work_mem`。最终参数由 HGDB 原厂按版本配置。
- search01：初始堆 8 GB，至少另留 8 GB 给堆外向量索引和系统；k-NN 引擎、嵌入维度、索引副本配置随容量验证冻结。单节点索引不设置无法分配的副本，扩到多节点后再启用副本。
- 第 2 节的 1,000 万四元组为归档规模假设。按需加载活动域，限制缓存总量，保留在途请求持有的快照。以最大域和 5 并发实测冷启动、热查询 p95、峰值 RSS 和切版耗时。超出预算时先降低并行预热量、减少进程副本，再评估扩容或第 3.6 节备选。
- 磁盘占用达到 70% 启动扩容评估，达到 80% 前完成扩容；OpenSearch 自身水位另按版本配置。业务规模超过上述假设时重新压测，不机械按用户数线性外推。

### 3.4 条件新增节点

| 条件 | 新增资源 | 前置条件 |
| --- | --- | --- |
| 启用独立 RDF 服务 | 新增 rdf01，8 核／32 GB，系统 100 GB、数据 400 GB SSD、日志 100 GB | 历史增量仅作容量参考；产品须先完成目录映射与批准，再按裸金属和服务实际资源重算 |
| 客户没有可用统一 OIDC，要求自托管身份 | identity01，4 核／16 GB，系统 100 GB、数据 100 GB、日志 100 GB | Keycloak + HGDB 初始化与升级兼容验收 |
| 启用现有 Neo4j Cypher 路径且客户允许 Neo4j | graph01，8 核／32 GB，系统 100 GB、数据 500 GB SSD、日志 100 GB | 适合只读角色的版本与许可、图导入和激活；不是国产 RDF 的替代用途 |
| 启用 SDM SQL | 优先复用 query01，超出预算再加 sql01，8 核／32 GB、系统 100 GB、数据 200 GB SSD、日志 100 GB | 正式 SQL 地址、身份、模型版本和行列策略通过验收；独立进程配置 |
| 现场完成原生构建／持续集成 | build01，8 核／32 GB、系统 100 GB、工作盘 500 GB、日志 100 GB | 目标 Linux ARM64 与离线依赖仓，隔离生产网络与账号；也可复用现有 ARM 构建资源 |

自建 GPU／NPU 模型推理集群不包含在上述增量中。国产 RDF 的 SPARQL 接口不能直接替代 Neo4j Bolt／Cypher 业务图；若客户也要求国产化业务图，需独立设计与验收执行器。

### 3.5 故障恢复与可用性升级

HGDB 主备只解决关系库故障。使用厂商支持的选主、仲裁与隔离机制，仲裁进程可在 ops01 预留，但是否允许该拓扑由原厂确认。HGDB 切换后，先完成旧 ExtendDB 实例隔离，再启动新活动实例；禁止两个 ExtendDB 服务同时访问同一 catalog。

基础版的 edge01、app01、query01、search01、object01、ops01 均有单节点故障影响。systemd 只能重启进程，不能替代主机故障切换。需要整体高可用时按以下增量另行配置：

| 目标 | 增量与限制 |
| --- | --- |
| 网关与应用恢复 | 新增 edge02 4 核／8 GB、app02 与 query02 各 8 核／32 GB；配置按主机分别同步，app 使用带隔离的单活动模式。查询多活动需另验缓存、撤权、版本读取和会话语义 |
| 本体运行时恢复 | query02 按 HGDB 有效记录重建快照并核验摘要。仅独立 RDF 备选按恢复目标另配 rdf02，禁止多个进程共用同一 TDB2 目录 |
| 搜索服务高可用 | 新增 search02、search03，各 8 核／32 GB、同等磁盘，形成三节点并验收选主与索引副本 |
| 制品高可用 | 优先用已具备 SLA 的 S3 兼容服务；自建时按选定产品的元数据仲裁、数据副本拓扑重新配置，不能只复制启动命令 |
| 备份设施恢复 | 备份目录另复制到客户独立备份平台或第二故障域，并演练 ops01 丢失后的恢复 |

建议将单活动应用恢复 30 分钟、数据恢复点 15 分钟作为设计目标讨论，并用实测确认；这不是已满足的 RTO／RPO。关系库、索引、对象存储跨系统无统一事务，不能只依据主备复制就承诺端到端零数据丢失。

### 3.6 首选方案与两种备选的决策条件

| 方案 | 选用条件 | 改造成本与运行风险 |
| --- | --- | --- |
| **首选 RDFLib + TTL + 瀚高版本控制** | 本体低频整版发布，线上仅查询定义，SDM 读取业务数据 | 中。改造发布、发现和 SQL 上下文。省去独立 RDF 服务，主要验证多进程内存、首次解析、跨版本一致性 |
| 备选一 Fuseki/TDB2 | 需要在线图更新、独立 SPARQL 端点，或内存快照超出容量和延迟目标，且客户允许使用该持久化产品 | 既有适配器复用较多。增加 JVM、数据目录、权限、备份和故障恢复运维 |
| 备选二 国产 RDF | 客户要求独立国产 RDF 产品，或前两种方案无法满足项目要求 | 产品适配与迁移成本较高。须通过第 6 节的命名图、事务及 ARM 介质验证。gStore 1.4 目前限于单图联调 |

**政务云目录与软件准入条件**

- 首选方案将 Python、RDFLib 及解析依赖列入软件清单，说明其用途是进程内解析与查询。客户确认该用途的组件分类、开源许可与来源要求、离线供应和补丁责任，以及 HGDB、对象存储和 ARM 操作系统的准入范围。
- 若启用独立持久 RDF 服务，先补齐目录服务映射、准入及采购验收要求，不能直接从企业开源部署沿用。服务目录第 12 页第 91 项和第 13 页第 96 项的开源数据库技术支持标注 X86，ARM 自建服务需单独确认。国产产品也需核实具体版本、介质与运维支持。

#### 首选运行时的两个读取入口

```mermaid
flowchart LR
    Agent[Agent] -->|NLU / describe_schema| Discover[MCP 本体发现授权]
    Agent -->|query| Query[查询授权与 SDM 模型就绪核验]
    Discover --> DM[MCP 进程内只读快照]
    Query --> DS[SQL Serve 进程内只读快照]
    HG[HGDB 有效版本与绑定] --> DM
    HG --> DS
    Cache[已校验 TTL 与映射] --> DM
    Cache --> DS
    DM -->|类、属性和关系| Agent
    DS --> Context[授权范围内的本体与映射上下文]
    Context --> SQL[SQL 生成与策略校验]
    SQL --> API[SDM 正式 SQL API]
```

**共享读取逻辑。** 在 `libs/model-runtime` 提取拟新增的 `OntologyReader`。加载器逐份调用 `parse_single_graph`，使用发布时的基准 IRI 解析相对引用，按清单的图 IRI 分别放入 `Dataset(default_union=False)`。按域隔离，默认图为空，命名图清单与发布记录必须一致。进程启动时串行预热查询模板，每个快照只向调用方提供受限的读取方法。缓存已解析的类、属性和关系，按请求授权裁剪。对现有 Jena 查询中的命名图、语言标签、空白节点和类型做结果对照。

**场景一，Agent 在 NLU 中调用 MCP。** 原生 `describe_schema` 经过 `backend_dispatch` 的发现路由，保留令牌、Namespace 范围、`viewOntology` 判权和审计。当前 `local_discovery.resolve_schema` 要求 `read_endpoint`，扩展装配还读取 Jena 凭据。新增文件读取分支，在判权后按第 5.3 节解析活动制品，复用 Schema 投影、`classFilter`、`includeProperties`、`maxResults` 和 `ontologyVersion`。Agent 获得类、说明及由属性表达的关系，发现过程只读本体。禁止将任意文件路径或 SPARQL 作为工具入参。

**场景二，Tier 2 构建查询上下文。** 采用 `query(mode=standard, tierOverride=2, strategy=nl_to_sql)`。通过查询授权和就绪检查后，SQL Serve 根据当前域、数据源与已批准的 SDM 模型绑定取得快照。现有 `sql_serve.py` 构造策略时传入 `graph_client=None`。拟在检索候选表后、SQL 生成前注入只读上下文，按类 IRI 关联定义、关系和映射，仅保留绑定模型允许的表列及连接条件。向量召回需匹配发布摘要，无法匹配时拒绝依赖该索引的查询。生成与纠错共用同一快照。执行前复核授权及绑定，漂移或 SDM 不可用时停止。SQL 防火墙、行列策略和 SDM 正式执行链继续生效，发现权限与业务查询权限各自判定。

**现有验证范围。** Mac 上使用 RDFLib 7.6.0 将 `ontology_sample.ttl` 与 `ontology_sec10q_nvidia.ttl` 加载为两个命名图，分别得到 27、70 条三元组。用内存传输执行现有 Jena 适配器的 Schema 查询，分别提取 3、8 个类，枚举得到两个图且默认图为空。完整 MCP、Tier 2、HGDB 并发激活及目标 ARM 压测待实施。

#### 备选一的部署差异

仅启用独立 RDF 服务时，按第 3.4 节增加 rdf01。app01 上的写适配器监听回环 8182，query01 的只读转发入口监听回环 3031／3032。通过内网 TLS 8443 路由到 rdf01 上的 model、s2-a、s2-b。各 Fuseki 实例使用获准的 ARM64 JDK、独立 systemd 单元、账号、TDB2 目录和日志。三实例共用 32 GB 预算，给系统和文件缓存预留 12–16 GB。复测 GSP、命名图隔离、发布原子性、只读封存、A→B→A 及独立恢复。备选二沿用应用侧契约，使用第 6 节的产品适配器。两种备选均采用 ARM 离线原生安装。

## 4. 进程、端口与访问边界

### 4.1 app01 原生进程

以下复用现有 Python 入口，每个入口设置独立 systemd unit、服务账号／权限和健康检查。父目标为 `coa-write.target`（拟新增）。

| 服务 | 当前参考入口 | 目标监听与说明 |
| --- | --- | --- |
| API | `deploy/macos/vs-onto-engine-local/api_entry.py` | `127.0.0.1:8337`；主机 TLS 前置入口只接受 edge01 |
| SSM 兼容操作 | 上述 API 进程的内置兼容端点 | `127.0.0.1:8338`，不独立启两个同端口进程 |
| 凭据 | `secrets_endpoint.py` | `127.0.0.1:8339`，只读受限凭据文件／密钥引用 |
| 资产、目录 | `datazone_endpoint.py`、`data_catalog_endpoint.py` | `127.0.0.1:8340/8341` |
| 评审队列与 worker | `sqs_endpoint.py`、`bulk_review_worker.py` | 队列 `127.0.0.1:8342`；目标持久队列存于 HGDB |
| 扫描 worker | `scan_worker.py` | 无对外 HTTP；任务表条件认领 |
| 本体引擎 | `uvicorn coa_ontology.main:app` | `127.0.0.1:8001`；是否使用 prefix bootstrap 按现有功能开关 |
| 本体制品发布工具 | 新增管理命令，复用发布制品生成逻辑 | 复用 HGDB、对象存储及索引连接，首选方案关闭 8182 写适配器 |
| 模型调用适配器 | 新增真实嵌入／生成适配 | `127.0.0.1:8183`，复用实际需要的调用契约 |
| 部署事件、消费者 | `eventbridge_endpoint.py`、`vkg_consumer.py` | `127.0.0.1:8334/8335`；没有真实消费者时显式关闭相关能力，不伪报加载完成 |

VKG 若启用，默认先部署在 app01 的独立服务组；一域一实例，每域独立工作目录和端口。当前原生 VKG 与 S2 Cypher 发布是两套版本装配，不能自动互相激活。SDM SQL 不因部署 VKG 而自动可用。

### 4.2 query01 原生进程

原生 MCP 经 edge01 暴露 `/mcp`，query01 使用受控 TLS 前置代理转发至 MCP，SQL Serve 使用独立 systemd 服务和回环入口。按 `SCL_MCPX_*` 扩展装配注册发现与显式 SQL 查询路由，分别注入只读制品读取器。只有 MCP 工具处理外部请求。

两个进程各自初始化 RDFLib，使用同一份受控制品缓存。首选方案无需 3031／3032、3035 或 SPARQL HTTP 服务。ARM 离线包锁定 Python、RDFLib 和解析依赖版本，验证解析器首次初始化、并发读取、服务重启和低内存行为。仅接受发布清单中已校验的 Turtle 字节和服务端固定查询模板。

query01 使用 HGDB 只读账号。制品下载到临时目录，核验后按摘要原子改名。进程只在完整解析后公开快照，运行账号无制品发布与激活权限。

### 4.3 跨主机端口

下面是拟定逻辑端口；备选 RDF 管理／复制端口、HGDB 复制及仲裁端口在产品定版后加入白名单，不能凭通用端口表直接放开。

| 源 → 目标 | 端口 | 访问控制 |
| --- | --- | --- |
| 用户／Agent → edge01 | TCP 443 | 统一身份；MCP 流式转发不缓冲，超时按实际协议配置 |
| edge01 → app01／query01 主机前置入口 | TCP 8443／9443 | 内网 TLS，源白名单；后端仍验证令牌，代理不代替授权 |
| app01／query01 → db 活动服务地址 | TCP 18443（ExtendDB 生产候选端口） | SigV4 + TLS，实际端口随冻结版本确认；不同读写服务身份 |
| app01／query01 → HGDB 主库服务地址 | TCP 5432（拟定） | TLS；分库、分 schema、分账号；本体读取账号只读，队列写端专用账号 |
| app01／query01 → rdf01（仅备选） | TCP 8443 | 固定数据集及 TLS，区分发布写身份与查询只读身份 |
| app01／query01 → search01 TLS 入口 | TCP 443 | 443 前置到本机 9200，启用后端认证；签名模式见改造 M07 |
| app01／query01 → object01 | TCP 443 | S3 签名、分桶／前缀权限；预签名上传另允许获准浏览器来源 |
| app01／query01 → 统一身份／模型服务 | TCP 443 | 固定目标、CA 验证、模型调用预算；不允许随请求改变地址 |
| 应用 → 外部业务源／查询后端 | 按源独立批准 | 只读扫描与查询分开授权，不部署样例业务库替代真实源 |
| 生产节点 → ops01／客户日志平台 | 按采集器固定端口 | 仅指标与脱敏审计，凭据与原始令牌不入日志 |

外部入口只提供用户需要的 Web、API、MCP。数据库管理、备选 RDF 管理、`/reload`、兼容凭据端点与发布内部操作仅允许运维或主机内访问。保留 AWS SDK 作为协议客户端时固定兼容端点、关闭实例凭据探测，并在网络层阻止回退到外部托管地址。

## 5. 瀚高存储设计与适配

### 5.1 HGDB 逻辑分区

| 逻辑库／schema（拟定） | 数据 | 访问方式 |
| --- | --- | --- |
| `coa_extend` | ExtendDB 自有 catalog、表、索引与全部 COA DynamoDB 兼容状态 | 只由 ExtendDB 管理，不从业务进程绕过协议改底表 |
| `coa_control` | 域、不可变发布清单、有效版本、激活序号、映射摘要、SDM 绑定与审计。S2 图证据按需保留 | 管理端条件更新，查询端只读当前主库 |
| `coa_queue` | 评审消息、可见性租约、重试次数、死信、部署事件投递状态 | 专用队列／投递服务事务访问 |
| `coa_identity`，条件启用 | 自托管身份服务数据 | 专用身份账号，先通过所选版本兼容验收 |

保留 COA 原有 DynamoDB 客户端调用，通过 ExtendDB 访问 HGDB。HGDB 兼容 PostgreSQL 协议不等于已兼容 ExtendDB：先核对目标 ExtendDB 精确版本的迁移 DDL、JSONB、扩展、系统目录、事务隔离、索引和连接池行为。上游要求的 PostgreSQL 最低版本不能直接换算为 HGDB 的产品版本；目标后端需要的扩展也必须核实。若不能兼容，停止该组合的交付，单独评审 ExtendDB 后端适配或关系存储适配，不能静默退回社区 PostgreSQL。

目前 [bootstrap.py](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/bootstrap.py) 初始化九类业务表及 GSI／TTL，可作为数据语义参考，但需剥离部署标记与样例安装身份，制作独立幂等初始化工具。升级不得重新授予已撤销权限。

### 5.2 SQLite 控制状态迁移

`LocalControl`、`graph_binding` 目前直接调用 SQLite；MCP 和查询 ModelReader 也直接按路径打开控制库。目标增加窄接口与 HGDB 实现，分别覆盖读取快照、发布登记、期望序号更新、图绑定激活和审计。保留现有 SQLite 实现用于既有工作流，生产入口显式注入 HGDB 实现；原生默认启动不新增环境分支。

迁移步骤为：停写并排空任务 → 导出一致 SQLite 快照与发布制品 → 导入 HGDB → 核对记录数、引用、摘要、部署序号和图代次 → 用只读身份核验 → 切换入口。HGDB 开始写入后不能直接恢复旧 SQLite；回退必须处理增量并重新核验。导入旧记录时重新生成并校验文件清单，旧端点信息仅供追溯。历史 S2 图绑定按需独立核验。

### 5.3 本体制品与版本切换

以下为拟增逻辑记录，可映射至已有控制表。每个命名空间的有效指针是两个读取入口的共同依据。

| 记录 | 关键字段及约束 |
| --- | --- |
| 发布清单 | `namespace_id, release_id` 唯一，记录域、制品 URI、manifest 摘要、校验状态。manifest 逐项登记 ontology ID、图 IRI、解析基准 IRI、TTL 相对路径与摘要、映射版本及摘要 |
| 有效版本 | 按命名空间唯一，保存 release ID 与单调递增的 deployment sequence。Tier 2 绑定另记录获准的 SDM 模型标识、版本和匹配的发布摘要 |
| 激活历史 | 操作 ID 唯一，记录前后版本、序号、操作人和结果，供幂等重试、回退与审计 |

1. app01 接收审核后的 TTL 和映射，按域生成不可变目录，逐图解析，核对图归属、重复 IRI、引用及映射。先上传文件再写 manifest，登记候选。依赖向量检索时提前构建对应版本的索引并验证可见性。
2. 在查询进程预热候选并确认摘要。HGDB 在同一事务中按预期序号更新指针并写入激活历史。并发冲突时重新读取，提交结果未知时按操作 ID 核对。未激活制品对查询不可见。
3. 每次工具调用独立判权并读取有效记录。单次请求固定域、版本、序号和摘要，缓存按域、版本及摘要隔离。回退通过重新激活已校验历史版并增加序号完成。在途请求释放后才可回收旧快照。两次调用之间发生切换时，Tier 2 按当前绑定重建上下文，版本冲突时要求重新发现。
4. 备份 HGDB 与其引用的全部制品。恢复后逐项校验，缺文件、摘要错误、版本停用或授权不可用时拒绝相应请求。仅 SDM 绑定失效时阻断业务查询，允许有权用户独立发现有效本体。

## 6. 国产 RDF 备选适配设计

### 6.1 选型门槛

国产 RDF 备选优先验证 gStore 体系企业产品。供应商需提供准确的 CPU／操作系统／版本支持矩阵、离线原生安装介质、许可与运维说明。公开的 SPARQL 或事务宣传不作为本项目接口与一致性验收证明。缺少下列关键能力时不定版，改评其他国产原生 RDF 产品。

| 能力 | 本项目检查内容 | 不通过的影响 |
| --- | --- | --- |
| RDF 数据集与命名图 | `GRAPH <iri>`、`GRAPH ?g`、同三元组跨图保留、默认图隔离 | 无法复用域隔离和有效本体读取 |
| 查询语法 | 执行当前源码实际产生的 SELECT／ASK、FILTER、OPTIONAL、聚合等查询清单 | 不接受只验证单条 SELECT 就宣称兼容 SPARQL 1.1 |
| 图装载与导出 | Turtle／目标格式转换后保留 IRI、空白节点作用域、字面量类型、语言标签 | 数据迁移与快照摘要／语义不可靠 |
| 更新事务 | 候选装载、更新／删除、提交回滚和并发读隔离 | 无法保证发布切换过程中只读到完整旧图或新图 |
| 只读封存与权限 | 正式查询身份无法写入、管理；封存后部署身份写入也受控 | 查询安全证明或版本不变性不成立 |
| 运维 | 重启持久化、备份、恢复、连接故障与超时取消 | 不满足基础运行与恢复要求 |

### 6.2 适配层与版本边界

新增 `DomesticRdfBackend`（拟定内部接口）与产品实现，负责 `select`、`ask`、整图装载／导出、图清单、事务更新、封存与恢复。Model 写端通过兼容门面接收原有 Neptune SPARQL／GSP 请求；S2 读端通过只读门面提供现有 `/coa/query` 路径。产品不支持某操作时明确失败，禁止返回空结果掩盖能力缺失。

RDF 内按用途分隔 `model`、`s2-a`、`s2-b` 数据集；每个数据集继续保留 Namespace／发布的命名图 IRI。A/B 是发布槽，底层可为独立数据库或产品支持的隔离数据集，不能仅靠名称前缀承担授权。

Model 当前在线图替换依赖一组更新的原子行为；新后端需用其事务 API 实现等价效果。不能复制现有 `neptune_adapter.py` 的 TDB2 专用 `MOVE` 改写，也不能认为一次 HTTP 请求必然等于一次事务。若采用版本图加指针的新发布设计，必须单独改造读端固定版本、并发切换与恢复协议并验收，不作为未经实现的自动替代方案。

S2 路径维持“完整候选装载 → 语义核验 → 封存读回 → 按期望序号更新有效指针”。每个查询使用固定版本读端点与 HGDB 中同一份激活证据。域、发布、manifest、图代次任何不一致都在读取业务行之前拒绝。

### 6.3 数据迁移

由旧 RDF 数据库导出带命名图边界的数据及图清单，保留原版本制品与 manifest；不迁移 TDB2 数据目录。导入目标后比较每图三元组数、查询结果、类型／语言标签及跨图边界。空白节点重编号可能造成序列化摘要变化，需使用既有制品原文验证原摘要，并用规范化／图同构检查验证导入语义；不得重算原发布摘要后伪称同一个发布。新读端点或证明内容变化时重新签发／生成受控激活证据。

### 6.4 gStore 1.4 开源版开发联调拓扑

只在开发 Mac 上启动独立的 Linux ARM64 容器。先用合成数据直连 gServer，第二步开发门面并回放 COA 请求，最后在客户指定 ARM 与国产 OS 上用原生安装包重跑。前两步不依赖瀚高、ExtendDB 或整套自托管服务。完整发布回归再接入独立的控制面测试数据。

```mermaid
flowchart LR
  subgraph Mac["Mac 本机 · 回环地址"]
    Probe["curl / 测试脚本"] --> API
    Model["Model 测试进程"] --> W["拟新增写门面 18182"]
    S2["S2 测试进程"] --> R["拟新增只读门面 13031 / 13032"]
    W --> G["拟新增 GStoreBackend"]
    R --> G
    G --> API["127.0.0.1:19000"]
    subgraph VM["Docker Desktop · linux/arm64"]
      API --> GS["gServer 1.4 · 9000"]
      GS --> DB["独立库 coamodel / coas2a / coas2b"]
      DB --> V["专用卷 coa-gstore14-arm64"]
    end
    Replay["同一批脱敏用例"] --> F["现有 Fuseki 对照组 3035 / 3031 / 3032"]
    Replay --> W
    Replay --> R
  end
```

三库共享进程仅用于节约本机资源。单独使用 `coaprobe` 做冒烟测试。门面端口均为建议值，不改现有自托管端口和活动槽。启用国产 RDF 备选时按第 3.4 节增配节点并原生安装，不引入 Docker，也不按本机单实例估算生产可用性。

| 开发资源 | 起始配置 | 使用边界 |
|---|---|---|
| Apple Silicon Mac × 1 | 建议 16 GiB 内存起，预留 20 GiB 可用磁盘 | Docker Desktop 建议分配 4 核、8 GiB，先单跑冒烟测试 |
| gServer × 1 | 上限 2 CPU、4 GiB，卷预留 10 GiB | 三库合计，先用小样本，卷空间为预算，未设置硬配额 |
| 本机门面 × 1 | 预算 1 核、1 GiB，三个监听端口 | Python 进程按用途路由，开发第二步启用 |
| 对照服务 | 复用原配置 | 内存不足时分批跑，保留同一输入与结果文件。用 `docker stats --no-stream` 记录峰值采样，另记卷增长与查询耗时 |

### 6.5 COA 与 gServer 的适配边界

| 调用方 | 拟改造方式 | 失败处理 |
|---|---|---|
| Model / Neptune | 仅测试进程把 `NDB_ENDPOINT` 指向写门面。解析 `POST /sparql` 的 query、update 和 `/sparql/gsp/?graph=…` 的图操作，固定访问 coamodel | 图操作逐项验证后开放。禁止把整库清空当作删除单图 |
| Jena Transport 与 online_check | 分别验证原始 SPARQL 请求体与表单 query。S2 两个 `/coa/query` 端点固定映射 coas2a、coas2b。装载进程单独处理 `/coa/data` 和 `/coa/get`，重新登记测试端点并激活 | 查询账号与装载账号分开。读口拒绝更新、管理操作及任意库名参数 |
| GStoreBackend | 封装 JSON 的 build、load、query、checkpoint，映射 SELECT bindings、ASK 布尔值与 RDF 类型。异步任务等到终态再读回 | 同时检查 HTTP、StatusCode 和结果结构。超时后先核对提交状态，禁止盲重试写请求 |
| 命名图与事务 | 先测 GRAPH、图枚举、跨图查询和原子替换，再做 GSP。三库划分只隔离用途，库内仍要保留每张图的 IRI | 任一核心语义不成立即停止等价替换，保留单图联调用途。分库模拟命名图需另行设计跨库查询与原子性 |

### 6.6 Mac Docker 复现与实测结果

**本机结论**　gStore 1.4 开源版可用于国产 RDF 备选的单图联调和接口差异测试。当前镜像的命名图写后读失败，阻断直接替换 Fuseki/TDB2。以现有 Fuseki 作为语义对照，国产生产候选独立验证。

以下在 Apple Silicon Mac 的 zsh 运行。仅限隔离开发机使用初始账号与合成数据。镜像将整个 `/gstore` 声明为卷，含程序和数据，换版本请另建卷。

**首次创建**　已有容器时跳过，停机后用 `docker start coa-gstore14` 恢复。

```sh
docker run -d --name coa-gstore14 --platform linux/arm64 \
  --cpus 2 --memory 4g -p 127.0.0.1:19000:9000 \
  -v coa-gstore14-arm64:/gstore pkumodlab/gstore-docker:1.4-arm64@sha256:1d4d755c9ca39804459272e357e54af36444abf190ced20c039bde087c45b2e4
```

**每个新终端**　定义请求函数，等 check 返回 StatusCode 0 再继续。启动期间可能短暂出现空响应。实测使用 `/api`，访问 `/ghttp/api` 返回业务码 15。

```sh
coa_gstore_api() {
  curl --noproxy 127.0.0.1 -fsS --max-time 30 http://127.0.0.1:19000/api \
    -H 'Content-Type: application/json' -d "$1"
  printf '\n'
}
coa_gstore_api '{"operation":"check"}'
```

**仅新卷初始化一次**　build 读取容器内文件，期望 success_num 为 1、failed_num 为 0。

```sh
docker exec coa-gstore14 sh -c 'echo "<urn:s> <urn:p> <urn:o> ." > /gstore/data/coa.nt'
coa_gstore_api '{"operation":"build","username":"root","password":"123456","db_name":"coaprobe","db_path":"/gstore/data/coa.nt"}'
```

**加载与查询**　已加载时跳过 load。实测 SELECT 返回一行。两次 ASK 均返回一行，须将 `results.bindings[0]._askResult.value` 的字符串 true 或 false 转为标准 boolean 字段，不能按行数判断。

```sh
coa_gstore_api '{"operation":"load","username":"root","password":"123456","db_name":"coaprobe"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"SELECT * WHERE { ?s ?p ?o }"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"ASK WHERE { <urn:s> <urn:p> <urn:o> }"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"ASK WHERE { <urn:s> <urn:p> <urn:missing> }"}'
```

**命名图阻断用例**　仅在 coaprobe 执行。插入返回 StatusCode 0、AnsNum 1，两条 GRAPH 查询均返回 0 行，普通 SELECT 返回 2 行，含 urn:x。即便默认图为并集，指定图仍应能读回 urn:x。

```sh
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"INSERT DATA { GRAPH <urn:g1> { <urn:x> <urn:p> <urn:o> . } }"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"SELECT * WHERE { GRAPH <urn:g1> { ?s ?p ?o } }"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"SELECT * WHERE { GRAPH ?g { ?s ?p ?o } }"}'
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"SELECT * WHERE { ?s ?p ?o }"}'
```

**恢复样本并验证重启**　按上述实测行为删除探针数据，确认 checkpoint 成功后重启。重复 check、load 与普通 SELECT，实测恢复为原始一行。用 `docker stop coa-gstore14` 停机保留卷。

```sh
coa_gstore_api '{"operation":"query","username":"root","password":"123456","db_name":"coaprobe","format":"json","sparql":"DELETE DATA { <urn:x> <urn:p> <urn:o> . }"}'
coa_gstore_api '{"operation":"checkpoint","username":"root","password":"123456","db_name":"coaprobe"}'
docker restart coa-gstore14
```

### 6.7 分阶段验证清单

勾选仅表示指定环境已取得证据。每次保留镜像摘要或原生包校验值、CPU／OS、样本版本、脱敏请求与响应、期望与实测、耗时及资源采样。

- [x] D1 本机容器以 ARM64 启动，宿主机仅发布回环端口，健康检查成功。建库、加载后 SELECT 返回预期三元组。
- [x] D2 删除探针数据后 checkpoint，正常重启并 load，确认原始样本保留。
- [ ] D2b 补测异常中断恢复、错误口令、库不存在及超时。
- [ ] D3 **已阻断**。第 6.6 节单个命名图写后读失败。修复后用两张图存同一三元组及各自独有数据，验证 `GRAPH <iri>`、`GRAPH ?g`、默认图、跨图 JOIN。删除一图后另一图不变。语法报错、忽略图名或串图均判失败。
- [ ] D4 回放 Model、Jena、online_check 实际语料。对比 Fuseki 的 SELECT 多重集、ASK 真值、排序分页、语言与类型、空白节点同构、GSP 覆盖及不存在图的响应。
- [ ] D5 并发读期间交替发布两个完整版本，注入写入失败与断连，读者只能看到完整旧版或新版。验证回滚和重试不会重复写。
- [ ] D6 S2 在独立状态下执行 A→B→A，核对 manifest、激活证据与查询结果。封存后写入被拒，查询身份无法更新、跨库或管理实例。
- [ ] P0 在目标国产 OS、ARM 原生包和瀚高控制面重跑功能用例，补测离线安装、systemd 重启、备份恢复、故障切换和目标负载，按第 6.1 节决定是否定版。

## 7. 当前代码改造清单

优先级：P0 为产品组合准入；P1 为基础交付必需；P2 为条件扩展／高可用。表中“新增”路径是拟定位置，当前不存在，也不是已实现承诺。实施前按仓库规范建立相应变更与验收记录；本架构文档本身不分配新的 VS 编号。

| 编号 | 优先级 | 当前位置／现状 | 改造与复用方式 | 完成证据 |
| --- | --- | --- | --- | --- |
| M01 | P0 | [构建流水线](../../.cloudbuild/build.yml) 固定 X86 和 docker build；[Serve 依赖](../../packages/context-manager/pyproject.toml) 含原生扩展 | 新增原生 ARM 构建任务，生成 Python wheels、静态前端、原生依赖仓、SBOM／校验清单；同步锁定 Engine 与扩展依赖，缺依赖时门禁失败 | 在目标 Linux ARM64 无容器离线安装，导入和推理器调用成功；不采用 `-mcpu=native` 生成仅构建机可执行的制品 |
| M02 | P0 | ExtendDB Dev/SQLite 联调，[存储清单](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/storage.yaml) | 评估生产 ExtendDB 的 HGDB 后端，核对迁移 SQL、事务、GSI、TTL、连接与 TLS；必要差异在后端或外围适配，不改全部 COA 业务表调用 | HGDB 上完成建表、并发条件认领、事务取消、强一致读取、锁接管、恢复；精确版本和原厂意见入档 |
| M03 | P0 | [TTL 解析](../../libs/model-runtime/src/coa_model_runtime/graphs.py)、[Jena 查询](../../libs/model-runtime/src/coa_model_runtime/jena.py)、[单文件读取参考](../../packages/context-manager/src/coa_serve/tier3/agentic/ontology/source.py) | 新增只读 Dataset 加载器及读取接口，抽取 Schema 投影，校验命名图集合，按版本缓存 | 双图含同一三元组时仍隔离，空默认图、跨图查询及类属性结果与基线一致 |
| M04 | P1 | [控制库](../../libs/model-runtime/src/coa_model_runtime/control.py)、[图绑定](../../libs/model-runtime/src/coa_model_runtime/graph_binding.py)、[LPG 绑定](../../libs/model-runtime/src/coa_model_runtime/lpg.py) 直接依赖 SQLite | 提取必要控制存储协议，新增 HGDB 实现和迁移工具；保留 LocalControl 的默认行为，新增实现由生产装配注入 | 期望序号并发更新只能一个成功；有效指针、证明和域权限语义相同；导入对账和回退演练 |
| M05 | P1 | [MCP 扩展装配](../../packages/mcp-server/src/coa_mcp/backend_extension.py)、[发现路由](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)、[发现实现](../../packages/mcp-server/src/coa_mcp/local_discovery.py) | 按后端注入 HGDB 和快照读取，文件模式移除 Jena 凭据与端点前置条件，保留工具契约和权限 | 真实 /mcp 发现与过滤，撤权、错域、制品缺失拒绝，业务读取次数为零 |
| M06 | P1 | [OIDC 配置](../../packages/mcp-server/src/coa_mcp/local_auth/oidc_config.py)、[授权端点](../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py) 只接受回环 HTTP | 新增生产身份与授权装配，固定 HTTPS issuer／JWKS／ExtendDB 白名单、验证 CA 和 audience／client；不放宽原有测试配置的安全边界 | 真实 OIDC，错误 issuer、JWKS、audience、client 被拒；授权库中断零业务读取。TLS 代理不得通过改 Host 破坏 SigV4 或跳过验签 |
| M07 | P1 | [OpenSearch 启动包装](../../deploy/macos/vs-onto-engine-local/os_compat/sitecustomize.py) 及关闭安全插件的联调配置 | 生产实现显式客户端工厂／窄传输适配；固定 HTTPS 443 和访问身份。原生客户端签名与后端认证需选一种已验证方案；可用受控验签网关映射身份，不能声称普通反向代理自动兼容 SigV4 | ARM k-NN 动态库加载、向量写入／检索、域过滤、凭据轮换；生产不用演示运行时补丁 |
| M08 | P1 | [SQS 兼容队列](../../deploy/macos/vs-onto-engine-local/sqs_endpoint.py) 内存存储；[评审 worker](../../deploy/macos/vs-onto-engine-local/bulk_review_worker.py) | 复用消息契约，新增 HGDB 队列存储；事务认领、持久可见性租约、旧 receipt 拒绝、幂等、重试及死信。持久时间使用统一时钟语义，不存 monotonic 时间戳 | 队列重启消息保留；worker 崩溃后租约恢复，重复投递不重复改变评审结果 |
| M09 | P1 | [事件入口](../../deploy/macos/vs-onto-engine-local/eventbridge_endpoint.py)、[消费者](../../deploy/macos/vs-onto-engine-local/vkg_consumer.py) | 新增持久投递记录、幂等与重试；保留每条错误和版本检查，不把投递受理当读端加载成功；限定监听和调用身份 | 断网补投、迟到事件、重复部署、A→B→A 版本核对；无消费者时不报告成功 |
| M10 | P1 | [初始化脚本](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/bootstrap.py) 与各 `.env` 模板 | 新增 `deploy/systemd-arm64/`（拟定），包含安装、初始化、迁移、预检、unit、target、TLS／配置模板、卸载保留数据；迁出样例账号／ARN／固定域，提供受控真实配置 | 空主机安装、重复安装、部分失败续跑、重启、自检、卸载保留数据；初始化不恢复撤销授权 |
| M11 | P1 | [Model 发布](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)、[制品读取](../../libs/model-runtime/src/coa_model_runtime/native_release.py)、[控制面](../../packages/local-control-plane/src/coa_local_control_plane/ontology_runtime.py) | 新增制品导入和激活命令。内网 Model 发布时改造 ontology_deploy、ontology_release 与重放路径，用完整 TTL 和映射导出、预热与条件激活替代 GSP、暂存图和 MOVE。审计依赖在线图的目录读取与索引构建 | 关闭 RDF 端点仍可导入、激活、回退。启用建模时须另验全流程，无隐式 Neptune 请求 |
| M12 | P1 | [SQL Serve](../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py)、[Tier 2 策略](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py)、[SQL 生成](../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/sql_generator.py) | 绑定就绪后注入同版语义上下文，合并召回结果与授权映射，纠错复用，执行前复核 | 记录域、发布摘要和模型版本。错版、错域、未授权、映射缺失时零业务执行 |
| M13 | P1 | [模型联调端点](../../deploy/macos/vs-onto-engine-local/embed_server.py) | 新增真实内网嵌入／生成模型适配，按调用链实际协议覆盖所需 invoke_model／converse 等行为，冻结维度、模型标识和超时 | 中文语义样本质量、返回结构、错误处理与维度匹配，模型失效不使用哈希向量兜底 |
| M14 | P2 | [VKG 入口](../../packages/vkg/entrypoint.sh)、[VKG 重载](../../deploy/macos/vs-onto-engine-local/vkg_runtime.py) 固定 `/app` 与子进程管理 | 增加安装根／状态目录配置，一域一实例；systemd 管理进程组，重载串行且核对实际版本；旧进程全部停止后启动新版本 | 原生 Linux ARM64 下真实 Ontop 翻译、重载、失败状态和旧 JVM 清理。内置 H2 只作 schema 翻译，若要求所有嵌入式引擎国产化需另行替换设计 |
| M15 | P2 | [扫描方言](../../packages/sources/src/coa_sources/database/connectors/dialects.py)、[PG 执行适配](../../packages/context-manager/src/coa_serve/clients/db_adapters/postgres.py) | 客户业务源若为 HGDB，验证目录 SQL、类型、TLS 和驱动；不足时新增独立 HGDB 方言／适配器并注册。PG 样例库不随基础部署安装 | 目标业务库发现、只读扫描及实际选用 SQL 路径验收；不把扫描成功解释为业务查询已开通 |
| M16 | P1 | [SDM 就绪检查](../../deploy/shared/sdm-connector/sdm_connector/readiness.py)、[执行器](../../deploy/shared/sdm-connector/sdm_connector/query_executor.py) | 核对本体映射与当前模型绑定，沿用正式 API 与行列策略 | 单模型明细、计数、分组对照基准。撤权、模型漂移和服务中断拒绝执行 |
| M17 | P1 | 当前日志／健康探针分散，备份依赖人工说明 | 新增统一预检、脱敏审计、备份与恢复工具；区分进程存活、依赖就绪、业务可用，监测磁盘、队列、复制延迟、发布失败 | 主机重建与匹配版本恢复演练，确认授权、有效本体、缓存摘要、索引、制品与业务图证据一致 |
| M18 | P2 | [Cypher ModelReader](../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)、[在线核验](../../packages/context-manager/src/coa_serve/tier2/cypher/online_check.py) | 仅启用历史 Cypher 路径时处理其端点证明与图代次。若改用文件，另设计等价声明与只读证明，禁止跳过核验 | 单独验收图绑定、旧版本拒绝、封存及跨域隔离 |

M11 涉及的类和调用方已经存在直接依赖，不能声称只添加一个外部代理就完成迁移。实现时应按实际操作提取最小协议，依赖从部署装配指向核心；不要求给所有现有类做无关重构。关闭新增装配后，既有启动方式和接口契约应仍可使用。

## 8. 原生安装与运维约定

### 8.1 安装目录与账号

```text
/opt/coa/releases/<release>/      应用 wheel 安装环境、静态前端、适配器
/opt/coa/current                 当前应用版本符号链接
/etc/coa/                       配置、证书、受限凭据引用
/var/lib/coa/control/            迁移输入与受控工具状态；生产控制数据在 HGDB
/var/lib/coa/artifacts/          按不可变发布缓存的制品
/var/lib/coa/work/               扫描／归纳临时文件，限额与清理
/var/log/coa/                   脱敏应用与审计日志
/etc/systemd/system/coa-*.service  原生服务单元
```

HGDB、备选 RDF、搜索、对象存储各用独立账号和数据目录。发布写身份、查询只读身份、队列写身份与数据库管理员分离；只有需要凭据的 unit 可读取相应文件。systemd 根据实际版本选择受限凭据加载或 root 管理的受限配置文件，不把密钥写到命令行和示例配置中。

应用账号不运行任意 `sudo systemctl`。VKG 重载由受控服务入口管理指定进程组；备份、证书更新、服务重启权限分别授权。原生包不能依赖容器入口脚本在运行时安装软件。

### 8.2 启动与恢复顺序

1. 检查 CPU、OS 小版本、glibc／libstdc++、系统时间、DNS、证书、存储挂载及磁盘空间，校验离线制品。
2. HGDB 主备就绪后执行一次受控 catalog／schema 初始化或版本迁移，再启动单活动 ExtendDB，核对实际读写行为。
3. 启动对象存储与搜索，检查制品读写权限、恢复点与索引版本。仅选择独立 RDF 备选时启动对应服务。
4. 启动 app01 凭据、目录、队列、制品发布工具所需依赖及模型适配，再启动已启用的 API、Engine 和 workers。
5. 校验 HGDB 活动记录与制品，首次部署时先登记候选，待查询进程预热成功再激活。
6. 启动 query01 上的 SQL Serve 与 MCP，完成预热和有效版本核验。分别检查发现与 SDM 查询就绪状态后由 edge01 放行。

`After=` 只描述 systemd 顺序。拟新增的 `ExecStartPre` 预检与业务 readiness 负责验证依赖是否可用；运行期依赖失效按失败语义拒绝请求，不能持续用旧授权／旧模型回答。

### 8.3 备份与升级

- HGDB 使用原厂支持的全量及日志备份，仅独立 RDF 备选另做产品一致性备份，制品保留不可变历史版本，索引使用快照或经验证的重建流程。未停止／冻结写入时不能直接复制数据库文件目录作为一致备份。
- 初始建议每周一次全量、每日增量／差异，关系库日志归档间隔不高于 15 分钟（若所选版本支持），保留 4 周；4 TB 备份盘按第 2 节的实际数据假设起配，包含索引快照与压缩开销后每周核算，不能按 7.1 TB 已分配数据卷的四周全量估算。
- 每个恢复检查点登记：应用版本、HGDB schema／catalog 版本、活动部署序号、可选 RDF 备份标识、制品版本／摘要、索引快照或可重建依据及可选业务图代次。跨组件恢复需按该清单对齐，缺证据时停用查询。
- 应用升级先停写、排空任务，备份后切换 `/opt/coa/current`；数据库迁移独立执行。切回旧应用不自动回滚数据库、本体与业务图。
- 上线前执行一次空主机恢复，之后每季度演练；备份失败、主备延迟、磁盘水位、失效凭据、消息积压和部署部分失败进入告警。

## 9. 实施顺序与验收出口

| 阶段 | 工作 | 出口条件 |
| --- | --- | --- |
| A：组合准入 | M01–M03 验证 ARM／OS、Python 与 RDFLib、HGDB＋ExtendDB，按第 3.6 节确认客户准入 | 离线制品、软件清单及目标机双图验证通过 |
| B：基础设施与原生安装 | M04、M06–M10、M13、M17，安装 8 节点基础方案 | 无容器离线安装、真实身份、生产存储、队列重启恢复、最小权限连通性通过 |
| C：制品发布与 MCP 发现 | M05、M11，导入、激活、回退与发现，启用建模时增加 Scan／Model 回归 | 关闭全部 RDF 服务，验证版本切换、并发读、重启重建、摘要错误、撤权及跨域拒绝 |
| D：Tier 2 单模型查询 | M12、M16，使用实际 SDM 后端。M14、M15、M18 按需另验 | 追踪召回、TTL 上下文、生成 SQL 与执行版本，核对明细、计数、分组和失败时零执行 |
| E：容量与恢复 | 目标 ARM 上混合负载、备份和故障演练 | 记录 p50／p95、错误率、资源、超时与恢复时间；满足双方确定的 SLO 后冻结容量与 RTO／RPO |

故障演练覆盖 HGDB 切主与旧 ExtendDB 隔离、制品上传中断、并发激活冲突、快照加载失败、授权服务不可用、索引版本错配和恢复后摘要错误。校验失效时须在读取业务行前终止。

现有测试可作为契约回归起点：MCP `tests/unit/test_local_auth_*.py`、Serve `test_cypher_online_check.py`、`test_tier2_vkg_translator.py`，根目录 `test_vs_onto_engine_local_bulk_review.py`、`test_vs_onto_engine_local_vkg.py`。原模拟测试只能证明编排与契约，不能替代 HGDB、RDFLib 与目标 ARM 的真实测试；启用国产 RDF 备选时另做产品级验证。本次仅形成设计文档，未执行上述运行验收。

## 10. 依据与待冻结事项

### 10.1 仓库依据

- [自托管三阶段架构](coa-self-hosted-extensions.md)：Scan／Model／Serve 的边界及已验收范围。
- [自托管应用清单说明](../../deploy/enterprise-k8s/neo4j-fuseki/apps/README.md)：作为当前进程、回环依赖与身份约束的参考，不作为目标部署工具。
- [全栈联调说明](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/README.md)：开发版存储、单副本、内存队列及真实模型／后端的缺口。
- [既有 ARM 验证记录](../local/vs01-dev-environment.md)：既有 Linux ARM64 测试不等于客户鲲鹏／飞腾＋国产 OS＋新数据库组合已验证。
- [客户服务目录](../../../广州市政务云2024-2027年云资源租赁服务第二阶段服务目录_%28202606-202705%29%285%29.pdf)：第 1 页计算，第 6–7 页存储，第 9 页本国化商业数据库，第 12–14 页许可／支持。容量与采购口径应使用原表核对。

### 10.2 产品资料与证据边界

以下公开资料检索于 2026-12-28，支持候选方向，不替代本项目精确版本的现场验收：

1. [瀚高 HGDB 产品说明](https://www.highgo.com/products-solutions/products/project2)：厂商声明 Postgres 兼容与主备能力；目标 ARM／OS 安装介质和 ExtendDB 兼容性仍需核验。
2. [gStore 产品说明](https://en.gstore.cn/) 与 [TopGraph 产品说明](https://www.topgraph.cn/products/graph)：公开说明 RDF／SPARQL、事务及相关管理能力；命名图、GSP、原子切换和精确 ARM 版本尚未通过本项目验证。
3. [ExtendDB 存储后端说明](https://github.com/ExtendDB/extenddb/blob/main/docs/storage-backends.md) 与 [部署说明](https://github.com/ExtendDB/extenddb/blob/main/docs/manuals/11-deployment-guide.md)：提供 PostgreSQL 后端方向，限制同一 catalog 多活动服务；未给出本项目 HGDB 组合的认证。
4. [Keycloak 支持配置](https://www.keycloak.org/server/supported-configurations)：不因数据库有 PG 兼容接口就视为已获得 Keycloak 官方支持。
5. [OpenSearch 发行包](https://opensearch.org/artifacts/by-version/)：存在 ARM64 制品；具体版本、原生插件与国产 OS 兼容性仍需核验。
6. [gStore 1.4 源码](https://github.com/pkumod/gStore/tree/1.4)、[官方镜像标签](https://hub.docker.com/r/pkumodlab/gstore-docker/tags) 与 [API 说明](https://github.com/pkumod/gStore/blob/1.4/docs/zh-cn/API_USAGE.md)。本机复现以第 6.6 节镜像摘要为准。
7. [Apache Jena Fuseki 官方说明](https://jena.apache.org/documentation/fuseki2/index.html) 与 [TDB2 官方说明](https://jena.apache.org/documentation/tdb2/)：说明独立服务、SPARQL／GSP 和持久化能力；目标 ARM 原生组合仍需实测。
8. [财政部、工信部《数据库政府采购需求标准（2023 年版）》通知](https://www.mof.gov.cn/jrttts/202312/t20231226_3924139.htm)：具体采购需求由采购人结合项目确定；适用单位采购数据库时须将安全可靠测评要求纳入采购需求。投标响应阶段按通知采用承诺函，履约验收按合同执行。不能据此直接认定 Fuseki 合规或禁止使用。

采购和实施前冻结 CPU、OS、Python／RDFLib 及离线依赖版本、HGDB 和 ExtendDB 组合、对象存储、授权、模型与 SDM 接口、最大活动域规模及恢复目标。独立 RDF 备选启用时再确认 JDK 或国产产品介质、许可、事务与容灾方案。
