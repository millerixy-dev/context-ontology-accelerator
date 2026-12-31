# 企业内部 K8s：三条部署路线与实施规划

状态：目录整理与部署设计；SDM + TTL 基础与完整 overlay 可渲染，SDM + Fuseki 待实现，Neo4j 路线保留可渲染联调清单。基线为 `dev/v0.4.0`、HEAD `9d6f724` 及当前未提交工作树，交付时另行冻结快照和现场证据。

[企业 K8s 路线选择](../../deploy/enterprise-k8s/README.md) · [架构演进路线图](./coa-architecture-evolution-roadmap.md)。本文件描述 Kubernetes 拓扑；[企业 ARM64 原生打包方案](./coa-enterprise-arm-sdm-rdflib-packaging.md)采用 systemd，是另一个安装方式。多进程、多 Pod 均不自动等于独立服务或高可用。

## 1. 路线比较

| 维度 | SDM + RDFLib | SDM + Fuseki | Neo4j + Fuseki |
|---|---|---|---|
| 业务执行 | SDM 正式 SQL API | SDM 正式 SQL API | Neo4j Cypher |
| 查询策略 | `nl_to_sql` | `nl_to_sql` | `nl_to_cypher` |
| 本体读取 | 进程内 RDFLib + 已核验 TTL | Fuseki SPARQL + 获准映射 | Fuseki A/B 槽 + S2/LPG 映射 |
| 应用拓扑 | 已有应用 Pod + Web Pod | 规划 1 个多容器 Pod | 已有 Scan/Model Pod + MCP/Cypher Pod |
| 语义持久化 | 共享 TTL 发布 PVC | 规划 Fuseki 写端及查询 A/B PVC | 已有 Fuseki 写端及查询 A/B PVC |
| 业务持久化 | SDM 管理，COA 不复制业务行 | SDM 管理，Fuseki 不存业务行 | Neo4j 业务图 PVC |
| 活动发布 | 已有 Engine TTL/ACTIVE 代码 | 待统一 Engine、Fuseki 与 SDM 绑定 | Engine 图发布与 S2 激活目前独立 |
| 状态 | 当前主线，基础 overlay 可渲染 | 规划，部分组件可复用 | 历史联调模板，专项暂缓 |

应用 Pod 数不含初始化 Job、Web/网关和各中间件，不代表容量。三个配置应使用独立命名空间、身份、发布状态和数据卷，不能叠加到同一安装环境。

## 2. SDM + RDFLib：当前主线装配

```mermaid
flowchart LR
    U[控制台] --> Web[Web Pod]
    Agent[受权 MCP 客户端] -->|端口转发| M
    subgraph App[完整清单：单副本应用 Pod，Recreate]
        subgraph Unified[统一 API 容器]
        API[通用 API]
        E[SDM entry]
        C[资产接口]
        Catalog[目录接口]
        end
        W[SDM worker]
        Review[评审 worker]
        Proxy[授权库与 OIDC 转发]
        O[Engine TTL 发布]
        M[MCP + RDFLib]
        S[SQL Serve + RDFLib]
        API --> E
        E --> Tasks
        W --> Tasks
        W --> C
        Review --> C
        O --> Catalog
        Catalog --> C
        M --> Proxy
        S --> Proxy
        API --> O
        M --> S
    end
    Tasks[SDM 任务表] --> D[ExtendDB：授权 / 任务 / 版本 / ACTIVE]
    Web -->|ClusterIP| API
    O --> P[共享 PVC：修订 / TTL / SDM 清单]
    P --> M
    P --> S
    App --> D
    App --> I[企业 OIDC]
    O --> B[S3 版本快照]
    W --> SDM[SDM 元数据 / 正式 SQL]
    S --> SDM
    S --> L[内网 SQL 生成模型]
```

Engine/MCP/SQL Serve 同 Pod，保留回环端口 `8001`、`8000`、`18892`；SDM entry 使用 `8345` 和管理端口 `8343`。API 提供 ClusterIP，SQL Serve 和部署确认接口不直接公开。现有回环身份/监听限制及企业 HTTPS 入口仍需补受信装配，不能只改 Service 地址后拆成多个 Pod。

