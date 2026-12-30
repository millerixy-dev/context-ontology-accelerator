# COA 自托管架构 · Scan、Model 与 Serve

**Scan 交付经审核的目录，Model 交付已部署的语义和映射，Serve 在授权范围内使用它们回答问题。** 三个阶段各自判定是否可以继续。以 PostgreSQL 为例，表获批后可以归纳本体，但当前 JDBC 扫描不会自动开通业务查询。

自托管扩展以 COA v0.4.0（`9318d98a`）为基线。开闭原则保护的是原有的公开契约、默认启动行为、授权规则和业务流程。新增能力在连接器、启动入口、协议适配器和查询策略中实现。图中箭头表示请求、数据或版本依据的传递，底部列出各阶段使用的持久化状态。

![COA 自托管三阶段架构。Scan 发现和审核 JDBC 与 SDM 目录。Model 归纳、发布和部署本体。Serve 通过原生 MCP 提供本体发现，并按部署选择 SDM SQL 或 Neo4j Cypher。蓝色为原生复用，橙色为新增扩展，绿色为自托管服务。](diagrams/coa-self-hosted-extensions.svg)

[打开三阶段总图](diagrams/coa-self-hosted-extensions.svg) · [本体发布与部署详图](diagrams/coa-self-hosted-model-detail.svg) · [扩展设计模式](#patterns) · [Kubernetes 编排拓扑](diagrams/coa-k8s-standalone.svg) · [整套自托管部署](../../deploy/enterprise-k8s/neo4j-fuseki/standalone/README.md) · [接入已有中间件](../../deploy/enterprise-k8s/neo4j-fuseki/apps/README.md)

**读图范围。** 总图汇集多套自托管装配。颜色表示组件归属，验收范围随路径而异。SDM SQL 使用合成数据和回环接口验证，真实业务查询保持关闭。Neo4j 使用独立准备并激活的 S2 样例图。两者的 MCP 装配共享发现路由，同一进程同时启用会因路由冲突而拒绝启动。

## 三个阶段怎样衔接

### Scan · 从数据源到已批准目录

| 路径 | 发现与评审 | 交给 Model 的内容 |
| --- | --- | --- |
| JDBC / PostgreSQL | [扫描工作进程](../../deploy/macos/vs-onto-engine-local/scan_worker.py)在 ExtendDB 中按条件认领任务，依次调用原生发现处理器和关闭 AI 富化的后续处理器。资产通过 DataZone 兼容端点保存，管理员逐表或批量评审。 | [目录接口](../../deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py)只返回已批准表的列、类型和可用的键关系。该扫描路径保留 `queryable=false`。 |
| SDM 已发布模型 | [专用工作进程](../../deploy/shared/sdm-connector/sdm_connector/worker_entry.py)使用独立任务表。[元数据连接器](../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py)将一个获准的模型转换为一张逻辑表，核对发布版本和校验和，沿用原生资产写入与评审。 | 除目录外还保留模型版本清单、字段顺序和键的证据来源。发现只读元数据。尚未核实的键保留为候选，不能直接用作业务实体标识。 |

### Model · 从目录到生效语义

[本体引擎](../../packages/ontology-engine/src/coa_ontology)根据目录生成 OWL 本体和 R2RML 映射。管理员审核提案后，引擎保存版本快照。部署器负责切换在线图、更新索引、同步制品并发布事件。仅发布新版本时，读端继续使用原活动版本。

查询后端还要核对语义与物理数据的对应关系。两条路径的交付条件不同。

- **SDM SQL** 使用[绑定校验](../../deploy/shared/sdm-connector/sdm_connector/binding_candidate.py)检查键、可见列和主体模板。例如，同一事项有两份材料，只用事项编号会将两行合并成一个主体。合成验收用 `id + materials_id` 验证两行能生成不同主体。[就绪检查](../../deploy/shared/sdm-connector/sdm_connector/readiness.py)把审核结果、活动制品、源绑定和执行能力关联起来，读取前和结果交付前都要复核。
- **Neo4j Cypher** 使用[独立的 S2 发布与激活流程](coa-oss-neo4j-release-adapter.md)。导入器提供业务图和代次，模型运行库保存本体、属性图结构、映射、词表及激活证明。Serve 只读当前有效绑定并核验 Fuseki 中的声明。原生本体部署到 S2 的自动转换仍是设计方案，图中两处 Fuseki 也不要求共用数据集。

### Serve · 从 MCP 请求到授权结果

[原生 MCP](../../deploy/macos/native-mcp-local/README.md)保留工具定义、参数校验和结果格式。[新增分派器](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)按工具、显式策略与命名空间选择注册的后端。匹配后若参数不满足要求或后端失败，返回受控错误。未被扩展认领的请求沿用原生分派。

| 入口 | 执行路径与证据 |
| --- | --- |
| `describe_schema` | 检查 `viewOntology`，按命名空间定位活动发布并读取本体。查看本体与查询业务行分别授权。[原生 MCP 验收](../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/acceptance.md) |
| `query` · `nl_to_sql` | `SCL_MCPX_*` 装配将授权请求交给独立 SQL Serve。复用原生 SQL 生成与防火墙，[SDM-014](../../openspec/changes/vs-sdm-014-sdm-only-execution/design.md) 计划仅向正式 SDM SQL API 提交完整计划。历史上已验证[单模型查询](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/acceptance.md)与[同源多模型关联](../../openspec/changes/archive/2026-12-27-vs-sdm-06-model-federation/acceptance.md)的合成场景。正式服务对照和 SQL 下推见[后续设计](coa-sdm-self-hosted-connector.md)。 |
| `query` · `nl_to_cypher` | `SCL_LOCAL_*` 装配将请求交给[独立查询入口](../../deploy/macos/vs02a/README.md)。Serve 再次验令牌和 Cedar 权限，核对模型与图代次，按订单键和字段授权后，以只读账号执行参数化 Cypher。真实 Neo4j 上的 S2 样例已验证获准订单返回一行、越权请求零业务读取。 |

当前总图覆盖有自托管实现的发现和显式 Tier 2 路径。原生工具可以列举的范围大于已接通的执行范围。Tier 1 指标、Tier 3 检索推理和其他工具的接入状态见 [MCP 工具矩阵](coa-mcp-self-hosted.md)。

## 哪些职责保持稳定

| 图中类别 | 职责 | 代码与配置 |
| --- | --- | --- |
| 蓝色 · COA 原生复用 | 保留控制台与 Smithy 契约、Cedar 授权、发现与评审、版本登记与部署、MCP 工具契约和 SQL 生成与校验。 | [授权器](../../packages/control-plane/src/coa_control_plane/authorization/handler.py) · [版本与部署](../../packages/ontology-engine/src/coa_ontology/versions/) · [MCP 工具](../../packages/mcp-server/src/coa_mcp/server.py) |
| 橙色 · 新增扩展 | 在独立入口装配连接器和服务端点，补齐协议差异，核验模型绑定，分派和执行授权查询。虚线框标出演示替身。 | [启动脚本](../../scripts/vs-onto-engine-local.sh) · [SDM 连接器](../../deploy/shared/sdm-connector) · [Cypher 策略](../../packages/context-manager/src/coa_serve/tier2/cypher/strategy.py) |
| 绿色 · 自托管服务 | 提供身份、状态、对象存储、RDF 图、向量索引及业务数据。SDM API 表示部署方提供的接口，合成验收使用替身。 | [本体服务装配](../../deploy/macos/vs-onto-engine-local/README.md) · [查询依赖](../../deploy/macos/native-mcp-local/README.md) |

**依赖方向从扩展指向原生代码。** 例如 [HTTP 入口](../../deploy/macos/vs-onto-engine-local/api_entry.py)读取原生代理的路由表，将请求转换为 API Gateway 事件，先调用原生授权器。只有授权通过，入口才将主体和授权上下文交给原生代理。Keycloak 签发令牌后，具体操作能否执行仍由 COA 按角色、动作和命名空间判定。授权存储不可用时，请求在业务读取前被拒绝。

<a id="patterns"></a>

## 扩展设计模式

**开闭原则决定保护哪些行为，设计模式说明变化发生在哪里。** 同一条调用链可以组合多种模式。优先复用已有协议，只有出现新的对象创建、行为选择或接口转换需求时才增加代码。

| 设计方式 | 项目中的扩展点 | 变化被限制在哪里 |
| --- | --- | --- |
| 协议兼容与配置替换 | 通过 SDK 端点把 DynamoDB 和 S3 请求分别指向 ExtendDB、SeaweedFS。 | 部署配置选择服务。原生客户端继续拥有重试、条件写和错误处理逻辑。这是部署手段，无需增加适配类。 |
| 注册表与简单工厂（Registry / Simple Factory） | 原生 [`get_connector()`](../../packages/sources/src/coa_sources/database/connectors/__init__.py)按源类型从 `CONNECTOR_REGISTRY` 创建实例。[SDM 注册函数](../../deploy/shared/sdm-connector/sdm_connector/local_connector.py)只在专用工作进程替换 `CUSTOM_CONNECTOR` 对应的类。 | 发现处理器只使用 `MetadataConnector` 契约。JDBC 保留原有注册，遇到未知的已有注册时拒绝覆盖。 |
| 适配器（Adapter） | [`SdmMetadataConnector`](../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py)把 SDM 发布声明转换为原生 `DiscoveredMetadata`。[Neptune 适配器](../../deploy/macos/vs-onto-engine-local/neptune_adapter.py)把原生图操作转换为 Fuseki 请求。 | 每个适配器处理两端的具体差异，包括类型、版本、错误和事务语义。原生评审与部署流程继续使用原有输入输出。 |
| 依赖注入（Dependency Injection） | [`SdmSqlStrategy`](../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py)创建请求专用执行器，通过 `query_executor` 参数传给原生 `NLtoSQLStrategy`。MCP [启动装配](../../packages/mcp-server/src/coa_mcp/backend_extension.py)通过 `client_factory` 提供后端客户端。 | 装配代码决定使用哪个实现，原生策略负责编排 SQL 生成、校验和执行。测试可注入可记录调用的客户端。 |
| 策略（Strategy） | [`PlanPolicy`](../../deploy/shared/sdm-connector/sdm_connector/query_executor.py)定义计划审批接口。`SingleModelPolicy` 核验单模型，[`FederatedPlanPolicy`](../../deploy/shared/sdm-connector/sdm_connector/federation.py)增加参与模型、关联证据和逐表列权限检查。 | 计划审批规则可以独立变化。执行器保留共享预算与结果检查，014 仅注入下推实现。 |
| 代理（Proxy） | [`_MonitoredExecutor`](../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py)转发执行请求并保留最后一次尝试的结果。 | 重试成功会清除先前失败。如果最后一次执行仍失败，SQL Serve 返回对应错误，避免客户端把失败当作查询成功但没有匹配行。 |
| 发布订阅（Publish / Subscribe） | 原生部署器发布 `ontology.deployed`，自托管事件端点转交给[重载消费者](../../deploy/macos/vs-onto-engine-local/vkg_consumer.py)。 | 部署器只依赖事件契约。消费者负责去重、拒绝迟到事件和触发重载。事件受理和读端就绪分别验证。 |

以同源多模型关联为例，装配层通过 `federationModels` 选择联邦策略。策略检查各模型的版本、列权限与已批准关系，014 要求执行器将获准关联作为一条 SQL 提交给 SDM。缺少关联证据时，查询在读取第一行业务数据之前停止。整个扩展沿用原生 MCP 的 `query` 工具和返回契约。

新增通用扩展点也需要维护兼容性。[MCP 分派器](../../packages/mcp-server/src/coa_mcp/backend_dispatch.py)是为支持多个后端新增的注册机制。后续接入只需声明匹配范围、参数约束、授权函数和客户端工厂。关闭扩展时用原生启动和工具契约回归验证默认路径，启用时再验证命中、拒绝、故障和撤销场景。

## 每项 AWS 依赖如何替换

选择扩展点时，先检查现有配置和协议兼容服务，再检查客户端工厂、依赖注入或注册接口。只有实测发现缺口时，才在外围补齐相关操作。下面每行对应一个独立的替换边界。

| AWS 依赖 | 自托管接入方式 | 需要保留的行为 |
| --- | --- | --- |
| Cognito | Keycloak 通过 OIDC 签发令牌，原生授权器使用配置的签发方和 JWKS 验签。 | 同一主体在不同命名空间可以拥有不同权限。 |
| 扫描队列与 Step Functions | [扫描进程](../../deploy/macos/vs-onto-engine-local/scan_worker.py)轮询扫描任务表，按原状态顺序调用处理器。 | 条件认领防止重复处理。保留扫描失败状态与错误信息。 |
| Secrets Manager 与 STS | [凭据端点](../../deploy/macos/vs-onto-engine-local/secrets_endpoint.py)应答凭据读取、标签和账号查询。 | 按命名空间检查凭据绑定。演示 STS 返回固定账号。 |
| DataZone 与评审 SQS | [资产端点](../../deploy/macos/vs-onto-engine-local/datazone_endpoint.py)将元数据存入 ExtendDB。[批量评审进程](../../deploy/macos/vs-onto-engine-local/bulk_review_worker.py)从兼容队列取消息并调用原生处理器。 | 评审状态持久化。演示队列只保存在内存中，进程重启会丢失未消费消息。 |
| SDM 登记所需的 Lambda 和 Athena 管理操作 | [管理兼容端点](../../deploy/shared/sdm-connector/sdm_connector/management_endpoint.py)支持标签读取和目录的创建、读取、删除。 | 仅允许登记受信源。管理操作的兼容范围不含 Athena SQL 执行。 |
| API Gateway 与授权、代理 Lambda 的调用环境 | [HTTP 入口](../../deploy/macos/vs-onto-engine-local/api_entry.py)在同一进程调用原生处理器，再经 HTTP 访问独立的本体引擎。 | 保留路由、身份上下文、拒绝结果与业务错误响应。 |
| DynamoDB | 原生 SDK 经 `AWS_ENDPOINT_URL_DYNAMODB` 直连 ExtendDB，沿用原表键和索引。 | 条件写、事务取消原因、强一致读和锁接管。旧持锁者恢复后不能覆盖新部署。 |
| S3 | 原生 SDK 经 `AWS_ENDPOINT_URL_S3` 直连 SeaweedFS，沿用快照和 `latest/` 对象键。 | 条件写防覆盖、预签名下载、制品复制、清理和重试。 |
| Neptune RDF | `NDB_ENDPOINT` 指向 [Neptune 协议适配器](../../deploy/macos/vs-onto-engine-local/neptune_adapter.py)，由它将 SPARQL 和图存储协议（GSP）请求转给 Jena Fuseki / TDB2。 | 候选图与在线图隔离。切换期间一次读取只能看到完整的旧图或新图。 |
| Bedrock Runtime 嵌入调用 | `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` 指向[演示嵌入端点](../../deploy/macos/vs-onto-engine-local/embed_server.py)。 | 提供 `invoke_model` 请求和向量维度契约。哈希向量只供联调，语义质量与 `converse` 生成能力未覆盖。 |
| OpenSearch Serverless | `OSS_ENDPOINT` 指向自托管 OpenSearch。[启动包装](../../deploy/macos/vs-onto-engine-local/os_compat/sitecustomize.py)在演示环境适配客户端固定的 HTTPS 和 443 端口。 | 保留索引、批量写入、带过滤条件的向量检索及按命名空间删除。包装改变运行时行为，升级客户端时需复验。 |
| EventBridge 与 VKG 重载 Lambda | [兼容端点](../../deploy/macos/vs-onto-engine-local/eventbridge_endpoint.py)接收 `PutEvents`，将 `ontology.deployed` 交给[重载消费者](../../deploy/macos/vs-onto-engine-local/vkg_consumer.py)。 | 按条返回投递失败。消费者按命名空间和部署 ID 去重，核对最新部署及制品，避免迟到事件把读端切回旧版本。 |
| MCP 使用的发现 Lambda 与 AgentCore 调用 | [MCP 后端装配](../../deploy/macos/native-mcp-local/README.md)从活动发布读取本体，将匹配的显式查询经 HTTP 交给独立 Serve。 | 保留工具定义、身份与授权、关联号和错误格式。只接管已注册范围。 |
| SDM 查询路径中的 Athena 执行职责 | [SDM 执行器](../../deploy/shared/sdm-connector/sdm_connector/query_executor.py)按 014 目标仅下推审核后的 SQL，由 SDM 计算。 | 核验版本、读取范围、结果边界与预算，交付前复核授权。Neo4j 是独立新增的业务图查询后端。 |

## 用一次版本切换检验替换是否成立

![Model 详图。控制台请求经自托管入口进入原生部署器，存储、图、向量和事件依赖按协议分别接入。](diagrams/coa-self-hosted-model-detail.svg)

假设命名空间当前使用版本 A，管理员希望先发布 B，稍后再让它生效。整个过程由[原生部署器](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)控制。

1. **仅发布 B。** 接受提案时指定 `deploy: false`。引擎向对象存储写入 B 的快照，在版本表登记 `PUBLISHED`。此时活动版本、在线图、`latest/` 和读端仍指向 A。
2. **部署 B。** 引擎获取部署锁，在同一 TDB2 数据集中装载并校验候选图，切换在线图后更新 `ACTIVE`。随后依次更新向量索引和本体登记，同步 `latest/`，最后发出部署事件。
3. **确认读端版本。** 消费者核对最新部署 ID，检查 `latest/` 中的本体和映射文件，再触发重载。验收同时检查任务达到 `DEPLOYED`、`partial=false`，并核对在线图、活动版本、制品和读端返回的 `ontologyVersion` 均对应 B。
4. **回退到 A。** 再次提交已发布的 A，生成新的部署任务，从历史快照恢复。按相同条件确认各处都已回到 A，B 的历史快照仍可读。

图切换说明了为何需要验证协议背后的行为。在演示用的 Fuseki 6.2.0 / TDB2 上，并发读取时直接执行 `MOVE` 曾出现源图已清空、目标图未写入的情况。适配器先读取候选图，再用一条事务性更新请求完成清理目标图、写入候选内容和清理候选图。原生部署器仍决定何时切换、何时更新 `ACTIVE`。这项原子性只覆盖图更新。若后续向量索引失败，在线图可能已经切换，任务会报告 `DEPLOY_FAILED` 和 `partial=true`，恢复依赖后需重新部署。

## 验收与关闭扩展

- [JDBC 扫描验收](../../openspec/changes/archive/2026-12-25-vs-jdbc-source-local/acceptance.md)与[批量评审验收](../../openspec/changes/archive/2026-12-25-vs-jdbc-bulk-review/acceptance.md)覆盖 PostgreSQL 发现、目录批准与归纳。SDM 另有[元数据发现](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/acceptance.md)、[本体绑定](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/acceptance.md)及[回环契约验收](../../openspec/changes/archive/2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)记录。
- [本体引擎验收报告](./authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)记录了通过 HTTP 入口完成的 A → B → A、跨域拒绝、故障恢复和保留数据重建。验收期间的连接采样未发现 AWS 托管端点访问。[后续浏览器验收](../../openspec/changes/archive/2026-12-26-vs-console-induce-prefix-reuse/acceptance.md)另行覆盖了提案受理、新版本生成与自动部署。
- **演示边界。** 历史 VKG 替身（源码已移除）验证制品交接和版本读回。真实 Ontop 映射与 SQL 翻译、客户环境的 ExtendDB 与 PostgreSQL 组合、客户 S3 兼容存储仍需单独验收。演示 OpenSearch 关闭了安全插件，现场认证、加密和访问控制需另验。
- **关闭扩展。** 停止独立入口和外围进程，移除专用端点、启动包装与环境变量，按[受保护的原生基线](./authorization/related/local-engine-backend/vs-ontology-engine-local-backend-baseline.md)复核默认启动、授权与接口契约。自托管依赖失效时按当前请求的失败语义处理，禁止自动回退到 AWS。关闭装配也不会迁移数据，版本回退仍走上面的重新部署流程。
