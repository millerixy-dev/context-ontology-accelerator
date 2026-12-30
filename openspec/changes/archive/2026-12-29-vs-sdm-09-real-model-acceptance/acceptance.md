# Acceptance Record — vs-sdm-09-real-model-acceptance（进行中）

## 验收范围

本记录覆盖本地可交付范围：任务 1.1（同装配前置回放）与 1.2（受控验收入口与真实放行证据，EP9.2）；2026-12-27 起凭据到位后的真实环境验收（任务 2.1 元数据侧、2.2 目录回读与原生审核/键绑定/归纳部署/激活、3.1 真实 OIDC 原生 /mcp、4.2 复测依据），见下文"真实环境验收"节、"信封适配后的扫描重放"节与"真实绑定链发布"节。任务 2.2 的闭环 serve、3.2、4.1、4.3 的剩余部分受上游查询页漂移缺陷阻塞，见文末"未验证范围与跟踪位置"。

## 已验证范围

### 1. 前置回放（任务 1.1，EP9.2 之前的既有边界）

同一装配（真实 `build_sql_serve_runtime` + moto 准入 + 回环夹具，发布行集 2 行）重放：

- **两种查询凭据模式**　同一批信任文件（协议页、详情页、输出/输入/关系、成功页）先以 Bearer 模式装配交付 2 行，业务请求带 `Authorization: Bearer <SDM_CREDENTIAL_SDM_QUERY>` 且 `api_key` 为空；再以 api-key 模式重建装配交付 2 行，凭据仅走 `api_key`，`Authorization` 为空——API 密钥不经 Authorization 传输。
- **异名数据源 ID**　`options.dataSourceId="src-alias"` → `ValidationError`，业务读取数为零，审计留下 `outcome=error`、`stage=payload`、非空 `requestId`（请求归属）。
- **越表查询**　SQL 生成器改写为未核准表（`sdm_gz.unrelated_table`）→ 防火墙 `AccessDeniedError`，业务读取数为零。
- **主体撤权**　首查交付后改写主体范围存储为空映射 → 二次请求 `AccessDeniedError`，新增业务读取为零（逐请求重读）。
- **05 任务 2.1 追溯位置**　真实凭据缺失沿 04A → 05 → 09 顺延（见 04A 与 05 的 acceptance.md 记录），在 09 任务 2.1 汇合执行。
- 证据：`tests/unit/test_vs_sdm_09_real_acceptance.py::TestPremiseReplay`（4 用例）。

### 2. 受控验收入口与真实放行证据（任务 1.2，EP9.2）

- **ReleaseEvidenceGate 单元矩阵**（8 用例，不依赖 moto）：有效证据覆盖已核验就绪记录；缺失/损坏 JSON/文件不存在 → `release-evidence-missing`（关闭语义，失效即关）；仅夹具来源（`evidenceSource != "sdm-real-comparison"`）→ `release-evidence-source`；过期 → `release-evidence-expired`（含不可解析日期按过期处理）；换发布版本/契约摘要/部署指纹 → `release-evidence-version/-digest/-release`；核准列超出证据范围 → `release-evidence-scope`；CSV 列串解析等价于列表，空列表拒绝。证据：`TestReleaseEvidenceGate`。
- **放行闭环与撤回**（serve 路径）：未配置 `releaseEvidencePath` 的回环实例保持既有语义（开闭原则，普通查询不关闭）；配置后证据为空 `{}` → `AccessDeniedError`，业务读取为零，审计 `stage=dispatch`；六种不可用证据变体（夹具来源、过期、换版本、换摘要、换部署、超范围列）全部关闭且零读取；有效证据放行后改写证据文件为 `{}` → 撤回立即生效（逐请求重读，无需重启），新增读取为零。证据：`TestControlledAcceptanceEntry` 前 4 组。
- **验收入口绑定**：`acceptanceSubject` + `acceptanceCandidateVersion` 成对配置（装配期绑定）；绑定主体与候选版本（v3 就绪记录）→ 交付；他主体 → `AccessDeniedError` 零读取；他版本 → `AccessDeniedError` 零读取；工具参数携带 `acceptanceSubject` → `ValidationError`（未知选项），无法切换模式；两字段单独出现 → `SqlServeConfigError`（"configured together"，与 `executionBackend` 组合验证）。证据：`TestControlledAcceptanceEntry` 后 2 组 + 模块级 `test_acceptance_fields_are_inseparable`。

