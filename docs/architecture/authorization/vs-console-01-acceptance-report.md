# VS-CONSOLE-01 验收报告（本地控制台 Profile 与四操作读取契约）

- **日期**：2026-12-20
- **分支 / 基线**：`dev/v0.4.0` @ `8499cfe`（tag `vs-auth02-archive-2026-12-20`）之上的工作区变更；实施起点基线差异与工具版本见 §1
- **环境**：Keycloak `quay.io/keycloak/keycloak:26.4.7`（容器 `coa-vs-auth02-keycloak`，`127.0.0.1:8081`）；ExtendDB（容器 `vs-console01-extenddb`，`127.0.0.1:18080`，卷 `vs-console01-extenddb-data`）；本地 API `coa-local-api`（`127.0.0.1:8912`）；原生控制台经本地启动器（`vite.local.ts`，`127.0.0.1:8911`）
- **被测入口**：真实浏览器（Playwright Chromium）驱动原生控制台 → `OIDCProvider` 授权码 + PKCE S256 → 同源 `/local-api` 代理 → `LocalApiApp` 请求门 → 四个读取操作

## 结论

P01–P04 四项业务验收全部通过（真实浏览器、真实 Keycloak、真实 ExtendDB），6.5 故障注入（ExtendDB 整体停服）通过，Python 三包与 Web 单测回归全绿，Smithy 契约与生成物未改动，`openspec validate --strict` 通过。回归中的 `coa-web-app:build` 失败为变更前已存在的 `step-labels.ts` 错误（见 §6）。

## 1. 基线记录（任务 1.1）

- 基线提交 `8499cfe`；实施前工作区含 VS-MCP-01 归档与本 change 的 openspec 文件
- 工具：uv 0.14.0 / pnpm 10.34.5 / node v22.23.4 / Python 3.13.12 / Docker 29.10.2
- 基线 `pnpm nx run coa-web-app:build --skip-nx-cache`：**失败（预存）**——`src/components/Chat/step-labels.ts` 的 i18n 字面量类型错误（来自并行变更 vs02-neo4j-order-query，与 VS-AUTH-02 报告记录一致），本次变更未触碰该文件

## 2. 交付组件与复用矩阵

| 组件 | 位置 | 复用范围（实测结论） |
|---|---|---|
| 本地 API 适配器 | `packages/local-control-plane/`（新包，`coa-local-api` 入口，Starlette+Uvicorn） | 路由/授权/Handler 三适配同进程；`endpoint.install` 先于原生模块导入 |
| 契约路由 | `contract.py` | 读取两份生成 OpenAPI，按方法+规范化路径检测冲突（参数名不同视为同路径），四个显式绑定槽；缺文件/缺操作/冲突/参数漂移拒绝启动（单测覆盖） |
| 列举判权 | `coa-mcp/local_auth/service.py` 扩展 | 新增 `authorize_listing`（`Namespace::*`，default+平台角色，无角色也提交 Cedar）、`require_on_resource`（参数化资源类型）、`view_source_domains`（逐域 viewSource，联合必需策略先校验）；`review_grants` 提取 `collect_reviewed_grants` 共用读取（原单域接口与无角色拒绝语义保持，回归全绿） |
| ListPrincipalGrants(me) | `handlers.py` 本地处理器 | 保留原生 `encode_grant_id`、摘要字段与 `withhold_principal_grant_overrides`（以服务端计算的 `viewSourceNamespaces` 上下文调用）；替换候选读取（强一致复核）与分页（服务端不透明游标） |
| ListPlatformRoles | `handlers.py` 直调原生 Handler | 原生 GLOBAL 过滤与 `default` 排除原样复用；本地差异：依赖故障前置检查（503 stage=policy）与 `isBuiltIn` 字符串→布尔规范化 |
| ListNamespaces | `handlers.py` 本地处理器 | 复用原生 `_to_summary` 与 `_CROSS_NAMESPACE_ROLES` 规则；本地差异：仅 ACTIVE、令牌限制先于元数据读取、应有元数据缺失=503、Decimal 序列化规范化 |
| GetNamespaceRole | `handlers.py` 直调原生 Handler | 复用 `NS#<uuid>/ROLE#<roleId>` 读取与 404 语义；本地差异：UUID v4/角色名校验前置、令牌限制先于判权、`isBuiltIn` 规范化 |
| 游标 | `cursor.py` | 主体+操作+限制指纹+全序列摘要绑定；跨用户/跨操作/限制变化/集合变化均 400 |
| Web 本地模式 | `RuntimeContext`/`ControlPlaneClientProvider`/`App`/`NamespaceProvider`/`Auth` | `localProfile` 显式开关；本地令牌提供器用 `getAccessToken()`+`expires_at`（拒绝不可定期）、并发续期合并、`maxAttempts:1` 禁用 SDK 重试；换号重建客户端并清空查询缓存；根路由本地转发 `/profile`；云端分支默认行为不变（原路径回归全绿） |
| 生成物 | 未改动 | `models/` 与 smithy 生成文件零改动；云端 Handler 未改 |

