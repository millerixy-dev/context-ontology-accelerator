# Proposal

## Why

VS01 已通过[本体生命周期](../../../specs/ontology-lifecycle/spec.md)、[本体发现](../../../specs/ontology-discovery/spec.md)和 [Neo4j 图源核验](../../../specs/neo4j-graph-source/spec.md)核对销售本体、属性图映射与 S2 订单快照。现在要让分析师通过现有 MCP `query` 提问「订单 O001 的金额和支付状态是什么？」，并证明答案来自 Tier 2 对 Neo4j 的实际查询，达成 [VS02 / M2](../../../../docs/architecture/coa-oss-query-slices.md#vs02)。

## What Changes

- 本期仅通过 MCP `query` 开放 `nl_to_cypher`。在标准模式显式指定 Tier 2 和该策略时，先选择 `CypherStrategy`，再校验 `LPG_CYPHER` 绑定。缺少绑定时终止。保留原生默认策略和其他引擎的行为。
- 依据当前部署的本体识别订单、唯一订单号和请求的属性，经已核验的 LPG 映射生成参数化等值查询。「支付状态」是要返回的属性，不附加已支付条件。
- 每次请求核对授权和图代次，限定目标数据库与只读操作。S2 的 O001 应返回一行，金额为 10000 分，状态为 PAID。查无订单返回空集，拒绝、不可用和不完整均终止，不切换引擎。
- 在同一个临时业务域部署 Fuseki、发布制品和 Neo4j Community 合成图，用真实 MCP 请求验证同一发布及图代次。临时管理员凭据由测试夹具管理，查询链只取得受限执行接口。独立只读账号与部署授权单独记录验收状态，沿用 [VS01 本地环境边界](../../../../docs/local/vs01-dev-environment.md)。

## Capabilities

### New Capabilities

- `tier2-cypher-strategy` 管理 MCP 契约、显式策略选择、终止语义与标准结果。
- `ontology-cypher-compilation` 管理业务问题到本体术语、受控语义计划及参数化 Cypher 的转换。
- `neo4j-query-execution` 管理生效绑定、查询授权、受限读取和执行证据。

### Modified Capabilities

无。VS01 已区分正式图源核验与一次性 S2 演练。VS02 将测试绑定的作用域校验和业务读取纳入新增的 `neo4j-query-execution`，沿用正式图源的只读证明要求。

## Impact

- **契约与接入**　同批更新 Smithy、Serve、共享校验集合、MCP 和 Web 类型，保留枚举一致性测试。策略默认关闭，确认目标服务已支持且显式启用后才能执行。扩展 MCP 错误码，在已授权域内区分访问拒绝、不可表达、服务不可用和结果不完整，维持原有跨域保护。
- **入口边界**　REST 识别新枚举，但在 Data Layer 返回 HTTP 400 `ValidationError`，不转发该策略。Playground 只同步类型与跟踪步骤标签，不开放选择或流式查询。原生入口保持兼容。
- **错误传递**　Context Manager 用独立的错误类型区分域内数据拒绝与业务域不可见，通过受控 `reason` 传递故障类别，MCP 不解析消息文本。
- **模型交付**　提取 Model 与 Serve 共享的只读模型访问库。Schema、映射及中文词表随不可变发布登记摘要。`coa_ontology.local` 保留原导入路径。Serve 不引入完整建模引擎，发布、部署和激活仍由 Model 负责。
- **依赖与兼容**　Neo4j 驱动仅在启用时加载。显式分支在通用向量化之前进入 Tier 2，保留原生策略与认证链。VS02 增加可核验的测试绑定作用域，限制在本次隔离样本演练内。正式入口继续验证 VS01 独立只读证明，拒绝测试绑定。
- **范围**　只查单个订单节点。关系查询、去重、聚合、多轮消歧、调试视图和自动选路分别留给 VS03–VS08。不改导入器，不从文本抽取实例，不依赖 Tier 3。