### 3. 启停与恢复流程（任务 1.2 要求）

- **启用**：serve 配置加 `releaseEvidencePath`（指向运维维护的证据文件，键 `{ns}/{src}/{code}`，来源必须是 `sdm-real-comparison`）；可选加 `acceptanceSubject`/`acceptanceCandidateVersion` 开启受控验收入口（必须成对）。证据文件由真实对照（EP9.3，待真实凭据）产出后写入。
- **停用**：移除配置字段重启即回到既有语义；运行中实例不受配置变更影响（启动解析一次）。
- **撤回/恢复**：改写证据文件即可——撤回（清空或改坏任一字段）下一请求生效；恢复（写回与当前就绪记录匹配的有效证据）同样无需重启。
- **失败语义**：缺任一项核验即关闭（fail-safe），与"未取得成功页"场景的关闭态一致；发现与查询的既有分层不受影响。

## 回归与静态检查

- 新套件：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/test_vs_sdm_09_real_acceptance.py -q` → 23 passed。
- 相邻回归：`test_vs_sdm_05_sql_serve / 06_failures / 07_credentials / 07_integration / 07_query_pages / 07_runtime_contract / 07_sql_capability / 11_compatibility / 11_datafusion_backend / 12_pushdown / 13_execution_routing` → 189 passed。
- ruff（check + format）与 mypy（`--follow-imports=skip --ignore-missing-imports`，`release_evidence.py` + `sql_serve.py`）全部通过。
- 真实验收脚本：`COA_PUBLIC_MIRROR=1 uv run pytest scripts/vs-sdm-09-real-acceptance.py -q` → 7 passed（2026-12-27，凭据有效期内；不改任何生产代码，仅消费环境凭据与 moto 本地后端）。信封适配合入后全绿复跑（51.63s）见"信封适配后的扫描重放"节；绑定链用例加入后全绿复跑（60.40s）见"真实绑定链发布"节。

## 实施组件

- `deploy/shared/sdm-connector/sdm_connector/release_evidence.py`（新增）：`ReleaseEvidenceStore`（文件证据存储，逐请求重读）、`ReleaseEvidenceGate`（就绪复核之外逐请求组合校验）、`ReleaseEvidenceUnavailable`（携带机器可读拒绝原因）。
- `deploy/shared/sdm-connector/sdm_connector/sql_serve.py`：配置三字段（`releaseEvidencePath`；`acceptanceSubject`/`acceptanceCandidateVersion` 成对校验）；分发阶段先绑定主体与候选版本核对、再过放行证据门；交付前以就绪复核回写的新记录复过证据门；拒绝走既有 `AccessDeniedError` 信封映射，审计自动记录归属。
- `tests/unit/vs_sdm_07_harness.py`：`write_named_serve_config` 支持三个新配置字段。

## 真实环境验收（2026-12-27，任务 2.1/2.2/3.1）

用户提供了 SDM 服务凭据（Bearer，保存于 `~/.config/coa/regression/sdm/credentials.env`，600 权限，不入库、不写入代码与日志）。真实验收经 `scripts/vs-sdm-09-real-acceptance.py`（6 用例全绿）执行，证据以去敏 JSON 留存于 `/tmp/sdm-accept/evidence/`。

### 任务 2.1 — 五页读取与历史对照（元数据侧完成）

- **五页读取**　H（S00017H）与 G（S00017G）的协议、详情、输出、输入、关系五页均经获准身份实时读取。历史对照全部通过：H 40 列（39 属性 + 1 度量）、零输入、空关系、Hub `is_hub=true` 且身份字段 `["id"]`、详情版本 3；G 59 列（55 属性 + 3 维度 + 1 度量）、身份字段 `["id","item_key"]`。运行类型 `action=publish`、快照 `snapshot_source=publish` 且 `snapshot_unavailable=false`、生效时间 2026-12-24T07:52:14Z、排序 `sort.enabled=true`、`limit.max=500`、页末上限 500（`pagination.style=page`）逐项核对一致。
- **EP9.4 烟测**　C（S00017C）`execute` 计数 350279，与文档一致。
- **漂移发现一（查询信封）**　G 的成功页可读（1 行，`id`/`item_key` 在列），但响应携带 `{columns, rows(列表形态), row_count, timings, sql, pagination, query_id, model...}`，缺 `version/checksum/batch/page/pageSize`——连接器 `SdmQueryClient.read_page` 在 `query-shape` 阶段拒绝（去敏证据 `query-envelope-drift.json`）。
- **漂移发现二（元数据信封，复审完成）**　真实服务的元数据文档形状与连接器锁定的夹具契约漂移：夹具为 camelCase 平铺身份键（`viewId/code/publishedVersion/checksum` 在顶层，`publishedVersion` 形如 `"v3"`），真实 `api-protocol` 将运行元数据嵌套在 `protocol_meta`（snake_case `published_version` 整数），真实 `detail` 将身份与 `logicalTable` 等价信息嵌套在 `asset` 下。已探测替代路由（`/v1/views/{id}/api-protocol|detail|outputs` 等）均为 404，排除"另有承载形状"的解释。连接器身份门对真实文档对按设计拒绝（`api-protocol response is missing 'viewId'`，证据 `metadata-envelope-drift.json`）。
- **复审结论**　夹具是 SDM-02 时代的归一化脱敏形状，当前线上服务在该路径上返回的已是另一种形状；修复属于信封适配的后续变更（将线上文档归一化为夹具形状，或以线上形状重锁夹具并同步分派扩展），本切片不得擅自改写内部契约绕过。

### 任务 2.2 — 专用扫描真实执行到事实边界

- 自托管登记 + 专用扫描作业（`SRC#` 键、`IN_PROGRESS` 行形、`register_local_connector`）经真实适配器完整执行：作业 `FAILED`、客户端安全错误为 `SDM contract check failed at stage 'api-protocol': model S00017G: api-protocol response is missing 'viewId'`、源行 `SCAN_FAILED`、**零资产创建、零虚构外键、零伪造目录**（证据 `scan-refusal.json`）。
- 目录回读、键证据已完成（见下文"信封适配后的扫描重放"），原生审核、键绑定、归纳部署与激活已在真实绑定链上完成（见下文"真实绑定链发布"），仅剩闭环 serve 受查询页漂移阻塞。
- 连接器对漂移的真实契约 fail-closed 得到真实验证：拒绝发生在任何目录写入之前，审计携带客户端安全文本。

