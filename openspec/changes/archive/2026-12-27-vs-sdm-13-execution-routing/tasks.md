# Tasks

**实施依赖**　[SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 验收归档后实施。向 [SDM-09](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 交付默认 SDM 部署，[SDM-10](../../vs-sdm-10-federation-isolation/design.md) 在 09 后独立验证真实关联。见[总体实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)。

## 1. 部署配置

- [x] 1.1 扩展 SqlServeConfig 和 JSON 加载测试。验证省略、sdm、datafusion、null、空串、非字符串及未知值。更新配置示例和升级说明。
- [x] 1.2 在 build_sql_serve_runtime 注入一个后端构造函数。验证所选配置缺失时启动失败，未选后端不要求专用凭据或连接。

## 2. 验收与回退

- [x] 2.1 用同一批单表和已批准 JOIN 分别重启两种配置。默认部署只提交 SQL，显式 DataFusion 部署只调用发布行集。验证请求无法改写配置，不支持、401、403、502、超时及撤权均不调用另一后端。
- [x] 2.2 验证存量实例显式迁移、配置切换重启、移除扩展后的原生启动、MCP、权限与其他源。记录验收范围，严格校验后向 09 交付默认部署。
