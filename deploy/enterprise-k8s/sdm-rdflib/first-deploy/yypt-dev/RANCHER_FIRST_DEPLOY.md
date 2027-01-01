# yypt-dev 首次部署的 Rancher / CodeArts 配置

本文件按操作顺序整理 SDM + RDFLib、linux/amd64 的首次部署。已有的 8 行 Docker 构建与推送步骤保持原顺序，在它们成功后增加一个「使用自定义构建环境」步骤，执行本文件的首装入口。首装会创建资源，不能使用仅更新已有 Deployment 镜像的 deploy-rancher.sh 代替。

配置和脚本已提供；工具镜像已推送到内网并完成离线工具及清单渲染验证，尚未在目标 yypt-dev 集群执行。实际部署仍需现场提供 StorageClass、Rancher 权限、仓库认证及 SDM/模型配置。

## 1. 配置 CD 步骤

| CodeArts 字段 | 配置值 |
|---|---|
| 步骤类型 | 使用自定义构建环境 |
| 步骤名称 | COA yypt-dev 首次部署 |
| 执行位置 | 两个业务镜像 push 成功之后、现有 8 行 Docker 步骤之后 |
| 构建节点 | Linux x86_64 |
| 镜像地址 | registry-3rd.xhszjs.com/szcx_yypt/coa-deploy-tools:amd64-v1@sha256:6ff1ad7b76e89dd2fc8e57b9f15c8a66e90f7761601562adb44da1a50b92b248 |
| 仓库认证 | 配置 registry-3rd.xhszjs.com 的镜像拉取凭据或平台服务连接 |
| 工作目录 | 代码下载步骤的 WORKSPACE，必须在此步骤容器内可见 |
| 配置目录 | 将下一节准备的私有目录安全注入容器 /run/coa/yypt-dev |
| 失败后是否继续 | 否 |

此镜像预装 Bash、Python 3.12、PyYAML、Rancher CLI v2.0.2、kubectl v1.34.0 / Kustomize v5.7.1，不执行 pip、dnf 或公网下载。Rancher 二进制沿用现有企业 CLI 镜像，实际 API/集群版本兼容性需在现场确认；若集群版本超出 kubectl 支持范围，先制作对应版本的 CD 镜像。

自定义步骤在启动容器之前就必须能拉取此镜像，前面 Docker 步骤的 login 不能当作平台已向自定义步骤传递认证的证明。K8s 内的 coa-registry Secret 只负责业务 Pod 拉镜像，不能用于启动 CodeArts 步骤。代码下载目录和私有文件也必须分别由平台挂载/安全文件注入；宿主机的 HOME 或前一个容器的临时文件不会自动出现在这里。

## 2. 配置流水线参数

以下变量须以环境变量方式传入上述步骤。变量名大小写与脚本一致。

| 参数 | 值或填写方式 | 是否机密 / 来源 |
|---|---|---|
| codeBranch | dev/v0.4.0 | 代码下载分支，通常由已有步骤使用 |
| WORKSPACE | 平台实际代码下载目录 | 系统变量，不手填示例路径 |
| COMMIT_ID | 本次两个业务镜像已成功推送的同一个完整 40 位 Git SHA 标签 | 沿用 Docker 构建变量，不能换成 COMMIT_ID_SHORTER、latest 或文档提交号 |
| rancherUrl | https://rancher2.xhsceis.com/v3 | 普通参数 |
| rancherContext | c-j8hlp:p-jrkdz | 来自现有项目示例；执行前核对为 yypt-dev 所属项目，若不同填现场值 |
| rancherNamespace | yypt-dev | 固定；本入口拒绝其他命名空间 |
| rancherToken | 现场受限 Rancher token | **机密变量**，不写入脚本或日志 |
| STORAGE_CLASS | 现场已存在且适配本方案的 StorageClass 名称 | 必填，无可猜测默认值 |
| COA_CONFIG_DIR | /run/coa/yypt-dev | 私有配置在此步骤容器中的绝对路径 |
| COA_OUTPUT_DIR | /tmp/coa-yypt-dev-release | 渲染输出目录的绝对路径，需要可写 |
| RANCHER_BIN | /usr/bin/rancher | 可省略，脚本默认值 |
| COA_PYTHON | python3 | 可省略，脚本默认值 |
| COA_KUBECTL | /usr/local/bin/kubectl | 可省略，脚本默认值 |

