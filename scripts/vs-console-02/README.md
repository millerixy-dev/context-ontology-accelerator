# VS-CONSOLE-02 验收环境

Namespace 管理扩展的隔离验收环境：共享 VS-AUTH-02 Keycloak realm 与 ExtendDB 端点，
隔离本切片自有的 Namespaces 表、LocalControl 状态目录与产物目录。

## 资源清单

| 资源 | 值 | 归属 |
|---|---|---|
| ExtendDB | `http://127.0.0.1:18080`（容器 `vs-console01-extenddb`，卷 `vs-console01-extenddb-data`）| 共享（VS-CONSOLE-01 生命周期）|
| Keycloak | `http://127.0.0.1:8081`（容器 `coa-vs-auth02-keycloak`，realm `coa-local-test`）| 共享（VS-AUTH-02 生命周期）|
| Namespaces 表 | `coa-console-02-namespaces` | 本切片 |
| Roles 域内副本 | `coa-poc-roles` 的 `NS#<retail/logistics uuid>/ROLE#<四角色>`（模板分区归 coa-auth）| 本切片 |
| 策略/授权/绑定 | `coa-poc-roles`、`coa-poc-resource-role-mappings`（7 策略 8 授权）、8 账号绑定 | 共享（coa-auth / VS-CONSOLE-01）|
| LocalControl 状态 | `scripts/vs-console-02/acceptance/state/control.sqlite3` | 本切片 |
| 产物/审计 | `scripts/vs-console-02/acceptance/out/` | 本切片 |
| 本地 API | `127.0.0.1:8913`（管理模式，8912 留给 Profile 只读对照）| 本切片 |

身份矩阵（共享 realm，本切片只读校验）：admin=平台管理员（创建者）、frank=已核验预绑定的普通
Owner（N01 被指定人）、eve=平台查看者（N02 负例）、alice=retail 域 Owner（N02 负例）、
bob/carol/david/multi=Profile 回归。

## 准备

```bash
export COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=…   # 会话环境，不落盘
uv run python scripts/vs-console-02/prepare_local_env.py                   # 幂等；重复执行安全
```

脚本行为：复用运行中的容器（缺则按共享镜像启动，绝不删除）；只读校验 8 个账号；
幂等 `coa-auth init`（7 策略 8 授权不变）；创建/补齐 `coa-console-02-namespaces`
（元数据含 `owner` 字段——VS-CONSOLE-01 夹具刻意缺失，本切片补齐）与 Roles 表域内副本；
写 oidc-config/trust.json；建 LocalControl 状态；写 `env.json` 清单。
已实测：连续执行两遍，策略/授权/绑定/用户全部不变。

## 本地 API 启动（管理模式）

```bash
env COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 \
  COA_AUTH_REGION=us-east-1 COA_AUTH_ROLES_TABLE=coa-poc-roles \
  COA_AUTH_RRM_TABLE=coa-poc-resource-role-mappings \
  COA_AUTH_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
  COA_AUTH_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY AWS_REGION=us-east-1 \
  uv run coa-local-api --host 127.0.0.1 --port 8913 --web-origin http://127.0.0.1:8911 \
  --oidc-config scripts/vs-console-02/acceptance/out/oidc-config.json \
  --trust-config scripts/vs-console-02/acceptance/out/trust.json \
  --namespaces-table coa-console-02-namespaces \
  --openapi-dir smithy-generated/openapi/openapi \
  --enable-namespace-management --control-state-dir scripts/vs-console-02/acceptance/state \
  --audit-jsonl scripts/vs-console-02/acceptance/out/audit.jsonl
```

回退：去掉 `--enable-namespace-management` 重启，POST /namespaces 恢复 405，
已提交空间、授权、意图与 SQLite 映射全部保留。

## 清理

```bash
bash scripts/vs-console-02/cleanup.sh
```

只删除本切片拥有的数据：`coa-console-02-namespaces` 全部行、Roles 表两个夹具域分区下的
四个副本行、状态目录与产物目录。容器、realm 用户、绑定、策略、授权、共享卷一律不动。

## 验收运行（N01–N07）

```bash
# 1) 本地 API（8913，管理模式；8912 可同时跑只读对照）
#    见上方「本地 API 启动」；审计写 scripts/vs-console-02/acceptance/out/audit.jsonl
# 2) 原生控制台（8911）
cp packages/web-app/runtime-config.local.example.json packages/web-app/runtime-config.local.json
#    确认 localNamespaceManagement: true
node scripts/vs-console-01/run-local-web.mjs
# 3) UI 冒烟 + N01–N07（真实登录，口令经环境变量注入）
export COA_CONSOLE_PASSWORD="$COA_VSAUTH02_TEST_PASSWORD"
pnpm --filter coa-web-app exec playwright test -c tests/vs-console-02
# 4) 服务端驱动用例与证据
uv run python scripts/vs-console-02/verify_extenddb.py
```

运行说明：浏览器用例按用例改写 runtime-config（helpers.ts 的 stubRuntimeConfig）
以切换管理模式，不改动启动器文件；服务重启、进程终止与停库注入由 N05/N06/N07
驱动脚本控制；所有证据落 acceptance/out/，口令不落盘。
