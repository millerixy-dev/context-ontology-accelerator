# native-mcp-local-query Specification

## Purpose

在 macOS 本地 Docker 开发环境复用原生 Streamable HTTP MCP 服务，使客户端通过同一份工具定义发现本地本体并查询已激活的 Neo4j 图源。

## Requirements

### Requirement: 原生 MCP 工具契约与本地路由

系统 SHALL 在启用本地装配时使用原生 MCP Server 和原生工具 Schema。客户端 MUST 通过现有 `describe_schema` 与显式 `query` 访问本地后端。

#### Scenario: 列举与调用
- **WHEN** 已绑定用户连接启用本地装配的原生入口并列举工具
- **THEN** 工具名、输入 Schema 和结果 Schema 与相同构建配置的原生入口一致
- **AND** `describe_schema` 读取当前活动本体，显式 Tier 2 `nl_to_cypher` 通过回环 Serve 查询已激活图源

#### Scenario: 默认装配
- **WHEN** 未配置本地装配，或在原生工具中选择其他已支持的后端路径
- **THEN** 原生分派沿用该工具的身份授权与后端调用

### Requirement: macOS 本地 VS02A 验收路径

系统 SHALL 提供以 Docker 运行依赖的 macOS 本地启动步骤。VS02A 的 MCP 客户端 MUST 通过原生 `/mcp` 完成工具契约检查、活动本体发现和已激活 S2 图源的首单查询。

#### Scenario: 本机启动并执行首单
- **WHEN** Docker 依赖已就绪，S2 本体与图源已激活，原生 MCP 和本地 Serve 已在 macOS 上启动
- **THEN** 客户端通过原生 MCP 列举现有工具并调用 `describe_schema` 和显式 `query`
- **AND** 查询经回环 Serve 返回 S2 案例中获准读取的订单号和支付状态

### Requirement: 本地身份和域授权在读取前生效

系统 SHALL 在访问本地模型或转发前验证当前请求的 Bearer、主体绑定和域授权。本地 Serve MUST 独立复核后再执行受控查询。

#### Scenario: 首单与越权
- **WHEN** 获准用户以显式 Cypher 策略查询验收订单 O001
- **THEN** 返回原生结果信封及获准字段
- **AND** 跨域或仅发现主体止于 MCP，越权订单和字段止于业务读取前

#### Scenario: 新用户逐层开通 VS02A 查询
- **GIVEN** 管理员在 Keycloak 创建新用户，将 `issuer` 与 `sub` 绑定到新登记的 COA 主体，并授予该主体零售域的 `data-analyst`
- **WHEN** 新用户登录后通过原生 MCP 查询 O001，而 Serve 尚无该主体的 QueryGrant
- **THEN** MCP 允许转发，Serve 返回 `QUERY_ACCESS_DENIED`，Neo4j 业务读取为零
- **AND** 管理员为同一主体配置仅允许 O001 及 `order_id`、`order_status` 的有效 QueryGrant 后，同一请求返回一行 O001 / PAID
- **AND** 改查 O003 或请求金额返回 `QUERY_ACCESS_DENIED`，对应的业务读取均为零

#### Scenario: 参数或依赖拒绝
- **WHEN** 请求携带越界参数、凭据无效，或授权和本地 Serve 依赖故障
- **THEN** 按现有契约返回受控错误，本地查询不切换到其他后端
