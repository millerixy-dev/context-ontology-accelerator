# Spec Delta

## ADDED Requirements

### Requirement: 同一 HTTP 实例逐次绑定发现目标

本地 HTTP MCP SHALL 在每次 `describe_schema` 调用中按公开的小写 UUID v4 `namespaceId` 确定唯一目标，先执行已验证令牌的域限制，再按当前主体对该域的 `viewOntology` 权限判权。部署与命名图读取 MUST 发生在获准之后，且只使用本次获准的 UUID。

#### Scenario: 多用户交错与并发访问两个已部署域
- **GIVEN** 零售与物流均有可读部署，Alice 仅可查看零售，David 仅可查看物流
- **WHEN** 两人通过同一服务交错并并发请求两个域，两个域均声明同一完整 Order IRI
- **THEN** Alice 仅能在零售结果中看到该域的 `orderId` 和 `amount`，David 仅能在物流结果中看到该域的 `shipmentId` 和 `route`，双方均看不到外域属性及关系
- **AND** 两次跨域调用均返回 `NAMESPACE_UNAVAILABLE`，各自新增的部署读取和图查询均为零

#### Scenario: 同一访问令牌切换目标域
- **WHEN** 有权查看两域且令牌允许两域的用户先后请求零售、物流、零售
- **THEN** 三次分别读取各自目标的当前部署，允许结果、图范围和返回版本均归属于当次目标
- **AND** 换为只含零售限制的有效令牌后访问物流，在角色查询前返回 `NAMESPACE_UNAVAILABLE`，即使平台管理员也适用

#### Scenario: 拒绝非公开参数与无效目标
- **GIVEN** `tools/call` 请求结构合法，已识别 `describe_schema` 且 `arguments` 为对象
- **WHEN** 调用者用域键、非规范 UUID、缺失的目标、非法参数类型或小于 1 的 `maxResults` 请求发现，或在工具参数中追加主体、角色、动作、图名、端点等字段
- **THEN** 返回 `isError=true` 的工具结果，`structuredContent.result.code` 为字符串 `INVALID_REQUEST`，文本 JSON 与结构化错误一致，均含本次关联号
- **AND** 授权、部署和图读取均为零，错误中不回显原始参数
- **AND** 工具元数据或自报身份头不能改变实际主体、目标、可见范围或所读部署

### Requirement: HTTP 与受控 stdio 共享本体可见范围

在两入口前置条件均满足时，同一主体、同一目标 UUID、同一部署、相同参数与相同有效权限下，HTTP 和受控 stdio SHALL 给出一致的授权决策、类、属性、关系、结果状态及 `ontologyVersion`。HTTP 请求 MUST 使用目标当前部署的完整命名图清单，禁止读取默认合并图、其他域或候选版本。

#### Scenario: 参数、过滤和空结果一致
- **WHEN** 分别通过两个入口调用 `describe_schema`，测试默认参数、`includeProperties=false`、完整 IRI、以 `#` 或 `/` 结尾的前缀、无匹配过滤及数量边界
- **THEN** 默认包含属性且最多返回 100 类，超过 500 的请求按 500 限制。按完整 IRI 去重，过滤后再限制类数，保留每个返回类的完整可见属性，关闭属性时省略属性字段
- **AND** 有匹配时状态为 `OK`，合法空结果为 `EMPTY` 且类列表为空，二者均返回当前版本。文本结果与 `structuredContent.result` 相符
- **AND** 对目标无权的已绑定主体从两个入口均得到 `NAMESPACE_UNAVAILABLE`，不以空结果代替拒绝

#### Scenario: 新发布与部署切换
- **GIVEN** 同一域已部署 A，B 含可区分的新属性
- **WHEN** 保持 HTTP 进程和用户令牌有效，在 B 仅发布和 B 部署成功后分别查询
- **THEN** 前一次只见 A，后一次只见 B，两次均与同条件受控 stdio 一致。Neo4j 离线不影响结果

#### Scenario: 授权后缺少部署或图范围不完整
- **WHEN** 已获准的目标未登记或没有当前部署
- **THEN** 返回 `NAMESPACE_UNAVAILABLE`，图查询为零
- **AND** 已有部署但图清单为空、含外域图、指定图缺失、只读端点不合法或 Fuseki 故障时返回 `SERVICE_UNAVAILABLE`，不返回部分本体、旧版本或原始错误

### Requirement: 已有 HTTP 会话及时反映撤权与授权故障

HTTP 发现 SHALL 每次复核有效授权与必需策略。写入确认后的首次请求 MUST 排除已撤销的授权。无法完整读取授权时 MUST 终止本次调用，禁止复用旧决策、旧结果、其他端点或免认证路径。

#### Scenario: 撤销 Bob 唯一的组授权后立即重试
- **GIVEN** Bob 仅通过 `retail-stewards` 组获准查看零售，已用有效令牌成功发现本体
- **WHEN** 操作员撤销该组在零售域的唯一授权并确认写入，Bob 立即使用同一令牌和已就绪的客户端重试
- **THEN** 首次重试返回 `NAMESPACE_UNAVAILABLE`，即使索引仍有旧候选，新增部署读取和图查询也均为零
- **AND** 重新授予后记录首次结果，索引可见并通过复核后恢复成功。另有独立有效授权时，撤销组授权仍保留该来源的权限

#### Scenario: 身份解析成功后授权读取失败
- **GIVEN** 同一主体已成功发现目标域，本次令牌验证与绑定读取也已成功
- **WHEN** 本次授权索引、后续分页、基表复核或必需策略读取失败
- **THEN** 工具返回 `SERVICE_UNAVAILABLE`，新增部署读取和图查询均为零，审计可确认失败发生在身份解析之后
- **AND** 故障解除后的下一次调用按最新授权和部署重新判断
