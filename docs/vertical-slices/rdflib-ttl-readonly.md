# Mac 上的只读本体验证

本规划验证[政务 ARM 无容器首选方案](../architecture/coa-arm-native-highgo-domestic-rdf-deployment.md)的读取链路。009、010 已验证 RDFLib + TTL，010 使用预设 SQL 验证真实 SDM，优先推进路线 B 的 011，路线 A 的 003–008 暂缓。无需等待[统一原生发布](model-serve-native-release.md)的单实例迁移。Mac 验收不覆盖瀚高版本控制、ARM 部署或信创准入。

<a id="vs-ontology-011"></a>

## VS-ONTOLOGY-011　兼容模型接入与只读本体上下文验证

前置为 [010](#vs-ontology-010) 的已归档只读链路。见[台账](./registry.md#vs-ontology-011)，实施 change 为 [vs-ontology-011-live-llm](../../openspec/changes/archive/2026-12-29-vs-ontology-011-live-llm/proposal.md)。

[接入设计与 UML 类图、序列图](../../openspec/changes/archive/2026-12-29-vs-ontology-011-live-llm/design.md) · [任务清单](../../openspec/changes/archive/2026-12-29-vs-ontology-011-live-llm/tasks.md)

1. 通过现有 SDM_SQL_LLM_FACTORY 接入独立的 OpenAI 兼容客户端。用内网 API 地址、模型名、密钥文件配置 DeepSeek、智谱 GLM、MiniMax。兼容端点共用实现，特殊协议以新工厂注入。
2. 单模型 TTL 直接提供已授权类，生成与纠错均零次调用 embed()。验证原生向量路径、身份、授权及工具契约。
3. 在 Mac 停用 Fuseki，以真实身份调用 MCP 发现和显式 Tier 2 查询。外部 Agent 选择工具，COA 独立构建上下文并调用内网模型。按端点记录真实 SDM 明细、计数、分组、拒绝与独立基准。
4. 固定发布、权限、模型和参数，比较完整 TTL 与仅物理表列。每类至少两个问句变体，每种条件至少三次，保留失败和样本限制。

本轮由 Coding Agent 模拟兼容 HTTP 模型端，使用生产客户端发送请求。模拟结果只证明协议、上下文传递和执行链路。真实厂商模型质量与自主工具选择另验。瀚高发布事务、生产 ARM 无容器容量及跨模型召回另验。

<a id="vs-ontology-010"></a>

## VS-ONTOLOGY-010　MCP 与 SDM 正式接入只读 TTL

由 [009](#vs-ontology-009) 承接，见[台账](./registry.md#vs-ontology-010)。以 [SDM 正式 SQL 执行](../../openspec/specs/sdm-query-execution/spec.md) 为前置契约，单模型 S00017G。实施 change [vs-ontology-010-ttl-runtime](../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/proposal.md)。

1. 使用受控的版本化文件清单，绑定命名空间、版本、图 IRI 和 TTL 摘要。验证缺失、错域、篡改和停用时拒绝读取。
2. 通过原生 MCP 扩展注册发现读取器，保留 viewOntology、过滤和响应契约。文件配置独立于图槽、Jena 凭据与 SPARQL 服务。
3. 在 SDM SQL Serve 校验模型就绪后按相同发布读取已审核映射范围内的本体信息，接入 Tier 2 上下文。查询与发现各自判权。验证失效时零业务执行，关闭扩展后回归旧装配。
4. Mac 停用 Fuseki，真实身份经 /mcp 调用发现与显式 standard、Tier 2、nl_to_sql。比较明细、计数、分组与独立基准，核对正式 SQL 调用及授权。记录每段真实与模拟边界，缺少上游证据时保留待验状态。生产 HGDB 发布、跨模型联邦和 Cypher 另验。

2026-12-29 完成。[验收记录](../../openspec/changes/archive/2026-12-29-vs-ontology-010-ttl-runtime/acceptance.md) · [主规格](../../openspec/specs/readonly-ontology/spec.md) · [部署说明](../../deploy/shared/sdm-connector/README.md)。SDM 真实执行与独立基准一致，模型生成使用固定验收工厂。

<a id="vs-ontology-009"></a>

## VS-ONTOLOGY-009　RDFLib 与 TTL 的读取对照

本切片验证政务 ARM 设计中两条读取路径，见[台账](./registry.md#vs-ontology-009)。以现有自托管读契约为基线。关联 change 无，交付范围限于隔离实验。

### 范围和步骤

1. 固定合成命名空间、发布版本、图 IRI、TTL 字节、检索候选和同一问句。用自托管 Fuseki/TDB2 和现有 Jena 读取逻辑取得对照，保留图清单、默认图状态和结果。
2. 关闭实验用 Fuseki，确认端点不可达。每个 TTL 按清单装入独立命名图，使用空默认图的 RDFLib Dataset。禁止从对照结果回填候选输出。
3. 经 MCP 工具调用 `describe_schema`，按域授权，核对版本、类、属性、类型、关联、过滤和越权拒绝。禁用 VS00 合成 Schema 补丁。
4. 在 `nl_to_sql` 检索与生成之间比较传入 SQL 生成器的上下文。自托管 SDM 默认关闭图扩展，记录默认结果和启用扩展的对照。固定召回与模型边界，比较候选表、关联、列与上下文原文。查询权与发现权独立。
5. 记录输入摘要、复现命令、进程状态、差异及失败项。数据仅来自隔离夹具。真实 OIDC、SDM 业务行、HGDB 激活、ARM 容量及 Model 写端另行验收。

### 验收与依赖

与已有 [003](./registry.md#vs-ontology-003) 的发现、[008](./registry.md#vs-ontology-008) 的 SDM 绑定并列对照。复用已有工具与策略扩展点，无新增前置 change。候选须在 Fuseki 关闭后独立成功。相同配置下若发现结果或上下文不一致，记录字段级差异并保留未通过状态。只读验证通过后再评估生产装配与版本控制。

### 2026-12-29 Mac 验收记录

**最小验证通过。** 基线为 `bc881bc` 工作树，Mac ARM64、Python 3.12、RDFLib 7.6.0。手动运行[对照用例](../../packages/mcp-server/tests/unit/probe_rdflib_ttl.py)。Docker Desktop 需预先缓存下列自托管镜像。仓库根目录执行以下命令。

```sh
docker image inspect openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2 --format '{{.Architecture}}'
.venv/bin/python -m pytest packages/mcp-server/tests/unit/probe_rdflib_ttl.py -q -s
```

本次整机复测手动停用已有五个 COA Fuseki 容器，执行前后检查 3031–3035 均不可连接，结束后恢复五个实例并确认健康。用例自身仅创建临时对照容器，使用[自托管 TDB2 配置](../../deploy/macos/vs01/fuseki/coa-deploy.ttl)装载两个命名图，采集结果后停止并自动移除容器，检查随机端口已关闭。候选阶段限制测试进程的 socket 连接仅可访问测试 MCP 回环端口，其他连接尝试为零。最后一次运行 1 passed，24 条依赖弃用警告。

输入为 retail 域、版本 `r-2`、[设计器 v2 样例](../../packages/context-manager/tests/unit/deployed_graph.py)导出的 sales.ttl 及 [ontology_sample.ttl](../../packages/context-manager/tests/unit/fixtures/ontology_sample.ttl)。同一组文件分别经 GSP 写入对照库和由 RDFLib 从字节解析。问句为 “List customer names and their order status.”，向量检索固定返回 customers 一条命中。

| 验证项 | 对照 | RDFLib | 结果 |
| --- | --- | --- | --- |
| 图清单 | sales、companies，默认图为空 | 相同 | 通过 |
| HTTP MCP `describe_schema` | 8 个类及其属性、版本 r-2 | 完整结构一致 | 通过 |
| 分类过滤与跨域 | 精确 URI 仅返回一类，隐藏属性。跨域返回 NAMESPACE_UNAVAILABLE | 相同 | 通过 |
| SDM 默认构造方式 | `graph_client=None`，仅 customers，52 字符 | 去除 TTL 中外键后仅 customers，52 字符 | 反向验证通过 |
| 同时启用图扩展 | Fuseki 增加 orders 和外键，共 566 字符 | 上下文原文逐字相同 | 通过 |

图扩展加入 orders 的 id、status、total_amount 和 `orders.customer_id → customers.id`，跳过未映射关系。只有 sales 图含 `owl:Ontology` 锚点，Tier 2 这次遍历一个图。MCP 枚举覆盖两个图。默认 SDM 装配见 [sql_serve.py](../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py)，图扩展对照通过显式注入两种读取客户端运行。

| SHA-256 对象 | 值 |
| --- | --- |
| sales.ttl | `34e6ef3833dfabdeea1c754c311e72c5fc381e221304aefe9d24019399109d6e` |
| companies TTL | `8b18b25483b074a8b307fcc31cc7fdf2df473f523a7b073848daff90b2dfc90f` |
| MCP 完整 Schema，JSON 键排序 | `80c52640bf96eba1a2665f9bef01ed6e91fa9ee660b659a0bc51b6cd1c5b03f9` |
| 扩展上下文 UTF-8 | `7c939aed81c1a7d32441a91a2409c2f752af57d332b45da1c7a9e75fe238fa43` |

**验证边界。** 通过真实 Uvicorn、MCP SDK 和工具处理器，使用测试签名令牌、模拟 JWKS、身份绑定与 Cedar 决策。临时 SQLite 保存控制记录。沿用发现实现对回环 URL 的格式校验，候选仍保留已关闭的端点元数据，查询传输替换为进程内读取。Tier 2 直接执行 `NLtoSQLStrategy.resolve` 至 `SQLGenerator._generate_sql` 入参，固定嵌入和检索，在模型调用前停止。完整 MCP query、真实召回、SDM 执行和生产授权未验证。后续产品化需处理无端点的版本读取、快照校验与绑定、授权裁剪、失效拒绝和并发换版。
