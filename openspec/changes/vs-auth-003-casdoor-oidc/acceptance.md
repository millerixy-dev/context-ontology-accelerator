# VS-AUTH-03 验收记录

任务 2.1：验收 Web 与 HTTP MCP 双配置。两个身份平台分别完成真实登录和授权域访问，错误令牌及跨域请求被拒，切回后原用户可访问。

结论：探针矩阵 28/28、HTTP MCP 路由 13/13、真实浏览器登录 8/8 全部通过；未验证范围见[未验证范围](#未验证范围)。规格侧的 D3 契约偏差（用途声明按签发方登记）仍待评审，本 change 不归档。

## 环境与版本

| 组件 | 实际值 |
| --- | --- |
| Keycloak | `quay.io/keycloak/keycloak:26.4.7`，realm `coa-local-test`，issuer `http://127.0.0.1:8081/realms/coa-local-test` |
| Keycloak 客户端 | `coa-local-web`（回调 `http://127.0.0.1:8901/callback`）、`coa-local-mcp`（回调 `http://127.0.0.1:8902/callback`），受众 `coa-local-api`，用途声明 `coa_token_use=access` |
| Casdoor | `casbin/casdoor:latest`（镜像创建 2027-01-01），issuer `https://127.0.0.1:18443`，JWKS `/.well-known/jwks`，组织 `coa-local-test`，用户 `alice` |
| Casdoor 客户端 | `coa-casdoor-web`（回调 `http://127.0.0.1:5173/authenticate/`）、`coa-casdoor-mcp`（回调 `http://127.0.0.1:8902/callback`），受众 `https://coa.local/api`（客户端携带 RFC 8707 `resource` 才成立），用途声明 `tokenType=access-token` |
| 授权后端 | ExtendDB `http://127.0.0.1:18080`，表 `coa-poc-roles`、`coa-poc-resource-role-mappings`、`coa-poc-oidc-bindings` |
| 主体与授权 | 主体 `vs-auth03`；`Namespace::11111111-1111-4111-8111-111111111111#User::vs-auth03 ROLE#namespace-owner`；跨域命名空间 `22222222-2222-4222-8222-222222222222` |
| 工具链 | Python 3.12.16、Playwright 1.61.0、oidc-client-ts 3.5.0、OpenSpec 2.3.0 |

## 复现命令

```bash
uv run --locked python scripts/vs-auth-03/acceptance/run_matrix.py            # 探针矩阵
uv run --locked python scripts/vs-auth-03/acceptance/run_matrix.py --serve    # 浏览器验收期间保持
uv run --locked python scripts/vs-auth-03/acceptance/run_mcp.py               # HTTP MCP 路由
cd packages/web-app && mise exec -- pnpm exec playwright test -c tests/vs-auth-03
```

会话环境变量与可选覆盖见 [scripts/vs-auth-03/acceptance/README.md](../../../scripts/vs-auth-03/acceptance/README.md)。证据只写入 `scripts/vs-auth-03/acceptance/out/`（已 gitignore），仅含状态码、拒绝层、决策码与读取计数。

## 探针矩阵（28/28）

探针与本地 API、HTTP MCP 守卫共用同一条授权链（令牌校验器 → OIDC 身份提供者 → Cedar 授权服务）。每次登录都是真实的授权码 + PKCE S256 交换。

| 用例 | Keycloak | Casdoor |
| --- | --- | --- |
| 未绑定主体访问已授权域 | 403 identity-denied（binding_reads=1，probe_calls=0） | 403 identity-denied（binding_reads=1，probe_calls=0） |
| Web 客户端访问已授权域 | 200 allowed | 200 allowed |
| MCP 客户端访问已授权域 | 200 allowed | 200 allowed |
| 跨域访问 | 403 cedar-denied（probe_calls=0） | 403 cedar-denied（probe_calls=0） |
| 缺少 Authorization | 401 authentication-failed（binding_reads=0） | 401 authentication-failed（binding_reads=0） |
| 非 JWT 令牌 | 401（binding_reads=0） | 401（binding_reads=0） |
| 篡改签名 | 401（binding_reads=0） | 401（binding_reads=0） |
| ID Token 充当访问令牌 | 401（binding_reads=0） | 401（binding_reads=0） |
| 非 Bearer 方案 | 401（binding_reads=0） | 401（binding_reads=0） |
| 重复 Authorization | 401（binding_reads=0） | 401（binding_reads=0） |
| 另一签发方的令牌 | 401（binding_reads=0） | 401（binding_reads=0） |
| 客户端 ID 退化为受众（不带 `resource`） | 不适用 | 401（binding_reads=0） |
| 过期令牌 | 401（binding_reads=0） | 未执行 |
| JWKS 不可达且无有效缓存 | 503 service-unavailable（binding_reads=0） | 503 service-unavailable（binding_reads=0） |
| 切回 Keycloak 后原用户访问已授权域 | 200 allowed | — |
| 切回 Keycloak 后 Casdoor 令牌被拒 | 401（binding_reads=0） | — |

## HTTP MCP 路由（13/13）

真实 `coa-local-http-mcp` 进程，同时登记两个签发方，MCP 路由准入客户端为 `coa-local-mcp` 与 `coa-casdoor-mcp`，工具为 `tools/call describe_schema`。

| 用例 | Keycloak | Casdoor |
| --- | --- | --- |
| 缺少 Authorization | 401 authentication-failed | 401 authentication-failed |
| 重复 Authorization | 401 authentication-failed | 401 authentication-failed |
| 篡改签名 | 401 authentication-failed | 401 authentication-failed |
| Web 客户端令牌走 MCP 路由 | 401 authentication-failed（`client_not_permitted_for_mcp`） | 401 authentication-failed |
| MCP 客户端访问已授权域 | 200，审计 `decision=ALLOWED`，随后 `discovery-failed` | 200，审计 `decision=ALLOWED`，随后 `discovery-failed` |
| MCP 客户端跨域访问 | 200，`cedar-denied` / `NAMESPACE_UNAVAILABLE`，`probe_calls=0` | 200，`cedar-denied` / `NAMESPACE_UNAVAILABLE`，`probe_calls=0` |
| 客户端 ID 退化为受众（不带 `resource`） | 不适用 | 401 authentication-failed |

获准调用在授权通过后停在发现阶段：本机没有模型状态目录（`control.sqlite3`）与 Fuseki 端点，摘要字段 `authorized_but_discovery_failed` 列出这两条用例。授权边界本身已完整验证。

## 真实浏览器登录（8/8）

浏览器只渲染真实登录表单；OIDC 协议层在测试进程内用 `OidcClient` 运行（Node 22 提供 WebCrypto/fetch 与内存 Storage 垫片）。Casdoor 用例通过 Web 应用使用的同一原生 `resource` 设置传递 RFC 8707 指示。

| 用例 | 结果 |
| --- | --- |
| Keycloak 真实登录后访问已授权域（受众含 `coa-local-api`） | 200 |
| Keycloak 跨域请求 | 403 |
| Keycloak ID Token 充当访问令牌 | 401 |
| Casdoor 携带 `resource` 登录后访问已授权域（受众含 `https://coa.local/api`） | 200 |
| Casdoor 不带 `resource` 登录 | 401（受众退化为客户端 ID） |
| Casdoor 跨域请求 | 403 |
| Casdoor ID Token 充当访问令牌 | 401 |
| 切回：Casdoor 200 后 Keycloak 原用户仍 200 | 通过 |

## 决策点

1. **用途声明按签发方登记（D3，待规格评审）**：Casdoor 的自定义 Token attributes 与 Token fields 同时写入访问令牌和 ID Token，只有签发方按令牌类型写入的 `tokenType` 可区分两者。因此登记 `tokenType=access-token`，不配置任何自定义用途属性，ID Token（`tokenType=id-token`）仍为 401。
2. **独立 API 受众只由客户端 `resource` 成立**：令牌请求无需重复该参数；缺失时访问令牌受众退化为客户端 ID 并按 401 拒绝。
3. **Web 侧写入 oidc-client-ts 原生 `resource` 设置**（design 决策 5）：该设置只进入授权请求与静默续期，不进入授权码换令牌请求；缺省不传即旧行为，Keycloak 与既有部署不变。
4. **验收账号自持**：在 realm `coa-local-test` 幂等创建本切片自有的 `vs-auth03-acceptance` 用户，不改动 VS-AUTH-02 的验收用户。
5. **过期令牌用客户端属性覆盖**：两个 Keycloak 客户端都带 `access.token.lifespan=28800`，realm 级 `accessTokenLifespan` 对它们无效；用例把 `coa-local-web` 的该属性临时改为 5 秒，登录并断言过期后立即恢复原值。
6. **浏览器 Casdoor 用例改用已登记的 MCP 客户端回调**（`http://127.0.0.1:8902/callback`）：Web 客户端回调 `http://127.0.0.1:5173/authenticate/` 由正在运行的 Web 应用占用，会在验收进程换取令牌前消费一次性授权码。Web 客户端的 Casdoor 令牌路径由探针矩阵覆盖。
7. **不重建 VS-MCP-01 的发现环境**：其 Fuseki 数据卷已不存在，`scripts/vs-mcp-01/prepare_env.py` 会另起一个占用 18080 的 ExtendDB 并改动共享夹具，因此 MCP 数据读取阶段记为未验证。

## 未验证范围

- **Casdoor 真实过期令牌**：本轮未构造；过期拒绝由 Keycloak 用例覆盖，校验器对 `exp` 零容差且与签发方无关。
- **HTTP MCP 数据读取阶段**：获准调用在授权通过后停在发现阶段（无模型状态目录、无 Fuseki 端点），未产生业务读取。
- **Casdoor Web 客户端的真实浏览器回调**：见决策点 6；该路径的令牌与授权由探针矩阵覆盖。
- **Web 应用端到端登录**：`runtime-config.json` 提供 `resource` 时真实 Web 应用完成 Casdoor 登录的整链未在浏览器中执行；已验证的是 `OidcConfig.resource` 与 `RuntimeContext` 透传的单元测试，以及浏览器用例使用同一原生设置的等价路径。

## 对共享夹具的改动

- realm `coa-local-test` 新增本切片自有的 `vs-auth03-acceptance` 用户（幂等）。
- `coa-local-web` 的 `access.token.lifespan` 在单个用例内临时改为 5 秒并立即恢复。
- 只写入本切片自有的主体、零售域 `namespace-owner` 授权与两个 `(issuer, subject)` 绑定行。
- 观察记录：VS-AUTH-02 验收用户在 Keycloak 中的存储凭据与容器环境变量不一致（仅比较摘要，未输出取值），本切片未改动该用户。

## 检查与回归

- `uv run --locked ruff check` / `ruff format`：`scripts/vs-auth-03/acceptance/` 全部通过。
- `mise exec -- pnpm exec vitest run src/auth/OIDCProvider.test.ts src/components/RuntimeContext/RuntimeContext.test.tsx`（`packages/web-app`）：27 + 8 = 35 passed。
- `mise exec -- pnpm exec eslint --max-warnings 0`（改动源文件）无告警；`prettier --check` 全部通过。
- `uv run --locked python scripts/validate_agent_driven.py --change vs-auth-003-casdoor-oidc` 与 `mise exec -- pnpm exec openspec validate vs-auth-003-casdoor-oidc --strict`：见提交记录。
- 开闭核对：未新增校验器或本地模式分支；`OidcConfig.resource` 为可选字段，缺省行为与既有 Keycloak 部署不变；MCP 路由准入客户端仍由启动参数决定。
