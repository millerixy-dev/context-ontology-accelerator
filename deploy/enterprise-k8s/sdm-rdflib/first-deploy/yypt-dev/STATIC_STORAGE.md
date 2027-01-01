# yypt-dev 六个静态 local PV

需要转交运维执行时，使用 [运维存储准备清单](OPS_STORAGE_HANDOFF.md)，其中包含 Worker 要求、目录权限、六组 PV/PVC、完整命令及回传材料。

当前首次部署采用同一台 Linux amd64 Worker 上的六个专用 local PV，参考容量合计 95Gi。目录位于该节点已经挂载的 ext4/xfs 持久盘，各 PV 使用相同的 required nodeAffinity。六个 PVC 与 PV 一一预绑定，storageClassName 显式为空，不需要 StorageClass 或动态供应器。

状态为清单和脚本已实现，已完成离线渲染与相关回归。尚未确认实际 Worker 和持久盘，尚未创建集群 PV/PVC。首次部署步骤继续保持禁用，私有模型与身份配置仍需补齐。

## 1. 拓扑与适用范围

完整的节点、Pod、容器、Service 和持久卷关系见 [UML 部署图](DEPLOYMENT.md)，图中把同一存储 Worker 与其余可调度工作负载分开展示。

后端 Deployment coa-sdm-ttl 使用三个应用 PVC，ExtendDB、SeaweedFS、PostgreSQL 三个 StatefulSet 各使用一个 PVC。这四个工作负载由 local PV 的节点亲和性约束到同一 Worker，保留现有进程、容器和 Service 边界。Web、内存 SQS、Keycloak 和初始化 Job 无这些数据卷，可由调度器选择满足约束的节点。不要设置 nodeName 绕过调度器。

