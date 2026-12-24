## Why

本地 TRAE 联调需要稳定、可切换的测试账号。现有 Keycloak 令牌需要频繁续期，临时适配脚本也难以复现。

## What Changes

- 在本地 HTTP MCP 与独立 Serve 入口增加显式固定测试令牌模式，提供 `retail-query` 与 `retail-viewer`。
- 复用本地 MCP 的工具注册与原生 `execute_query` 转换逻辑，继续使用 Cedar 域授权和 Serve 的订单、字段判权。
- 交付 TRAE 配置方法，并以本地零售 S2 数据执行端到端验收。

## Capabilities

### New Capabilities

- `local-fixed-test-accounts`：回环服务的固定测试身份及授权验收。

### Modified Capabilities

无。

## Impact

涉及 `packages/mcp-server` 的本地装配与部署示例。默认 OIDC 路径、原生 AgentCore 注册及 Serve 查询契约沿用现有实现。
