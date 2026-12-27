# Acceptance Record — vs-sdm-09-real-model-acceptance（进行中）

## 验收范围

本记录覆盖本地可交付范围：任务 1.1（同装配前置回放）与 1.2（受控验收入口与真实放行证据，EP9.2）。任务 2.1–4.3 为真实环境验收（真实 Scan/Model、原生 /mcp、独立基准、执行证据核对），因本机缺少 SDM 服务凭据而硬阻塞，见文末"未验证范围与跟踪位置"。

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

## 实施组件

- `deploy/sdm-connector/sdm_connector/release_evidence.py`（新增）：`ReleaseEvidenceStore`（文件证据存储，逐请求重读）、`ReleaseEvidenceGate`（就绪复核之外逐请求组合校验）、`ReleaseEvidenceUnavailable`（携带机器可读拒绝原因）。
- `deploy/sdm-connector/sdm_connector/sql_serve.py`：配置三字段（`releaseEvidencePath`；`acceptanceSubject`/`acceptanceCandidateVersion` 成对校验）；分发阶段先绑定主体与候选版本核对、再过放行证据门；交付前以就绪复核回写的新记录复过证据门；拒绝走既有 `AccessDeniedError` 信封映射，审计自动记录归属。
- `tests/unit/vs_sdm_07_harness.py`：`write_named_serve_config` 支持三个新配置字段。

## 未验证范围与跟踪位置（硬阻塞）

- **任务 2.1–4.3**（真实 Scan/Model、原生 /mcp 双权核对、独立基准比对、执行证据与回退复测）需要有效 SDM 服务凭据（本机仅存 onto01 回归凭据），无凭据无法执行任何真实环境验证。延续 04A → 05 → 09 的顺延链，汇合位置为 SDM-09 本身；SDM-10 的实施依赖本切片的真实单模型验收记录，联邦不阻塞单表。
- 变更保持开启不归档；取得真实凭据后从任务 2.1 起继续，全部完成后再归档并同步 `sdm-tier2-mcp` 主规格。