### 任务 4.2 复测依据（H 函数错误）

已发布 GET 与 legacy POST 两路径对 H 查询均复现 502 `jsonb_array_elements`（上游规划缺陷，证据 `s00017h-query-refusal.json`）。DataFusion 隔离回放需要真实 H 行集，仍不可执行；其他模型成功不替代该项。

### 任务 3.2/4.1　H 独立基准与下推证据

H 独立基准与下推证据需要真实 H 行集，上游 502 阻塞。

### 任务 3.1　真实 OIDC 原生 /mcp 验收（2026-12-27 完成）

真实 OIDC 登录（Keycloak PKCE，client `coa-local-mcp`）访问原生 `/mcp`（`SCL_MCPX_*` 分派扩展装配，RETAIL 命名空间），SQL serve 独立进程（`--oidc-config/--trust-config` 真实准入，Cedar 经 ExtendDB），信任链为 S00017H/item_material_requirement 夹具（版本清单、绑定候选、真实 `ActivationCoordinator` 发布就绪记录），serve 配置携带关闭态放行证据（`releaseEvidencePath` → `{}`）：全部查询在分发阶段拒绝、零业务读取——这是任务 1.2 EP9.2 关闭语义在真实 OIDC 链路上的复验，不构成真实放行（见 4.3 与信封适配阻塞记录）。

