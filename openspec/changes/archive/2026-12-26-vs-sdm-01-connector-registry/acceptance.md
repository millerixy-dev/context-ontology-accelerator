# 验收记录：vs-sdm-01-connector-registry

## 实施范围回顾

- `deploy/shared/sdm-connector/sdm_connector/registry.py`：受信注册表——namespace、逻辑 ARN、database、模型与表范围绑定，凭据仅存引用；启动时一次性完整校验，任一缺陷整体拒绝。
- `deploy/shared/sdm-connector/sdm_connector/guard.py`：`BindingGuard` 在原生鉴权之后、原处理器之前检查连接器写操作（创建、元数据更新）；非 SDM 源一律拒绝。
- `deploy/shared/sdm-connector/sdm_connector/routes.py`：`SdmSourceRoutes` 经 `SourceRoutes._load_handler` 私有接缝为全部 sources 模板包裹守卫；发现未包裹处理器即启动失败。未修改任何原生文件。
- `deploy/shared/sdm-connector/sdm_connector/management_endpoint.py`：ListTags 与 Athena Get/Create/DeleteDataCatalog 兼容端点；归属索引要求目录名派生自受信源行；删除从不查注册表。
- `deploy/shared/sdm-connector/sdm_connector/entry.py`：独立入口；`AWS_ENDPOINT_URL_LAMBDA` / `AWS_ENDPOINT_URL_ATHENA` 缺失即拒绝启动，扫描任务落在 `SOURCE_SCAN_JOBS_TABLE` 隔离表。
- `deploy/shared/sdm-connector/README.md`：启停顺序、环境变量清单、补偿步骤、信任边界与证据留存口径（任务 2.3 的文档部分）。
- 单测：`tests/unit/test_vs_sdm_01_connector_registry.py`、`test_vs_sdm_01_management_endpoint.py`、`test_vs_sdm_01_registration_flow.py`。

## 验证结果（2026-12-26）

| 项目 | 命令 | 结果 |
|---|---|---|
| OpenSpec 严格校验 | `mise exec -- pnpm exec openspec validate vs-sdm-01-connector-registry --strict` | valid |
| 注册表/守卫/接线单测 | `uv run pytest tests/unit/test_vs_sdm_01_connector_registry.py -q` | 34 passed |
| 管理端点线缆单测 | `uv run pytest tests/unit/test_vs_sdm_01_management_endpoint.py -q` | 15 passed |
| 原生创建/更新/删除流程单测 | `uv run pytest tests/unit/test_vs_sdm_01_registration_flow.py -q` | 8 passed |
| 原生回归子集 | `uv run pytest packages/sources/tests/unit/api/test_custom_connector_binding.py packages/sources/tests/unit/api/test_database_routes.py packages/sources/tests/unit/api/test_create_source_idempotency.py packages/sources/tests/unit/api/test_jdbc_secret_destination_binding.py packages/sources/tests/unit/database/test_custom_connector.py packages/sources/tests/unit/database/test_connector_binding.py packages/sources/tests/unit/database/test_athena_catalog.py packages/sources/tests/unit/database/test_jdbc_connector.py tests/unit/test_bind_custom_connectors.py -q` | 639 passed |
| 静态检查 | `ruff check` / `ruff format --check` / pre-commit mypy（新增文件） | 全部通过 |

## 禁止 AWS 出网环境的证据留存口径

全部验收在本机执行，无 AWS 出网：

- 原生流程（创建、更新、删除）的 AWS 后端为 moto 进程内模拟，`MOTO_ACCOUNT_ID` 与受信 ARN 对齐，全程无出网请求；
- 管理端点线缆测试以真实 boto3 客户端指向 `127.0.0.1` 回环，验证 rest-json 标签与 Athena JSON 1.1 协议，无 moto 介入；
- 管理调用与绑定证据以三个测试文件为可复现载体（每个绑定决策下表逐项对应），调用日志经结构化输出脱敏（不含 ARN 账号与凭据）。

## 逐场景证据

### specs/self-hosted-connector-registry · 原生接口登记与隔离

| 场景 | 证据 |
|---|---|
| 授权创建 | `test_create_registers_source_and_scan_job`：202 + sourceId 回读、派生目录唯一、`queryable=false`、扫描任务落隔离表；moto 模拟后端，未触达 AWS 或 SDM 业务行 |
| 未知或跨域绑定 | `test_resolve_refusals_carry_reasons` / `test_guard_refuses_sd_creates_before_native`：未登记 ARN、namespace 不匹配、库名越界、表过滤越界均在原生前 403；`test_registry_rejects_defective_entries`：注册表缺陷启动即拒；`test_no_credential_refs_in_response_or_stored_state`：响应与存储无凭据引用 |
| 只登记元数据访问 | `test_guard_checks_metadata_update`：外部输入携带未受信 ARN、ARN+越界过滤、富化开关均被拒，外部输入不能改变受信绑定；`queryCredentialRef` 缺省的绑定可加载（仅发现不可查询由 02 复核） |

### specs/self-hosted-connector-registry · 生命周期受控

| 场景 | 证据 |
|---|---|
| 中断后重试 | `test_same_client_token_replay_converges`：重放收敛且 `X-Idempotent-Replay`，仅一个来源与目录；`test_conflicting_catalog_rolls_back_source_only`：登记冲突仅补偿本次资源，外部目录原样保留，同 token 重试放行 |
| 撤权与删除 | `test_delete_never_consults_the_registry`：绑定撤销后删除仍可用；`test_delete_frees_own_source_and_leaves_other_namespace_intact`：删除仅释放本源目录/源行/扫描任务/归属声明，其他命名空间不受影响；撤权后的新登记与更新拒绝由 `test_resolve_refusals_carry_reasons`（unknown-connector）覆盖 |
| 关闭装配 | 原生回归子集 639 passed（未启用装配的 CUSTOM_CONNECTOR 与 JDBC 流程）；`test_entry_refuses_startup_without_compat_endpoints`：端点缺失拒绝启动，自托管 SDK 客户端永不解析 AWS 默认端点 |

## 未验证范围与延期项

- **重扫时的绑定复核**：design.md「交给后续切片的绑定」明确由 02（扫描接管）在重扫与激活时复核受信源记录；01 通过扫描任务表隔离与无 worker 保证重扫不外发。跟踪位置：`openspec/changes/vs-sdm-02-model-discovery/tasks.md`。
- **正式整机禁出网演练**：本记录的 moto/回环证据覆盖行为正确性；按 README 启停顺序在真实本机栈上的端到端演练属浏览器验收阶段，随 SDM-02 联调执行。
