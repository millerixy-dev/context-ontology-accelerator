# COA yypt-dev 首次部署存储准备清单

请协助为 COA 准备同一台 Worker 持久盘上的六个静态 local PV，并完成六个 PVC 的绑定。目标集群为 Rancher `03-3rd-dev2`（`c-j8hlp`），项目 `szcx-1-语义平台`，命名空间 `yypt-dev`。参考数据容量合计 95Gi，另留增长、备份和文件系统空间。

交付范围为 Worker、持久盘、目录、PV/PVC 和存储检查结果。存储准备完成后，由应用部署人员补齐身份/模型配置并运行 COA 首装。当前应用账号已实测无创建 PV 权限，需要集群管理员执行 PV 创建。

## 一、Worker 与权限要求

- 选择一台 Ready、可调度的 Linux amd64 Worker，记录节点资源名称和 `kubernetes.io/hostname` 标签值。六个 PV 使用同一个 hostname 标签值。
- 持久盘使用 ext4 或 xfs。六个目录均落在同一台 Worker 的持久盘上，确认磁盘来源、实际可用容量、开机自动挂载和挂载先于相关工作负载启动。节点重启后挂载和数据应保留。
- 核对 CPU、内存余量、Pod 数、污点和现有负载，满足后端及 ExtendDB、SeaweedFS、PostgreSQL 的调度与运行需求。资源应根据应用清单和实际负载预留，PV 容量不代表 CPU/内存要求。
- 节点可访问内网镜像仓库 `registry-3rd.xhszjs.com`，能够使用已有 K8s 网络、DNS 和集群 Service。
- 节点操作需要 root/sudo。预装 Bash、coreutils、util-linux（findmnt）和 Python 3。运维机需要 Git、与目标 K8s 1.20 兼容的 kubectl，以及带 PyYAML 的 Python，可使用已有工具环境，无需安装 pip。
- 集群操作身份需要读取目标节点、命名空间、PV/PVC，创建 PV，并在 yypt-dev 创建/查询 PVC。首次 apply 还需相应 patch 权限。PV 为集群级资源，应用部署账号无需因此获得集群管理员权限。

此拓扑使用单节点数据盘。该 Worker 故障时后端和三个数据库会受影响，需要恢复原节点/盘或按一致性备份迁移。六个目录共享盘容量及 I/O，PV capacity 不会自动建立目录配额。

## 二、六个目录与 PV/PVC 对照

默认根目录为 `/var/lib/coa/yypt-dev`。若持久盘挂载在其他路径，可使用对应专用子目录，根目录最后一级仍为 `yypt-dev`，并在下文所有步骤使用相同路径。

| Worker 目录 | UID:GID | 模式 | 容量 | PV 名称 | PVC 名称（yypt-dev） |
|---|---|---|---|---|---|
| /var/lib/coa/yypt-dev/ttl-releases | 1000:1000 | 2770 | 10Gi | coa-yypt-dev-ttl-releases | coa-sdm-ttl-releases |
| /var/lib/coa/yypt-dev/ttl-revisions | 1000:1000 | 2770 | 20Gi | coa-yypt-dev-ttl-revisions | coa-sdm-ttl-revisions |
| /var/lib/coa/yypt-dev/sdm-state | 1000:1000 | 2770 | 5Gi | coa-yypt-dev-sdm-state | coa-sdm-ttl-state |
| /var/lib/coa/yypt-dev/extenddb | 65532:65532 | 0700 | 5Gi | coa-yypt-dev-extenddb | data-coa-extenddb-0 |
| /var/lib/coa/yypt-dev/seaweedfs | 1000:1000 | 0700 | 50Gi | coa-yypt-dev-seaweedfs | data-coa-seaweedfs-0 |
| /var/lib/coa/yypt-dev/postgres | 999:999 | 0700 | 5Gi | coa-yypt-dev-postgres | data-coa-postgres-0 |