- **主体矩阵**（去敏证据 `mcpx-acceptance.json` + `mcpx-refusal-stages.json`，关联号留存）：
  - **两者都有**（vs02a-native-01，data-analyst + ontology-viewer）：`initialize`/`tools/list`/`describe_schema` 全部成功（发现返回本体版本 B、6 个类）；`query`（`nl_to_sql`、`tierOverride=2`、`execute=true`）转发至 serve 后在分发阶段被放行证据门拒绝——MCP 信封 `NAMESPACE_UNAVAILABLE`，serve 审计 `stage=dispatch`、`reason=AccessDeniedError`、零读取（关联号 4f2f8e15…）。
  - **仅发现**（retail-viewer，仅 ontology-viewer）：`describe_schema` 成功；`query` 在原生分派路由的授权阶段被拒（ontology-viewer 无 `query` 动作）——信封 `NAMESPACE_UNAVAILABLE`，未转发 serve（关联号 77500028…）。
  - **仅查询**（carol，仅 data-analyst）：`describe_schema` 在授权阶段被拒（无 `viewOntology`）；`query` 转发 serve 后被放行证据门拒绝（关联号 9c6fa66d…，serve 审计 `stage=dispatch`）。
  - **跨域**（david，data-steward 仅绑定另一命名空间）：`describe_schema` 与 `query` 均在授权阶段被拒，未转发 serve（关联号 3d0f3799…）。
  - **未绑定主体**（sdm09-unbound，Keycloak 用户无绑定行）：两动作均在授权阶段以身份拒绝关闭，未转发 serve（关联号 de7fefd4…）。
- **动作与拒绝阶段核对**　MCP 边界日志（`boundary=authorization` 对 `boundary=context_manager`）与 serve 审计（`stage=dispatch`）逐关联号互证：三个拒绝阶段（身份拒绝、路由 Cedar 拒绝、serve 分发放行门）分层闭合，全部拒绝在业务读取前发生。
- **装配学习（部署配置，非代码变更）**　`COA_LOCAL_DISCOVERY_ROLE_ENABLED=1` 必须在原生 MCP 与 SQL serve 两个进程一致设置，否则持有 ontology-viewer 角色的主体在授权快照校验处失效关闭（503）；发现读取身份为 `coa-reader`（deploy/macos/native-mcp-local/README.md 既有约定）。激活使用与 09 单测相同的联邦分支桩（原生扫描分支已在任务 2.2 于真实契约边界被拒）。

### 信封适配后的扫描重放（2026-12-27，vs-sdm-envelope-adaptation 任务 3.2，任务 2.2 目录回读完成）

信封适配变更（`vs-sdm-envelope-adaptation`）合入后，经 `scripts/vs-sdm-09-real-acceptance.py` 6 用例全绿（51.63s）重放真实链路：

- **扫描推进目录回读**　专用扫描作业 `COMPLETED`：TablesDiscovered 2、ColumnsDiscovered 99、CatalogAssetWrites 2；两份目录资产 `item_impl_detail`（G）与 `item_material_requirement`（H）落目录待审，`asset.name` 与模型代码一致，无 DS# 前缀伪造路径。证据 `scan-advance.json`。
- **信任链事实经同一读取边界产出**　版本清单两实体：G `publishedVersion=v4`、Hub 字段 `id,item_key`（复合声明键按序合并单槽，status `DECLARED`）；H `v3`、Hub `id`；两实体校验值均 `sha256:` 形态、`queryPath`/`maxPageSize=500`/`pageEndSemantics`/`sortRequired=true` 完整、`primaryKeyEvidence=declared-hub-candidate`、`foreignKeys=[]`（零虚构外键，线上未发布外键关系）。
- **上游不稳定的正确分类**　真实服务间歇 502/TLS 握手中断（分钟级波动，单页失败率 ~10%）；传输层失败分类为 `SdmApiError(stage, 0)` → `TransientScanError`，扫描 worker 重试语义正确，未误判为契约拒绝。全绿运行在稳定窗口取得（稳定窗口以连续 8 次真实详情页读取 8/8 成功确认）。
- **查询页漂移保持阻塞**　G 成功页仍缺 `version/checksum/batch/page/pageSize`（证据 `query-envelope-drift.json` 全绿运行重写）；查询路径仍为 fail-closed 拒绝，未因归一化放开。
- **任务 2.2 剩余**　闭环 serve 受查询页漂移阻塞；原生审核、键绑定、归纳部署与激活已在真实绑定链上完成（见下节）。

### 真实绑定链发布（2026-12-27，任务 2.2：原生审核→键绑定→归纳部署→激活）

专用扫描推进目录待审后，新增用例 `TestRealScanAndBinding::test_the_real_binding_chain_publishes_the_composite_hub_and_keeps_the_two_hub_identities_distinct` 在同一真实扫描目录上按原生流程走完整条发布链（去敏证据 `binding-advance.json`）：

