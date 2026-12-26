# Proposal

## Why

自托管控制台用户需要从 Serve 打开 MCP Server 页面，并在缺少运行时配置时知道需要补齐哪个字段。现有前端已有页面和导航，本次将截图中的访问路径与提示纳入可重复验收的规格。

## What Changes

- 验证登录后可从侧栏进入 `/mcp`，也可直接打开或刷新该地址。页面标题、当前菜单项和面包屑应一致。
- 当 `runtime-config.json` 缺少 `mcpRuntimeArn` 时，展示截图中的警告。有效配置继续展示现有连接指南。
- 补齐自托管控制台的路由与导航回归覆盖，复用现有页面测试。

## Capabilities

### New Capabilities

- `console-mcp-page` 覆盖控制台 MCP Server 入口、页面定位和运行时配置状态。

### Modified Capabilities

## Impact

范围限于 `packages/web-app` 的控制台入口、页面及验证。沿用现有登录流程、运行时配置和 AgentCore 地址生成逻辑。MCP 服务部署、HTTP 协议、工具调用和 Playground 查询功能均在范围之外。
