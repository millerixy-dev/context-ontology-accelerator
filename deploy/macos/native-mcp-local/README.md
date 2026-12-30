# 原生 MCP 本地查询（native MCP local query）

`openspec/changes/vs-native-mcp-local-query` 的部署物：原生 Streamable HTTP MCP（`python -m coa_mcp`）以 `SCL_LOCAL_*` 启动装配接管 `describe_schema` 与显式 Cypher `query`，回环 Serve 独立复核并执行受控查询。工具清单、输入 Schema 与结果契约与默认原生构建完全一致。设计见 [design.md](../../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/design.md)，验收矩阵见 [acceptance.md](../../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/acceptance.md)。

## 组件边界

```mermaid
flowchart LR
    Client["MCP 客户端"]
    subgraph Mac["macOS 宿主机"]
        Native["原生 MCP · python -m coa_mcp<br/>原生工具注册 · SCL_LOCAL_* 本地分派"]
        Serve["coa-local-query-serve<br/>请求复核、模型核验、Tier 2 Cypher"]
        State[("VS01/VS02A 状态目录<br/>control.sqlite3 · 活动发布与激活记录")]
        Native -->|"验证身份 · Cedar 判权<br/>授权后转发本请求 Bearer"| Serve
        Native -->|读取活动发布| State
        Serve -->|读取活动发布与图源绑定| State
    end
    subgraph Docker["Docker 本地依赖"]
        Keycloak["Keycloak · OIDC"]
        Extend["ExtendDB · 绑定与授权"]
        Fuseki["Fuseki · 活动本体命名图"]
        Neo["Neo4j · 已激活 S2 代次"]
    end
    Client -->|"Streamable HTTP /mcp + Bearer"| Native
    Native -->|JWKS| Keycloak
    Serve -->|JWKS| Keycloak
    Native -->|绑定、角色、策略| Extend
    Serve -->|绑定、Cedar 复核| Extend
    Native -->|本地本体发现| Fuseki
    Serve -->|在线本体声明核验| Fuseki
    Serve -->|"只读账号 · 参数化 Cypher"| Neo
```

## 前置条件

1. **Docker 依赖**：Keycloak（验收 realm 与 `coa-local-web`/`coa-local-mcp` 客户端）、ExtendDB `127.0.0.1:18080`、Fuseki 活动本体端点、Neo4j `bolt://127.0.0.1:7687`（已激活 S2 代次）。
2. **活动部署**：VS01/VS02A 状态目录 `control.sqlite3` 有已激活发布（激活证明与查询证明文件就位，见 [VS02A README](../vs02a/README.md)）。
3. **凭据环境**：`COA_VS01_READER_USER/PASSWORD`（Fuseki 只读，发现与 Serve 在线核验共用）、`COA_VS01_QUERY_PASSWORD`（Neo4j 独立查询账号）、`COA_AUTH_*`（ExtendDB 端点与凭据）。
4. **能力开关**（两个进程一致）：`COA_LPG_CYPHER_ENABLED=1`、`COA_LPG_CYPHER_TARGET_VERSION=0.4.0`、`COA_LOCAL_DISCOVERY_ROLE_ENABLED=1`（可选发现角色）。

## 启动顺序

依赖就绪 → 回环 Serve → 原生 MCP。两步启动都 fail-closed：配置缺失、非回环地址、客户端未登记、reader 凭据缺失都会拒绝启动。

```bash
# 1. 回环 Serve（OIDC 模式，独立复核身份与 QueryGrant）
set -a; . deploy/macos/vs01/.env; set +a
export COA_VS01_QUERY_PASSWORD=… COA_VS01_READER_USER=coa-reader COA_VS01_READER_PASSWORD=…
export COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 …
export COA_LPG_CYPHER_ENABLED=1 COA_LPG_CYPHER_TARGET_VERSION=0.4.0 COA_LOCAL_DISCOVERY_ROLE_ENABLED=1
export NO_PROXY='*' no_proxy='*'
uv run --with neo4j==6.4.1 coa-local-query-serve \
  --port 8906 \
  --config /etc/coa/local-query/local-query-config.json \
  --oidc-config /etc/coa/oidc.json \
  --trust-config /etc/coa/trust.json \
  --audit-jsonl /var/log/coa/native-local-serve-audit.jsonl

# 2. 原生 MCP（SCL_LOCAL_* 四项同时给出即进入本地模式）
export SCL_LOCAL_OIDC_CONFIG=/etc/coa/oidc.json
export SCL_LOCAL_TRUST_CONFIG=/etc/coa/trust.json
export SCL_LOCAL_STATE_DIR="$COA_VS01_STATE"
export SCL_LOCAL_QUERY_ENDPOINT=http://127.0.0.1:8906/invoke
uv run python -m coa_mcp            # 默认 127.0.0.1:8000/mcp
```

`SCL_LOCAL_*` 任一设置则四者必须齐备，且 `SCL_AUTH_ENABLED=false`、`SCL_VS00_SCHEMA_FILE`、非回环 `SCL_MCP_HOST` 均拒绝启动。启动日志出现 `local_native_dispatch_installed` 即本地装配生效。

