# yypt-dev 六个专用静态 PV

当前选择 **3 个 NFS PV + 3 个节点本地 PV**。六个 PV 均由管理员预建，与六个 PVC 一一预绑定，storageClassName 显式为 `""`，不需要创建 StorageClass 或安装动态供应器。保留原动态存储入口，已有动态 PVC/StatefulSet 的迁移不在本次首装范围。

状态为已实现渲染、离线检查及回归。尚未创建集群 PV/PVC、操作 NAS 或准备节点目录；NFS 的实际文件语义、服务端导出参数和节点容量仍需现场验收。流水线继续保持禁用，不能把 PVC Bound 当作数据库/业务已验收。

## 1. 已核对的现有 NFS 与组件要求

通过 Rancher 只读查看现有 PV `yuyi`，它绑定 `yypt-dev/yyptconfig`，NFS 服务端为 `192.168.100.166`，导出路径为 `/ZJS_SZCX_SMTP`，标称容量 1000Gi，访问模式为 RWX，未关联 StorageClass。Customize 页面 Mount Options 显示为空。这只证明当前有一套 NFS 共享，不能推断它的实际协议版本、hard/soft、sync/async、root_squash、稳定写入、剩余配额或跨节点锁行为。

COA 使用新的 `/ZJS_SZCX_SMTP/coa/yypt-dev/` 子树。**不复用 yuyi PV、yyptconfig PVC，也不直接把已有业务目录挂进 COA。** 标称 PV 容量不等于 NAS 剩余容量，也不会自动形成目录配额。

| 卷 | 当前写入要求 | 对现有 NFS 的结论 | 本次选择 |
|---|---|---|---|
| TTL releases | 不可变制品、目录原子 rename、读端可见性 | 满足 POSIX 文件语义、稳定写入及 UID/GID 后可使用；待现场探测 | NFS 专用目录 |
| revisions/output | 本体修订、归纳输出、目录及文件写入 | 同上；保持单副本写入和专用目录 | NFS 专用目录 |
| SDM state | versions/bindings/readiness 等 JSON，文件 fsync、临时文件同目录 replace，版本清单使用 flock | 需要额外验证跨节点 flock/POSIX 锁、rename 和读后可见性；不能使用 nolock/local_lock 替代网络锁 | NFS 专用目录 |
| ExtendDB | SQLite 主库、WAL、共享内存文件和同步写入 | 本次实测当前固定摘要镜像 `journal_mode=wal`；不将此数据库文件放在 NFS | local PV |
| SeaweedFS | 当前单实例同时持久化 master/volume 和 filer，filer.toml 启用 leveldb2，目录为 /data/filer | 此装配包含内嵌 LevelDB 元数据；未提供 NFS 验收证据，本次不把共享目录作为其数据库盘 | local PV |
| PostgreSQL | Keycloak 的数据库，PGDATA、WAL 和崩溃恢复 | PostgreSQL 支持满足条件的 NFS；需客户端 hard、服务端可靠同步写入，官方建议 sync 导出。现有参数未确认，本次保守放本地盘 | local PV |

