## Why

路线 B 的 TTL 部署、提案与读端已分组实施。SDM-09 用真实元数据验证了连接器，但验收脚本替换了目录和存储依赖。还须让用户从原生控制台创建静态单模型 Source，经正式自托管服务扫描、审核，再用同一来源完成发布和查询。

## What Changes

- 保留 1.1–3.3 成果，沿用原生 Scan、归纳、提案、版本与部署 API。
- 接通控制台 Custom Connector、受信登记入口、管理兼容端点与专用扫描 Worker。创建和重扫使用隔离任务表，目录资产经 DataZone 兼容服务持久化到 ExtendDB，审核后由 Data Catalog 交给 Model。
- 新增 TTL 制品部署路径，共用审批、锁、部署 ID、状态和审计。
- 从版本制品及已审核的 SDM 绑定生成清单，原子激活，供 MCP 与 Tier 2 共用。
- 在 Mac 关闭 Fuseki，使用真实身份在浏览器新建 Source，验证真实 SDM 扫描、目录审核、发布、查询和回滚。静态范围由部署者预注册，业务域动态枚举由 013 验收。

## Capabilities

### New Capabilities

- `console-ttl-release` 正式自托管控制台从静态单模型扫描到路线 B 本体发布。

### Modified Capabilities

- `readonly-ontology` 按请求读取 ACTIVE，变更后中止旧请求，保持独立授权。

## Impact

涉及自托管启动与路由、版本部署、TTL 清单、MCP、SQL Serve 及控制台回归。复用[登记](../../../specs/self-hosted-connector-registry/spec.md)与[发现](../../../specs/sdm-model-discovery/spec.md)契约，保留普通源、默认图部署、Smithy 和 Cedar。

## Dependencies

- 实施 [VS-ONTOLOGY-012](../../../../docs/vertical-slices/registry.md#vs-ontology-012)，见[独立规划](../../../../docs/vertical-slices/model-ttl-console-release.md#vs-ontology-012)。由 [sdm-ontology-delivery](../../sdm-ontology-delivery/proposal.md) 总体覆盖，沿用[交接契约](../../sdm-ontology-delivery/design.md)，无需等待伞 change 归档。
- 前置 [010](../../../../docs/vertical-slices/registry.md#vs-ontology-010) 与 [011](../../../../docs/vertical-slices/registry.md#vs-ontology-011) 已归档。后续 [013](../2026-12-30-vs-ontology-013-multi-model-ttl-release/proposal.md) 扩展 Scan，[014](../../vs-ontology-014-sdm-model-induction/proposal.md) 复用生命周期发布多模型。
