# Proposal

## Why

原生 MCP 已接通自托管本体发现和显式 Cypher，但查询处理器只为 Cypher 选择自托管依赖。要让第二个查询后端复用同一工具，必须在默认身份和客户端选定前提供通用装配位置，并证明新增路由不影响已有调用。

## What Changes

- R1 保留原生工具及调用顺序，允许启动时登记查询路由。用已有 Cypher 和记录型显式 SQL 客户端验证同一入口可选择不同后端。
- R2 按受信凭据来源、工具、域和策略选择请求依赖，分别验证发现与查询权限，已选择的路径失败时禁止改走其他后端。
- R3 隔离自托管授权资源、请求身份和客户端，保留原生默认环境及 SDK 会话。
- R4 通过原生入口验证未启用、启用、故障、移除配置重启。用可重复的对照测试完成首版兼容性验收。

## Capabilities

### New Capabilities

- `native-mcp-backend-compatibility` 约束原生 MCP 按请求选择后端、隔离权限与客户端、保持工具契约和恢复默认行为。

### Modified Capabilities

无。沿用 [native-mcp-local-query](../../specs/native-mcp-local-query/spec.md) 的默认和显式 Cypher 行为。

## Impact

复用原生 `/mcp`、Cedar、`QueryInvokeClient` 与自托管 OIDC。通用改动限于依赖选择、启动装配和必要的可选资源注入。保持工具 Schema、Smithy、写开关及原生调用方不变。无需新增工具、网关或服务。

## Dependencies

[原生 MCP 首单接入已归档](../archive/2026-12-24-vs-native-mcp-local-query/acceptance.md)。本变更可与 VS-SDM-01 至 04 独立推进，无需 SDM 模型、查询密钥或真实 AWS 服务。首版三组任务覆盖 R1–R4，验收归档后由 VS-SDM-05 消费通用接口。SDM 专属绑定、SQL Serve、执行器和真实问数归 05；真实 AWS 与自托管混合部署的全量环境联调不作为首版条件。
