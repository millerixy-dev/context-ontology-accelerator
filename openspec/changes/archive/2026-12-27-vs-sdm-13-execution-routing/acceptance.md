# Acceptance Record — vs-sdm-13-execution-routing

## 验收范围

按 tasks.md 逐项验收：配置矩阵（1.1）、启动绑定（1.2）、双配置路由矩阵与失败隔离（2.1）、迁移/重启/移除回归（2.2）。规格增量 `部署级固定执行后端` 的五个场景全部覆盖。

## 实施结果

### 1. 部署配置

- **1.1 配置矩阵**　`load_sql_serve_config` 收口 `executionBackend` 的全部取值：
  - 省略 → 默认 `sdm`，且必须给出 `sqlQueryPath`（配对校验在加载处，先于任何上游读取）。
  - 显式 `"sdm"`、带空白的 `" sdm "` → 与缺省等价。
  - 显式 `"datafusion"` → 不要求 `sqlQueryPath`；但 `sqlQueryPath` 一旦给出仍校验其形态。
  - 显式 `null`、空串、纯空白、非字符串（整数/布尔/数组/对象）、未知名称、大小写变体（`SDM`/`DataFusion`）→ `SqlServeConfigError`，报告字段名，零上游调用。
  - 证据：`tests/unit/test_vs_sdm_13_execution_routing.py::TestExecutionBackendConfig`（7 个用例含 10 组参数化非法值）。
  - 配置示例与升级说明：`docs/architecture/coa-sdm-self-hosted-connector.md`（EP13 表格 + 升级段落）、`design.md` Migration Plan（`{"executionBackend": "datafusion"}` 片段）。文档锚点已对齐当前行号（L882/L883/L1078/L410）。
- **1.2 启动绑定**　`build_sql_serve_runtime` 解析一次配置并注入恰好一个 `backend_factory`：
  - 显式 `sdm` 装配 → `factory()` 产出 `SdmPushdownEngine`。
  - 显式 `datafusion` 装配 → `factory()` 产出 `DataFusionEngine`，且未选的 sdm 不要求 `sqlQueryPath`（未选后端缺专用配置不影响启动）。
  - 证据：`TestStartupBackendBinding`（2 用例，真实工厂 + moto 准入）。

### 2. 验收与回退

- **2.1 双配置路由矩阵**（真实 `build_sql_serve_runtime` + moto 准入 + 回环夹具，同一批 `build_rowset(2)` 数据）：
  - 默认部署（省略 executionBackend）：单表与获准 JOIN（`JOIN_INNER_SQL`，`materials_id` 外键声明）各只提交一次整体 SQL；提交参与者回显 `{item_material_requirement v3 / S00018M v1, snapshot batch-2026-12-26}`；伴侣关系按发布码 `S00018M` 重命名；模型行集 API（主/伴侣 query 路径）读取数为零。
  - 显式 DataFusion 部署：单表只读发布行集（1 次分页读取，零 POST）；JOIN 同时读主/伴侣行集并保留重数（M-0001 两行），零 SQL 提交。
  - 失败隔离：SQL 服务 401/403/502、参与者版本漂移（v2）→ 受控 `DataSourceUnavailableError`，不交付部分结果，行集 API 读取数为零；编排器既有重试（max_shots=2）重投同一整体计划，不切换实现。语句不被所选实现支持（MD5）→ 冻结前拒绝（`AccessDeniedError`），零提交零行集读取。客户端在 `options.executionBackend` 指定引擎 → `ValidationError`，零调用。撤权（主体范围证据移除）→ 执行前拒绝，零提交。
  - 证据：`TestDefaultRouting`（7 用例）、`TestExplicitDataFusionRouting`（2 用例）。
- **2.2 迁移/重启/移除**：
  - 存量分页部署迁移：07 三个套件的装配用例已按升级说明显式配置 `executionBackend="datafusion"`，迁移后全绿。
  - 配置切换重启：同一信任文件下先 datafusion 后 sdm 两次构建，各自绑定对应工厂，运行中实例不受新配置影响；重启为 sdm 但缺 `sqlQueryPath` → 启动失败，运行中实例不受影响，零上游调用。
  - 移除扩展：连接器注册表缺失 → 启动失败（`RegistryConfigError`），零上游调用；原生启动、MCP 动作与其他源不依赖 SDM 装配，由全量 `tests/unit` 回归证明（见下）。
  - 证据：`TestSwitchAndRestart`（2 用例）、`TestNoPathAssembly`（1 用例）、全量回归。

## 回归与静态检查

- `COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q -k vs_sdm`：全绿（见下方记录）。
- 全量 `COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q`：原生套件与 SDM 套件共行为基线不变（移除扩展后原生启动、MCP、权限、其他源不受影响的证据）。
- ruff（check + format）：改动文件全部通过。
- mypy（`--follow-imports=skip --ignore-missing-imports`）：源文件与测试文件均无问题。

## 未验证范围

- 正式 SDM SQL 服务的真实契约仍属 SDM-09/10；本切片只锁定装配与路由语义（与 EP12 相同的记录型 envelope 单测夹具）。
- `timeout`（请求超时导致的后端隔离）在夹具层面由 EP12 执行器超时语义覆盖；serve 级未复现真实时钟超时。

## 交付

向 SDM-09 交付默认 SDM 部署（省略 `executionBackend` + `sqlQueryPath`）。
