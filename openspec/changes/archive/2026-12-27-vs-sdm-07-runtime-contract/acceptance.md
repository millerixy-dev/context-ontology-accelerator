# 验收记录：运行时契约与查询凭据（vs-sdm-07-runtime-contract）

- 日期：2026-12-27
- 分支：`dev/v0.4.0`（主工作树，基线 064d13e 含 epic 与切片提案）
- 提交与 tag：组1（6be47ec，`vs-sdm-07-group1-2026-12-27`，任务 1.1–1.2）；组2（cb61962，`vs-sdm-07-group2-2026-12-27`，任务 2.1–2.2）；组3（1dc9ab5，`vs-sdm-07-group3-2026-12-27`，任务 3.1–3.2）；组4 本提交（`vs-sdm-07-group4-2026-12-27`，任务 4.1–4.2）
- 证据边界：本机单测与进程内装配验收。回环夹具只回放去敏样本，配合固定的身份、Cedar 与 SQL writer 桩，不能触发真实服务的普通放行（见"夹具边界"）。

## 回放样本来源

- **命名样本**　[fixtures/s00017h_v3_published_code](../../../../deploy/shared/sdm-connector/fixtures/s00017h_v3_published_code)：控制台资源 id `S00017H` ≠ 发布编码 `item_material_requirement`，公共字段 0 基序号（任务 1.1 补充形状）。
- **同名样本**　04 夹具（viewId 与 code 相同）保留做兼容回归；`materials_id` 声明类型与历史观察的差异按[设计 Risks](design.md#risks--trade-offs) 保留。
- **伴生模型**　06 夹具 `S00018M` v1（物料批次，镜像关系 `materials_id → item_material_requirement.materials_id`），用于经实际工厂的联邦回放。
- **行集规模**　去敏回放读取 501 行（第 500/501 行共享 Hub 值的边界样本）；真实观察行计数 350279 以能力台账 limits 文本登记（[sql_capability.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_capability.py)），非本机实测。

## 单元回归

- 本切片五套件 **58 passed**：
  - `test_vs_sdm_07_runtime_contract.py` 23 例（任务 1.1–1.2）：命名样本采样、解析器拒绝分类（`missing-approved-identity/-query-path/-page-size/-page-end`、`no-discovered-contract`）、viewId 寻址、校验后冻结（`protocol-declaration-drift` 先于值语义检查）与真实启动装配（缺受信身份拒绝启动）。
  - `test_vs_sdm_07_credentials.py` 15 例（任务 2.1）：bearer 兼容模式、api_key 模式（密钥不经 Authorization）、提供器选择、`queryAuthMode` 配置校验、`query-credential-conflict/-unavailable` 与 403 后零降级、装配接线。
  - `test_vs_sdm_07_query_pages.py` 6 例（任务 2.2）：同 Hub 跨页边界、整键重复、页次回显漂移、第二页类型异常与 502（均全查询取消零交付）、信封约定（核准参数 + 单一凭据头）。
  - `test_vs_sdm_07_sql_capability.py` 11 例（任务 3.1–3.2）：四种调用按回放证据区分（试算地址永不成为默认提交地址；physical passthrough 不证明逐模型权限；350279 行计数与 `jsonb_array_elements` 排除项入账）、SQL 提交门（缺证 `sql-capability-unverified`、版本/摘要漂移 `sql-capability-drift` 先于缺证检查）、契约只含凭据引用不含值。
  - `test_vs_sdm_07_integration.py` 3 例（任务 4.1）：经 `build_sql_serve_runtime` 实际装配联邦回放（INNER JOIN 两行重数保留、逐 viewId 协议读取、逐路径核准参数、共享凭据引用与版本边界）、api_key 单表回放（`X-API-Key` 出站、Authorization 为空）、停用扩展（空注册表启动即 `RegistryConfigError`，零上游请求）。
- 既有回归：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/ -q -k "vs_sdm or vs_native_mcp or vs_jdbc or vs_console"` **400 passed, 9 skipped**（两次复跑一致；本机 checkout 无 `.npmignore`，`test_published_docs.py` 按公开镜像约定跳过 9 例，与切片无关）。04/04A/05/06 及 MCP 路由、JDBC、控制台套件无 SDM-07 专用分支。
- 原生回归（停用扩展口径）：`uv run pytest packages/context-manager/tests/unit/test_cypher_executor.py test_cypher_bound_executor.py test_cypher_authorization.py test_authz_invariants.py test_athena_executor.py test_composite_executor.py -q` **254 passed, 4 failed**。4 例失败均在 `test_cypher_bound_executor.py`（假驱动期望 `binding_mismatch`，实收 `driver_unavailable`），经 `git diff c2b0f3e..HEAD -- packages/` 为空证实为切片基线前已存在的原生失败，与本切片无关（切片未改 `coa_serve`）。域隔离（`test_authz_invariants`）、原生执行器与 Athena/组合执行器均绿。
- 静态检查：`ruff check`、`ruff format`、pre-commit `mypy`（`--follow-imports=skip --ignore-missing-imports`）通过。

## 实际接口与装配

- 运行时契约（EP7.1–7.2）：[runtime_contract.py](../../../../deploy/shared/sdm-connector/sdm_connector/runtime_contract.py) 冻结 `ModelRuntimeContract`；[query_executor.py](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py) `_check_live_protocol` 先身份后声明逐字段比对，同版本路径/分页/页末/排序漂移在业务读取前拒绝（`protocol-declaration-drift`），计划只引用核准值。
- 查询凭据（EP7.3）：[query_credentials.py](../../../../deploy/shared/sdm-connector/sdm_connector/query_credentials.py) `QueryCredentialProvider` + `QueryClientFactory`；`SqlServeConfig.queryAuthMode` 显式选择 bearer/api_key；两类凭据不可用映射 `DataSourceUnavailableError("The query credential is not configured.")`。
- SQL 能力台账（EP7.4）：[sql_capability.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_capability.py) 四种调用常量、`SqlCallEvidence`（去敏回放证据 + 适用边界）、`SqlCapabilityContract`（只含凭据引用）、`require_sql_submission` 提交门；`from_runtime_contract` 以 EP7.1 冻结契约为唯一身份来源。
- 集成装配：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 启动循环逐模型校验运行时契约；`federationModels` 装配伴生模型；`queryAuthMode` 选择凭据提供器。集成桩仅替换三个部署自有接缝（`build_http_identity`、`build_service`、SQL writer），其余全真实。

## 与 08 / 12 的交接

- **凭据引用（给 08）**　元数据身份 `sdm-metadata`、查询凭据 `sdm-query`（registry 登记，激活链校验非空）；每部署一种 `queryAuthMode`；密钥值只存在于环境变量，任何契约、日志与错误信封不携带。
- **版本边界（给 08/12）**　每模型 `publishedVersion` + `contractDigest` 进入就绪指纹；漂移先撤记录后拒绝。SQL 能力证据与运行时契约同身份绑定，漂移即 `sql-capability-drift` 停用旧证据。
- **SQL 能力（给 12）**　12 提交业务 SQL 前必须经 `SqlCapabilityLedger.require_sql_submission`：仅 `formal-sql-service` 证据可放行；控制台试算与发布取行证据永不满足。已验证 SQL 子集按端点、认证、版本、快照、类型、参数、限制与结束证据登记，`rows` 记录回放行数、真实规模入 limits。
- **在线核验条件（经 12、13 给 09）**　正式 SQL 服务端点与治理契约、S00017H `jsonb_array_elements` 兼容性、350279 行真实回放均未在本机核实；12/13 落地真实提交路径后由 09 按真实环境条件核验并补记能力证据。

## 未验证范围与后续

- 正式 SQL 服务无证据：`sql_submittable` 恒为 False，真实 SQL 提交保持关闭，直至真实环境核实并登记 `formal-sql-service` 回放证据。
- 350279 行计数为历史观察登记；真实行集回放（含快照与页末证据）待 09。
- 控制台试算地址的可执行范围（COUNT/GROUP BY/C-G JOIN）为开发环境观察的去敏回放；未在真实服务复测，且禁止作为默认提交地址。
- 原生 `test_cypher_bound_executor.py` 4 例既有失败：与本切片无关（见单元回归），跟踪位置为原生执行器维护方。
- 夹具边界：回环服务、桩身份与固定 SQL writer 只证明装配与拒绝链；任何夹具都不能把真实服务变成普通放行。真实模型验收必须按 09 的条件在真实环境执行。

## 停用与配置示例

- 停用扩展：清空 registry `connectors`（或移除对应连接器条目）——启动即拒绝（`RegistryConfigError`），零上游请求；运行中停用先撤就绪记录（协调器 `withdraw`），再停止 serve 进程。
- api_key 部署：serve 配置 `"queryAuthMode": "api_key"`，凭据经 `SDM_CREDENTIAL_SDM_QUERY` 注入；出站头为 `X-API-Key`，`Authorization` 为空。
- bearer 部署（缺省）：`queryAuthMode` 省略或 `"bearer"`；请求级 `query_bearer` 与部署凭据不一致即 `query-credential-conflict` 拒发。
