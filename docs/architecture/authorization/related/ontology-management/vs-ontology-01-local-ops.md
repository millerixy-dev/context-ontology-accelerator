# VS-ONTOLOGY-01 本地环境操作手册（任务 1.10）

本地本体目录与发布链路的启动、回退、资源隔离与账号分工。与 [设计文档](vs-ontology-01.md)、[存储验证报告](vs-ontology-01-storage-validation.md) 互引；验收与回滚演练在任务 4.7 / 6.x 执行。

## 1. 资源地图（本机实测 2026-12-21）

| 资源 | 端口 / 位置 | 用途 | 归属 |
| --- | --- | --- | --- |
| `vs-console01-extenddb` | 127.0.0.1:18080 | VS01 授权数据（coa-poc-roles、coa-poc-resource-role-mappings、namespaces） | VS-CONSOLE-01/02，**不得写入** |
| `vs-onto01-extenddb-<RUN>` | 127.0.0.1:18090 | 本体 Registry/IngestJob/幂等验证与运行 | 本 change（按 RUN_ID 隔离） |
| SeaweedFS S3（`weed server`） | 127.0.0.1:18333 | 上传暂存桶 `ontology-uploads-local` | 本 change |
| Keycloak `coa-vs-auth02-keycloak` | 127.0.0.1:8081 | 真实 OIDC 发行（realm `coa-local-test`） | VS-AUTH-02，复用 |
| Fuseki-a / Fuseki-b | 127.0.0.1:3031 / 3032 | VS01 现行部署槽，**在用** | VS01，不得占用 |
| Fuseki `coa-vs-onto01-fuseki-a/b` | 127.0.0.1:3033 / 3034 | 本地发布部署专用候选槽（4.4 起在用） | 本 change |

镜像/二进制固定值：

- ExtendDB：`extenddb/extenddb-dev@sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074`（1.2.0，容器内固定 18080）
- SeaweedFS：4.58，tarball md5 `d6a0d30786a6425c0cd1c6a30b57041c`，二进制 build `de24ffb097c85e6db7facb198439db38c8952b3a`
- Keycloak：`quay.io/keycloak/keycloak:26.4.7`
- Fuseki 候选槽：`openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2`（与 VS01 槽同一固定摘要；卷 `coa-vs-onto01_tdb-a/b`，配置 `deploy/macos/vs-onto01/fuseki/`，双配置 `coa-deploy.ttl`（候选写入）/`coa-online.ttl`（在线只读））
- 基线提交：`24b3c73`（实施起点）；0.4.0 行为基线 `9318d98a`

## 2. 表名与凭据来源

| 表 | 端点 | 键布局 | 凭据 |
| --- | --- | --- | --- |
| `vs-onto01-ontology` | 18090 | PK/SK（`NAMESPACE#…/ONTOLOGY#…`） | extenddb-dev 内置示例对 |
| `vs-onto01-idempotency` | 18090 | PK-only | 同上 |
| `vs-onto01-roles` / `vs-onto01-rrm` | 18090 | 原生 Roles/RRM 布局 | 同上 |
| namespaces 表 | 18090 | VS-CONSOLE-02 布局 | 同上 |
| `coa-poc-roles` / `coa-poc-resource-role-mappings` | **18080（只读）** | VS01 原生 | 同上 |
| `ontology-uploads-local` 桶 | 18333 | `ontology-uploads/{UUID}/{uploadId}/{filename}` | s3.config 专用对（admin 建桶；uploader 仅本桶读写） |

凭据全部来自本机隔离配置：ExtendDB 用 dev 镜像内置的 AWS 文档示例对；S3 用 `s3-env.json` 记录的专用对；无任何云端 IAM、STS、IMDS 路径（空目录预检已验证）。凭据值不出现在本手册与证据文件中，均以脱敏标识引用。

## 3. 状态目录

- 本地控制面状态：`<state-dir>/control.sqlite3`（管理模式启动前置校验：目录必须已存在，缺失即拒绝启动、绝不静默创建）。
- 证据目录：`~/.vs-onto01-evidence/<RUN_ID>/`（JSONL 证据、env 清单、weed 数据目录）。
- 上传暂存与参考快照在桶内按前缀隔离（临时上传 vs 不可变快照），清理规则在 3.7 任务落地。

## 4. 启动顺序

