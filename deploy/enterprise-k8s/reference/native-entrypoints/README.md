# COA 原生入口与图链路参考模板

[返回企业路线选择](../../README.md)。本目录保存原顶层 AWS 入口、Ontop 和图清单参考，不是 SDM 路线的部署入口。

## 历史基础模板参考

以下内容仅说明 `deploy/enterprise-k8s/reference/native-entrypoints/kustomization.yaml` 的原生 AWS / Ontop / Neo4j 模板及历史接线方案，保留供维护既有环境使用。**下文的“三条链路部署清单”、S2 示例与图资源均不是当前 SDM 上线步骤。** 原生 v0.4.0 行为基线为 `9318d98a`；部署应另行记录实际构建提交、工作树补丁与镜像摘要。

该模板在 `coa` Namespace 定义四个应用 Deployment 和四个中间件 StatefulSet，均为单副本，集群运行和端到端联调待验证。

## 基础模板部署图（coa）

```mermaid
flowchart TB
    subgraph Cluster["«device» Kubernetes 集群"]
        subgraph NS["«executionEnvironment» Namespace coa"]
            subgraph Apps["应用 · Deployment（各 1 副本）"]
                Serve["coa-serve<br/>ClusterIP HTTP :8080"]
                Mcp["coa-mcp<br/>ClusterIP MCP :8000"]
                Ontology["coa-ontology-engine<br/>ClusterIP HTTP :8001"]
                VKG["coa-vkg · Ontop<br/>ClusterIP HTTP :8080"]
            end

            subgraph Data["中间件 · StatefulSet（各 1 副本）"]
                Extend["extenddb<br/>ClusterIP HTTP :8000"]
                SlotA["fuseki-a<br/>ClusterIP HTTP :3030"]
                SlotB["fuseki-b<br/>ClusterIP HTTP :3030"]
                Neo["neo4j<br/>ClusterIP Bolt :7687"]
            end

            Ephemeral[("emptyDir<br/>/var/lib/coa/state")]
            ExtPVC[("data · 5 Gi")]
            APVC[("tdb · 槽 a · 10 Gi")]
            BPVC[("tdb · 槽 b · 10 Gi")]
            NeoPVC[("data · 10 Gi")]

            Serve --- Ephemeral
            Extend --- ExtPVC
            SlotA --- APVC
            SlotB --- BPVC
            Neo --- NeoPVC
            Serve -.->|DynamoDB 端点| Extend
            Serve -.->|本地查询注册表示例| Neo
        end
    end

    IdP["Keycloak · 需另行提供"]
    S3[("S3 制品桶 · 需另行提供")]
    Serve -.->|配置预留 OIDC 地址| IdP
    VKG -.->|镜像入口读取版本制品 · 待接线| S3
```

实线表示卷挂载，虚线表示配置声明或镜像入口需要的连接。每个应用或中间件框合并展示对应的工作负载与 Service。图中端口为清单的 Service 端口。四个中间件卷分别由 PVC 提供，Serve 的 `emptyDir` 生命周期与 Pod 一致。[Serve](coa-serve.yaml) · [MCP](coa-mcp.yaml) · [ExtendDB](extenddb.yaml) · [Fuseki](fuseki.yaml) · [Neo4j](neo4j.yaml) · [VKG](coa-vkg.yaml)

## 应用镜像与 COA v0.4.0 基线

**三个组件的拆分来自原生 COA v0.4.0。** 基线提交 `9318d98a` 已包含 Context Manager、Ontology Engine 和 VKG 的 Dockerfile 及各自的 AWS CDK 服务栈。本参考沿用三个镜像职责。当前默认 CodeArts 已切换 SDM 两镜像，本历史路线需独立按 Dockerfile 构建，以 `COMMIT_ID` 标记并为 Serve 启用 `lpg-cypher`。部署时以具体构建提交和镜像摘要标识实际制品。Kubernetes 清单与 VS02A 的本地 Neo4j 路径属于当前仓库的部署扩展。[架构基线](../../../../docs/architecture/README.md) · [CodeArts 构建](../../../../.cloudbuild/build.yml) · [AWS 服务栈](../../../../infra/lib/stacks/services)

