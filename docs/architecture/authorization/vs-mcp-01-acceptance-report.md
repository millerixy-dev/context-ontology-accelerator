# VS-MCP-01 验收报告（local HTTP MCP 与授权发现）

变更：`openspec/changes/vs-mcp-01-local-http-discovery`
日期：2026-12-20
环境：本机隔离夹具（Keycloak 8081 / ExtendDB 18080 / 只读 Fuseki 13033 / MCP 服务 8901）

## 1. 版本与组件

| 组件 | 版本/标识 |
|---|---|
| MCP SDK（`mcp`） | 工作区锁定版本（`uv.lock`），FastMCP `stateless_http=True` |
| 服务入口 | `coa-local-http-mcp`（本变更新增），`coa-authorized-stdio`（对照入口） |
| 令牌 | Keycloak realm `coa-local-test`，RS256，`accessTokenLifespan=300s` |
| 授权数据 | ExtendDB dev 镜像，表 `coa-poc-roles` / `coa-poc-resource-role-mappings` / `coa-poc-oidc-bindings`；7 策略 / 8 授权 |
| 部署状态 | VS-AUTH-01 g5 隔离 LocalControl 状态 + 只读 Fuseki（图集 retail=3 / logistics=2，同一 Order IRI、域内属性不同） |

## 2. 复现命令

```bash
# 环境准备（幂等；Keycloak 用户/绑定/表/双域图）
COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=… \
  uv run python scripts/vs-mcp-01/prepare_env.py --test-password …
# 服务
cd packages/mcp-server && COA_AUTH_ENDPOINT=http://127.0.0.1:18080 … \
  uv run coa-local-http-mcp --port 8901 --oidc-config …/oidc-config.json \
  --trust-config …/trust.json --state …/state --audit-jsonl …/audit.jsonl
# 验收驱动（各驱动自证，缺证据即失败）
uv run python scripts/vs-mcp-01/acceptance/g0{1,2,3,4,5,6}.py
# 回归
uv run pytest packages/mcp-server/tests/unit -q          # 941 passed, 2 skipped
pnpm nx run mcp-server:lint                              # Success, 44 files
pnpm exec openspec validate vs-mcp-01-local-http-discovery --strict
```

## 3. 逐项判定（G01–G06 全部通过）

| 目标 | 判定 | 关键证据 |
|---|---|---|
| G01 两人两域并发交错 | ✅ | 8 请求关联号全唯一且审计 1:1；4 成功各自只含本域 Order 属性；Fuseki POST 恰好 4 次=成功数，图集仅本域（`g01-summary.json`） |
| G02 原连接失效凭据 ×8 | ✅ | 缺失/重复/真实过期(admin API 临时 1s)/错误签发方(注入)/错误受众(web 令牌)/篡改签名/ID Token 重放/web azp 白名单 全部 401+Bearer 质询；Fuseki 全程仅 2 次 POST（首成功+恢复）；同连接合法凭据恢复（`g02-summary.json`） |
| G03 同令牌跨域 + 双域切换 + 令牌域限制 | ✅ | alice/multi 同令牌先授权域后未授权域逐请求独立判权；admin 双域切换成功；admin 附零售限制（注入：临时 realm 组+组关系 claim mapper，已移除）访问物流在角色查询前被拒（`reject_layer=namespace-restricted`，base_reads=0、probe=0、Fuseki 零 POST），限制只收窄零售仍可读（`g03-summary.json`） |
| G04 撤权首读 | ✅ | 独立进程 `coa-auth revoke` 写入确认后立即首试被拒（禁止轮询），Fuseki 零 POST；GSI 收敛上限 0.068s；重授后访问恢复、组授权数恢复为 1（`g04-summary.json`） |
| G05 stdio 与 HTTP 对照 | ✅ | alice→零售、david→物流两组：受控 stdio（可信主体启动身份）与 HTTP（真实 Keycloak 登录）在决策、类与属性、部署版本上完全一致（版本 A）；stdio 审计 ALLOWED probe=1（`g05-summary.json`） |
| G06 授权读取故障 | ✅ | DeleteTable `coa-poc-roles`（真实 DynamoDB API，注入来源已记录）；身份仍解析（审计含主体别名），返回 `SERVICE_UNAVAILABLE`，不复用旧决策、不切换端点、Fuseki 零 POST；`coa-auth init` 重建（7 策略/8 授权）后同令牌恢复（`g06-summary.json`） |

