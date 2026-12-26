# Design

## Context

[主规格](../../specs/native-mcp-local-query/spec.md)和[首单验收](../archive/2026-12-24-vs-native-mcp-local-query/acceptance.md)已覆盖原生工具列举、活动本体发现、显式 Cypher 首单及越权拒绝。评审发现三处缺口。

| 现有实现 | 对第二个后端的影响 |
|---|---|
| [query](../../../packages/mcp-server/src/coa_mcp/server.py#L976) 在 Cypher 判断中提前返回，其他请求继续解析原生身份和 AgentCore 客户端 | 替换地址或只实现 [QueryInvokeClient](../../../packages/mcp-server/src/coa_mcp/tools/execution.py#L22) 无法改变选择顺序，复制工具会重复执行与审计逻辑 |
| [启动配置](../../../packages/mcp-server/src/coa_mcp/config.py#L63) 将旧装配的四项配置绑定在一起，[安装逻辑](../../../packages/mcp-server/src/coa_mcp/local_native.py#L91) 固定创建 Cypher 回环客户端 | 直接复用整个装配会要求 SQL 部署提供无关的 Cypher 端点 |
| [授权端点安装](../../../packages/mcp-server/src/coa_mcp/local_auth/endpoint.py#L117) 改写进程环境，[授权服务](../../../packages/mcp-server/src/coa_mcp/local_auth/runtime.py#L21) 依赖默认构造 | 路由间可能串用 SDK 端点、凭据与 region |

## Goals / Non-Goals

交付可从原生 `tools/call` 验证的通用分派。一个受信域可只启用已有发现和第二个查询客户端，无需启动 Neo4j。保留旧装配的显式 Cypher 能力和全部原生默认行为。范围限于发现与查询的接入，其他工具沿用原路径。通用组件不依赖 SDM 包、特定模型、业务域或实际 SQL 服务。

## Decisions

### D1　启动注册与请求分派（R1）

| 归属 | 职责 |
|---|---|
| 原生复用 | FastMCP 注册、原始参数校验、能力门、Cedar 动作、`execute_query`、进度、预算、会话、审计、字段过滤及结果转换。沿用 `QueryInvokeClient.invoke(payload, bearer_token, *, runtime_session_id=None)` |
| 通用扩展 | 在 [query](../../../packages/mcp-server/src/coa_mcp/server.py#L976) 的原始参数拒绝与能力检查之后，默认身份解析和客户端构造之前注入请求级依赖选择器。默认实现沿用原生身份和客户端。发现复用[原有处理器](../../../packages/mcp-server/src/coa_mcp/server.py#L722)与[活动本体读取](../../../packages/mcp-server/src/coa_mcp/local_discovery.py#L62)，只注入身份和读取依赖，结果只转换一次 |
| 自托管装配 | 从[进程启动入口](../../../packages/mcp-server/src/coa_mcp/__main__.py)委派给独立装配模块。旧四项 `SCL_LOCAL_*` 继续全有或全无、认证开启、回环限制及禁用模拟本体。新增路由由显式装配提供，按启用项校验，不复用旧 Cypher 地址冒充 SQL 端点 |
| 测试新增 | 用只记录调用目标、脱敏载荷与计数的客户端实现同一协议。显式 SQL 是注册样例，条件和客户端均由夹具传入。05 通过同一位置换成真实适配器 |

**最小接口**　图中 `QueryBackendResolver` 表示职责，具体名称以实现为准。启动时一次注入只读路由集合，条目提供可信来源、工具、域和显式策略的匹配范围、参数约束、身份解析依赖及客户端工厂。解析器接收受信请求上下文和已校验工具参数，返回默认路径、唯一匹配的请求依赖或受控拒绝。路由只选择依赖，不执行查询、不构造工具结果。无需动态插件框架或按请求替换全局函数。

```mermaid
classDiagram
    class QueryBackendResolver {
        <<Extension>>
        +resolve(context, tool, namespace, strategy)
    }
    class QueryInvokeClient {
        <<Native>>
        +invoke(payload, bearer_token, runtime_session_id)
    }
    NativeQuery ..> QueryBackendResolver : select dependencies
    Bootstrap ..> QueryBackendResolver : register once
    QueryBackendResolver ..> IdentityProvider
    QueryBackendResolver ..> QueryInvokeClient
    NativeQuery ..> QueryInvokeClient : execute_query
    QueryInvokeClient <|.. ContextManagerClient
    QueryInvokeClient <|.. LocalServeClient
    QueryInvokeClient <|.. RecordingClient
```

**选择顺序**　先消费原生拒绝，包括 Cypher 参数和能力门。依据受信配置确定认证来源并完成该来源的验证，不信任未校验声明。按来源、工具、域和显式策略确定目标，再执行目标路由的参数约束、身份绑定和 Cedar 判权。默认客户端只能在确定沿用原生路径后构造。

| 条件 | 结果 |
|---|---|
| 未启用扩展，或原生请求未命中扩展 | 按原生契约处理，不读取额外绑定。非目标工具和策略保留既有分派、认证与拒绝语义 |
| 唯一命中 | 只用该路由的身份与客户端，沿用原生工具处理顺序。显式 SQL 夹具检查 `mode=standard`、`tierOverride=2` 及执行开启，约束由注册方提供 |
| 路由冲突、缺依赖 | 启动能识别的冲突或必需配置缺失在监听前拒绝。运行时歧义、来源验证失败、越域或授权失败均终止，不试另一凭据来源 |
| 命中后参数不符、绑定失效或客户端故障 | 受控拒绝或依赖错误。参数不符不能解释为未命中，故障不能退回 AgentCore 或 Cypher。禁止向原生后端转交自托管身份 |

### D2　身份与资源隔离（R2、R3）

复用 OIDC、主体绑定、状态、令牌域限制与 Cedar。初始化和列举按各自受信来源准入，不能给所有工具套用 [专项 HTTP guard](../../../packages/mcp-server/src/coa_mcp/local_http/guard.py)。`describe_schema` 检查 `viewOntology`，`query` 检查 `query`，每次调用独立授权。请求体、元数据和工具参数不能指定客户端地址、凭据或可信 profile。仅将本次 Bearer、受信上下文、预算和关联号交给获准目标，Serve 独立复核。

为 ExtendDB 绑定和角色访问显式注入独立 Session、资源或 Table，固定端点、region、凭据、代理、超时与重试。优先复用已有构造参数；若 [DynamoDBDAO](../../../libs/common/src/coa_common/dao/dynamodb.py#L26) 阻止注入，仅增加可选资源参数，默认构造不变。启动和请求期间均不改写默认 SDK 会话和进程环境。请求完成释放请求状态，关闭时释放自托管资源。

### D3　交付给下游的证据（R4）

从同一构建的原生 `/mcp` 进入，使用同组工具请求对照启用前、启用后、故障和撤除配置重启。对照原生和显式 Cypher 客户端可使用记录型实现验证分派；真实验证范围单列。保留既有首单成功与越权拒绝回归，不要求在 SQL 部署重复搭建 Neo4j。记录注册接口、调用顺序、Schema、动作、目标计数、脱敏关联号、拒绝阶段和关闭步骤，作为 VS-SDM-05 的接入依据。

## Risks / Trade-offs

- 记录型 SQL 客户端只证明通用路径可替换。SQL 生成、双重授权、就绪和真实数据正确性由 05 证明。
- 用交错与并发契约测试检查凭据污染。真实跨环境长时间混合运行属于后续部署验证，首版不得据此声称已完成实网联调。

## Migration Plan

先以未扩展构建和现有四项配置分别固定基线。将现有提前返回收敛到依赖选择，保留原生工具签名与旧启动语义。仅在显式装配中加入第二条路由。撤去该路由应恢复原有发现和 Cypher；撤去所有扩展配置、挂载并重启应恢复原生默认路径。验收归档后按主规格 `native-mcp-backend-compatibility` 交接，05 无需依赖可移动的变更目录。