| 镜像 | 职责与交接 |
| --- | --- |
| `coa-ontology-engine` | **本体管理和发布。** 通过 Python HTTP API 管理本体、提案、版本与部署。原生发布保存版本快照，部署生效后将 VKG 所需的本体和映射同步到 S3 `latest/`，并发出部署事件，由重载流程通知 VKG。[Ontology API](../../../../packages/ontology-engine/src/coa_ontology/main.py#L292) · [部署流程](../../../../packages/ontology-engine/src/coa_ontology/versions/deploy.py) |
| `coa-serve` | **在线查询编排和执行。** 根据请求使用相应的 Tier 2 策略。Ontop 路径将 SPARQL 交给对应 Namespace 的 VKG，再对返回的 SQL 做授权和检查，通过查询执行器访问关系数据。VS02A 通过独立本地入口执行受控 Cypher。[关系库查询实现](../../../../packages/context-manager/src/coa_serve/tier2/ontop/vkg_translator.py) · [VS02A 启动说明](../../../macos/vs02a/README.md) |
| `coa-vkg` | **SPARQL 到 SQL 翻译。** 以 Java Ontop 和内置 H2 表结构为运行依赖。启动或重载时从 S3 读取指定 Namespace 的本体和映射，经 `/sparql/translate` 返回 SQL 及数据源路由信息。实际业务数据由 Serve 的查询执行器读取。[VKG 启动入口](../../../../packages/vkg/entrypoint.sh) · [Serve 的 VKG 客户端](../../../../packages/context-manager/src/coa_serve/clients/vkg.py) |

独立镜像使本体写入和发布、在线查询以及 JVM 翻译运行时可以分别部署、升级和扩缩容。Ontology Engine 与 VKG 通过 S3 制品和部署事件交接，Serve 在选中 Ontop 策略时经 HTTP 调用 VKG。

`coa-serve` 镜像同时携带 MCP 入口：[coa-mcp.yaml](coa-mcp.yaml) 用同一镜像以 `SCL_MCP_MODE=true` 启动第四个工作负载 `coa-mcp`（MCP 协议 `:8000`，环境与 AWS mcp-stack 对齐），无需重建镜像。判权依赖 ExtendDB（`AWS_ENDPOINT_URL_DYNAMODB` 已由共享配置指向集群 Service）与 Keycloak 签发的访问令牌。**执行与发现后端待接**：`CM_RUNTIME_ARN` 指向 AgentCore 托管的 Context Manager，发现工具调用 AWS Lambda；纯集群环境还没有这两类后端的替代寻址（MCP 客户端从 ARN 构造 bedrock-agentcore 调用地址，暂无直连 `coa-serve` 的端点覆盖），就绪前 `tools/list` 与判权可用，执行/发现工具返回受控的 `SERVICE_UNAVAILABLE`。集群内替代路径见下方「三条链路部署清单」的 VS02A 同 Pod 方案。

## 时序图 · 本体发布与两条查询链路

第一、二段对应原生 COA 流程，第三段对应已在本地验收的 VS02A。图中消息描述完成装配后的调用顺序，**集群待接**标明当前 `deploy/enterprise-k8s` 清单的缺口。

```mermaid
sequenceDiagram
    actor U as 控制台或查询客户端
    participant O as coa-ontology-engine
    participant A as S3 制品桶
    participant R as VKG 部署事件与重载
    participant V as coa-vkg
    participant M as 本地 HTTP MCP
    participant S as coa-serve 或本地查询入口
    participant F as 模型存储与 RDF 图
    participant D as 关系数据源
    participant N as Neo4j

    rect rgb(239, 246, 255)
        Note over U,F: 1 · 原生本体发布与部署
        Note over O,F: 集群待接：版本登记、RDF 部署后端、S3 和 VKG 重载
        U->>O: 接受提案并发布版本
        O->>A: 写入版本快照和发布清单
        U->>O: 部署已发布版本
        O->>F: 装载并核验暂存图，切换活动图和版本
        O->>A: 把生效的本体和映射同步到 latest/
        O->>R: 发出 ontology.deployed
        R->>V: 为该 Namespace 启动或重载
        V->>A: 读取生效制品并初始化 Ontop
    end

    rect rgb(240, 253, 244)
        Note over U,D: 2 · 关系库查询，选中 Ontop 策略
        Note over V,D: 集群待接：按 Namespace 路由到 VKG、配置业务数据源
        U->>S: 提交查询和 Namespace
        S->>S: 生成或接收 SPARQL
        S->>V: POST /sparql/translate
        V-->>S: 返回 SQL、映射版本和数据源路由
        S->>S: 核对版本，执行授权和 SQL 检查
        S->>D: 通过查询执行器读取关系数据
        D-->>S: 返回业务行
        S-->>U: 返回查询结果
    end

    rect rgb(255, 247, 237)
        Note over U,N: 3 · VS02A Neo4j 查询，显式 Tier 2 nl_to_cypher
        Note over M,N: 集群待接：MCP 与回环 Serve、OIDC、持久模型与 Fuseki、图源授权和证明
        U->>M: query，携带访问令牌和域 UUID
        M->>M: 验签并检查域权限
        M->>S: 回环 HTTP POST /invoke，转发同一令牌
        S->>S: 独立验签并复核域权限
        S->>F: 读取 LocalControl 活动版本和激活记录，向 Fuseki 核验声明
        F-->>S: 返回生效模型及在线核验结果
        S->>S: 检查图源绑定与 QueryGrant，生成参数化 Cypher
        S->>N: 以独立只读账号通过 Bolt 执行
        N-->>S: 返回业务行
        S-->>M: 返回校验后的结果
        M-->>U: 返回工具响应
    end
```

| 链路 | 当前 Kubernetes 接线状态 |
| --- | --- |
| **本体发布** | 原生 AWS 部署以 Neptune 承载在线 RDF 图，并经 EventBridge 和重载 Lambda 更新每个 Namespace 的 VKG。集群清单已定义 Ontology Engine 和两套 Fuseki，但未装配原生发布器所需的存储后端、S3 和 VKG 重载，也未部署本地 `coa-local-api` 和候选槽切换。本地 Fuseki 路径由本地控制面装载候选槽、验证并切换 LocalControl 指针，仍需为关系库链路接通制品发布与 VKG 重载。[原生部署](../../../../docs/architecture/coa-jena-publication.md#原生-coa-如何替换一张本体图) · [VKG 重载](../../../../packages/vkg/README.md#image-reloads-and-the-scheduled-sweep) · [本地部署](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01-local-ops.md) |
| **关系库查询** | Serve 清单未配置 `VKG_ENDPOINT`。原生客户端使用 `vkg.<域名>` 形式的基地址，按 Namespace 解析到 `vkg-<namespace>.<域名>`。单个 `coa-vkg` Service 仍需与这个路由约定接通。VKG 还需配置 S3 制品读权限、`ONTOLOGY_BUCKET`、`NAMESPACE` 和可写工作目录，Serve 侧需注册实际关系数据源并配置查询执行器。[VKG 路由实现](../../../../packages/context-manager/src/coa_serve/tier2/ontop/vkg_translator.py#L261) · [VKG 清单](coa-vkg.yaml) |
| **Neo4j 查询** | 清单已有 Bolt Service 和图注册表示例，现有 Serve 容器仍使用原生入口。VS02A 待部署 `coa-local-http-mcp` 和 `coa-local-query-serve`，两者需共享可用的回环地址。还需提供 Keycloak/OIDC、持久化模型状态和制品、活动 Fuseki 读端点、已激活的图代次、实际授权及两份独立只读证明。本地验收已覆盖两进程查询，集群链路待联调。[Serve 清单](coa-serve.yaml) · [VS02A 启动与前置条件](../../../macos/vs02a/README.md) · [验收记录](../../../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md) |

## 中间件版本与部署要求

| 中间件 | 版本基线 | 端口与持久化 | 部署前准备 |
| --- | --- | --- | --- |
| **ExtendDB** | **1.2.0**，本地验证使用 `extenddb/extenddb-dev@sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074`。清单中的镜像待填。 | 清单 Service HTTP `8000`。该镜像在容器内固定监听 `18080`。独立 5 Gi RWO PVC 挂载到 `/var/lib/extenddb`。 | 采用此镜像时，把容器端口、Service `targetPort` 和就绪探针统一指向 `18080`，保留 Service `port: 8000` 时应用地址无需改动。按所启用的功能初始化授权和业务表，确认表状态为 `ACTIVE` 后再接入应用。该镜像用于开发与验收。[清单](extenddb.yaml) · [本地实测](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01-storage-validation.md) |
| **Apache Jena Fuseki / TDB2** | **Fuseki / Jena 6.2.0**，镜像内置 **Corretto 21.0.13.1**。两个槽均锁定 OpenMetadata 打包镜像 `openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2`。 | 每槽 HTTP `3030`，独立 10 Gi RWO PVC 挂载到 `/fuseki`。当前模板的数据集目录为 `/fuseki/databases/coa`。 | 填充在线与候选 TTL，初始化每槽的 `$FUSEKI_BASE/shiro.ini`。在线身份走 `/coa/query` 或 `/coa/get`，候选写身份使用 `/coa/data`。启用显式配置，保持默认图合并与 OpenMetadata 扩展关闭。两槽按在线配置启动，候选装载、封存和切换需要单独装配。[清单](fuseki.yaml) · [镜像及配置基线](../../../macos/vs01/README.md) |
| **Neo4j Community** | **5.26.35**，清单锁定 `neo4j:5.26.35-community@sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f`。COA 的 LPG 扩展锁定 Python Driver **6.4.1**。 | 仅启用 Bolt `7687`。独立 10 Gi RWO PVC 挂载到 `/data`。 | 用管理身份装载图数据。探针从 `NEO4J_AUTH` 分别提取用户名和密码。首单查询需登记实际图目标与代次，配置独立的激活核验和查询只读身份及证明，并在 Serve 镜像中启用 `lpg-cypher` 依赖。Community 本地样本验证只证明装载与读回，正式查询身份需单独验权。[清单](neo4j.yaml) · [S2 图源要求](../../../macos/vs01/s2/README.md) · [驱动版本](../../../../packages/context-manager/pyproject.toml) |
| **Keycloak / OIDC** | **Keycloak 26.4.7** 是本地已验收版本，镜像 `quay.io/keycloak/keycloak:26.4.7`。集群清单预留地址，身份服务需另行提供。 | 预留集群地址为 `keycloak.coa.svc.cluster.local:8081`。本地验收的宿主机 `8081` 映射到容器 `8080`。以实际 Service 和 issuer 地址为准。 | 配置部署环境专用 realm、客户端、回调、issuer/JWKS 和 API audience。MCP 与本地 Serve 使用相同的信任配置，并核对访问令牌用途声明和允许的客户端。升级时复测实际签发行为。[共享配置](shared-config.yaml) · [Keycloak 验收基线](../../../../scripts/vs-auth-02/keycloak/README.md) |
| **Ontop / H2** | **Ontop 5.5.0**、**H2 2.2.224**、**Corretto 17**，随 `coa-vkg` 镜像提供。 | VKG API `8080`，容器内默认 Ontop 端口 `8081`。H2 在 `/app/ontology` 下初始化文件库，用于 SQL 翻译。 | 当前镜像入口需要 `ONTOLOGY_BUCKET` 和 `NAMESPACE`，从 S3 读取该版本的 `ontology.ttl`、`mappings.r2rml` 及可选的 `schema.sql`，并要求工作目录可写。清单中的只读映射挂载和外部 JDBC 参数仍需与镜像入口对齐，当前仓库未锁定外部业务数据库版本。[清单](coa-vkg.yaml) · [镜像版本](../../../../packages/vkg/Dockerfile) · [启动入口](../../../../packages/vkg/entrypoint.sh) |

RWO 为 `ReadWriteOnce`。表中容量是 PVC 申请值，集群需提供能绑定这些卷的 StorageClass。Fuseki 和 Neo4j 的镜像核验记录来自 `linux/arm64` 本地环境。其他节点架构需核对锁定摘要是否可拉取，并在目标平台验证启动和数据读回。[镜像核验记录](../../../../docs/local/vs01-dev-environment.md)

对象存储按功能配置。VKG 读取发布制品桶。启用本地本体上传时，还需提供支持预签名 PUT、CORS 和 `If-None-Match: *` 条件写的 S3 兼容桶，本地验收基线为 **SeaweedFS 4.58**。当前 Kubernetes 清单需另行接入对象存储。[本体上传存储验证](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01-storage-validation.md)

## 三条链路部署清单

以下清单用于编写目标环境的 Kustomize overlay。表中标为「新增」的资源是待交付项，文件名供 overlay 使用。当前基础清单仍含占位项，三条链路的验收结果须在目标集群记录。

### 0. 共用资源与部署顺序

| 顺序 | 改哪些 YAML | 准备与检查 |
| --- | --- | --- |
| 1. 构建与渲染 | `kustomization.yaml`、`namespace.yaml` | 锁定三个已构建镜像的提交标签或摘要，登记启用的链路和测试 Namespace。将新增资源及 patch 加入目标 overlay。运行 `kubectl kustomize <overlay>`，核对镜像、Secret 引用、Service 选择器和端口，排除本次启用资源中的 `IMAGE_TAG` 和 `FILL_*`。 |
| 2. 身份与持久化 | `shared-config.yaml`，按需新增 PVC 或 IdP 资源 | 准备 `coa-runtime` 使用的 `registry-3rd-pull`、各工作负载的凭据 Secret 或工作负载身份、可绑定的 StorageClass。启用本地链路时准备 Keycloak 的 issuer、JWKS、API audience、允许的客户端和主体绑定。 |
| 3. 启动依赖 | `extenddb.yaml`、`fuseki.yaml`、`neo4j.yaml` 按所选链路部署 | 先部署所需存储和身份服务，再初始化表、账号和测试数据。采用 ExtendDB 1.2.0 时修正容器、探针和 `targetPort` 至 `18080`。保存已就绪的 Pod、PVC、Service 及从应用侧成功访问依赖的证据。 |
| 4. 启动应用与验收 | 下列各链路的应用及新增资源 | 先完成对应的本体发布和激活。关系库链路随后启动 VKG，再启动或更新原生 Serve。Neo4j 链路先核验并激活图源，再启动本地查询 Serve 与 MCP。两条查询路径各用自己的入口验收。 |

### 1. 本体发布

本体发布分两种装配。关系库查询使用原生版本与 VKG 制品链。Neo4j 查询需要 VS01/VS-ONTOLOGY-01 的本地发布与 LocalControl 活动记录，两种活动状态应分别验证。

| 路径 | 改哪些 YAML | 需要准备的配置 |
| --- | --- | --- |
| 原生发布与部署 | `coa-ontology-engine.yaml`、`shared-config.yaml` | 按原生 Ontology Stack 接入 DynamoDB 版本登记和 Namespace 表、Neptune、S3 版本制品桶，以及部署步骤使用的 OpenSearch、Bedrock 和 EventBridge。包括 `DYNAMODB_TABLE`、`DYNAMODB_REGION`、`NDB_ENDPOINT`、`ONTOLOGY_ARTIFACTS_BUCKET` 和对应服务端点、模型与工作负载权限。保留具备鉴权的控制面入口供操作员提交发布和部署。 |
| VKG 制品交接 | `coa-vkg.yaml`，按需新增部署事件到 Kubernetes 重载的资源 | 为对应 Namespace 准备 S3 制品前缀读权和重载动作。首次联调可在确认 `latest/` 同步成功后，由操作员滚动更新该 Namespace 的 VKG Deployment。自动交付需部署接收 `ontology.deployed` 的适配流程并按 Namespace 更新工作负载。 |
| 本地发布与 Fuseki | `fuseki.yaml`、`extenddb.yaml`、`shared-config.yaml`，新增 `coa-local-model.yaml` 或等效的受控发布作业 | 准备两套 Fuseki TTL、每槽 Shiro、读写身份、可持久化的 `control.sqlite3`、槽注册表和发布制品。用 VS01 CLI 或包含 `coa-local-api` 的镜像接入本地管理流程。使用控制台导入时另配本体登记表、幂等表、S3 兼容桶及受信的候选槽切换执行器。现有 Compose 槽管理脚本需由 Kubernetes 适配，或由部署操作员在受控发布流程中执行等价的装载、封存与读回。 |

**部署顺序**

1. **原生路径。** 先验证后端依赖和应用身份，再启动 Ontology Engine。发布测试版本 B，保留版本 A 在线。提交 B 的部署请求，记录返回的 `deploymentId`，通过 `GET /ontology/deployments/{deploymentId}` 轮询。确认活动版本和 `latest/` 均切到 B 后，再执行该 Namespace 的 VKG 重载。
2. **本地路径。** 先初始化本地状态和两个独立的 Fuseki 槽，再登记并发布完整的 S2 词表、Schema 和 LPG mapping。将发布装载到候选槽，核验命名图和快照、封存写入口，再按预期序号更新 LocalControl。在线读取地址保留固定的回环槽映射。使用本地控制台时启用 Namespace 管理及本体运行时，使用 CLI 时按 VS01 的状态目录和槽位参数操作。

**验收**

- 原生路径仅发布 B 时，`GET /ontology/versions` 的版本列表包含 B，`activeVersion` 和 VKG 对外版本仍为 A。部署 B 后检查 `status=DEPLOYED`、`partial=false`，确认活动 RDF 图、`latest/` 制品和重载后 VKG 的 `ontologyVersion` 一致。验自动重载时附上部署事件、目标 Namespace 和滚动结果。
- 本地路径仅发布 B 时，`describe_schema` 仍返回 A。部署 B 后，核对活动版本、部署序号、槽读地址和命名图清单，新请求读取 B。对照一次候选核验失败的用例，活动指针应保持原值。留存发布 ID、图清单摘要和部署记录。

[原生应用配置](../../../../infra/lib/stacks/services/ontology-stack.ts#L280) · [版本与部署 API](../../../../packages/ontology-engine/src/coa_ontology/versions/router.py) · [VS01 槽位](../../../macos/vs01/README.md) · [本地发布操作](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01-local-ops.md)

### 2. 关系库查询

| 改哪些 YAML | 需要准备的配置 |
| --- | --- |
| `coa-vkg.yaml` | 每个测试 Namespace 配置一个 VKG 实例，注入 `ONTOLOGY_BUCKET`、`NAMESPACE`、`VERSION=latest` 及制品读取身份。将 `/app/ontology` 改为应用用户可写的工作目录。清理当前外部 JDBC 占位环境变量及其 Secret 引用，采用镜像的 S3 加载入口和内置 H2。 |
| `coa-serve.yaml`、`shared-config.yaml`，按需新增 Namespace 专属 VKG Service | 保留原生 Serve 入口，设置 `VKG_ENDPOINT` 及按 Namespace 路由的 Service。例：基地址 `http://vkg.coa.svc.cluster.local:8080` 对 Namespace `retail` 解析为 `vkg-retail.coa.svc.cluster.local`，Service 必须选中加载该 Namespace 的 Pod。这里的 `retail` 应替换为实际传给路由器的 Namespace 值。 |
| `coa-serve.yaml`、`shared-config.yaml` 及目标执行器对应的配置资源 | 登记已验证的关系数据源、对应 R2RML 表字段、测试账号允许访问的范围和执行身份。选择现有支持的执行器，按其准备直连凭据，或原生 Athena/Glue 联邦目录、workgroup、结果桶和权限。准备 Ontop 自然语言入口使用的本体读取端点及模型配置。 |

**部署顺序**

1. 按第 1 条完成原生测试本体部署，在关系数据源装载与映射一致的固定数据并记录预期行集。
2. 启动对应 Namespace 的 VKG，等待 `GET /health` 就绪并返回预期版本。对同一实例调用 `POST /sparql/translate`，用已知类或属性验证 SQL 与源表引用。
3. 从 Serve Pod 核对解析出的 VKG 地址和所选执行器都可达，再部署 Serve 配置，通过已鉴权的查询入口显式选择 `mode=standard`、`tierOverride=2`、`strategy=ontop`。

**验收**

- 固定问句和数据快照。对照只读 SQL 基线，结果行、字段和去重语义一致，查询证据包含 `t2.vkg.compile`、`t2.vkg.execute`、实际源和活动本体版本。保留一次独立翻译结果和同版本端到端查询的请求 ID。
- 在验收 Namespace 保持 VKG 为旧版本，再让 Serve 看到新活动版本。应报告 `vkg_version_skew`，业务 SQL 未执行。重载该 Namespace 的 VKG 后复测成功。

[翻译接口示例](../../../../packages/vkg/README.md#test-the-translation-endpoint) · [按 Namespace 路由](../../../../packages/context-manager/src/coa_serve/tier2/ontop/vkg_translator.py#L261) · [Tier 2 关系库验收](../../../../docs/architecture/coa-native-tier2-query.md) · [支持的 SQL 执行路径](../../../../external-docs/content/serve.md)

### 3. Neo4j 查询

| 改哪些 YAML | 需要准备的配置 |
| --- | --- |
| `neo4j.yaml`、`shared-config.yaml` | 确认 Bolt 探针可连接并执行只读语句。Community 可用于 S2 装载和读回，完整 VS02A 验收需要支持独立只读角色的图源，已验证配置为 Neo4j Enterprise 5.26.35。若使用外部合规图源，把图注册目标改为实际 Bolt URI。准备独立的图激活核验账号和查询账号、两份只读证明及对应 Secret。 |
| 新增 `coa-local-query.yaml` 及查询状态 PVC，在 `kustomization.yaml` 加入资源 | 用启用了 `lpg-cypher` 的 `coa-serve` 镜像，在同一 Pod 中显式运行 `coa-local-query-serve` 与 `coa-local-http-mcp`。Serve 监听 `127.0.0.1:8902/invoke`，MCP 监听 `127.0.0.1:8901/mcp`，设置 `--query-endpoint http://127.0.0.1:8902/invoke`。两个容器共享持久状态目录，原生 Serve 的 `emptyDir` 与默认入口继续用于原生路径。验收可对 Pod 的 MCP 端口使用 `kubectl port-forward`，Pod 探针从容器内检查回环监听。 |
| `shared-config.yaml` 或 overlay 专用 ConfigMap/Secret，新增 Pod 内回环转发配置 | 为两个入口挂载同一套 `oidc.json`、`trust.json`，准备 `local-query-config.json`、`graph-registry.json`、`query-grants.json` 和两份证明。启用 `COA_LPG_CYPHER_ENABLED=1` 和 `COA_LPG_CYPHER_TARGET_VERSION=0.4.0`。初始化 Roles、RRM 和 OIDC 主体绑定表并设置 `COA_AUTH_*`。授权客户端要求数字回环地址，模型读端要求回环 `/coa/query`。同 Pod 内为 ExtendDB 和每个 Fuseki 槽配置固定回环转发到对应 Service，并用这些回环地址登记模型读端点。配置 Fuseki 读身份、注册表指定的图查询密码环境变量及脱敏审计输出。 |

**部署顺序**

1. 先部署已初始化的 OIDC、ExtendDB、Fuseki 和 Neo4j，完成第 1 条本地模型部署。核对待挂载状态中的域 UUID、发布 ID、部署序号、清单和在线 RDF 端点。
2. 导入并封存 S2 图代次。使用激活核验账号执行 `probe-graph`、`verify-graph`、`activate-graph`，将通过报告写入同一个 `stateDir/control.sqlite3`。用 `resolve-graph` 确认活动绑定，再核对查询注册表和查询证明指向同一域、图源、库及代次。
3. 配置最小 Cedar 域授权和 QueryGrant，先启用回环转发和查询 Serve，确认配置校验通过及 `/invoke` 已监听，再开启 MCP 查询转发。两个容器并行启动时，由部署探针等待查询入口就绪再执行端到端验收。

**验收**

- 用真实 OIDC 用户、实际零售域 UUID 和 `mode=standard`、`tierOverride=2`、`strategy=nl_to_cypher` 调用 MCP `query`，问“订单 O001 的支付状态是什么？”。应只得到 `[{"order_id":"O001","order_status":"PAID"}]`。按请求 ID 关联 MCP 审计、Serve 准入和执行审计，执行结果为一行且未截断。
- 同一窄授权主体追加金额或改问 O003，预期被拒且业务语句数为零。仅有 `viewOntology` 的主体能 `describe_schema`，查单时在 MCP 被拒，Serve 转发和业务语句均为零。部署后重建查询 Pod，再复跑成功用例，核对活动报告和制品仍从持久状态读回。

[启动配置及权限样例](../../../macos/vs02a/README.md) · [S2 图源核验命令](../../../macos/vs01/s2/README.md#核验与激活) · [本地授权端点约束](../../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py) · [Fuseki 读端点约束](../../../../packages/context-manager/src/coa_serve/tier2/cypher/online_check.py) · [本地验收记录](../../../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)
