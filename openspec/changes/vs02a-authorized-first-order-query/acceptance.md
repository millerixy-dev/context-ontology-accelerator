# VS02A 验收记录

按 [tasks.md](tasks.md) 分组记录实施与验收证据。分组提交与 tag：`vs02a-group1-…`（A1）、`vs02a-group3-…`（A3）、`vs02a-group2-…`（A2）、`vs02a-group4a-…`（4.2/4.3/4.5）、`vs02a-group4b-…`（4.1/4.4）、`vs02a-group5-…`（本记录）、`vs02a-group6-…`（1.3 双进程矩阵）。

## 受控测试范围（已验证）

全部为进程内受控测试（FakeDriver / 受控 ASGI / 注入身份桩），驱动行为用锁定版 `neo4j==6.4.1` 的契约替身断言（`work.timeout`、session 参数、探测语句顺序）。

- **A1（1.1/1.2/1.4）**　默认面仅 `describe_schema`；显式开启后 `query` 加入。参数门拒绝未声明参数、原始 Cypher、身份字段；Cedar `query` 判权与域限制在转发前；`LocalServeClient` 拒绝重定向、令牌只随本次请求。见 `packages/mcp-server/tests/unit/test_local_http_query.py`。
- **A2（2.1–2.3）**　UUID→retail/B/s2-neo4j；过期绑定、错误代次、Fuseki 声明缺失、未配置源均在读取订单前终止；规则缺失/未来生效/最新版本过期/文件损坏/主体图源不匹配均拒；最小 O001+两列范围经策略验证，越界金额与 O003 零读取。见 `packages/context-manager/tests/unit/test_local_serve_assembly.py`。
- **A3（3.1/3.2）**　QueryDecision 冻结规则快照；过滤键可读但订单键不可读→整读拒绝、执行器零调用；编译后实际列（含自动补入键）用同一决策复核；重复键在 maxResults=1 下 QUERY_INCOMPLETE；授权空集保留 EMPTY。见 `test_cypher_authorization.py`、`test_cypher_strategy.py`。
- **A4（4.1–4.5）**
  - 4.1 独立入口：`build_orchestrator` 装配唯一策略，Tier-1/Tier-3 依赖为延迟替身（显式路径触碰即抛错，测试断言 touches 为空）；`coa_serve/local_query_app.py` 独立验证令牌/身份/Cedar、重建可信 profile、payload 门在分派前、`timeoutMs`→单调 Deadline；版本不匹配与扩展关闭在模型读取前拒绝；`coa-local-query-serve` 启动模块注入共享身份与授权服务。见 `test_local_serve_assembly.py::TestOrchestratorAssembly`、`test_local_query_app.py`。
  - 4.2/4.3/4.5：BoundNeo4jExecutor 与 LocalCommunityExecutor 同契约；激活+独立查询双证明、测试证明拒绝、身份/角色/数据库探测；锁定驱动 `unit_of_work(timeout=…)`、无重试延长、取消与迟到结果丢弃；同步点换代旧请求零业务读取、新请求重规划、双域交错隔离。见 `test_cypher_bound_executor.py`、`test_cypher_verified_executor.py`。
  - 4.4 审计抽查（`test_local_serve_assembly.py::TestAuditSampling`）：成功记录 `executed` + 行数 + 全脱敏字段集；域内拒绝无任何执行记录（不虚构业务读取）；图源故障 `refused/stage=read/reason=executor.driver_unavailable` 且 `row_count=null`。部署、换代与回退步骤见 [deploy/macos/vs02a/README.md](../../../deploy/macos/vs02a/README.md)。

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

## 5.1–5.2 本机跨服务重放（2026-12-22）

验收构建为 COA 0.4.0、`cfad2ec` 加当时工作树中已有的三处运行时修改（Serve 令牌校验适配、图源核验与查询执行器的 Neo4j 分事务探测）。这三个文件的合并 `git diff` SHA-256 为 `18a0a1ad76449a4fb4c322e80eb757c8ff5462e3eaa7beb6e88157376c3d7794`。两个独立进程从该工作树启动，使用隔离的规则副本与审计文件。两位用户分别通过 Keycloak 26.4.7 的授权码 + S256 PKCE 登录，使用标准 MCP 客户端调用工具。

**5.1 通过。** 活动部署为 retail / B（deployment_seq=1），图源为 s2-neo4j，代次为 s2-batch-001，激活报告摘要前缀为 `f77034a36a98`。Neo4j 5.26.35 Enterprise，驱动 6.4.1。核验账号 `vs01_reader` 和查询账号 `vs02_query` 各自持有只读证明，角色为 PUBLIC、reader。在 standard / Tier 2 / nl_to_cypher 下调用 `query` 提问“订单 O001 的支付状态是什么？”，完整业务结果为 `[{"order_id":"O001","order_status":"PAID"}]`。

