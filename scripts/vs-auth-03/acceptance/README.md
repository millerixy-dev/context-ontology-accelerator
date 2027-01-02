# VS-AUTH-03 双平台验收

`run_matrix.py` 用一条命令驱动 Keycloak 与 Casdoor 两套配置的完整矩阵；`--serve` 为浏览器验收保持一个同时登记两个签发方的探针。`run_mcp.py` 用同一套夹具启动真实 `coa-local-http-mcp`，核对 MCP 路由自身的守卫与授权。

## 前置

- `scripts/vs-auth-02/keycloak/prepare.sh` 已启动 `coa-vs-auth02-keycloak`（`http://127.0.0.1:8081`）
- `scripts/vs-auth-03/casdoor/prepare.sh` 已启动 `coa-vs-auth03-casdoor`（`https://127.0.0.1:18443`），状态目录默认 `~/.coa-vs-auth03-casdoor`
- ExtendDB 端点（默认 `http://127.0.0.1:18080`）可达

## 会话环境变量（不落盘）

```bash
export COA_VSAUTH02_ADMIN_PASSWORD=…    # Keycloak master realm admin
export COA_VSAUTH02_TEST_PASSWORD=…     # Keycloak 验收账号统一口令
export COA_VSAUTH03_TEST_PASSWORD=…     # Casdoor init data 用户口令
export COA_AUTH_ACCESS_KEY_ID=… COA_AUTH_SECRET_ACCESS_KEY=…
```

可选覆盖：`COA_KEYCLOAK_BASE`、`COA_VSAUTH03_CASDOOR_BASE`、`COA_VSAUTH03_STATE`、`COA_VSAUTH03_PROBE_PORT`、`COA_VSAUTH03_BROWSER_PROBE_PORT`、`COA_VSAUTH03_MCP_PORT`，以及 `COA_AUTH_*` 端点与表名。

## 运行

```bash
uv run --locked python scripts/vs-auth-03/acceptance/run_matrix.py
uv run --locked python scripts/vs-auth-03/acceptance/run_matrix.py --serve   # 浏览器验收期间保持
uv run --locked python scripts/vs-auth-03/acceptance/run_mcp.py              # HTTP MCP 路由
```

`run_mcp.py` 默认使用 `acceptance/out/state` 作为模型状态目录。该目录没有 `control.sqlite3` 且本机没有 Fuseki 端点时，获准调用会在授权通过后停在发现阶段（审计记录 `decision=ALLOWED`、`reject_layer=discovery-failed`），摘要的 `authorized_but_discovery_failed` 列出这些用例；数据读取阶段需要另行提供 `--state` 与 Fuseki。

## 浏览器验收

在 `--serve` 探针就绪后运行（Playwright 固定 1.61.0；Casdoor 的自签 CA 由 `playwright.config.ts` 注入 `NODE_EXTRA_CA_CERTS`，可用 `COA_VSAUTH03_CASDOOR_CA` 覆盖）：

```bash
cd packages/web-app && mise exec -- pnpm exec playwright test -c tests/vs-auth-03
```

Casdoor 用例使用已登记的 MCP 客户端回调（`http://127.0.0.1:8902/callback`）：Web 客户端回调是正在运行的 Web 应用，会在验收进程换取令牌前消费一次性授权码。Web 客户端的 Casdoor 令牌路径由 `run_matrix.py` 覆盖。

## 对共享夹具的改动

- 在 realm `coa-local-test` 幂等创建本切片自有的 `vs-auth03-acceptance` 用户，不改动 VS-AUTH-02 的验收用户
- 过期令牌用例把 `coa-local-web` 的 `access.token.lifespan` 临时改为 5 秒，登录后立即恢复原值
- 只写入本切片自有的主体 `vs-auth03`、零售域 `namespace-owner` 授权与本切片两个 `(issuer, subject)` 绑定行

## 输出

`acceptance/out/` 只含脱敏证据（状态码、拒绝层、读取计数），不提交。
