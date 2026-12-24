# VS02A 按授权查询首笔订单

**目标**　有 retail 域查询权且获准读取 O001 状态的用户，通过 HTTP MCP 提问“订单 O001 的支付状态是什么？”，得到一行 `order_id=O001`、`order_status=PAID`。入口固定 standard 模式、Tier 2、nl_to_cypher；未指定该策略的调用沿用原有路由。

## 实施任务

- [ ] **A1 接通查询入口。** 在本地 HTTP MCP 注册显式订单查询，复用 OIDC 校验、域授权服务和原生 query 参数转换，在选定的 namespace UUID 上检查 query 动作。向 Serve 传递受信身份，统一 QueryGrant 使用的稳定主体标识。保留现有发现入口与独立的 viewOntology 动作。[本地 HTTP MCP](../../../../../packages/mcp-server/src/coa_mcp/local_http/server.py)
- [ ] **A2 配置最小授权。** 在正常启动路径装配 ModelReader、TrustedQueryAuthorizationProvider 和受控规则文件。为真实主体配置 retail / s2-neo4j 上的 query，允许 SalesOrder 以 order_id 过滤，订单集合为 {O001}，可读字段为 order_id、order_status，指定 revision 和有效期。规则缺失、失效或无法加载时关闭对应读取。[授权实现](../../../../../packages/context-manager/src/coa_serve/tier2/cypher/authorization.py)
- [ ] **A3 对齐检查列与返回列。** 在业务读取前，以受控计划的最终列集合校验读取权限，覆盖编译器自动附加的订单键，同时保留过滤键和订单范围检查。[编译器](../../../../../packages/context-manager/src/coa_serve/tier2/cypher/compiler.py)
- [ ] **A4 打通部署路径。** 配置已激活图源、匹配的激活与查询只读证明、独立查询账号、锁定驱动和策略版本开关；在 Serve 注册 CypherStrategy。向正式执行器传递域、图源、请求号及授权摘要，接入脱敏审计。统一绝对截止时刻与剩余时长的转换，使用驱动支持的事务超时设置。[启动装配](../../../../../packages/context-manager/src/coa_serve/main.py) · [正式执行器](../../../../../packages/context-manager/src/coa_serve/tier2/cypher/verified_executor.py)

## 验收矩阵

准备已激活的 S2 数据、一个有 query 权的 OIDC 主体和一个仅有 viewOntology 权的主体。正向验收走 HTTP MCP、独立 Serve 进程与 Neo4j。

| 场景 | 预期结果与证据 |
| --- | --- |
| 获准用户提问“订单 O001 的支付状态是什么？” | 返回一行，仅含 `order_id=O001` 和 `order_status=PAID`。按请求号关联实际策略、图源、行数和授权摘要。 |
| 同一用户提问“订单 O001 的支付状态和金额是什么？” | QUERY_ACCESS_DENIED，整次拒绝，业务读取次数为零。 |
| 同一用户提问“订单 O003 的支付状态是什么？” | QUERY_ACCESS_DENIED，业务读取次数为零；不得返回空集冒充成功。 |
| 仅有发现权的用户先发现再查单；获准用户切换到不可见域 | 发现动作按原契约成功；两次查询均在域准入处终止，无业务读取。 |
| 定向测试只授予订单键过滤权，允许读取状态但不允许返回订单键 | 自动附加的 order_id 导致整次拒绝。恢复该列读取权后成功。 |
| 当前主体的规则缺失或过期 | 无业务行，拒绝后不进入其他引擎。 |

签收记录附部署版本、用例、请求号、实际响应及脱敏执行证据。拒绝用例核对业务读取计数，区别模型校验与 Neo4j 业务读取。通过后归档 A，交给 [VS02B](vs02b-revocation.md)。
