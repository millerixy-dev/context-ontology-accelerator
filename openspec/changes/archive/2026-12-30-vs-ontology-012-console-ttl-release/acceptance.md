# Acceptance Record — vs-ontology-012-console-ttl-release

## 验收范围

本记录覆盖任务 4.1（SDM 登记入口与 Lambda/Athena 管理兼容端点）、4.2（隔离任务表与专用 Worker、资产持久化与目录回读）、4.3（Mac 真实浏览器 Source 全链路）、5.1（同源归纳→审核→接受→显式部署→读端对照）与 5.2 的并发、摘要错误、重启恢复及回滚拒绝语义。5.2 的版本切换链（v_a → v_b → v_a 成功回滚）因当前不存在第二个可部署的同源真实版本而阻塞，见[回滚版本切换链阻塞](#回滚版本切换链阻塞与复测步骤)。

## 环境与真实条件

- Mac 本机栈：Keycloak 8081、ExtendDB DynamoDB 兼容 18080、SeaweedFS S3 兼容 8333（桶 `coa-ontology-artifacts-local`）、本体引擎 8001、通用入口 8337、SDM 专用入口 8345、管理兼容端点 8343、DataZone 兼容 8340、Data Catalog 8341、控制台 Vite 5173。**Fuseki 全程关闭**，图部署路径未启用。
- 真实 SDM 服务凭据仅存于仓库外 600 权限文件，不入库、不入日志、不入代码；本记录与全部证据只含元数据、计数与列名，零业务单元格。
- 全部浏览器操作以真实身份（`onto-steward`，Keycloak PKCE）经原生控制台完成；允许自动化驱动，未使用预置资产、手造任务、API 回放或 Moto 替代正式链路。

## 已验证范围

### 任务 4.1 — 登记入口与管理兼容端点

- **静态绑定**　部署者预注册逻辑 ARN（`arn:aws:lambda:us-east-1:000000000000:function:sdm-gz-real`）与库名 `sdm_gz`、单模型 S00017G；Lambda/Athena SDK 指向自托管管理兼容端点，禁止回退 AWS（证据 `negative-refusals.json`、`summary.json` preflight 步骤）。
- **原生授权矩阵**　富化开启创建 403（`Metadata enrichment is not available in this assembly…`）；未注册 ARN 403（受信连接器注册表拒绝）；跨命名空间绑定 403；无认证 403 explicit deny。全部拒绝在创建任何源行或任务前发生。
- **普通源不变**　JDBC_DATABASE 普通源创建经原路径 200 应答，未受分派扩展影响。
- **入口失联不回退**　停用 SDM 专用入口后创建请求 502（`the dedicated SDM connector entry is unreachable; the request was not processed`），未改走通用入口、未落任何源行；入口重启后健康检查 200。
- **越权不落行**　四类拒绝创建在专用任务表零任务行。

### 任务 4.2 — 隔离任务表、专用 Worker 与资产持久化

- **表隔离**　专用任务表 `vs-onto-012-sdm-scan-jobs` 与目录表 `vs-onto-012-sdm-connector-catalogs` 独立于通用 `vs-onto-engine-local-source-scan-jobs`；配置共用表或指向缺表时启动即拒绝（`TaskTableIsolationError` 两种变体，证据 `summary.json` isolation 步骤）。
- **认领归属**　首扫与重扫任务均由专用 Worker（`worker-e3055167…`，启动时一次 `register_local_connector`，进程内 discovery_handler）认领完成；通用 Worker 日志零该源记录、零认领。
- **资产持久化**　发现资产经 DataZone 兼容端点写入 ExtendDB（`SRC#{sourceId}` 行形），原生审核与目录回读使用同一持久化资产，无内存旁路。
- **审核后目录回读**　表审核通过后 Data Catalog 端点按源返回已批表 `item_impl_detail`；绑定清单按本次发现快照核验（`bind.json`：sourceId、模型身份、`publishedVersion=v4`、发现摘要 `f10b6af1…`、59 批准列全部匹配），错源或失效候选按设计拒绝。

### 任务 4.3 — 浏览器真实 Source 全链路（2026-12-30）

- **控制台创建**　Scan → Sources → Connect source → Custom Connector 向导：填写 Source 名称、预注册 ARN、Database name，Configure enrichment 关闭 AI metadata enrichment 后提交（202 REGISTERED）。富化开关保持开启被服务端拒绝（403）。证据截图 `01-console-home.png` 至 `05-after-create.png`。
- **首扫**　专用 Worker 自动完成：任务 `2026-12-29T17:23:31Z` COMPLETED、TablesDiscovered 1、ColumnsDiscovered 59。版本清单 `publishedVersion=v4`、59 列与真实 SDM 表列**逐项一致**（`summary.json` columns_match_real_sdm）。
- **零业务行**　扫描阶段任务行与清单键清单证明零业务行请求（仅元数据键，`summary.json` zero_business_rows_during_scan）；验证探针仅 COUNT。
- **表审核与重扫**　控制台逐表审核（tablesApproved 1、源状态 APPROVED，截图 `06-08`）；触发重扫（第二个任务 `…T17:23:51.071214Z`，仍由专用 Worker 认领，截图 `09-after-rescan.png`）；重扫后审核状态保持 APPROVED，归纳目录回读同源已批表。
- **历史列数不固定断言**　本次 59 列按当次真实发布元数据核对（对照项为列名集合相等），未把历史 59 列写死为预期。

### 任务 5.1 — 同源归纳、审核、接受、显式部署与读端对照

- **归纳**　同一控制台 Start induction：只读前缀校验为 `http://coa.local/pc#`，选源 `sdm-gz-console-1230-012327`（APPROVED），对话内移除 grounding 本体（P&C baseline A）后启动。任务 `eb8beff0…` completed，产生唯一 pending 提案并接受（`51-dialog-prefix.png`、`51-proposal-accepted.png`、`51-induce-accepted.png`）。
- **发布**　接受产生版本 v5（`Induced Structured Ontology`：新增 1 类 + 59 数据属性，来源提案 eb8beff0…，状态 PUBLISHED）。
- **显式部署**　控制台版本页 Deploy v5：影响检查对话框确认 → POST deploy → 条件提交 → DEPLOYED（部署 `20261229T232722Z-ae7f0fde`，截图 `51-version-detail.png`、`51-deployment-started/completed.png`）。此前图部署时代的陈旧 ACTIVE 指针经用户批准重置（见决策点）。
- **MCP 发现**　真实 OIDC（Keycloak PKCE，client `coa-local-mcp`）调用原生 `/mcp` `describe_schema`：`releaseId=item_impl_detail-v4`，类/属性计数与 v5 制品一致（证据 `51-mcp.json`）。
- **Tier 2 读取对照**　三问（明细前五、计数、按办理类型分组）经 `query`（`mode=standard`、`tierOverride=2`、`strategy=nl_to_sql`）全部 Tier 2 交付，与同权限独立基准逐项一致（真实视图仅 1 行 59 列，`rowsMatched=1` ×3）；部署 ID 与控制台部署一致。授权链修复见决策点。

### 任务 5.2 — 并发、摘要错误、重启恢复与回滚拒绝

- **并发**　两笔 v5 部署 POST 竞争：恰一笔 409（`deployment … is in progress`），另一笔获新部署 ID `20261230T013356Z-4146f721` 并 DEPLOYED；ExtendDB 条件事务一次写入 ACTIVE、状态与锁（证据 `52-concurrent.json`）。
- **摘要错误**　篡改活动制品 `release.json` 末 8 字节后，MCP 读端按请求复核摘要失败即关闭（`SERVICE_UNAVAILABLE`，零业务读取）；恢复制品后下一请求正常，ACTIVE 指针始终未变（同部署 ID，证据 `52-digest.json`）。
- **重启恢复**　部署 POST 受理后立即 SIGSTOP 冻结引擎（行状态 DEPLOYING），SIGKILL 杀死进程；以 60 秒陈旧窗口重启后，首个读取触发 sweep：行置 `DEPLOY_FAILED`、部署锁释放、ACTIVE 指针不动（仍 `20261230T013449Z-44d67c02` / v5）。陈旧窗口从默认 1800 秒调至 60 秒仅为缩短验收等待（环境变量验收期调节，sweep 逻辑未改动），如实披露（证据 `52-restart.json`）。
- **回滚拒绝（跨源护栏）**　对旧版本 v3、v4 的部署请求均被受理并各获新部署 ID，随后在 manifest 步骤失败（`expected exactly one approved table map`——旧版本映射引用 `ds-pc-insurance-mock`/`pc_insurance`（v3 另引过期 datasource `65754fb3…`），与当前已审核 SDM 绑定不匹配），ACTIVE 指针不动（仍 v5）。**回滚方向的"旧请求不得交付"成立**：跨源旧版本的回滚部署永不激活（证据 `52-rollback-blocked.json`）。

## 回滚版本切换链阻塞与复测步骤

任务 5.2 的"v1 → v2 → v1 成功回滚（每次新部署 ID，切换期间读请求不交付旧状态）"未验证，阻塞根因（全部实证）：

1. **无第二个可部署版本**　v1–v4 的 `mappings.r2rml` 仅引用 `ds-pc-insurance-mock`/`pc_insurance`（v3 另引过期 datasource `65754fb3…`），唯 v5 引用真实 SDM 源 `f21e73bb…`/`sdm_gz`；TTL manifest 步骤对旧版本的拒绝是**设计内跨源护栏**（上述回滚拒绝已实测）。
2. **同候选再归纳被原生去重**　两次真实控制台再归纳（含保留 grounding 本体变体）均 `duplicate_of=eb8beff0…`，不创建提案。去重指纹只含表名、列名、规范化类型与外键（`induce_catalog.py::_compute_structural_fingerprint`），与发现摘要、时间戳、grounding 选择无关——同库同 schema 的归纳必然去重，属幂等设计而非缺陷。
3. **无手动提案/版本创建路由**　`create_proposal` 仅由结构化归纳、非结构化归纳与文档桥接三类路径调用；versions 路由唯一 POST 为 deploy；studio 设计器只能编辑 pending 提案，而去重路径不产生 pending 提案。

**复测步骤**　待 VS-ONTOLOGY-013/014 产生第二个同源已发布版本（多模型或源 schema 真实变化）后：以 steward 身份对目标版本 POST `/namespaces/{ns}/ontology/versions/{v}/deploy`，再部署回 v5；每步断言新部署 ID 与 ACTIVE 指针随切换移动；切换全程并发读循环断言无旧状态交付（驱动 `/tmp/onto012/drive_52.py rollback` 已就绪，跑前按当时版本号改 `switch(…)` 目标）。

## 决策点记录

- **陈旧 ACTIVE 指针重置（用户批准）**　图部署时代遗留的 ACTIVE 行指向不存在的图部署，引擎 TTL 预检拒绝部署；经用户批准重置该指针后走设计的部署流程（`51-console.json` note）。这是状态修复，不是代码变更。
- **授权链装配（部署配置，非代码变更）**　MCP 客户端 token 无 groups claim，`FileIdentityProvider` 按 trust.json 组映射装配 `onto-a-group`（成员 onto-steward），组键进入 RRM PrincipalIndex；改 trust.json 无需重启读端（逐请求重读）。serve 配置补 `subjectScopePath`/`credentialScopePath`/`releaseEvidencePath` 三份授权证据文件（按 4.3 readiness 指纹装配：59 批准列、`rowPolicyRef=item_impl_detail-full-rows`、授权版本 v4、契约摘要 `f10b6af1…`、证据来源 `sdm-real-comparison`）。修复后拒绝点从 Cedar 门（403）移至 dispatch 阶段，与 SDM-08 分层一致。
- **问句契约修正**　TTL 投影真实性检查（fixture writer）按中文问句原文查表，MCP `query` 参数必须传问句而非 SQL 文本；发现于 5.1 首跑，修正后三问全绿。
- **瞬时上游波动**　真实 SDM 服务分钟级 502/TLS 波动沿用既有 `TransientScanError` 重试语义，未误判为契约拒绝；全绿证据在稳定窗口取得。
- **截图证据**　4.3/5.1 浏览器截图原件保存在 chain 证据目录（`01-*`、`51-*`，实测当时写入，见"证据位置"），运行中段的 `/tmp` 副本被系统清理，不影响证据完整性；另补 `53-rebuilt-*.png` 当前态只读截图（全部 GET，2026-12-30）。

## 未验证范围与跟踪位置

- **5.2 版本切换链**　阻塞依据与复测步骤见上文专项节；5.2 其余三项（并发、摘要、重启）及回滚拒绝语义已验证，故 5.2 按任务自身约定保持未勾选。
- **ARM 与瀚高生产部署**　设计明示非目标（Mac 单命名空间单模型），另行验收。
- **动态业务域枚举**　由 VS-ONTOLOGY-013 显式启用并验收，本切片静态单模型范围。

## 证据位置

- 4.1–4.3　`~/.coa-vs-onto-engine-local/evidence/vsonto012-console/`：`summary.json`（全步骤 allPassed）、`negative-refusals.json`、`create-response.json`、`dedicated-scan-job.json`、`catalog-projection.json`、`connector-catalog.json`、`version-manifest-entry.json`、`steps.jsonl`、截图 `01-*`–`09-*`。
- 5.1　`/tmp/onto012/evidence/51-console.json`、`51-mcp.json`；`bind.json`（绑定清单核验）；截图 `51-*`。
- 5.2　`/tmp/onto012/evidence/52-concurrent.json`、`52-digest.json`、`52-restart.json`、`52-rollback-blocked.json`。
- 当前态补充截图　`53-rebuilt-*.png`（只读重建）。
