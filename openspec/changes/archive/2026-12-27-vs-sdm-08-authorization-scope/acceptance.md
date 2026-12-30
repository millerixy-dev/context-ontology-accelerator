# 验收记录：授权范围独立证明与逐路径资格（vs-sdm-08-authorization-scope）

- 日期：2026-12-27
- 分支：`dev/v0.4.0`（主工作树）
- 提交与 tag：组1（8a053f2，`vs-sdm-08-group1-2026-12-27`，任务 1.1–1.2）；组2（30c6f16，`vs-sdm-08-group2-2026-12-27`，任务 2.1–2.2）；组3（44a8d01，`vs-sdm-08-group3-2026-12-27`，任务 3.1–3.2）；组4 本提交（`vs-sdm-08-group4-2026-12-27`，任务 4.1–4.2）
- 证据边界：本机单测与进程内装配验收。主体授权与凭据范围均为夹具存储文件（按请求重读），配合固定身份与 SQL writer 桩；不触发真实服务的普通放行（见"未验证范围"）。

## 单元回归

- 本切片四套件 **69 passed**：
  - `test_vs_sdm_08_scope_resolution.py` 22 例（任务 1.1）：提供器协议、存储文件解析（缺列/无效期/非布尔 `detailRead` 拒绝）、比较规则逐条（缺证、过期、行策略不等价、凭据过宽、派生范围、计划越列）、联邦逐模型记录、提供器异常全部收敛到 `scope-evidence-missing`。
  - `test_vs_sdm_08_request_scopes.py` 10 例（任务 1.2）：审批投影与两方范围独立注入；隐藏排序键、过滤列、分组列越权计划零业务读取；收窄一致对交付；证据按请求重读；04 夹具上两类列拒绝原因（`column-not-authorized` / `column-outside-credential-scope`）与排序键边界；联邦单侧越权与对侧收窄交付。
  - `test_vs_sdm_08_probe_recheck.py` 22 例（任务 2.1–2.2）：激活与准入复核（queryable 为真但证据缺失、绑定跨域、伴生半完成激活、查询凭据缺失各拒绝原因与恢复顺序）；钉住复核（撤权、过期、版本切换、收窄、行策略漂移、逐参与者独立）；serve 级三阶段复核（页间、最后一页后、请求间重钉住、并发主体互不共享、纠错不得扩大范围）与脱敏断言。
  - `test_vs_sdm_08_path_proofs.py` 15 例（任务 3.1–3.2）：同一身份分别提交聚合与取行；`detailRead: false` 后聚合可用、取行零请求；隐藏分组键、JOIN 单侧越权、仅控制台身份；逐模型逐路径矩阵 7 格（见下）；页间撤回取行资格即停、最后一页后撤回交付前丢弃、伴生行策略漂移整条联邦终止，线上与审计无范围细节。
- 组4 关闭重放（并入 `test_vs_sdm_05_mcp_surface.py`，12 例，任务 4.1–4.2）：
  - `TestScopeProviderClosure` 4 例：移除提供器后重放实际 MCP 工具调用——目标查询受控拒绝（`NAMESPACE_UNAVAILABLE`，转发一次、零执行，恢复提供器后无需重启即交付）、发现权限独立（词表照常返回）、原生工具 Schema 与同构建基线一致且 Cedar 动作（`viewOntology`/`query`）不变、非目标源按既有分派 `ValidationError 400` 拒绝且与提供器无关。
  - `TestCredentialReferenceContract` 8 例：EP8 证据链五个数据类（`SubjectGrant`/`CredentialScope`/`ModelScopeEvidence`/`RequestScopePin`/`ModelScopeProof`）字段不含任何凭据材料，`RequestScopePin` 仅按名称携带 07 的 `credential_ref`；两个存储记录字段表无凭据键；拒绝响应与交付行均不携带凭据引用或主体细节。
- 既有回归：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q -k "vs_sdm"` **524 passed, 9 skipped**（04/04A/05/06/07/11 与 MCP 路由套件无 SDM-08 专用分支；9 例跳过为公开镜像既定项）。
- 静态检查：`ruff check`、`ruff format`、pre-commit `mypy`（`--follow-imports=skip --ignore-missing-imports`）通过。

## 回归命令

- 本切片：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/test_vs_sdm_08_scope_resolution.py tests/unit/test_vs_sdm_08_request_scopes.py tests/unit/test_vs_sdm_08_probe_recheck.py tests/unit/test_vs_sdm_08_path_proofs.py tests/unit/test_vs_sdm_05_mcp_surface.py -q`
- 扩展面重放（任务 4.1）：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/test_vs_sdm_05_mcp_surface.py -q`
- 横切回归：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q -k "vs_sdm"`

