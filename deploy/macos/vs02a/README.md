# VS02A 本地首序查询（authorized first-order query）

`openspec/changes/vs02a-authorized-first-order-query` 的部署物：独立本地 Serve 查询入口（`coa-local-query-serve`）+ 本地 HTTP MCP 的显式 `query` 工具转发。设计见 [design.md](../../../openspec/changes/vs02a-authorized-first-order-query/design.md)，验收矩阵见 [vs02a-first-order.md](../../../docs/architecture/authorization/implementation/first-order-query/vs02a-first-order.md)。

## 组成

| 进程 | 入口 | 端口 | 职责 |
|---|---|---|---|
| 本地 Serve 查询 | `coa-local-query-serve` | `127.0.0.1:8902` `/invoke` | 独立验证令牌与受众、Cedar `query` 判权、读生效模型、执行受控 Cypher |
| 本地 HTTP MCP | `coa-local-http-mcp --query-endpoint http://127.0.0.1:8902/invoke` | `127.0.0.1:8901` `/mcp` | 发现 + 显式订单查询工具；持本请求 bearer 转发，不落地凭据 |

不带 `--query-endpoint` 启动 MCP 时保持仅发现模式——这是回退的第一步。

## 前置条件

1. **图部署与激活**：S2 快照发布、核验并激活（VS01 槽位/Neo4j），`stateDir/control.sqlite3` 有激活报告。
2. **两个只读账号与证明文件**：
   - 激活账号（核验图的账号，VS01 约定 `vs01_reader`），其证明摘要写入激活报告的 `proof_sha256`；
   - 独立查询账号（如 `vs02_query`），仅有读权限，密码放在 `COA_VS01_QUERY_PASSWORD`。
   - 两个 `ReadOnlyProof` JSON 文件（见 [graph_source.py](../../../libs/model-runtime/src/coa_model_runtime/graph_source.py)），配置中以 `activationProofPath` / `queryProofPath` 指向。**测试证明摘要（`vs02-disposable-test-*`）在正式执行器上永远被拒。**
3. **OIDC**：两个进程共用同一受保护 API 的 issuer/audience 配置与主体绑定源（`--oidc-config` / `--trust-config`），Serve 端独立复核签发方、用途、受众、客户端与有效期。
4. **能力开关**（两个进程都要，版本必须一致）：

```bash
export COA_LPG_CYPHER_ENABLED=1
export COA_LPG_CYPHER_TARGET_VERSION=0.4.0
```

## 可选的本地只发现角色

`ontology-viewer` 只授予指定 Namespace 的 `viewOntology`。在本地授权 CLI、HTTP MCP 与 Serve 的环境中设置 `COA_LOCAL_DISCOVERY_ROLE_ENABLED=1` 并用该环境启动进程。在已有本地角色表上单独安装策略，再按稳定用户 ID 和域 UUID 授权：

```bash
export COA_LOCAL_DISCOVERY_ROLE_ENABLED=1
coa-auth install-discovery-role
coa-auth grant --principal-type User --principal-id "$VIEWER_USER_ID" \
  --role ontology-viewer --resource-type Namespace --resource-id "$NAMESPACE_UUID"
```

开启该开关的 `coa-auth init` 也会在初始化演示表时安装此策略。验收应选择在目标域仅获此角色的主体，同时核对直接、邮箱、组和平台授权。Cedar 合并多项授权，其他角色仍可授予 `query`。

回退时先用相同的主体、角色与域参数执行 `coa-auth revoke`，再移除开关并重启相关进程。关闭开关后，仍需加载此角色策略的请求将收到 `SERVICE_UNAVAILABLE`。

## 配置文件

`cp deploy/macos/vs02a/*.example.json /etc/coa/local-query/` 后按实际环境修改：

| 文件 | 内容 | 热更新 |
|---|---|---|
| `local-query-config.json` | stateDir、域→图源映射、各文件路径 | 否（启动时读取） |
| `graph-registry.json` | 图目标（域/源/代次/URI/账号/密码环境变量名，无密码） | 否（启动时读取；换代需重启 Serve） |
| `query-grants.json` | 版本化 QueryGrant 规则（主体/域/源/范围/有效期/revision） | **是**（每次判权重新读取） |
| `activation-proof.json` / `query-proof.json` | 两个只读注册证明 | 否（重新注册后重启 Serve） |

