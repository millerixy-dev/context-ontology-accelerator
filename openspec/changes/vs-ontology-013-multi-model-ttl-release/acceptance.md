# Acceptance Record — vs-ontology-013-multi-model-ttl-release

## 验收范围

本记录覆盖任务 4.1（真实身份浏览器创建动态 Source、域内完整枚举对照、过滤/重扫/审核循环、真实行键证据、014 输入投影与零业务行读取）与 4.2（证据关联、规划/台账/严格校验核对）。任务 1.1–3.2 的单测与契约验收见组 1–3 提交（984a3a3）；组 4 期间的域验证修正（3e44d94）与协议读边界修正（d57eb15、3899e1f）随本记录一并回归。

## 环境与真实条件

- Mac 本机栈：Keycloak 8081、ExtendDB DynamoDB 兼容 18080、SeaweedFS S3 兼容 8333（桶 `coa-ontology-artifacts-local`）、本体引擎 8001、通用入口 8337、SDM 专用入口 8345、管理兼容端点 8343、SQS 兼容 8342、DataZone 兼容 8340、Data Catalog 8341、控制台 Vite 5173。
- 真实 SDM 服务凭据仅存于仓库外 600 权限文件，不入库、不入日志、不入代码；本记录与全部证据只含元数据、计数与列名，零业务单元格；验证探针仅 COUNT。
- 全部浏览器操作以真实身份（`onto-steward`，Keycloak PKCE）经原生控制台完成（浏览器自动化驱动）；未使用预置资产、手造任务或仅 API 回放代验。

## 已验证范围

### 任务 4.1 — 动态 Source 真实全链路（2026-12-30）

- **控制台创建**　Scan → Sources → Connect source → Custom Connector：Source 名称 `sdm-domain-013`、逻辑库名手填测试事项域 `dom_6c6744d72154`（域验证走正式 API 真实读，3e44d94）、关闭 AI metadata enrichment、不设逐模型白名单（tableFilter 为空）。源 `9ffe64d7-b0d4-4561-a5bb-fb507caaf81c`，命名空间 `33333333-3333-4333-8333-333333333333`。
- **无过滤首扫与完整枚举对照**　首扫发现 7 张虚拟表，与同权限域 API 完整清单**逐项一致**（viewId、发布 code、版本、公开列顺序与类型，`foreign_keys=0`）：S000101/rcv_material/v13/13 列、S0000ZZ/rcv_case/v13/15 列、S000100/rcv_case_raw/v9/6 列、S0000ZY/material_req/v13/19 列、S0000ZV/item_impl/v10/24 列、S0000ZW/item_raw/v12/12 列、S0000ZX/material_name/v10/8 列。
- **真实行键证据**　数据管理员逐表声明行键并审批，7 张表全部 APPROVED；声明键与各模型描述【数据粒度与主键】的平台核验证据一致：rcv_case→receive_number（8,093 唯一）、rcv_case_raw→receive_number（7,880）、item_impl→carry_out_code（347,643）、item_raw→id（347,694）、material_name→name_raw（23,964）、material_req→id（815,277）、rcv_material→id（53,363）。全部 `STEWARD_SPECIFIED`，键列均为批准列，读取仅元数据。
- **Source 级审批闭环**　源级 Approve 首次 500（入口缺 `REVIEW_QUEUE_URL` 装配，源入 APPROVAL_FAILED）；装配修正后 Retry approve 经批量评审 Worker（原生 handler）202 → APPROVED。
- **过滤、重扫与审核**　四阶段循环（`filter-exercise.json`）：
  1. 正则锚点形过滤 `^ingrest_guangzhou_rcv_case$` 扫出 0 张——`compile_filter` 实为 shell glob（`fnmatch.translate` 全匹配），锚点是字面字符；7 个模型全部记 `sdm_domain_model_out_of_include_filter`，空发现抑制清单写入。
  2. 修正为 glob `ingrest_guangzhou_rcv_case` 重扫（RESCAN_REVIEW 态需 `confirmDiscardOpenReview`）：任务完成 tables=1，差异 `added=0 removed=6 modified=0 unchanged=1`，源入 RESCAN_REVIEW，6 张标记 pendingDeletion、1 张保持 APPROVED。
  3. 拒绝本次重扫评审：批量评审 Worker 从 S3 重扫备份恢复重扫前状态，源回到 APPROVED，7 张表全部 APPROVED 且数据管理员键**逐表核验完整**（批准将删除 6 张表并连带丢失其已声明键，拒绝恢复是保留已批集合的操作选择，见决策点）。
  4. 无过滤恢复：PUT metadata 全量替换配置（仅 connectorFunctionArn+databaseName，无 tableFilter）后重扫：差异 `added=0 removed=0 modified=0 unchanged=7`，空差异不开评审，源保持 APPROVED，过滤已移除。
