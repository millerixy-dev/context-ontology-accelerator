# vs-jdbc-source-local 验收记录

2026-12-25，本机回环端到端验收，基线 `dev/v0.4.0`（分组提交与 tag `vsjdbc-group1-2026-12-25` … `vsjdbc-group6-2026-12-25`）。原生 COA 源码、Smithy 契约、Cedar 策略与默认启动路径零改动；全部扩展位于 `deploy/macos/vs-onto-engine-local/` 与 `scripts/vs-onto-engine-local.sh`。运行环境：Keycloak `coa-local-test`、ExtendDB `:18080`、SeaweedFS `:8333`、Fuseki `:3035`、OpenSearch `:9200`、`jdbc-postgres` `:15432`（`pc_insurance` 子集 5 表）、原生 Engine `:8001`、控制台 vite `:5173`。

## 任务与证据对应

| 任务 | 验证方式 | 结果 | 证据 / 说明 |
| --- | --- | --- | --- |
| 1.1 | `sources-ddb-cases` | PASS | `~/.coa-vs-onto-engine-local/evidence/sources-ddb-cases.jsonl`（25/25 `ok=true`）；ExtendDB 兼容说明见 [README](../../../../deploy/macos/vs-onto-engine-local/README.md) |
| 1.2 | `up --vector` + `status` | PASS | `jdbc-postgres` 仅绑定回环 `:15432`，首次启动执行 `pc_insurance` DDL 与样例数据，原生驱动可连 |
| 1.3 | `jdbc-credentials` | PASS | 生成模式 600 的 `deploy/macos/vs-onto-engine-local/jdbc-credentials.json`（已忽略），示例 `jdbc-credentials.example.json` 可解析，凭据带 `coa:namespace` 绑定标签 |
| 2.1 | 单测 `test_vs_onto_engine_local_secrets_endpoint.py` | PASS | 解析、缺失凭据、标签过滤与日志脱敏 |
| 2.2 | `secrets-cases` | PASS | `secrets-binding-cases.jsonl`（11/11 `pass=true`）；入口与扫描进程经 `AWS_ENDPOINT_URL_SECRETS_MANAGER`/`_STS` 指向 `:8339` |
| 2.3 | 创建请求对未绑定凭据拒绝 | PASS | STS 兼容响应固定账号 `000000000000`，未绑定凭据返回 400 而非 503；已记入 README 已知降级项 |
| 3.1 | `sources-cases` 路由组矩阵 | PASS | `SOURCES_ROUTES` 关闭 403 / 开启 202，两个路由组同时与单独启用各自可用 |
| 3.2 | 浏览器创建 JDBC 数据源 | PASS | `nni-admin` 与 `onto-steward` 流程均返回 202，`ListSources` 读回一致 |
| 3.3 | `sources-cases` 无授权访问 | PASS | 无 `manageSource` 权限账号的创建/重扫/删除均 403，无凭据解析或数据库连接 |
| 4.1 | 单测 `test_vs_onto_engine_local_scan_worker.py` | PASS | 事件构造、任务筛选与原子认领 |
| 4.2 | 扫描推进到待评审 | PASS | `GetSource` 显示 `PENDING_REVIEW`、已发现表数 5 与实际一致，无富化调用 |
| 4.3 | `sources-cases` 过滤/系统 schema/失败 | PASS | 只记录匹配表；`pg_catalog`/`information_schema` 排除；错密码与不可达主机使扫描标记失败 |
| 4.4 | 单测 `test_vs_onto_engine_local_datazone_endpoint.py` | PASS | 资产读写往返、表单形态、搜索分页与项目操作，资产持久到 ExtendDB 专表 |
| 5.1 | `sources-cases` 表评审与持久化 | PASS | 已批准表数随评审更新、重启入口保持一致、跨域读取拒绝 |
| 5.2 | 单测 `test_vs_onto_engine_local_data_catalog.py` | PASS | 表筛选、列与键映射、空目录与数据源缺失 |
| 5.3 | `curl /api/v1/catalogs/{sourceId}` | PASS | 返回已批准表；撤销评审后下一次读取不含该表；引擎经 `DATA_CATALOG_URL` 接入 |
| **6.1** | `verify_ui_jdbc_source.py` | PASS | 见下「浏览器端到端」 |
| **6.2** | `case_e2e.py close-extension` | PASS | `e2e-close-extension.jsonl` 6/6 `pass=true`（关闭与重新启用两阶段，见下） |
| **6.3** | 按 README 从零启动 + 6.1 脚本 | PASS | 修正 `up --vector` 的 `--profile` 参数位置后全链从零启动，6.1 全项通过 |
| **6.4** | `openspec validate --strict`、单测、静态检查 | PASS | 见下「校验与检查」 |