统一使用 Filesystem、ReadWriteOnce、`storageClassName: ""` 和 `persistentVolumeReclaimPolicy: Retain`。每个 PV 的 claimRef 指定表中 PVC，每个 PVC 的 volumeName 指定表中 PV。所有 PV 包含同一 hostname 的 required nodeAffinity。

PV 模板位于 [static-storage/pvs.yaml](static-storage/pvs.yaml)，PVC 模板位于 [static-storage/claims.yaml](static-storage/claims.yaml)。必须按下面命令渲染，以替换节点/目录占位符并为 PVC 写入计划摘要。

## 三、运维机核对集群和节点

以下代码块使用 Bash，在包含项目仓库的运维机上执行。先切到已配置的目标 kubeconfig/context，核对输出确实对应 `c-j8hlp`，再继续。上下文名称取决于本机 kubeconfig，不能仅依靠命名空间判断目标集群。

```bash
set -euo pipefail
set +x
kubectl config current-context
kubectl cluster-info
kubectl get namespace yypt-dev
kubectl get nodes -L kubernetes.io/hostname,kubernetes.io/os,kubernetes.io/arch
```

填写实际节点资源名称，然后运行以下命令。`COA_STORAGE_HOSTNAME` 自动从节点标签读取，用于最终 PV 亲和性。

```bash
export COA_STORAGE_NODE='REPLACE_ACTUAL_NODE_NAME'
export COA_STORAGE_ROOT='/var/lib/coa/yypt-dev'
test "$COA_STORAGE_NODE" != REPLACE_ACTUAL_NODE_NAME
kubectl get node "$COA_STORAGE_NODE" -o wide
kubectl describe node "$COA_STORAGE_NODE"
test "$(kubectl get node "$COA_STORAGE_NODE" -o jsonpath='{.metadata.labels.kubernetes\.io/os}')" = linux
test "$(kubectl get node "$COA_STORAGE_NODE" -o jsonpath='{.metadata.labels.kubernetes\.io/arch}')" = amd64
test "$(kubectl get node "$COA_STORAGE_NODE" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')" = True
test "$(kubectl get node "$COA_STORAGE_NODE" -o jsonpath='{.spec.unschedulable}')" != true
export COA_STORAGE_HOSTNAME="$(kubectl get node "$COA_STORAGE_NODE" -o jsonpath='{.metadata.labels.kubernetes\.io/hostname}')"
test -n "$COA_STORAGE_HOSTNAME"
kubectl auth can-i create persistentvolumes
kubectl auth can-i patch persistentvolumes
kubectl auth can-i create persistentvolumeclaims --namespace yypt-dev
kubectl auth can-i patch persistentvolumeclaims --namespace yypt-dev
```

权限结果须由有相应权限的身份完成。运维在 describe 输出中另行核对污点、资源与事件。后续工作负载使用调度器和 PV nodeAffinity，不设置 nodeName。

## 四、在选定 Worker 准备目录

将仓库中的 `static-storage/prepare-directories.sh` 和 `static-storage/nfs_probe.py` 提供给该 Worker，或在 Worker 使用已下载的项目仓库。以下命令在 Worker 的项目根目录执行，`COA_STORAGE_ROOT` 与第三节保持一致。

磁盘分区、格式化、挂载和开机自动挂载由服务器运维按实际设备完成。下列命令只检查挂载并创建目录，不格式化设备。先确认持久盘挂载就绪，再执行目录脚本。

