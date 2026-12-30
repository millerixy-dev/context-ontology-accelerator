# 验收记录：SDM 正式 SQL API 单入口执行（vs-sdm-014-sdm-only-execution）

- 日期：2026-12-28
- 分支：`dev/v0.4.0`（主工作树，领先远端 7 个提交，基线含 SDM-13 归档）
- 提交与 tag：组1、组2（`cdda45f` `feat(vs-sdm-014): 1.1-3.2 统一 SDM 正式 SQL API 执行并移除进程内计算`，tag `vs-sdm-014-group1-2026-12-28`、`vs-sdm-014-group2-2026-12-28`——1.1–2.2 的执行入口统一与 3.1–3.2 的夹具改写互为同一可构建单元，拆分会产生无法独立通过单测的中间提交）；组3（任务 3.3 勾选与本记录）
- 证据边界：本机离线契约演练与单测复测，全程未触达真实 SDM 服务。旧配置拒绝、撤权、排空、切换、恢复单入口或保持关闭的语义由配置与装配单元测试固定；真实 SQL 服务的端到端放行按任务 3.3 约定交由 09（单模型）与 10（联邦）分别真实验收。

## 切换演练（任务 3.3，离线）

- **旧配置拒绝**（[test_vs_sdm_13_execution_routing.py](../../../../tests/unit/test_vs_sdm_13_execution_routing.py)）：
  - `test_the_retired_datafusion_name_refuses_with_a_migration_pointer`：旧部署 `executionBackend: datafusion` 在配置加载即 `SqlServeConfigError`，错误携带 vs-sdm-014 迁移说明指针。
  - `test_a_retired_datafusion_assembly_never_starts_and_never_reaches_upstream`：旧装配不启动、不触上游——DataFusion 依赖已从依赖清单移除，旧值无任何代码路径可达。
  - `test_an_invalid_backend_value_refuses_the_load`：null、空串、非字符串、未知值全部拒绝；省略与显式 `sdm`（含空白填充）是仅有的两种可接受写法。
  - `test_a_missing_sql_path_refuses_the_load`、`test_a_console_trial_or_rowset_sql_path_refuses_the_load`：`sqlQueryPath` 必填，控制台试算路径与模型行集路径形态均拒绝。
- **单入口**：`test_the_explicit_sdm_assembly_binds_one_pushdown_factory`——装配恰好绑定一个下推后端工厂；`test_a_failed_submission_never_falls_back_to_the_rowset_api`——提交失败不回退行集 API；`test_a_client_cannot_rewrite_the_backend`——客户端无法改写后端。
- **撤权**：
  - 探针（[test_vs_sdm_12_pushdown.py](../../../../tests/unit/test_vs_sdm_12_pushdown.py)）：`test_a_withdrawn_probe_terminates_before_any_submission`——before-first-read 撤权零提交；`test_a_probe_withdrawn_after_the_submission_delivers_nothing`——before-delivery 撤权终止（`revoked` → 403 `AccessDeniedError`），零部分交付。
  - 授权复核（[test_vs_sdm_08_probe_recheck.py](../../../../tests/unit/test_vs_sdm_08_probe_recheck.py)）：批准后撤权在首次读取前拒绝、提交中收窄停止交付、版本与凭据切换拒绝、逐参与方独立固定。
  - 路由：`test_a_withdrawn_grant_refuses_before_any_submission`——撤权在任何提交前拒绝。
- **排空与切换**：配置切换仅在重启后生效，运行中实例继续按旧配置服务（排空语义）；`test_a_restarted_assembly_binds_the_pushdown_backend_under_both_accepted_spellings`——重启后省略与 `sdm` 两种写法均绑定唯一下推工厂。
- **恢复单入口或保持关闭**：`test_a_restart_to_an_invalid_config_refuses_and_keeps_the_running_instance`——重启到无效配置拒绝且保持运行实例；DataFusion 路径已删除、无旧引擎可回退，失败只能恢复到已验证的单入口版本或保持关闭（与[迁移计划](design.md#migration-plan)一致）。
- **干净安装模板**：[sql-serve.example.json](../../../../deploy/shared/sdm-connector/sql-serve.example.json) 为 014 兼容模板（无 `executionBackend`、`sqlQueryPath` 占位）；现场升级步骤见[部署迁移说明](../../../../deploy/shared/sdm-connector/README.md#sdm-only-migration)。

## 依赖与进程内计算移除

- `pyproject.toml`/`uv.lock`：datafusion==56.0.0 与 pyarrow==23.0.1 已移除，锁文件零引用；工作区清单无其他 datafusion/pyarrow 消费者；`.venv` 中两模块不可导入，全仓源码与测试无导入残留（`sql_engine.py`、`test_vs_sdm_04_sql_engine.py`、`test_vs_sdm_11_datafusion_backend.py` 已删除）。
- 本机依赖事故如实记录：组1/组2 提交后的复测期间发现默认组 `uv sync` 会清除未随默认组安装的可选 extras——coa-serve `lpg-cypher`（neo4j==6.4.1）被移除，导致 coa_serve 套件 22 例 `executor.driver_unavailable`/策略不可用失败。该失败与本变更代码无关（本变更未改 `coa_serve` 与原生包）；已用 `uv sync --all-packages --all-extras --frozen` 恢复全部 extras 并复跑确认（见下节）。

## 单元回归（复测）

- 切片套件全集（`tests/unit/test_vs_sdm_*.py`，04 至 13 改写后的 13 套件与夹具）：**743 passed**，20 warnings，无失败（约 280s）。
- 原生 MCP（[packages/mcp-server/tests/unit](../../../../packages/mcp-server/tests/unit)）：**1100 passed, 2 skipped**。
- 原生 Serve 启动与编排（[packages/context-manager/tests/unit](../../../../packages/context-manager/tests/unit)，含 [test_main.py](../../../../packages/context-manager/tests/unit/test_main.py) 原生启动与装配布局）：恢复 extras 后全量复跑 **18811 passed, 2 skipped, 1 xfailed**（约 518s；首次运行 18789 passed 且 22 例失败均为上述依赖事故）。
- Scan/Model/非目标源（[packages/sources/tests/unit](../../../../packages/sources/tests/unit) 与 [libs/model-runtime/tests/unit](../../../../libs/model-runtime/tests/unit)）：**3680 passed, 1 skipped**。
- 静态检查：`ruff check`、`ruff format`（连接器与全部切片测试）、`mypy --follow-imports=skip --ignore-missing-imports`（连接器 29 个源文件）通过。
- 严格校验：`pnpm exec openspec validate vs-sdm-014-sdm-only-execution --strict` 通过。

## 未验证范围与后续

- 真实 SDM SQL 服务端到端（正式路径连通、生产认证、真实数据对账）未验证——交由 [VS-SDM-09](../2026-12-29-vs-sdm-09-real-model-acceptance/proposal.md) 验收 S00017G 明细、计数与分组对独立基准，[VS-SDM-10](../../vs-sdm-10-federation-isolation/proposal.md) 验收获准同源 JOIN 与隔离。
- 真实环境的旧部署现场升级演练（含排空在途请求）未执行；本机演练覆盖配置加载、装配绑定、重启语义与失败关闭的契约级验证，现场步骤按部署迁移说明执行。
