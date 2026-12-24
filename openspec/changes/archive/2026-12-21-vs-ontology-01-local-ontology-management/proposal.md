# Proposal

## Why

[VS-ONTOLOGY-01](../../../../docs/architecture/authorization/related/ontology-management/vs-ontology-01.md) 让 Namespace Owner 在本地控制台上传、浏览参考本体，并选择供 MCP 发现的模型。原生 COA 0.4.0 已能轮询登记清单、通过接受 Proposal 发布归纳版本，VS01 已能通过 CLI 发布和部署多图模型，仍缺少从受控 Web 请求到指定本地修订和活动部署的衔接。

## What Changes

- 在隔离的 ExtendDB 上验证原生 Registry 分页、IngestJob 读取与幂等记录（D1–D3），再验证并发写入、单次消费与中断恢复（D4）。分别记录原生行为、存储兼容性和本地适配后的业务结果，按证据选型。
- 复用六项原生 HTTP 契约和现有清单轮询，补充本地 S3 兼容直传、按 jobId 跟踪、治理校验、持久登记与跨域隔离。同一请求可重试，已有正式登记的本体不能被普通上传覆盖。
- 每次请求复核 Web 身份、目标 UUID、域状态和 Cedar 决策。隔离不同域的同名类和暂存对象。依赖故障时停止相应操作，恢复后重新判权。
- 增加 OSS 本地模型管理路径。管理者可由成功登记创建修订，也可显式导入同一本体的新修订。通过可发现性检查后，选定完整清单交由 VS01 发布和部署。保留参考登记与归纳版本的独立来源，只有部署成功才改变 `describe_schema`。
- 以 O01–O06 覆盖真实浏览器、存储、授权故障和 HTTP MCP 观察结果。范围不含自动归纳、编辑删除、图查询或新增 MCP 工具。

## Capabilities

### New Capabilities

- `local-ontology-catalog` 本地受控上传、导入任务、持久登记与域内浏览。
- `local-ontology-release-management` 显式创建与导入模型修订，检查可发现性，发布、隔离部署并核验发现结果。

### Modified Capabilities

无。[ontology-lifecycle](../../specs/ontology-lifecycle/spec.md) 继续定义本地模型生命周期，[ontology-discovery](../../specs/ontology-discovery/spec.md) 继续定义发现语义。新增 Web 入口沿用身份、授权与 Profile 约束，保留既有 CLI 和 MCP 合约。

## Impact

- 在本地 Web 入口和 `packages/local-control-plane` 装配上传、图读取和模型编排适配器。可信读取、结果重建、条件接管与失败占位回收由本地适配层负责。保留原生 DAO、Registry、任务与幂等框架、AWS 入口及处理器、Smithy 生成物、Cedar 种子、VS01 核心和 MCP 工具契约。
- 遵循[权限规划的开闭原则](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md#L15)。继续使用 VS01 的 SQLite / LocalControl、LocalArtifacts 和 Fuseki。新增独立 SQLite 目录库仅在实测证明原生复用及外围适配仍有阻断、并完成选型复核后才考虑，验证前不建库。
- 本轮可评审。实施前须完成 [VS-CONSOLE-02](../../../../docs/architecture/authorization/implementation/slices/vs-console-02.md) 验收与归档，按归档后的主规格复核 Owner 授权、域状态与 UUID 映射。
