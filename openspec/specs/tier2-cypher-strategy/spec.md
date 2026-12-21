# tier2-cypher-strategy Specification

## Purpose

让分析师通过现有 MCP 查询入口明确选择 Neo4j，在仅含属性图的业务域中取得可验证的结构化结果，并保留原有查询策略的默认行为。

## Requirements

### Requirement: 显式选择 Tier 2 属性图查询

系统 SHALL 在服务契约、生成客户端和 MCP 对齐后，通过现有 `query` 接受 `nl_to_cypher`。此策略仅在标准模式、显式指定 Tier 2 且执行查询时可用，未指定该策略的请求沿用原路由。

#### Scenario: 发布契约与启用执行分离

- **WHEN** 新版本已交付且查询开关仍关闭
- **THEN** Serve、REST 校验、生成客户端、MCP 工具说明与 Web 类型识别同一组策略值，显式 MCP Cypher 请求返回 `STRATEGY_UNAVAILABLE`，不尝试默认引擎

#### Scenario: REST 识别枚举但不执行

- **GIVEN** MCP 的策略开关已开启或关闭
- **WHEN** REST 请求的顶层 `strategy` 或嵌套的 `options.strategy` 任一为 `nl_to_cypher`，包括两者取值冲突
- **THEN** Data Layer 返回 HTTP 400 `ValidationError`，Context Manager 调用次数为零，不返回 MCP 错误码
- **AND** 仅包含原生策略的请求保持原有参数优先级，Playground 不开放 Cypher 选择

#### Scenario: 纯属性图业务域

- **GIVEN** 服务已启用该策略，MCP `tools/list` 的 `query` 声明包含 `nl_to_cypher`，业务域仅有已生效的 LPG 绑定
- **WHEN** 获准调用者提交业务域 UUID、自然语言问题、`mode="standard"`、`tierOverride=2`、`strategy="nl_to_cypher"` 和 `execute=true`
- **THEN** 系统保留身份、业务域、请求标识和时间预算，仅执行指定策略，无需 SQL 或 RDF 实例源，调用者无需预先发现本体
- **AND** 有无通用路由器时均不调用 Embedding、云端模型、向量检索或其他查询引擎

#### Scenario: 显式选择后缺少生效绑定

- **GIVEN** 显式策略已启用，调用者已获域查询权，域内另有可用的 SQL 源
- **WHEN** MCP 请求指定 Tier 2 和 Cypher，但图绑定缺失、冲突或已失效
- **THEN** 仍选中 Cypher，返回 `SERVICE_UNAVAILABLE` 及 `TARGET_UNAVAILABLE`，不尝试 SQL、其他策略或 Tier 3

#### Scenario: 无效组合或越界参数

- **WHEN** 指定该策略但未固定 Tier 2、指定其他层或深度推理、设置 `execute=false`，或尝试传入原始语句、目标地址、图代次或权限范围
- **THEN** 请求在执行前被拒绝，不得静默丢弃冲突条件

#### Scenario: 关闭能力或服务版本不兼容

- **WHEN** 显式请求到达未启用该能力的部署，或 MCP 无法确认下游支持该策略
- **THEN** 返回 `STRATEGY_UNAVAILABLE`，不将未知策略交给旧服务按默认引擎执行

#### Scenario: 保持原生路由

- **WHEN** 省略策略、选择原生策略或使用并行择优
- **THEN** Neo4j 不参与候选或竞答，关闭扩展且未安装驱动、未设置图凭据时，原生查询与本体发现仍可使用

### Requirement: 保留显式查询的输入语义

系统 SHALL 在 MCP 和 Context Manager 分别按允许列表校验固定策略的选项，不得丢弃冲突条件、使用历史会话补齐问题或扩大数据访问。以下行为仅适用于显式 Cypher。

#### Scenario: 默认值和可选开关

- **WHEN** 获准调用者固定 Tier 2 查询单笔订单，省略模式和执行选项，设置合法的正整数行数及时间预算
- **THEN** 按标准模式执行，遵守请求期限和交付上限，`includeSupporting` 的任一取值均不触发补充检索

