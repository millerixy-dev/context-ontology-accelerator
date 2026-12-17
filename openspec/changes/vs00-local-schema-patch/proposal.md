# Proposal

## Why

原生 COA v0.4.0 的 `describe_schema` 在本地关闭认证时会因缺少身份而提前拒绝请求。VS00 独立跟踪临时补丁 **VS00-AUTH-01**，便于在 VS01 的本地 Schema 服务就绪前测试 MCP 契约，并在替代路径就绪后清理补丁。

## What Changes

- 原生 MCP 仅在本机关闭认证且显式配置合成 Schema 文件时，允许 `describe_schema` 读取一个测试业务域。
- 保留认证开启时的 `viewOntology` 检查、未提供测试文件时的拒绝行为和指标工具的身份要求。
- 记录关闭方式、移除条件、回归验证和清理责任。正式本地发现验收通过后移除临时分支。

## Capabilities

### New Capabilities

- `local-schema-fixture`: 在隔离的本地开发环境中验证本体发现工具的输入、过滤、输出与错误处理。

### Modified Capabilities

## Impact

- 影响 MCP Server 的本地配置、发现处理器、测试及开发说明。公开工具参数和部署配置保持不变。
- VS00 不承担权限本地化，也不阻塞 VS01。合成数据不能作为 Fuseki、SQLite、Neo4j 或用户授权的验收证据。
