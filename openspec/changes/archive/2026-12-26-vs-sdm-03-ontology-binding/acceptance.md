# Acceptance

VS-SDM-03　SDM 本体绑定与发布候选的验收记录。规格场景（[spec](specs/sdm-ontology-binding/spec.md)）逐条对应可复现证据；测试命令均在仓库根目录执行，`pytest` 前缀 `uv run`。本 change 的证据分三类：**合成结果**（自动化测试对真实原生与引擎代码的验证）、**SDM 独立证据**（键证据契约与版本清单的独立保证口径）、**真实模型待审项**（未接入真实 SDM 平台而悬置的核对项）。

## 证据索引

| 规格场景 / 任务 | 证据 | 位置 |
| --- | --- | --- |
| 审核键及引用 · 同一事项两份材料 | 复合候选（id + materials_id）两行材料铸两个不同主体；Hub-only 一律拒绝、无首列回退 | `tests/unit/test_vs_sdm_03_binding_evidence.py::test_composite_candidate_mints_two_subjects_for_two_materials`、`::test_a_hub_only_candidate_is_refused_without_a_fallback` |
| 审核键及引用 · 证据不足 | 空值、空白、重复元组、隐藏键列、空证据、缺键列、无列候选、多失败一次性收集 | `test_vs_sdm_03_binding_evidence.py::test_an_empty_key_value_refuses_the_candidate`、`::test_a_blank_string_key_value_refuses_the_candidate`、`::test_duplicate_tuples_refuse_the_candidate`、`::test_a_hidden_key_column_refuses_the_candidate`、`::test_empty_evidence_is_unverifiable`、`::test_rows_lacking_a_key_column_are_unverifiable`、`::test_a_columnless_candidate_is_unverifiable`、`::test_all_failures_are_collected_not_just_the_first` |
| 审核键及引用 · 双向描述 | 出向 VERIFIED 才登记且只登一次；入向单方声明挂起；未确认目标、不可见父列、人工冲突整批待审 | `tests/unit/test_vs_sdm_03_binding_workflow.py::test_verified_outbound_registers_on_the_referencing_side`、`::test_one_verified_relation_is_registered_once_across_both_sides`、`::test_inbound_without_an_outbound_declaration_stays_pending`、`::test_an_unconfirmed_target_does_not_register`、`::test_an_invisible_target_column_does_not_register`、`::test_a_manual_conflict_defers_to_the_steward` |
| 发布绑定可复核 · 材料词表可发现 | 发布后 describe_schema 在激活前仍报 seed、激活后报候选版本与四业务属性；发布与发现零业务读取 | `tests/unit/test_vs_sdm_03_binding_publish.py::test_the_candidate_deploys_without_activating_the_query_path`、`::test_activation_switches_describe_schema_to_the_candidate_release`、`::test_publish_and_discovery_issue_no_sdm_reads` |
| 发布绑定可复核 · 候选不可冒充活动部署 | 候选只注册不激活；绕过编排直接部署后清单无条目；版本漂移与目录缺席均拒绝 | `test_vs_sdm_03_binding_publish.py::test_a_recorded_version_drift_refuses_before_induction_or_deployment`、`tests/unit/test_vs_sdm_03_binding_drills.py::test_a_deployment_that_bypasses_the_chain_records_no_candidate`、`::test_an_unavailable_catalog_stops_the_publish_and_changes_nothing` |
| 发布绑定可复核 · 变更与回退 | 管理员改键后重发布被键漂移门拒绝；回退切回在册 seed、过期序号拒绝且指针不动 | `test_vs_sdm_03_binding_drills.py::test_a_pending_key_change_blocks_republish`、`::test_a_new_model_version_cannot_reuse_the_recorded_candidate`、`::test_rollback_restores_the_previous_service_contract`、`::test_rollback_with_a_stale_sequence_never_overwrites_the_pointer` |
| 发布绑定可复核 · 关闭或目录不可用 | 无键暂存时原生评审与普通归纳照常（首支持列回退模板）；清单保持空 | `test_vs_sdm_03_binding_drills.py::test_without_binding_the_native_review_and_plain_induction_still_work` |

回归基线：`uv run pytest tests/unit/test_vs_sdm_03_binding_evidence.py tests/unit/test_vs_sdm_03_binding_workflow.py tests/unit/test_vs_sdm_03_binding_publish.py tests/unit/test_vs_sdm_03_binding_drills.py tests/unit/test_vs_sdm_02_discovery_flow.py tests/unit/test_vs_sdm_02_fixtures.py tests/unit/test_vs_sdm_02_local_connector.py tests/unit/test_vs_sdm_02_metadata_connector.py tests/unit/test_vs_sdm_02_worker_entry.py` 全绿（50 + 63 项）。已知的既有测试顺序污染（`test_vs_sdm_02_discovery_flow.py` 先于 `test_vs_sdm_01_registration_flow.py` 整文件运行时后者 8 项失败；两文件互不导入本 change 模块）为 SDM-03 之前已存在的问题，与本 change 无关。