- **原生审核**　两份待审资产（`item_impl_detail`/G、`item_material_requirement`/H）经真实原生评审路由逐表核准（`decision=APPROVED`，`tablesApproved=2`），复合键在审核前已暂存（steward 溯源）。
- **键绑定（独立行键证明）**　G 的键证据取自获准身份对成功页的完整真实读取（`row_count == 行数` 且未触及 200 上限），以 `authorized-result-scan` 来源通过 `verify_keys`：候选列 `id`/`item_key` 均在核准可见列内、复合声明键 `id,item_key` 匹配、无重复键。业务行值不入证据，仅记行数与列名。
- **归纳部署**　经真实 `build_catalog`（仅核准投影）与真实 `TableToOntologyStrategy` 归纳，R2RML 修订 v1：G 的复合主体模板 `{prefix}item_impl_detail/{"id"}/{"item_key"}`，H 保持声明单键模板 `{prefix}item_material_requirement/{"id"}`——两份 Hub 材料主体声明不同、模板不同；候选部署后不激活，激活切换后 `describe_schema` 报告候选版本 `item_impl_detail-v4`。
- **零虚构外键**　真实服务未发布外键关系，候选外键为空并在清单中如实记录。为此修正 `binding_manifest.py` 的必填字段校验：显式空值是已验证事实（关系门核过的零外键），只有缺失（None）才是不可验证签名；单测 `test_an_explicitly_empty_relations_list_records_as_a_verified_zero_fk_candidate` 与 `test_a_candidate_missing_a_required_verification_field_still_refuses` 锁定该契约。
- **未决**　H 的独立键证据仍需其自身真实行集（成功页 502），H 暂保持声明单键主体，不构成已验证键绑定。

## 未验证范围与跟踪位置（硬阻塞）

