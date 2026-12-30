# Model 与 Serve 统一原生本体发布的 VS 规划

**路线 A 暂缓。** 002 已完成，003–008 全部暂缓。优先实施[路线 B 的 011](rdflib-ttl-readonly.md#vs-ontology-011)。下文为恢复后的范围和依赖。 [台账](registry.md#原生本体发布与单实例-fuseki)已正式登记 VS-ONTOLOGY-002 至 008。停止开发的是[单 JVM 双 TDB2 槽位方案](../architecture/coa-jena-publication.md)。后续由原生部署器在同一 TDB2 数据集内管理候选图和在线命名图，Model 与 Serve 共用一个 Fuseki。006 仍是迁移目标。

## 与政务只读方案的关系

| 使用场景 | 发布和读取方式 | 独立 Fuseki |
| --- | --- | --- |
| 政务 ARM 无容器，单模型、低频整版发布、在线只读 | 首选 [RDFLib + TTL + 瀚高版本控制](../architecture/coa-arm-native-highgo-domestic-rdf-deployment.md)。对象存储保留版本化制品，瀚高管理有效版本、摘要与绑定。MCP 和 Tier 2 校验同一版本后在进程内读取 | 目标 0 个 |
| 需要保留原生在线图写入和命名图切换 | 按本文 002–008 推进统一原生发布。政务环境选用 Fuseki/TDB2 须取得客户准入，国产 RDF 为另一备选 | Fuseki 路径目标 1 个 |

[009–011 只读规划](rdflib-ttl-readonly.md)可独立推进。010 验证了读取已发布的制品。若政务内网还要直接建模并发布，须先完成政务设计第 7 节 M11 的制品发布改造，现有原生在线写入仍依赖 RDF 服务。

<a id="implementation-audit"></a>

## 实施核查（2026-12-29）

核查基于 dev/v0.4.0 的 `2079019` 和本机工作区，包括尚未提交的 K8s 清单。以下区分实际运行数、清单期望副本数与验收范围。

| 范围 | Fuseki 数量 | 核查依据 |
| --- | --- | --- |
| 整套自托管 standalone | **3 个** | [三实例拓扑](../architecture/diagrams/coa-k8s-standalone.svg)与 [RDF 清单](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/rdf.yaml)一致。Model 写入 fuseki-model，Serve 使用 S2 的 fuseki-a、fuseki-b，各 1 副本。standalone-activated 只将查询工作负载从 0 调到 1，Fuseki 仍为 3 个 |
| self-hosted 外接模式 | 自建 0 个，依赖外部 3 个角色端点 | [接入说明](../../deploy/enterprise-k8s/neo4j-fuseki/apps/README.md)要求独立模型写端和两个查询槽。清单不创建 Fuseki，外部实际进程数需在服务端核查 |
| Mac Docker Desktop | **运行 5 个** | 14:29 CST，desktop-linux。[VS01 零售](../../deploy/macos/vs01/compose.yaml) 3031、3032，[本地控制台](../../deploy/macos/vs-onto01/compose.yaml) 3033、3034，[原生引擎](../../deploy/macos/vs-onto-engine-local/compose.yaml) 3035。三套独立项目，排除已退出容器 |
| 单模型 TTL 只读验收 | 查询依赖 **0 个** | [010 验收](../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/acceptance.md)期间停掉上述 5 个容器，MCPX 与 SQL Serve 读取同一清单，结束后恢复。未验证统一发布或整套迁移 |

复核时用 `docker ps` 按项目与映射端口计数。分别用 `kubectl kustomize deploy/enterprise-k8s/<目录>` 渲染三套配置，仅统计运行 Fuseki 服务的工作负载副本，排除客户端、转发容器和 Service。各套清单不能相加。本机没有配置 kubectl 上下文，无法确认远端集群的运行副本数。

### 逐项实施证据

核对活动和归档 change、实现调用点及验收记录。仅 002 有对应实施 change 和验收。003–008 尚未建立实施 change，以下现有能力可供复用。

| VS | 状态 | 已核实的能力与缺口 |
| --- | --- | --- |
| [002](#vs-ontology-002) | 已完成 | [原生部署读取器](../../libs/model-runtime/src/coa_model_runtime/native_release.py)按固定响应判定部署并核验制品。[验收记录](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/acceptance.md)已归档，本次复跑读取器单测 39 项通过。范围不含真实 API 往返 |
| [003](#vs-ontology-003) | 规划中 | `read_native_ontology_release` 仅见定义与单测。[MCP 发现](../../packages/mcp-server/src/coa_mcp/local_discovery.py)读取 LocalControl 或 TTL，尚未按 002 的判定读取原生在线图 |
| [004](#vs-ontology-004) | 规划中 | 已有策略分派，但 SQL 与 Cypher 各自注册发现路由，尚未共用原生部署快照和统一绑定接口 |
| [005](#vs-ontology-005) | 规划中 | 原生部署器和本地槽位切换各自存在。缺少 MCP 与 Serve 联合排空、SDM 绑定重验、重启恢复及回滚无混版的验收 |
| [006](#vs-ontology-006) | 规划中 | 现有清单仍分开部署模型写端和 S2 双槽，尚未验收单实例迁移、重建与恢复 |
| [007](#vs-ontology-007) | 规划中（暂缓） | 现有 Cypher 读取器校验 S2 清单与图绑定，未接入原生部署身份。VS02A 仍为活动前置 |
| [008](#vs-ontology-008) | 规划中 | SDM 已有模型审核、就绪检查和 TTL 查询证据，尚未通过 004 接口绑定原生部署 ID 并验证部署变化时拒绝查询 |

## 首期范围

目标是让管理员只通过 COA 原生流程发布、部署和回滚本体。MCP 发现与 Serve 查询共同读取同一份已部署本体。整套自托管环境只运行一个 Fuseki，由原生部署器独占本体写入，Serve 只读。当前只接入 SDM 语义模型，按原生部署身份核验模型绑定、数据版本和查询授权。

| 取舍 | 首期约定 | 影响 |
| --- | --- | --- |
| 交付对象 | 一个受管 Namespace、一份原生本体和一个已发布 SDM 模型。用第二域做隔离反例 | 分别验证 `describe_schema` 和显式 Tier 2 `nl_to_sql`。多本体合并、自动生成物理映射及跨后端联邦查询不在首期范围 |
| 切换可用性 | 原生部署前暂停并排空该域的发现和查询。新本体核对成功即可恢复发现，各后端通过自身绑定校验后分别恢复查询 | 接受短暂维护窗口和单实例故障风险。单个后端故障不阻断已就绪的发现或另一后端 |
| 过渡存储 | SDM 沿用发现快照、审核证据和就绪记录 | 活动本体版本由原生部署决定，无需 S2 状态卷 |
| 迁移范围 | 优先改造自托管整套部署、接入已有服务的应用清单及对应验收入口 | 原生 AWS 默认路径与历史双槽工具保持兼容。新装配不启动旧槽位，也不要求预先部署另一套 RDF |

## 现状与目标的差异

[现有适配设计](../architecture/coa-oss-neo4j-release-adapter.md)的第 2 至 5 节提出从原生制品再次部署自托管 RDF。这里保留来源追踪、图代次核验与回退要求，取消第二次 RDF 装载和独立的本体切换。旧设计及当前架构图由 006 随迁移结果更新。

- [原生部署器](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)先切换命名图和 ACTIVE，再处理向量、登记、`latest/` 和通知。通知可早于任务成功。只有活动版本或一条事件，无法证明部署完整成功。
- [旧槽位部署器](../../packages/ontology-engine/src/coa_ontology/local/deploy.py)要求隔离候选数据集并核对完整图集。把两个槽的地址都指向同一实例会破坏该约束。新装配只消费原生在线命名图，不调用旧槽位写入逻辑。
- [MCP 发现](../../packages/mcp-server/src/coa_mcp/local_discovery.py)直接读控制库，[Serve 模型读取器](../../packages/context-manager/src/coa_serve/tier2/cypher/model_reader.py)还校验清单和图绑定。[SDM 就绪检查](../../deploy/shared/sdm-connector/sdm_connector/readiness.py)还要重核目录与模型证据。三者须使用同一原生版本判定，分别授权。
- [Cypher 装配](../../packages/mcp-server/src/coa_mcp/local_native.py)和 [SQL 装配](../../packages/mcp-server/src/coa_mcp/backend_extension.py)当前都会注册发现路由。[原生分派器](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)拒绝重叠注册。新装配由公共入口登记一次发现，适配器只登记各自的查询策略，保留冲突检查。

## 切片与验收顺序

| VS | 可独立演示的结果 | 前置实施范围 |
| --- | --- | --- |
| [002](#vs-ontology-002) | 运维人员能判断某一原生版本是否已完整生效 | 原生版本只读契约 |
| [003](#vs-ontology-003) | 获准用户通过 MCP 读到单实例上的原生本体 | 002、原生自托管引擎后端 |
| [004](#vs-ontology-004) | 只注册一次发现，按域与显式策略选择独立的模型绑定适配器 | 003 |
| [007](#vs-ontology-007) | 暂缓 Neo4j 原生本体绑定 | 恢复时依赖 004、VS02A 授权查询 |
| [008](#vs-ontology-008) | 仅启用 SDM，按原生本体查询获准材料明细与分类计数 | 004、已归档的 SDM 绑定与 SQL 查询能力 |
| [005](#vs-ontology-005) | 完成 SDM 路径的原生换版、故障恢复与回滚，无混版响应 | 008 |
| [006](#vs-ontology-006) | SDM 的 Kubernetes 部署只使用一个 Fuseki | 005 的 SDM 换版验收 |

**恢复后的实施与验收顺序**　002 → 003 → 004 → 008（SDM 绑定）→ 005（SDM 换版）→ 006（SDM 迁移）。007 及 005、006 的 Neo4j 路径暂缓。后续验收仅覆盖 SDM，保留公共扩展接口和历史图查询设计。

002 已按只读 API 契约和固定响应样例验收。003、004、008 在隔离环境消费稳定部署，换版期间关闭受管入口。005 验证运行中切换后，006 才移除对应配置的双槽依赖。各节验收均为拟验证条件。

**当前排期风险**　003 依赖的[引擎后端](../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend/tasks.md)已完成 SeaweedFS + ExtendDB 自托管组件验收并归档，客户现场适配另行进行；已知限制以验收报告为准。[VS02A](../../openspec/changes/vs02a-authorized-first-order-query/tasks.md)仍是活动 change，仅作为 007 的前置。008 的真实行集验证与 [VS-SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) 关联，单独追踪。开始对应切片前复核前置实施范围的归档与主规格。

<a id="vs-ontology-002"></a>

### VS-ONTOLOGY-002　判断原生部署是否可消费

**实施 change**　[vs-ontology-002-native-release-reader](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/proposal.md)（已归档）· [台账](registry.md#vs-ontology-002)

通过[原生版本 API](../../models/src/main/smithy/ontology-graph.smithy)只读获取 `ListOntologyVersions`、`GetOntologyVersion` 和 `GetOntologyDeployment`。用受控实例、Namespace UUID、`ontologyId`、整数版本、`deploymentId` 和清单摘要标识本次部署。按不可变清单核对 `ontology.ttl` 长度和摘要，不从可变的 `latest/` 推断版本。

- A 生效、B 仅发布时仍选 A。B 切图前失败，若 `servingDeployment` 仍能证明 A 完整生效，仍选 A。区分最近尝试与正在服务的部署。
- 仅接受状态为 `PUBLISHED` 且高于退役下界 `resetAfterVersion` 的版本，要求 `activeVersion` 与 `servingDeployment` 对应、部署状态为 `DEPLOYED` 且 `partial=false`。部署中、切图后失败、无可证实部署 ID、摘要冲突或跨域输入均不能放行。覆盖旧本体首次登记但未执行部署的情况。
- 重读同一次部署得到相同结果。同版本重新部署产生新的部署身份。读取故障不得改写原生状态或沿用旧缓存。交付脱敏的判定样例和原生 API 契约测试。

<a id="vs-ontology-003"></a>

### VS-ONTOLOGY-003　从单实例发现原生本体

**前置 change**　[vs-ontology-002-native-release-reader](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/proposal.md)（已归档）提供原生部署判定。完整前置条件见[台账](registry.md#vs-ontology-003)。

通过 [MCP 路由注册点](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)装配受控发现。授权后用 002 选定部署，对照[原生图名规则](../../packages/ontology-engine/src/coa_ontology/stores/neptune_db_graph.py)与 [Jena 读取范围](../../libs/model-runtime/src/coa_model_runtime/jena.py)，由服务端确定唯一在线图。验证 UUID、原生本体 IRI 编码及图前缀，拒绝默认合并图、候选图和客户端指定图名。

- 用两个有可区分属性的原生版本验证发布 B 仍读 A、部署 B 后只读 B。核对 `ontologyVersion`、类、属性、关系和过滤，不把部署器附加的投影元数据当成业务声明。分别验证原生文件完整性与在线语义，避免将整张在线图与 Turtle 文件逐字节比较。
- 未获 `viewOntology`、凭据无效或跨域时，部署和 RDF 新增读取均为零。在线图缺失或不完整时拒绝返回部分模型。SDM 离线时仍可发现已核验的本体。
- 只读身份能查询，不能更新或管理数据集。无需旧槽、第二次发布或业务后端凭据。保留现有回环端点限制，交付同组请求的授权和响应对照。
- 增加 SDM 材料本体验收样例。核对已部署版本的名称、份数、必需性及类型属性。发现期间 SQL 执行与 SDM 业务取行均为零，发现成功不自动授予查询权。

<a id="vs-ontology-004"></a>

### VS-ONTOLOGY-004　统一模型读取接口与后端绑定扩展机制

复用 002 的部署判定与 003 的受控发现，提供只读模型快照和可注册的绑定校验接口。公共层只处理受信域、原生版本与部署身份、制品摘要、在线图范围和一致性复核。适配器按域与策略登记，分别提供绑定证据、就绪判定和失效原因。通过依赖注入装配，公共层不导入具体图驱动或 SDM 客户端。

- 用测试替身独立验收仅发现、单策略、两种策略并存、卸载和重复注册。每个受管域只匹配一条发现路由，各显式策略只命中对应后端。冲突注册拒绝启动，非目标请求沿用原生分派。
- 验证发现与查询分别判权。MCP 转发前和 Serve 读取前独立授权，绑定不能代替用户权限。已选后端缺失、失效或拒绝时终止该请求，不串用凭据、不切换策略。
- 对相同原生版本重新部署，旧部署身份下的绑定不得继续放行。一个适配器失效时，发现和另一个有效策略仍可用。交付路由命中、调用次数及版本校验的契约测试记录，无需真实业务后端。

<a id="vs-ontology-007"></a>

### VS-ONTOLOGY-007　Neo4j 原生本体绑定适配

**暂缓。** 以下为恢复 Neo4j 工作时的参考范围。

仅启用 `nl_to_cypher`，不配置 SQL 入口或 SDM 凭据。在 [Serve 装配处](../../packages/context-manager/src/coa_serve/local_serve.py)注入模型读取策略。复用[映射校验](../../libs/model-runtime/src/coa_model_runtime/lpg.py)、[图绑定](../../libs/model-runtime/src/coa_model_runtime/graph_binding.py)及[在线声明检查](../../packages/context-manager/src/coa_serve/tier2/cypher/online_check.py)。原生部署身份与经审核的 LPG Schema、语义映射、查询词表、图源、图代次及核验报告分别留痕。扩展制品更新可单独重新核验，不能改写原生快照。

- 将现有 S2 样例的多图声明出处逐项核对到原生在线图。完整 IRI、声明类型、定义域、值域、业务键或关系方向不一致时拒绝激活。保留独立导入交接、核验账号与查询账号的只读证明。
- 经真实 OIDC、原生 MCP 和独立 Serve，以受限样例授权查询 O001，仅返回订单号和支付状态。越权订单 O003、越权金额或缺失 QueryGrant 在业务读取前拒绝。仅有查询权的用户无需先获得发现权。
- 映射过期、同版本换部署 ID、代次不符、证明失效或依赖断开时，拒绝旧绑定，不回退到 SQL、其他图或历史模型。交付关联部署 ID、图代次、核验报告与业务读取次数的脱敏记录。

<a id="vs-ontology-008"></a>

### VS-ONTOLOGY-008　SDM 原生本体绑定适配

仅启用 `nl_to_sql`，不配置 Cypher 入口、LPG 制品或 Neo4j 凭据。复用[目录与键绑定](../../deploy/shared/sdm-connector/sdm_connector/binding_candidate.py)、[就绪检查](../../deploy/shared/sdm-connector/sdm_connector/readiness.py)和[查询执行器](../../deploy/shared/sdm-connector/sdm_connector/query_executor.py)。把原生部署身份与域、源、逻辑表、发现快照、模型发布版本及校验值、已审核列与行键、映射版本关联。保留现有 SQL 执行与授权机制。

- **契约验收。** 用可复现的材料模型和回环服务，经 MCP 与独立 SQL Serve 查询明细和按类型计数。与同权限、同版本、同快照的基准逐项核对，保留重复行和空值。验证同一事项下两个不同材料键不被合并，分类计数按行计算。
- **拒绝与失效。** 仅有发现权、越域、未授权列、缺失审核、源标记可查但无有效就绪记录，以及部署 ID、模型校验值或行键漂移，均在业务取行前拒绝。读取后交付前再次核对绑定与权限，失效时丢弃结果。SDM 不可用时不调用 Neo4j 或云端替代服务。
- **真实环境。** 008 的交付边界为原生绑定适配和回环契约。独立保存模型身份、部署 ID、基准差异与取行次数。真实凭据、完整查询页和真实行集对照由 [VS-SDM-09 验收记录](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md)跟踪。该记录末次补充确认凭据恢复、真实验收脚本 7/7 通过，仍缺读取快照与响应字段等放行证据。契约验收不能代替真实查询放行，未通过时保持真实 SDM 查询关闭。

<a id="vs-ontology-005"></a>

### VS-ONTOLOGY-005　受控换版、恢复与回滚

在自托管入口协调维护窗口。覆盖原生控制台、API 和可直达的受管读写入口，先阻止新请求并排空在途请求，再允许授权操作员发起原生部署。不能排空时不开始切换。用持久化操作记录和条件更新防止并发覆盖。事件仅触发重新读取，漏报由定期对账恢复。

- 首次部署、A 到 B、B 回滚至 A 均走原生部署流程。先复核原生部署与在线图，再开放发现。重新核验 SDM 发布版本、快照、审核映射与就绪记录后，方可恢复查询。回滚使用新的部署 ID，旧绑定不能直接复用。
- 注入通知早到、重放、漏报、切图后向量失败、图激活失败、SDM 契约漂移、进程重启和并发部署。无法确认状态时保持相应入口关闭。重启后先读回、再续跑，禁止二次写图或重复激活。
- 准入、业务读取前及交付前检查相应部署和绑定。模拟绕过协调入口的外部切换，发现状态变化即丢弃不一致结果。记录计划内排空与计划外复核的保障差异、维护时长和恢复步骤，不承诺跨存储原子性。
- 记录 A 到 B 再回 A 的发现、SDM 查询和故障恢复结果。原生部署不可信时关闭受影响域的全部受管读取。只有 SDM 绑定失效时，关闭 SDM 查询，已核验的本体仍可发现。

<a id="vs-ontology-006"></a>

### VS-ONTOLOGY-006　单实例编排与迁移验收

更新[应用入口](../../deploy/enterprise-k8s/neo4j-fuseki/apps)、[整套部署](../../deploy/enterprise-k8s/neo4j-fuseki/standalone)及[查询启用入口](../../deploy/enterprise-k8s/neo4j-fuseki/standalone-activated)。保留 `fuseki-model`，将查询端接到同一实例的只读入口。核对 Shiro、Secret、回环转发、探针、网络策略、初始化与拓扑文档。确认查询 Pod 不持有写端凭据。

仅验证 SDM 部署配置、启动探针、权限与停用行为。部署无需 Neo4j、S2 卷或图账号，启用查询适配器不增设 Fuseki。SDM 回环演练和真实查询放行分别记录。

- 渲染结果中 Fuseki 仅有一个 StatefulSet、一个 Service、一份数据卷模板。查询端无 A/B 槽地址、探针或专用凭据依赖。按当前 10 GiB 卷规格，运行所需的 Fuseki 存储从 30 GiB 降至 10 GiB。保留的历史卷另计。
- 在授权的隔离集群演练全新安装和三实例迁移。先备份并核对旧卷、映射和报告，再暂停流量、验证原生版本、按后端重新绑定并切换入口。没有匹配的原生版本时停止迁移。未验收前保留旧数据和恢复清单，不自动删卷。
- 重建 Pod 后不重灌样例，复跑发现、受限查询、拒绝、换版和回滚。演练迁移失败时恢复相匹配的旧配置、旧卷及绑定。单独记录清单检查、真实集群结果和未验范围。同步更新架构图、部署手册和旧适配设计的适用范围。

## OpenSpec 推进约定

1. **按切片推进。** 恢复后按 SDM 路径推进，005、006 的实施 change 明确标注 SDM 范围。各自逐项记录关联 VS、依赖、规格差异、设计、任务和验收证据。下游实施前确认明确依赖的前置实施 change 已验收归档并同步主规格。现有活动依赖见台账，不把历史范围或现场验收自动计入本规划。
2. **遵循开闭原则。** 优先复用端点配置、兼容协议、注册与依赖注入，剩余差异由外围适配器处理。依赖从扩展指向原生只读 API 与既有运行库。原生引擎不依赖 Neo4j 或 SDM，不增加部署模式分支。若现有扩展点不足，先提交证据、最小兼容方案和回归范围供评审。
3. **规格对照。** 保留[旧本体生命周期](../../openspec/specs/ontology-lifecycle/spec.md)和[独立发布管理](../../openspec/specs/local-ontology-release-management/spec.md)的隔离要求。新装配单独界定维护窗口。逐项对照[本体发现](../../openspec/specs/ontology-discovery/spec.md)、[原生 MCP 查询](../../openspec/specs/native-mcp-local-query/spec.md)、[图源核验](../../openspec/specs/neo4j-graph-source/spec.md)及[显式 Cypher](../../openspec/specs/tier2-cypher-strategy/spec.md)。SDM 对照[本体绑定](../../openspec/specs/sdm-ontology-binding/spec.md)、[执行契约](../../openspec/specs/sdm-query-execution/spec.md)和 [Tier 2 MCP](../../openspec/specs/sdm-tier2-mcp/spec.md)。
4. **每片都做开关回归。** 启用时验证成功、拒绝、依赖失败与跨域隔离。关闭扩展并移除专属配置后验证 AWS 默认启动、Smithy、Cedar、MCP 工具及原有路由行为。严格规格校验与运行验收分别留证。
