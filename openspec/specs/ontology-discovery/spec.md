# ontology-discovery Specification

## Purpose

让开发者在独立的本地测试进程中，无需登录或连接云端授权服务，即可通过 MCP `describe_schema` 查看单一业务域的已部署本体。保留原生服务认证行为和公开发现契约。

## Requirements

### Requirement: 独立的本地发现入口

VS01 SHALL 仅在显式启动的本地单用户测试入口跳过 COA 用户认证与角色授权。该入口 SHALL 通过标准输入输出提供只读发现工具，不提供远程免认证访问，不改变原生 MCP 和 API 的授权行为。

#### Scenario: 无云端身份和权限服务时发现本体
- **GIVEN** 已在本地登记并部署测试业务域，未提供用户令牌、角色或 AWS 凭据
- **WHEN** 开发者显式启动绑定该业务域的本地 stdio MCP 并列出工具、调用 `describe_schema`
- **THEN** 仅列出 `describe_schema`，成功返回该域的本体定义，不访问云端身份或授权服务，也不要求模拟管理员

#### Scenario: 原生入口不能回退到本地免认证模式
- **WHEN** 原生服务收到缺少所需身份的请求，或无法取得所需授权结果
- **THEN** 保持原有拒绝行为，不切换至本地入口，不返回测试数据

### Requirement: 在指定测试业务域发现已部署的本体

系统 SHALL 沿用 MCP `describe_schema` 的公开契约。`namespaceId` SHALL 使用公开 UUID v4。请求 UUID 与本地启动参数一致且解析到已登记的业务域后，发现范围为该业务域当前发布的全部命名图。系统 SHALL 按完整 IRI 解析跨图引用，在限制返回数量前完成去重，禁止依赖默认图合并或由 MCP 调用者指定图名。物理图核验状态独立于本体可见性。

#### Scenario: 查看订单属性和客户关系
- **GIVEN** 本地 MCP 已绑定示例零售业务域，且该域已部署完整 S2 本体
- **WHEN** 使用该域已登记的公开 UUID 调用 `describe_schema`，设置 `includeProperties=true` 和 `maxResults=100`
- **THEN** 结果包括客户、订单、明细、产品、供应商五类以及订单编号、金额、下单日期和状态属性
- **AND** 能识别客户图 placed 指向销售图 Order、销售图 forProduct 指向产品图 Product、产品图 suppliedBy 指向供应商图 Supplier，未声明出边的 Supplier 也可见
- **AND** 响应不新增 Neo4j 标签、连接位置、凭据、映射制品或候选代次信息

#### Scenario: 本地域键不能替代公开 UUID
- **WHEN** 调用者将 `retail` 或其他不符合公开 UUID 格式的值作为 `namespaceId` 调用 `describe_schema`
- **THEN** 请求因参数格式错误被拒绝，即使该域键已登记也不返回本体内容

#### Scenario: 指定的 UUID 尚未在本地登记
- **GIVEN** 启动时指定的公开 UUID 尚无本地登记
- **WHEN** 使用该 UUID 请求发现本体
- **THEN** 系统报告业务域未找到，不自动创建映射，不返回默认域、其他域或缓存中的本体内容

#### Scenario: 属性和类分属不同图
- **GIVEN** 同一测试业务域的两张图分别声明业务属性和该属性定义域的类，另有同名但不同 IRI 的类
- **WHEN** 请求包含属性的发现结果，并分别测试数据属性、对象属性和较小的 maxResults
- **THEN** 只按完整 IRI 关联，保留不同 IRI 的同名类，限制类数量时不截断已返回类的可见属性

#### Scenario: 切换测试业务域后拒绝复用旧结果
- **GIVEN** 开发者曾成功发现零售业务域的四张图，之后使用另一业务域 UUID 重新启动本地 MCP
- **WHEN** 调用者再次使用原零售业务域 UUID 请求发现
- **THEN** 系统拒绝整个请求，即使此前已缓存该发布的发现结果
- **AND** 响应和错误信息均不返回该域的类、属性、关系或版本

#### Scenario: 仅发布新版本且 Neo4j 离线
- **GIVEN** 发布 A 已部署，含新属性的 B 仅发布未部署
- **WHEN** Neo4j 离线期间分析师发现本体
- **THEN** 返回 A 的可见内容，不包含 B 的新属性，若返回版本号则与 A 一致
- **AND** 发现操作不依赖 Neo4j 探活，不宣称业务实例已可查

#### Scenario: 拒绝通过请求切换业务域
- **WHEN** 调用者传入与启动参数不一致的业务域 UUID，即使另一业务域已登记且部署成功
- **THEN** 系统拒绝并且不返回受限类、属性、版本或图源细节
