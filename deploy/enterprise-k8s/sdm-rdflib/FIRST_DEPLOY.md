# yypt-dev 首次部署

可直接转交运维的 Worker、持久盘及六组 PV/PVC 执行清单见 [运维存储准备清单](first-deploy/yypt-dev/OPS_STORAGE_HANDOFF.md)。

当前采用 [六个专用静态 PV 方案](first-deploy/yypt-dev/STATIC_STORAGE.md)：六个卷全部使用同一 Linux amd64 Worker 的 ext4/xfs 持久盘专用目录，全部带相同 nodeAffinity；不要求 StorageClass。先由管理员准备目录并预绑定六个 PVC，再运行 CD。

CodeArts 参数表、CD 工具镜像与可直接粘贴的完整命令见 [Rancher 首次部署配置](first-deploy/yypt-dev/RANCHER_FIRST_DEPLOY.md)。

完整内网基础设施首装请从 [基础设施与初始化入口](first-deploy/yypt-dev/INFRASTRUCTURE.md) 执行，包含 ExtendDB、SeaweedFS、Keycloak、PostgreSQL 和 socat 的内网镜像、配置生成、表/桶/身份初始化。下文资源清单及业务验收供核对。

本方案针对 SDM + RDFLib、linux/amd64、两个业务镜像、full 装配。首次创建资源后，日常镜像升级使用 [Rancher CD](BUILD.md#rancher-cd-镜像升级)。本文件及参考 overlay 已提供，尚未在目标集群验收。不得把构建成功等同于依赖服务、身份配置及真实业务链路验收。

## 部署拓扑与交付边界

节点、Pod、业务容器、数据库及六个 local PV 的连接见 [UML 部署图](first-deploy/yypt-dev/DEPLOYMENT.md)。完整首装包含 7 个常驻 Pod、14 个常驻容器，初始化 Job 另计。

命名空间为 yypt-dev。Deployment coa-sdm-ttl 采用单副本 Recreate，包含六个后端容器 api、sdm-worker、review-worker、engine、mcp、sql，以及 auth-db、oidc 两个 socat 转发容器。Deployment coa-sdm-web 包含一个 web 容器。Service coa-sdm-api 的端口为 8337，coa-sdm-web 的端口为 8080。yypt-dev 另有单副本 Deployment/Service coa-sdm-sqs，使用同一后端镜像运行项目内置队列，不增加镜像类型。共三个 Deployment、十个常驻容器。三个应用 RWO PVC 由同一个后端 Pod 使用。infra/ 另提供三套 StatefulSet 数据 PVC。升级会中断后端服务，当前方案不承诺高可用。

集群需要 Linux amd64 节点、按静态方案准备好的六个专用 PV/PVC，以及访问镜像仓库的网络。静态方案显式 storageClassName=""；选择保留的动态模式时才需要真实 StorageClass/CSI。应用目录须允许 UID/GID 1000 写入，数据库目录按各自 UID/GID 准备。Web 使用 UID 101。选择存储类别时确认快照、扩容和回收策略，容量 10/20/5 Gi 是本次参考值，按实际数据调整。动态 WaitForFirstConsumer 存储在 Pod 调度前保持 Pending 属于正常情况；本次静态 PV 已显式预绑定，不使用该等待模式，CD 要求六个 PVC 事先 Bound。

下列依赖需在部署前核对。ExtendDB、SeaweedFS、Keycloak 和 PostgreSQL 已提供 infra/ 清单，按上述入口先安装；SDM 与模型服务仍由现场提供。

| 依赖 | 需要准备的内容 |
|---|---|
| DynamoDB 兼容存储，例如已验收的 ExtendDB | endpoint、区域、各类表及读写/建表账号，支持条件写、事务、索引等实际调用 |
| S3 兼容对象存储 | endpoint、桶、应用与存储端权限，按实际路径寻址及 TLS 配置 |
| 批量评审队列 | yypt-dev overlay 已内置 coa-sdm-sqs，无需外部 SQS；仅内存存储，正式持久化方案另行配置 |
| OIDC 与授权 | Keycloak/OIDC、客户端、JWKS、OIDC 主体绑定、角色和角色映射表、管理员初始化 |
| SDM | 可达的 HTTPS 地址、受信模型注册表、元数据及 SQL 凭据、模型权限 |
| 内网模型服务 | llm.toml、独立模型密钥、必要时 CA；Model 的模型配置另按实际需求准备 |
| 镜像仓库 | 两个已推送业务镜像及 socat 镜像。yypt-dev 已将 socat 替换为锁定摘要的内网镜像，不需要节点访问公网 |

当前 MCP/SQL 的受信身份配置及探针要求回环 issuer/JWKS，示例为 http://127.0.0.1:8081/realms/coa。先以端口转发完成身份验收。浏览器 runtime-config 的 authority、JWT 的 iss、oidc.json 的 issuer 必须一致。要使用企业域名 Ingress/OIDC，须另行验证或改造此限制；不能直接把公网域名填入现有配置就宣称已支持。首次方案不自动创建 Ingress。

## 完整资源清单

### ConfigMap

| 名称 | 来源及关键内容 |
|---|---|
| coa-sdm-ttl-common | common.env。AWS_REGION、DYNAMODB_REGION、DYNAMODB_TABLE、SOURCES_TABLE、AWS_ENDPOINT_URL_DYNAMODB、AWS_ENDPOINT_URL_S3 等实际公共配置，AWS_EC2_METADATA_DISABLED=true |
| coa-sdm-ttl-query | query.env。AUTH_BACKEND、OIDC_BACKEND 填集群可达的 host:port；COA_AUTH_REGION、COA_AUTH_ROLES_TABLE、COA_AUTH_RRM_TABLE、COA_AUTH_OIDC_BINDING_TABLE、SCL_MCPX_SQL_NAMESPACES |
| coa-sdm-scan-config | scan.env，参考 full/scan-config.example.env，设置全部表名、域、桶、SQS endpoint 和评审队列，移除 REPLACE 占位值 |
| coa-sdm-ttl-identity | oidc.json、trust.json，按目标 realm、客户端、主体绑定配置 |
| coa-sdm-ttl-sql | sql-serve.json、llm.toml、registry.json。配置及注册表不含密钥 |
| coa-sdm-scan-registry | registry.json，与 SQL 使用同一受信模型注册表 |
| coa-sdm-web-runtime | runtime-config.json，参考 full/runtime-config.example.json，apiEndpoint 为 /local-api |
| coa-sdm-ttl-probe-* | Kustomize 自动生成，来源 overlay/readiness.py |
| coa-sdm-full-tools-* | Kustomize 自动生成，来源 full 两个准备/探针脚本 |
| coa-sdm-dev-sqs-* | yypt-dev overlay 自动生成，包含监听、广播 URL、600 秒可见性超时和 API/worker 的队列地址 |
| coa-seaweedfs-filer | infra/ 自动创建，配置 /data/filer 持久化元数据 |
| coa-infra-bootstrap-code-* | bootstrap/ 自动创建，执行完整初始化脚本 |
| coa-sdm-table-bootstrap-* | 建表 overlay 自动生成，来源 scan-tables/prepare_scan_tables.py |

带内容哈希的自动生成 ConfigMap 名称带内容哈希，保留渲染结果中的名称，不手工拼接。

### Secret

| 名称 | 输入文件与用途 |
|---|---|
| coa-registry | dockerconfigjson，企业镜像仓库拉取凭据 |
| coa-sdm-ttl-engine-storage | engine-storage.env，AWS_ACCESS_KEY_ID、AWS_SECRET_ACCESS_KEY，可选 AWS_SESSION_TOKEN，写控制表/修订/制品 |
| coa-sdm-ttl-reader-storage | reader-storage.env，同名 SDK 变量，读 ACTIVE、源、制品和探针 DescribeTable |
| coa-sdm-ttl-auth | auth.env，COA_AUTH_ACCESS_KEY_ID、COA_AUTH_SECRET_ACCESS_KEY，访问授权表 |
| coa-sdm-scan-storage | scan-storage.env，同名 AWS SDK 变量，API、扫描及评审任务所需权限 |
| coa-sdm-table-admin | table-admin.env，临时建表/DescribeTable 权限，不授予业务容器 |
| coa-sdm-ttl-sql-credentials | sql-secrets/ 目录，至少 sdm-api-keys.json 及 llm.toml 引用的模型密钥/CA |
| coa-infra | infra.env，PostgreSQL/Keycloak 与初始业务管理员凭据 |
| coa-seaweedfs-s3 | s3.json，开发对象存储身份 |
| coa-sdm-scan-credentials | scan-secrets/ 目录，至少 sdm-api-keys.json，使用元数据读取身份 |

SDM 密钥文件格式参考 deploy/shared/sdm-connector/api-keys.example.json。SQL Secret 挂载到 /run/secrets/coa，扫描 Secret 挂载到 /run/secrets/coa-scan。模型文件若要求 0600，须按供应方校验要求增加受控复制到内存卷的 initContainer，不能把应用要求未验证的权限当作已经完成。Secret/ConfigMap 的 subPath 文件不会自动轮换，更新后需重建 Pod。

### PVC

| 名称 | 初始容量 | 后端路径和权限 |
|---|---|---|
| coa-sdm-ttl-releases | 10Gi | /var/lib/coa/ttl-releases，Engine 写，MCP/SQL 读 |
| coa-sdm-ttl-revisions | 20Gi | /var/lib/coa/output，Engine 读写 |
| coa-sdm-ttl-state | 5Gi | /var/lib/coa/sdm，扫描 worker 写，SQL 读 |
| data-coa-extenddb-0 | 5Gi | /var/lib/extenddb，UID/GID 65532，SQLite WAL 使用节点本地盘 |
| data-coa-seaweedfs-0 | 50Gi | /data，UID/GID 1000，当前 LevelDB2 filer 同卷持久化于节点本地盘 |
| data-coa-postgres-0 | 5Gi | /var/lib/postgresql/data，UID/GID 999，Keycloak 数据库使用节点本地盘 |

版本/绑定/就绪/主体及凭据范围/真实对账放行证据写入 state 卷。不要创建虚假的 ACTIVE、bindings 或放行证据来使探针通过。versions.json 可以由首次扫描创建；SQL 配置必须预先指定实际的 namespaceId、sourceId、modelCode。因此首次登记源后，可能需要更新 sql-serve.json 的 sourceId 并重建 Pod。

## 首次创建顺序

先执行 [静态存储管理员步骤](first-deploy/yypt-dev/STATIC_STORAGE.md#5-管理员创建六组-pvpvc)，准备六个专用目录及 PV/PVC。完整 PV 名、对应目录、权限与容量见该文档；不直接 apply 含占位符的静态模板。

使用 [内网基础设施安装手册](first-deploy/yypt-dev/INFRASTRUCTURE.md) 中的配置生成、Rancher 临时 kubeconfig、render.py 和 install.sh 完整命令。不要直接先运行只更新镜像的 CD 脚本。

1. 生成私有开发配置，补齐实际 SDM、模型配置和仓库拉取认证。
2. 以 --storage-mode static 和 storage-static.json 渲染五份清单，指定成功推送的业务镜像提交号。管理员先创建 storage-pvs.yaml、storage-claims.yaml 中的六个 PV/PVC，确认 Bound。
3. 创建 ConfigMap/Secret，启动 ExtendDB、SeaweedFS、PostgreSQL、Keycloak。
4. 运行 coa-infra-bootstrap 创建表、索引、TTL、桶、realm、客户端和管理员绑定。
5. 初始化成功后应用 apps.yaml，等待 SQS/Web，检查 API 和 worker。
6. 完成首次源登记与扫描，再等待整个后端就绪。

原 scan-tables Job 仍保留作为仅两张 SDM 表的专项工具；首次完整安装已由 coa-infra-bootstrap 覆盖，不需要重复执行这两个 Job。依赖服务使用单副本持久化，不承诺高可用。存储权限需适配各 StatefulSet 指定的 UID/fsGroup，失败时修正节点/NAS 权限；动态分支才检查 CSI。不修改应用 Pod 为 root。

安装脚本默认使用 kubectl。先按上述入口导出目标集群 kubeconfig；下文的 k 命令可定义为 k() { kubectl "$@"; }。

## 首次扫描、身份和业务验收

在运维机的三个终端分别运行以下端口转发。均只绑定 127.0.0.1。

```bash
/usr/bin/rancher kubectl -n yypt-dev port-forward service/coa-sdm-web 8080:8080
/usr/bin/rancher kubectl -n yypt-dev port-forward deployment/coa-sdm-ttl 8081:8081
/usr/bin/rancher kubectl -n yypt-dev port-forward deployment/coa-sdm-ttl 8000:8000
```

访问 http://127.0.0.1:8080。使用已初始化管理员身份创建/选定业务命名空间，登记受信 SDM 源并完成元数据扫描和审核。业务命名空间 UUID 与 Kubernetes 命名空间 yypt-dev 是不同概念，不能互相代替。

若登记后才得到 sourceId，修改部署侧 sql-serve.json 并更新 coa-sdm-ttl-sql ConfigMap，随后执行 `k -n yypt-dev rollout restart deployment/coa-sdm-ttl`。确认版本文件有对应模型条目；SQL 日志不再停留在 Waiting for the configured SDM scan contract。不要修改 ACTIVE 指针或伪造版本文件。

```bash
k -n yypt-dev rollout status deployment/coa-sdm-sqs --timeout=300s
k -n yypt-dev rollout status deployment/coa-sdm-ttl --timeout=600s
k -n yypt-dev rollout status deployment/coa-sdm-web --timeout=600s
k -n yypt-dev get pods,deployments,services,pvc
k -n yypt-dev exec deployment/coa-sdm-ttl -c api -- python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8337/ping").status)'
k -n yypt-dev exec deployment/coa-sdm-ttl -c engine -- python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8001/health").status)'
```

按 [装配指南](README.md) 完成模型审核/发布/显式部署，验证 MCP describe_schema、显式 SDM SQL 查询、自然语言查询和越权拒绝，并与独立基准对账。就绪检查不代表完整 Scan → Model → Serve 能力均已业务验收。Ingress、自定义域名/TLS 和公众 OIDC 上线在回环限制解决后另行交付。首次验收完成后再启用 deploy-rancher.sh 的日常 CD。

保留成功镜像摘要、渲染清单、配置版本和表/卷快照。回退时使用已验证的前后端镜像组合并等待就绪，涉及数据变更时按快照与迁移方案处理，禁止删除 PVC 作为重试手段。

## yypt-dev 内置 SQS 与批量审核

本次 overlay 在独立 Pod 运行 `python -m sqs_endpoint`，监听 0.0.0.0:8342，广播地址及 REVIEW_QUEUE_URL 均为：

```text
http://coa-sdm-sqs.yypt-dev.svc.cluster.local:8342/000000000000/coa-bulk-review
```

API 和 review-worker 最后引用 coa-sdm-dev-sqs-*，其 AWS_ENDPOINT_URL_SQS、REVIEW_QUEUE_URL 覆盖 scan.env 的示例占位值。scan.env 中可填写上述实际地址以保持一致。其他环境的 full overlay 不启用该服务。服务默认 600 秒可见性超时，适配原生批量审核每页默认 240 秒预算；任务时间可能更长时需按实测调整，超时后可能重复投递，依赖原生幂等处理。该队列支持 SendMessage、ReceiveMessage、DeleteMessage、GetQueueAttributes、GetQueueUrl，不提供完整 SQS 管理 API、认证、DLQ 或复制。NetworkPolicy 仅在 CNI 支持并执行网络策略时生效，不暴露 NodePort/Ingress。

**此为开发验收队列，消息只在内存中。** 不挂载 PVC。队列 Pod 重启、替换或节点故障都会丢消息，扩大副本数会产生多个互不共享的队列，因此固定 replicas=1、Recreate。审核状态和队列消息不具备跨存储原子提交，丢消息后可能有源停留 APPROVING/REJECTING；不要盲目重发或直接修改状态，应核对原任务与资产结果后执行受控恢复。不能用于要求消息持久化和高可用的正式环境。

后端镜像必须包含本次更新后的 sqs_endpoint.py，再用成功构建的完整提交号渲染。无需新增业务镜像或调整现有 8 行构建参数。复用同一个后端镜像表示渲染后的三个 Deployment 均使用同批应用代码。已有环境加入该 overlay 时，首次需 apply 完整清单，单纯 set image 不会创建队列或更新 envFrom。日常 deploy-rancher.sh 仍只升级两个业务 Deployment，避免每次发布都清空开发队列；需要升级队列代码时先确认没有排队及处理中任务，再受控更新 coa-sdm-sqs 的 sqs 容器镜像。此过程仍有丢消息风险，不宣称零丢失。

部署后可从 API 容器验证队列路径和 API（仅查询属性，不消费真实审核消息）：

```bash
k -n yypt-dev exec deployment/coa-sdm-ttl -c api -- python -c 'import os,boto3; c=boto3.client("sqs"); q=os.environ["REVIEW_QUEUE_URL"]; print(c.get_queue_url(QueueName="coa-bulk-review")["QueueUrl"]); print(c.get_queue_attributes(QueueUrl=q,AttributeNames=["ApproximateNumberOfMessages"]))'
```

随后在控制台对测试源执行 Approve source 或 Reject source，观察 API 入队、review-worker 完成以及源/表/列审核状态。验证批量审核恢复行为时使用独立测试源，不向正式评审队列随意发送探针消息。内存队列丢失测试需在隔离环境执行。

本机已验证队列协议、可见性超时后重投、处理成功确认及处理失败不确认。目标集群的真实部署和审核业务验收仍需运行本文件指令后记录。
