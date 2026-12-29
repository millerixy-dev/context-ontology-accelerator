# Acceptance Record — vs-sdm-10-federation-isolation（进行中）

## 验收范围

本记录覆盖本地可交付范围：任务 1.1、1.2（参与模型按计划隔离与计划准入矩阵）、2.1、2.2（逐模型独立授权、联合计算与冻结参与集合的复核）、4.1、4.2（单 SQL 关联与分组、计划级故障，受控环境）以及 4.3（09 闭环后的真实对照与关闭回归）。[SDM-09 已于 2026-12-29 完成真实验收并归档](../archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md)，第 6、7 节在该闭环之上收口 4.1–4.3。任务 3.1（真实关系与独立基准）仍开放：S00017C、S00017G、S00017H 均为零声明外键，没有真实获准关系。按规格"没有关联证据"场景，不从 S00017H 的空声明或同名列推断关联，合成关系只用于受控环境验收，不视为真实 JOIN 验收。

实施顺序：用户于 2026-12-27 明确授权在 09 归档前开始本变更的自主开发（"可以忽略，继续 vs sdm 10 的自主开发"），tasks.md 的实施依赖说明保留原文，此处记录该例外依据。

## 已验证范围

### 1. 参与模型隔离（任务 1.1，EP10.1）

机制：`SqlServeApp._dispatch` 入口只核验主模型（受信域、就绪记录、验收版本、放行证据），`RequestTrust.verify_participant` 按需核验语句引用的伴随模型并登记到本次请求的记录集合；`federation.ParticipantResolver` 在计划审批时以规范化语法树识别表与别名，按需绑定伴随模型的策略、批准投影、范围证据与路径证明；交付前复核改为遍历本次绑定的记录集合。证据：`tests/unit/test_vs_sdm_10_participant_isolation.py::TestUnreadyCompanionIsolation`、`TestPlanParticipantResolution`、`TestStartupConfiguration`、`TestRealFactoryReplay`。

- **B 未就绪不阻断 A（未参与模型不可用）**　A 就绪、B 无就绪记录的两栈（联邦开/关）提交同一单表请求，交付行集与列顺序逐字节一致；B 的查询路径零业务请求；对协调器 `verify` 的调用记录中不出现 B 的模型码（B 的就绪记录从未被核验）。
- **A 的权限在两栈一致**　越权列语句在联邦开/关两栈得到相同的 `AccessDeniedError`（仅 `requestId` 不同），两侧均零业务读取。
- **入口不再为 B 解析范围证据**　删除调用方对 B 的主体授权与凭据范围记录后，A 的单表请求仍交付，B 零业务请求。
- **经真实启动工厂装配**　`build_sql_serve_runtime` 装配联邦配置，但只激活主模型：单表请求交付；联合计划被拒绝；联合计划期间主模型与 B 的业务请求均无新增。
- **静态配置错误仍在启动时拒绝**　`federationModels` 含无已发现契约的模型码 → `SqlServeConfigError`（启动即拒，与运行时按需核验分离）。

### 2. 计划准入矩阵（任务 1.2，EP10.1）

- **引用 B 的联合计划在两侧读取前拒绝（参与方失效）**　B 未就绪时提交 INNER JOIN → `DataSourceUnavailableError`（502），审计 `stage=dispatch`；A 与 B 的查询路径均零请求，无会话开启；B 的模型码出现在核验记录中（计划解析到 B 后拒绝），不退化成只执行 A。`test_vs_sdm_06_federation.py` 中原"未激活伴生模型在入口拒绝"的用例按本变更更新为"计划解析时拒绝"（`stage=dispatch`）。
- **别名解析**　`INNER JOIN` 显式写法经别名 `r`/`m` 解析后同样拒绝、零读取。
- **准入矩阵（B 就绪）**　跨库关系、未知关系、无批准关系、未限定连接列 → 全部 `AccessDeniedError`（403）、零读取、无会话。
- **准入矩阵（B 未就绪）**　同一组引用 B 的语句整体拒绝，且不读取 A。
- **计划变更重新核验（计划变化或在途撤权）**　首计划因越权被拒后，纠错返回引用 B 的 INNER JOIN 且 B 的就绪记录在两次计划之间被移除 → 新计划被拒绝，零业务读取。

### 3. 逐模型授权与联合计算（任务 2.1，EP10.2）

