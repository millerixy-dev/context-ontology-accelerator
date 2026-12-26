# Proposal

## Why

[核心 MCP 子集](../../../../docs/architecture/coa-sdm-core-mcp.md)需要从原生 `/mcp` 发现已部署的材料词表，并对同一 SDM 模型查询明细和分类计数。已有自托管查询装配只接通显式 Cypher。

## What Changes

- 客户端预配已获准的 namespaceId，通过 OIDC 使用现有 describe_schema 与 query。服务端保留原生工具清单、Schema 和逐请求授权。
- 装配原生 NLtoSQLStrategy、检索依赖、Firewall 和 SDM 执行器，提供显式 SQL 路由。
- 验证 MCP 与 Serve 双重授权、查询就绪条件和端到端结果。

## Capabilities

### New Capabilities

- `sdm-tier2-mcp` 在同一获准域验证词表发现与显式 Tier 2 查询，明细和分类计数与同权限 SDM API 完整结果一致。

### Modified Capabilities

无。

## Impact

仅启用受信 SDM 域的显式 SQL 请求。保留原生工具 Schema、已有发现模式、Cypher 路径及其他调用的原分派。

## Dependencies

实施前须完成三项验收和归档。前两项提供业务能力，第三项提供原生 MCP 扩展点。

- VS-SDM-03（`sdm-ontology-binding`）交付审核后的本体、映射与候选部署证据。
- VS-SDM-04（`sdm-query-execution`）交付单模型执行器契约及完整行集基准。
- `vs-native-mcp-extension-compatibility`（`native-mcp-backend-compatibility`）交付请求级后端选择、身份及客户端隔离和启停回归，含记录型第二目标的验收证据。

以归档后的主规格、实际接口和验收记录为准。05 只注册真实 SQL 路由并验证业务链路，无需另建分派机制、接入全部工具、完成真实 AWS 混合部署联调或等待 VS-SDM-06。详见[自托管设计 · VS-SDM-05](../../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-05)。
