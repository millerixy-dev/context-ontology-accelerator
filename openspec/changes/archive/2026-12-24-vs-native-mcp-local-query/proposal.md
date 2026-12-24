## Why

macOS 本地开发与 VS02A 验收统一使用原生 MCP Server，客户端沿用现有工具清单、输入 Schema 和结果契约。本地 Neo4j 接入原生 `query` 的参数校验与结果处理，并复用既有查询后端。

## What Changes

- 在原生 Streamable HTTP MCP 启动时显式装配本地身份、Cedar、Fuseki 发现和 Neo4j 查询后端。
- 同一个 `/mcp` 提供现有原生工具。显式 `nl_to_cypher` 查询使用回环 Serve，`describe_schema` 使用本地活动本体。
- 复用 Docker 启动本地依赖，补齐 macOS 上原生 MCP 与本地 Serve 的启动说明、结构图和验收步骤，通过原生 MCP 入口完成 VS02A。
- 复用 Keycloak 和 `coa-auth` 登记新用户、绑定主体和授予域角色，再配置最小 QueryGrant，用新身份复跑 VS02A。

## Capabilities

### New Capabilities

- `native-mcp-local-query` 提供原生工具契约下的本地授权、发现与 Neo4j 查询。

### Modified Capabilities

无。

## Impact

涉及 MCP 启动装配、工具分派、本地授权 DAO 和 macOS 本地启动与验收文档。复用本地 Serve 的认证、模型核验和受控 Cypher 执行。