SQLite 官方说明 WAL 不支持网络文件系统，并说明网络文件锁/同步写入的风险，见 [WAL](https://www.sqlite.org/wal.html) 和 [网络文件系统说明](https://www.sqlite.org/useovernet.html)。SeaweedFS 的当前配置直接见 [services.yaml](infra/services.yaml) 的 coa-seaweedfs-filer；内嵌 LevelDB 对同步写入和独占数据库访问的要求见 [LevelDB 文档](https://github.com/google/leveldb/blob/main/doc/index.md)。PostgreSQL 条件见 [PostgreSQL 16 NFS 说明](https://www.postgresql.org/docs/16/creating-cluster.html#CREATING-CLUSTER-NFS)。不通过关闭同步、改变 SQLite 日志模式或取消锁检查来使存储探测通过。

本机 ExtendDB 检查运行于独立 Docker 卷，检查后已删除自建容器和测试卷；不是在目标 NAS 上的验证。应用状态是 JSON/TTL 文件，本方案不引入 RDFLib 的 SQLite/BerkeleyDB 文件后端。

## 2. 六个 PV、PVC、目录和权限

以下 NFS 路径是 **服务端导出可见路径**，本地路径是选定数据库 worker 上的 ext4/xfs 持久盘目录。示例三个数据库放同一 worker，实际节点通过 storage-static.json 的 local.node 指定。local PV 包含 kubernetes.io/hostname 的 required nodeAffinity。

| PV 名称 | PVC 名称（yypt-dev） | 容量 | 存储端目录 | 容器挂载 | UID:GID / 目录模式 |
|---|---|---|---|---|---|
| coa-yypt-dev-ttl-releases | coa-sdm-ttl-releases | 10Gi | NFS /ZJS_SZCX_SMTP/coa/yypt-dev/ttl-releases | /var/lib/coa/ttl-releases | 1000:1000 / 2770 |
| coa-yypt-dev-ttl-revisions | coa-sdm-ttl-revisions | 20Gi | NFS /ZJS_SZCX_SMTP/coa/yypt-dev/ttl-revisions | /var/lib/coa/output | 1000:1000 / 2770 |
| coa-yypt-dev-sdm-state | coa-sdm-ttl-state | 5Gi | NFS /ZJS_SZCX_SMTP/coa/yypt-dev/sdm-state | /var/lib/coa/sdm | 1000:1000 / 2770 |
| coa-yypt-dev-extenddb | data-coa-extenddb-0 | 5Gi | worker /var/lib/coa/yypt-dev/extenddb | /var/lib/extenddb | 65532:65532 / 0700 |
| coa-yypt-dev-seaweedfs | data-coa-seaweedfs-0 | 50Gi | worker /var/lib/coa/yypt-dev/seaweedfs | /data，含 /data/filer | 1000:1000 / 0700 |
| coa-yypt-dev-postgres | data-coa-postgres-0 | 5Gi | worker /var/lib/coa/yypt-dev/postgres | /var/lib/postgresql/data，PGDATA 为其 pgdata 子目录 | 999:999 / 0700 |

总参考容量 **95Gi = NFS 35Gi + 本地盘 60Gi**，需另留快照、备份和增长空间。PV 的 capacity 字段不对目录自动限额；NAS/本地盘的目录配额须由管理员设置。三个数据库目录都不能是 NFS/CIFS 挂载，不能是容器临时层、tmpfs 或短期测试目录。

所有 PVC/PV 保留 RWO 和 Filesystem；RWO 不能当作文件锁，也不等于强制只有一个写进程。数据库 StatefulSet 固定单副本，后端 Deployment 保持单副本 Recreate。PV reclaimPolicy=Retain，删除 PVC 不会自动擦除目录，旧 claimRef/数据的回收和重新绑定由管理员处理，不自动清空重建。

节点本地卷没有跨节点自动故障转移。指定 worker 故障时数据库会停机/Pending；恢复同一持久盘/节点，或按一致性备份迁移并重新创建合适的 PV。不要在不同节点创建同名空目录冒充恢复。需要高可用时另做数据库复制和块存储方案，不能给此单实例直接扩副本。

## 3. 管理员准备目录

先在 Rancher/运维 kubeconfig 下读取 worker 清单，选定 Linux amd64 worker，确认 `kubernetes.io/hostname` 标签、盘类型和容量。

```bash
kubectl get nodes -L kubernetes.io/hostname,kubernetes.io/os,kubernetes.io/arch
```

在 **NFS 服务端**创建目录及 UID/GID。若 NAS 不提供 Linux shell，通过 NAS 管理界面创建相同导出可见目录，设置等价的属主、权限及配额；不要在运维机本地误建这些路径。

```bash
sudo bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/prepare-directories.sh \
  nfs /ZJS_SZCX_SMTP/coa/yypt-dev
```

以上脚本只适用于该路径在服务端真实存在的 POSIX shell 环境；NAS 的管理路径与导出可见路径不一致时由管理员对应转换。保留 root_squash，通过服务端设置 1000:1000 解决写权限；应用不使用 root initContainer 执行 chown。服务端需允许目标 worker 网段访问，核对 rw、可靠同步导出/稳定写入以及实际配额。Linux NFS 服务端可用 `exportfs -v` 核对，不把本机 mount 输出当作服务端 sync 配置证据。

在 **选定数据库 worker** 先挂好持久盘，再创建目录。

```bash
sudo bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/prepare-directories.sh \
  local /var/lib/coa/yypt-dev
findmnt -T /var/lib/coa/yypt-dev
```

脚本仅接受 ext4/xfs，避免把名字叫 local 的网络挂载误用作数据库盘。它只创建缺失目录，已有目录的属主/模式不匹配则拒绝，不递归改写旧业务数据。SELinux 拒绝时由管理员为专用路径配置合适的容器文件标签，不关闭 SELinux。Pod 的 fsGroup 不代替服务端/节点目录预置，也不以 chmod 777 解决权限。

## 4. 验证 NFS 后才能放行应用卷

在两台不同 worker 上使用相同服务端和专用导出子树挂载。节点需有 NFS 客户端工具；`hard,proto=tcp` 是新 PV 的显式默认值，协议版本先协商并核对，确认支持后才在计划中添加 nfsvers=4.1 等值。

```bash
for directory in ttl-releases ttl-revisions sdm-state; do
  sudo mkdir -p "/mnt/coa-yypt-dev/$directory"
  sudo mount -t nfs -o hard,proto=tcp \
    "192.168.100.166:/ZJS_SZCX_SMTP/coa/yypt-dev/$directory" \
    "/mnt/coa-yypt-dev/$directory"
  findmnt -T "/mnt/coa-yypt-dev/$directory" -o TARGET,SOURCE,FSTYPE,OPTIONS
done
```

三个挂载源与 PV 的 nfs.path 完全一致，需确认 NAS 允许挂载这些子目录；NFSv3 另需核对 rpcbind/mountd/lockd 等受控端口，不以关闭锁来避开网络要求。以应用 UID/GID 1000 执行探测，不以 root 的写入成功代替应用可写。两台 worker 均须执行三个目录的 I/O 测试，使用预装 Python 3，无需 pip。

```bash
for directory in ttl-releases ttl-revisions sdm-state; do
  sudo -u '#1000' -g '#1000' -- python3 \
    deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
    "/mnt/coa-yypt-dev/$directory" --mode io
done
```

在 worker A 对每个目录运行持锁探针，看到 LOCKS_HELD 后，在 60 秒内由 worker B 执行 contend。示例为 sdm-state，另外两个目录同样验证。

```bash
# worker A
sudo -u '#1000' -g '#1000' -- python3 \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
  /mnt/coa-yypt-dev/sdm-state --mode hold --seconds 60
```

```bash
# worker B, while worker A is holding both locks
sudo -u '#1000' -g '#1000' -- python3 \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
  /mnt/coa-yypt-dev/sdm-state --mode contend
```

A 结束后，B 使用 --mode acquire，应能重新获得 flock 和 POSIX 锁。同一节点的两个进程测试只能证明客户端进程间锁，不能替代这个跨节点检查。探针只创建 `.coa-io-*` 临时文件和 `.coa-lock-probe/`，不改业务文件。

还需检查客户端 B 能看到客户端 A 已发布/替换的唯一探针内容，确认实际访问缓存策略；重新调度后仍能读取数据。服务端稳定写入、断网恢复和故障后持久性需结合 NAS 厂商保证和受控故障演练验收。基础探测通过不等于断电持久性或生产高可用已经验证。禁止使用 soft/nolock/local_lock 等选项使失败测试降级通过；路径/权限/锁无法满足时，这三个卷也改用合格的持久存储。

PostgreSQL 若后续考虑改用 NFS，需单独满足官方 hard、sync/稳定写入要求，并做实际 PostgreSQL initdb、持续事务、崩溃恢复及备份还原验收。当前三本地盘模板不自动切成 PostgreSQL NFS。

## 5. 渲染六个 PV/PVC 及三阶段应用清单

在运维机仓库根目录执行。管理员节点名不是可猜测默认值，先复制示例到私有配置目录，修改 local.node 为实际 hostname 标签值；NFS root/本地 root 与实际准备目录保持一致。

```bash
set +x
set -euo pipefail
: "${COA_CONFIG_DIR:?已有私有配置目录绝对路径}"
: "${COA_OUTPUT_DIR:?渲染目录绝对路径}"
: "${COMMIT_ID:?已推送业务镜像的完整40位标签}"
export COA_PYTHON="${COA_PYTHON:-$PWD/.venv/bin/python}"
if [ ! -e "$COA_CONFIG_DIR/storage-static.json" ]; then
  cp deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/storage.example.json \
    "$COA_CONFIG_DIR/storage-static.json"
  chmod 600 "$COA_CONFIG_DIR/storage-static.json"
fi
# Edit local.node in storage-static.json before running the renderer.
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/render.py \
  --tag "$COMMIT_ID" --storage-mode static \
  --static-storage-config "$COA_CONFIG_DIR/storage-static.json" \
  --output "$COA_OUTPUT_DIR"
```

产生 storage-pvs.yaml、storage-claims.yaml、infra.yaml、bootstrap.yaml、apps.yaml。`static-storage/pvs.yaml` 含占位符，不能直接 apply；渲染器拒绝未替换节点、共享根目录及不安全挂载选项。六个 PV 的 claimRef 和 PVC 的 volumeName 相互预绑定；StatefulSet data 模板也写入对应预绑定，保留生成名 `data-coa-组件-0`。每个 PVC 标记计划摘要，避免把不同 NAS/目录/节点的旧绑定误当成新配置。

## 6. 管理员预建存储，CD 只验收绑定

管理员使用已确认的目标 kubeconfig，具备集群级 PV 和 yypt-dev PVC 权限。先确认这六个新 PV/PVC 名称没有被其他存储占用；若已经存在动态绑定或旧数据，停止并按迁移方案处理，不直接覆盖不可变字段。

```bash
kubectl get namespace yypt-dev
kubectl apply --dry-run=server -f "$COA_OUTPUT_DIR/storage-pvs.yaml"
kubectl apply -f "$COA_OUTPUT_DIR/storage-pvs.yaml"
kubectl apply --dry-run=server -f "$COA_OUTPUT_DIR/storage-claims.yaml"
kubectl apply -f "$COA_OUTPUT_DIR/storage-claims.yaml"
kubectl -n yypt-dev get pvc
kubectl get pv coa-yypt-dev-ttl-releases coa-yypt-dev-ttl-revisions \
  coa-yypt-dev-sdm-state coa-yypt-dev-extenddb coa-yypt-dev-seaweedfs coa-yypt-dev-postgres
```

等待六个 PVC 全部显示 Bound，再验证。kubectl v1.21 不依赖新版 wait 的 jsonpath 条件语法，也不把 PVC phase=Bound 当作 condition=Bound。

```bash
"$COA_PYTHON" deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static_storage.py \
  --config "$COA_CONFIG_DIR/storage-static.json" --kubectl "${COA_KUBECTL:-kubectl}"
```

安装/首装脚本静态分支只读取六个 PVC 的状态、专用 PV 名、class、模式、容量及计划摘要，不申请集群级 PV 写权限。管理员负责实际 PV source、nodeAffinity、目录和验收证据。管理员变更计划后必须重新审查实际绑定，不只修改注解来绕过检查。

## 7. 首装与流水线参数

私有配置包包含 storage-static.json。所有其他身份、SDM、模型服务、仓库认证文件按 [基础设施安装手册](INFRASTRUCTURE.md) 准备。

```bash
export COA_STORAGE_MODE=static
export COA_STATIC_STORAGE_CONFIG="$COA_CONFIG_DIR/storage-static.json"
unset STORAGE_CLASS
bash deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/rancher-first-deploy.sh
```

CodeArts 设置如下，其他参数沿用 [Rancher 首装配置](RANCHER_FIRST_DEPLOY.md)。

| 参数 | 值 |
|---|---|
| COA_STORAGE_MODE | static |
| COA_STATIC_STORAGE_CONFIG | /tmp/coa-yypt-dev-config/storage-static.json |
| STORAGE_CLASS | 留空，不再作为静态模式前置条件 |
| COA_CONFIG_PARTS 及私密分片 | 补齐实际文件后重新生成，必须包含 storage-static.json |

CodeArts 的 `COA yypt-dev 首次部署` 步骤已保存新版完整命令：默认 static，StorageClass 检查仅在 dynamic 模式执行；镜像仍为内网 `coa-deploy-tools:amd64-v2-k8s120`，步骤保持禁用。私有配置分片尚未补齐，未启动首装。手动配置其他任务时，整体使用 [Rancher 首装文档](RANCHER_FIRST_DEPLOY.md) 中的完整命令。首装入口在修改 ConfigMap/Secret 前验证全部静态 PVC；Pending、错绑、计划不一致都会停止。不会在 CD 中自动创建 PV，不会更改已有 NAS 导出，不会把数据库临时改为 emptyDir/hostPath。

目前仍需现场提供：实际数据库 worker hostname 和持久盘、NAS 专用目录及访问/写入/锁验收、六个 PV/PVC 的管理员创建、初始管理员与模型配置。静态 PV 解决没有 StorageClass 的绑定方式，不等于这些资源已经准备或目标集群已经验收。

## 验证记录

本次 35 项相关回归通过，覆盖静态/动态入口、六组预绑定、计划漂移/Pending/错绑拒绝及修改应用资源前停止。固定内网 CD 镜像在禁网条件下完成五份清单渲染。Linux 隔离容器验证目录 1000:1000/2770 的创建、重复执行保留、UID 1000 的写入/fsync/rename，以及已有错误权限拒绝；锁探针在同机独立进程验证持锁/争用/释放。当前 ExtendDB 固定镜像的 SQLite WAL 已实测。以上不代表目标 NAS 上的跨节点探测、服务端 sync、故障持久性、真实节点目录或集群 apply 已完成。

## Rancher 现有账号核对与运维交接

在目标集群 `03-3rd-dev2`（`c-j8hlp`）、项目 `szcx-1-语义平台` 中，当前浏览器登录账号可以读取 PV 列表和已有 yuyi 的存储配置。PV 列表显示 31 个卷，StorageClass 为 0，未显示 PV 创建入口。内置 kubectl 已成功连接，执行以下实际权限检查返回 `no`。

```bash
kubectl auth can-i create persistentvolumes
```

因此，六个 PV 的创建需要集群管理员执行。当前账号的 PVC、ConfigMap、Secret、Deployment、StatefulSet 和 Job 写权限尚未逐项验证。权限清单查询曾输出结果，但后续终端输入和页面加载异常，切换 PVC 页面及刷新后出现空白，未获得完整核对结果。不能由可查看资源或可打开终端推断写权限，也不能由浏览器登录账号推断 CD rancherToken 的权限。此次未创建或修改任何集群业务资源、PV/PVC、NAS 目录或节点目录。

恢复控制台后，分别以浏览器账号和 CD 实际身份执行以下只读检查。`can-i` 的允许结果表示 RBAC 许可，创建时仍受准入策略和配额约束。

```bash
kubectl auth can-i list nodes
kubectl auth can-i create persistentvolumeclaims --namespace yypt-dev
kubectl auth can-i patch persistentvolumeclaims --namespace yypt-dev
kubectl auth can-i create configmaps --namespace yypt-dev
kubectl auth can-i create secrets --namespace yypt-dev
kubectl auth can-i create deployments.apps --namespace yypt-dev
kubectl auth can-i create statefulsets.apps --namespace yypt-dev
kubectl auth can-i create jobs.batch --namespace yypt-dev
kubectl auth can-i create services --namespace yypt-dev
kubectl auth can-i create pods/exec --namespace yypt-dev
```

运维配合事项按以下顺序完成，可以直接使用本文第 2–6 节的目录、权限、脚本和清单。

| 配合方 | 需要完成的工作 | 交付结果 |
|---|---|---|
| K8s/服务器运维 | 选择 Linux amd64 worker，核对 hostname 标签，提供至少 60Gi 可用 ext4/xfs 持久盘并留增长空间，准备三个数据库目录 | 实际节点标签值、文件系统/容量和目录权限检查结果 |
| NAS 运维 | 在 192.168.100.166 为三个应用卷准备专用目录，配置 UID/GID、配额、worker 访问和可靠同步写入 | 三个导出可见路径、导出参数及配额结果 |
| K8s 与 NAS 运维 | 在两台 worker 执行 NFS I/O、跨节点锁、读后可见性和受控恢复检查 | 实际协议/挂载参数和验收记录 |
| 集群管理员 | 按实际节点与目录渲染并创建六个专用 PV | PV source、nodeAffinity、claimRef 和 Retain 核对结果 |
| 有 yypt-dev PVC 权限的账号 | 创建六个配套 PVC，检查 Bound 和计划摘要 | 六组绑定结果，可由当前账号在写权限确认后执行 |

创建工作负载不能代替为 NAS 和数据库节点准备持久盘。NAS 管理及节点操作系统权限本次未获得验证，须由具有相应权限的运维执行。无需为了首装给应用账号授予集群管理员权限，管理员完成 PV 后可继续使用命名空间内的部署权限。