Engine 写发布根，MCP/SQL 只读同一 PVC；同一个 ACTIVE 表、绑定和摘要控制发布。首次无 ACTIVE 可启动读端，但不开放业务查询。候选由两个读端确认后才条件提交 ACTIVE；失败保留旧状态。

**SDM + TTL 基础部署无需 OpenSearch。** 企业确需向量召回时优先评估复用 PostgreSQL + pgvector。本机单模型已验收 TTL 投影与真实 SDM 的查询链路，目标集群的无 OpenSearch 启动和全链验收待完成。参见 [装配与验收范围](../../deploy/enterprise-k8s/sdm-rdflib/README.md)。

当前清单采用 `WORKBENCH_BACKEND=ttl_release_only` 和专用探针。基础 overlay 使用预置状态，完整 overlay 增加 Scan、通用 API、评审 worker 和 Web。目标集群需提供持久评审队列及其他外部服务，完整归纳能力另行验收。[部署输入与验收](../../deploy/enterprise-k8s/sdm-rdflib/README.md)

SDM/RDFLib 使用一个 `coa-sdm-backend` 镜像承载 Scan/Model/Serve 模块，六个后端容器保留独立命令和权限；前端镜像为 `coa-sdm-web`，辅助镜像另计。构建与 CI 见[两镜像 x86 构建方案](../../deploy/enterprise-k8s/sdm-rdflib/BUILD.md)。

**六容器装配**　API、SDM Entry、Assets、Catalog 共用一个进程。应用 Pod 另有两个转发容器，Web 独立部署。详见[监听隔离、任务表与回退](./coa-sdm-api-consolidation.md)。

## 3. SDM + Fuseki：目标规划

```mermaid
flowchart LR
    U[控制台 / Agent] --> G[企业 HTTPS 入口，待补]
    subgraph App[规划：单副本应用 Pod]
        A[API / SDM entry / worker / 目录评审]
        O[Engine + 图发布适配器]
        M[原生 MCP]
        S[SQL Serve + 图语义适配器]
        A --> O
        M --> S
    end
    G --> A
    G --> M
    O --> F[独立 Fuseki 写端 + PVC]
    F -.候选装载协议待实现.-> R[独立 Fuseki 查询 A/B 槽 + PVC]
    M --> R
    S --> R
    O --> D[ExtendDB：唯一活动发布，待接线]
    M --> D
    S --> D
    O --> B[S3 不可变快照]
    App --> P[修订 / 绑定 / SDM 证据 PVC]
    App --> I[企业 OIDC / 凭据]
    A --> SDM[SDM 元数据 / 正式 SQL]
    S --> SDM
    S --> L[内网模型 / 按需语义检索]
```

Fuseki 只提供语义/映射读写，业务 SQL 仍交 SDM。无需 Neo4j 或 Ontop。规划复用独立写端和查询双槽，三个 Fuseki 工作负载不等于三台物理机；如合并为单服务内命名图，应另证候选隔离、原子切换、读一致性和恢复。

关键是版本交割：Engine 版本、deployment ID、SDM 候选、绑定/映射摘要、Fuseki 活动图及范围/放行证据必须属于同一发布。Model 管理唯一活动状态，读端消费并复核；不能分别激活 TTL ACTIVE 和旧 S2 状态后假设一致。

现有 MCP 图读取、SDM 非 TTL SQL 生成/向量工厂、Fuseki 发布适配可作为复用组件，但图读端确认和统一活动契约待实现。当前 `/ops/deploy-verify` 验证的是 TTL 磁盘摘要，不能直接用于 Fuseki。具体规划见 [sdm-fuseki](../../deploy/enterprise-k8s/sdm-fuseki/README.md)，尚无可执行 overlay。

## 4. Neo4j + Fuseki：已有联调模板

```mermaid
flowchart LR
    U[控制台] --> A[Scan/Model Pod：API、Engine、适配器、worker]
    Agent[受权操作员 / MCP 客户端] --> Q[MCP/Cypher Pod：MCP、Serve、回环转发]
    A --> FM[Fuseki model 写端 + PVC]
    A --> B[S3 / 事件与历史 VKG 相关适配]
    A --> O[OpenSearch / 嵌入，按模板]
    Prep[独立 S2 发布 / 业务图核验工具] --> F[Fuseki A/B 查询槽 + PVC]
    Prep --> P[S2 控制状态和证明 PVC]
    Prep --> N[Neo4j 业务实例图 + PVC]
    Q --> F
    Q --> P
    Q --> N
    A --> D[ExtendDB / OIDC]
    Q --> D
```