证据：`tests/unit/test_vs_sdm_10_federated_delivery.py::TestPerModelAuthorization`。合成关系（A 两条事项，B 两条同属第一事项的材料）沿 06 夹具，按需解析后各参与方仍走 07/08 的逐模型契约与独立授权：

- **INNER 两行、LEFT 三行、计数 2 和 0**　INNER JOIN 交付两行（一对多重数保留），LEFT JOIN 三行（未匹配行为 NULL），按事项计数 `M-0001: 2`、`M-0002: 0`；会话注册顺序为主模型表、伴生表各一次。
- **同名列不串权**　`materials_id` 在两个模型均已发布并批准；收窄调用方对 B 的主体授权（去掉 `materials_id`）后，连接列 `m.materials_id` 被拒绝（403，零读取），A 的同名授权不能替 B 放行。
- **B 的列只看 B 的凭据范围**　收窄 B 的凭据范围后，`m.materials_name` 被拒绝（403，零读取）。
- **共享预算**　`max_full_rows=2` 时两侧累计行集触顶 → 502、零交付、无会话。

### 4. 冻结参与集合的复核（任务 2.2，EP10.3）

证据：`TestFrozenParticipantRecheck`。按需绑定的伴随模型的范围 pin 与路径证明加入请求的探针集合，交付前复核遍历本次绑定的记录集合：

- **单侧撤权**　读取 B 首页后收窄调用方对 B 的授权 → 页间探针复核 B 的 pin 失败 → `AccessDeniedError`（403），零交付，会话全部关闭。
- **第二侧 502**　B 的页面返回 502 → 502、零交付、会话全部关闭。
- **超时**　B 的页面拖过预算 → 502、零交付、会话全部关闭。
- **批次不符**　B 的页面不回显共同批次 → 502、零交付、会话全部关闭。
- **读取后撤回 B 的就绪记录**　交付前复核覆盖按需绑定的 B → `DataSourceUnavailableError`（502）、零交付、会话全部关闭。
- **未参与计划的 B 失效不影响交付**　A 的单表请求读取后移除 B 的就绪记录 → 仍交付，B 零业务请求。

### 5. 启停说明与回归（任务 4.3 的本地部分）

- 独立启停说明已更新：[连接器文档 · VS-SDM-10](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-10参与模型按计划隔离)。
- 原生工具回归：`packages/mcp-server/tests/unit/test_local_http_*.py` → 94 passed。
- 撤回联邦装配（`federationModels` 省略）后的单表平价与多表拒绝沿用 06 的既有证据（`test_vs_sdm_06_federation.py::test_single_table_replay_matches_the_federation_off_stack`、`test_vs_sdm_06_failures.py` 的停用联邦用例），本次改动未触及单模型装配路径。

### 6. 单 SQL 基准对照与计划级故障（任务 4.1、4.2，受控环境）

按修订后规格"远端 JOIN 与分组"与"联合计算失败"场景在受控环境验收（合成关系沿 06 夹具：A 两条事项 M-0001/M-0002，B 两条材料同属 M-0001）。证据：`tests/unit/test_vs_sdm_10_federated_delivery.py::TestSingleSqlBaseline` 与 `TestFrozenParticipantRecheck::test_an_unsupported_function_terminates_the_whole_plan`。

- **独立基准方法**　基准不由字面值钉死：逐模型行集（`build_primary_rowset`、`build_companion_rowset`）在进程内独立计算 LEFT JOIN 语义，再与联邦交付逐行对照。INNER 取基准中右侧行非空的子集，LEFT 即完整基准（未匹配事项保留右侧行 NULL）。
- **INNER、LEFT 与两种计数一致**　INNER 两行、LEFT 三行与基准逐行相等；COUNT(*) 与 COUNT(右表非空键) 的分组对照中 M-0001 为 row_cnt=2、matched_cnt=2，M-0002 为 row_cnt=1、matched_cnt=0——两个聚合在空值侧分化，与独立基准相同。
- **一条 SQL、零分页、零会话**　三种对照的每次成功交付均恰有一次 SQL 提交，提交体单键 `sql` 且完整命名两侧参与模型；主模型与伴生模型的行集业务路径零请求，无自托管会话。
- **未支持函数整单终止**　服务对联合 SQL 返回 400（unsupported function）→ 502 `DataSourceUnavailableError`，响应无 `result` 且不含服务侧错误详情（脱敏）。两次提交（`SERVE_NL2SQL_MAX_SHOTS=2` 的纠错 shot 复提交同一完整计划）均为单键 `sql` 且命名两侧参与者——不拆分、无逐表取行、不重放为不同计划；行集业务路径零请求。
- **既有故障矩阵仍成立**　502、单侧撤权、超时与读取后撤回就绪记录的整单取消沿用第 4 节证据；401/403/502 服务故障在本套件继续覆盖，预算与批次不符的语义随 014 更新为交付上限截断与陈旧回显字段不采信。