## 任务 1.1　键证据校验（15 项测试，`test_vs_sdm_03_binding_evidence.py`）

- 复合候选 `(id, materials_id)` 对同一 Hub id 下两份材料逐行验证：键值非空、无重复元组、两列均在可见投影内，铸两个主体（按材料展开不合并）。
- 拒绝面：Hub-only 无回退；`materials_id` 单列且唯一时可用；空值拒绝且 `0` 是有效键值；空白串视为缺失；重复元组拒绝；隐藏键列拒绝；证据为空或行缺键列不可复核；全部原因一次性收集（不短路）；候选列按原生键编辑器同样的保序去重。
- 可追溯：证据记录版本（v3）、粒度（「一行一条事项材料要求记录」）与证据来源；`platform-declared` 的 Hub 关系不构成键保证（见「SDM 独立证据」）。

## 任务 1.2　组合原生键编辑接口（17 项测试，`test_vs_sdm_03_binding_workflow.py`）

经原生 Lambda 处理器的代理事件（与控制台同一 Wire 契约）验收：

- 暂存主键：接受证据才发 PATCH，写入后逐字读回核对顺序，不一致即中止；被拒证据从不触达键编辑器。
- 出入向只写一次：引用方（出向声明所在表）登记，双向声明合并为一次 PATCH；已登记关系二次运行不重复盖章。
- 空声明与人工关系：无可登记内容时不发 PATCH（空数组不清空手工关系）；既有条目优先合并；人工冲突整批待审（部分登记绝不发生）。
- 原生拒绝（400/404 等）原样转为 `BindingRefused`，文本为 client-safe。

## 任务 2.1　发布链归纳、部署与发现（9 项测试，`test_vs_sdm_03_binding_publish.py`）

发布链在真实代码上端到端运行：目录投影用引擎 HTTP 端点同款 `build_catalog`，归纳用真实 `TableToOntologyStrategy`（离线构建）与真实结构指纹复用，部署用真实 `LocalControl`/`LocalArtifacts`（独立验收域），发现用真实 `resolve_schema` 控制路径；唯一替身是 Fuseki schema 适配器。

- 主体模板恰为已验复合键按序展开 `…/{"id"}/{"materials_id"}`；两行材料铸两个主体；R2RML 连接指向 matter 的 TriplesMap（child/parent 为 `sql_ident` 字面量）。
- 管理员暂存的复合主键与 VERIFIED 外键经原生评审后进入已批投影（provenance STEWARD_SPECIFIED）；本体为四个业务列绑定 DatatypeProperty 并为经核关系绑定 ObjectProperty（rdfs:domain 指向归纳类）。
- 复用不跳闸：结构指纹相同的提案被复用时，键、投影、版本门与主体模板、主体基数、业务属性校验全部重跑，清单 `reused=true`、`duplicateOf` 指向原提案。
- 清单版本漂移在归纳之前拒绝；候选只部署不激活（describe_schema 仍报 seed）；激活后切换到候选版本与四属性；发布与发现全程零 SDM 业务读取。

## 任务 2.2　拒绝路径与回退演练（9 项测试，`test_vs_sdm_03_binding_drills.py`）

每条拒绝路径断言三件事：拒绝时点、部署指针不动、绑定清单无新条目。

- 目录不可用：读取器抛 `BindingRefused`，归纳提案库为空、seed 仍是活动版本、清单无条目。
- 待审变更：审批后管理员改键（原生编辑器不改审核状态），已批投影持有新键对，主键漂移门拒绝；版本漂移反向演练（清单 v3 拒绝 v4 证据）同样在归纳前拒绝。
- 篡改复用提案：剔除 `copy_cnt` 属性触发业务属性门；主体模板改写为 hub-only 单列触发主体模板门——两门均在部署之前。
- 回退：候选激活后回退 seed（旧版本仍在册、服务契约未变），describe_schema 回到 seed 版本且材料类消失；过期序号 `set_active` 抛 `ControlConflictError` 且指针不动。
- 关闭绑定回归：无键暂存、无证据时原生评审照常，无主键表走引擎既有回退模板（首个支持列 `{"id"}`），归纳正常产出而清单保持空。
- 绕过编排直接部署：域控制直接 deploy+activate 成功且 describe_schema 可见，但清单无条目——部署动作本身不签发查询候选资格。

## SDM 独立证据