```bash
set -euo pipefail
export COA_STORAGE_ROOT='/var/lib/coa/yypt-dev'
export COA_STORAGE_BASE='deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev'
hostname
lsblk -f
findmnt -T "$(dirname "$COA_STORAGE_ROOT")" -o TARGET,SOURCE,FSTYPE,OPTIONS
df -hT "$(dirname "$COA_STORAGE_ROOT")"
sudo bash "$COA_STORAGE_BASE/static-storage/prepare-directories.sh" local "$COA_STORAGE_ROOT"
findmnt -T "$COA_STORAGE_ROOT" -o TARGET,SOURCE,FSTYPE,OPTIONS
df -hT "$COA_STORAGE_ROOT"
for directory in ttl-releases ttl-revisions sdm-state extenddb seaweedfs postgres; do
  sudo stat -c '%n uid=%u gid=%g mode=%a' "$COA_STORAGE_ROOT/$directory"
  findmnt -T "$COA_STORAGE_ROOT/$directory" -o TARGET,SOURCE,FSTYPE,OPTIONS
done
```

三个应用目录使用 2770，包括 setgid 位。数据库目录使用各自 UID/GID 的 0700。脚本对已有错误权限或符号链接目录会停止，由运维审查原有数据后处理。SELinux 启用时为专用目录配置合适的容器文件标签。

继续以应用 UID/GID 检查三个应用目录。探针仅写入自身的临时文件和锁文件。

```bash
for directory in ttl-releases ttl-revisions sdm-state; do
  sudo -u '#1000' -g '#1000' -- python3 \
    "$COA_STORAGE_BASE/static-storage/nfs_probe.py" \
    "$COA_STORAGE_ROOT/$directory" --mode io
done
```

在同一 Worker 的终端 A 执行持锁测试，看到 LOCKS_HELD 后在 60 秒内由终端 B 检查争用。两个终端使用相同路径和探针文件位置。

```bash
# Terminal A
sudo -u '#1000' -g '#1000' -- python3 \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
  /var/lib/coa/yypt-dev/sdm-state --mode hold --seconds 60
```

```bash
# Terminal B, while A holds the locks
sudo -u '#1000' -g '#1000' -- python3 \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
  /var/lib/coa/yypt-dev/sdm-state --mode contend
```

A 释放锁后，在 B 执行以下命令，应能重新获得两种锁。

```bash
sudo -u '#1000' -g '#1000' -- python3 \
  deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev/static-storage/nfs_probe.py \
  /var/lib/coa/yypt-dev/sdm-state --mode acquire
```

自定义根目录时同步替换以上锁探针路径。探针文件名保留 nfs_probe.py，适用于本次节点本地 POSIX 文件系统。

## 五、在运维机生成最终存储清单

回到第三节运维机的项目仓库根目录，保留已核对的节点变量。使用分支 `dev/v0.4.0` 的最新存储文件，至少包含提交 `f26d618`。以下仅渲染 PV/PVC，不需要业务镜像标签或模型服务凭据，不运行应用安装。

```bash
set -euo pipefail
set +x
umask 077
: "${COA_STORAGE_HOSTNAME:?先完成第三节的节点标签读取}"
: "${COA_STORAGE_ROOT:?与 Worker 目录准备步骤一致}"
export COA_STORAGE_BASE="$PWD/deploy/enterprise-k8s/sdm-rdflib/first-deploy/yypt-dev"
export COA_STORAGE_OUTPUT="$HOME/.local/state/coa/yypt-dev-storage"
export COA_PYTHON="${COA_PYTHON:-python3}"
"$COA_PYTHON" -c 'import yaml'
mkdir -p "$COA_STORAGE_OUTPUT"
"$COA_PYTHON" - <<'PY'
import json
import os
import runpy
from pathlib import Path
import yaml

output = Path(os.environ['COA_STORAGE_OUTPUT'])
plan = {
    'version': 2,
    'local': {
        'node': os.environ['COA_STORAGE_HOSTNAME'],
        'root': os.environ['COA_STORAGE_ROOT'],
    },
}
config = output / 'storage-static.json'
config.write_text(json.dumps(plan, indent=2) + '\n')
config.chmod(0o600)
module = runpy.run_path(str(Path(os.environ['COA_STORAGE_BASE']) / 'static_storage.py'))
pvs, claims = module['storage_manifests'](module['load_plan'](config))
(output / 'storage-pvs.yaml').write_text(yaml.safe_dump_all(pvs, sort_keys=False))
(output / 'storage-claims.yaml').write_text(yaml.safe_dump_all(claims.values(), sort_keys=False))
print(f'Created six PVs, six PVCs and the storage plan in {output}')
PY
cat "$COA_STORAGE_OUTPUT/storage-static.json"
cat "$COA_STORAGE_OUTPUT/storage-pvs.yaml"
cat "$COA_STORAGE_OUTPUT/storage-claims.yaml"
```

