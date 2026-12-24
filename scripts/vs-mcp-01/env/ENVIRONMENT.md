# VS-MCP-01 切片环境完整记录

> **状态（2026-12-20 18:47）：环境已拆除。** 三个容器、两个数据卷
> （`vs-mcp01-extenddb-data`、`vs-auth01-g5-fuseki-load-data`）与 8901 服务进程均已移除，
> 四个端口（8081/18080/13033/8901）已释放；验收证据文件（`acceptance/out/`）保留。
> 当前复活环境的唯一路径为第 3 节的 `prepare_env.py` 全量重建（第 2 节 compose 的
> 「复用现有卷」路径随卷删除而失效，全新卷需重新装表/装图）。VS01 共享容器未受影响。

> 记录 2026-12-20 验收运行态的完整环境配置。本文与 `env/compose.yaml`（由
> `docker inspect` 三个在役容器逐项提取生成）一起构成环境的可复现定义。
> 切片文档索引：[README](../README.md) · [验收报告](../../../docs/architecture/authorization/implementation/slices/vs-mcp-01-acceptance-report.md) · [切片设计](../../../docs/architecture/authorization/implementation/slices/vs-mcp-01.md)

## 1. 拓扑总览

| 组件 | 容器名 | 镜像（digest 锁定） | 端口 | 数据位置 | 用途 |
|---|---|---|---|---|---|
| Keycloak 26.4.7 | `coa-vs-auth02-keycloak` | `quay.io/keycloak/keycloak:26.4.7` | 127.0.0.1:8081→8080 | 容器内（realm 由只读绑定导入，账号由脚本幂等重建） | 真实 OIDC 签发方（realm `coa-local-test`） |
| ExtendDB（授权存储） | `vs-mcp01-extenddb` | `extenddb/extenddb-dev@sha256:fb4222ea…` | 127.0.0.1:18080→18080 | 卷 `vs-mcp01-extenddb-data`（sqlite） | 角色/策略/授权/OIDC 绑定表 |
| Fuseki（只读图） | `vs-auth01-g5-fuseki-online` | `openmetadata/fuseki@sha256:f1ea0494…` | 127.0.0.1:13033→3030 | 卷 `vs-auth01-g5-fuseki-load-data`（TDB2） | 双域已装载图集（retail=3 / logistics=2） |
| 本地 HTTP MCP | 宿主进程（非容器） | — | 127.0.0.1:8901 | `acceptance/out/state`（LocalControl 状态） | 被测服务 `coa-local-http-mcp` |
| 登录回调 | 宿主进程 | — | 127.0.0.1:8902 | 仅登录期间监听，用后即释放 | OIDC redirect_uri |

所有端口仅绑定回环；与既有环境（VS01 Fuseki 双槽 3031/3032、VS-AUTH-01 g5 默认 13031）完全隔离，互不触碰。

## 2. compose 用法（复用现有验收数据卷）

```bash
cd /Users/liji/workspace/semanticFabric/context-ontology-accelerator
COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=… \
  docker compose -f scripts/vs-mcp-01/env/compose.yaml up -d
```

- 两个口令通过 shell 环境变量注入（compose 内 `:?required` 强制），**任何口令都不写入仓库**。
- 卷名与在役卷一致（`vs-mcp01-extenddb-data`、`vs-auth01-g5-fuseki-load-data`），`up` 直接复用现有表数据与已装图集，即恢复验收当时状态。
- Fuseki 配置目录 `scripts/vs-mcp-01/acceptance/out/fuseki/`（`shiro.ini`、`coa-online.ttl`、`coa-deploy.ttl`）为 `prepare_env.py` 生成物，以只读绑定挂载；凭据：只读账号 `coa-reader`、部署账号 `coa-deploy`（口令 `g5-reader-acceptance` / `g5-deploy-acceptance`，g5 夹具固定值）。
- ExtendDB 使用 DynamoDB 文档示例凭据对 `AKIAIOSFODNN7EXAMPLE` / `wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY`——仅为 SigV4 签名占位（dev 镜像硬性要求），非真实凭据。
- 健康探针由镜像自带定义（容器状态 healthy），compose 无需额外配置。

## 3. 全新环境路径（权威流程 = prepare_env.py）

从零重建请勿手写容器参数，直接运行幂等脚本（容器名与本 compose 一致，脚本会接管重建）：

```bash
COA_VSAUTH02_ADMIN_PASSWORD=… COA_VSAUTH02_TEST_PASSWORD=… \
  uv run python scripts/vs-mcp-01/prepare_env.py --test-password <会话内生成的一次性口令>
```

按顺序完成（全部幂等，重跑输出 `idempotent=True`）：

