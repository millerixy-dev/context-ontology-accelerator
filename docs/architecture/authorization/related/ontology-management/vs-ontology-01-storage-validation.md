# VS-ONTOLOGY-01 存储验证报告（任务 1.7）

按 [design.md 第 1 节](../../../../../openspec/changes/archive/2026-12-21-vs-ontology-01-local-ontology-management/design.md) 的 D1–D4 在真实 ExtendDB 上完成验证。结果：**原生 Registry、IngestJob、IdempotencyStore 全部直接复用；登记排他、任务代次、上传意图单次消费由本地适配层以条件写补齐（决策规则 2）。不建立独立 SQLite 目录库。**

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 实施基线提交 | `24b3c73`（dev/v0.4.0，VS-CONSOLE-02 归档后） |
| 0.4.0 行为基线 | `9318d98a`（与 [VS-POC-01 报告](../local-engine-backend/vs-poc-01-compatibility-report.md)一致） |
| ExtendDB | 1.2.0，镜像 `extenddb/extenddb-dev@sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074`，容器内固定监听 18080 |
| 隔离 | 容器/卷按 RUN_ID 命名（`vs-onto01-extenddb-<run>`），端口仅发布 `127.0.0.1:18090`；凭据为 extenddb-dev 内置 AWS 文档示例对；`AWS_EC2_METADATA_DISABLED=true`，代理变量全部清除 |
| 表 | `vs-onto01-ontology`（PK/SK）、`vs-onto01-idempotency`（PK-only），每轮新建独立卷 |
| 导入前环境 | `AWS_ENDPOINT_URL_DYNAMODB`、`DYNAMODB_TABLE`、`DYNAMODB_REGION`、`IDEMPOTENCY_TABLE`、`ONTOLOGY_ARTIFACTS_BUCKET`（显式设置以避免 `resolve_ontology_bucket` 的 STS 回退） |
| 目标确认 | 每个用例开头断言 `_get_table()` 的 endpoint 解析为 127.0.0.1 且 `resolve_ontology_bucket()` 等于配置值（不触发 STS） |
| 驱动 | `scripts/vs-ontology-01/`（`run_storage.py up/restart/case/down`；证据 JSONL 位于 `~/.vs-onto01-evidence/<RUN_ID>/`） |
| 验证轮次 | `round-b-20261221`：D1 write 8 项 + 容器重启 + readback 7 项；D2 write 11 项 + 重启 + readback 2 项；D3 16 项；D4 16 项 —— **共 60 项全部通过** |

工作区差异说明：本轮新增 `scripts/vs-ontology-01/` 与 change 规划工件；工作区另有 VS-MCP-01 轮次的未提交改动（`packages/mcp-server` README/pyproject、两份主规格、归档移动），与本轮无关，已列入基线记录。

`pnpm nx run coa-web-app:build --skip-nx-cache` 失败，**仅含预存 `src/components/Chat/step-labels.ts` TS 类型错误**——与 [VS-CONSOLE-02 验收报告](../../implementation/slices/vs-console-02-acceptance-report.md) §4 记载完全一致，非本轮引入（本轮未改动 web-app）。

## 2. D1 · Registry 登记与真实分页 —— 直接复用

实测（15 项证据）：双域同 ID 写读隔离；底层 put 为 create-or-replace（后写覆盖先写）；`ingesting` 占位可写入、完整重写自动清除瞬态 `status`；页长 1 + `ontology_type` 筛选合并核对 17 行有序无重复；120 条 100 KB 被过滤行 + 后部命中项下，过滤空页持续返回续键、续读无重复无遗漏；单次调用在 `MAX_SCAN_CALLS_PER_PAGE=10`（每调用约 1 MB 读取）预算内返回约 100 行后交回续键——**预算耗尽返回续键的行为有实测**；容器重启（卷保留）后全量读回一致。

结论：读写与分页满足本地清单/浏览需求，直接复用。登记排他（防覆盖正式行）不在 put 层，由 D4 外围适配补条件写。

## 3. D2 · IngestJob 状态与可信读取 —— 直接复用

实测（13 项）：`pending→running→completed(+result)` 与 `pending→failed(+error)` 两条路径字段完整保留；`created_at` 在更新中不变；跨域同 jobId 读回 None；`#JOB#`（归纳）与 `#INGESTJOB#` 前缀互不可见；`list_ingest_jobs` 的 status 筛选正确；`DynamoDBDAO.get(consistent_read=True, raise_on_missing_table=True)` 强一致读回刚写入项；缺记录 → `None`，缺表且未开启 raise → `None`（同形，调用方不得推断失败），缺表且开启 raise → `ResourceNotFoundException`（本地映射 503）；容器重启后凭原 jobId 读回两条终态。

