# COA 企业内部 Kubernetes 部署

[部署环境总览](../README.md) · [三路线拓扑设计](../../docs/architecture/coa-enterprise-k8s-topologies.md) · [架构演进路线图](../../docs/architecture/coa-architecture-evolution-roadmap.md)

本目录面向允许开源组件的企业内部 K8s。按**业务执行后端 + 本体读取方式**选择一条路线；它们是三个独立部署配置，不是同时叠加的三个 overlay。当前项目仍属分布式单体，多进程或多 Pod 不表示已支持独立升级和高可用。

## 路线与交付状态

| 路线 | 业务执行 / 本体读取 | Pod 拓扑 | 当前状态 |
|---|---|---|---|
| **[SDM + RDFLib](sdm-rdflib/README.md)** | SDM 正式 SQL / 活动 TTL + RDFLib | 统一 API、扫描和评审 worker、Engine、MCP、SQL Serve同一应用 Pod；外部中间件独立 | 当前主线；已有运行代码与装配指南，基础和完整 SDM overlay 可渲染，目标集群验收待完成 |
| **[SDM + Fuseki](sdm-fuseki/README.md)** | SDM 正式 SQL / Fuseki SPARQL 语义读端 | 规划同一应用 Pod + 独立 Fuseki；候选/活动读槽隔离 | 规划；部分图读写组件可复用，SDM 统一发布绑定、读端确认及 overlay 待实现 |
| **[Neo4j + Fuseki](neo4j-fuseki/README.md)** | Neo4j Cypher / Fuseki 本体与映射 | 已有 Scan/Model Pod + MCP/Cypher Pod；Fuseki 写端、A/B 查询槽和 Neo4j 独立 | 已有可渲染联调清单；当前专项暂缓，未宣称生产集群验收 |

RDFLib/Fuseki 存本体与映射；Neo4j 存业务实例图；SDM 执行业务 SQL。SDM + Fuseki 仍是 `nl_to_sql`，不会经 Ontop/Athena 执行业务查询。只有 Neo4j 路线使用 `nl_to_cypher`。

## 目录结构

```text
enterprise-k8s/
├── README.md
├── sdm-rdflib/
│   ├── README.md                # 详细装配、配置、卷、验收
│   ├── overlay/                 # 已审核模型的基础发布与查询
│   └── full/                    # SDM 扫描、发布、查询和 Web
├── sdm-fuseki/
│   └── README.md                # 规划与缺口；尚无部署清单
├── neo4j-fuseki/
│   ├── README.md                # 图路线入口与拓扑
│   ├── apps/                    # 已有中间件时的应用层清单和 Dockerfile
│   ├── standalone/              # 开发中间件、初始化及应用整套联调
│   └── standalone-activated/    # S2/业务图就绪后启用 Cypher
└── reference/
    └── native-entrypoints/      # 原顶层 AWS/Ontop 入口参考，不是 SDM overlay
```

顶层不再提供 `kustomization.yaml`，避免一次部署混合路线。旧 `sdm/`、`self-hosted/`、`standalone/`、`standalone-activated/` 路径已迁移，不保留兼容入口。通用运行代码继续位于 `deploy/shared/sdm-connector/`，暂不把历史图模板抽成三路线共同 base。

SDM + RDFLib 自建应用统一发布 `coa-sdm-backend` 和 `coa-sdm-web` 两个镜像；六个后端进程仍由独立容器启动，socat/中间件另计。[x86 构建与发布](sdm-rdflib/BUILD.md)。

## 选择与部署

**SDM + TTL 基础部署无需 OpenSearch。** 单模型的 MCP 发现和显式 Tier 2 SQL 使用活动 TTL 投影。确需向量召回时，企业自托管优先评估现有 PostgreSQL 实例启用 pgvector，详见 [SDM + RDFLib 装配与验收](sdm-rdflib/README.md)。

SDM + RDFLib 提供基础 overlay 和包含 Web 的完整 SDM overlay。部署前按指南准备镜像、身份和状态存储。SDM + Fuseki 仍处于设计阶段。

已有清单可离线渲染（不是部署）：

```sh
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/apps
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/standalone
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/standalone-activated
# 仅维护原生入口参考时使用
kubectl kustomize deploy/enterprise-k8s/reference/native-entrypoints
```

三条路线使用独立命名空间、配置、发布状态和卷。现有 Neo4j 示例保留 `coa` / `coa-standalone`，不会自动更名或迁移已安装资源；新路线命名在 overlay 实现时确定。首次安装与已有环境升级分开，目录迁移本身不改变 Kubernetes 对象身份、不重建卷、不覆盖凭据。

## 共同的企业部署要求

- ExtendDB、OIDC、对象存储和生成模型可由企业提供。兼容端点、条件事务、凭据、CA 和最小权限须现场验证；不能直接把 DynamoDB 配置换成 PostgreSQL 地址。
- 当前 MCP/SQL 身份和监听仍有回环约束。SDM 首版同 Pod 装配复用该约束；对外生产 HTTPS/MCP、企业 OIDC、跨 Pod 拆分需另补受信装配。
- 单副本、`Recreate` 为初期建议，不构成高可用。ARM 节点须验证所有应用/中间件镜像及原生依赖的 `linux/arm64` 支持。
- `WORKBENCH_BACKEND=ttl_only` 已在最新代码出现，但仍创建向量槽；Model 所需嵌入/描述模型、向量能力和 readiness 必须按启用功能收口，不能用 RDFLib 推断整个工作台无外部依赖。
- 按路线记录渲染、启动、真实身份、版本切换、业务对账、拒绝路径及恢复证据；清单渲染不等于业务验收。

详细比较、三张拓扑图、持久化与实施顺序见[三路线拓扑设计](../../docs/architecture/coa-enterprise-k8s-topologies.md)。政务云与企业 ARM 原生 systemd 安装是独立部署环境，不由本目录替代。
