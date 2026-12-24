# Proposal

## Why

[受控 stdio](../../../../docs/architecture/authorization/implementation/slices/vs-auth-01-acceptance-report.md) 已验证单主体、单域的本体发现，[本地 OIDC](../../../../docs/architecture/authorization/implementation/slices/vs-auth-02-acceptance-report.md) 已验证 Keycloak 登录和只读探针。按[权限规划](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)和 [VS-MCP-01](../../../../docs/architecture/authorization/implementation/slices/vs-mcp-01.md)，下一步要让 Alice、David 和 Bob 通过同一个本地 MCP 地址发现各自获准的本体，并在撤权后立即阻止读取。

## What Changes

- 提供显式启动、仅监听回环的无状态 Streamable HTTP `/mcp` 入口。已登录客户端可完成初始化、列出工具并调用唯一的只读工具 `describe_schema`。
- 本地 MCP 客户端通过 Keycloak 授权码与 PKCE 登录，首次和续期请求均使用访问令牌。服务对每次 HTTP 请求重新验签和解析主体，工具调用再按公开 `namespaceId` 检查令牌范围与 `viewOntology` 权限。
- 复用受控 stdio 的授权和本体发现逻辑。仅获准的 UUID 可进入 LocalControl 和只读 Fuseki。区分 HTTP 认证失败与 MCP 工具错误，按请求号核对身份、决策和实际读图范围。
- 以 G01–G06 验证三用户双域隔离、失效凭据、令牌范围、撤权首读、跨入口结果一致性和授权存储故障。

## Capabilities

### New Capabilities

- `local-http-mcp` 定义本地 MCP 的启动、客户端令牌选择、逐请求身份隔离、工具暴露范围和错误传递。

### Modified Capabilities

- `ontology-discovery` 增加同一 HTTP 实例上的多域发现、撤权与受控 stdio 一致性场景。
- `local-oidc-authentication` 明确域限制与授权依赖故障在 HTTP 探针和已分派 MCP 工具中的返回方式，保留相同的拒绝时机与读取边界。

## Impact

- 在 `packages/mcp-server` 增加独立启动入口和请求适配器，复用 FastMCP、VS-AUTH-02 身份组件、ExtendDB、Cedar 及共享发现函数。配套本地客户端示例、隔离联调脚本与验收报告。
- 原生 AWS 入口、默认 MCP Proxy、两个 stdio 入口和现有探针继续按各自契约工作。范围限于已部署本体的发现。Namespace 管理、上传发布、Web Profile、业务查询、通用 OAuth 客户端注册和外网部署均留在本切片之外。