运维机没有 PyYAML 时，使用预装该依赖的现有运维 Python 环境设置 COA_PYTHON，或将计划交给应用团队通过内网 `coa-deploy-tools:amd64-v2-k8s120` 生成同一组清单。无需为存储准备安装完整业务依赖。

## 六、创建与验收 PV/PVC

下面先检查同名资源。全新部署应未占用这六组名称。若存在旧绑定、旧数据或其他来源的同名 PV/PVC，由管理员审查后处理，不能直接覆盖不可变的卷来源和节点绑定。

```bash
kubectl get pv -o wide
kubectl --namespace yypt-dev get pvc -o wide
kubectl apply --dry-run=server -f "$COA_STORAGE_OUTPUT/storage-pvs.yaml"
kubectl apply --dry-run=server -f "$COA_STORAGE_OUTPUT/storage-claims.yaml"
```

核对渲染后的六个 local.path、hostname、claimRef、volumeName、空 class、容量和 Retain，确认与已经准备的磁盘目录一致，再创建。

```bash
kubectl apply -f "$COA_STORAGE_OUTPUT/storage-pvs.yaml"
kubectl apply -f "$COA_STORAGE_OUTPUT/storage-claims.yaml"
kubectl get pv coa-yypt-dev-ttl-releases coa-yypt-dev-ttl-revisions \
  coa-yypt-dev-sdm-state coa-yypt-dev-extenddb coa-yypt-dev-seaweedfs coa-yypt-dev-postgres
kubectl --namespace yypt-dev get pvc coa-sdm-ttl-releases coa-sdm-ttl-revisions \
  coa-sdm-ttl-state data-coa-extenddb-0 data-coa-seaweedfs-0 data-coa-postgres-0 -o wide
"$COA_PYTHON" "$COA_STORAGE_BASE/static_storage.py" \
  --config "$COA_STORAGE_OUTPUT/storage-static.json" --kubectl kubectl
```

最后一条命令应输出六个专用 PVC 全部 Bound 且匹配计划。控制器尚未完成绑定时稍后重新执行。失败时读取 PV/PVC 的 describe 和命名空间事件，不反复删除重建卷。

```bash
kubectl --namespace yypt-dev describe pvc coa-sdm-ttl-releases coa-sdm-ttl-revisions \
  coa-sdm-ttl-state data-coa-extenddb-0 data-coa-seaweedfs-0 data-coa-postgres-0
kubectl --namespace yypt-dev get events --sort-by=.metadata.creationTimestamp
```

## 七、请回传给应用部署人员

- 实际节点资源名称、hostname 标签值、Linux amd64/Ready/污点和资源核对结果。
- 持久盘设备/挂载点、文件系统、实际可用容量、开机挂载与备份恢复安排。
- 六个目录的 stat/findmnt 输出，以及应用 I/O 和锁探针结果。
- 最终 `storage-static.json`、`storage-pvs.yaml`、`storage-claims.yaml`，六组 Bound 输出和计划校验成功结果。

应用部署人员将同一份 storage-static.json 放入私有配置目录并重新生成流水线配置分片，使用 COA_STORAGE_MODE=static 执行首装。PVC Bound 后还需验证实际 Pod 调度、数据库初始化和应用业务流程。此次存储交接不包含实际应用部署验收。