绑定资格的保证来自 SDM 独立提供的证据，不依赖平台声明或本 change 的推断：

- **键证据来源白名单**　仅 `sdm-key-attestation`（SDM 平台对键的独立保证）与 `authorized-result-scan`（授权结果扫描复原）两种来源可支撑发布；`platform-declared` Hub 关系只算结构信息。夹具沿 SDM-02 的 S00017H v3 契约：Hub 字段 `id` 为 DECLARED 而非 VERIFIED，因此发布候选必须以复合键证据另行验证——这正是「同一事项两份材料」场景的验收口径。
- **版本与粒度随证据记录**　`KeyEvidence` 记录模型版本（v3）与行粒度声明，证据、清单条目与部署版本三者一致才可通过版本门；版本漂移（任一方向）在归纳之前拒绝。
- **授权边界**　键证据与授权结果扫描都来自 SDM 的授权读取面；发布链全程零业务读取（`served_paths` 快照比对），关系登记只写目录元数据，不触达业务数据面。

## 真实模型待审项

以下核对项因本验收环境未接入真实 SDM 平台而悬置，接入后按同组场景复跑：

- **SDM API 与凭据**　元数据服务以回环 fixture 模拟；真实 SDM API base URL、JWT 凭据与 `sdm-key-attestation` 的实际载体尚未验证（待真实环境提供）。
- **真实 S00017H 数据**　两份材料行 `M-0001`/`M-0002` 为合成数据；真实模型下的键值分布、重复检测与主体基数待真实授权结果扫描复核。
- **真实管理员评审**　审批、改键与冲突处置由测试经原生路由完成；真实管理员在控制台的操作路径（含 STEWARD_EDITED 溯源章）待浏览器验收。
- **真实部署端点**　`LocalControl`/`LocalArtifacts` 的状态目录为测试专用；与 `coa-local-api` 部署路由（Fuseki/OMS 装配）的集成待 SDM-05 阶段按同一验收域复跑。

## 部署清单核对

- **绑定清单**　`BindingManifest`（受控 JSON，原子写 + 线程锁）按 `(namespaceId, sourceId, code)` 记录：`modelVersion`、`tableId`、`primaryKey`（有序键对）、`foreignKeys`、`proposalId`、`structuralFingerprint`、`reused`/`duplicateOf`、`ontologyPrefix`、`subjectTemplate`、`approvedColumns`、`release`；缺任一字段即拒写。拒绝路径均不落条目（演练逐条断言），复用发布改写 `reused`/`duplicateOf` 并保持其余字段。
- **部署控制状态**　候选经 `LocalControl.register_release` + `LocalArtifacts.write_release`（GraphEntry 指向 `{domain}/{code}` 命名图、revision v1）注册，`manifest_sha256` 摘要登记后 `verify_release` 校验通过；`set_active` 持条件序号切换指针，`current_deployment` 回读活动 release。
- **发布顺序不变式**　先部署后记录：`record_candidate` 仅在部署成功后执行；拒绝路径清单无痕；激活（`set_active`）独立于发布，由运维显式执行。

## 恢复步骤

- **回退到旧版本**　旧 release 仍在部署控制状态注册且校验和完好时，按当前序号调用 `set_active`（如 `expected_seq=2` 回退 seed）；describe_schema 随指针恢复旧词表。序号过期即冲突拒绝，指针不动——先读 `current_deployment` 取序号再切换。
- **键变更后的重发布**　管理员改键或源版本变化后，重新提交键证据（两份材料、可见列、当前模型版本）→ `stage_composite_key` → 关系登记 → 审批 → 重发布；旧清单条目在同键发布成功后覆盖，漂移的旧证据不会被用于补全。
- **清单损坏恢复**　清单为受控 JSON 文件；损坏或缺失时无发布证据，重跑发布链重建条目（清单不承载历史——历史保存在提案库与部署控制状态中）。
- **关闭绑定**　不启动绑定编排（或移除键证据来源配置）即停止新增 SDM 发布；既有部署保持活动，其他模型的原生评审、归纳与部署流程不受影响（演练锁定）。

## 凭据泄露检查

对 `deploy/shared/sdm-connector/` 与全部 SDM-03 测试文件执行密钥模式扫描（AKIA/ASIA 访问键、私钥块、secret_access_key、长随机 Bearer）零匹配；唯一含 `password` 字样的位置是验收域 `describe_schema` 调用的 `password="unused"`——`resolve_schema` 签名要求的占位合成值，本地控制路径不消费，非真实凭据。元数据凭据经环境变量注入（与 SDM-02 一致），发布与发现全程零业务读取，无任何真实凭据或 `.env` 内容进入代码、日志或本记录。