### 7. 09 闭环后的真实对照（任务 4.3）

09 归档（提交 0ec1d4a）后重跑全部真实验收套件并逐字段比对证据：

- **单表结果与 09 一致**　真实 serve 闭环套件 9 passed（46.49s），`serve-delivery.json` 的 `deliveredRowCount=1`、`baselineRowCount=1`、`multisetMatch=true`、`columnCount=59` 与边界拒绝、撤回拒绝、审计结果均与 09 验收记录相同；`sql-acceptance.json` 的提交/读取计数、模型版本与校验和分歧记录一致。本次变更的全部代码改动未触及单模型真实路径。
- **联合计划在真实环境拒绝**　真实环境未开启联邦资格（无真实获准关系，未配置伴随模型）：联合计划按计划准入拒绝（第 2 节证据），撤回联邦装配后的单表平价与多表拒绝沿用第 5 节的 06 既有证据。
- **原生工具与相邻回归**　原生 MCP HTTP 套件 94 passed、2 skipped；相邻 SDM 受控回归全绿（见下节）。
- **严格校验**　`pnpm exec openspec validate vs-sdm-10-federation-isolation --strict` → 通过（见文末校验记录）。

## 回归与静态检查

- 新套件（2026-12-29）：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/test_vs_sdm_10_participant_isolation.py tests/unit/test_vs_sdm_10_federated_delivery.py -q` → 35 passed（投递套件 18 例，含 4.1/4.2 新增 4 例）。
- 相邻回归（2026-12-29）：`test_vs_sdm_06_federation / 06_failures / 07_integration / 07_runtime_contract / 08_path_proofs / 08_probe_recheck / 08_request_scopes / 11_backend_protocol / 11_compatibility / 11_plan_contract / 12_pushdown / 13_execution_routing` → 243 passed；`test_vs_sdm_03_binding_* / 04_* / 04a_* / 07_credentials / 07_query_pages / 07_sql_capability / 08_scope_resolution` → 201 passed；`test_vs_sdm_05_*` → 80 passed；09 真实闭环套件 9 passed（同日重跑，证据见第 7 节）。
- 契约更新：`BackendExecutionContext.schema_scope` 由入口时的凭据范围改为冻结计划的引用列（`test_vs_sdm_11_backend_protocol.py` 对应用例已更新断言）；空行集的注册结构随之只含计划引用的列。
- ruff（check + format）与 mypy（`--follow-imports=skip --ignore-missing-imports`，`federation.py`、`sql_serve.py`、`query_executor.py` 与相关测试）全部通过；提交经 pre-commit（ruff、ruff format、mypy）。
- `pnpm exec openspec validate vs-sdm-10-federation-isolation --strict` → 通过（见文末校验记录）。

## 未验证范围与跟踪位置

- **任务 3.1（真实关系与独立基准）**　未开始，本变更唯一开放任务。前置条件：真实已审核的等值关系（09 的受控环境后续业务动作：真实外键声明 + 数据管家批准）。S00017C、S00017G、S00017H 均无声明外键，禁止从空声明推断。跟踪位置：本记录、09 的 `upstream-feedback.md`。
- 以上之外的 4.1、4.2 已按修订后规格的"受控环境验收"口径收口（第 6 节），4.3 已以 09 归档后的重跑证据收口（第 7 节）；取得真实获准关系后按 3.1 补充真实对照，不重开 4.1/4.2。

## SDM-014 后的验收范围

前文保留原验证环境和历史结果。取页、会话或旧路由测试不计入[单入口验收](../vs-sdm-014-sdm-only-execution/design.md)。10 需在 09 通过后另验真实同源获准关联。 每个通过审核的计划仅一次 SQL、零模型分页、零自托管会话。独立基准单列，失败零部分交付。此处仅更新口径，未增加实测结论。

## 校验记录

- 2026-12-29：`pnpm exec openspec validate vs-sdm-10-federation-isolation --strict` → 通过（"同源关联整体下推 SDM"规格与 4.1–4.3 任务勾选后）。