## 3. P01–P04 逐项判定（真实浏览器）

运行命令（环境准备见 `scripts/vs-console-01/README.md`）：

```bash
pnpm --filter coa-web-app exec playwright test -c tests/vs-console-01
#   4 passed (16.8s)
```

| 编号 | 判定 | 关键证据 |
|---|---|---|
| P01 登录与身份一致性 | ✅ | multi 经真实授权码+PKCE 登录，右上角用户菜单与 Profile 身份卡同为 `multi@example.com`；刷新与退出重登保持；网络审计仅出现 `/local-api/principals/me/grants`、`/local-api/roles`、`/local-api/namespaces` 三类路径，外部主机为零 |
| P02 跨页核对与字段可见性 | ✅ | `profilePageSize:1` 夹具（route 重写，保留 nextToken 与认证头）使 grants/namespaces 每页 1 条；响应级断言：R 域 maintainer 授权带 `tableAllowlist=["retail_orders","retail_orders_aux"]` 与 `columnDenylist={retail_orders:["internal_cost"]}`，L 域 analyst 授权两字段省略且授权行保留；grantId 全程唯一；每笔 grants 交换均 200 且带服务端请求号；两个 ACTIVE 空间按显示名可见 |
| P03 换号隔离 | ✅ | multi 退出后同浏览器登录 frank：本人资料可见（用户菜单 `frank@example.com`）、`No roles assigned.` 空态、multi 的行与空间为零；外部主机为零 |
| P04 撤权首读 | ✅ | 独立进程 `coa-auth revoke` 写入确认后**立即**点击刷新：组来源行首次读取即消失、直接来源行保留（`principalType=User`）；撤销最后一个来源后首次读取为空态。全程无等待/轮询/重登/清缓存 |

服务端脱敏证据：`scripts/vs-console-01/acceptance/out/audit.jsonl`（260 行：请求号、操作、状态、原因、阶段、主体别名、读取/复核计数；无令牌、游标、邮箱）。

## 4. 故障注入（6.5）

| 场景 | 操作 | 结果 |
|---|---|---|
| ExtendDB 整体停服 | `docker stop vs-console01-extenddb` 后带有效令牌请求 | 三操作均 503；首败阶段为身份绑定读取（响应 `The identity backend is not readable right now.`），授权与业务读取为零 |
| 恢复 | `docker start` 后同一令牌重试 | 200，数据恢复 |
| 绑定可读但授权读取失败、后续页中断 | 单元级故障注入覆盖（`test_local_auth_listing.py`：缺表/索引中断/基表复核失败/策略损坏 → 503 停在对应阶段；`test_cursor.py`：撤权后旧游标 400） | 未做浏览器级注入，记入 §7 未验证项 |

## 5. 回归汇总（任务 6.6）

| 检查 | 结果 |
|---|---|
| `uv run pytest packages/mcp-server/tests/unit -q` | **959 passed / 2 skipped**（基线 941 + 本变更新增 listing 判权 18 项，零回归） |
| `uv run pytest packages/control-plane/tests/unit packages/local-control-plane/tests -q` | **1161 passed**（含新包 74 项：契约/游标/处理器/网关/原生复用(moto)/CLI 门） |
| 新包 Ruff + `ruff format --check` | 全部通过 |
| `uv run mypy packages/local-control-plane/src --ignore-missing-imports` | no issues（8 文件） |
| `pnpm nx run coa-web-app:lint` | 通过（含 `--max-warnings 0`） |
| `pnpm exec vitest run --coverage=false` | **5086 用例全绿**（基线 5081 + 新增本地模式组件测试；Auth/NamespaceProvider/ProfilePage 测试随会话作用域改动同步更新） |
| `pnpm nx run coa-web-app:build --skip-nx-cache` | **失败（预存）**：与 §1 基线相同，仅 `step-labels.ts` 的 i18n 字面量错误；本变更文件未引入新错误（`tsc --noEmit` 除该文件外零错误） |
| `pnpm exec openspec validate vs-console-01-local-profile --strict` | valid |

