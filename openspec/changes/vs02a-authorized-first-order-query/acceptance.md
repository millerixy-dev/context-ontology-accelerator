# VS02A 验收记录

按 [tasks.md](tasks.md) 分组记录实施与验收证据。分组提交与 tag：`vs02a-group1-…`（A1）、`vs02a-group3-…`（A3）、`vs02a-group2-…`（A2）、`vs02a-group4a-…`（4.2/4.3/4.5）、`vs02a-group4b-…`（4.1/4.4）、`vs02a-group5-…`（本记录）。

## 受控测试范围（已验证）

全部为进程内受控测试（FakeDriver / 受控 ASGI / 注入身份桩），驱动行为用锁定版 `neo4j==6.4.1` 的契约替身断言（`work.timeout`、session 参数、探测语句顺序）。

- **A1（1.1/1.2/1.4）**　默认面仅 `describe_schema`；显式开启后 `query` 加入。参数门拒绝未声明参数、原始 Cypher、身份字段；Cedar `query` 判权与域限制在转发前；`LocalServeClient` 拒绝重定向、令牌只随本次请求。见 `packages/mcp-server/tests/unit/test_local_http_query.py`。
- **A2（2.1–2.3）**　UUID→retail/B/s2-neo4j；过期绑定、错误代次、Fuseki 声明缺失、未配置源均在读取订单前终止；规则缺失/未来生效/最新版本过期/文件损坏/主体图源不匹配均拒；最小 O001+两列范围经策略验证，越界金额与 O003 零读取。见 `packages/context-manager/tests/unit/test_local_serve_assembly.py`。
- **A3（3.1/3.2）**　QueryDecision 冻结规则快照；过滤键可读但订单键不可读→整读拒绝、执行器零调用；编译后实际列（含自动补入键）用同一决策复核；重复键在 maxResults=1 下 QUERY_INCOMPLETE；授权空集保留 EMPTY。见 `test_cypher_authorization.py`、`test_cypher_strategy.py`。
- **A4（4.1–4.5）**
  - 4.1 独立入口：`build_orchestrator` 装配唯一策略，Tier-1/Tier-3 依赖为延迟替身（显式路径触碰即抛错，测试断言 touches 为空）；`coa_serve/local_query_app.py` 独立验证令牌/身份/Cedar、重建可信 profile、payload 门在分派前、`timeoutMs`→单调 Deadline；版本不匹配与扩展关闭在模型读取前拒绝；`coa-local-query-serve` 启动模块注入共享身份与授权服务。见 `test_local_serve_assembly.py::TestOrchestratorAssembly`、`test_local_query_app.py`。
  - 4.2/4.3/4.5：BoundNeo4jExecutor 与 LocalCommunityExecutor 同契约；激活+独立查询双证明、测试证明拒绝、身份/角色/数据库探测；锁定驱动 `unit_of_work(timeout=…)`、无重试延长、取消与迟到结果丢弃；同步点换代旧请求零业务读取、新请求重规划、双域交错隔离。见 `test_cypher_bound_executor.py`、`test_cypher_verified_executor.py`。
  - 4.4 审计抽查（`test_local_serve_assembly.py::TestAuditSampling`）：成功记录 `executed` + 行数 + 全脱敏字段集；域内拒绝无任何执行记录（不虚构业务读取）；图源故障 `refused/stage=read/reason=executor.driver_unavailable` 且 `row_count=null`。部署、换代与回退步骤见 [deploy/vs02a/README.md](../../../deploy/vs02a/README.md)。

## 5.3 静态检查与开闭验证

- `uv run pytest packages/mcp-server/tests/unit -q`：**986 passed, 2 skipped**，1 个失败为既有环境相关用例（`test_local_http_endtoend.py::TestTransportRejections::test_host_mismatch_is_421_even_with_valid_token`，与本改动无关，stash 后复现同样失败）。
- `uv run --with neo4j==6.4.1 pytest packages/context-manager/tests/unit -q -k "local_serve or local_query_app or cypher"`：**348 passed, 1 skipped**。
- `ruff check` / `ruff format`：全部通过（提交钩子强制）。`mypy --follow-imports=skip --ignore-missing-imports`：6 个改动源文件无错误。
- `pnpm exec openspec validate vs02a-authorized-first-order-query --strict`：**valid**。
- 关闭扩展（`COA_LPG_CYPHER_ENABLED=0`）与版本不匹配：模型读取为零、无驱动导入（`driver_available` 检查先于凭据读取）；默认面保持仅发现（`test_default_surface_stays_discovery_only`）。

## 5.4 依赖与 OCP 审查

- `rg 'coa_mcp' packages/context-manager/src/coa_serve/` 为空：Serve 无反向 MCP 导入；包依赖方向保持 `coa-mcp → coa-serve` 单向。
- 共享身份/授权服务由启动模块 `coa_mcp/local_query_serve.py` 注入，Serve 通过 `coa_serve.local_query_app` 的小型准入错误契约（AuthenticationRequired/IdentityDenied/AdmissionUnavailable）对接，无 MCP 类型泄漏。
- 原生触碰点（均有默认值、向后兼容）：`models.py` `InvokeRequest.request_id`（alias `requestId`，默认空串）；`orchestrator.py` 显式 Cypher 路径（`_run_explicit_cypher`、`validate_serve_payload(by_alias=True)` 复核）为既有原生分派的受控扩展，未在原生处理器中加入本地模式或样例分支；`strategy.py` 的 `executor` 参数改为可选（仅工厂装配时），既有固定注入调用不受影响。
- 原生默认链回归：`StructuredQueryTier` 通用链与编排器既有测试全部通过，未改动。

## 5.5 设计视图核对

四类 UML 图与实现逐图核对，无需修正：

- **U1**　发现与查询独立授权、`«include»` 的准入/列校验/图读取均落在 `local_http/query.py` 与 Serve 端复查链。
- **C1/C2**　`LocalServeBootstrap`（工厂函数 `build_orchestrator` + `build_local_query_app` + `coa-local-query-serve`）、`LocalContextManagerClient`（= `LocalServeClient`，满足 `invoke` 协议）、`BoundNeo4jExecutor ..|> ReadOnlyGraphExecutor`（契约测试覆盖）、`QueryDecision.require_readable` 与实现一致。
- **S1/S2/S3**　两段独立验证、受控错误零模型读取、模型读取与在线 ASK、绑定→规划→两次授权→快照比对→限时只读→交付复核，均有对应测试。
- **F1**　终止分支映射与 `_cypher_termination_to_serve_error` / 执行器拒绝分类一致。

## 未验证范围（不虚构）

- **1.3 双进程用例**　真实 OIDC 登录、双进程主体一致、切换用户、伪造 profile 等需已部署 IdP 与两个真实进程；受控测试已覆盖同等行为（独立验证、错误受众 401、重建 profile、重绑定拒绝路径由 `OidcIdentityProvider` 既有测试覆盖）。
- **5.1/5.2 真实环境验收**　需已部署 S2、独立只读查询账号（`vs02_query`）、激活报告与真实 token，按[验收矩阵](../../../docs/architecture/authorization/first-order-query/vs02a-first-order.md)执行；环境就绪前不签收。
- **VS02B**　在途业务撤权另行验收。