1. 清理残留的同名容器/产物，生成一次性测试口令；
2. `coa-auth init`：装 7 策略 / 8 授权（表：`coa-poc-roles`、`coa-poc-resource-role-mappings`；绑定表 `coa-poc-oidc-bindings`）；
3. 生成并写盘 `trust.json`（8 主体）与 `oidc-config.json`（issuer/JWKS）；
4. 双域 LocalControl 状态 + 只读 Fuseki（loader 容器装图后换 sealed online 容器，共享 TDB2 卷）；
5. Keycloak 三账号 alice/david/bob（补 firstName/lastName/email 避免 KC 26.4 VERIFY_PROFILE）+ `oidc bind` 三个 `iss+sub → 本地主体` 绑定；
6. 输出 `acceptance/out/env.json`（后续驱动的单一配置来源）。

> 注意：账号/绑定/表/图之外，Keycloak 的 `admin`/`multi`（G03 使用）由 `acceptance/g03.py` 幂等创建；G02/G03 的临时注入（audience mapper、限制组）由驱动自动清理。

## 4. 服务进程与凭据治理

| 项 | 值 | 存放位置 |
|---|---|---|
| 测试口令（alice/david/bob/admin/multi） | 会话随机生成 | 仅 shell 会话 + Keycloak 容器环境变量；**不落盘**（已核验仓库内无泄漏） |
| g5 夹具固定口令 | `g5-reader-acceptance` / `g5-deploy-acceptance` | `run_group5.py` 常量（公开夹具值） |
| ExtendDB SigV4 占位对 | `AKIAIOSFODNN7EXAMPLE` 对 | 文档示例值（env.json 记录） |
| Keycloak lifespan | accessTokenLifespan=300s（G02 曾临时改 1s 并已恢复） | realm 配置 |

MCP 服务启动（后台）：

```bash
cd packages/mcp-server
COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 \
COA_AUTH_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE \
COA_AUTH_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY \
COA_VS01_READER_USER=coa-reader COA_VS01_READER_PASSWORD=g5-reader-acceptance \
uv run coa-local-http-mcp --port 8901 \
  --oidc-config ../../scripts/vs-mcp-01/acceptance/out/oidc-config.json \
  --trust-config ../../scripts/vs-mcp-01/acceptance/out/trust.json \
  --state ../../scripts/vs-mcp-01/acceptance/out/state \
  --audit-jsonl ../../scripts/vs-mcp-01/acceptance/out/audit.jsonl
```

关键环境变量速查：

| 变量 | 作用 |
|---|---|
| `COA_AUTH_ENDPOINT` / `COA_AUTH_ENDPOINT_PORT` | ExtendDB 端点（授权读取；G06 验证了失败映射与"不切换端点"） |
| `COA_AUTH_ACCESS_KEY_ID` / `COA_AUTH_SECRET_ACCESS_KEY` | DynamoDB 签名占位对 |
| `COA_VS01_READER_USER` / `COA_VS01_READER_PASSWORD` | Fuseki 只读凭据 |
| `COA_AUTH_TRUST_CONFIG` | 本地可信主体文件（CLI/G05 stdio 使用） |

## 5. Keycloak realm 要点（coa-local-test）

- clients：`coa-local-mcp`（redirect `http://127.0.0.1:8902/callback`，MCP 路由 azp 白名单成员）、`coa-local-web`（redirect `http://127.0.0.1:8901/callback`，**不在** MCP 白名单）；
- 账号：alice（email 授权路径）、david（直接 steward·物流）、bob（唯一组授权 retail-stewards·零售，G04 撤销对象）、admin/multi（G03 双域/域限制）、vs-auth02-acceptance（未绑定 403 对照）；
- realm 导入文件：`scripts/vs-auth-02/keycloak/realm-coa-local-test.json`（容器内 `/opt/keycloak/data/import/realm.json`）。

## 6. 常用操作

```bash
# 健康自检
curl -fsS http://127.0.0.1:13033/$/ping
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/realms/coa-local-test/.well-known/openid-configuration
nc -z 127.0.0.1 18080 && nc -z 127.0.0.1 8901

# 验收驱动（真实登录 + 取证；缺证据即失败）
uv run python scripts/vs-mcp-01/acceptance/g0{1,2,3,4,5,6}.py
# 浏览器实测（4.1/4.2）
uv run python scripts/vs-mcp-01/browser_tests.py <case>

# 环境拆除（含卷）——既有 VS01 容器不受影响
docker compose -f scripts/vs-mcp-01/env/compose.yaml down -v
```

## 7. 数据与契约边界

- 既有共享资源未被本切片修改：VS01 Fuseki 双槽容器、VS-AUTH-02 原验收容器/表/卷全部保留。
- G02/G03 的 realm 注入均已在驱动内自动移除并复核（audience mapper、限制组/mapper）。
- 本 compose 与 `prepare_env.py` 互为备份：compose 恢复**数据态**，prepare_env 重建**全量环境**（含账号与绑定）。
