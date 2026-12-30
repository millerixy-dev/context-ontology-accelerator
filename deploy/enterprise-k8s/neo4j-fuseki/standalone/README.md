# COA 历史图链路整套自托管联调

当前 SDM / TTL 主线见 [SDM 部署指南](../../sdm-rdflib/README.md)。本目录保留既有 JDBC / 图发布 / S2 联调编排，以下数量、容量、初始化和验收均按这套 YAML 计算。

`standalone-activated` 仅将 `coa-mcp-cypher` 从 0 调为 1，不会创建 SDM entry、专用扫描任务表、SDM worker、TTL 发布共享卷或 SQL Serve。`bootstrap.py` 初始化的 9 张表也不包含 SDM 专用扫描与目录表或 OIDC 主体绑定表。不能把初始化 Job 成功或 S2 查询成功作为 SDM 可用的证据。新建 SDM overlay 时应按需选择中间件；Neo4j 和 S2 双槽不是 SDM 的前置依赖。Model 侧依赖需按实际工作台后端另行核对。

从空命名空间搭建单副本联调环境。清单复用[应用层](../apps/README.md)，增加中间件、持久卷、凭据和首次初始化。所有资源都在 `coa-standalone`。已有中间件的环境可单独使用应用层入口。

## 编排拓扑

![COA 自托管 K8s 拓扑。左侧为 Scan 和 Model 共用的 Pod、初始化 Job 和独立的 Serve Pod。右侧为各自访问的 Service、工作负载与持久卷。](../../../../docs/architecture/diagrams/coa-k8s-standalone.svg)

[放大查看拓扑图](../../../../docs/architecture/diagrams/coa-k8s-standalone.svg) · [首次部署清单](kustomization.yaml) · [启用查询后的清单](../standalone-activated/kustomization.yaml)

**从左向右读图。** 左侧每个大框代表一个工作负载，内框是同一 Pod 的容器。箭头从 Pod 边界指向依赖，虚线表示启动等待。右侧每个 Service 通过标签选择同名工作负载的 Pod。端口不同的地方按“Service 端口 → 容器端口”标注。

