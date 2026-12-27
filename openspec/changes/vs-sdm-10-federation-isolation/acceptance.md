# Acceptance Record — vs-sdm-10-federation-isolation（进行中）

## 验收范围

本记录覆盖本地可交付范围：任务 1.1、1.2（参与模型按计划隔离与计划准入矩阵）、2.1、2.2（逐模型独立授权、联合计算与冻结参与集合的复核）以及 4.3 中不依赖真实关系的部分（独立启停说明、原生工具回归、严格校验）。任务 3.1、4.1、4.2 与 4.3 的真实对照部分受[前置条件](../vs-sdm-09-real-model-acceptance/acceptance.md)阻塞：09 的真实查询闭环未开启（上游查询响应缺快照版本与校验值），且 S00017C、S00017G、S00017H 均为零声明外键，没有真实获准关系。按规格"没有关联证据"场景，不从 S00017H 的空声明或同名列推断关联，合成关系只用于本地机制验收，不视为真实 JOIN 验收。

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

## 回归与静态检查

- 新套件：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit/test_vs_sdm_10_participant_isolation.py tests/unit/test_vs_sdm_10_federated_delivery.py -q` → 26 passed。
- 相邻回归（2026-12-27）：`test_vs_sdm_06_federation / 06_failures / 07_integration / 07_runtime_contract / 08_path_proofs / 08_probe_recheck / 08_request_scopes / 09_real_acceptance / 11_backend_protocol / 11_compatibility / 11_datafusion_backend / 11_plan_contract / 12_pushdown / 13_execution_routing` → 264 passed；`test_vs_sdm_03_binding_* / 04_* / 04a_* / 05_* / 07_credentials / 07_query_pages / 07_sql_capability / 08_scope_resolution` → 261 passed。
- 契约更新：`BackendExecutionContext.schema_scope` 由入口时的凭据范围改为冻结计划的引用列（`test_vs_sdm_11_backend_protocol.py` 对应用例已更新断言）；空行集的注册结构随之只含计划引用的列。
- ruff（check + format）与 mypy（`--follow-imports=skip --ignore-missing-imports`，`federation.py`、`sql_serve.py`、`query_executor.py` 与相关测试）全部通过；提交经 pre-commit（ruff、ruff format、mypy）。
- `pnpm exec openspec validate vs-sdm-10-federation-isolation --strict` → 通过（见文末校验记录）。

## 未验证范围与跟踪位置

- **任务 3.1（真实关系与独立基准）**　未开始。前置条件：09 的真实查询闭环开启，且存在真实已审核的等值关系。S00017C、S00017G、S00017H 均无声明外键，禁止从空声明推断。跟踪位置：本记录、09 的 `upstream-feedback.md`。
- **任务 4.1（正式 SQL 服务关联与分组）**　未开始，依赖 3.1 的真实关系；本地以 13 的推送回放与 06 的合成会话验证机制，不替代真实验收。
- **任务 4.2（独立 datafusion 配置的获准补充场景）**　未开始，依赖 3.1 的真实放行；远端 502、缺函数、单侧撤权与"不调用另一后端"的本地机制证据见 13（路由）与本次 2.2 的故障矩阵。
- **任务 4.3 的真实对照部分**　"单表结果与 09 一致"的真实验收随 09 的闭环 serve 一起延期；本地平价证据见上文第 5 节。
- 以上任务保持未勾选，取得真实获准关系后继续。