渲染器的业务镜像地址固定为 registry-3rd.xhszjs.com/szcx_yypt/coa-sdm-backend:${COMMIT_ID} 和 coa-sdm-web:${COMMIT_ID}。此首装入口不使用 swrImager、rancherService、releaseVersion 或 BUILD_VERSION 来拼镜像。已有 REGISTRY_USER、PASSWORD/REGISTRY_PASSWORD、REGISTRY_NS=szcx_yypt 用于原 Docker 步骤，首装的仓库认证取自私有文件 dockerconfigjson。

若单独执行 CD、未重新构建，COMMIT_ID 必须手动指定为仓库中确实存在的那组业务镜像标签，不能直接使用新下载代码的提交号。

## 3. 首次生成并保存私有配置

以下在受控运维机、仓库根目录执行。替换管理员邮箱为实际地址；重复生成会保留已有密码和文件，不要每次发布生成一套新凭据。Docker 的内网仓库认证须事先配置，下面不使用公网镜像。

```bash
set +x
set -euo pipefail
umask 077
export COA_CONFIG_DIR="$HOME/.config/coa/yypt-dev"
export COA_DEPLOY_TOOLS_IMAGE='registry-3rd.xhszjs.com/szcx_yypt/coa-deploy-tools:amd64-v1@sha256:6ff1ad7b76e89dd2fc8e57b9f15c8a66e90f7761601562adb44da1a50b92b248'
mkdir -p "$COA_CONFIG_DIR"
chmod 700 "$COA_CONFIG_DIR"
docker run --rm --platform linux/amd64 --network none --user "$(id -u):$(id -g)" \
  -v "$PWD:/workspace:ro" -v "$COA_CONFIG_DIR:/private-config" \
  "$COA_DEPLOY_TOOLS_IMAGE" \
  python3 /workspace/deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/prepare_config.py \
  --output /private-config --admin-user coa-admin --admin-email coa-admin@example.internal
mkdir -p "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets"
chmod 700 "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets"
```

生成器会准备公共 endpoint、表名、OIDC、前端配置，以及开发环境存储身份和随机数据库/用户密码。继续准备下表所列文件，完成后通过平台批准的安全文件/目录挂载机制，将**整个目录**注入 CD 容器 /run/coa/yypt-dev，目录和文件不加入 Git、不作为构建上下文、不作为普通流水线产物上传。

