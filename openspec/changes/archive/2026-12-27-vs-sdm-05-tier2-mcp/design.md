# Design

## Context

现有自托管 MCP 查询仅接通显式 Cypher，扫描工作进程跳过 federation。按[前置依赖](./proposal.md#dependencies)核对 VS-SDM-03、VS-SDM-04 与 `vs-native-mcp-extension-compatibility` 的归档和证据后开始实施。前置通用分派可与 01 至 04 独立推进，无需等待本切片提供真实 SQL 服务。[总设计与源码边界](../../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-05)。

## Goals / Non-Goals

按[核心 MCP 子集](../../../../docs/architecture/coa-sdm-core-mcp.md)交付一个已启用域中一个模型的词表、明细和分类计数。部署方提供 namespaceId，客户端只向 Agent 开放 `describe_schema` 与 `query`。保留原生服务的 15 个默认工具及写开关，客户端筛选不承担安全控制。无需列域、指标续算、自动选层、Ontop、RAG 或 06 联邦。

## Decisions

### 复用现有本体发现

客户端用 OIDC 连接原生 Streamable HTTP `/mcp`。按 03 的发布记录核对 `describe_schema(includeProperties=true)` 返回的活动本体版本和材料属性。复用 [viewOntology 与 query 的独立动作](../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L48)。无查看权但有查询和数据权限的主体可直接问数，不能借查询结果或调试字段取得未授权的模式信息。发现不调用 SQL Serve，不以发现成功或先前调用记录授予查询资格。

### EP5 · 复用原生工具，通过通用分派装配 SQL 路径

**扩展点依据。** 当前[原生 MCP](../../../../packages/mcp-server/src/coa_mcp/server.py#L977) 仅对显式 Cypher 提前分派，[专项 Serve](../../../../packages/context-manager/src/coa_serve/local_query_app.py#L332) 也仅接受 Cypher 形状。[QueryInvokeClient](../../../../packages/mcp-server/src/coa_mcp/tools/execution.py#L22) 定义传输协议，05 复用通用分派交付的注册位置，不能只改端点或放宽专项校验。

**前置交接。** 以 `native-mcp-backend-compatibility` 的三组验收证据核对下表。通用接口缺失时停止接入并反馈给该能力的维护方，禁止在原生 query 中增加 SDM 特判、重注册工具或复制处理器。类图中 QueryBackendResolver 是职责名，实际接口以归档记录为准。

| 前置能力 | 05 复用与新增边界 |
|---|---|
| R1 原生入口及第二目标 | 用同一注册方式将测试中的记录型目标换成 SQL 客户端。自托管启动模块提供受信来源、启用域、显式策略、参数约束和工厂。按需启用发现与 SQL，无需提供 Cypher 端点。工具保留 execute_query、预算、进度、审计和结果转换 |
| R2、R3 请求级身份和资源隔离 | 沿用目标选择及 OIDC、域授权和客户端隔离。05 在 SQL Serve 再次鉴权，按部署绑定 SDM 源和执行器。SDM 查询凭据留在执行侧 |
| R4 启用、故障与回退 | 复用前置的原生基线与隔离测试。05 只新增真实 SQL 路由的激活、故障、撤销和关闭对照。真实 AWS 混合部署不作为依赖 |

**显式参数。** 在已登记域和受信来源下选择 `strategy=nl_to_sql`，要求 `mode=standard`、`tierOverride=2` 且允许执行。对已选路径的参数冲突或 `execute=false` 返回受控拒绝，不转默认客户端。原生 [execute_query](../../../../packages/mcp-server/src/coa_mcp/tools/execution.py#L196) 只在关闭执行时传 `options.execute=false`。MCP 端传 true 与省略均沿用原生执行默认值，SQL Serve 接受执行默认值并独立拒绝 false。不要为传 true 修改通用载荷。未选择该路径的域和策略保持原生契约。

**独立装配。** SQL 客户端仅向受信 SQL Serve 转发当前 Bearer、请求标识和预算。入口重新验证令牌、主体绑定、域与 Cedar，重建可信 profile，忽略请求体中的授权声明。按活动部署装配本体检索、已批准目录、SQLGenerator、NLtoSQLStrategy、SQLFirewall 和 04 的请求级执行器。沿用[普通 SQL 执行路径](../../../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py#L1576)，不改受治理指标的执行器类型检查。自托管启动模块依赖通用协议与适配器，原生 MCP 和 Serve 处理器不导入 SDM 实现。

**就绪与撤回。** 复核 01 的有效绑定与查询凭据、02 的模型版本、03 的活动本体和映射摘要、04 的执行能力。只对目标源复用[原生 federation 分支](../../../../packages/sources/src/coa_sources/database/pipeline/federation_handler.py#L382)校验并回读 `queryable`。该分支可返回 `provisioned=false` 和 `queryable=true`，须在版本仍匹配时才发布就绪记录。每次读取及交付前复核。重扫不兼容、撤权或中断时先使就绪失效，即使清理标志失败也不得读取或交付。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class NativeQuery {
        <<原生工具>>
    }
    class QueryBackendResolver {
        <<前置通用扩展点>>
        +resolve()
    }
    class SdmRoute {
        <<新增路由配置与适配>>
    }
    class QueryInvokeClient {
        <<原生协议>>
        +invoke(payload, bearer_token)
    }
    class SqlServeClient {
        <<新增传输实现>>
    }
    class SqlServeEntry {
        <<新增独立入口>>
    }
    class NLtoSQLStrategy {
        <<原生策略>>
    }
    class ActivationCoordinator {
        <<新增就绪管理>>
    }
    NativeQuery ..> QueryBackendResolver : EP5 需要通用分派
    SdmRoute ..> QueryBackendResolver : 启动时注册
    SdmRoute ..> SqlServeClient : 提供请求依赖
    NativeQuery ..> QueryInvokeClient : 经 execute_query 调用
    QueryInvokeClient <|.. SqlServeClient : 保持传输协议
    SqlServeClient --> SqlServeEntry : 受信转发
    SqlServeEntry --> ActivationCoordinator : 核验激活版本
    ActivationCoordinator ..> FederationHandler : 复用原生分支
    SqlServeEntry --> NLtoSQLStrategy : 请求级装配
    NLtoSQLStrategy --> SQLFirewall : 原生检查
    NLtoSQLStrategy --> QueryExecutor : 注入 EP4 实现
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    actor U as 调用者
    participant M as 原生 MCP
    participant O as 活动本体
    participant R as 通用分派与授权
    participant S as 独立 SQL Serve
    participant A as 就绪管理
    participant N as NLtoSQLStrategy
    participant Q as EP4 执行器
    opt 需要查看词表
        U->>M: tools/call describe_schema
        alt 有 viewOntology
            M->>O: 获取活动版本的类与属性
            O-->>M: 业务词表与本体版本
            M-->>U: 原生发现结果
        else 无查看权
            M-->>U: 拒绝发现，查询另行判权
        end
    end
    U->>M: tools/call 显式 Tier 2 查询
    M->>R: 参数与能力检查后按受信来源、工具、域和策略选路
    alt 非目标请求
        R-->>M: 保持既有身份与客户端
        M-->>U: 原有路径结果
    else 已选择 SDM 域和 SQL 策略
        R->>R: 核对执行参数、主体、绑定及 Cedar query
        break 拒绝或依赖不可用
            R-->>M: 拒绝，禁止回退
            M-->>U: 原生错误
        end
        R-->>M: 获准身份与 SQL 客户端
        M->>S: execute_query 经 invoke 转发
        S->>S: 独立验证身份、请求形状与授权
        S->>A: 检查候选摘要、queryable 和就绪记录
        break 授权失效或未就绪
            S-->>M: 拒绝，零业务读取
            M-->>U: 错误信封
        end
        S->>O: 读取与就绪记录匹配的版本
        O-->>S: 已核验的本体上下文
        S->>N: 注入可信上下文，检索并生成 SQL
        N->>N: SQLFirewall 审核
        N->>Q: 仅执行获准语句
        Q-->>N: QueryResult 或受控失败
        N-->>S: 策略结果
        S->>S: 交付前复核授权和版本
        S-->>M: 允许交付的结果或错误
        M-->>U: 原生响应与审计关联号
    end
```

**开闭原则验收**　1.1 记录通用分派的提交、归档规格、协议签名和入口顺序，复用 [MCP 分派测试](../../../../packages/mcp-server/tests/unit/test_local_native_dispatch.py)与[载荷测试](../../../../packages/mcp-server/tests/unit/test_execution_tools.py)核对配置关闭后的行为。1.2、1.3 和 2.2 从真实 `tools/call` 检查半完成激活、串域、撤权及回退。选中 SDM 后的失败不得转入默认云客户端。

### 实施决策（1.1–1.4 实施期间记录）
- **路由矩阵经原注册点接入真实 Serve**（1.1）　不复制分派逻辑：`backend_extension.install(config, query_client_factory=...)` 以原注册点接入进程内 `SqlServeApp`（harness `ServeBackedClient`），在无 Cypher 端点的配置下核对载荷、预算、进度、审计与错误映射；越域请求保持原生分派，约束拒绝发生在身份判权之前。
- **harness 客户端镜像生产传输契约**　`ServeBackedClient` 按生产 `LocalServeClient` 语义映射：受控错误（`statusCode>=400`）走 HTTP 200 体；任何非 200——含 Serve 准入阶段（auth/identity/cedar）的拒绝——映射为调用方安全的 503，MCP 侧落 `SERVICE_UNAVAILABLE`。拒绝原因不出网。
- **生命周期通知成对发射**　每阶段先 `report_progress`（0.0/1.0）后客户端日志（info/debug）。测试按“进度序列恰为 [0.0, 1.0]、全部消息携带关联号”断言，不假设末条是进度。
- **readiness verify 以存储记录判定漂移**（产品修复）　`verify()` 此前把候选指纹传给 `_drift_reason`，使 `queryable-revoked` 分支不可达；改为传入存储记录，撤销标志变化能被正确报告，撤除仍先于失败关闭。
- **重扫条目不携带 store 管理键**　`VersionManifest.record` 以条目自带的 `recordedAt`/`manifestKey`/`contractDigest` 为准，重扫若沿用旧条目会让新时间戳被旧值顶掉、指纹不变。扫描器重录时必须剥除这三键（harness `rescan()` helper 固化该语义）。
- **激活引用在激活时核验**　候选引用的 `discoveryDigest` 必须与版本清单当前 `contractDigest` 一致，重扫改写清单后旧审核引用在激活即以 `approval-reference-drift` 拒绝，不等到读取。
- **/mcp 端到端装配**（1.4）　FastMCP 单例按 module 级启动一次（缓存 session manager 的约束）；身份栈用真实 RS256 校验（mock 回环 JWKS），绑定存储与 Cedar 服务为桩；Serve 侧 admission validator 以同一测试密钥验签转发的 JWT，保持“Serve 独立校验凭据”的语义。词表版本断言与激活记录核验的 `publishedVersion` 绑定。四类主体（仅发现、仅查询、两者都有、跨域令牌）证明两项授权独立、拒绝零转发。
- **客户端示例落在核心 MCP 文档**　[coa-sdm-core-mcp.md](../../../../docs/architecture/coa-sdm-core-mcp.md) §1 提供可运行的 Python 客户端示例（OIDC 令牌经既有凭据链获取、两工具允许清单、initialize/tools/list/tools/call），与 1.4 端到端测试互为证据。

### 实施决策（2.2–2.3 实施期间记录）

- **SDM 执行失败经 ContextVar 在 Serve 边界还原，封死伪空集路径**（2.3）　原生 `StructuredQueryTier` 循环把策略异常记为"未命中"并继续（仅三类终止错误除外）→ 编排层返回 404 `NoResultError` → MCP 工具把非 Cypher 策略的 404 译成"成功空集"（`resultRows: []`）。SDM 的分页 502、快照漂移等执行失败会被伪装成合法空结果。修复限定在 SDM 模块（不触碰原生策略循环，OCP）：[sql_serve.py](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 以 `_MAPPED_FAILURE` ContextVar 由适配器在抛出前记录受控错误，每次 dispatch 复位，`_dispatch` 的 `except ServeError` 优先还原其自身状态与类型——交付的是受控错误而非空集。故障矩阵四例断言 `"resultRows" not in parsed` 即回归证据。
- **路由移除后的原生语义按检查顺序断言**（2.2）　原生 query 工具先过 Cypher 能力门（该装配下 `nl_to_cypher` → `STRATEGY_UNAVAILABLE`，先于判权），未路由的 `nl_to_sql` 落入原生分派由身份边界拒绝（`AUTHENTICATION_REQUIRED`）。两种应答都证明路由移除生效且原生契约自答；Cypher 装配的显式图查询回归由前置归档的分派扩展测试保留，shutdown 套件证明 SQL 路由从不认领该策略。

## Risks / Trade-offs

历史 502 据部署方反馈为 API Key 过期，不构成通用分派或 05 开工的架构前置。使用 04 的夹具覆盖分页和依赖故障。真实验收时使用有效的服务端凭据与同权限基准，未取得真实结果时不得以夹具代替。重试须在同一预算与快照内，禁止直连上游。

## Migration Plan

按域启用并交付两工具客户端配置示例与复测命令，凭据通过既有凭据链提供。回退先撤回查询就绪、终止在途交付，再关闭 SQL 路由并移除专用配置重启。保留 03 的活动词表，复测服务端工具、原生发现、非目标域和 Cypher。
