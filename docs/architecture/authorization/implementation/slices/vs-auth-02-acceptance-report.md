# VS-AUTH-02 本地 OIDC 集成验收报告

- **日期**：2026-12-20
- **分支 / 提交**：`dev/v0.4.0`，验收修复提交 `b2ba90b`（apply 主体见 `5dc8586`→`7221d4e`）
- **环境**：Keycloak `quay.io/keycloak/keycloak:26.4.7`（容器 `coa-vs-auth02-keycloak`，仅监听 `127.0.0.1:8081`）；ExtendDB `extenddb/extenddb-dev@sha256:fb4222ea…`（容器 `vs-auth02-extenddb`，仅监听 `127.0.0.1:18080`，卷 `vs-auth02-extenddb-data`）
- **被测入口**：回环验收探针 `run_vs_auth02_probe.py` → `LocalAccessTokenValidator` → `OidcIdentityProvider` → `AuthorizationService.require`（与受控 stdio、默认入口共用同一授权链）

## 结论

6.1–6.4 集成验收全部通过：真实 Keycloak 授权码 + PKCE 登录、真实 ExtendDB 绑定判定、按设计第 5 节的 HTTP/reject_layer/调用计数逐项核对、I01–I06 全覆盖（真实联调与故障注入分别标注）、回归全绿、Smithy 契约未变、`openspec validate --strict` 通过。验收后环境已按资源清单清理（见末节）。

## 6.1 主链路（I01，真实联调）

两个客户端（`coa-local-web`、`coa-local-mcp`）分别完成真实登录，同一用户（`vs-auth02-acceptance`）：

- 访问令牌声明：`iss=…/realms/coa-local-test`、`aud=coa-local-api`、`azp=发起登录的客户端 ID`、`coa_token_use=access`；ID Token 无该声明（`id_token_use=None`）。
- `sub=837c6e6f-7303-4169-a7e2-2faf6482d6b5` 与预绑定行（`PK=…coa-local-test, SK=837c6e6f… → bob`）一致。
- 零售 `11111111-…`：HTTP 200 `allowed`，`binding_reads=1, base_reads=1, candidate_reads=1, probe_calls=1`。
- 物流 `22222222-…`：HTTP 403 `cedar-denied`（`NAMESPACE_UNAVAILABLE`），`probe_calls=0`。
- 受控 stdio 组件链对照决策一致（见 group5 回归）。

## 6.2 复测矩阵（I01–I06）

| 项 | 前置条件 | 实际结果 | 读取/写入计数 | 类别 |
|---|---|---|---|---|
| I01 | 双客户端真实登录 + 预绑定 | 见上节，零售允许/物流拒绝 | 允许 1/1/1 探针 1；拒绝探针 0 | 真实联调 |
| I02 缺失 Authorization | 无头请求 | 401 `authentication-failed`（`missing_bearer`） | 0/0/0 探针 0 | 真实联调 |
| I02 乱码令牌 | `Bearer not-a-jwt` | 401（`malformed_token:Not enough segments`） | 0/0/0 探针 0 | 真实联调 |
| I02 签名篡改 | 末位字符替换 | 401（`Invalid crypto padding`） | 0/0/0 探针 0 | 真实联调 |
| I02 ID Token 当访问令牌 | 真实 id_token | 401（audience mismatch，且无 `coa_token_use`） | 0/0/0 探针 0 | 真实联调 |
| I02 非 Bearer 方案 | `Basic <access>` | 401（`malformed_bearer`） | 0/0/0 探针 0 | 真实联调 |
| I02 过期令牌 | 同一令牌过期前 200，`exp=T+300s` 过后复测 | 401 `token_expired` | 0/0/0 探针 0 | 真实联调 |
| I03 同用户/同邮箱、不同 issuer | alt realm `coa-local-alt` 登录，同用户名同邮箱、不同 `sub` | 403 `identity-denied`（`identity_not_bound`），不借用邮箱或跨 issuer 绑定 | binding 1，base/candidate 0，探针 0 | 真实联调 |
| I04 主体禁用 | trust 配置 `bob.enabled=false` 重启探针实例 | 403 `identity-denied`（`principal_disabled_or_removed:bob`） | binding 1，base/candidate 0，探针 0 | 真实联调 |
| I05 并发绑定 | 两进程同时向同一 `(issuer, sub)` 绑定 carol / bob | 仅一方成功（`created`），另一方 `BindingConflictError: identity already bound to 'carol'`；胜者重试幂等 `idempotent=true` 且保留原 `bound_by/created_at` | 条件写入一胜一冲突 | 真实联调（真实 ExtendDB 双写者） |
| I05 读回失败不误报 | — | 单测覆盖（`test_bind_conflict_with_unreadable_row_reports_unavailable`） | — | 单测 |
| I06 绑定不可读 | 故障注入：`docker stop vs-auth02-extenddb` | 连续两次 503 `service-unavailable`（`binding read error: Could not connect…`），不使用旧绑定 | binding 1，其余 0，探针 0 | 故障注入 |
| I06 恢复 | `docker start` 后再请求 | 200 `allowed`（1/1/1 探针 1） | — | 真实联调 |

