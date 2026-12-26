# Proposal

## Why

原生数据源创建会校验 Lambda ARN、读取标签并登记 Athena 目录。自托管环境需要在原生请求契约内完成相同的绑定和所有权检查。

## What Changes

- 保留 CUSTOM_CONNECTOR，使用受信注册表解析 ARN 形式的逻辑标识。
- 在同一受信绑定中分开配置元数据和查询凭据引用，供 02 扫描、04 执行及 05 复核。原生创建请求和响应保持不变。
- 在自托管入口提供标签查询和目录管理协议子集，覆盖重复登记、撤权与清理。

## Capabilities

### New Capabilities

- `self-hosted-connector-registry` 让管理员通过原生 Sources API 管理受命名空间约束的自托管连接器。

### Modified Capabilities

无。

## Impact

涉及 SourceRoutes、绑定校验、目录兼容端点及任务隔离。AWS 装配和 JDBC 登记继续使用各自的依赖。

可独立实施。边界与装配见[自托管设计 · VS-SDM-01](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-01)。