| 文件 | 准备方式 |
|---|---|
| common.env、scan.env、query.env | 生成后核对；query.env 中 SCL_MCPX_SQL_NAMESPACES 是业务域 UUID，首次创建域后更新，不能填 yypt-dev |
| infra.env | 生成的 PostgreSQL、Keycloak 和初始 COA 业务管理员配置；加密备份，后续沿用 |
| s3.json、engine-storage.env、reader-storage.env、auth.env、scan-storage.env、table-admin.env | 生成的 yypt-dev 开发存储身份，参考 [开发边界](INFRASTRUCTURE.md#开发环境边界) |
| oidc.json、trust.json、runtime-config.json | 生成后核对 realm=coa、回环 issuer/JWKS、Web /local-api，不直接改成企业 Ingress 域名 |
| dockerconfigjson | 有 registry-3rd.xhszjs.com pull 权限的 Docker config.json 内容；凭据必须能在 K8s 节点使用，不能只留下运维机 credsStore 引用 |
| registry.json | 按 [连接器 README 的注册表契约](../../../../shared/sdm-connector/README.md#注册表文件) 准备真实受信 SDM 注册表，仅保存凭据引用 |
| sql-serve.json | 按 deploy/shared/sdm-connector/sql-serve.example.json 准备；registryPath=/etc/coa/sql/registry.json，state 路径在 /var/lib/coa/sdm；填写现场 SDM 模型及源配置 |
| llm.toml | 按 deploy/shared/sdm-connector/llm.example.toml 填真实内网模型与密钥文件引用，不把密钥直接放 ConfigMap |
| sql-secrets/sdm-api-keys.json | 按 deploy/shared/sdm-connector/api-keys.example.json 填真实 SQL 执行凭据；同目录放 llm.toml 引用的模型密钥/CA |
| scan-secrets/sdm-api-keys.json | 按同一格式填实际 SDM 元数据读取凭据 |

可先复制项目模板，再编辑现场值。下列命令只在文件不存在时复制，保留已有配置。

```bash
if [ ! -e "$COA_CONFIG_DIR/sql-serve.json" ]; then
  cp deploy/shared/sdm-connector/sql-serve.example.json "$COA_CONFIG_DIR/sql-serve.json"
fi
if [ ! -e "$COA_CONFIG_DIR/llm.toml" ]; then
  cp deploy/shared/sdm-connector/llm.example.toml "$COA_CONFIG_DIR/llm.toml"
fi
for directory in sql-secrets scan-secrets; do
  if [ ! -e "$COA_CONFIG_DIR/$directory/sdm-api-keys.json" ]; then
    cp deploy/shared/sdm-connector/api-keys.example.json "$COA_CONFIG_DIR/$directory/sdm-api-keys.json"
  fi
done
find "$COA_CONFIG_DIR" -type f -exec chmod 600 {} +
```

模板不能直接当成可用配置。SDM 地址、模型、业务域、API 凭据和模型服务由现场提供，脚本不会填造业务模型、ACTIVE 或审核结果。管理员用户名在 trust.json、infra.env 和引导授权中保持一致。配置文件详细语义见 [基础设施安装手册](INFRASTRUCTURE.md)。

## 4. 粘贴 CodeArts 执行命令

在第 1 节自定义构建环境的「命令」框粘贴以下**完整命令**。其余参数由第 2 节变量和第 3 节安全文件提供，不要把 token 或密码粘进命令框。

```bash
set +x
set -euo pipefail
cd "$WORKSPACE"
test -f deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/rancher-first-deploy.sh
test -s "$COA_CONFIG_DIR/infra.env"
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/rancher-first-deploy.sh
```

步骤使用 Bash。若平台外层固定为 sh，可用下面等价命令进入镜像自带的 Bash，避免 sh 不支持 pipefail。

```sh
/bin/bash -eu -o pipefail -c '
  set +x
  cd "$WORKSPACE"
  bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/rancher-first-deploy.sh
'
```

入口首先检查 WORKSPACE 内的安装脚本及所有必需私有文件。这样能直接发现未共享代码目录或未注入私有配置的问题。预期顺序如下，每一步失败即停止。

1. 登录 Rancher，选择 rancherContext。
2. 从该集群导出临时 kubeconfig，交给镜像内的独立 kubectl 使用，确保 Kustomize、dry-run 和 apply 都使用同一目标集群；结束时删除临时 kubeconfig。
3. 检查 yypt-dev 已存在、STORAGE_CLASS 有效；用同一 COMMIT_ID 渲染 infra.yaml、bootstrap.yaml、apps.yaml，拒绝非内网镜像。
4. 从私有配置创建 7 个固定名称应用 ConfigMap 和 10 个 Secret。其他自动生成 ConfigMap 随清单应用，名称带内容哈希。
5. 对 infra.yaml 执行服务端 dry-run，再启动 ExtendDB、SeaweedFS、PostgreSQL 三套 StatefulSet 及 Keycloak，逐一等待就绪。
6. 对 bootstrap.yaml 执行服务端 dry-run 并启动 coa-infra-bootstrap，等待成功。初始化表、索引、TTL、对象桶、realm、两个客户端、初始管理员和主体绑定。
7. 对 apps.yaml 执行服务端 dry-run 并创建后端、Web、内置 SQS，等待 SQS 和 Web 就绪，列出全部状态。
8. 按第 6 节完成真实源登记与扫描，再验收整个后端。SQL 在第一次有效扫描前等待业务状态，首装步骤不会因此提前等待全部后端就绪。

命名空间应提前按企业 Rancher 项目规范创建并关联到正确项目，脚本不自动更改项目归属。token 需要读取 Namespace/StorageClass，以及 yypt-dev 内 ConfigMap、Secret、Service、PVC、NetworkPolicy、StatefulSet、Deployment、Job、Pod 和日志的相应权限；不需要授予集群管理员。

## 5. 本次会创建的资源

详细来源见 [FIRST_DEPLOY.md](../../FIRST_DEPLOY.md#完整资源清单)。

| 资源 | 名称 / 内容 |
|---|---|
| 固定名称应用 ConfigMap | coa-sdm-ttl-common、coa-sdm-ttl-query、coa-sdm-scan-config、coa-sdm-ttl-identity、coa-sdm-ttl-sql、coa-sdm-scan-registry、coa-sdm-web-runtime |
| 自动生成及基础设施 ConfigMap | readiness/full-tools/SQS/bootstrap 代码配置，以及 coa-seaweedfs-filer，随对应清单创建 |
| 镜像及基础设施 Secret | coa-registry、coa-infra、coa-seaweedfs-s3 |
| 应用 Secret | coa-sdm-ttl-engine-storage、coa-sdm-ttl-reader-storage、coa-sdm-ttl-auth、coa-sdm-scan-storage、coa-sdm-table-admin、coa-sdm-ttl-sql-credentials、coa-sdm-scan-credentials |
| 应用 PVC | coa-sdm-ttl-releases 10Gi、coa-sdm-ttl-revisions 20Gi、coa-sdm-ttl-state 5Gi |
| 基础设施 PVC | 三套 StatefulSet 的 data 卷，各一个，ExtendDB 5Gi、SeaweedFS 50Gi、PostgreSQL 5Gi；实际名称由 claim 模板与 StatefulSet 名生成 |
| StatefulSet | coa-extenddb、coa-seaweedfs、coa-postgres，均单副本 |
| Deployment | coa-keycloak、coa-sdm-ttl、coa-sdm-web、coa-sdm-sqs |
| Job | coa-infra-bootstrap |

共 6 个持久卷申请，参考容量合计 95Gi，须留足 CSI 和实际业务增长空间。后端 Pod 保留六个业务进程容器及两个 socat，SQS/Web 各自独立。ExtendDB SQLite 不能横向扩副本；SQS 为内存队列，重启会丢失尚未完成的消息。以上为 yypt-dev 单副本开发部署，不承诺生产高可用。

## 6. 首次业务验收与排障指令

以下在有同一 Rancher 登录态的受控工具容器/运维环境中执行。CD 步骤结束会退出容器并删除临时 kubeconfig，另开运维会话须重新登录。全程不要启用 set -x。

```bash
set +x
set -euo pipefail
: "${rancherToken:?通过机密变量提供}"
: "${rancherContext:?确认目标 Rancher 项目}"
printf '1\n' | /usr/bin/rancher login https://rancher2.xhsceis.com/v3 --token "$rancherToken"
/usr/bin/rancher context switch "$rancherContext"
umask 077
export KUBECONFIG
KUBECONFIG="$(mktemp /tmp/coa-yypt-dev-kubeconfig.XXXXXX)"
trap 'rm -f "$KUBECONFIG"' EXIT
/usr/bin/rancher clusters kubeconfig > "$KUBECONFIG"
kubectl get namespace yypt-dev -o yaml
kubectl get nodes -l kubernetes.io/arch=amd64
kubectl get storageclass
kubectl -n yypt-dev get statefulsets,deployments,pods,services,pvc
kubectl -n yypt-dev logs job/coa-infra-bootstrap --tail=100
kubectl -n yypt-dev get events --sort-by=.metadata.creationTimestamp
```

确认 namespace 的 field.cattle.io/projectId 与目标项目一致。PVC Pending 时看 CSI 事件；WaitForFirstConsumer 需等待 Pod 调度。镜像拉取失败时检查内网网络、摘要与 coa-registry，不切换公网镜像。

在运维机上分别开三个终端执行端口转发，每个终端须已有有效目标 kubeconfig；这些命令持续运行，不放入有完成条件的 CD 步骤。

```bash
kubectl -n yypt-dev port-forward service/coa-sdm-web 8080:8080
```

```bash
kubectl -n yypt-dev port-forward service/coa-keycloak 8081:8080
```

```bash
kubectl -n yypt-dev port-forward deployment/coa-sdm-ttl 8000:8000
```

访问 http://127.0.0.1:8080，使用生成的 COA 初始业务管理员登录。按 [首次扫描与业务验收](../../FIRST_DEPLOY.md#首次扫描身份和业务验收) 创建业务域、登记真实 SDM 源、更新 query.env/sql-serve.json 的实际 UUID/sourceId，重新运行首装入口更新配置，并重建后端使 subPath 配置生效。已有引导 Job 成功时不再重复执行初始化。

完成实际扫描及所需业务状态后执行后端就绪检查。

```bash
kubectl -n yypt-dev rollout restart deployment/coa-sdm-ttl
kubectl -n yypt-dev rollout status deployment/coa-sdm-ttl --timeout=600s
kubectl -n yypt-dev logs deployment/coa-sdm-ttl -c api --tail=100
kubectl -n yypt-dev logs deployment/coa-sdm-ttl -c sdm-worker --tail=100
kubectl -n yypt-dev logs deployment/coa-sdm-ttl -c sql --tail=100
```

构建通过、首装 Job 成功、业务验收是三个独立结果。目标集群还需验证 CSI 权限、NetworkPolicy、真实 SDM/模型访问及 Scan → Model → Serve 的已实现功能；未实现的归纳/关联能力以 [构建方案中的交付边界](../../BUILD.md#1-交付目标与现有边界) 为准。

初始化失败先读 Job 日志。已完成的 Job 只有在需要明确重跑初始化、核对过现有数据后才删除再运行入口，不删除 PVC 或数据库重试；失败的 Job 也应先修复根因再按相同流程重建。PostgreSQL Secret 改密码不会自动修改库内用户密码，不能用重新生成 infra.env 代替轮换。

## 7. 之后的日常发布

首装和业务验收完成后，日常两个业务镜像升级按 [Rancher CD 镜像升级](../../BUILD.md#rancher-cd-镜像升级) 执行，复用已创建的配置和持久卷。此入口保留给环境首建/配置维护，不作为每次发版重建基础设施或重置身份的步骤。

CD 工具镜像来源为 [Rancher.Dockerfile](Rancher.Dockerfile)。需要重新制作时在批准的镜像构建机执行，所有输入均为企业仓库中的固定摘要。

```bash
docker build --platform linux/amd64 --network none \
  -f deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/Rancher.Dockerfile \
  -t registry-3rd.xhszjs.com/szcx_yypt/coa-deploy-tools:amd64-v1 .
docker push --platform linux/amd64 registry-3rd.xhszjs.com/szcx_yypt/coa-deploy-tools:amd64-v1
```

重新制作后核对实际摘要并更新 CodeArts 镜像地址，避免名称相同而内容不同。工具镜像不取代现有构建工具镜像或后端运行时基础镜像，三者分别用于 CD、CI 和业务容器。

本次验证包括 15 项首装入口、基础设施、队列及发布脚本回归，Ruff/脚本语法、文档链接检查，以及从内网拉取固定摘要镜像后的禁网清单渲染和配置生成。Rancher 登录、服务端 dry-run、apply、CSI 和业务访问仍待目标环境执行。