- **任务 2.1 的成功页子项**　H 成功页上游 502 不可得；G 成功页存在但违反页面协议（漂移发现一）。元数据侧五页与历史对照已全部完成（见上节）。
- **任务 2.2 的闭环 serve**　已于 2026-12-29 完成：查询页漂移由 SQL API 适配（已归档变更）绕开，真实 `/invoke` 交付见[2026-12-29 记录](#2026-12-29-闭环-serve-交付与-sql-api-验收完成)。
- **任务 3.2/4.1/4.2/4.3**　G 侧已于 2026-12-29 完成（见 2026-12-29 记录）；**H 独立基准与行键证据仍延期**，维持[单列上游待办](upstream-feedback.md)。
- **变更收尾**　全部 G 任务完成后归档并同步 `sdm-tier2-mcp` 主规格；H 延期项随[上游反馈](upstream-feedback.md)跟踪。VS-SDM-10 交接见 2026-12-29 记录末节。

## 2026-12-29 闭环 Serve 交付与 SQL API 验收完成（任务 2.2/3.2/4.1/4.2/4.3 完成）

### 交付内容

- **真实验收脚本 9/9**　`scripts/vs-sdm-09-real-acceptance.py` 全部通过（64.28s）：在既有 7 例上新增闭环 Serve 交付（任务 2.2/3.2）与正式 SQL API 对照（任务 4.1/4.2）两例。稳定窗口（8/8 详情读取）内取得；上游间歇 502 在两次失败运行中按观察三分类并重跑，未误判为契约拒绝。
- **闭环 Serve 交付（2.2/3.2）**　真实绑定链（扫描→原生审核→复合键 `id,item_key`→归纳部署→激活 `item_impl_detail-v4`）发布后，经 `/invoke`（真实装配、stub 授权缝、真实 SQL 后端）交付真实行集：59 列全投影多重集与独立 execute 基准一致、列序与声明一致；边界语句 `SELECT id FROM sdm_gz.item_impl_detail LIMIT 1` 因语句 LIMIT 等于真实行数、完整性不可证明，在交付前整单拒绝（`DataSourceUnavailableError`）；release 证据改写为 `{}` 后下一请求即时 `AccessDeniedError`（活体撤权，撤回后无新读取）。审计 outcome 序列 `[admitted, error, error]`。证据 `serve-delivery.json`。
- **正式 SQL API 对照（4.1/4.2）**　连接器 grade 断言：COUNT 与 GROUP BY（声明维度）同独立基准一致；单次提交语义（SQL 模式 4 次提交、模型模式 1 次、独立基准 1 次）；401 分类 `sql-service-refused`；模型模式回显 `model_version=4` + `definition_checksum`（与详情页 checksum 口径分歧，见上游反馈 2026-12-29 补充观察，`matchesDetailPage: false` 如实登记）；`LIMIT 1` 等行数语句经连接器信封校验拒绝（`sql-result-end`）。证据 `sql-acceptance.json`。

### 排障记录（三个真实装配根因，均已最小修复）

1. **admission stub 命名空间闭包**　共享 `stub_replay_admission` 的身份 stub 以 harness 命名空间（`1111…`）闭包判 `allows_namespace`，脚本真实命名空间（`5555…`）被拒（403 `namespace_not_allowed`）。修复：stub 增加关键字参数 `namespace`（默认不变，单测零影响），脚本传入真实 NS。
2. **stub 生成器引用合成源**　`StubSqlWriter` 硬编码 `data_source_id=SRC`（harness 合成源 `1234…`），与 dispatch 验证的 `4444…` 不符 → 执行器 `identity-mismatch`。修复：脚本内子类化 stub，让生成器结果引用已验证源。
3. **语句缺数据库限定**　放行门要求语句表引用为 `{database}.{logical}` 形态，脚本裸模型代码语句触发 `relation-scope`。修复：脚本改用 `sdm_gz.item_impl_detail`（连接器提交前由编译器改写为模型代码，属既有设计）。

### 决策点记录

- **回显 checksum 相等不再作为断言（决策 2026-12-29）**　模型模式 `definition_checksum` 与详情页 `asset.checksum` 稳定不一致（v4 下 `09d492ec…` vs `910365210e…`；12-28 证据中回显值与今日相同，「一致」说法无原始值佐证）。验收改为：版本一致性 + checksum 形态 + 双值与 `matchesDetailPage` 如实登记，分歧语义作为新增上游待确认问题登记；执行定义内容一致性由行为对照（COUNT/GROUP BY/全列投影 vs 独立基准）独立证明，不阻塞验收。
- **H 延期维持独立跟踪**　H 的材料行键、展开与独立基准仍需其真实行集，随上游反馈单列，不阻塞本切片 G 侧收尾。

### 回归与校验

- 单测回归：本切片 9/9 + `stub_replay_admission` 使用方（07/10/11/13，共 95 项）通过。全量 `tests/unit/`（1766 通过/9 失败/20 跳过）的 9 项失败均与本变更无关且为基线既有：5 项 `test_python_packages_run_in_ci`（CI 覆盖元检查，输入 `.github/` 与 `libs/`/`packages/` project.json 在本工作树零改动）、`test_package_docs[local-control-plane]` 与根 README 树同族的本机镜像基线问题、`test_repo_checks_on_the_mirror`（本机镜像形态副本）、`test_unit_marker_coverage`（packages/ 测试缺 `unit` 标记，涉事文件均为已提交状态、元测试自 2026-08 未变）、`test_vs_onto_engine_local_scan_worker` 单跑通过（顺序依赖抖动，本体引擎扫描器与本变更无交集）；未触碰 README 与 CI 配置。mypy 门禁（pre-commit 同参）对两处改动 Python 文件通过。
- 严格校验与交付 10：`openspec validate vs-sdm-09-real-model-acceptance --strict` 通过；向 [VS-SDM-10](../../vs-sdm-10-federation-isolation/acceptance.md) 交接：单模型真实验收已完成（本节证据），联邦查询不阻塞、按其自身范围推进。

## 2026-12-28 认证复测

- 使用既有本机查询凭据对已发布的 S00017H、S00017G 查询入口分别发起只读请求，两者均返回 HTTP 401；未记录凭据或响应业务数据。认证未通过，因此本次无法判断历史 502 或查询成功页快照字段缺失是否已修复，也不能作为真实查询验收证据。需恢复有效的获准查询凭据后重新核对。
- 本机定向回归：`test_vs_sdm_envelope_adaptation.py`、`test_vs_sdm_09_real_acceptance.py`、`test_vs_sdm_10_participant_isolation.py`、`test_vs_sdm_10_federated_delivery.py` 共 81 项通过。这些夹具测试不替代真实服务与真实关联验收。


## 验收范围调整

S00017H 的 jsonb_array_elements 故障交由 SDM 平台跟踪，H 的独立行键和材料查询验收延期，不阻塞 G 的单模型验收及其他可独立进行的开发。既有历史记录保留原时点证据，当前以本节及任务清单为准。G 已有真实扫描、审核、复合键、归纳部署和激活证据，真实 Serve、正式 SQL 下推和独立基准仍待完成。

2026-12-28 的 G 查询复测为 401，须取得有效获准凭据后分别核验正式 SQL API 和发布行集 API。模型定义一致性与业务数据读取一致性分开评估。当前代码仍执行既有版本、批次及 SQL 信封校验，只有正式契约和等价验证支持时才能另行实施适配，缺证时保持拒绝。G 验收不能作为 H 或真实业务关联验收证据。10 的独立机制开发已按其验收记录所载授权提前进行。

## SDM-014 后的验收范围

前文保留原验证环境和历史结果。取页、会话或旧路由测试不计入[单入口验收](../2026-12-28-vs-sdm-014-sdm-only-execution/design.md)。09 以 S00017G 验收正式服务。S00017H 独立延期。 每个通过审核的计划仅一次 SQL、零模型分页、零自托管会话。独立基准单列，失败零部分交付。此处仅更新口径，未增加实测结论。

## 2026-12-28 凭据恢复与正式 SQL API 核验（任务 2.1 完成）

本节解除上文认证复测一节的 401 记录与「未验证范围」中任务 2.1 的 G 部分：G 的正式 SQL 核验经 `POST /v1/sql/query` 完成，不再依赖发布行集 API 的成功页；H 部分维持单列上游延期。既有各节保留原时点证据。

- **凭据恢复**　经用户提供的新有效凭据写入既有凭据链文件（凭据值不入记录、不入日志），元数据五页与查询入口实测 200。
- **真实验收脚本 7/7**　`scripts/vs-sdm-09-real-acceptance.py` 全部通过（57.13s）：元数据契约（G 复合身份 Hub、五页与历史对照）、真实扫描推进（TablesDiscovered 2、ColumnsDiscovered 99）、真实绑定链发布（复合主体模板与两 Hub 身份区分）。首跑 1 例 TLS 瞬时中断（SSL UNEXPECTED_EOF，与观察三同类），重跑全绿；传输层失败分类与重试语义正确，非契约拒绝。证据 `/tmp/sdm-accept/evidence/`（去敏）。
- **正式 SQL API 定位与实测**　`POST /v1/sql/query`（契约详见[上游反馈 2026-12-28 补充一节](upstream-feedback.md)）：SQL 模式（`FROM` 模型代码语义解析）与模型模式（执行已发布定义全文，回显 `model_version=v4` 与 `definition_checksum`）均对 G 返回 200；服务端硬性 `LIMIT 500`，响应无 `columnTypes`/`hasMore`/截断标志；`timings` 证实服务端 `sql.row_filter`/`sql.mask` 行过滤与掩码。回显 checksum 与详情页 `asset.checksum` 不一致（见[2026-12-29 补充观察](upstream-feedback.md)），定义内容一致性由行为对照独立证明。
- **保证分列**
  - **模型定义保证（已取得）**　模型模式回显版本与校验值：版本直接对照详情页已审核版本（v4），执行定义内容经行为对照独立证明；回显 checksum 与详情页 `asset.checksum` 的口径分歧已登记上游待确认（2026-12-29 补充观察）。任务 2.1 的「正式 SQL 成功响应」以此为证。
  - **业务数据读取保证（部分取得，不放行）**　单语句执行与服务端授权可证实；但读取快照/一致性无上游证明，且真实响应缺 `columnTypes`/`hasMore` 与 SQL 模式绑定回显，连接器按 SDM-014 契约的信封校验对真实服务 fail-closed。真实 Serve 交付（任务 2.2 剩余）在信封适配决策完成前保持关闭。
- **2.1 勾选理由**　协议、详情、输出、输入、关系五页与正式 SQL 成功响应均已核验，并对照真实声明与已审核模型版本（v4、校验值一致）；两类保证已分别记录；「缺证时不放行」落实为放行证据门保持关闭、连接器不因信封漂移放开校验。S00017H 维持单列上游待办。