- **首次启动**　[初始化 Job](bootstrap.yaml)向 ExtendDB 建表、向 SeaweedFS 建桶。[写端 Pod](../apps/scan-model.yaml) 的第二个初始化容器检查完成标记和制品桶，检查通过后才启动 10 个常驻容器。Job 完成后退出。
- **日常使用**　控制台经 `svc/coa-scan-model:8337` 访问 API。扫描、评审和本体引擎共享 Pod 网络与生命周期，重建该 Pod 会同时影响 Scan 和 Model。中间件各自独立运行。
- **启用查询**　[查询 Pod](../apps/serve-cypher.yaml) 从 0 调至 1 副本，通过四个回环转发容器访问 Keycloak、ExtendDB 和两个 Fuseki 查询槽。它直接只读挂载 S2 卷。发布到 `fuseki-model` 后仍需完成[查询激活](#5-有业务图和激活证明后启用-serve)。

**如何核对数量**　初始化 Job 结束且工作负载就绪后，首次部署有 14 个常驻 Pod，启用查询后有 15 个。两套清单均有 14 个 ClusterIP Service，MCP 通过端口转发直连 Pod。9 个 StatefulSet 各通过卷模板申请 1 个 PVC，另有 1 个独立的 S2 PVC。

## 服务与数据

| 阶段 | 集群内入口 | 持久状态与边界 |
| --- | --- | --- |
| 身份与授权 | [Keycloak](identity.yaml) `keycloak:8081`，`keycloak-db:5432` | Keycloak 使用自己的 PostgreSQL 16，首次导入 Realm 和 PKCE 客户端。COA 角色和授权存于 ExtendDB。 |
| 共享存储 | [ExtendDB 和 SeaweedFS](storage.yaml) `extenddb:8000`、`seaweedfs:8333` | ExtendDB Dev 使用 SQLite，Service 转发到 18080。SeaweedFS 仅开放 S3 端口，保存版本制品与 `latest/`。 |
| Scan | [PostgreSQL](jdbc.yaml) `jdbc-postgres:5432`，应用 `coa-scan-model:8337` | 独立的 `pc_insurance` 样例库，五张表，只读账号。凭据、扫描、目录、资产和评审端点在应用 Pod 内。批量评审队列驻留内存。 |
| Model | [Fuseki](rdf.yaml) `fuseki-model:3030`，[OpenSearch](search.yaml) `opensearch:9200` | 写端使用独立 TDB2 数据集 `coa`。向量索引使用独立卷。 |
| Model 适配器 | [embedding、vkg-consumer、vkg-demo](adapters.yaml) 分别监听 8183、8335、8336 | 确定性向量用于接口联调。消费者校验部署事件、制品和重载版本。真实语义嵌入、生成模型、Ontop 和 SDM SQL 需另外接入。 |
| Serve | [Fuseki 双槽](rdf.yaml) `fuseki-a:3030`、`fuseki-b:3030`，[Neo4j](graph.yaml) `neo4j:7687` | 两份独立的 TDB2 卷、一个业务图卷和 `coa-s2-state`。MCP 仅在业务图和 S2 激活后启用。 |

**使用范围**　本方案使用开发版 ExtendDB、Keycloak 开发模式、关闭安全插件的 OpenSearch 和单实例存储。仅用于隔离且可信的联调环境。使用支持 [NetworkPolicy](network.yaml) 的 CNI，限制命名空间内建 Pod、改标签、读 Secret、执行命令和端口转发的权限。策略只约束中间件入站。生产环境需单独配置高可用、TLS、独立最小权限账号、密钥轮换和备份恢复。避免将本方案直接暴露到公网。

## 1. 准备集群和镜像

从仓库根目录执行。需要 Python 3.10+、带 Kustomize 的 kubectl、可动态供应 RWO 的默认 StorageClass、集群 DNS 和能执行网络策略的 CNI。九个 StatefulSet 加 S2 卷合计申请 82 GiB。OpenSearch 所在节点预先检查 `vm.max_map_count` 至少为 262144。核对当前集群、可用容量和镜像平台。

```sh
kubectl config current-context
kubectl get storageclass
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/standalone | awk '$1 == "image:" {print $2}' | sort -u
```

按[应用镜像构建说明](../apps/README.md#1-准备镜像)准备同一版本的 `coa-scan-model` 和含 `lpg-cypher` 的 `coa-serve`，由发布流程推送至配置的仓库。为当前终端设置实际的 `COA_IMAGE_TAG`。离线集群需同时镜像上面列出的所有公共镜像并调整清单中的引用。Web 静态站点可单独使用仓库的 [Web 配置](../../../../packages/web-app/public/runtime-config.json)。

## 2. 仅首次安装时生成凭据

先确认目标命名空间为空或尚未创建。由集群管理员在该命名空间内提供私有仓库拉取 Secret `registry-3rd-pull`。仅为本环境生成一次安装文件。

```sh
export NS=coa-standalone
export COA_HOME="$HOME/.config/coa-standalone"
umask 077
mkdir -p "$COA_HOME"
kubectl apply -f deploy/enterprise-k8s/neo4j-fuseki/standalone/namespace.yaml
kubectl -n "$NS" get secret registry-3rd-pull -o name
python3 deploy/enterprise-k8s/neo4j-fuseki/standalone/prepare.py "$COA_HOME/inputs.json"
kubectl create -f "$COA_HOME/inputs.json"
```

[prepare.py](prepare.py) 在仓库外独占创建权限为 0600 的文件，生成随机密码、S3 身份、Shiro 配置、JDBC 凭据、初始业务域 UUID、Keycloak Realm 和样例 SQL。文件含明文凭据，需加密保管。不要打印、提交或在升级时重新生成。通过受控凭据工具从 `coa-keycloak-realm` 的 Realm JSON 取出 `coa-operator` 的临时密码，首次登录立即更改。独立的 `kc-admin` 使用 `coa-keycloak-admin`，仅管理 Keycloak。

## 3. 部署并检查初始化

```sh
set -o pipefail
export COA_STACK=deploy/enterprise-k8s/neo4j-fuseki/standalone
kubectl kustomize "$COA_STACK" | sed "s/:IMAGE_TAG/:${COA_IMAGE_TAG:?set COA_IMAGE_TAG}/g" > "$COA_HOME/stack.yaml"
kubectl apply --dry-run=server -f "$COA_HOME/stack.yaml"
kubectl apply -f "$COA_HOME/stack.yaml"
kubectl -n "$NS" wait --for=condition=complete job/coa-initialize --timeout=15m
kubectl -n "$NS" logs job/coa-initialize
kubectl -n "$NS" rollout status statefulset --timeout=10m
kubectl -n "$NS" rollout status deployment --timeout=10m
kubectl -n "$NS" get pods,svc,pvc
```

[初始化 Job](bootstrap.yaml) 执行 [bootstrap.py](bootstrap.py)，建立或核对 9 张表、二级索引、TTL 和制品桶。首次通过同一个事务写入 7 条 Cedar 策略、`insurance` 命名空间、初始平台管理员和域所有者授权、完成标记。后续运行不会补回已撤销的授权。表结构或安装标识不匹配时检查原始配置和备份。应用的初始化容器只检查桶与完成标记，等待期间可能短暂重试。

Keycloak 和两个 PostgreSQL 实例只在首次建库或 Realm 缺失时导入对应内容。更新 Secret 不会自动替换数据库中的账号密码。若安装中断，先看 Job、Pod 事件与 PVC 状态，核实已创建的输入资源，使用同一份私有文件补齐缺项。

## 4. 验收 Scan 与 Model

分别在两个终端执行端口转发，使用下列回环地址以匹配签发方、回调和 CORS。

```sh
kubectl -n coa-standalone port-forward svc/keycloak 8081:8081
kubectl -n coa-standalone port-forward svc/coa-scan-model 8337:8337
```

1. 检查 `http://127.0.0.1:8337/ping`。在 `http://127.0.0.1:5173` 的 Web 端以 `coa-operator` 登录。原生客户端为 `coa-native-web`，回调为 `/authenticate/`。签发方为 `http://127.0.0.1:8081/realms/coa-local-test`，受众为 `coa-local-api`。增加其他用户前，限制普通用户修改作为授权标识的邮箱。
2. 在 `insurance` 下使用 `jdbc-postgres:5432/pc_insurance`、`public`、TLS 与[凭据示例](../../../macos/vs-onto-engine-local/jdbc-credentials.example.json)中完整的 ARN。关闭 AI 元数据富化。扫描应发现五张表，验证跨域拒绝和评审后才可归纳。示例库使用启动时生成的自签名证书。
3. 验证 Engine 的 `/readiness` 各依赖项，记录降级原因。完成本体 A → B → A 发布部署，检查写端命名图、桶中 `latest/`、消费者及 VKG 的版本一致性。写端发布不会自动激活 S2。

```sh
kubectl -n "$NS" exec deployment/coa-scan-model -c ontology -- python -c '
import urllib.request
for url in ["http://127.0.0.1:8001/readiness", "http://opensearch:9200/_cluster/health", "http://vkg-consumer:8335/health", "http://vkg-demo:8336/health"]:
    print(url, urllib.request.urlopen(url, timeout=10).read().decode())'
```

## 5. 有业务图和激活证明后启用 Serve

首次部署 `coa-mcp-cypher` 为 0 副本。默认 Neo4j Community 供导入联调，管理员账号不能作为独立只读证明。正式激活需配置支持独立验收和查询账号的图实例。内置实例不能满足该条件时，使用已授权的相应版本或外部图实例。不要将 `coa-neo4j` 的管理员凭据复制给 Serve。

1. 按 [S2 核验与激活流程](../../../macos/vs01/s2/README.md) 准备业务图、发布、只读证据和状态目录。两个 Fuseki 槽默认使用 `online.ttl`，仅在非活动槽装载期间将该槽切到 `candidate.ttl` 并重建，使用 `coa-fuseki-s2` 对应部署身份写入，恢复在线配置后验证读取成功、更新被拒。查询 Pod 内槽地址为 `127.0.0.1:3031` 和 `127.0.0.1:3032`。在查询停止时把核验过的完整状态目录恢复到 `coa-s2-state` 卷根，包含 `control.sqlite3` 和配套制品。
2. 按[查询挂载契约](../apps/README.md)在同一命名空间创建 `coa-s2-query` 的七个文件和 `coa-graph-reader` 的独立只读密码。图注册表、证明和实际 Bolt 服务应一致。按[查询部署说明](../../../macos/vs02a/README.md)配置真实授权，使用 `coa-auth user` 与 `coa-auth oidc bind` 登记主体和经过验证的签发方、主体标识。MCP 使用 `coa-local-mcp`，回调为 `http://127.0.0.1:8902/callback`。Web 平台管理员权限与 MCP 查询授权分开维护。
3. 使用[激活入口](../standalone-activated/kustomization.yaml)替换第 3 节的 `COA_STACK`，保留相同镜像版本和输入文件，重新渲染、校验和应用。此入口仅把 MCP 调到一个副本。后续升级继续使用该入口。

```sh
export COA_STACK=deploy/enterprise-k8s/neo4j-fuseki/standalone-activated
kubectl kustomize "$COA_STACK" | sed "s/:IMAGE_TAG/:${COA_IMAGE_TAG:?set COA_IMAGE_TAG}/g" > "$COA_HOME/activated.yaml"
kubectl apply --dry-run=server -f "$COA_HOME/activated.yaml"
kubectl apply -f "$COA_HOME/activated.yaml"
kubectl -n "$NS" rollout status deployment/coa-mcp-cypher --timeout=5m
kubectl -n "$NS" port-forward deployment/coa-mcp-cypher 8000:8000
```

按 [MCP 验收说明](../../../macos/native-mcp-local/README.md)验证本体发现、授权查询、越权拒绝与重启后代次一致性。

## 6. 升级、恢复与回退

- 先停止写流量并排空评审队列，保留上一版渲染文件、镜像摘要和对应配置。对 ExtendDB、SeaweedFS、两个 PostgreSQL、三个 Fuseki、OpenSearch、Neo4j 及 S2 状态做一致性备份，单独备份凭据。定期在隔离环境演练恢复。
- Job 的 Pod 模板不可变。镜像或初始化配置变化时，确认旧 Job 已结束并保存日志，再运行 `kubectl -n "$NS" delete job coa-initialize`，然后校验并应用目标版本。使用原有私有输入，核对初始化结果和存储标识。更新 Secret 后按依赖关系重建相应 Pod。
- 仅停用查询可恢复同版本的 `standalone` 清单。回退应用使用上一版清单和配套配置，必要时按同一备份时点恢复数据、S2 和业务图，再核对授权与发布版本。删除整个命名空间可能导致卷及底层数据被回收。
