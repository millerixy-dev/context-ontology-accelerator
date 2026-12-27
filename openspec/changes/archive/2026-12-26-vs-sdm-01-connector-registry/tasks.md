# Tasks

**实施依赖**　可与 [MCP 通用分派扩展](../2026-12-26-vs-native-mcp-extension-compatibility/tasks.md) 并行开工。受信绑定验收归档后，[SDM-02](../2026-12-26-vs-sdm-02-model-discovery/tasks.md) 可开始模型发现。见[实施依赖图](../../../docs/architecture/coa-sdm-self-hosted-connector.md#implementation-plan)。

## 1. 受信登记

- [x] 1.1 建立按 namespace、逻辑 ARN、database 和模型范围限定的注册表，区分扫描与查询凭据引用。用原生请求验证同区登记、仅元数据配置、错误库、越域、伪造引用及未知项。验证未通过鉴权时零绑定访问，记录脱敏配置。
- [x] 1.2 在隔离装配中提供 ListTags 和 Get/Create/DeleteDataCatalog 兼容端点。用原生客户端核对标签、归属、错误码和调用范围，端点缺失时验证零云端请求。

## 2. 生命周期与回归

- [x] 2.1 经 Sources API 创建并回读源和目录，隔离未支持的扫描任务。注入并发、回包丢失和登记冲突，验证重放无重复，失败不误删既有目录。 核对 namespaceId 与 sourceId 回查唯一绑定，创建响应及日志不含密钥。
- [x] 2.2 演练撤权、重复删除与停用，核对本源释放、其他命名空间不受影响，回归未启用装配的原生 CUSTOM_CONNECTOR 和 JDBC 流程。
- [x] 2.3 在禁止 AWS 出网的环境留存管理调用和绑定证据，写明启停及补偿步骤，验收前对本变更运行 OpenSpec 严格校验。