- **014 所需投影**　以活体输入运行 `approved_projection`：目录边界（8341）仅审批视图恰含一个逻辑库 `dom_6c6744d72154` 与 7 张批准表；发现清单为本次真实扫描条目；绑定清单为引擎装配路径。投影结果：7 个模型全部保守跳过（原因 `no verified key evidence`——发布期已验证候选由 014 发布流程产生，本切片按设计"仅核对 014 输入，不要求多模型发布"）、关系与省略关系均为空集合、`inputDigest=3f656866…` 跨重复读取稳定、投影体断言无 distinctValues/样本值泄漏。
- **空关系集合**　全部模型 `foreign_keys=0` 且无获批关系，投影按任务约定交付空关系集合（`relations=[]`、`omittedRelations=[]`），未推造任何关联。
- **零业务行读取**　扫描阶段仅读元数据 API（`sdm_model_discovered` 日志仅含元数据计数与列名）；行键核验、投影与回归探针全部只读元数据或 COUNT；全部证据零业务单元格。

### 任务 4.2 — 证据关联与收尾核对

- **证据文件**　`~/.coa-vs-onto-engine-local/evidence/vsonto013-domain/`：`summary.json`（全步骤 allPassed）、`enumeration.json`（7/7 逐项对照）、`key-evidence.json`（7 项声明键与平台证据）、`filter-exercise.json`（四阶段含差异计数与语义教训）、`projection-live.json`（014 输入投影与摘要稳定性）、`final-state.json`（终态源/表/键快照）、`first-scan-discovery.log`、`sdm-worker-scan-log-excerpt.log`（发现与差异原始日志）、`upstream-feedback.md`（9 项上游反馈）。
- **回归**　`test_vs_ontology_013_approved_projection.py` + `test_vs_ontology_013_domain_discovery.py` 共 65 用例通过；读边界修正（d57eb15、3899e1f）覆盖的协议快照/角色词表回归随组内提交验证。
- **规划与台账**　本记录勾选 4.1/4.2 后，[VS 台账](docs/vertical-slices/registry.md) VS-ONTOLOGY-013 行状态与验收链接同步更新；OpenSpec 严格校验（`pnpm exec openspec validate --all --strict`）通过后归档并同步主规格与 014 前置链接。

## 决策点记录

- **重扫评审以拒绝恢复（操作选择）**　过滤实验产生的 RESCAN_REVIEW 有两种终局：批准（删除 6 张表，随后需对 6 张重扫恢复表重新逐表声明键）或拒绝（Worker 从重扫备份整体恢复重扫前状态，7 张已批表与键原样保留）。为保留已批目录与已声明键选择拒绝恢复；随后以无过滤重扫演示目录恢复。两者均为设计内路径。
- **tableFilter 语义教训（上游反馈 #1）**　过滤编辑器字段以"regex"名义呈现，实际为 shell glob 编译；正则锚点全不匹配。本次以裸表名 glob 完成过滤实验并登记上游反馈。
- **批量评审 Worker S3 端点（上游反馈 #2，本机装配修复）**　批准路径不触 S3，重扫恢复路径才读备份；本机装配补 `AWS_ENDPOINT_URL_S3` 后通过，原生 Worker 未改动。
- **键编辑器空选清空陷阱（上游反馈 #5）**　列下拉与列表格复选框可访问名相同，误点后保存发送 `primaryKey:{columns:[]}`，后端按"清空"处理返回 200（省略字段才是不变）；通过 React fiber `selectedOptions` 核验选择态规避，误清键经重新声明恢复。
- **瞬时上游波动**　真实 SDM 服务沿用既有 `TransientScanError` 重试语义；证据在稳定窗口取得。

## 未验证范围与跟踪位置

- **多模型发布与真实 JOIN**　按设计非本切片目标（仅核对 014 输入）；由 VS-ONTOLOGY-014 验收。
- **发布期绑定候选下的可投影路径**　单测覆盖（`test_vs_ontology_013_approved_projection.py`）；活体验证仅覆盖跳过路径与摘要稳定性。
- **012 遗留 5.2 版本切换链复测**　待 014 产生第二个同源已发布版本后执行（复测步骤见 012 验收记录）。
- **上游反馈 9 项**　见 `upstream-feedback.md`；均不阻塞本切片验收项，其中本机装配类修复（#2/#3/#4）已随脚本提交。

## 证据位置

- 全部证据　`~/.coa-vs-onto-engine-local/evidence/vsonto013-domain/`（见任务 4.2 清单）。
- 运行日志　`/tmp/onto012/sdm-worker.log`（扫描、差异、富化跳过）、`/tmp/onto012/bulk-review-worker.log`（评审消息收发；修复前 S3 失败栈亦在其中）。
- 绑定/发现清单活体　`/tmp/onto012/manifest.json`（SDM 版本清单，含本源 7 条目与 snapshots）。
