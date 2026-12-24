## 1. 原生 MCP 本地装配

- [x] 1.1 在原生 Server 注入本地工具分派，复用请求 guard、本地授权、发现和回环 Serve。
- [x] 1.2 验证工具 Schema 平价、显式 Cypher 转发、拒绝零转发和原生默认路径回归。

## 2. macOS 本地启动与验收

- [x] 2.1 更新 macOS/Docker 启动说明和本地组件图，写明依赖就绪、S2 激活、回环 Serve 与原生 MCP 的启动顺序。
- [x] 2.2 在 macOS 本地用原生 MCP 复跑 VS02A，记录完整工具 Schema、活动本体发现、O001 正向结果和越权零读取证据，执行 OpenSpec 严格校验。
- [x] 2.3 新建 Keycloak 用户并绑定 COA 主体，授予零售域 `data-analyst`，用该用户在原生 MCP 上按设计复跑 VS02A。记录缺少 QueryGrant 时的拒绝、配置最小规则后的 O001 结果，以及 O003 和金额越界时的业务语句计数。