结论：直接复用；本地状态查询与恢复核对统一走强一致读，缺表异常映射 503。

## 4. D3 · 幂等记录与接管 —— 直接复用，附本地适配约束

实测（16 项）：`record_key` 四元组任一维度变化即不同键（稳定主体隔离）；`request_fingerprint` 覆盖 token-free body 与路径参数；条件占用、占用中重复 claim 被拒；固定时钟对照 `_claim`：第 119 秒 `Conflict(in_progress)`、第 120 秒 `abandoned` 接管成功；被接管后旧执行者 `complete`（旧 `created_at`）被拒；COMPLETED 未过期重放原响应；24 h 到期点 `ttl <= now` 判过期并 take_over 重新受理，物理记录保留；350 KiB 正文完整保存、超出 1 字节转 `body_omitted` 且重放返回 `completed_not_replayable`（409）；`complete` 条件失败（created_at 不符）时记录仍 IN_PROGRESS；release 后可重新受理。

实测确认的原生限制（带入本地适配）：
1. `take_over` 条件**仅比较 `created_at`**，不校验时间差——120 秒判定在 `_claim` 调用方，且其时钟不可注入。本地后台任务的租约判定必须自带代次与过期条件（复测 D3 已通过假时钟注入验证行为语义）。
2. 到期 take_over 会清除原响应——本地大响应（发布 201 / 部署 202 清单）应保证正文不超 350 KiB，避免落入 `body_omitted` 的 409 重放。
3. `complete` 条件失败残留 IN_PROGRESS 记录——接管判定必须同时核对记录版本与任务状态（D4 S3 的代次条件更新即此适配）。

## 5. D4 · 组合写入、故障恢复与并发 —— 外围适配成立

实测（16 项，七组场景）：

| 场景 | 实测结果 |
| --- | --- |
| S1 并发提交 | 受理中同键 claim False（409）；完成后同参重放返回原 202 与原 jobId；改参 `fingerprint_mismatch` 409；换/省令牌走不同键——**上传意图单次消费须由意图层另行保证**（本地适配职责） |
| S2 竞争首次登记 | 原生普通 put 实测为无条件覆盖（先行写被后写覆盖）；**最小外围适配（`attribute_not_exists OR status=ingesting` 条件写）下恰一胜者**，败者任务 failed(登记冲突)，正式行属于胜者 |
| S3 接管与迟到写入 | 原生 `update_ingest_job` 无代次条件（旧代次回调实测可改写终态）；**代次条件更新下旧代次回调被拒**，新代次以条件更新完成 |
| S4 失败后更正 | `owner_job + ingesting` 条件删除释放自己的占位；同 ID 新对象新请求重试成功；旧失败回调迟到不影响新登记与终态 |
| S5 响应丢失 | 按持久化的幂等记录 + 任务行恢复原回执，`complete` 补回执后重放为 `_Replay`，无第二份结果 |
| S6 中断恢复 | 登记前中断：占位 `ingesting` 在、正式内容未现；登记生效后中断：核对登记行后仅补齐原任务终态，无第二份登记 |
| S7 停服 | 指向无监听端点的独立客户端连接拒绝（= 依赖不可读），异常发生在读取阶段；恢复后按现有记录继续，无重复执行 |

## 6. 选型结论

按 design 决策规则逐项判定：

| 能力 | 判定 | 依据 |
| --- | --- | --- |
| Registry 读写/分页 | **直接复用** | D1 全过 |
| IngestJob put/update/get/list | **直接复用** | D2 全过；本地统一强一致读 |
| IdempotencyStore / record_key / fingerprint | **直接复用** | D3 全过 |
| 登记排他（防覆盖正式行） | **外围适配**：条件 put（`attribute_not_exists OR status=ingesting`） | D1（put 无条件）+ D4 S2（适配后恰一胜者） |
| 任务租约与代次 | **外围适配**：条件 update（核对 generation） | D1（update 无代次条件）+ D4 S3 |
| 上传意图单次消费 | **外围适配**：意图层独立条件绑定用途与指纹 | D4 S1（换/省令牌不受幂等键保护） |
| 独立 SQLite 目录库 | **不采用** | 未出现"外围适配仍不可复现的隔离/幂等/崩溃一致性阻断"，决策规则 3 未触发 |

复测计划：任务 3.5 接入真实对象存储（快照写入）后复测 D4 的 S5/S6（真实落盘中断路径）；任务 6.7 回归含 `test_dynamo_store`、`test_idempotency` 等原生单测。

