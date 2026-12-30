# 企业 K8s：SDM + Fuseki（规划）

[路线选择](../README.md) · [完整拓扑与比较](../../../docs/architecture/coa-enterprise-k8s-topologies.md) · [SDM + RDFLib 已有装配](../sdm-rdflib/README.md)

**交付状态：规划，尚无可执行 Kustomize overlay，也未完成 Engine → Fuseki → SDM SQL 的统一版本验收。** 复用已有 Fuseki/SPARQL、图发布和 SDM 执行组件，不表示它们已在本路线形成闭环。

## 部署拓扑

首版规划一个单副本应用 Pod（`Recreate`），包括通用 API、SDM entry、专用 worker、资产/目录/凭据/持久评审适配器、Engine、原生 MCP、独立 SQL Serve。保留回环通信以降低首期装配变更。ExtendDB、OIDC、S3 兼容存储、生成模型及所需向量/嵌入服务位于独立工作负载或企业已有服务。

Fuseki/TDB2 独立 StatefulSet + PVC，通过 ClusterIP 供应用访问。首版规划隔离写端 `fuseki-model` 与查询 A/B 槽 `fuseki-a`、`fuseki-b`；这是复用现有隔离方式的候选设计，不是要求恰好三台物理机，也不是已实现清单。后续如合并为单服务内命名图，须证明候选隔离、原子切换、读一致性和恢复，再另行实现。

- MCP 从获准活动 Fuseki 图发现本体；SQL Serve 从同一发布的本体/映射构造 SQL 上下文，仍调用 SDM `/v1/sql/query`。
- Fuseki 不存 SDM 业务行，不执行业务 SQL。无需 Neo4j、业务图导入器或 Ontop。
- 查询账号只读；只有发布适配器可以写候选图。写端、中间件与对外业务入口分开授权，更新/GSP 接口不向 Agent 开放。

## 发布契约（待实现）

Model 是活动发布的唯一写入者。一次发布必须绑定 namespace、Engine 版本、deployment ID、SDM 候选版本、绑定/映射摘要、Fuseki 图或槽标识以及放行证据。

规划流程为：生成不可变发布快照 → 装载候选图/映射 → 读端按受信候选身份确认 → 条件切换唯一活动记录 → MCP/SQL 固定该发布并在交付前复核。活动指针写入失败、单读端确认失败或范围漂移均保留旧活动状态/拒绝结果，不返回部分数据。

**不能直接使用 `ONTOLOGY_DEPLOY_BACKEND=ttl` 并把 Fuseki URL 填成发布根目录。** 现有 TTL `/ops/deploy-verify` 确认的是磁盘制品摘要，需新增图读端确认适配。现有 S2 控制状态与 Engine ACTIVE 不是天然同一真相；旧 S2 可作为迁移工具复用，最终必须由一个权威活动记录驱动，不能让两者分别激活。

现有 `SCL_MCPX_STATE_DIR`/图读取和 SQL 非 TTL 分支可作为复用入口，SQL 非 TTL 分支还需要 `SDM_SQL_VECTOR_FACTORY`。这不是生产配置完成声明；必须验证语义/映射版本固定、模型适配、图查询与权限。规划配置 schema 确定前不新增看似可用的 env 样例。

## 具体补齐工作

| 工作 | 目标/完成条件 |
|---|---|
| 发布与图适配 | 复用 Engine 版本快照；新增候选装载、图/映射摘要、双读端确认、唯一活动条件提交；A→B→A 一致 |
| SDM 图读端装配 | MCP 与 SQL 的 ModelReader/检索器读取同一活动发布；SDM 版本/范围/证据复核；无权限先拒绝后读 |
| 状态迁移 | 设计 Engine 与旧 S2 的衔接、恢复和关闭旧写入；不能双写两个 ACTIVE |
| Fuseki 资源 | StatefulSet、PVC、Service、认证、写/读身份、网络策略、备份和恢复；验证 ARM 镜像 |
| 应用镜像 | 包含 SDM、图发布适配器、MCP/Serve、受信 OIDC 与完整锁定依赖；不启动时安装包 |
| 初始化与配置 | SDM 专用任务表、目录表、OIDC 绑定、图/版本记录、桶及绑定/证据；路径和权限模板 |
| 运行与入口 | 同 Pod 装配、回环代理、企业 HTTPS OIDC、外部 MCP/流式代理、能力对应探针与持久评审 |
| 验收 | SDM 真实换票/元数据/SQL、真实生成模型、明细/计数/分组对账、图漂移/断网/撤权/重启拒绝路径 |

## 与 RDFLib 路线切换

路线迁移是受控发布，不是失败回退。先停止新查询并排空，验证目标读端、绑定、状态与语义等价，统一切换 MCP/SQL 的发布来源，再完成对账后放行。不得同时启用 TTL 与 Fuseki 来源或在查询失败时自动切换。快照、图和控制记录须一并纳入一致性备份。
