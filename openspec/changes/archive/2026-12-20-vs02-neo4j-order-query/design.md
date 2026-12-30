# Design

## Context

[VS02](../../../../docs/architecture/coa-oss-query-slices.md#vs02) 对应 [v0.7 §8.4–8.5](../../../../docs/architecture/v0.7/coa-oss-system-design.md#cypher-generation) 与 [§9.6](../../../../docs/architecture/v0.7/coa-oss-system-design.md#mcp-neo4j)。动机见 [proposal.md](proposal.md)。以下差异决定首个查询如何接入。

| 现有实现 | 对 VS02 的影响 |
|---|---|
| [VS01 stdio](../../../../packages/mcp-server/src/coa_mcp/vs01_stdio.py) 仅提供发现。[S2 装载脚本](../../../../scripts/vs01-load-s2.py) 在临时目录模拟发布 B，退出即清理 | 本地集成需在受控生命周期内完成装载、部署、绑定和查询，不能依赖上次演练留下数据库 |
| [graph_binding.resolve](../../../../packages/ontology-engine/src/coa_ontology/local/graph_binding.py) 检查生效指针和核验记录。[MappingEvidence](../../../../packages/ontology-engine/src/coa_ontology/local/lpg.py) 只有术语与版本信息 | 编译需要另取摘要相符的 Schema、完整映射及发布制品。正式解析还须复用 [resolve-graph 的检查](../../../../packages/ontology-engine/src/coa_ontology/local/graph_commands.py) |
| [StructuredBackend](../../../../libs/common/src/coa_common/constants.py) 仅有 SQL 和 RDF_SPARQL。[策略运行器](../../../../packages/context-manager/src/coa_serve/tier2/strategy.py) 支持候补、并行及低置信度空集处理 | 纯 LPG 域需要独立的来源判定。新增策略必须同时处理显式选择与默认候选隔离 |
| [Serve 模型](../../../../models/src/main/smithy/serve.smithy) 的 `ResultRow` 值是字符串。[MCP](../../../../packages/mcp-server/src/coa_mcp/tools/execution.py) 直接转发 Context Manager 结果 | 分开测试 MCP 的数值类型和 Smithy 接口的序列化，保留原有行类型 |

## Goals / Non-Goals

**Goals**

通过同一条 MCP 参数转换、Context Manager 编排、Tier 2 运行与结果组装路径验证 [策略契约](specs/tier2-cypher-strategy/spec.md)。在不连接云端的测试中，只替换外部传输、身份和部署依赖，保留真正的语义绑定、编译及 Neo4j 读取。

**Non-Goals**

不修改 VS00 临时补丁或 VS01 发现入口，不扩展公开数据源 CRUD，不重建索引、改写导入器或增加任意 Cypher 工具。权限本地化、关系端点授权与自动路由独立排期。

## Decisions

### 1. 通过现有 query 显式指定引擎

S2 采用 [VS01 登记的 UUID](../../../../docs/local/vs01-dev-environment.md)，切片示例中的 sales 是业务示意。服务端解析域键 retail，sales 是其中的销售本体。

```json
{
  "namespaceId": "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1",
  "query": "订单 O001 的金额和支付状态是什么？",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true
}
```

```text
Agent → MCP query → execute_query → Context Manager
  └── Tier 2 · StructuredQueryTier → CypherStrategy
        ├── 校验查询身份与业务域，解析生效绑定
        ├── 当前 TBox + 中文词表 → 订单语义计划
        ├── 授权范围 + LPG 映射 → 受控编译与校验
        ├── 指定数据库只读事务 → 检查行和版本
        └── StrategyResult → QueryResult → MCP
```

#### 1.1 契约一致性与启用条件

同一批次更新 Smithy `QueryStrategy`、Serve `StrategyOption`、[共享 QUERY_STRATEGIES](../../../../libs/common/src/coa_common/constants.py)、[MCP QueryStrategyLiteral](../../../../packages/mcp-server/src/coa_mcp/server.py) 和 [Web QueryStrategy](../../../../packages/web-app/src/app-types/playground.ts)。同步工具说明、显式策略白名单和生成客户端。保留[服务端一致性测试](../../../../packages/context-manager/tests/unit/test_strategy.py)及[客户端一致性测试](../../../../packages/context-manager/tests/unit/test_strategy_client_parity.py)，更新 [MCP 工具枚举断言](../../../../packages/mcp-server/tests/unit/test_server.py)。

`tools/list` 描述协议接受的值。部署方按目标服务版本登记支持的能力，执行开关默认关闭。MCP 仅在目标版本已确认支持且开关开启时转发，未知版本、混合升级或关闭时返回 `STRATEGY_UNAVAILABLE`。Serve 独立校验启用状态和参数组合，未安装适配器时拒绝执行。旧策略不经过此开关。

本期只开放 MCP 的单次、非流式查询。Playground 只同步枚举和跟踪标签，不展示 Cypher 选项。[Data Layer](../../../../packages/data-layer/src/coa_data_layer/handler.py) 在 `_handle_query` 中先检查原始顶层 `strategy` 和对象型 `options.strategy`。任一为 `nl_to_cypher`，即使用 `_validation_error` 返回 HTTP 400 `ValidationError`，即使两处冲突或 MCP 已开启也不例外。检查位于 `_parse_query_options` 合并参数之前，不调用 `_invoke_context_manager`。其他策略继续沿用原有优先级与校验，不扩展 REST 错误放行清单。

#### 1.2 显式策略的参数矩阵

保留 `namespaceId → namespace` 和 `strategy → options.strategy`。MCP 在工具参数归一化前检查原始键。只允许 `query`、`namespaceId` 及下表列出的查询选项，物理参数一律拒绝。服务端在[调用入口](../../../../packages/context-manager/src/coa_serve/main.py)完成身份和域门禁后，先校验原始载荷，再解析 `structuredRequest`、创建或恢复会话及执行编排。显式 Cypher 不接受 `structuredRequest`、`stream=true` 或会话上下文。

`options` 允许的键仅为 `strategy`、`tierOverride`、`mode`、`execute`、`dimensions`、`maxResults`、`timeoutMs`、`includeSupporting`、`includeDebugInfo`、`allowClarification`、`nameCatalog`。拒绝未知键及未支持的组合，不能先过滤再检查。身份、请求号和会话字段均不得通过 `options` 注入。校验失败时 Serve 返回 `ValidationError`，MCP 报 `INVALID_REQUEST`。原生策略沿用原有校验规则。

| 参数 | VS02 行为 |
|---|---|
| `strategy`、`tierOverride`、`mode` | 仅 `nl_to_cypher` 使用此矩阵。必须显式指定整数 2，模式仅允许 standard，省略按 standard 解析。不接受额外的 `startTier` |
| `execute`、`dimensions` | true 或省略时执行，现有转发仅显式发送 false。拒绝 false 和非空维度 |
| `maxResults`、`timeoutMs` | 行数为合法正整数，服务端仍探测两行。沿用原生时间上限和更短的调用期限 |
| `includeSupporting`、`includeDebugInfo` | 接受布尔选项，不触发补充检索。调试默认 true，含省略及 null，始终按授权裁剪 |
| `allowClarification` | 省略或 true 时，语义不唯一返回澄清。false 时返回不可表达，不选取最可能的解释 |
| `answersClarification`、`sessionId`、`startSession` | 拒绝携带澄清回复、会话 ID 或请求创建会话。允许省略或 `startSession=false`，由 Agent 用完整问题重新提交 |
| `nameCatalog`、物理参数 | 拒绝 true，省略或 false 不读目录。拒绝原始语句、地址、图代次和客户端授权范围 |

### 2. 在原生 Tier 2 中隔离显式策略

在 [装配入口](../../../../packages/context-manager/src/coa_serve/main.py) 注入可选的图源解析、授权、编译与读取依赖。以独立绑定识别 `StructuredBackend.LPG_CYPHER`，不把 Neo4j 放进表示 RDF 的 `GRAPH_BACKED_SUB_TYPES`。不改变未标记数据默认 SQL 的语义，不向 SQL 或 SPARQL 的检索上下文加入 LPG 专属术语。

1. **编排器选择层级**。[Orchestrator.resolve](../../../../packages/context-manager/src/coa_serve/orchestrator.py) 在通用路由器有无配置两种情况下，都先执行共用身份与输入校验，识别显式请求。将新值加入 `_EXPLICIT_STRATEGY_OPTIONS`。在通用来源判定、自动路由、历史复用、Tier 1 和 `_embed_query` 之前按 `tierOverride=2` 与显式 `nl_to_cypher` 进入 Tier 2。仅在策略内部解析并校验 LPG 绑定，缺失、歧义或失效均按目标不可用终止，禁止回退。无需 SQL 表、RDF 实例源、Bedrock 或向量检索。
2. **Tier 2 选择策略**。在 [StructuredQueryTier.resolve](../../../../packages/context-manager/src/coa_serve/tier2/strategy.py) 中为显式 Cypher 增加单策略分支。将其加入 `_PINNABLE_STRATEGIES`，同时明确排除在默认链、顺序候补和 `best` 之外。只有唯一已注册的 `CypherStrategy` 可以执行，缺失或重复均停止。
3. **原样传递终止结果**。复用 `StructuredQueryStrategy.resolve`，在进入 `_resolve_sequential` 或并行竞答前返回完整结果或传递类型化异常。跳过低置信空集丢弃、SQL 拒答识别和默认失败步骤。失败不返回 `None`、`StrategyDeclined` 或 `NoResultError`，不触发 404 转空集。异常在编排边界按第 6 节处理。

### 3. 在同一发布下取得本体和物理映射

#### 3.1 Model 与 Serve 的依赖边界

[coa-serve](../../../../packages/context-manager/pyproject.toml) 没有声明 `coa-ontology` 依赖。[Serve 镜像](../../../../packages/context-manager/Dockerfile) 只安装显式复制的工作区包，安装前会移除 uv sources。不能用本地工作区可导入来证明镜像可用。

拟提取轻量共享库 `coa-model-runtime`，集中维护命名空间、生效指针、发布文件、术语、映射及目标登记的只读契约和校验。Model 与 Serve 单向依赖该库，库不回引两个服务。`coa_ontology.local` 在原模块路径转发导出迁移的符号，复用同一实现。保留 VS01 的存储格式、原有导入和管理命令，使用原测试和独立安装测试验证兼容性。写入、部署、激活和回滚留在 Model。Serve 只接收已验证的模型快照，业务授权及查询执行仍由 Serve 负责。

在工作区和依赖锁登记共享包。当前 Dockerfile 的 `sed` 从 `[tool.uv.sources]` 删除至文件末尾，因此 Serve 的 `[project.optional-dependencies]` 必须写在它之前。显式复制并安装共享包，图查询镜像显式安装相应 extra。仅启用图查询的安装组合引入 Neo4j 驱动，沿用 VS01 锁定的 6.4.1。验证基础镜像在不安装完整建模引擎和驱动时能启动，图查询组合可单独装配。

#### 3.2 同一发布下的模型交付

```text
业务域 UUID → retail → 服务端指定 s2-neo4j → 生效核验记录
  ├── 发布 B、部署序号、清单摘要
  │     ├── sales v2 等命名图修订 ↔ 当前 Fuseki
  │     └── releaseArtifacts
  │           ├── lpg-schema.json
  │           ├── lpg-mapping.json
  │           └── query-lexicon.json
  └── 图代次、快照、批次、封存摘要 → 指定 Neo4j 数据库
```

1. **构建发布**。复用 [LocalArtifacts.write_release](../../../../packages/ontology-engine/src/coa_ontology/local/artifacts.py) 的 `release_files`，将 [Schema](../../../../deploy/macos/vs01/s2/lpg-schema.json)、[映射](../../../../deploy/macos/vs01/s2/lpg-mapping.json) 和拟新增的中文词表一起写入。清单 `releaseArtifacts` 保存相对路径、长度和 SHA-256。已有发布缺项时创建新发布并重新核验绑定。只有全新临时环境才重建示例 B，不修改既有 B。
2. **建立生效绑定**。按 VS01 部署流程在隔离 Fuseki 逐图执行[读回同构校验](../../../../packages/ontology-engine/src/coa_ontology/local/deploy.py)，确认实际读端点后切换 SQLite。执行 `validate_mapping` 核对本地 Turtle、声明图、修订、类型、定义域和值域。核验并绑定同一发布下的 S2 图。测试装配要让临时控制库、制品、Fuseki 与只读 Neo4j 存活至 MCP 联调结束，不能仅模拟激活指针。
3. **解析查询目标**。沿用 `LocalControl.resolve_namespace` 及 `graph_binding.resolve(database, domain, source)` 的域与源匹配规则。服务端为每个域明确指定唯一查询源，缺失或冲突时停止。对照当前部署序号、发布、清单摘要及核验报告，按清单限定路径读取制品。按 `verify_release` 的规则校验同一份字节再解析，Schema 和映射摘要还必须与核验报告相符。按 [GraphRegistry.resolve](../../../../packages/ontology-engine/src/coa_ontology/local/graph_source.py) 限定目标代次。
4. **请求时验证**。本地清单与修订决定术语归属，Fuseki 用于确认线上声明。通过 [Jena 适配器](../../../../packages/ontology-engine/src/coa_ontology/local/jena.py) 检查发布所列命名图存在，并在对应图内核对订单类、属性种类、定义域和值域的完整 IRI。保留图 IRI 与 RDF 类型，不能仅比较 `get_namespace_schema` 合并后的标签。缺图、冲突或读端点不可用时终止，不使用草稿或旧版补答。

完整映射验证在部署核验和模型首次加载时执行。可按域、源、部署序号、清单摘要、核验报告摘要缓存已验证的不可变模型。每次请求仍校验生效指针、制品摘要、线上声明和授权，在发送业务语句前与交付前重查版本、目标和权限，变更即停止或丢弃结果。模型读取与验证计入请求期限，不缓存授权决定或订单结果。

#### 3.3 Fuseki 读端点与凭据

本地沿用 [VS01 stdio](../../../../packages/mcp-server/src/coa_mcp/vs01_stdio.py) 的只读配置，按当前部署读取 `deployments.read_endpoint`，只接受 HTTP 回环主机（`127.0.0.1`、`::1`、`localhost`）和精确路径 `/coa/query`。拒绝内嵌用户信息、查询参数、片段及重定向。使用服务端环境变量 `COA_VS01_READER_USER`、`COA_VS01_READER_PASSWORD`，不使用装载凭据。校验端点和凭据后才能发请求，缺失或越界时报告 `MODEL_UNAVAILABLE`。

正式部署按受信配置中的服务地址和只读凭据引用访问，校验当前部署与允许的端点相符。MCP 输入不得覆盖地址、图名或凭据，凭据不写入控制库、查询上下文或日志。

### 4. 先形成语义计划，再生成语句

[销售 v2 夹具](../../../../packages/ontology-engine/tests/unit/vs01_fixtures.py) 以英文声明类和部分属性。VS02 使用随发布和映射核验的受控中文词表，将业务词绑定到完整 IRI。词表由测试或部署方提供，记录适用域、发布和摘要，不能定义物理字段。规则解析器识别单个订单编号、请求属性和问句结构，完整消费条件。与模型直接输出 Cypher 相比，该受限语法便于验证没有漏掉限制。验收要替换订单号、调整问法和单独请求状态，禁止对整句或样本答案写死分支。

| 问题片段 | 语义计划（ex 代表 https://example.org/sales#） | 核准的物理映射 |
|---|---|---|
| 订单 | 类 ex:Order | SalesOrder |
| O001 | ex:orderId 等值条件及返回键 | order_id，字符串参数 |
| 金额 | 投影 ex:amount | amount_cents，整数分 |
| 支付状态 | 投影 ex:status | order_status，无状态过滤 |

[销售本体](../../../../packages/ontology-engine/tests/unit/vs01_fixtures.py) 的 `xsd:integer` 只约束类型。S2 的金额映射须同时满足 `SalesOrder.amount_cents`、`type=integer` 和显式 `unit=cent`。缺失或冲突时阻止模型使用，不凭字段名推断单位。O001 原值为 10000 分，Agent 展示为 100 元。

仅允许 [编译规格](specs/ontology-cypher-compilation/spec.md) 的操作。先验证计划，再由封闭的构造器从审核标识符生成单条语句，核对参数类型、投影、上限和授权。业务读取不接受任意文本执行接口。

```cypher
MATCH (o:SalesOrder)
WHERE o.order_id = $orderId
RETURN o.order_id AS order_id, o.amount_cents AS amount_cents,
       o.order_status AS order_status
LIMIT $probeLimit
```

服务端设 `probeLimit=2` 以检测重复键，正常交付最多一行。在策略内部、通用 `capped_max_rows` 截断前校验原始行数、键、列、必填值与类型。即使 `maxResults=1` 也保持两行探测。两行即违反唯一性，不能用 `LIMIT 1` 或去重掩盖问题。仅问状态时编译器省略金额投影。

### 5. 分开核验业务权限和数据库只读条件

[原生查询授权](../../../../docs/architecture/authorization/core/coa-native-authorization.md) 不能直接推导 Neo4j 字段和订单范围。新增由服务端注入的查询授权提供者。按可信主体、业务域 UUID 和图源查找版本化的允许规则，明确允许的节点、可过滤键、可读字段、订单键范围及有效期。先校验业务域查询权，再校验规则，键范围用显式集合或明确的全域许可。缺少任何依据即拒绝。先把可用术语限于当前授权，明确请求受限字段时整次拒绝，不向调用者列举不可见术语。只查状态仍需订单号权限。

| 环境 | 身份与授权来源 | 数据库约束 |
|---|---|---|
| 本地 M2 | 独立测试进程向真实查询链注入固定测试主体及可撤销的内存规则，不开放匿名网络入口 | 只允许装载脚本新建的临时容器和卷，核验 S2 后切为数据库级只读，临时控制库与绑定同进程销毁 |
| 部署 | 沿用可信身份与原生查询门禁，再由运维受控、可更新的规则清单提供上述细粒度授权。未配置时关闭 | 正式激活记录、当前有效的独立只读证明及实际身份、角色、数据库核对缺一不可 |

共用只读执行接口，两个适配器按环境独立装配。

- **本地测试**。[S2 测试夹具](../../../../scripts/vs01-load-s2.py) 独占一次性 Community 容器的临时管理员凭据和驱动，负责装载、重建、封存及 `SHOW DATABASE` 只读检查。夹具在进程内注入 `LocalCommunityExecutor`，只接受通过校验的订单查询计划及类型化参数，复用第 4 节的编译器和真实只读事务。Serve、MCP、策略均拿不到密码、驱动、会话或任意语句执行接口。不新建等权账号，不放宽 `verify_read_only_proof`，不声称已验证账号最小权限。
- **部署**。`VerifiedNeo4jExecutor` 沿用 `resolve-graph` 的核验规则，原激活证明须有效且摘要与 `VerificationRecord.proof_sha256` 一致。另从受信查询配置取得独立只读身份及当前证明。两套登记按域、源、代次、端点及数据库一致性关联，允许账号不同，各自匹配自己的证明。不得用查询证明替代激活摘要校验。激活证明过期或更换后须重新核验并激活。查询事务内核对实际身份、角色和数据库，交付前重查两份证明的有效性。
- **共同约束**。延迟加载驱动，按剩余期限限制连接、事务和取数，取消时中止并释放会话。业务语句不得调用过程。查询执行器在 VS01 核验客户端合并异常前独立分类，保留超时、断连、数据库认证失败和取消的受控原因，不传出驱动原文。

**测试绑定的隔离**　VS01 报告中的 `test_binding.scope` 和 `activation_eligible=false` 不能单独作为查询凭证。VS02 在临时控制库另存与核验报告摘要关联的测试记录，固定 `scope=disposable-test-state`、本次运行标识、目标容器及卷、图代次。测试解析器逐项比对夹具持有的运行上下文，读取前复核只读封存。缺少标记、复制到其他运行、目标变为可写或测试结束后均拒绝。资源随测试清理。

正式激活与查询入口拒绝测试记录及测试证明。缺少测试标记也不能替代正式登记和有效证明。测试适配器仅由夹具装配，关闭认证、普通配置和 MCP 参数均不能启用。

### 6. 交付结果与证据

#### 6.1 成功结果

在 [结果组装器](../../../../packages/context-manager/src/coa_serve/response_assembler.py) 新增 Cypher 分支。`StrategyResult.sql` 置空，保留策略、源、语言、实际行数、截断和跟踪信息。MCP 的 Tier 2 结果在 `metadata` 中显式写入 `columns`、`rowCount`、`truncated` 和 `strategy`。成功一行返回 `OK`，成功零行保留 `resultRows=[]`、相同列、行数 0、未截断和请求号，不添加支持材料，由 [normalize_query](../../../../packages/mcp-server/src/coa_mcp/contracts.py) 标为 `EMPTY`。

在 [StepId](../../../../packages/context-manager/src/coa_serve/step_ids.py) 定义 `t2.cypher.bind`、`t2.cypher.compile`、`t2.cypher.validate`、`t2.cypher.execute` 和 `t2.cypher.failed`。同步 [前端标签](../../../../packages/web-app/src/components/Chat/step-labels.ts) 与[一致性测试](../../../../packages/web-app/src/components/Chat/step-labels.sync.test.ts)。只记录实际发生的步骤，避免 `_failed_step_id` 默认归为 VKG。显式单问不经过复合任务的 `_part_sql_sources`，本次不扩展 `SqlSourceKind`。不填 SQL 或 SPARQL 文本。MCP 直连 Context Manager 时金额为整数分，Smithy 字符串行接口保留十进制分字符串，不改变全局 `CustomerData`。

#### 6.2 终止原因传递

保留 [MCP 错误信封](../../../../packages/mcp-server/src/coa_mcp/contracts.py)，扩展 `ErrorCode` 和固定消息表。给严格的 `SemanticErrorModel` 显式声明可选、受枚举限制的 `reason`，未使用时省略。错误走 `isError=true`，带关联 ID，不含业务行。下表仅适用于显式 Cypher，其他策略沿用原映射。

| 场景 | Context Manager 的 `error` 与 `statusCode` | MCP 结果 |
|---|---|---|
| 可澄清且允许追问 | 正常结果，无业务行 | `OK` + `result.clarification`，不设置空行数组 |
| 禁止追问且语义不唯一，或条件超出能力 | `QueryNotExpressibleError` 400 | `QUERY_NOT_EXPRESSIBLE` |
| 无效参数或缺少认证 | `ValidationError` 400 或认证失败 401 | `INVALID_REQUEST` 或 `AUTHENTICATION_REQUIRED` |
| 域不存在、跨域或不可见 | `NamespaceNotFoundError` 404 或 `AccessDeniedError` 403 | `NAMESPACE_UNAVAILABLE` |
| 已确认域可见，数据访问被拒 | `QueryAccessDeniedError` 403 | `QUERY_ACCESS_DENIED` |
| 策略关闭或不兼容 | `StrategyUnavailableError` 503，或 MCP 转发前拒绝 | `STRATEGY_UNAVAILABLE` |
| 重复键、字段异常或截断 | `QueryIncompleteError` 502 | `QUERY_INCOMPLETE` |
| 模型或目标不可用、数据库读取失败 | `DataSourceUnavailableError` 502 | `SERVICE_UNAVAILABLE` + 受控 `reason` |
| 调用期限耗尽 | `TimeoutError` 504 | `SERVICE_UNAVAILABLE` + `TIMEOUT` |

[ServeError.to_dict](../../../../packages/context-manager/src/coa_serve/exceptions.py) 保留 `error`、`message`、`statusCode` 和 `requestId`。新增 `QueryAccessDeniedError` 继承 `AccessDeniedError` 并覆盖 `error_type`，只用于已获域查询权后的数据拒绝。不得将内部拒绝详情序列化。其余新增错误用独立的类型名，保留原生 `DataSourceUnavailableError` 的 502。

故障分类通过错误信封顶层可选字段 `reason` 传递，仅允许 `MODEL_UNAVAILABLE`、`TARGET_UNAVAILABLE`、`TIMEOUT`、`CONNECTION_FAILED`、`DATABASE_AUTH_FAILED`、`CANCELLED`。不得复用原生 `rejectionCode`。传输已取消时只留脱敏终止证据。

[MCP 传输客户端](../../../../packages/mcp-server/src/coa_mcp/clients/context_manager.py) 对 HTTP 失败、[execute_query](../../../../packages/mcp-server/src/coa_mcp/tools/execution.py) 对正常传输内的错误信封使用相同的类型、状态和原因白名单。将 `error` 与 `reason` 分别传入 `ContextManagerError.error_type` 和新增的 `reason`，MCP 错误构造器按表映射并携带本次请求的 `correlationId`。未知原因省略，未知拒绝保留域隔离，其他未知错误安全终止。禁止解析消息文本、记录原始响应体或将 `NoResultError` 转为成功空集。以上映射不扩展 REST 和 Playground 流式错误模型。

审计按 [执行规格](specs/neo4j-query-execution/spec.md) 关联请求号、授权与版本摘要、执行阶段及结果。普通响应即使开启调试也不提供内部语句、原始参数、权限规则、凭据或目标配置。

## Risks / Trade-offs

- **只测驱动掩盖路由缺陷** → 使用 MCP 客户端执行 `tools/list` 与 `tools/call`，本地以进程内调用替代远程传输。比对实际驱动调用、独立来源快照与其他引擎零调用证据，固定计划回放单列。
- **静态词表覆盖有限** → 缺失订单号或多解时按追问选项澄清或停止，遇到不支持的条件停止。用缺少金额声明、变更映射和取消单检验语义依赖。
- **本地演练被误认成正式授权验收** → 本地仅证明合成图查询与测试规则有效。独立账号和真实激活继续延期，缺少受信证据时部署入口关闭。

## Migration Plan

1. 同批发布五处契约定义并保持执行关闭，先打通隔离环境的模型读取和图绑定，再交付编译、授权、执行和终止处理。保留原有来源和部署指针。
2. 完成进程内验证，再在隔离环境启用 MCP 联调。按[来源快照](../../../../packages/ontology-engine/tests/unit/vs01_s2_source.json)核对 O001、O003、O005，另测 O999 和撤权重放。部署环境具备匹配版本、授权和只读证据后方可单独启用。
3. 回滚先停止 MCP 转发并关闭后端，取消在途请求，确认默认查询和 VS01 发现正常，再按需回退客户端与服务版本。不改写本体、图数据、授权或激活指针。