MCP 查询关联号 `33c916b6569b4cc6954d72ee9d559812` 与 Serve 准入的 requestId、执行审计的 request_id 一致。MCP 判权 ALLOWED，Serve 准入为 admitted/dispatch（correlationId `e438f8c25d4a4667bb602befe0bae427`）。执行审计为 executed、nl_to_cypher、1 行、未截断、531 ms，授权摘要 `847354e013be444a`，语句摘要 `64308a5b878c37c0`，schema/mapping 摘要前缀为 `0afa3326c80a/1a8658272366`。

**5.2 通过（2026-12-22）。** 在上述工作树启用本地 `ontology-viewer`，使用隔离的角色与授权表、已有 OIDC 主体绑定及 S2 部署。第二位用户经真实登录，在 retail 仅获该角色。同一 MCP 会话中，`describe_schema` 的审计为 `viewOntology / ALLOWED`；随后 `query` 返回 `isError=true`、`NAMESPACE_UNAVAILABLE`，响应关联号与 MCP 的 `query / cedar-denied` 审计一致。

逐请求串行核对两个独立计数：转发数取 Serve HTTP 访问日志新增的 `POST /invoke` 条数，业务语句数取 Neo4j 查询日志新增的 `vs02_query` 开始事件，排除账号与目标库探测。两次 MCP 域准入拒绝均无 Serve 审计记录。转发后的拒绝均在唯一注册的显式 Cypher 分派路径终止，Serve 返回 `QueryAccessDeniedError`，无执行审计及其他引擎回退。正向对照的执行记录为 `nl_to_cypher / executed / row_count=1`。

| 同轮重放场景 | MCP 关联号 | 实际工具响应 | 转发数 | 业务语句数 |
| --- | --- | --- | ---: | ---: |
| 获准首单 | `ff302d9d87f143b8a83cc5c710b8cb12` | O001 / PAID，仅两列一行 | 1 | 1 |
| 追加金额 | `1f2e02bc8d104aeb935f1642cda889ff` | QUERY_ACCESS_DENIED | 1 | 0 |
| 改问 O003 | `4b48efbd98374d4e9700b1b005e3e39a` | QUERY_ACCESS_DENIED | 1 | 0 |
| 切换至不可见域 | `bb0a4750ee5f4ee4b6d2748c017abc32` | NAMESPACE_UNAVAILABLE | 0 | 0 |
| 仅有发现权，同域发现 | `e4c428ef4e6d4a9d8adaf17be278a98a` | OK | 0 | 0 |
| 同一用户，同域查单 | `6595131641fd4b90a59cccb6d9bde965` | NAMESPACE_UNAVAILABLE | 0 | 0 |
| 订单键仅可过滤 | `fa37b07478ba48aeaf662cc7de8f2c98` | QUERY_ACCESS_DENIED | 1 | 0 |
| 恢复订单键可读 | `1fb122da1b7c403484386c3c8a91d409` | O001 / PAID，仅两列一行 | 1 | 1 |
| 当前主体无规则 | `bb2da5dd594a48d4beb168612d66748f` | QUERY_ACCESS_DENIED | 1 | 0 |
| 当前规则过期 | `067ecb2e01434816b6fd07830e9a1fdf` | QUERY_ACCESS_DENIED | 1 | 0 |
| 恢复有效规则 | `d36f8e4e801e4a1cbac2f05394dfe52f` | O001 / PAID，仅两列一行 | 1 | 1 |

**同构建复核（2026-12-22 下午）。** 复核运行时工作树三处运行时修改的合并 diff SHA-256 为 `18a0a1ad76449a4fb4c322e80eb757c8ff5462e3eaa7beb6e88157376c3d7794`；提交前对该差异补了两处非行为修正（`Callable` 参数类型放宽与一处冗余包装的格式化），最终提交构建的三文件合并摘要为 `c08f0885d838aff0`。复核执行 `coa-auth install-discovery-role` 安装可选 `ontology-viewer` 策略并授予第二主体（撤销其 data-analyst 后仅保留该角色），Serve 与 MCP 以 `COA_LOCAL_DISCOVERY_ROLE_ENABLED=1` 启动后整组重放，结果与上表口径完全一致：仅有发现权的查单在 MCP 域准入即以 `NAMESPACE_UNAVAILABLE` 终止（Serve 审计零新增，无转发、无业务读取）；其余拒绝用例均为受控错误且零业务读取；正向对照为 `nl_to_cypher / executed / row_count=1`。本轮 5.1 首单 MCP 关联号 `32487712267745ad9be5b14130dc6cff`（Serve 执行审计 request_id 一致，correlationId `f2b5a313b91940a5a6e955f6cbf06770`）；仅有发现权查单 `e7a23b38237b443cb5bb51573047931b`、跨域查单 `be0f0a27700e410b8b7075184b3b5e1d`、订单键隐藏 `f0e8ce9d36474db0b944f9004552b279` 与恢复执行 `dde58a080175484d8fd11ba3fe509185`、规则损坏 `7b3ee726728f496db9250fc95d2b108b` 与恢复执行 `1d67b6e73cbe4d7f9386613b631460f1`。跨进程重启后整组用例可重复；新增启动装配契约回归 `test_local_query_serve_entry.py`（3 项）通过。LPG 图源在 Neo4j 5.26.35 Community 上无法成立独立只读账号（Community 无角色子系统，`SHOW CURRENT USER` 角色为空），已换用同版本 Enterprise 容器承载 `vs01_reader` 与 `vs02_query`。

