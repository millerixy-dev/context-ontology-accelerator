# COA 自托管 Kubernetes 历史图链路模板

当前 SDM 主线请先读 [SDM / TTL 活动部署指南](../../sdm-rdflib/README.md)。本目录 YAML 仍是 JDBC、图发布和 S2/Cypher 装配，不能直接用于最新 SDM 查询。新建历史图链路联调环境可使用[含中间件和初始化的整套清单](../standalone/README.md)。

## 与当前 SDM 主线的差异

- `scan-model.yaml` 未开启 `SDM_DISPATCH`，没有 SDM entry 和专用 worker。镜像的 Dockerfile 及专用 `.dockerignore` 也未包含 `deploy/shared/sdm-connector`；只改环境变量无法启用 SDM。
- Engine 未设置 TTL 部署后端，没有持久化 `INDUCE_OUTPUT_DIR` 和共享 `COA_TTL_RELEASE_ROOT`。须补齐读端确认、ACTIVE 表与发布卷。
- `serve-cypher.yaml`、`serve-cypher.env` 仍使用 `SCL_LOCAL_*`、S2、Fuseki 和图凭据。SDM 使用独立 SQL Serve 与 `SCL_MCPX_*`，不把旧查询 Pod 直接叠加为 SDM 服务。
- 原生 MCP 的 SDM 扩展仍只允许回环监听；Engine 的两个确认地址也需指向回环读端。新的 K8s overlay 需按指南调整 Pod 边界与探针。

下文的部署、资源及验收仅适用于既有图链路。Neo4j 专项暂缓，不是 SDM 上线的前置条件。

这套 Kustomize 清单面向已有中间件的 `coa` 命名空间，部署[三阶段架构](../../../../docs/architecture/coa-self-hosted-extensions.md)中的 JDBC 发现、本体发布和 S2 查询。两个单副本 Deployment 分别管理写入和查询，使用 `Recreate` 避免升级时同时运行两套内存队列或查询状态。基础模板和本目录可独立渲染。

| 工作负载 | 入口与依赖 |
| --- | --- |
| [coa-scan-model](scan-model.yaml) | 控制台或受信网关访问 ClusterIP `coa-scan-model:8337`。HTTP 入口先执行原生授权。扫描、目录、凭据、DataZone、批量评审、图适配器、事件端点和 Engine 共享 Pod 回环网络，Engine 只监听 `127.0.0.1:8001`。 |
| [coa-mcp-cypher](serve-cypher.yaml) | 原生 MCP 在 `127.0.0.1:8000/mcp` 接收请求，通过 `127.0.0.1:8906/invoke` 调用独立 Serve。两个进程只读已激活的 S2 状态，查询进程单独持有 Neo4j 密码。仅提供授权操作员的端口转发入口。 |

**部署边界。** JDBC 目录可以用于本体归纳。原生部署不会创建 S2 发布、导入业务图或授予查询权限。此清单采用 `SCL_LOCAL_*`，仅接管本体发现与显式 Cypher 查询。SDM SQL 的源码入口已实现，仍需另行完成 K8s 装配和真实服务验收；本清单不提供 SQL Serve。Web 静态站点、中间件、业务源、事件消费者和真实 VKG 由部署环境提供。

## 1. 准备镜像

在仓库根目录生成同一提交的 Smithy 产物。使用已构建的 `coa-ontology-engine` 作为[扩展镜像](Dockerfile)的基础，`coa-serve` 必须包含 `lpg-cypher`。当前默认 [CodeArts 构建](../../../../.cloudbuild/build.yml)已改为 SDM 两镜像；本图路线的 Engine、含 lpg-cypher 的 Serve 基础及扩展镜像需按其 Dockerfile 独立构建发布。使用镜像仓库中实际可用的版本替换 `IMAGE_TAG`。

```sh
make generate
COA_IMAGE_REPO=registry-3rd.xhszjs.com/szcx_yypt
COA_IMAGE_TAG=$(git rev-parse HEAD)
docker build -f deploy/enterprise-k8s/neo4j-fuseki/apps/Dockerfile \
  --build-arg ENGINE_IMAGE="$COA_IMAGE_REPO/coa-ontology-engine:$COA_IMAGE_TAG" \
  -t "$COA_IMAGE_REPO/coa-scan-model:$COA_IMAGE_TAG" .
```

构建上下文只包含所需源码和 OpenAPI。离线环境还需镜像化 `serve-cypher.yaml` 中按摘要锁定的 socat，核对目标平台架构并更新引用。

## 2. 绑定已有服务

