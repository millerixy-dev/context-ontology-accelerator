# VS-AUTH-01 本地授权验收报告

依据 [VS-AUTH-01 设计（已归档）](../../../../../openspec/changes/archive/2026-12-20-vs-auth-01-local-authorization/design.md) 与[本地授权设计第 6 节验收计划](../../core/coa-oss-local-authorization.md#6-验收计划) 的 A–F 组逐项验收。实施覆盖 24 项任务（6 组全部勾选）；每项结论标注证据来源：单测（`packages/mcp-server/tests/unit/`）、驱动（`scripts/vs-auth-01/run_group5.py` 产物 `/tmp/vs-auth01-g5/evidence.jsonl`，运行号 `g5-live-20261220`）。

## 1. 结论

**通过。** A–F 六组全部验证，16 组合判权与 POC 稳定结果一致，C07 双进程撤权在真实 ExtendDB + 真实 Fuseki + 两个真实 stdio 进程下首读均拒绝。阻断项为零。

- 回归：`mcp-server` 736 passed / 2 skipped；`libs/common` + `context-manager` 全量 22571 passed、31 failed（均为既有问题，见下）；VS01 发现与部署回归 25 passed；Ruff、ruff format、mypy（pre-commit 同参数）全部通过；`openspec validate vs-auth-01-local-authorization --strict` 通过。
- 31 个既有失败分布：`test_cedar_authorizer.py`（12）、`test_cypher_*`（23 合计去重）、`test_nl_to_sql_generator.py`（1）、`test_image_pyproject_contract.py`（1）。单独运行对应文件全部通过（如 `test_cedar_authorizer.py` 71 passed），仅跨文件组合时失败——是仓库既有的测试隔离问题；`test_image_pyproject_contract` 的 `[tool.uv.sources]` 重复在实施前基线提交 `e246c2e` 同样失败。与本次切片改动（`coa_mcp`、验证驱动）无关，本切片相关测试全量无失败。
- 全部验收命令只访问回环端口；ExtendDB、Fuseki 容器与卷按运行清单清理。

## 2. 分组结果

### A. 身份与授权数据 — 通过

- A01–A03（初始化幂等与已有数据不变）：`coa-auth init` 连续两次输出 `policies=7; grants=8`，策略摘要 `2e98b6591f55` 稳定（驱动 S0-init）；分页遍历授权无重复无遗漏（第 1 组单测 12 项 + 真实容器烟测）；重启后 7 策略 8 授权读回一致（第 1 组容器重启烟测）。
- A04–A06（授权合法性）：非法记录零写入（`default` 角色拒绝）、重复授权幂等、按完整主键撤销不影响其他来源（`test_local_auth_grants.py` 13 项）。
- A07–A08（禁用与移除）：主体禁用在授权读取前终止（`test_disabled_principal_fails_before_grant_read`）；移组/移除成员后下一次请求重新判权（`test_alice_david_interleaved_contexts` 与驱动 C07 后续拒绝）。

### B. 原生策略 — 通过

- B01–B07（八主体 × 两域 16 组合，真实 `cedarpy`）：进程内单测矩阵（`test_sixteen_combination_matrix_matches_poc`）与真实 ExtendDB `coa-auth check` 逐组合对照（第 3 组真实烟测）均与 [VS-POC-01 稳定结果](../../related/local-engine-backend/vs-poc-01-compatibility-report.md) 一致：admin/eve 双域允许；alice 仅 retail；bob 仅 retail；carol/david/frank 均拒绝（carol、frank 空授权路径，david 仅 logistics）；multi 仅 retail（logistics 有 `data-analyst` 但 `viewOntology` 被 Cedar 拒绝）。
- B08（组授权）：bob 经 `Group::retail-stewards` 放行，`resource_roles=[{role: data-steward, resourceUID: <retail UUID>}]`。
- B09（无角色主体）：frank 两域拒绝，`global_roles=[]` 且 `resource_roles=[]`。
- B10（策略缺失/损坏）：快照校验缺 policy、空正文、摘要错配、损坏文本均返回 `SERVICE_UNAVAILABLE` 而非放行（`test_local_auth_policy.py`）；真实容器把 `default` 策略改成非法 Cedar 后 `coa-auth check` 返回 `SERVICE_UNAVAILABLE`（第 3 组真实烟测）。
- 附加：`data-analyst` 允许 `query` 且拒绝 `viewOntology`（`test_carol_query_allowed_but_view_ontology_denied`）；eve 的 `manageOntology` 在 ACTIVE 域拒绝；请求参数无法选择身份（启动绑定 + 逐请求读取受信配置）。

### C. Namespace 隔离 — 通过

| 编号 | 结果 | 证据 |
|---|---|---|
| C01 | 通过：bob retail 会话读到版本 A、4 类 | 驱动 S1-retail-allowed（真实 Fuseki HTTP 200，延迟 122ms） |
| C02 | 通过：bob 绑定物流实例请求物流 → `NAMESPACE_UNAVAILABLE` | 驱动 S2-bob-logistics-denied |
| C03 | 通过：内部域键 → `INVALID_REQUEST`；另一合法 UUID → `NAMESPACE_UNAVAILABLE`；均零图读取 | `test_domain_key_and_foreign_uuid_rejected_without_graph_read` |
| C04 | 通过：multi 只可发现 steward 域；david 只可发现 logistics | 单测矩阵 + `test_alice_david_interleaved_contexts` |
| C05 | 通过：相同类 IRI 只返回本域属性——零售 Order `[amount, hasLine, orderId]` / Customer `[placed, tier]`；物流 Order `[hasConsignment, route, shipmentId]` / Customer `[region]` | 驱动 S1-retail-allowed + S1-logistics-allowed（真实 Fuseki）+ 单测 `test_same_iri_returns_only_domain_properties` |
| C06 | 通过：缺图整次拒绝无部分结果（响应不含 `SalesOrder`）；外域图共存于同一数据集时不混入 | 单测 `test_missing_graph_fails_closed_without_partial_results` + C05 双域共存数据 |
| C07 | 通过：见第 3 节 | 驱动 S3-c07-* + 单测 `test_c07_dual_process_revocation`、`test_stale_index_skips_deleted_candidate` |
| C08 | 通过：拒绝时适配器/传输层调用为零，响应不含类、属性、版本、端点 | `test_denied_decision_no_graph_read`、`test_error_response_has_no_restricted_content`、双域单测读取计数 |

补充：给 Alice 授予 logistics `data-analyst` 后 `viewOntology` 仍拒绝且角色确实进入 Cedar（`resource_roles=[{role: data-analyst, resourceUID: <logistics UUID>}]`，探针 0 次，base_reads=2）——驱动 S2-alice-analyst-cedar-denial。

### D. 业务回归 — 通过

- D01–D03（S2 五类、订单属性与跨图关系）：VS01 发现回归 `test_vs01_discovery.py` 4 项通过；`test_local_deploy.py` 21 项通过（清单装载与图校验）。
- D04–D05（A/B 发现切换）：`test_discovery_pins_release_and_rejects_wrong_namespace` 通过——仅发布 A 时版本 A；切换 B 后出现 `ex:Return`。
- D06（Neo4j 离线发现）：VS01 既有用例覆盖离线路径，全部通过。
- D07（离线入口与原生拒绝）：共用发现库提取后 VS01 回归保持通过（`packages/ontology-engine/tests/unit/test_vs01_discovery.py` 4 passed）；受控入口对缺身份请求在授权读取前终止（`test_identity_failures_before_grant_read`）。

### E. 故障处理 — 通过

- 授权链故障（停服、缺授权表、缺索引、首页可放行但后续页中断、基表复核异常）→ 普通主体与管理员均 `SERVICE_UNAVAILABLE`，无部分角色进入求值（`test_local_auth_service.py` 故障注入）。
- 发现层故障：域未登记/未部署 → `NAMESPACE_UNAVAILABLE`（驱动 S4-undeployed）；图缺失/端点异常 → `SERVICE_UNAVAILABLE`；审计记录回写真实错误码而非遗留 `ALLOWED`（`test_discovery_error_is_audited_not_left_as_allow`）。
- 身份故障：配置损坏 → `SERVICE_UNAVAILABLE`，主体禁用 → `NAMESPACE_UNAVAILABLE`，均在授权读取前终止。
- 故障不切换免认证入口、不访问其他端点：受控入口仅 `describe_schema`（驱动 S2-tools），拒绝时零 Fuseki 读取（驱动日志与单测计数）。

### F. 真实端到端 — 通过

驱动 `scripts/vs-auth-01/run_group5.py`（真实 ExtendDB `fb4222ea…`、真实 Fuseki `f1ea0494…`、`coa-deploy.ttl` 装载后密封为 `coa-online.ttl` 只读、shiro 双身份、两个长驻 `authorized_stdio` MCP 进程），12 条脱敏证据：

| 场景 | 结果 |
|---|---|
| S0-init | 两表、7 策略、8 授权，摘要 `2e98b6591f55` |
| S1-graph-sets | 零售 3 图、物流 2 图（版本 A） |
| S2-tools | 仅 `describe_schema` |
| S1-retail-allowed | bob 经授权后真实读取：4 类、延迟 122ms |
| S1-logistics-allowed | david 物流读取：3 类，属性与零售完全隔离 |
| S2-bob-logistics-denied | `NAMESPACE_UNAVAILABLE`，零图读取 |
| S2-alice-analyst-cedar-denial | 角色进 Cedar 仍拒绝，探针 0 |
| S3-c07-overlap | 撤组授权后剩余直接授权继续放行 |
| S3-c07-first-decisions | 撤销最后授权后 A/B 首读均 `NAMESPACE_UNAVAILABLE` |
| S3-c07-stable | 收敛后仍拒绝 |
| S4-restore | 重新授权后首次请求即恢复 |
| S4-undeployed | 未部署域 `NAMESPACE_UNAVAILABLE` |

## 3. C07 双进程撤权与恢复（5.3 / 5.4 细节）

真实容器时序（两个长驻 stdio 进程 A/B，无等待、无清缓存、无预查）：

1. 建立重叠授权（组 + 直接），A、B 各自请求均允许（就绪）。
2. 撤销组授权 → A 立即请求仍允许（剩余直接授权生效）。
3. 撤销最后一条直接授权 → A、B 首次重试均拒绝；两进程均重新读取授权基表（单测断言 `base_reads>=1`）；LocalControl 与 Fuseki 新增读取为零。
4. 索引收敛后重试仍拒绝（陈旧候选被基表复核跳过：`skipped_deleted` 计数见单测）。
5. 重新授权（组）→ 新会话首次请求即允许。
6. 陈旧索引两种情况：索引残留已删条目（单测 `test_stale_index_skips_deleted_candidate`）与索引未返回新条目（`test_new_grant_becomes_visible_and_converges`，可见后 0.5s 预定时限内收敛放行）。

## 4. 读取计数与审计

- 拒绝路径：`resolve_grant` 复核读取授权基表（强一致），不触 LocalControl/Fuseki；stdio 审计写 stderr（JSON，含请求号/主体/动作/目标 UUID/决策码/探针次数），不含凭据、图内容或完整授权清单。
- 允许路径：探针恰收目标 UUID 一次；发现层失败（未部署等）审计码回写为实际错误码。
- 错误契约按设计第 5.3 节映射；`check` 诊断命令输出 `candidate_count/base_reads/skipped_deleted`。

## 5. 延期与移交范围

- HTTP MCP 多入口兼容性验收：移交 [VS-MCP-01 G 组](vs-mcp-01.md#g-http-mcp-兼容性验收)（本期仅 stdio）。
- 外部账号（IdP）绑定：按设计留给 VS-AUTH-02。
- Neo4j LPG 验证沿用 VS01 既有结论，本期未重复执行。
- 双域联调使用精简本体夹具（零售 4 类/物流 3 类）；完整 S2 五类业务回归由 D 组 VS01 测试承载。

## 6. 证据与复现

```bash
# 双域真实联调（需要 ExtendDB/Fuseki 镜像，凭据经环境变量传入）
uv run python scripts/vs-auth-01/run_group5.py --output /tmp/vs-auth01-g5 --run-id <run-id>

# 单元与回归
PYTHONPATH="packages/mcp-server/src:packages/context-manager/src:packages/ontology-engine/src:libs/common/src:libs/model-runtime/src:packages/control-plane/src:packages/data-layer/src" \
  uv run pytest packages/mcp-server/tests/unit packages/ontology-engine/tests/unit/test_vs01_discovery.py -q
```

证据文件：`/tmp/vs-auth01-g5/evidence.jsonl`、`summary.json`。报告中不含凭据或完整授权数据；授权键以角色与作用域表述。