## 7. 证据位置

- `~/.vs-onto01-evidence/round-b-20261221/`：`d1_registry-evidence.jsonl`（15）、`d2_ingest_job-evidence.jsonl`（13）、`d3_idempotency-evidence.jsonl`（16）、`d4_combined-evidence.jsonl`（16）、`env-up.json`、`manifest-extenddb.json`、`d1-expected.json`。
- `~/.vs-onto01-evidence/s3-a-20261221/`：`d5_s3-evidence.jsonl`（最终轮 19 项）、`s3-env.json`、`weed.log`。
- 全部证据经脱敏（无凭据、无原始令牌；镜像摘要与表名如实记录）。

## 8. D5 · S3 兼容候选实测（任务 1.8，服务端 + 真实浏览器）

**结论：SeaweedFS 4.58 的条件写（`If-None-Match: *` 服务端裁决）成立，防覆盖不靠"覆盖后再查"，满足 design 第 5 节要求，可开放上传。**

候选选择过程（如实记录）：

| 候选 | 结果 |
| --- | --- |
| MinIO（首选） | `dl.min.io` 下载路径已下线（HTTP 410）；GitHub release 无二进制资产（assets=0）；Docker Hub 及国内代理拉取失败 |
| quay.io 镜像 | 被网络策略拦截（401） |
| moto（Python 模拟器） | 不执行 bucket CORS 预检，无法满足"真实浏览器预检"要求，仅可作协议对照 |
| **SeaweedFS 4.58（选定）** | GitHub release `darwin_arm64.tar.gz` md5 `d6a0d30786a6425c0cd1c6a30b57041c` 校验一致，二进制 build `de24ffb0`，sha256 `261f32b1…da393` |

隔离环境（`scripts/vs-ontology-01/s3_env.py`）：

- `weed server` 单机模式，`-ip.bind 127.0.0.1 -ip 127.0.0.1`（`-ip` 必须同时设置，否则 volume 以 LAN IP 注册而 S3 网关回连失败——实测踩坑），端口 18333/19333/18081 仅回环。
- 专用凭据 IAM：s3.config 采用 4.58 proto 格式（`Identity{name, credentials[{accessKey,secretKey}], actions[]}`；旧式顶层 accessKey 会被静默丢弃导致 Available keys: 0——实测踩坑）。admin 可建桶；uploader 仅 `Read:ontology-uploads-local`/`Write:ontology-uploads-local`。
- CORS 规则仅允许精确 Origin `http://127.0.0.1:15173`，AllowedHeaders `if-none-match, content-type`。
- 持久数据目录 + restart 保留（SIGTERM 后必须等端口真正释放再启动，weed 优雅退出可超 9 秒——实测踩坑）。

实测结果（服务端 19 项 + 真实 Chromium 5 项，全部通过）：

| 组 | 实测 |
| --- | --- |
| 条件写 | 预签名 `IfNoneMatch="*"` 首 PUT 200；重复 PUT 409/412 且对象未变；boto3 层 `IfNoneMatch="*"` 二次写入被拒；两线程并发同键恰一 200 |
| 覆盖对照 | 无条件写 `put_object` 连续覆盖（证明必须绑定条件头，与原生 `presign_proposal_artifact_put` 契约一致） |
| 签名行为 | `If-None-Match` 在签名内，调用方必须发送该头（漏发 → 403，与 dynamo_store.py#L172 docstring 一致）；Content-Type 未签名，任意值可用；过期签名 403；换键篡改 403 且目标键无对象 |
| CORS 预检 | 精确 Origin 预检 200 + ACAO 回显 + Allow-Methods 含 PUT；陌生 Origin 无 ACAO 头 |
| 最小权限 | uploader 凭据越权其他桶 403 |
| 重启读回 | weed 进程重启（数据目录保留）后条件写对象与覆盖对照对象逐字节读回一致 |
| **真实浏览器** | `packages/web-app/tests/vs-ontology-01/s3-browser.spec.ts`（独立 Playwright 配置）：允许 Origin 页面 fetch PUT 首 200 / 重复 412 / 无条件对照 200 / 过期拒绝；陌生 Origin 页面 fetch 被浏览器预检拦截（status 0） |

对后续任务的约束：3.2 绑定上传主体的条件 PUT 直接复用本模式（服务端生成随机键 + `IfNoneMatch="*"` + 绑定 Content-Type/大小/到期）；签名头必须由浏览器显式发送（已在真实浏览器验证）。
