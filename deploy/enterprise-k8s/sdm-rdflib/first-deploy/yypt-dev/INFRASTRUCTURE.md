# yypt-dev 内网基础设施与首次初始化

CodeArts 使用者先按 [Rancher 首次部署配置](RANCHER_FIRST_DEPLOY.md) 配置工具镜像、机密变量和安全文件注入，再执行首装入口。下文保留分步运维指令。

现场核对：目标集群为 Kubernetes v1.20.15，当前可见 StorageClasses 列表为空。当前采用 [六个专用静态 PV](STATIC_STORAGE.md)，不要求 StorageClass；需由管理员准备目录、创建并预绑定六个 PVC。CD 使用 amd64-v2-k8s120 工具镜像，版本及流水线已保存状态见上述配置文档。

本入口补齐首装的 ExtendDB、SeaweedFS、Keycloak、PostgreSQL 与 socat。镜像均同步至 registry-3rd.xhszjs.com/szcx_yypt，锁定 linux/amd64 摘要，见 [镜像清单](infra/images.lock.json)。集群节点只访问内网仓库和集群 Service，不需要访问 Docker Hub、quay.io、Maven 或 PyPI。本方案为隔离开发环境，首次应用需先确认 Rancher 项目和命名空间。

## 组件与持久化

| 组件 | 清单 | 存储与职责 |
|---|---|---|
| coa-extenddb | 单副本 StatefulSet，18080 | SQLite /var/lib/extenddb/extenddb.sqlite；PVC 5Gi，包含控制、源、授权及扫描的多张逻辑表 |
| coa-seaweedfs | 单副本 StatefulSet，S3 8333 | master、volume 和 filer 同进程，50Gi PVC /data；filer.toml 显式保存 LevelDB2 元数据到 /data/filer |
| coa-postgres | 单副本 StatefulSet，5432 | Keycloak 专用 keycloak 数据库，5Gi PVC，PGDATA 为卷下的 pgdata 子目录 |
| coa-keycloak | 单副本 Deployment，8080 | 用户、realm、客户端及会话保存在 PostgreSQL，不使用 dev-file 数据库 |
| socat | 现有后端的 auth-db、oidc 两个 sidecar | 内网镜像分别转发 ExtendDB 与 Keycloak，以满足现有回环地址约束 |
| coa-infra-bootstrap | 临时 Job | 创建逻辑表、索引、TTL、桶、realm、客户端、管理员角色与 OIDC 绑定 |

现有应用另外保留 3 个 PVC；本方案新增 3 个 StatefulSet PVC，共 6 个。必须使用 render.py 渲染：静态分支为六个 PVC 和 StatefulSet data 模板写入空 storageClassName 与专用 volumeName；保留的动态分支才写入现场 StorageClass。无自动主从复制或高可用承诺。不要给 SQLite 服务扩副本，也不要让多个实例共享同一 SQLite 文件。本次固定摘要的 ExtendDB 镜像已实测为 SQLite WAL；静态分支将其与 SeaweedFS、PostgreSQL 一起放在节点本地 ext4/xfs 持久盘，不能将 NFS 目录作为这些 local PV 的来源。应用三个卷也使用同一 Worker 的 local PV，六个目录参考总容量 95Gi，按静态存储文档核对持久盘、权限及备份。备份必须覆盖 SQLite 一致性快照、SeaweedFS master/filer/volume 同版快照及 PostgreSQL 备份；不能只备份对象 volume 而丢失 filer 元数据。

### 开发环境边界

ExtendDB 当前使用 dev 发行版，需要 EXTENDDB_DEV_ALLOW_ANY_BIND=1；服务仍校验其文档示例 SigV4 凭据。本方案使用该示例身份，并在 SeaweedFS 配置同一身份以兼容当前共享 SDK 凭据。它是公开的开发签名占位，不构成生产身份鉴权。生成的多个应用凭据 Secret 名称区分职责，但此开发配置不代表存储端已隔离这些权限。