## 6. 预存失败对照

`coa-web-app:build` 的失败可在基线提交 `8499cfe` 上以相同命令复现，错误清单与 [VS-AUTH-02 报告 §6.3](./vs-auth-02-acceptance-report.md#63-回归汇总) 一致（`step-labels.ts`）。按任务 6.6 约定单列为预存失败，不计入本次新增回归；新增或归因不明的失败为零。

## 7. 未验证项与后续入口责任

- **Web 与 HTTP MCP 联合撤权验收（设计 §6 跨入口跟踪）**：本报告的 P04 与 VS-MCP-01 的 G04 分别保留各自证据；联验（隔离账号双域独立 data-steward、两端同主体、撤销后两端首读、图读取计数）尚未执行，由 VS-CONSOLE-01 验收负责人在 VS-MCP-01 环境可用时组织，完成前本项单列为未验证，不以 P04/G04 单独结果代替。
- **浏览器级分阶段故障注入**：绑定可读但授权读取失败、后续页中断的浏览器级演练未执行（CLI 级整体停服已验，分阶段语义由单元故障注入覆盖）。
- **JWKS 轮换、`nbf`、aud/azp 组合矩阵**：沿用 VS-AUTH-02 的可控时钟单测覆盖结论，未在本入口 live 复测。
- **P04 移组场景**（可信任配置移除组后原令牌仍有效）：由 `local-profile-api` 规格与 `review_grants` 的组解析语义覆盖（单测），浏览器级演练未单独执行。

## 8. 资源清单

- 新增容器：`vs-console01-extenddb`（卷 `vs-console01-extenddb-data`）；复用 `coa-vs-auth02-keycloak`
- Keycloak 变更：`coa-local-web` 增加 `http://127.0.0.1:8911/authenticate/` 回调、Web Origin 与 `/` 退出地址（VS-AUTH-02 的 `8901/callback` 与 MCP 客户端保持不变）；调试期间临时开启的 Direct Access Grants 已恢复关闭
- 8 个验收账号（admin/eve/alice/bob/carol/david/frank/multi）及 `(iss, sub) → principal` 绑定保留供复测；bob 恢复为组+直接双来源
- 清理：`docker rm -f vs-console01-extenddb && docker volume rm vs-console01-extenddb-data`；Keycloak 按 `scripts/vs-auth-02/keycloak/cleanup.sh`；Web/API 进程 Ctrl-C

## 9. 复现命令

```bash
# 1) 环境
export COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=…
scripts/vs-auth-02/keycloak/prepare.sh
uv run python scripts/vs-console-01/prepare_env.py --test-password "$COA_VSAUTH02_TEST_PASSWORD"

# 2) 本地 API（8912）
env COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 \
  COA_AUTH_REGION=us-east-1 COA_AUTH_ROLES_TABLE=coa-poc-roles \
  COA_AUTH_RRM_TABLE=coa-poc-resource-role-mappings \
  COA_AUTH_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  COA_AUTH_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
  uv run coa-local-api --host 127.0.0.1 --port 8912 --web-origin http://127.0.0.1:8911 \
  --oidc-config scripts/vs-console-01/acceptance/out/oidc-config.json \
  --trust-config scripts/vs-console-01/acceptance/out/trust.json \
  --namespaces-table coa-console-namespaces \
  --openapi-dir smithy-generated/openapi/openapi \
  --audit-jsonl scripts/vs-console-01/acceptance/out/audit.jsonl

# 3) 原生控制台（8911，本地启动器）
cp packages/web-app/runtime-config.local.example.json packages/web-app/runtime-config.local.json
node scripts/vs-console-01/run-local-web.mjs

# 4) P01–P04
COA_CONSOLE_URL=http://127.0.0.1:8911 COA_CONSOLE_PASSWORD="$COA_VSAUTH02_TEST_PASSWORD" \
  COA_AUTH_ENDPOINT=http://127.0.0.1:18080 \
  pnpm --filter coa-web-app exec playwright test -c tests/vs-console-01
```
