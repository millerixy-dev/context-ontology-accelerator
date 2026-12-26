# console-mcp-page Specification

## Purpose

让控制台用户从 Serve 导航或书签打开 MCP Server 页面，核对当前部署的连接配置，并在缺少运行时配置时看到具体的处理提示。

## Requirements

### Requirement: 从 Serve 定位 MCP Server 页面

控制台 SHALL 为已登录用户提供独立于命名空间的 `/mcp` 页面，并在侧栏 Serve 分组中将 MCP Server 放在 Playground 之后。

#### Scenario: 从侧栏进入

- **WHEN** 已登录用户在英文界面展开 Serve 并点击 MCP Server
- **THEN** 浏览器路径为 `/mcp`，侧栏高亮 MCP Server，面包屑为 `COA › Serve › MCP Server`
- **AND** 主内容区标题为 `MCP Server`

#### Scenario: 直接访问和刷新

- **WHEN** 已登录用户在未选择命名空间时直接打开 `/mcp` 并刷新
- **THEN** 两次均显示 MCP Server 页面，展开侧栏后可见当前项高亮，面包屑与从侧栏进入时一致

### Requirement: 根据运行时配置展示连接信息

MCP Server 页面 SHALL 根据当前运行时配置能否生成 MCP 端点地址，展示配置警告或连接指南。

#### Scenario: 缺少运行时 ARN

- **WHEN** 控制台加载的 `runtime-config.json` 缺少 `mcpRuntimeArn`，用户打开 `/mcp`
- **THEN** 标题下方的内容卡片显示警告图标和以下文字
- **AND** 警告原文为 “MCP endpoint not configured. Deploy the MCP stack and ensure mcpRuntimeArn is present in runtime-config.json.”
- **AND** 页面不展示端点复制操作或客户端连接指南

#### Scenario: 区域格式无效

- **WHEN** 已提供 `mcpRuntimeArn` 但区域格式无效
- **THEN** 页面显示配置警告，不提供端点地址

#### Scenario: 有效的原生配置

- **WHEN** 控制台使用有效的 `mcpRuntimeArn` 和区域配置，用户打开 `/mcp`
- **THEN** 页面展示现有客户端连接指南和可复制的 AgentCore 端点地址，不显示配置警告
