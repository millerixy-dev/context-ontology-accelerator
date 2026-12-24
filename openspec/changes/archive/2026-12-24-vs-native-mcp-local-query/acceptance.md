# 验收记录：原生 MCP 本地查询（vs-native-mcp-local-query）

- 日期：2026-12-23
- 环境：macOS 宿主机 + Docker 依赖；真实 Keycloak OIDC（realm `coa-local-test`，issuer `http://127.0.0.1:8081/realms/coa-local-test`）
- 入口：原生 MCP `python -m coa_mcp`（`127.0.0.1:8000/mcp`，`SCL_LOCAL_*` 本地装配）＋ 本地 Serve `coa-local-query-serve`（`127.0.0.1:8906/invoke`，OIDC 模式）
- 复用资产：VS01/VS02A 活动状态目录（S2 代次 `s2-batch-001`，活动本体 Fuseki B）、ExtendDB `18080`、零售 Namespace UUID `11111111-1111-4111-8111-111111111111`
- 新建验收目录：`/tmp/coa-native-mcp-accept/`（oidc/trust/state 配置复用活动部署；grantsPath 为本目录独立文件）

## 单元回归

- `packages/mcp-server` 全量单测：**1040 passed / 2 skipped**（代理环境变量置空后；系统代理开启时 `test_host_mismatch_is_421_even_with_valid_token` 因代理拦截回环端口报 502，属环境干扰，与本改动无关——置空代理即通过）。
- 新增 `tests/unit/test_local_native_dispatch.py` **37 例**：`SCL_LOCAL_*` 全有全无与回环校验、install 装配矩阵、describe/query 全拒绝层（认证/绑定/域限制/Cedar 拒绝/依赖故障/发现故障）与成功路径、Schema 平价（安装本地分派前后 `registered_tools` 一致）、capability 门序、非 pinned 策略保持原生路径、原生 handler 错误信封与 correlationId 传递。

## 2.2/2.3 原生 MCP 复跑 VS02A（新建 Keycloak 用户）

**主体开通链**（真实 OIDC，非固定账号）：

1. Keycloak 新建启用用户 `vs02a-native-01`（sub `f02015d5…`，authorization-code + S256 PKCE 真实表单登录）。
2. `coa-auth user add --user-id vs02a-native-01`（trust.json 稳定主体）→ `coa-auth oidc bind`（issuer+sub → user-id，ExtendDB 绑定表）→ `coa-auth grant data-analyst`（零售 Namespace）→ `coa-auth grant ontology-viewer`（`COA_LOCAL_DISCOVERY_ROLE_ENABLED=1`）。
3. QueryGrant 初始状态：grants 文件不含该主体（仅历史主体），保持缺失。

**逐层验证矩阵**（Neo4j 业务语句计数 = 查询账号 `vs02a_iup3kn_query` 在 `query.log` 的 `Query started` 事件增量；Serve 侧证据 = `--audit-jsonl` 准入审计）：

| # | 场景 | 工具/请求 | 结果证据 | 业务语句计数 |
|---|---|---|---|---|
| 1 | 工具契约 | 真实登录 + `tools/list` | 15 个原生工具全部列出；`describe_schema`/`query` 输入与输出 Schema 与默认原生构建一致（`evidence/tools-list.json`，query `strategy` 枚举照常发布） | — |
| 2 | 活动本体发现 | `describe_schema`（viewOntology 判权） | `ontologyVersion=B`，6 类（Customer/OrderLine/SalesOrder/Product/Return/Supplier），276 ms（`evidence/describe-schema.json`） | — |
| 3 | 无 QueryGrant 查 O001 | 显式 `query`（`mode=standard, tierOverride=2, strategy=nl_to_cypher`） | MCP 判权通过并转发；Serve 返回 `QUERY_ACCESS_DENIED`；MCP 信封 `correlationId=bd6d67e3-4ee1-418e-8525-cbf285ddacc1` 与 Serve 审计 `requestId` 一致（`evidence/query-o001.json`） | 21 → 21（**零读取**） |
| 4 | 最小 QueryGrant 后查 O001 | 同上（revision 1：`subject=vs02a-native-01, domain=retail, graph_source=s2-neo4j, nodes=[SalesOrder], filter_keys=[order_id], readable_fields=[order_id, order_status], order_keys=[O001]`） | 原生结果信封恰好一行 `order_id=O001, order_status=PAID`（tier 2, confidence 1.0）；Serve 审计 `admitted`；MCP 审计 `correlation_id=0077f8b2-c16b-40a2-8689-aaddf3d4f612` 与 Serve 审计 `requestId` 一致 | 21 → 24（业务读取发生） |
| 5 | 越权订单 O003 | 同上，问「订单 O003 的支付状态是什么？」 | `QUERY_ACCESS_DENIED`；`correlationId=47e4a1fa-b8e0-4bb8-b823-9efc73649141` ↔ Serve 审计一致（`evidence/query-o003.json`） | 24 → 24（**零读取**） |
| 6 | 越权字段（金额） | 同上，问「订单 O001 的金额是多少？」 | `QUERY_ACCESS_DENIED`；`correlationId=3cbbca4c-d7f4-4163-83f0-4baa080d2562` ↔ Serve 审计一致（`evidence/query-amount.json`） | 24 → 24（**零读取**） |

辅助证据：MCP 侧审计对三次拒绝各记一行 `query_cm_failed / boundary=context_manager / QueryAccessDeniedError / status=403`；每次 `tools/call` 前均重新真实登录（`mcp login coa-local-mcp` 声明摘要含 `iss/sub/aud/azp=coa-local-mcp`）。

**过程性说明**：首次 Serve 启动缺 `COA_VS01_READER_USER/PASSWORD`，Serve 的在线本体核验失败以 `MODEL_UNAVAILABLE` 受控返回（转发为零读取，fail-closed），补齐 reader 凭据重启后即恢复；该次 502/`DataSourceUnavailableError` 不计入验收矩阵，且证明了转发零读取的失败闭合。

## 结论

- 1.1/1.2：原生 Server 本地分派注入完成；工具清单与 Schema 平价、显式 Cypher 转发、拒绝零转发、默认路径回归均有单测覆盖。
- 2.2：原生 MCP 入口完整复跑 VS02A（工具 Schema、活动本体发现、O001 正向、越权零读取）。
- 2.3：新 Keycloak 用户逐层开通后，缺失 QueryGrant 时 MCP 放行、Serve `QUERY_ACCESS_DENIED` 且业务语句为零；配置最小规则后 O001/PAID 恰好一行；O003 与金额越界均 `QUERY_ACCESS_DENIED` 且零业务读取；MCP 与 Serve 关联号逐例一致。
- OpenSpec 严格校验：`openspec validate vs-native-mcp-local-query --strict` 通过。
