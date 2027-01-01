# yypt-dev UML 部署图

本图对应 version=2 的六个静态 local PV 首装配置。清单已实现，可离线渲染，目标集群尚未部署验收。图中的 Storage Worker 对应 storage-static.json 的 local.node，必须填写实际 kubernetes.io/hostname 标签值。

![COA yypt-dev UML 部署图](DEPLOYMENT.svg)

图源为 [PlantUML 部署图](DEPLOYMENT.puml)，生成的 SVG 可独立打开、缩放或分享。图中实线表示服务通信或卷挂载，虚线表示首装初始化。跨 Pod 连接标注 Kubernetes Service，后端 Pod 内的 HTTP 连接使用回环地址。图中的 backend 到数据库及对象存储的箭头汇总该 Pod 内业务容器的依赖。

本图以 PlantUML 1.2025.4 的 ELK 布局离线生成，使用已准备的 PlantUML JAR 可在仓库根目录重新生成。

```bash
java -Djava.awt.headless=true -jar "$PLANTUML_JAR" -charset UTF-8 -tsvg \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/DEPLOYMENT.puml
```

## 工作负载与容器

| 工作负载 | 常驻 Pod 数 | 每个 Pod 的容器 | 调度位置 |
|---|---:|---|---|
| Deployment coa-sdm-ttl | 1 | api、engine、sdm-worker、review-worker、mcp、sql，另有 auth-db、oidc 两个 socat 容器 | 六个应用/数据库 local PV 所属 Worker |
| StatefulSet coa-extenddb | 1 | extenddb，DynamoDB 兼容接口，SQLite WAL 文件 | 同一存储 Worker |
| StatefulSet coa-seaweedfs | 1 | seaweedfs，包含 master、volume、filer 和 S3 服务，filer 使用 LevelDB2 | 同一存储 Worker |
| StatefulSet coa-postgres | 1 | postgres，保存 Keycloak 身份数据 | 同一存储 Worker |
| Deployment coa-sdm-web | 1 | web，Nginx 和前端静态文件 | 调度器选择符合约束的 Worker |
| Deployment coa-sdm-sqs | 1 | sqs，内置内存评审队列 | 调度器选择符合约束的 Worker |
| Deployment coa-keycloak | 1 | keycloak，OIDC 身份服务 | 调度器选择符合约束的 Worker |
| Job coa-infra-bootstrap | 首装临时运行 | initialize，初始化表、索引、桶和身份配置 | 调度器选择符合约束的 Worker |

合计 7 个常驻 Pod、14 个常驻容器，首装 Job 另加 1 个临时 Pod 和容器。六个后端业务容器、SQS 和首装 Job 复用 coa-sdm-backend 镜像，前端使用 coa-sdm-web 镜像，其余组件使用对应内网基础设施镜像。一个镜像可以被多个容器以不同命令启动。RDFLib 在进程内读取本体，无独立 RDFLib 数据库 Pod。

api 容器内装配统一 API、SDM Entry、Assets 和 Catalog。api 将扫描任务状态写入兼容存储，sdm-worker 领取任务并访问企业 SDM，评审任务通过 SQS 交给 review-worker。查询沿 MCP → SQL Serve → 企业 SDM 执行，SQL Serve 读取已发布本体并调用企业模型服务。业务数据的 SDM 查询不通过 PostgreSQL，PostgreSQL 当前为 Keycloak 提供数据库。

## 同节点持久化

| PVC | 专用 local PV | 同一 Worker 上的目录 | 主要使用者 |
|---|---|---|---|
| coa-sdm-ttl-releases | coa-yypt-dev-ttl-releases | /var/lib/coa/yypt-dev/ttl-releases | engine 写入，MCP/SQL 读取 |
| coa-sdm-ttl-revisions | coa-yypt-dev-ttl-revisions | /var/lib/coa/yypt-dev/ttl-revisions | engine |
| coa-sdm-ttl-state | coa-yypt-dev-sdm-state | /var/lib/coa/yypt-dev/sdm-state | sdm-worker 写入，engine/SQL 读取 |
| data-coa-extenddb-0 | coa-yypt-dev-extenddb | /var/lib/coa/yypt-dev/extenddb | ExtendDB |
| data-coa-seaweedfs-0 | coa-yypt-dev-seaweedfs | /var/lib/coa/yypt-dev/seaweedfs | SeaweedFS |
| data-coa-postgres-0 | coa-yypt-dev-postgres | /var/lib/coa/yypt-dev/postgres | PostgreSQL |

六个 PV 使用相同 hostname 节点亲和性，三个应用 PVC 把整个后端 Pod 调度到存储 Worker，三个数据库 PVC 把对应 StatefulSet Pod 调度到同一 Worker。Web、SQS、Keycloak 和初始化 Job 可落在这台或其他 Worker，通过 Service 连接。所有目录参考容量合计 95Gi，实际路径可由 local.root 调整，具体权限及准备命令见 [静态存储手册](STATIC_STORAGE.md)。

同节点六个 PV 共享持久盘和节点故障域。节点故障会同时影响后端及三个数据库，恢复依赖原盘恢复或一致性备份迁移。Keycloak 本身没有数据 PVC，身份数据存于 PostgreSQL。当前 SQS 使用内存，重启会丢失未完成队列消息。当前配置不承诺高可用。

## 首装访问和初始化

现有首次部署通过运维机端口转发访问 Web 的 8080、后端 OIDC 转发端口 8081 和 MCP 的 8000。Web Service 为集群内入口，Nginx 通过 /local-api 代理到 API Service。企业域名 Ingress、外部 MCP Service 和 OIDC issuer 适配须单独完成，图中不将其画成已交付能力。

先准备六组 PV/PVC 和 ConfigMap/Secret，启动三个数据库及 Keycloak，运行 coa-infra-bootstrap，初始化成功后部署后端、Web 和 SQS，再完成首次 Scan → Model → Serve 验收。初始化 Job 不挂载六个数据卷，通过服务接口创建表、桶和身份信息。完整命令见 [首次部署入口](../../FIRST_DEPLOY.md) 和 [基础设施手册](INFRASTRUCTURE.md)。
