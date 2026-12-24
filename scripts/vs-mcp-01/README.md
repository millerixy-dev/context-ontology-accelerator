# VS-MCP-01 本地 HTTP MCP 联调环境

对应 [VS-MCP-01 切片设计](../../docs/architecture/authorization/implementation/slices/vs-mcp-01.md)与
[openspec change `vs-mcp-01-local-http-discovery`](../../openspec/changes/vs-mcp-01-local-http-discovery/proposal.md)。
本目录提供独立客户端示例与联调驱动；G01–G06 验收需要真实 Keycloak、ExtendDB 与 Fuseki 环境。

## 组件

- `local_client.py` — 独立本地客户端示例：每用户独立登录上下文（授权码 + PKCE S256、
  state/nonce/回调校验、回调端口 `http://127.0.0.1:8902/callback` 登录期间占用、完成后释放）、
  每请求附加当前访问令牌、显式刷新（接受轮换刷新令牌）、续期失败或切换账号即清理会话，
  禁止自动重试。
- `acceptance/` — G01–G06 验收驱动与按请求计量观察器（随验收执行补齐）。

## 环境准备

> 完整环境构成（容器/镜像/端口/卷/凭据治理）见 [env/ENVIRONMENT.md](env/ENVIRONMENT.md)；
> 与验收运行态一致的容器编排见 [env/compose.yaml](env/compose.yaml)。

1. **Keycloak**：复用 [VS-AUTH-02 realm 登记](../vs-auth-02/keycloak/realm-coa-local-test.json)
   （`coa-local-mcp` 回调 `http://127.0.0.1:8902/callback`、`coa-local-api` Web 客户端）。
2. **ExtendDB / 绑定与授权表**：复用 [VS-AUTH-01 隔离夹具](../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py)，
   按 `COA_AUTH_*` 变量装配端点。
3. **本地模型状态与只读 Fuseki**：复用 VS-AUTH-01 双域联调产物（零售/物流双部署、同一 Order IRI、不同属性）。
4. **用户与授权**：显式绑定 Alice（零售 Owner，依赖已核验邮箱）、David（物流直接 steward）、
   Bob（零售 `retail-stewards` 组），重跑需幂等。

## 启动服务

```bash
export COA_AUTH_ENDPOINT=http://127.0.0.1:18080
export COA_AUTH_ENDPOINT_PORT=18080
export COA_AUTH_REGION=us-east-1
export COA_AUTH_ROLES_TABLE=coa-poc-roles
export COA_AUTH_RRM_TABLE=coa-poc-resource-role-mappings
export COA_AUTH_ACCESS_KEY_ID=... COA_AUTH_SECRET_ACCESS_KEY=...
export COA_VS01_READER_USER=... COA_VS01_READER_PASSWORD=...

cd packages/mcp-server
uv run coa-local-http-mcp \
  --port 8901 \
  --oidc-config scripts/vs-auth-02/keycloak/oidc-trusted-config.json \
  --trust-config <本地主体配置> \
  --state <模型状态目录> \
  --audit-jsonl /tmp/vs-mcp-01-audit.jsonl
```

启动失败必须在监听前发生（非回环 `--host`、缺失可信配置、状态目录、只读凭据、
未登记的 `--mcp-allowed-client`、冲突表名）。停止用 SIGTERM/SIGINT，进程退出码 0 并释放端口。

## 客户端登录与调用

```bash
cd scripts/vs-mcp-01
python local_client.py \
  --issuer http://127.0.0.1:8081/realms/coa-local-test \
  --mcp-url http://127.0.0.1:8901/mcp \
  --namespace 11111111-1111-4111-8111-111111111111
```

每个用户运行一次 `local_client.py` 即使用独立登录上下文；浏览器登录依次占用回调端口。

## 浏览器实测（tasks 4.1 / 4.2）

`browser_tests.py` 按验收项逐条驱动真实浏览器（自动打开 Keycloak 登录页，
8902 回调监听用后即释放），每项打印 `PASS`/`FAIL` 与原因：

```bash
cd scripts/vs-mcp-01
# 4.1 —— 八个测试项中前五个为浏览器实测
python browser_tests.py success          # alice 登录 → tools/list + describe_schema 零售
python browser_tests.py cancel           # 登录页取消/关标签 → 不建立可用身份
python browser_tests.py redirect-mismatch  # 未注册回调地址 → Keycloak 拒绝页, 无回调
python browser_tests.py state-mismatch   # 客户端故意持错误 state → 拒绝回调不换码
python browser_tests.py nonce-mismatch   # 客户端故意持错误 nonce → 换码后 id_token 校验拒绝
# 4.2 —— 刷新与账号隔离
python browser_tests.py refresh-ok       # 登录 → 调用 → 刷新 → 再调用(令牌已轮换)
python browser_tests.py refresh-failure  # 注入坏刷新令牌 → 凭据清空, 不发送旧令牌
python browser_tests.py account-switch   # alice 登录→关闭→david 登录, 旧凭据不残留
```

负项用例由驱动故意注入错误（state/nonce 期望值、损坏刷新令牌、未注册回调），
浏览器侧只需正常登录或取消；凭据全程仅存于进程内存。

## 验收（G01–G06）

按 [切片设计第 6 节](../../openspec/changes/vs-mcp-01-local-http-discovery/design.md)执行，
逐项记录版本、复现命令、真实联调与注入证据、停止位置与未验证项，
汇总到 `docs/architecture/authorization/` 的验收报告。
