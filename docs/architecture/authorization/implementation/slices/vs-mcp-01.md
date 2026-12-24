# VS-MCP-01 HTTP MCP 本地化

**设计草案** · [权限体系开发规划](../../core/coa-oss-authorization-plan.md) · 前置切片 [VS-AUTH-02](vs-auth-02.md) · [共用权限架构](../../core/coa-oss-authorization-plan.md#本地权限架构)

## 用户流程

Alice 和 David 通过同一个 Streamable HTTP MCP 服务调用 `describe_schema`。Alice 只能读取零售域，David 只能读取物流域。两人可同时发起请求，授权随每次请求的身份和目标域重新计算。

## 接口与执行

1. 复用[原生 HTTP MCP 入口](../../../../../packages/mcp-server/src/coa_mcp/server.py)的无状态请求处理和[工具结果契约](../../../../../packages/mcp-server/src/coa_mcp/contracts.py)。首个工具为 `describe_schema`，沿用 `namespaceId`、`maxResults`、`includeProperties`、`classFilter`。
2. 调用 `OidcIdentityProvider.resolve(context)` 取得当次身份。校验公开 UUID 和已验证令牌的域限制，使用[原生动作映射](../../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py)执行 `require(identity, "viewOntology", namespace_id)`。HTTP 与受控 stdio 通过共享授权服务读取同一 ExtendDB 端点的角色映射与策略。禁止通过连接或会话 ID 继承前一个请求的身份。
3. 获准后调用共用 `SchemaDiscoveryService`，按同一 UUID 解析当前部署和完整图清单，用只读身份查询 Fuseki。错误映射沿用 [VS-AUTH-01 第 5.3 节](../../core/coa-oss-local-authorization.md#53-错误契约与审计)。
4. 验收沿用 [VS-AUTH-01 的双域数据](../../core/coa-oss-local-authorization.md#双域测试数据)。先确认两域均有可读部署，再比较用户授权结果。

## G. HTTP MCP 兼容性验收

| 编号 | 在同一 Streamable HTTP 服务上的操作 | 通过条件 |
|---|---|---|
| G01 | 用 Alice 和 David 的有效令牌交错、并发访问两域 | Alice 仅能发现 retail，David 仅能发现 logistics。请求号、主体、审计与读图范围逐一匹配 |
| G02 | 成功访问后去掉令牌，或改用过期、签发方错误、受众错误的令牌 | 认证失败，不继承前一次身份，图查询次数为零 |
| G03 | 同一令牌先请求授权域，再切换到未授权域，另测令牌声明的域限制 | 每次按目标 UUID 独立判权，令牌和本地授权限制均生效 |
| G04 | 保持 Bob 的令牌有效，撤销 ExtendDB 中唯一的组授权，确认写入后立即重试 | 首次重试被拒绝，图查询为零。另记索引收敛时间，重新授权后验证访问恢复 |
| G05 | 同一主体、同一域、同一部署、同一参数分别调用受控 stdio 和 HTTP | 入口前置条件均满足时，两者的访问决策、可见类、属性及部署版本一致 |
| G06 | 首次调用成功后，在身份已解析的情况下模拟 ExtendDB 授权读取失败 | 返回 `SERVICE_UNAVAILABLE`，不复用旧决策、不切换端点、不查询 Fuseki |