#### Scenario: 不支持的附加条件

- **WHEN** 请求包含非空 `dimensions`、`nameCatalog=true`、`answersClarification`、`sessionId`、`startSession=true` 或冲突起始层级
- **THEN** 返回 `INVALID_REQUEST`，不创建或读取会话，不发出业务语句

#### Scenario: 未知选项或竞争的请求路径

- **WHEN** 显式请求含未声明的工具参数或 `options` 键，或尝试通过 `structuredRequest`、`startTier`、`stream=true` 或会话字段改变执行路径
- **THEN** 在字段过滤、会话读写及规划之前拒绝。不得静默忽略参数、执行指标或启动流式查询

#### Scenario: 控制澄清行为

- **WHEN** 用户询问订单金额却未给出唯一订单号
- **THEN** `allowClarification` 为 true 或省略时返回 `OK` 及 `result.clarification`，为 false 时返回 `QUERY_NOT_EXPRESSIBLE`
- **AND** 两种情况均不猜测订单、不执行图查询，允许用完整问题另行提交

### Requirement: 明确区分执行结果和终止原因

系统 SHALL 将显式策略的命中、成功空集及各类终止状态传回调用者。所有状态均终止本次路由，禁止其他策略、图遍历、指标服务或 Tier 3 补答。

#### Scenario: 真实请求命中订单

- **WHEN** 获准调用者通过 MCP 查询 S2 中「订单 O001 的金额和支付状态是什么？」
- **THEN** 由 Neo4j 实际读回一行，列为 `order_id`、`amount_cents`、`order_status`，值依次为 `O001`、整数 `10000`、`PAID`，行数为 1，未截断
- **AND** 返回 `OK`，可追溯实际层级与策略，结果和执行轨迹均不将 Cypher 标为 SQL、SPARQL 或 VKG

#### Scenario: 授权范围内查无此单

- **WHEN** 对允许查询但不存在的 O999 成功完成读取
- **THEN** 即使置信度低于 0.3，仍返回 `EMPTY` 和 `resultRows=[]`，保留请求号、成功执行证据及 `metadata` 中的列、`rowCount=0`、`truncated=false` 和实际策略

#### Scenario: 错误经过不同传输路径

- **WHEN** 已知查询错误通过 HTTP 非成功响应或正常传输中的服务错误信封到达 MCP
- **THEN** 两条路径均返回带关联标识的错误。条件不可表达为 `QUERY_NOT_EXPRESSIBLE`，结果不完整为 `QUERY_INCOMPLETE`，服务或图不可用为 `SERVICE_UNAVAILABLE`，仅附受控原因
- **AND** 未知异常不暴露响应体，不把失败或策略未回答转换成成功空集

#### Scenario: 受控故障原因跨传输保留

- **WHEN** 两条传输路径分别收到 `error=DataSourceUnavailableError`、`statusCode=502`、`reason=CONNECTION_FAILED` 的错误，消息文本不同
- **THEN** 两者均返回 `SERVICE_UNAVAILABLE` 和 `reason=CONNECTION_FAILED`，保留本次请求的关联 ID
- **AND** 缺失或未知原因不得按消息文本补全、回显或覆盖原生 `rejectionCode` 的语义

#### Scenario: 域内拒绝与跨域隔离

- **WHEN** 已获业务域查询权的主体缺少指定订单或字段的读取权
- **THEN** 服务以 `QueryAccessDeniedError` 403 标记已确认的域内数据拒绝，MCP 返回 `QUERY_ACCESS_DENIED`，不指明订单是否存在
- **AND** 对域不存在、跨域或域不可见的请求，包括普通 `AccessDeniedError` 403，统一返回 `NAMESPACE_UNAVAILABLE`，缺少认证仍返回 `AUTHENTICATION_REQUIRED`

#### Scenario: 查询无法完成

- **WHEN** 需要澄清、条件不可表达、访问被拒、图不可用或读取不完整
- **THEN** 调用者能区分上述原因，不返回成功空集、猜测值或部分订单，其他引擎调用次数为零
