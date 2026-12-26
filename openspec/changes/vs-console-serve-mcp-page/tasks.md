# Tasks

## 1. 控制台导航与配置回归

- [x] 1.1 在 `packages/web-app` 增加应用级导航测试，使用已登录、`localProfile: true`、无选中命名空间的测试配置。验证 Serve 中 Playground 与 MCP Server 的顺序、点击后的路径、高亮、面包屑和标题，以及以 `/mcp` 为初始路径时的相同结果。
- [x] 1.2 在 `McpPage.test.tsx` 核对完整警告文案和警告图标，断言缺少 ARN 或区域格式无效时不显示连接指南和复制操作。运行页面测试和 `build-mcp-endpoint.test.ts`，确认有效配置仍可复制端点地址。
- [x] 1.3 移除自托管专用配置，复测默认控制台的 `/mcp` 和 `/playground` 入口。若出现差异，修正对应入口并复跑用例，确认原生导航与登录流程通过回归。

## 2. 浏览器验收

- [x] 2.1 在本机自托管控制台以英文界面登录，使用缺少 `mcpRuntimeArn` 的运行时配置，依次从侧栏进入、直接打开并刷新 `http://127.0.0.1:5173/mcp`。逐项核对导航、面包屑、标题和警告原文，记录各路径的验收结果及未验证范围。
  - 环境：本 worktree dev server（`vite --config vite.local.ts`，127.0.0.1:5173，`runtime-config.local.json` 无 `mcpRuntimeArn`）→ `api_bridge.py`（8912）→ 引擎入口（8337）+ `coa-local-api` 管理模式（8940，装配自有表）；Keycloak `coa-local-test`（8081），`nni-admin` 裸用户名登录，英文界面。
  - 三条路径（侧栏进入、直接打开、刷新）均通过：侧栏 Serve 组 Playground 在前且 `MCP Server` 高亮，面包屑 `COA › Serve › MCP Server`，`H1` 为 `MCP Server`，警告原文逐字可见并带警告图标；无连接指南、无复制操作，警告卡片内无按钮。截图与脚本见 `/tmp/vs-mcp-accept/`（Playwright，7/7 检查通过）。
  - 环境注记：`coa-local-web` 客户端按 VS-CONSOLE-01 先例补登记 `http://127.0.0.1:5173/authenticate/` 回调与 Web Origin（Admin API 幂等追加）。`nni-admin` 未映射进 `coa-local-api` 的 trust 配置，命名空间列表返回 403（页头 Namespace 显示 `—`）；MCP 页面与命名空间无关，不影响本验收。未验证范围：带 `mcpRuntimeArn` 的连接指南渲染与复制交互（需要真实 MCP Runtime），以及 Playwright 之外的其他浏览器。