local PV 的节点亲和性和节点不可用时的限制见 [Kubernetes local 卷说明](https://kubernetes.io/docs/concepts/storage/volumes/#local)。本次使用 classless 静态预绑定，管理员已明确单节点拓扑，因此不引入 WaitForFirstConsumer StorageClass。调度器仍检查卷节点亲和性、Pod 资源和节点污点，PVC Bound 不代表 Pod 已能启动。

同一持久盘上的六个目录仍共享磁盘容量、I/O 和故障域。六个 PV 的容量字段不会自动建立目录配额，也不表示六块独立磁盘。Worker 故障会同时影响后端和数据库，没有跨节点自动故障转移。恢复原节点/持久盘，或使用一致性备份迁移并重新规划 PV。不能在另一台节点创建空目录当作恢复。

ExtendDB 当前固定镜像已实测为 SQLite WAL，SeaweedFS 当前装配使用 leveldb2 filer，PostgreSQL 为 Keycloak 保存身份数据。全 local 方案使这些数据和应用文件均使用节点持久盘，首次部署不依赖 NFS 导出、网络文件锁或 NAS 权限。保留所有服务单副本及后端 Recreate，不能通过扩副本实现此存储拓扑的高可用。

## 2. 六个 PV、PVC、目录和权限

| PV 名称 | PVC 名称（yypt-dev） | 容量 | Worker 持久盘目录 | 容器目录 | UID:GID / 模式 |
|---|---|---|---|---|---|
| coa-yypt-dev-ttl-releases | coa-sdm-ttl-releases | 10Gi | /var/lib/coa/yypt-dev/ttl-releases | /var/lib/coa/ttl-releases | 1000:1000 / 2770 |
| coa-yypt-dev-ttl-revisions | coa-sdm-ttl-revisions | 20Gi | /var/lib/coa/yypt-dev/ttl-revisions | /var/lib/coa/output | 1000:1000 / 2770 |
| coa-yypt-dev-sdm-state | coa-sdm-ttl-state | 5Gi | /var/lib/coa/yypt-dev/sdm-state | /var/lib/coa/sdm | 1000:1000 / 2770 |
| coa-yypt-dev-extenddb | data-coa-extenddb-0 | 5Gi | /var/lib/coa/yypt-dev/extenddb | /var/lib/extenddb | 65532:65532 / 0700 |
| coa-yypt-dev-seaweedfs | data-coa-seaweedfs-0 | 50Gi | /var/lib/coa/yypt-dev/seaweedfs | /data，含 /data/filer | 1000:1000 / 0700 |
| coa-yypt-dev-postgres | data-coa-postgres-0 | 5Gi | /var/lib/coa/yypt-dev/postgres | /var/lib/postgresql/data | 999:999 / 0700 |

PostgreSQL 的 PGDATA 为挂载内的 pgdata 子目录。六个目录均须位于选定 Worker 的持久盘，按 95Gi 参考数据容量之外另留备份、文件系统与增长空间。实际挂载路径可以调整，通过 storage-static.json 的 local.root 与初始化脚本使用相同值即可。根路径最后一级为 yypt-dev。

PV reclaimPolicy=Retain，PVC/PV 使用 RWO 和 Filesystem。删除 PVC 不会自动擦除数据，旧 claimRef 的回收和重新绑定由管理员审查处理。RWO 不等于独占写进程，应用仍依赖文件锁。

## 3. 运维选择 Worker 并准备持久盘

使用有节点读取权限的运维身份执行，选择 Ready、可调度的 Linux amd64 Worker，核对 hostname 标签、资源余量、污点和持久盘。不能把集群总 CPU/内存容量当作目标节点可用资源。

```bash
kubectl get nodes -L kubernetes.io/hostname,kubernetes.io/os,kubernetes.io/arch
kubectl describe node "$COA_STORAGE_NODE"
```

在选定 Worker 的操作系统中检查实际磁盘，并先按运维方式挂载持久盘、配置开机自动挂载，再执行目录初始化。节点需预装 Bash、coreutils、util-linux（findmnt）和用于探测的 Python 3。目录脚本在 Worker 操作系统执行，CD 工具容器无需包含节点磁盘管理工具。以下命令不会创建、格式化或挂载磁盘。

```bash
findmnt -T /var/lib/coa/yypt-dev
lsblk -f
df -hT /var/lib/coa
sudo bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/prepare-directories.sh \
  local /var/lib/coa/yypt-dev
```

脚本创建六个目录并设置表中权限，已有目录权限不匹配会停止，不递归修改旧数据。脚本接受 ext4/xfs，但文件系统类型本身不能证明磁盘的生命周期和挂载持久性，需要运维核对盘来源、开机挂载和 kubelet 启动顺序。节点启动时应先挂载此盘再启动使用卷的工作负载，防止挂载缺失后写入系统盘的同名目录。不能将 NFS/CIFS、tmpfs、容器临时层或短期测试目录当作这些 local PV。

使用节点预装 Python 3，以应用 UID/GID 1000 在三个应用目录执行文件写入、fsync、rename 和进程锁检测。保留的 nfs_probe.py 同样适用于本地 POSIX 文件系统，本方案不要求跨节点 NFS 验收。

```bash
for directory in ttl-releases ttl-revisions sdm-state; do
  sudo -u '#1000' -g '#1000' -- python3 \
    deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
    "/var/lib/coa/yypt-dev/$directory" --mode io
done
```

在同一 Worker 的两个终端对 sdm-state 执行 hold 和 contend，hold 输出 LOCKS_HELD 后争用应被拒绝，释放后 acquire 应成功。脚本位置和参数见 [探针代码](static-storage/nfs_probe.py)。备份覆盖三个应用目录、ExtendDB 一致性快照、SeaweedFS master/filer/volume 同版快照及 PostgreSQL 备份，执行恢复验证。数据库启动及持久化验收使用实际服务完成，不能由目录探测代替。

## 4. 配置与渲染

私有配置目录新增 storage-static.json，使用新版示例，替换 local.node 为实际 kubernetes.io/hostname 标签值。该值不能从集群描述中的 IP 猜测。

```json
{
  "version": 2,
  "local": {
    "node": "REPLACE_LINUX_AMD64_NODE",
    "root": "/var/lib/coa/yypt-dev"
  }
}
```

在仓库根目录的运维环境执行，COA_PYTHON 指向包含 PyYAML 的 Python。内网 CD 工具镜像已包含所需工具。

```bash
set +x
set -euo pipefail
: "${COA_CONFIG_DIR:?私有配置目录绝对路径}"
: "${COA_OUTPUT_DIR:?渲染目录绝对路径}"
: "${COMMIT_ID:?成功构建并推送业务镜像的完整40位标签}"
export COA_PYTHON="${COA_PYTHON:-$PWD/.venv/bin/python}"
if [ ! -e "$COA_CONFIG_DIR/storage-static.json" ]; then
  cp deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/storage.example.json \
    "$COA_CONFIG_DIR/storage-static.json"
  chmod 600 "$COA_CONFIG_DIR/storage-static.json"
fi
# Replace local.node with the actual hostname label before rendering.
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/render.py \
  --tag "$COMMIT_ID" --storage-mode static \
  --static-storage-config "$COA_CONFIG_DIR/storage-static.json" \
  --output "$COA_OUTPUT_DIR"
```

产生 storage-pvs.yaml、storage-claims.yaml、infra.yaml、bootstrap.yaml、apps.yaml。所有六个 PV 的 local.path 都来自同一个 local.root，nodeAffinity 使用同一个 hostname。六个 PVC 与 StatefulSet 的 data 模板保持显式空 class、固定 volumeName 和计划摘要。raw pvs.yaml 含占位符，必须先渲染。

## 5. 管理员创建六组 PV/PVC

确认目标集群 c-j8hlp 和命名空间 yypt-dev，并检查六个名字没有旧绑定。已有动态 PVC 或旧混合方案资源时先做迁移评审，PV source、nodeAffinity 等不可变字段不能直接覆盖。尚未部署 COA 的本次首装可以使用新方案。

```bash
kubectl get namespace yypt-dev
kubectl apply --dry-run=server -f "$COA_OUTPUT_DIR/storage-pvs.yaml"
kubectl apply -f "$COA_OUTPUT_DIR/storage-pvs.yaml"
kubectl apply --dry-run=server -f "$COA_OUTPUT_DIR/storage-claims.yaml"
kubectl apply -f "$COA_OUTPUT_DIR/storage-claims.yaml"
kubectl get pv coa-yypt-dev-ttl-releases coa-yypt-dev-ttl-revisions \
  coa-yypt-dev-sdm-state coa-yypt-dev-extenddb coa-yypt-dev-seaweedfs coa-yypt-dev-postgres
kubectl -n yypt-dev get pvc
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static_storage.py \
  --config "$COA_CONFIG_DIR/storage-static.json" --kubectl "${COA_KUBECTL:-kubectl}"
```

CD 使用命名空间权限检查六个 PVC 的 Bound、volumeName、class、模式、容量和计划摘要，管理员负责核对实际 PV source、nodeAffinity 和磁盘。CD 不创建 PV。计划摘要变化会要求重新审查绑定，不能只改注解绕过检查。

## 6. 首装与流水线

其余配置按 [基础设施安装手册](INFRASTRUCTURE.md) 和 [Rancher 首装配置](RANCHER_FIRST_DEPLOY.md) 准备。私有配置包必须包含实际节点填写完成的 version=2 storage-static.json。

```bash
export COA_STORAGE_MODE=static
export COA_STATIC_STORAGE_CONFIG="$COA_CONFIG_DIR/storage-static.json"
unset STORAGE_CLASS
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/rancher-first-deploy.sh
```

CodeArts 保持 static 入口、现有内网部署工具镜像和构建指令。重新生成 COA_CONFIG_PARTS/私密分片，使配置包包含新版计划。无需新增 NFS 参数。后端应用卷和数据库卷均由 PV 亲和性限制到实际 Worker，前端及其他无卷服务无需强制集中到该节点。

## 7. Rancher 检查结果与运维交接

此前已在目标集群内置 kubectl 实测 `kubectl auth can-i create persistentvolumes` 返回 no，当前浏览器账号可以读 PV。PVC、ConfigMap、Secret 和工作负载写权限仍未逐项证实，不能推断 CD token 与浏览器账号拥有相同权限。

本次再次访问原 Cluster Explorer 和 Cluster Manager `/g/clusters`，控制台仍出现空白，未能读取实际节点与磁盘信息，也未创建或修改集群资源。全 local 在清单层面可实现，实际 Worker 的容量、磁盘持久性、权限和调度条件尚未现场验收。

| 配合方 | 本次需要交付的内容 |
|---|---|
| Worker 运维 | 实际 Linux amd64 Worker 的 hostname 标签、Ready/污点/资源情况，95Gi 参考容量之外的增长空间，持久盘挂载和开机顺序，六个目录及权限，备份恢复验证 |
| 集群管理员 | 按最终节点配置渲染并创建六个 PV，核对 local.path/nodeAffinity/claimRef/Retain |
| 有 yypt-dev 权限的身份 | 创建六个 PVC 并检查 Bound，核对 ConfigMap/Secret/Deployment/StatefulSet/Job/Service 的创建和更新权限，运行首装 |

NAS 目录和 NFS 验收不再是新版全 local 首装的依赖。改用 local 不会改变创建 PV 所需的集群级权限，仍需管理员配合创建。

## 8. 兼容与验证边界

version=1 的旧 nfs+local 计划仍可渲染原有 3 NFS + 3 local 拓扑，避免静默改变旧计划的含义。version=2 只接受 local 配置，误带 nfs 字段会失败。动态 StorageClass 入口继续保留。初始化脚本的 local 模式现在一次准备六个目录，nfs 模式仅供旧方案使用。

48 项相关回归通过，覆盖全 local 与旧混合方案的六组预绑定、唯一目录、节点亲和性、非法计划拒绝及 Pending/错绑/计划漂移时在应用修改前停止。使用内网 CD 工具镜像在禁网环境渲染五份清单，验证六个 local PV 使用同一 hostname 和六个独立路径。Linux 隔离测试卷验证六个目录的属主/权限、初始化重复执行、应用 UID 1000 写入/fsync/rename，以及错误已有权限拒绝。离线检查不能代替目标节点磁盘检查、集群准入和调度、数据库恢复与 Scan → Model → Serve 业务验收。