全程公共证据：审计 JSONL 关联号全唯一、逐请求与响应 1:1、无任何令牌材料泄漏；测试口令仅存在于会话与容器环境变量（已核验未落盘至 scripts/packages/docs）。

## 4. 离线与回归

- 断外网验证（task 1.3）：停止 ExtendDB 后 `coa-local-http-mcp` 仍正常启动监听（无启动期云端依赖），进程无非 localhost 连接；缺只读凭据等配置错误在监听前退出（exit 2）。
- 单元/集成回归：**941 passed, 2 skipped**（与实施基线一致，零回归）；lint Success（44 文件）。
- 受控 stdio 冒烟：`coa-authorized-stdio` 于 G05 实测；VS-AUTH-02 探针仅冒烟导入（其全量验收属 VS-AUTH-02 变更）。

## 5. 浏览器实测（tasks 4.1 / 4.2 —— 已完成 2026-12-20）

真实 Chromium（agent-browser 驱动）逐项实测 8/8 通过，证据截图与日志在会话记录（驱动 `scripts/vs-mcp-01/browser_tests.py`）：

| 测试项 | 判定 | 证据要点 |
|---|---|---|
| 4.1 success（真实表单登录） | ✅ | alice 表单登录 → 回调 8902 → 换码 → tools/list 仅 describe_schema → describe_schema state=OK |
| 4.1 cancel（登录取消） | ✅ | 登录页不提交 → 120s 零回调 → 内存无凭据 |
| 4.1 redirect-mismatch | ✅ | 未注册回调地址 → Keycloak "Invalid parameter: redirect_uri" 错误页 → 零回调 |
| 4.1 state-mismatch | ✅ | 客户端持错误 state → 拒绝回调、零换码、零凭据残留 |
| 4.1 nonce-mismatch | ✅ | 换码后 id_token nonce 校验拒绝、凭据清空 |
| 4.2 refresh-ok | ✅ | 登录→调用→刷新→再调用：访问令牌轮换、刷新令牌接受轮换、每请求携当前令牌 |
| 4.2 refresh-failure | ✅ | 坏刷新令牌 → 刷新失败 → 凭据清空 → 后续调用在发送前被拒（零旧令牌发出） |
| 4.2 account-switch | ✅ | alice 会话关闭后凭据擦净 → david 新令牌 → 物流域调用成功 |

实测驱动的负项注入（错误 state/nonce 期望、坏刷新令牌、未注册回调）由驱动故意构造并记录来源；浏览器 SSO 会话在账号切换前显式重置。

**实测暴露并修复的客户端缺陷**（修复后全项复跑通过）：
1. `local_client.py` 三处 `urljoin(issuer, "/protocol/...")` 丢弃 realm 路径段 → 改为显式拼接；
2. `local_client.py` MCP 调用使用同步 `with` 持有异步上下文管理器 → 改为 `asyncio.run` + `async with`；
3. `browser_tests.py` 两个负项用例丢失故障注入参数 → 修复后 state/nonce 校验真实生效。

## 6. 停止位置与未验证项（后续环境）

1. **5.5 版本切换对照**：仅发布 B 时可见 A、部署 B 后可见 B 的切换序列未在联调中执行（当前对照为同一部署版本 A 的双入口一致性；过滤/限量/空结果矩阵由 3.4 单测覆盖）。
2. **Neo4j 离线**：describe_schema 为只读 Fuseki 路径，本环境未运行 Neo4j；未单独构造"Neo4j 停机"对照场景。

## 7. 资源清单与受影响契约

> 环境的完整配置与容器编排记录：`scripts/vs-mcp-01/env/ENVIRONMENT.md` 与 `scripts/vs-mcp-01/env/compose.yaml`（docker inspect 在役容器逐项提取，凭据仅经会话变量注入）。

- 新增隔离容器：`vs-mcp01-extenddb`、`vs-auth01-g5-fuseki-online`、`coa-vs-auth02-keycloak`；既有容器（VS01 Fuseki 双槽等）未受影响，卷与配置保留。
- Keycloak realm 变更均通过驱动自动清理并复核（G02 audience mapper、G03 限制组/mapper）；`admin`/`multi` 两个验收账号与绑定保留供复测。
- 契约影响：`local-http-mcp`、`ontology-discovery`、`local-oidc-authentication` 三个能力按 spec delta 实现，`openspec validate --strict` 通过。
