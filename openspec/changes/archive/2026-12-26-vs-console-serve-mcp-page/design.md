# Design

## Context

[提案](proposal.md)涉及控制台入口与页面两层。现有 `McpPage.test.tsx` 覆盖配置分支，`build-mcp-endpoint.test.ts` 覆盖地址生成。单独渲染页面无法验证侧栏、面包屑和直达路由的组合行为。

## Goals / Non-Goals

- 通过实际控制台入口验证截图所示的英文界面，覆盖自托管和默认配置。
- 页面显示依据为运行时配置。服务在线状态、客户端登录和工具执行由各自的服务负责。

## Decisions

1. **复用原生入口。** `main.tsx` 在 `BrowserRouter` 和 `Auth` 内装配 `App`。`App.tsx` 已在 Serve 中注册链接，通过 `navIndex` 生成默认面包屑，并将 `/mcp` 映射到 `McpPage`。沿用这一条路由，避免为自托管模式维护第二套导航。页面可读取当前命名空间，但警告分支无需选中命名空间。
2. **复用配置判断。** `McpPage` 从 `RuntimeConfigContext` 读取配置，由 `buildMcpEndpoint` 校验区域并编码 ARN。无法生成地址时，现有 `ContentLayout`、`Container` 和警告型 `StatusIndicator` 已能呈现截图。固定展示警告会遮蔽有效配置下的连接指南，因此保留现有判断。
3. **在测试入口装配自托管配置。** 使用 `localProfile: true` 和缺少 ARN 的配置验证截图场景，移除自托管配置后复测默认入口。新增覆盖集中在应用级导航测试。若现有行为通过验收，提交范围限于测试。若发现差异，先定位配置、路由或页面的具体原因，再修正对应入口。

## Risks / Trade-offs

- 组件测试可能遗漏浏览器刷新时的入口解析问题 → 在本机开发服务上单独验证直达和刷新。
- 截图中的红框标注了 Serve 分组 → 验收按菜单顺序、选中状态和警告内容核对，沿用控制台现有样式。