## 实际接口与装配

- 独立范围证据（EP8.1）：[scope_resolution.py](../../../../deploy/shared/sdm-connector/sdm_connector/scope_resolution.py) `ScopeResolver` 组合 `SubjectScopeStore`（`subjectScopePath`）与 `CredentialScopeStore`（`credentialScopePath`），两者按请求重读、必须成对配置，任一缺失或异常收敛到受控 `scope-evidence-missing`。
- 请求上下文（EP8.2）：[query_executor.py](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py) `TrustedQueryContext` 携带逐模型 `authorized_columns`/`credential_scope_columns` 与 `scope_proofs`；执行器在计划核准时核对所需列 ⊆ 双范围。
- 组合探针（EP8.3）：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) `_request_probe` 装饰准入探针；`RequestScopePin` 固定主体、授权版本、凭据引用与版本、行策略引用与派生范围；执行器在首次读取前、每次翻页间、交付前调用，漂移映射原生撤销语义（`AccessDeniedError`，精确原因只留在服务端）。
- 逐路径资格（EP8.4）：`ModelScopeProof` 按参与者签发（核准列交集、双版本、行策略引用、`detail_fetch_allowed`）；`execution_path` 从解析树分类（聚合/分组/HAVING = `sql-computation`，其余 = `detail-fetch`）；`verify_scope_path` 在单表计划核准与联邦每参与者核对，缺证 `scope-path-unproven`、计算许可不授权取行 `detail-fetch-unproven`。
- 停用行为（任务 4.1）：不配 `subjectScopePath`/`credentialScopePath` 时 serve 可启动、发现不受影响，每个目标查询以 `scope-evidence-missing` 拒绝；审批投影复制为双范围的旧逻辑已删除且不得回归。

## 向 SDM-12 交接

- **授权矩阵**　比较规则九条（[scope_resolution.py](../../../../deploy/shared/sdm-connector/sdm_connector/scope_resolution.py) 模块文档）：证据存在 → `scope-evidence-missing`；有效期 → `scope-evidence-expired`；行策略等价 → `row-policy-unproven`；凭据过宽拒绝不收敛 → `credential-scope-overbroad`；派生范围 `authorized = grant ∩ approval`、`credential_scope = reachable`；计划越列 → `column-not-authorized`/`column-outside-credential-scope`；联邦逐模型；复核漂移/收窄 → `scope-evidence-drift`/`scope-evidence-narrowed`；路径资格 → `scope-path-unproven`/`detail-fetch-unproven`。
- **逐模型逐路径矩阵**　见 [test_vs_sdm_08_path_proofs.py](../../../../tests/unit/test_vs_sdm_08_path_proofs.py) 模块文档与 `MATRIX` 参数化表：`detailRead` 缺省按既有部署继续放行取行（向后兼容），`false` 保留 SQL 计算并拒绝取行；单表与联邦每参与者均按模型独立判定。
- **来源与版本示例**　主体授权记录键 `域/模型/主体`，字段 `readableColumns`/`rowPolicyRef`/`source`/`authorizationVersion`/`validUntil`/`detailRead`；凭据范围记录键 `域/模型`，字段 `reachableColumns`/`rowPolicyRef`/`source`/`credentialVersion`/`validUntil`。版本漂移在请求内即拒绝；12 的下推提交必须沿用请求钉住的版本，不得在执行中换版。
- **复核时序**　首次读取前、每次翻页间、交付前三个探针阶段重读两侧提供器并逐参与者核对钉住记录；路径资格在计划核准（纠错重试每发）与联邦结构核准时核验。12 若新增执行阶段，必须在每个阶段复用 `TrustedQueryContext.authorization_probe` 与 `scope_proofs`，不得旁路。
- **凭据引用契约**　范围解析只按 07 的受信引用（`query_credential_ref` → `sdm-query`）指向凭据，不解析也不携带明文；`credential_ref` 与双版本进入钉住记录，交付与拒绝信封均无凭据材料（组4 契约测试）。

## 未验证范围与后续

- 真实授权存储：`SubjectScopeStore`/`CredentialScopeStore` 的生产数据源（部署自有授权记录导出）未在真实环境验证；本机验收为文件存储夹具按请求重读。
- 真实行策略等价：`rowPolicyRef` 等价在本机为字符串相等证明；真实源端行策略语义（受信等价或受限委托）待 12/09 按真实服务核验。
- `detailRead` 的控制台维护入口（谁在哪个界面把授权记录标成仅计算）未在切片内交付；记录格式已支持，入口属控制台后续切片。
- 夹具边界：桩身份、Cedar 与 SQL writer 只证明装配与拒绝链；真实模型验收按 09 的条件在真实环境执行。
