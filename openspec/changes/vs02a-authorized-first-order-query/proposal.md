# VS02A 按授权查询首笔订单

## Why

[VS02 隔离验收](../archive/2026-12-20-vs02-neo4j-order-query/m2-acceptance.md)使用固定测试主体和进程内传输，本地 HTTP MCP 目前只开放本体发现。[首单计划](../../../docs/architecture/authorization/implementation/first-order-query/vs02a-first-order.md)需要证明真实登录用户能通过独立 Serve 读取获准的 O001 支付状态，并在金额、其他订单或域越权时于业务读取前终止。

## What Changes

- 在本地 HTTP MCP 显式启用已有 `query` 契约的固定 Tier 2 Cypher 查询。沿用 OIDC 绑定和域级 `query` 判权，发现与查询分别授权。
- 通过独立本地 Serve 入口装配已有编排器和 Cypher 策略。用本地传输适配器与请求级执行适配器传递主体、域、模型快照标识、请求号和剩余时限。
- 校验最终返回的全部字段，包括编译器自动加入的业务键。按请求号区分成功、授权拒绝和依赖故障。
- 用真实 S2 部署验证“订单 O001 的支付状态是什么？”仅返回 O001 和 PAID，再验证相邻拒绝场景。执行期间业务规则变更与交付前撤权由 [VS02B](../../../docs/architecture/authorization/implementation/first-order-query/vs02b-revocation.md)承接。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `local-http-mcp`：扩展仅发现的默认工具集合，定义查询启用条件、域授权和请求身份边界。
- `tier2-cypher-strategy`：约束本地跨进程查询的可信传递、正式装配、请求预算和结果证据。
- `neo4j-query-execution`：将读取授权明确覆盖至编译后返回列和当前有效的主体规则。

## Impact

[设计工件](design.md)以用例图界定范围，以类图标明复用和新增组件，再以序列图和活动图约束实现顺序与拒绝路径。图、规格和任务一起评审与维护。

涉及 `packages/mcp-server`、`packages/context-manager`、本地部署配置和验收脚本。复用现行模型发布、OIDC、Cedar 与 Smithy 契约。联调依赖可用的本体读端点、已核验的 Neo4j 绑定、独立只读查询账号及受控规则文件。

扩展仅由本地入口选择并注入。沿用原生 MCP 参数转换、Tier 2 调度、结果契约和 Cedar 动作，保持 AgentCore 默认启动及既有执行协议兼容。将 S2 域、映射和最小授权作为部署与验收数据。关闭本地扩展并移除专用配置后，原生入口应能独立运行。
