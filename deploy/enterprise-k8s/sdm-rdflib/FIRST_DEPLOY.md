# yypt-dev 首次部署

本方案针对 SDM + RDFLib、linux/amd64、两个业务镜像、full 装配。首次创建资源后，日常镜像升级使用 [Rancher CD](BUILD.md#rancher-cd-镜像升级)。本文件及参考 overlay 已提供，尚未在目标集群验收。不得把构建成功等同于依赖服务、身份配置及真实业务链路验收。

## 部署拓扑与交付边界

命名空间为 yypt-dev。Deployment coa-sdm-ttl 采用单副本 Recreate，包含六个后端容器 api、sdm-worker、review-worker、engine、mcp、sql，以及 auth-db、oidc 两个 socat 转发容器。Deployment coa-sdm-web 包含一个 web 容器。Service coa-sdm-api 的端口为 8337，coa-sdm-web 的端口为 8080。yypt-dev 另有单副本 Deployment/Service coa-sdm-sqs，使用同一后端镜像运行项目内置队列，不增加镜像类型。共三个 Deployment、十个常驻容器。三个 RWO PVC 由同一个后端 Pod 使用。升级会中断后端服务，当前方案不承诺高可用。

集群需要 Linux amd64 节点、可用 StorageClass、允许非 root UID/GID 1000 写入卷的 CSI，以及访问镜像仓库的网络。Web 使用 UID 101。选择存储类别时确认快照、扩容和回收策略，容量 10/20/5 Gi 是本次参考值，按实际数据调整。WaitForFirstConsumer 存储在 Pod 调度前保持 Pending 属于正常情况。

下列依赖需在部署前核对。除 yypt-dev 内置评审队列外，其余服务由企业已有基础设施提供，本 overlay 不会安装。

| 依赖 | 需要准备的内容 |
|---|---|
| DynamoDB 兼容存储，例如已验收的 ExtendDB | endpoint、区域、各类表及读写/建表账号，支持条件写、事务、索引等实际调用 |
| S3 兼容对象存储 | endpoint、桶、应用与存储端权限，按实际路径寻址及 TLS 配置 |
| 批量评审队列 | yypt-dev overlay 已内置 coa-sdm-sqs，无需外部 SQS；仅内存存储，正式持久化方案另行配置 |
| OIDC 与授权 | Keycloak/OIDC、客户端、JWKS、OIDC 主体绑定、角色和角色映射表、管理员初始化 |
| SDM | 可达的 HTTPS 地址、受信模型注册表、元数据及 SQL 凭据、模型权限 |
| 内网模型服务 | llm.toml、独立模型密钥、必要时 CA；Model 的模型配置另按实际需求准备 |
| 镜像仓库 | 两个已推送业务镜像及 socat 镜像。socat 当前仍引用清单中的公网摘要，节点必须能拉取，或先同步到内网并在渲染步骤指定 SOCAT_IMAGE |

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
| coa-sdm-table-bootstrap-* | 建表 overlay 自动生成，来源 scan-tables/prepare_scan_tables.py |

四类自动生成的 ConfigMap 名称带内容哈希，保留渲染结果中的名称，不手工拼接。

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
| coa-sdm-scan-credentials | scan-secrets/ 目录，至少 sdm-api-keys.json，使用元数据读取身份 |

SDM 密钥文件格式参考 deploy/shared/sdm-connector/api-keys.example.json。SQL Secret 挂载到 /run/secrets/coa，扫描 Secret 挂载到 /run/secrets/coa-scan。模型文件若要求 0600，须按供应方校验要求增加受控复制到内存卷的 initContainer，不能把应用要求未验证的权限当作已经完成。Secret/ConfigMap 的 subPath 文件不会自动轮换，更新后需重建 Pod。

### PVC

| 名称 | 初始容量 | 后端路径和权限 |
|---|---|---|
| coa-sdm-ttl-releases | 10Gi | /var/lib/coa/ttl-releases，Engine 写，MCP/SQL 读 |
| coa-sdm-ttl-revisions | 20Gi | /var/lib/coa/output，Engine 读写 |
| coa-sdm-ttl-state | 5Gi | /var/lib/coa/sdm，扫描 worker 写，SQL 读 |

版本/绑定/就绪/主体及凭据范围/真实对账放行证据写入 state 卷。不要创建虚假的 ACTIVE、bindings 或放行证据来使探针通过。versions.json 可以由首次扫描创建；SQL 配置必须预先指定实际的 namespaceId、sourceId、modelCode。因此首次登记源后，可能需要更新 sql-serve.json 的 sourceId 并重建 Pod。

## 部署前准备文件

在运维机或有源码的受控 CD 节点执行。需要 Bash、Rancher CLI、Python 3 和 PyYAML（可复用项目 .venv）。不要把带密钥的配置目录放进 Git 或 Docker 构建上下文。

```bash
set +x
set -euo pipefail
cd /实际路径/context-ontology-accelerator
export ROUTE="$PWD/deploy/enterprise-k8s/sdm-rdflib"
export COA_CONFIG_DIR="$HOME/.config/coa/yypt-dev"
export COA_OUTPUT_DIR="$HOME/.local/state/coa/yypt-dev-release"
mkdir -p "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets" "$COA_OUTPUT_DIR"
chmod 700 "$COA_CONFIG_DIR" "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets" "$COA_OUTPUT_DIR"
cp "$ROUTE/full/scan-config.example.env" "$COA_CONFIG_DIR/scan.env"
cp "$ROUTE/full/runtime-config.example.json" "$COA_CONFIG_DIR/runtime-config.json"
cp deploy/shared/sdm-connector/sql-serve.example.json "$COA_CONFIG_DIR/sql-serve.json"
```

仅首次执行上述复制，保留后续已填写文件。还需按前两节准备 common.env、query.env、oidc.json、trust.json、llm.toml、registry.json、dockerconfigjson、五份凭据 env 文件和两个 secrets 子目录。dockerconfigjson 是企业批准的 Docker 登录配置，内容需包含 registry-3rd.xhszjs.com 的可用拉取认证。

sql-serve.json 中的 registryPath 改为 /etc/coa/sql/registry.json，versionManifestPath、bindingManifestPath、readinessStorePath、subjectScopePath、credentialScopePath、releaseEvidencePath 都指向 /var/lib/coa/sdm/ 下的相应文件。llm.toml 挂载路径为 /etc/coa/sql/llm.toml。SQL 服务允许客户端当前固定为 coa-local-mcp，OIDC/trust 和调用方保持一致。单模型配置 federationModels 保持 []。其他表、源、命名空间和 OIDC 主体使用目标环境实际值。

建表之前由存储管理员初始化现有控制/授权/扫描 schema、索引、角色和管理员绑定。现有 scan-tables Job **只创建** SDM_SCAN_JOBS_TABLE（PK/SK，ByNamespace 索引）和 SDM_CONNECTOR_CATALOGS_TABLE（catalogName）。它不会创建 DYNAMODB_TABLE、SOURCES_TABLE、ROLES_TABLE、RESOURCE_ROLE_MAPPINGS_TABLE、NAMESPACES_TABLE、SOURCE_SCAN_JOBS_TABLE、IDEMPOTENCY_TABLE、DATAZONE_ASSETS_TABLE、OIDC binding 表，也不会创建 S3 桶和角色种子。yypt-dev 的内置 SQS 队列随进程启动，无需 CreateQueue。各表 schema 以对应服务及经验证的基础设施模板为准，不用统一 PK/SK 代替。首次一键创建全部外部存储和身份资源的企业初始化器尚未实现，这是执行下列命令前需要补齐的部署输入。

## 登录与创建配置

COMMIT_ID 填成功构建并推送的业务镜像标签，不一定等于本文档最新提交。STORAGE_CLASS 填集群已有的存储类别。若 socat 已镜像到内网，设置 SOCAT_IMAGE 为已验证的 amd64 地址/摘要。

```bash
: "${rancherToken:?设置 Rancher 机密变量}"
: "${COMMIT_ID:?设置成功构建的完整镜像提交号}"
: "${STORAGE_CLASS:?选择已有 StorageClass}"
export COMMIT_ID STORAGE_CLASS
export COA_IMAGE_PREFIX=registry-3rd.xhszjs.com/szcx_yypt
printf '1\n' | /usr/bin/rancher login https://rancher2.xhsceis.com/v3 --token "$rancherToken"
/usr/bin/rancher context switch c-j8hlp:p-jrkdz
k() { /usr/bin/rancher kubectl "$@"; }
k get namespace yypt-dev
k get nodes -l kubernetes.io/arch=amd64
k get storageclass "$STORAGE_CLASS"

for resource in common query scan; do
  test -s "$COA_CONFIG_DIR/$resource.env"
done
for file in oidc.json trust.json sql-serve.json llm.toml registry.json runtime-config.json dockerconfigjson; do
  test -s "$COA_CONFIG_DIR/$file"
done
for name in engine-storage reader-storage auth scan-storage table-admin; do
  test -s "$COA_CONFIG_DIR/$name.env"
done

k -n yypt-dev create configmap coa-sdm-ttl-common --from-env-file="$COA_CONFIG_DIR/common.env" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-ttl-query --from-env-file="$COA_CONFIG_DIR/query.env" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-scan-config --from-env-file="$COA_CONFIG_DIR/scan.env" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-ttl-identity --from-file="$COA_CONFIG_DIR/oidc.json" --from-file="$COA_CONFIG_DIR/trust.json" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-ttl-sql --from-file="$COA_CONFIG_DIR/sql-serve.json" --from-file="$COA_CONFIG_DIR/llm.toml" --from-file="$COA_CONFIG_DIR/registry.json" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-scan-registry --from-file="$COA_CONFIG_DIR/registry.json" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create configmap coa-sdm-web-runtime --from-file="$COA_CONFIG_DIR/runtime-config.json" --dry-run=client -o yaml | k apply -f -

k -n yypt-dev create secret generic coa-registry --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson="$COA_CONFIG_DIR/dockerconfigjson" --dry-run=client -o yaml | k apply -f -
for mapping in ttl-engine-storage:engine-storage ttl-reader-storage:reader-storage ttl-auth:auth scan-storage:scan-storage table-admin:table-admin; do
  k -n yypt-dev create secret generic "coa-sdm-${mapping%%:*}" --from-env-file="$COA_CONFIG_DIR/${mapping#*:}.env" --dry-run=client -o yaml | k apply -f -
done
k -n yypt-dev create secret generic coa-sdm-ttl-sql-credentials --from-file="$COA_CONFIG_DIR/sql-secrets/" --dry-run=client -o yaml | k apply -f -
k -n yypt-dev create secret generic coa-sdm-scan-credentials --from-file="$COA_CONFIG_DIR/scan-secrets/" --dry-run=client -o yaml | k apply -f -
```

以上 context 沿用当前 Rancher 示例，执行前核对该项目管理 yypt-dev。命名空间若不存在，由有命名空间创建权限的操作员执行 `k create namespace yypt-dev`，并按 Rancher 项目规范关联；不自动把新命名空间关联到未知项目。

## 渲染、检查与部署

先渲染文件，再统一替换镜像和 StorageClass。建表 Job 也使用本次后端镜像和相同 imagePullSecrets。

```bash
k kustomize "$ROUTE/first-deploy/yypt-dev" > "$COA_OUTPUT_DIR/full.raw.yaml"
k kustomize "$ROUTE/scan-tables" > "$COA_OUTPUT_DIR/tables.raw.yaml"
.venv/bin/python - <<'PY'
import os
from pathlib import Path
import yaml

out = Path(os.environ["COA_OUTPUT_DIR"])
prefix, tag = os.environ["COA_IMAGE_PREFIX"], os.environ["COMMIT_ID"]
for source, target in (("full.raw.yaml", "full.yaml"), ("tables.raw.yaml", "tables.yaml")):
    docs = list(yaml.safe_load_all((out / source).read_text()))
    for obj in docs:
        obj.setdefault("metadata", {})["namespace"] = "yypt-dev"
        if obj["kind"] == "PersistentVolumeClaim":
            obj["spec"]["storageClassName"] = os.environ["STORAGE_CLASS"]
        pod = obj.get("spec", {}).get("template", {}).get("spec", {})
        if pod:
            pod["imagePullSecrets"] = [{"name": "coa-registry"}]
        for container in pod.get("containers", []):
            for name in ("coa-sdm-backend", "coa-sdm-web"):
                if container["image"] == name + ":local":
                    container["image"] = f"{prefix}/{name}:{tag}"
            if container["name"] in ("auth-db", "oidc") and os.environ.get("SOCAT_IMAGE"):
                container["image"] = os.environ["SOCAT_IMAGE"]
    (out / target).write_text(yaml.safe_dump_all(docs, sort_keys=False))
PY
k -n yypt-dev apply --dry-run=server -f "$COA_OUTPUT_DIR/tables.yaml"
k -n yypt-dev apply --dry-run=server -f "$COA_OUTPUT_DIR/full.yaml"
k -n yypt-dev apply -f "$COA_OUTPUT_DIR/tables.yaml"
k -n yypt-dev wait --for=condition=complete job/coa-sdm-table-bootstrap --timeout=240s
k -n yypt-dev logs job/coa-sdm-table-bootstrap
k -n yypt-dev apply -f "$COA_OUTPUT_DIR/full.yaml"
k -n yypt-dev rollout status deployment/coa-sdm-sqs --timeout=300s
k -n yypt-dev logs deployment/coa-sdm-sqs --tail=30
k -n yypt-dev get pvc,pods,deployments,services
```

建表 Job 若失败，先看 Job 日志和凭据/endpoint。重跑已存在且结束的 Job 需在核实结果后删除该 Job，再 apply，不能靠更改不可变 template 强制覆盖。管理员 Secret 在建表验收完成后可删除，不在后端 Pod 中复用。

先逐个检查启动，暂不等待整个后端 rollout。API 与扫描 worker 可在 SQL 等待时工作，Service coa-sdm-api 允许发布未就绪地址，供首次登记/扫描使用。因此这条内部 Service 的访问权限应限制到可信前端/操作员。

```bash
k -n yypt-dev logs deployment/coa-sdm-ttl -c api --tail=100
k -n yypt-dev logs deployment/coa-sdm-ttl -c sdm-worker --tail=100
k -n yypt-dev logs deployment/coa-sdm-ttl -c review-worker --tail=50
k -n yypt-dev logs deployment/coa-sdm-ttl -c sql --tail=30
k -n yypt-dev rollout status deployment/coa-sdm-web --timeout=600s
```

若 PVC 权限不满足，先修正 CSI/fsGroup 或由存储管理员按 UID/GID 1000 初始化，不直接将业务 Pod 改成 root。应用启动的实际外部调用还需相应表/桶/队列可用，ConfigMap 和 Secret 存在本身不证明依赖已初始化。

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