1. **ExtendDB**：`scripts/vs-ontology-01/run_storage.py up --run-id <RUN>`（建表、固定镜像、回环端口）。
2. **S3 暂存**：`scripts/vs-ontology-01/s3_env.py up <RUN>`（ weed server + 建桶 + CORS；`browser_fixtures.py` 生成浏览器测试签名）。
3. **控制面**：`coa-local-api` Profile 模式或加 `--enable-namespace-management --control-state-dir <已存在目录>`；端点环境先装（`COA_AUTH_ENDPOINT` 等指向 18090），失败路径见 `test_cli_gate.py`。
4. **Web / MCP**：沿用 VS-CONSOLE-02 既有入口（Keycloak 8081、本地控制面 8912+）。
5. **Fuseki 候选槽**：`./scripts/vs-onto01-slots.sh up`（首次运行自动生成 `deploy/macos/vs-onto01/.env` 随机口令并渲染 shiro.ini；槽位与 VS01 的 fuseki-a/b 完全隔离，端口 3033/3034，命名卷 `coa-vs-onto01_tdb-a/b`）。`deploy a|b` 切候选写配置，`seal a|b` 封存回只读，`down` 停容器**保留卷**，绝不用 `docker compose down -v`。

## 5. 回退步骤

- 本 change 全部资源按 RUN_ID 命名，回退 = `run_storage.py down` + `s3_env.py down`（只删清单登记资源）+ 删除证据目录；VS01/CONSOLE-01/02 的容器、卷、表零接触（预检断言）。
- 控制面回退：关闭 `--enable-namespace-management` 开关即回到四读 Profile 模式；`control.sqlite3` 保留原样。
- 存储选型回退：见[存储验证报告 §6](vs-ontology-01-storage-validation.md)——直接复用为主，外围适配条件写；未出现需要独立 SQLite 目录库的阻断。

## 6. 测试账号分工（与 6.x 验收一致）

| 账号 | 角色 | 验证点 |
| --- | --- | --- |
| bob（owner） | sales 域 Owner | O01 上传、清单、发布、部署全链 |
| steward | data-steward | O04 有写权限对照 |
| viewer | platform-viewer | O04 只读对照 |
| analyst | data-analyst | O04 读权限边界 |
| 无角色主体 | — | O03/O04 全拒绝 |
| 同 IRI 双域用户 | 双域成员 | O03 差异视图与 403 |

账号与 realm 配置复用 Keycloak `coa-local-test`（VS-AUTH-02 已验收）；新增账号按 5.5/6.3 需要补充并在验收报告中记录。

## 7. 空目录预检（已执行）

`scripts/vs-ontology-01/preflight.py`（证据 `~/.vs-onto01-evidence/<RUN>/d7_preflight-evidence.jsonl`，7 项全过）：

1. HOME 指向空目录（含空 `~/.aws`）时，`resolve_ontology_bucket()` 用显式配置解析，无 STS/IMDS/云端配置读取。
2. 只读清点既有容器与卷，coa-vs* 全部保持原状态，本轮零写入。
3. VS01 数据可读：18080 端点 `coa-poc-roles` / `coa-poc-resource-role-mappings` describe + scan 成功。
4. Fuseki 槽位：fuseki-a/b（3031/3032）在用，本地候选槽必须独立命名。

## 8. 本地 API 操作说明（任务 3.7）

本地本体导入通过三个 API 步骤完成，全部走本地控制面（回环，逐请求判权，`manageOntology`/`viewOntology`）。执行由服务端有界执行器完成，客户端只轮询。

### 8.1 普通导入（首次或新对象）

```
1. POST /namespaces/{ns}/ontologies/upload-url
   body: {"filename": "sales.ttl", "contentType": "text/turtle", "ontologyId": "sales-crm", "title": "Sales"}
   → 200 {uploadUrl, s3Key, uploadId, ontologyId, format, expiresAt}
   说明：s3Key 的随机段由服务端生成；地址限时 600 秒，签名绑定键与 If-None-Match: *（防覆盖）。

2. PUT <uploadUrl>（浏览器直传）
   头：Content-Type: text/turtle、If-None-Match: *
   → 200；同键二次上传 409/412（首写者胜，对象不可覆盖）。

3. POST /namespaces/{ns}/ontologies/{ontologyId}/ingest-from-s3
   body: {"s3Key": "<第 1 步返回>", "format": "turtle", "title": "Sales", "clientToken": "<可选>"}
   → 202 {jobId, status: "pending"}
   说明：提交会重新判权并核对绑定（主体、域、本体、键、格式、大小、有效期）。
   任何不匹配均为 409/400 且不创建任务；已登记内容不变。

4. GET /namespaces/{ns}/ontologies/{ontologyId}/ingest-status/{jobId}
   → 200 {result: {jobId, ontologyId, status: pending|running|completed|failed, error?, result?}}
   说明：状态逐字来自任务行；存储或依赖不可用时返回 503，绝不伪造 failed。
```

