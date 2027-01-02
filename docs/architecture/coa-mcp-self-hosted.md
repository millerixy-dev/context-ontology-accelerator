# 自托管部署如何复用原生 MCP 的 15 个工具

**设计草案 · 2026-12-26**　上游参照 COA v0.4.0（`9318d98a`），自托管现状核对到 `dev/v0.4.0` 的 `91537ef`。本文规划后续交付，已实现范围以[主规格](../../openspec/specs/native-mcp-local-query/spec.md)和[验收记录](../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/acceptance.md)为准。

**决策**　客户端继续连接 `python -m coa_mcp` 提供的 Streamable HTTP `/mcp`。原生 FastMCP 负责注册、参数、授权动作、调用生命周期和结果。启动时装配可信身份与两类调用客户端，分别承接 **11 个服务 API 工具**和 **4 个 Serve 工具**。业务服务保留原生规则，在它们访问存储、模型和执行引擎的位置替换依赖。

[现状与工具矩阵](#tools) · [开闭原则与 UML 类图](#ocp) · [请求时序](#sequence) · [服务装配](#services) · [OpenSpec 切片](#slices) · [验收与回退](#acceptance)

<a id="tools"></a>

## 1　从可列举到可执行

同一构建关闭 `MCP_METRIC_WRITE_TOOLS_ENABLED` 时，[原生注册表](../../packages/mcp-server/src/coa_mcp/server.py#L2126)包含 7 个核心工具和 8 个指标工具。`list_metrics` 属于核心工具，却与后 8 个共用指标后端。按后端统计为 **域发现 1 + 本体发现 1 + 指标 9 + Serve 4 = 15**。五个可选写入或删除工具维持原开关，本方案不启用。

[现有部署](../../deploy/macos/native-mcp-local/README.md)已用真实 OIDC 完成 15 项列举、活动本体发现和显式 Cypher 单订单查询。其余 13 个工具和其他查询路径仍走原生后端。专项 `coa-local-http-mcp` 保留作独立回归入口；完整部署只维护一份原生工具定义。

下表的操作名分别对应 [Namespace](../../models/src/main/smithy/namespace.smithy)、[Metric Service](../../models/src/main/smithy/metric-service.smithy) 和 [Serve](../../models/src/main/smithy/serve.smithy)。权限取自 [MCP 的 Cedar 映射](../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L48)。最后一列给出首个可验证该工具的切片，编号见第 5 节。

| 工具 | 原生操作或 Serve 动作 | MCP 准入 | 自托管现状与验收重点 | 切片 |
|---|---|---|---|---|
| `list_namespaces` | `ListNamespaces` | 直接用户，后端按授权列举 | 已有控制面处理器，待接入。按令牌限制分页，拒绝代理断言 | M1 |
| `describe_schema` | `DescribeSchema` | `viewOntology` | 已接通。活动版本、类过滤、属性开关及上限保持一致 | M0 |
| `list_metrics` | `ListMetrics` | `readMetric` | 待接入。验证默认双视图、单视图及续页 | M2 |
| `get_metric` | `GetMetric` | `readMetric` | 待接入。核对 raw、fragment、aggregate 及不可见项 | M2 |
| `get_metric_catalog` | `GetEvaluateCatalog` | `readMetric` | 待接入。按权限展示实体、分群、指标和模式信息 | M2 |
| `list_segments` | `ListSegments` | `readMetric` | 待接入。跨页无遗漏、无越权条目 | M2 |
| `get_segment` | `GetSegment` | `readMetric` | 待接入。稳定 ID 在目标域内解析 | M2 |
| `validate_metric` | `ValidateMetric` | `manageMetric` | 待接入。合法定义及错误定位均无持久化 | M3 |
| `validate_metric_model` | `ImportMetrics`，强制 `dryRun=true` | `manageMetric` | 待接入。内联 SQL、Graph 文档校验不导入、不发布 | M3 |
| `compile_metrics` | `CompileMetrics` | `readMetric` | 待接入。返回受控编译结果，业务执行次数为零 | M4 |
| `evaluate_metrics` | `EvaluateMetrics` | `readMetric` | 待接入。与编译共用绑定及授权，核对 SQL 和 Graph 结果 | M4 |
| `query` | `Query`，标准查询载荷 | `query` | 显式 Cypher 首单已接通。其余策略、自动选层和会话待接入 | M0、M8–M10 |
| `translate_sparql` | `TranslateSPARQL` / `translate` | `query` | 待接入。只翻译，按权限隐藏原始标识 | M5 |
| `graph_traversal` | `GraphTraverse` / `graphTraverse` | `traverseGraph` | 待接入。方向、深度、关系过滤和可见图范围 | M6 |
| `rag_retrieval` | `KBSearch` / `kbSearch` | `searchDocuments` | 待接入。按域检索，核对数量、分数阈值及来源 | M7 |

**计数口径**　`tools/list` 只证明契约可见。某工具通过真实 `tools/call` 正向、拒绝和依赖故障测试后，才记录已验收的具体能力。一个首单场景不能代表整个 `query`。完整交付还要求同一部署下 15 个工具可用、查询能力矩阵通过、外部 AWS 服务调用为零。

<a id="ocp"></a>

## 2　开闭原则与扩展边界

按[跨切片约定](./authorization/core/coa-oss-authorization-plan.md#3-跨切片约定)依次评估端点替换、协议兼容、已有注入接口、外围适配器。以下按实现归属区分复用与改动。图中的新接口名均为设计建议，实施时先对照 M0 的实际产物。

### 2.1　UML 类图 · 谁依赖谁

`Native` 表示原生复用，`Existing` 表示已有自托管实现，`Extension` 表示给既有流程增加通用扩展点，`New` 表示新增的自托管组件。虚线箭头表示依赖，空心三角表示实现协议。工具处理器只依赖通用接口。

```mermaid
classDiagram
    direction TB
    class NativeTools {
        <<Native>>
        +list_namespaces()
        +describe_schema()
        +query()
    }
    class BackendResolver {
        <<Extension>>
        +resolve(context, tool, namespace, strategy)
    }
    class IdentityResolver {
        <<Extension>>
        +resolve_caller()
        +resolve_profile()
    }
    class ApiInvokeClient {
        <<Extension>>
        +invoke_api()
    }
    class QueryInvokeClient {
        <<Native>>
        +invoke()
    }
    class LambdaClient {
        <<Native>>
    }
    class ContextManagerClient {
        <<Native>>
    }
    class LocalServeClient {
        <<Existing>>
    }
    class SelfHostedIdentity {
        <<New>>
    }
    class SelfHostedApiClient {
        <<New>>
    }
    class SelfHostedServeClient {
        <<New>>
    }
    class SelfHostedBootstrap {
        <<New>>
    }
    NativeTools ..> BackendResolver
    BackendResolver ..> IdentityResolver
    BackendResolver ..> ApiInvokeClient
    BackendResolver ..> QueryInvokeClient
    IdentityResolver <|.. SelfHostedIdentity
    ApiInvokeClient <|.. LambdaClient
    ApiInvokeClient <|.. SelfHostedApiClient
    QueryInvokeClient <|.. ContextManagerClient
    QueryInvokeClient <|.. LocalServeClient
    QueryInvokeClient <|.. SelfHostedServeClient
    SelfHostedBootstrap ..> BackendResolver : configure
    SelfHostedBootstrap ..> SelfHostedIdentity
    SelfHostedBootstrap ..> SelfHostedApiClient
    SelfHostedBootstrap ..> SelfHostedServeClient
```

### 2.2　源码边界与最小改动

| 归属 | 位置与职责 | 约束 |
|---|---|---|
| 原生复用 | [工具定义与处理器](../../packages/mcp-server/src/coa_mcp/server.py)、[执行封装](../../packages/mcp-server/src/coa_mcp/tools/execution.py)、[结果契约](../../packages/mcp-server/src/coa_mcp/contracts.py) | 保留工具签名、参数门序、预算、进度、会话、字段过滤、审计与错误转换。继续使用原生 Cedar 策略和 Smithy 模型 |
| 已有自托管复用 | [OIDC 与授权](../../packages/mcp-server/src/coa_mcp/local_auth/)、[活动本体读取](../../packages/mcp-server/src/coa_mcp/local_discovery.py)、[回环客户端](../../packages/mcp-server/src/coa_mcp/clients/local_serve.py)、[首单 Serve](../../packages/context-manager/src/coa_serve/local_query_app.py) | 复用主体绑定、域限制、Cedar、发布指针、只读执行与 QueryGrant。保留已有回环及专项参数约束 |
| 通用扩展 E1 | [启动入口](../../packages/mcp-server/src/coa_mcp/__main__.py)、[身份及客户端工厂](../../packages/mcp-server/src/coa_mcp/server.py#L107) | 原生工厂是默认值。启动注册不可变依赖，逐请求选择身份和客户端。列域只取得直接用户，其他工具再按域解析授权 |
| 通用扩展 E2 | [发现封装](../../packages/mcp-server/src/coa_mcp/tools/discovery.py)、[指标封装](../../packages/mcp-server/src/coa_mcp/tools/metrics.py)、[模型调用](../../packages/mcp-server/src/coa_mcp/server.py#L1937) | 按 [LambdaClient.invoke_api](../../packages/mcp-server/src/coa_mcp/clients/lambda_client.py#L110) 提取最小协议，原生调用保留函数名校验。兼容服务使用固定操作表 |
| 通用扩展 E3 | [QueryInvokeClient](../../packages/mcp-server/src/coa_mcp/tools/execution.py#L22)、[Serve 动作入口](../../packages/context-manager/src/coa_serve/main.py#L2046) | 复用已有 `invoke(payload, bearer_token, runtime_session_id=...)`。让三种独立动作也依赖此协议。仅对无法注入的 Serve 依赖补可选工厂，保留原生构造 |
| 新增 | 自托管启动装配、身份适配器、API 和完整 Serve 客户端、服务端依赖装配与契约测试 | MCP 适配器放在 `coa_mcp` 侧，Serve 装配在 `coa_serve` 侧。服务间通过受信协议交互，保持 `coa-mcp → coa-serve` 方向，避免新增反向包依赖 |

**为什么只改地址不够**

1. [本体发现](../../packages/mcp-server/src/coa_mcp/server.py#L722)和[显式查询](../../packages/mcp-server/src/coa_mcp/server.py#L976)目前提前返回 [LocalNativeDispatch](../../packages/mcp-server/src/coa_mcp/local_native.py) 的结果。M0 将差异缩到身份与后端选择，让原生处理器统一执行生命周期和返回转换。已有发现服务已做归一化，适配时须在原始数据边界交接，避免二次封装。
2. 发现模块在导入时读取 Lambda ARN，部分指标工具在调用客户端之前执行 [function_name()](../../packages/mcp-server/src/coa_mcp/tools/metrics.py#L41)。E2 把目标解析移到受信依赖中，默认解析器保留缺失 ARN 的错误。自托管按服务、方法、资源模板选路，不伪造 ARN，不允许工具参数指定 URL。
3. [现有回环客户端](../../packages/mcp-server/src/coa_mcp/clients/local_serve.py#L83) 无运行时会话，[首单装配](../../packages/context-manager/src/coa_serve/local_serve.py#L261) 只有 Cypher 策略。完整 Serve 需要真实的指标、知识检索和会话依赖。沿用专项端点的原约束，另行装配通用服务。

<a id="sequence"></a>

## 3　请求时序与身份隔离

### 3.1　UML 时序图 · 一次工具调用

`initialize` 和 `tools/list` 沿用同一份工具定义。扩展入口按受信配置验证凭据来源，工具调用逐次复核身份。下图将 15 个工具的共享步骤与两种调用方式放在一起，展示失败停在哪一层。

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant M as Native MCP
    participant R as BackendResolver
    participant I as Identity and Cedar
    participant P as Service API
    participant S as Serve
    participant D as Data source
    A->>M: tools/call
    M->>M: Validate arguments and capability
    alt Invalid or disabled
        M-->>A: Native rejection
    else Accepted
        M->>R: Resolve trusted route for this call
        R-->>M: Identity provider and client
        M->>I: Verify caller and applicable grants
        alt Untrusted or denied
            I-->>M: Reject before business access
        else Authorized
            I-->>M: Verified caller and scope
            alt Discovery or metric operation
                M->>P: invoke_api with verified context
                P->>P: Recheck visibility and operation grants
                opt Authorized operation needs data
                    P->>D: Scoped access
                    D-->>P: Result
                end
                P-->>M: Operation body or controlled error
            else Query or independent action
                M->>S: invoke with bearer and request ID
                S->>S: Rebuild profile and verify access
                opt Authorized plan needs data
                    S->>D: Bounded read
                    D-->>S: Result
                end
                S-->>M: Response or controlled error
            end
        end
        M->>M: Apply tool visibility, result mapping and audit
        M-->>A: Native tool response
    end
```

- **选择后端**　先执行该工具已有参数和能力检查。只依据受信来源与已登记的工具、域、策略组合选择候选依赖，再按该来源完成凭据验证。域参数只标识目标，不能赋权。未知来源、冲突路由或验证失败均终止，不能换一套凭据重试。
- **身份与授权**　当前已验收链路使用 Keycloak OIDC 校验、`issuer + sub` 绑定、主体状态、令牌域限制及 ExtendDB 角色与策略。自托管目标默认身份平台已选定 Casdoor，Keycloak 为可选项，接入条件见[Studio 账号与权限复用设计](authorization/core/coa-studio-identity-authorization.md)。复用 [AuthorizationService](../../packages/mcp-server/src/coa_mcp/local_auth/service.py#L95) 的列举、域判权和指定资源判权。指标按 `Metric` 资源求值，保留 `viewSource` 与 `viewOntology` 的独立判断。客户端提交的 profile、角色、授权标志或 MCP 元数据都不能作为授权来源。
- **受信边界**　跨进程服务验证允许的签发者、受众和客户端，重建主体与权限。仅向受信且接受该令牌的目标传递当前 Bearer。进程内适配器只接收服务端经过验证的上下文。限制响应中的模式信息、生成语句及调试字段，审计不记录令牌、凭据和业务行。
- **结果差异**　核心工具保持各自的成功、空结果及语义错误契约。`list_metrics` 走发现转换。其余 8 个指标工具沿用 [\_metric_tool](../../packages/mcp-server/src/coa_mcp/server.py#L1543) 的操作结果与工具错误，保留可公开的 4xx 校验详情，屏蔽 5xx 内部正文。同样保留指标操作以 HTTP 200 表达的业务拒绝。适配器不统一改写为 `EMPTY`。

### 3.2　UML 时序图 · 首单与越权对照

以下为 M0 收敛分派后的目标调用顺序。使用已验收的 S2 样例作为回归夹具。工具代码不保存订单号、域、图源或授权规则。

```mermaid
sequenceDiagram
    participant A as Agent
    participant M as Native query
    participant C as LocalServeClient
    participant S as Cypher Serve
    participant G as Neo4j
    A->>M: query, standard, tier 2, nl_to_cypher
    M->>M: Raw gate, capability, identity, Cedar query
    alt MCP admission failed
        M-->>A: Controlled error, zero forwards
    else Admitted
        M->>C: execute_query via invoke, requestId from correlationId
        C->>S: POST /invoke, Bearer, requestId
        S->>S: Verify identity, model, graph and QueryGrant
        alt No grant, wrong order or forbidden field
            S-->>C: QueryAccessDeniedError, zero business reads
        else Allowed plan
            S->>G: Parameterized read with deadline
            G-->>S: O001, PAID
            S-->>C: Checked result
        end
        C-->>M: Result or mapped exception
        opt QueryAccessDeniedError
            M->>M: Map to QUERY_ACCESS_DENIED
        end
        M-->>A: Native response or semantic error
    end
```

验收时先让 `data-analyst` 通过 MCP 的 `query` 判权，再分别验证无 QueryGrant、仅允许 O001 的 `order_id` 和 `order_status`、改查 O003、索取金额。仅第二例返回一行。若另行授予本体查看权，才可通过 `describe_schema`。要求 MCP 的 `correlationId` 与 Serve 的 `requestId` 可关联，按实际业务读取计数核对拒绝路径。

<a id="services"></a>

## 4　服务如何装配

### 4.1　发现与指标服务

**域发现**　优先复用控制面的 [list_namespaces](../../packages/local-control-plane/src/coa_local_control_plane/handlers.py#L340)，保留平台角色、受限域、可见性过滤及分页语义。[控制面 HTTP 入口](../../packages/local-control-plane/src/coa_local_control_plane/app.py#L193) 默认只接受 `coa-local-web`，MCP 使用 `coa-local-mcp`。建议在控制面增加仅开放 `ListNamespaces` 的受信入口，复用现有处理器和身份依赖，单独登记 MCP 客户端。保持 Web 入口准入规则，不把整个管理面开放给 MCP。

**本体发现**　从当前部署指针读取发布快照和命名图，通过已验证的 Fuseki 读账号执行发现。模型缺失、版本失配或读取失败均返回受控错误。禁止开启 `SCL_VS00_SCHEMA_FILE` 代替真实发现。

**指标服务**　由独立服务装配 [原生 API 处理器](../../packages/metric-service/src/coa_metrics/api/)，保留请求形状、定义校验、目录可见性、分群引用和授权。自托管 API 适配器传递方法、路径、查询参数和正文，并按原生异常边界区分服务不可达与操作错误。只有已登记的操作可达，模型校验只允许内联文档及强制试运行。

| 需核验的依赖 | 自托管接入方式 | 交付证据 |
|---|---|---|
| 指标定义、受治理目录和源状态 | 先核对 [Neptune 指标读取](../../packages/metric-service/src/coa_metrics/neptune_client.py)及 [Envelope 存储](../../packages/metric-service/src/coa_metrics/governed_store.py) 的实际读操作。对兼容的 RDF 读取复用图端点，其余用窄接口适配已发布目录 | 同一版本的目录、定义、分群、源绑定及授权与原生夹具一致。以预发布夹具提供指标，无需开放写工具 |
| 定义与模型校验 | 复用定义、数据集、引用及源状态检查。隔离写入、发布、异步导入等副作用 | 合法、非法和无管理权限三组对照，存储版本、发布和队列写入计数不变 |
| 编译与执行 | 复用 [EvaluateMetrics 与 CompileMetrics](../../packages/metric-service/src/coa_metrics/api/evaluate_metrics.py) 的绑定、数据授权、SQL 防火墙和图约束。按已登记数据源装配只读执行器 | 同版本、同授权、同调用下核对编译和执行计划。编译不执行，计算只访问获准源。拒绝不转入其他 Tier |

### 4.2　Serve 动作和查询路由

通用自托管 Serve 在独立入口装配原生动作处理与 Orchestrator。保留当前 `/invoke` 的 Cypher 专项校验；新入口按 [Serve 载荷](../../packages/mcp-server/src/coa_mcp/tools/execution.py) 兼容原生调用。优先注入已有组件，若原生处理函数直接引用模块级对象，先用测试固定行为，再提取接受依赖的共享处理函数，原生入口继续传默认实现。

| 路径 | 原生复用 | 需装配的自托管依赖与边界 |
|---|---|---|
| `translate` | 语言到 SPARQL 的上下文组装、翻译、验证和结果过滤 | 已发布本体、模型服务。允许读取必要的模型元数据，不执行生成的业务查询 |
| `graphTraverse` | 语义图的起点、方向、深度、关系过滤和裁剪 | 验证图服务能表达原生节点和边，保留受限指标图排除规则。Neo4j 订单关系查询不能替代该动作 |
| `kbSearch` | 检索参数、命中片段、分数和来源投影 | 同版本嵌入模型与向量索引，按可信域和可见范围检索。无命中与依赖失效分开返回 |
| [Tier 1](./coa-native-tier1-metrics.md) | 指标解析、维度绑定、受治理计算 | 接入 M2–M4 的目录及执行能力，核对自然语言命中和直接结构化调用的口径 |
| [Tier 2](./coa-native-tier2-query.md) | 策略注册、选择、计划验证与执行控制 | 分别接入 SQL、Ontop/VKG、直接 RDF，按配置验证组合策略及可选 SQL Agent。Neo4j 继续只接受显式 Cypher |
| [Tier 3](./coa-native-tier3-reasoning.md) | 证据检索、综合、深度推理和内部工具调用 | 接入检索、模型及逐步授权。验证取消、预算耗尽、证据不足与会话隔离。内部工具不能增加外部 MCP 工具数 |

**普通问数**　Agent 只提交 `namespaceId` 和问题，例如“各区域已支付金额是多少？”。MCP 按请求转发，Serve 根据已发布指标、已授权数据源与证据决定选层或澄清。验证实际路由轨迹，不要求每次按顺序运行三层。

**显式控制**　`mode` 选择整体执行模式，`tierOverride` 指定层级，`strategy` 控制 Tier 2 内的引擎。按 [QueryStrategy](../../models/src/main/smithy/serve.smithy#L997) 分别测试 `nl_to_sql`、`ontop`、`nl_to_sparql`、`best`、`ontop_first`、`nl_to_sql_first` 和可选 `deep-reasoning`。显式 `nl_to_cypher` 要求 `mode=standard`、`tierOverride=2` 且开启执行，不能成为自动候选。保留原生允许的同一部署内策略回退，授权拒绝和专项终止错误必须停止，禁止跨部署补跑。

**会话**　完整客户端保留原生运行时会话派生、应用会话、澄清回答和剩余预算。按主体及域隔离，多轮调用重新授权，禁止借用其他用户的会话。超时或取消后不交付迟到结果。

<a id="slices"></a>

## 5　OpenSpec 垂直切片

M0 是已有 Change，检查时任务进度为 0/9。M1–M11 是候选 Change 名称，尚未创建。每行都以客户端可观察的业务结果划界，依赖列为实施前需验收并归档的直接前置。允许提前设计无依赖冲突的切片，实施以归档后的主规格为准。

| 编号与 Change | 依赖 | 本次交付及扩展点 | 独立验收与关闭方式 |
|---|---|---|---|
| M0 [vs-native-mcp-extension-compatibility](../../openspec/changes/vs-native-mcp-extension-compatibility/design.md) | [已归档原生接入](../../openspec/changes/archive/2026-12-24-vs-native-mcp-local-query/acceptance.md) | E1、E2 的本体发现、E3 的显式查询。用现有两条路径落实 R1 参数和生命周期、R2 身份、R3 SDK 隔离、R4 关闭回归 | 真实工具调用验证首单和拒绝，交错调用不串身份。撤掉全部扩展配置重启原生服务 |
| M1 `vs-mcp-namespace-discovery` | M0 | E1、E2。打通直接用户列域与获准域本体发现，同时交付显式纯自托管装配，未接入操作拒绝外发 | 两域分页、代理拒绝、Web 与 MCP 客户端隔离、无 AWS 依赖。撤销列域路由，已有发现保持可用 |
| M2 `vs-metric-service-discovery` | M1 | E2。接通 5 个目录读取工具，按已发布版本提供指标、分群和独立模式可见性 | 同域不同角色、跨域同 ID、分页和目录故障对照。关闭指标读取路由，域与本体发现正常 |
| M3 `vs-metric-service-validation` | M2 | E2。接通定义和内联模型两种校验 | 只读角色拒绝，管理角色成功或收到字段级错误，零持久写入。撤去校验路由，读取不受影响 |
| M4 `vs-metric-service-execution` | M2 | E2。按真实目录编译和执行 SQL、Graph 指标 | 比较直接查询基准、拒绝越权维度、超时终止。撤去计算和编译路由，目录仍可读 |
| M5 `vs-serve-sparql-translation` | M1 | E3。通过完整 Serve 的首个独立动作交付翻译及字段过滤 | 对照有无本体查看权的调用，翻译零业务执行。关闭翻译动作，Cypher 首单不变 |
| M6 `vs-serve-graph-traversal` | M5、M2 | E3。交付受限语义图遍历 | 对照方向、深度、隐藏指标边和图服务故障。撤去遍历动作，翻译仍可用 |
| M7 `vs-serve-rag-retrieval` | M5 | E3。交付按域过滤的文档片段检索 | 两域放置同名文档，验证隔离、无命中及索引故障。撤去检索动作，图和查询入口不变 |
| M8 `vs-serve-structured-query` | M5 | E3。用显式 Tier 2 查询打通原生 SQL、Ontop、RDF 与组合策略，核对可选 SQL Agent | 同一业务问题对照源端结果、策略轨迹与拒绝。撤去新增策略，保留显式 Cypher |
| M9 `vs-serve-metric-routing` | M4、M8 | E3。打通自然语言 Tier 1、维度绑定及受治理的 Tier 2 续算 | 与直接指标调用核对口径，缺失条件不能静默丢弃。关闭新增路由后直接指标仍可用 |
| M10 `vs-serve-auto-routing` | M6、M7、M9 | E3。普通问数自动选层、Tier 3 综合、深度推理、多轮澄清与会话隔离 | 未固定策略的问句分别命中三层，复测预算、撤权和跨主体追问。关闭后显式查询与独立动作保持可用 |
| M11 `vs-mcp-native-parity` | M3、M10 | 在同一构建交付可重复运行的 15 工具部署、对照测试与回退手册 | 按第 6 节完成启用、故障、隔离、关闭及移除配置验收。移除验收环境后重跑原生基线 |

**依赖关系**　按表中编号顺序完成 M0–M7 后，15 个工具各有至少一条执行路径。M8–M10 补齐同一 `query` 的不同求解路径。M11 汇总证据，各切片自己的测试随实现交付。

```mermaid
flowchart LR
    M0 --> M1
    M1 --> M2
    M1 --> M5
    M2 --> M3
    M2 --> M4
    M2 --> M6
    M5 --> M6
    M5 --> M7
    M5 --> M8
    M4 --> M9
    M8 --> M9
    M6 --> M10
    M7 --> M10
    M9 --> M10
    M3 --> M11
    M10 --> M11
```

**与在途变更衔接**

- [M0 的任务清单](../../openspec/changes/vs-native-mcp-extension-compatibility/tasks.md)负责通用扩展与混合凭据兼容。M1 明确新装配的启用条件，确保[现行主规格](../../openspec/specs/native-mcp-local-query/spec.md)约定的默认分派不变。若需修改已有 Requirement，在对应 Change 中列出完整差异和迁移场景。
- [VS02A](../../openspec/changes/vs02a-authorized-first-order-query/tasks.md) 的剩余验收单独跟踪。[VS02C](../../openspec/changes/vs02c-cypher-capability-questions-partial/proposal.md)负责显式 Cypher 关系计划。M0 用已归档的首单接入做回归，不代为宣告两项完成。
- [VS-SDM-05](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/design.md)负责目标域的显式 `nl_to_sql` 接入，须满足其自身的连接器、模型、执行器前置条件和 M0 的通用分派要求。M8 复用已验收的接入能力；通用 SQL 可用不能证明 SDM 就绪。MCP 工具内不加 SDM 判断，M9 不据此推断指标续算可用。

**每项 Change 的交付约定**　按变更指定的 schema 准备 `proposal.md`、`design.md`、`specs/<capability>/spec.md`、`tasks.md`。新变更默认采用 `tasks-then-plan`，先划分任务，再编写 `implementations/T<X.Y>.md` 并完成全局设计审查。选择 `plan-then-tasks` 时，先写整体实现计划 `implementation.md`，再生成任务清单。两种流程均逐项关联规格、设计、实现路径和验收条件。提案说明复用范围与兼容性，设计记录最小改动依据、依赖方向和关闭方式，规格以 SHALL/MUST 描述启用、拒绝、依赖失效及关闭场景。任务包含真实 MCP 调用、原生回归和验收记录。按可独立验证的组提交和标记，通过 `pnpm exec openspec validate <change> --strict` 并复核实测证据后归档。归档后检查主规格并运行 `pnpm exec openspec validate --all --strict`。

<a id="acceptance"></a>

## 6　部署选择、验收与回退

### 6.1　部署行为

| 装配 | 如何选择 | 运行中缺失或失效 |
|---|---|---|
| 原生默认 | 无扩展配置，保留原生身份、Lambda 和 AgentCore | 沿用原生错误，不访问自托管文件、端点或绑定表 |
| 已有专项接入 | [四项 SCL_LOCAL 配置](../../packages/mcp-server/src/coa_mcp/config.py)共同启用本体发现和显式 Cypher。保留认证和回环限制 | 已选自托管路径失败即结束，其他请求保持原生分派。M0 补齐两类凭据及 SDK 隔离证据 |
| 纯自托管目标 | M1 增加独立、显式的启动装配，配置受信身份、操作清单、目标服务和已启用能力。具体配置名由 Change 确定 | 未登记操作受控拒绝，已启用能力缺少必需配置时监听前失败。运行中依赖异常不访问 AWS，不切换到其他身份或后端 |

启动时分别构造专属 Session、资源、端点、region、凭据链、超时与代理设置，禁止请求期间改写进程环境或全局函数。纯自托管不构造默认 AWS 客户端。先确认受信服务、目录和发布版本，再启动后端和 MCP。逐项撤销路由时，先停依赖它的能力。整套回退采用停进程、移除扩展配置和专用挂载、以原生配置重启，保持原有能力开关一致。禁止在请求失败时自动切换部署。

### 6.2　验收矩阵

从真实 MCP 协议进入。对照同一构建、相同写工具开关和相同业务夹具。分别保存运行环境、工具清单与 Schema 快照、脱敏请求、期望结果、动作与授权判定、实际后端、业务读写计数和审计关联号。

| 场景 | 必须满足的条件 |
|---|---|
| 原生基线与工具契约 | `initialize`、`tools/list`、`tools/call` 可复跑。15 个名称、输入输出 Schema、默认值和未知字段处理与各工具原生行为一致。5 个写工具未注册 |
| 授权与隔离 | 每个工具验证获准、无权、跨域或受限域。绑定缺失、主体禁用、授权依赖中断在业务读取前结束。列域单独验证直接用户与分页 |
| 输出与副作用 | 按工具比较可见字段、分页、空结果、校验错误和业务拒绝。编译、翻译不执行生成语句，校验不发布。不得泄露隐藏标识、内部错误或凭据 |
| 查询完整性 | 分列独立动作、自然语言选层、显式策略、组合策略、可选能力关闭、澄清、会话及超时。记录执行轨迹和源端对照值。未接入或未实测的能力明确列为缺口 |
| 故障与并发 | 并发切换主体、域、凭据来源和目标服务，核对连接、授权、会话及关联号。故障只影响依赖该服务的调用；拒绝无越权读取，已选路径无替代云端调用 |
| 纯自托管与回退 | 移除 AWS 凭据、限制出站至已登记自托管依赖，记录 AWS 目标请求及尝试均为零。撤除扩展重启后原生路径恢复，自托管依赖访问为零 |

回归起点为 [已有自托管分派测试](../../packages/mcp-server/tests/unit/test_local_native_dispatch.py)、[查询合约对照](../../packages/mcp-server/tests/unit/test_query_parity.py)、[执行工具测试](../../packages/mcp-server/tests/unit/test_execution_tools.py)及[指标返回字段测试](../../packages/mcp-server/tests/unit/test_metric_tool_schema_flags.py)。记录型客户端可证明分派和协议一致性，报告中须把它与真实服务联调分列。只有完整运行矩阵通过，才能声明 15 个工具在纯自托管环境可用。
