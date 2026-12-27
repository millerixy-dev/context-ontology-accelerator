# COA 架构评审与系统设计

按评审版本阅读同一行中的材料。文档发布号与上游 COA 软件版本分别管理。代码基线为 COA v0.4.0，提交 `9318d98a`。

**自托管架构**　[AWS 服务替换与开闭原则](./coa-self-hosted-extensions.md) · [架构图](./diagrams/coa-self-hosted-extensions.svg) · 以本体发布与部署为例，区分 COA 原生复用、新增扩展和自托管服务。

**原生查询机制**　[COA v0.4.0 的本体驱动查询](./coa-native-ontology-query.md) · 六个典型场景、MCP 参数与调用路径、三种 Tier 2 策略及 NLU 源码入口。

**自托管 MCP**　[原生 15 个工具的复用设计](./coa-mcp-self-hosted.md) · 工具与权限矩阵、UML 类图与时序图、扩展边界、OpenSpec 垂直切片和验收计划。

**原生指标查询**　[Tier 1 指标查询层设计](./coa-native-tier1-metrics.md) · 图指标、SQL 片段与单指标模板、维度绑定、口径转交及订单金额核对。

**原生结构化查询**　[Tier 2 结构化查询层设计](./coa-native-tier2-query.md) · 四个执行引擎、策略选择与回退、权限边界及 S2 订单核对示例。

**原生推理机制**　[Tier 3 推理引擎](./coa-native-tier3-reasoning.md) · 多步规划、内部工具、证据综合与 Neo4j 扩展建议。

**本体发布**　[单实例 Jena Fuseki 上的本体发布](./coa-jena-publication.md) · 原生 Neptune 暂存图、TDB2 事务边界与 VS01 多图版本切换。

**集群部署**　[Kubernetes 部署结构](../../deploy/k8s/README.md) · 应用入口、集群内服务和存储边界。

**原生 Scan 与 Model**　[资产发现、语义建模与发布](./coa-native-scan-model.md) · Scan 发现技术结构，Model 形成经审核并发布的业务语义。

**原生阶段交割**　[Scan、Model、Serve 的边界与交割](./coa-native-scan-model-serve-contracts.md) · 关系源发现、本体发布和 SQL / SPARQL 查询。

**OSS 自托管 Neo4j**　[阶段交割与原生发布适配](./coa-oss-neo4j-release-adapter.md) · S2 图导入、模型绑定、Cypher 验收及原生版本适配设计。

**本地授权**　[权限体系文档目录](./authorization/README.md) · [原生 COA 权限体系](authorization/core/coa-native-authorization.md) · [方案 C 与切片规划](authorization/core/coa-oss-authorization-plan.md)。

**第一阶段开发排期**　[Neo4j 接入 Tier 2 的八个垂直切片](./coa-oss-query-slices.md) · [VS02 首次执行图查询](./coa-oss-query-slices.md#vs02)，[VS05 完成纯图聚合](./coa-oss-query-slices.md#vs05)，[VS08 验证自动路由](./coa-oss-query-slices.md#vs08)。

| 发布版本 | 架构评审 | 系统设计 | 状态 |
|---|---|---|---|
| 设计 v0.7 · 2026-12-16 | [沿用 Review v0.4](./v0.4/coa-oss-review.md) | [系统设计 v0.7](./v0.7/coa-oss-system-design.md) · [Neo4j ABox 四个模块](./v0.7/coa-oss-system-design.md#kg) · [架构图](./v0.7/diagrams/coa-oss-knowledge-graph.svg) | E10.1–4，关系库导入、语义映射与 Tier 2 查询。沿用 v0.6 三个闭环，待评审及联调 |
| 设计 v0.6 · 2026-12-16 | [沿用 Review v0.4](./v0.4/coa-oss-review.md) | [系统设计 v0.6](./v0.6/coa-oss-system-design.md) · [第 1 节 · 业务场景与 Serve](./v0.6/coa-oss-system-design.md#agent-serve) · [Agent 架构图](./v0.6/diagrams/coa-oss-serve.svg) | 从分析师首问、追问和口径解释推导服务架构及验收。E14–15、C-15–16 待评审 |
| 设计 v0.5 · 2026-12-16 | [沿用 Review v0.4](./v0.4/coa-oss-review.md) | [系统设计 v0.5](./v0.5/coa-oss-system-design.md) · [Agent 与 MCP](./v0.5/coa-oss-system-design.md#mcp) · [调用架构图](./v0.5/diagrams/coa-oss-mcp.svg) | 增加 E11–E13 与 C-12–14，待评审及联调 |
| v0.4 · 2026-12-15 | [Review v0.4](./v0.4/coa-oss-review.md) | [系统设计 v0.4](./v0.4/coa-oss-system-design.md) · [总览](./v0.4/diagrams/coa-oss-architecture.svg) · [知识图谱](./v0.4/diagrams/coa-oss-knowledge-graph.svg) | 已确认 Neo4j 独立、可选、可重建的定位。实施与验收待评审 |
| v0.3 · 2026-12-15 | [Review v0.3](./coa-oss-review.md) | [随 v0.3 发布的设计草案 0.1](./coa-oss-system-design.md) | 历史基线，保留原路径与原图 |

**版本差异**　v0.5 工作区第 1.1 节的 Neo4j 标题标为必需，与其关闭行为及已发布版本存在差异。v0.6 沿用 D-09 已确认的可选定位。

## v0.4 评审重点

- 2026-12-16 修订待评审。先读 [第一阶段三个闭环](./v0.4/coa-oss-review.md#poc-loops)，再对照 [设计 v0.6 的执行与取证步骤](./v0.6/coa-oss-system-design.md#poc-tests)。首期增加 SQLite 重启读回，完整恢复仍归 G5。

- [Review 第 17–19 节](./v0.4/coa-oss-review.md)给出扩展范围、S2 业务样本和 KG1–KG3。原 G1–G4 的通过条件不依赖 Neo4j。
- [设计第 8 节](./v0.4/coa-oss-system-design.md#kg)说明 E8–E10、图版本控制、权限及混合计算。先审阅 D-10、D-11、Q-08、Q-09，再决定是否启动 C-09–C-11。
- 新版本使用独立目录，Markdown 和配图一起归档。后续 OpenSpec 变更引用评审版号、决定编号和用例号。