`sources-api-cases.jsonl` 最近一轮 30/30 通过（文件为追加式，含此前排障轮次记录）。

## 6.1 浏览器端到端（`verify_ui_jdbc_source.py`）

证据目录 `~/.coa-vs-onto-engine-local/evidence/browser/`，清单 `verify-ui-jdbc-source.json`（`passed: true`），截图 `v61-01-form.png`、`v61-02-review.png`、`v61-03-selected.png`、`v61-04-approved.png`、`v61-05-induction-modal.png`、`v61-06-proposal.png`。

- `onto-steward` 经 Keycloak 表单登录，在原生向导创建 JDBC 数据源（202），扫描工作进程发现 5 张表并推进到 `PENDING_REVIEW`，在源详情页逐表勾选并批准（`tablesApproved=5`）。
- 提案 `db97fa0b-…`（从零启动复验为 `421a41a4-…`）的 `datasource_ids` 恰为新建数据源 UUID，`tables_processed=5`、`novel_tables_count=5`，`owl:Class` 标签与已批准表一一对应：`Claim`、`Claim_Amount`、`Policy`、`Policy_Amount`、`Premium`；未读取 `-mock` 内置夹具（12 表集合），提案页可见对应类。
- **边界记录**：表级评审不会把数据源状态推进到 `APPROVED`，原生归纳弹窗的数据源选择器只列出 `APPROVED`/`COMPLETED` 源，故脚本先打开弹窗并记录该边界（`inductionModalListedSource: false`），再以同一登录会话发出原生按钮所用的 `POST /namespaces/{id}/induce` 请求，经原生授权器与原生引擎完成归纳。关闭扩展与真实目录读取由 6.2 覆盖。
- 工作进程认领任务（`claimedBy`/`claimedAt`）与端点无孤儿进程：脚本用独立进程组启停其自建的入口、目录与扫描进程。

## 6.2 关闭扩展（`case_e2e.py close-extension`）

关闭阶段（`SOURCES_ROUTES=0`、无目录端点与扫描工作进程）：`X01` Namespace 读取 200、`X02` 数据源 POST 403 Missing Authentication Token、`X03` `-mock` 归纳完成、`X04` 真实数据源归纳因目录不可达失败（无认证绕过或空目录放行）。重新启用后：`X05` 数据源与表评审记录读回且与 `tablesApproved` 一致、`X06` 目录返回的表恰为已批准表。6/6 通过，在引擎原生默认目录地址（`:8003`）与 `VS_ONTO_ENGINE_DATA_CATALOG=1`（`:8341`）两种配置下均复验通过。

## 校验与检查

- `pnpm exec openspec validate vs-jdbc-source-local --strict` → `Change 'vs-jdbc-source-local' is valid`
- `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_*.py -q` → **44 passed**
- `uv run --no-sync ruff check` 与 `ruff format --check`（`deploy/macos/vs-onto-engine-local`、`scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py`、`scripts/vs-onto-engine-local/case_e2e.py`、受影响单测）→ 全部通过
- `bash -n scripts/vs-onto-engine-local.sh`、`git diff --check` → 无错误

## 未验证范围与例外依据

- **AI 元数据富化（Bedrock）**：仅支持 `metadataEnrichmentEnabled=false`；开启时按原生失败链落 `SCAN_FAILED`/`FAILED`，不发起富化调用。
- **JDBC 数据源查询**：不实现通过 JDBC 数据源的 Tier 2 查询与 Athena 联邦查询，`queryable` 保持 `false`。
- **其他引擎与连接器**：MySQL、Redshift、Oracle、SQL Server、Snowflake 沿用原生方言但未搭建验收环境；Glue / Databricks / Custom connector / SPARQL / Documents 数据源与 SQS、Step Functions、ECS 流水线不在范围。
- **归纳弹窗选择边界**：如上所述，源保持 `PENDING_REVIEW` 时原生弹窗不列出该源，6.1 以同会话同接口发出归纳请求；该语义属于原生选择器，未改动原生代码。
- **STS 固定账号**：见 README 已知降级项；凭据文件与真实密码不进入版本控制、日志或回复。
