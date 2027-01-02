# 垂直切片与 OpenSpec Change 登记台账

本台账以当前主仓库 `context-ontology-accelerator` 工作树为范围，覆盖 `openspec/changes/` 中现有活动和归档 change，以及相关规划文档中的已编号切片。`活动`、`已归档`是 change 的目录状态；VS 状态单独列示，不由 change 归档推断完成。具体验收范围、延期和依赖以所链接的任务、验收及设计为准。当前工作树中 VS02C 目录已有重命名，按工作树现名登记。

历史编号保持原样，不自动换算为新编号。台账中“关联”区分实施、总体覆盖、配套和阻塞等关系；关联不自动代表同一验收范围。负责人尚未统一登记，分配来源为下列链接的历史 change 或规划文档。

## 当前查询排期

1. [VS-SDM-014](#vs-sdm-014) 已统一正式 SQL 执行入口并归档；[VS-SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md) 的 S00017G 单模型验收（真实授权、模型版本、数据读取范围、独立基准对照）已于 2026-12-29 完成。下一步 VS-SDM-10 联邦验收单列。
2. **优先路线 B**，推进 [011](#vs-ontology-011) 的 Coding Agent 模拟端点和真实 SDM 验收。**路线 A 的 003–008 全部暂缓**，保留规划与编号。恢复后原生本体绑定走 [008](#vs-ontology-008)，换版和迁移只验收 [005](#vs-ontology-005)、[006](#vs-ontology-006) 的 SDM 路径。绑定回环测试不能替代真实数据查询验收。
3. 暂缓 Neo4j 专项，包括 VS02A 后续工作、VS02B、VS02C 和 [007](#vs-ontology-007)。保留原 VS 状态和 change 记录。SDM 交付无需等待这些切片。

## 领域与编号分配

| 领域 | 范围 | 历史占用与新编号起点 |
| --- | --- | --- |
| SDM | 语义数据模型连接、执行与验收 | 历史 01–13 及 04A，014 暂定，下一编号从 015 起检查分配 |
| AUTH | 身份与授权 | 历史 01–02；新编号从 `VS-AUTH-003` 起检查分配 |
| CONSOLE | 控制台 | 历史 01–02；新编号从 `VS-CONSOLE-003` 起检查分配 |
| MCP | MCP 接入 | 历史 01；新编号从 `VS-MCP-002` 起检查分配 |
| ONTOLOGY | 本体管理与发布交付 | 历史 01，单实例规划 002–008，只读验证 009、正式接入 010，真实模型验证 011，012–015 为 SDM 本体交付，016–017 为 Explorer 活动 TTL 浏览 |
| POC | 独立兼容性验证 | 历史 01；新编号从 `VS-POC-002` 起检查分配 |

上述起点是本次盘点结果，分配前仍须重新检查合并基线、台账和其他规划。同领域历史编号的数字部分按整数判重：`01` 与 `001` 占用同一序号，`04A` 保留独立历史身份且基础数字 `04` 已占用。分支新编号合入集成基线前为暂定，合入后正式保留；冲突处理按 AGENTS.md 执行。旧式 `VS00`–`VS08` 及其字母后缀没有领域，不自动归入新领域。若新领域适合承接查询工作，先登记其代码与范围，再分配编号。

## 已有切片及历史名称

VS 状态按 AGENTS.md 定义；“已完成”限于验收记录明确的交付范围，不代表延期或真实环境项已验证。已归档但仍有切片目标待验收的条目标为“验收中”。change 栏的“实施”表示关联类型，不表示 VS 状态。证据为历史记录，并非本次重新运行的测试。

| 历史 VS | 目标 | VS 状态 | 对应 change / 状态与关系 | 验收证据与范围 |
| --- | --- | --- | --- | --- |
| VS00 | 临时 schema 补丁 | 进行中 | [vs00-local-schema-patch](../../openspec/changes/vs00-local-schema-patch/)（活动，实施）；跟踪临时补丁 VS00-AUTH-01 的移除 | [记录](../../openspec/changes/vs00-local-schema-patch/tasks.md)：临时补丁已实施；移除及回归任务 2.1–2.3 未完成 |
| VS01 | 本体及 Neo4j 模型发现 | 已完成 | [vs01-neo4j-model-discovery](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/)（已归档，实施） | [记录](../local/vs01-dev-environment.md)：本机 M1 范围通过；独立只读账号及正式图源激活当时延期，见该记录 7.2/7.3 |
| VS02 | 单订单查询 | 已完成 | [vs02-neo4j-order-query](../../openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/m2-acceptance.md)：M2 隔离合成图范围通过；真实部署、独立只读账号及缺图场景当时未验证 |
| VS02A | 授权首单查询 | 验收中 | [vs02a-authorized-first-order-query](../../openspec/changes/vs02a-authorized-first-order-query/)（活动，实施）；另有关联的原生 MCP 配套实施与验收及固定测试账号，见下表 | [记录](../../openspec/changes/vs02a-authorized-first-order-query/acceptance.md)：真实服务首单、拒绝用例与任务 1.3 双进程 OIDC 矩阵已验，后续暂缓 |
| VS02B | 在途撤权 | 规划中 | 暂无对应 change；[在途撤权设计](../architecture/authorization/implementation/first-order-query/vs02b-revocation.md)，规划中 | 暂缓 |
| VS02C | 部分关系查询 | 进行中 | [vs02c-cypher-capability-questions-partial](../../openspec/changes/vs02c-cypher-capability-questions-partial/)（活动，实施）；部分覆盖规划 VS03，具体边界见下节 | 暂缓 |
| VS-POC-01 | 授权兼容性验证 | 已完成 | [vs-poc-01-local-authorization-compatibility](../../openspec/changes/archive/2026-12-20-vs-poc-01-local-authorization-compatibility/)（已归档，实施） | [记录](../architecture/authorization/related/local-engine-backend/vs-poc-01-compatibility-report.md)：两端同基线对照完成，未验证项为零 |
| VS-AUTH-01 | 自托管授权 | 已完成 | [vs-auth-01-local-authorization](../../openspec/changes/archive/2026-12-20-vs-auth-01-local-authorization/)（已归档，实施） | [记录](../architecture/authorization/implementation/slices/vs-auth-01-acceptance-report.md)：A–F 验收通过；报告列有既有回归失败 |
| VS-AUTH-02 | OIDC 身份接入 | 已完成 | [vs-auth-02-local-oidc](../../openspec/changes/archive/2026-12-20-vs-auth-02-local-oidc/)（已归档，实施） | [记录](../architecture/authorization/implementation/slices/vs-auth-02-acceptance-report.md)：6.1–6.4 集成验收通过 |
| VS-CONSOLE-01 | Profile | 已完成 | [vs-console-01-local-profile](../../openspec/changes/archive/2026-12-20-vs-console-01-local-profile/)（已归档，实施） | [记录](../architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md)：P01–P04 通过；报告记录构建既有失败及未验证项 |
| VS-CONSOLE-02 | 命名空间管理 | 已完成 | [vs-console-02-local-namespace-management](../../openspec/changes/archive/2026-12-21-vs-console-02-local-namespace-management/)（已归档，实施） | [记录](../architecture/authorization/implementation/slices/vs-console-02-acceptance-report.md)：N01–N07 验收通过；报告记录既有构建问题 |
| VS-MCP-01 | HTTP MCP 本体发现 | 已完成 | [vs-mcp-01-local-http-discovery](../../openspec/changes/archive/2026-12-20-vs-mcp-01-local-http-discovery/)（已归档，实施） | [记录](../architecture/authorization/implementation/slices/vs-mcp-01-acceptance-report.md)：G01–G06 验收通过 |
| VS-ONTOLOGY-01 | 本体管理 | 已完成 | [vs-ontology-01-local-ontology-management](../../openspec/changes/archive/2026-12-21-vs-ontology-01-local-ontology-management/)（已归档，实施）；与下方原生引擎后端有资产及能力关联，交付边界独立 | [记录](../architecture/authorization/related/ontology-management/vs-ontology-01-acceptance-report.md)：报告记录本机栈及浏览器验收，另列基线失败与验证边界 |
| VS-ONTOLOGY-ENGINE-LOCAL-BACKEND（历史无编号名称） | 原生本体引擎自托管后端 | 已完成 | [vs-ontology-engine-local-backend](../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend)（已归档，实施）；推荐组件为 SeaweedFS + ExtendDB，验收边界以 change 为准，不并入 VS-ONTOLOGY-01 | [记录](../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend/tasks.md)：演示验收证据见[报告](../architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)；约定自托管范围已验收，主规格见 [local-ontology-engine-backend](../../openspec/specs/local-ontology-engine-backend/spec.md)，客户现场未验证；3.4、3.5 已按推荐组件范围完成证据归纳；[客户现场适配](../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend/customer-site-adaptation.md)另行进行 |
| VS-SDM-01 | 连接器登记 | 已完成 | [vs-sdm-01-connector-registry](../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/acceptance.md)：本机验收；重扫复核交 02，整机禁出网演练待后续 |
| VS-SDM-02 | 模型发现 | 已完成 | [vs-sdm-02-model-discovery](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/acceptance.md)：夹具验收；真实 SDM 元数据核对未验证，见记录 |
| VS-SDM-03 | 本体绑定 | 已完成 | [vs-sdm-03-ontology-binding](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/acceptance.md)：合成及契约范围验收；真实模型、管理员评审等待核对 |
| VS-SDM-04 | 查询执行器 | 验收中 | [vs-sdm-04-query-executor](../../openspec/changes/archive/2026-12-26-vs-sdm-04-query-executor/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-26-vs-sdm-04-query-executor/acceptance.md)：回环通过；真实接口对照阻塞，记录明确保持待验收；后续见 [SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) |
| VS-SDM-04A | 真实契约对齐 | 已完成 | [vs-sdm-04a-real-contract-alignment](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)：收窄后的回环归档范围通过；真实环境阻塞交 05/09 跟踪 |
| VS-SDM-05 | Tier 2 MCP | 验收中 | [vs-sdm-05-tier2-mcp](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/acceptance.md)：回环验收；真实对照任务 2.1 延期并由 [SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) 承接，真实查询保持关闭 |
| VS-SDM-06 | 模型联邦 | 验收中 | [vs-sdm-06-model-federation](../../openspec/changes/archive/2026-12-27-vs-sdm-06-model-federation/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-06-model-federation/acceptance.md)：合成关系验收；真实获准关系延期，由 [SDM-10](../../openspec/changes/vs-sdm-10-federation-isolation/acceptance.md) 跟踪 |
| VS-SDM-07 | 运行契约 | 已完成 | [vs-sdm-07-runtime-contract](../../openspec/changes/archive/2026-12-27-vs-sdm-07-runtime-contract/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-07-runtime-contract/acceptance.md)：夹具装配与拒绝链验收；真实模型交 09，原生回归 4 项既有失败见记录 |
| VS-SDM-08 | 授权范围 | 已完成 | [vs-sdm-08-authorization-scope](../../openspec/changes/archive/2026-12-27-vs-sdm-08-authorization-scope/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-08-authorization-scope/acceptance.md)：夹具范围验收；真实授权存储及控制台维护入口未验证或不在范围 |
| VS-SDM-09 | 真实模型验收 | 已完成 | [vs-sdm-09-real-model-acceptance](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/)（已归档 2026-12-29，实施）；另见下方信封适配与 SQL API 适配的阻塞关系 | [记录](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md)：G 侧闭环 Serve 交付与 SQL API 正式验收（2.2/3.2/4.1/4.2/4.3，2026-12-29）；H 键证据延期独立跟踪于[上游反馈待确认](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/upstream-feedback.md) |
| <a id="vs-sdm-10"></a>VS-SDM-10 | 联邦隔离 | 进行中 | [vs-sdm-10-federation-isolation](../../openspec/changes/vs-sdm-10-federation-isolation/)（活动，实施） | [记录](../../openspec/changes/vs-sdm-10-federation-isolation/acceptance.md)：机制部分与 4.1–4.3 已于 2026-12-29 收口（4.1/4.2 受控环境，4.3 以 [SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) 归档后的重跑证据对照）；仅剩 3.1 待真实获准关系。配套 [vs-ontology-015-sdm-mcp-natural-query](../../openspec/changes/vs-ontology-015-sdm-mcp-natural-query/proposal.md) 的真实关联验收 |
| VS-SDM-11 | 执行后端 SPI | 已完成 | [vs-sdm-11-execution-backend-spi](../../openspec/changes/archive/2026-12-27-vs-sdm-11-execution-backend-spi/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-11-execution-backend-spi/acceptance.md)：本机 SPI 范围验收；真实模型交 09，原生回归 4 项既有失败见记录 |
| VS-SDM-12 | SQL 下推 | 已完成 | [vs-sdm-12-sql-pushdown](../../openspec/changes/archive/2026-12-27-vs-sdm-12-sql-pushdown/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-12-sql-pushdown/acceptance.md)：夹具下推范围验收；真实服务待 09/10，报告列有回归失败 |
| VS-SDM-13 | 执行路由 | 已完成 | [vs-sdm-13-execution-routing](../../openspec/changes/archive/2026-12-27-vs-sdm-13-execution-routing/)（已归档，实施） | [记录](../../openspec/changes/archive/2026-12-27-vs-sdm-13-execution-routing/acceptance.md)：配置与路由范围验收；真实服务交 09/10，真实时钟超时未复现 |

<a id="vs-sdm-014"></a>

### VS-SDM-014　唯一 SDM SQL 执行入口

- 状态为规划中。编号在 dev/v0.4.0 工作树暂定，来源为用户确认的 SDM 统一计算决策，负责人待确认。
- 实施 change 为 [vs-sdm-014-sdm-only-execution](../../openspec/changes/archive/2026-12-28-vs-sdm-014-sdm-only-execution/proposal.md)（已归档，2026-12-28）。[vs-semantic-model-sql-view](../../openspec/changes/vs-semantic-model-sql-view/design.md#vs-sdm-014) 总体覆盖。
- 07、08、11、12、13 提供实施前置。04、04A、05、06 提供回归基线。014 验收唯一 SQL 入口、旧配置拒绝与依赖清理，09、10 分别验收真实单模型与关联。已归档的 13 保留历史配置行为记录。

## 查询规划中的其他历史编号

[查询切片规划](../architecture/coa-oss-query-slices.md)中的 VS03–VS08 尚未在本次盘点中找到以该编号明确对应的实施 change；VS03 与 VS02C 的部分覆盖见下节，其余目标不推断等同或完成状态。该规划也记录了更早版本对相同编号的不同含义，引用时必须指明文档语境。

| 历史 VS | 规划目标 | VS 状态 | 对应 change |
| --- | --- | --- | --- |
| VS03 | 客户订单关系查询 | 规划中 | VS02C 部分覆盖；剩余范围及验收见下节 |
| VS04 | 供应商关联订单 | 规划中 | 未确认 |
| VS05 | 过滤与汇总整单金额 | 规划中 | 未确认 |
| VS06 | 同义词与歧义澄清 | 规划中 | 未确认 |
| VS07 | 查询解释与证据 | 规划中 | 未确认 |
| VS08 | Tier 2 自动选择引擎 | 规划中 | 未确认 |


## VS02C 与 VS03 的关系

[VS02C 设计](../../openspec/changes/vs02c-cypher-capability-questions-partial/design.md)中的 CQ2 与[历史 VS03 规划](../architecture/coa-oss-query-slices.md#vs03)都从客户沿 `PLACED` 查询订单。VS02C 的 CQ2 返回订单号，**部分覆盖** VS03 的正向查询目标；CQ3 另覆盖订单明细与商品，超出 VS03 的核心范围。VS02C 的具体进展以[任务清单](../../openspec/changes/vs02c-cypher-capability-questions-partial/tasks.md)和验收证据为准，不能据部分任务勾选推断整体交付和验收完成。

VS03 保留为独立规划目标，后续可复用 VS02C 已验收的能力，但仍须单独补齐并验收：

- 返回订单状态，并验证状态字段的读取授权。
- 从订单反查下单客户，验证反向路径的声明及授权。
- 按 VS03 的完整结果、遗漏订单、混入其他客户订单、边权限和探测上限等场景验收。

未来决定实施剩余范围时，按新规则分配领域编号，并登记“承接历史 VS03 的剩余验收目标”；不复用 VS02C 编号，也不改名历史 VS03。

## 其他 Change：总体、独立交付及关联

下列历史 change 保留各自名称与归档状态。关联表示注明的配套、依赖或数据流关系，不自动转移验收结论，也不追溯分配编号。

| Change | 状态 | 归属及关联 |
| --- | --- | --- |
| [vs-native-mcp-local-query](../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/) | 已归档 | **VS02A 配套实施与验收**：通过原生 MCP 复跑 VS02A；验收范围以 VS02A 自身记录为准。[历史基线记录](../architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-baseline.md)曾将此轮称为 VS-MCP-01，需与已有 VS-MCP-01 主 change 区分。 |
| [vs-local-fixed-test-accounts](../../openspec/changes/archive/2026-12-24-vs-local-fixed-test-accounts/) | 已归档 | **独立支撑 change**；关联 VS02A 测试环境，提供固定测试身份和可重复联调，不作为 VS02A 正式验收子项。 |
| [vs-native-namespace-identity](../../openspec/changes/archive/2026-12-24-vs-native-namespace-identity/) | 已归档 | **独立交付**；复用 VS-ONTOLOGY-ENGINE-LOCAL-BACKEND 的装配，与 VS-CONSOLE-02 的独立方案及数据归属分开。 |
| [vs-jdbc-source-local](../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/) | 已归档 | **独立交付**；登记 JDBC、扫描、表评审和数据目录，与 VS-ONTOLOGY-ENGINE-LOCAL-BACKEND 关联装配及数据流，非自动归属该 VS。 |
| [vs-jdbc-credential-alias](../../openspec/changes/archive/2026-12-25-vs-jdbc-credential-alias/) | 已归档 | **JDBC source 后续扩展**；关联 [vs-jdbc-source-local](../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/)，独立验收凭据别名和补全。 |
| [vs-jdbc-bulk-review](../../openspec/changes/archive/2026-12-25-vs-jdbc-bulk-review/) | 已归档 | **JDBC source 后续扩展**；关联 [vs-jdbc-source-local](../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/)，独立验收数据源级批量评审及续跑。 |
| [vs-local-inducible-source-projection](../../openspec/changes/archive/2026-12-25-vs-local-inducible-source-projection/) | 已归档 | **跨能力衔接扩展**；关联 [vs-jdbc-source-local](../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/) 及本体归纳链路，将已评审数据源的可诱导资格投影到列表响应。 |
| [vs-console-induce-prefix-reuse](../../openspec/changes/archive/2026-12-26-vs-console-induce-prefix-reuse/) | 已归档 | **独立交付**；关联 Namespace 设置及本体归纳、受理，不归入 VS-CONSOLE-02。 |
| [vs-console-serve-mcp-page](../../openspec/changes/archive/2026-12-26-vs-console-serve-mcp-page/) | 已归档 | **独立控制台 change**；关联 MCP 页面入口和配置提示，不等同 VS-MCP-01 的发现能力或 MCP 运行时就绪。 |
| [vs-native-mcp-extension-compatibility](../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/) | 已归档 | **跨切片支撑**；通用 MCP 分派扩展，是 VS-SDM-05 的前置能力。 |
| [vs-sdm-envelope-adaptation](../../openspec/changes/archive/2026-12-28-vs-sdm-envelope-adaptation/) | 已归档（2026-12-28） | **VS-SDM-09 的关联阻塞修复 change**；SDM 元数据适配解除真实验收的部分阻塞，也影响 VS-SDM-10。适配与真实模型验收分别记录；查询成功页契约问题不由本项解决。 |
| [vs-sdm-sql-api-adaptation](../../openspec/changes/archive/2026-12-29-vs-sdm-sql-api-adaptation/) | 已归档（2026-12-29） | **VS-SDM-09 的关联阻塞修复 change**；连接器 SQL 下推路径适配真实 `/v1/sql/query` 契约，并前置 VS-SDM-10 联邦实施。真实服务端到端未执行，并入 [SDM-09 验收](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md)跟踪。 |
| [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md) | 活动 | 总体覆盖 ONTOLOGY-016、017，跟踪交接和验收证据，不作为前置。 |
| [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md) | 活动 | 总体覆盖 ONTOLOGY-012～015，维护规划与交接契约，不承担具体实施，不作为前置。 |
| [vs-semantic-model-sql-view](../../openspec/changes/vs-semantic-model-sql-view/) | 活动 | **总体 change（Epic）**；覆盖 SDM-07–13 及 014 的实施安排及 SDM-09/10 验收，见其设计和任务索引，不作为各切片的实施 change。 |

## 原生本体发布与单实例 Fuseki

[Model 与 Serve 统一原生本体发布规划](./model-serve-native-release.md)已通过。002–008 已正式登记。2026-12-29 [实施核查](model-serve-native-release.md#implementation-audit)确认仅 002 完成，003–008 尚无实施 change，全部暂缓。当前整套 standalone 清单配置 3 个 Fuseki，本机三套 Compose 合计运行 5 个，006 的目标为整套 1 个。[单 JVM 双数据集提案](../architecture/coa-jena-publication.md)已停止开发，使用 Fuseki 时后续采用统一原生发布。政务只读场景优先采用[独立的 TTL 路径](#只读本体运行时)。前置依赖指相应实施 change 的验收与归档，无需等待其他 VS 的整体验收。005、006 当前仅验收 SDM 路径，Neo4j 暂缓，验收结论仅适用于已验证的范围。

<a id="vs-ontology-002"></a>

### VS-ONTOLOGY-002　判断原生部署是否可消费

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　已完成
- 负责人或分配来源　[单实例规划 002](./model-serve-native-release.md#vs-ontology-002)，负责人待确认
- 交付目标与验收范围　核对原生版本、部署身份和不可变制品，识别仅发布、部分失败、退役及重部署。
- 前置依赖　无新增前置实施 change。使用[原生版本契约](../../models/src/main/smithy/ontology-graph.smithy)验证只读判定。
- 关联 change　[vs-ontology-002-native-release-reader](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/proposal.md)（已归档，实施）。范围为只读部署判定与本体文件核验，验收证据见[归档验收记录](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/acceptance.md)。
- 后续与历史关系　提供 003 的版本判定。
- 多 change 的 tag 主题　无

<a id="vs-ontology-003"></a>

### VS-ONTOLOGY-003　从单实例发现原生本体

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 003](./model-serve-native-release.md#vs-ontology-003)，负责人待确认
- 交付目标与验收范围　经授权发现原生在线命名图，核对跨域隔离、只读访问和业务后端离线行为。发现 SDM 材料属性时不取业务行。
- 前置依赖　[002](#vs-ontology-002) 的[原生部署读取](../../openspec/changes/archive/2026-12-28-vs-ontology-002-native-release-reader/proposal.md)（已归档，前置）和[原生引擎自托管后端](../../openspec/changes/archive/2026-12-28-vs-ontology-engine-local-backend)（已归档，前置）的单实例部署。
- 关联 change　无实施 change，尚未创建。已有前置 change 见上项。
- 后续与历史关系　复用 VS01 与 VS-MCP-01 的发现契约，向 004 提供共同读取范围。
- 多 change 的 tag 主题　无

<a id="vs-ontology-004"></a>

### VS-ONTOLOGY-004　统一模型读取接口与后端绑定扩展机制

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 004](./model-serve-native-release.md#vs-ontology-004)，负责人待确认
- 交付目标与验收范围　共用原生部署身份和只读模型快照，发现路由只登记一次。以测试替身验证独立注册、策略选择、卸载、冲突拒绝与故障隔离。
- 前置依赖　[003](#vs-ontology-003) 的单实例读取，无具体查询后端依赖。
- 关联 change　无实施 change，尚未创建。
- 后续与历史关系　原 004 的 Neo4j 专项移至 [007](#vs-ontology-007)，新增 [008](#vs-ontology-008) 承接 SDM。当前只推进 008。
- 多 change 的 tag 主题　无

<a id="vs-ontology-007"></a>

### VS-ONTOLOGY-007　Neo4j 原生本体绑定适配

当前暂缓。以下保留原规划，SDM 绑定、换版与迁移均无需 007。

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 007](./model-serve-native-release.md#vs-ontology-007)，负责人待确认
- 交付目标与验收范围　仅启用 `nl_to_cypher`，核对 LPG 映射、词表、图代次与只读证明。经真实 OIDC 和独立 Serve 验收 O001 与越权零业务读取。
- 前置依赖　[004](#vs-ontology-004) 的扩展契约及 [VS02A 授权查询](../../openspec/changes/vs02a-authorized-first-order-query/)（活动，前置）的独立判权与执行。无需 008。
- 关联 change　无实施 change，尚未创建。已有前置或复用范围见上项。
- 后续与历史关系　从原 004 拆出，沿用 S2 图交付约束，供 [005](#vs-ontology-005) 的 Neo4j 路径复用。
- 多 change 的 tag 主题　无

<a id="vs-ontology-008"></a>

### VS-ONTOLOGY-008　SDM 原生本体绑定适配

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 008](./model-serve-native-release.md#vs-ontology-008)，负责人待确认
- 交付目标与验收范围　仅启用 `nl_to_sql`，核对原生部署、模型版本与审核快照，独立验收材料明细、分类计数、契约漂移和越权拒绝。
- 前置依赖　[004](#vs-ontology-004) 的扩展契约。复用 [VS-SDM-03](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/)、[VS-SDM-05](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/)、[VS-SDM-07](../../openspec/changes/archive/2026-12-27-vs-sdm-07-runtime-contract/)、[VS-SDM-08](../../openspec/changes/archive/2026-12-27-vs-sdm-08-authorization-scope/)、[VS-SDM-11](../../openspec/changes/archive/2026-12-27-vs-sdm-11-execution-backend-spi/) 已归档的实施范围。无需 007 或 VS02A。
- 关联 change　无实施 change，尚未创建。已有前置或复用范围见上项。
- 后续与历史关系　由原 004 扩展出的 SDM 专项，供 [005](#vs-ontology-005) 的 SDM 路径复用。008 验收绑定与回环契约，真实行集由 [VS-SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) 独立跟踪。
- 多 change 的 tag 主题　无

<a id="vs-ontology-005"></a>

### VS-ONTOLOGY-005　受控换版、恢复与回滚

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 005](./model-serve-native-release.md#vs-ontology-005)，负责人待确认
- 交付目标与验收范围　分别验证排空、换版、绑定重验、部分失败、重启及回滚。原生部署失效关闭受管域，单后端故障仅关闭该后端。
- 前置依赖　当前只依赖 [008](#vs-ontology-008) 的 SDM 绑定契约。依赖 [007](#vs-ontology-007) 的 Neo4j 路径暂缓。
- 关联 change　无实施 change，尚未创建。
- 后续与历史关系　分别向 [006](#vs-ontology-006) 提供对应路径的换版与恢复证据。
- 多 change 的 tag 主题　待确认，评估后按后端分别登记。

<a id="vs-ontology-006"></a>

### VS-ONTOLOGY-006　单实例编排与迁移验收

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　规划中
- 负责人或分配来源　[单实例规划 006](./model-serve-native-release.md#vs-ontology-006)，负责人待确认
- 交付目标与验收范围　当前仅核对 SDM 配置，Neo4j 配置暂缓。每套 K8s 仅保留一个 Fuseki，验证独立凭据、迁移、重建与恢复，更新部署文档。
- 前置依赖　[005](#vs-ontology-005) 对应后端的换版与恢复实施范围，无需另一后端整体验收。
- 关联 change　无实施 change，尚未创建。
- 后续与历史关系　承接[当前三实例编排](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/README.md)，保留旧数据恢复路径。SDM 真实查询放行另验。
- 多 change 的 tag 主题　待确认，评估后按后端分别登记。

## 只读本体运行时

**政务 ARM 无容器部署首选**　[RDFLib + TTL + 瀚高版本控制](../architecture/coa-arm-native-highgo-domestic-rdf-deployment.md)在单模型只读查询中无需独立 RDF 服务。[009](#vs-ontology-009) 完成对照，[010](#vs-ontology-010) 已接入 MCP 和 Tier 2 并验证真实 SDM，[011](#vs-ontology-011) 使用 Coding Agent 模拟兼容模型，真实厂商端点另验。该路径无需等待 006 迁移。瀚高版本切换、ARM 部署和客户准入另验。

<a id="vs-ontology-009"></a>

### VS-ONTOLOGY-009　Mac 上的 RDFLib 与 TTL 读取对照

- 编号状态　正式（已提交 dev/v0.4.0）
- VS 状态　已完成
- 负责人或分配来源　用户指定的 [Mac 最小验证](./rdflib-ttl-readonly.md#vs-ontology-009)，负责人待确认
- 交付目标与验收范围　关闭 Fuseki 后比较 MCP 发现和 Tier 2 SQL 本体上下文，见[最小验证记录](./rdflib-ttl-readonly.md#2026-12-29-mac-验收记录)
- 前置依赖　无新增前置 change
- 关联 change　无
- 后续与历史关系　参考 003、008 规划的读取边界，生产装配另行跟踪
- 多 change 的 tag 主题　无

<a id="vs-ontology-010"></a>

### VS-ONTOLOGY-010　MCP 与 SDM 正式接入只读 TTL

- 编号状态　暂定（分支）
- VS 状态　已完成
- 负责人或分配来源　用户指定的[后续规划](./rdflib-ttl-readonly.md#vs-ontology-010)，负责人待确认
- 交付目标与验收范围　无 Fuseki 的本体发现、Tier 2 上下文与 Mac 真实 SDM 验证
- 前置依赖　[009](#vs-ontology-009) 及已归档的 SDM-014 执行契约
- 关联 change　实施 [vs-ontology-010-ttl-runtime](../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/proposal.md)
- 后续与历史关系　与 VS-SDM-09 共用单模型真实验收口径
- 多 change 的 tag 主题　无

<a id="vs-ontology-011"></a>

### VS-ONTOLOGY-011　兼容模型接入与只读本体上下文验证

- 编号状态　暂定（分支）
- VS 状态　已完成
- 负责人或分配来源　用户要求继续推进，负责人待确认
- 交付目标与验收范围　OpenAI 兼容内网客户端、国产模型协议适配与 Coding Agent 模拟、单模型 TTL 零嵌入、Mac 真实 SDM 与上下文对照实验
- 前置依赖　[010](#vs-ontology-010) 已归档
- 关联 change　已归档实施 [vs-ontology-011-live-llm](../../openspec/changes/archive/2026-12-29-vs-ontology-011-live-llm/proposal.md)
- 后续与历史关系　[规划](./rdflib-ttl-readonly.md#vs-ontology-011)，瀚高与生产 ARM 后续另验
- 多 change 的 tag 主题　group1 客户端、group2 TTL 与模拟验收

<a id="vs-ontology-012"></a>

### VS-ONTOLOGY-012　原生控制台接入路线 B 在线发布

- 编号状态　暂定（分支）
- VS 状态　待确认
- 负责人或分配来源　用户指定，见[规划](model-ttl-console-release.md#vs-ontology-012)
- 交付目标与验收范围　正式自托管控制台静态单模型 Scan、目录审核、同源 TTL 发布、条件激活、独立授权读取和回滚。
- 前置依赖　已归档的 [010](#vs-ontology-010) 与 [011](#vs-ontology-011)。
- 关联 change　已归档实施 [vs-ontology-012-console-ttl-release](../../openspec/changes/archive/2026-12-30-vs-ontology-012-console-ttl-release/proposal.md)，总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)（活动）。
- 后续与历史关系　Scan、审核、发布、条件激活、独立授权读取及 5.2 并发/摘要/重启/回滚拒绝语义已验收（[验收记录](../../openspec/changes/archive/2026-12-30-vs-ontology-012-console-ttl-release/acceptance.md)）；回滚版本切换链因不存在第二个同源可部署版本阻塞，复测步骤见验收记录，随 [013](#vs-ontology-013)/[014](#vs-ontology-014) 产生新版本后执行。
- 多 change 的 tag 主题　无，实施 change 单 change 交付

<a id="vs-ontology-013"></a>

### VS-ONTOLOGY-013　Scan 业务域发现与目录审核

- 编号状态　暂定（分支）
- VS 状态　验收中
- 负责人或分配来源　用户指定，见[规划](model-ttl-console-release.md#vs-ontology-013)
- 交付目标与验收范围　复用 012 正式装配，显式启用动态模式，在 Database / Custom Connector 手填业务域，无需逐模型白名单，完整枚举后先包含再排除，逐表审核版本、粒度、行键和关系。以真实目录、重扫失效及 inputDigest 为交付证据。
- 前置依赖　等待 [012](#vs-ontology-012) 实施 change 归档。
- 关联 change　实施 [vs-ontology-013-multi-model-ttl-release](../../openspec/changes/archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/proposal.md)（已归档），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。
- 后续与历史关系　历史 change 名称保留。向 014 交付批准投影，无真实关系时可交付空关系。真实域浏览器验收完成（[验收记录](../../openspec/changes/archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/acceptance.md)）：动态 Source 创建、7/7 域内枚举对照、数据管理员行键、过滤/重扫/审核循环（glob 语义教训）、014 输入投影与空关系集合、零业务行读取；多模型发布与真实 JOIN 由 [014](#vs-ontology-014) 验收，上游反馈 9 项随验收记录登记。
- 多 change 的 tag 主题　无，伞 change 不承担实施

<a id="vs-ontology-014"></a>

### VS-ONTOLOGY-014　Model 多模型归纳与审核上线

- 编号状态　暂定（分支）
- VS 状态　规划中
- 负责人或分配来源　用户指定，见[规划](model-ttl-console-release.md#vs-ontology-014)
- 交付目标与验收范围　Start induction → Table to Ontology → 选择已扫描的业务域 Source。归纳已批投影，查看同修订 TTL 与 R2RML，审核、接受并显式部署。真实浏览器验证两模型独立读取、按源替换及回滚。
- 前置依赖　等待 [013](#vs-ontology-013) 实施 change 归档。
- 关联 change　实施 [vs-ontology-014-sdm-model-induction](../../openspec/changes/vs-ontology-014-sdm-model-induction/proposal.md)（活动），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。
- 后续与历史关系　复用 012 生命周期和 013 目录，提供多模型清单、发现及独立单表能力。无需等待 015 或真实关系。
- 多 change 的 tag 主题　无，伞 change 不承担实施

<a id="vs-ontology-015"></a>

### VS-ONTOLOGY-015　Serve 多模型 MCP 自然语言查询

- 编号状态　暂定（分支）
- VS 状态　规划中
- 负责人或分配来源　用户指定，见[规划](model-ttl-console-release.md#vs-ontology-015)
- 交付目标与验收范围　基于活动制品，真实身份通过 MCP 使用正式 LLM 查询两侧单表与同源双表单列等值 INNER/LEFT JOIN。与同权限同批次独立基准对账，另列 48 次质量评估。
- 前置依赖　等待 [014](#vs-ontology-014) 实施 change 归档。[SDM-10](#vs-sdm-10) 任务 3.1 为配套证据条件，无整项归档依赖。
- 关联 change　实施 [vs-ontology-015-sdm-mcp-natural-query](../../openspec/changes/vs-ontology-015-sdm-mcp-natural-query/proposal.md)（活动），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。
- 后续与历史关系　复用 014 读端及 SDM 联邦策略。真实关系和共同批次缺失时 JOIN 待验，不阻塞上游。
- 多 change 的 tag 主题　无，伞 change 不承担实施

<a id="vs-ontology-016"></a>

### VS-ONTOLOGY-016　Explorer 活动本体列表与搜索

- 编号状态　暂定（分支）
- VS 状态　已完成
- 负责人或分配来源　用户指定 Explorer 需求，见[规划](./ttl-explorer.md#vs-ontology-016)
- 交付目标与验收范围　从 ACTIVE 安全解析只读图，恢复 Classes 列表、筛选、分页和概览。
- 前置依赖　012 已归档的 ACTIVE 能力
- 关联 change　已归档实施 [vs-ontology-016-ttl-explorer-browse](../../openspec/changes/archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/proposal.md)，总体覆盖 [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md)（活动）
- 后续与历史关系　真实控制台与 v10 制品的开关前后回放已验收（[验收记录](../../openspec/changes/archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/acceptance.md)）；读中切换、摘要错误、越界与解析失败等拒绝路径仅单元测试覆盖，017 的图视图与 sample 未启用。为 017 提供按请求读取的后端。
- 多 change 的 tag 主题　无

<a id="vs-ontology-017"></a>

### VS-ONTOLOGY-017　Explorer 图视图与实体详情

- 编号状态　暂定（分支）
- VS 状态　已完成
- 负责人或分配来源　用户指定 Explorer 需求，见[规划](./ttl-explorer.md#vs-ontology-017)
- 交付目标与验收范围　沿用 016 的快照，恢复图展开、类和属性详情，完成真实浏览器与图后端回归。
- 前置依赖　[016](#vs-ontology-016) 实施 change 已归档
- 关联 change　已归档实施 [vs-ontology-017-ttl-explorer-graph](../../openspec/changes/archive/2026-12-31-vs-ontology-017-ttl-explorer-graph/proposal.md)，总体覆盖 [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md)（活动）
- 后续与历史关系　承接 016，仅扩展图读取。真实控制台、真实 v10 制品与真实 ACTIVE 切换的开关前后回放已验收（[验收记录](../../openspec/changes/archive/2026-12-31-vs-ontology-017-ttl-explorer-graph/acceptance.md)）；真实图服务未启动，原图路径仅以关闭态原生拒绝回放覆盖，浏览器未触发 `sample=true`，Expand 目标页内容未断言。
- 多 change 的 tag 主题　无

## Casdoor 与 Studio 身份集成

以下编号均为分支暂定，VS 状态均为规划中。分配来源为[身份集成总体规划](casdoor-studio-identity-plan.md)，实施负责人待确定，已创建的 change 在对应行登记。合入前重新核对目标分支。

| 编号及规划 | 交付目标 | 前置依赖 |
|---|---|---|
| [VS-AUTH-003](casdoor-studio-identity-plan.md#vs-auth-003) | 双身份平台下的首次登录，[vs-auth-003-casdoor-oidc](../../openspec/changes/vs-auth-003-casdoor-oidc/proposal.md)（活动，实施） | AUTH-02 |
| [VS-AUTH-004](casdoor-studio-identity-plan.md#vs-auth-004) | 员工单点登录与统一用户 ID | 003 |
| [VS-AUTH-005](casdoor-studio-identity-plan.md#vs-auth-005) | 一个入口独立管理两套授权 | 004 |
| [VS-AUTH-006](casdoor-studio-identity-plan.md#vs-auth-006) | 多个业务域与可选角色映射 | 005、ONTOLOGY-013 |
| [VS-AUTH-007](casdoor-studio-identity-plan.md#vs-auth-007) | 单模型查询以员工身份执行 | 004、SDM-014、SDM-09 |
| [VS-AUTH-008](casdoor-studio-identity-plan.md#vs-auth-008) | 跨 Business 查询的逐模型授权 | 007、SDM-10、跨 Business 源归属已核验 |
| [VS-AUTH-009](casdoor-studio-identity-plan.md#vs-auth-009) | 企业默认部署、升级与回退 | 003 |

## 新 VS 台账模板

分配编号时复制本模板并登记在本台账，使用集成基线后的编号为正式编号；分支上的新编号标为暂定。未知字段填写“待确认”，无关联填写“无”，取消或拆分仍保留记录。

```markdown
### VS-<DOMAIN>-<NNN>：<目标>

- 编号状态：暂定（分支） / 正式（已合入集成基线）
- VS 状态：规划中 / 进行中 / 验收中 / 已完成 / 已取消 / 待确认
- 负责人或分配来源：<负责人、决策或规划链接>
- 交付目标与验收范围：<目标、边界和验收证据链接>
- 前置依赖：<前置实施 change、整个 VS 或无；附链接及所需验收条件>
- 关联 change：<完整名称与链接、活动或已归档、实施 / 配套 / 阻塞修复 / 总体覆盖等关系和范围；无或待确认>
- 后续与历史关系：<拆分来源、承接目标、取消原因、未验证范围或无>
- 多 change 的 tag 主题：<主题与完整 change 名称的映射，适用时填写>
```

VS 与 change 状态分别维护。`已完成` 须有约定范围内的整体验收证据；存在已同意延期事项时记录范围及跟踪链接。新建 change 的提案列明全部已知 VS 与关系，无关联或待确认须显式说明。依赖整个 VS 验收与只依赖前置实施 change 须分别标明；总体 change 可在其覆盖的切片完成后归档。

## 维护约定

- 创建、拆分、取消切片或建立、重命名、归档 change 时同步更新台账；变更 VS 状态时核对验收证据并更新。新切片记录负责人或分配来源、目标、状态、依赖与所有 change；依赖复杂时链接到 change 的设计或任务。
- 活动 change 可同时服务多个切片；标明其范围和关系，避免重复计为多个切片均已验收。归档后更新链接，验收结论以证据为准。
- 跨分支合并前复核编号与 change 映射。对历史冲突、未知归属或计划重叠保留明确的待确认记录，核实后更新。