最小授权样例见 `query-grants.example.json`：仅 O001 的 `order_id`、`order_status`。

## 启动

```bash
# 1. 本地 Serve 查询入口
coa-local-query-serve \
  --config /etc/coa/local-query/local-query-config.json \
  --oidc-config /etc/coa/oidc.json \
  --trust-config /etc/coa/trust.json \
  --audit-jsonl /var/log/coa/local-query-audit.jsonl

# 2. 本地 HTTP MCP（显式开启 query 工具）
coa-local-http-mcp \
  --oidc-config /etc/coa/oidc.json \
  --trust-config /etc/coa/trust.json \
  --state "$COA_VS01_STATE" \
  --query-endpoint http://127.0.0.1:8902/invoke \
  --audit-jsonl /var/log/coa/local-http-audit.jsonl
```

启动即校验：配置损坏、registry/grants 缺失或非法、证明文件缺失、非回环地址都会让进程拒绝启动（fail-closed），查询路径不存在"半开"状态。

## 换代（发布 → 核验 → 激活）

1. 在候选槽位装载并核验新代次，激活新报告（`expected` 指向旧报告，原子换代）。
2. 更新 `graph-registry.json` 的代次与（如有）查询账号，更新两个证明文件。
3. **重启 Serve**（registry 与证明是启动时装配的）。
4. 在途旧请求由预期绑定快照门（`executor.binding_mismatch`）在业务读取前终止，无需人工清理。

授权范围变更（`query-grants.json`）：直接改文件即可，新 revision 下次请求生效；文件损坏时路径关闭而非沿用旧授权。

## 回退

按 design.md Migration Plan，顺序固定：

1. **停止查询转发**：重启本地 HTTP MCP，去掉 `--query-endpoint` → 恢复仅发现模式，工具面只剩 `describe_schema`。
2. **关闭本地 Serve Cypher 能力**：`COA_LPG_CYPHER_ENABLED=0` 重启 Serve → `/invoke` 一律 `STRATEGY_UNAVAILABLE`。
3. **移除扩展配置**（可选，彻底回退）：撤走 grants/registry/证明文件与密码环境变量；Serve 将无法通过启动校验，进程不启动。

回退后复测：发现工具正常、原生路由不受影响、关闭扩展时无驱动导入（`executor.driver_unavailable` 检查在凭据读取之前）。

## 审计

`--audit-jsonl` 落三类脱敏记录（一行一条 JSON）：

| 来源 | 字段 | 说明 |
|---|---|---|
| 执行审计（Serve/执行器） | `request_id, outcome(executed/refused/replayed), engine, model_digests, authorization_digest, statement_digest, duration_ms, row_count, truncated, stage, reason, replay_of` | 只有摘要与时长；拒绝记录带阶段（bind/authorize/read/delivery）与受控原因，**不虚构业务读取**（row_count 为 null） |
| 准入审计（Serve 应用） | `correlationId, requestId, outcome(admitted/denied/error), stage, reason` | stage: auth/identity/namespace/cedar/payload/dispatch |
| MCP 侧审计 | `correlation_id, status, reject_layer, detail, ...` | 见 `coa_mcp/local_http/audit.py` |

抽查基线（任务 4.4）：成功（`executed`，`row_count` 为实际行数）、域内拒绝（执行审计为空 + 准入审计 `error/dispatch`，零业务读取）、图源故障（`refused`，`stage=read`，`reason=executor.driver_unavailable`）。任何记录都不含凭据、完整声明、原始参数、授权清单或连接地址。

## 验收状态

- 5.1 和 5.2 已在本机真实 OIDC、独立进程及已激活的 S2 上通过。仅有发现权的用户成功发现后查单，在 MCP 被拒，Serve 转发数和业务语句数均为零。逐例请求号与计数见[验收记录](../../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)。
- 在途业务撤权（revocation mid-flight）属 VS02B，不在本改动范围。