**撤权与移组（4.4，真实联调）**：基线 200 → `coa-auth group member --group retail-stewards --user-id bob --remove` 后**立即**请求 403 `cedar-denied`（binding 1，candidate/base 0，探针 0，无等待、无清缓存）→ 重新加入后立即恢复 200（1/1/1 探针 1）。

## 6.3 回归汇总

| 检查 | 结果 |
|---|---|
| `uv run pytest packages/mcp-server/tests/unit -q` | 866 passed / 2 skipped |
| `pnpm nx run mcp-server:lint`（ruff + format + mypy） | 通过（修复本 change 遗留的 5 处 ruff 与 2 处 mypy） |
| `pnpm nx run coa-web-app:lint` + `vitest run` | lint 通过；vitest 327 文件 5081 用例全过 |
| `coa-web-app:build` | 失败，**预存问题**：`step-labels.ts` 的 Cypher 标签来自并行 change `vs02-neo4j-order-query`（提交 `310acbb`），vs-auth-02 未触碰 web-app src |
| Playwright `tests/vs-auth-02`（独立配置，仅 `*.pw.ts`） | 6/6 通过：真实登录→探针 200、ID Token→401、回调完成无遗留待定状态、篡改 state 拒绝且不发起受保护请求、授权码重放被拒、取消登录无可用会话 |
| `uv run pytest scripts/agents -q` | 139 passed / 2 failed——失败为公共镜像缺 `ci/security-agent/template.yaml`（AGENTS.md 已记载的已知情形），与本 change 无关 |
| VS-AUTH-01 受控 stdio 复跑 `scripts/vs-auth-01/run_group5.py` | 12/12 场景符合预期（init、图集、工具收敛、零售/物流允许、跨域拒绝、analyst Cedar 拒绝、C07 双进程立即拒绝、恢复授权、未部署拒绝） |
| 默认入口回归 | `packages/mcp-server` 单测含默认入口用例（`test_server.py` 等），随全量单测通过 |
| Smithy 契约 | `git diff a4e39a5..HEAD -- models/` 为空，工作树干净，契约未变 |
| `pnpm exec openspec validate vs-auth-02-local-oidc --strict` | valid |

## 未验证项与后续入口责任

- **JWKS 轮换、`nbf`、aud/azp 组合矩阵的 live 复测**未执行，由可控时钟单测覆盖（3.3/3.4）；轮换演练归入后续运维验证。
- **「回调完成后 URL 无临时参数」**：该行为属真实 Web 应用的 `history.replaceState` 职责；本 change 交付的是验收探针与登录 harness，应用接线记为接入差异，由 VS-CONSOLE 后续变更承担。
- **I05 的读回失败不误报**、**受信任配置不可读 503** 等故障分支以单测为准。
- **MCP / Smithy 契约入口**（HTTP MCP、REST）对同一授权链的复用验收归 VS-MCP-01。

## 复现命令

```bash
# 1) Keycloak 测试 realm（凭据经环境变量注入，仅回环）
COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=… \
  scripts/vs-auth-02/keycloak/prepare.sh

# 2) 绑定表与预绑定（真实 ExtendDB 在 127.0.0.1:18080）
coa-auth oidc init
coa-auth oidc bind --issuer http://127.0.0.1:8081/realms/coa-local-test \
  --subject <sub> --user-id bob --operator <operator> \
  --oidc-config <trusted-issuers.json>

# 3) 真实登录取令牌
.venv/bin/python scripts/vs-auth-02/acceptance/login.py login \
  --realm coa-local-test --client coa-local-web > token.json

# 4) 验收探针（8911）与请求
run_vs_auth02_probe --port 8911 --oidc-config <trusted> \
  --trust-config scripts/vs-auth-02/acceptance/trust.json \
  --audit-jsonl audit.jsonl
curl -H "Authorization: Bearer $TOK" \
  http://127.0.0.1:8911/_verify/namespaces/11111111-1111-4111-8111-111111111111

# 5) 浏览器验收（独立 Playwright 配置，仅收集 *.pw.ts）
pnpm --filter coa-web-app exec playwright test -c tests/vs-auth-02

# 6) 回归
uv run pytest packages/mcp-server/tests/unit -q
pnpm nx run mcp-server:lint
pnpm nx run coa-web-app:lint && (cd packages/web-app && pnpm exec vitest run)
```

## 环境清理记录

验收完成后已执行：终止回环探针进程（8911/8903/8912/8913 实例）；`scripts/vs-auth-02/keycloak/cleanup.sh` 移除 Keycloak 容器（realm 数据仅存于容器内，随之清除）；移除 `vs-auth02-extenddb` 容器与卷 `vs-auth02-extenddb-data`、清空绑定表测试数据（含竞态行与 realm 重建前的旧 `sub` 行）；删除 `/tmp/vs-auth02-*` 临时令牌与环境文件。既有环境（`coa-vs01-retail-neo4j-1`、两个 Fuseki 容器等）核验未受影响。
