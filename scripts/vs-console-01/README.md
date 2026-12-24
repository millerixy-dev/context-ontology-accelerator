# VS-CONSOLE-01 运行说明（本地控制台 Profile）

本目录与 `packages/web-app/tests/vs-console-01/` 共同构成切片验收的运行入口。
P01–P04 使用真实浏览器、真实 Keycloak 与真实 ExtendDB；所有凭据经环境变量注入，
不落盘、不进日志。默认端口：Web `8911`、本地 API `8912`、Keycloak `8081`、ExtendDB `18080`。

## 1. 准备隔离环境（任务 2.4、4.1）

```bash
export COA_VSAUTH02_ADMIN_PASSWORD=…   # Keycloak admin 引导口令
export COA_VSAUTH02_TEST_PASSWORD=…    # 测试用户口令（全部验收账号共用）

# 1) VS-AUTH-02 的隔离 Keycloak（realm coa-local-test）
scripts/vs-auth-02/keycloak/prepare.sh

# 2) 本切片环境：ExtendDB、信任配置、8 个绑定账号、Namespaces 夹具、
#    multi 双域字段覆盖、bob 个人+组同角色对照、coa-local-web 控制台回调登记
uv run python scripts/vs-console-01/prepare_env.py --test-password "$COA_VSAUTH02_TEST_PASSWORD"
```

脚本幂等：重复执行按主键 upsert，不覆盖既有绑定、角色、卷或用户数据。
产物 `scripts/vs-console-01/acceptance/out/env.json` 汇总本次环境（路径、主体、容器）。

## 2. 启动两个本地入口（任务 1.1、4.2）

```bash
# 端口被占用会明确报错并退出，不终止已有进程、不自动换端口
uv run coa-local-api \
  --host 127.0.0.1 --port 8912 \
  --web-origin http://127.0.0.1:8911 \
  --web-client-id coa-local-web \
  --oidc-config scripts/vs-console-01/acceptance/out/oidc-config.json \
  --trust-config scripts/vs-console-01/acceptance/out/trust.json \
  --namespaces-table coa-console-namespaces \
  --openapi-dir smithy-generated/openapi/openapi \
  --audit-jsonl scripts/vs-console-01/acceptance/out/audit.jsonl

# 原生 Web 控制台（本地启动器：校验 runtime-config.local.json、双端口预检、
# /local-api 前缀转发并剥离、/runtime-config.json 由本地配置服务）
cp packages/web-app/runtime-config.local.example.json packages/web-app/runtime-config.local.json
node scripts/vs-console-01/run-local-web.mjs
```

P02 需要 `runtime-config.local.json` 中的 `apiEndpoint` 恰为 `/local-api`、
`authority` 恰为回环 Keycloak 签发方；配置缺失或指向非预期来源时启动器直接退出。

## 3. 执行 P01–P04（任务 4.4、5.5、6.1–6.5）

```bash
export COA_CONSOLE_URL=http://127.0.0.1:8911
export COA_CONSOLE_PASSWORD="$COA_VSAUTH02_TEST_PASSWORD"
export COA_AUTH_ENDPOINT=http://127.0.0.1:18080

pnpm --filter coa-web-app exec playwright test -c tests/vs-console-01
```

- **P01**（profile.pw.ts）：multi 真实登录 → 右上角与 Profile 身份一致 → 刷新保持 →
  退出重登保持；网络审计仅出现四类 `/local-api` 控制面请求，无 AWS/MCP 主机。
- **P02**（p02-p04.pw.ts 第一例）：design §6 分页夹具把 grants 与 namespaces 的
  每页请求改写为 `maxResults=1`（保留 nextToken 与认证头，真实后端应答）；
  断言 multi 两域授权均在、R 域 `retail_orders`/`internal_cost` 可见、
  L 域 `logistics_shipments`/`driver_ssn` 不可见但授权行存在。
- **P03**（第二例）：multi 退出后同浏览器登录 frank，本人资料可见、授权与空间为空，
  上一账号内容不可见。
- **P04**（第三例）：独立进程 `coa-auth revoke` 撤销 bob 唯一组授权，写入确认后
  **立即**点击刷新，首次读取即不再显示；禁止等待、轮询、重登或清缓存。
  故障注入（6.5）按任务说明手动执行：`docker stop vs-console01-extenddb` 验证
  503 与恢复，页面在恢复后主动重读成功；结果记录进验收报告。

## 4. 证据与清理

- 审计 JSONL：`scripts/vs-console-01/acceptance/out/audit.jsonl`（脱敏：请求号、
  操作、状态、原因、阶段、主体别名、读取计数；无令牌/游标/邮箱）。
- 报告：`docs/architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md`。
- 清理：`scripts/vs-auth-02/keycloak/cleanup.sh` 移除 Keycloak 容器；
  `docker rm -f vs-console01-extenddb && docker volume rm vs-console01-extenddb-data`
  移除本切片 ExtendDB；Web/API 进程以 Ctrl-C 停止。Keycloak 中的账号与
  coa-local-web 控制台登记按验收报告的资源清单复核后保留或移除。