- [scan-model.env](scan-model.env) 提供服务名和表名示例。设置同一套 ExtendDB 表、区域与索引，初始化命名空间、角色、授权、幂等、扫描任务、资产和本体版本存储。核对各处理器读取的同名表别名，配置控制台来源、Keycloak 实际签发方、JWKS 地址和受众。JDBC 使用完整凭据 ARN，关闭 AI 元数据富化。批量评审队列只驻留在内存，重建前需排空。详见[数据源装配](../../../macos/vs-onto-engine-local/README.md)。
- 模型写端使用独立的 `fuseki-model`，需要可写的 `/coa/query`、`/coa/update` 和 `/coa/data`。准备 S3 兼容桶、支持原生签名的 HTTPS 443 OpenSearch、与模型名及维度匹配的嵌入端点。配置 `VKG_CONSUMER_URL` 接收[事件转发](../../../macos/vs-onto-engine-local/eventbridge_endpoint.py)，核对加载版本。清单不会自动部署哈希嵌入或 VKG 演示替身。
- [serve-cypher.env](serve-cypher.env) 将回环端口 18080、8081、3031、3032 分别映射到授权库、Keycloak 和两个 S2 Fuseki 槽。授权库中的角色、授权及 OIDC 主体绑定必须与该查询环境一致。两个读取槽与模型写端分开维护。回环 OIDC 配置只接受 HTTP 回环签发方与 JWKS 地址，令牌的 `iss` 必须完全相符。转发只解决网络可达性，无法改写签发方。参见[身份配置校验](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_config.py)。
- 两套应用配置都用 `AWS_ENDPOINT_URL` 将没有指定兼容端点的 SDK 默认请求指向回环关闭端口。部署时还需按实际网络限制出站目标，复核无托管端点访问。

## 3. 在 coa 命名空间提供资源

| 资源 | 内容 |
| --- | --- |
| Secret `registry-3rd-pull` | 私有仓库的拉取身份。 |
| Secret `coa-storage` | 仅含 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`。此装配要求同一服务身份可访问所配 ExtendDB、制品桶和签名端点。 |
| Secret `coa-model-writer` | `FUSEKI_DEPLOY_PASSWORD`，仅供写端适配器使用。 |
| Secret `coa-jdbc` | 键名 `jdbc-credentials.json`，按[凭据示例](../../../macos/vs-onto-engine-local/jdbc-credentials.example.json)填写真实的域绑定。初始化容器复制至内存卷并设为 0600，仅凭据端点读取。 |
| Secret `coa-query-reader` | 仅含 `COA_AUTH_ACCESS_KEY_ID`、`COA_AUTH_SECRET_ACCESS_KEY`、`COA_VS01_READER_PASSWORD`。 |
| Secret `coa-graph-reader` | `COA_VS01_QUERY_PASSWORD`，与图注册表中的 `password_env` 一致。使用独立的只读查询账号。 |
| PVC `coa-s2-state` | 已按 [S2 核验与激活流程](../../../macos/vs01/s2/README.md)准备的可读卷。卷根包含 `control.sqlite3` 和配套发布文件，路径为 `/var/lib/coa/state`。挂载前核对发布与图代次，空卷无法提供查询。 |
| ConfigMap `coa-s2-query` | 七个文件都挂载到 `/etc/coa/local-query`。身份文件为 `oidc.json`、`trust.json`。其余五个为 [查询配置](../../../macos/vs02a/local-query-config.example.json)、[图注册表](../../../macos/vs02a/graph-registry.example.json)、[查询授权](../../../macos/vs02a/query-grants.example.json)、`activation-proof.json`、`query-proof.json`。按查询配置中的实际文件名去掉 `.example`。注册表使用实际 Bolt 目标及与其匹配的只读证明。 |

## 4. 渲染与验收

在环境专用的配置副本中调整地址、镜像和资源名。下列命令仅生成清单和执行校验。最后一条需要目标集群的访问权限。

```sh
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/apps | sed "s/:IMAGE_TAG/:${COA_IMAGE_TAG:?set COA_IMAGE_TAG}/g" > coa-self-hosted.yaml
kubectl apply --dry-run=server -f coa-self-hosted.yaml
```

部署后按以下顺序核对。配置文件或 Secret 轮换后，重建使用该配置的 Pod，重新核验身份和生效版本。

1. 确认 `coa-scan-model` 的 API `/ping`、Engine `/health` 和内部监听正常。另查 Engine `/readiness` 的图、向量、嵌入和描述模型各项结果，HTTP 200 仍可能是 `degraded`。
2. 使用受权用户完成 PostgreSQL 扫描和评审。确认只有获批资产进入归纳。验证本体 A → B → A、在线图、`latest/` 和消费者重载版本，并验证跨域拒绝。
3. 用 `kubectl -n coa port-forward deployment/coa-mcp-cypher 8000:8000` 连接原生 MCP。按[验收样例](../../../macos/native-mcp-local/README.md)验证活动本体发现、O001 只返回已授权字段、O003 被拒且无业务读取。重建 Pod 后核对相同发布和激活记录。
4. 回退时先停止相关流量，再恢复上一版已渲染的清单及匹配的配置。保留外部表、桶、图及状态卷。回退应用镜像不会回退本体或业务图版本。