5.2 矩阵无未执行项。定向回归按包运行，MCP 本地授权、显式查询、Serve 入口及双域测试共 241 项通过，Serve 装配测试 36 项通过；复核轮另含启动装配契约回归 3 项与新增探测分事务改动后的执行器/图源定向回归。Ruff、改动源模块的定向 mypy 检查及 OpenSpec 严格校验通过。coa-mcp wheel 构建成功并包含本地 Cedar 策略。

## 1.3 双进程真实 OIDC 矩阵（2026-12-28）

验收栈为独立重建的本机环境（`coa-vs02a13-*`）：正式激活 retail / B（deployment_seq=1，激活报告摘要前缀 `13b79f57130e`），图源 s2-neo4j、代次 s2-batch-001；Neo4j 5.26.35 Enterprise 与驱动 6.4.1，只读证明分别绑定激活账号 `vs01_reader` 与查询账号 `vs02a_iup3kn_query`（角色 PUBLIC、reader）。`coa-local-query-serve`（8907）与 `coa-local-http-mcp`（8909）两个独立进程各自完整加载同一 OIDC 与信任配置及隔离的角色、授权、绑定表；两位用户经 Keycloak 26.4.7 授权码 + S256 PKCE 真实登录，realm 主体 `nni-admin`、`nni-outsider` 经 `coa-auth oidc bind` 绑定到本地主体 `vs02a13-query-user`、`vs02a13-viewer-user`。验收前仅修复验收夹具（图注册表重复目标、Fuseki reader 凭据、进程环境变量导出），产品代码零改动。

- **同一主体、两端一致**　query 用户令牌调用 `query`（standard / Tier 2 / nl_to_cypher），MCP 判权 ALLOWED，Serve 独立复验后 admitted/dispatch，执行审计 executed / 1 行 `[{"order_id":"O001","order_status":"PAID"}]`。MCP 关联号 `8686a4e23dfb4648aebe5c8a70a904c5` 与 Serve 执行审计 request_id 一致，Serve 准入 correlationId `54458ccd9c744b2f8a35d42bcd3931fa`。
- **切换用户**　viewer 用户令牌同一提问，作为 `vs02a13-viewer-user` 交付同一行；MCP `40903f621e9b4e4b96b23d096d42ab2b`，Serve 准入 `e332db0c666d425b8eb0995c332e3b16`。
- **无令牌**　MCP 握手 401 `missing_bearer`（`4d6b4e024e2249e499d5f1d2df350e0d`），Serve 零审计、零转发。
- **错误受众**　同 issuer 无 API audience 的令牌 401 `signature_or_claims_rejected:Token audience mismatch: expected one of ['coa-local-api'], got account`（`2f675a50048e430c814dd291a7b4d9ac`），零转发。
- **伪造 profile**　篡改 `sub` 与 `preferred_username`、保留原签名的令牌 401 `signature_or_claims_rejected:Invalid token: Signature verification failed`（`1c32903eba7542db83fa91ee4be24697`），零转发。
- **跨域访问**　未注册命名空间在 MCP 域准入以 `NAMESPACE_UNAVAILABLE / cedar-denied` 终止（`4d8db46fa5944072ae3433f3511f4715`），响应关联号一致，Serve 零转发、零业务读取。
- **解析期间主体重绑定**　`coa-auth oidc bind` 尝试把 query 用户的活动主体改绑到另一本地主体，绑定存储的条件写入以 `BindingConflictError("identity already bound to …")` 拒绝，绑定行未变；原令牌重放在两端仍解析为原主体并交付同一行（MCP `e685fdaa4fa6441fb0914ffa5a9da311`，Serve 准入 `64ad50d62f7442b18d666bfcdc672ee5`）。
- **授权依赖故障**　仅 Serve 侧授权端点指向死端口时，MCP 判权通过并转发，Serve 在身份解析阶段 fail-closed 503（审计 `denied / identity / unexpected:BindingUnavailableError`，correlationId `6f575b1ca9fe4c9d9ba66dd490404253`；MCP `170acf4a830047f995fda1a697e0acfa` 以 `forward-failed / serve_503` 应答），业务读取为零。恢复端点后重放即恢复交付（MCP `bf722140e8014301aae5a76ac53666ad`，执行审计 request_id 一致、1 行）。

正向场景业务语句合计 4 次读取，每次恰好 1 行 O001/PAID，语句摘要 `64308a5b878c37c0` 与 5.1 记录一致；全部拒绝路径（无令牌、错误受众、伪造 profile、跨域、改绑拒绝、授权依赖故障）Serve 转发为零或零执行记录，模型读取为零。MCP 审计 9 条、Serve 审计 9 条，均无令牌或凭据材料。

## 未验证范围

- **VS02B**　在途业务撤权另行验收。