已有 Scan/Model 和 MCP/Cypher 两个应用 Pod。查询前单独完成业务图导入、LPG 映射、只读账号、S2 发布和激活证明；Engine 写端发布不会自动激活 S2。图查询当前专项暂缓，目录重组不代表重启开发或通过生产验收。

[apps](../../deploy/enterprise-k8s/neo4j-fuseki/apps/README.md) 用于已有中间件环境；[standalone](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/README.md) 含开发中间件和初始化；[standalone-activated](../../deploy/enterprise-k8s/neo4j-fuseki/standalone-activated/kustomization.yaml) 仅启用 Cypher 副本。现有资源名、namespace 和 PVC 声明保持不变。

开发版 ExtendDB、Keycloak 开发模式、内存评审、关闭安全插件的 OpenSearch 和演示嵌入不直接作为生产组件。后续按需要补生产身份、真实模型、持久任务、ARM 支持、状态交割、备份恢复及业务验收。

## 5. 目录迁移

| 原路径（相对 enterprise-k8s） | 新路径 |
|---|---|
| `sdm/` | `sdm-rdflib/` |
| 无 | `sdm-fuseki/`，新增规划 |
| `self-hosted/` | `neo4j-fuseki/apps/` |
| `standalone/` | `neo4j-fuseki/standalone/` |
| `standalone-activated/` | `neo4j-fuseki/standalone-activated/` |
| 顶层 YAML / Kustomization | `reference/native-entrypoints/` |

顶层只做路线选择，不再支持 `kubectl kustomize deploy/enterprise-k8s`，旧路径不留兼容链接。更新自动化、Dockerfile 路径和个人命令后使用新入口。迁移保持现有清单对象身份，不执行集群 apply、销毁、密钥轮换或数据迁移。

不同路线切换需要停止新请求、排空在途任务、核对目标状态与语义等价、独立对账后统一切换读端。失败时不自动从 RDFLib 切 Fuseki，也不从 SDM 切 Neo4j。状态迁移和恢复另行制定。

## 6. 补齐工作与顺序

| 工作包 | 内容 | 完成门槛 |
|---|---|---|
| K0 目录与引用 | 三路线、参考隔离、脚本路径、文档索引 | 原四个入口渲染对象一致；私有输入仍可生成且不覆盖 |
| K1 企业基础 | 目标平台镜像闭包、OIDC/TLS、持久评审、Secret、表/索引、S3、Web/MCP | 实际依赖、最小权限和恢复验证；清单渲染不能代替 |
| K2 SDM/RDFLib | 镜像、同 Pod、PVC、ACTIVE、能力探针和初始化 | 真实扫描审核→部署→发现/SQL；A→B→A；断网/撤权/缺证据拒绝；对账与重启 |
| K3 SDM/Fuseki | 图发布、唯一活动契约、双读端确认、SDM 绑定、overlay | 候选未激活不可读；图/SDM 漂移拒绝；SQL 对账；一致性恢复 |
| K4 Neo4j/Fuseki | 专项恢复时生产化，保留历史模板回归 | 图版本/映射/权限、只读 Cypher、S2 激活与恢复 |

优先 K1/K2；K3 可以先做独立设计和契约，不强制与 K2 同时上线。K4 不因目录新建而重新排期。跨 Pod Query、多副本部署确认和独立升级按架构演进路线图实施，不能只增加 replicas 宣称 HA。

容量依据目标 RDF 规模、RDFLib 内存、Fuseki JVM/磁盘、SDM 时延和并发实测；不把历史 standalone 的 Pod 数和 PVC 总量作为 SDM 预算。SDM + RDFLib 默认使用 `linux/amd64`，其他路线按目标节点架构逐项验证镜像和原生依赖。

交付证据分别记录源码/镜像/配置、渲染、目标集群、真实身份/模型/业务后端、权限拒绝、版本一致性和恢复。规划、可渲染、可运行、已验收是四个不同状态。
