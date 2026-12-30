# Proposal

## Why

VS-SDM-02、03、04 分别验证了发现、发布候选和单模型执行，但执行测试自行组装清单，未证明三者可以传递同一份真实发布契约。03 的同事项两份材料在 04 被误判为重复页，02 的序号校验也会拒绝从 0 开始的输出。

## What Changes

- 规范化资源 ID、发布编码和字段序号。复用现有发现清单的摘要快照，让 03 的审批和候选制品引用本次发现的确切契约。
- 让 04 在读取业务行前核对审批引用、受信的活动制品、实时发布身份及授权范围。用一套回环协议验证固定快照上的复合排序，保留同 Hub 的多份材料和重复投影。
- 用 02 实际发现输出贯通 03 原生审核与归纳、04 单模型查询。记录真实 SDM 待核验项，并将真实协议与同权限在线对照列为 05 启用真实源和交付的条件。

## Capabilities

### New Capabilities

无。扩展已有三个能力。

### Modified Capabilities

- `sdm-model-discovery` 规范化发布身份、字段与查询声明，保留可追溯的契约快照。
- `sdm-ontology-binding` 使审核、行键证据和部署候选引用确切的发现快照，防止未核验键自证。
- `sdm-query-execution` 依据活动绑定、有证据支持的分页能力与授权范围执行，保留同 Hub 的不同材料及重复投影。

## Impact

变更限于 [自托管 SDM 连接器](../../../../deploy/shared/sdm-connector)、回环夹具、测试和运维说明。旧清单仍可追溯，缺少可信关联的记录需重扫、复审才能参与新执行流程。沿用原生 Sources、审核、归纳、QueryExecutor 与 QueryResult，保持 Smithy、Cedar、原生启动和其他源不变。通用扫描代次管理、治理全量核验服务、额外分页策略、AWS 连接器、SDM 引擎修复、MCP 路由和多模型联邦均在本切片范围外。

## Dependencies

以 [02 发现](../../../specs/sdm-model-discovery/spec.md)、[03 绑定](../../../specs/sdm-ontology-binding/spec.md)、[04 执行](../../../specs/sdm-query-execution/spec.md) 的主规格为基线。03 和 04 已归档，二者共同依赖 02。04A 完成回环贯通和回归、记录真实环境阻塞并归档后，连同已归档的 MCP 通用分派扩展作为 05 开工基线。[05](../2026-12-27-vs-sdm-05-tier2-mcp/proposal.md#dependencies) 负责激活、OIDC、Serve 和真实 MCP 验收，须在开放真实 S00017H 查询前核验上游契约和同权限数据基准。