治理在执行器内离线完成：保留 ID（含编码变体）拒绝、派生标记与受治理词汇剥离、`coa_import:*` 指令拒绝、语法错误拒绝。成功后固化不可变快照（键含摘要），任务 `completed` 并返回 registrationId 与摘要。

### 8.2 重放（clientToken 幂等）

- **同参重放**：同一 `clientToken`、同一参数（去令牌请求体指纹一致）→ 返回原 202 回执与**原 jobId**，不创建新任务、不重新受理。
- **并发重放**：原请求仍在受理窗口（120 秒）内 → 409，稍后按同令牌重放即可查回。
- **改参**：同令牌不同参数 → 409；换令牌或省略令牌 → 视为新请求（新任务）。
- **超时接管**：原受理在 120 秒后仍未落定，后续同令牌请求接管受理；若原执行已写入任务则恢复原回执（同 jobId），否则继续受理。预定结果 ID 在受理前持久化，崩溃在"任务已建、回执未缓存"之间时重放仍能恢复原 jobId。
- 邮箱变更不影响重放键（按稳定主体 id 与域定位）；重分配（换域）与撤权后重放先重新判权，403 时不清除已确认结果。

### 8.3 同 ID 冲突

- **两份有效上传争同一 ontologyId**（如两个用户先后导入不同文件、均不带令牌）：产生**两个任务**；先执行者成功登记，后执行者任务终态 `failed`，错误注明登记冲突。已登记内容永不被任务覆盖。
- **与存量 CLI 数据冲突**：ID 已被原生 CLI 写入 → 新任务直接 `failed`（登记冲突），存量行不动。
- **更正重试**：任务失败且未形成正式登记时，失败会释放该 ID 的 `ingesting` 占位；修正内容后重新走 8.1 即可用**同 ID** 成功登记。已成功登记的 ID 必须走"导入新修订"（4.x），不能重新普通导入覆盖。

### 8.4 显式新修订

对已登记本体更新内容：在控制台对选定登记显式选择"导入新修订"——重新申请上传地址（新 uploadId、新键、条件 PUT）、提交新文件，由本地修订流程（POST /local-model/revisions，4.x 任务）复核来源登记、基础修订与摘要后创建新修订。普通导入不产生修订、不更新已发布内容。

### 8.5 重启与恢复

- **重启后不重灌**：任务、登记、幂等记录、快照全部在受控 ExtendDB 与桶内持久化。控制面或执行器重启后直接从存储读回：进行中任务在租约到期后由执行器接管继续（登记、快照与终态写入均幂等，恢复结果与不中断一致）；已完成内容立即可读，不需要重新导入。
- **中断点覆盖**：快照写入后、登记前、登记后终态前中断，恢复均收敛到同一终态（同摘要、同登记、任务恰一次终态）。

### 8.6 临时对象清理

- 暂存对象（`ontology-uploads/` 前缀）与参考快照（`ontology-snapshots/` 前缀）按前缀隔离；清理只作用于暂存前缀。
- 任务到达终态后，其暂存对象才会被删除；清理排除在途对象（租约未过期的 running 任务、未消费的意图），且至少等到上传签名过期之后，防止删除后重放。
- **已登记快照与在途对象绝不被清理**：`ontology-snapshots/` 不在任何清理路径上；正在执行的暂存对象在终态前不受清理影响。
- 失败任务的暂存对象同样在终态后删除；失败占位只释放该任务自己的 `ingesting` 行，已成功登记与他人数据零接触。

## 9. 槽位持久互斥（任务 4.4）