SeaweedFS 配置启用 S3 签名校验，使用同一个开发身份；Keycloak 管理员、数据库及 COA 初始用户密码独立随机生成。Keycloak 以 start-dev 启动、HTTP、单实例，数据仍在 PostgreSQL 持久化。这些设置适用于 yypt-dev，不宣称生产配置。基础设施均为内部 Service，NetworkPolicy 只允许相关应用与初始化 Job 访问，前提是集群 CNI 执行这些策略。无需 Ingress/NodePort。

本次保留回环 issuer http://127.0.0.1:8081/realms/coa 和 Web http://127.0.0.1:8080。通过端口转发进行验收，统一企业域名和 HTTPS OIDC 需另行改造验证。SDM 业务数据、实际模型服务和 API 凭据仍由现场提供，初始化器不会伪造源、模型绑定、审核或 ACTIVE 发布记录。

## 1. 镜像准备

在有外网出口的批准镜像同步机执行，先登录内网仓库，再运行镜像同步脚本。它从 images.lock.json 拉取明确的 amd64 源摘要，检查架构，并确认目标摘要一致。该脚本不在集群节点执行。镜像同步已在本次交付完成，正常部署无需重复同步。

```bash
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/infra/mirror-images.sh
```

镜像版本为 ExtendDB dev 的固定 amd64 发行、SeaweedFS 4.59、Keycloak 26.4.7、PostgreSQL 16 的固定快照及 socat 固定 amd64 摘要。锁文件记录完整来源和目标；不要使用本机旧 arm64 摘要替换它们。

## 2. 准备私有配置

运维机需要 Bash、Git、kubectl/Kustomize、Python 3.12 与 PyYAML。项目 .venv 可作为 COA_PYTHON。以下命令在仓库根目录执行，配置和输出目录放在仓库外。

```bash
set +x
set -euo pipefail
export COA_CONFIG_DIR="$HOME/.config/coa/yypt-dev"
export COA_OUTPUT_DIR="$HOME/.local/state/coa/yypt-dev-release"
export COA_PYTHON="$PWD/.venv/bin/python"
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/prepare_config.py \
  --output "$COA_CONFIG_DIR" --admin-user coa-admin --admin-email coa-admin@example.internal
```

请将 email 换成真实运维账号。首次生成 common.env、query.env、scan.env、五份应用/管理员凭据 env、infra.env、s3.json、oidc.json、trust.json 和 runtime-config.json。目录 0700、文件 0600。重复运行保留已有文件及密码，输入管理员身份与已有 infra.env 不符时拒绝，不覆盖已有配置。

infra.env 包含 POSTGRES_PASSWORD、KEYCLOAK_ADMIN_PASSWORD、COA_BOOTSTRAP_USERNAME、COA_BOOTSTRAP_EMAIL、COA_BOOTSTRAP_PASSWORD。用批准的凭据管理方式读取和分发，禁止写入 Git、流水线日志或 Docker build 参数。管理员是 Keycloak 的新初始业务用户，并映射到 COA 平台管理员，Keycloak master admin 则用于 realm 配置。两者密码独立。