**回退**：移除全部 `SCL_LOCAL_*` 重启原生 MCP，即恢复默认 AWS 后端分派，工具面不变；Serve 侧回退见 [VS02A README](../vs02a/README.md#回退)。

## 扩展装配（SCL_MCPX_*：第二个查询后端）

`SCL_MCPX_*` 启用显式后端扩展装配（`backend_extension`）：同一进程内注册共享本体发现与一条 `strategy=nl_to_sql` 显式查询路由，由独立启动的回环 SQL 入口执行。身份与授权栈独立装配——OIDC/trust 文件可与旧装配共用，state 目录与授权端点资源（`COA_AUTH_*`）按启动配置显式绑定，逐请求构建，不改写进程环境与默认 SDK 会话。设计见 [design.md](../../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/design.md)，验收矩阵见 [acceptance.md](../../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/acceptance.md)。

```bash
# SQL 后端先行就绪（回环地址；真实入口由 SDM-05 交付，验收可用记录型客户端替身）
export SCL_MCPX_OIDC_CONFIG=/etc/coa/oidc.json
export SCL_MCPX_TRUST_CONFIG=/etc/coa/trust.json
export SCL_MCPX_STATE_DIR=/etc/coa/mcpx-state
export SCL_MCPX_SQL_ENDPOINT=http://127.0.0.1:8907/invoke
export SCL_MCPX_SQL_NAMESPACES=<允许经该后端查询的域 UUID，逗号分隔>
export COA_VS01_READER_USER=coa-reader COA_VS01_READER_PASSWORD=…   # 扩展发现读取
export COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 COA_AUTH_REGION=us-east-1 …
uv run python -m coa_mcp            # 默认 127.0.0.1:8000/mcp
```

约束与回退：

- 五项 `SCL_MCPX_*` 全有全无；`SCL_AUTH_ENABLED=false`、非回环 SQL 端点或主机、非法域 UUID、reader 凭据缺失、`COA_AUTH_*` 非法均在监听前拒绝启动，不自动选择其他目标。
- `SCL_LOCAL_*` 与 `SCL_MCPX_*` 不可同开：两套装配都会注册共享发现路由，重复范围在监听前以路由冲突拒绝——一个进程至多一条发现装配。
- 路由只接管其域 UUID 范围内、`strategy=nl_to_sql` 且满足路由约束（`mode=standard`、`tierOverride=2`、`execute` 不为 false）的显式查询；域外请求、其他策略与全部其他工具保持原生路径。已选后端故障返回原生受控错误，不回退。
- **回退**：移除全部 `SCL_MCPX_*` 重启即恢复默认原生分派（配置了 `SCL_LOCAL_*` 则回到本地装配）；分级关闭的两步撤除与关闭后依赖访问计数验证见 [acceptance.md](../../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/acceptance.md)。

## 客户端接入

TRAE / 其他 MCP 客户端配置（与默认原生入口唯一差别是 URL 指向本地进程）：

```json
{
  "mcpServers": {
    "coa-native-local": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer <Keycloak 访问令牌>" }
    }
  }
}
```

令牌经 authorization-code + S256 PKCE 真实登录获得（客户端 `coa-local-mcp`，受众 `coa-local-api`）。

## 新用户逐层开通

1. Keycloak 创建并启用用户，取得受信 issuer 与该用户 `sub`。
2. `coa-auth user add`（trust.json）→ `coa-auth oidc bind`（ExtendDB 绑定）→ `coa-auth grant data-analyst`（零售 Namespace UUID）；需要本体发现时再 `coa-auth grant ontology-viewer`（需 `COA_LOCAL_DISCOVERY_ROLE_ENABLED=1`）。
3. 验收首查保持 QueryGrant 缺失：预期 MCP 判权通过、Serve 返回 `QUERY_ACCESS_DENIED`、Neo4j 业务语句为零。
4. 在 `grantsPath` 指向的规则文件配置最小 QueryGrant（同主体、`retail`、`s2-neo4j`、仅 O001 与 `order_id`/`order_status`，带有效期与 revision；Serve 按请求读取，改文件即生效）。
5. 复查 O001 应恰好一行 `PAID`；改查越权订单或追加越权字段应再次 `QUERY_ACCESS_DENIED` 且零业务读取。

### 本地角色速查

| 角色 | 资源范围 | Cedar 授权 | 典型用途 |
|---|---|---|---|
| `platform-admin` | Platform（GLOBAL） | 全动作放行（permit all） | 平台管理员：创建/管理命名空间（`manageNamespace`）、导入修改本体、全部工具 |
| `namespace-owner` | Namespace（域 UUID） | 域内全动作放行 | 域负责人：仅对自己域的管理与查询 |
| `data-analyst` | Namespace（域 UUID） | `query` 等业务读取 | 业务查询（字段级范围另由 Serve 的 QueryGrant 约束） |
| `ontology-viewer` | Namespace（域 UUID） | `viewOntology` | 可选发现角色：`describe_schema` 本体可见 |

### 实例：创建平台管理员账户（可修改本体）

以下命令在仓库根目录执行，管理凭据来自容器环境变量；执行一次即完成开通。

**第 1 步：Keycloak 创建并启用用户，取 `sub`**（Keycloak Admin REST API，管理员密码在容器里）：

```bash
AP=$(docker exec coa-vs-auth02-keycloak printenv KC_BOOTSTRAP_ADMIN_PASSWORD)
TOKEN=$(curl -s --noproxy '*' -X POST "http://127.0.0.1:8081/realms/master/protocol/openid-connect/token" \
  -d "grant_type=password&client_id=admin-cli&username=admin&password=$AP" \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -s --noproxy '*' -X POST "http://127.0.0.1:8081/admin/realms/coa-local-test/users" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{
  "username": "coa-admin-01", "enabled": true,
  "email": "coa-admin-01@example.com", "emailVerified": true,
  "credentials": [{"type": "password", "value": "<初始密码>", "temporary": false}]
}'
# 取该用户的 sub（即令牌里的 sub，绑定表的键之一）
curl -s --noproxy '*' "http://127.0.0.1:8081/admin/realms/coa-local-test/users?username=coa-admin-01&exact=true" \
  -H "Authorization: Bearer $TOKEN" | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['id'])"
```

`enabled: true` 即「启用用户」；密码也可留待首次登录修改（`temporary: true`）。等价的手工方式：浏览器打开 `http://127.0.0.1:8081`，用 master realm 的 `admin` 登录，在 `coa-local-test` realm 的 Users 页创建。

**第 2 步：登记 COA 主体并绑定**（trust.json 是两个进程共享的受信主体文件，ExtendDB 存绑定与授权）：

```bash
set -a; . deploy/macos/vs01/.env; set +a
export COA_AUTH_TRUST_CONFIG=/etc/coa/trust.json
export COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 COA_AUTH_REGION=us-east-1
export COA_AUTH_ACCESS_KEY_ID=… COA_AUTH_SECRET_ACCESS_KEY=…

.venv/bin/coa-auth user add --user-id coa-admin-01 --email coa-admin-01@example.com
.venv/bin/coa-auth oidc bind \
  --issuer http://127.0.0.1:8081/realms/coa-local-test \
  --subject <第 1 步的 sub> --user-id coa-admin-01 \
  --operator local-admin --oidc-config /etc/coa/oidc.json
```

**第 3 步：授予 `platform-admin`**（Platform 资源固定配 `GLOBAL`，CLI 强校验）：

```bash
.venv/bin/coa-auth grant --principal-type User --principal-id coa-admin-01 \
  --role platform-admin --resource-type Platform --resource-id GLOBAL
```

授予后该主体的 `globalRoles` 含 `platform-admin`，Cedar 全动作放行——创建/管理命名空间、导入修改本体、全部 MCP 工具。只要域内管理权就改授 `namespace-owner` + 域 UUID。

**第 4 步：登录使用**：

| 入口 | 客户端（azp） | 登录方式 |
|---|---|---|
| 本地 Web 控制台：创建命名空间、导入/修改本体 | `coa-local-web` | 浏览器经 Keycloak 表单登录 |
| 原生 MCP / Serve 工具链路 | `coa-local-mcp` | authorization-code + S256 PKCE（[mcp_pkce.py](../../../scripts/vs-ontology-01/mcp_pkce.py)） |

**第 5 步：验证与撤销**：

- 验证：用该用户登录控制台创建/修改本体应直接放行；MCP 令牌调 `describe_schema`/`query` 亦全放行（业务字段级范围由 QueryGrant 约束，与平台角色正交）。
- 撤销即收回修改本体的能力：

```bash
.venv/bin/coa-auth revoke --principal-type User --principal-id coa-admin-01 \
  --role platform-admin --resource-type Platform --resource-id GLOBAL
```

撤销后该主体下一次请求即被拒（逐请求判权，无缓存残留）；Keycloak 侧停用用户（`enabled: false`）则绑定解析直接拒绝。

## 审计

| 来源 | 证据 |
|---|---|
| 原生 MCP | 结构化日志 `local_native_dispatch_installed`、`mcp_tool_invocation`（user/tool/correlation_id/duration_ms）；拒绝行 `query_rejected`/`query_cm_failed` 带 boundary 与受控错误类型 |
| Serve 准入审计 | `--audit-jsonl` 一行一条：`correlationId/requestId/outcome(admitted/denied/error)/stage/reason`，`requestId` 即 MCP 侧 correlationId |
| 业务读取计数 | Neo4j `logs/query.log` 中查询账号的 `Query started` 事件增量（拒绝场景恒为零） |

MCP 信封 `correlationId`（错误）与 MCP 审计 `correlation_id`（成功）同值，且等于 Serve 审计 `requestId`——一次请求一条关联链贯穿两层。