- 注册表：`<state-dir>/slot-registry.sqlite3`，按 `(instance_url, dataset)` 记录占用，跨域共享、随进程重启持久。槽别名 `a`=3033、`b`=3034。
- 状态机：`free → occupied（部署中）→ serving（在役）；serving → retained（被新版本替换，保留给在途读者）；部署失败 → dirty（内容不确定）；`retained/occupied/dirty → free` 仅限受信操作员显式回收（`SlotRegistry.reclaim`，必须 `confirm_drained=True`）。在役槽不可回收。
- 分配规则：只分配 `free` 槽；优先选与当前在役槽不同的物理实例；无空槽即整体失败（写前拒绝），不改任何状态。occupied/retained/dirty 不因超时、重启或指针变化自动释放。
- 已知行为：Fuseki GSP 删除默认图必须带 `?default`（无参 `DELETE /coa/data` 返回 405）；清理候选槽内容用 `DELETE /coa/data?graph=<iri>`（具名图）与 `DELETE /coa/data?default`（默认图）。

## 10. 管理员操作说明（任务 4.7）

### 10.1 识别四类数据

| 数据 | 位置 | 识别方法 |
| --- | --- | --- |
| 参考登记 | ExtendDB `vs-onto01-ontology`（`NAMESPACE#…/ONTOLOGY#…`） | `parseStatus=loaded` 的行 + 不可变快照（`ontology-snapshots/<registrationId>/<digest>.ttl`）；任务/发布/部署都不会改动它 |
| 本地修订 | `<state>/ontologies/<domain>/definitions/<ontology>/v<n>/` | `provenance.json` 记录来源（registrationId、baseRevisionId、内容摘要）；目录一旦写入不可变 |
| 发布清单 | `<state>/ontologies/<domain>/releases/<releaseId>/manifest.json` | releaseId 由图集确定性派生（`r-<sha16>`）；控制库 `releases`/`release_graphs` 记录摘要与图目 |
| 在线版本 | `<state>/control.sqlite3` 的 `namespace_state`（active_release + update_seq）+ 槽注册表 `slot-registry.sqlite3` 的 `serving` 槽 | `deployments` 历史逐条对应一次成功切换 |

### 10.2 部署事故排查

1. **任务 failed 的 reason 字段**：`authorization-forbidden`（执行中撤权，指针未动）、`stale-seq`（expectedSeq 已过期，竞争者指针保留，**不得**用新序号自动重试）、`slot-exhausted`（无空槽，先回收旧槽）、`slot-unavailable`（槽连接丢失，槽转 dirty）、`verification-failed`（候选内容与清单不符）、`conflict`（set_active 条件失败）。
2. **响应丢失**：同 clientToken 重放返回原 202/201 与原结果 ID；部署在"切换已提交、终态未写"之间崩溃由 `resume_expired` 按 expected_seq+1 与活动发布核对后收敛为 completed，不二次切换。
3. **部署历史与指针**：`control.deployment_history` 与 `namespace_state.update_seq` 一一对应；任何 recovery 后先核对 `len(history) == update_seq`。

### 10.3 回收旧槽与 VS01 回滚演练

回收（受信操作员专用，每个槽独立执行）：

1. **停写**：确认没有在途部署任务（`#DEPLOYJOB#` 行状态 pending/running）且控制面不再受理新写入（必要时停写开关）。
2. **核对未决任务**：扫描 `#DEPLOYJOB#` 行，全部处于 completed/failed；failed 的原因已处置（槽已转 dirty 或无需）。
3. **排空读者**：确认没有请求仍在读取目标槽的旧版本（MCP 读端点指向 serving 槽；retained 槽只在切换瞬间可能有在途读）。
4. **核对引用**：`slot-registry.sqlite3` 中目标槽状态为 retained/dirty/occupied 且不是本域 serving；`deployments` 最近记录的 dataset ≠ 目标槽。
5. **清理并释放**：`DELETE /coa/data?graph=<iri>`（逐具名图）+ `DELETE /coa/data?default`，确认 ASK 空图后执行 `SlotRegistry.reclaim(..., confirm_drained=True)`。

VS01 式回滚（回到旧发布）：把目标发布按完整清单装入**另一个**空闲候选槽（禁止复用当前 serving 槽），核验通过后以**当前 update_seq** 条件切换；回滚后 MCP 只读取目标清单（发现入口只看 active 指针指向的发布），不得直接改 SQLite 指针。若需恢复 VS01 在线模型，用 VS01 已有回滚流程（`vs01-slots.sh deploy/rollback` + `rollback` 命令），与本 change 槽位零交集。