继续准备下列文件，不能直接用占位值启动。静态模式另按 [存储配置](STATIC_STORAGE.md#4-配置与渲染) 准备 storage-static.json，并与实际目录/节点一致。Pod 与数据库关系见 [UML 部署图](DEPLOYMENT.md)。

| 文件 | 填写要求 |
|---|---|
| dockerconfigjson | 具备内网镜像 pull 权限的 Docker 配置，包含 registry-3rd.xhszjs.com |
| registry.json | 现场受信 SDM 注册表，只保存凭据引用 |
| sql-serve.json | 从 deploy/shared/sdm-connector/sql-serve.example.json 复制；registryPath=/etc/coa/sql/registry.json，状态路径均位于 /var/lib/coa/sdm；namespace/source/model 使用实际值 |
| llm.toml | 从 deploy/shared/sdm-connector/llm.example.toml 复制，指向实际内网模型；密钥路径使用 /run/secrets/coa/ 内的实际文件 |
| sql-secrets/sdm-api-keys.json | 按 api-keys.example.json 准备实际 SQL 执行凭据，目录内另放模型密钥及 CA |
| scan-secrets/sdm-api-keys.json | 实际 SDM 元数据读取凭据 |
| query.env | SCL_MCPX_SQL_NAMESPACES 在创建业务域后填真实 UUID，不能填 Kubernetes 命名空间 yypt-dev |

```bash
mkdir -p "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets"
chmod 700 "$COA_CONFIG_DIR/sql-secrets" "$COA_CONFIG_DIR/scan-secrets"
```

配置生成器只在初次创建文件，已有 FIRST_DEPLOY 文档手工生成的文件会保留。旧配置存在时先检查 common.env 的内网 endpoint、query.env 的转发目标、角色表名和三个身份文件是否与本方案一致，再执行安装。realm=coa，clientId=coa-local-web/coa-local-mcp，SQL 默认 allowed-client=coa-local-mcp。不会因写入 Secret 自动纠正不一致的旧配置。

## 3. 选择集群并渲染

如运维机已有 kubectl context，先确认它指向目标集群，然后继续下一步。如使用 Rancher CLI，在受控运维/CD 节点导出临时 kubeconfig，交给预装的现代 kubectl/Kustomize 使用。

```bash
: "${rancherToken:?通过机密变量提供 Rancher token}"
printf '1\n' | /usr/bin/rancher login https://rancher2.xhsceis.com/v3 --token "$rancherToken"
/usr/bin/rancher context switch c-j8hlp:p-jrkdz
umask 077
mkdir -p "$COA_OUTPUT_DIR"
export KUBECONFIG
KUBECONFIG="$(mktemp "$COA_OUTPUT_DIR/kubeconfig.XXXXXX")"
trap 'rm -f "$KUBECONFIG"' EXIT
/usr/bin/rancher clusters kubeconfig > "$KUBECONFIG"
kubectl get namespace yypt-dev
kubectl get nodes -l kubernetes.io/arch=amd64
kubectl get nodes -L kubernetes.io/hostname
```

执行前核对 c-j8hlp:p-jrkdz 为 yypt-dev 所属项目。命名空间需事先存在并按 Rancher 项目规范关联，脚本不更改项目归属。

```bash
export COMMIT_ID=填写已成功构建并推送的完整40位业务镜像提交号
export COA_STORAGE_MODE=static
export COA_STATIC_STORAGE_CONFIG="$COA_CONFIG_DIR/storage-static.json"
unset STORAGE_CLASS
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/render.py \
  --tag "$COMMIT_ID" --storage-mode static \
  --static-storage-config "$COA_STATIC_STORAGE_CONFIG" --output "$COA_OUTPUT_DIR"
```

render.py 导出 infra.yaml、bootstrap.yaml、apps.yaml，静态模式另外导出 storage-pvs.yaml 与 storage-claims.yaml。所有镜像必须来自内网仓库，否则直接失败。先按静态存储文档由管理员应用两份存储清单，并确认六个 PVC Bound；CD 不创建集群级 PV。业务镜像使用指定提交；初始化器为 ConfigMap 中的代码，复用该后端镜像。基础设施和 socat 使用锁定摘要。三个阶段分开应用，避免应用在表/身份尚未初始化时启动。

## 4. 创建 Secret、基础设施和初始化

完整命令如下，脚本不会安装任何外网工具或包。先检查本机渲染结果及私有配置，再执行。

```bash
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/install.sh
```

安装脚本首先在静态分支核对全部六个预绑定 PVC 的状态与存储计划，然后依次创建/更新应用 ConfigMap、应用 Secret、coa-infra、coa-seaweedfs-s3、coa-registry，然后执行 server dry-run，启动三套 StatefulSet 和 Keycloak，等待它们就绪，运行 coa-infra-bootstrap 并等待成功，最后创建原有三套应用 Deployment。不会直接等待全部后端就绪，因为 SQL 会等待首次 SDM 扫描。

初始化器执行以下内容。

- 11 张逻辑表，包括控制表、角色、资源授权、命名空间、源、普通/SDM 扫描任务、SDM 目录、幂等、资产及 OIDC 主体绑定表。
- 检查主键及各索引结构，命名空间和幂等表启用 ttl；结构不兼容则失败，不删除或重建已有表。
- 创建 BUCKET_NAME、ONTOLOGY_ARTIFACTS_BUCKET 指定的桶，二者相同时只创建一次。
- 创建 coa realm、两个 OIDC 客户端及 API audience mapper。
- 创建明确指定的管理员，补齐首次登录所需资料，已有用户密码保持不变。
- 用镜像安装包里的原生 Cedar 种子创建七个角色，写入一个平台管理员授权及 issuer/sub 到管理员的绑定；不导入零售、物流或测试业务数据。

已有角色及用户配置以幂等保留为主，不自动升级修改过的 realm/client 参数。变更用户密码或客户端配置应由 Keycloak 管理流程完成。现有 Job 完成后重复 apply 不会重新执行；需要重跑时先核对日志，删除这个已完成的 Job，再运行 install.sh。不要删除 StatefulSet/PVC 来重试初始化。PostgreSQL Secret 密码变更不会自动改变数据库中的密码，轮换需专门流程。

排障命令如下。

```bash
kubectl -n yypt-dev get statefulsets,deployments,pods,services,pvc
kubectl -n yypt-dev logs statefulset/coa-extenddb --tail=50
kubectl -n yypt-dev logs statefulset/coa-seaweedfs --tail=50
kubectl -n yypt-dev logs deployment/coa-keycloak --tail=50
kubectl -n yypt-dev logs job/coa-infra-bootstrap --tail=100
kubectl -n yypt-dev describe job coa-infra-bootstrap
```

初始化 Job 没有自动更新已存在的 schema，持续失败应先核对角色表索引、endpoint、公开开发签名占位和 Secret 文件一致性。NetworkPolicy 仅允许带 app=coa-infra-bootstrap 标签的 Job 和实际应用访问存储；不要临时关闭全部网络策略作为默认排障方式。

## 5. 首次业务启动与后续发布

按 [首次部署文档](../../FIRST_DEPLOY.md#首次扫描身份和业务验收) 完成 Web、OIDC、MCP 的端口转发与首次源扫描。Keycloak 从 PostgreSQL 读取已初始化用户，不能把它的 realm 数据直接塞进 ExtendDB；COA 的授权数据仍在 ExtendDB。

初始 sourceId 若尚未生成，先准备合法的预期配置，通过 API 创建源后更新 sql-serve.json 到实际 sourceId，并重建后端 Pod。SQL 等待扫描契约是预期行为，不需要伪造状态文件。批量审核用内存 SQS，真实业务验证使用专用测试源。

日常应用更新仍用 deploy-rancher.sh；它不升级数据库、对象存储或 Keycloak，不自动轮换密码或进行数据迁移。首次基础设施验收后可删除临时 coa-sdm-table-admin Secret；coa-infra 仍供 PostgreSQL/Keycloak 读取密码，需要保留并限制访问。数据备份、凭据轮换和生产 OIDC HTTPS 改造属于后续独立运维工作。

## 验证记录

本次在独立 Docker 网络以 linux/amd64 运行五类镜像，远端摘要与 images.lock.json 一致。空白环境创建表、索引、TTL、桶、realm、客户端、管理员及绑定后再次初始化成功；另验证表结构不兼容时拒绝，已有记录不覆盖。PostgreSQL/SeaweedFS 重启及 ExtendDB SQLite 数据转入持久卷并重建容器后，令牌签发、授权记录、桶和 S3 条件写入仍通过。管理员登录的 issuer/audience 与部署配置一致。39 项清单、初始化、队列、发布脚本和既有回归测试通过。

这些是本机隔离验证，不代表目标 yypt-dev 已部署或已验证 CSI、网络策略与 Rancher 权限。CD 工具镜像已补齐 Rancher CLI，当前执行环境仍无目标集群登录态/kubeconfig，尚未向集群 apply。执行前需准备静态 PV/PVC、仓库 pull 认证、SDM/模型配置；保留的动态分支另需真实 StorageClass，按本文件命令在受控节点安装并验收。NetworkPolicy 的实际隔离效果必须在目标 CNI 上确认。
