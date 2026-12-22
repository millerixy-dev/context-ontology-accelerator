## MODIFIED Requirements

### Requirement: 本机显式启动受保护的发现入口

系统 SHALL 在显式启动后仅通过回环地址的 `/mcp` 提供无状态 Streamable HTTP 服务。入口 MUST 保持原生服务和现有 stdio 入口的独立性，仅向已认证且已绑定的用户提供服务。默认只开放只读发现，显式启用本地订单查询入口时额外注册 `query`。

#### Scenario: 初始化和枚举工具
- **WHEN** 默认发现模式下，已绑定用户通过标准 MCP 客户端完成 `initialize`、初始化通知和 `tools/list`
- **THEN** 工具列表仅含 `describe_schema` 及其公开参数和结果结构，初始化和列举均不查询角色、部署或图
- **AND** 直接请求未注册的工具不能执行其他业务操作或触发云端调用

#### Scenario: 缺少启动条件或请求对外监听
- **WHEN** 配置要求对外监听，或缺少必需的受信身份配置、授权端点配置、模型状态路径或只读凭据
- **THEN** 服务启动失败，不开放免认证入口
- **AND** 默认回环监听，显式指定 `0.0.0.0`、`::` 或其他非回环地址时在绑定端口前退出

#### Scenario: 访问来源先于身份检查
- **WHEN** Host 与服务监听目标不符，或 Host 合法但请求带有未获准的 Origin
- **THEN** 前者返回 HTTP 421 和 `HOST_FORBIDDEN`，审计值为 `host-forbidden`。后者返回 HTTP 403 和 `ORIGIN_FORBIDDEN`，审计值为 `origin-forbidden`
- **AND** 两者均带关联号，即使同时缺少凭据也在验签前终止，绑定、授权、部署和图读取均为零
- **AND** Host 合法且未携带 Origin 的本地客户端仍须通过认证

#### Scenario: 启用本地订单查询
- **WHEN** 已绑定用户在显式启用本地订单查询的服务列举工具
- **THEN** 仅列出 `describe_schema` 和 `query`，后者声明只支持显式 Tier 2 的 `nl_to_cypher`，列举不读取角色、部署或图
- **AND** 仅发现的 stdio 入口继续只提供发现

## ADDED Requirements

### Requirement: 按本次身份与目标域准入订单查询

本地 HTTP MCP SHALL 在每次查询时先应用已验证令牌的域限制，再以当前绑定主体和公开的小写 UUID v4 `namespaceId` 检查该域的 `query` 动作。服务 MUST 独立判断发现与查询权限，拒绝工具输入指定身份、角色、授权范围或图源。

#### Scenario: 仅有查询权的用户直接提问
- **GIVEN** 主体有该域查询权限且令牌允许目标域，但没有 `viewOntology`
- **WHEN** 用户直接调用合法的显式订单查询
- **THEN** 通过域级准入，无需先调用 `describe_schema`，后续仍须检查订单与字段范围

#### Scenario: 显式启用本地只发现角色
- **GIVEN** 操作员在本地启用并安装 `ontology-viewer` 策略
- **WHEN** 已绑定主体仅在目标 Namespace 获授该角色
- **THEN** 本地权限服务校验策略摘要，允许该域的 `viewOntology`，拒绝该域的 `query` 和其他域的发现
- **AND** 开关关闭时，管理端拒绝新增该角色授权，运行时对仍需加载该策略的请求返回 SERVICE_UNAVAILABLE

#### Scenario: 仅有发现权或域不可见
- **WHEN** 仅有发现权的主体成功发现本体后查单，或用户切换至无权访问或令牌排除的域
- **THEN** 已分派的工具调用返回 `isError=true`、`NAMESPACE_UNAVAILABLE` 及关联号，查询不转发至 Serve，模型与业务读取次数为零

#### Scenario: 查询输入越界
- **WHEN** 本地查询缺少固定策略、指定其他策略、提交原始 Cypher，或在工具输入中附加身份或图源
- **THEN** 返回工具错误 `INVALID_REQUEST`，不转发至默认路由或其他引擎

#### Scenario: 移除本地查询配置后原生入口独立运行
- **GIVEN** 已关闭本地查询并移除本地 Serve 端点、图凭据和专用驱动
- **WHEN** 按原生部署所需配置启动原生 MCP 和 Serve，调用原有工具
- **THEN** 原生认证、工具参数、动作映射和响应结构与扩展前兼容，本地发现仍能在原有发现配置下独立运行

#### Scenario: 两个入口的共同契约
- **WHEN** 用等价的主体、域权限和同组合法及越域请求分别验证原生与本地入口共有的工具行为
- **THEN** 对应动作、域准入决定及公开结果结构一致，本地查询专用配置不改变原生工具的可选策略

#### Scenario: 身份或授权依赖故障
- **WHEN** 本次请求无法读取身份绑定，或工具分派后无法取得域授权决定
- **THEN** 前者按传输契约返回 HTTP 503，后者按工具契约返回 `SERVICE_UNAVAILABLE`，两者均在转发前终止，不复用先前的允许决定
